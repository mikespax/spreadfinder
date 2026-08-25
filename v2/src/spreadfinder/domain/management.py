"""Deterministic hold-to-expiration management and counterfactual analysis.

The primary policy is intentionally conservative: natural expiration is an
explicit, recorded decision and is permitted only when every safety condition
passes.  Counterfactuals consume only immutable point-in-time marks which were
available by the analysis cutoff; they never represent broker fills.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

from .spreads import (
    CreditSpread,
    CreditSpreadKind,
    DomainValidationError,
    TransactionCosts,
)


def _decimal(value: object, name: str) -> Decimal:
    if isinstance(value, (bool, float)):
        raise DomainValidationError(f"{name} must use an exact decimal representation")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:
        raise DomainValidationError(f"{name} is not a decimal") from exc
    if not result.is_finite():
        raise DomainValidationError(f"{name} must be finite")
    return result


def _utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None:
        raise DomainValidationError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


def _canonical_hash(raw: dict[str, Any]) -> str:
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode()).hexdigest()


class CounterfactualPolicy(StrEnum):
    """Pre-registered management policies evaluated without extra orders."""

    FIRST_LIQUID_SESSION_AFTER_EARNINGS = "first_liquid_session_after_earnings"
    PROFIT_25_PERCENT = "profit_25_percent"
    PROFIT_50_PERCENT = "profit_50_percent"
    PROFIT_75_PERCENT = "profit_75_percent"
    CLOSE_DEBIT_2X_ENTRY_CREDIT = "close_debit_2x_entry_credit"
    HOLD_TO_EXPIRATION = "hold_to_expiration"
    HOLD_WITH_EXPIRY_SAFETY = "hold_with_expiry_safety_v1"


@dataclass(frozen=True, slots=True)
class HoldWithExpirySafetyPolicy:
    """Immutable configuration for ``hold_with_expiry_safety_v1``."""

    management_policy_identifier: str
    semantic_version: str
    expiry_safety_evaluation_minutes_before_close: int
    maximum_short_delta_for_natural_expiry: Decimal
    maximum_short_ask_for_natural_expiry_dollars: Decimal
    minimum_underlying_distance_percent_for_natural_expiry: Decimal
    counterfactual_policies: tuple[CounterfactualPolicy, ...]
    configuration_hash: str

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> HoldWithExpirySafetyPolicy:
        identifier = raw.get("management_policy_identifier")
        if identifier != CounterfactualPolicy.HOLD_WITH_EXPIRY_SAFETY.value:
            raise ValueError("management_policy_identifier must be hold_with_expiry_safety_v1")
        minutes = int(raw["expiry_safety_evaluation_minutes_before_close"])
        if minutes <= 0:
            raise ValueError("expiry safety evaluation lead time must be positive")
        maximum_delta = _decimal(
            raw["maximum_short_delta_for_natural_expiry"],
            "maximum_short_delta_for_natural_expiry",
        )
        maximum_ask = _decimal(
            raw["maximum_short_ask_for_natural_expiry_dollars"],
            "maximum_short_ask_for_natural_expiry_dollars",
        )
        minimum_distance = _decimal(
            raw["minimum_underlying_distance_percent_for_natural_expiry"],
            "minimum_underlying_distance_percent_for_natural_expiry",
        )
        if not Decimal("0") <= maximum_delta <= Decimal("1"):
            raise ValueError("maximum natural-expiry delta must be between zero and one")
        if maximum_ask < 0:
            raise ValueError("maximum natural-expiry ask must be nonnegative")
        if minimum_distance < 0:
            raise ValueError("minimum natural-expiry distance must be nonnegative")

        policies = tuple(CounterfactualPolicy(value) for value in raw["counterfactual_policies"])
        required = tuple(CounterfactualPolicy)
        if policies != required:
            raise ValueError("counterfactual policy list must match the pre-registered v1 order")
        return cls(
            management_policy_identifier=str(identifier),
            semantic_version=str(raw["semantic_version"]),
            expiry_safety_evaluation_minutes_before_close=minutes,
            maximum_short_delta_for_natural_expiry=maximum_delta,
            maximum_short_ask_for_natural_expiry_dollars=maximum_ask,
            minimum_underlying_distance_percent_for_natural_expiry=minimum_distance,
            counterfactual_policies=policies,
            configuration_hash=_canonical_hash(raw),
        )

    @classmethod
    def load(cls, path: Path) -> HoldWithExpirySafetyPolicy:
        raw = json.loads(path.read_text())
        if not isinstance(raw, dict):
            raise ValueError("management policy configuration must be an object")
        return cls.from_mapping(raw)


def load_hold_with_expiry_safety_policy(
    path: Path | None = None,
) -> HoldWithExpirySafetyPolicy:
    """Load the repository's immutable initial management policy."""

    resolved = path or Path(__file__).resolve().parents[3] / "strategies" / (
        "hold_with_expiry_safety_v1.json"
    )
    return HoldWithExpirySafetyPolicy.load(resolved)


