"""Install page API: choose and test the live-mode backend.

The configurator is available on a fresh instance (no users yet). On an existing
installation it requires THULE_INSTALL_TOKEN, passed in the body or X-Install-Token.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.config import get_settings
from app.deps import SessionDep
from app.instance import (
    INSTALL_COMPLETED_KEY,
    LIVE_BACKEND_KEY,
    LIVE_REDIS_KEY,
    install_completed,
    live_config,
    set_settings,
)
from app.live import LiveUnavailable, broker
from app.models import User

router = APIRouter(prefix="/install", tags=["install"])

BackendName = Literal["memory", "redis"]


class RedisTestIn(BaseModel):
    redis_url: str = Field(min_length=1, max_length=500)
    token: str | None = Field(default=None, max_length=200)


class InstallConfigIn(BaseModel):
    live_backend: BackendName
    redis_url: str | None = Field(default=None, max_length=500)
    token: str | None = Field(default=None, max_length=200)


class InstallStatus(BaseModel):
    installed: bool
    users: int
    can_configure: bool
    live_backend: str
    effective_backend: str | None
    live_available: bool
    redis_configured: bool


async def _user_count(session: SessionDep) -> int:
    return int(await session.scalar(select(func.count()).select_from(User)) or 0)


async def _can_configure(
    session: SessionDep, token: str | None, header_token: str | None = None
) -> bool:
    if await _user_count(session) == 0:
        # Nothing is installed yet: the page is open so the operator can choose.
        return True
    expected = get_settings().install_token
    provided = token or header_token
    return bool(expected) and provided == expected


async def _status(session: SessionDep, token: str | None = None) -> InstallStatus:
    users = await _user_count(session)
    configured, redis_url = await live_config()
    return InstallStatus(
        installed=users > 0 or await install_completed(),
        users=users,
        can_configure=await _can_configure(session, token),
        live_backend=configured,
        effective_backend=broker.backend if broker.available else "off",
        live_available=broker.available,
        redis_configured=bool(redis_url),
    )


def _check_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme not in ("redis", "rediss") or not parsed.hostname:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Адрес Redis должен начинаться с redis:// или rediss:// и содержать хост",
        )
    return url.strip()


async def _ping_redis(url: str) -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(url, socket_connect_timeout=3, socket_timeout=3)
    try:
        await client.ping()
    except Exception as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"Redis недоступен: {exc}"
        ) from exc
    finally:
        with suppress(Exception):
            await client.aclose()


@router.get("/status")
async def install_status(
    session: SessionDep,
    x_install_token: str | None = Header(default=None),
) -> InstallStatus:
    return await _status(session, x_install_token)


@router.post("/test")
async def test_redis(
    data: RedisTestIn,
    session: SessionDep,
    x_install_token: str | None = Header(default=None),
) -> dict[str, Any]:
    if not await _can_configure(session, data.token, x_install_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Установка уже выполнена")
    url = _check_url(data.redis_url)
    await _ping_redis(url)
    return {"ok": True}


@router.post("/configure")
async def configure(
    data: InstallConfigIn,
    session: SessionDep,
    x_install_token: str | None = Header(default=None),
) -> InstallStatus:
    if not await _can_configure(session, data.token, x_install_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Установка уже выполнена")
    settings = get_settings()
    redis_url = (
        _check_url(data.redis_url)
        if data.live_backend == "redis" and data.redis_url
        else settings.redis_url
    )
    if data.live_backend == "redis":
        if not data.redis_url:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Укажите адрес Redis")
        await _ping_redis(redis_url)

    try:
        await broker.configure(data.live_backend, redis_url)
    except LiveUnavailable as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    await set_settings(
        {
            LIVE_BACKEND_KEY: data.live_backend,
            LIVE_REDIS_KEY: redis_url,
            INSTALL_COMPLETED_KEY: True,
        }
    )
    return await _status(session, data.token or x_install_token)
