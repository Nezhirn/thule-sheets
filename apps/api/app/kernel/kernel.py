"""Application kernel: builds the app from modules and owns only cross-cutting parts.

Core responsibilities: settings, the service container, module discovery/ordering,
HTTP plumbing (security headers, health, SPA) and shutdown of shared resources. Every
feature lives in a module and can be replaced by a plugin with the same module id.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import Settings, validate_production
from app.db import engine
from app.kernel.container import Container
from app.kernel.module import Module, ModuleContext
from app.providers import manager

log = logging.getLogger(__name__)


class KernelError(RuntimeError):
    pass


class Kernel:
    def __init__(self, settings: Settings, builtin_modules: Iterable[Module]) -> None:
        self.settings = settings
        self._builtin = list(builtin_modules)
        self.container = Container()
        self.modules: list[Module] = []

    def create_app(self) -> FastAPI:
        app = FastAPI(
            title="Thule Sheets API",
            version="0.1.0",
            lifespan=self._lifespan,
            docs_url="/api/docs",
            openapi_url="/api/openapi.json",
        )
        self.container.register("settings", self.settings, override=True)
        self.modules = self._resolve_modules()
        api = APIRouter(prefix="/api")
        context = ModuleContext(
            app=app, container=self.container, settings=self.settings, router=api
        )
        for module in self.modules:
            module.register(context)

        @api.get("/health", tags=["meta"])
        async def health() -> dict[str, str]:
            return {"status": "ok"}

        @api.get("/modules", tags=["meta"])
        async def modules() -> list[dict[str, object]]:
            return [module.describe() for module in self.modules]

        app.include_router(api)
        app.state.container = self.container
        app.state.modules = [module.describe() for module in self.modules]

        @app.middleware("http")
        async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
            response: Response = await call_next(request)
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("Referrer-Policy", "same-origin")
            response.headers.setdefault("X-Frame-Options", "DENY")
            return response

        if self.settings.static_dir and self.settings.static_dir.is_dir():
            _mount_spa(app, self.settings.static_dir)
        return app

    @asynccontextmanager
    async def _lifespan(self, _: FastAPI) -> AsyncIterator[None]:
        validate_production(self.settings)
        started: list[Module] = []
        try:
            for module in self.modules:
                await module.startup()
                started.append(module)
            yield
        finally:
            for module in reversed(started):
                await module.shutdown()
            await manager.close_all()
            await engine.dispose()

    def _resolve_modules(self) -> list[Module]:
        candidates: dict[str, Module] = {}
        for module in self._builtin:
            self._validate(module)
            candidates[module.id] = module

        for entry in _entry_points():
            try:
                factory = entry.load()
                module = factory() if isinstance(factory, type) else factory
                self._validate(module)
                if module.id in candidates:
                    log.info("module %s is replaced by entry point %s", module.id, entry.name)
                candidates[module.id] = module
            except Exception:  # pragma: no cover - a broken plugin must not kill startup
                log.exception("cannot load module entry point %s", entry.name)

        for spec in _split(self.settings.extra_modules):
            try:
                module = _load_spec(spec)
                self._validate(module)
                if module.id in candidates:
                    log.info("module %s is replaced by %s", module.id, spec)
                candidates[module.id] = module
            except Exception:
                log.exception("cannot load module %s", spec)

        disabled = set(_split(self.settings.disabled_modules))
        chosen = {name: module for name, module in candidates.items() if name not in disabled}
        return _order_modules(chosen)

    @staticmethod
    def _validate(module: object) -> None:
        if not isinstance(module, Module):
            raise KernelError(f"{module!r} is not a Module")
        if not module.id:
            raise KernelError(f"{module!r} has no id")


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _load_spec(spec: str) -> Module:
    module_name, _, class_name = spec.partition(":")
    if not module_name or not class_name:
        raise KernelError(f"Module spec must be module:Class, got {spec!r}")
    module = importlib.import_module(module_name)
    factory = getattr(module, class_name)
    instance = factory() if isinstance(factory, type) else factory
    if not isinstance(instance, Module):
        raise KernelError(f"{spec!r} did not produce a Module")
    return instance


def _entry_points() -> list[importlib.metadata.EntryPoint]:
    try:
        return list(importlib.metadata.entry_points(group="thule.modules"))
    except Exception:  # pragma: no cover - old Python / broken metadata
        return []


def _order_modules(modules: dict[str, Module]) -> list[Module]:
    """Topological order with (order, id) as tie-breaker."""
    pending = {name: set(module.depends_on) for name, module in modules.items()}
    for name, deps in pending.items():
        missing = deps - modules.keys()
        if missing:
            raise KernelError(f"Module {name!r} depends on missing {sorted(missing)}")
    result: list[Module] = []
    while pending:
        ready = [name for name, deps in pending.items() if not deps]
        if not ready:
            raise KernelError(f"Module dependency cycle: {sorted(pending)}")
        ready.sort(key=lambda name: (modules[name].order, name))
        for name in ready:
            result.append(modules[name])
            del pending[name]
        for deps in pending.values():
            deps.difference_update(ready)
    return result


def _mount_spa(app: FastAPI, static_dir: Path) -> None:
    app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")
    index = static_dir / "index.html"
    root = static_dir.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        candidate = (static_dir / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
