import asyncpg
import httpx
import pytest

from app.pg.catalog import Column
from app.pg.views import (
    FormulaError,
    create_view_sql,
    translate,
    view_security,
)
from tests.conftest import RAW_DSN, db_connection

SCHEMA_SQL = """
DROP SCHEMA IF EXISTS computed CASCADE;
CREATE SCHEMA computed;
CREATE TABLE computed.secret (
    id serial PRIMARY KEY,
    amount numeric(10, 2) NOT NULL
);
ALTER TABLE computed.secret ENABLE ROW LEVEL SECURITY;
INSERT INTO computed.secret (amount) VALUES (42.00);
CREATE TABLE computed.items (
    id serial PRIMARY KEY,
    title text NOT NULL,
    qty integer NOT NULL,
    price numeric(10, 2) NOT NULL
);
INSERT INTO computed.items (title, qty, price) VALUES
    ('Молоток', 2, 9.99),
    ('Отвёртка', 3, 4.50),
    ('Пила', 1, 120.00);
"""


def _columns() -> list[Column]:
    def column(name: str, type_: str, category: str) -> Column:
        return Column(
            name=name,
            type=type_,
            base_type="int4" if category == "N" else "text",
            category=category,
            not_null=True,
            has_default=False,
            is_identity=False,
            is_generated=False,
            enum_values=None,
            comment=None,
        )

    return [
        column("id", "integer", "N"),
        column("title", "text", "S"),
        column("qty", "integer", "N"),
        column("price", "numeric(10,2)", "N"),
    ]


def test_formula_translates_to_sql() -> None:
    assert translate("=C1*D1", _columns()) == '(("qty")::numeric * ("price")::numeric)'
    assert '"qty"' in translate("qty", _columns())
    assert "round" in translate("=ROUND(C1*D1, 2)", _columns())
    assert "||" in translate('=B1 & "!"', _columns())
    assert "CASE WHEN" in translate("=IF(C1 > 1, D1, 0)", _columns())
    assert "lower" in translate("=LOWER(B1)", _columns()).lower()


@pytest.mark.parametrize(
    ("formula", "fragment"),
    [
        ("=C2*D1", "другие строки"),
        ("=Z1", "за пределы"),
        ("=UNKNOWN(1)", "не поддерживается"),
        ("=C1 +", "обрывается"),
        ("=C1; DROP TABLE items", "Неподдерживаемый символ"),
        ("=B1 & 'unterminated", "Незакрытая"),
        ("=nope", "Неизвестный столбец"),
    ],
)
def test_formula_errors(formula: str, fragment: str) -> None:
    with pytest.raises(FormulaError, match=fragment):
        translate(formula, _columns())


@pytest.fixture
async def computed_db() -> None:
    conn = await asyncpg.connect(RAW_DSN)
    await conn.execute(SCHEMA_SQL)
    await conn.close()


async def test_create_view_endpoint(client: httpx.AsyncClient, computed_db: None) -> None:
    connection_id = await db_connection(client)
    url = f"/api/connections/{connection_id}/schemas/computed/tables/items"

    response = await client.post(
        f"{url}/views",
        json={
            "name": "items_total",
            "columns": [
                {"name": "total", "formula": "=C1*D1"},
                {"name": "label", "formula": '=B1 & " — " & C1'},
            ],
        },
    )
    assert response.status_code == 201, response.text
    assert response.json() == {
        "schema": "computed",
        "name": "items_total",
        "columns": ["total", "label"],
    }

    tables = (await client.get(f"/api/connections/{connection_id}/schemas/computed/tables")).json()
    created = next(t for t in tables if t["name"] == "items_total")
    assert created["kind"] == "view"

    page = (
        await client.post(
            f"/api/connections/{connection_id}/schemas/computed/tables/items_total/rows",
            json={"offset": 0, "limit": 10},
        )
    ).json()
    assert [row[4] for row in page["rows"]] == ["19.98", "13.50", "120.00"]
    assert page["rows"][0][5] == "Молоток — 2"

    async def clear() -> None:
        conn = await asyncpg.connect(RAW_DSN)
        await conn.execute("DROP VIEW IF EXISTS computed.items_total")
        await conn.close()

    await clear()


