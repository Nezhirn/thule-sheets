import pytest

from app.config import Settings
from app.kernel import Container, Kernel, KernelError, Module, ModuleContext
from app.kernel.kernel import _order_modules
from app.modules import builtin_modules


class PingModule(Module):
    id = "ping"
    order = 1

    def register(self, context: ModuleContext) -> None:
        @context.router.get("/plugin/ping")
        async def ping() -> dict[str, bool]:
            return {"pong": True}


class FilesOverride(Module):
    id = "files"

    def register(self, context: ModuleContext) -> None:
        @context.router.get("/plugin/files")
        async def files() -> dict[str, bool]:
            return {"replaced": True}


class FakeAuth:
    def hash_password(self, password: str) -> str:
        return "hashed"

    def verify_password(self, password: str, password_hash: str) -> bool:
        return True

    def issue_token(self, user_id):  # type: ignore[no-untyped-def]
        return "token"

    def read_token(self, token: str):  # type: ignore[no-untyped-def]
        return None


class AuthOverride(Module):
    id = "auth"

    def register(self, context: ModuleContext) -> None:
        context.container.register("auth.service", FakeAuth(), override=True)

        @context.router.get("/plugin/auth")
        async def auth_probe() -> dict[str, bool]:
            return {"replaced": True}


def test_container_registers_and_overrides() -> None:
    container = Container()
    container.register("x", 1)
    assert container.get("x") == 1
    with pytest.raises(KeyError):
        container.register("x", 2)
    container.register("x", 2, override=True)
    assert container.get("x") == 2
    with pytest.raises(KeyError):
        container.get("missing")


def test_module_order_respects_dependencies_and_order() -> None:
    class A(Module):
        id = "a"
        order = 20

    class B(Module):
        id = "b"
        order = 10

    class C(Module):
        id = "c"
        order = 5
        depends_on = ("a",)

    ordered = [m.id for m in _order_modules({"a": A(), "b": B(), "c": C()})]
    assert ordered.index("a") < ordered.index("c")
    assert ordered.index("b") < ordered.index("a")


def test_cycle_and_missing_dependency_are_rejected() -> None:
    class A(Module):
        id = "a"
        depends_on = ("b",)

    class B(Module):
        id = "b"
        depends_on = ("a",)

    with pytest.raises(KernelError):
        _order_modules({"a": A(), "b": B()})

    class C(Module):
        id = "c"
        depends_on = ("missing",)

    with pytest.raises(KernelError):
        _order_modules({"c": C()})


def test_plugin_module_is_mounted() -> None:
    settings = Settings(extra_modules="tests.test_kernel:PingModule")
    app = Kernel(settings, builtin_modules()).create_app()
    assert any(path == "/api/plugin/ping" for path in app.openapi()["paths"])


def test_plugin_replaces_a_builtin_module() -> None:
    settings = Settings(extra_modules="tests.test_kernel:FilesOverride")
    app = Kernel(settings, builtin_modules()).create_app()
    paths = app.openapi()["paths"]
    assert "/api/plugin/files" in paths
    assert "/api/workbooks/import" not in paths


def test_module_can_be_disabled() -> None:
    settings = Settings(disabled_modules="files")
    app = Kernel(settings, builtin_modules()).create_app()
    paths = app.openapi()["paths"]
    assert "/api/workbooks/import" not in paths
    assert "/api/workbooks" in paths

def test_auth_service_can_be_replaced() -> None:
    settings = Settings(extra_modules="tests.test_kernel:AuthOverride")
    app = Kernel(settings, builtin_modules()).create_app()
    assert isinstance(app.state.container.get("auth.service"), FakeAuth)
    assert "/api/plugin/auth" in app.openapi()["paths"]
    assert "/api/auth/login" not in app.openapi()["paths"]
