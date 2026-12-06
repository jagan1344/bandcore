"""Environment-based configuration. No secrets have defaults."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BONDCORE_", env_file=".env", extra="ignore")

    env: str = "local"
    # runtime connection: a role limited to row access on the BondCore tables (see docker/postgres/roles.sql)
    database_url: SecretStr = Field(..., description="SQLAlchemy URL, e.g. postgresql+psycopg://user:pass@host/db")
    # schema owner used only for migrations; falls back to database_url when not set (SQLite demo, tests)
    migration_database_url: SecretStr | None = None
    admin_api_key: SecretStr | None = None
    # read-only endpoints without credentials; off unless explicitly enabled
    allow_anonymous_read: bool = False

    # dashboard sign-in sessions
    session_ttl_s: int = 8 * 3600  # absolute lifetime
    session_idle_s: int = 30 * 60  # expires after this long without a request
    login_failure_window_s: int = 15 * 60
    login_max_failures_per_user: int = 5  # failed attempts per username in the window (reset by a success)
    login_max_failures_per_ip: int = 20  # failed attempts per client address in the window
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

    # Manual file import (see marketdata/import_rules.py and MARKET_DATA_SOURCES.md). The date floors are
    # hard rules; everything named warn_* only marks rows WARNING. Invalid values stop start-up.
    import_min_date: date = date(1992, 1, 1)
    import_min_date_by_provider: dict[str, date] = Field(default_factory=lambda: {"FBIL": date(2018, 3, 31)})
    import_warn_yield_min: Decimal = Decimal("0.02")
    import_warn_yield_max: Decimal = Decimal("0.15")
    # per instrument class: {"FIXED": {"min": 50, "max": 150}, ...}; null means no bound on that side
    import_warn_price_bands: dict[str, dict[str, Decimal | None]] = Field(default_factory=lambda: {
        "FIXED": {"min": Decimal(50), "max": Decimal(150)},
        "TBILL": {"min": Decimal(80), "max": Decimal(100)},
        "ZERO": {"min": None, "max": Decimal(100)},
    })
    import_warn_settlement_days: int = Field(default=7, ge=0)
    import_unmatched_policy: Literal["store", "reject"] = "store"

    @field_validator("import_min_date_by_provider")
    @classmethod
    def _check_provider_floors(cls, v: dict[str, date]) -> dict[str, date]:
        bad = [k for k in v if k not in ("CCIL", "FBIL", "MANUAL")]
        if bad:
            raise ValueError(f"unknown provider code(s) {bad}; allowed: CCIL, FBIL, MANUAL")
        return v

    @field_validator("import_warn_price_bands")
    @classmethod
    def _check_bands(cls, v: dict[str, dict[str, Decimal | None]]) -> dict[str, dict[str, Decimal | None]]:
        for cls_name, band in v.items():
            if cls_name not in ("FIXED", "TBILL", "ZERO", "OTHER"):
                raise ValueError(f"unknown instrument class '{cls_name}'; allowed: FIXED, TBILL, ZERO, OTHER")
            if set(band) - {"min", "max"}:
                raise ValueError(f"band for {cls_name} may only have 'min' and 'max'")
            lo, hi = band.get("min"), band.get("max")
            for x in (lo, hi):
                if x is not None and not x.is_finite():
                    raise ValueError(f"band for {cls_name} must be finite numbers")
            if lo is not None and hi is not None and lo >= hi:
                raise ValueError(f"band for {cls_name}: min {lo} must be below max {hi}")
        return v

    @model_validator(mode="after")
    def _check_yield_band(self) -> "Settings":
        lo, hi = self.import_warn_yield_min, self.import_warn_yield_max
        if not (lo.is_finite() and hi.is_finite()) or lo >= hi:
            raise ValueError(f"BONDCORE_IMPORT_WARN_YIELD_MIN ({lo}) must be a number below BONDCORE_IMPORT_WARN_YIELD_MAX ({hi})")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
