from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from spreadfinder.brokers.base import (
    BrokerActivityType,
    BrokerOrderLeg,
    BrokerOrderRequest,
    BrokerOrderState,
    PermanentBrokerError,
    TemporaryBrokerError,
)
from spreadfinder.brokers.synthetic import (
    DeterministicClock,
    SyntheticPaperBroker,
    SyntheticScenario,
)
from spreadfinder.db.enums import OptionType

NOW = datetime(2026, 8, 25, 19, 40, tzinfo=UTC)


def request(client_order_id: str = "sf-test-order", quantity: int = 1) -> BrokerOrderRequest:
    expiration = datetime(2026, 8, 28, tzinfo=UTC)
    return BrokerOrderRequest(
        client_order_id=client_order_id,
        paper_account="SYNTHETIC-PAPER",
        action="open_credit",
        quantity=quantity,
        limit_price=Decimal("0.20"),
        legs=(
            BrokerOrderLeg(
                "ACME260828P00090000",
                OptionType.PUT,
                Decimal("90"),
                expiration,
                100,
                "sell",
            ),
            BrokerOrderLeg(
                "ACME260828P00088000",
                OptionType.PUT,
                Decimal("88"),
                expiration,
                100,
                "buy",
            ),
        ),
        time_in_force="day",
        submitted_at=NOW,
    )


def test_immediate_fill_is_adverse_and_idempotent() -> None:
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), SyntheticScenario.immediate_fill(), seed=7
    )
    first = broker.submit(request())
    duplicate = broker.submit(request())
    assert first.state is BrokerOrderState.FILLED
    assert first.average_net_price == Decimal("0.20")
    assert duplicate.broker_order_id == first.broker_order_id
    assert len(broker.list_orders()) == 1
    assert len(broker.list_positions()) == 1
    activities = broker.activities(NOW)
    assert [item.activity_type for item in activities].count(BrokerActivityType.FILL) == 2
    assert [item.activity_type for item in activities].count(BrokerActivityType.FEE) == 1


def test_delayed_fill_and_no_fill_are_clock_driven() -> None:
    clock = DeterministicClock(NOW)
    broker = SyntheticPaperBroker(clock, SyntheticScenario(fill_delay=timedelta(seconds=30)))
    accepted = broker.submit(request("delayed"))
    assert accepted.state is BrokerOrderState.ACCEPTED
    clock.advance(timedelta(seconds=29))
    assert broker.get_order(accepted.broker_order_id).state is BrokerOrderState.ACCEPTED
    clock.advance(timedelta(seconds=1))
    assert broker.get_order(accepted.broker_order_id).state is BrokerOrderState.FILLED

    no_fill = SyntheticPaperBroker(clock, SyntheticScenario.no_fill())
    working = no_fill.submit(request("no-fill"))
    clock.advance(timedelta(days=1))
    assert no_fill.get_order(working.broker_order_id).state is BrokerOrderState.ACCEPTED


def test_acceptance_before_timeout_recovers_by_stable_client_id() -> None:
    broker = SyntheticPaperBroker(
        DeterministicClock(NOW), SyntheticScenario.accepted_then_timeout()
    )
    with pytest.raises(TemporaryBrokerError):
        broker.submit(request("restart-window"))
    recovered = broker.get_order_by_client_id("restart-window")
    assert recovered is not None
    assert broker.submit(request("restart-window")).broker_order_id == recovered.broker_order_id
    assert len(broker.list_orders()) == 1


def test_rejection_temporary_and_permanent_failures() -> None:
    rejected = SyntheticPaperBroker(DeterministicClock(NOW), SyntheticScenario.rejection())
    assert rejected.submit(request("rejected")).state is BrokerOrderState.REJECTED
    temporary = SyntheticPaperBroker(
        DeterministicClock(NOW),
        SyntheticScenario(name="timeout", temporary_timeout_count=1),
    )
    with pytest.raises(TemporaryBrokerError):
        temporary.submit(request("timeout"))
    assert temporary.submit(request("timeout")).state is BrokerOrderState.ACCEPTED
    permanent = SyntheticPaperBroker(
        DeterministicClock(NOW),
        SyntheticScenario(name="permanent", permanent_failure=True),
    )
    with pytest.raises(PermanentBrokerError):
        permanent.submit(request("permanent"))


def test_partial_fill_cancel_and_cancel_fill_race() -> None:
    partial = SyntheticPaperBroker(
        DeterministicClock(NOW),
        SyntheticScenario(name="partial", fill_delay=timedelta(0), partial_units=1),
    )
    partial_result = partial.submit(request("partial", quantity=2))
    assert partial_result.state is BrokerOrderState.PARTIALLY_FILLED
    assert partial_result.filled_quantity == 1

    no_fill = SyntheticPaperBroker(DeterministicClock(NOW), SyntheticScenario.no_fill())
    working = no_fill.submit(request("cancel"))
    assert no_fill.cancel(working.broker_order_id).state is BrokerOrderState.CANCELED

    race = SyntheticPaperBroker(
        DeterministicClock(NOW),
        SyntheticScenario(name="cancel-race", fill_delay=None, cancellation_race_fill=True),
    )
    racing = race.submit(request("cancel-race"))
    assert race.cancel(racing.broker_order_id).state is BrokerOrderState.FILLED


def test_stream_disconnect_out_of_order_activity_and_unexpected_position() -> None:
    scenario = SyntheticScenario(
        name="disconnect",
        fill_delay=timedelta(0),
        stream_connected=False,
        reverse_activity_order=True,
    )
    broker = SyntheticPaperBroker(DeterministicClock(NOW), scenario)
    broker.submit(request("disconnect"))
    assert not broker.health().stream_connected
    activities = broker.activities(NOW)
    assert activities[0].activity_id > activities[-1].activity_id
    unexpected = broker.inject_unexpected_position("UNKNOWN260828C00100000")
    assert unexpected.client_order_id is None
    assignment = broker.emit_lifecycle_activity(
        BrokerActivityType.ASSIGNMENT, occ_symbol="ACME260828P00090000"
    )
    assert assignment.activity_type is BrokerActivityType.ASSIGNMENT
