from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from spreadfinder.db.base import Base
from spreadfinder.db.enums import (
    ConfirmationClass,
    EarningsSession,
    EligibilityState,
    FeedType,
    OptionType,
    OrderDesiredState,
    PositionState,
    SignalState,
    SpreadSide,
)
from spreadfinder.db.models import (
    Candidate,
    EarningsEvent,
    EarningsEventRevision,
    Fill,
    MarketSnapshot,
    OptionLegSnapshot,
    OrderIntent,
    Position,
    ReportRun,
    RiskPolicyVersion,
    Signal,
    StrategyVersion,
)
from spreadfinder.reports import build_daily_report, build_weekly_report

START = datetime(2026, 8, 17, tzinfo=UTC)
END = START + timedelta(days=7)


@pytest.fixture
def sessions() -> sessionmaker[Session]:
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    yield factory
    engine.dispose()


def _seed_completed_position(session: Session) -> Position:
    logical_event_id = uuid.uuid4()
    event_revision_id = uuid.uuid4()
    strategy_id = uuid.uuid4()
    risk_id = uuid.uuid4()
    snapshot_id = uuid.uuid4()
    short_id = uuid.uuid4()
    long_id = uuid.uuid4()
    candidate_id = uuid.uuid4()
    signal_id = uuid.uuid4()
    intent_id = uuid.uuid4()
    position_id = uuid.uuid4()
    created = START + timedelta(hours=1)
    expiration = END + timedelta(days=1)
    session.add(
        EarningsEvent(
            id=logical_event_id,
            provider="fixture",
            provider_event_id="weekly-event",
            created_at=created,
        )
    )
    session.add(
        EarningsEventRevision(
            id=event_revision_id,
            logical_event_id=logical_event_id,
            revision_number=1,
            symbol="ACME",
            provider="fixture",
            provider_event_id="weekly-event",
            scheduled_date=date(2026, 8, 18),
            scheduled_release_at=START + timedelta(hours=3),
            session=EarningsSession.AMC,
            confirmation=ConfirmationClass.OFFICIAL,
            evidence_metadata={"reference": "fixture://weekly-event"},
            source_observed_at=created,
            first_seen_at=created,
            valid_from=created,
            raw_payload_hash="a" * 64,
            sanitized_payload={"fixture": True},
            eligibility_state=EligibilityState.ELIGIBLE,
            ineligibility_reasons=[],
            created_at=created,
        )
    )
    session.add(
        StrategyVersion(
            id=strategy_id,
            strategy_identifier="er_credit_hold_v1",
            human_name="UNVALIDATED PAPER-RESEARCH STRATEGY",
            semantic_version="1.0.0",
            canonical_configuration={"paper_only": True},
            configuration_hash="b" * 64,
            activation_state="active",
            paper_only=True,
            management_policy_identifier="hold_with_expiry_safety_v1",
            code_commit="test",
            data_contract_version="1",
            first_signal_at=created,
            created_at=created,
        )
    )
    session.add(
        RiskPolicyVersion(
            id=risk_id,
            policy_identifier="paper_risk_v1",
            semantic_version="1.0.0",
            canonical_configuration={"maximum_loss": "250"},
            configuration_hash="c" * 64,
            first_signal_at=created,
            created_at=created,
        )
    )
    session.add(
        MarketSnapshot(
            id=snapshot_id,
            symbol="ACME",
            snapshot_at=created,
            provider_response_at=created,
            source="fixture",
            feed_type=FeedType.FIXTURE,
            entitlement="fixture",
            known_delay_seconds=0,
            stock_bid=Decimal("99.99"),
            stock_ask=Decimal("100.01"),
            stock_last=Decimal("100"),
            stock_quote_at=created,
            option_expiration=expiration,
            raw_response_hash="d" * 64,
            staleness_seconds=0,
            market_status="open",
            data_quality_flags=[],
            created_at=created,
        )
    )
    session.add_all(
        [
            OptionLegSnapshot(
                id=short_id,
                snapshot_id=snapshot_id,
                occ_symbol="ACME260825P00090000",
                underlying="ACME",
                option_type=OptionType.PUT,
                strike=Decimal("90"),
                expiration=expiration,
                multiplier=100,
                bid=Decimal("0.30"),
                ask=Decimal("0.34"),
                open_interest=500,
                delta=Decimal("-0.05"),
                quote_at=created,
                greeks_at=created,
                source_feed="fixture",
                corporate_action_flags=[],
            ),
            OptionLegSnapshot(
                id=long_id,
                snapshot_id=snapshot_id,
                occ_symbol="ACME260825P00088000",
                underlying="ACME",
                option_type=OptionType.PUT,
                strike=Decimal("88"),
                expiration=expiration,
                multiplier=100,
                bid=Decimal("0.10"),
                ask=Decimal("0.12"),
                open_interest=400,
                delta=Decimal("-0.03"),
                quote_at=created,
                greeks_at=created,
                source_feed="fixture",
                corporate_action_flags=[],
            ),
        ]
    )
    session.add(
        Candidate(
            id=candidate_id,
            event_revision_id=event_revision_id,
            strategy_version_id=strategy_id,
            strategy_hash="b" * 64,
            snapshot_id=snapshot_id,
            side=SpreadSide.BULL_PUT,
            short_leg_id=short_id,
            long_leg_id=long_id,
            spread_width=Decimal("2"),
            conservative_displayed_credit=Decimal("0.18"),
            mid_credit=Decimal("0.21"),
            best_displayed_credit=Decimal("0.24"),
            maximum_profit=Decimal("20"),
            maximum_loss=Decimal("180"),
            return_on_risk=Decimal("0.11111111"),
            short_delta=Decimal("-0.05"),
            delta_provenance="fixture",
            expected_move=Decimal("5"),
            implied_move_metadata={"method": "atm_straddle"},
            distance_beyond_expected_move=Decimal("1.2"),
            liquidity_metrics={"short_open_interest": 500},
            quote_width_metrics={"combined": "0.06"},
            eligible=True,
            rejection_reasons=[],
            rank_components={"delta_distance": "0"},
            selection_context={"both_sides_qualified": True},
            selection_rank=1,
            created_at=created,
        )
    )
    session.add(
        Signal(
            id=signal_id,
            candidate_id=candidate_id,
            event_revision_id=event_revision_id,
            logical_event_id=logical_event_id,
            strategy_version_id=strategy_id,
            risk_policy_version_id=risk_id,
            signal_at=created,
            scheduled_entry_start=created,
            order_deadline=created + timedelta(minutes=15),
            strategy_hash="b" * 64,
            risk_policy_result={"accepted": True, "maximum_loss": "180"},
            decision_reasons=["deterministic_rank_winner"],
            idempotency_key=f"signal:{signal_id}",
            status=SignalState.ORDER_INTENT_CREATED,
            created_at=created,
        )
    )
    session.add(
        OrderIntent(
            id=intent_id,
            signal_id=signal_id,
            broker_adapter="synthetic",
            paper_account="SYNTHETIC-PAPER",
            action="open_credit",
            quantity=1,
            limit_price=Decimal("0.22"),
            legs=[{"occ_symbol": "ACME260825P00090000", "side": "sell"}],
            client_order_id=f"sf-{intent_id.hex[:16]}",
            idempotency_key=f"order:{intent_id}",
            allowed_submission_start=created,
            allowed_submission_end=created + timedelta(minutes=15),
            repricing_policy={"maximum_attempts": 3},
            desired_state=OrderDesiredState.TERMINAL,
            created_at=created,
        )
    )
    position = Position(
        id=position_id,
        event_revision_id=event_revision_id,
        logical_event_id=logical_event_id,
        strategy_version_id=strategy_id,
        signal_id=signal_id,
        broker_adapter="synthetic",
        paper_account="SYNTHETIC-PAPER",
        open_quantity=0,
        leg_quantities={"ACME260825P00090000": 0, "ACME260825P00088000": 0},
        entry_cash_flow=Decimal("20"),
        state=PositionState.EXPIRED,
        opened_at=created,
        closed_at=created + timedelta(days=2),
        exit_reason="natural_expiration_permitted",
        expiration_state="expired_worthless",
        realized_pnl=Decimal("18"),
        broker_reported_pnl=Decimal("18"),
        conservative_adjusted_pnl=Decimal("16"),
        reconciliation_state="reconciled",
        created_at=created,
    )
    session.add(position)
    session.add_all(
        [
            Fill(
                order_intent_id=intent_id,
                broker_adapter="synthetic",
                paper_account="SYNTHETIC-PAPER",
                broker_fill_id="fill-short",
                broker_order_id="order-1",
                contract_symbol="ACME260825P00090000",
                side="sell",
                quantity=1,
                price=Decimal("0.30"),
                filled_at=created,
                fee=Decimal("0.01"),
                reconciliation_state="reconciled",
                created_at=created,
            ),
            Fill(
                order_intent_id=intent_id,
                broker_adapter="synthetic",
                paper_account="SYNTHETIC-PAPER",
                broker_fill_id="fill-long",
                broker_order_id="order-1",
                contract_symbol="ACME260825P00088000",
                side="buy",
                quantity=1,
                price=Decimal("0.10"),
                filled_at=created,
                fee=Decimal("0.01"),
                reconciliation_state="reconciled",
                created_at=created,
            ),
        ]
    )
    session.add(
        ReportRun(
            report_type="counterfactual",
            period_start=created,
            period_end=created + timedelta(days=2),
            status="complete",
            result={
                "position_id": str(position_id),
                "outcomes": [
                    {
                        "policy": "hold_to_expiration",
                        "calculable": True,
                        "pnl": "17",
                        "actual_fill": False,
                    },
                    {
                        "policy": "exit_at_50_percent",
                        "calculable": False,
                        "pnl": None,
                        "actual_fill": False,
                    },
                ],
            },
            limitations=["modeled quotes are not fills"],
            created_at=created,
        )
    )
    session.flush()
    return position


