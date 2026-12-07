"""Built-in modules; plugins can replace any of them by id."""

from app.modules.builtin import (
    AuthModule,
    ConnectionsModule,
    FilesModule,
    InstallModule,
    LiveModule,
    WorkbooksModule,
    WorkspacesModule,
    builtin_modules,
)

__all__ = [
    "AuthModule",
    "ConnectionsModule",
    "FilesModule",
    "InstallModule",
    "LiveModule",
    "WorkbooksModule",
    "WorkspacesModule",
    "builtin_modules",
]