class ExpirySafetyReason(StrEnum):
    """Machine-readable reasons why a combined closing order is required."""

    SHORT_LEG_NOT_OUT_OF_THE_MONEY = "short_leg_not_out_of_the_money"
    LONG_LEG_NOT_OUT_OF_THE_MONEY = "long_leg_not_out_of_the_money"
    UNDERLYING_DISTANCE_BELOW_MINIMUM = "underlying_distance_below_minimum"
    SHORT_DELTA_MISSING = "short_delta_missing"
    SHORT_DELTA_ABOVE_MAXIMUM = "short_delta_above_maximum"
    SHORT_ASK_MISSING = "short_ask_missing"
    SHORT_ASK_ABOVE_MAXIMUM = "short_ask_above_maximum"
    UNDERLYING_QUOTE_MISSING = "underlying_quote_missing"
    UNDERLYING_QUOTE_STALE = "underlying_quote_stale"
    UNDERLYING_QUOTE_FROM_FUTURE = "underlying_quote_from_future"
    SHORT_QUOTE_MISSING = "short_quote_missing"
    SHORT_QUOTE_STALE = "short_quote_stale"
    SHORT_QUOTE_FROM_FUTURE = "short_quote_from_future"
    LONG_QUOTE_MISSING = "long_quote_missing"
    LONG_QUOTE_STALE = "long_quote_stale"
    LONG_QUOTE_FROM_FUTURE = "long_quote_from_future"
    DATA_QUALITY_FAILURE = "data_quality_failure"
    POSITION_UNRECONCILED = "position_unreconciled"
    KILL_SWITCH_ACTIVE = "kill_switch_active"
    CORPORATE_ACTION_UNRESOLVED = "corporate_action_unresolved"
    EX_DIVIDEND_RISK_UNRESOLVED = "ex_dividend_risk_unresolved"
    MARKET_NOT_NORMAL = "market_not_normal"
    SHORT_CONTRACT_MISMATCH = "short_contract_mismatch"
    LONG_CONTRACT_MISMATCH = "long_contract_mismatch"


@dataclass(frozen=True, slots=True)
class ExpirySafetyObservation:
    """Facts available at the configured expiration-safety cutoff."""

    evaluated_at: datetime
    short_occ_symbol: str
    long_occ_symbol: str
    quote_source: str
    underlying_price: Decimal
    underlying_quote_at: datetime | None
    short_delta: Decimal | None
    short_ask: Decimal | None
    short_quote_at: datetime | None
    long_quote_at: datetime | None
    maximum_quote_age_seconds: int
    position_reconciled: bool
    kill_switch_active: bool
    corporate_action_unresolved: bool
    ex_dividend_risk_unresolved: bool
    market_normal: bool
    data_quality_ok: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "evaluated_at", _utc(self.evaluated_at, "evaluated_at"))
        price = _decimal(self.underlying_price, "underlying_price")
        if price <= 0:
            raise DomainValidationError("underlying_price must be positive")
        object.__setattr__(self, "underlying_price", price)
        if self.short_delta is not None:
            delta = _decimal(self.short_delta, "short_delta")
            if abs(delta) > Decimal("1"):
                raise DomainValidationError("absolute short_delta cannot exceed one")
            object.__setattr__(self, "short_delta", delta)
        if self.short_ask is not None:
            ask = _decimal(self.short_ask, "short_ask")
            if ask < 0:
                raise DomainValidationError("short_ask must be nonnegative")
            object.__setattr__(self, "short_ask", ask)
        if self.maximum_quote_age_seconds < 0:
            raise DomainValidationError("maximum_quote_age_seconds must be nonnegative")


