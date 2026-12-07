import os
import subprocess
import sys
import urllib.parse
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

TEST_DB = os.environ.get(
    "THULE_TEST_DATABASE_URL",
    "postgresql+asyncpg://thule:thule@127.0.0.1:55432/thule_sheets_test",
)
_TEST_URL = urllib.parse.urlsplit(TEST_DB)
os.environ["THULE_DB_HOST"] = _TEST_URL.hostname or "127.0.0.1"
os.environ["THULE_DB_PORT"] = str(_TEST_URL.port or 5432)
os.environ["THULE_DB_NAME"] = (_TEST_URL.path or "/thule_sheets_test").lstrip("/")
os.environ["THULE_DB_USER"] = urllib.parse.unquote(_TEST_URL.username or "thule")
os.environ["THULE_DB_PASSWORD"] = urllib.parse.unquote(_TEST_URL.password or "")
os.environ["THULE_DB_POOL"] = "false"
os.environ["THULE_ALLOW_PRIVATE_DB_HOSTS"] = "true"
# Tests do not need Redis; the live endpoints report themselves unavailable.
os.environ["THULE_LIVE_ENABLED"] = "false"

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402

from app.main import app  # noqa: E402
from app.pg.pools import pools  # noqa: E402

API_DIR = Path(__file__).resolve().parents[1]
RAW_DSN = TEST_DB.replace("postgresql+asyncpg://", "postgresql://")
TABLES = (
    "audit_log, app_settings, db_connections, recent_views, favorites, workbook_shares, "
    "workbook_versions, workbook_ops, workbooks, workspace_members, workspaces, users"
)


@pytest.fixture(scope="session", autouse=True)
def migrate() -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=API_DIR,
        check=True,
        env={**os.environ},
    )


@pytest.fixture(autouse=True)
async def clean_db() -> AsyncIterator[None]:
    conn = await asyncpg.connect(RAW_DSN)
    await conn.execute(f"TRUNCATE {TABLES} CASCADE")
    await conn.close()
    yield
    # Pools are bound to the event loop of the test that created them.
    await pools.close_all()


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


async def register(client: httpx.AsyncClient, email: str, name: str = "Test") -> dict:
    r = await client.post(
        "/api/auth/register", json={"email": email, "name": name, "password": "password123"}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def personal_workspace(client: httpx.AsyncClient) -> str:
    r = await client.get("/api/workspaces")
    return next(w["id"] for w in r.json() if w["is_personal"])


def db_params() -> dict[str, Any]:
    """Connection settings of the test PostgreSQL instance, parsed from its URL."""
    url = urllib.parse.urlsplit(RAW_DSN)
    return {
        "host": url.hostname or "127.0.0.1",
        "port": url.port or 5432,
        "database": (url.path or "/thule_sheets_test").lstrip("/"),
        "username": url.username or "thule",
        "password": url.password or "",
    }


async def db_connection(client: httpx.AsyncClient, read_only: bool = False) -> str:
    """Register a user and create a connection to the test database."""
    await register(client, "db@example.com")
    workspace = await personal_workspace(client)
    body = {
        "workspace_id": workspace,
        "name": "Тестовая",
        "sslmode": "disable",
        "read_only": read_only,
        **db_params(),
    }
    test = await client.post("/api/connections/test", json=body)
    assert test.json()["ok"] is True, test.text
    response = await client.post("/api/connections", json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]
