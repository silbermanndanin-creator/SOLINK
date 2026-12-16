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
    # Video relay (MediaMTX). Empty relay URL disables live/recorded video features.
    media_relay_api_url: str = ""          # e.g. http://mediamtx:9997
    media_relay_hls_url: str = ""          # e.g. http://mediamtx:8888
    media_relay_playback_url: str = ""     # e.g. http://mediamtx:9996
    media_relay_user: str = "storevision"
    media_relay_password: str = ""
    recordings_dir: Path = Path("/recordings")  # same volume MediaMTX records into
    max_clip_seconds: int = 900
    # Evidence share links: longest allowed lifetime, and the public origin used to build link URLs
    # (e.g. https://storevision.example.com). Empty = return a relative path.
    share_link_max_hours: int = 168
    public_base_url: str = ""
    record_segment_seconds: int = 300
    # Camera pull script as the relay sees it (deploy/mediamtx/sv-pull.sh; mounted at /sv-pull.sh by docker-compose)
    media_pull_script: str = "/sv-pull.sh"
    # Recording storage guard (checked every maintenance run). When recordings exceed recording_max_gb, or free space
    # on the recordings disk drops below recording_min_free_gb, the oldest footage not on a retention hold is deleted
    # first. 0 disables the size cap. On Docker Desktop the free-space figure is that of Docker's virtual disk, not the
    # Windows drive, so set the size cap there.
    recording_max_gb: float = 0
    recording_min_free_gb: float = 10
    # Cameras set to record during trading hours start this many minutes before opening and stop this many after closing.
    record_trading_margin_minutes: int = 30
    # On-premises video analytics (Phase 4). Models are fetched by scripts/fetch-models.sh (pinned SHA-256).
    models_dir: Path = Path("./data/models")
    analytics_detector: str = "yolox_tiny"       # yolox_nano | yolox_tiny | yolox_s (Apache-2.0)
    analytics_sample_fps: float = 2.0             # frames per second sampled from recordings for analysis
    analytics_threads: int = 2                    # CPU threads for inference
    analytics_batch_segments: int = 20            # most segments analysed per job run
    camera_offline_after_seconds: int = 90

    @property
    def media_enabled(self) -> bool:
        return bool(self.media_relay_api_url)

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
        if self.media_relay_api_url and (len(self.media_relay_password) < 16 or "change-me" in self.media_relay_password):
            problems.append("SV_MEDIA_RELAY_PASSWORD must be a random value of at least 16 characters")
        if not self.cookie_secure:
            problems.append("SV_COOKIE_SECURE must be true in production (serve over HTTPS)")
        if problems:
            raise ValueError("insecure production configuration: " + "; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
