"""Deterministic candidate generation for the unvalidated v1 paper strategy."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from spreadfinder.db.enums import FeedType, SpreadSide
from spreadfinder.providers.market import MarketSnapshotData

from .spreads import CreditSpread, DomainValidationError, OptionContract, OptionRight


def _decimal(value: object, name: str) -> Decimal:
    if isinstance(value, (bool, float)):
        raise ValueError(f"{name} must use an exact decimal representation")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"{name} is not a decimal") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


def canonical_json_hash(value: dict[str, Any]) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class StrategyConfig:
    strategy_identifier: str
    semantic_version: str
    label: str
    paper_only: bool
    management_policy_identifier: str
    target_short_absolute_delta: Decimal
    minimum_short_absolute_delta: Decimal
    maximum_short_absolute_delta: Decimal
    minimum_credit_dollars: Decimal
    minimum_return_on_risk: Decimal
    maximum_loss_per_spread_dollars: Decimal
    quantity: int
    minimum_short_open_interest: int
    minimum_long_open_interest: int
    minimum_short_bid_dollars: Decimal
    maximum_leg_bid_ask_width_ratio: Decimal
    maximum_quote_age_seconds: int
    scan_start_minutes_before_close: int
    order_start_minutes_before_close: int
    order_deadline_minutes_before_close: int
    cancel_confirmation_deadline_minutes_before_close: int
    minimum_post_event_regular_minutes_before_expiry: int
    maximum_entry_calendar_dte: int
    maximum_repricing_attempts: int
    seconds_between_repricing_attempts: int
    poll_more_than_seven_days_seconds: int
    poll_two_to_seven_days_seconds: int
    poll_entry_day_seconds: int
    poll_final_entry_window_seconds: int
    allowed_feed_types: tuple[FeedType, ...]
    canonical_configuration: dict[str, Any] = field(repr=False)
    configuration_hash: str

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> StrategyConfig:
        required_identity = {
            "strategy_identifier": "er_credit_hold_v1",
            "label": "UNVALIDATED PAPER-RESEARCH STRATEGY",
            "paper_only": True,
        }
        for key, expected in required_identity.items():
            if raw.get(key) != expected:
                raise ValueError(f"{key} must be {expected!r}")
        decimal_names = (
            "target_short_absolute_delta",
            "minimum_short_absolute_delta",
            "maximum_short_absolute_delta",
            "minimum_credit_dollars",
            "minimum_return_on_risk",
            "maximum_loss_per_spread_dollars",
            "minimum_short_bid_dollars",
            "maximum_leg_bid_ask_width_ratio",
        )
        decimals = {name: _decimal(raw[name], name) for name in decimal_names}
        if not (
            Decimal("0")
            <= decimals["minimum_short_absolute_delta"]
            <= decimals["target_short_absolute_delta"]
            <= decimals["maximum_short_absolute_delta"]
            <= Decimal("1")
        ):
            raise ValueError("short delta range is invalid")
        if int(raw["quantity"]) != 1:
            raise ValueError("version 1 requires exactly one strategy unit")
        allowed = tuple(FeedType(value) for value in raw["allowed_feed_types"])
        canonical = json.loads(json.dumps(raw, sort_keys=True))
        return cls(
            strategy_identifier=str(raw["strategy_identifier"]),
            semantic_version=str(raw["semantic_version"]),
            label=str(raw["label"]),
            paper_only=bool(raw["paper_only"]),
            management_policy_identifier=str(raw["management_policy_identifier"]),
            quantity=int(raw["quantity"]),
            minimum_short_open_interest=int(raw["minimum_short_open_interest"]),
            minimum_long_open_interest=int(raw["minimum_long_open_interest"]),
            maximum_quote_age_seconds=int(raw["maximum_quote_age_seconds"]),
            scan_start_minutes_before_close=int(raw["scan_start_minutes_before_close"]),
            order_start_minutes_before_close=int(raw["order_start_minutes_before_close"]),
            order_deadline_minutes_before_close=int(raw["order_deadline_minutes_before_close"]),
            cancel_confirmation_deadline_minutes_before_close=int(
                raw["cancel_confirmation_deadline_minutes_before_close"]
            ),
            minimum_post_event_regular_minutes_before_expiry=int(
                raw["minimum_post_event_regular_minutes_before_expiry"]
            ),
            maximum_entry_calendar_dte=int(raw["maximum_entry_calendar_dte"]),
            maximum_repricing_attempts=int(raw["maximum_repricing_attempts"]),
            seconds_between_repricing_attempts=int(raw["seconds_between_repricing_attempts"]),
            poll_more_than_seven_days_seconds=int(raw["poll_more_than_seven_days_seconds"]),
            poll_two_to_seven_days_seconds=int(raw["poll_two_to_seven_days_seconds"]),
            poll_entry_day_seconds=int(raw["poll_entry_day_seconds"]),
            poll_final_entry_window_seconds=int(raw["poll_final_entry_window_seconds"]),
            allowed_feed_types=allowed,
            canonical_configuration=canonical,
            configuration_hash=canonical_json_hash(canonical),
            **decimals,
        )

    @classmethod
    def load(cls, path: Path) -> StrategyConfig:
        raw = json.loads(path.read_text())
        if not isinstance(raw, dict):
            raise ValueError("strategy configuration must be an object")
        return cls.from_mapping(raw)


@dataclass(frozen=True, slots=True)
class ChainOption:
    occ_symbol: str
    underlying: str
    right: OptionRight
    strike: Decimal
    expiration: date
    multiplier: Decimal | None
    bid: Decimal | None
    ask: Decimal | None
    open_interest: int | None
    delta: Decimal | None
    quote_at: datetime | None
    greeks_at: datetime | None
    source_feed: str
    broker_supported: bool = True
    corporate_action_flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "occ_symbol", self.occ_symbol.strip().upper())
        object.__setattr__(self, "underlying", self.underlying.strip().upper())
        object.__setattr__(self, "right", OptionRight(self.right))
        object.__setattr__(self, "strike", _decimal(self.strike, "strike"))
        for name in ("multiplier", "bid", "ask", "delta"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _decimal(value, name))


@dataclass(frozen=True, slots=True)
class ChainSnapshot:
    symbol: str
    observed_at: datetime
    source: str
    feed_type: FeedType
    entitlement: str
    maximum_known_delay_seconds: int
    underlying_bid: Decimal | None
    underlying_ask: Decimal | None
    underlying_quote_at: datetime | None
    market_status: str
    options: tuple[ChainOption, ...]
    corporate_action_unresolved: bool = False
    data_quality_flags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.observed_at.tzinfo is None:
            raise ValueError("observed_at must be timezone-aware")
        object.__setattr__(self, "symbol", self.symbol.strip().upper())
        object.__setattr__(self, "observed_at", self.observed_at.astimezone(UTC))
        object.__setattr__(self, "feed_type", FeedType(self.feed_type))
        for name in ("underlying_bid", "underlying_ask"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _decimal(value, name))

    @property
    def spot(self) -> Decimal | None:
        if self.underlying_bid is None or self.underlying_ask is None:
            return None
        if self.underlying_bid > self.underlying_ask:
            return None
        return (self.underlying_bid + self.underlying_ask) / Decimal("2")


def chain_snapshot_from_provider(data: MarketSnapshotData) -> ChainSnapshot:
    """Map vendor-neutral provider data into the pure deterministic engine input."""

    return ChainSnapshot(
        symbol=data.symbol,
        observed_at=data.snapshot_at,
        source=data.source,
        feed_type=data.feed_type,
        entitlement=data.entitlement.value,
        maximum_known_delay_seconds=data.maximum_known_delay_seconds,
        underlying_bid=data.underlying.bid,
        underlying_ask=data.underlying.ask,
        underlying_quote_at=data.underlying.quote_at,
        market_status=data.market_status.value,
        options=tuple(
            ChainOption(
                occ_symbol=option.occ_symbol,
                underlying=option.underlying,
                right=OptionRight(option.option_type.value),
                strike=option.strike,
                expiration=option.expiration,
                multiplier=(Decimal(option.multiplier) if option.multiplier is not None else None),
                bid=option.bid,
                ask=option.ask,
                open_interest=option.open_interest,
                delta=option.delta,
                quote_at=option.quote_at,
                greeks_at=option.greeks_at,
                source_feed=option.source_feed,
                broker_supported=option.broker_supported,
                corporate_action_flags=option.corporate_action_flags,
            )
            for option in data.options
        ),
        corporate_action_unresolved=any(option.corporate_action_flags for option in data.options),
        data_quality_flags=data.provider_quality_flags,
    )


@dataclass(frozen=True, slots=True)
class ImpliedMove:
    atm_strike: Decimal
    call_mid: Decimal
    put_mid: Decimal
    straddle_cost: Decimal
    percent_of_spot: Decimal
    method: str = "nearest_strike_to_underlying_mid_then_lowest_strike"


@dataclass(frozen=True, slots=True)
class CandidateEvaluation:
    side: SpreadSide
    short: ChainOption
    long: ChainOption
    spread_width: Decimal
    conservative_displayed_credit: Decimal
    mid_credit: Decimal
    best_displayed_credit: Decimal
    maximum_profit: Decimal
    maximum_loss: Decimal
    return_on_risk: Decimal
    short_delta: Decimal | None
    expected_move: Decimal | None
    implied_move_metadata: dict[str, str | None]
    distance_beyond_expected_move: Decimal | None
    liquidity_metrics: dict[str, str | int | None]
    quote_width_metrics: dict[str, str | None]
    eligible: bool
    rejection_reasons: tuple[str, ...]
    rank_components: dict[str, str | int | None]
    selection_rank: int | None = None

    @property
    def stable_identity(self) -> tuple[str, str, str]:
        return self.side.value, self.short.occ_symbol, self.long.occ_symbol


@dataclass(frozen=True, slots=True)
class SelectionResult:
    strategy_hash: str
    candidates: tuple[CandidateEvaluation, ...]
    best_put: CandidateEvaluation | None
    best_call: CandidateEvaluation | None
    selected: CandidateEvaluation | None
    decision_reasons: tuple[str, ...]


def _age_seconds(now: datetime, timestamp: datetime | None) -> Decimal | None:
    if timestamp is None or timestamp.tzinfo is None:
        return None
    difference = now - timestamp.astimezone(UTC)
    return Decimal(difference.days * 86_400 + difference.seconds) + Decimal(
        difference.microseconds
    ) / Decimal("1000000")


def _quote_width_ratio(option: ChainOption) -> Decimal | None:
    if option.bid is None or option.ask is None or option.bid > option.ask:
        return None
    midpoint = (option.bid + option.ask) / Decimal("2")
    if midpoint <= 0:
        return None
    return (option.ask - option.bid) / midpoint


def calculate_implied_move(
    snapshot: ChainSnapshot,
    expiration: date,
    *,
    as_of: datetime | None = None,
    maximum_quote_age_seconds: int | None = None,
) -> ImpliedMove | None:
    spot = snapshot.spot
    if spot is None or spot <= 0:
        return None
    usable: list[ChainOption] = []
    for option in snapshot.options:
        if option.expiration != expiration:
            continue
        if option.bid is None or option.ask is None or option.bid > option.ask:
            continue
        if not option.broker_supported or option.corporate_action_flags:
            continue
        if as_of is not None and maximum_quote_age_seconds is not None:
            age = _age_seconds(as_of, option.quote_at)
            if age is None or age < 0 or age > maximum_quote_age_seconds:
                continue
        usable.append(option)
    strikes = sorted(
        {option.strike for option in usable}, key=lambda strike: (abs(strike - spot), strike)
    )
    for strike in strikes:
        call = next((o for o in usable if o.strike == strike and o.right is OptionRight.CALL), None)
        put = next((o for o in usable if o.strike == strike and o.right is OptionRight.PUT), None)
        if call is None or put is None:
            continue
        assert call.bid is not None and call.ask is not None
        assert put.bid is not None and put.ask is not None
        call_mid = (call.bid + call.ask) / Decimal("2")
        put_mid = (put.bid + put.ask) / Decimal("2")
        cost = call_mid + put_mid
        if cost <= 0:
            continue
        return ImpliedMove(
            atm_strike=strike,
            call_mid=call_mid,
            put_mid=put_mid,
            straddle_cost=cost,
            percent_of_spot=cost / spot,
        )
    return None


def _snapshot_rejections(
    snapshot: ChainSnapshot, config: StrategyConfig, now: datetime
) -> list[str]:
    reasons: list[str] = []
    if snapshot.feed_type not in config.allowed_feed_types:
        reasons.append("feed_type_not_allowed")
    expected_entitlement = "fixture" if snapshot.feed_type is FeedType.FIXTURE else "verified"
    if snapshot.entitlement != expected_entitlement:
        reasons.append("feed_entitlement_not_acceptable")
    if snapshot.maximum_known_delay_seconds > config.maximum_quote_age_seconds:
        reasons.append("feed_known_delay_exceeds_policy")
    if snapshot.market_status != "open":
        reasons.append("market_not_open")
    if snapshot.corporate_action_unresolved:
        reasons.append("unresolved_corporate_action")
    if snapshot.data_quality_flags:
        reasons.extend(f"snapshot_quality:{flag}" for flag in sorted(snapshot.data_quality_flags))
    if snapshot.spot is None:
        reasons.append("invalid_underlying_quote")
    underlying_age = _age_seconds(now, snapshot.underlying_quote_at)
    if underlying_age is None:
        reasons.append("missing_underlying_quote_timestamp")
    elif underlying_age < 0 or underlying_age > config.maximum_quote_age_seconds:
        reasons.append("stale_underlying_quote")
    return reasons


def _option_rejections(
    option: ChainOption,
    *,
    snapshot: ChainSnapshot,
    is_short: bool,
    config: StrategyConfig,
    now: datetime,
) -> list[str]:
    prefix = "short" if is_short else "long"
    reasons: list[str] = []
    if option.multiplier is None:
        reasons.append(f"missing_{prefix}_multiplier")
    elif option.multiplier <= 0:
        reasons.append(f"invalid_{prefix}_multiplier")
    if option.strike <= 0:
        reasons.append(f"invalid_{prefix}_strike")
    if option.source_feed != snapshot.source:
        reasons.append(f"{prefix}_source_feed_mismatch")
    if option.corporate_action_flags:
        reasons.append(f"unresolved_{prefix}_corporate_action")
    if option.bid is None or option.ask is None:
        reasons.append(f"missing_{prefix}_quote")
    elif option.bid > option.ask:
        reasons.append(f"{prefix}_bid_greater_than_ask")
    else:
        if option.bid <= 0:
            reasons.append(f"zero_{prefix}_bid")
        ratio = _quote_width_ratio(option)
        if ratio is None or ratio > config.maximum_leg_bid_ask_width_ratio:
            reasons.append(f"excessive_{prefix}_quote_width")
    quote_age = _age_seconds(now, option.quote_at)
    if quote_age is None:
        reasons.append(f"missing_{prefix}_quote_timestamp")
    elif quote_age < 0 or quote_age > config.maximum_quote_age_seconds:
        reasons.append(f"stale_{prefix}_quote")
    minimum_oi = (
        config.minimum_short_open_interest if is_short else config.minimum_long_open_interest
    )
    if option.open_interest is None:
        reasons.append(f"missing_{prefix}_open_interest")
    elif option.open_interest < minimum_oi:
        reasons.append(f"low_{prefix}_open_interest")
    if not option.broker_supported:
        reasons.append(f"{prefix}_contract_not_broker_supported")
    if is_short:
        if option.bid is not None and option.bid < config.minimum_short_bid_dollars:
            reasons.append("short_bid_below_minimum")
        if option.delta is None:
            reasons.append("missing_short_delta")
        else:
            absolute_delta = abs(option.delta)
            if option.right is OptionRight.PUT and option.delta >= 0:
                reasons.append("short_put_delta_sign_invalid")
            if option.right is OptionRight.CALL and option.delta <= 0:
                reasons.append("short_call_delta_sign_invalid")
            if absolute_delta < config.minimum_short_absolute_delta:
                reasons.append("short_delta_below_minimum")
            if absolute_delta > config.maximum_short_absolute_delta:
                reasons.append("short_delta_above_maximum")
        greek_age = _age_seconds(now, option.greeks_at)
        if greek_age is None:
            reasons.append("missing_short_greeks_timestamp")
        elif greek_age < 0 or greek_age > config.maximum_quote_age_seconds:
            reasons.append("stale_short_delta")
    return reasons


def _evaluate_pair(
    *,
    snapshot: ChainSnapshot,
    short: ChainOption,
    long: ChainOption,
    config: StrategyConfig,
    now: datetime,
    implied_move: ImpliedMove | None,
    snapshot_reasons: list[str],
) -> CandidateEvaluation:
    side = SpreadSide.BULL_PUT if short.right is OptionRight.PUT else SpreadSide.BEAR_CALL
    reasons = list(snapshot_reasons)
    reasons.extend(
        _option_rejections(short, snapshot=snapshot, is_short=True, config=config, now=now)
    )
    reasons.extend(
        _option_rejections(long, snapshot=snapshot, is_short=False, config=config, now=now)
    )
    spot = snapshot.spot
    if spot is not None:
        if short.right is OptionRight.PUT and short.strike >= spot:
            reasons.append("short_not_out_of_the_money")
        if short.right is OptionRight.CALL and short.strike <= spot:
            reasons.append("short_not_out_of_the_money")
    if (
        short.multiplier is not None
        and long.multiplier is not None
        and short.multiplier != long.multiplier
    ):
        reasons.append("multiplier_mismatch")
    conservative = Decimal("0")
    midpoint = Decimal("0")
    best = Decimal("0")
    if None not in (short.bid, short.ask, long.bid, long.ask):
        assert short.bid is not None and short.ask is not None
        assert long.bid is not None and long.ask is not None
        conservative = short.bid - long.ask
        midpoint = ((short.bid + short.ask) - (long.bid + long.ask)) / Decimal("2")
        best = short.ask - long.bid
    if conservative <= 0:
        reasons.append("nonpositive_conservative_credit")
    if midpoint < config.minimum_credit_dollars:
        reasons.append("mid_credit_below_minimum")

    width = abs(short.strike - long.strike)
    multiplier = short.multiplier or long.multiplier or Decimal("1")
    max_profit = conservative * multiplier * config.quantity
    max_loss = (width - conservative) * multiplier * config.quantity
    return_on_risk = max_profit / max_loss if max_profit > 0 and max_loss > 0 else Decimal("0")
    if conservative >= width:
        reasons.append("credit_not_less_than_width")
    if max_loss > config.maximum_loss_per_spread_dollars:
        reasons.append("maximum_loss_exceeds_limit")
    if return_on_risk < config.minimum_return_on_risk:
        reasons.append("return_on_risk_below_minimum")
    if implied_move is None:
        reasons.append("missing_implied_move")

    distance_beyond: Decimal | None = None
    implied_multiple: Decimal | None = None
    if spot is not None and implied_move is not None:
        strike_distance = abs(short.strike - spot)
        implied_multiple = strike_distance / implied_move.straddle_cost
        distance_beyond = implied_multiple - Decimal("1")

    short_width = _quote_width_ratio(short)
    long_width = _quote_width_ratio(long)
    combined_width = (
        short_width + long_width if short_width is not None and long_width is not None else None
    )
    short_delta = abs(short.delta) if short.delta is not None else None
    reasons = sorted(set(reasons))
    rank_components: dict[str, str | int | None] = {
        "distance_beyond_implied_move": str(distance_beyond)
        if distance_beyond is not None
        else None,
        "absolute_delta_distance_from_target": (
            str(abs(short_delta - config.target_short_absolute_delta))
            if short_delta is not None
            else None
        ),
        "combined_quote_width_ratio": str(combined_width) if combined_width is not None else None,
        "conservative_credit_return_on_risk": str(return_on_risk),
        "combined_open_interest": (
            short.open_interest + long.open_interest
            if short.open_interest is not None and long.open_interest is not None
            else None
        ),
        "maximum_loss_dollars": str(max_loss),
        "implied_move_multiple": str(implied_multiple) if implied_multiple is not None else None,
        "stable_side": side.value,
        "stable_short_occ": short.occ_symbol,
        "stable_long_occ": long.occ_symbol,
    }
    return CandidateEvaluation(
        side=side,
        short=short,
        long=long,
        spread_width=width,
        conservative_displayed_credit=conservative,
        mid_credit=midpoint,
        best_displayed_credit=best,
        maximum_profit=max_profit,
        maximum_loss=max_loss,
        return_on_risk=return_on_risk,
        short_delta=short_delta,
        expected_move=implied_move.straddle_cost if implied_move is not None else None,
        implied_move_metadata=(
            {
                "atm_strike": str(implied_move.atm_strike),
                "atm_selection_method": implied_move.method,
                "call_mid": str(implied_move.call_mid),
                "put_mid": str(implied_move.put_mid),
                "straddle_cost": str(implied_move.straddle_cost),
                "straddle_percent_of_spot": str(implied_move.percent_of_spot),
            }
            if implied_move is not None
            else {}
        ),
        distance_beyond_expected_move=distance_beyond,
        liquidity_metrics={
            "short_open_interest": short.open_interest,
            "long_open_interest": long.open_interest,
        },
        quote_width_metrics={
            "short_width_ratio": str(short_width) if short_width is not None else None,
            "long_width_ratio": str(long_width) if long_width is not None else None,
            "combined_width_ratio": str(combined_width) if combined_width is not None else None,
        },
        eligible=not reasons,
        rejection_reasons=tuple(reasons),
        rank_components=rank_components,
    )


def _rank_key(candidate: CandidateEvaluation) -> tuple[object, ...]:
    assert candidate.eligible
    assert candidate.distance_beyond_expected_move is not None
    assert candidate.short_delta is not None
    combined_width = Decimal(str(candidate.rank_components["combined_quote_width_ratio"]))
    delta_distance = Decimal(str(candidate.rank_components["absolute_delta_distance_from_target"]))
    combined_oi = int(candidate.rank_components["combined_open_interest"] or 0)
    return (
        -candidate.distance_beyond_expected_move,
        delta_distance,
        combined_width,
        -candidate.return_on_risk,
        -combined_oi,
        candidate.maximum_loss,
        candidate.side.value,
        candidate.short.occ_symbol,
        candidate.long.occ_symbol,
    )


def generate_and_select(
    snapshot: ChainSnapshot,
    config: StrategyConfig,
    *,
    expiration: date,
    now: datetime | None = None,
) -> SelectionResult:
    """Generate every directional vertical pair and select at most one deterministically."""

    evaluation_time = (now or snapshot.observed_at).astimezone(UTC)
    chosen_expiration = expiration
    implied_move = calculate_implied_move(
        snapshot,
        chosen_expiration,
        as_of=evaluation_time,
        maximum_quote_age_seconds=config.maximum_quote_age_seconds,
    )
    snapshot_reasons = _snapshot_rejections(snapshot, config, evaluation_time)
    candidates: list[CandidateEvaluation] = []
    options = sorted(
        (
            option
            for option in snapshot.options
            if option.expiration == chosen_expiration and option.underlying == snapshot.symbol
        ),
        key=lambda option: (option.right.value, option.strike, option.occ_symbol),
    )
    for short in options:
        for long in options:
            if short is long or short.right is not long.right:
                continue
            valid_direction = (short.right is OptionRight.PUT and long.strike < short.strike) or (
                short.right is OptionRight.CALL and long.strike > short.strike
            )
            if not valid_direction:
                continue
            candidates.append(
                _evaluate_pair(
                    snapshot=snapshot,
                    short=short,
                    long=long,
                    config=config,
                    now=evaluation_time,
                    implied_move=implied_move,
                    snapshot_reasons=snapshot_reasons,
                )
            )

    eligible = sorted((candidate for candidate in candidates if candidate.eligible), key=_rank_key)
    ranks = {candidate.stable_identity: rank for rank, candidate in enumerate(eligible, 1)}
    ranked = tuple(
        CandidateEvaluation(
            **{
                name: getattr(candidate, name)
                for name in candidate.__dataclass_fields__
                if name != "selection_rank"
            },
            selection_rank=ranks.get(candidate.stable_identity),
        )
        for candidate in candidates
    )
    eligible_ranked = sorted(
        (candidate for candidate in ranked if candidate.eligible), key=_rank_key
    )
    best_put = next(
        (candidate for candidate in eligible_ranked if candidate.side is SpreadSide.BULL_PUT),
        None,
    )
    best_call = next(
        (candidate for candidate in eligible_ranked if candidate.side is SpreadSide.BEAR_CALL),
        None,
    )
    selected = eligible_ranked[0] if eligible_ranked else None
    decision: tuple[str, ...]
    if selected is None:
        decision = ("no_eligible_candidates",)
    else:
        decision = (
            f"selected_rank:{selected.selection_rank}",
            f"selected_side:{selected.side.value}",
            f"both_sides_qualified:{str(best_put is not None and best_call is not None).lower()}",
            "deterministic_rank_tuple_v1",
        )
    return SelectionResult(
        config.configuration_hash, ranked, best_put, best_call, selected, decision
    )


def candidate_as_spread(candidate: CandidateEvaluation) -> CreditSpread:
    if not candidate.eligible:
        raise DomainValidationError("an ineligible candidate cannot become a spread")
    if candidate.short.multiplier is None or candidate.long.multiplier is None:
        raise DomainValidationError("contract multiplier is required")
    return CreditSpread(
        short_contract=OptionContract(
            candidate.short.occ_symbol,
            candidate.short.underlying,
            candidate.short.right,
            candidate.short.strike,
            candidate.short.expiration,
            candidate.short.multiplier,
        ),
        long_contract=OptionContract(
            candidate.long.occ_symbol,
            candidate.long.underlying,
            candidate.long.right,
            candidate.long.strike,
            candidate.long.expiration,
            candidate.long.multiplier,
        ),
        entry_credit=candidate.conservative_displayed_credit,
        quantity=1,
    )
