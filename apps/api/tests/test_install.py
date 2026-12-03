import httpx
import pytest

from app.config import get_settings
from app.instance import INSTALL_COMPLETED_KEY, LIVE_BACKEND_KEY, get_setting
from app.live import broker
from tests.conftest import register

TOKEN = "setup-secret"


@pytest.fixture(autouse=True)
def install_token() -> None:
    settings = get_settings()
    previous = settings.install_token
    settings.install_token = TOKEN
    try:
        yield
    finally:
        settings.install_token = previous


@pytest.fixture
async def live_enabled() -> None:
    settings = get_settings()
    previous = settings.live_enabled
    settings.live_enabled = True
    try:
        yield
    finally:
        settings.live_enabled = previous


async def test_fresh_status_requires_the_install_token(
    client: httpx.AsyncClient, live_enabled: None
) -> None:
    status = (await client.get("/api/install/status")).json()
    assert status["installed"] is False
    assert status["users"] == 0
    # A fresh instance is not open to anonymous configuration.
    assert status["can_configure"] is False

    unlocked = (
        await client.get(
            "/api/install/status", headers={"X-Install-Token": TOKEN}
        )
    ).json()
    assert unlocked["can_configure"] is True

    assert (
        await client.post(
            "/api/install/test", json={"redis_url": "redis://127.0.0.1:1/0"}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/install/configure", json={"live_backend": "memory"}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/install/test",
            json={"redis_url": "redis://127.0.0.1:1/0", "token": "wrong"},
        )
    ).status_code == 403

    response = await client.post(
        "/api/install/configure", json={"live_backend": "memory", "token": TOKEN}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["installed"] is True
    assert body["live_backend"] == "memory"
    assert body["effective_backend"] == "memory"
    assert body["live_available"] is True
    assert await get_setting(LIVE_BACKEND_KEY) == "memory"
    assert await get_setting(INSTALL_COMPLETED_KEY) is True

    assert broker.available is True
    assert broker.backend == "memory"


async def test_install_locks_after_the_first_user(
    client: httpx.AsyncClient, live_enabled: None
) -> None:
    assert (
        await client.post(
            "/api/install/configure",
            json={"live_backend": "memory", "token": TOKEN},
        )
    ).status_code == 200

    await register(client, "install-lock@example.com")
    status = (await client.get("/api/install/status")).json()
    assert status["installed"] is True
    assert status["users"] == 1
    assert status["can_configure"] is False

    denied = await client.post(
        "/api/install/configure", json={"live_backend": "memory"}
    )
    assert denied.status_code == 403

    allowed = await client.post(
        "/api/install/configure",
        json={"live_backend": "memory", "token": TOKEN},
    )
    assert allowed.status_code == 200, allowed.text
    by_header = await client.get(
        "/api/install/status", headers={"X-Install-Token": TOKEN}
    )
    assert by_header.json()["can_configure"] is True
    via_body = await client.post(
        "/api/install/test",
        json={"redis_url": "redis://127.0.0.1:1/0", "token": TOKEN},
    )
    assert via_body.status_code == 400


async def test_backend_validation(client: httpx.AsyncClient, live_enabled: None) -> None:
    invalid = await client.post(
        "/api/install/configure",
        json={"live_backend": "auto", "token": TOKEN},
    )
    assert invalid.status_code == 422

    bad_url = await client.post(
        "/api/install/configure",
        json={
            "live_backend": "redis",
            "redis_url": "http://127.0.0.1:6379",
            "token": TOKEN,
        },
    )
    assert bad_url.status_code == 400
    assert "redis://" in bad_url.json()["detail"]

    unreachable = await client.post(
        "/api/install/configure",
        json={
            "live_backend": "redis",
            "redis_url": "redis://127.0.0.1:1/0",
            "token": TOKEN,
        },
    )
    assert unreachable.status_code == 400
    assert "Redis" in unreachable.json()["detail"]


async def test_memory_revisions(
    client: httpx.AsyncClient, live_enabled: None
) -> None:
    import uuid

    workbook_id = uuid.uuid4()
    await broker.configure("memory")
    assert await broker.ensure_floor(workbook_id, 10) == 10
    assert await broker.next_rev(workbook_id, 10) == 11
    assert await broker.next_rev(workbook_id, 10) == 12
    assert await broker.head_rev(workbook_id, 0) == 12
