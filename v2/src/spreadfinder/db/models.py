"""Normalized PostgreSQL ledger for reproducible paper research."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from spreadfinder.db.base import Base
from spreadfinder.db.enums import (
    ConfirmationClass,
    EarningsSession,
    EligibilityState,
    FeedType,
    JobState,
    OptionType,
    OrderDesiredState,
    PositionState,
    SignalState,
    SpreadSide,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


class UuidPk:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class CreatedAt:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EarningsEvent(CreatedAt, Base):
    """Stable provider event identity shared by every point-in-time revision."""

    __tablename__ = "earnings_event"
    __table_args__ = (UniqueConstraint("provider", "provider_event_id"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(256), nullable=False)


class EarningsEventRevision(UuidPk, CreatedAt, Base):
    __tablename__ = "earnings_event_revision"
    __table_args__ = (
        UniqueConstraint("logical_event_id", "revision_number"),
        UniqueConstraint("id", "logical_event_id"),
        Index(
            "uq_earnings_current_logical_event",
            "logical_event_id",
            unique=True,
            postgresql_where=text("superseded_at IS NULL"),
        ),
        Index("ix_earnings_current_symbol", "symbol", "superseded_at"),
    )

    logical_event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("earnings_event.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    source_revision: Mapped[str | None] = mapped_column(String(128))
    fiscal_period: Mapped[str | None] = mapped_column(String(64))
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False)
    scheduled_release_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session: Mapped[EarningsSession] = mapped_column(Enum(EarningsSession), nullable=False)
    confirmation: Mapped[ConfirmationClass] = mapped_column(Enum(ConfirmationClass), nullable=False)
    evidence_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    source_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("earnings_event_revision.id", ondelete="RESTRICT")
    )
    raw_payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    sanitized_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    eligibility_state: Mapped[EligibilityState] = mapped_column(Enum(EligibilityState))
    ineligibility_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)


class StrategyVersion(UuidPk, CreatedAt, Base):
    __tablename__ = "strategy_version"
    __table_args__ = (
        UniqueConstraint("strategy_identifier", "semantic_version"),
        UniqueConstraint("configuration_hash"),
        CheckConstraint("paper_only", name="paper_only_required"),
    )

    strategy_identifier: Mapped[str] = mapped_column(String(64), nullable=False)
    human_name: Mapped[str] = mapped_column(String(160), nullable=False)
    semantic_version: Mapped[str] = mapped_column(String(32), nullable=False)
    canonical_configuration: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    configuration_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    activation_state: Mapped[str] = mapped_column(String(32), default="inactive")
    paper_only: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    management_policy_identifier: Mapped[str] = mapped_column(String(64), nullable=False)
    code_commit: Mapped[str] = mapped_column(String(64), nullable=False)
    data_contract_version: Mapped[str] = mapped_column(String(32), nullable=False)
    first_signal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RiskPolicyVersion(UuidPk, CreatedAt, Base):
    __tablename__ = "risk_policy_version"
    __table_args__ = (UniqueConstraint("policy_identifier", "semantic_version"),)

    policy_identifier: Mapped[str] = mapped_column(String(64), nullable=False)
    semantic_version: Mapped[str] = mapped_column(String(32), nullable=False)
    canonical_configuration: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    configuration_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    first_signal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MarketSnapshot(UuidPk, CreatedAt, Base):
    __tablename__ = "market_snapshot"

    symbol: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    snapshot_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_response_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    feed_type: Mapped[FeedType] = mapped_column(Enum(FeedType), nullable=False)
    entitlement: Mapped[str] = mapped_column(String(64), nullable=False)
    known_delay_seconds: Mapped[int] = mapped_column(Integer, default=0)
    stock_bid: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    stock_ask: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    stock_last: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    stock_bid_size: Mapped[int | None] = mapped_column(Integer)
    stock_ask_size: Mapped[int | None] = mapped_column(Integer)
    stock_quote_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    option_expiration: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_response_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    staleness_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    market_status: Mapped[str] = mapped_column(String(32), nullable=False)
    data_quality_flags: Mapped[list[str]] = mapped_column(JSON, default=list)

    option_legs: Mapped[list[OptionLegSnapshot]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan"
    )


class OptionLegSnapshot(UuidPk, Base):
    __tablename__ = "option_leg_snapshot"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "occ_symbol", name="uq_option_leg_snapshot_occ"),
        UniqueConstraint("snapshot_id", "id", name="uq_option_leg_snapshot_identity"),
        CheckConstraint("multiplier IS NULL OR multiplier > 0", name="positive_multiplier"),
        CheckConstraint("bid IS NULL OR ask IS NULL OR bid <= ask", name="valid_quote_order"),
    )

    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("market_snapshot.id", ondelete="CASCADE"), index=True
    )
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    underlying: Mapped[str] = mapped_column(String(16), nullable=False)
    option_type: Mapped[OptionType] = mapped_column(Enum(OptionType), nullable=False)
    strike: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    expiration: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    multiplier: Mapped[int | None] = mapped_column(Integer)
    bid: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    ask: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    bid_size: Mapped[int | None] = mapped_column(Integer)
    ask_size: Mapped[int | None] = mapped_column(Integer)
    last: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    volume: Mapped[int | None] = mapped_column(Integer)
    open_interest: Mapped[int | None] = mapped_column(Integer)
    implied_volatility: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    delta: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    gamma: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    theta: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    vega: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    quote_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trade_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    greeks_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_feed: Mapped[str] = mapped_column(String(64), nullable=False)
    broker_supported: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    corporate_action_flags: Mapped[list[str]] = mapped_column(JSON, default=list)

    snapshot: Mapped[MarketSnapshot] = relationship(back_populates="option_legs")


class Candidate(UuidPk, CreatedAt, Base):
    __tablename__ = "candidate"
    __table_args__ = (
        UniqueConstraint(
            "event_revision_id",
            "strategy_version_id",
            "snapshot_id",
            "short_leg_id",
            "long_leg_id",
        ),
        UniqueConstraint("id", "event_revision_id", "strategy_version_id"),
        ForeignKeyConstraint(
            ["snapshot_id", "short_leg_id"],
            ["option_leg_snapshot.snapshot_id", "option_leg_snapshot.id"],
            ondelete="RESTRICT",
            name="fk_candidate_short_leg_snapshot",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "long_leg_id"],
            ["option_leg_snapshot.snapshot_id", "option_leg_snapshot.id"],
            ondelete="RESTRICT",
            name="fk_candidate_long_leg_snapshot",
        ),
        CheckConstraint("short_leg_id <> long_leg_id", name="distinct_candidate_legs"),
        CheckConstraint("spread_width > 0", name="positive_width"),
    )

    event_revision_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("earnings_event_revision.id", ondelete="RESTRICT"), index=True
    )
    strategy_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("strategy_version.id", ondelete="RESTRICT"), index=True
    )
    strategy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("market_snapshot.id", ondelete="RESTRICT"), index=True
    )
    side: Mapped[SpreadSide] = mapped_column(Enum(SpreadSide), nullable=False)
    short_leg_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    long_leg_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    spread_width: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    conservative_displayed_credit: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    mid_credit: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    best_displayed_credit: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    maximum_profit: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    maximum_loss: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    return_on_risk: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    short_delta: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    delta_provenance: Mapped[str] = mapped_column(String(64), nullable=False)
    expected_move: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    implied_move_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    distance_beyond_expected_move: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    liquidity_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quote_width_metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    rejection_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    rank_components: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    selection_context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    selection_rank: Mapped[int | None] = mapped_column(Integer)


class Signal(UuidPk, CreatedAt, Base):
    __tablename__ = "signal"
    __table_args__ = (
        UniqueConstraint("idempotency_key"),
        UniqueConstraint("logical_event_id", "strategy_version_id"),
        UniqueConstraint("id", "event_revision_id", "logical_event_id", "strategy_version_id"),
        ForeignKeyConstraint(
            ["candidate_id", "event_revision_id", "strategy_version_id"],
            ["candidate.id", "candidate.event_revision_id", "candidate.strategy_version_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["event_revision_id", "logical_event_id"],
            ["earnings_event_revision.id", "earnings_event_revision.logical_event_id"],
            ondelete="RESTRICT",
        ),
    )

    candidate_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True, nullable=False)
    event_revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    logical_event_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    strategy_version_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    risk_policy_version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("risk_policy_version.id", ondelete="RESTRICT")
    )
    signal_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    scheduled_entry_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    order_deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    strategy_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_policy_result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    decision_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[SignalState] = mapped_column(Enum(SignalState), nullable=False)
    invalidation_reason: Mapped[str | None] = mapped_column(Text)


class OrderIntent(UuidPk, CreatedAt, Base):
    __tablename__ = "order_intent"
    __table_args__ = (
        UniqueConstraint("idempotency_key"),
        UniqueConstraint("client_order_id"),
        CheckConstraint("quantity > 0", name="positive_quantity"),
    )

    signal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("signal.id", ondelete="RESTRICT"), unique=True, index=True
    )
    broker_adapter: Mapped[str] = mapped_column(String(32), nullable=False)
    paper_account: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    legs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    client_order_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    allowed_submission_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    allowed_submission_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    repricing_policy: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    desired_state: Mapped[OrderDesiredState] = mapped_column(Enum(OrderDesiredState))


class OrderIntentLeg(UuidPk, Base):
    """Normalized one-to-one combination leg definition."""

    __tablename__ = "order_intent_leg"
    __table_args__ = (
        UniqueConstraint("order_intent_id", "leg_number", name="uq_order_intent_leg_number"),
        UniqueConstraint("order_intent_id", "occ_symbol", name="uq_order_intent_leg_occ"),
        CheckConstraint("leg_number IN (1, 2)", name="two_leg_vertical_only"),
        CheckConstraint("ratio_quantity = 1", name="one_to_one_leg_ratio"),
        CheckConstraint("multiplier > 0", name="positive_order_leg_multiplier"),
        CheckConstraint("side IN ('buy', 'sell')", name="valid_order_leg_side"),
    )

    order_intent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("order_intent.id", ondelete="RESTRICT"), index=True
    )
    leg_number: Mapped[int] = mapped_column(Integer, nullable=False)
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    option_type: Mapped[OptionType] = mapped_column(Enum(OptionType), nullable=False)
    strike: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    expiration: Mapped[date] = mapped_column(Date, nullable=False)
    multiplier: Mapped[int] = mapped_column(Integer, nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    ratio_quantity: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class BrokerEvent(UuidPk, CreatedAt, Base):
    __tablename__ = "broker_event"
    __table_args__ = (
        UniqueConstraint("broker_adapter", "broker_event_id"),
        Index("ix_broker_event_order_time", "order_intent_id", "occurred_at"),
    )

    order_intent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("order_intent.id", ondelete="RESTRICT"), index=True
    )
    broker_adapter: Mapped[str] = mapped_column(String(32), nullable=False)
    broker_event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    broker_order_id: Mapped[str | None] = mapped_column(String(128), index=True)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    sanitized_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    correlation_id: Mapped[str | None] = mapped_column(String(128))


class Fill(UuidPk, CreatedAt, Base):
    __tablename__ = "fill"
    __table_args__ = (UniqueConstraint("broker_adapter", "paper_account", "broker_fill_id"),)

    order_intent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("order_intent.id", ondelete="RESTRICT"), index=True
    )
    broker_adapter: Mapped[str] = mapped_column(String(32), nullable=False)
    paper_account: Mapped[str] = mapped_column(String(128), nullable=False)
    broker_fill_id: Mapped[str] = mapped_column(String(128), nullable=False)
    broker_order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    contract_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(32), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    filled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fee: Mapped[Decimal] = mapped_column(Numeric(18, 6), default=Decimal("0"))
    liquidity_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    reconciliation_state: Mapped[str] = mapped_column(String(32), default="pending")


class Position(UuidPk, CreatedAt, Base):
    __tablename__ = "position"
    __table_args__ = (
        UniqueConstraint("logical_event_id", "strategy_version_id", "paper_account"),
        ForeignKeyConstraint(
            ["event_revision_id", "logical_event_id"],
            ["earnings_event_revision.id", "earnings_event_revision.logical_event_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["signal_id", "event_revision_id", "logical_event_id", "strategy_version_id"],
            [
                "signal.id",
                "signal.event_revision_id",
                "signal.logical_event_id",
                "signal.strategy_version_id",
            ],
            ondelete="RESTRICT",
        ),
        CheckConstraint("open_quantity >= 0", name="nonnegative_open_quantity"),
    )

    event_revision_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    logical_event_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, index=True)
    strategy_version_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    signal_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    broker_adapter: Mapped[str] = mapped_column(String(32), nullable=False)
    paper_account: Mapped[str] = mapped_column(String(128), nullable=False)
    open_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    leg_quantities: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False)
    entry_cash_flow: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    state: Mapped[PositionState] = mapped_column(Enum(PositionState), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_reason: Mapped[str | None] = mapped_column(String(64))
    expiration_state: Mapped[str | None] = mapped_column(String(64))
    assignment_state: Mapped[str | None] = mapped_column(String(64))
    realized_pnl: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    broker_reported_pnl: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    conservative_adjusted_pnl: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    reconciliation_state: Mapped[str] = mapped_column(String(32), default="pending")


class PositionLeg(UuidPk, Base):
    """Broker-reconciled signed contract quantities for one logical position."""

    __tablename__ = "position_leg"
    __table_args__ = (
        UniqueConstraint("position_id", "occ_symbol"),
        CheckConstraint("multiplier > 0", name="positive_position_leg_multiplier"),
    )

    position_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("position.id", ondelete="RESTRICT"), index=True
    )
    occ_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    option_type: Mapped[OptionType] = mapped_column(Enum(OptionType), nullable=False)
    strike: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    expiration: Mapped[date] = mapped_column(Date, nullable=False)
    multiplier: Mapped[int] = mapped_column(Integer, nullable=False)
    signed_quantity: Mapped[int] = mapped_column(Integer, nullable=False)


class PositionMark(UuidPk, CreatedAt, Base):
    __tablename__ = "position_mark"
    __table_args__ = (UniqueConstraint("position_id", "marked_at", "source"),)

    position_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("position.id", ondelete="RESTRICT"), index=True
    )
    marked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    stock_quote: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    option_quotes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    broker_mark: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    conservative_close_debit: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    mid_close_debit: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    unrealized_pnl: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    short_delta: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    distance_to_short_strike: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    data_quality_status: Mapped[str] = mapped_column(String(32), nullable=False)


class DurableJob(UuidPk, CreatedAt, Base):
    __tablename__ = "durable_job"
    __table_args__ = (
        UniqueConstraint("idempotency_key"),
        Index("ix_job_claim", "state", "next_attempt_at", "lease_expires_at"),
        CheckConstraint("attempts >= 0", name="nonnegative_attempts"),
        CheckConstraint("max_attempts > 0", name="positive_max_attempts"),
        CheckConstraint("lease_generation >= 0", name="nonnegative_lease_generation"),
    )

    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[JobState] = mapped_column(Enum(JobState), default=JobState.PENDING)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    leased_by: Mapped[str | None] = mapped_column(String(128))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobAttempt(UuidPk, CreatedAt, Base):
    __tablename__ = "job_attempt"
    __table_args__ = (UniqueConstraint("job_id", "attempt_number"),)

    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("durable_job.id", ondelete="RESTRICT"), index=True
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(Text)


class RiskState(UuidPk, CreatedAt, Base):
    __tablename__ = "risk_state"

    scope: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    open_risk: Mapped[Decimal] = mapped_column(Numeric(18, 6), default=Decimal("0"))
    new_risk_today: Mapped[Decimal] = mapped_column(Numeric(18, 6), default=Decimal("0"))
    active_kill_switch: Mapped[bool] = mapped_column(Boolean, default=True)
    reason: Mapped[str] = mapped_column(Text, default="initial fail-closed state")
    changed_by: Mapped[str] = mapped_column(String(128), default="system")


class KillSwitchEvent(UuidPk, CreatedAt, Base):
    __tablename__ = "kill_switch_event"

    scope: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    reconciliation_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("reconciliation_run.id", ondelete="RESTRICT")
    )


class ReconciliationRun(UuidPk, CreatedAt, Base):
    __tablename__ = "reconciliation_run"

    broker_adapter: Mapped[str] = mapped_column(String(32), nullable=False)
    paper_account: Mapped[str] = mapped_column(String(128), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    discrepancies: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    evidence_hash: Mapped[str | None] = mapped_column(String(64))


class ProviderHealth(UuidPk, CreatedAt, Base):
    __tablename__ = "provider_health"

    provider: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ReportRun(UuidPk, CreatedAt, Base):
    __tablename__ = "report_run"

    report_type: Mapped[str] = mapped_column(String(32), nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    limitations: Mapped[list[str]] = mapped_column(JSON, default=list)


class AuditLog(UuidPk, CreatedAt, Base):
    __tablename__ = "audit_log"

    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[str | None] = mapped_column(String(128))
    correlation_id: Mapped[str | None] = mapped_column(String(128), index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class SystemConfigurationRevision(UuidPk, CreatedAt, Base):
    __tablename__ = "system_configuration_revision"

    configuration_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    sanitized_configuration: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    configuration_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (UniqueConstraint("configuration_key", "revision_number"),)
