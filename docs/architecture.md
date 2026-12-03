# Kernel and modules

The server is split into a small **kernel** and feature **modules**. A module can be
replaced by a plugin with the same id, disabled, or extended from a separate package
without changing the kernel.

## Kernel

`app/kernel/` is the only non-replaceable part:

- settings (`app/config.py`) and the service container (`Container`);
- module discovery and ordering (entry points, `THULE_EXTRA_MODULES`,
  `THULE_DISABLED_MODULES`);
- HTTP plumbing: the `/api` router, `/api/health`, `/api/modules`, security headers,
  SPA mount;
- shared lifecycle: startup in module order, shutdown in reverse, closing database
  and provider pools.

Everything else — authentication, workspaces, workbooks, files/import-export, live
collaboration, PostgreSQL table connections, install/config — is a module in
`app/modules/`. The built-in classes are defaults, not special cases.

## Module contract

```python
from app.kernel import Module, ModuleContext

class BillingModule(Module):
    id = "billing"              # unique; same id replaces the built-in
    order = 60                  # route registration order
    depends_on = ("workbooks",) # optional, checked for missing modules/cycles

    def register(self, context: ModuleContext) -> None:
        context.router.include_router(billing_router)
        context.container.register("billing.service", BillingService())

    async def startup(self) -> None: ...
    async def shutdown(self) -> None: ...
```

- `register` runs while the app is built: include routers, register services.
- `startup`/`shutdown` run in the lifespan; `depends_on` controls order.
- Registration order matters for route conflicts: `files` (order 10) is mounted before
  `workbooks` (order 20), so `/workbooks/import` cannot be captured by
  `/workbooks/{id}`.

## Plugins

Publish a module through the entry point group `thule.modules`:

```toml
[project.entry-points."thule.modules"]
billing = "thule_billing:BillingModule"
```

or load it explicitly:

```bash
THULE_EXTRA_MODULES=thule_billing:BillingModule
# turn off a block, e.g. files:
THULE_DISABLED_MODULES=files
```

Plugins are loaded after the built-ins and replace a module with the same id. A
plugin must provide the same public API (routes and registered services) to be a
drop-in replacement. The current modules are listed at `GET /api/modules`.

## Services

The container is name-based:

```python
context.container.register("billing.service", service, override=True)
service = context.container.get("billing.service")
```

The built-in auth module registers `auth.service` (password hashing and session
tokens, see `app/services/auth.py`). The shared dependencies and the live WebSocket
look it up, so an auth plugin can replace the token format without touching other
modules, as long as it registers the same service contract.

Database providers are a second plugin registry (`thule.db_providers`), independent
of modules: a connection kind can be added without replacing the connections module.
Live transport currently lives inside the live module; replacing the module replaces
it.

## What stays in the kernel

- Settings and the service container.
- SQLAlchemy engine/session used by the built-in modules (a metadata-database
  plugin is a later step; the engine is shared, not a module).
- Password/token primitives in `app/security.py` are the default implementation of
  `auth.service`.
- HTTP plumbing and the SPA mount.

If a plugin replaces a module, it owns that module's routes, database access and
services. The kernel does not import feature routers directly; it imports the
built-in module catalog in `app/main.py`.
