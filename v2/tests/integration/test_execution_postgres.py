from __future__ import annotations

import json
import os
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.brokers.base import BrokerOrderState
from spreadfinder.brokers.synthetic import (
    DeterministicClock,
    SyntheticPaperBroker,
    SyntheticScenario,
)
from spreadfinder.db.enums import (
    ConfirmationClass,
    EarningsSession,
    FeedType,
    OptionType,
    PositionState,
)
from spreadfinder.db.models import (
    BrokerEvent,
    Fill,
    KillSwitchEvent,
    OrderIntent,
    Position,
    PositionLeg,
    ReconciliationRun,
    RiskState,
)
from spreadfinder.domain.strategy import (
    StrategyConfig,
    chain_snapshot_from_provider,
    generate_and_select,
)
from spreadfinder.providers.earnings import EarningsEventData
from spreadfinder.providers.market import (
    EntitlementClassification,
    MarketSnapshotData,
    MarketStatus,
    OptionSnapshot,
    UnderlyingQuote,
)
from spreadfinder.services.events import ingest_earnings_revision
from spreadfinder.services.execution import (
    SubmissionBlocked,
    assemble_submission_permit,
    cancel_synthetic_order,
    create_order_intent,
    reconcile_broker_state,
    submit_synthetic_or_recover,
)
from spreadfinder.services.snapshots import persist_market_snapshot
from spreadfinder.services.strategy import create_signal_if_current, persist_candidate_ledger
from spreadfinder.services.versions import ensure_risk_policy_version, ensure_strategy_version

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
NOW = datetime(2026, 8, 25, 19, 40, tzinfo=UTC)
EXPIRATION = date(2026, 8, 28)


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


def _event(unique: str) -> EarningsEventData:
    return EarningsEventData.from_observation(
        symbol="ACME",
        provider="fixture",
        provider_event_id=f"execution-{unique}",
        scheduled_date=NOW.date(),
        session=EarningsSession.AMC,
        confirmation=ConfirmationClass.OFFICIAL,
        source_observed_at=NOW,
        first_seen_at=NOW,
        evidence={"reference": "fixture://execution"},
        sanitized_payload={"revision": "1"},
    )


def _option(
    symbol: str,
    option_type: OptionType,
    strike: str,
    bid: str,
    ask: str,
    delta: str,
) -> OptionSnapshot:
    del symbol
    right = "P" if option_type is OptionType.PUT else "C"
    occ_symbol = f"ACME260828{right}{int(Decimal(strike) * Decimal('1000')):08d}"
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
        quote_at=NOW,
        trade_at=None,
        greeks_at=NOW,
        source_feed="fixture",
    )


def _market(unique: str) -> MarketSnapshotData:
    options = (
        _option(f"{unique}ATMP", OptionType.PUT, "100", "2.40", "2.60", "-0.50"),
        _option(f"{unique}ATMC", OptionType.CALL, "100", "2.40", "2.60", "0.50"),
        _option(f"{unique}90P", OptionType.PUT, "90", "0.30", "0.34", "-0.05"),
        _option(f"{unique}88P", OptionType.PUT, "88", "0.10", "0.12", "-0.03"),
        _option(f"{unique}110C", OptionType.CALL, "110", "0.28", "0.32", "0.05"),
        _option(f"{unique}112C", OptionType.CALL, "112", "0.08", "0.10", "0.03"),
    )
    return MarketSnapshotData(
        symbol="ACME",
        snapshot_at=NOW,
        provider_response_at=NOW,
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
            NOW,
            "fixture",
        ),
        options=options,
        raw_response_hash="b" * 64,
    )


