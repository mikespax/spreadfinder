"""Typed broker boundary shared by synthetic and external paper adapters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from spreadfinder.db.enums import OptionType
from spreadfinder.domain.occ import parse_occ_symbol


class BrokerError(RuntimeError):
    pass


class TemporaryBrokerError(BrokerError):
    pass


class PermanentBrokerError(BrokerError):
    pass


class DuplicateClientOrderError(BrokerError):
    pass


class BrokerOrderState(StrEnum):
    ACCEPTED = "accepted"
    WORKING = "working"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCEL_PENDING = "cancel_pending"
    REPLACE_PENDING = "replace_pending"
    REPLACED = "replaced"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


class BrokerActivityType(StrEnum):
    FILL = "fill"
    FEE = "fee"
    EXPIRATION = "expiration"
    ASSIGNMENT = "assignment"
    EXERCISE = "exercise"
    CORRECTION = "correction"


@dataclass(frozen=True, slots=True)
class BrokerOrderLeg:
    occ_symbol: str
    option_type: OptionType
    strike: Decimal
    expiration: datetime
    multiplier: int
    side: str
    ratio_quantity: int = 1

    def __post_init__(self) -> None:
        if self.side not in {"buy", "sell"}:
            raise ValueError("broker leg side must be buy or sell")
        if self.ratio_quantity != 1:
            raise ValueError("v1 permits only one-to-one spread legs")
        if self.multiplier <= 0:
            raise ValueError("option multiplier must be positive")
        if self.expiration.tzinfo is None:
            raise ValueError("option expiration must be timezone-aware")
        if self.strike <= 0:
            raise ValueError("option strike must be positive")


@dataclass(frozen=True, slots=True)
class BrokerOrderRequest:
    client_order_id: str
    paper_account: str
    action: str
    quantity: int
    limit_price: Decimal
    legs: tuple[BrokerOrderLeg, BrokerOrderLeg]
    time_in_force: str
    submitted_at: datetime

    def __post_init__(self) -> None:
        if self.action not in {"open_credit", "close_debit"}:
            raise ValueError("unsupported strategy-order action")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.limit_price <= 0:
            raise ValueError("limit price must be positive")
        if not self.client_order_id or len(self.client_order_id) > 128:
            raise ValueError("client order ID must contain 1 to 128 characters")
        if not self.paper_account:
            raise ValueError("paper account must be explicit")
        if self.time_in_force != "day":
            raise ValueError("v1 option strategy orders require day time in force")
        if self.submitted_at.tzinfo is None:
            raise ValueError("submission timestamp must be timezone-aware")
        if len(self.legs) != 2:
            raise ValueError("credit verticals require exactly two legs")
        first, second = self.legs
        if first.option_type is not second.option_type:
            raise ValueError("both broker legs must have the same option type")
        if first.expiration != second.expiration or first.multiplier != second.multiplier:
            raise ValueError("broker legs must share expiration and multiplier")
        if first.side == second.side:
            raise ValueError("strategy order requires one buy and one sell leg")
        if first.occ_symbol == second.occ_symbol or first.strike == second.strike:
            raise ValueError("strategy order legs must be distinct")
        roots = {parse_occ_symbol(leg.occ_symbol).root for leg in self.legs}
        if len(roots) != 1:
            raise ValueError("broker legs must share the same underlying")
        sold = first if first.side == "sell" else second
        bought = second if first.side == "sell" else first
        short = sold if self.action == "open_credit" else bought
        long = bought if self.action == "open_credit" else sold
        if short.option_type is OptionType.PUT and not long.strike < short.strike:
            raise ValueError("put credit spread long strike must be below short strike")
        if short.option_type is OptionType.CALL and not long.strike > short.strike:
            raise ValueError("call credit spread long strike must be above short strike")


@dataclass(frozen=True, slots=True)
class BrokerOrderSnapshot:
    broker_order_id: str
    client_order_id: str
    paper_account: str
    state: BrokerOrderState
    requested_quantity: int
    filled_quantity: int
    limit_price: Decimal
    average_net_price: Decimal | None
    updated_at: datetime
    raw_payload: dict[str, object]


@dataclass(frozen=True, slots=True)
class BrokerActivity:
    activity_id: str
    activity_type: BrokerActivityType
    broker_order_id: str | None
    client_order_id: str | None
    occ_symbol: str | None
    side: str | None
    quantity: int | None
    price: Decimal | None
    fee: Decimal
    occurred_at: datetime
    raw_payload: dict[str, object]


@dataclass(frozen=True, slots=True)
class BrokerPositionSnapshot:
    broker_position_id: str
    paper_account: str
    client_order_id: str | None
    legs: tuple[tuple[str, int], ...]
    opened_at: datetime
    raw_payload: dict[str, object]


@dataclass(frozen=True, slots=True)
class BrokerAccountSnapshot:
    account_id: str
    status: str
    options_level: int
    buying_power: Decimal
    paper: bool
    observed_at: datetime
    approved_options_level: int | None = None


@dataclass(frozen=True, slots=True)
class BrokerHealth:
    connected: bool
    stream_connected: bool
    checked_at: datetime
    details: tuple[str, ...] = ()


class PaperBroker(Protocol):
    name: str

    def account(self) -> BrokerAccountSnapshot: ...

    def health(self) -> BrokerHealth: ...

    def submit(self, request: BrokerOrderRequest) -> BrokerOrderSnapshot: ...

    def get_order(self, broker_order_id: str) -> BrokerOrderSnapshot: ...

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderSnapshot | None: ...

    def replace(self, broker_order_id: str, new_limit_price: Decimal) -> BrokerOrderSnapshot: ...

    def cancel(self, broker_order_id: str) -> BrokerOrderSnapshot: ...

    def list_orders(self) -> tuple[BrokerOrderSnapshot, ...]: ...

    def list_positions(self) -> tuple[BrokerPositionSnapshot, ...]: ...

    def activities(self, since: datetime) -> tuple[BrokerActivity, ...]: ...
