"""Normalised PostgreSQL schema.

Design rules
------------
* Market observations (what a provider published) and valuation results
  (what BondCore calculated) live in separate tables and are never mixed.
* Every observation keeps provenance: provider, source URL, raw document hash,
  original text value, normalised value, unit, observation and retrieval times,
  data category and validation status.
* History is append-only; nothing stores "only the latest value".
"""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


# BIGINT on PostgreSQL; INTEGER on SQLite (only "INTEGER PRIMARY KEY" auto-increments there,
# used by the database-free demo). Identical schema on PostgreSQL.
BIGID = BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------------- enums
class DataCategory(str, enum.Enum):
    HISTORICAL_OBSERVED = "HISTORICAL_OBSERVED"  # actual published market observation (e.g. auction cut-off)
    BENCHMARK = "BENCHMARK"  # published benchmark (FBIL / CCIL curve values)
    DAILY_CURVE = "DAILY_CURVE"  # official daily curve
    INTRADAY = "INTRADAY"  # authorised intraday provider
    MODEL_DERIVED = "MODEL_DERIVED"  # computed by BondCore from observations (e.g. fitted curve)
    SYNTHETIC = "SYNTHETIC"  # stress-test / demonstration data


class ValidationStatus(str, enum.Enum):
    VALID = "VALID"
    WARNING = "WARNING"
    REJECTED = "REJECTED"


class AccessMode(str, enum.Enum):
    AUTOMATED = "AUTOMATED"  # permitted automated retrieval implemented
    MANUAL_IMPORT = "MANUAL_IMPORT"  # user downloads files and imports them
    UNCONFIGURED = "UNCONFIGURED"  # connector implemented, no credentials / subscription


class HealthStatus(str, enum.Enum):
    UP = "UP"
    DEGRADED = "DEGRADED"
    DOWN = "DOWN"
    UNCONFIGURED = "UNCONFIGURED"
    MANUAL = "MANUAL"


class JobStatus(str, enum.Enum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"


class Role(str, enum.Enum):
    VIEWER = "viewer"
    ANALYST = "analyst"
    ADMIN = "admin"


def _enum(e):
    return Enum(e, native_enum=False, length=32, validate_strings=True)


TS = DateTime(timezone=True)


# --------------------------------------------------------------------------- reference data
class Issuer(Base):
    __tablename__ = "issuers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    issuer_type: Mapped[str] = mapped_column(String(50), default="SOVEREIGN")
    country: Mapped[str] = mapped_column(String(2), default="IN")


class Provider(Base):
    __tablename__ = "market_data_providers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    homepage: Mapped[str | None] = mapped_column(String(300))
    access_mode: Mapped[AccessMode] = mapped_column(_enum(AccessMode))
    publication_frequency: Mapped[str] = mapped_column(String(100))
    terms_url: Mapped[str | None] = mapped_column(String(300))
    terms_summary: Mapped[str] = mapped_column(Text)
    data_categories: Mapped[list] = mapped_column(JSON, default=list)
    expected_max_age_hours: Mapped[int] = mapped_column(Integer, default=24 * 8)


class Bond(Base):
    __tablename__ = "bonds"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    security_code: Mapped[str] = mapped_column(String(80), unique=True)  # e.g. "6.57% GS 2033" or "91D TB 2027-03-04"
    isin: Mapped[str | None] = mapped_column(String(12), unique=True)  # only when published by a source
    name: Mapped[str] = mapped_column(String(200))
    issuer_id: Mapped[int] = mapped_column(ForeignKey("issuers.id"))
    bond_type: Mapped[str] = mapped_column(String(16))  # FIXED / ZERO / TBILL / FRB (unsupported for pricing)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    face_value: Mapped[Decimal] = mapped_column(Numeric(20, 6), default=Decimal(100))
    coupon_rate: Mapped[Decimal] = mapped_column(Numeric(12, 8))  # decimal fraction
    frequency: Mapped[int] = mapped_column(Integer, default=2)
    issue_date: Mapped[date | None] = mapped_column(Date)
    first_coupon_date: Mapped[date | None] = mapped_column(Date)
    maturity_date: Mapped[date] = mapped_column(Date)
    day_count: Mapped[str] = mapped_column(String(16))
    business_day_convention: Mapped[str] = mapped_column(String(24), default="UNADJUSTED")
    calendar: Mapped[str] = mapped_column(String(40), default="WEEKENDS_ONLY")
    redemption: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(100))
    yield_convention: Mapped[str] = mapped_column(String(16), default="COMPOUNDED")
    settlement_days: Mapped[int] = mapped_column(Integer, default=1)
    priceable: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str | None] = mapped_column(Text)
    source_provider_id: Mapped[int | None] = mapped_column(ForeignKey("market_data_providers.id"))
    source_url: Mapped[str | None] = mapped_column(String(400))
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now(), onupdate=func.now())

    issuer: Mapped[Issuer] = relationship()
    __table_args__ = (
        CheckConstraint("face_value > 0", name="ck_bond_face_positive"),
        CheckConstraint("coupon_rate >= 0 AND coupon_rate < 1", name="ck_bond_coupon_decimal"),
        CheckConstraint("frequency IN (0,1,2,4,12)", name="ck_bond_frequency"),
        Index("ix_bonds_maturity", "maturity_date"),
    )


