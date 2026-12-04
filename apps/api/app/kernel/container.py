"""Small service container for the kernel and modules.

Modules register services under names; a plugin can override a name deliberately. The
container is intentionally tiny: no auto-wiring, no reflection, explicit lookups only.
"""

from __future__ import annotations

from typing import Any, TypeVar

T = TypeVar("T")


class Container:
    def __init__(self) -> None:
        self._values: dict[str, Any] = {}

    def register(self, name: str, value: Any, *, override: bool = False) -> None:
        if name in self._values and not override:
            raise KeyError(f"Service {name!r} is already registered")
        self._values[name] = value

    def get(self, name: str) -> Any:
        try:
            return self._values[name]
        except KeyError:
            raise KeyError(f"Service {name!r} is not registered") from None

    def typed(self, name: str, expected: type[T]) -> T:
        value = self.get(name)
        if not isinstance(value, expected):
            raise TypeError(f"Service {name!r} is not a {expected.__name__}")
        return value

    def has(self, name: str) -> bool:
        return name in self._values

    def remove(self, name: str) -> None:
        self._values.pop(name, None)

    @property
    def names(self) -> set[str]:
        return set(self._values)
