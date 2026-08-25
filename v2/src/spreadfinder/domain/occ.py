"""Strict OSI/OCC option-symbol parsing before any broker request is built."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from spreadfinder.db.enums import OptionType


@dataclass(frozen=True, slots=True)
class ParsedOccSymbol:
    root: str
    expiration: date
    option_type: OptionType
    strike: Decimal


_OCC_PATTERN = re.compile(
    r"^(?P<root>[A-Z0-9.]{1,6})[ ]*(?P<date>[0-9]{6})(?P<right>[PC])(?P<strike>[0-9]{8})$"
)


def parse_occ_symbol(symbol: str) -> ParsedOccSymbol:
    """Parse compact broker symbols and space-padded 21-character OSI symbols."""

    match = _OCC_PATTERN.fullmatch(symbol.upper())
    if match is None:
        raise ValueError("OCC symbol must use compact or space-padded OSI format")
    root = match.group("root")
    date_text = match.group("date")
    right_text = match.group("right")
    strike_text = match.group("strike")
    if not root or not root.replace(".", "").isalnum():
        raise ValueError("OCC root is invalid")
    try:
        expiration = date(2000 + int(date_text[:2]), int(date_text[2:4]), int(date_text[4:6]))
    except ValueError as exc:
        raise ValueError("OCC expiration date is invalid") from exc
    try:
        option_type = {"P": OptionType.PUT, "C": OptionType.CALL}[right_text]
    except KeyError as exc:
        raise ValueError("OCC option type must be P or C") from exc
    strike = Decimal(int(strike_text)) / Decimal("1000")
    if strike <= 0:
        raise ValueError("OCC strike must be positive")
    return ParsedOccSymbol(root, expiration, option_type, strike)


def validate_occ_contract(
    symbol: str, *, option_type: OptionType, strike: Decimal, expiration: date
) -> ParsedOccSymbol:
    parsed = parse_occ_symbol(symbol)
    if parsed.option_type is not option_type:
        raise ValueError("OCC symbol option type contradicts contract fields")
    if parsed.strike != strike:
        raise ValueError("OCC symbol strike contradicts contract fields")
    if parsed.expiration != expiration:
        raise ValueError("OCC symbol expiration contradicts contract fields")
    return parsed
