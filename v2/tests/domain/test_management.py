from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from spreadfinder.domain.management import (
    CounterfactualPolicy,
    ExpirySafetyDecision,
    ExpirySafetyObservation,
    ExpirySafetyReason,
    HoldWithExpirySafetyPolicy,
    PointInTimeMark,
    evaluate_counterfactual_policies,
    evaluate_expiry_safety,
    load_hold_with_expiry_safety_policy,
    settle_spread_at_expiration,
)
from spreadfinder.domain.spreads import (
    CreditSpread,
    DomainValidationError,
    OptionContract,
    OptionRight,
    TransactionCosts,
)

EXPIRATION = date(2026, 9, 18)
OPENED_AT = datetime(2026, 9, 16, 19, 40, tzinfo=UTC)
EARNINGS_AT = datetime(2026, 9, 16, 20, 5, tzinfo=UTC)
SAFETY_AT = datetime(2026, 9, 18, 19, 30, tzinfo=UTC)


def contract(
    right: OptionRight, strike: str, suffix: str, *, multiplier: str = "100"
) -> OptionContract:
    return OptionContract(
        occ_symbol=f"XYZ260918{suffix}",
        underlying="XYZ",
        right=right,
        strike=Decimal(strike),
        expiration=EXPIRATION,
        multiplier=Decimal(multiplier),
    )


def bull_put(*, multiplier: str = "100") -> CreditSpread:
    return CreditSpread(
        short_contract=contract(OptionRight.PUT, "100", "P00100000", multiplier=multiplier),
        long_contract=contract(OptionRight.PUT, "95", "P00095000", multiplier=multiplier),
        entry_credit=Decimal("1.00"),
    )


def bear_call() -> CreditSpread:
    return CreditSpread(
        short_contract=contract(OptionRight.CALL, "100", "C00100000"),
        long_contract=contract(OptionRight.CALL, "105", "C00105000"),
        entry_credit=Decimal("1.00"),
    )


def safe_observation(
    *,
    spread: CreditSpread | None = None,
    evaluated_at: datetime = SAFETY_AT,
    underlying_price: str = "105",
    short_delta: str | None = "-0.01",
    short_ask: str | None = "0.03",
    quote_age_seconds: int = 5,
    **changes: bool,
) -> ExpirySafetyObservation:
    target = spread or bull_put()
    quote_at = evaluated_at - timedelta(seconds=quote_age_seconds)
    values = {
        "position_reconciled": True,
        "kill_switch_active": False,
        "corporate_action_unresolved": False,
        "ex_dividend_risk_unresolved": False,
        "market_normal": True,
        "data_quality_ok": True,
    }
    values.update(changes)
    return ExpirySafetyObservation(
        evaluated_at=evaluated_at,
        short_occ_symbol=target.short_contract.occ_symbol,
        long_occ_symbol=target.long_contract.occ_symbol,
        quote_source="fixture",
        underlying_price=Decimal(underlying_price),
        underlying_quote_at=quote_at,
        short_delta=None if short_delta is None else Decimal(short_delta),
        short_ask=None if short_ask is None else Decimal(short_ask),
        short_quote_at=quote_at,
        long_quote_at=quote_at,
        maximum_quote_age_seconds=10,
        **values,
    )


def point_mark(
    when: datetime,
    debit: str | None,
    *,
    session: date | None = date(2026, 9, 17),
    available_at: datetime | None = None,
    liquid: bool = True,
    market_normal: bool = True,
    data_quality_ok: bool = True,
) -> PointInTimeMark:
    return PointInTimeMark(
        quote_at=when,
        available_at=available_at or when,
        conservative_close_debit=None if debit is None else Decimal(debit),
        regular_session_date=session,
        liquid=liquid,
        market_normal=market_normal,
        data_quality_ok=data_quality_ok,
    )


def expiration_mark(price: str = "103") -> PointInTimeMark:
    when = datetime(2026, 9, 18, 20, 1, tzinfo=UTC)
    return PointInTimeMark(
        quote_at=when,
        available_at=when,
        conservative_close_debit=None,
        regular_session_date=date(2026, 9, 18),
        liquid=False,
        market_normal=True,
        data_quality_ok=True,
        is_expiration_settlement=True,
        expiration_underlying_price=Decimal(price),
    )


