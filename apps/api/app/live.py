"""Realtime collaboration for workbooks: websocket rooms, Redis fan-out, batched journal.

Design:

- A client that enables live mode opens /api/workbooks/{id}/live. Every local Univer
  mutation is sent as an operation; the server assigns a monotonically increasing
  "rev" (Redis INCR), broadcasts it to the other clients in the room and queues it
  for storage.
- Operations reach PostgreSQL in the background: the flusher drains the queue every
  live_flush_ms and writes one multi-row INSERT per batch, so a save never blocks an
  edit.
- Clients compact the journal on their own schedule (debounced, off the UI path): they
  send their snapshot with the highest operation revision they applied, the server stores
  it and drops the operations it contains. Loading a workbook therefore needs only the
  snapshot plus the few operations that are newer.

Redis keeps the revision counter and carries broadcasts between uvicorn workers. When the
server cannot reach Redis live mode is reported as unavailable and the classic explicit
save keeps working.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from contextlib import suppress
from typing import Any

from app.config import get_settings
from app.db import SessionLocal
from app.models import Workbook, WorkbookOp

log = logging.getLogger(__name__)

CHANNEL = "thule:live:channel:{workbook_id}"
REV_KEY = "thule:live:rev:{workbook_id}"
MAX_OPS_PER_MESSAGE = 200
MAX_PARAM_BYTES = 512 * 1024

# Atomic "at least N": returns the counter value after the operation.
_ENSURE_FLOOR = """
local v = redis.call('GET', KEYS[1])
if (not v) or tonumber(v) < tonumber(ARGV[1]) then
  redis.call('SET', KEYS[1], ARGV[1])
  return tonumber(ARGV[1])
