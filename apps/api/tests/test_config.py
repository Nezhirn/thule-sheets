import pytest

from app.config import Settings


def test_database_url_is_assembled_from_components() -> None:
    settings = Settings(
        db_host="db.example",
        db_port=6543,
        db_name="data",
        db_user="user",
        db_password="p@ss/word",
    )
    assert settings.legacy_database_url is None
    assert settings.database_url.host == "db.example"
    assert settings.database_url.port == 6543
    assert settings.database_url.database == "data"
    assert settings.database_url.username == "user"
    assert settings.database_url.password == "p@ss/word"


def test_legacy_database_url_is_rejected_without_leaking_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "THULE_DATABASE_URL",
        "postgresql+asyncpg://thule:super-secret@127.0.0.1:5432/old",
    )
    with pytest.raises(ValueError, match="THULE_DATABASE_URL is no longer supported") as exc:
        Settings()
    assert "super-secret" not in str(exc.value)
