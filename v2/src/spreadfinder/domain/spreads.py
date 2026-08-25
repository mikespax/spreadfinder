"""Exact financial mathematics for defined-risk vertical credit spreads.

All monetary and price values are :class:`~decimal.Decimal`.  Floats are
rejected at the boundary so binary floating-point values cannot silently enter
the execution ledger.  Calculations remain unrounded until an explicit call to
``round_currency``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from enum import StrEnum

type DecimalInput = Decimal | int | str


class DomainValidationError(ValueError):
    """Raised when an object would violate a trading-domain invariant."""


class OptionRight(StrEnum):
    """Supported option contract rights."""

    PUT = "put"
    CALL = "call"


class CreditSpreadKind(StrEnum):
    """Supported one-to-one credit verticals."""

    BULL_PUT = "bull_put_credit"
    BEAR_CALL = "bear_call_credit"


def _decimal(value: DecimalInput, field_name: str) -> Decimal:
    """Return a finite Decimal while refusing binary floating-point inputs."""

    if isinstance(value, (bool, float)):
        raise DomainValidationError(
            f"{field_name} must be Decimal, int, or decimal string; floats are forbidden"
        )
    try:
        result = value if isinstance(value, Decimal) else Decimal(value)
    except Exception as exc:  # Decimal raises several input-specific exceptions.
        raise DomainValidationError(f"{field_name} is not a valid decimal") from exc
    if not result.is_finite():
        raise DomainValidationError(f"{field_name} must be finite")
    return result


def round_currency(
    value: DecimalInput,
    quantum: DecimalInput = Decimal("0.01"),
) -> Decimal:
    """Round explicitly using bankers' rounding; core math never calls this."""

    amount = _decimal(value, "value")
    unit = _decimal(quantum, "quantum")
    if unit <= 0:
        raise DomainValidationError("quantum must be positive")
    rounded_units = (amount / unit).quantize(Decimal("1"), rounding=ROUND_HALF_EVEN)
    return rounded_units * unit


@dataclass(frozen=True, slots=True)
class OptionContract:
    """The contract identity fields necessary to prove a vertical is defined risk."""

    occ_symbol: str
    underlying: str
    right: OptionRight
    strike: Decimal
    expiration: date
    multiplier: Decimal = Decimal("100")

    def __post_init__(self) -> None:
        occ_symbol = self.occ_symbol.strip().upper()
        underlying = self.underlying.strip().upper()
        if not occ_symbol:
            raise DomainValidationError("occ_symbol is required")
        if not underlying:
            raise DomainValidationError("underlying is required")
        try:
            right = OptionRight(self.right)
        except ValueError as exc:
            raise DomainValidationError("right must be put or call") from exc
        if not isinstance(self.expiration, date):
            raise DomainValidationError("expiration must be a date")
        strike = _decimal(self.strike, "strike")
        multiplier = _decimal(self.multiplier, "multiplier")
        if strike <= 0:
            raise DomainValidationError("strike must be positive")
        if multiplier <= 0:
            raise DomainValidationError("multiplier must be positive")
        object.__setattr__(self, "occ_symbol", occ_symbol)
        object.__setattr__(self, "underlying", underlying)
        object.__setattr__(self, "right", right)
        object.__setattr__(self, "strike", strike)
        object.__setattr__(self, "multiplier", multiplier)


