"""Durable position marks, expiry decisions, lifecycle events, and exact P&L."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from spreadfinder.brokers.base import BrokerActivity, BrokerActivityType
from spreadfinder.db.enums import PositionState
from spreadfinder.db.models import (
    AuditLog,
    BrokerEvent,
    OrderIntent,
    Position,
    PositionLeg,
    PositionMark,
    ReportRun,
)
from spreadfinder.domain.management import (
    CounterfactualAnalysis,
    ExpirySafetyDecision,
    settle_spread_at_expiration,
)
from spreadfinder.domain.spreads import CreditSpread, TransactionCosts
from spreadfinder.services.execution import (
    ExecutionInvariantError,
    _activate_execution_kill_switch,
    _append_broker_event,
    _release_position_risk,
)


@dataclass(frozen=True, slots=True)
class PositionMarkData:
    marked_at: datetime
    source: str
    stock_quote: dict[str, object]
    option_quotes: tuple[dict[str, object], dict[str, object]]
    broker_mark: Decimal | None
    conservative_close_debit: Decimal
    mid_close_debit: Decimal
    unrealized_pnl: Decimal
    short_delta: Decimal
    distance_to_short_strike: Decimal
    data_quality_status: str

    def __post_init__(self) -> None:
        if self.marked_at.tzinfo is None:
            raise ValueError("position mark timestamp must be timezone-aware")
        if not self.source or len(self.option_quotes) != 2:
            raise ValueError("position mark requires a source and exactly two option quotes")
        if self.conservative_close_debit < 0 or self.mid_close_debit < 0:
            raise ValueError("position close debits cannot be negative")


def persist_position_mark(
    session: Session, *, position: Position, data: PositionMarkData
) -> PositionMark:
    existing = session.scalar(
        select(PositionMark).where(
            PositionMark.position_id == position.id,
            PositionMark.marked_at == data.marked_at.astimezone(UTC),
            PositionMark.source == data.source,
        )
    )
    if existing is not None:
        return existing
    if position.state not in {PositionState.OPEN, PositionState.CLOSING}:
        raise ExecutionInvariantError("only an active position may receive a market mark")
    row = PositionMark(
        position_id=position.id,
        marked_at=data.marked_at.astimezone(UTC),
        source=data.source,
        stock_quote=data.stock_quote,
        option_quotes=list(data.option_quotes),
        broker_mark=data.broker_mark,
        conservative_close_debit=data.conservative_close_debit,
        mid_close_debit=data.mid_close_debit,
        unrealized_pnl=data.unrealized_pnl,
        short_delta=data.short_delta,
        distance_to_short_strike=data.distance_to_short_strike,
        data_quality_status=data.data_quality_status,
    )
    session.add(row)
    session.flush()
    return row


def record_expiry_safety_decision(
    session: Session,
    *,
    position: Position,
    decision: ExpirySafetyDecision,
    actor: str = "expiry-safety-worker",
) -> AuditLog:
    existing = session.scalar(
        select(AuditLog).where(
            AuditLog.object_type == "position_expiry_safety",
            AuditLog.object_id == str(position.id),
            AuditLog.action == "expiry_safety.evaluated",
        )
    )
    if existing is not None:
        return existing
    row = AuditLog(
        actor=actor,
        action="expiry_safety.evaluated",
        object_type="position_expiry_safety",
        object_id=str(position.id),
        details={
            "evaluated_at": decision.evaluated_at.isoformat(),
            "permit_natural_expiration": decision.permit_natural_expiration,
            "close_required_reasons": [item.value for item in decision.close_required_reasons],
            "underlying_distance_percent": str(decision.underlying_distance_percent),
        },
    )
    session.add(row)
    session.flush()
    return row


def settle_natural_expiration(
    session: Session,
    *,
    position: Position,
    spread: CreditSpread,
    decision: ExpirySafetyDecision,
    settlement_price: Decimal,
    settled_at: datetime,
    costs: TransactionCosts | None = None,
    broker_reported_pnl: Decimal | None = None,
    pnl_tolerance: Decimal = Decimal("0.01"),
    conservative_adjustment: Decimal = Decimal("0"),
) -> Position:
    """Apply a permitted intrinsic settlement and reconcile every cash flow."""

    settled_at = settled_at.astimezone(UTC)
    locked = session.get(Position, position.id, with_for_update=True)
    if locked is None:
        raise ExecutionInvariantError("position does not exist")
    if locked.state is PositionState.EXPIRED:
        return locked
    if (
        locked.state is not PositionState.OPEN
        or locked.reconciliation_state != "reconciled"
        or not decision.permit_natural_expiration
        or decision.evaluated_at > settled_at
    ):
        raise ExecutionInvariantError("natural expiration was not explicitly and safely permitted")
    _validate_spread_matches_position(session, locked, spread)
    transaction_costs = costs or TransactionCosts()
    settlement = settle_spread_at_expiration(
        spread, underlying_settlement_price=settlement_price, costs=transaction_costs
    )
    if spread.entry_cash_flow != locked.entry_cash_flow:
        raise ExecutionInvariantError("position entry cash flow does not reconcile to its spread")
    reconstructed = locked.entry_cash_flow + settlement.exit_cash_flow - transaction_costs.total
    if reconstructed != settlement.internally_reconstructed_pnl:
        raise ExecutionInvariantError("expiration P&L reconstruction failed")
    locked.open_quantity = 0
    locked.leg_quantities = {symbol: 0 for symbol in locked.leg_quantities}
    locked.state = PositionState.EXPIRED
    locked.closed_at = settled_at
    locked.exit_reason = "natural_expiration_permitted"
    locked.expiration_state = "expired_worthless" if settlement.expired_worthless else "settled"
    locked.realized_pnl = reconstructed
    locked.broker_reported_pnl = broker_reported_pnl
    locked.conservative_adjusted_pnl = reconstructed - conservative_adjustment
    locked.reconciliation_state = "reconciled"
    open_intent = session.scalar(
        select(OrderIntent).where(
            OrderIntent.signal_id == locked.signal_id,
            OrderIntent.action == "open_credit",
        )
    )
    if open_intent is None:
        raise ExecutionInvariantError("position has no opening intent")
    _append_broker_event(
        session,
        intent=open_intent,
        broker_adapter=open_intent.broker_adapter,
        broker_event_id=f"expiration-settlement:{locked.id}",
        event_type="activity.expiration",
        occurred_at=settled_at,
        broker_order_id=None,
        payload={
            "position_id": locked.id,
            "settlement_price": settlement_price,
            "exit_cash_flow": settlement.exit_cash_flow,
            "commissions": transaction_costs.commissions,
            "regulatory_fees": transaction_costs.regulatory_fees,
            "internally_reconstructed_pnl": reconstructed,
            "broker_reported_pnl": broker_reported_pnl,
        },
    )
    _release_position_risk(session, locked, open_intent, settled_at)
    if broker_reported_pnl is not None and abs(broker_reported_pnl - reconstructed) > pnl_tolerance:
        locked.reconciliation_state = "pnl_mismatch"
        _activate_execution_kill_switch(
            session,
            f"position {locked.id} broker/internal P&L mismatch",
        )
    session.flush()
    return locked


def _validate_spread_matches_position(
    session: Session, position: Position, spread: CreditSpread
) -> None:
    legs = tuple(session.scalars(select(PositionLeg).where(PositionLeg.position_id == position.id)))
    expected = {
        spread.short_contract.occ_symbol: -spread.quantity,
        spread.long_contract.occ_symbol: spread.quantity,
    }
    if len(legs) != 2 or {leg.occ_symbol: leg.signed_quantity for leg in legs} != expected:
        raise ExecutionInvariantError("spread contracts do not match the reconciled position")
    if any(leg.multiplier != spread.multiplier for leg in legs):
        raise ExecutionInvariantError("spread multiplier does not match the position")


def persist_counterfactual_analysis(
    session: Session,
    *,
    position: Position,
    analysis: CounterfactualAnalysis,
) -> ReportRun:
    existing = session.scalar(
        select(ReportRun).where(
            ReportRun.report_type == "counterfactual",
            ReportRun.period_end == analysis.as_of,
            ReportRun.result["position_id"].as_string() == str(position.id),
        )
    )
    if existing is not None:
        return existing
    outcomes = []
    for outcome in analysis.outcomes:
        values = asdict(outcome)
        values["policy"] = outcome.policy.value
        for key, value in tuple(values.items()):
            if isinstance(value, (Decimal, datetime)):
                values[key] = str(value)
        outcomes.append(values)
    row = ReportRun(
        report_type="counterfactual",
        period_start=position.opened_at,
        period_end=analysis.as_of,
        status="complete",
        result={
            "position_id": str(position.id),
            "actual_fill": False,
            "outcomes": outcomes,
            "missing_data_counts": analysis.missing_data_counts,
        },
        limitations=["counterfactual outcomes are quote-based models and are not broker fills"],
    )
    session.add(row)
    session.flush()
    return row


def ingest_unlinked_lifecycle_activity(
    session: Session,
    *,
    broker_adapter: str,
    paper_account: str,
    activity: BrokerActivity,
) -> BrokerEvent:
    """Preserve account-wide lifecycle activity and fail closed when ownership is unclear."""

    positions = tuple(
        session.scalars(
            select(Position).where(
                Position.broker_adapter == broker_adapter,
                Position.paper_account == paper_account,
                Position.state.in_({PositionState.OPEN, PositionState.CLOSING}),
            )
        )
    )
    matches = [
        position
        for position in positions
        if activity.occ_symbol is not None and activity.occ_symbol in position.leg_quantities
    ]
    intent = None
    if len(matches) == 1:
        intent = session.scalar(
            select(OrderIntent).where(
                OrderIntent.signal_id == matches[0].signal_id,
                OrderIntent.action == "open_credit",
            )
        )
    event, _ = _append_broker_event(
        session,
        intent=intent,
        broker_adapter=broker_adapter,
        broker_event_id=f"activity:{activity.activity_id}",
        event_type=f"activity.{activity.activity_type.value}",
        occurred_at=activity.occurred_at,
        broker_order_id=activity.broker_order_id,
        payload={
            "activity_id": activity.activity_id,
            "occ_symbol": activity.occ_symbol,
            "quantity": activity.quantity,
            "fee": activity.fee,
            "raw": activity.raw_payload,
        },
    )
    if activity.activity_type in {
        BrokerActivityType.ASSIGNMENT,
        BrokerActivityType.EXERCISE,
    }:
        if len(matches) == 1:
            matches[0].state = PositionState.ASSIGNED
            matches[0].assignment_state = activity.activity_type.value
            matches[0].reconciliation_state = "lifecycle_pending"
        _activate_execution_kill_switch(
            session,
            f"unreconciled option {activity.activity_type.value} activity {activity.activity_id}",
        )
    elif len(matches) != 1:
        _activate_execution_kill_switch(
            session,
            f"unowned broker lifecycle activity {activity.activity_id}",
        )
    session.flush()
    return event
