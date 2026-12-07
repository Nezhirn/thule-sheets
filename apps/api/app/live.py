"""Realtime collaboration for workbooks: websocket rooms and a pluggable transport.

Design:

- A client that enables live mode opens /api/workbooks/{id}/live. Every local Univer
  mutation is sent as an operation; the server assigns a monotonically increasing
  revision, broadcasts it to the other clients in the room and queues it for storage.
- Two transports are available. The in-process transport keeps revisions in memory and
  delivers operations directly, so live mode works without any external service on a
  single uvicorn worker. The Redis transport keeps revisions in Redis and publishes over
  pub/sub, which is required when several workers serve the same workbook.
- Operations reach PostgreSQL in the background: the flusher drains the queue every
  live_flush_ms and writes one multi-row INSERT per batch, so a save never blocks an
  edit.
- Clients compact the journal on their own schedule (debounced, off the UI path): they
  send their snapshot with the highest operation revision they applied, the server stores
  it and drops the operations it contains.

The backend is chosen at install time (/install) and stored in app_settings; the
THULE_LIVE_BACKEND/THULE_REDIS_URL environment variables are the fallback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from contextlib import suppress
from typing import Any

from app.config import get_settings
from app.db import SessionLocal
from app.models import Workbook, WorkbookOp

log = logging.getLogger(__name__)

CHANNEL = "thule:live:channel:{workbook_id}"
REVOKE_CHANNEL = "thule:live:revoke"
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
    """Live mode is turned off or its transport cannot be reached."""


class _Transport:
    name = "none"

    def __init__(self, broker: LiveBroker) -> None:
        self.broker = broker
        self.available = False

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def ensure_floor(self, workbook_id: uuid.UUID, floor: int) -> int:
        raise LiveUnavailable("Live mode is not available")

    async def next_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        raise LiveUnavailable("Live mode is not available")

    async def head_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        raise LiveUnavailable("Live mode is not available")

    async def publish(self, workbook_id: uuid.UUID, payload: dict[str, Any]) -> None:
        self.broker.deliver(workbook_id, payload)

    async def publish_revoke(self, payload: dict[str, Any]) -> None:
        """Broadcast an access change to the other workers (Redis only)."""


class _MemoryTransport(_Transport):
    """Single-process transport: counters and fan-out live in this process."""

    name = "memory"

    def __init__(self, broker: LiveBroker) -> None:
        super().__init__(broker)
        self.counters: dict[uuid.UUID, int] = {}

    async def start(self) -> None:
        self.available = True

    async def stop(self) -> None:
        self.available = False
        self.counters.clear()

    async def ensure_floor(self, workbook_id: uuid.UUID, floor: int) -> int:
        if not self.available:
            raise LiveUnavailable("Live mode is not available")
        current = max(self.counters.get(workbook_id, 0), floor)
        self.counters[workbook_id] = current
        return current

    async def next_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        current = await self.ensure_floor(workbook_id, floor)
        self.counters[workbook_id] = current + 1
        return current + 1

    async def head_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        return await self.ensure_floor(workbook_id, floor)

    async def publish(self, workbook_id: uuid.UUID, payload: dict[str, Any]) -> None:
        self.broker.deliver(workbook_id, payload)


class _RedisTransport(_Transport):
    """Multi-worker transport: Redis INCR for revisions and pub/sub for fan-out."""

    name = "redis"

    def __init__(self, broker: LiveBroker, url: str) -> None:
        super().__init__(broker)
        self.url = url
        self.client: Any = None
        self.listener: asyncio.Task[None] | None = None

    async def start(self) -> None:
        try:
            import redis.asyncio as aioredis

            self.client = aioredis.from_url(
                self.url, decode_responses=True, socket_connect_timeout=3
            )
            await self.client.ping()
        except Exception as exc:
            await self.stop()
            raise LiveUnavailable(f"Redis is not reachable: {exc}") from exc
        self.available = True
        self.listener = asyncio.create_task(self._listen(), name="live-redis-listen")

    async def stop(self) -> None:
        self.available = False
        if self.listener is not None:
            self.listener.cancel()
            with suppress(asyncio.CancelledError):
                await self.listener
            self.listener = None
        if self.client is not None:
            with suppress(Exception):
                await self.client.aclose()
            self.client = None

    async def ensure_floor(self, workbook_id: uuid.UUID, floor: int) -> int:
        if self.client is None or not self.available:
            raise LiveUnavailable("Live mode is not available")
        key = REV_KEY.format(workbook_id=workbook_id)
        value = await self.client.eval(_ENSURE_FLOOR, 1, key, floor)
        return int(value)

    async def next_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        await self.ensure_floor(workbook_id, floor)
        if self.client is None:
            raise LiveUnavailable("Live mode is not available")
        return int(await self.client.incr(REV_KEY.format(workbook_id=workbook_id)))

    async def head_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        return await self.ensure_floor(workbook_id, floor)

    async def publish(self, workbook_id: uuid.UUID, payload: dict[str, Any]) -> None:
        if self.client is None or not self.available:
            self.broker.deliver(workbook_id, payload)
            return
        message = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with suppress(Exception):
            await self.client.publish(CHANNEL.format(workbook_id=workbook_id), message)

    async def publish_revoke(self, payload: dict[str, Any]) -> None:
        if self.client is None or not self.available:
            return
        message = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with suppress(Exception):
            await self.client.publish(REVOKE_CHANNEL, message)

    async def _listen(self) -> None:
        assert self.client is not None
        pubsub = self.client.pubsub()
        await pubsub.psubscribe(CHANNEL.format(workbook_id="*"))
        await pubsub.subscribe(REVOKE_CHANNEL)
        try:
            async for message in pubsub.listen():
                channel = str(message.get("channel", ""))
                kind = message.get("type")
                if kind == "pmessage":
                    try:
                        workbook_id = uuid.UUID(channel.rsplit(":", 1)[-1])
                        payload = json.loads(message.get("data") or "{}")
                    except (ValueError, json.JSONDecodeError, TypeError):
                        continue
                    self.broker.deliver(workbook_id, payload)
                elif kind == "message" and channel == REVOKE_CHANNEL:
                    try:
                        payload = json.loads(message.get("data") or "{}")
                    except (json.JSONDecodeError, TypeError):
                        continue
                    self.broker.apply_revoke(payload)
        finally:
            with suppress(Exception):
                await pubsub.aclose()


class LiveBroker:
    def __init__(self) -> None:
        self._transport: _Transport | None = None
        # workbook id -> peers of this process; Redis fans the same operations to the
        # peers of every other worker.
        self.rooms: dict[uuid.UUID, dict[str, dict[str, Any]]] = defaultdict(dict)
        self.queue: asyncio.Queue[tuple[uuid.UUID, int, uuid.UUID | None, dict[str, Any]]] = (
            asyncio.Queue()
        )
        self._flush_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ lifecycle

    @property
    def available(self) -> bool:
        return self._transport is not None and self._transport.available

    @property
    def backend(self) -> str | None:
        return self._transport.name if self._transport is not None else None

    async def start(self) -> None:
        settings = get_settings()
        if not settings.live_enabled:
            log.info("live mode is disabled by configuration")
            return
        from app.instance import live_config

        backend, redis_url = await live_config()
        try:
            effective = await self.configure(backend, redis_url)
            log.info("live mode uses the %s backend", effective)
        except LiveUnavailable as exc:
            log.warning("live mode unavailable: %s", exc)

    async def configure(self, backend: str, redis_url: str | None = None) -> str:
        """Switch transport at runtime; returns the effective backend name."""
        await self._stop_transport()
        self.close_peers()
        settings = get_settings()
        if not settings.live_enabled:
            return "off"

        url = redis_url or settings.redis_url
        if backend == "auto":
            try:
                transport: _Transport = _RedisTransport(self, url)
                await transport.start()
            except LiveUnavailable as exc:
                log.warning("%s; using the in-process live backend", exc)
                transport = _MemoryTransport(self)
                await transport.start()
        elif backend == "redis":
            transport = _RedisTransport(self, url)
            await transport.start()
        elif backend == "memory":
            transport = _MemoryTransport(self)
            await transport.start()
        else:
            raise LiveUnavailable(f"Unknown live backend {backend!r}")

        self._transport = transport
        self._ensure_flush_task()
        return transport.name

    async def stop(self) -> None:
        if self._flush_task is not None:
            self._flush_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._flush_task
            self._flush_task = None
        # Do not lose operations that are still in the queue.
        with suppress(Exception):
            await self._flush_once()
        await self._stop_transport()

    async def _stop_transport(self) -> None:
        if self._transport is not None:
            await self._transport.stop()
            self._transport = None

    def close_peers(self) -> None:
        """Drop live sessions when the transport is reconfigured."""
        for room in list(self.rooms.values()):
            for peer in list(room.values()):
                with suppress(Exception):
                    peer["send"]({"type": "live-off", "message": "Live-режим перенастроен"})
        self.rooms.clear()

    # ------------------------------------------------------------------ revisions

    async def ensure_floor(self, workbook_id: uuid.UUID, floor: int) -> int:
        if self._transport is None:
            raise LiveUnavailable("Live mode is not available")
        return await self._transport.ensure_floor(workbook_id, floor)

    async def next_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        if self._transport is None:
            raise LiveUnavailable("Live mode is not available")
        return await self._transport.next_rev(workbook_id, floor)

    async def head_rev(self, workbook_id: uuid.UUID, floor: int) -> int:
        if self._transport is None:
            raise LiveUnavailable("Live mode is not available")
        return await self._transport.head_rev(workbook_id, floor)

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

    def _drop_peer(
        self,
        workbook_id: uuid.UUID,
        peer_id: str,
        peer: dict[str, Any],
        payload: dict[str, Any],
    ) -> None:
        peer["role"] = None
        with suppress(Exception):
            peer["send"](payload)
        close = peer.get("close")
        if close is not None:
            with suppress(Exception):
                close()
        self.leave(workbook_id, peer_id)

    def _revoke_local(
        self, workbook_ids: Iterable[uuid.UUID], user_id: uuid.UUID, reason: str
    ) -> int:
        closed = 0
        for workbook_id in workbook_ids:
            for peer_id, peer in list(self.rooms.get(workbook_id, {}).items()):
                if peer.get("user_id") == user_id:
                    self._drop_peer(
                        workbook_id,
                        peer_id,
                        peer,
                        {"type": "access-revoked", "message": reason},
                    )
                    closed += 1
        return closed

    def _close_workbooks_local(self, workbook_ids: Iterable[uuid.UUID], reason: str) -> int:
        closed = 0
        for workbook_id in workbook_ids:
            for peer_id, peer in list(self.rooms.get(workbook_id, {}).items()):
                self._drop_peer(
                    workbook_id, peer_id, peer, {"type": "live-off", "message": reason}
                )
                closed += 1
        return closed

    async def revoke(
        self, workbook_ids: Iterable[uuid.UUID], user_id: uuid.UUID, reason: str
    ) -> int:
        """Close the user's live sessions on every worker (workspace/share removal)."""
        ids = list(workbook_ids)
        closed = self._revoke_local(ids, user_id, reason)
        if self._transport is not None:
            with suppress(Exception):
                await self._transport.publish_revoke(
                    {
                        "kind": "user",
                        "workbook_ids": [str(item) for item in ids],
                        "user_id": str(user_id),
                        "reason": reason,
                    }
                )
        return closed

    async def close_workbooks(self, workbook_ids: Iterable[uuid.UUID], reason: str) -> int:
        """Close every live session of deleted workbooks on every worker."""
        ids = list(workbook_ids)
        closed = self._close_workbooks_local(ids, reason)
        if self._transport is not None:
            with suppress(Exception):
                await self._transport.publish_revoke(
                    {
                        "kind": "workbooks",
                        "workbook_ids": [str(item) for item in ids],
                        "reason": reason,
                    }
                )
        return closed

    def apply_revoke(self, payload: dict[str, Any]) -> int:
        """Apply a revocation published by another worker."""
        try:
            ids = [uuid.UUID(str(item)) for item in payload.get("workbook_ids", [])]
        except (ValueError, TypeError):
            return 0
        reason = str(payload.get("reason") or "Доступ отозван")
        if payload.get("kind") == "user":
            try:
                user_id = uuid.UUID(str(payload.get("user_id")))
            except (ValueError, TypeError):
                return 0
            return self._revoke_local(ids, user_id, reason)
        if payload.get("kind") == "workbooks":
            return self._close_workbooks_local(ids, reason)
        return 0

    def peers(self, workbook_id: uuid.UUID) -> list[str]:
        names = [p.get("name") or "?" for p in self.rooms.get(workbook_id, {}).values()]
        return sorted(set(names))

    async def broadcast(
        self, workbook_id: uuid.UUID, payload: dict[str, Any], *, exclude: str | None = None
    ) -> None:
        """Send through the transport; the in-process transport delivers locally."""
        if self._transport is not None and self._transport.available:
            await self._transport.publish(workbook_id, payload)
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

    # ------------------------------------------------------------------ journal

    def enqueue(
        self, workbook_id: uuid.UUID, rev: int, user_id: uuid.UUID | None, op: dict[str, Any]
    ) -> None:
        self.queue.put_nowait((workbook_id, rev, user_id, op))

    def _ensure_flush_task(self) -> None:
        if self._flush_task is None or self._flush_task.done():
            self._flush_task = asyncio.create_task(self._flush_loop(), name="live-flush")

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