def test_repository_policy_loads_as_frozen_pre_registered_configuration() -> None:
    policy = load_hold_with_expiry_safety_policy()
    assert policy.management_policy_identifier == "hold_with_expiry_safety_v1"
    assert policy.semantic_version == "1.0.0"
    assert policy.expiry_safety_evaluation_minutes_before_close == 30
    assert policy.maximum_short_delta_for_natural_expiry == Decimal("0.02")
    assert policy.maximum_short_ask_for_natural_expiry_dollars == Decimal("0.05")
    assert policy.minimum_underlying_distance_percent_for_natural_expiry == Decimal("1.0")
    assert policy.counterfactual_policies == tuple(CounterfactualPolicy)
    assert len(policy.configuration_hash) == 64
    with pytest.raises(FrozenInstanceError):
        policy.semantic_version = "changed"  # type: ignore[misc]


def test_policy_rejects_changed_identity_or_counterfactual_set() -> None:
    raw = {
        "management_policy_identifier": "wrong",
        "semantic_version": "1.0.0",
        "expiry_safety_evaluation_minutes_before_close": 30,
        "maximum_short_delta_for_natural_expiry": "0.02",
        "maximum_short_ask_for_natural_expiry_dollars": "0.05",
        "minimum_underlying_distance_percent_for_natural_expiry": "1.0",
        "counterfactual_policies": [item.value for item in CounterfactualPolicy],
    }
    with pytest.raises(ValueError, match="management_policy_identifier"):
        HoldWithExpirySafetyPolicy.from_mapping(raw)
    raw["management_policy_identifier"] = "hold_with_expiry_safety_v1"
    raw["counterfactual_policies"] = raw["counterfactual_policies"][:-1]
    with pytest.raises(ValueError, match="pre-registered"):
        HoldWithExpirySafetyPolicy.from_mapping(raw)


@pytest.mark.parametrize(
    ("spread", "spot", "expected_distance"),
    [
        (bull_put(), "105", Decimal("5") / Decimal("105") * Decimal("100")),
        (bear_call(), "95", Decimal("5") / Decimal("95") * Decimal("100")),
    ],
)
def test_safe_put_and_call_spreads_receive_explicit_natural_expiration_permission(
    spread: CreditSpread,
    spot: str,
    expected_distance: Decimal,
) -> None:
    decision = evaluate_expiry_safety(
        spread=spread,
        observation=safe_observation(spread=spread, underlying_price=spot),
        policy=load_hold_with_expiry_safety_policy(),
    )
    assert decision.permit_natural_expiration is True
    assert decision.close_required_reasons == ()
    assert decision.underlying_distance_percent == expected_distance


def test_expiry_safety_collects_every_close_required_reason_without_short_circuiting() -> None:
    evaluated = SAFETY_AT
    observation = ExpirySafetyObservation(
        evaluated_at=evaluated,
        short_occ_symbol=bull_put().short_contract.occ_symbol,
        long_occ_symbol=bull_put().long_contract.occ_symbol,
        quote_source="fixture",
        underlying_price=Decimal("100"),
        underlying_quote_at=evaluated - timedelta(seconds=11),
        short_delta=Decimal("-0.03"),
        short_ask=Decimal("0.06"),
        short_quote_at=None,
        long_quote_at=evaluated + timedelta(seconds=1),
        maximum_quote_age_seconds=10,
        position_reconciled=False,
        kill_switch_active=True,
        corporate_action_unresolved=True,
        ex_dividend_risk_unresolved=True,
        market_normal=False,
        data_quality_ok=False,
    )
    decision = evaluate_expiry_safety(
        spread=bull_put(),
        observation=observation,
        policy=load_hold_with_expiry_safety_policy(),
    )
    assert decision.permit_natural_expiration is False
    assert decision.close_required_reasons == (
        ExpirySafetyReason.SHORT_LEG_NOT_OUT_OF_THE_MONEY,
        ExpirySafetyReason.UNDERLYING_DISTANCE_BELOW_MINIMUM,
        ExpirySafetyReason.SHORT_DELTA_ABOVE_MAXIMUM,
        ExpirySafetyReason.SHORT_ASK_ABOVE_MAXIMUM,
        ExpirySafetyReason.UNDERLYING_QUOTE_STALE,
        ExpirySafetyReason.SHORT_QUOTE_MISSING,
        ExpirySafetyReason.LONG_QUOTE_FROM_FUTURE,
        ExpirySafetyReason.DATA_QUALITY_FAILURE,
        ExpirySafetyReason.POSITION_UNRECONCILED,
        ExpirySafetyReason.KILL_SWITCH_ACTIVE,
        ExpirySafetyReason.CORPORATE_ACTION_UNRESOLVED,
        ExpirySafetyReason.EX_DIVIDEND_RISK_UNRESOLVED,
        ExpirySafetyReason.MARKET_NOT_NORMAL,
    )