def _prepare(session: Session, unique: str, *, paper_account: str = "SYNTHETIC-PAPER"):
    event = _event(unique)
    ingested = ingest_earnings_revision(session, event)
    config = StrategyConfig.load(ROOT / "strategies" / "er_credit_hold_v1.json")
    strategy = ensure_strategy_version(session, config, code_commit="execution-test")
    risk_policy = ensure_risk_policy_version(
        session, json.loads((ROOT / "strategies" / "risk_policy_v1.json").read_text())
    )
    market = _market(unique)
    snapshot = persist_market_snapshot(session, market, as_of=NOW, maximum_quote_age_seconds=10)
    selection = generate_and_select(
        chain_snapshot_from_provider(market), config, expiration=EXPIRATION, now=NOW
    )
    _, candidate = persist_candidate_ledger(
        session,
        event_revision=ingested.revision,
        strategy_version=strategy,
        snapshot=snapshot,
        selection=selection,
    )
    assert candidate is not None
    global_risk = session.scalar(
        select(RiskState).where(RiskState.scope == "global").with_for_update()
    )
    if global_risk is None:
        global_risk = RiskState(
            scope="global",
            open_risk=Decimal("0"),
            new_risk_today=Decimal("0"),
            active_kill_switch=False,
            reason="execution fixture",
            changed_by="test",
        )
        session.add(global_risk)
        session.flush()
    else:
        global_risk.open_risk = Decimal("0")
        global_risk.new_risk_today = Decimal("0")
        global_risk.active_kill_switch = False
    signal, gate = create_signal_if_current(
        session,
        candidate=candidate,
        event_revision=ingested.revision,
        strategy_version=strategy,
        risk_policy_version=risk_policy,
        signal_at=NOW,
        scheduled_entry_start=NOW - timedelta(minutes=1),
        order_deadline=NOW + timedelta(minutes=10),
        operational_gates={
            "deployment_kill_switch_active": False,
            "reconciliation_fresh": True,
            "provider_connected": True,
            "broker_state_certain": True,
            "buying_power_sufficient": True,
        },
    )
    assert gate.accepted and signal is not None
    intent = create_order_intent(
        session,
        signal=signal,
        broker_adapter="synthetic",
        paper_account=paper_account,
    )
    return intent, candidate


def _prime_reconciliation(
    session: Session, broker: SyntheticPaperBroker, paper_account: str = "SYNTHETIC-PAPER"
) -> None:
    result = reconcile_broker_state(session, broker=broker, paper_account=paper_account, now=NOW)
    assert result.run.status == "success"


def test_delayed_fill_reconciles_exactly_once(sessions: sessionmaker[Session]) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(DeterministicClock(NOW))
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        assert Decimal(str(intent.repricing_policy["minimum_limit_price"])) == Decimal(
            str(intent.repricing_policy["risk_reservation_floor"])
        )
        _prime_reconciliation(session, broker)
        accepted = submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        assert accepted.state is BrokerOrderState.ACCEPTED

    broker.clock.advance(timedelta(seconds=31))
    with sessions.begin() as session:
        intent = session.scalar(
            select(OrderIntent).where(OrderIntent.client_order_id == accepted.client_order_id)
        )
        assert intent is not None
        first = reconcile_broker_state(
            session, broker=broker, paper_account="SYNTHETIC-PAPER", now=broker.clock.now()
        )
        assert first.run.status == "success"
        assert len(first.created_positions) == 1
        position = first.created_positions[0]
        assert position.state is PositionState.OPEN
        assert position.entry_cash_flow == Decimal("21.000000")
        assert (
            len(tuple(session.scalars(select(Fill).where(Fill.order_intent_id == intent.id)))) == 2
        )
        assert (
            len(
                tuple(
                    session.scalars(
                        select(PositionLeg).where(PositionLeg.position_id == position.id)
                    )
                )
            )
            == 2
        )

        second = reconcile_broker_state(
            session, broker=broker, paper_account="SYNTHETIC-PAPER", now=broker.clock.now()
        )
        assert second.run.status == "success"
        assert not second.created_positions
        assert (
            session.scalar(
                select(func.count())
                .select_from(Position)
                .where(Position.signal_id == intent.signal_id)
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count()).select_from(Fill).where(Fill.order_intent_id == intent.id)
            )
            == 2
        )


@pytest.mark.e2e
def test_accepted_before_timeout_recovers_after_worker_session_restart(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), scenario=SyntheticScenario.accepted_then_timeout()
    )
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        recovered = submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        client_order_id = intent.client_order_id
        assert recovered.state is BrokerOrderState.ACCEPTED

    with sessions.begin() as restarted_session:
        restarted_intent = restarted_session.scalar(
            select(OrderIntent).where(OrderIntent.client_order_id == client_order_id)
        )
        assert restarted_intent is not None
        duplicate = submit_synthetic_or_recover(
            restarted_session,
            intent=restarted_intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        assert duplicate.broker_order_id == recovered.broker_order_id
        assert len(broker.list_orders()) == 1
        attempts = tuple(
            restarted_session.scalars(
                select(BrokerEvent).where(
                    BrokerEvent.order_intent_id == restarted_intent.id,
                    BrokerEvent.event_type == "submission.attempted",
                )
            )
        )
        assert len(attempts) == 1


def test_duplicate_fill_polling_is_idempotent(sessions: sessionmaker[Session]) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), scenario=SyntheticScenario.immediate_fill()
    )
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        first = submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        second = submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        assert first.broker_order_id == second.broker_order_id
        reconcile_broker_state(session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW)
        reconcile_broker_state(session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW)
        assert (
            session.scalar(
                select(func.count()).select_from(Fill).where(Fill.order_intent_id == intent.id)
            )
            == 2
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(Position)
                .where(Position.signal_id == intent.signal_id)
            )
            == 1
        )


