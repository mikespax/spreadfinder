"""Point-in-time historical spread replay architecture.

Results are called replay outcomes, not backtests, unless the supplied dataset
contains contemporaneous bid/ask quotes for both option legs and an expiration
or exit observation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from spreadfinder.calendar import USMarketCalendar
from spreadfinder.domain.spreads import CreditSpread, TransactionCosts
from spreadfinder.domain.strategy import (
    StrategyConfig,
    candidate_as_spread,
    chain_snapshot_from_provider,
    generate_and_select,
)
from spreadfinder.providers.earnings import EarningsEventData
from spreadfinder.providers.market import MarketSnapshotData


class ReplayPriceModel(StrEnum):
    MIDPOINT_RESEARCH = "midpoint_research"
    CONSERVATIVE_EXECUTABLE = "conservative_executable"
    ADVERSE_SLIPPAGE = "adverse_slippage"


@dataclass(frozen=True, slots=True)
class ReplayInput:
    event: EarningsEventData
    snapshot: MarketSnapshotData
    decision_at: datetime
    listed_expirations: tuple[date, ...]
    expiration_underlying_price: Decimal | None
    expiration_observed_at: datetime | None
    entry_quote_path: tuple[ReplayFillObservation, ...]
    dataset_provider: str
    dataset_version: str
    universe_description: str
    corporate_actions_resolved: bool
    adjusted_contracts_supported: bool


@dataclass(frozen=True, slots=True)
class ReplayFillObservation:
    quote_at: datetime
    available_at: datetime
    executable_credit: Decimal
    available_strategy_units: int

    def __post_init__(self) -> None:
        if self.quote_at.tzinfo is None or self.available_at.tzinfo is None:
            raise ValueError("replay fill timestamps must be timezone-aware")
        if self.quote_at > self.available_at:
            raise ValueError("replay fill quote cannot be available before it existed")
        if self.executable_credit < 0 or self.available_strategy_units < 0:
            raise ValueError("replay fill price and size cannot be negative")


@dataclass(frozen=True, slots=True)
class ReplayModelOutcome:
    price_model: ReplayPriceModel
    filled: bool
    modeled_entry_credit: Decimal | None
    gross_entry_cash_flow: Decimal | None
    realized_pnl_after_costs: Decimal | None
    rejection_reasons: tuple[str, ...]
    fill_observed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ReplayOutcome:
    strategy_hash: str
    logical_event_id: str
    expiration: date | None
    selected_side: str | None
    selected_short_occ: str | None
    selected_long_occ: str | None
    model_outcomes: tuple[ReplayModelOutcome, ...]
    limitations: tuple[str, ...]
    dataset_provider: str
    dataset_version: str

    @property
    def qualifies_as_spread_backtest(self) -> bool:
        return not self.limitations and any(outcome.filled for outcome in self.model_outcomes)


def _model_credit(
    model: ReplayPriceModel,
    *,
    midpoint: Decimal,
    conservative: Decimal,
    adverse_slippage_per_share: Decimal,
) -> Decimal:
    if model is ReplayPriceModel.MIDPOINT_RESEARCH:
        return midpoint
    if model is ReplayPriceModel.CONSERVATIVE_EXECUTABLE:
        return conservative
    return conservative - adverse_slippage_per_share


def replay_spread(
    replay: ReplayInput,
    config: StrategyConfig,
    *,
    costs: TransactionCosts | None = None,
    adverse_slippage_per_share: Decimal = Decimal("0.02"),
    simulated_latency: timedelta = timedelta(seconds=1),
) -> ReplayOutcome:
    """Replay one frozen event/snapshot without permitting future observations."""

    transaction_costs = costs or TransactionCosts()
    if isinstance(adverse_slippage_per_share, (float, bool)):
        raise ValueError("adverse slippage must use an exact decimal representation")
    if adverse_slippage_per_share < 0:
        raise ValueError("adverse slippage cannot be negative")
    if simulated_latency < timedelta(0):
        raise ValueError("simulated latency cannot be negative")
    limitations: list[str] = []
    if replay.event.source_observed_at > replay.decision_at:
        limitations.append("event_revision_observed_after_decision")
    if replay.snapshot.snapshot_at > replay.decision_at:
        limitations.append("market_snapshot_observed_after_decision")
    if replay.snapshot.provider_response_at > replay.decision_at:
        limitations.append("provider_response_after_decision")
    if replay.snapshot.symbol != replay.event.symbol:
        limitations.append("event_snapshot_symbol_mismatch")
    if not replay.corporate_actions_resolved:
        limitations.append("corporate_actions_unresolved")
    if not replay.adjusted_contracts_supported:
        limitations.append("adjusted_option_contracts_not_supported")
    if replay.expiration_underlying_price is None:
        limitations.append("expiration_underlying_price_missing")
    if replay.expiration_observed_at is None:
        limitations.append("expiration_observation_time_missing")
    if not replay.entry_quote_path:
        limitations.append("entry_quote_path_missing")
    if not replay.listed_expirations:
        limitations.append("listed_expirations_missing")
    if limitations:
        return ReplayOutcome(
            config.configuration_hash,
            str(replay.event.logical_event_id),
            None,
            None,
            None,
            None,
            (),
            tuple(limitations),
            replay.dataset_provider,
            replay.dataset_version,
        )

    calendar = USMarketCalendar()
    schedule = calendar.entry_schedule(replay.event)
    if not schedule.scan_start_at <= replay.decision_at < schedule.order_deadline_at:
        limitations.append("decision_outside_registered_entry_window")
    if limitations:
        return ReplayOutcome(
            config.configuration_hash,
            str(replay.event.logical_event_id),
            None,
            None,
            None,
            None,
            (),
            tuple(dict.fromkeys(limitations)),
            replay.dataset_provider,
            replay.dataset_version,
        )
    expiration = calendar.select_earliest_expiration(
        replay.event,
        replay.listed_expirations,
        minimum_post_event_regular_minutes=config.minimum_post_event_regular_minutes_before_expiry,
        maximum_entry_calendar_dte=config.maximum_entry_calendar_dte,
    )
    if replay.expiration_observed_at is not None and replay.expiration_observed_at.astimezone(
        UTC
    ) < calendar.session_close(expiration):
        return ReplayOutcome(
            config.configuration_hash,
            str(replay.event.logical_event_id),
            expiration,
            None,
            None,
            None,
            (),
            ("expiration_observed_before_market_close",),
            replay.dataset_provider,
            replay.dataset_version,
        )
    selection = generate_and_select(
        chain_snapshot_from_provider(replay.snapshot),
        config,
        expiration=expiration,
        now=replay.decision_at,
    )
    if selection.selected is None:
        rejected = ReplayModelOutcome(
            ReplayPriceModel.CONSERVATIVE_EXECUTABLE,
            False,
            None,
            None,
            None,
            ("no_eligible_candidate",),
        )
        return ReplayOutcome(
            config.configuration_hash,
            str(replay.event.logical_event_id),
            expiration,
            None,
            None,
            None,
            (rejected,),
            (),
            replay.dataset_provider,
            replay.dataset_version,
        )

    candidate = selection.selected
    base_spread = candidate_as_spread(candidate)
    outcomes: list[ReplayModelOutcome] = []
    for model in ReplayPriceModel:
        credit = _model_credit(
            model,
            midpoint=candidate.mid_credit,
            conservative=candidate.conservative_displayed_credit,
            adverse_slippage_per_share=adverse_slippage_per_share,
        )
        if credit < config.minimum_credit_dollars or credit <= 0 or credit >= base_spread.width:
            outcomes.append(
                ReplayModelOutcome(
                    model,
                    False,
                    None,
                    None,
                    None,
                    ("modeled_order_not_filled_at_valid_credit",),
                )
            )
            continue
        spread = CreditSpread(
            base_spread.short_contract,
            base_spread.long_contract,
            credit,
            base_spread.quantity,
        )
        if (
            spread.return_on_risk < config.minimum_return_on_risk
            or spread.maximum_loss > config.maximum_loss_per_spread_dollars
        ):
            outcomes.append(
                ReplayModelOutcome(
                    model,
                    False,
                    None,
                    None,
                    None,
                    ("modeled_price_failed_risk_filters",),
                )
            )
            continue
        earliest_fill = replay.decision_at + simulated_latency
        fill_observation = next(
            (
                observation
                for observation in sorted(
                    replay.entry_quote_path, key=lambda item: item.available_at
                )
                if earliest_fill <= observation.available_at < schedule.order_deadline_at
                and observation.quote_at <= observation.available_at
                and observation.executable_credit >= credit
                and observation.available_strategy_units >= spread.quantity
            ),
            None,
        )
        if fill_observation is None:
            outcomes.append(
                ReplayModelOutcome(
                    model,
                    False,
                    credit,
                    None,
                    None,
                    ("modeled_limit_not_observed_fillable",),
                )
            )
            continue
        assert replay.expiration_underlying_price is not None
        outcomes.append(
            ReplayModelOutcome(
                model,
                True,
                credit,
                spread.entry_cash_flow,
                spread.pnl_at_expiration(
                    replay.expiration_underlying_price, costs=transaction_costs
                ),
                (),
                fill_observation.available_at,
            )
        )
    return ReplayOutcome(
        config.configuration_hash,
        str(replay.event.logical_event_id),
        expiration,
        candidate.side.value,
        candidate.short.occ_symbol,
        candidate.long.occ_symbol,
        tuple(outcomes),
        (),
        replay.dataset_provider,
        replay.dataset_version,
    )