def test_expiry_safety_rejects_both_in_the_money_legs_and_missing_risk_fields() -> None:
    observation = safe_observation(
        underlying_price="94",
        short_delta=None,
        short_ask=None,
    )
    decision = evaluate_expiry_safety(
        spread=bull_put(),
        observation=observation,
        policy=load_hold_with_expiry_safety_policy(),
    )
    assert ExpirySafetyReason.SHORT_LEG_NOT_OUT_OF_THE_MONEY in decision.close_required_reasons
    assert ExpirySafetyReason.LONG_LEG_NOT_OUT_OF_THE_MONEY in decision.close_required_reasons
    assert ExpirySafetyReason.SHORT_DELTA_MISSING in decision.close_required_reasons
    assert ExpirySafetyReason.SHORT_ASK_MISSING in decision.close_required_reasons


def test_expiry_safety_thresholds_and_quote_age_are_inclusive() -> None:
    spread = CreditSpread(
        short_contract=contract(OptionRight.PUT, "99", "P00099000"),
        long_contract=contract(OptionRight.PUT, "94", "P00094000"),
        entry_credit=Decimal("1"),
    )
    decision = evaluate_expiry_safety(
        spread=spread,
        observation=safe_observation(
            underlying_price="100",
            spread=spread,
            short_delta="-0.02",
            short_ask="0.05",
            quote_age_seconds=10,
        ),
        policy=load_hold_with_expiry_safety_policy(),
    )
    assert decision.permit_natural_expiration
    assert decision.underlying_distance_percent == Decimal("1")


def test_expiration_settlement_reconciles_cash_flow_costs_and_multiplier() -> None:
    costs = TransactionCosts(
        commissions=Decimal("1.30"),
        regulatory_fees=Decimal("0.20"),
    )
    settlement = settle_spread_at_expiration(
        bull_put(),
        underlying_settlement_price=Decimal("97"),
        costs=costs,
    )
    assert settlement.closing_debit == Decimal("3")
    assert settlement.exit_cash_flow == Decimal("-300")
    assert settlement.transaction_costs == Decimal("1.50")
    assert settlement.internally_reconstructed_pnl == Decimal("-201.50")
    assert settlement.expired_worthless is False

    nonstandard = settle_spread_at_expiration(
        bull_put(multiplier="150"),
        underlying_settlement_price=Decimal("105"),
        costs=costs,
    )
    assert nonstandard.exit_cash_flow == Decimal("0")
    assert nonstandard.internally_reconstructed_pnl == Decimal("148.50")
    assert nonstandard.expired_worthless is True