class CouponSchedule(Base):
    __tablename__ = "coupon_schedules"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    bond_id: Mapped[int] = mapped_column(ForeignKey("bonds.id", ondelete="CASCADE"))
    accrual_start: Mapped[date] = mapped_column(Date)
    accrual_end: Mapped[date] = mapped_column(Date)
    payment_date: Mapped[date] = mapped_column(Date)
    coupon_per_100: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    is_regular: Mapped[bool] = mapped_column(Boolean)
    generated_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    __table_args__ = (UniqueConstraint("bond_id", "accrual_end", name="uq_coupon_bond_end"),)


# --------------------------------------------------------------------------- ingestion & provenance
class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("market_data_providers.id"))
    job_type: Mapped[str] = mapped_column(String(60))
    parameters: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus), default=JobStatus.RUNNING)
    started_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(TS)
    documents_fetched: Mapped[int] = mapped_column(Integer, default=0)
    records_parsed: Mapped[int] = mapped_column(Integer, default=0)
    records_inserted: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    rejected: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    triggered_by: Mapped[str] = mapped_column(String(80), default="system")
    provider: Mapped[Provider] = relationship()


class RawDocument(Base):
    __tablename__ = "raw_documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("market_data_providers.id"))
    source_url: Mapped[str] = mapped_column(String(500))
    source_identifier: Mapped[str | None] = mapped_column(String(120))  # e.g. RBI press release number
    title: Mapped[str | None] = mapped_column(String(400))
    published_date: Mapped[date | None] = mapped_column(Date)
    retrieved_at: Mapped[datetime] = mapped_column(TS)
    sha256: Mapped[str] = mapped_column(String(64))
    content_type: Mapped[str | None] = mapped_column(String(100))
    storage_path: Mapped[str] = mapped_column(String(400))
    ingestion_job_id: Mapped[int | None] = mapped_column(ForeignKey("ingestion_jobs.id"))
    __table_args__ = (UniqueConstraint("provider_id", "sha256", name="uq_rawdoc_provider_hash"),)


class MarketObservation(Base):
    __tablename__ = "market_observations"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("market_data_providers.id"))
    bond_id: Mapped[int | None] = mapped_column(ForeignKey("bonds.id"))
    instrument_ref: Mapped[str] = mapped_column(String(120))  # identifier as published by the source
    observation_type: Mapped[str] = mapped_column(String(60))  # AUCTION_CUTOFF_PRICE, AUCTION_CUTOFF_YIELD, ...
    data_category: Mapped[DataCategory] = mapped_column(_enum(DataCategory))
    observation_date: Mapped[date] = mapped_column(Date)
    observation_ts: Mapped[datetime | None] = mapped_column(TS)  # exact time if the source publishes one
    settlement_date: Mapped[date | None] = mapped_column(Date)
    retrieved_at: Mapped[datetime] = mapped_column(TS)
    original_value: Mapped[str] = mapped_column(String(120))
    normalized_value: Mapped[Decimal] = mapped_column(Numeric(28, 12))
    unit: Mapped[str] = mapped_column(String(40))  # e.g. "INR per 100 face (clean)", "decimal yield (s.a.)"
    currency: Mapped[str | None] = mapped_column(String(3))
    validation_status: Mapped[ValidationStatus] = mapped_column(_enum(ValidationStatus))
    validation_messages: Mapped[list] = mapped_column(JSON, default=list)
    source_url: Mapped[str] = mapped_column(String(500))
    source_identifier: Mapped[str | None] = mapped_column(String(120))
    raw_document_id: Mapped[int | None] = mapped_column(ForeignKey("raw_documents.id"))
    ingestion_job_id: Mapped[int | None] = mapped_column(ForeignKey("ingestion_jobs.id"))
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(64), unique=True)

    provider: Mapped[Provider] = relationship()
    bond: Mapped[Bond | None] = relationship()
    __table_args__ = (
        Index("ix_obs_bond_date", "bond_id", "observation_date"),
        Index("ix_obs_type_date", "observation_type", "observation_date"),
        Index("ix_obs_category", "data_category"),
    )


