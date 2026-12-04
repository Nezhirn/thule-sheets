"""Database providers: pluggable access to PostgreSQL, MySQL/MariaDB and plugins."""

from app.providers.base import (
    BaseProvider,
    CatalogError,
    ChangeFailed,
    Column,
    ComputedColumnIn,
    ConnectionConfig,
    ConnectionConfigError,
    EditConflict,
    FilterIn,
    ProviderError,
    RowChange,
    RowDelete,
    RowInsert,
    SortIn,
    TableInfo,
    config_from_model,
)
from app.providers.registry import available, manager, provider_class, register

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
    "SortIn",
    "TableInfo",
    "available",
    "config_from_model",
    "manager",
    "provider_class",
    "register",
]
