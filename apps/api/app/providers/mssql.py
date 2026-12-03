"""Microsoft SQL Server provider (pymssql, calls in worker threads).

The driver is synchronous; every database call runs in asyncio.to_thread. There is no
per-connection pool yet: a connection is opened per request, which is enough for the
editor and keeps the provider small. Marked experimental until it is covered by a live
SQL Server instance.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pymssql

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

SYSTEM_SCHEMAS = {"sys", "INFORMATION_SCHEMA", "guest"}
COMPARISONS = {"eq": "=", "neq": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
NUMERIC_TYPES = {
    "tinyint",
    "smallint",
    "int",
    "bigint",
    "decimal",
    "numeric",
    "float",
    "real",
    "money",
    "smallmoney",
}
DATE_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "time", "datetimeoffset"}


def quote(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _category(data_type: str) -> str:
    lowered = data_type.lower()
    if lowered == "bit":
        return "B"
    if lowered in NUMERIC_TYPES:
        return "N"
    if lowered in DATE_TYPES:
        return "D"
    return "S"


def _type_name(row: dict[str, Any]) -> str:
    data_type = row["DATA_TYPE"]
    if row["CHARACTER_MAXIMUM_LENGTH"] and row["CHARACTER_MAXIMUM_LENGTH"] > 0:
        return f"{data_type}({row['CHARACTER_MAXIMUM_LENGTH']})"
    if row["NUMERIC_PRECISION"] and row["NUMERIC_SCALE"] is not None:
        return f"{data_type}({row['NUMERIC_PRECISION']},{row['NUMERIC_SCALE']})"
    return str(data_type)


def _connect(config: ConnectionConfig) -> pymssql.Connection:
    return pymssql.connect(
        server=config.host,
        port=str(config.port),
        user=config.username,
        password=config.password,
        database=config.database,
        login_timeout=10,
        timeout=20,
        charset="UTF-8",
    )


class MSSQLProvider(BaseProvider):
    kind = "mssql"
    label = "Microsoft SQL Server"
    default_port = 1433
    supports_schemas = True
    supports_view_creation = False

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[pymssql.Connection]:
        await check_host_allowed(self.config.host, self.config.port)
        conn = await asyncio.to_thread(_connect, self.config)
        try:
            yield conn
        finally:
            await asyncio.to_thread(conn.close)

    def acquire(self) -> Any:
        return self._connection()

    async def test(self) -> str:
        await check_host_allowed(self.config.host, self.config.port)
        connection = await asyncio.to_thread(_connect, self.config)
        try:
            cursor = await asyncio.to_thread(connection.cursor)
            await asyncio.to_thread(cursor.execute, "SELECT @@VERSION")
            row = await asyncio.to_thread(cursor.fetchone)
            return str(row[0]).splitlines()[0] if row else ""
        finally:
            await asyncio.to_thread(connection.close)

    async def list_schemas(self, conn: pymssql.Connection) -> list[str]:
        def run() -> list[str]:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sys.schemas ORDER BY name")
            return [str(row[0]) for row in cursor.fetchall() if str(row[0]) not in SYSTEM_SCHEMAS]

        return await asyncio.to_thread(run)

    async def list_tables(self, conn: pymssql.Connection, schema: str) -> list[dict[str, Any]]:
        def run() -> list[dict[str, Any]]:
            cursor = conn.cursor(as_dict=True)
            cursor.execute(
                "SELECT TABLE_NAME AS name, TABLE_TYPE AS table_type "
                "FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME",
                (schema,),
            )
            return [
                {
                    "name": row["name"],
                    "kind": "view" if row["table_type"] == "VIEW" else "table",
                    "estimated_rows": 0,
                    "comment": None,
                }
                for row in cursor.fetchall()
            ]

        return await asyncio.to_thread(run)

    async def table_info(self, conn: pymssql.Connection, schema: str, table: str) -> TableInfo:
        def run() -> TableInfo:
            cursor = conn.cursor(as_dict=True)
            cursor.execute(
                """
                SELECT c.COLUMN_NAME, c.DATA_TYPE, c.CHARACTER_MAXIMUM_LENGTH,
                       c.NUMERIC_PRECISION, c.NUMERIC_SCALE, c.IS_NULLABLE,
                       c.COLUMN_DEFAULT, c.ORDINAL_POSITION,
                       sc.is_identity, sc.is_computed
                FROM INFORMATION_SCHEMA.COLUMNS c
                LEFT JOIN sys.columns sc
                  ON sc.object_id = OBJECT_ID(c.TABLE_SCHEMA + '.' + c.TABLE_NAME)
                 AND sc.name = c.COLUMN_NAME
                WHERE c.TABLE_SCHEMA = %s AND c.TABLE_NAME = %s
                ORDER BY c.ORDINAL_POSITION
                """,
                (schema, table),
            )
            raw_columns = cursor.fetchall()
            if not raw_columns:
                raise CatalogError(f"Table {schema}.{table} not found")
            cursor.execute(
                """
                SELECT k.COLUMN_NAME FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS t
                JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE k
                  ON k.CONSTRAINT_NAME = t.CONSTRAINT_NAME
                 AND k.TABLE_SCHEMA = t.TABLE_SCHEMA AND k.TABLE_NAME = t.TABLE_NAME
                WHERE t.CONSTRAINT_TYPE = 'PRIMARY KEY'
                  AND t.TABLE_SCHEMA = %s AND t.TABLE_NAME = %s
                ORDER BY k.ORDINAL_POSITION
                """,
                (schema, table),
            )
            primary_key = [str(row["COLUMN_NAME"]) for row in cursor.fetchall()]
            cursor.execute(
                """
                SELECT k.COLUMN_NAME, k.REFERENCED_TABLE_SCHEMA, k.REFERENCED_TABLE_NAME,
                       k.REFERENCED_COLUMN_NAME
                FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE k
                WHERE k.TABLE_SCHEMA = %s AND k.TABLE_NAME = %s
                  AND k.REFERENCED_TABLE_NAME IS NOT NULL
                """,
                (schema, table),
            )
            references = {
                str(row["COLUMN_NAME"]): {
                    "schema": str(row["REFERENCED_TABLE_SCHEMA"]),
                    "table": str(row["REFERENCED_TABLE_NAME"]),
                    "column": str(row["REFERENCED_COLUMN_NAME"]),
                }
                for row in cursor.fetchall()
            }
            cursor.execute(
                "SELECT TABLE_TYPE FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
                (schema, table),
            )
            meta = cursor.fetchone()
            columns = [
                Column(
                    name=str(row["COLUMN_NAME"]),
                    type=_type_name(row),
                    base_type=str(row["DATA_TYPE"]),
                    category=_category(str(row["DATA_TYPE"])),
                    not_null=row["IS_NULLABLE"] == "NO",
                    has_default=row["COLUMN_DEFAULT"] is not None or bool(row["is_identity"]),
                    is_identity=bool(row["is_identity"]),
                    is_generated=bool(row["is_computed"]),
                    enum_values=None,
                    comment=None,
                    references=references.get(str(row["COLUMN_NAME"])),
                )
                for row in raw_columns
            ]
            return TableInfo(
                schema=schema,
                name=table,
                kind="view" if meta and meta["TABLE_TYPE"] == "VIEW" else "table",
                oid=0,
                columns=columns,
                primary_key=primary_key,
                can_update=True,
                can_insert=True,
                can_delete=True,
                estimated_rows=0,
            )

        return await asyncio.to_thread(run)

    def _select_list(self, info: TableInfo) -> str:
        return ", ".join(
            f"CAST({quote(c.name)} AS NVARCHAR(MAX)) AS {quote(c.name)}" for c in info.columns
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
                clauses.append(f"{ident} {'NOT ' if item.op == 'not_contains' else ''}LIKE %s")
            elif item.op == "starts_with":
                params.append(f"{_escape_like(item.value)}%")
                clauses.append(f"{ident} LIKE %s")
            else:
                params.append(item.value)
                clauses.append(f"{ident} {COMPARISONS[item.op]} %s")
        return f" WHERE {' AND '.join(clauses)}" if clauses else ""

    async def fetch_rows(
        self,
        conn: pymssql.Connection,
        info: TableInfo,
        *,
        offset: int,
        limit: int,
        filters: list[FilterIn],
        sort: list[SortIn],
    ) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            params: list[Any] = []
            where = self._where(info, filters, params)
            order_parts: list[str] = []
            ordered = {item.column for item in sort}
            for item in sort:
                column = info.column(item.column)
                ident = quote(column.name)
                null_order = "ASC" if item.desc else "DESC"
                order_parts.append(
                    f"(CASE WHEN {ident} IS NULL THEN 1 ELSE 0 END) {null_order}"
                )
                order_parts.append(f"{ident} {'DESC' if item.desc else 'ASC'}")
            order_parts += [f"{quote(key)} ASC" for key in info.primary_key if key not in ordered]
            if not order_parts:
                order_parts.append("(SELECT NULL)")
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT {self._select_list(info)} FROM {quote(info.schema)}.{quote(info.name)}"
                f"{where} ORDER BY {', '.join(order_parts)} OFFSET %s ROWS FETCH NEXT %s ROWS ONLY",
                tuple([*params, offset, limit]),
            )
            rows = cursor.fetchall()
            cursor.execute(
                f"SELECT COUNT(*) FROM {quote(info.schema)}.{quote(info.name)}{where}",
                tuple(params),
            )
            total_row = cursor.fetchone()
            total = int(str(total_row[0])) if total_row is not None else 0
            return {"rows": [list(row) for row in rows], "total": total, "total_exact": True}

        return await asyncio.to_thread(run)

    def _pk_where(
        self, info: TableInfo, pk: dict[str, str | None], expected: dict[str, str | None] | None
    ) -> tuple[str, list[Any]]:
        if set(pk) != set(info.primary_key):
            raise CatalogError("Row key must contain exactly the primary key columns")
        params: list[Any] = []
        clauses: list[str] = []
        for key in info.primary_key:
            clauses.append(f"{quote(key)} = %s")
            params.append(pk.get(key))
        for name, value in (expected or {}).items():
            info.column(name)
            clauses.append(f"({quote(name)} = %s OR ({quote(name)} IS NULL AND %s IS NULL))")
            params.extend([value, value])
        return " AND ".join(clauses), params

    async def apply_changes(
        self,
        conn: pymssql.Connection,
        info: TableInfo,
        updates: list[RowChange],
        inserts: list[RowInsert],
        deletes: list[RowDelete],
    ) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            result: dict[str, Any] = {"updated": [], "inserted": [], "deleted": 0}
            cursor = conn.cursor()
            try:
                for index, change in enumerate(updates):
                    try:
                        where, params = self._pk_where(info, change.pk, change.expected)
                        sets = []
                        values: list[Any] = []
                        for name, value in change.values.items():
                            column = info.column(name)
                            if column.is_generated:
                                raise CatalogError(f"Column {name!r} is generated")
                            sets.append(f"{quote(name)} = %s")
                            values.append(value)
                        cursor.execute(
                            f"UPDATE {quote(info.schema)}.{quote(info.name)} SET {', '.join(sets)}"
                            f" OUTPUT INSERTED.* WHERE {where}",
                            tuple([*values, *params]),
                        )
                        row = cursor.fetchone()
                        if row is None:
                            raise EditConflict(change.pk)
                        result["updated"].append(
                            [str(value) if value is not None else None for value in row]
                        )
                    except EditConflict:
                        raise
                    except Exception as exc:
                        raise ChangeFailed("update", index, exc) from exc
                for index, insert_row in enumerate(inserts):
                    try:
                        names = []
                        values = []
                        for name, value in insert_row.values.items():
                            column = info.column(name)
                            if column.is_generated:
                                raise CatalogError(f"Column {name!r} is generated")
                            names.append(quote(name))
                            values.append(value)
                        columns = f" ({', '.join(names)})" if names else ""
                        placeholders = f" ({', '.join(['%s'] * len(names))})" if names else ""
                        cursor.execute(
                            f"INSERT INTO {quote(info.schema)}.{quote(info.name)}{columns}"
                            f" OUTPUT INSERTED.* VALUES{placeholders}",
                            tuple(values),
                        )
                        inserted = cursor.fetchone()
                        result["inserted"].append(
                            None
                            if inserted is None
                            else [str(value) if value is not None else None for value in inserted]
                        )
                    except Exception as exc:
                        raise ChangeFailed("insert", index, exc) from exc
                for index, delete_row in enumerate(deletes):
                    try:
                        where, params = self._pk_where(info, delete_row.pk, delete_row.expected)
                        cursor.execute(
                            f"DELETE FROM {quote(info.schema)}.{quote(info.name)} WHERE {where}",
                            tuple(params),
                        )
                        if cursor.rowcount == 0:
                            raise EditConflict(delete_row.pk)
                        result["deleted"] += 1
                    except EditConflict:
                        raise
                    except Exception as exc:
                        raise ChangeFailed("delete", index, exc) from exc
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            return result

        return await asyncio.to_thread(run)

    async def run_query(self, conn: pymssql.Connection, sql: str, row_limit: int) -> dict[str, Any]:
        statement = sql.strip()
        while statement.startswith("--"):
            statement = statement.split("\n", 1)[1] if "\n" in statement else ""
        if not re.match(r"^(SELECT|WITH)\b", statement, re.IGNORECASE) or ";" in statement:
            raise CatalogError("Only a single SELECT statement is allowed here")

        def run() -> dict[str, Any]:
            cursor = conn.cursor()
            try:
                cursor.execute(sql)
                columns = [
                    {"name": item[0], "type": str(item[1])} for item in (cursor.description or [])
                ]
                if not columns:
                    raise CatalogError("The statement returns no rows; only queries are allowed")
                rows = cursor.fetchmany(row_limit + 1)
            finally:
                conn.rollback()
            truncated = len(rows) > row_limit
            return {
                "columns": columns,
                "rows": [[to_json_value(value) for value in row] for row in rows[:row_limit]],
                "truncated": truncated,
            }

        return await asyncio.to_thread(run)
