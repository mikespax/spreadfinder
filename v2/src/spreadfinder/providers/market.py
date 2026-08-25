"""Provider-neutral immutable market-data contracts and quality checks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from spreadfinder.db.enums import FeedType, OptionType


class EntitlementClassification(StrEnum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    NOT_ENTITLED = "not_entitled"
    FIXTURE = "fixture"


class MarketStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    PREMARKET = "premarket"
    AFTER_HOURS = "after_hours"
    UNKNOWN = "unknown"


def _require_utc(value: datetime, field: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    if value.utcoffset() != UTC.utcoffset(value):
        raise ValueError(f"{field} must be normalized to UTC")


@dataclass(frozen=True, slots=True)
class UnderlyingQuote:
    symbol: str
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    bid_size: int | None
    ask_size: int | None
    quote_at: datetime
    source: str

    def __post_init__(self) -> None:
        _require_utc(self.quote_at, "quote_at")
        symbol = self.symbol.strip().upper()
        if not symbol or not self.source.strip():
            raise ValueError("symbol and source are required")
        object.__setattr__(self, "symbol", symbol)


@dataclass(frozen=True, slots=True)
class OptionSnapshot:
    occ_symbol: str
    underlying: str
    option_type: OptionType
    strike: Decimal
    expiration: date
    multiplier: int | None
    bid: Decimal | None
    ask: Decimal | None
    bid_size: int | None
    ask_size: int | None
    last: Decimal | None
    volume: int | None
    open_interest: int | None
    implied_volatility: Decimal | None
    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None
    quote_at: datetime | None
    trade_at: datetime | None
    greeks_at: datetime | None
    source_feed: str
    broker_supported: bool = True
    corporate_action_flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field, value in (
            ("quote_at", self.quote_at),
            ("trade_at", self.trade_at),
            ("greeks_at", self.greeks_at),
        ):
            if value is not None:
                _require_utc(value, field)
        if not self.occ_symbol.strip() or not self.underlying.strip():
            raise ValueError("OCC symbol and underlying are required")
        object.__setattr__(self, "occ_symbol", self.occ_symbol.strip().upper())
        object.__setattr__(self, "underlying", self.underlying.strip().upper())


@dataclass(frozen=True, slots=True)
class MarketSnapshotData:
    symbol: str
    snapshot_at: datetime
    provider_response_at: datetime
    source: str
    feed_type: FeedType
    entitlement: EntitlementClassification
    maximum_known_delay_seconds: int
    market_status: MarketStatus
    underlying: UnderlyingQuote
    options: tuple[OptionSnapshot, ...]
    raw_response_hash: str
    provider_quality_flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_utc(self.snapshot_at, "snapshot_at")
        _require_utc(self.provider_response_at, "provider_response_at")
        symbol = self.symbol.strip().upper()
        if not symbol or not self.source.strip():
            raise ValueError("symbol and source are required")
        if symbol != self.underlying.symbol:
            raise ValueError("snapshot and underlying symbols differ")
        if any(option.underlying != symbol for option in self.options):
            raise ValueError("all option snapshots must share the snapshot underlying")
        if self.maximum_known_delay_seconds < 0:
            raise ValueError("maximum_known_delay_seconds cannot be negative")
        if len(self.raw_response_hash) != 64:
            raise ValueError("raw_response_hash must be a SHA-256 hex digest")
        object.__setattr__(self, "symbol", symbol)


@dataclass(frozen=True, slots=True)
class DataQualityAssessment:
    acceptable: bool
    flags: tuple[str, ...]
    underlying_age_seconds: int
    maximum_option_quote_age_seconds: int | None


def _age_seconds(as_of: datetime, observed_at: datetime) -> int:
    return max(0, int((as_of - observed_at).total_seconds()))


def _is_future(as_of: datetime, observed_at: datetime) -> bool:
    return observed_at > as_of


def evaluate_market_snapshot(
    snapshot: MarketSnapshotData,
    *,
    as_of: datetime,
    maximum_quote_age_seconds: int,
    allowed_feed_types: frozenset[FeedType] = frozenset({FeedType.REALTIME, FeedType.FIXTURE}),
    require_verified_entitlement: bool = True,
) -> DataQualityAssessment:
    """Evaluate a complete snapshot; never infer freshness from credential presence."""

    _require_utc(as_of, "as_of")
    if maximum_quote_age_seconds < 0:
        raise ValueError("maximum_quote_age_seconds cannot be negative")
    flags = list(snapshot.provider_quality_flags)
    if snapshot.feed_type not in allowed_feed_types:
        flags.append(f"feed_{snapshot.feed_type.value}_not_allowed")
    if snapshot.maximum_known_delay_seconds > maximum_quote_age_seconds:
        flags.append("feed_known_delay_exceeds_policy")
    allowed_entitlements = {EntitlementClassification.VERIFIED}
    if snapshot.feed_type is FeedType.FIXTURE:
        allowed_entitlements.add(EntitlementClassification.FIXTURE)
    if require_verified_entitlement and snapshot.entitlement not in allowed_entitlements:
        flags.append(f"entitlement_{snapshot.entitlement.value}_not_acceptable")
    if snapshot.market_status is not MarketStatus.OPEN:
        flags.append(f"market_{snapshot.market_status.value}")

    underlying_age = _age_seconds(as_of, snapshot.underlying.quote_at)
    if _is_future(as_of, snapshot.underlying.quote_at):
        flags.append("underlying_quote_timestamp_in_future")
    if underlying_age > maximum_quote_age_seconds:
        flags.append("underlying_quote_stale")
    if snapshot.underlying.bid is None or snapshot.underlying.ask is None:
        flags.append("underlying_quote_incomplete")
    elif snapshot.underlying.bid > snapshot.underlying.ask:
        flags.append("underlying_bid_above_ask")

    option_ages: list[int] = []
    for option in snapshot.options:
        prefix = option.occ_symbol
        if option.quote_at is None:
            flags.append(f"{prefix}:quote_timestamp_missing")
        else:
            age = _age_seconds(as_of, option.quote_at)
            option_ages.append(age)
            if _is_future(as_of, option.quote_at):
                flags.append(f"{prefix}:quote_timestamp_in_future")
            if age > maximum_quote_age_seconds:
                flags.append(f"{prefix}:quote_stale")
        if option.multiplier is None:
            flags.append(f"{prefix}:multiplier_missing")
        elif option.multiplier <= 0:
            flags.append(f"{prefix}:multiplier_invalid")
        if option.bid is None or option.ask is None:
            flags.append(f"{prefix}:quote_incomplete")
        elif option.bid > option.ask:
            flags.append(f"{prefix}:bid_above_ask")
        if option.delta is None:
            flags.append(f"{prefix}:delta_missing")
        elif option.greeks_at is None:
            flags.append(f"{prefix}:greeks_timestamp_missing")
        elif _is_future(as_of, option.greeks_at):
            flags.append(f"{prefix}:greeks_timestamp_in_future")
        elif _age_seconds(as_of, option.greeks_at) > maximum_quote_age_seconds:
            flags.append(f"{prefix}:greeks_stale")
        if option.open_interest is None:
            flags.append(f"{prefix}:open_interest_missing")
        if option.corporate_action_flags:
            flags.append(f"{prefix}:corporate_action_unresolved")

    unique_flags = tuple(dict.fromkeys(flags))
    return DataQualityAssessment(
        acceptable=not unique_flags,
        flags=unique_flags,
        underlying_age_seconds=underlying_age,
        maximum_option_quote_age_seconds=max(option_ages) if option_ages else None,
    )


class MarketDataProvider(Protocol):
    @property
    def name(self) -> str: ...

    def get_snapshot(
        self, symbol: str, expiration: date, *, as_of: datetime
    ) -> MarketSnapshotData: ...

    def supported_expirations(self, symbol: str, *, as_of: datetime) -> Sequence[date]: ...


@dataclass(frozen=True, slots=True)
class FixtureMarketDataProvider:
    """Deterministic offline market source keyed by symbol and expiration."""

    snapshots: Mapping[tuple[str, date], MarketSnapshotData]
    name: str = "fixture"

    def get_snapshot(self, symbol: str, expiration: date, *, as_of: datetime) -> MarketSnapshotData:
        _require_utc(as_of, "as_of")
        key = (symbol.strip().upper(), expiration)
        try:
            snapshot = self.snapshots[key]
        except KeyError as exc:
            raise LookupError(f"fixture snapshot is unavailable for {key[0]} {expiration}") from exc
        if snapshot.snapshot_at > as_of:
            raise LookupError("fixture snapshot occurs after the requested point in time")
        return snapshot

    def supported_expirations(self, symbol: str, *, as_of: datetime) -> tuple[date, ...]:
        _require_utc(as_of, "as_of")
        normalized = symbol.strip().upper()
        return tuple(
            sorted(
                expiration
                for (candidate_symbol, expiration), snapshot in self.snapshots.items()
                if candidate_symbol == normalized and snapshot.snapshot_at <= as_of
            )
        )
