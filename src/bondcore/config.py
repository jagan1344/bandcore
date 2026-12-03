"""Environment-based configuration. No secrets have defaults."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BONDCORE_", env_file=".env", extra="ignore")

    env: str = "local"
    database_url: SecretStr = Field(..., description="SQLAlchemy URL, e.g. postgresql+psycopg://user:pass@host/db")
    admin_api_key: SecretStr | None = None
    # optional key for the dashboard's server-side proxy; granted the analyst role (read, price, import, fit, scenarios)
    ui_api_key: SecretStr | None = None
    allow_anonymous_read: bool = True  # read-only endpoints without a key (local deployments)
    cors_origins: str = "http://localhost:3000"
    rate_limit_per_minute: int = 240
    warm_analytics_cache: bool = True
    rate_limit_burst: int = 60
    data_dir: Path = PROJECT_ROOT / "data"
    log_level: str = "INFO"
    log_json: bool = True

    # RBI connector
    rbi_base_url: str = "https://www.rbi.org.in"
    rbi_min_request_interval_s: float = 2.0
    rbi_timeout_s: float = 45.0
    rbi_user_agent: str = "BondCore/1.0 (research; low-rate; contact: local operator)"
    daily_poll_enabled: bool = False  # RSS poll loop inside the API process
    daily_poll_interval_s: int = 3600

    # Intraday provider (only if an authorised provider is configured)
    intraday_provider: str | None = None
    intraday_endpoint: str | None = None
    intraday_api_key: SecretStr | None = None
    intraday_poll_interval_s: float = 5.0

    # Freshness thresholds (seconds) per data category
    live_max_age_s: int = 15
    delayed_max_age_s: int = 20 * 60


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
