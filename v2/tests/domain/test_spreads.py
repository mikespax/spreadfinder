from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from spreadfinder.domain.spreads import (
    CreditSpread,
    CreditSpreadKind,
    DomainValidationError,
    OptionContract,
    OptionQuote,
    OptionRight,
    TransactionCosts,
    credit_quote_metrics,
    round_currency,
)

EXPIRATION = date(2026, 9, 18)


def contract(
    symbol: str,
    right: OptionRight,
    strike: str,
    *,
    underlying: str = "XYZ",
    expiration: date = EXPIRATION,
    multiplier: str = "100",
) -> OptionContract:
    return OptionContract(
        occ_symbol=symbol,
        underlying=underlying,
        right=right,
        strike=Decimal(strike),
        expiration=expiration,
        multiplier=Decimal(multiplier),
    )


def bull_put(*, credit: str = "1.00", quantity: int = 1) -> CreditSpread:
    return CreditSpread(
        short_contract=contract("XYZ260918P00100000", OptionRight.PUT, "100"),
        long_contract=contract("XYZ260918P00095000", OptionRight.PUT, "95"),
        entry_credit=Decimal(credit),
        quantity=quantity,
    )


def bear_call(*, credit: str = "1.00", quantity: int = 1) -> CreditSpread:
    return CreditSpread(
        short_contract=contract("XYZ260918C00100000", OptionRight.CALL, "100"),
        long_contract=contract("XYZ260918C00105000", OptionRight.CALL, "105"),
        entry_credit=Decimal(credit),
        quantity=quantity,
    )


@pytest.mark.parametrize(
    ("underlying", "debit", "pnl"),
    [
        ("90", "5", "-400"),
        ("95", "5", "-400"),
        ("97", "3", "-200"),
        ("100", "0", "100"),
        ("110", "0", "100"),
    ],
)
def test_bull_put_payoff_below_between_and_above_strikes(
    underlying: str, debit: str, pnl: str
) -> None:
    spread = bull_put()
    assert spread.kind is CreditSpreadKind.BULL_PUT
    assert spread.expiration_closing_debit(underlying) == Decimal(debit)
    assert spread.pnl_at_expiration(underlying) == Decimal(pnl)


@pytest.mark.parametrize(
    ("underlying", "debit", "pnl"),
    [
        ("90", "0", "100"),
        ("100", "0", "100"),
        ("103", "3", "-200"),
        ("105", "5", "-400"),
        ("110", "5", "-400"),
    ],
)
def test_bear_call_payoff_below_between_and_above_strikes(
    underlying: str, debit: str, pnl: str
) -> None:
    spread = bear_call()
    assert spread.kind is CreditSpreadKind.BEAR_CALL
    assert spread.expiration_closing_debit(underlying) == Decimal(debit)
    assert spread.pnl_at_expiration(underlying) == Decimal(pnl)


def test_maximum_profit_loss_entry_cash_flow_and_return_on_risk() -> None:
    spread = bull_put(credit="1.25", quantity=2)
    assert spread.width == Decimal("5")
    assert spread.entry_cash_flow == Decimal("250.00")
    assert spread.maximum_profit == Decimal("250.00")
    assert spread.maximum_loss == Decimal("750.00")
    assert spread.return_on_risk == Decimal("1") / Decimal("3")


def test_actual_contract_multiplier_is_used() -> None:
    spread = CreditSpread(
        short_contract=contract("XYZ1260918P00100000", OptionRight.PUT, "100", multiplier="150"),
        long_contract=contract("XYZ1260918P00095000", OptionRight.PUT, "95", multiplier="150"),
        entry_credit=Decimal("1.20"),
    )
    assert spread.maximum_profit == Decimal("180.00")
    assert spread.maximum_loss == Decimal("570.00")


def test_displayed_entry_and_closing_quote_math() -> None:
    metrics = credit_quote_metrics(
        short_quote=OptionQuote(bid=Decimal("1.10"), ask=Decimal("1.30")),
        long_quote=OptionQuote(bid=Decimal("0.30"), ask=Decimal("0.50")),
    )
    assert metrics.conservative_entry_credit == Decimal("0.60")
    assert metrics.midpoint_entry_credit == Decimal("0.80")
    assert metrics.best_displayed_entry_credit == Decimal("1.00")
    assert metrics.conservative_closing_debit == Decimal("1.00")


