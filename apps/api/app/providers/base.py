"""Database provider abstraction.

Every supported database is a provider class with the same async interface: connection
lifecycle, introspection, paged rows, edits, ad-hoc queries and optional view creation.
The server core never builds dialect-specific SQL; it talks to a provider.

Third-party providers register themselves through the entry point group
"thule.db_providers" or through THULE_DB_PROVIDERS="module:Class,module:Class".
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import uuid
from abc import ABC, abstractmethod
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from app.config import get_settings
from app.models import DbConnection
from app.security import decrypt_secret

SSL_MODES = ("disable", "allow", "prefer", "require", "verify-ca", "verify-full")


class ConnectionConfigError(ValueError):
    pass


class ProviderError(ValueError):
    pass


class CatalogError(ProviderError):
    pass


class EditConflict(Exception):
    """A row to update no longer matches the values the client edited."""

    def __init__(self, pk: dict[str, str | None]) -> None:
        super().__init__("Row was changed or deleted by someone else")
        self.pk = pk


class ChangeFailed(Exception):
    """A statement of a change batch failed; identifies which one for the client."""

    def __init__(self, op: Literal["update", "insert", "delete"], index: int, cause: Exception):
        super().__init__(str(cause))
        self.op = op
        self.index = index
        self.cause = cause


@dataclass(frozen=True)
class ConnectionConfig:
    kind: str
    host: str
    port: int
    database: str
    username: str
    password: str
    sslmode: str = "prefer"
    read_only: bool = True


def config_from_model(conn: DbConnection) -> ConnectionConfig:
    return ConnectionConfig(
        kind=conn.kind,
        host=conn.host,
        port=conn.port,
        database=conn.database,
        username=conn.username,
        password=decrypt_secret(conn.password_enc),
        sslmode=conn.sslmode,
        read_only=conn.read_only,
    )


@dataclass
class Column:
    name: str
    type: str
    base_type: str
    category: str
    not_null: bool
    has_default: bool
    is_identity: bool
    is_generated: bool
    enum_values: list[str] | None
    comment: str | None
    references: dict[str, str] | None = None


@dataclass
class TableInfo:
    schema: str
    name: str
    kind: str
    oid: int
    columns: list[Column]
    primary_key: list[str]
    can_update: bool
    can_insert: bool
    can_delete: bool
    estimated_rows: int
    columns_by_name: dict[str, Column] = field(init=False)

    def __post_init__(self) -> None:
        self.columns_by_name = {c.name: c for c in self.columns}

    @property
    def qualified(self) -> str:
        return f"{quote_ident(self.schema)}.{quote_ident(self.name)}"

    @property
    def editable(self) -> bool:
        return self.kind in ("table", "partitioned") and bool(self.primary_key)

    def column(self, name: str) -> Column:
        try:
            return self.columns_by_name[name]
        except KeyError:
            raise CatalogError(f"Unknown column {name!r}") from None


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


async def check_host_allowed(host: str, port: int) -> None:
    """Block private, loopback and link-local targets unless explicitly allowed (SSRF)."""
    if get_settings().allow_private_db_hosts:
        return
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ConnectionConfigError(f"Cannot resolve host {host!r}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ConnectionConfigError("Connections to private network addresses are disabled")


class FilterIn(BaseModel):
    column: str
    op: Literal[
        "eq",
        "neq",
        "lt",
        "lte",
        "gt",
        "gte",
        "contains",
        "not_contains",
        "starts_with",
        "is_null",
        "not_null",
    ]
    value: str | None = None


class SortIn(BaseModel):
    column: str
    desc: bool = False


class RowChange(BaseModel):
    pk: dict[str, str | None]
    values: dict[str, str | None]
    expected: dict[str, str | None] | None = None


class RowInsert(BaseModel):
    values: dict[str, str | None]


class RowDelete(BaseModel):
    pk: dict[str, str | None]
    expected: dict[str, str | None] | None = None


class ComputedColumnIn(BaseModel):
    name: str
    formula: str
    position: int = 0


def to_json_value(value: Any) -> Any:
    """Convert database values to JSON values that keep numbers numeric where safe."""
    import json
    import math
    import uuid as uuid_module
    from datetime import date, datetime, time, timedelta
    from decimal import Decimal

    max_safe = 2**53 - 1
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        return value if abs(value) <= max_safe else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        if value.is_finite() and len(value.as_tuple().digits) <= 15:
            return float(value)
        return str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, timedelta | uuid_module.UUID):
        return str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return "\\x" + bytes(value).hex()
    if isinstance(value, list | tuple | dict):
        return json.dumps(value, default=str, ensure_ascii=False)
    return str(value)


class BaseProvider(ABC):
    kind: str = "base"
    label: str = "Base"
    default_port: int = 0
    supports_schemas: bool = True
    supports_view_creation: bool = False

    def __init__(self, connection_id: uuid.UUID, config: ConnectionConfig) -> None:
        self.connection_id = connection_id
        self.config = config

    async def start(self) -> None:
        """Open pools / clients."""
        return None

    async def close(self) -> None:
        """Close pools / clients."""
        return None

    @abstractmethod
    def acquire(self) -> AbstractAsyncContextManager[Any]:
        """Yield a driver connection for one request."""

    @abstractmethod
    async def test(self) -> str:
        """Return the server version, raising on failure."""

    @abstractmethod
    async def list_schemas(self, conn: Any) -> list[str]: ...

    @abstractmethod
    async def list_tables(self, conn: Any, schema: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def table_info(self, conn: Any, schema: str, table: str) -> TableInfo: ...

    @abstractmethod
    async def fetch_rows(
        self,
        conn: Any,
        info: TableInfo,
        *,
        offset: int,
        limit: int,
        filters: list[FilterIn],
        sort: list[SortIn],
    ) -> dict[str, Any]: ...

    @abstractmethod
    async def apply_changes(
        self,
        conn: Any,
        info: TableInfo,
        updates: list[RowChange],
        inserts: list[RowInsert],
        deletes: list[RowDelete],
    ) -> dict[str, Any]: ...

    @abstractmethod
    async def run_query(self, conn: Any, sql: str, row_limit: int) -> dict[str, Any]: ...

    async def create_view(
        self, conn: Any, info: TableInfo, name: str, columns: list[ComputedColumnIn], replace: bool
    ) -> None:
        raise ProviderError("This database does not support creating views from the editor")


__all__ = [
    "BaseProvider",
    "CatalogError",
    "ChangeFailed",
    "Column",
    "ComputedColumnIn",
    "ConnectionConfig",
    "ConnectionConfigError",
    "EditConflict",
    "FilterIn",
    "ProviderError",
    "RowChange",
    "RowDelete",
    "RowInsert",
    "SSL_MODES",
    "SortIn",
    "TableInfo",
    "check_host_allowed",
    "config_from_model",
    "quote_ident",
    "to_json_value",
]
