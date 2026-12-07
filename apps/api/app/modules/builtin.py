"""Built-in feature modules.

Each class is the default implementation of a block. A plugin can register a module
with the same id through the "thule.modules" entry point or THULE_EXTRA_MODULES and
replace the whole block, including its routes, services and lifecycle.
"""

from __future__ import annotations

from app.kernel.module import Module, ModuleContext
from app.live import broker
from app.routers import auth, connections, files, install, live, workbooks, workspaces
from app.services.auth import DefaultAuthService


class AuthModule(Module):
    id = "auth"
    order = 5

    def register(self, context: ModuleContext) -> None:
        context.container.register("auth.service", DefaultAuthService(), override=True)
        context.router.include_router(auth.router)


class FilesModule(Module):
    # Import routes are registered before "/workbooks/{id}".
    id = "files"
    order = 10

    def register(self, context: ModuleContext) -> None:
        context.router.include_router(files.router)


class WorkbooksModule(Module):
    id = "workbooks"
    order = 20

    def register(self, context: ModuleContext) -> None:
        context.router.include_router(workbooks.router)


class LiveModule(Module):
    id = "live"
    order = 30

    def register(self, context: ModuleContext) -> None:
        context.router.include_router(live.router)

    async def startup(self) -> None:
        await broker.start()

    async def shutdown(self) -> None:
        await broker.stop()


class WorkspacesModule(Module):
    id = "workspaces"
    order = 40

    def register(self, context: ModuleContext) -> None:
        context.router.include_router(workspaces.router)


class ConnectionsModule(Module):
    id = "connections"
    order = 40

    def register(self, context: ModuleContext) -> None:
        context.router.include_router(connections.router)


class InstallModule(Module):
    id = "install"
    order = 50

    def register(self, context: ModuleContext) -> None:
        context.router.include_router(install.router)


def builtin_modules() -> list[Module]:
    return [
        AuthModule(),
        FilesModule(),
        WorkbooksModule(),
        LiveModule(),
        WorkspacesModule(),
        ConnectionsModule(),
        InstallModule(),
    ]
