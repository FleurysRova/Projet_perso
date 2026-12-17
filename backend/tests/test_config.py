import pytest
from pydantic import ValidationError

from app.core.config import Settings

BASE = {
    "postgres_db": "pvp",
    "postgres_user": "pvp",
    "postgres_password": "a-strong-password",
    "redis_password": "another-strong-password",
    "jwt_secret": "x" * 48,
}


def test_valid_settings_build_asyncpg_url() -> None:
    s = Settings(**BASE)
    assert s.database_url.drivername == "postgresql+asyncpg"
    assert s.database_url.password == "a-strong-password"


def test_password_with_special_chars_is_escaped() -> None:
    s = Settings(**{**BASE, "postgres_password": "p@ss:w/rd"})
    assert "p%40ss%3Aw%2Frd" in s.database_url.render_as_string(hide_password=False)


def test_short_jwt_secret_rejected() -> None:
    with pytest.raises(ValidationError, match="at least 32"):
        Settings(**{**BASE, "jwt_secret": "short"})


def test_placeholder_secret_rejected_in_production() -> None:
    with pytest.raises(ValidationError, match="placeholder"):
        Settings(**{**BASE, "env": "production", "redis_password": "change-me"})


def test_placeholder_secret_allowed_in_development() -> None:
    Settings(**{**BASE, "redis_password": "change-me"})


def test_cors_origins_parsing() -> None:
    s = Settings(**{**BASE, "cors_origins": "https://a.mg, https://b.mg ,"})
    assert s.cors_origin_list == ["https://a.mg", "https://b.mg"]


def test_console_sms_refused_in_production() -> None:
    with pytest.raises(ValidationError, match="SMS_PROVIDER=console"):
        Settings(**{**BASE, "env": "production"})
