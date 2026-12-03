"""Live collaboration endpoints: toggle per workbook, journal compaction, websocket room."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.config import get_settings
from app.db import SessionLocal
from app.deps import CurrentUser, SessionDep, load_workbook, workbook_role
from app.live import LiveUnavailable, broker, needs_reload, state_floor, validate_ops
from app.models import ROLE_RANK, Role, User, Workbook, WorkbookOp, WorkbookVersion

router = APIRouter(prefix="/workbooks", tags=["live"])

AUTO_VERSION_INTERVAL = timedelta(minutes=30)


class LiveToggle(BaseModel):
    enabled: bool


class LiveStateIn(BaseModel):
    # Snapshot revision the client's document is based on.
    base_rev: int = Field(ge=0)
    # Highest operation revision the client applied before taking this snapshot.
    base_op_rev: int = Field(ge=0)
    snapshot: dict[str, Any]


def _unavailable() -> HTTPException:
    return HTTPException(
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Live mode is not available on this server",
    )


@router.patch("/{workbook_id}/live")
async def set_live_mode(
    workbook_id: uuid.UUID, data: LiveToggle, user: CurrentUser, session: SessionDep
) -> dict[str, Any]:
    """Turn realtime collaboration on or off for one workbook (editors only)."""
    if not get_settings().live_enabled or not broker.available:
        raise _unavailable()
    workbook, _ = await load_workbook(session, workbook_id, user, Role.editor)
    try:
        if data.enabled:
            await broker.ensure_floor(workbook_id, await state_floor(session, workbook))
    except LiveUnavailable as exc:
        raise _unavailable() from exc
    workbook.live_mode = data.enabled
    await session.commit()
    if not data.enabled:
        # Other tabs must stop applying/broadcasting: the workbook is back to explicit save.
        await broker.broadcast(workbook_id, {"type": "live-off"})
    return {"live_mode": workbook.live_mode, "op_rev": workbook.op_rev}


@router.post("/{workbook_id}/live-state")
async def compact_live_state(
    workbook_id: uuid.UUID, data: LiveStateIn, user: CurrentUser, session: SessionDep
) -> dict[str, Any]:
    """Store a snapshot produced by a live client and drop the operations it contains.

    Clients call this on a debounce after their own edits; it is the batched background
    commit of the live session and never runs on the editing path.
    """
    workbook, _ = await load_workbook(session, workbook_id, user, Role.editor)
    if not workbook.live_mode:
        raise HTTPException(status.HTTP_409_CONFLICT, "Live mode is off for this workbook")

    from app.routers.workbooks import _lock_workbook

    locked = await _lock_workbook(session, workbook_id)
    if data.base_rev != locked.rev:
        # Someone else saved or compacted the workbook since this client loaded it.
        # Accepting its snapshot would silently roll their changes back.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "message": "The snapshot is out of date",
                "rev": locked.rev,
                "op_rev": locked.op_rev,
            },
        )
    if data.base_op_rev < locked.op_rev:
        # The client's copy misses operations that a previous snapshot already contains.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "message": "The snapshot is behind the saved state",
                "rev": locked.rev,
                "op_rev": locked.op_rev,
            },
        )
    head: int | None
    try:
        head = await broker.head_rev(workbook_id, locked.op_rev)
    except LiveUnavailable:
        head = None
    if head is not None and data.base_op_rev > head:
        # A snapshot cannot contain operations that were never assigned.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {
                "message": "The snapshot is ahead of the journal",
                "rev": locked.rev,
                "op_rev": locked.op_rev,
            },
        )
    now = datetime.now(UTC)
    locked.snapshot = data.snapshot
    locked.op_rev = data.base_op_rev
    locked.rev += 1
    locked.saved_at = now
    locked.saved_by = user.id
    locked.updated_at = now
    last_version = await session.scalar(
        select(func.max(WorkbookVersion.created_at)).where(
            WorkbookVersion.workbook_id == workbook_id
        )
    )
    if last_version is None or now - last_version > AUTO_VERSION_INTERVAL:
        session.add(
            WorkbookVersion(
                workbook_id=workbook_id,
                rev=locked.rev,
                snapshot=data.snapshot,
                created_by=user.id,
            )
        )
    await session.execute(
        delete(WorkbookOp).where(
            WorkbookOp.workbook_id == workbook_id, WorkbookOp.rev <= data.base_op_rev
        )
    )
    await session.commit()
    with suppress(LiveUnavailable):
        await broker.ensure_floor(workbook_id, locked.op_rev)
    # Every live client adopts the new snapshot revision; otherwise its next compaction
    # would look stale although it already applied every operation of this snapshot.
    await broker.broadcast(
        workbook_id, {"type": "compacted", "rev": locked.rev, "op_rev": locked.op_rev}
    )
    return {
        "rev": locked.rev,
        "op_rev": locked.op_rev,
        "saved_at": locked.saved_at,
    }


class _Peer:
    """Websocket peer with an ordered outbox, so broadcasts never block a request."""

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self.outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self.writer: asyncio.Task[None] | None = None

    def send(self, payload: dict[str, Any]) -> None:
        # A client that cannot keep up loses intermediate state; the next snapshot and
        # catch-up on reconnect restore it.
        with suppress(asyncio.QueueFull):
            self.outbox.put_nowait(payload)

    async def run(self) -> None:
        while True:
            payload = await self.outbox.get()
            await self.websocket.send_text(json.dumps(payload, ensure_ascii=False))


async def _access(
    workbook_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[Workbook | None, Role | None]:
    """Current workbook and role of a user; used to revalidate an open socket."""
    async with SessionLocal() as session:
        workbook = await session.get(Workbook, workbook_id)
        if workbook is None:
            return None, None
        role = await workbook_role(session, workbook, user_id)
        return workbook, role


@router.websocket("/{workbook_id}/live")
async def live_socket(websocket: WebSocket, workbook_id: uuid.UUID) -> None:
    settings = get_settings()
    await websocket.accept()
    if not settings.live_enabled or not broker.available:
        await websocket.close(code=4403, reason="live mode is disabled")
        return

    token = websocket.cookies.get(settings.cookie_name)
    user_id = None
    from app.security import decode_access_token

    user_id = decode_access_token(token) if token else None
    if user_id is None:
        await websocket.close(code=4401, reason="not authenticated")
        return

    since_raw = websocket.query_params.get("since") or "0"
    try:
        since = max(0, int(since_raw))
    except ValueError:
        since = 0
    base_rev_raw = websocket.query_params.get("base_rev") or "0"
    try:
        base_rev = max(0, int(base_rev_raw))
    except ValueError:
        base_rev = 0
    client_id = websocket.query_params.get("client") or uuid.uuid4().hex

    async with SessionLocal() as session:
        user = await session.get(User, user_id)
        workbook = await session.get(Workbook, workbook_id)
        role = await workbook_role(session, workbook, user.id) if workbook and user else None
        if user is None or workbook is None or role is None:
            await websocket.close(code=4404, reason="workbook not found")
            return
        if not workbook.live_mode:
            await websocket.close(code=4409, reason="live mode is off for this workbook")
            return
        floor = await state_floor(session, workbook)
        try:
            await broker.ensure_floor(workbook_id, floor)
        except LiveUnavailable:
            await websocket.close(code=4403, reason="live mode is unavailable")
            return
        rows = await session.execute(
            select(WorkbookOp, User.name)
            .outerjoin(User, User.id == WorkbookOp.user_id)
            .where(WorkbookOp.workbook_id == workbook_id, WorkbookOp.rev > since)
            .order_by(WorkbookOp.rev)
            .limit(5001)
        )
        pending = [
            {"rev": op.rev, "op": op.op, "user": name or ""} for op, name in rows
        ]
        journal_truncated = len(pending) > 5000
        if journal_truncated:
            pending = pending[:5000]
        workbook_rev = workbook.rev
        op_rev = workbook.op_rev
        user_name = user.name
        # Viewers follow the session but must not publish operations.
        can_edit = ROLE_RANK[role] >= ROLE_RANK[Role.editor]
        # Either the client's snapshot was replaced (rev changed) or operations it missed
        # were already compacted (since < op_rev): it cannot catch up from the journal and
        # must reload the snapshot instead of advancing its own revision.
        reload_needed = journal_truncated or needs_reload(
            base_rev, since, workbook_rev, op_rev
        )

    peer = _Peer(websocket)
    peer.writer = asyncio.create_task(peer.run())
    def close_socket() -> None:
        asyncio.create_task(websocket.close(code=4403, reason="access revoked"))

    peer_info: dict[str, Any] = {
        "name": user_name,
        "send": peer.send,
        "user_id": user_id,
        "role": role,
        "can_edit": can_edit,
        "close": close_socket,
    }
    broker.join(workbook_id, client_id, peer_info)

    async def revalidate() -> None:
        """Close a socket whose user lost access; bound the leak to the check interval."""
        while True:
            await asyncio.sleep(max(settings.live_auth_recheck_s, 2))
            workbook_now, role_now = await _access(workbook_id, user_id)
            if workbook_now is None or not workbook_now.live_mode or role_now is None:
                peer_info["role"] = None
                broker.leave(workbook_id, client_id)
                peer.send({"type": "access-revoked", "message": "Доступ к книге отозван"})
                with suppress(Exception):
                    await websocket.close(code=4403, reason="access revoked")
                return
            peer_info["can_edit"] = ROLE_RANK[role_now] >= ROLE_RANK[Role.editor]

    revalidate_task = asyncio.create_task(revalidate())
    try:
        peer.send(
            {
                "type": "state",
                "rev": workbook_rev,
                "op_rev": op_rev,
                "reload": reload_needed,
                "ops": [] if reload_needed else pending,
                "users": broker.peers(workbook_id),
                "client_id": client_id,
            }
        )
        await broker.broadcast(
            workbook_id,
            {"type": "presence", "users": broker.peers(workbook_id)},
            exclude=client_id,
        )
        while True:
            raw = await websocket.receive_text()
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = message.get("type")
            if kind == "ping":
                peer.send({"type": "pong", "at": message.get("at")})
            elif kind == "ops":
                # Re-check on every batch: a cached role must not outlive a revocation.
                workbook_now, role_now = await _access(workbook_id, user_id)
                if workbook_now is None or not workbook_now.live_mode or role_now is None:
                    peer_info["role"] = None
                    peer.send({"type": "access-revoked", "message": "Доступ к книге отозван"})
                    with suppress(Exception):
                        await websocket.close(code=4403, reason="access revoked")
                    break
                if ROLE_RANK[role_now] < ROLE_RANK[Role.editor]:
                    peer_info["can_edit"] = False
                    peer.send({"type": "error", "message": "Недостаточно прав для правки книги"})
                    continue
                peer_info["can_edit"] = True
                try:
                    ops = validate_ops(message.get("ops"))
                except ValueError as exc:
                    peer.send({"type": "error", "message": str(exc)})
                    continue
                sent = []
                for op in ops:
                    try:
                        rev = await broker.next_rev(workbook_id, floor)
                    except LiveUnavailable:
                        peer.send({"type": "error", "message": "live mode is unavailable"})
                        break
                    floor = max(floor, rev)
                    stored = {**op, "client_id": client_id}
                    broker.enqueue(workbook_id, rev, user_id, stored)
                    sent.append({"rev": rev, "op": stored})
                if sent:
                    await broker.broadcast(
                        workbook_id,
                        {
                            "type": "ops",
                            "ops": sent,
                            "user": user_name,
                            "user_id": str(user_id),
                            "client_id": client_id,
                        },
                    )
            elif kind == "state-ack":
                # The client compacted its snapshot through the REST endpoint.
                pass
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        revalidate_task.cancel()
        with suppress(asyncio.CancelledError):
            await revalidate_task
        broker.leave(workbook_id, client_id)
        if peer.writer is not None:
            peer.writer.cancel()
            with suppress(asyncio.CancelledError):
                await peer.writer
        await broker.broadcast(
            workbook_id, {"type": "presence", "users": broker.peers(workbook_id)}
        )
        with suppress(Exception):
            await websocket.close()
