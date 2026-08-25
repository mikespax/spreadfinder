from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, sessionmaker

from spreadfinder.calendar import EntryWindowConfig, USMarketCalendar
from spreadfinder.db.enums import (
    ConfirmationClass,
    EarningsSession,
    FeedType,
    OptionType,
)
from spreadfinder.db.models import RiskState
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
    with factory.begin() as session:
        session.execute(delete(RiskState))
    yield factory
    outer.rollback()
    connection.close()
    engine.dispose()


def event(
    provider_event_id: str,
    *,
    confirmation: ConfirmationClass = ConfirmationClass.OFFICIAL,
    observed_at: datetime = NOW,
    payload_revision: str = "1",
) -> EarningsEventData:
    return EarningsEventData.from_observation(
        symbol="ACME",
        provider="fixture",
        provider_event_id=provider_event_id,
        scheduled_date=date(2026, 8, 25),
        session=EarningsSession.AMC,
        confirmation=confirmation,
        source_observed_at=observed_at,
        first_seen_at=NOW,
        evidence={"reference": "fixture://confirmed"},
        sanitized_payload={"revision": payload_revision},
    )


def option(
    symbol: str,
    option_type: OptionType,
    strike: str,
    bid: str,
    ask: str,
    delta: str,
) -> OptionSnapshot:
    return OptionSnapshot(
        occ_symbol=symbol,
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


def market_data(unique: str) -> MarketSnapshotData:
    options = (
        option(f"{unique}-ATM-P", OptionType.PUT, "100", "2.40", "2.60", "-0.50"),
        option(f"{unique}-ATM-C", OptionType.CALL, "100", "2.40", "2.60", "0.50"),
        option(f"{unique}-90P", OptionType.PUT, "90", "0.30", "0.34", "-0.05"),
        option(f"{unique}-88P", OptionType.PUT, "88", "0.10", "0.12", "-0.03"),
        option(f"{unique}-110C", OptionType.CALL, "110", "0.28", "0.32", "0.05"),
        option(f"{unique}-112C", OptionType.CALL, "112", "0.08", "0.10", "0.03"),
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
            "ACME", Decimal("99.98"), Decimal("100.02"), Decimal("100"), 100, 100, NOW, "fixture"
        ),
        options=options,
        raw_response_hash="a" * 64,
    )


def prepare_candidates(session: Session, event_data: EarningsEventData, unique: str):
    ingested = ingest_earnings_revision(session, event_data)
    config = StrategyConfig.load(ROOT / "strategies" / "er_credit_hold_v1.json")
    strategy = ensure_strategy_version(session, config, code_commit="test")
    risk = ensure_risk_policy_version(
        session, json.loads((ROOT / "strategies" / "risk_policy_v1.json").read_text())
    )
    data = market_data(unique)
    snapshot = persist_market_snapshot(session, data, as_of=NOW, maximum_quote_age_seconds=10)
    selection = generate_and_select(
        chain_snapshot_from_provider(data), config, expiration=EXPIRATION, now=NOW
    )
    _, selected = persist_candidate_ledger(
        session,
        event_revision=ingested.revision,
        strategy_version=strategy,
        snapshot=snapshot,
        selection=selection,
    )
    assert selected is not None
    return ingested.revision, strategy, risk, selected


def operational_gates() -> dict[str, bool]:
    return {
        "deployment_kill_switch_active": False,
        "reconciliation_fresh": True,
        "provider_connected": True,
        "broker_state_certain": True,
        "buying_power_sufficient": True,
    }


def test_revision_history_is_idempotent_and_has_one_current_row(
    sessions: sessionmaker[Session],
) -> None:
    key = f"revision-{uuid.uuid4()}"
    first_event = event(key)
    with sessions.begin() as session:
        first = ingest_earnings_revision(session, first_event)
        duplicate = ingest_earnings_revision(session, first_event)
        assert first.created
        assert not duplicate.created
        revised = ingest_earnings_revision(
            session,
            event(
                key,
                observed_at=NOW + timedelta(minutes=1),
                payload_revision="2",
            ),
        )
        assert revised.created
        assert revised.revision.revision_number == 2
        assert first.revision.superseded_by_id == revised.revision.id


def test_signal_is_idempotent_and_event_revision_change_fails_closed(
    sessions: sessionmaker[Session],
) -> None:
    unique = uuid.uuid4().hex[:8]
    event_data = event(f"signal-{unique}")
    with sessions.begin() as session:
        revision, strategy, risk, selected = prepare_candidates(session, event_data, unique)
        existing_global = (
            session.query(RiskState).filter_by(scope="global").with_for_update().one_or_none()
        )
        if existing_global is None:
            session.add(
                RiskState(
                    scope="global", active_kill_switch=False, reason="fixture", changed_by="test"
                )
            )
        else:
            existing_global.active_kill_switch = False
        schedule = USMarketCalendar().entry_schedule(event_data, EntryWindowConfig())
        first, first_gate = create_signal_if_current(
            session,
            candidate=selected,
            event_revision=revision,
            strategy_version=strategy,
            risk_policy_version=risk,
            signal_at=NOW,
            scheduled_entry_start=schedule.order_start_at,
            order_deadline=schedule.order_deadline_at,
            operational_gates=operational_gates(),
        )
        second, second_gate = create_signal_if_current(
            session,
            candidate=selected,
            event_revision=revision,
            strategy_version=strategy,
            risk_policy_version=risk,
            signal_at=NOW,
            scheduled_entry_start=schedule.order_start_at,
            order_deadline=schedule.order_deadline_at,
            operational_gates=operational_gates(),
        )
        assert first_gate.accepted and second_gate.accepted
        assert first is not None and second is not None and first.id == second.id

        ingest_earnings_revision(
            session,
            event(
                event_data.provider_event_id,
                observed_at=NOW + timedelta(minutes=1),
                payload_revision="changed",
            ),
        )
        blocked, gate = create_signal_if_current(
            session,
            candidate=selected,
            event_revision=revision,
            strategy_version=strategy,
            risk_policy_version=risk,
            signal_at=NOW,
            scheduled_entry_start=schedule.order_start_at,
            order_deadline=schedule.order_deadline_at,
            operational_gates=operational_gates(),
        )
        assert blocked is None
        assert gate.reasons == ("event_revision_changed",)


def test_estimated_current_event_cannot_create_signal(sessions: sessionmaker[Session]) -> None:
    unique = uuid.uuid4().hex[:8]
    estimated = event(f"estimated-{unique}", confirmation=ConfirmationClass.ESTIMATED)
    with sessions.begin() as session:
        revision, strategy, risk, selected = prepare_candidates(session, estimated, unique)
        blocked, gate = create_signal_if_current(
            session,
            candidate=selected,
            event_revision=revision,
            strategy_version=strategy,
            risk_policy_version=risk,
            signal_at=NOW,
            scheduled_entry_start=NOW,
            order_deadline=NOW + timedelta(minutes=10),
            operational_gates=operational_gates(),
        )
        assert blocked is None
        assert gate.reasons == ("event_revision_ineligible",)
