import asyncio

import asyncpg
import httpx
import pytest

from app.config import get_settings
from app.main import app
from tests.conftest import RAW_DSN, personal_workspace, register

DEMO_SQL = """
DROP SCHEMA IF EXISTS demo CASCADE;
CREATE SCHEMA demo;
CREATE TYPE demo.status AS ENUM ('new', 'paid', 'void');
CREATE TABLE demo.customers (id serial PRIMARY KEY, name text NOT NULL);
CREATE TABLE demo.orders (
    id serial PRIMARY KEY,
    customer_id int REFERENCES demo.customers(id),
    amount numeric(12, 2) NOT NULL,
    status demo.status NOT NULL DEFAULT 'new',
    created_at timestamptz NOT NULL DEFAULT '2026-10-01 10:00:00+03',
    note text
);
CREATE TABLE demo.log (message text);
CREATE VIEW demo.paid AS SELECT * FROM demo.orders WHERE status = 'paid';
INSERT INTO demo.customers (name) VALUES ('Анна'), ('Борис');
INSERT INTO demo.orders (customer_id, amount, status, note)
SELECT 1 + (g % 2), g * 10.5, (ARRAY['new', 'paid', 'void'])[1 + g % 3]::demo.status,
       CASE WHEN g % 5 = 0 THEN NULL ELSE 'заказ ' || g END
FROM generate_series(1, 25) g;
"""


@pytest.fixture
async def demo_db() -> None:
    conn = await asyncpg.connect(RAW_DSN)
    await conn.execute(DEMO_SQL)
    await conn.close()


async def _connection(
    client: httpx.AsyncClient, read_only: bool = False, *, shared: bool = False
) -> str:
    await register(client, "db@example.com")
    if shared:
        workspaces = (await client.get("/api/workspaces")).json()
        ws = next(w["id"] for w in workspaces if not w["is_personal"])
    else:
        ws = await personal_workspace(client)
    body = {
        "workspace_id": ws,
        "name": "Тестовая",
        "host": "127.0.0.1",
        "port": 55432,
        "database": "thule_sheets_test",
        "username": "thule",
        "password": "thule",
        "sslmode": "disable",
        "read_only": read_only,
    }
    test = await client.post("/api/connections/test", json=body)
    assert test.json()["ok"] is True, test.text
    r = await client.post("/api/connections", json=body)
    assert r.status_code == 201, r.text
    assert "password" not in r.json()
    return r.json()["id"]


async def test_personal_table_formats_are_scoped_and_update_by_cell(
    client: httpx.AsyncClient, demo_db: None
) -> None:
    cid = await _connection(client, read_only=True, shared=True)
    path = f"/api/connections/{cid}/schemas/demo/tables/orders/formats"
    key = "a" * 64
    names = {"row_keys": [key]}
    amount = {"row_key": key, "column_name": "amount", "style": {"n": {"pattern": "0.00"}}}
    note = {"row_key": key, "column_name": "note", "style": {"bl": 1}}
    responses = await asyncio.gather(
        client.patch(path, json={"cells": [amount]}),
        client.patch(path, json={"cells": [note]}),
    )
    assert [r.status_code for r in responses] == [204, 204]
    saved = (await client.post(f"{path}/read", json=names)).json()
    assert sorted(saved, key=lambda cell: cell["column_name"]) == [amount, note]
    assert (await client.post(f"{path}/read", json={"row_keys": ["b" * 64]})).json() == []
    assert (await client.post(f"{path}/read", json={"row_keys": ["raw-id"]})).status_code == 422

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=client.base_url
    ) as other:
        email = "other@example.com"
        await register(other, email)
        assert (await other.post(f"{path}/read", json=names)).status_code == 404
        assert (await other.patch(path, json={"cells": [note]})).status_code == 404
        workspaces = (await client.get("/api/workspaces")).json()
        workspace_id = next(w["id"] for w in workspaces if not w["is_personal"])
        added = await client.put(
            f"/api/workspaces/{workspace_id}/members", json={"email": email, "role": "viewer"}
        )
        assert added.status_code == 200
        assert (await other.post(f"{path}/read", json=names)).json() == []
        assert (await other.patch(path, json={"cells": [note]})).status_code == 204

    cleared = await client.patch(path, json={"cells": [{**note, "style": None}]})
    assert cleared.status_code == 204
    legacy = [
        {**amount, "style": {"n": {"pattern": "0%"}}},
        note,
        {"row_key": key, "column_name": "status", "style": {"it": 1}},
    ]
    assert (
        await client.patch(path, json={"cells": legacy, "import_legacy": True})
    ).status_code == 204
    saved = (await client.post(f"{path}/read", json=names)).json()
    assert sorted(saved, key=lambda cell: cell["column_name"]) == [amount, legacy[2]]

    assert (await client.delete(f"/api/connections/{cid}")).status_code == 204
    db = await asyncpg.connect(RAW_DSN)
    try:
        assert await db.fetchval("SELECT count(*) FROM db_cell_formats") == 0
    finally:
        await db.close()


