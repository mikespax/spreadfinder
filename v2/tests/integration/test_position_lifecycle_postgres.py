from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.brokers.base import BrokerActivityType
from spreadfinder.brokers.synthetic import (
    DeterministicClock,
    SyntheticPaperBroker,
    SyntheticScenario,
)
from spreadfinder.db.enums import PositionState
from spreadfinder.db.models import BrokerEvent, OrderIntent, Position, PositionMark, ReportRun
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
from spreadfinder.services.execution import (
    create_close_order_intent,
    reconcile_broker_state,
    submit_synthetic_close_or_recover,
    submit_synthetic_or_recover,
)
from spreadfinder.services.positions import (
    PositionMarkData,
    ingest_unlinked_lifecycle_activity,
    persist_counterfactual_analysis,
    persist_position_mark,
    record_expiry_safety_decision,
    settle_natural_expiration,
)
from tests.integration.test_execution_postgres import NOW, _prepare, _prime_reconciliation

pytestmark = pytest.mark.integration


@pytest.fixture
def sessions() -> sessionmaker[Session]:
    url = os.environ.get("SPREADFINDER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SPREADFINDER_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    connection: Connection = engine.connect()
    outer = connection.begin()
    factory = sessionmaker(
        connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    yield factory
    outer.rollback()
    connection.close()
    engine.dispose()


def _open_position(
    session: Session, broker: SyntheticPaperBroker, unique: str
) -> tuple[OrderIntent, Position]:
    intent, _ = _prepare(session, unique)
    _prime_reconciliation(session, broker)
    submit_synthetic_or_recover(
        session,
        intent=intent,
        broker=broker,
        now=NOW,
        deployment_kill_switch_active=False,
    )
    result = reconcile_broker_state(
        session, broker=broker, paper_account="SYNTHETIC-PAPER", now=broker.clock.now()
    )
    assert result.run.status == "success" and len(result.created_positions) == 1
    return intent, result.created_positions[0]


def _spread(position: Position) -> CreditSpread:
    expiration = date(2026, 8, 28)
    return CreditSpread(
        short_contract=OptionContract(
            "ACME260828P00090000",
            "ACME",
            OptionRight.PUT,
            Decimal("90"),
            expiration,
            Decimal("100"),
        ),
        long_contract=OptionContract(
            "ACME260828P00088000",
            "ACME",
            OptionRight.PUT,
            Decimal("88"),
            expiration,
            Decimal("100"),
        ),
        entry_credit=position.entry_cash_flow / Decimal("100"),
    )


def test_combined_close_removes_broker_position_and_reconciles_exact_pnl(
    sessions: sessionmaker[Session],
) -> None:
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), SyntheticScenario.immediate_fill(), seed=81
    )
    with sessions.begin() as session:
        _, position = _open_position(session, broker, "combined-close")
        broker.clock.advance(timedelta(minutes=1))
        close_intent = create_close_order_intent(
            session,
            position=position,
            limit_debit=Decimal("0.05"),
            allowed_submission_start=broker.clock.now(),
            allowed_submission_end=broker.clock.now() + timedelta(minutes=10),
        )
        submit_synthetic_close_or_recover(
            session,
            intent=close_intent,
            broker=broker,
            now=broker.clock.now(),
            quotes_fresh=True,
            account_state_certain=True,
        )
        assert broker.list_positions() == ()
        result = reconcile_broker_state(
            session,
            broker=broker,
            paper_account="SYNTHETIC-PAPER",
            now=broker.clock.now(),
        )
        assert result.run.status == "success"
        assert position.state is PositionState.CLOSED
        assert position.realized_pnl == Decimal("15.960000")
        assert position.open_quantity == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(OrderIntent)
                .where(OrderIntent.signal_id == position.signal_id)
            )
            == 2
        )


