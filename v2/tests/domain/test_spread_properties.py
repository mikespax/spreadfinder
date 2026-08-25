from __future__ import annotations

from datetime import date
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from spreadfinder.domain.spreads import (
    CreditSpread,
    OptionContract,
    OptionRight,
)


def contract(right: OptionRight, strike: Decimal, suffix: str) -> OptionContract:
    return OptionContract(
        occ_symbol=f"XYZ-{right.value}-{strike}-{suffix}",
        underlying="XYZ",
        right=right,
        strike=strike,
        expiration=date(2026, 9, 18),
        multiplier=Decimal("100"),
    )


@st.composite
def spreads(draw: st.DrawFn) -> CreditSpread:
    right = draw(st.sampled_from([OptionRight.PUT, OptionRight.CALL]))
    short_int = draw(st.integers(min_value=5, max_value=500))
    width_int = draw(st.integers(min_value=1, max_value=min(short_int - 1, 20)))
    credit_cents = draw(st.integers(min_value=1, max_value=width_int * 100 - 1))
    short = Decimal(short_int)
    width = Decimal(width_int)
    long = short - width if right is OptionRight.PUT else short + width
    return CreditSpread(
        short_contract=contract(right, short, "S"),
        long_contract=contract(right, long, "L"),
        entry_credit=Decimal(credit_cents) / Decimal("100"),
    )


@given(spread=spreads(), underlying=st.integers(min_value=0, max_value=600))
def test_expiration_payoff_never_escapes_defined_risk_bounds(
    spread: CreditSpread, underlying: int
) -> None:
    pnl = spread.pnl_at_expiration(Decimal(underlying))
    assert -spread.maximum_loss <= pnl <= spread.maximum_profit


@given(spread=spreads())
def test_maximum_profit_and_loss_reconcile_to_width(spread: CreditSpread) -> None:
    assert spread.maximum_profit + spread.maximum_loss == (
        spread.width * spread.multiplier * spread.quantity
    )


@given(spread=spreads(), underlying=st.integers(min_value=0, max_value=600))
def test_expiration_pnl_equals_cash_flow_reconstruction(
    spread: CreditSpread, underlying: int
) -> None:
    debit = spread.expiration_closing_debit(Decimal(underlying))
    assert spread.pnl_at_expiration(Decimal(underlying)) == (
        spread.entry_cash_flow + spread.closing_cash_flow(debit)
    )
