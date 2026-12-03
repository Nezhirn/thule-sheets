import json
import uuid

import asyncpg
import httpx
import pytest

from app.live import broker, validate_ops
from app.models import WorkbookOp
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
