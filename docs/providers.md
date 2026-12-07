# Database providers

The editor does not talk to a database dialect directly. Every connection has a **kind**
and is served by a provider class in `apps/api/app/providers/`; the API for the web client
is the same for all kinds.

## Built-in providers

| kind | Driver | Status |
|---|---|---|
| `postgres` | asyncpg | production, covered by the existing test suite |
| `mysql` | aiomysql | works with MySQL 8 / MariaDB 10.11+; tested against MariaDB 11 |
| `mssql` | pymssql | experimental, no live SQL Server in CI yet |

New connections carry `kind`, `host`, `port`, `database`, credentials and the
read-only flag. The kind is stored in `db_connections.kind` (migration
`c1d2e3f4a5b6`); existing rows default to `postgres`. The connection dialog offers the
registered kinds and sets their default port.

## What a provider implements

`app/providers/base.py` defines `BaseProvider`:

- `start`/`close` — pools or clients;
- `acquire` — one driver connection per request;
- `test` — connect and return the server version;
- `list_schemas`, `list_tables`, `table_info` — catalog introspection;
- `fetch_rows` — server-side paging, sorting, filters, a count estimate;
- `apply_changes` — updates, inserts and deletes in one transaction with
  optimistic checks;
- `run_query` — a read-only ad-hoc query for the SQL console;
- `create_view` — optional; PostgreSQL implements computed views with
  `security_invoker`, other providers report the capability as unsupported.

Providers return the shared `Column`/`TableInfo` models, so the sheet editor, filters,
computed columns and the sidebar tree work the same way.

## Plugins

A provider can live outside this repository. Subclass `BaseProvider`, implement the
methods above, and publish the class through the `thule.db_providers` entry point:

```toml
# pyproject.toml of the plugin package
[project.entry-points."thule.db_providers"]
oracle = "thule_oracle:OracleProvider"
```

or point the server at it without packaging:

```bash
THULE_DB_PROVIDERS=thule_oracle:OracleProvider
```

Minimal Oracle skeleton (thin `oracledb`, no Oracle client needed):

```python
import oracledb
from app.providers.base import BaseProvider, ConnectionConfig

class OracleProvider(BaseProvider):
    kind = "oracle"
    label = "Oracle"
    default_port = 1521
    supports_schemas = True
    supports_view_creation = False

    async def start(self) -> None:
        self._pool = await oracledb.create_pool_async(
            user=self.config.username, password=self.config.password,
            dsn=f"{self.config.host}:{self.config.port}/{self.config.database}",
        )

    # acquire(), test(), list_schemas(), ... implement the same contract.
```

The provider list (`GET /api/connections/providers`) is built from the registry, so a
plugin appears in the connection dialog automatically. `kind` is free-form on the API and
validated against the registry.

## Security notes

- Connecting requires the `editor` role in the workspace; changes additionally refuse
  read-only connections.
- Providers must call `check_host_allowed` before connecting (SSRF protection; the
  setting `THULE_ALLOW_PRIVATE_DB_HOSTS` controls private targets).
- Identifiers come from the catalog and are quoted; values are always bound parameters.
- The SQL console is read-only: PostgreSQL uses a read-only transaction, MySQL a
  read-only transaction plus a statement whitelist, SQL Server a statement whitelist.

## Not done yet

The control-plane database (users, workbooks, connections metadata) is still
PostgreSQL-only. Removing that dependency is a separate migration (portable column
types, upserts, and Alembic variants for SQLite/MySQL) and is not part of this branch.