@pytest.mark.e2e
def test_safe_expiration_marks_counterfactuals_and_pnl_are_idempotent(
    sessions: sessionmaker[Session],
) -> None:
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), SyntheticScenario.immediate_fill(), seed=82
    )
    with sessions.begin() as session:
        _, position = _open_position(session, broker, "safe-expiry")
        spread = _spread(position)
        mark_at = datetime(2026, 8, 27, 15, 0, tzinfo=UTC)
        mark = persist_position_mark(
            session,
            position=position,
            data=PositionMarkData(
                marked_at=mark_at,
                source="fixture",
                stock_quote={"bid": "99.99", "ask": "100.01", "quote_at": mark_at.isoformat()},
                option_quotes=(
                    {"occ_symbol": spread.short_contract.occ_symbol, "bid": "0.01", "ask": "0.02"},
                    {"occ_symbol": spread.long_contract.occ_symbol, "bid": "0", "ask": "0.01"},
                ),
                broker_mark=Decimal("0.01"),
                conservative_close_debit=Decimal("0.02"),
                mid_close_debit=Decimal("0.01"),
                unrealized_pnl=Decimal("18"),
                short_delta=Decimal("-0.01"),
                distance_to_short_strike=Decimal("10"),
                data_quality_status="valid",
            ),
        )
        assert (
            persist_position_mark(
                session,
                position=position,
                data=PositionMarkData(
                    marked_at=mark_at,
                    source="fixture",
                    stock_quote={"bid": "99.99", "ask": "100.01", "quote_at": mark_at.isoformat()},
                    option_quotes=(
                        {"occ_symbol": spread.short_contract.occ_symbol},
                        {"occ_symbol": spread.long_contract.occ_symbol},
                    ),
                    broker_mark=Decimal("0.01"),
                    conservative_close_debit=Decimal("0.02"),
                    mid_close_debit=Decimal("0.01"),
                    unrealized_pnl=Decimal("18"),
                    short_delta=Decimal("-0.01"),
                    distance_to_short_strike=Decimal("10"),
                    data_quality_status="valid",
                ),
            ).id
            == mark.id
        )
        safety_at = datetime(2026, 8, 28, 19, 30, tzinfo=UTC)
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
        assert decision.permit_natural_expiration
        record_expiry_safety_decision(session, position=position, decision=decision)
        expiration_time = datetime(2026, 8, 28, 20, 1, tzinfo=UTC)
        point_marks = (
            PointInTimeMark(
                quote_at=mark_at,
                available_at=mark_at,
                conservative_close_debit=Decimal("0.02"),
                regular_session_date=mark_at.date(),
                liquid=True,
                market_normal=True,
                data_quality_ok=True,
            ),
            PointInTimeMark(
                quote_at=expiration_time,
                available_at=expiration_time,
                conservative_close_debit=None,
                regular_session_date=expiration_time.date(),
                liquid=False,
                market_normal=True,
                data_quality_ok=True,
                is_expiration_settlement=True,
                expiration_underlying_price=Decimal("100"),
            ),
        )
        analysis = evaluate_counterfactual_policies(
            spread=spread,
            marks=point_marks,
            position_opened_at=position.opened_at,
            earnings_at=datetime(2026, 8, 25, 20, 5, tzinfo=UTC),
            as_of=expiration_time,
            expiry_safety_decision=decision,
            mark_history_complete=True,
            costs=TransactionCosts(commissions=Decimal("0.02")),
        )
        persist_counterfactual_analysis(session, position=position, analysis=analysis)
        expired = settle_natural_expiration(
            session,
            position=position,
            spread=spread,
            decision=decision,
            settlement_price=Decimal("100"),
            settled_at=expiration_time,
            costs=TransactionCosts(commissions=Decimal("0.02")),
            broker_reported_pnl=Decimal("20.98"),
            conservative_adjustment=Decimal("2.00"),
        )
        assert expired.state is PositionState.EXPIRED
        assert expired.realized_pnl == Decimal("20.980000")
        assert expired.conservative_adjusted_pnl == Decimal("18.980000")
        assert (
            settle_natural_expiration(
                session,
                position=expired,
                spread=spread,
                decision=decision,
                settlement_price=Decimal("100"),
                settled_at=expiration_time,
            ).id
            == expired.id
        )
        assert session.scalar(select(func.count()).select_from(PositionMark)) == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(ReportRun)
                .where(ReportRun.report_type == "counterfactual")
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(BrokerEvent)
                .where(BrokerEvent.event_type == "activity.expiration")
            )
            == 1
        )


def test_assignment_activity_is_preserved_and_fails_closed(
    sessions: sessionmaker[Session],
) -> None:
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), SyntheticScenario.immediate_fill(), seed=83
    )
    with sessions.begin() as session:
        _, position = _open_position(session, broker, "assignment")
        activity = broker.emit_lifecycle_activity(
            BrokerActivityType.ASSIGNMENT,
            occ_symbol="ACME260828P00090000",
        )
        ingest_unlinked_lifecycle_activity(
            session,
            broker_adapter="synthetic",
            paper_account="SYNTHETIC-PAPER",
            activity=activity,
        )
        assert position.state is PositionState.ASSIGNED
        assert position.reconciliation_state == "lifecycle_pending"