@dataclass(frozen=True, slots=True)
class ExpirySafetyDecision:
    """Explicit natural-expiration permission or deterministic close requirement."""

    evaluated_at: datetime
    permit_natural_expiration: bool
    close_required_reasons: tuple[ExpirySafetyReason, ...]
    underlying_distance_percent: Decimal

    def __post_init__(self) -> None:
        object.__setattr__(self, "evaluated_at", _utc(self.evaluated_at, "evaluated_at"))
        if self.permit_natural_expiration == bool(self.close_required_reasons):
            raise DomainValidationError(
                "natural expiration is permitted exactly when no close reasons exist"
            )


def _quote_time_reason(
    *,
    quote_at: datetime | None,
    evaluated_at: datetime,
    maximum_age_seconds: int,
    missing: ExpirySafetyReason,
    stale: ExpirySafetyReason,
    future: ExpirySafetyReason,
) -> ExpirySafetyReason | None:
    if quote_at is None or quote_at.tzinfo is None:
        return missing
    timestamp = quote_at.astimezone(UTC)
    if timestamp > evaluated_at:
        return future
    if (evaluated_at - timestamp).total_seconds() > maximum_age_seconds:
        return stale
    return None


def evaluate_expiry_safety(
    *,
    spread: CreditSpread,
    observation: ExpirySafetyObservation,
    policy: HoldWithExpirySafetyPolicy,
) -> ExpirySafetyDecision:
    """Evaluate every natural-expiration condition without short-circuiting."""

    reasons: list[ExpirySafetyReason] = []
    spot = observation.underlying_price
    short_strike = spread.short_contract.strike
    long_strike = spread.long_contract.strike

    if observation.short_occ_symbol != spread.short_contract.occ_symbol:
        reasons.append(ExpirySafetyReason.SHORT_CONTRACT_MISMATCH)
    if observation.long_occ_symbol != spread.long_contract.occ_symbol:
        reasons.append(ExpirySafetyReason.LONG_CONTRACT_MISMATCH)
    if not observation.quote_source:
        reasons.append(ExpirySafetyReason.DATA_QUALITY_FAILURE)

    if spread.kind is CreditSpreadKind.BULL_PUT:
        short_otm = spot > short_strike
        long_otm = spot > long_strike
    else:
        short_otm = spot < short_strike
        long_otm = spot < long_strike
    if not short_otm:
        reasons.append(ExpirySafetyReason.SHORT_LEG_NOT_OUT_OF_THE_MONEY)
    if not long_otm:
        reasons.append(ExpirySafetyReason.LONG_LEG_NOT_OUT_OF_THE_MONEY)

    distance_percent = abs(spot - short_strike) / spot * Decimal("100")
    if distance_percent < policy.minimum_underlying_distance_percent_for_natural_expiry:
        reasons.append(ExpirySafetyReason.UNDERLYING_DISTANCE_BELOW_MINIMUM)

    if observation.short_delta is None:
        reasons.append(ExpirySafetyReason.SHORT_DELTA_MISSING)
    elif abs(observation.short_delta) > policy.maximum_short_delta_for_natural_expiry:
        reasons.append(ExpirySafetyReason.SHORT_DELTA_ABOVE_MAXIMUM)
    if observation.short_ask is None:
        reasons.append(ExpirySafetyReason.SHORT_ASK_MISSING)
    elif observation.short_ask > policy.maximum_short_ask_for_natural_expiry_dollars:
        reasons.append(ExpirySafetyReason.SHORT_ASK_ABOVE_MAXIMUM)

    quote_checks = (
        (
            observation.underlying_quote_at,
            ExpirySafetyReason.UNDERLYING_QUOTE_MISSING,
            ExpirySafetyReason.UNDERLYING_QUOTE_STALE,
            ExpirySafetyReason.UNDERLYING_QUOTE_FROM_FUTURE,
        ),
        (
            observation.short_quote_at,
            ExpirySafetyReason.SHORT_QUOTE_MISSING,
            ExpirySafetyReason.SHORT_QUOTE_STALE,
            ExpirySafetyReason.SHORT_QUOTE_FROM_FUTURE,
        ),
        (
            observation.long_quote_at,
            ExpirySafetyReason.LONG_QUOTE_MISSING,
            ExpirySafetyReason.LONG_QUOTE_STALE,
            ExpirySafetyReason.LONG_QUOTE_FROM_FUTURE,
        ),
    )
    for quote_at, missing, stale, future in quote_checks:
        reason = _quote_time_reason(
            quote_at=quote_at,
            evaluated_at=observation.evaluated_at,
            maximum_age_seconds=observation.maximum_quote_age_seconds,
            missing=missing,
            stale=stale,
            future=future,
        )
        if reason is not None:
            reasons.append(reason)

    if not observation.data_quality_ok:
        reasons.append(ExpirySafetyReason.DATA_QUALITY_FAILURE)
    if not observation.position_reconciled:
        reasons.append(ExpirySafetyReason.POSITION_UNRECONCILED)
    if observation.kill_switch_active:
        reasons.append(ExpirySafetyReason.KILL_SWITCH_ACTIVE)
    if observation.corporate_action_unresolved:
        reasons.append(ExpirySafetyReason.CORPORATE_ACTION_UNRESOLVED)
    if observation.ex_dividend_risk_unresolved:
        reasons.append(ExpirySafetyReason.EX_DIVIDEND_RISK_UNRESOLVED)
    if not observation.market_normal:
        reasons.append(ExpirySafetyReason.MARKET_NOT_NORMAL)

    result = tuple(reasons)
    return ExpirySafetyDecision(
        evaluated_at=observation.evaluated_at,
        permit_natural_expiration=not result,
        close_required_reasons=result,
        underlying_distance_percent=distance_percent,
    )


