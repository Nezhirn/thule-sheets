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
from app.live import LiveUnavailable, broker, state_floor, validate_ops
from app.models import ROLE_RANK, Role, User, Workbook, WorkbookOp, WorkbookVersion

router = APIRouter(prefix="/workbooks", tags=["live"])

AUTO_VERSION_INTERVAL = timedelta(minutes=30)


class LiveToggle(BaseModel):
    enabled: bool


class LiveStateIn(BaseModel):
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
    if data.base_op_rev < locked.op_rev:
        # The client's copy misses operations that a previous snapshot already contains.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"message": "The snapshot is behind the saved state", "op_rev": locked.op_rev},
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
            .limit(5000)
        )
        pending = [
            {"rev": op.rev, "op": op.op, "user": name or ""} for op, name in rows
        ]
        workbook_rev = workbook.rev
        op_rev = workbook.op_rev
        user_name = user.name
        # Viewers follow the session but must not publish operations.
        can_edit = ROLE_RANK[role] >= ROLE_RANK[Role.editor]

    peer = _Peer(websocket)
    peer.writer = asyncio.create_task(peer.run())
    broker.join(workbook_id, client_id, {"name": user_name, "send": peer.send})
    try:
        peer.send(
            {
                "type": "state",
                "rev": workbook_rev,
                "op_rev": max(op_rev, since),
                "ops": pending,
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
                if not can_edit:
                    peer.send({"type": "error", "message": "Недостаточно прав для правки книги"})
                    continue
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
                    broker.enqueue(workbook_id, rev, user_id, op)
                    sent.append({"rev": rev, "op": op})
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
    except WebSocketDisconnect:
        pass
    finally:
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
