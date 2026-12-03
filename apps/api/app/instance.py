"""Runtime instance settings stored in PostgreSQL.

The install page writes the live backend choice here; environment variables remain the
fallback, so an operator can still pin a value with THULE_LIVE_BACKEND.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import get_settings
from app.db import SessionLocal
from app.models import AppSetting

LIVE_BACKEND_KEY = "live.backend"
LIVE_REDIS_KEY = "live.redis_url"
INSTALL_COMPLETED_KEY = "install.completed"


async def get_setting(key: str, default: Any = None) -> Any:
    async with SessionLocal() as session:
        value = await session.scalar(select(AppSetting.value).where(AppSetting.key == key))
        return default if value is None else value


async def get_many(keys: set[str]) -> dict[str, Any]:
    async with SessionLocal() as session:
        rows = await session.execute(
            select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(keys))
        )
        return {key: value for key, value in rows}


async def set_settings(values: dict[str, Any]) -> None:
    if not values:
        return
    async with SessionLocal() as session:
        for key, value in values.items():
            await session.execute(
                pg_insert(AppSetting)
                .values(key=key, value=value)
                .on_conflict_do_update(
                    index_elements=[AppSetting.key],
                    set_={"value": value, "updated_at": func.now()},
                )
            )
        await session.commit()


async def live_config() -> tuple[str, str]:
    """Backend and Redis URL: the install page wins over the environment."""
    settings = get_settings()
    stored = await get_many({LIVE_BACKEND_KEY, LIVE_REDIS_KEY})
    backend = str(stored.get(LIVE_BACKEND_KEY) or settings.live_backend)
    redis_url = str(stored.get(LIVE_REDIS_KEY) or settings.redis_url)
    return backend, redis_url


async def install_completed() -> bool:
    return bool(await get_setting(INSTALL_COMPLETED_KEY, False))
