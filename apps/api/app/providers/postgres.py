"""PostgreSQL provider: asyncpg pools and the catalog implementation."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from app.pg import catalog
from app.pg import views as view_sql
from app.pg.pools import open_connection
from app.pg.pools import pools as pool_manager
from app.providers.base import (
    BaseProvider,
    Column,
    ComputedColumnIn,
    ConnectionConfig,
    FilterIn,
    RowChange,
    RowDelete,
    RowInsert,
    SortIn,
    TableInfo,
)


class PostgresProvider(BaseProvider):
    kind = "postgres"
    label = "PostgreSQL"
    default_port = 5432
    supports_schemas = True
    supports_view_creation = True

    def __init__(self, connection_id: uuid.UUID, config: ConnectionConfig) -> None:
        super().__init__(connection_id, config)

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[Any]:
        pool = await pool_manager.get(self.connection_id, self.config)
        async with pool.acquire() as conn:
            yield conn

    def acquire(self) -> Any:
        return self._connection()

    async def close(self) -> None:
        await pool_manager.drop(self.connection_id)

    async def test(self) -> str:
        conn = await open_connection(self.config)
        try:
            version = await conn.fetchval("SHOW server_version")
            return str(version)
        finally:
            await conn.close()

    async def list_schemas(self, conn: Any) -> list[str]:
        return await catalog.list_schemas(conn)

    async def list_tables(self, conn: Any, schema: str) -> list[dict[str, Any]]:
        return await catalog.list_tables(conn, schema)

    async def table_info(self, conn: Any, schema: str, table: str) -> TableInfo:
        return await catalog.table_info(conn, schema, table)

    async def fetch_rows(
        self,
        conn: Any,
        info: TableInfo,
        *,
        offset: int,
        limit: int,
        filters: list[FilterIn],
        sort: list[SortIn],
    ) -> dict[str, Any]:
        return await catalog.fetch_rows(
            conn, info, offset=offset, limit=limit, filters=filters, sort=sort
        )

    async def apply_changes(
        self,
        conn: Any,
        info: TableInfo,
        updates: list[RowChange],
        inserts: list[RowInsert],
        deletes: list[RowDelete],
    ) -> dict[str, Any]:
        return await catalog.apply_changes(conn, info, updates, inserts, deletes)

    async def run_query(self, conn: Any, sql: str, row_limit: int) -> dict[str, Any]:
        return await catalog.run_query(conn, sql, row_limit)

    async def create_view(
        self,
        conn: Any,
        info: TableInfo,
        name: str,
        columns: list[ComputedColumnIn],
        replace: bool,
    ) -> None:
        expressions = [
            (column.name, view_sql.translate(column.formula, info.columns))
            for column in columns
        ]
        version = int(await conn.fetchval("SHOW server_version_num"))
        row_level_security = bool(
            await conn.fetchval(
                "SELECT relrowsecurity OR relforcerowsecurity FROM pg_class WHERE oid = $1",
                info.oid,
            )
        )
        sql = view_sql.create_view_sql(
            info,
            name,
            expressions,
            replace,
            security_invoker=view_sql.view_security(version, row_level_security),
        )
        await conn.execute(sql)


__all__ = ["Column", "PostgresProvider"]