async def test_view_errors(client: httpx.AsyncClient, computed_db: None) -> None:
    connection_id = await db_connection(client)
    url = f"/api/connections/{connection_id}/schemas/computed/tables/items/views"

    bad_row = await client.post(
        url, json={"name": "v_bad_row", "columns": [{"name": "x", "formula": "=C2*D1"}]}
    )
    assert bad_row.status_code == 400
    assert "другие строки" in bad_row.json()["detail"]

    injected = await client.post(
        url,
        json={"name": "v_bad; drop", "columns": [{"name": "x", "formula": "=C1"}]},
    )
    assert injected.status_code == 400

    clash = await client.post(
        url, json={"name": "v_clash", "columns": [{"name": "qty", "formula": "=C1"}]}
    )
    assert clash.status_code == 400
    assert "уже есть" in clash.json()["detail"]

    await client.post(url, json={"name": "v_ok", "columns": [{"name": "x", "formula": "=C1"}]})
    duplicate = await client.post(
        url, json={"name": "v_ok", "columns": [{"name": "x", "formula": "=C1"}]}
    )
    assert duplicate.status_code == 422
    assert "exists" in duplicate.json()["detail"]["message"]

    async def clear() -> None:
        conn = await asyncpg.connect(RAW_DSN)
        await conn.execute("DROP VIEW IF EXISTS computed.v_ok")
        await conn.close()

    await clear()


def test_create_view_sql_quotes_identifiers() -> None:
    class Info:
        schema = "public"
        name = 'items"; DROP TABLE users; --'
        qualified = '"public"."items"'
        columns_by_name = {"id": object()}
        columns = [type("C", (), {"name": "id"})()]

    sql = create_view_sql(Info(), "v1", [("total", "1 + 1")])  # type: ignore[arg-type]
    assert sql.startswith('CREATE VIEW "public"."v1" AS SELECT t."id"')
    assert "DROP" not in sql

@pytest.mark.parametrize(
    ("version", "rls", "expected"),
    [
        (170_000, True, True),
        (170_000, False, True),
        (150_000, True, True),
        (140_000, False, False),
    ],
)
def test_view_security(version: int, rls: bool, expected: bool) -> None:
    assert view_security(version, rls) is expected


def test_view_security_refuses_rls_on_older_servers() -> None:
    with pytest.raises(FormulaError, match="row-level security"):
        view_security(140_000, True)


def test_create_view_sql_adds_security_invoker() -> None:
    class Info:
        schema = "public"
        name = "items"
        qualified = '"public"."items"'
        columns_by_name = {"id": object()}
        columns = [type("C", (), {"name": "id"})()]

    sql = create_view_sql(
        Info(), "v1", [("total", "1 + 1")], security_invoker=True  # type: ignore[arg-type]
    )
    assert sql.startswith(
        'CREATE VIEW "public"."v1" WITH (security_invoker = true) AS SELECT'
    )


async def test_views_respect_the_caller(
    client: httpx.AsyncClient, computed_db: None
) -> None:
    connection_id = await db_connection(client)
    response = await client.post(
        f"/api/connections/{connection_id}/schemas/computed/tables/secret/views",
        json={"name": "secret_view", "columns": [{"name": "doubled", "formula": "=B1*2"}]},
    )
    assert response.status_code == 201, response.text

    conn = await asyncpg.connect(RAW_DSN)
    options = await conn.fetchval(
        "SELECT reloptions FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'computed' AND c.relname = 'secret_view'"
    )
    await conn.execute("DROP VIEW computed.secret_view")
    await conn.close()
    assert options is not None and "security_invoker=true" in options