@dataclass(frozen=True, slots=True)
class ExpirationSettlement:
    """Exact intrinsic expiration cash flow and reconciled internal P&L."""

    underlying_settlement_price: Decimal
    closing_debit: Decimal
    exit_cash_flow: Decimal
    transaction_costs: Decimal
    internally_reconstructed_pnl: Decimal
    expired_worthless: bool


def settle_spread_at_expiration(
    spread: CreditSpread,
    *,
    underlying_settlement_price: Decimal,
    costs: TransactionCosts | None = None,
) -> ExpirationSettlement:
    """Calculate intrinsic settlement using the contract's actual multiplier."""

    transaction_costs = costs or TransactionCosts()
    price = _decimal(underlying_settlement_price, "underlying_settlement_price")
    debit = spread.expiration_closing_debit(price)
    cash_flow = spread.closing_cash_flow(debit)
    return ExpirationSettlement(
        underlying_settlement_price=price,
        closing_debit=debit,
        exit_cash_flow=cash_flow,
        transaction_costs=transaction_costs.total,
        internally_reconstructed_pnl=spread.reconstruct_realized_pnl(
            exit_cash_flow=cash_flow,
            costs=transaction_costs,
        ),
        expired_worthless=debit == 0,
    )


@dataclass(frozen=True, slots=True)
class PointInTimeMark:
    """A quote/settlement known at a specific historical availability time."""

    quote_at: datetime
    available_at: datetime
    conservative_close_debit: Decimal | None
    regular_session_date: date | None
    liquid: bool
    market_normal: bool
    data_quality_ok: bool
    is_expiration_settlement: bool = False
    expiration_underlying_price: Decimal | None = None

    def __post_init__(self) -> None:
        quote_at = _utc(self.quote_at, "quote_at")
        available_at = _utc(self.available_at, "available_at")
        if quote_at > available_at:
            raise DomainValidationError("quote_at cannot be later than available_at")
        object.__setattr__(self, "quote_at", quote_at)
        object.__setattr__(self, "available_at", available_at)
        if self.conservative_close_debit is not None:
            debit = _decimal(self.conservative_close_debit, "conservative_close_debit")
            if debit < 0:
                raise DomainValidationError("conservative_close_debit must be nonnegative")
            object.__setattr__(self, "conservative_close_debit", debit)
        if self.expiration_underlying_price is not None:
            price = _decimal(self.expiration_underlying_price, "expiration_underlying_price")
            if price < 0:
                raise DomainValidationError("expiration_underlying_price must be nonnegative")
            object.__setattr__(self, "expiration_underlying_price", price)
        if self.is_expiration_settlement and self.expiration_underlying_price is None:
            raise DomainValidationError(
                "an expiration settlement mark requires expiration_underlying_price"
            )

    @property
    def usable_close_quote(self) -> bool:
        return (
            not self.is_expiration_settlement
            and self.conservative_close_debit is not None
            and self.liquid
            and self.market_normal
            and self.data_quality_ok
        )