def test_daily_report_counts_ledger_activity_without_writing(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        _seed_completed_position(session)
        reports_before = session.scalar(select(func.count()).select_from(ReportRun))
        report = build_daily_report(session, period_start=START, period_end=END)
        assert report["events"]["eligible_revisions"] == 1
        assert report["strategy"] == {
            "candidates_generated": 1,
            "eligible_candidates": 1,
            "rejected_candidates": 0,
            "signals_selected": 1,
        }
        assert report["orders"]["leg_fills"] == 2
        assert report["orders"]["spread_positions_opened"] == 1
        assert report["positions"]["closed_or_expired"] == 1
        assert session.scalar(select(func.count()).select_from(ReportRun)) == reports_before


def test_weekly_report_is_cost_aware_and_labels_counterfactuals(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        _seed_completed_position(session)
        report = build_weekly_report(session, period_start=START, period_end=END)
        assert report["sample"]["filled_spreads"] == 1
        assert report["sample"]["fill_rate"] == "1"
        assert report["sample"]["signal_to_fill_rate"] == "1"
        assert report["sample"]["opening_order_intents"] == 1
        assert report["execution"]["average_requested_credit"] == "0.220000"
        assert report["execution"]["average_recorded_entry_credit"] == "0.200000"
        assert report["execution"]["fees_recorded_on_leg_fills"] == "0.020000"
        assert report["execution"]["paired_entry_observations"] == 1
        assert report["performance"]["realized_pnl"] == "18.000000"
        assert report["performance"]["conservative_adjusted_pnl"] == "16.000000"
        assert report["performance"]["expectancy_per_spread"] == "18.000000"
        assert report["breakdowns"]["side"]["bull_put"]["count"] == 1
        modeled = report["counterfactual_exit_policies"]["hold_to_expiration"]
        assert modeled == {
            "calculable_positions": 1,
            "missing_positions": 0,
            "average_modeled_pnl": "17",
            "actual_fill": False,
        }
        assert (
            report["counterfactual_exit_policies"]["exit_at_50_percent"]["missing_positions"] == 1
        )
        assert any("actual fills" in item for item in report["limitations"])


def test_weekly_fill_rate_uses_one_signal_cohort(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as session:
        position = _seed_completed_position(session)
        signal = session.get(Signal, position.signal_id)
        assert signal is not None
        signal.signal_at = START - timedelta(seconds=1)

        report = build_weekly_report(session, period_start=START, period_end=END)

        assert report["sample"]["signals"] == 0
        assert report["sample"]["opening_order_intents"] == 0
        assert report["sample"]["filled_spreads"] == 0
        assert report["sample"]["fill_rate"] is None
        assert report["sample"]["signal_to_fill_rate"] is None


def test_weekly_entry_pairing_joins_by_signal_and_excludes_duplicates(
    sessions: sessionmaker[Session],
) -> None:
    with sessions.begin() as session:
        position = _seed_completed_position(session)
        original = session.scalar(
            select(OrderIntent).where(OrderIntent.signal_id == position.signal_id)
        )
        assert original is not None
        session.add(
            OrderIntent(
                signal_id=original.signal_id,
                broker_adapter="synthetic",
                paper_account="SYNTHETIC-PAPER",
                action="open_credit",
                quantity=1,
                limit_price=Decimal("0.99"),
                legs=original.legs,
                client_order_id=f"duplicate-{uuid.uuid4().hex[:16]}",
                idempotency_key=f"duplicate:{uuid.uuid4()}",
                allowed_submission_start=original.allowed_submission_start,
                allowed_submission_end=original.allowed_submission_end,
                repricing_policy=original.repricing_policy,
                desired_state=OrderDesiredState.TERMINAL,
                created_at=original.created_at + timedelta(seconds=1),
            )
        )
        session.flush()

        report = build_weekly_report(session, period_start=START, period_end=END)

        assert report["execution"]["paired_entry_observations"] == 1
        assert report["execution"]["duplicate_opening_intents_excluded_from_pairing"] == 1
        assert report["execution"]["average_requested_to_recorded_shortfall"] == "0.020000"
        assert report["execution"]["average_requested_credit"] == "0.220000"
        assert report["execution"]["average_requested_credit_all_opening_intents"] == "0.605000"
        assert report["execution"]["unpaired_opening_signals"] == 0


def test_reports_require_ordered_timezone_aware_period(sessions: sessionmaker[Session]) -> None:
    with sessions() as session:
        with pytest.raises(ValueError, match="timezone-aware"):
            build_daily_report(
                session,
                period_start=datetime(2026, 8, 1),
                period_end=datetime(2026, 8, 2),
            )
        with pytest.raises(ValueError, match="before"):
            build_weekly_report(session, period_start=END, period_end=START)
