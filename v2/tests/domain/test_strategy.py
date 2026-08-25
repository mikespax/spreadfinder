from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from spreadfinder.db.enums import FeedType, SpreadSide
from spreadfinder.domain.spreads import OptionRight
from spreadfinder.domain.strategy import (
    ChainOption,
    ChainSnapshot,
    StrategyConfig,
    calculate_implied_move,
    generate_and_select,
)
from spreadfinder.services.strategy import RiskPolicy, evaluate_risk_gate

NOW = datetime(2026, 8, 25, 19, 40, tzinfo=UTC)
EXPIRATION = date(2026, 8, 28)
STRATEGY_PATH = Path(__file__).parents[2] / "strategies" / "er_credit_hold_v1.json"
RISK_PATH = Path(__file__).parents[2] / "strategies" / "risk_policy_v1.json"


def option(
    symbol: str,
    right: OptionRight,
    strike: str,
    bid: str,
    ask: str,
    delta: str,
    *,
    oi: int = 500,
    age: int = 0,
) -> ChainOption:
    return ChainOption(
        occ_symbol=symbol,
        underlying="ACME",
        right=right,
        strike=Decimal(strike),
        expiration=EXPIRATION,
        multiplier=Decimal("100"),
        bid=Decimal(bid),
        ask=Decimal(ask),
        open_interest=oi,
        delta=Decimal(delta),
        quote_at=NOW - timedelta(seconds=age),
        greeks_at=NOW - timedelta(seconds=age),
        source_feed="fixture",
    )


def valid_options() -> tuple[ChainOption, ...]:
    return (
        option("ACME260828P00100000", OptionRight.PUT, "100", "2.40", "2.60", "-0.50"),
        option("ACME260828C00100000", OptionRight.CALL, "100", "2.40", "2.60", "0.50"),
        option("ACME260828P00090000", OptionRight.PUT, "90", "0.30", "0.34", "-0.05"),
        option("ACME260828P00088000", OptionRight.PUT, "88", "0.10", "0.12", "-0.03"),
        option("ACME260828C00110000", OptionRight.CALL, "110", "0.28", "0.32", "0.05"),
        option("ACME260828C00112000", OptionRight.CALL, "112", "0.08", "0.10", "0.03"),
    )


def snapshot(options: tuple[ChainOption, ...] | None = None) -> ChainSnapshot:
    return ChainSnapshot(
        symbol="ACME",
        observed_at=NOW,
        source="fixture",
        feed_type=FeedType.FIXTURE,
        entitlement="fixture",
        maximum_known_delay_seconds=0,
        underlying_bid=Decimal("99.98"),
        underlying_ask=Decimal("100.02"),
        underlying_quote_at=NOW,
        market_status="open",
        options=options or valid_options(),
    )


def test_strategy_version_is_explicit_unvalidated_paper_configuration() -> None:
    config = StrategyConfig.load(STRATEGY_PATH)
    assert config.strategy_identifier == "er_credit_hold_v1"
    assert config.label == "UNVALIDATED PAPER-RESEARCH STRATEGY"
    assert config.paper_only is True
    assert len(config.configuration_hash) == 64


def test_implied_move_is_nearest_atm_straddle_mid() -> None:
    move = calculate_implied_move(snapshot(), EXPIRATION)
    assert move is not None
    assert move.atm_strike == Decimal("100")
    assert move.call_mid == Decimal("2.50")
    assert move.put_mid == Decimal("2.50")
    assert move.straddle_cost == Decimal("5.00")
    assert move.percent_of_spot == Decimal("0.05")


def test_generates_both_sides_with_correct_strike_order_and_one_selection() -> None:
    result = generate_and_select(
        snapshot(), StrategyConfig.load(STRATEGY_PATH), expiration=EXPIRATION, now=NOW
    )
    assert result.best_put is not None
    assert result.best_call is not None
    assert result.selected is not None
    assert all(
        candidate.long.strike < candidate.short.strike
        for candidate in result.candidates
        if candidate.side is SpreadSide.BULL_PUT
    )
    assert all(
        candidate.long.strike > candidate.short.strike
        for candidate in result.candidates
        if candidate.side is SpreadSide.BEAR_CALL
    )
    assert "both_sides_qualified:true" in result.decision_reasons
    assert "score" not in result.selected.rank_components


def test_ranking_and_tie_break_are_stable_across_input_order() -> None:
    config = StrategyConfig.load(STRATEGY_PATH)
    forward = generate_and_select(snapshot(valid_options()), config, expiration=EXPIRATION, now=NOW)
    reverse = generate_and_select(
        snapshot(tuple(reversed(valid_options()))), config, expiration=EXPIRATION, now=NOW
    )
    assert forward.selected is not None and reverse.selected is not None
    assert forward.selected.stable_identity == reverse.selected.stable_identity
    assert [c.stable_identity for c in forward.candidates if c.eligible] == [
        c.stable_identity for c in reverse.candidates if c.eligible
    ]


