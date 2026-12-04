from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="THULE_",
        env_file=".env",
        extra="ignore",
        # ValidationError must not echo the legacy DSN (it may contain a password).
        hide_input_in_errors=True,
    )

    environment: Literal["dev", "prod"] = "dev"

    # Control-plane PostgreSQL. The URL is assembled in the container from these
    # values instead of storing a DSN in the environment.
    db_host: str = "127.0.0.1"
    db_port: int = 55432
    db_name: str = "thule_sheets"
    db_user: str = "thule"
    db_password: str = "thule"
    # Removed in favour of THULE_DB_*; kept only to fail loudly instead of silently
    # connecting to the default database after an upgrade.
    legacy_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("THULE_DATABASE_URL", "THULE_LEGACY_DATABASE_URL"),
        exclude=True,
    )
    # Disable pooling when the event loop changes between uses (tests).
    db_pool: bool = True

    secret_key: str = Field(default="dev-secret-change-me-0123456789abcdef", min_length=16)
    # Fernet key (urlsafe base64, 32 bytes) for stored database passwords.
    encryption_key: str = "Q2hhbmdlLW1lLWRldi1rZXktMzItYnl0ZXMtbG9uZyE="

    access_token_ttl_minutes: int = 60 * 24 * 7
    cookie_name: str = "thule_session"
    cookie_secure: bool = False

    max_upload_mb: int = 20

    # External PostgreSQL connections.
    allow_private_db_hosts: bool = False
    db_statement_timeout_ms: int = 15_000
    db_query_row_limit: int = 10_000
    db_page_size_max: int = 1_000

    # Realtime collaboration. Workbooks opt in one by one; the server needs Redis for
    # cross-worker fan-out and for assigning operation revisions.
    live_enabled: bool = True
    # auto: Redis when reachable, in-process broker otherwise; memory: never use Redis;
    # redis: require Redis (the install page reports an error when it is down).
    live_backend: Literal["auto", "memory", "redis"] = "auto"
    redis_url: str = "redis://127.0.0.1:6379/0"
    # Optional secret that allows re-running /install on an existing installation.
    install_token: str | None = None
    # How often queued live operations are written to PostgreSQL (one multi-row INSERT).
    live_flush_ms: int = 300
    # How long a client may wait before compacting applied operations into a snapshot.
    live_compact_ms: int = 3000
    # How often an open live socket re-checks the user's access; per-message checks
    # protect writes, this bounds how long a revoked reader still receives operations.
    live_auth_recheck_s: int = 10

    # Modules loaded in addition to the built-ins (module:Class, comma separated) and
    # built-in modules switched off by id. Plugins can replace a built-in with the same id.
    extra_modules: str = ""
    disabled_modules: str = ""

    @model_validator(mode="after")
    def _reject_legacy_database_url(self) -> "Settings":
        if self.legacy_database_url:
            raise ValueError(
                "THULE_DATABASE_URL is no longer supported. Set THULE_DB_HOST, "
                "THULE_DB_PORT, THULE_DB_NAME, THULE_DB_USER and THULE_DB_PASSWORD."
            )
        return self

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.db_user,
            password=self.db_password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    # Built SPA served by the API (single-container deployment).
    static_dir: Path | None = None


DEV_SECRET_KEY = "dev-secret-change-me-0123456789abcdef"
DEV_ENCRYPTION_KEY = "Q2hhbmdlLW1lLWRldi1rZXktMzItYnl0ZXMtbG9uZyE="


def validate_production(settings: "Settings") -> None:
    if settings.environment != "prod":
        return
    if settings.secret_key == DEV_SECRET_KEY or settings.encryption_key == DEV_ENCRYPTION_KEY:
        raise RuntimeError("SECRET_KEY and ENCRYPTION_KEY must be set in production")
    if not settings.cookie_secure:
        raise RuntimeError("COOKIE_SECURE must be true in production")


@lru_cache
def get_settings() -> Settings:
    return Settings()