@dataclass(frozen=True, slots=True)
class CounterfactualOutcome:
    """Modeled result. ``actual_fill`` is permanently false by construction."""

    policy: CounterfactualPolicy
    calculable: bool
    triggered_at: datetime | None
    source_quote_at: datetime | None
    quoted_close_debit: Decimal | None
    modeled_close_debit: Decimal | None
    slippage_applied: Decimal
    transaction_costs: Decimal
    exit_cash_flow: Decimal | None
    pnl: Decimal | None
    resolution: str
    missing_data_reason: str | None
    actual_fill: bool = False

    def __post_init__(self) -> None:
        if self.actual_fill:
            raise DomainValidationError("a counterfactual can never be an actual fill")
        if self.calculable == (self.pnl is None):
            raise DomainValidationError("calculable counterfactuals require P&L")


@dataclass(frozen=True, slots=True)
class CounterfactualAnalysis:
    """One result per pre-registered policy plus explicit missing-data counts."""

    as_of: datetime
    outcomes: tuple[CounterfactualOutcome, ...]
    missing_data_counts: dict[str, int]

    def __post_init__(self) -> None:
        object.__setattr__(self, "as_of", _utc(self.as_of, "as_of"))

    def outcome(self, policy: CounterfactualPolicy) -> CounterfactualOutcome:
        return next(item for item in self.outcomes if item.policy is policy)


def _missing(policy: CounterfactualPolicy, reason: str, costs: Decimal) -> CounterfactualOutcome:
    return CounterfactualOutcome(
        policy=policy,
        calculable=False,
        triggered_at=None,
        source_quote_at=None,
        quoted_close_debit=None,
        modeled_close_debit=None,
        slippage_applied=Decimal("0"),
        transaction_costs=costs,
        exit_cash_flow=None,
        pnl=None,
        resolution="missing_data",
        missing_data_reason=reason,
    )


def _modeled_close(
    *,
    policy: CounterfactualPolicy,
    spread: CreditSpread,
    mark: PointInTimeMark,
    slippage_per_share: Decimal,
    costs: TransactionCosts,
    resolution: str,
) -> CounterfactualOutcome:
    if mark.conservative_close_debit is None:  # protected by caller
        raise AssertionError("modeled close requires a displayed close debit")
    modeled_debit = mark.conservative_close_debit + slippage_per_share
    cash_flow = spread.closing_cash_flow(modeled_debit)
    return CounterfactualOutcome(
        policy=policy,
        calculable=True,
        triggered_at=mark.available_at,
        source_quote_at=mark.quote_at,
        quoted_close_debit=mark.conservative_close_debit,
        modeled_close_debit=modeled_debit,
        slippage_applied=slippage_per_share * spread.multiplier * spread.quantity,
        transaction_costs=costs.total,
        exit_cash_flow=cash_flow,
        pnl=spread.reconstruct_realized_pnl(exit_cash_flow=cash_flow, costs=costs),
        resolution=resolution,
        missing_data_reason=None,
    )


def _modeled_expiration(
    *,
    policy: CounterfactualPolicy,
    spread: CreditSpread,
    mark: PointInTimeMark,
    costs: TransactionCosts,
    resolution: str,
) -> CounterfactualOutcome:
    if mark.expiration_underlying_price is None:  # protected by mark validation
        raise AssertionError("expiration mark requires a settlement price")
    settlement = settle_spread_at_expiration(
        spread,
        underlying_settlement_price=mark.expiration_underlying_price,
        costs=costs,
    )
    return CounterfactualOutcome(
        policy=policy,
        calculable=True,
        triggered_at=mark.available_at,
        source_quote_at=mark.quote_at,
        quoted_close_debit=settlement.closing_debit,
        modeled_close_debit=settlement.closing_debit,
        slippage_applied=Decimal("0"),
        transaction_costs=costs.total,
        exit_cash_flow=settlement.exit_cash_flow,
        pnl=settlement.internally_reconstructed_pnl,
        resolution=resolution,
        missing_data_reason=None,
    )


