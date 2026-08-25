"""Deterministic production-code acceptance scenario for the paper-only stack."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.brokers.synthetic import (
    DeterministicClock,
    SyntheticPaperBroker,
    SyntheticScenario,
)
from spreadfinder.calendar import EntryWindowConfig, USMarketCalendar
from spreadfinder.db.enums import ConfirmationClass, EarningsSession, FeedType, OptionType
from spreadfinder.db.models import (
    AuditLog,
    Candidate,
    Fill,
    OptionLegSnapshot,
    OrderIntent,
    Position,
    RiskState,
    Signal,
)
from spreadfinder.domain.management import (
    ExpirySafetyObservation,
    PointInTimeMark,
    evaluate_counterfactual_policies,
    evaluate_expiry_safety,
    load_hold_with_expiry_safety_policy,
)
from spreadfinder.domain.spreads import (
    CreditSpread,
    OptionContract,
    OptionRight,
    TransactionCosts,
)
from spreadfinder.domain.strategy import (
    StrategyConfig,
    chain_snapshot_from_provider,
    generate_and_select,
)
from spreadfinder.operations import persist_report_if_absent
from spreadfinder.providers.earnings import EarningsEventData
from spreadfinder.providers.market import (
    EntitlementClassification,
    MarketSnapshotData,
    MarketStatus,
    OptionSnapshot,
    UnderlyingQuote,
)
from spreadfinder.reports import build_daily_report, build_weekly_report
from spreadfinder.services.events import ingest_earnings_revision
from spreadfinder.services.execution import (
    create_order_intent,
    reconcile_broker_state,
    submit_synthetic_or_recover,
)
from spreadfinder.services.positions import (
    PositionMarkData,
    persist_counterfactual_analysis,
    persist_position_mark,
    record_expiry_safety_decision,
    settle_natural_expiration,
)
from spreadfinder.services.snapshots import persist_market_snapshot
from spreadfinder.services.strategy import create_signal_if_current, persist_candidate_ledger
from spreadfinder.services.versions import ensure_risk_policy_version, ensure_strategy_version

ROOT = Path(__file__).parents[2]
PROVIDER_EVENT_ID = "spreadfinder-v2-synthetic-acceptance-v1"
EVENT_DATE = date(2026, 11, 27)
EXPIRATION = date(2026, 12, 4)
SOURCE_OBSERVED_AT = datetime(2026, 11, 27, 17, 30, tzinfo=UTC)
EARNINGS_AT = datetime(2026, 11, 27, 18, 5, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class SyntheticAcceptanceResult:
    rerun: bool
    early_close_verified: bool
    candidates: int
    eligible_candidates: int
    signals: int
    order_intents: int
    fills: int
    positions: int
    broker_orders: int
    realized_pnl: Decimal | None

    def as_dict(self) -> dict[str, object]:
        return {
            "rerun": self.rerun,
            "early_close_verified": self.early_close_verified,
            "candidates": self.candidates,
            "eligible_candidates": self.eligible_candidates,
            "signals": self.signals,
            "order_intents": self.order_intents,
            "fills": self.fills,
            "positions": self.positions,
            "broker_orders": self.broker_orders,
            "realized_pnl": str(self.realized_pnl) if self.realized_pnl is not None else None,
        }


def _event() -> EarningsEventData:
    return EarningsEventData.from_observation(
        symbol="ACME",
        provider="fixture",
        provider_event_id=PROVIDER_EVENT_ID,
        scheduled_date=EVENT_DATE,
        scheduled_release_at=EARNINGS_AT,
        session=EarningsSession.AMC,
        confirmation=ConfirmationClass.OFFICIAL,
        source_observed_at=SOURCE_OBSERVED_AT,
        first_seen_at=SOURCE_OBSERVED_AT - timedelta(days=7),
        evidence={"reference": "fixture://synthetic-acceptance", "confirmed": True},
        sanitized_payload={"fixture": "synthetic-acceptance-v1"},
        source_revision="1",
    )


def _option(
    option_type: OptionType,
    strike: str,
    bid: str,
    ask: str,
    delta: str,
    *,
    quote_at: datetime,
) -> OptionSnapshot:
    right = "P" if option_type is OptionType.PUT else "C"
    occ_symbol = f"ACME261204{right}{int(Decimal(strike) * Decimal('1000')):08d}"
    return OptionSnapshot(
        occ_symbol=occ_symbol,
        underlying="ACME",
        option_type=option_type,
        strike=Decimal(strike),
        expiration=EXPIRATION,
        multiplier=100,
        bid=Decimal(bid),
        ask=Decimal(ask),
        bid_size=25,
        ask_size=25,
        last=None,
        volume=500,
        open_interest=500,
        implied_volatility=Decimal("0.50"),
        delta=Decimal(delta),
        gamma=Decimal("0.01"),
        theta=Decimal("-0.02"),
        vega=Decimal("0.01"),
        quote_at=quote_at,
        trade_at=None,
        greeks_at=quote_at,
        source_feed="fixture",
    )


def _market(quote_at: datetime) -> MarketSnapshotData:
    options = (
        _option(OptionType.PUT, "100", "2.40", "2.60", "-0.50", quote_at=quote_at),
        _option(OptionType.CALL, "100", "2.40", "2.60", "0.50", quote_at=quote_at),
        _option(OptionType.PUT, "90", "0.30", "0.34", "-0.05", quote_at=quote_at),
        _option(OptionType.PUT, "88", "0.10", "0.12", "-0.03", quote_at=quote_at),
        _option(OptionType.CALL, "110", "0.28", "0.32", "0.05", quote_at=quote_at),
        _option(OptionType.CALL, "112", "0.08", "0.10", "0.03", quote_at=quote_at),
    )
    return MarketSnapshotData(
        symbol="ACME",
        snapshot_at=quote_at,
        provider_response_at=quote_at,
        source="fixture",
        feed_type=FeedType.FIXTURE,
        entitlement=EntitlementClassification.FIXTURE,
        maximum_known_delay_seconds=0,
        market_status=MarketStatus.OPEN,
        underlying=UnderlyingQuote(
            "ACME",
            Decimal("99.98"),
            Decimal("100.02"),
            Decimal("100"),
            100,
            100,
            quote_at,
            "fixture",
        ),
        options=options,
        raw_response_hash="d" * 64,
    )


def _spread(session: Session, candidate: Candidate, position: Position) -> CreditSpread:
    short = session.get(OptionLegSnapshot, candidate.short_leg_id)
    long = session.get(OptionLegSnapshot, candidate.long_leg_id)
    if short is None or long is None or short.multiplier is None:
        raise AssertionError("acceptance candidate legs are incomplete")
    right = OptionRight(short.option_type.value)
    return CreditSpread(
        short_contract=OptionContract(
            short.occ_symbol,
            short.underlying,
            right,
            short.strike,
            short.expiration.date(),
            Decimal(short.multiplier),
        ),
        long_contract=OptionContract(
            long.occ_symbol,
            long.underlying,
            right,
            long.strike,
            long.expiration.date(),
            Decimal(long.multiplier or 0),
        ),
        entry_credit=position.entry_cash_flow / Decimal(short.multiplier),
    )


def _counts(session: Session, *, rerun: bool, broker_orders: int) -> SyntheticAcceptanceResult:
    logical_event_id = _event().logical_event_id
    candidate_query = (
        select(func.count())
        .select_from(Candidate)
        .where(
            Candidate.event_revision_id.in_(
                select(Signal.event_revision_id).where(Signal.logical_event_id == logical_event_id)
            )
        )
    )
    eligible_query = candidate_query.where(Candidate.eligible.is_(True))
    signals = int(
        session.scalar(
            select(func.count())
            .select_from(Signal)
            .where(Signal.logical_event_id == logical_event_id)
        )
        or 0
    )
    intents = int(
        session.scalar(
            select(func.count())
            .select_from(OrderIntent)
            .join(Signal, OrderIntent.signal_id == Signal.id)
            .where(Signal.logical_event_id == logical_event_id)
        )
        or 0
    )
    fills = int(
        session.scalar(
            select(func.count())
            .select_from(Fill)
            .join(OrderIntent, Fill.order_intent_id == OrderIntent.id)
            .join(Signal, OrderIntent.signal_id == Signal.id)
            .where(Signal.logical_event_id == logical_event_id)
        )
        or 0
    )
    positions = tuple(
        session.scalars(select(Position).where(Position.logical_event_id == logical_event_id))
    )
    return SyntheticAcceptanceResult(
        rerun=rerun,
        early_close_verified=True,
        candidates=int(session.scalar(candidate_query) or 0),
        eligible_candidates=int(session.scalar(eligible_query) or 0),
        signals=signals,
        order_intents=intents,
        fills=fills,
        positions=len(positions),
        broker_orders=broker_orders,
        realized_pnl=positions[0].realized_pnl if positions else None,
    )


def run_synthetic_acceptance(
    sessions: sessionmaker[Session], *, code_commit: str
) -> SyntheticAcceptanceResult:
    """Run and persist the complete synthetic lifecycle, or verify an idempotent rerun."""

    with sessions.begin() as session:
        complete = session.scalar(
            select(AuditLog).where(
                AuditLog.action == "synthetic_acceptance.complete",
                AuditLog.object_id == PROVIDER_EVENT_ID,
            )
        )
        if complete is not None:
            result = _counts(session, rerun=True, broker_orders=1)
            if (result.signals, result.order_intents, result.fills, result.positions) != (
                1,
                1,
                2,
                1,
            ):
                raise AssertionError("synthetic acceptance rerun detected duplicate ledger rows")
            return result

    event = _event()
    calendar = USMarketCalendar()
    schedule = calendar.entry_schedule(event, EntryWindowConfig())
    if (
        schedule.market_close_at != datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
        or schedule.scan_start_at != SOURCE_OBSERVED_AT
        or schedule.order_start_at != datetime(2026, 11, 27, 17, 40, tzinfo=UTC)
    ):
        raise AssertionError("XNYS early-close entry window does not match the fixture")
    accepted_clock = DeterministicClock(schedule.scan_start_at)
    accepted_clock.advance(schedule.order_start_at - schedule.scan_start_at)
    broker = SyntheticPaperBroker(
        accepted_clock, scenario=SyntheticScenario.accepted_then_timeout(), seed=20260825
    )

    with sessions.begin() as session:
        ingested = ingest_earnings_revision(session, event)
        strategy_config = StrategyConfig.load(ROOT / "strategies" / "er_credit_hold_v1.json")
        strategy = ensure_strategy_version(session, strategy_config, code_commit=code_commit)
        risk_policy = ensure_risk_policy_version(
            session, json.loads((ROOT / "strategies" / "risk_policy_v1.json").read_text())
        )
        market = _market(schedule.order_start_at)
        snapshot = persist_market_snapshot(
            session,
            market,
            as_of=schedule.order_start_at,
            maximum_quote_age_seconds=strategy_config.maximum_quote_age_seconds,
        )
        selection = generate_and_select(
            chain_snapshot_from_provider(market),
            strategy_config,
            expiration=calendar.select_earliest_expiration(event, [EXPIRATION]),
            now=schedule.order_start_at,
        )
        if selection.best_put is None or selection.best_call is None:
            raise AssertionError("acceptance fixture must generate eligible put and call sides")
        candidates, selected = persist_candidate_ledger(
            session,
            event_revision=ingested.revision,
            strategy_version=strategy,
            snapshot=snapshot,
            selection=selection,
        )
        if selected is None or not any(item.rejection_reasons for item in candidates):
            raise AssertionError("acceptance fixture must persist selection and rejection reasons")
        risk = session.scalar(
            select(RiskState).where(RiskState.scope == "global").with_for_update()
        )
        if risk is None:
            risk = RiskState(
                scope="global",
                open_risk=Decimal("0"),
                new_risk_today=Decimal("0"),
                active_kill_switch=False,
                reason="synthetic acceptance fixture",
                changed_by="synthetic_acceptance",
            )
            session.add(risk)
        else:
            raise AssertionError(
                "synthetic acceptance requires a clean database risk state and never clears it"
            )
        session.flush()
        signal, gate = create_signal_if_current(
            session,
            candidate=selected,
            event_revision=ingested.revision,
            strategy_version=strategy,
            risk_policy_version=risk_policy,
            signal_at=schedule.order_start_at,
            scheduled_entry_start=schedule.order_start_at,
            order_deadline=schedule.order_deadline_at,
            operational_gates={
                "deployment_kill_switch_active": False,
                "reconciliation_fresh": True,
                "provider_connected": True,
                "broker_state_certain": True,
                "buying_power_sufficient": True,
            },
        )
        if not gate.accepted or signal is None:
            raise AssertionError(f"synthetic acceptance risk gate failed: {gate.reasons}")
        intent = create_order_intent(
            session,
            signal=signal,
            broker_adapter="synthetic",
            paper_account="SYNTHETIC-PAPER",
        )
        first_reconciliation = reconcile_broker_state(
            session,
            broker=broker,
            paper_account="SYNTHETIC-PAPER",
            now=accepted_clock.now(),
        )
        if first_reconciliation.run.status != "success":
            raise AssertionError("initial synthetic reconciliation failed")
        acknowledged = submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=accepted_clock.now(),
            deployment_kill_switch_active=False,
        )
        client_order_id = intent.client_order_id
        selected_id = selected.id
        if acknowledged.filled_quantity != 0 or len(broker.list_orders()) != 1:
            raise AssertionError("synthetic delayed-fill acknowledgment was not preserved")

    # A new database Session represents a worker restart. The broker remains the
    # authoritative external state and client-order lookup prevents resubmission.
    with sessions.begin() as restarted_session:
        restarted_intent = restarted_session.scalar(
            select(OrderIntent).where(OrderIntent.client_order_id == client_order_id)
        )
        if restarted_intent is None:
            raise AssertionError("order intent disappeared across worker restart")
        recovered = submit_synthetic_or_recover(
            restarted_session,
            intent=restarted_intent,
            broker=broker,
            now=accepted_clock.now(),
            deployment_kill_switch_active=False,
        )
        if recovered.broker_order_id != acknowledged.broker_order_id:
            raise AssertionError("worker restart created a duplicate broker order")

    accepted_clock.advance(timedelta(seconds=31))
    with sessions.begin() as session:
        reconciliation = reconcile_broker_state(
            session,
            broker=broker,
            paper_account="SYNTHETIC-PAPER",
            now=accepted_clock.now(),
        )
        if reconciliation.run.status != "success" or len(reconciliation.created_positions) != 1:
            raise AssertionError("delayed fill did not create one reconciled position")
        position = reconciliation.created_positions[0]
        candidate = session.get(Candidate, selected_id)
        if candidate is None:
            raise AssertionError("selected candidate disappeared")
        spread = _spread(session, candidate, position)

        post_event_mark_at = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
        persist_position_mark(
            session,
            position=position,
            data=PositionMarkData(
                marked_at=post_event_mark_at,
                source="fixture",
                stock_quote={
                    "bid": "99.99",
                    "ask": "100.01",
                    "quote_at": post_event_mark_at.isoformat(),
                },
                option_quotes=(
                    {
                        "occ_symbol": spread.short_contract.occ_symbol,
                        "bid": "0.01",
                        "ask": "0.03",
                    },
                    {
                        "occ_symbol": spread.long_contract.occ_symbol,
                        "bid": "0.00",
                        "ask": "0.01",
                    },
                ),
                broker_mark=Decimal("0.02"),
                conservative_close_debit=Decimal("0.03"),
                mid_close_debit=Decimal("0.02"),
                unrealized_pnl=position.entry_cash_flow - Decimal("3"),
                short_delta=Decimal("-0.01"),
                distance_to_short_strike=Decimal("10"),
                data_quality_status="valid",
            ),
        )
        safety_at = datetime(2026, 12, 4, 20, 30, tzinfo=UTC)
        quote_at = safety_at - timedelta(seconds=1)
        decision = evaluate_expiry_safety(
            spread=spread,
            observation=ExpirySafetyObservation(
                evaluated_at=safety_at,
                short_occ_symbol=spread.short_contract.occ_symbol,
                long_occ_symbol=spread.long_contract.occ_symbol,
                quote_source="fixture",
                underlying_price=Decimal("100"),
                underlying_quote_at=quote_at,
                short_delta=Decimal("-0.01"),
                short_ask=Decimal("0.02"),
                short_quote_at=quote_at,
                long_quote_at=quote_at,
                maximum_quote_age_seconds=10,
                position_reconciled=True,
                kill_switch_active=False,
                corporate_action_unresolved=False,
                ex_dividend_risk_unresolved=False,
                market_normal=True,
            ),
            policy=load_hold_with_expiry_safety_policy(),
        )
        if not decision.permit_natural_expiration:
            raise AssertionError("safe synthetic expiration was unexpectedly blocked")
        record_expiry_safety_decision(session, position=position, decision=decision)
        settled_at = datetime(2026, 12, 4, 21, 1, tzinfo=UTC)
        marks = (
            PointInTimeMark(
                quote_at=post_event_mark_at,
                available_at=post_event_mark_at,
                conservative_close_debit=Decimal("0.03"),
                regular_session_date=post_event_mark_at.date(),
                liquid=True,
                market_normal=True,
                data_quality_ok=True,
            ),
            PointInTimeMark(
                quote_at=settled_at,
                available_at=settled_at,
                conservative_close_debit=None,
                regular_session_date=settled_at.date(),
                liquid=False,
                market_normal=True,
                data_quality_ok=True,
                is_expiration_settlement=True,
                expiration_underlying_price=Decimal("100"),
            ),
        )
        costs = TransactionCosts(commissions=Decimal("0.02"))
        analysis = evaluate_counterfactual_policies(
            spread=spread,
            marks=marks,
            position_opened_at=position.opened_at,
            earnings_at=EARNINGS_AT,
            as_of=settled_at,
            expiry_safety_decision=decision,
            mark_history_complete=True,
            costs=costs,
            close_slippage_per_share=Decimal("0.01"),
        )
        persist_counterfactual_analysis(session, position=position, analysis=analysis)
        internal_pnl = position.entry_cash_flow - costs.total
        settle_natural_expiration(
            session,
            position=position,
            spread=spread,
            decision=decision,
            settlement_price=Decimal("100"),
            settled_at=settled_at,
            costs=costs,
            broker_reported_pnl=internal_pnl,
            conservative_adjustment=Decimal("2"),
        )
        daily_start = datetime(2026, 12, 4, tzinfo=UTC)
        daily_end = daily_start + timedelta(days=1)
        persist_report_if_absent(
            session,
            report=build_daily_report(
                session,
                period_start=daily_start,
                period_end=daily_end,
                generated_at=settled_at,
            ),
            period_start=daily_start,
            period_end=daily_end,
        )
        weekly_start = datetime(2026, 11, 27, tzinfo=UTC)
        weekly_end = datetime(2026, 12, 5, tzinfo=UTC)
        persist_report_if_absent(
            session,
            report=build_weekly_report(
                session,
                period_start=weekly_start,
                period_end=weekly_end,
                generated_at=settled_at,
            ),
            period_start=weekly_start,
            period_end=weekly_end,
        )
        session.add(
            AuditLog(
                actor="synthetic_acceptance",
                action="synthetic_acceptance.complete",
                object_type="fixture_lifecycle",
                object_id=PROVIDER_EVENT_ID,
                details={
                    "early_close_verified": True,
                    "worker_restart_recovered": True,
                    "external_request_performed": False,
                    "broker_orders": len(broker.list_orders()),
                },
            )
        )
        session.flush()
        first = _counts(session, rerun=False, broker_orders=len(broker.list_orders()))
        if (first.signals, first.order_intents, first.fills, first.positions) != (1, 1, 2, 1):
            raise AssertionError(
                "synthetic acceptance did not produce the exact ledger cardinality"
            )

    rerun = run_synthetic_acceptance(sessions, code_commit=code_commit)
    if not rerun.rerun:
        raise AssertionError("synthetic acceptance idempotent rerun was not recognized")
    return first