def test_counterfactuals_use_first_trigger_with_costs_slippage_and_expiration_fallback() -> None:
    costs = TransactionCosts(
        commissions=Decimal("1.30"),
        regulatory_fees=Decimal("0.10"),
    )
    marks = (
        point_mark(datetime(2026, 9, 17, 14, 31, tzinfo=UTC), "0.80"),
        point_mark(datetime(2026, 9, 17, 15, 0, tzinfo=UTC), "0.70"),
        point_mark(datetime(2026, 9, 17, 16, 0, tzinfo=UTC), "0.45"),
        point_mark(datetime(2026, 9, 17, 17, 0, tzinfo=UTC), "0.20"),
        point_mark(datetime(2026, 9, 17, 19, 0, tzinfo=UTC), "2.00"),
        expiration_mark("103"),
    )
    safety = evaluate_expiry_safety(
        spread=bull_put(),
        observation=safe_observation(),
        policy=load_hold_with_expiry_safety_policy(),
    )
    analysis = evaluate_counterfactual_policies(
        spread=bull_put(),
        marks=marks,
        position_opened_at=OPENED_AT,
        earnings_at=EARNINGS_AT,
        as_of=datetime(2026, 9, 18, 21, 0, tzinfo=UTC),
        expiry_safety_decision=safety,
        costs=costs,
        close_slippage_per_share=Decimal("0.02"),
    )

    first = analysis.outcome(CounterfactualPolicy.FIRST_LIQUID_SESSION_AFTER_EARNINGS)
    assert first.quoted_close_debit == Decimal("0.80")
    assert first.modeled_close_debit == Decimal("0.82")
    assert first.slippage_applied == Decimal("2.00")
    assert first.pnl == Decimal("16.60")
    assert first.actual_fill is False

    profit_25 = analysis.outcome(CounterfactualPolicy.PROFIT_25_PERCENT)
    assert profit_25.quoted_close_debit == Decimal("0.70")
    assert profit_25.pnl == Decimal("26.60")
    assert profit_25.resolution == "net_profit_reached_25_percent_maximum_profit"
    assert analysis.outcome(CounterfactualPolicy.PROFIT_50_PERCENT).pnl == Decimal("51.60")
    assert analysis.outcome(CounterfactualPolicy.PROFIT_75_PERCENT).pnl == Decimal("76.60")

    stop = analysis.outcome(CounterfactualPolicy.CLOSE_DEBIT_2X_ENTRY_CREDIT)
    assert stop.quoted_close_debit == Decimal("2.00")
    assert stop.modeled_close_debit == Decimal("2.02")
    assert stop.pnl == Decimal("-103.40")

    hold = analysis.outcome(CounterfactualPolicy.HOLD_TO_EXPIRATION)
    assert hold.pnl == Decimal("98.60")
    assert hold.slippage_applied == Decimal("0")
    assert hold.resolution == "expiration_settlement"
    safety_result = analysis.outcome(CounterfactualPolicy.HOLD_WITH_EXPIRY_SAFETY)
    assert safety_result.pnl == Decimal("98.60")
    assert safety_result.resolution == "natural_expiration_permitted"
    assert analysis.missing_data_counts == {item.value: 0 for item in CounterfactualPolicy}


def test_unreached_target_and_stop_fall_back_to_expiration() -> None:
    marks = (
        point_mark(datetime(2026, 9, 17, 14, 31, tzinfo=UTC), "0.90"),
        expiration_mark("97"),
    )
    analysis = evaluate_counterfactual_policies(
        spread=bull_put(),
        marks=marks,
        position_opened_at=OPENED_AT,
        earnings_at=EARNINGS_AT,
        as_of=datetime(2026, 9, 18, 21, 0, tzinfo=UTC),
        expiry_safety_decision=None,
        mark_history_complete=True,
    )
    for policy in (
        CounterfactualPolicy.PROFIT_25_PERCENT,
        CounterfactualPolicy.PROFIT_50_PERCENT,
        CounterfactualPolicy.PROFIT_75_PERCENT,
        CounterfactualPolicy.CLOSE_DEBIT_2X_ENTRY_CREDIT,
    ):
        outcome = analysis.outcome(policy)
        assert outcome.pnl == Decimal("-200.00")
        assert outcome.resolution.endswith("then_expiration")


def test_expiry_safety_close_uses_first_usable_point_in_time_quote_after_decision() -> None:
    unsafe = evaluate_expiry_safety(
        spread=bull_put(),
        observation=safe_observation(kill_switch_active=True),
        policy=load_hold_with_expiry_safety_policy(),
    )
    before = point_mark(SAFETY_AT - timedelta(minutes=1), "0.40", session=EXPIRATION)
    unusable = point_mark(
        SAFETY_AT,
        "0.45",
        session=EXPIRATION,
        data_quality_ok=False,
    )
    usable = point_mark(
        SAFETY_AT + timedelta(minutes=1),
        "0.50",
        session=EXPIRATION,
    )
    analysis = evaluate_counterfactual_policies(
        spread=bull_put(),
        marks=(before, unusable, usable),
        position_opened_at=OPENED_AT,
        earnings_at=EARNINGS_AT,
        as_of=SAFETY_AT + timedelta(minutes=2),
        expiry_safety_decision=unsafe,
        close_slippage_per_share=Decimal("0.01"),
    )
    result = analysis.outcome(CounterfactualPolicy.HOLD_WITH_EXPIRY_SAFETY)
    assert result.triggered_at == usable.available_at
    assert result.quoted_close_debit == Decimal("0.50")
    assert result.modeled_close_debit == Decimal("0.51")
    assert result.pnl == Decimal("49.00")
    assert result.resolution == "expiry_safety_required_close"