def test_closing_debit_fees_and_pnl_reconstruction() -> None:
    spread = bear_call(credit="1.25", quantity=2)
    costs = TransactionCosts(
        commissions=Decimal("2.60"),
        regulatory_fees=Decimal("0.12"),
        other_fees=Decimal("0.03"),
    )
    assert spread.closing_cash_flow("0.50") == Decimal("-100.00")
    assert spread.pnl_on_close("0.50", costs=costs) == Decimal("147.25")
    assert spread.reconstruct_realized_pnl(
        exit_cash_flow=Decimal("-100.00"), costs=costs
    ) == Decimal("147.25")
    assert spread.maximum_profit_after_costs(costs) == Decimal("247.25")
    assert spread.maximum_loss_after_costs(costs) == Decimal("752.75")


def test_expiration_pnl_is_bounded_by_defined_risk_plus_costs() -> None:
    spread = bull_put(credit="0.90")
    costs = TransactionCosts(commissions=Decimal("1.30"))
    results = [spread.pnl_at_expiration(Decimal(price), costs=costs) for price in range(80, 121)]
    assert min(results) == -spread.maximum_loss_after_costs(costs)
    assert max(results) == spread.maximum_profit_after_costs(costs)


@pytest.mark.parametrize(
    "mutation, message",
    [
        ({"underlying": "ABC"}, "same underlying"),
        ({"expiration": date(2026, 9, 25)}, "same expiration"),
        ({"right": OptionRight.CALL}, "same option type"),
        ({"multiplier": "10"}, "same multiplier"),
    ],
)
def test_leg_identity_mismatches_are_rejected(mutation: dict[str, object], message: str) -> None:
    short = contract("XYZ260918P00100000", OptionRight.PUT, "100")
    args: dict[str, object] = {
        "underlying": "XYZ",
        "expiration": EXPIRATION,
        "right": OptionRight.PUT,
        "multiplier": "100",
    }
    args.update(mutation)
    long = contract(
        "XYZ260918P00095000",
        args["right"],  # type: ignore[arg-type]
        "95",
        underlying=args["underlying"],  # type: ignore[arg-type]
        expiration=args["expiration"],  # type: ignore[arg-type]
        multiplier=args["multiplier"],  # type: ignore[arg-type]
    )
    with pytest.raises(DomainValidationError, match=message):
        CreditSpread(short, long, Decimal("1"))


def test_invalid_put_and_call_strike_relationships_are_rejected() -> None:
    with pytest.raises(DomainValidationError, match="long strike below short strike"):
        CreditSpread(
            contract("P95S", OptionRight.PUT, "95"),
            contract("P100L", OptionRight.PUT, "100"),
            Decimal("1"),
        )
    with pytest.raises(DomainValidationError, match="long strike above short strike"):
        CreditSpread(
            contract("C105S", OptionRight.CALL, "105"),
            contract("C100L", OptionRight.CALL, "100"),
            Decimal("1"),
        )


@pytest.mark.parametrize("credit", ["0", "-0.01", "5", "5.01"])
def test_nonpositive_or_width_exceeding_entry_credit_is_rejected(credit: str) -> None:
    with pytest.raises(DomainValidationError, match="entry credit"):
        bull_put(credit=credit)


@pytest.mark.parametrize("quantity", [0, -1, True])
def test_nonpositive_or_noninteger_quantity_is_rejected(quantity: int) -> None:
    with pytest.raises(DomainValidationError, match="quantity"):
        bull_put(quantity=quantity)


def test_quote_and_cost_invariants_are_validated() -> None:
    with pytest.raises(DomainValidationError, match="bid cannot exceed ask"):
        OptionQuote(Decimal("1.01"), Decimal("1.00"))
    with pytest.raises(DomainValidationError, match="nonnegative"):
        TransactionCosts(commissions=Decimal("-0.01"))


def test_float_inputs_are_rejected_and_rounding_is_explicit() -> None:
    with pytest.raises(DomainValidationError, match="floats are forbidden"):
        CreditSpread(
            short_contract=contract("XYZ260918P00100000", OptionRight.PUT, "100"),
            long_contract=contract("XYZ260918P00095000", OptionRight.PUT, "95"),
            entry_credit=1.0,  # type: ignore[arg-type]
        )
    assert round_currency(Decimal("1.005")) == Decimal("1.00")
    assert round_currency(Decimal("1.015")) == Decimal("1.02")
    assert round_currency(Decimal("1.03"), Decimal("0.05")) == Decimal("1.05")
