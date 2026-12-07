import asyncio
import json
import os
import uuid

import asyncpg
import httpx
import pytest

from app.config import get_settings
from app.live import LiveBroker, _Transport, broker, needs_reload, validate_ops
from app.models import Role, WorkbookOp
from app.routers.live import _access
from tests.conftest import RAW_DSN, personal_workspace, register


def test_validate_ops() -> None:
    assert validate_ops([{"id": "sheet.mutation.set-range-values", "params": {"unitId": "u"}}]) == [
        {"id": "sheet.mutation.set-range-values", "params": {"unitId": "u"}}
    ]
    with pytest.raises(ValueError):
        validate_ops([])
    with pytest.raises(ValueError):
        validate_ops("nope")
    with pytest.raises(ValueError):
        validate_ops([{"params": {}}])
    with pytest.raises(ValueError):
        validate_ops([{"id": "x", "params": "not-an-object"}])
    # Structural rows are allowed: the client defers them to the server order and
    # carries stable row ids in params.__live.
    structural = validate_ops(
        [
            {
                "id": "sheet.mutation.insert-row",
                "params": {"range": {"startRow": 0, "endRow": 0}, "__live": {"kind": "insert"}},
            }
        ]
    )
    assert structural[0]["id"] == "sheet.mutation.insert-row"


async def test_journal_flushes_in_one_batch(client: httpx.AsyncClient) -> None:
    await register(client, "journal@example.com")
    workspace = await personal_workspace(client)
    workbook = (
        await client.post(
            "/api/workbooks", json={"workspace_id": workspace, "title": "Journal"}
        )
    ).json()
    workbook_id = uuid.UUID(workbook["id"])

    broker.enqueue(workbook_id, 1, None, {"id": "a", "params": {}})
    broker.enqueue(workbook_id, 2, None, {"id": "b", "params": {}})
    await broker._flush_once()

    conn = await asyncpg.connect(RAW_DSN)
    rows = await conn.fetch(
        "SELECT rev, op FROM workbook_ops WHERE workbook_id = $1 ORDER BY rev", workbook_id
    )
    await conn.close()
    # asyncpg returns JSONB columns as text.
    assert [(row["rev"], json.loads(row["op"])["id"]) for row in rows] == [(1, "a"), (2, "b")]


def test_workbook_op_model_names() -> None:
    assert WorkbookOp.__tablename__ == "workbook_ops"

@pytest.mark.parametrize(
    ("base_rev", "since", "workbook_rev", "op_rev", "expected"),
    [
        (3, 7, 3, 7, False),
        (2, 7, 3, 7, True),  # snapshot was replaced
        (3, 6, 3, 7, True),  # missed operations were compacted
        (3, 8, 3, 7, False),  # ahead with local operations
    ],
)
def test_needs_reload(
    base_rev: int, since: int, workbook_rev: int, op_rev: int, expected: bool
) -> None:
    assert needs_reload(base_rev, since, workbook_rev, op_rev) is expected


