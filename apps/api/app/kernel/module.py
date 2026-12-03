"""Module contract: every feature outside the kernel is a replaceable module."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI

    from app.config import Settings
    from app.kernel.container import Container


@dataclass(frozen=True)
class ModuleContext:
    app: FastAPI
    container: Container
    router: APIRouter
    settings: Settings


class Module:
    """A block that can be replaced by a plugin with the same id.

    register() is synchronous and runs while the application is built (routers,
    services). startup/shutdown run inside the lifespan and may be asynchronous.
    """

    id: str = ""
    order: int = 100
    depends_on: tuple[str, ...] = ()

    def register(self, context: ModuleContext) -> None:
        return None

    async def startup(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    def describe(self) -> dict[str, object]:
        return {
            "id": self.id,
            "order": self.order,
            "depends_on": list(self.depends_on),
            "class": f"{type(self).__module__}:{type(self).__name__}",
        }