@dataclass(frozen=True, slots=True)
class OptionQuote:
    """Displayed per-share bid and ask for one option contract."""

    bid: Decimal
    ask: Decimal

    def __post_init__(self) -> None:
        bid = _decimal(self.bid, "bid")
        ask = _decimal(self.ask, "ask")
        if bid < 0 or ask < 0:
            raise DomainValidationError("bid and ask must be nonnegative")
        if bid > ask:
            raise DomainValidationError("bid cannot exceed ask")
        object.__setattr__(self, "bid", bid)
        object.__setattr__(self, "ask", ask)

    @property
    def midpoint(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")


@dataclass(frozen=True, slots=True)
class CreditQuoteMetrics:
    """Displayed combination prices, not a claim about executable fills."""

    conservative_entry_credit: Decimal
    midpoint_entry_credit: Decimal
    best_displayed_entry_credit: Decimal
    conservative_closing_debit: Decimal


def credit_quote_metrics(
    *,
    short_quote: OptionQuote,
    long_quote: OptionQuote,
) -> CreditQuoteMetrics:
    """Calculate transparent displayed prices for a credit vertical.

    A negative output is preserved rather than clamped.  Eligibility policy,
    not quote arithmetic, decides whether such a market is usable.
    """

    conservative = short_quote.bid - long_quote.ask
    midpoint = short_quote.midpoint - long_quote.midpoint
    best = short_quote.ask - long_quote.bid
    return CreditQuoteMetrics(
        conservative_entry_credit=conservative,
        midpoint_entry_credit=midpoint,
        best_displayed_entry_credit=best,
        conservative_closing_debit=short_quote.ask - long_quote.bid,
    )


@dataclass(frozen=True, slots=True)
class TransactionCosts:
    """Nonnegative costs for one complete strategy-unit lifecycle."""

    commissions: Decimal = Decimal("0")
    regulatory_fees: Decimal = Decimal("0")
    other_fees: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        commissions = _decimal(self.commissions, "commissions")
        regulatory = _decimal(self.regulatory_fees, "regulatory_fees")
        other = _decimal(self.other_fees, "other_fees")
        if commissions < 0 or regulatory < 0 or other < 0:
            raise DomainValidationError("transaction costs must be nonnegative")
        object.__setattr__(self, "commissions", commissions)
        object.__setattr__(self, "regulatory_fees", regulatory)
        object.__setattr__(self, "other_fees", other)

    @property
    def total(self) -> Decimal:
        return self.commissions + self.regulatory_fees + self.other_fees


@dataclass(frozen=True, slots=True)
class CreditSpread:
    """An immutable one-to-one bull-put or bear-call credit vertical.

    ``quantity`` is the number of strategy units.  Each strategy unit always
    contains one short contract and one long contract, enforcing the required
    1:1 leg ratio by construction.
    """

    short_contract: OptionContract
    long_contract: OptionContract
    entry_credit: Decimal
    quantity: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.quantity, bool) or not isinstance(self.quantity, int):
            raise DomainValidationError("quantity must be an integer")
        if self.quantity <= 0:
            raise DomainValidationError("quantity must be positive")
        if self.short_contract.underlying != self.long_contract.underlying:
            raise DomainValidationError("both legs must have the same underlying")
        if self.short_contract.expiration != self.long_contract.expiration:
            raise DomainValidationError("both legs must have the same expiration")
        if self.short_contract.right != self.long_contract.right:
            raise DomainValidationError("both legs must have the same option type")
        if self.short_contract.multiplier != self.long_contract.multiplier:
            raise DomainValidationError("both legs must have the same multiplier")

        if self.short_contract.right is OptionRight.PUT:
            if self.long_contract.strike >= self.short_contract.strike:
                raise DomainValidationError(
                    "a bull put credit spread requires long strike below short strike"
                )
        elif self.long_contract.strike <= self.short_contract.strike:
            raise DomainValidationError(
                "a bear call credit spread requires long strike above short strike"
            )

        credit = _decimal(self.entry_credit, "entry_credit")
        if credit <= 0:
            raise DomainValidationError("entry credit must be positive")
        if credit >= self.width:
            raise DomainValidationError("entry credit must be less than spread width")
        object.__setattr__(self, "entry_credit", credit)

    @property
    def kind(self) -> CreditSpreadKind:
        if self.short_contract.right is OptionRight.PUT:
            return CreditSpreadKind.BULL_PUT
        return CreditSpreadKind.BEAR_CALL

    @property
    def width(self) -> Decimal:
        return abs(self.short_contract.strike - self.long_contract.strike)

    @property
    def multiplier(self) -> Decimal:
        return self.short_contract.multiplier

    @property
    def entry_cash_flow(self) -> Decimal:
        """Positive cash received at entry, excluding costs."""

        return self.entry_credit * self.multiplier * self.quantity

    @property
    def maximum_profit(self) -> Decimal:
        """Gross theoretical expiration profit, excluding costs."""

        return self.entry_cash_flow

    @property
    def maximum_loss(self) -> Decimal:
        """Positive magnitude of gross theoretical expiration loss."""

        return (self.width - self.entry_credit) * self.multiplier * self.quantity

    @property
    def return_on_risk(self) -> Decimal:
        return self.maximum_profit / self.maximum_loss

    def expiration_closing_debit(self, underlying_price: DecimalInput) -> Decimal:
        """Per-share intrinsic settlement debit, bounded by the spread width."""

        price = _decimal(underlying_price, "underlying_price")
        if price < 0:
            raise DomainValidationError("underlying price must be nonnegative")
        if self.kind is CreditSpreadKind.BULL_PUT:
            short_intrinsic = max(self.short_contract.strike - price, Decimal("0"))
            long_intrinsic = max(self.long_contract.strike - price, Decimal("0"))
        else:
            short_intrinsic = max(price - self.short_contract.strike, Decimal("0"))
            long_intrinsic = max(price - self.long_contract.strike, Decimal("0"))
        debit = short_intrinsic - long_intrinsic
        if not Decimal("0") <= debit <= self.width:  # defensive invariant
            raise AssertionError("vertical expiration debit escaped defined-risk bounds")
        return debit

    def closing_cash_flow(self, closing_debit: DecimalInput) -> Decimal:
        """Negative cash flow paid to close, without imposing a quote cap.

        A real fill can cost more than theoretical width in a dislocated market;
        retaining that amount is necessary for truthful realized P&L.
        """

        debit = _decimal(closing_debit, "closing_debit")
        if debit < 0:
            raise DomainValidationError("closing debit must be nonnegative")
        return -(debit * self.multiplier * self.quantity)

    def reconstruct_realized_pnl(
        self,
        *,
        exit_cash_flow: DecimalInput,
        costs: TransactionCosts | None = None,
    ) -> Decimal:
        """Reconcile entry + exit - commissions - regulatory/other fees."""

        exit_flow = _decimal(exit_cash_flow, "exit_cash_flow")
        transaction_costs = costs if costs is not None else TransactionCosts()
        return self.entry_cash_flow + exit_flow - transaction_costs.total

    def pnl_on_close(
        self,
        closing_debit: DecimalInput,
        *,
        costs: TransactionCosts | None = None,
    ) -> Decimal:
        return self.reconstruct_realized_pnl(
            exit_cash_flow=self.closing_cash_flow(closing_debit),
            costs=costs,
        )

    def pnl_at_expiration(
        self,
        underlying_price: DecimalInput,
        *,
        costs: TransactionCosts | None = None,
    ) -> Decimal:
        return self.pnl_on_close(
            self.expiration_closing_debit(underlying_price),
            costs=costs,
        )

    def maximum_profit_after_costs(self, costs: TransactionCosts) -> Decimal:
        return self.maximum_profit - costs.total

    def maximum_loss_after_costs(self, costs: TransactionCosts) -> Decimal:
        """Positive loss magnitude at the worst expiration settlement."""

        return self.maximum_loss + costs.total
