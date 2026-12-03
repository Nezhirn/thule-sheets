import os
import urllib.parse

import httpx
import pytest

from app.providers import available, provider_class
from app.providers.base import ConnectionConfig, FilterIn, ProviderError, RowChange
from app.providers.mysql import MySQLProvider
from app.providers.postgres import PostgresProvider
from app.providers.registry import _PROVIDERS, register


def test_builtin_providers_are_registered() -> None:
    kinds = {item["kind"] for item in available()}
    assert {"postgres", "mysql", "mssql"} <= kinds
    assert provider_class("mysql") is MySQLProvider
    with pytest.raises(ProviderError):
        provider_class("nope")


def test_plugin_registration() -> None:
    class DummyProvider(PostgresProvider):
        kind = "dummy"

    register(DummyProvider)
    try:
        assert provider_class("dummy") is DummyProvider
        assert "dummy" in {item["kind"] for item in available()}
    finally:
        _PROVIDERS.pop("dummy", None)


async def test_provider_endpoint(client: httpx.AsyncClient) -> None:
    from tests.conftest import register

    await register(client, "providers@example.com")
    response = await client.get("/api/connections/providers")
    assert response.status_code == 200
    kinds = {item["kind"] for item in response.json()}
    assert {"postgres", "mysql", "mssql"} <= kinds


MYSQL_URL = os.environ.get("THULE_TEST_MYSQL_URL")


@pytest.mark.skipif(not MYSQL_URL, reason="THULE_TEST_MYSQL_URL is not configured")
async def test_mysql_provider_roundtrip() -> None:
    assert MYSQL_URL is not None
    url = urllib.parse.urlsplit(MYSQL_URL)
    provider = MySQLProvider(
        __import__("uuid").uuid4(),
        ConnectionConfig(
            kind="mysql",
            host=url.hostname or "127.0.0.1",
            port=url.port or 3306,
            database=(url.path or "/demo_mysql").lstrip("/"),
            username=url.username or "thule",
            password=url.password or "",
            sslmode="disable",
            read_only=False,
        ),
    )
    version = await provider.test()
    assert "MariaDB" in version or "MySQL" in version
    await provider.start()
    try:
        async with provider.acquire() as db:
            schemas = await provider.list_schemas(db)
            assert (url.path or "/demo_mysql").lstrip("/") in schemas
            info = await provider.table_info(db, "demo_mysql", "items")
            assert info.primary_key == ["id"] and info.editable
            page = await provider.fetch_rows(
                db,
                info,
                offset=0,
                limit=10,
                filters=[FilterIn(column="title", op="contains", value="Молоток")],
                sort=[],
            )
            assert page["total"] >= 1 and page["total_exact"] is True
            row = page["rows"][0]
            updated = await provider.apply_changes(
                db,
                info,
                [RowChange(pk={"id": row[0]}, values={"qty": row[2]})],
                [],
                [],
            )
            assert updated["updated"][0][0] == row[0]
            query = await provider.run_query(db, "SELECT id, title FROM items ORDER BY id", 5)
            assert query["columns"][0]["name"] == "id"
            assert all(len(item) == 2 for item in query["rows"])
    finally:
        await provider.close()
