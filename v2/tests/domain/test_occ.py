from datetime import date
from decimal import Decimal

import pytest

from spreadfinder.db.enums import OptionType
from spreadfinder.domain.occ import parse_occ_symbol, validate_occ_contract


def test_parse_standard_occ_symbol() -> None:
    parsed = parse_occ_symbol("AAPL  260828P00190000")
    assert parsed.root == "AAPL"
    assert parsed.expiration == date(2026, 8, 28)
    assert parsed.option_type is OptionType.PUT
    assert parsed.strike == Decimal("190")


@pytest.mark.parametrize(
    ("symbol", "root"),
    [
        ("AAPL260828P00190000", "AAPL"),
        ("SPY260828C00600000", "SPY"),
        ("BRK.B260828C00500000", "BRK.B"),
    ],
)
def test_parse_compact_alpaca_option_symbols(symbol: str, root: str) -> None:
    assert parse_occ_symbol(symbol).root == root


@pytest.mark.parametrize(
    "symbol",
    ["TOO-SHORT", "AAPL  26XX28P00190000", "AAPL  260828X00190000"],
)
def test_malformed_occ_symbols_are_rejected(symbol: str) -> None:
    with pytest.raises(ValueError):
        parse_occ_symbol(symbol)


def test_contract_fields_are_cross_checked_against_symbol() -> None:
    with pytest.raises(ValueError, match="strike contradicts"):
        validate_occ_contract(
            "AAPL  260828P00190000",
            option_type=OptionType.PUT,
            strike=Decimal("195"),
            expiration=date(2026, 8, 28),
        )
