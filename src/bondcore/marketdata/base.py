"""Provider-independent market-data interfaces."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Protocol


class IngestionMode(str, Enum):
    SCHEDULED_BATCH = "SCHEDULED_BATCH"  # e.g. daily / weekly publications
    POLLING = "POLLING"
    STREAMING = "STREAMING"
    MANUAL_FILE = "MANUAL_FILE"


@dataclass(frozen=True)
class ConnectorCapabilities:
    provider_code: str
    modes: tuple[IngestionMode, ...]
    publication_frequency: str  # truthful description, e.g. "weekly primary auctions"
    realtime: bool = False  # True only if the provider genuinely publishes real-time data
    requires_credentials: bool = False
    automated_access_permitted: bool = False
    notes: str = ""


@dataclass(frozen=True)
class RawDoc:
    provider_code: str
    url: str
    content: bytes
    retrieved_at: datetime
    content_type: str | None = None
    source_identifier: str | None = None
    title: str | None = None
    published_date: date | None = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass
class ParsedObservation:
    provider_code: str
    instrument_ref: str
    observation_type: str
    data_category: str
    observation_date: date
    original_value: str
    normalized_value: Decimal | None
    unit: str
    source_url: str
    retrieved_at: datetime
    currency: str | None = "INR"
    settlement_date: date | None = None
    observation_ts: datetime | None = None
    source_identifier: str | None = None
    raw_sha256: str | None = None
    provenance: dict = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)

    def dedupe_key(self) -> str:
        key = "|".join(
            [
                self.provider_code,
                self.instrument_ref.upper().strip(),
                self.observation_type,
                self.observation_date.isoformat(),
                self.settlement_date.isoformat() if self.settlement_date else "",
                self.observation_ts.isoformat() if self.observation_ts else "",
            ]
        )
        return hashlib.sha256(key.encode()).hexdigest()


class Connector(Protocol):
    capabilities: ConnectorCapabilities

    def health_check(self) -> tuple[str, float | None, str]:
        """Return (status, latency_ms, message)."""
        ...
