"""Candidate, risk-decision, and immutable signal persistence."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from spreadfinder.db.enums import EligibilityState, PositionState, SignalState
from spreadfinder.db.models import (
    Candidate,
    EarningsEventRevision,
    MarketSnapshot,
    OptionLegSnapshot,
    Position,
    RiskPolicyVersion,
    RiskState,
    Signal,
    StrategyVersion,
)
from spreadfinder.domain.strategy import SelectionResult
from spreadfinder.services.events import current_event_revision


@dataclass(frozen=True, slots=True)
class RiskPolicy:
    maximum_loss_per_trade_dollars: Decimal
    maximum_new_risk_per_day_dollars: Decimal
    maximum_open_positions: int
    maximum_positions_per_symbol: int
    maximum_positions_per_earnings_event: int
    maximum_quantity_per_order: int

    @classmethod
    def from_mapping(cls, value: dict[str, object]) -> RiskPolicy:
        return cls(
            maximum_loss_per_trade_dollars=Decimal(str(value["maximum_loss_per_trade_dollars"])),
            maximum_new_risk_per_day_dollars=Decimal(
                str(value["maximum_new_risk_per_day_dollars"])
            ),
            maximum_open_positions=int(str(value["maximum_open_positions"])),
            maximum_positions_per_symbol=int(str(value["maximum_positions_per_symbol"])),
            maximum_positions_per_earnings_event=int(
                str(value["maximum_positions_per_earnings_event"])
            ),
            maximum_quantity_per_order=int(str(value["maximum_quantity_per_order"])),
        )


@dataclass(frozen=True, slots=True)
class RiskGateResult:
    accepted: bool
    reasons: tuple[str, ...]
    calculated_maximum_loss: Decimal
    projected_daily_risk: Decimal


class RiskCandidate(Protocol):
    eligible: bool
    maximum_loss: Decimal


def evaluate_risk_gate(
    candidate: RiskCandidate,
    policy: RiskPolicy,
    *,
    open_risk: Decimal,
    new_risk_today: Decimal,
    open_position_count: int,
    positions_for_symbol: int,
    positions_for_event: int,
    quantity: int = 1,
    database_kill_switch_active: bool = True,
    deployment_kill_switch_active: bool = True,
    reconciliation_fresh: bool = False,
    provider_connected: bool = False,
    broker_state_certain: bool = False,
    buying_power_sufficient: bool = False,
) -> RiskGateResult:
    del open_risk  # Retained in the interface/report even though v1 caps count and new risk.
    reasons: list[str] = []
    if not candidate.eligible:
        reasons.append("candidate_ineligible")
    if quantity != 1 or quantity > policy.maximum_quantity_per_order:
        reasons.append("quantity_exceeds_policy")
    if candidate.maximum_loss > policy.maximum_loss_per_trade_dollars:
        reasons.append("maximum_loss_exceeds_policy")
    projected_daily = new_risk_today + candidate.maximum_loss
    if projected_daily > policy.maximum_new_risk_per_day_dollars:
        reasons.append("daily_new_risk_exceeds_policy")
    if open_position_count >= policy.maximum_open_positions:
        reasons.append("open_position_limit_reached")
    if positions_for_symbol >= policy.maximum_positions_per_symbol:
        reasons.append("symbol_position_limit_reached")
    if positions_for_event >= policy.maximum_positions_per_earnings_event:
        reasons.append("event_position_limit_reached")
    if database_kill_switch_active:
        reasons.append("database_kill_switch_active")
    if deployment_kill_switch_active:
        reasons.append("deployment_kill_switch_active")
    if not reconciliation_fresh:
        reasons.append("reconciliation_not_fresh")
    if not provider_connected:
        reasons.append("provider_disconnected")
    if not broker_state_certain:
        reasons.append("broker_state_uncertain")
    if not buying_power_sufficient:
        reasons.append("buying_power_insufficient")
    return RiskGateResult(
        not reasons, tuple(sorted(reasons)), candidate.maximum_loss, projected_daily
    )


def persist_candidate_ledger(
    session: Session,
    *,
    event_revision: EarningsEventRevision,
    strategy_version: StrategyVersion,
    snapshot: MarketSnapshot,
    selection: SelectionResult,
) -> tuple[tuple[Candidate, ...], Candidate | None]:
    if selection.strategy_hash != strategy_version.configuration_hash:
        raise ValueError("selection strategy hash does not match the persisted strategy version")
    if snapshot.symbol != event_revision.symbol:
        raise ValueError("market snapshot symbol does not match the earnings event")
    if selection.selected is not None and selection.selected.selection_rank != 1:
        raise ValueError("only the globally first-ranked candidate may be selected")
    legs = {
        leg.occ_symbol: leg
        for leg in session.scalars(
            select(OptionLegSnapshot).where(OptionLegSnapshot.snapshot_id == snapshot.id)
        )
    }
    persisted: list[Candidate] = []
    selected_row: Candidate | None = None
    for evaluation in selection.candidates:
        short = legs.get(evaluation.short.occ_symbol)
        long = legs.get(evaluation.long.occ_symbol)
        if short is None or long is None:
            raise ValueError("candidate leg does not belong to the persisted market snapshot")
        row = Candidate(
            event_revision_id=event_revision.id,
            strategy_version_id=strategy_version.id,
            strategy_hash=selection.strategy_hash,
            snapshot_id=snapshot.id,
            side=evaluation.side,
            short_leg_id=short.id,
            long_leg_id=long.id,
            spread_width=evaluation.spread_width,
            conservative_displayed_credit=evaluation.conservative_displayed_credit,
            mid_credit=evaluation.mid_credit,
            best_displayed_credit=evaluation.best_displayed_credit,
            maximum_profit=evaluation.maximum_profit,
            maximum_loss=evaluation.maximum_loss,
            return_on_risk=evaluation.return_on_risk,
            short_delta=evaluation.short_delta,
            delta_provenance=("provider" if evaluation.short_delta is not None else "missing"),
            expected_move=evaluation.expected_move,
            implied_move_metadata=evaluation.implied_move_metadata,
            distance_beyond_expected_move=evaluation.distance_beyond_expected_move,
            liquidity_metrics=evaluation.liquidity_metrics,
            quote_width_metrics=evaluation.quote_width_metrics,
            eligible=evaluation.eligible,
            rejection_reasons=list(evaluation.rejection_reasons),
            rank_components=evaluation.rank_components,
            selection_context={
                "is_best_put": selection.best_put is evaluation,
                "is_best_call": selection.best_call is evaluation,
                "selected": selection.selected is evaluation,
                "both_sides_qualified": (
                    selection.best_put is not None and selection.best_call is not None
                ),
                "decision_reasons": list(selection.decision_reasons),
            },
            selection_rank=evaluation.selection_rank,
        )
        session.add(row)
        persisted.append(row)
        if selection.selected is evaluation:
            selected_row = row
    session.flush()
    return tuple(persisted), selected_row


def _position_counts(
    session: Session, *, symbol: str, logical_event_id: uuid.UUID
) -> tuple[int, int, int]:
    active_states = (
        PositionState.OPENING,
        PositionState.OPEN,
        PositionState.CLOSING,
        PositionState.UNRECONCILED,
    )
    total = (
        session.scalar(
            select(func.count()).select_from(Position).where(Position.state.in_(active_states))
        )
        or 0
    )
    event_count = (
        session.scalar(
            select(func.count())
            .select_from(Position)
            .where(Position.state.in_(active_states), Position.logical_event_id == logical_event_id)
        )
        or 0
    )
    symbol_count = (
        session.scalar(
            select(func.count())
            .select_from(Position)
            .join(EarningsEventRevision, Position.event_revision_id == EarningsEventRevision.id)
            .where(Position.state.in_(active_states), EarningsEventRevision.symbol == symbol)
        )
        or 0
    )
    return int(total), int(symbol_count), int(event_count)


def _pending_signal_count(session: Session) -> int:
    return int(
        session.scalar(
            select(func.count())
            .select_from(Signal)
            .where(
                Signal.status != SignalState.INVALIDATED,
                ~exists(select(Position.id).where(Position.signal_id == Signal.id)),
            )
        )
        or 0
    )


def create_signal_if_current(
    session: Session,
    *,
    candidate: Candidate,
    event_revision: EarningsEventRevision,
    strategy_version: StrategyVersion,
    risk_policy_version: RiskPolicyVersion,
    signal_at: datetime,
    scheduled_entry_start: datetime,
    order_deadline: datetime,
    operational_gates: dict[str, bool],
    maximum_event_revision_age_seconds: int = 900,
) -> tuple[Signal | None, RiskGateResult]:
    """Revalidate revision and risk under row locks, then create one immutable signal."""

    current = current_event_revision(session, event_revision.logical_event_id, for_update=True)
    if current is None or current.id != event_revision.id:
        rejected = RiskGateResult(
            False, ("event_revision_changed",), candidate.maximum_loss, Decimal("0")
        )
        return None, rejected
    if current.eligibility_state is not EligibilityState.ELIGIBLE:
        rejected = RiskGateResult(
            False, ("event_revision_ineligible",), candidate.maximum_loss, Decimal("0")
        )
        return None, rejected
    event_age_seconds = (signal_at - event_revision.source_observed_at).total_seconds()
    if event_age_seconds < 0 or event_age_seconds > maximum_event_revision_age_seconds:
        rejected = RiskGateResult(
            False, ("event_revision_stale",), candidate.maximum_loss, Decimal("0")
        )
        return None, rejected
    if signal_at < scheduled_entry_start:
        rejected = RiskGateResult(
            False, ("order_window_not_open",), candidate.maximum_loss, Decimal("0")
        )
        return None, rejected
    if signal_at >= order_deadline:
        rejected = RiskGateResult(
            False, ("order_deadline_missed",), candidate.maximum_loss, Decimal("0")
        )
        return None, rejected
    if strategy_version.activation_state != "active" or not strategy_version.paper_only:
        rejected = RiskGateResult(
            False,
            ("strategy_version_not_active_paper",),
            candidate.maximum_loss,
            Decimal("0"),
        )
        return None, rejected
    if (
        candidate.strategy_version_id != strategy_version.id
        or candidate.strategy_hash != strategy_version.configuration_hash
    ):
        rejected = RiskGateResult(
            False, ("candidate_strategy_mismatch",), candidate.maximum_loss, Decimal("0")
        )
        return None, rejected
    if candidate.event_revision_id != event_revision.id:
        rejected = RiskGateResult(
            False, ("candidate_event_mismatch",), candidate.maximum_loss, Decimal("0")
        )
        return None, rejected
    if (
        not candidate.eligible
        or candidate.selection_rank != 1
        or not candidate.selection_context.get("selected")
    ):
        rejected = RiskGateResult(
            False,
            ("candidate_not_deterministic_selection",),
            candidate.maximum_loss,
            Decimal("0"),
        )
        return None, rejected
    snapshot = session.get(MarketSnapshot, candidate.snapshot_id)
    if snapshot is None or snapshot.symbol != event_revision.symbol:
        rejected = RiskGateResult(
            False,
            ("candidate_snapshot_event_mismatch",),
            candidate.maximum_loss,
            Decimal("0"),
        )
        return None, rejected

    existing = session.scalar(
        select(Signal).where(
            Signal.logical_event_id == event_revision.logical_event_id,
            Signal.strategy_version_id == strategy_version.id,
        )
    )
    if existing is not None:
        if existing.candidate_id == candidate.id and existing.status is not SignalState.INVALIDATED:
            return existing, RiskGateResult(
                True,
                (),
                candidate.maximum_loss,
                Decimal(str(existing.risk_policy_result["projected_daily_risk"])),
            )
        return None, RiskGateResult(
            False, ("prior_signal_exists",), candidate.maximum_loss, Decimal("0")
        )

    risk_state = session.scalar(
        select(RiskState).where(RiskState.scope == "global").with_for_update()
    )
    if risk_state is None:
        risk_state = RiskState(scope="global")
        session.add(risk_state)
        session.flush()
    counts = _position_counts(
        session, symbol=event_revision.symbol, logical_event_id=event_revision.logical_event_id
    )
    policy = RiskPolicy.from_mapping(risk_policy_version.canonical_configuration)
    gate = evaluate_risk_gate(
        candidate,
        policy,
        open_risk=risk_state.open_risk,
        new_risk_today=risk_state.new_risk_today,
        open_position_count=counts[0] + _pending_signal_count(session),
        positions_for_symbol=counts[1],
        positions_for_event=counts[2],
        database_kill_switch_active=risk_state.active_kill_switch,
        **operational_gates,
    )
    if not gate.accepted:
        return None, gate
    identity = f"{event_revision.logical_event_id}:{strategy_version.configuration_hash}"
    key = hashlib.sha256(identity.encode()).hexdigest()
    signal = Signal(
        candidate_id=candidate.id,
        event_revision_id=event_revision.id,
        logical_event_id=event_revision.logical_event_id,
        strategy_version_id=strategy_version.id,
        risk_policy_version_id=risk_policy_version.id,
        signal_at=signal_at,
        scheduled_entry_start=scheduled_entry_start,
        order_deadline=order_deadline,
        strategy_hash=strategy_version.configuration_hash,
        risk_policy_result={
            "accepted": True,
            "reasons": [],
            "maximum_loss": str(gate.calculated_maximum_loss),
            "projected_daily_risk": str(gate.projected_daily_risk),
        },
        decision_reasons=[
            *candidate.selection_context.get("decision_reasons", []),
            "risk_policy_passed",
        ],
        idempotency_key=key,
        status=SignalState.SELECTED,
    )
    session.add(signal)
    risk_state.open_risk += candidate.maximum_loss
    risk_state.new_risk_today = gate.projected_daily_risk
    if strategy_version.first_signal_at is None:
        strategy_version.first_signal_at = signal_at
    if risk_policy_version.first_signal_at is None:
        risk_policy_version.first_signal_at = signal_at
    session.flush()
    return signal, gate
