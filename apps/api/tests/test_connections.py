import asyncio
import csv
import io
import json
from datetime import UTC, datetime, time

import asyncpg
import httpx
import pytest
from openpyxl import load_workbook

from app.config import get_settings
from app.main import app
from app.models import AuditLog
from app.pg.catalog import QueryColumn
from app.routers import connections as connections_router
from app.services.export import query_writer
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


LIMITS_SQL = """
DROP SCHEMA IF EXISTS limits CASCADE;
CREATE SCHEMA limits;
CREATE DOMAIN limits.code4 AS varchar(4);
CREATE TABLE limits.items (
    sku varchar(5) PRIMARY KEY,
    name varchar(5),
    grade char(3),
    flags bit(3),
    code limits.code4,
    tags varchar(3)[]
);
INSERT INTO limits.items VALUES ('ABC', 'abcde', 'x', B'101', 'c1', '{a}');
"""


async def test_values_too_long_are_rejected_not_truncated(client: httpx.AsyncClient) -> None:
    db = await asyncpg.connect(RAW_DSN)
    await db.execute(LIMITS_SQL)
    cid = await _connection(client)
    base = f"/api/connections/{cid}/schemas/limits/tables/items/rows"

    async def stored() -> list:
        return [list(r.values()) for r in await db.fetch("SELECT * FROM limits.items ORDER BY sku")]

    try:
        before = await stored()
        for column, value in [
            ("name", "abcdef"),
            ("grade", "abcd"),
            ("code", "c1234"),
            ("tags", "{abcd}"),
        ]:
            r = await client.post(
                f"{base}/apply",
                json={"updates": [{"pk": {"sku": "ABC"}, "values": {column: value}}]},
            )
            assert r.status_code == 422, (column, r.text)
            assert r.json()["detail"]["sqlstate"] == "22001", (column, r.text)
        r = await client.post(
            f"{base}/apply", json={"inserts": [{"values": {"sku": "LONGER", "name": "x"}}]}
        )
        assert r.status_code == 422 and r.json()["detail"]["sqlstate"] == "22001"
        assert await stored() == before

        # A value that fits is written as is; bpchar and bit keep their declared lengths.
        r = await client.post(
            f"{base}/apply",
            json={
                "inserts": [
                    {
                        "values": {
                            "sku": "N1",
                            "name": "ok",
                            "grade": "ab",
                            "flags": "011",
                            "code": "c9",
                            "tags": "{x,yz}",
                        }
                    }
                ]
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["inserted"][0] == ["N1", "ok", "ab", "011", "c9", "{x,yz}"]

        # Filters and row keys compare with the full value, not a truncated one.
        page = await client.post(
            base,
            json={
                "offset": 0,
                "limit": 10,
                "filters": [{"column": "name", "op": "eq", "value": "abcdeXYZ"}],
            },
        )
        assert page.status_code == 200 and page.json()["rows"] == []
        r = await client.post(f"{base}/apply", json={"deletes": [{"pk": {"sku": "ABCXYZ"}}]})
        assert r.status_code == 409
        assert len(await stored()) == 2
    finally:
        await db.execute("DROP SCHEMA limits CASCADE")
        await db.close()


async def test_paging_without_primary_key_is_stable(client: httpx.AsyncClient) -> None:
    db = await asyncpg.connect(RAW_DSN)
    await db.execute(
        """
        DROP SCHEMA IF EXISTS paging CASCADE;
        CREATE SCHEMA paging;
        CREATE TABLE paging.events (n int, kind text);
        INSERT INTO paging.events SELECT g, (ARRAY['a', 'b', 'c'])[1 + g % 3]
        FROM generate_series(1, 1000) g;
        CREATE VIEW paging.events_view AS SELECT * FROM paging.events;
        """
    )
    cid = await _connection(client)
    try:
        for table in ("events", "events_view"):
            base = f"/api/connections/{cid}/schemas/paging/tables/{table}/rows"
            for sort in ([], [{"column": "kind", "desc": False}]):
                seen: list[str] = []
                for offset in range(0, 1000, 50):
                    body = {"offset": offset, "limit": 50, "sort": sort, "count": offset == 0}
                    page = (await client.post(base, json=body)).json()
                    if offset == 0:
                        assert page["total"] == 1000 and page["total_exact"] is True
                    else:
                        assert page["total_exact"] is False
                    seen += [row[0] for row in page["rows"]]
                assert sorted(seen, key=int) == [str(n) for n in range(1, 1001)], (table, sort)
    finally:
        await db.execute("DROP SCHEMA paging CASCADE")
        await db.close()


async def test_slow_pool_does_not_block_other_connections(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await _connection(client)
    body = {
        "workspace_id": await personal_workspace(client),
        "name": "Вторая",
        "host": "127.0.0.1",
        "port": 55432,
        "database": "thule_sheets_test",
        "username": "thule",
        "password": "thule",
        "sslmode": "disable",
    }
    second = (await client.post("/api/connections", json=body)).json()["id"]
    slow = asyncio.create_task(
        client.post(f"/api/connections/{first}/query", json={"sql": "SELECT pg_sleep(3)"})
    )
    await asyncio.sleep(0.5)
    started = asyncio.get_running_loop().time()
    # Changing the settings replaces the pool that the slow query is still using.
    r = await client.patch(f"/api/connections/{first}", json={"read_only": True})
    assert r.status_code == 200
    r = await client.post(f"/api/connections/{second}/query", json={"sql": "SELECT 1"})
    assert r.status_code == 200
    r = await client.post(f"/api/connections/{first}/query", json={"sql": "SELECT 1"})
    assert r.status_code == 200
    assert asyncio.get_running_loop().time() - started < 1.5
    assert (await slow).status_code == 200

    # All five pooled connections busy: a request gives up instead of waiting forever.
    monkeypatch.setattr(connections_router, "ACQUIRE_TIMEOUT", 0.5)
    busy = [
        asyncio.create_task(
            client.post(f"/api/connections/{second}/query", json={"sql": "SELECT pg_sleep(2)"})
        )
        for _ in range(5)
    ]
    await asyncio.sleep(0.5)
    r = await client.post(f"/api/connections/{second}/query", json={"sql": "SELECT 1"})
    assert r.status_code == 503, r.text
    assert [b.status_code for b in await asyncio.gather(*busy)] == [200] * 5


async def test_saved_changes_are_reported_even_if_audit_fails(
    client: httpx.AsyncClient, demo_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = await _connection(client)
    base = f"/api/connections/{cid}/schemas/demo/tables/orders/rows"

    def broken_audit(**fields: object) -> AuditLog:
        return AuditLog(**{**fields, "target_type": None})  # NOT NULL violation on commit

    monkeypatch.setattr(connections_router, "AuditLog", broken_audit)
    r = await client.post(
        f"{base}/apply", json={"inserts": [{"values": {"customer_id": "1", "amount": "5"}}]}
    )
    assert r.status_code == 200, r.text
    assert len(r.json()["inserted"]) == 1
    page = (await client.post(base, json={"offset": 0, "limit": 100})).json()
    assert len(page["rows"]) == 26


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


# 0.1 + 0.2 as a double: 17 significant digits; openpyxl writes 16 of them.
DOUBLE = pytest.approx(0.30000000000000004, rel=1e-15)

EXPORT_SQL = """
DROP SCHEMA IF EXISTS export CASCADE;
CREATE SCHEMA export;
CREATE TABLE export.items (
    id bigint PRIMARY KEY,
    title text,
    price numeric(20, 2),
    ratio double precision,
    active boolean,
    born date,
    seen_at timestamptz,
    doc jsonb,
    tags text[]
);
INSERT INTO export.items VALUES
    (1, 'Первый, "в кавычках"', 10.50, 0.30000000000000004, true, '2026-01-02',
     '2026-10-01 10:00:00.25+03', '{"a": [1, 2], "b": null}', '{x,y}'),
    (2, '=SUM(A1:A2)', NULL, 'NaN', false, 'infinity', NULL, NULL, NULL),
    (12345678901234567, E'две\\nстроки\\x01', 123456789012345.67, 1e300, NULL, '1800-05-06',
     NULL, '"text"', '{}');
"""


async def test_export_table(client: httpx.AsyncClient, demo_db: None) -> None:
    db = await asyncpg.connect(RAW_DSN)
    await db.execute(EXPORT_SQL)
    cid = await _connection(client)
    base = f"/api/connections/{cid}/schemas/export/tables/items"
    by_id = {"sort": [{"column": "id", "desc": False}]}
    try:
        grid = (await client.post(f"{base}/rows", json={**by_id, "limit": 10})).json()["rows"]
        names = ["id", "title", "price", "ratio", "active", "born", "seen_at", "doc", "tags"]

        # CSV: the values the grid shows, NULL as an empty field.
        r = await client.post(f"{base}/export?format=csv", json=by_id)
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "text/csv; charset=utf-8"
        assert r.headers["x-export-rows"] == "3" and r.headers["x-export-truncated"] == "false"
        assert r.headers["content-length"] == str(len(r.content))
        assert "items.csv" in r.headers["content-disposition"]
        assert r.content.startswith(b"\xef\xbb\xbf")
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"), newline="")))
        assert rows == [names] + [[v if v is not None else "" for v in row] for row in grid]

        # JSON: typed values built by PostgreSQL, json columns nested.
        r = await client.post(f"{base}/export?format=json", json=by_id)
        assert r.status_code == 200 and r.headers["content-type"] == "application/json"
        items = json.loads(r.content)
        assert items[0] == {
            "id": 1,
            "title": 'Первый, "в кавычках"',
            "price": 10.5,
            "ratio": 0.30000000000000004,
            "active": True,
            "born": "2026-01-02",
            "seen_at": items[0]["seen_at"],
            "doc": {"a": [1, 2], "b": None},
            "tags": ["x", "y"],
        }
        assert datetime.fromisoformat(items[0]["seen_at"]) == datetime.fromisoformat(
            "2026-10-01T10:00:00.25+03:00"
        )
        assert items[1]["ratio"] == "NaN" and items[1]["born"] == "infinity"
        assert items[1]["price"] is None and items[1]["doc"] is None
        assert items[2]["id"] == 12345678901234567 and items[2]["doc"] == "text"
        assert items[2]["title"] == "две\nстроки\x01"

        # XLSX: typed cells where Excel keeps the value exactly, text otherwise.
        r = await client.post(f"{base}/export?format=xlsx", json=by_id)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
        sheet = load_workbook(io.BytesIO(r.content)).active
        assert sheet.title == "items"
        assert sheet.freeze_panes == "A2" and sheet.auto_filter.ref == "A1:I4"
        header = sheet[1]
        assert [c.value for c in header] == names and all(c.font.bold for c in header)
        first, formula, wide = (list(row) for row in sheet.iter_rows(min_row=2))
        assert [c.value for c in first[:5]] == [
            1,
            'Первый, "в кавычках"',
            10.5,
            DOUBLE,  # a number with 16 significant digits, more than Excel shows
            True,
        ]
        assert first[2].number_format == "0.00"
        assert first[5].value == datetime(2026, 1, 2)
        # The wall-clock time the grid shows, without a time zone.
        assert first[6].value == datetime.fromisoformat(grid[0][6]).replace(tzinfo=None)
        assert first[7].value == grid[0][7] and first[8].value == "{x,y}"
        assert formula[1].value == "=SUM(A1:A2)" and formula[1].data_type == "s"
        assert [c.value for c in formula[2:6]] == [None, "NaN", False, "infinity"]
        # More digits than Excel keeps, and dates before 1900, stay text.
        assert wide[0].value == "12345678901234567" and wide[2].value == "123456789012345.67"
        assert wide[3].value == 1e300 and wide[5].value == "1800-05-06"
        assert wide[1].value == "две\nстроки"  # control characters dropped

        # Filters and sort are those of the grid.
        r = await client.post(
            f"{base}/export?format=json",
            json={
                "filters": [{"column": "active", "op": "not_null"}],
                "sort": [{"column": "id", "desc": True}],
            },
        )
        assert [item["id"] for item in json.loads(r.content)] == [2, 1]
        nothing = {"filters": [{"column": "id", "op": "eq", "value": "0"}]}
        r = await client.post(f"{base}/export?format=json", json=nothing)
        assert r.content == b"[]\n" and r.headers["x-export-rows"] == "0"
        r = await client.post(f"{base}/export?format=xlsx", json=nothing)
        assert [
            [c.value for c in row] for row in load_workbook(io.BytesIO(r.content)).active.rows
        ] == [names]

        # Views have no primary key; their rows come out all the same.
        r = await client.post(
            f"/api/connections/{cid}/schemas/demo/tables/paid/export?format=json", json={}
        )
        assert len(json.loads(r.content)) == 9

        # Errors come as HTTP errors, not as a file cut short.
        r = await client.post(f"{base}/export?format=pdf", json={})
        assert r.status_code == 422
        r = await client.post(
            f"{base}/export", json={"filters": [{"column": "x", "op": "is_null"}]}
        )
        assert r.status_code == 400 and r.json()["detail"] == "Unknown column 'x'"
        r = await client.post(f"/api/connections/{cid}/schemas/export/tables/nope/export", json={})
        assert r.status_code == 400

        actions = await db.fetch("SELECT details FROM audit_log WHERE action = 'db.export'")
        assert len(actions) == 7
        assert json.loads(actions[0]["details"])["format"] == "csv"
    finally:
        await db.execute("DROP SCHEMA export CASCADE")
        await db.close()


async def test_export_is_cut_at_the_row_limit(
    client: httpx.AsyncClient, demo_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "db_export_row_limit", 10)
    cid = await _connection(client, read_only=True)
    base = f"/api/connections/{cid}/schemas/demo/tables/orders/export"
    for fmt in ("csv", "json", "xlsx"):
        r = await client.post(f"{base}?format={fmt}", json={})
        assert r.status_code == 200, r.text
        assert r.headers["x-export-rows"] == "10" and r.headers["x-export-truncated"] == "true"
    r = await client.post(f"{base}?format=json", json={})
    assert [item["id"] for item in json.loads(r.content)] == list(range(1, 11))
    # Exactly the limit is not a cut.
    r = await client.post(
        f"{base}?format=csv", json={"filters": [{"column": "id", "op": "lte", "value": "10"}]}
    )
    assert r.headers["x-export-truncated"] == "false"
    assert len(r.content.decode("utf-8-sig").splitlines()) == 11

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=client.base_url
    ) as other:
        await register(other, "stranger@example.com")
        assert (await other.post(f"{base}?format=csv", json={})).status_code == 404


QUERY_SQL = """
SELECT 1 AS id, 12345678901234567::bigint AS big, 10.50::numeric(10, 2) AS price,
       0.1::float8 + 0.2 AS f, 'NaN'::float8 AS nan, true AS ok,
       '2026-10-01 10:00:00+03'::timestamptz AS at, '2026-01-02'::date AS d,
       '{"a": [1, 2.50]}'::jsonb AS doc, ARRAY[1, 2] AS arr, ARRAY['{"x": 1}'::jsonb] AS docs,
       NULL::text AS nothing, 'x' AS id, '=1+1' AS formula, '\\x0102'::bytea AS bin
"""


async def test_export_query(
    client: httpx.AsyncClient, demo_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    cid = await _connection(client)
    url = f"/api/connections/{cid}/query/export"
    names = ["id", "big", "price", "f", "nan", "ok", "at", "d", "doc", "arr", "docs"]
    names += ["nothing", "id", "formula", "bin"]

    # JSON: typed values in full precision; json values nested; repeated names made unique.
    r = await client.post(f"{url}?format=json", json={"sql": QUERY_SQL})
    assert r.status_code == 200, r.text
    assert r.headers["x-export-rows"] == "1" and r.headers["x-export-truncated"] == "false"
    assert b'"price":10.50' in r.content  # numeric digits as PostgreSQL has them
    [item] = json.loads(r.content)
    assert item == {
        "id": 1,
        "big": 12345678901234567,
        "price": 10.5,
        "f": 0.30000000000000004,
        "nan": "NaN",
        "ok": True,
        "at": "2026-10-01T07:00:00+00:00",
        "d": "2026-01-02",
        "doc": {"a": [1, 2.5]},
        "arr": [1, 2],
        "docs": [{"x": 1}],
        "nothing": None,
        "id_2": "x",
        "formula": "=1+1",
        "bin": "\\x0102",
    }

    # CSV: the header as the result has it; numbers in full, dates in ISO 8601.
    r = await client.post(f"{url}?format=csv", json={"sql": QUERY_SQL})
    header, row = csv.reader(io.StringIO(r.content.decode("utf-8-sig"), newline=""))
    assert header == names
    assert row[:9] == [
        "1",
        "12345678901234567",
        "10.50",
        "0.30000000000000004",
        "NaN",
        "true",
        "2026-10-01T07:00:00+00:00",
        "2026-01-02",
        '{"a": [1, 2.50]}',
    ]
    assert row[9] == "[1,2]" and row[11:] == ["", "x", "=1+1", "\\x0102"]

    # XLSX: typed cells where Excel keeps the value exactly.
    r = await client.post(f"{url}?format=xlsx", json={"sql": QUERY_SQL})
    sheet = load_workbook(io.BytesIO(r.content)).active
    assert sheet.title == "Результат"
    assert [c.value for c in sheet[1]] == names
    cells = list(sheet[2])
    assert [c.value for c in cells[:6]] == [
        1,
        "12345678901234567",
        10.5,
        DOUBLE,
        "NaN",
        True,
    ]
    assert cells[6].value == datetime(2026, 10, 1, 7, 0)  # the session's time zone (UTC)
    assert cells[7].value == datetime(2026, 1, 2)
    assert cells[11].value is None and cells[13].value == "=1+1" and cells[13].data_type == "s"

    # All rows, not only the ones the console shows; cut at the export limit.
    monkeypatch.setattr(get_settings(), "db_query_row_limit", 5)
    series = {"sql": "SELECT g FROM generate_series(1, 25) g"}
    r = await client.post(f"{url}?format=json", json=series)
    assert [item["g"] for item in json.loads(r.content)] == list(range(1, 26))
    monkeypatch.setattr(get_settings(), "db_export_row_limit", 10)
    r = await client.post(f"{url}?format=csv", json=series)
    assert r.headers["x-export-rows"] == "10" and r.headers["x-export-truncated"] == "true"
    assert len(r.content.decode("utf-8-sig").splitlines()) == 11

    # The same rules as the console: one statement, read only, rows required.
    delete = {"sql": "DELETE FROM demo.orders RETURNING id"}
    assert (await client.post(f"{url}?format=csv", json=delete)).status_code == 403
    r = await client.post(f"{url}?format=csv", json={"sql": "SELECT 1; SELECT 2"})
    assert r.status_code == 422
    r = await client.post(f"{url}?format=csv", json={"sql": "SET work_mem = '8MB'"})
    assert r.status_code == 400
    r = await client.post(f"{url}?format=csv", json={"sql": "SELECT * FROM missing"})
    assert r.status_code == 422 and r.json()["detail"]["sqlstate"] == "42P01"

    db = await asyncpg.connect(RAW_DSN)
    try:
        assert await db.fetchval("SELECT count(*) FROM demo.orders") == 25
        rows = await db.fetch("SELECT details FROM audit_log WHERE action = 'db.query_export'")
        assert len(rows) == 5
        assert json.loads(rows[0]["details"])["sql"] == QUERY_SQL
    finally:
        await db.close()


def test_query_export_shows_times_in_the_session_time_zone() -> None:
    columns = [QueryColumn("at", "timestamptz"), QueryColumn("t", "timetz")]
    at = datetime.fromisoformat("2026-10-01T07:00:00+00:00")
    t = time(10, 0, tzinfo=UTC)
    for zone, local in (("Europe/Moscow", datetime(2026, 10, 1, 10, 0)), ("<+03>-03", None)):
        writer = query_writer("xlsx", columns, zone, "R")
        writer.write([(at, t), (datetime.max.replace(tzinfo=UTC), None)])
        rows = list(load_workbook(writer.finish()).active.values)
        # Names zoneinfo does not know (POSIX specs) fall back to UTC.
        assert rows[1] == (local or datetime(2026, 10, 1, 7, 0), "10:00:00+00:00")
        assert rows[2] == ("9999-12-31T23:59:59.999999+00:00", None)  # 'infinity'
        writer.close()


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
