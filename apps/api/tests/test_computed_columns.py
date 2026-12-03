import asyncpg
import httpx
import pytest

from tests.conftest import RAW_DSN, db_connection, register

SCHEMA_SQL = """
DROP SCHEMA IF EXISTS computed_cols CASCADE;
CREATE SCHEMA computed_cols;
CREATE TABLE computed_cols.items (
    id serial PRIMARY KEY,
    qty integer NOT NULL,
    price numeric(10, 2) NOT NULL
);
INSERT INTO computed_cols.items (qty, price) VALUES (2, 9.99);
"""


@pytest.fixture
async def computed_db() -> None:
    conn = await asyncpg.connect(RAW_DSN)
    await conn.execute(SCHEMA_SQL)
    await conn.close()


def _url(connection_id: str) -> str:
    return (
        f"/api/connections/{connection_id}/schemas/computed_cols/"
        "tables/items/computed-columns"
    )


async def test_computed_columns_roundtrip(
    client: httpx.AsyncClient, computed_db: None
) -> None:
    connection_id = await db_connection(client)
    url = _url(connection_id)
    assert (await client.get(url)).json() == []

    columns = [
        {"name": "total", "formula": "=C1*B1", "position": 0},
        {"name": "label", "formula": '=B1 & " pcs"', "position": 1},
    ]
    response = await client.put(url, json={"columns": columns})
    assert response.status_code == 200, response.text
    assert response.json() == columns

    assert (await client.get(url)).json() == columns

    replaced = [{"name": "doubled", "formula": "=B1*2", "position": 0}]
    assert (await client.put(url, json={"columns": replaced})).status_code == 200
    assert (await client.get(url)).json() == replaced

    assert (await client.put(url, json={"columns": []})).status_code == 200
    assert (await client.get(url)).json() == []


@pytest.mark.parametrize(
    ("columns", "fragment"),
    [
        ([{"name": "bad name", "formula": "=B1"}], "Недопустимое имя"),
        (
            [
                {"name": "same", "formula": "=B1"},
                {"name": "same", "formula": "=C1"},
            ],
            "повторяется",
        ),
        ([{"name": "qty", "formula": "=B1"}], "уже есть"),
        ([{"name": "other_row", "formula": "=B2"}], "другие строки"),
        ([{"name": "no_column", "formula": "=Z1"}], "за пределы"),
    ],
)
async def test_computed_columns_validation(
    client: httpx.AsyncClient, computed_db: None, columns: list[dict], fragment: str
) -> None:
    connection_id = await db_connection(client)
    response = await client.put(_url(connection_id), json={"columns": columns})
    assert response.status_code == 400, response.text
    assert fragment in response.json()["detail"]


async def test_computed_columns_are_private_and_cascade(
    client: httpx.AsyncClient, computed_db: None
) -> None:
    connection_id = await db_connection(client)
    url = _url(connection_id)
    await client.put(url, json={"columns": [{"name": "x", "formula": "=B1"}]})

    await client.post("/api/auth/logout")
    await register(client, "stranger@example.com")
    assert (await client.get(url)).status_code == 404

    await client.post("/api/auth/logout")
    await client.post(
        "/api/auth/login", json={"email": "db@example.com", "password": "password123"}
    )
    assert (await client.delete(f"/api/connections/{connection_id}")).status_code == 204

    conn = await asyncpg.connect(RAW_DSN)
    assert (
        await conn.fetchval(
            "SELECT count(*) FROM table_computed_columns WHERE connection_id = $1::uuid",
            connection_id,
        )
        == 0
    )
    await conn.close()
