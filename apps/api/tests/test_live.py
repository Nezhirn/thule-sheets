import json
import uuid

import asyncpg
import httpx
import pytest

from app.live import broker, needs_reload, validate_ops
from app.models import WorkbookOp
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
