from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from spreadfinder.domain.spreads import TransactionCosts
from spreadfinder.domain.strategy import StrategyConfig
from spreadfinder.replay import (
    ReplayFillObservation,
    ReplayInput,
    ReplayPriceModel,
    replay_spread,
)

from .integration.test_event_signal_postgres import EXPIRATION, NOW, event, market_data


def replay_input() -> ReplayInput:
    return ReplayInput(
        event=event("replay-fixture"),
        snapshot=market_data("REPLAY"),
        decision_at=NOW,
        listed_expirations=(EXPIRATION,),
        expiration_underlying_price=Decimal("100"),
        expiration_observed_at=datetime(2026, 8, 28, 21, 0, tzinfo=UTC),
        entry_quote_path=(
            ReplayFillObservation(
                quote_at=NOW + timedelta(seconds=1),
                available_at=NOW + timedelta(seconds=1),
                executable_credit=Decimal("5.00"),
                available_strategy_units=1,
            ),
        ),
        dataset_provider="fixture",
        dataset_version="fixture-v1",
        universe_description="single synthetic symbol",
        corporate_actions_resolved=True,
        adjusted_contracts_supported=True,
    )


def config() -> StrategyConfig:
    from pathlib import Path

    return StrategyConfig.load(Path(__file__).parents[1] / "strategies" / "er_credit_hold_v1.json")


def test_three_registered_price_models_use_actual_two_leg_expiration_pnl() -> None:
    result = replay_spread(
        replay_input(),
        config(),
        costs=TransactionCosts(commissions=Decimal("1.00")),
    )
    assert result.qualifies_as_spread_backtest
    assert {outcome.price_model for outcome in result.model_outcomes} == set(ReplayPriceModel)
    assert all(outcome.filled for outcome in result.model_outcomes)
    assert all(outcome.realized_pnl_after_costs is not None for outcome in result.model_outcomes)


def test_future_snapshot_is_rejected_without_generating_a_signal() -> None:
    value = replay_input()
    future = replace(
        value,
        snapshot=replace(
            value.snapshot,
            snapshot_at=NOW + timedelta(seconds=1),
            provider_response_at=NOW + timedelta(seconds=1),
        ),
    )
    result = replay_spread(future, config())
    assert not result.qualifies_as_spread_backtest
    assert "market_snapshot_observed_after_decision" in result.limitations
    assert result.model_outcomes == ()


def test_missing_expiration_or_adjustment_data_remains_a_replay_limitation() -> None:
    value = replace(
        replay_input(),
        expiration_underlying_price=None,
        adjusted_contracts_supported=False,
    )
    result = replay_spread(value, config())
    assert "expiration_underlying_price_missing" in result.limitations
    assert "adjusted_option_contracts_not_supported" in result.limitations
    assert not result.qualifies_as_spread_backtest
