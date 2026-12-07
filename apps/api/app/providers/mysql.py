"""MySQL / MariaDB provider (aiomysql)."""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiomysql
import pymysql

from app.providers.base import (
    BaseProvider,
    CatalogError,
    ChangeFailed,
    Column,
    ConnectionConfig,
    EditConflict,
    FilterIn,
    RowChange,
    RowDelete,
    RowInsert,
    SortIn,
    TableInfo,
    check_host_allowed,
    to_json_value,
)

SYSTEM_SCHEMAS = {"information_schema", "mysql", "performance_schema", "sys"}
COMPARISONS = {"eq": "=", "neq": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
NUMERIC_TYPES = {
    "tinyint", "smallint", "mediumint", "int", "integer", "bigint", "decimal", "numeric",
    "float", "double", "real", "year",
}
DATE_TYPES = {"date", "datetime", "timestamp", "time"}


def quote(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _category(base: str, column_type: str) -> str:
    base = base.lower()
    if base in ("tinyint", "bit") and column_type.lower().startswith("tinyint(1)"):
        return "B"
    if column_type.lower().startswith("enum("):
        return "E"
    if base in NUMERIC_TYPES:
        return "N"
    if base in DATE_TYPES:
        return "D"
    return "S"


def _enum_values(column_type: str) -> list[str] | None:
    match = re.match(r"enum\((.*)\)$", column_type, re.IGNORECASE | re.DOTALL)
    if not match:
        return None
    values = re.findall(r"'((?:[^']|'')*)'", match.group(1))
    return [value.replace("''", "'") for value in values]


class MySQLProvider(BaseProvider):
    kind = "mysql"
    label = "MySQL / MariaDB"
    default_port = 3306
    supports_schemas = True
    supports_view_creation = False

    def __init__(self, connection_id: uuid.UUID, config: ConnectionConfig) -> None:
        super().__init__(connection_id, config)
        self._pool: aiomysql.Pool | None = None

    async def start(self) -> None:
        await check_host_allowed(self.config.host, self.config.port)
        self._pool = await aiomysql.create_pool(
            host=self.config.host,
            port=self.config.port,
            user=self.config.username,
            password=self.config.password,
            db=self.config.database,
            charset="utf8mb4",
            autocommit=False,
            cursorclass=aiomysql.DictCursor,
            maxsize=5,
            connect_timeout=10,
            client_flag=pymysql.constants.CLIENT.FOUND_ROWS,
        )

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[aiomysql.Connection]:
        if self._pool is None:
            raise CatalogError("MySQL connection is not started")
        async with self._pool.acquire() as conn:
            yield conn

    def acquire(self) -> Any:
        return self._connection()

    async def test(self) -> str:
        await check_host_allowed(self.config.host, self.config.port)
        conn = await aiomysql.connect(
            host=self.config.host,
            port=self.config.port,
            user=self.config.username,
            password=self.config.password,
            db=self.config.database,
            charset="utf8mb4",
            connect_timeout=10,
            client_flag=pymysql.constants.CLIENT.FOUND_ROWS,
        )
        try:
            async with conn.cursor() as cur:
                await cur.execute("SELECT VERSION()")
                row = await cur.fetchone()
                return str(row[0])
        finally:
            conn.close()

    async def list_schemas(self, conn: aiomysql.Connection) -> list[str]:
        async with conn.cursor() as cur:
            await cur.execute("SHOW DATABASES")
            return [
                row["Database"]
                for row in await cur.fetchall()
                if row["Database"] not in SYSTEM_SCHEMAS
            ]

    async def list_tables(self, conn: aiomysql.Connection, schema: str) -> list[dict[str, Any]]:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT TABLE_NAME AS name, TABLE_TYPE AS table_type,
                       COALESCE(TABLE_ROWS, 0) AS estimate, TABLE_COMMENT AS comment
                FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME
                """,
                (schema,),
            )
            rows = await cur.fetchall()
        return [
            {
                "name": row["name"],
                "kind": "view" if row["table_type"] == "VIEW" else "table",
                "estimated_rows": int(row["estimate"] or 0),
                "comment": None if row["table_type"] == "VIEW" else (row["comment"] or None),
            }
            for row in rows
        ]

    async def table_info(self, conn: aiomysql.Connection, schema: str, table: str) -> TableInfo:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT COLUMN_NAME, COLUMN_TYPE, DATA_TYPE, IS_NULLABLE, COLUMN_DEFAULT, EXTRA,
                       COLUMN_COMMENT, COLUMN_KEY
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION
                """,
                (schema, table),
            )
            raw_columns = await cur.fetchall()
            if not raw_columns:
                raise CatalogError(f"Table {schema}.{table} not found")
            await cur.execute(
                """
                SELECT COLUMN_NAME FROM information_schema.STATISTICS
                WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND INDEX_NAME = 'PRIMARY'
                ORDER BY SEQ_IN_INDEX
                """,
                (schema, table),
            )
            primary_key = [row["COLUMN_NAME"] for row in await cur.fetchall()]
            await cur.execute(
                """
                SELECT k.COLUMN_NAME, k.REFERENCED_TABLE_SCHEMA, k.REFERENCED_TABLE_NAME,
                       k.REFERENCED_COLUMN_NAME
                FROM information_schema.KEY_COLUMN_USAGE k
                WHERE k.TABLE_SCHEMA = %s AND k.TABLE_NAME = %s
                  AND k.REFERENCED_TABLE_NAME IS NOT NULL
                """,
                (schema, table),
            )
            references = {
                row["COLUMN_NAME"]: {
                    "schema": row["REFERENCED_TABLE_SCHEMA"],
                    "table": row["REFERENCED_TABLE_NAME"],
                    "column": row["REFERENCED_COLUMN_NAME"],
                }
                for row in await cur.fetchall()
            }
            await cur.execute(
                """
                SELECT TABLE_TYPE, COALESCE(TABLE_ROWS, 0) AS estimate
                FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s
                """,
                (schema, table),
            )
            meta = await cur.fetchone()
        if meta is None:
            raise CatalogError(f"Table {schema}.{table} not found")
        columns = [
            {
                "name": row["COLUMN_NAME"],
                "type": row["COLUMN_TYPE"],
                "base_type": row["DATA_TYPE"],
                "category": _category(row["DATA_TYPE"], row["COLUMN_TYPE"]),
                "not_null": row["IS_NULLABLE"] == "NO",
                "has_default": row["COLUMN_DEFAULT"] is not None
                or "auto_increment" in (row["EXTRA"] or "").lower()
                or "default_generated" in (row["EXTRA"] or "").lower(),
                "is_identity": "auto_increment" in (row["EXTRA"] or "").lower(),
                "is_generated": "generated" in (row["EXTRA"] or "").lower(),
                "enum_values": _enum_values(row["COLUMN_TYPE"]),
                "comment": row["COLUMN_COMMENT"] or None,
                "references": references.get(row["COLUMN_NAME"]),
            }
            for row in raw_columns
        ]
        return TableInfo(
            schema=schema,
            name=table,
            kind="view" if meta["TABLE_TYPE"] == "VIEW" else "table",
            oid=0,
            columns=[Column(**column) for column in columns],
            primary_key=primary_key,
            can_update=True,
            can_insert=True,
            can_delete=True,
            estimated_rows=int(meta["estimate"] or 0),
        )

    def _where(self, info: TableInfo, filters: list[FilterIn], params: list[Any]) -> str:
        clauses: list[str] = []
        for item in filters:
            column = info.column(item.column)
            ident = quote(column.name)
            if item.op == "is_null":
                clauses.append(f"{ident} IS NULL")
            elif item.op == "not_null":
                clauses.append(f"{ident} IS NOT NULL")
            elif item.value is None:
                raise CatalogError(f"Filter {item.op} on {column.name!r} needs a value")
            elif item.op in ("contains", "not_contains"):
                params.append(f"%{_escape_like(item.value)}%")
                neg = "NOT " if item.op == "not_contains" else ""
                clauses.append(f"{ident} {neg}LIKE %s")
            elif item.op == "starts_with":
                params.append(f"{_escape_like(item.value)}%")
                clauses.append(f"{ident} LIKE %s")
            else:
                params.append(item.value)
                clauses.append(f"{ident} {COMPARISONS[item.op]} %s")
        return f" WHERE {' AND '.join(clauses)}" if clauses else ""

    def _select_list(self, info: TableInfo) -> str:
        return ", ".join(f"CAST({quote(c.name)} AS CHAR) AS {quote(c.name)}" for c in info.columns)

    async def fetch_rows(
        self,
        conn: aiomysql.Connection,
        info: TableInfo,
        *,
        offset: int,
        limit: int,
        filters: list[FilterIn],
        sort: list[SortIn],
    ) -> dict[str, Any]:
        params: list[Any] = []
        where = self._where(info, filters, params)
        order_parts: list[str] = []
        ordered = {item.column for item in sort}
        for item in sort:
            column = info.column(item.column)
            ident = quote(column.name)
            order_parts.append(f"({ident} IS NULL) {'DESC' if not item.desc else 'ASC'}")
            order_parts.append(f"{ident} {'DESC' if item.desc else 'ASC'}")
        order_parts += [
            f"{quote(key)} ASC" for key in info.primary_key if key not in ordered
        ]
        order = f" ORDER BY {', '.join(order_parts)}" if order_parts else ""
        params.extend([limit, offset])
        sql = (
            f"SELECT {self._select_list(info)} FROM {quote(info.schema)}.{quote(info.name)}"
            f"{where}{order} LIMIT %s OFFSET %s"
        )
        async with conn.cursor() as cur:
            await cur.execute(sql, params)
            rows = await cur.fetchall()
        total, exact = await self._count(conn, info, filters)
        return {
            "rows": [[row.get(c.name) for c in info.columns] for row in rows],
            "total": total,
            "total_exact": exact,
        }

    async def _count(
        self, conn: aiomysql.Connection, info: TableInfo, filters: list[FilterIn]
    ) -> tuple[int, bool]:
        params: list[Any] = []
        where = self._where(info, filters, params)
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    f"SELECT COUNT(*) AS total FROM {quote(info.schema)}.{quote(info.name)}{where}",
                    params,
                )
                row = await cur.fetchone()
            return int(row["total"]), True
        except Exception:
            return info.estimated_rows, False

    async def _select_row(
        self, conn: aiomysql.Connection, info: TableInfo, pk: dict[str, str | None]
    ) -> list[str | None] | None:
        params: list[Any] = []
        conditions = []
        for key in info.primary_key:
            conditions.append(f"{quote(key)} = %s")
            params.append(pk.get(key))
        async with conn.cursor() as cur:
            await cur.execute(
                f"SELECT {self._select_list(info)} FROM {quote(info.schema)}.{quote(info.name)}"
                f" WHERE {' AND '.join(conditions)}",
                params,
            )
            row = await cur.fetchone()
        return None if row is None else [row.get(c.name) for c in info.columns]

    async def _update_one(
        self,
        cur: aiomysql.Cursor,
        info: TableInfo,
        change: RowChange,
    ) -> dict[str, str | None]:
        if set(change.pk) != set(info.primary_key):
            raise CatalogError("Row key must contain exactly the primary key columns")
        params: list[Any] = []
        sets = []
        for name, value in change.values.items():
            column = info.column(name)
            if column.is_generated:
                raise CatalogError(f"Column {name!r} is generated and cannot be written")
            sets.append(f"{quote(name)} = %s")
            params.append(value)
        conditions = []
        for key in info.primary_key:
            conditions.append(f"{quote(key)} = %s")
            params.append(change.pk.get(key))
        for name, value in (change.expected or {}).items():
            info.column(name)
            conditions.append(f"{quote(name)} <=> %s")
            params.append(value)
        await cur.execute(
            f"UPDATE {quote(info.schema)}.{quote(info.name)} SET {', '.join(sets)}"
            f" WHERE {' AND '.join(conditions)}",
            params,
        )
        if cur.rowcount == 0:
            raise EditConflict(change.pk)
        return change.pk

    async def _insert_one(
        self, cur: aiomysql.Cursor, info: TableInfo, row: RowInsert
    ) -> dict[str, str | None] | None:
        names, placeholders, params = [], [], []
        for name, value in row.values.items():
            column = info.column(name)
            if column.is_generated:
                raise CatalogError(f"Column {name!r} is generated and cannot be written")
            names.append(quote(name))
            placeholders.append("%s")
            params.append(value)
        if names:
            sql = (
                f"INSERT INTO {quote(info.schema)}.{quote(info.name)}"
                f" ({', '.join(names)}) VALUES ({', '.join(placeholders)})"
            )
        else:
            sql = f"INSERT INTO {quote(info.schema)}.{quote(info.name)} () VALUES ()"
        await cur.execute(sql, params)
        pk: dict[str, str | None] = {}
        for key in info.primary_key:
            if key in row.values:
                pk[key] = row.values[key]
            elif len(info.primary_key) == 1:
                pk[key] = str(cur.lastrowid)
        return pk or None

    async def _delete_one(
        self, cur: aiomysql.Cursor, info: TableInfo, row: RowDelete
    ) -> None:
        params: list[Any] = []
        conditions = []
        for key in info.primary_key:
            conditions.append(f"{quote(key)} = %s")
            params.append(row.pk.get(key))
        for name, value in (row.expected or {}).items():
            info.column(name)
            conditions.append(f"{quote(name)} <=> %s")
            params.append(value)
        await cur.execute(
            f"DELETE FROM {quote(info.schema)}.{quote(info.name)}"
            f" WHERE {' AND '.join(conditions)}",
            params,
        )
        if cur.rowcount == 0:
            raise EditConflict(row.pk)

    async def apply_changes(
        self,
        conn: aiomysql.Connection,
        info: TableInfo,
        updates: list[RowChange],
        inserts: list[RowInsert],
        deletes: list[RowDelete],
    ) -> dict[str, Any]:
        result: dict[str, Any] = {"updated": [], "inserted": [], "deleted": 0}
        async with conn.cursor() as cur:
            await conn.begin()
            try:
                for index, change in enumerate(updates):
                    try:
                        pk = await self._update_one(cur, info, change)
                        row = await self._select_row(conn, info, pk)
                        result["updated"].append(row)
                    except EditConflict:
                        raise
                    except Exception as exc:
                        raise ChangeFailed("update", index, exc) from exc
                for index, row_delete in enumerate(deletes):
                    try:
                        await self._delete_one(cur, info, row_delete)
                        result["deleted"] += 1
                    except EditConflict:
                        raise
                    except Exception as exc:
                        raise ChangeFailed("delete", index, exc) from exc
                for index, insert_row in enumerate(inserts):
                    try:
                        insert_pk = await self._insert_one(cur, info, insert_row)
                        result["inserted"].append(
                            None
                            if insert_pk is None
                            else await self._select_row(conn, info, insert_pk)
                        )
                    except Exception as exc:
                        raise ChangeFailed("insert", index, exc) from exc
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        return result

    async def run_query(
        self, conn: aiomysql.Connection, sql: str, row_limit: int
    ) -> dict[str, Any]:
        statement = sql.strip()
        if not re.match(r"^(SELECT|WITH|SHOW|DESCRIBE|EXPLAIN)\b", statement, re.IGNORECASE):
            raise CatalogError("Only read-only statements are allowed here")
        if ";" in statement.rstrip(";"):
            raise CatalogError("Only a single statement is allowed here")
        async with conn.cursor(aiomysql.Cursor) as cur:
            await cur.execute("SET TRANSACTION READ ONLY")
            await conn.begin()
            try:
                await cur.execute(sql)
                description = cur.description or []
                columns = [{"name": item[0], "type": str(item[1])} for item in description]
                if not columns:
                    raise CatalogError(
                        "The statement returns no rows; only queries are allowed here"
                    )
                rows = await cur.fetchmany(row_limit + 1)
            finally:
                await conn.rollback()
        truncated = len(rows) > row_limit
        return {
            "columns": columns,
            "rows": [[to_json_value(value) for value in row] for row in rows[:row_limit]],
            "truncated": truncated,
        }