def test_all_data_quality_rejections_are_retained_together() -> None:
    broken_short = ChainOption(
        occ_symbol="BROKEN-PUT",
        underlying="ACME",
        right=OptionRight.PUT,
        strike=Decimal("90"),
        expiration=EXPIRATION,
        multiplier=None,
        bid=Decimal("0"),
        ask=Decimal("0.50"),
        open_interest=None,
        delta=None,
        quote_at=NOW - timedelta(seconds=11),
        greeks_at=None,
        source_feed="fixture",
    )
    long = option("LONG-PUT", OptionRight.PUT, "88", "0.05", "0.10", "-0.03")
    atm = valid_options()[:2]
    result = generate_and_select(
        snapshot((*atm, broken_short, long)),
        StrategyConfig.load(STRATEGY_PATH),
        expiration=EXPIRATION,
        now=NOW,
    )
    broken = next(candidate for candidate in result.candidates if candidate.short is broken_short)
    assert {
        "missing_short_multiplier",
        "missing_short_open_interest",
        "missing_short_delta",
        "missing_short_greeks_timestamp",
        "stale_short_quote",
        "zero_short_bid",
        "short_bid_below_minimum",
        "excessive_short_quote_width",
    } <= set(broken.rejection_reasons)
    assert not broken.eligible


def test_delayed_feed_and_unresolved_corporate_action_reject_every_candidate() -> None:
    original = snapshot()
    unsafe = ChainSnapshot(
        symbol=original.symbol,
        observed_at=original.observed_at,
        source=original.source,
        feed_type=FeedType.DELAYED,
        entitlement="unverified",
        maximum_known_delay_seconds=900,
        underlying_bid=original.underlying_bid,
        underlying_ask=original.underlying_ask,
        underlying_quote_at=original.underlying_quote_at,
        market_status="open",
        options=original.options,
        corporate_action_unresolved=True,
    )
    result = generate_and_select(
        unsafe, StrategyConfig.load(STRATEGY_PATH), expiration=EXPIRATION, now=NOW
    )
    assert result.selected is None
    assert all("feed_type_not_allowed" in c.rejection_reasons for c in result.candidates)
    assert all("unresolved_corporate_action" in c.rejection_reasons for c in result.candidates)


def test_unverified_realtime_entitlement_and_mismatched_leg_feed_fail_closed() -> None:
    values = list(valid_options())
    values[2] = replace(values[2], source_feed="other-feed")
    unsafe = ChainSnapshot(
        symbol="ACME",
        observed_at=NOW,
        source="realtime-vendor",
        feed_type=FeedType.REALTIME,
        entitlement="unverified",
        maximum_known_delay_seconds=0,
        underlying_bid=Decimal("99.98"),
        underlying_ask=Decimal("100.02"),
        underlying_quote_at=NOW,
        market_status="open",
        options=tuple(values),
    )
    result = generate_and_select(
        unsafe, StrategyConfig.load(STRATEGY_PATH), expiration=EXPIRATION, now=NOW
    )
    assert result.selected is None
    assert all("feed_entitlement_not_acceptable" in c.rejection_reasons for c in result.candidates)
    affected = [c for c in result.candidates if c.short.occ_symbol == values[2].occ_symbol]
    assert affected
    assert all("short_source_feed_mismatch" in c.rejection_reasons for c in affected)


def test_stale_atm_straddle_cannot_supply_implied_move() -> None:
    values = tuple(
        replace(item, quote_at=NOW - timedelta(seconds=60)) if item.strike == 100 else item
        for item in valid_options()
    )
    result = generate_and_select(
        snapshot(values), StrategyConfig.load(STRATEGY_PATH), expiration=EXPIRATION, now=NOW
    )
    assert result.selected is None
    assert all("missing_implied_move" in c.rejection_reasons for c in result.candidates)


def test_risk_gate_fails_closed_then_accepts_when_all_independent_gates_pass() -> None:
    selection = generate_and_select(
        snapshot(), StrategyConfig.load(STRATEGY_PATH), expiration=EXPIRATION, now=NOW
    )
    assert selection.selected is not None
    policy = RiskPolicy.from_mapping(json.loads(RISK_PATH.read_text()))
    closed = evaluate_risk_gate(
        selection.selected,
        policy,
        open_risk=Decimal("0"),
        new_risk_today=Decimal("0"),
        open_position_count=0,
        positions_for_symbol=0,
        positions_for_event=0,
    )
    assert not closed.accepted
    assert "database_kill_switch_active" in closed.reasons
    accepted = evaluate_risk_gate(
        selection.selected,
        policy,
        open_risk=Decimal("0"),
        new_risk_today=Decimal("0"),
        open_position_count=0,
        positions_for_symbol=0,
        positions_for_event=0,
        database_kill_switch_active=False,
        deployment_kill_switch_active=False,
        reconciliation_fresh=True,
        provider_connected=True,
        broker_state_certain=True,
        buying_power_sufficient=True,
    )
    assert accepted.accepted
    assert accepted.reasons == ()