def test_cancellation_fill_race_opens_position_and_does_not_release_risk(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    scenario = SyntheticScenario(name="cancel-race", fill_delay=None, cancellation_race_fill=True)
    broker = SyntheticPaperBroker(DeterministicClock(NOW), scenario=scenario)
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        result = cancel_synthetic_order(
            session, intent=intent, broker=broker, now=NOW + timedelta(seconds=1)
        )
        assert result.state is BrokerOrderState.FILLED
        reconciled = reconcile_broker_state(
            session,
            broker=broker,
            paper_account="SYNTHETIC-PAPER",
            now=NOW + timedelta(seconds=1),
        )
        assert reconciled.run.status == "success"
        assert len(reconciled.created_positions) == 1
        risk = session.scalar(select(RiskState).where(RiskState.scope == "global"))
        assert risk is not None and risk.open_risk > 0
        releases = tuple(
            session.scalars(
                select(BrokerEvent).where(
                    BrokerEvent.order_intent_id == intent.id,
                    BrokerEvent.event_type == "risk_reservation.released",
                )
            )
        )
        assert not releases


def test_confirmed_nonfill_cancellation_releases_reserved_open_risk_once(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(DeterministicClock(NOW), scenario=SyntheticScenario.no_fill())
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        cancel_synthetic_order(
            session, intent=intent, broker=broker, now=NOW + timedelta(seconds=1)
        )
        risk = session.scalar(select(RiskState).where(RiskState.scope == "global"))
        assert risk is not None and risk.open_risk == Decimal("0")
        cancel_synthetic_order(
            session, intent=intent, broker=broker, now=NOW + timedelta(seconds=2)
        )
        assert risk.open_risk == Decimal("0")
        assert (
            session.scalar(
                select(func.count())
                .select_from(BrokerEvent)
                .where(
                    BrokerEvent.order_intent_id == intent.id,
                    BrokerEvent.event_type == "risk_reservation.released",
                )
            )
            == 1
        )


def test_unexpected_position_activates_database_kill_switch(
    sessions: sessionmaker[Session],
) -> None:
    broker = SyntheticPaperBroker(DeterministicClock(NOW))
    broker.inject_unexpected_position("ACME260828P00090000")
    with sessions.begin() as session:
        global_risk = session.scalar(
            select(RiskState).where(RiskState.scope == "global").with_for_update()
        )
        if global_risk is None:
            global_risk = RiskState(
                scope="global", active_kill_switch=False, reason="test", changed_by="test"
            )
            session.add(global_risk)
        else:
            global_risk.active_kill_switch = False
        result = reconcile_broker_state(
            session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW
        )
        assert result.run.status == "failed"
        assert result.discrepancies[0]["type"] == "unexpected_broker_position"
        assert global_risk.active_kill_switch
        assert (
            session.scalar(
                select(func.count())
                .select_from(KillSwitchEvent)
                .where(KillSwitchEvent.reconciliation_run_id == result.run.id)
            )
            == 1
        )


def test_account_mismatch_fails_reconciliation_and_submission_permit(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(DeterministicClock(NOW))
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique, paper_account="EXPECTED-PAPER")
        mismatch = reconcile_broker_state(
            session, broker=broker, paper_account="EXPECTED-PAPER", now=NOW
        )
        assert mismatch.run.status == "failed"
        assert {item["type"] for item in mismatch.discrepancies} == {"account_mismatch"}

        risk = session.scalar(
            select(RiskState).where(RiskState.scope == "global").with_for_update()
        )
        assert risk is not None
        risk.active_kill_switch = False
        session.add(
            ReconciliationRun(
                broker_adapter="synthetic",
                paper_account="EXPECTED-PAPER",
                started_at=NOW,
                completed_at=NOW,
                status="success",
                discrepancies=[],
                evidence_hash="c" * 64,
            )
        )
        session.flush()
        permit = assemble_submission_permit(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        assert not permit.allowed
        assert permit.reasons == ("paper_account_mismatch",)
        with pytest.raises(SubmissionBlocked, match="synthetic broker"):

            class ExternalNameBroker:
                name = "external"

            submit_synthetic_or_recover(
                session,
                intent=intent,
                broker=ExternalNameBroker(),  # type: ignore[arg-type]
                now=NOW,
                deployment_kill_switch_active=False,
            )


@pytest.mark.parametrize(
    "bad_legs",
    [
        (("ACME260828P00090000", -2), ("ACME260828P00088000", 1)),
        (("ACME260828P00090000", 1), ("ACME260828P00088000", -1)),
    ],
)
def test_wrong_direction_or_unequal_broker_legs_fail_closed(
    sessions: sessionmaker[Session], bad_legs: tuple[tuple[str, int], tuple[str, int]]
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), scenario=SyntheticScenario.immediate_fill()
    )
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        broker_position_id = next(iter(broker._positions))
        broker._positions[broker_position_id] = replace(
            broker._positions[broker_position_id], legs=bad_legs
        )
        result = reconcile_broker_state(
            session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW
        )
        assert result.run.status == "failed"
        assert "broker_position_not_defined_risk" in {
            str(item["type"]) for item in result.discrepancies
        }
        risk = session.scalar(select(RiskState).where(RiskState.scope == "global"))
        assert risk is not None and risk.active_kill_switch


def test_out_of_order_terminal_nonfill_cannot_release_filled_risk(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), scenario=SyntheticScenario.immediate_fill()
    )
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        filled = submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        reconcile_broker_state(session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW)
        order_id = broker._client_orders[intent.client_order_id]
        broker._orders[order_id].snapshot = replace(
            filled,
            state=BrokerOrderState.CANCELED,
            filled_quantity=0,
            average_net_price=None,
            updated_at=NOW - timedelta(seconds=1),
        )
        result = reconcile_broker_state(
            session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW
        )
        assert result.run.status == "failed"
        assert "broker_order_state_conflict" in {str(item["type"]) for item in result.discrepancies}
        risk = session.scalar(select(RiskState).where(RiskState.scope == "global"))
        assert risk is not None and risk.open_risk > 0 and risk.active_kill_switch


def test_recovered_working_order_after_deadline_is_canceled_not_left_working(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(DeterministicClock(NOW), scenario=SyntheticScenario.no_fill())
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        recovered = submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=intent.allowed_submission_end,
            deployment_kill_switch_active=False,
        )
        assert recovered.state is BrokerOrderState.CANCELED


def test_broker_fill_side_mismatch_activates_reconciliation_kill_switch(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), scenario=SyntheticScenario.immediate_fill()
    )
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        first_fill_index = next(
            index
            for index, activity in enumerate(broker._activities)
            if activity.activity_type.value == "fill"
        )
        original = broker._activities[first_fill_index]
        broker._activities[first_fill_index] = replace(
            original, side="buy" if original.side == "sell" else "sell"
        )
        result = reconcile_broker_state(
            session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW
        )
        assert result.run.status == "failed"
        assert "broker_fill_conflict" in {str(item["type"]) for item in result.discrepancies}
        risk = session.scalar(select(RiskState).where(RiskState.scope == "global"))
        assert risk is not None and risk.active_kill_switch


def test_fill_without_client_order_id_correlates_by_known_broker_order_id(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), scenario=SyntheticScenario.immediate_fill()
    )
    with sessions.begin() as session:
        intent, _ = _prepare(session, unique)
        _prime_reconciliation(session, broker)
        submit_synthetic_or_recover(
            session,
            intent=intent,
            broker=broker,
            now=NOW,
            deployment_kill_switch_active=False,
        )
        broker._activities = [
            replace(activity, client_order_id=None)
            if activity.activity_type.value in {"fill", "fee"}
            else activity
            for activity in broker._activities
        ]
        result = reconcile_broker_state(
            session, broker=broker, paper_account="SYNTHETIC-PAPER", now=NOW
        )
        assert result.run.status == "success"
        assert len(result.created_positions) == 1
        assert (
            session.scalar(
                select(func.count()).select_from(Fill).where(Fill.order_intent_id == intent.id)
            )
            == 2
        )