end
return tonumber(v)
"""


class LiveUnavailable(RuntimeError):
    """Live mode is turned off or Redis cannot be reached."""


class LiveBroker:
    def __init__(self) -> None:
        self.redis: Any = None
        self.available = False
        # workbook id -> peers of this process. Operations are fanned out through Redis,
        # so peers on other workers still receive them.
        self.rooms: dict[uuid.UUID, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.queue: asyncio.Queue[tuple[uuid.UUID, int, uuid.UUID | None, dict[str, Any]]] = (
            asyncio.Queue()
        )
        self._tasks: list[asyncio.Task[None]] = []

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        settings = get_settings()
        if not settings.live_enabled:
            log.info("live mode is disabled by configuration")
            return
        try:
            import redis.asyncio as aioredis

            self.redis = aioredis.from_url(
                settings.redis_url, decode_responses=True, socket_connect_timeout=3
            )
            await self.redis.ping()
        except Exception as exc:  # pragma: no cover - depends on the environment
            log.warning("live mode unavailable, Redis is not reachable: %s", exc)
            self.redis = None
            self.available = False
            return
        self.available = True
        self._tasks = [
            asyncio.create_task(self._flush_loop(), name="live-flush"),
            asyncio.create_task(self._listen_loop(), name="live-listen"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        # Do not lose operations that are still in the queue.
        with suppress(Exception):
            await self._flush_once()
        if self.redis is not None:
            with suppress(Exception):
                await self.redis.aclose()
        self.redis = None
        self.available = False

    # ------------------------------------------------------------------ revisions

    async def ensure_floor(self, workbook_id: uuid.UUID, floor: int) -> int:
        if self.redis is None:
            raise LiveUnavailable("Live mode is not available")
        key = REV_KEY.format(workbook_id=workbook_id)
        value = await self.redis.eval(_ENSURE_FLOOR, 1, key, floor)
        return int(value)

    async def next_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        await self.ensure_floor(workbook_id, floor)
        key = REV_KEY.format(workbook_id=workbook_id)
        return int(await self.redis.incr(key))

    async def head_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        return await self.ensure_floor(workbook_id, floor)

    # ------------------------------------------------------------------ rooms

    def join(self, workbook_id: uuid.UUID, peer_id: str, peer: dict[str, Any]) -> None:
        self.rooms[workbook_id][peer_id] = peer

    def leave(self, workbook_id: uuid.UUID, peer_id: str) -> None:
        room = self.rooms.get(workbook_id)
        if not room:
            return
        room.pop(peer_id, None)
        if not room:
            self.rooms.pop(workbook_id, None)

    def peers(self, workbook_id: uuid.UUID) -> list[str]:
        names = [p.get("name") or "?" for p in self.rooms.get(workbook_id, {}).values()]
        return sorted(set(names))

    async def broadcast(
        self, workbook_id: uuid.UUID, payload: dict[str, Any], *, exclude: str | None = None
    ) -> None:
        """Send to every worker; local listeners deliver to websockets."""
        if self.redis is not None:
            message = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            with suppress(Exception):
                await self.redis.publish(CHANNEL.format(workbook_id=workbook_id), message)
            # The local subscriber delivers the message back to this worker, so a direct
            # call here would duplicate every operation for its own clients.
            return
        self.deliver(workbook_id, payload, exclude=exclude)

    def deliver(
        self, workbook_id: uuid.UUID, payload: dict[str, Any], *, exclude: str | None = None
    ) -> None:
        dead: list[str] = []
        for peer_id, peer in list(self.rooms.get(workbook_id, {}).items()):
            if peer_id == exclude or peer.get("role") is None:
                continue
            try:
                peer["send"](payload)
            except Exception:  # pragma: no cover - socket already gone
                dead.append(peer_id)
        for peer_id in dead:
            self.leave(workbook_id, peer_id)

    async def _listen_loop(self) -> None:
        assert self.redis is not None
        pubsub = self.redis.pubsub()
        await pubsub.psubscribe(CHANNEL.format(workbook_id="*"))
        try:
            async for message in pubsub.listen():
                if message.get("type") != "pmessage":
                    continue
                channel = str(message.get("channel", ""))
                try:
                    workbook_id = uuid.UUID(channel.rsplit(":", 1)[-1])
                    payload = json.loads(message.get("data") or "{}")
                except (ValueError, json.JSONDecodeError):
                    continue
                self.deliver(workbook_id, payload)
        finally:
            with suppress(Exception):
                await pubsub.aclose()

    # ------------------------------------------------------------------ journal

    def enqueue(
        self, workbook_id: uuid.UUID, rev: int, user_id: uuid.UUID | None, op: dict[str, Any]
    ) -> None:
        self.queue.put_nowait((workbook_id, rev, user_id, op))

    async def _flush_loop(self) -> None:
        settings = get_settings()
        interval = max(settings.live_flush_ms, 50) / 1000
        while True:
            try:
                await asyncio.sleep(interval)
                await self._flush_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - logged, the loop keeps going
                log.exception("live journal flush failed")

    async def _flush_once(self) -> None:
        batch: list[tuple[uuid.UUID, int, uuid.UUID | None, dict[str, Any]]] = []
        while len(batch) < 1000:
            try:
                batch.append(self.queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if not batch:
            return
        batch.sort(key=lambda item: (str(item[0]), item[1]))
        rows = [
            {"workbook_id": wb, "rev": rev, "user_id": uid, "op": op}
            for wb, rev, uid, op in batch
        ]
        try:
            from sqlalchemy.dialects.postgresql import insert

            async with SessionLocal() as session:
                await session.execute(
                    insert(WorkbookOp).on_conflict_do_nothing(
                        index_elements=["workbook_id", "rev"]
                    ),
                    rows,
                )
                await session.commit()
        except Exception:
            # The websocket already delivered them; the journal must not lose them.
            for item in batch:
                self.queue.put_nowait(item)
            raise
        log.debug("flushed %s live operations", len(batch))


broker = LiveBroker()


async def max_op_rev(session: Any, workbook_id: uuid.UUID) -> int:
    from sqlalchemy import func, select

    value = await session.scalar(
        select(func.max(WorkbookOp.rev)).where(WorkbookOp.workbook_id == workbook_id)
    )
    return int(value or 0)


async def state_floor(session: Any, workbook: Workbook) -> int:
    """Highest operation revision this workbook knows about (snapshot or journal)."""
    return max(workbook.op_rev, await max_op_rev(session, workbook.id))


def needs_reload(base_rev: int, since: int, workbook_rev: int, op_rev: int) -> bool:
    """Whether a client must reload the snapshot instead of catching up from the journal.

    True when the snapshot was replaced (its revision changed) or when operations the
    client missed were already compacted, so the journal no longer contains them.
    """
    return base_rev != workbook_rev or since < op_rev


def validate_ops(raw: Any) -> list[dict[str, Any]]:
    """Check a batch from a client before it is assigned revisions and stored."""
    if not isinstance(raw, list) or not raw or len(raw) > MAX_OPS_PER_MESSAGE:
        raise ValueError("ops must be a non-empty list")
    result: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("operation must be an object")
        op_id = item.get("id")
        params = item.get("params")
        if not isinstance(op_id, str) or not op_id or len(op_id) > 120:
            raise ValueError("operation id is invalid")
        if params is not None and not isinstance(params, dict):
            raise ValueError("operation params must be an object")
        if len(json.dumps(item, ensure_ascii=False).encode("utf-8")) > MAX_PARAM_BYTES:
            raise ValueError("operation is too large")
        result.append({"id": op_id, "params": params or {}})
    return result