class DataQualityResult(Base):
    __tablename__ = "data_quality_results"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    ingestion_job_id: Mapped[int | None] = mapped_column(ForeignKey("ingestion_jobs.id"))
    observation_id: Mapped[int | None] = mapped_column(ForeignKey("market_observations.id", ondelete="CASCADE"))
    curve_id: Mapped[int | None] = mapped_column(ForeignKey("yield_curves.id", ondelete="CASCADE"))
    check_name: Mapped[str] = mapped_column(String(80))
    severity: Mapped[str] = mapped_column(String(16))  # INFO / WARNING / ERROR
    passed: Mapped[bool] = mapped_column(Boolean)
    message: Mapped[str] = mapped_column(Text)
    subject: Mapped[str | None] = mapped_column(String(200))
    checked_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    __table_args__ = (Index("ix_dq_job", "ingestion_job_id"),)


class ProviderHealth(Base):
    __tablename__ = "provider_health"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("market_data_providers.id"))
    checked_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    status: Mapped[HealthStatus] = mapped_column(_enum(HealthStatus))
    latency_ms: Mapped[float | None] = mapped_column(Float)
    message: Mapped[str] = mapped_column(Text, default="")
    __table_args__ = (Index("ix_health_provider_time", "provider_id", "checked_at"),)


# --------------------------------------------------------------------------- curves
class YieldCurve(Base):
    __tablename__ = "yield_curves"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("market_data_providers.id"))
    curve_date: Mapped[date] = mapped_column(Date)
    as_of_ts: Mapped[datetime] = mapped_column(TS)
    curve_type: Mapped[str] = mapped_column(String(24))  # NSS / ZERO_POINTS / PAR_POINTS
    method: Mapped[str] = mapped_column(String(200))
    data_category: Mapped[DataCategory] = mapped_column(_enum(DataCategory))
    compounding: Mapped[int] = mapped_column(Integer, default=0)  # 0 = continuous
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    fit_rmse_bp: Mapped[float | None] = mapped_column(Float)
    n_inputs: Mapped[int | None] = mapped_column(Integer)
    inputs_window_start: Mapped[date | None] = mapped_column(Date)
    inputs_window_end: Mapped[date | None] = mapped_column(Date)
    validation_status: Mapped[ValidationStatus] = mapped_column(_enum(ValidationStatus))
    validation_messages: Mapped[list] = mapped_column(JSON, default=list)
    source_ref: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    provider: Mapped[Provider] = relationship()
    points: Mapped[list["YieldCurvePoint"]] = relationship(cascade="all, delete-orphan", order_by="YieldCurvePoint.tenor_years")
    __table_args__ = (Index("ix_curve_date", "curve_date"),)


class YieldCurvePoint(Base):
    __tablename__ = "yield_curve_points"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    curve_id: Mapped[int] = mapped_column(ForeignKey("yield_curves.id", ondelete="CASCADE"))
    tenor_years: Mapped[float] = mapped_column(Float)
    zero_rate: Mapped[float] = mapped_column(Float)  # continuous compounding, decimal
    par_yield: Mapped[float | None] = mapped_column(Float)  # semi-annual par yield, decimal
    point_kind: Mapped[str] = mapped_column(String(16), default="GRID")  # GRID / INPUT
    __table_args__ = (UniqueConstraint("curve_id", "tenor_years", name="uq_curve_point"),)


class DiscountFactor(Base):
    __tablename__ = "discount_factors"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    curve_id: Mapped[int] = mapped_column(ForeignKey("yield_curves.id", ondelete="CASCADE"))
    tenor_years: Mapped[float] = mapped_column(Float)
    discount_factor: Mapped[float] = mapped_column(Float)
    __table_args__ = (UniqueConstraint("curve_id", "tenor_years", name="uq_curve_df"),)