async def test_browse_and_page(client: httpx.AsyncClient, demo_db: None) -> None:
    cid = await _connection(client)
    schemas = (await client.get(f"/api/connections/{cid}/schemas")).json()
    assert "demo" in schemas and "pg_catalog" not in schemas

    tables = (await client.get(f"/api/connections/{cid}/schemas/demo/tables")).json()
    assert {t["name"]: t["kind"] for t in tables} == {
        "customers": "table",
        "log": "table",
        "orders": "table",
        "paid": "view",
    }

    info = (await client.get(f"/api/connections/{cid}/schemas/demo/tables/orders")).json()
    assert info["primary_key"] == ["id"] and info["editable"] is True
    status_col = next(c for c in info["columns"] if c["name"] == "status")
    assert status_col["enum_values"] == ["new", "paid", "void"]
    fk = next(c for c in info["columns"] if c["name"] == "customer_id")
    assert fk["references"] == {"schema": "demo", "table": "customers", "column": "id"}

    no_pk = (await client.get(f"/api/connections/{cid}/schemas/demo/tables/log")).json()
    assert no_pk["editable"] is False and no_pk["read_only_reason"] == "no_primary_key"

    url = f"/api/connections/{cid}/schemas/demo/tables/orders/rows"
    page = (await client.post(url, json={"offset": 0, "limit": 12})).json()
    # Values are returned as text, but ordering must use the column type (1, 2, …, 10).
    assert [row[0] for row in page["rows"]] == [str(i) for i in range(1, 13)]
    assert page["total"] == 25 and page["total_exact"] is True
    assert page["rows"][0][:3] == ["1", "2", "10.50"]

    r = await client.post(
        url,
        json={
            "filters": [
                {"column": "status", "op": "eq", "value": "paid"},
                {"column": "amount", "op": "gt", "value": "100"},
            ],
            "sort": [{"column": "amount", "desc": True}],
        },
    )
    rows = r.json()["rows"]
    assert all(row[3] == "paid" for row in rows)
    assert [float(row[2]) for row in rows] == sorted((float(row[2]) for row in rows), reverse=True)

    r = await client.post(url, json={"filters": [{"column": "note", "op": "is_null"}]})
    assert r.json()["total"] == 5
    r = await client.post(
        url, json={"filters": [{"column": "note", "op": "contains", "value": "%"}]}
    )
    assert r.json()["total"] == 0  # LIKE wildcards are escaped

    r = await client.post(url, json={"sort": [{"column": "id; DROP TABLE demo.orders"}]})
    assert r.status_code == 400
    r = await client.get(f"/api/connections/{cid}/schemas/demo/tables/orders%22%3B")
    assert r.status_code == 400


