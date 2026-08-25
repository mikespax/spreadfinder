"""Deterministic adversarial paper broker for offline lifecycle tests."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from spreadfinder.brokers.base import (
    BrokerAccountSnapshot,
    BrokerActivity,
    BrokerActivityType,
    BrokerHealth,
    BrokerOrderRequest,
    BrokerOrderSnapshot,
    BrokerOrderState,
    BrokerPositionSnapshot,
    PermanentBrokerError,
    TemporaryBrokerError,
)


@dataclass(slots=True)
class DeterministicClock:
    current: datetime

    def __post_init__(self) -> None:
        if self.current.tzinfo is None:
            raise ValueError("deterministic clock must be timezone-aware")
        self.current = self.current.astimezone(UTC)

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            raise ValueError("deterministic clock cannot run backwards")
        self.current += delta
        return self.current


@dataclass(frozen=True, slots=True)
class SyntheticScenario:
    name: str = "delayed_fill"
    fill_delay: timedelta | None = timedelta(seconds=30)
    entry_slippage: Decimal = Decimal("0.02")
    fee_per_contract: Decimal = Decimal("0.01")
    reject_submission: bool = False
    temporary_timeout_count: int = 0
    accept_before_timeout: bool = False
    permanent_failure: bool = False
    partial_units: int | None = None
    cancellation_race_fill: bool = False
    stream_connected: bool = True
    reverse_activity_order: bool = False

    @classmethod
    def immediate_fill(cls) -> SyntheticScenario:
        return cls(name="immediate_full_fill", fill_delay=timedelta(0))

    @classmethod
    def no_fill(cls) -> SyntheticScenario:
        return cls(name="no_fill", fill_delay=None)

    @classmethod
    def rejection(cls) -> SyntheticScenario:
        return cls(name="rejection", reject_submission=True, fill_delay=None)

    @classmethod
    def accepted_then_timeout(cls) -> SyntheticScenario:
        return cls(
            name="accepted_then_timeout",
            fill_delay=timedelta(seconds=30),
            temporary_timeout_count=1,
            accept_before_timeout=True,
        )


@dataclass(slots=True)
class _SyntheticOrder:
    request: BrokerOrderRequest
    snapshot: BrokerOrderSnapshot
    fill_due_at: datetime | None


@dataclass(slots=True)
class SyntheticPaperBroker:
    """Stateful fake whose observable behavior remains deterministic across retries."""

    clock: DeterministicClock
    scenario: SyntheticScenario = field(default_factory=SyntheticScenario)
    seed: int = 1
    paper_account: str = "SYNTHETIC-PAPER"
    name: str = "synthetic"
    _orders: dict[str, _SyntheticOrder] = field(default_factory=dict, init=False)
    _client_orders: dict[str, str] = field(default_factory=dict, init=False)
    _activities: list[BrokerActivity] = field(default_factory=list, init=False)
    _positions: dict[str, BrokerPositionSnapshot] = field(default_factory=dict, init=False)
    _submit_calls: int = field(default=0, init=False)
    _injected_event_count: int = field(default=0, init=False)

    def _deterministic_id(self, category: str) -> str:
        self._injected_event_count += 1
        return str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"spreadfinder:{self.seed}:{self.scenario.name}:{category}:"
                f"{self._injected_event_count}",
            )
        )

    def account(self) -> BrokerAccountSnapshot:
        return BrokerAccountSnapshot(
            account_id=self.paper_account,
            status="ACTIVE",
            options_level=3,
            buying_power=Decimal("100000"),
            paper=True,
            observed_at=self.clock.now(),
        )

    def health(self) -> BrokerHealth:
        return BrokerHealth(
            connected=not self.scenario.permanent_failure,
            stream_connected=self.scenario.stream_connected,
            checked_at=self.clock.now(),
            details=(f"scenario:{self.scenario.name}", f"seed:{self.seed}"),
        )

    def _new_order(self, request: BrokerOrderRequest) -> _SyntheticOrder:
        broker_order_id = (
            f"synthetic-order-{uuid.uuid5(uuid.NAMESPACE_URL, request.client_order_id)}"
        )
        state = (
            BrokerOrderState.REJECTED
            if self.scenario.reject_submission
            else BrokerOrderState.ACCEPTED
        )
        snapshot = BrokerOrderSnapshot(
            broker_order_id=broker_order_id,
            client_order_id=request.client_order_id,
            paper_account=request.paper_account,
            state=state,
            requested_quantity=request.quantity,
            filled_quantity=0,
            limit_price=request.limit_price,
            average_net_price=None,
            updated_at=self.clock.now(),
            raw_payload={
                "simulator": True,
                "scenario": self.scenario.name,
                "seed": self.seed,
                "state": state.value,
            },
        )
        fill_due = (
            self.clock.now() + self.scenario.fill_delay
            if self.scenario.fill_delay is not None and state is not BrokerOrderState.REJECTED
            else None
        )
        order = _SyntheticOrder(request, snapshot, fill_due)
        self._orders[broker_order_id] = order
        self._client_orders[request.client_order_id] = broker_order_id
        return order

    def submit(self, request: BrokerOrderRequest) -> BrokerOrderSnapshot:
        self._submit_calls += 1
        existing = self.get_order_by_client_id(request.client_order_id)
        if existing is not None:
            return existing
        if self.scenario.permanent_failure:
            raise PermanentBrokerError("synthetic permanent API failure")
        should_timeout = self._submit_calls <= self.scenario.temporary_timeout_count
        order: _SyntheticOrder | None = None
        if not should_timeout or self.scenario.accept_before_timeout:
            order = self._new_order(request)
        if should_timeout:
            raise TemporaryBrokerError("synthetic submission response timeout")
        assert order is not None
        return self._refresh(order).snapshot

    def _refresh(self, order: _SyntheticOrder) -> _SyntheticOrder:
        if (
            order.fill_due_at is not None
            and order.fill_due_at <= self.clock.now()
            and order.snapshot.state
            in {
                BrokerOrderState.ACCEPTED,
                BrokerOrderState.WORKING,
                BrokerOrderState.CANCEL_PENDING,
            }
        ):
            self._fill(order)
        return order

    def _fill(self, order: _SyntheticOrder) -> None:
        request = order.request
        filled_units = min(
            request.quantity,
            self.scenario.partial_units
            if self.scenario.partial_units is not None
            else request.quantity,
        )
        state = (
            BrokerOrderState.FILLED
            if filled_units == request.quantity
            else BrokerOrderState.PARTIALLY_FILLED
        )
        # A limit order cannot legally fill through its limit. Adversity is
        # modeled in signal-to-limit pricing and fill probability, not by
        # inventing a broker fill that violates the order instruction.
        net_price = request.limit_price
        order.snapshot = replace(
            order.snapshot,
            state=state,
            filled_quantity=filled_units,
            average_net_price=net_price,
            updated_at=self.clock.now(),
            raw_payload={
                **order.snapshot.raw_payload,
                "state": state.value,
                "modeled_quote_to_order_slippage": str(self.scenario.entry_slippage),
            },
        )
        order.fill_due_at = None
        expensive_price = net_price + Decimal("0.10")
        cheap_price = Decimal("0.10")
        for number, leg in enumerate(request.legs, 1):
            if request.action == "open_credit":
                price = expensive_price if leg.side == "sell" else cheap_price
            else:
                price = expensive_price if leg.side == "buy" else cheap_price
            activity_id = f"{order.snapshot.broker_order_id}:fill:{number}:{filled_units}"
            self._activities.append(
                BrokerActivity(
                    activity_id=activity_id,
                    activity_type=BrokerActivityType.FILL,
                    broker_order_id=order.snapshot.broker_order_id,
                    client_order_id=request.client_order_id,
                    occ_symbol=leg.occ_symbol,
                    side=leg.side,
                    quantity=filled_units,
                    price=price,
                    fee=Decimal("0"),
                    occurred_at=self.clock.now(),
                    raw_payload={"simulator": True, "strategy_unit_fill": True},
                )
            )
        fee = self.scenario.fee_per_contract * Decimal(2 * filled_units)
        self._activities.append(
            BrokerActivity(
                activity_id=f"{order.snapshot.broker_order_id}:fee:{filled_units}",
                activity_type=BrokerActivityType.FEE,
                broker_order_id=order.snapshot.broker_order_id,
                client_order_id=request.client_order_id,
                occ_symbol=None,
                side=None,
                quantity=None,
                price=None,
                fee=fee,
                occurred_at=self.clock.now(),
                raw_payload={"simulator": True, "fee_model": "per_contract"},
            )
        )
        if request.action == "open_credit":
            position_id = f"synthetic-position-{request.client_order_id}"
            self._positions[position_id] = BrokerPositionSnapshot(
                broker_position_id=position_id,
                paper_account=request.paper_account,
                client_order_id=request.client_order_id,
                legs=tuple(
                    (leg.occ_symbol, -filled_units if leg.side == "sell" else filled_units)
                    for leg in request.legs
                ),
                opened_at=self.clock.now(),
                raw_payload={"simulator": True},
            )
        else:
            matching = [
                (position_id, position)
                for position_id, position in self._positions.items()
                if {symbol for symbol, _ in position.legs}
                == {leg.occ_symbol for leg in request.legs}
            ]
            if len(matching) != 1:
                raise PermanentBrokerError(
                    "synthetic close could not identify exactly one existing spread position"
                )
            position_id, position = matching[0]
            remaining: list[tuple[str, int]] = []
            close_sides = {leg.occ_symbol: leg.side for leg in request.legs}
            for symbol, signed_quantity in position.legs:
                expected_side = "buy" if signed_quantity < 0 else "sell"
                if close_sides[symbol] != expected_side:
                    raise PermanentBrokerError(
                        "synthetic close order would increase an existing option leg"
                    )
                reduction = filled_units if signed_quantity > 0 else -filled_units
                new_quantity = signed_quantity - reduction
                if new_quantity:
                    remaining.append((symbol, new_quantity))
            if remaining:
                self._positions[position_id] = replace(position, legs=tuple(remaining))
            else:
                del self._positions[position_id]

    def get_order(self, broker_order_id: str) -> BrokerOrderSnapshot:
        try:
            order = self._orders[broker_order_id]
        except KeyError as exc:
            raise LookupError("synthetic broker order not found") from exc
        return self._refresh(order).snapshot

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderSnapshot | None:
        broker_order_id = self._client_orders.get(client_order_id)
        return self.get_order(broker_order_id) if broker_order_id is not None else None

    def replace(self, broker_order_id: str, new_limit_price: Decimal) -> BrokerOrderSnapshot:
        order = self._orders[broker_order_id]
        self._refresh(order)
        if order.snapshot.state not in {
            BrokerOrderState.ACCEPTED,
            BrokerOrderState.WORKING,
            BrokerOrderState.PARTIALLY_FILLED,
        }:
            raise PermanentBrokerError("only a working synthetic order can be replaced")
        if new_limit_price <= 0:
            raise ValueError("replacement limit must be positive")
        order.request = replace(order.request, limit_price=new_limit_price)
        order.snapshot = replace(
            order.snapshot,
            state=BrokerOrderState.WORKING,
            limit_price=new_limit_price,
            updated_at=self.clock.now(),
            raw_payload={**order.snapshot.raw_payload, "replacement": True},
        )
        return order.snapshot

    def cancel(self, broker_order_id: str) -> BrokerOrderSnapshot:
        order = self._orders[broker_order_id]
        self._refresh(order)
        if self.scenario.cancellation_race_fill and order.snapshot.state not in {
            BrokerOrderState.FILLED,
            BrokerOrderState.REJECTED,
        }:
            self._fill(order)
            return order.snapshot
        if order.snapshot.state in {
            BrokerOrderState.FILLED,
            BrokerOrderState.CANCELED,
            BrokerOrderState.REJECTED,
        }:
            return order.snapshot
        order.fill_due_at = None
        order.snapshot = replace(
            order.snapshot,
            state=BrokerOrderState.CANCELED,
            updated_at=self.clock.now(),
            raw_payload={**order.snapshot.raw_payload, "cancellation_confirmed": True},
        )
        return order.snapshot

    def list_orders(self) -> tuple[BrokerOrderSnapshot, ...]:
        return tuple(
            self._refresh(order).snapshot
            for order in sorted(
                self._orders.values(), key=lambda item: item.request.client_order_id
            )
        )

    def list_positions(self) -> tuple[BrokerPositionSnapshot, ...]:
        return tuple(self._positions[key] for key in sorted(self._positions))

    def activities(self, since: datetime) -> tuple[BrokerActivity, ...]:
        values = [activity for activity in self._activities if activity.occurred_at >= since]
        values.sort(key=lambda activity: (activity.occurred_at, activity.activity_id))
        if self.scenario.reverse_activity_order:
            values.reverse()
        return tuple(values)

    def inject_unexpected_position(self, occ_symbol: str) -> BrokerPositionSnapshot:
        position_id = f"unexpected-{self._deterministic_id('position')}"
        position = BrokerPositionSnapshot(
            broker_position_id=position_id,
            paper_account=self.paper_account,
            client_order_id=None,
            legs=((occ_symbol, -1),),
            opened_at=self.clock.now(),
            raw_payload={"simulator": True, "unexpected": True},
        )
        self._positions[position_id] = position
        return position

    def emit_lifecycle_activity(
        self,
        activity_type: BrokerActivityType,
        *,
        occ_symbol: str,
        quantity: int = 1,
    ) -> BrokerActivity:
        if activity_type not in {
            BrokerActivityType.EXPIRATION,
            BrokerActivityType.ASSIGNMENT,
            BrokerActivityType.EXERCISE,
            BrokerActivityType.CORRECTION,
        }:
            raise ValueError("use order fills for fill and fee activities")
        activity = BrokerActivity(
            activity_id=(f"synthetic-{activity_type.value}-{self._deterministic_id('activity')}"),
            activity_type=activity_type,
            broker_order_id=None,
            client_order_id=None,
            occ_symbol=occ_symbol,
            side=None,
            quantity=quantity,
            price=None,
            fee=Decimal("0"),
            occurred_at=self.clock.now(),
            raw_payload={"simulator": True},
        )
        self._activities.append(activity)
        return activity