# --------------------------------------------------------------------------- valuations
class Scenario(Base):
    __tablename__ = "scenarios"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(24))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class ValuationRequest(Base):
    __tablename__ = "valuation_requests"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    bond_id: Mapped[int | None] = mapped_column(ForeignKey("bonds.id"))
    settlement_date: Mapped[date] = mapped_column(Date)
    method: Mapped[str] = mapped_column(String(16))  # yield / price / curve
    inputs: Mapped[dict] = mapped_column(JSON)
    input_category: Mapped[DataCategory] = mapped_column(_enum(DataCategory))
    input_observation_id: Mapped[int | None] = mapped_column(ForeignKey("market_observations.id"))
    curve_id: Mapped[int | None] = mapped_column(ForeignKey("yield_curves.id"))
    scenario_id: Mapped[int | None] = mapped_column(ForeignKey("scenarios.id"))
    requested_by: Mapped[str] = mapped_column(String(80))
    requested_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    bond: Mapped[Bond | None] = relationship()
    result: Mapped["ValuationResult | None"] = relationship(back_populates="request", uselist=False)
    __table_args__ = (Index("ix_valreq_time", "requested_at"),)


class ValuationResult(Base):
    __tablename__ = "valuation_results"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("valuation_requests.id", ondelete="CASCADE"), unique=True)
    status: Mapped[str] = mapped_column(String(16))  # OK / ERROR
    error_code: Mapped[str | None] = mapped_column(String(40))
    error_message: Mapped[str | None] = mapped_column(Text)
    clean_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 10))
    dirty_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 10))
    accrued_interest: Mapped[Decimal | None] = mapped_column(Numeric(24, 10))
    model_yield: Mapped[Decimal | None] = mapped_column(Numeric(20, 12))
    observed_price: Mapped[Decimal | None] = mapped_column(Numeric(24, 10))
    observed_yield: Mapped[Decimal | None] = mapped_column(Numeric(20, 12))
    calc_ms: Mapped[float | None] = mapped_column(Float)
    engine_version: Mapped[str] = mapped_column(String(20))
    diagnostics: Mapped[dict] = mapped_column(JSON, default=dict)
    computed_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    request: Mapped[ValuationRequest] = relationship(back_populates="result")
    cash_flows: Mapped[list["CashFlowRow"]] = relationship(cascade="all, delete-orphan", order_by="CashFlowRow.payment_date")
    risk: Mapped["RiskMetricRow | None"] = relationship(cascade="all, delete-orphan", uselist=False)


class CashFlowRow(Base):
    __tablename__ = "cash_flows"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    valuation_result_id: Mapped[int] = mapped_column(ForeignKey("valuation_results.id", ondelete="CASCADE"))
    accrual_start: Mapped[date] = mapped_column(Date)
    accrual_end: Mapped[date] = mapped_column(Date)
    payment_date: Mapped[date] = mapped_column(Date)
    coupon: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    principal: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    time_years: Mapped[float] = mapped_column(Float)
    discount_factor: Mapped[float] = mapped_column(Float)
    present_value: Mapped[float] = mapped_column(Float)


class RiskMetricRow(Base):
    __tablename__ = "risk_metrics"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    valuation_result_id: Mapped[int] = mapped_column(ForeignKey("valuation_results.id", ondelete="CASCADE"), unique=True)
    macaulay_duration: Mapped[Decimal] = mapped_column(Numeric(20, 10))
    modified_duration: Mapped[Decimal] = mapped_column(Numeric(20, 10))
    convexity: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    dv01: Mapped[Decimal] = mapped_column(Numeric(20, 10))
    effective_duration: Mapped[float | None] = mapped_column(Float)
    key_rate_dv01: Mapped[dict | None] = mapped_column(JSON)


# --------------------------------------------------------------------------- security
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    role: Mapped[Role] = mapped_column(_enum(Role))
    # programmatic access: SHA-256 of the API key (None for dashboard-only users)
    api_key_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    # dashboard sign-in: scrypt hash in the form scrypt$n$r$p$salt$hash (None for API-key-only users)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(TS)


class UserSession(Base):
    """A dashboard sign-in. Only the SHA-256 of the session token is stored."""

    __tablename__ = "user_sessions"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(TS)
    expires_at: Mapped[datetime] = mapped_column(TS)  # absolute lifetime
    last_seen_at: Mapped[datetime] = mapped_column(TS)  # idle timeout is measured from here
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    client_ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(200))
    user: Mapped["User"] = relationship()


class RolePermission(Base):
    __tablename__ = "role_permissions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role: Mapped[Role] = mapped_column(_enum(Role))
    permission: Mapped[str] = mapped_column(String(60))
    __table_args__ = (UniqueConstraint("role", "permission", name="uq_role_perm"),)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(BIGID, primary_key=True)
    ts: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80))
    entity_type: Mapped[str | None] = mapped_column(String(60))
    entity_id: Mapped[str | None] = mapped_column(String(60))
    outcome: Mapped[str] = mapped_column(String(16), default="OK")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    client_ip: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (Index("ix_audit_ts", "ts"), Index("ix_audit_action", "action"))
