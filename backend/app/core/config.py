"""Application configuration loaded from environment variables (never from source control)."""
from functools import lru_cache
from pathlib import Path

from pydantic import Field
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


@lru_cache
def get_settings() -> Settings:
    return Settings()
