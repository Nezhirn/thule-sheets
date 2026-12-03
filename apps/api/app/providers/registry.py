"""Provider registry and per-connection provider instances.

Built-ins: PostgreSQL and MySQL/MariaDB. Configured DBs add their own class through the
"thule.db_providers" entry point group or THULE_DB_PROVIDERS="module:Class,...".
"""

from __future__ import annotations

import importlib
import importlib.metadata
import logging
import os
import uuid
from typing import Any

from app.providers.base import BaseProvider, ConnectionConfig, ProviderError

log = logging.getLogger(__name__)

_PROVIDERS: dict[str, type[BaseProvider]] = {}
_PLUGINS_LOADED = False


def register(cls: type[BaseProvider]) -> None:
    _PROVIDERS[cls.kind] = cls


def _load_plugins() -> None:
    global _PLUGINS_LOADED
    if _PLUGINS_LOADED:
        return
    _PLUGINS_LOADED = True
    for item in os.environ.get("THULE_DB_PROVIDERS", "").split(","):
        item = item.strip()
        if not item:
            continue
        module_name, _, class_name = item.partition(":")
        try:
            module = importlib.import_module(module_name)
            cls = getattr(module, class_name)
            register(cls)
            log.info("registered database provider %s from %s", cls.kind, item)
        except Exception:  # pragma: no cover - a broken plugin must not kill startup
            log.exception("cannot load database provider %s", item)
    try:
        entries = list(importlib.metadata.entry_points(group="thule.db_providers"))
    except Exception:  # pragma: no cover - old Python / broken metadata
        entries = []
    for entry in entries:
        try:
            cls = entry.load()
            register(cls)
            log.info("registered database provider %s from entry point %s", cls.kind, entry.name)
        except Exception:  # pragma: no cover
            log.exception("cannot load database provider entry point %s", entry.name)


def provider_class(kind: str) -> type[BaseProvider]:
    _load_plugins()
    cls = _PROVIDERS.get(kind)
    if cls is None:
        raise ProviderError(f"Unknown database type {kind!r}")
    return cls


def available() -> list[dict[str, Any]]:
    _load_plugins()
    return [
        {
            "kind": cls.kind,
            "label": cls.label,
            "default_port": cls.default_port,
            "supports_schemas": cls.supports_schemas,
            "supports_view_creation": cls.supports_view_creation,
            "builtin": cls.kind in {"postgres", "mysql", "mssql"},
            "experimental": cls.kind == "mssql",
        }
        for cls in sorted(_PROVIDERS.values(), key=lambda item: item.kind)
    ]


class ProviderManager:
    def __init__(self) -> None:
        self._providers: dict[uuid.UUID, tuple[ConnectionConfig, BaseProvider]] = {}

    async def get(self, connection_id: uuid.UUID, config: ConnectionConfig) -> BaseProvider:
        cached = self._providers.get(connection_id)
        if cached and cached[0] == config:
            return cached[1]
        if cached:
            await cached[1].close()
        cls = provider_class(config.kind)
        provider = cls(connection_id, config)
        await provider.start()
        self._providers[connection_id] = (config, provider)
        return provider

    async def drop(self, connection_id: uuid.UUID) -> None:
        cached = self._providers.pop(connection_id, None)
        if cached:
            await cached[1].close()

    async def close_all(self) -> None:
        providers = list(self._providers.values())
        self._providers.clear()
        for _, provider in providers:
            await provider.close()


manager = ProviderManager()

from app.providers.mssql import MSSQLProvider  # noqa: E402
from app.providers.mysql import MySQLProvider  # noqa: E402
from app.providers.postgres import PostgresProvider  # noqa: E402

register(PostgresProvider)
register(MySQLProvider)
register(MSSQLProvider)

__all__ = ["ProviderManager", "available", "manager", "provider_class", "register"]
