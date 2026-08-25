"""Durable, fail-closed synthetic execution and broker reconciliation.

This module deliberately has no external-paper transmission path.  The only function
that calls ``submit`` rejects every adapter except the deterministic synthetic broker.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from spreadfinder.brokers.base import (
    BrokerActivity,
    BrokerActivityType,
    BrokerOrderLeg,
    BrokerOrderRequest,
    BrokerOrderSnapshot,
    BrokerOrderState,
    BrokerPositionSnapshot,
    DuplicateClientOrderError,
    PaperBroker,
    TemporaryBrokerError,
)
from spreadfinder.db.enums import (
    ConfirmationClass,
    EarningsSession,
    EligibilityState,
    FeedType,
    OptionType,
    OrderDesiredState,
    PositionState,
    SignalState,
)
from spreadfinder.db.models import (
    BrokerEvent,
    Candidate,
    EarningsEventRevision,
    Fill,
    KillSwitchEvent,
    MarketSnapshot,
    OptionLegSnapshot,
    OrderIntent,
    OrderIntentLeg,
    Position,
    PositionLeg,
    ReconciliationRun,
    RiskState,
    Signal,
)


class ExecutionInvariantError(RuntimeError):
    """The persisted execution graph violates a paper-spread invariant."""


class SubmissionBlocked(RuntimeError):
    """The transactionally rechecked submission permit failed closed."""


class BrokerStateConflict(ExecutionInvariantError):
    """A broker snapshot regressed or contradicted the durable ledger."""


@dataclass(frozen=True, slots=True)
class PricingPolicy:
    """Immutable v1 credit-entry pricing and repricing bounds."""

    identifier: str = "credit_mid_concession_v1"
    semantic_version: str = "1.0.0"
    minimum_credit: Decimal = Decimal("0.05")
    minimum_return_on_risk: Decimal = Decimal("0.03")
    price_increment: Decimal = Decimal("0.01")
    maximum_repricing_attempts: int = 3
    seconds_between_repricing_attempts: int = 60

    def __post_init__(self) -> None:
        if self.minimum_credit <= 0 or self.minimum_return_on_risk <= 0:
            raise ValueError("pricing floors must be positive")
        if self.price_increment <= 0:
            raise ValueError("price increment must be positive")
        if self.maximum_repricing_attempts < 0:
            raise ValueError("maximum repricing attempts cannot be negative")
        if self.seconds_between_repricing_attempts <= 0:
            raise ValueError("repricing interval must be positive")

    def minimum_price_for_width(self, width: Decimal) -> Decimal:
        if width <= 0:
            raise ValueError("spread width must be positive")
        return max(
            self.minimum_credit,
            (
                width * self.minimum_return_on_risk / (Decimal("1") + self.minimum_return_on_risk)
            ).quantize(self.price_increment, rounding=ROUND_CEILING),
        )

    def as_mapping(self, width: Decimal) -> dict[str, object]:
        return {
            "identifier": self.identifier,
            "semantic_version": self.semantic_version,
            "minimum_credit": str(self.minimum_credit),
            "minimum_return_on_risk": str(self.minimum_return_on_risk),
            "minimum_limit_price": str(self.minimum_price_for_width(width)),
            "price_increment": str(self.price_increment),
            "maximum_repricing_attempts": self.maximum_repricing_attempts,
            "seconds_between_repricing_attempts": self.seconds_between_repricing_attempts,
        }


@dataclass(frozen=True, slots=True)
class SubmissionPermit:
    assembled_at: datetime
    allowed: bool
    reasons: tuple[str, ...]
    reconciliation_run_id: uuid.UUID | None
    broker_account_id: str | None

    def require(self) -> None:
        if not self.allowed:
            raise SubmissionBlocked("submission denied: " + ",".join(self.reasons))


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    run: ReconciliationRun
    created_positions: tuple[Position, ...]
    discrepancies: tuple[dict[str, object], ...]


_TERMINAL_NONFILL = {
    BrokerOrderState.CANCELED,
    BrokerOrderState.REJECTED,
    BrokerOrderState.EXPIRED,
}
_ACTIVE_POSITION_STATES = {
    PositionState.OPENING,
    PositionState.OPEN,
    PositionState.CLOSING,
    PositionState.UNRECONCILED,
}
_SENSITIVE_FRAGMENTS = ("authorization", "credential", "password", "secret", "token", "api_key")
DEFAULT_PRICING_POLICY = PricingPolicy()


def _aware_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


def _json_safe(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        output: dict[str, object] = {}
        for raw_key, raw_value in value.items():
            key = str(raw_key)
            output[key] = (
                "[REDACTED]"
                if any(fragment in key.lower() for fragment in _SENSITIVE_FRAGMENTS)
                else _json_safe(raw_value)
            )
        return output
    if isinstance(value, (tuple, list, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def sanitize_payload(payload: Mapping[str, object]) -> dict[str, object]:
    """Return a JSON-safe copy with secret-shaped keys recursively redacted."""

    safe = _json_safe(payload)
    if not isinstance(safe, dict):  # pragma: no cover - Mapping guarantees this branch is false
        raise TypeError("sanitized broker payload must be an object")
    return safe


def _canonical_hash(payload: object) -> str:
    encoded = json.dumps(_json_safe(payload), sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _append_broker_event(
    session: Session,
    *,
    intent: OrderIntent | None,
    broker_adapter: str,
    broker_event_id: str,
    event_type: str,
    occurred_at: datetime,
    broker_order_id: str | None,
    payload: Mapping[str, object],
    correlation_id: str | None = None,
) -> tuple[BrokerEvent, bool]:
    existing = session.scalar(
        select(BrokerEvent).where(
            BrokerEvent.broker_adapter == broker_adapter,
            BrokerEvent.broker_event_id == broker_event_id,
        )
    )
    if existing is not None:
        return existing, False
    safe = sanitize_payload(payload)
    event = BrokerEvent(
        order_intent_id=intent.id if intent is not None else None,
        broker_adapter=broker_adapter,
        broker_event_id=broker_event_id,
        event_type=event_type,
        occurred_at=_aware_utc(occurred_at, "broker event timestamp"),
        broker_order_id=broker_order_id,
        payload_hash=_canonical_hash(safe),
        sanitized_payload=safe,
        correlation_id=correlation_id,
    )
    session.add(event)
    session.flush()
    return event, True


def _round_price(value: Decimal, increment: Decimal) -> Decimal:
    units = (value / increment).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return units * increment


def create_order_intent(
    session: Session,
    *,
    signal: Signal,
    broker_adapter: str,
    paper_account: str,
    pricing_policy: PricingPolicy = DEFAULT_PRICING_POLICY,
    quantity: int = 1,
) -> OrderIntent:
    """Create one immutable two-leg combination intent for a selected signal."""

    locked_signal = session.get(Signal, signal.id, with_for_update=True)
    if locked_signal is None:
        raise ExecutionInvariantError("signal does not exist")
    existing = session.scalar(
        select(OrderIntent).where(
            OrderIntent.signal_id == signal.id,
            OrderIntent.action == "open_credit",
        )
    )
    if existing is not None:
        return existing
    if locked_signal.status is not SignalState.SELECTED:
        raise ExecutionInvariantError("only a selected signal can create an order intent")
    if quantity != 1:
        raise ExecutionInvariantError("v1 permits exactly one strategy unit")

    candidate = session.get(Candidate, locked_signal.candidate_id)
    if candidate is None or not candidate.eligible or candidate.selection_rank != 1:
        raise ExecutionInvariantError(
            "signal candidate is not the eligible deterministic selection"
        )
    if candidate.strategy_hash != locked_signal.strategy_hash:
        raise ExecutionInvariantError("signal and candidate strategy hashes differ")
    short_leg = session.get(OptionLegSnapshot, candidate.short_leg_id)
    long_leg = session.get(OptionLegSnapshot, candidate.long_leg_id)
    if short_leg is None or long_leg is None:
        raise ExecutionInvariantError("candidate legs are unavailable")
    if (
        short_leg.snapshot_id != candidate.snapshot_id
        or long_leg.snapshot_id != candidate.snapshot_id
    ):
        raise ExecutionInvariantError("candidate legs do not belong to its immutable snapshot")
    if short_leg.multiplier is None or long_leg.multiplier is None:
        raise ExecutionInvariantError("order legs require explicit multipliers")
    if (
        short_leg.underlying != long_leg.underlying
        or short_leg.option_type is not long_leg.option_type
        or short_leg.expiration != long_leg.expiration
        or short_leg.multiplier != long_leg.multiplier
    ):
        raise ExecutionInvariantError("order legs do not form a defined-risk vertical")

    width = abs(short_leg.strike - long_leg.strike)
    if width != candidate.spread_width:
        raise ExecutionInvariantError("candidate width does not reconcile to its legs")
    if short_leg.option_type is OptionType.PUT and not long_leg.strike < short_leg.strike:
        raise ExecutionInvariantError("put credit spread long strike must be below short strike")
    if short_leg.option_type is OptionType.CALL and not long_leg.strike > short_leg.strike:
        raise ExecutionInvariantError("call credit spread long strike must be above short strike")
    displayed_profit = candidate.conservative_displayed_credit * Decimal(
        short_leg.multiplier * quantity
    )
    displayed_loss = (width - candidate.conservative_displayed_credit) * Decimal(
        short_leg.multiplier * quantity
    )
    if displayed_profit != candidate.maximum_profit or displayed_loss != candidate.maximum_loss:
        raise ExecutionInvariantError("candidate maximum profit/loss does not reconcile")

    # Never reserve less loss than repricing can create.  Candidate risk was reserved
    # using the conservative displayed credit, so it is an explicit additional floor.
    floor = max(
        pricing_policy.minimum_price_for_width(candidate.spread_width),
        candidate.conservative_displayed_credit,
    )
    start = min(
        _round_price(candidate.mid_credit, pricing_policy.price_increment),
        candidate.best_displayed_credit,
    )
    if start < floor:
        raise ExecutionInvariantError("displayed spread cannot satisfy the pricing floor")
    identity = f"{locked_signal.idempotency_key}:open:{broker_adapter}:{paper_account}"
    intent_key = hashlib.sha256(identity.encode()).hexdigest()
    client_order_id = f"sf2-{intent_key[:28]}"
    leg_payload = (
        {
            "leg_number": 1,
            "occ_symbol": short_leg.occ_symbol,
            "option_type": short_leg.option_type.value,
            "strike": str(short_leg.strike),
            "expiration": short_leg.expiration.date().isoformat(),
            "multiplier": short_leg.multiplier,
            "side": "sell",
            "ratio_quantity": 1,
        },
        {
            "leg_number": 2,
            "occ_symbol": long_leg.occ_symbol,
            "option_type": long_leg.option_type.value,
            "strike": str(long_leg.strike),
            "expiration": long_leg.expiration.date().isoformat(),
            "multiplier": long_leg.multiplier,
            "side": "buy",
            "ratio_quantity": 1,
        },
    )
    intent = OrderIntent(
        signal_id=locked_signal.id,
        broker_adapter=broker_adapter,
        paper_account=paper_account,
        action="open_credit",
        quantity=quantity,
        limit_price=start,
        legs=list(leg_payload),
        client_order_id=client_order_id,
        idempotency_key=intent_key,
        allowed_submission_start=locked_signal.scheduled_entry_start,
        allowed_submission_end=locked_signal.order_deadline,
        repricing_policy={
            **pricing_policy.as_mapping(candidate.spread_width),
            "minimum_limit_price": str(floor),
            "risk_reservation_floor": str(candidate.conservative_displayed_credit),
        },
        desired_state=OrderDesiredState.WORKING,
    )
    session.add(intent)
    session.flush()
    for item in leg_payload:
        session.add(
            OrderIntentLeg(
                order_intent_id=intent.id,
                leg_number=int(str(item["leg_number"])),
                occ_symbol=str(item["occ_symbol"]),
                option_type=(
                    short_leg.option_type if item["leg_number"] == 1 else long_leg.option_type
                ),
                strike=Decimal(str(item["strike"])),
                expiration=short_leg.expiration.date()
                if item["leg_number"] == 1
                else long_leg.expiration.date(),
                multiplier=int(str(item["multiplier"])),
                side=str(item["side"]),
                ratio_quantity=1,
            )
        )
    locked_signal.status = SignalState.ORDER_INTENT_CREATED
    session.flush()
    return intent


def create_close_order_intent(
    session: Session,
    *,
    position: Position,
    limit_debit: Decimal,
    allowed_submission_start: datetime,
    allowed_submission_end: datetime,
) -> OrderIntent:
    """Create one idempotent, risk-reducing combined close intent."""

    locked_position = session.get(Position, position.id, with_for_update=True)
    if locked_position is None:
        raise ExecutionInvariantError("position does not exist")
    existing = session.scalar(
        select(OrderIntent).where(
            OrderIntent.signal_id == locked_position.signal_id,
            OrderIntent.action == "close_debit",
        )
    )
    if existing is not None:
        return existing
    if (
        locked_position.state is not PositionState.OPEN
        or locked_position.open_quantity <= 0
        or locked_position.reconciliation_state != "reconciled"
    ):
        raise ExecutionInvariantError("only a reconciled open position may be closed")
    start = _aware_utc(allowed_submission_start, "close submission start")
    end = _aware_utc(allowed_submission_end, "close submission end")
    if start >= end:
        raise ExecutionInvariantError("close submission window is invalid")
    if limit_debit <= 0:
        raise ExecutionInvariantError("close debit must be positive")
    position_legs = tuple(
        session.scalars(
            select(PositionLeg)
            .where(PositionLeg.position_id == locked_position.id)
            .order_by(PositionLeg.strike)
        )
    )
    if len(position_legs) != 2:
        raise ExecutionInvariantError("position must have exactly two normalized legs")
    width = abs(position_legs[0].strike - position_legs[1].strike)
    if limit_debit > width:
        raise ExecutionInvariantError("close debit cannot exceed defined spread width")
    identity = f"{locked_position.id}:close:combined:v1"
    intent_key = hashlib.sha256(identity.encode()).hexdigest()
    leg_payload = tuple(
        {
            "leg_number": number,
            "occ_symbol": leg.occ_symbol,
            "option_type": leg.option_type.value,
            "strike": str(leg.strike),
            "expiration": leg.expiration.isoformat(),
            "multiplier": leg.multiplier,
            "side": "buy" if leg.signed_quantity < 0 else "sell",
            "ratio_quantity": 1,
        }
        for number, leg in enumerate(position_legs, 1)
    )
    intent = OrderIntent(
        signal_id=locked_position.signal_id,
        broker_adapter=locked_position.broker_adapter,
        paper_account=locked_position.paper_account,
        action="close_debit",
        quantity=locked_position.open_quantity,
        limit_price=limit_debit,
        legs=list(leg_payload),
        client_order_id=f"sf2-close-{intent_key[:24]}",
        idempotency_key=intent_key,
        allowed_submission_start=start,
        allowed_submission_end=end,
        repricing_policy={
            "identifier": "expiry_close_debit_v1",
            "semantic_version": "1.0.0",
            "maximum_repricing_attempts": 3,
            "seconds_between_repricing_attempts": 60,
            "maximum_limit_debit": str(width),
        },
        desired_state=OrderDesiredState.WORKING,
    )
    session.add(intent)
    session.flush()
    for item, position_leg in zip(leg_payload, position_legs, strict=True):
        session.add(
            OrderIntentLeg(
                order_intent_id=intent.id,
                leg_number=int(item["leg_number"]),
                occ_symbol=position_leg.occ_symbol,
                option_type=position_leg.option_type,
                strike=position_leg.strike,
                expiration=position_leg.expiration,
                multiplier=position_leg.multiplier,
                side=str(item["side"]),
                ratio_quantity=1,
            )
        )
    locked_position.state = PositionState.CLOSING
    session.flush()
    return intent


def _order_legs(session: Session, intent: OrderIntent) -> tuple[OrderIntentLeg, OrderIntentLeg]:
    legs = tuple(
        session.scalars(
            select(OrderIntentLeg)
            .where(OrderIntentLeg.order_intent_id == intent.id)
            .order_by(OrderIntentLeg.leg_number)
        )
    )
    if len(legs) != 2:
        raise ExecutionInvariantError("order intent must have exactly two normalized legs")
    return legs[0], legs[1]


def _build_request(session: Session, intent: OrderIntent, now: datetime) -> BrokerOrderRequest:
    legs = _order_legs(session, intent)
    return BrokerOrderRequest(
        client_order_id=intent.client_order_id,
        paper_account=intent.paper_account,
        action=intent.action,
        quantity=intent.quantity,
        limit_price=intent.limit_price,
        legs=tuple(
            BrokerOrderLeg(
                occ_symbol=leg.occ_symbol,
                option_type=leg.option_type,
                strike=leg.strike,
                expiration=datetime.combine(leg.expiration, datetime.min.time(), tzinfo=UTC),
                multiplier=leg.multiplier,
                side=leg.side,
                ratio_quantity=leg.ratio_quantity,
            )
            for leg in legs
        ),  # type: ignore[arg-type]
        time_in_force="day",
        submitted_at=now,
    )


def assemble_submission_permit(
    session: Session,
    *,
    intent: OrderIntent,
    broker: PaperBroker,
    now: datetime,
    deployment_kill_switch_active: bool,
    maximum_quote_age_seconds: int = 10,
    maximum_reconciliation_age_seconds: int = 300,
    maximum_broker_health_age_seconds: int = 30,
) -> SubmissionPermit:
    """Recheck every mutable execution fact under row locks immediately before submit."""

    now = _aware_utc(now, "permit timestamp")
    reasons: list[str] = []
    locked_intent = session.get(OrderIntent, intent.id, with_for_update=True)
    if locked_intent is None:
        raise ExecutionInvariantError("order intent does not exist")
    signal = session.get(Signal, locked_intent.signal_id, with_for_update=True)
    if signal is None:
        raise ExecutionInvariantError("order intent signal does not exist")
    candidate = session.get(Candidate, signal.candidate_id)
    if candidate is None:
        raise ExecutionInvariantError("signal candidate does not exist")
    event = session.get(EarningsEventRevision, signal.event_revision_id)
    snapshot = session.get(MarketSnapshot, candidate.snapshot_id)
    current = session.scalar(
        select(EarningsEventRevision)
        .where(
            EarningsEventRevision.logical_event_id == signal.logical_event_id,
            EarningsEventRevision.superseded_at.is_(None),
        )
        .with_for_update()
    )
    if event is None or current is None or current.id != event.id:
        reasons.append("event_revision_not_current")
    elif event.eligibility_state is not EligibilityState.ELIGIBLE:
        reasons.append("event_revision_ineligible")
    elif event.confirmation not in {
        ConfirmationClass.OFFICIAL,
        ConfirmationClass.VENDOR_CONFIRMED,
    }:
        reasons.append("event_confirmation_not_actionable")
    elif event.session not in {EarningsSession.BMO, EarningsSession.AMC}:
        reasons.append("event_session_not_actionable")
    elif _quote_is_stale(event.source_observed_at, now, 900):
        reasons.append("event_revision_stale")
    if signal.status is SignalState.INVALIDATED:
        reasons.append("signal_invalidated")
    if locked_intent.desired_state is not OrderDesiredState.WORKING:
        reasons.append("order_not_desired_working")
    if now < locked_intent.allowed_submission_start:
        reasons.append("submission_window_not_open")
    if now >= locked_intent.allowed_submission_end:
        reasons.append("submission_deadline_missed")
    if deployment_kill_switch_active:
        reasons.append("deployment_kill_switch_active")

    risk = session.scalar(select(RiskState).where(RiskState.scope == "global").with_for_update())
    if risk is None or risk.active_kill_switch:
        reasons.append("database_kill_switch_active")
    if snapshot is None:
        reasons.append("snapshot_missing")
    else:
        if snapshot.market_status != "open":
            reasons.append("market_not_open")
        if snapshot.feed_type not in {FeedType.REALTIME, FeedType.FIXTURE}:
            reasons.append("market_feed_not_acceptable")
        if snapshot.entitlement not in {"verified", "fixture"}:
            reasons.append("market_entitlement_not_acceptable")
        if snapshot.data_quality_flags:
            reasons.append("snapshot_data_quality_failure")
        persisted_legs = _candidate_legs(session, candidate)
        quote_times: list[datetime | None] = [snapshot.stock_quote_at]
        if any(leg is None for leg in persisted_legs):
            reasons.append("candidate_leg_missing")
        else:
            quote_times.extend(leg.quote_at for leg in persisted_legs if leg is not None)
        if any(_quote_is_stale(value, now, maximum_quote_age_seconds) for value in quote_times):
            reasons.append("market_quote_stale")

    reconciliation = session.scalar(
        select(ReconciliationRun)
        .where(
            ReconciliationRun.broker_adapter == locked_intent.broker_adapter,
            ReconciliationRun.paper_account == locked_intent.paper_account,
            ReconciliationRun.status == "success",
            ReconciliationRun.completed_at.is_not(None),
        )
        .order_by(ReconciliationRun.completed_at.desc())
        .limit(1)
    )
    if (
        reconciliation is None
        or reconciliation.completed_at is None
        or (now - reconciliation.completed_at.astimezone(UTC)).total_seconds() < 0
        or (now - reconciliation.completed_at.astimezone(UTC)).total_seconds()
        > maximum_reconciliation_age_seconds
    ):
        reasons.append("reconciliation_not_fresh_success")

    account_id: str | None = None
    if broker.name != locked_intent.broker_adapter:
        reasons.append("broker_adapter_mismatch")
    account = broker.account()
    health = broker.health()
    account_id = account.account_id
    if account.account_id != locked_intent.paper_account:
        reasons.append("paper_account_mismatch")
    if not account.paper:
        reasons.append("broker_account_not_paper")
    if account.status.upper() != "ACTIVE":
        reasons.append("broker_account_inactive")
    if account.options_level < 3:
        reasons.append("insufficient_options_level")
    if account.buying_power < candidate.maximum_loss:
        reasons.append("insufficient_buying_power")
    health_age = (now - health.checked_at.astimezone(UTC)).total_seconds()
    if (
        not health.connected
        or (not health.stream_connected and "polling_only" not in health.details)
        or health_age < 0
        or health_age > maximum_broker_health_age_seconds
    ):
        reasons.append("broker_health_uncertain")
    return SubmissionPermit(
        assembled_at=now,
        allowed=not reasons,
        reasons=tuple(dict.fromkeys(reasons)),
        reconciliation_run_id=reconciliation.id if reconciliation is not None else None,
        broker_account_id=account_id,
    )


def _candidate_legs(
    session: Session, candidate: Candidate
) -> tuple[OptionLegSnapshot | None, OptionLegSnapshot | None]:
    return session.get(OptionLegSnapshot, candidate.short_leg_id), session.get(
        OptionLegSnapshot, candidate.long_leg_id
    )


def _quote_is_stale(value: datetime | None, now: datetime, maximum_age: int) -> bool:
    if value is None:
        return True
    age = (now - value.astimezone(UTC)).total_seconds()
    return age < 0 or age > maximum_age


def ingest_order_snapshot(
    session: Session,
    *,
    intent: OrderIntent,
    broker_adapter: str,
    snapshot: BrokerOrderSnapshot,
    correlation_id: str | None = None,
) -> BrokerEvent:
    if snapshot.client_order_id != intent.client_order_id:
        raise ExecutionInvariantError("broker order client ID does not match intent")
    if snapshot.paper_account != intent.paper_account:
        raise ExecutionInvariantError("broker order account does not match intent")
    if (
        snapshot.requested_quantity != intent.quantity
        or snapshot.filled_quantity < 0
        or snapshot.filled_quantity > snapshot.requested_quantity
    ):
        raise BrokerStateConflict("broker order quantity contradicts the order intent")
    prior_events = tuple(
        session.scalars(
            select(BrokerEvent)
            .where(
                BrokerEvent.order_intent_id == intent.id,
                BrokerEvent.broker_order_id == snapshot.broker_order_id,
                BrokerEvent.event_type.like("order.%"),
            )
            .order_by(BrokerEvent.occurred_at.desc(), BrokerEvent.created_at.desc())
        )
    )
    if prior_events:
        latest = prior_events[0]
        prior_payload = latest.sanitized_payload or {}
        prior_filled = int(prior_payload.get("filled_quantity", 0))
        prior_state = str(prior_payload.get("state", "unknown"))
        if snapshot.updated_at.astimezone(UTC) < latest.occurred_at.astimezone(UTC):
            raise BrokerStateConflict("broker order update timestamp regressed")
        if snapshot.filled_quantity < prior_filled:
            raise BrokerStateConflict("broker filled quantity regressed")
        if (
            prior_state == BrokerOrderState.FILLED.value
            and snapshot.state is not BrokerOrderState.FILLED
        ):
            raise BrokerStateConflict("filled broker order regressed to a nonfilled state")
        if (
            prior_state in {state.value for state in _TERMINAL_NONFILL}
            and snapshot.state.value != prior_state
        ):
            raise BrokerStateConflict("terminal nonfill broker order changed state")
    if (
        snapshot.state in _TERMINAL_NONFILL
        and snapshot.filled_quantity == 0
        and session.scalar(select(Fill.id).where(Fill.order_intent_id == intent.id)) is not None
    ):
        raise BrokerStateConflict("terminal nonfill snapshot contradicts persisted fills")
    payload = {
        "broker_order_id": snapshot.broker_order_id,
        "client_order_id": snapshot.client_order_id,
        "paper_account": snapshot.paper_account,
        "state": snapshot.state.value,
        "requested_quantity": snapshot.requested_quantity,
        "filled_quantity": snapshot.filled_quantity,
        "limit_price": snapshot.limit_price,
        "average_net_price": snapshot.average_net_price,
        "updated_at": snapshot.updated_at,
        "raw": snapshot.raw_payload,
    }
    identity = (
        f"order:{snapshot.broker_order_id}:{snapshot.state.value}:"
        f"{snapshot.filled_quantity}:{snapshot.updated_at.astimezone(UTC).isoformat()}"
    )
    event, _ = _append_broker_event(
        session,
        intent=intent,
        broker_adapter=broker_adapter,
        broker_event_id=identity,
        event_type=f"order.{snapshot.state.value}",
        occurred_at=snapshot.updated_at,
        broker_order_id=snapshot.broker_order_id,
        payload=payload,
        correlation_id=correlation_id,
    )
    if snapshot.state in _TERMINAL_NONFILL | {BrokerOrderState.FILLED}:
        intent.desired_state = OrderDesiredState.TERMINAL
    if snapshot.state in _TERMINAL_NONFILL and snapshot.filled_quantity == 0:
        _release_risk_reservation(session, intent, snapshot)
    return event


def _release_risk_reservation(
    session: Session, intent: OrderIntent, snapshot: BrokerOrderSnapshot
) -> None:
    event_id = f"risk-reservation-released:{intent.id}"
    prior = session.scalar(
        select(BrokerEvent).where(
            BrokerEvent.broker_adapter == intent.broker_adapter,
            BrokerEvent.broker_event_id == event_id,
        )
    )
    if prior is not None:
        return
    if session.scalar(select(Fill.id).where(Fill.order_intent_id == intent.id)) is not None:
        raise BrokerStateConflict("cannot release risk for an intent with persisted fills")
    signal = session.get(Signal, intent.signal_id)
    if signal is None:
        raise ExecutionInvariantError("cannot release risk for a missing signal")
    amount = Decimal(str(signal.risk_policy_result["maximum_loss"]))
    risk = session.scalar(select(RiskState).where(RiskState.scope == "global").with_for_update())
    if risk is None:
        raise ExecutionInvariantError("global risk reservation state is missing")
    risk.open_risk = max(Decimal("0"), risk.open_risk - amount)
    _append_broker_event(
        session,
        intent=intent,
        broker_adapter=intent.broker_adapter,
        broker_event_id=event_id,
        event_type="risk_reservation.released",
        occurred_at=snapshot.updated_at,
        broker_order_id=snapshot.broker_order_id,
        payload={"amount": amount, "terminal_state": snapshot.state.value},
    )


def submit_synthetic_or_recover(
    session: Session,
    *,
    intent: OrderIntent,
    broker: PaperBroker,
    now: datetime,
    deployment_kill_switch_active: bool,
    correlation_id: str | None = None,
) -> BrokerOrderSnapshot:
    """Submit one synthetic combination order, recovering accepted-before-timeout safely."""

    if broker.name != "synthetic" or intent.broker_adapter != "synthetic":
        raise SubmissionBlocked("this implementation can transmit only to the synthetic broker")
    locked_intent = session.get(OrderIntent, intent.id, with_for_update=True)
    if locked_intent is None:
        raise ExecutionInvariantError("order intent disappeared before submission")
    existing = broker.get_order_by_client_id(locked_intent.client_order_id)
    if existing is not None:
        if existing.state in {
            BrokerOrderState.ACCEPTED,
            BrokerOrderState.WORKING,
            BrokerOrderState.PARTIALLY_FILLED,
            BrokerOrderState.CANCEL_PENDING,
            BrokerOrderState.REPLACE_PENDING,
        }:
            recovery_permit = assemble_submission_permit(
                session,
                intent=locked_intent,
                broker=broker,
                now=now,
                deployment_kill_switch_active=deployment_kill_switch_active,
            )
            if not recovery_permit.allowed:
                canceled = broker.cancel(existing.broker_order_id)
                ingest_order_snapshot(
                    session,
                    intent=locked_intent,
                    broker_adapter=broker.name,
                    snapshot=canceled,
                    correlation_id=correlation_id,
                )
                if canceled.state not in {
                    BrokerOrderState.CANCELED,
                    BrokerOrderState.REJECTED,
                    BrokerOrderState.FILLED,
                }:
                    _activate_execution_kill_switch(
                        session,
                        "recovered working order cancellation was not confirmed",
                    )
                    raise SubmissionBlocked(
                        "recovered working order cancellation was not confirmed"
                    )
                return canceled
        ingest_order_snapshot(
            session,
            intent=locked_intent,
            broker_adapter=broker.name,
            snapshot=existing,
            correlation_id=correlation_id,
        )
        return existing
    permit = assemble_submission_permit(
        session,
        intent=locked_intent,
        broker=broker,
        now=now,
        deployment_kill_switch_active=deployment_kill_switch_active,
    )
    permit.require()
    _append_broker_event(
        session,
        intent=locked_intent,
        broker_adapter=broker.name,
        broker_event_id=(
            f"submission-attempt:{locked_intent.id}:"
            f"{_submission_attempt_count(session, locked_intent) + 1}"
        ),
        event_type="submission.attempted",
        occurred_at=now,
        broker_order_id=None,
        payload={
            "client_order_id": locked_intent.client_order_id,
            "permit": asdict(permit),
            "limit_price": locked_intent.limit_price,
        },
        correlation_id=correlation_id,
    )
    try:
        result = broker.submit(_build_request(session, locked_intent, now))
    except (TemporaryBrokerError, DuplicateClientOrderError):
        recovered = broker.get_order_by_client_id(locked_intent.client_order_id)
        if recovered is None:
            raise
        _append_broker_event(
            session,
            intent=locked_intent,
            broker_adapter=broker.name,
            broker_event_id=f"submission-recovered:{recovered.broker_order_id}",
            event_type="submission.recovered_after_timeout",
            occurred_at=now,
            broker_order_id=recovered.broker_order_id,
            payload={"client_order_id": locked_intent.client_order_id},
            correlation_id=correlation_id,
        )
        result = recovered
    ingest_order_snapshot(
        session,
        intent=locked_intent,
        broker_adapter=broker.name,
        snapshot=result,
        correlation_id=correlation_id,
    )
    return result


def _submission_attempt_count(session: Session, intent: OrderIntent) -> int:
    return len(
        tuple(
            session.scalars(
                select(BrokerEvent).where(
                    BrokerEvent.order_intent_id == intent.id,
                    BrokerEvent.event_type.in_(
                        {"submission.attempted", "submission.close_attempted"}
                    ),
                )
            )
        )
    )


def submit_synthetic_close_or_recover(
    session: Session,
    *,
    intent: OrderIntent,
    broker: PaperBroker,
    now: datetime,
    quotes_fresh: bool,
    account_state_certain: bool,
) -> BrokerOrderSnapshot:
    """Transmit a synthetic combined close even when entry kill switches are active."""

    now = _aware_utc(now, "close submission time")
    locked_intent = session.get(OrderIntent, intent.id, with_for_update=True)
    if (
        locked_intent is None
        or locked_intent.action != "close_debit"
        or broker.name != "synthetic"
        or locked_intent.broker_adapter != broker.name
    ):
        raise SubmissionBlocked("only a durable synthetic combined-close intent is accepted")
    if not locked_intent.allowed_submission_start <= now < locked_intent.allowed_submission_end:
        raise SubmissionBlocked("combined close is outside its allowed submission window")
    account = broker.account()
    health = broker.health()
    if (
        not quotes_fresh
        or not account_state_certain
        or account.account_id != locked_intent.paper_account
        or not account.paper
        or account.status.upper() != "ACTIVE"
        or not health.connected
    ):
        raise SubmissionBlocked("combined close safety facts are uncertain")
    existing = broker.get_order_by_client_id(locked_intent.client_order_id)
    if existing is not None:
        ingest_order_snapshot(
            session, intent=locked_intent, broker_adapter=broker.name, snapshot=existing
        )
        return existing
    _append_broker_event(
        session,
        intent=locked_intent,
        broker_adapter=broker.name,
        broker_event_id=(
            f"submission-attempt:{locked_intent.id}:"
            f"{_submission_attempt_count(session, locked_intent) + 1}"
        ),
        event_type="submission.close_attempted",
        occurred_at=now,
        broker_order_id=None,
        payload={
            "client_order_id": locked_intent.client_order_id,
            "limit_price": locked_intent.limit_price,
            "risk_reducing": True,
        },
    )
    try:
        result = broker.submit(_build_request(session, locked_intent, now))
    except (TemporaryBrokerError, DuplicateClientOrderError):
        recovered = broker.get_order_by_client_id(locked_intent.client_order_id)
        if recovered is None:
            raise
        result = recovered
    ingest_order_snapshot(
        session, intent=locked_intent, broker_adapter=broker.name, snapshot=result
    )
    return result


def replace_synthetic_order(
    session: Session,
    *,
    intent: OrderIntent,
    broker: PaperBroker,
    new_limit_price: Decimal,
    now: datetime,
    deployment_kill_switch_active: bool = True,
) -> BrokerOrderSnapshot:
    if broker.name != "synthetic":
        raise SubmissionBlocked("replacement is synthetic-only")
    current = broker.get_order_by_client_id(intent.client_order_id)
    if current is None:
        raise ExecutionInvariantError("cannot replace an order absent from the broker")
    permit = assemble_submission_permit(
        session,
        intent=intent,
        broker=broker,
        now=now,
        deployment_kill_switch_active=deployment_kill_switch_active,
    )
    if not permit.allowed:
        cancel_synthetic_order(session, intent=intent, broker=broker, now=now)
        raise SubmissionBlocked("repricing gates failed; working order was canceled")
    policy = intent.repricing_policy
    floor = Decimal(str(policy["minimum_limit_price"]))
    increment = Decimal(str(policy["price_increment"]))
    replacements = len(
        tuple(
            session.scalars(
                select(BrokerEvent).where(
                    BrokerEvent.order_intent_id == intent.id,
                    BrokerEvent.event_type == "replacement.requested",
                )
            )
        )
    )
    if replacements >= int(policy["maximum_repricing_attempts"]):
        raise SubmissionBlocked("maximum repricing attempts reached")
    last_replacement = session.scalar(
        select(BrokerEvent)
        .where(
            BrokerEvent.order_intent_id == intent.id,
            BrokerEvent.event_type == "replacement.requested",
        )
        .order_by(BrokerEvent.occurred_at.desc())
        .limit(1)
    )
    if last_replacement is not None and (
        now - last_replacement.occurred_at.astimezone(UTC)
    ).total_seconds() < int(policy["seconds_between_repricing_attempts"]):
        raise SubmissionBlocked("repricing interval has not elapsed")
    if new_limit_price >= current.limit_price:
        raise SubmissionBlocked("credit repricing must be a concession below the current limit")
    if new_limit_price < floor or _round_price(new_limit_price, increment) != new_limit_price:
        raise SubmissionBlocked("replacement violates the versioned price floor or increment")
    _append_broker_event(
        session,
        intent=intent,
        broker_adapter=broker.name,
        broker_event_id=f"replacement-request:{intent.id}:{replacements + 1}",
        event_type="replacement.requested",
        occurred_at=now,
        broker_order_id=current.broker_order_id,
        payload={"prior_limit": current.limit_price, "desired_limit": new_limit_price},
    )
    result = broker.replace(current.broker_order_id, new_limit_price)
    intent.limit_price = new_limit_price
    ingest_order_snapshot(session, intent=intent, broker_adapter=broker.name, snapshot=result)
    return result


def cancel_synthetic_order(
    session: Session,
    *,
    intent: OrderIntent,
    broker: PaperBroker,
    now: datetime,
) -> BrokerOrderSnapshot:
    if broker.name != "synthetic":
        raise SubmissionBlocked("cancellation is synthetic-only")
    current = broker.get_order_by_client_id(intent.client_order_id)
    if current is None:
        raise ExecutionInvariantError("cannot cancel an order absent from the broker")
    intent.desired_state = OrderDesiredState.CANCEL
    _append_broker_event(
        session,
        intent=intent,
        broker_adapter=broker.name,
        broker_event_id=f"cancellation-request:{intent.id}",
        event_type="cancellation.requested",
        occurred_at=now,
        broker_order_id=current.broker_order_id,
        payload={"client_order_id": intent.client_order_id},
    )
    result = broker.cancel(current.broker_order_id)
    ingest_order_snapshot(session, intent=intent, broker_adapter=broker.name, snapshot=result)
    ingest_broker_activities(session, intent=intent, broker=broker, since=now - timedelta(days=1))
    return result


def ingest_broker_activities(
    session: Session,
    *,
    intent: OrderIntent,
    broker: PaperBroker,
    since: datetime,
) -> tuple[BrokerEvent, ...]:
    output: list[BrokerEvent] = []
    intent_legs = _order_legs(session, intent)
    known_legs = {leg.occ_symbol for leg in intent_legs}
    expected_sides = {leg.occ_symbol: leg.side for leg in intent_legs}
    known_broker_order_ids = set(
        session.scalars(
            select(BrokerEvent.broker_order_id).where(
                BrokerEvent.order_intent_id == intent.id,
                BrokerEvent.broker_order_id.is_not(None),
            )
        )
    )
    for activity in broker.activities(since):
        if (
            activity.client_order_id != intent.client_order_id
            and activity.broker_order_id not in known_broker_order_ids
        ):
            continue
        event, _ = _append_broker_event(
            session,
            intent=intent,
            broker_adapter=broker.name,
            broker_event_id=f"activity:{activity.activity_id}",
            event_type=f"activity.{activity.activity_type.value}",
            occurred_at=activity.occurred_at,
            broker_order_id=activity.broker_order_id,
            payload=_activity_payload(activity),
        )
        output.append(event)
        if activity.activity_type is BrokerActivityType.FILL:
            if (
                activity.occ_symbol not in known_legs
                or activity.side not in {"buy", "sell"}
                or activity.quantity is None
                or activity.quantity <= 0
                or activity.price is None
                or activity.price < 0
                or activity.broker_order_id is None
            ):
                raise ExecutionInvariantError("broker supplied an invalid combination-leg fill")
            existing = session.scalar(
                select(Fill).where(
                    Fill.broker_adapter == broker.name,
                    Fill.paper_account == intent.paper_account,
                    Fill.broker_fill_id == activity.activity_id,
                )
            )
            if existing is None:
                if activity.side != expected_sides[activity.occ_symbol]:
                    raise ExecutionInvariantError("broker fill side contradicts the order intent")
                prior_quantity = session.scalar(
                    select(func.coalesce(func.sum(Fill.quantity), 0)).where(
                        Fill.order_intent_id == intent.id,
                        Fill.contract_symbol == activity.occ_symbol,
                    )
                )
                total_quantity = (prior_quantity or 0) + activity.quantity
                if total_quantity > intent.quantity:
                    raise ExecutionInvariantError(
                        "cumulative broker fill quantity exceeds the strategy intent"
                    )
                session.add(
                    Fill(
                        order_intent_id=intent.id,
                        broker_adapter=broker.name,
                        paper_account=intent.paper_account,
                        broker_fill_id=activity.activity_id,
                        broker_order_id=activity.broker_order_id,
                        contract_symbol=activity.occ_symbol,
                        side=activity.side,
                        quantity=activity.quantity,
                        price=activity.price,
                        filled_at=activity.occurred_at,
                        fee=activity.fee,
                        liquidity_metadata=sanitize_payload(activity.raw_payload),
                        reconciliation_state="pending",
                    )
                )
    session.flush()
    return tuple(output)


def _activity_payload(activity: BrokerActivity) -> dict[str, object]:
    return {
        "activity_id": activity.activity_id,
        "activity_type": activity.activity_type.value,
        "broker_order_id": activity.broker_order_id,
        "client_order_id": activity.client_order_id,
        "occ_symbol": activity.occ_symbol,
        "side": activity.side,
        "quantity": activity.quantity,
        "price": activity.price,
        "fee": activity.fee,
        "occurred_at": activity.occurred_at,
        "raw": activity.raw_payload,
    }


def _position_from_broker(
    session: Session,
    *,
    intent: OrderIntent,
    broker_position: BrokerPositionSnapshot,
) -> Position | None:
    if intent.action != "open_credit":
        return None
    existing = session.scalar(select(Position).where(Position.signal_id == intent.signal_id))
    if existing is not None:
        return existing
    fills = tuple(session.scalars(select(Fill).where(Fill.order_intent_id == intent.id)))
    leg_rows = _order_legs(session, intent)
    symbols = {leg.occ_symbol for leg in leg_rows}
    fills_by_symbol = {
        symbol: [fill for fill in fills if fill.contract_symbol == symbol] for symbol in symbols
    }
    if any(not values for values in fills_by_symbol.values()):
        return None
    signal = session.get(Signal, intent.signal_id)
    if signal is None:
        raise ExecutionInvariantError("position intent signal is missing")
    quantities = dict(broker_position.legs)
    expected_symbols = {leg.occ_symbol for leg in leg_rows}
    if set(quantities) != expected_symbols:
        raise ExecutionInvariantError("broker position leg set is not the intended vertical")
    absolute_quantities = {abs(quantities[leg.occ_symbol]) for leg in leg_rows}
    if len(absolute_quantities) != 1:
        raise ExecutionInvariantError("broker position has unequal vertical leg quantities")
    open_units = absolute_quantities.pop()
    if open_units <= 0 or open_units > intent.quantity:
        raise ExecutionInvariantError("broker position quantity exceeds the strategy intent")
    for leg in leg_rows:
        expected_signed = -open_units if leg.side == "sell" else open_units
        if quantities[leg.occ_symbol] != expected_signed:
            raise ExecutionInvariantError("broker position leg direction is not defined risk")
        leg_fills = fills_by_symbol[leg.occ_symbol]
        if any(fill.side != leg.side for fill in leg_fills):
            raise ExecutionInvariantError("persisted fill side contradicts the order leg")
        if sum(fill.quantity for fill in leg_fills) != open_units:
            raise ExecutionInvariantError("persisted fills do not reconcile to broker leg quantity")
    cash = Decimal("0")
    for fill in fills:
        leg = next(row for row in leg_rows if row.occ_symbol == fill.contract_symbol)
        direction = Decimal("1") if fill.side == "sell" else Decimal("-1")
        cash += direction * fill.price * Decimal(fill.quantity * leg.multiplier)
    position = Position(
        event_revision_id=signal.event_revision_id,
        logical_event_id=signal.logical_event_id,
        strategy_version_id=signal.strategy_version_id,
        signal_id=signal.id,
        broker_adapter=intent.broker_adapter,
        paper_account=intent.paper_account,
        open_quantity=open_units,
        leg_quantities=quantities,
        entry_cash_flow=cash,
        state=PositionState.OPEN,
        opened_at=min(fill.filled_at for fill in fills),
        reconciliation_state="pending",
    )
    session.add(position)
    session.flush()
    for leg in leg_rows:
        session.add(
            PositionLeg(
                position_id=position.id,
                occ_symbol=leg.occ_symbol,
                option_type=leg.option_type,
                strike=leg.strike,
                expiration=leg.expiration,
                multiplier=leg.multiplier,
                signed_quantity=quantities[leg.occ_symbol],
            )
        )
    session.flush()
    return position


def _group_contract_positions(
    session: Session,
    positions: tuple[BrokerPositionSnapshot, ...],
    intents: tuple[OrderIntent, ...],
) -> tuple[BrokerPositionSnapshot, ...]:
    """Safely group contract inventory only when ownership is unambiguous."""

    grouped = [position for position in positions if position.client_order_id is not None]
    singles = [
        position
        for position in positions
        if position.client_order_id is None and len(position.legs) == 1
    ]
    by_symbol = {position.legs[0][0]: position for position in singles}
    membership: dict[str, int] = {}
    intent_symbols: dict[uuid.UUID, tuple[str, ...]] = {}
    for intent in intents:
        if intent.action != "open_credit":
            continue
        symbols = tuple(leg.occ_symbol for leg in _order_legs(session, intent))
        intent_symbols[intent.id] = symbols
        for symbol in symbols:
            membership[symbol] = membership.get(symbol, 0) + 1
    consumed: set[str] = set()
    for intent in intents:
        candidate_symbols = intent_symbols.get(intent.id)
        if (
            candidate_symbols is None
            or any(symbol not in by_symbol for symbol in candidate_symbols)
            or any(membership[symbol] != 1 for symbol in candidate_symbols)
        ):
            continue
        observed = tuple(by_symbol[symbol] for symbol in candidate_symbols)
        grouped.append(
            BrokerPositionSnapshot(
                broker_position_id="grouped:"
                + ":".join(sorted(item.broker_position_id for item in observed)),
                paper_account=intent.paper_account,
                client_order_id=intent.client_order_id,
                legs=tuple(item.legs[0] for item in observed),
                opened_at=min(item.opened_at for item in observed),
                raw_payload={
                    "grouped_contract_inventory": True,
                    "source_position_ids": [item.broker_position_id for item in observed],
                },
            )
        )
        consumed.update(candidate_symbols)
    grouped.extend(position for position in singles if position.legs[0][0] not in consumed)
    grouped.extend(
        position
        for position in positions
        if position.client_order_id is None and len(position.legs) != 1
    )
    return tuple(grouped)


def _event_fees_for_intents(session: Session, intent_ids: set[uuid.UUID]) -> Decimal:
    total = Decimal("0")
    for event in session.scalars(
        select(BrokerEvent).where(
            BrokerEvent.order_intent_id.in_(intent_ids),
            BrokerEvent.event_type == "activity.fee",
        )
    ):
        payload = event.sanitized_payload or {}
        total += Decimal(str(payload.get("fee", "0")))
    return total


def _complete_combined_closures(
    session: Session,
    *,
    intents: tuple[OrderIntent, ...],
) -> None:
    for close_intent in (intent for intent in intents if intent.action == "close_debit"):
        position = session.scalar(
            select(Position).where(Position.signal_id == close_intent.signal_id).with_for_update()
        )
        if position is None or position.state in {PositionState.CLOSED, PositionState.EXPIRED}:
            continue
        leg_rows = _order_legs(session, close_intent)
        fills = tuple(session.scalars(select(Fill).where(Fill.order_intent_id == close_intent.id)))
        if not fills:
            continue
        exit_cash_flow = Decimal("0")
        complete = True
        for leg in leg_rows:
            leg_fills = [fill for fill in fills if fill.contract_symbol == leg.occ_symbol]
            if sum(fill.quantity for fill in leg_fills) != close_intent.quantity or any(
                fill.side != leg.side for fill in leg_fills
            ):
                complete = False
                break
            direction = Decimal("1") if leg.side == "sell" else Decimal("-1")
            exit_cash_flow += sum(
                direction * fill.price * Decimal(fill.quantity * leg.multiplier)
                for fill in leg_fills
            )
        if not complete:
            continue
        related_intent_ids = set(
            session.scalars(
                select(OrderIntent.id).where(OrderIntent.signal_id == close_intent.signal_id)
            )
        )
        fees = _event_fees_for_intents(session, related_intent_ids)
        realized = position.entry_cash_flow + exit_cash_flow - fees
        position.open_quantity = 0
        position.leg_quantities = {symbol: 0 for symbol in position.leg_quantities}
        position.state = PositionState.CLOSED
        position.closed_at = max(fill.filled_at for fill in fills)
        position.exit_reason = "expiry_safety_combined_close"
        position.realized_pnl = realized
        position.conservative_adjusted_pnl = realized
        position.reconciliation_state = "reconciled"
        _release_position_risk(session, position, close_intent, position.closed_at)
        _append_broker_event(
            session,
            intent=close_intent,
            broker_adapter=close_intent.broker_adapter,
            broker_event_id=f"position-closed:{position.id}",
            event_type="position.combined_close_reconciled",
            occurred_at=position.closed_at,
            broker_order_id=fills[0].broker_order_id,
            payload={
                "position_id": position.id,
                "entry_cash_flow": position.entry_cash_flow,
                "exit_cash_flow": exit_cash_flow,
                "fees": fees,
                "realized_pnl": realized,
            },
        )


def _release_position_risk(
    session: Session,
    position: Position,
    intent: OrderIntent,
    occurred_at: datetime,
) -> None:
    event_id = f"position-risk-released:{position.id}"
    if session.scalar(
        select(BrokerEvent.id).where(
            BrokerEvent.broker_adapter == intent.broker_adapter,
            BrokerEvent.broker_event_id == event_id,
        )
    ):
        return
    signal = session.get(Signal, position.signal_id)
    if signal is None:
        raise ExecutionInvariantError("position signal is missing during risk release")
    amount = Decimal(str(signal.risk_policy_result["maximum_loss"]))
    risk = session.scalar(select(RiskState).where(RiskState.scope == "global").with_for_update())
    if risk is None:
        raise ExecutionInvariantError("global risk state is missing during position release")
    risk.open_risk = max(Decimal("0"), risk.open_risk - amount)
    _append_broker_event(
        session,
        intent=intent,
        broker_adapter=intent.broker_adapter,
        broker_event_id=event_id,
        event_type="risk.position_released",
        occurred_at=occurred_at,
        broker_order_id=None,
        payload={"position_id": position.id, "amount": amount},
    )


def reconcile_broker_state(
    session: Session,
    *,
    broker: PaperBroker,
    paper_account: str,
    now: datetime,
    activity_lookback: timedelta = timedelta(days=7),
) -> ReconciliationResult:
    """Persist broker-authoritative state and fail closed on every unexplained delta."""

    now = _aware_utc(now, "reconciliation timestamp")
    run = ReconciliationRun(
        broker_adapter=broker.name,
        paper_account=paper_account,
        started_at=now,
        status="running",
        discrepancies=[],
    )
    session.add(run)
    session.flush()
    discrepancies: list[dict[str, object]] = []
    account = broker.account()
    health = broker.health()
    if account.account_id != paper_account:
        discrepancies.append(
            {
                "type": "account_mismatch",
                "expected": paper_account,
                "observed": account.account_id,
            }
        )
    if not account.paper:
        discrepancies.append({"type": "nonpaper_account"})
    if not health.connected:
        discrepancies.append({"type": "broker_disconnected"})

    local_intents = tuple(
        session.scalars(
            select(OrderIntent)
            .where(
                OrderIntent.broker_adapter == broker.name,
                OrderIntent.paper_account == paper_account,
            )
            .with_for_update()
        )
    )
    by_client = {intent.client_order_id: intent for intent in local_intents}
    broker_orders = broker.list_orders()
    broker_positions = _group_contract_positions(session, broker.list_positions(), local_intents)
    broker_order_clients: set[str] = set()
    for order in broker_orders:
        broker_order_clients.add(order.client_order_id)
        intent = by_client.get(order.client_order_id)
        if intent is None:
            _append_broker_event(
                session,
                intent=None,
                broker_adapter=broker.name,
                broker_event_id=f"unknown-order:{order.broker_order_id}:{order.updated_at.isoformat()}",
                event_type="reconciliation.unknown_order",
                occurred_at=order.updated_at,
                broker_order_id=order.broker_order_id,
                payload=order.raw_payload,
            )
            discrepancies.append(
                {"type": "unknown_broker_order", "broker_order_id": order.broker_order_id}
            )
            continue
        try:
            persisted_order_event = ingest_order_snapshot(
                session, intent=intent, broker_adapter=broker.name, snapshot=order
            )
        except BrokerStateConflict as exc:
            discrepancies.append(
                {
                    "type": "broker_order_state_conflict",
                    "broker_order_id": order.broker_order_id,
                    "reason": str(exc),
                }
            )
            continue
        if order.state is BrokerOrderState.UNKNOWN:
            discrepancies.append(
                {
                    "type": "unknown_broker_order_state",
                    "broker_order_id": order.broker_order_id,
                    "event_id": str(persisted_order_event.id),
                }
            )
        try:
            ingest_broker_activities(
                session, intent=intent, broker=broker, since=now - activity_lookback
            )
        except ExecutionInvariantError as exc:
            discrepancies.append(
                {
                    "type": "broker_fill_conflict",
                    "broker_order_id": order.broker_order_id,
                    "reason": str(exc),
                }
            )
            continue

    for intent in local_intents:
        previously_acknowledged = session.scalar(
            select(BrokerEvent.id).where(
                BrokerEvent.order_intent_id == intent.id,
                BrokerEvent.broker_order_id.is_not(None),
                BrokerEvent.event_type.like("order.%"),
            )
        )
        if (
            previously_acknowledged is not None
            and intent.client_order_id not in broker_order_clients
        ):
            discrepancies.append(
                {"type": "missing_broker_order", "client_order_id": intent.client_order_id}
            )

    created: list[Position] = []
    broker_position_clients: set[str] = set()
    for broker_position in broker_positions:
        if broker_position.paper_account != paper_account:
            discrepancies.append(
                {
                    "type": "position_account_mismatch",
                    "broker_position_id": broker_position.broker_position_id,
                }
            )
            continue
        if broker_position.client_order_id is None:
            discrepancies.append(
                {
                    "type": "unexpected_broker_position",
                    "broker_position_id": broker_position.broker_position_id,
                }
            )
            continue
        broker_position_clients.add(broker_position.client_order_id)
        intent = by_client.get(broker_position.client_order_id)
        if intent is None:
            discrepancies.append(
                {
                    "type": "position_without_local_order",
                    "broker_position_id": broker_position.broker_position_id,
                }
            )
            continue
        prior_position = session.scalar(
            select(Position).where(Position.signal_id == intent.signal_id)
        )
        try:
            position = _position_from_broker(
                session, intent=intent, broker_position=broker_position
            )
        except ExecutionInvariantError as exc:
            discrepancies.append(
                {
                    "type": "broker_position_not_defined_risk",
                    "broker_position_id": broker_position.broker_position_id,
                    "reason": str(exc),
                }
            )
            continue
        if position is None:
            discrepancies.append(
                {
                    "type": "position_without_complete_local_fill",
                    "broker_position_id": broker_position.broker_position_id,
                }
            )
            continue
        expected = dict(broker_position.legs)
        if position.leg_quantities != expected:
            position.state = PositionState.UNRECONCILED
            position.reconciliation_state = "mismatch"
            discrepancies.append(
                {
                    "type": "position_leg_mismatch",
                    "position_id": str(position.id),
                    "internal": position.leg_quantities,
                    "broker": expected,
                }
            )
        else:
            position.reconciliation_state = "reconciled"
            for fill in session.scalars(select(Fill).where(Fill.order_intent_id == intent.id)):
                fill.reconciliation_state = "reconciled"
        if prior_position is None:
            created.append(position)

    _complete_combined_closures(session, intents=local_intents)

    active_positions = tuple(
        session.scalars(
            select(Position).where(
                Position.broker_adapter == broker.name,
                Position.paper_account == paper_account,
                Position.state.in_(_ACTIVE_POSITION_STATES),
            )
        )
    )
    for position in active_positions:
        intent = session.scalar(
            select(OrderIntent).where(
                OrderIntent.signal_id == position.signal_id,
                OrderIntent.action == "open_credit",
            )
        )
        if intent is not None and intent.client_order_id not in broker_position_clients:
            position.state = PositionState.UNRECONCILED
            position.reconciliation_state = "missing_at_broker"
            discrepancies.append(
                {"type": "missing_broker_position", "position_id": str(position.id)}
            )

    run.discrepancies = discrepancies
    run.completed_at = now
    run.status = "failed" if discrepancies else "success"
    run.evidence_hash = _canonical_hash(
        {
            "account": {"id": account.account_id, "paper": account.paper, "status": account.status},
            "health": {"connected": health.connected, "stream_connected": health.stream_connected},
            "orders": [order.raw_payload for order in broker_orders],
            "positions": [position.raw_payload for position in broker_positions],
            "discrepancies": discrepancies,
        }
    )
    if discrepancies:
        _activate_reconciliation_kill_switch(session, run, discrepancies)
    session.flush()
    return ReconciliationResult(run, tuple(created), tuple(discrepancies))


def _activate_reconciliation_kill_switch(
    session: Session,
    run: ReconciliationRun,
    discrepancies: list[dict[str, object]],
) -> None:
    risk = session.scalar(select(RiskState).where(RiskState.scope == "global").with_for_update())
    reason = "broker reconciliation failed: " + ",".join(
        str(item.get("type", "unknown")) for item in discrepancies
    )
    if risk is None:
        risk = RiskState(
            scope="global",
            open_risk=Decimal("0"),
            new_risk_today=Decimal("0"),
            active_kill_switch=True,
            reason=reason,
            changed_by="reconciler",
        )
        session.add(risk)
    else:
        risk.active_kill_switch = True
        risk.reason = reason
        risk.changed_by = "reconciler"
    session.add(
        KillSwitchEvent(
            scope="global",
            action="activate",
            reason=reason,
            actor="reconciler",
            reconciliation_run_id=run.id,
        )
    )


def _activate_execution_kill_switch(session: Session, reason: str) -> None:
    risk = session.scalar(select(RiskState).where(RiskState.scope == "global").with_for_update())
    if risk is None:
        risk = RiskState(
            scope="global",
            open_risk=Decimal("0"),
            new_risk_today=Decimal("0"),
            active_kill_switch=True,
            reason=reason,
            changed_by="execution",
        )
        session.add(risk)
    else:
        risk.active_kill_switch = True
        risk.reason = reason
        risk.changed_by = "execution"
    session.add(
        KillSwitchEvent(
            scope="global",
            action="activate",
            reason=reason,
            actor="execution",
        )
    )
