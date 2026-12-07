"""Connection pools for user-defined PostgreSQL connections."""

import asyncio
import ssl
import uuid

import asyncpg

from app.config import get_settings
from app.models import DbConnection
from app.providers.base import (
    ConnectionConfig,
    check_host_allowed,
    config_from_model,
)

ConnParams = ConnectionConfig


def params_from_model(conn: DbConnection) -> ConnParams:
    return config_from_model(conn)


def _ssl_arg(sslmode: str) -> ssl.SSLContext | str | bool:
    if sslmode == "verify-full":
        return ssl.create_default_context()
    if sslmode == "verify-ca":
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        return ctx
    if sslmode == "disable":
        return False
    return sslmode  # allow / prefer / require are handled by asyncpg


def _server_settings(params: ConnParams) -> dict[str, str]:
    settings = {
        "application_name": "thule-sheets",
        "statement_timeout": str(get_settings().db_statement_timeout_ms),
        "idle_in_transaction_session_timeout": "60000",
    }
    if params.read_only:
        settings["default_transaction_read_only"] = "on"
    return settings


async def open_connection(params: ConnParams) -> asyncpg.Connection:
    await check_host_allowed(params.host, params.port)
    return await asyncpg.connect(
        host=params.host,
        port=params.port,
        database=params.database,
        user=params.username,
        password=params.password,
        ssl=_ssl_arg(params.sslmode),
        timeout=10,
        server_settings=_server_settings(params),
    )


class PoolManager:
    def __init__(self) -> None:
        self._pools: dict[uuid.UUID, tuple[ConnParams, asyncpg.Pool]] = {}
        self._lock = asyncio.Lock()

    async def get(self, connection_id: uuid.UUID, params: ConnParams) -> asyncpg.Pool:
        async with self._lock:
            cached = self._pools.get(connection_id)
            if cached and cached[0] == params:
                return cached[1]
            if cached:
                await cached[1].close()
            await check_host_allowed(params.host, params.port)
            pool = await asyncpg.create_pool(
                host=params.host,
                port=params.port,
                database=params.database,
                user=params.username,
                password=params.password,
                ssl=_ssl_arg(params.sslmode),
                timeout=10,
                min_size=0,
                max_size=5,
                max_inactive_connection_lifetime=300,
                server_settings=_server_settings(params),
            )
            self._pools[connection_id] = (params, pool)
            return pool

    async def drop(self, connection_id: uuid.UUID) -> None:
        async with self._lock:
            cached = self._pools.pop(connection_id, None)
        if cached:
            await cached[1].close()

    async def close_all(self) -> None:
        async with self._lock:
            pools = list(self._pools.values())
            self._pools.clear()
        for _, pool in pools:
            await pool.close()


pools = PoolManager()