def test_future_or_late_available_marks_are_not_used_and_missing_counts_are_explicit() -> None:
    cutoff = datetime(2026, 9, 17, 14, 45, tzinfo=UTC)
    current = point_mark(datetime(2026, 9, 17, 14, 31, tzinfo=UTC), "0.90")
    late_available = point_mark(
        datetime(2026, 9, 17, 14, 32, tzinfo=UTC),
        "0.10",
        available_at=cutoff + timedelta(minutes=1),
    )
    future_expiration = expiration_mark("103")
    future_decision = ExpirySafetyDecision(
        evaluated_at=SAFETY_AT,
        permit_natural_expiration=True,
        close_required_reasons=(),
        underlying_distance_percent=Decimal("5"),
    )
    analysis = evaluate_counterfactual_policies(
        spread=bull_put(),
        marks=(future_expiration, late_available, current),
        position_opened_at=OPENED_AT,
        earnings_at=EARNINGS_AT,
        as_of=cutoff,
        expiry_safety_decision=future_decision,
    )
    first = analysis.outcome(CounterfactualPolicy.FIRST_LIQUID_SESSION_AFTER_EARNINGS)
    assert first.quoted_close_debit == Decimal("0.90")
    for policy in (
        CounterfactualPolicy.PROFIT_25_PERCENT,
        CounterfactualPolicy.PROFIT_50_PERCENT,
        CounterfactualPolicy.PROFIT_75_PERCENT,
        CounterfactualPolicy.CLOSE_DEBIT_2X_ENTRY_CREDIT,
        CounterfactualPolicy.HOLD_TO_EXPIRATION,
        CounterfactualPolicy.HOLD_WITH_EXPIRY_SAFETY,
    ):
        assert analysis.outcome(policy).calculable is False
        assert analysis.missing_data_counts[policy.value] == 1
    assert analysis.missing_data_counts[first.policy.value] == 0


def test_first_post_earnings_session_does_not_silently_use_a_later_session() -> None:
    first_bad = point_mark(
        datetime(2026, 9, 17, 14, 31, tzinfo=UTC),
        "0.50",
        data_quality_ok=False,
    )
    second_good = point_mark(
        datetime(2026, 9, 18, 14, 31, tzinfo=UTC),
        "0.40",
        session=date(2026, 9, 18),
    )
    analysis = evaluate_counterfactual_policies(
        spread=bull_put(),
        marks=(first_bad, second_good),
        position_opened_at=OPENED_AT,
        earnings_at=EARNINGS_AT,
        as_of=datetime(2026, 9, 18, 15, 0, tzinfo=UTC),
        expiry_safety_decision=None,
    )
    first = analysis.outcome(CounterfactualPolicy.FIRST_LIQUID_SESSION_AFTER_EARNINGS)
    assert first.calculable is False
    assert first.missing_data_reason == "first_post_earnings_session_has_no_usable_quote"


def test_point_in_time_and_decision_invariants_fail_closed() -> None:
    now = datetime(2026, 9, 17, 15, 0, tzinfo=UTC)
    with pytest.raises(DomainValidationError, match="later than available"):
        point_mark(now + timedelta(seconds=1), "0.50", available_at=now)
    with pytest.raises(DomainValidationError, match="requires expiration_underlying_price"):
        PointInTimeMark(
            quote_at=now,
            available_at=now,
            conservative_close_debit=None,
            regular_session_date=now.date(),
            liquid=False,
            market_normal=True,
            data_quality_ok=True,
            is_expiration_settlement=True,
        )
    with pytest.raises(DomainValidationError, match="exactly when no close reasons"):
        ExpirySafetyDecision(
            evaluated_at=now,
            permit_natural_expiration=False,
            close_required_reasons=(),
            underlying_distance_percent=Decimal("2"),
        )


def test_counterfactual_rejects_float_slippage_and_impossible_timeline() -> None:
    with pytest.raises(DomainValidationError, match="cannot precede"):
        evaluate_counterfactual_policies(
            spread=bull_put(),
            marks=(),
            position_opened_at=OPENED_AT,
            earnings_at=OPENED_AT - timedelta(minutes=1),
            as_of=OPENED_AT,
            expiry_safety_decision=None,
        )
    with pytest.raises(DomainValidationError, match="exact decimal"):
        evaluate_counterfactual_policies(
            spread=bull_put(),
            marks=(),
            position_opened_at=OPENED_AT,
            earnings_at=EARNINGS_AT,
            as_of=EARNINGS_AT,
            expiry_safety_decision=None,
            close_slippage_per_share=0.01,  # type: ignore[arg-type]
        )