async def test_edit_rows(client: httpx.AsyncClient, demo_db: None) -> None:
    cid = await _connection(client)
    url = f"/api/connections/{cid}/schemas/demo/tables/orders/rows"

    r = await client.patch(
        url,
        json={
            "changes": [
                {
                    "pk": {"id": "1"},
                    "values": {"amount": "99.90", "note": None},
                    "expected": {"amount": "10.50"},
                }
            ]
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["rows"][0][2] == "99.90" and r.json()["rows"][0][5] is None

    # The row changed since the client loaded it: the update is rejected.
    r = await client.patch(
        url,
        json={
            "changes": [
                {"pk": {"id": "1"}, "values": {"amount": "1"}, "expected": {"amount": "10.50"}}
            ]
        },
    )
    assert r.status_code == 409
    assert r.json()["detail"]["pk"] == {"id": "1"}

    # A batch is saved atomically: one stale row rejects the whole batch.
    r = await client.patch(
        url,
        json={
            "changes": [
                {"pk": {"id": "3"}, "values": {"note": "batch"}},
                {"pk": {"id": "1"}, "values": {"amount": "1"}, "expected": {"amount": "10.50"}},
            ]
        },
    )
    assert r.status_code == 409
    r = await client.post(url, json={"offset": 0, "limit": 5})
    assert r.json()["rows"][2][5] != "batch"

    r = await client.patch(
        url, json={"changes": [{"pk": {"id": "2"}, "values": {"status": "bad"}}]}
    )
    assert r.status_code == 422 and r.json()["detail"]["sqlstate"] == "22P02"

    r = await client.post(f"{url}/insert", json={"values": {"customer_id": "1", "amount": "5"}})
    assert r.status_code == 200, r.text
    new_id = r.json()["row"][0]
    assert r.json()["row"][3] == "new"

    r = await client.post(f"{url}/delete", json={"keys": [{"id": new_id}]})
    assert r.json() == {"deleted": 1}

    r = await client.post(
        f"/api/connections/{cid}/schemas/demo/tables/log/rows/insert",
        json={"values": {"message": "x"}},
    )
    assert r.status_code == 400


async def test_apply_changes_is_atomic(client: httpx.AsyncClient, demo_db: None) -> None:
    cid = await _connection(client)
    base = f"/api/connections/{cid}/schemas/demo/tables/orders/rows"

    async def count() -> int:
        page = (await client.post(base, json={"offset": 0, "limit": 100})).json()
        return len(page["rows"])

    # The insert violates NOT NULL: the update and the delete are rolled back too.
    r = await client.post(
        f"{base}/apply",
        json={
            "updates": [{"pk": {"id": "2"}, "values": {"note": "applied"}}],
            "deletes": [{"pk": {"id": "3"}}],
            "inserts": [{"values": {"customer_id": "1", "amount": "5"}}, {"values": {"note": "x"}}],
        },
    )
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["op"] == "insert" and detail["index"] == 1 and detail["sqlstate"] == "23502"
    assert await count() == 25
    rows = (await client.post(base, json={"offset": 0, "limit": 3})).json()["rows"]
    assert rows[1][5] != "applied"

    r = await client.post(
        f"{base}/apply",
        json={
            "updates": [
                {"pk": {"id": "2"}, "values": {"note": "applied"}, "expected": {"note": "заказ 2"}}
            ],
            "deletes": [{"pk": {"id": "3"}}],
            "inserts": [{"values": {"customer_id": "1", "amount": "5"}}],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert (
        body["deleted"] == 1 and len(body["inserted"]) == 1 and body["updated"][0][5] == "applied"
    )
    assert await count() == 25

    empty = await client.post(f"{base}/apply", json={})
    assert empty.status_code == 422

    # A row changed since it was loaded is not deleted: conflict, and nothing else is applied.
    rows = (await client.post(base, json={"offset": 0, "limit": 5})).json()["rows"]
    loaded = dict(
        zip(["id", "customer_id", "amount", "status", "created_at", "note"], rows[3], strict=True)
    )
    db = await asyncpg.connect(RAW_DSN)
    await db.execute(
        "UPDATE demo.orders SET note = 'changed elsewhere' WHERE id = $1", int(loaded["id"])
    )
    await db.close()
    r = await client.post(
        f"{base}/apply",
        json={
            "updates": [{"pk": {"id": "2"}, "values": {"note": "second"}}],
            "deletes": [{"pk": {"id": loaded["id"]}, "expected": loaded}],
        },
    )
    assert r.status_code == 409 and r.json()["detail"]["pk"] == {"id": loaded["id"]}
    rows = (await client.post(base, json={"offset": 0, "limit": 5})).json()["rows"]
    assert rows[1][5] == "applied" and rows[3][5] == "changed elsewhere"

    # A row that is already gone is a conflict too, not a silent no-op.
    r = await client.post(f"{base}/apply", json={"deletes": [{"pk": {"id": "999999"}}]})
    assert r.status_code == 409


async def test_read_only_connection_and_queries(client: httpx.AsyncClient, demo_db: None) -> None:
    cid = await _connection(client, read_only=True)
    url = f"/api/connections/{cid}/schemas/demo/tables/orders/rows"
    r = await client.patch(url, json={"changes": [{"pk": {"id": "1"}, "values": {"note": "x"}}]})
    assert r.status_code == 403

    q = f"/api/connections/{cid}/query"
    r = await client.post(
        q, json={"sql": "SELECT id, amount, created_at FROM demo.orders ORDER BY id"}
    )
    body = r.json()
    assert body["columns"][1] == {"name": "amount", "type": "numeric"}
    assert body["rows"][0][1] == 10.5 and body["rows"][0][2].startswith("2026-10-01")

    r = await client.post(q, json={"sql": "SELECT g FROM generate_series(1, 50) g", "limit": 10})
    assert len(r.json()["rows"]) == 10 and r.json()["truncated"] is True

    r = await client.post(q, json={"sql": "DELETE FROM demo.orders RETURNING id"})
    assert r.status_code == 403
    r = await client.post(q, json={"sql": "SELECT 1; DROP TABLE demo.orders"})
    assert r.status_code == 422
    r = await client.post(q, json={"sql": "SELECT * FROM missing_table"})
    assert r.status_code == 422 and r.json()["detail"]["sqlstate"] == "42P01"

    conn = await asyncpg.connect(RAW_DSN)
    assert await conn.fetchval("SELECT count(*) FROM demo.orders") == 25
    await conn.close()


async def test_private_hosts_blocked_when_disabled(client: httpx.AsyncClient) -> None:
    settings = get_settings()
    settings.allow_private_db_hosts = False
    try:
        await register(client, "ssrf@example.com")
        ws = await personal_workspace(client)
        r = await client.post(
            "/api/connections/test",
            json={
                "workspace_id": ws,
                "name": "x",
                "host": "169.254.169.254",
                "port": 5432,
                "database": "x",
                "username": "x",
                "password": "x",
            },
        )
        assert r.json()["ok"] is False and "private" in r.json()["error"]
    finally:
        settings.allow_private_db_hosts = True
