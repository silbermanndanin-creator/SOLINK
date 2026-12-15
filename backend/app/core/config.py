"""Application configuration loaded from environment variables (never from source control)."""
from functools import lru_cache
from pathlib import Path

import base64
import binascii

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SV_", extra="ignore")

    environment: str = "development"
    database_url: str = "postgresql+psycopg://storevision:storevision@localhost:5432/storevision"
    redis_url: str = "redis://localhost:6379/0"
    # Used to sign media tokens and other short-lived tokens. MUST be overridden in production.
    secret_key: str = Field(default="dev-insecure-change-me", min_length=16)
    # Fernet key (urlsafe base64, 32 bytes) used to encrypt credentials at rest.
    credential_encryption_key: str = ""
    session_ttl_hours: int = 12
    cookie_secure: bool = False
    data_dir: Path = Path("./data")
    demo_mode: bool = True
    tasks_eager: bool = True
    default_timezone: str = "Australia/Sydney"
    default_currency: str = "AUD"
    login_rate_limit_per_minute: int = 10
    api_rate_limit_per_minute: int = 600
    media_token_ttl_seconds: int = 300
    webhook_tolerance_seconds: int = 300
    log_level: str = "INFO"
    # SMTP for alert/report emails (optional)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True

    @model_validator(mode="after")
    def _production_guard(self) -> "Settings":
        """Refuse to start in production with placeholder or weak secrets."""
        if self.environment != "production":
            return self
        problems = []
        if len(self.secret_key) < 32 or "change-me" in self.secret_key or self.secret_key.startswith("dev-"):
            problems.append("SV_SECRET_KEY must be a random value of at least 32 characters")
        try:
            if len(base64.urlsafe_b64decode(self.credential_encryption_key.encode())) != 32:
                raise ValueError
        except (ValueError, binascii.Error):
            problems.append("SV_CREDENTIAL_ENCRYPTION_KEY must be a Fernet key (32 url-safe base64-encoded bytes)")
        if "change-me" in self.database_url or ":storevision@" in self.database_url:
            problems.append("SV_DATABASE_URL uses a placeholder/default password")
        if not self.cookie_secure:
            problems.append("SV_COOKIE_SECURE must be true in production (serve over HTTPS)")
        if problems:
            raise ValueError("insecure production configuration: " + "; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