async def test_live_state_rejects_a_stale_snapshot(client: httpx.AsyncClient) -> None:
    await register(client, "stale@example.com")
    workspace = await personal_workspace(client)
    workbook = (
        await client.post(
            "/api/workbooks", json={"workspace_id": workspace, "title": "Stale"}
        )
    ).json()
    workbook_id = workbook["id"]
    conn = await asyncpg.connect(RAW_DSN)
    await conn.execute(
        "UPDATE workbooks SET live_mode = true WHERE id = $1::uuid", workbook_id
    )
    await conn.close()

    url = f"/api/workbooks/{workbook_id}/live-state"
    first = await client.post(
        url,
        json={"base_rev": workbook["rev"], "base_op_rev": 0, "snapshot": workbook["snapshot"]},
    )
    assert first.status_code == 200, first.text
    new_rev = first.json()["rev"]
    assert new_rev == workbook["rev"] + 1

    stale = await client.post(
        url,
        json={"base_rev": workbook["rev"], "base_op_rev": 0, "snapshot": workbook["snapshot"]},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["rev"] == new_rev

    current = await client.post(
        url,
        json={"base_rev": new_rev, "base_op_rev": 0, "snapshot": workbook["snapshot"]},
    )
    assert current.status_code == 200, current.text


async def test_access_is_rechecked_against_membership(client: httpx.AsyncClient) -> None:
    # Register the editor first: each registration replaces the session cookie.
    editor = (
        await client.post(
            "/api/auth/register",
            json={"email": "editor2@example.com", "name": "Editor", "password": "password123"},
        )
    ).json()
    await register(client, "owner2@example.com")
    workspace = (
        await client.post("/api/workspaces", json={"name": "Shared access"})
    ).json()["id"]
    workbook = (
        await client.post(
            "/api/workbooks", json={"workspace_id": workspace, "title": "Access"}
        )
    ).json()

    added = await client.put(
        f"/api/workspaces/{workspace}/members",
        json={"email": "editor2@example.com", "role": "editor"},
    )
    assert added.status_code == 200, added.text

    found, role = await _access(uuid.UUID(workbook["id"]), uuid.UUID(editor["id"]))
    assert found is not None and role is not None and role.value == "editor"

    removed = await client.delete(f"/api/workspaces/{workspace}/members/{editor['id']}")
    assert removed.status_code == 204

    found, role = await _access(uuid.UUID(workbook["id"]), uuid.UUID(editor["id"]))
    assert found is not None and role is None

class RecordingTransport(_Transport):
    name = "recording"

    def __init__(self, live: LiveBroker) -> None:
        super().__init__(live)
        self.available = True
        self.payloads: list[dict] = []

    async def publish_revoke(self, payload: dict) -> None:
        self.payloads.append(payload)


async def test_revoke_is_published_to_the_other_workers() -> None:
    live = LiveBroker()
    transport = RecordingTransport(live)
    live._transport = transport
    workbook_id = uuid.uuid4()
    user_id = uuid.uuid4()
    closed: list[str] = []
    live.join(
        workbook_id,
        "target",
        {
            "name": "Target",
            "user_id": user_id,
            "role": Role.editor,
            "send": lambda payload: None,
            "close": lambda: closed.append("target"),
        },
    )

    assert await live.revoke([workbook_id], user_id, "revoked") == 1
    assert closed == ["target"]
    assert transport.payloads == [
        {
            "kind": "user",
            "workbook_ids": [str(workbook_id)],
            "user_id": str(user_id),
            "reason": "revoked",
        }
    ]

    assert await live.close_workbooks([workbook_id], "deleted") == 0
    assert transport.payloads[-1] == {
        "kind": "workbooks",
        "workbook_ids": [str(workbook_id)],
        "reason": "deleted",
    }


async def test_broker_revoke_closes_only_that_user() -> None:
    live = LiveBroker()
    workbook_id = uuid.uuid4()
    user_id = uuid.uuid4()
    other_id = uuid.uuid4()
    events: list[dict] = []
    closed: list[str] = []
    live.join(
        workbook_id,
        "target",
        {
            "name": "Target",
            "user_id": user_id,
            "role": Role.editor,
            "send": events.append,
            "close": lambda: closed.append("target"),
        },
    )
    live.join(
        workbook_id,
        "other",
        {
            "name": "Other",
            "user_id": other_id,
            "role": Role.editor,
            "send": events.append,
            "close": lambda: closed.append("other"),
        },
    )

    assert await live.revoke([workbook_id], user_id, "revoked") == 1
    assert closed == ["target"]
    assert any(event["type"] == "access-revoked" for event in events)
    assert "target" not in live.rooms.get(workbook_id, {})
    assert "other" in live.rooms.get(workbook_id, {})


async def test_compaction_rejects_missing_operations(client: httpx.AsyncClient) -> None:
    await register(client, "gap@example.com")
    workspace = await personal_workspace(client)
    workbook = (
        await client.post(
            "/api/workbooks", json={"workspace_id": workspace, "title": "Gap"}
        )
    ).json()
    workbook_id = workbook["id"]
    conn = await asyncpg.connect(RAW_DSN)
    await conn.execute(
        "UPDATE workbooks SET live_mode = true, op_rev = 5 WHERE id = $1::uuid",
        workbook_id,
    )
    await conn.close()

    response = await client.post(
        f"/api/workbooks/{workbook_id}/live-state",
        json={
            "base_rev": workbook["rev"],
            "base_op_rev": 4,
            "snapshot": workbook["snapshot"],
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["op_rev"] == 5


async def test_removing_a_member_closes_their_live_session(
    client: httpx.AsyncClient,
) -> None:
    editor = (
        await client.post(
            "/api/auth/register",
            json={"email": "revoked@example.com", "name": "Revoked", "password": "password123"},
        )
    ).json()
    await register(client, "revoker@example.com")
    workspace = (
        await client.post("/api/workspaces", json={"name": "Revocation"})
    ).json()["id"]
    workbook = (
        await client.post(
            "/api/workbooks", json={"workspace_id": workspace, "title": "Live"}
        )
    ).json()
    assert (
        await client.put(
            f"/api/workspaces/{workspace}/members",
            json={"email": "revoked@example.com", "role": "editor"},
        )
    ).status_code == 200

    workbook_id = uuid.UUID(workbook["id"])
    user_id = uuid.UUID(editor["id"])
    closed: list[str] = []
    broker.join(
        workbook_id,
        "live-peer",
        {
            "name": "Revoked",
            "user_id": user_id,
            "role": Role.editor,
            "send": lambda payload: None,
            "close": lambda: closed.append("peer"),
        },
    )
    try:
        removed = await client.delete(
            f"/api/workspaces/{workspace}/members/{editor['id']}"
        )
        assert removed.status_code == 204
        assert closed == ["peer"]
        assert "live-peer" not in broker.rooms.get(workbook_id, {})
    finally:
        broker.leave(workbook_id, "live-peer")

REDIS_URL = os.environ.get("THULE_TEST_REDIS_URL")


@pytest.mark.skipif(not REDIS_URL, reason="THULE_TEST_REDIS_URL is not configured")
async def test_redis_revoke_reaches_another_worker() -> None:
    assert REDIS_URL is not None
    settings = get_settings()
    previous = settings.live_enabled
    settings.live_enabled = True
    first = LiveBroker()
    second = LiveBroker()
    try:
        await first.configure("redis", REDIS_URL)
        await second.configure("redis", REDIS_URL)
        # Wait for both pub/sub listeners to subscribe.
        await asyncio.sleep(0.2)
        workbook_id = uuid.uuid4()
        user_id = uuid.uuid4()
        closed: list[str] = []
        second.join(
            workbook_id,
            "remote-peer",
            {
                "name": "Remote",
                "user_id": user_id,
                "role": Role.editor,
                "send": lambda payload: None,
                "close": lambda: closed.append("remote-peer"),
            },
        )

        await first.revoke([workbook_id], user_id, "revoked")
        for _ in range(40):
            if closed:
                break
            await asyncio.sleep(0.05)
        assert closed == ["remote-peer"]
        assert "remote-peer" not in second.rooms.get(workbook_id, {})
    finally:
        await first.stop()
        await second.stop()
        settings.live_enabled = previous