def evaluate_counterfactual_policies(
    *,
    spread: CreditSpread,
    marks: tuple[PointInTimeMark, ...],
    position_opened_at: datetime,
    earnings_at: datetime,
    as_of: datetime,
    expiry_safety_decision: ExpirySafetyDecision | None,
    mark_history_complete: bool = False,
    costs: TransactionCosts | None = None,
    close_slippage_per_share: Decimal = Decimal("0"),
) -> CounterfactualAnalysis:
    """Evaluate pre-registered policies using only data available by ``as_of``.

    Profit-target and two-times-credit policies fall back to expiration when
    their trigger is never reached.  If the necessary settlement is not yet
    available, that policy is reported as missing rather than using future data.
    """

    opened = _utc(position_opened_at, "position_opened_at")
    earnings = _utc(earnings_at, "earnings_at")
    cutoff = _utc(as_of, "as_of")
    if earnings < opened:
        raise DomainValidationError("earnings_at cannot precede position_opened_at")
    if cutoff < opened:
        raise DomainValidationError("as_of cannot precede position_opened_at")
    slippage = _decimal(close_slippage_per_share, "close_slippage_per_share")
    if slippage < 0:
        raise DomainValidationError("close_slippage_per_share must be nonnegative")
    transaction_costs = costs or TransactionCosts()

    available_marks = tuple(
        sorted(
            (
                mark
                for mark in marks
                if opened <= mark.available_at <= cutoff and mark.quote_at <= cutoff
            ),
            key=lambda item: (item.available_at, item.quote_at),
        )
    )
    close_marks = tuple(mark for mark in available_marks if mark.usable_close_quote)
    expiration_mark = next(
        (
            mark
            for mark in available_marks
            if mark.is_expiration_settlement
            and mark.quote_at.date() >= spread.short_contract.expiration
        ),
        None,
    )

    outcomes: list[CounterfactualOutcome] = []

    first_session_policy = CounterfactualPolicy.FIRST_LIQUID_SESSION_AFTER_EARNINGS
    post_earnings_sessions = sorted(
        {
            mark.regular_session_date
            for mark in available_marks
            if mark.available_at >= earnings
            and mark.quote_at >= earnings
            and mark.regular_session_date is not None
        }
    )
    if not post_earnings_sessions:
        outcomes.append(
            _missing(
                first_session_policy, "no_post_earnings_regular_session", transaction_costs.total
            )
        )
    else:
        first_session = post_earnings_sessions[0]
        first_mark = next(
            (
                mark
                for mark in close_marks
                if mark.available_at >= earnings
                and mark.quote_at >= earnings
                and mark.regular_session_date == first_session
            ),
            None,
        )
        if first_mark is None:
            outcomes.append(
                _missing(
                    first_session_policy,
                    "first_post_earnings_session_has_no_usable_quote",
                    transaction_costs.total,
                )
            )
        else:
            outcomes.append(
                _modeled_close(
                    policy=first_session_policy,
                    spread=spread,
                    mark=first_mark,
                    slippage_per_share=slippage,
                    costs=transaction_costs,
                    resolution="first_usable_quote_in_first_post_earnings_session",
                )
            )

    targets = (
        (CounterfactualPolicy.PROFIT_25_PERCENT, Decimal("0.25")),
        (CounterfactualPolicy.PROFIT_50_PERCENT, Decimal("0.50")),
        (CounterfactualPolicy.PROFIT_75_PERCENT, Decimal("0.75")),
    )

    def adjusted_mark_pnl(mark: PointInTimeMark) -> Decimal:
        if mark.conservative_close_debit is None:
            raise AssertionError("usable close mark requires a displayed debit")
        return spread.pnl_on_close(
            mark.conservative_close_debit + slippage,
            costs=transaction_costs,
        )

    for policy, percentage in targets:
        target = spread.maximum_profit * percentage
        trigger = next(
            (mark for mark in close_marks if adjusted_mark_pnl(mark) >= target),
            None,
        )
        if trigger is not None:
            outcomes.append(
                _modeled_close(
                    policy=policy,
                    spread=spread,
                    mark=trigger,
                    slippage_per_share=slippage,
                    costs=transaction_costs,
                    resolution=f"net_profit_reached_{int(percentage * 100)}_percent_maximum_profit",
                )
            )
        elif expiration_mark is not None and mark_history_complete:
            outcomes.append(
                _modeled_expiration(
                    policy=policy,
                    spread=spread,
                    mark=expiration_mark,
                    costs=transaction_costs,
                    resolution="target_not_reached_then_expiration",
                )
            )
        else:
            outcomes.append(
                _missing(
                    policy,
                    "target_window_incomplete_or_expiration_unavailable",
                    transaction_costs.total,
                )
            )

    stop_policy = CounterfactualPolicy.CLOSE_DEBIT_2X_ENTRY_CREDIT
    stop_mark = next(
        (
            mark
            for mark in close_marks
            if mark.conservative_close_debit is not None
            and mark.conservative_close_debit >= spread.entry_credit * Decimal("2")
        ),
        None,
    )
    if stop_mark is not None:
        outcomes.append(
            _modeled_close(
                policy=stop_policy,
                spread=spread,
                mark=stop_mark,
                slippage_per_share=slippage,
                costs=transaction_costs,
                resolution="close_debit_reached_two_times_entry_credit",
            )
        )
    elif expiration_mark is not None and mark_history_complete:
        outcomes.append(
            _modeled_expiration(
                policy=stop_policy,
                spread=spread,
                mark=expiration_mark,
                costs=transaction_costs,
                resolution="stop_not_reached_then_expiration",
            )
        )
    else:
        outcomes.append(
            _missing(
                stop_policy,
                "stop_window_incomplete_or_expiration_unavailable",
                transaction_costs.total,
            )
        )

    hold_policy = CounterfactualPolicy.HOLD_TO_EXPIRATION
    if expiration_mark is None:
        outcomes.append(
            _missing(hold_policy, "expiration_settlement_unavailable", transaction_costs.total)
        )
    else:
        outcomes.append(
            _modeled_expiration(
                policy=hold_policy,
                spread=spread,
                mark=expiration_mark,
                costs=transaction_costs,
                resolution="expiration_settlement",
            )
        )

    safety_policy = CounterfactualPolicy.HOLD_WITH_EXPIRY_SAFETY
    if expiry_safety_decision is None or expiry_safety_decision.evaluated_at > cutoff:
        outcomes.append(
            _missing(safety_policy, "expiry_safety_decision_unavailable", transaction_costs.total)
        )
    elif expiry_safety_decision.permit_natural_expiration:
        if expiration_mark is None:
            outcomes.append(
                _missing(
                    safety_policy,
                    "natural_expiration_permitted_but_settlement_unavailable",
                    transaction_costs.total,
                )
            )
        else:
            outcomes.append(
                _modeled_expiration(
                    policy=safety_policy,
                    spread=spread,
                    mark=expiration_mark,
                    costs=transaction_costs,
                    resolution="natural_expiration_permitted",
                )
            )
    else:
        safety_close = next(
            (
                mark
                for mark in close_marks
                if mark.available_at >= expiry_safety_decision.evaluated_at
            ),
            None,
        )
        if safety_close is None:
            outcomes.append(
                _missing(
                    safety_policy,
                    "close_required_but_no_usable_quote",
                    transaction_costs.total,
                )
            )
        else:
            outcomes.append(
                _modeled_close(
                    policy=safety_policy,
                    spread=spread,
                    mark=safety_close,
                    slippage_per_share=slippage,
                    costs=transaction_costs,
                    resolution="expiry_safety_required_close",
                )
            )

    ordered = tuple(outcomes)
    if tuple(item.policy for item in ordered) != tuple(CounterfactualPolicy):
        raise AssertionError("counterfactual policy results escaped pre-registered order")
    missing_counts = {item.policy.value: int(not item.calculable) for item in ordered}
    return CounterfactualAnalysis(
        as_of=cutoff,
        outcomes=ordered,
        missing_data_counts=missing_counts,
    )
