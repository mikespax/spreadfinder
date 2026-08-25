"""Typed earnings-event contracts with explicit, fail-closed eligibility."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Any, Protocol

from spreadfinder.db.enums import ConfirmationClass, EarningsSession, EligibilityState

_EVENT_NAMESPACE = uuid.UUID("f696d9f9-a6c5-53cc-bbe4-5af0715a0ec9")
_ELIGIBLE_CONFIRMATIONS = frozenset(
    {ConfirmationClass.OFFICIAL, ConfirmationClass.VENDOR_CONFIRMED}
)
_ELIGIBLE_SESSIONS = frozenset({EarningsSession.BMO, EarningsSession.AMC})


def _require_utc(value: datetime, field: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    if value.utcoffset() != UTC.utcoffset(value):
        raise ValueError(f"{field} must be normalized to UTC")


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(serialized.encode()).hexdigest()


def stable_logical_event_id(provider: str, provider_event_id: str) -> uuid.UUID:
    """Derive an identity that remains stable across revisions from the same source."""

    normalized_provider = provider.strip().lower()
    normalized_event_id = provider_event_id.strip()
    if not normalized_provider or not normalized_event_id:
        raise ValueError("provider and provider_event_id are required")
    return uuid.uuid5(_EVENT_NAMESPACE, f"{normalized_provider}:{normalized_event_id}")


@dataclass(frozen=True, slots=True)
class EarningsEventData:
    """A point-in-time provider observation, never an implicitly promoted event."""

    logical_event_id: uuid.UUID
    symbol: str
    provider: str
    provider_event_id: str
    scheduled_date: date
    session: EarningsSession
    confirmation: ConfirmationClass
    source_observed_at: datetime
    first_seen_at: datetime
    evidence: Mapping[str, Any]
    raw_payload_hash: str
    sanitized_payload: Mapping[str, Any]
    scheduled_release_at: datetime | None = None
    fiscal_period: str | None = None
    source_revision: str | None = None

    def __post_init__(self) -> None:
        symbol = self.symbol.strip().upper()
        provider = self.provider.strip().lower()
        provider_event_id = self.provider_event_id.strip()
        if not symbol or not provider or not provider_event_id:
            raise ValueError("symbol, provider, and provider_event_id are required")
        if self.logical_event_id != stable_logical_event_id(provider, provider_event_id):
            raise ValueError("logical_event_id does not match the stable provider identity")
        _require_utc(self.source_observed_at, "source_observed_at")
        _require_utc(self.first_seen_at, "first_seen_at")
        if self.scheduled_release_at is not None:
            _require_utc(self.scheduled_release_at, "scheduled_release_at")
            if self.scheduled_release_at.date() != self.scheduled_date:
                raise ValueError("scheduled_release_at and scheduled_date disagree in UTC")
        if self.source_observed_at < self.first_seen_at:
            raise ValueError("source_observed_at cannot precede first_seen_at")
        if len(self.raw_payload_hash) != 64:
            raise ValueError("raw_payload_hash must be a SHA-256 hex digest")
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "provider_event_id", provider_event_id)
        object.__setattr__(self, "evidence", MappingProxyType(dict(self.evidence)))
        object.__setattr__(
            self, "sanitized_payload", MappingProxyType(dict(self.sanitized_payload))
        )

    @classmethod
    def from_observation(
        cls,
        *,
        symbol: str,
        provider: str,
        provider_event_id: str,
        scheduled_date: date,
        session: EarningsSession,
        confirmation: ConfirmationClass,
        source_observed_at: datetime,
        first_seen_at: datetime,
        evidence: Mapping[str, Any],
        sanitized_payload: Mapping[str, Any],
        scheduled_release_at: datetime | None = None,
        fiscal_period: str | None = None,
        source_revision: str | None = None,
    ) -> EarningsEventData:
        return cls(
            logical_event_id=stable_logical_event_id(provider, provider_event_id),
            symbol=symbol,
            provider=provider,
            provider_event_id=provider_event_id,
            scheduled_date=scheduled_date,
            session=session,
            confirmation=confirmation,
            source_observed_at=source_observed_at,
            first_seen_at=first_seen_at,
            evidence=evidence,
            raw_payload_hash=_canonical_hash(sanitized_payload),
            sanitized_payload=sanitized_payload,
            scheduled_release_at=scheduled_release_at,
            fiscal_period=fiscal_period,
            source_revision=source_revision,
        )


@dataclass(frozen=True, slots=True)
class EarningsEligibility:
    state: EligibilityState
    reasons: tuple[str, ...]

    @property
    def eligible(self) -> bool:
        return self.state is EligibilityState.ELIGIBLE


def evaluate_earnings_eligibility(
    event: EarningsEventData,
    *,
    is_current_revision: bool = True,
    is_stale: bool = False,
    has_provider_conflict: bool = False,
) -> EarningsEligibility:
    """Apply the v1 order eligibility policy without promoting weak evidence."""

    reasons: list[str] = []
    if not is_current_revision:
        reasons.append("event_revision_superseded")
    if is_stale:
        reasons.append("event_revision_stale")
    if has_provider_conflict:
        reasons.append("provider_conflict")
    if event.confirmation not in _ELIGIBLE_CONFIRMATIONS:
        reasons.append(f"confirmation_{event.confirmation.value}_ineligible")
    if event.session not in _ELIGIBLE_SESSIONS:
        reasons.append(f"session_{event.session.value}_ineligible")
    if not event.evidence:
        reasons.append("evidence_missing")
    if reasons:
        state = (
            EligibilityState.INVALIDATED if not is_current_revision else EligibilityState.INELIGIBLE
        )
        return EarningsEligibility(state, tuple(reasons))
    return EarningsEligibility(EligibilityState.ELIGIBLE, ())


class EarningsProvider(Protocol):
    """Provider contract. Returned observations must be point-in-time records."""

    @property
    def name(self) -> str: ...

    def list_events(
        self, start: date, end: date, *, as_of: datetime | None = None
    ) -> Sequence[EarningsEventData]: ...


class ProviderDisabledError(RuntimeError):
    """A real provider was intentionally left inert pending owner configuration."""


@dataclass(frozen=True, slots=True)
class DisabledConfirmedEarningsProvider:
    """Fail-closed scaffold for a future licensed confirmed-timestamp source."""

    name: str = "disabled_confirmed_vendor"
    disabled_reason: str = "no confirmed-event subscription or credentials configured"

    def list_events(
        self, start: date, end: date, *, as_of: datetime | None = None
    ) -> tuple[EarningsEventData, ...]:
        del start, end, as_of
        raise ProviderDisabledError(self.disabled_reason)


@dataclass(frozen=True, slots=True)
class FixtureEarningsProvider:
    events: tuple[EarningsEventData, ...]
    name: str = "fixture"

    def list_events(
        self, start: date, end: date, *, as_of: datetime | None = None
    ) -> tuple[EarningsEventData, ...]:
        if end < start:
            raise ValueError("end must not precede start")
        return tuple(
            sorted(
                (
                    event
                    for event in self.events
                    if start <= event.scheduled_date <= end
                    and (as_of is None or event.source_observed_at <= as_of)
                ),
                key=lambda event: (event.scheduled_date, event.symbol, event.provider_event_id),
            )
        )


@dataclass(frozen=True, slots=True)
class ManualEarningsRecord:
    symbol: str
    provider_event_id: str
    scheduled_date: date
    session: EarningsSession
    confirmation: ConfirmationClass
    evidence_description: str
    source_reference: str
    supplied_by: str
    created_at: datetime
    scheduled_release_at: datetime | None = None
    fiscal_period: str | None = None

    def __post_init__(self) -> None:
        _require_utc(self.created_at, "created_at")
        if self.scheduled_release_at is not None:
            _require_utc(self.scheduled_release_at, "scheduled_release_at")
        if not self.symbol.strip() or not self.provider_event_id.strip():
            raise ValueError("symbol and provider_event_id are required")
        if not self.evidence_description.strip() or not self.source_reference.strip():
            raise ValueError("manual events require evidence description and source reference")
        if not self.supplied_by.strip():
            raise ValueError("manual events require the person or service that supplied them")
        if self.scheduled_release_at is None and self.session not in _ELIGIBLE_SESSIONS:
            raise ValueError("manual events require an exact timestamp or BMO/AMC classification")

    def to_event(self) -> EarningsEventData:
        payload = {
            "symbol": self.symbol.strip().upper(),
            "provider_event_id": self.provider_event_id,
            "scheduled_date": self.scheduled_date.isoformat(),
            "scheduled_release_at": (
                self.scheduled_release_at.isoformat() if self.scheduled_release_at else None
            ),
            "session": self.session.value,
            "confirmation": self.confirmation.value,
            "source_reference": self.source_reference,
            "supplied_by": self.supplied_by,
        }
        return EarningsEventData.from_observation(
            symbol=self.symbol,
            provider="manual",
            provider_event_id=self.provider_event_id,
            scheduled_date=self.scheduled_date,
            session=self.session,
            confirmation=self.confirmation,
            source_observed_at=self.created_at,
            first_seen_at=self.created_at,
            evidence={
                "description": self.evidence_description,
                "source_reference": self.source_reference,
                "supplied_by": self.supplied_by,
            },
            sanitized_payload=payload,
            scheduled_release_at=self.scheduled_release_at,
            fiscal_period=self.fiscal_period,
        )


@dataclass(frozen=True, slots=True)
class ManualConfirmedEarningsProvider:
    """Immutable manual provider for safe canaries, not an automation source."""

    records: tuple[ManualEarningsRecord, ...] = ()
    name: str = "manual"

    def with_record(self, record: ManualEarningsRecord) -> ManualConfirmedEarningsProvider:
        if any(item.provider_event_id == record.provider_event_id for item in self.records):
            raise ValueError(
                "manual provider event ID already exists; create a new source revision"
            )
        return replace(self, records=(*self.records, record))

    def list_events(
        self, start: date, end: date, *, as_of: datetime | None = None
    ) -> tuple[EarningsEventData, ...]:
        fixture = FixtureEarningsProvider(tuple(record.to_event() for record in self.records))
        return fixture.list_events(start, end, as_of=as_of)
