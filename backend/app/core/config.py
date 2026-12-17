"""Application settings, read from environment variables (.env in Docker).

No secret has a default value: the app refuses to start without them, and
refuses obvious placeholder values when ENV=production.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

_PLACEHOLDER_MARKERS = ("change-me", "changeme")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    env: Literal["development", "test", "production"] = "development"
    app_name: str = "PvP Ariary"
    app_version: str = "0.1.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # PostgreSQL
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str
    postgres_user: str
    postgres_password: SecretStr
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # Redis
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_db: int = 0
    redis_password: SecretStr

    # Finance
    # Hour (UTC) of the daily ledger / wallets reconciliation; 0 = 03:00 in Madagascar.
    reconciliation_hour_utc: int = Field(default=0, ge=0, le=23)

    # Chat (comma-separated lists)
    chat_allowed_domains: str = ""  # links to these domains (and subdomains) pass
    chat_banned_words: str = ""  # added to the built-in list, any case or accents

    # Security
    jwt_secret: SecretStr
    access_token_ttl_s: int = 15 * 60  # §8: JWT d'accès de 15 min
    refresh_token_ttl_days: int = 30  # §8: refresh token de 30 jours
    # SMS: "console" writes the OTP code to the logs; refused in production.
    sms_provider: Literal["console"] = "console"
    cors_origins: str = ""  # comma-separated; empty = same-origin only (behind nginx)

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def database_url(self) -> URL:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def chat_allowed_domain_list(self) -> list[str]:
        return [d.strip() for d in self.chat_allowed_domains.split(",") if d.strip()]

    @property
    def chat_banned_word_list(self) -> list[str]:
        return [w.strip() for w in self.chat_banned_words.split(",") if w.strip()]

    @model_validator(mode="after")
    def _check_secrets(self) -> "Settings":
        if len(self.jwt_secret.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters long")
        if self.is_production:
            for name in ("jwt_secret", "postgres_password", "redis_password"):
                value = getattr(self, name).get_secret_value().lower()
                if any(marker in value for marker in _PLACEHOLDER_MARKERS):
                    raise ValueError(f"{name.upper()} still holds a placeholder value")
            if self.sms_provider == "console":
                raise ValueError("SMS_PROVIDER=console is for development only")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # values come from the environment
