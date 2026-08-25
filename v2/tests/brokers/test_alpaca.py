from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from spreadfinder.brokers.alpaca import (
    AlpacaPaperAdapter,
    PaperTransmissionPermit,
    build_mleg_payload,
    parse_order,
    sanitize_http_data,
)
from spreadfinder.brokers.base import (
    BrokerOrderLeg,
    BrokerOrderRequest,
    BrokerOrderState,
    PermanentBrokerError,
)
from spreadfinder.config import Settings
from spreadfinder.db.enums import OptionType

FIXTURES = Path(__file__).parents[2] / "fixtures" / "alpaca"
NOW = datetime.now(UTC)


def fixture(name: str):  # type: ignore[no-untyped-def]
    return json.loads((FIXTURES / name).read_text())


def request() -> BrokerOrderRequest:
    expiration = datetime(2026, 8, 28, tzinfo=UTC)
    return BrokerOrderRequest(
        client_order_id="sfv2-fixture-order",
        paper_account="PAPER-ACCOUNT-FIXTURE",
        action="open_credit",
        quantity=1,
        limit_price=Decimal("0.20"),
        legs=(
            BrokerOrderLeg(
                "ACME  260828P00090000",
                OptionType.PUT,
                Decimal("90"),
                expiration,
                100,
                "sell",
            ),
            BrokerOrderLeg(
                "ACME  260828P00088000",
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


def settings(level: str = "read_only", enabled: bool = False) -> Settings:
    return Settings(
        execution_mode="paper" if enabled else "simulated",
        broker_level="paper_order_enabled" if enabled else level,
        allow_external_paper_orders=enabled,
        deployment_kill_switch=not enabled,
        alpaca_account_id="PAPER-ACCOUNT-FIXTURE",
        paper_account_allowlist_csv="PAPER-ACCOUNT-FIXTURE",
        alpaca_api_key="fixture-key",
        alpaca_secret_key="fixture-secret",
    )


def test_credit_mleg_payload_uses_negative_price_and_combination_order() -> None:
    payload = build_mleg_payload(request())
    assert payload["order_class"] == "mleg"
    assert payload["limit_price"] == "-0.20"
    assert payload["extended_hours"] is False
    assert payload["time_in_force"] == "day"
    assert [leg["position_intent"] for leg in payload["legs"]] == [  # type: ignore[index]
        "sell_to_open",
        "buy_to_open",
    ]


def test_occ_contract_disagreement_blocks_payload() -> None:
    order = request()
    bad_leg = BrokerOrderLeg(
        order.legs[0].occ_symbol,
        OptionType.PUT,
        Decimal("91"),
        order.legs[0].expiration,
        100,
        "sell",
    )
    with pytest.raises(ValueError, match="strike contradicts"):
        build_mleg_payload(
            BrokerOrderRequest(
                client_order_id=order.client_order_id,
                paper_account=order.paper_account,
                action=order.action,
                quantity=order.quantity,
                limit_price=order.limit_price,
                legs=(bad_leg, order.legs[1]),
                time_in_force="day",
                submitted_at=NOW,
            )
        )


def test_order_fixture_parser_maps_credit_and_state() -> None:
    parsed = parse_order(fixture("order_mleg.json"))
    assert parsed.state is BrokerOrderState.ACCEPTED
    assert parsed.limit_price == Decimal("0.20")
    assert parsed.raw_payload["order_class"] == "mleg"


def test_disabled_adapter_never_uses_transport() -> None:
    called = False

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(500)

    client = httpx.Client(
        base_url="https://paper-api.alpaca.markets",
        transport=httpx.MockTransport(handler),
    )
    adapter = AlpacaPaperAdapter(Settings(), client=client)
    with pytest.raises(PermissionError, match="disabled"):
        adapter.account()
    with pytest.raises(PermissionError, match="requires transmit"):
        adapter.submit(request())
    assert not called


def test_read_only_account_orders_positions_and_activities_use_sanitized_fixtures() -> None:
    seen_headers: dict[str, str] = {}

    def handler(http_request: httpx.Request) -> httpx.Response:
        seen_headers.update(http_request.headers)
        if http_request.url.path == "/v2/account":
            return httpx.Response(200, json=fixture("account.json"))
        if http_request.url.path == "/v2/orders":
            return httpx.Response(200, json=[fixture("order_mleg.json")])
        if http_request.url.path == "/v2/positions":
            return httpx.Response(200, json=[])
        if http_request.url.path == "/v2/account/activities":
            return httpx.Response(200, json=fixture("activities.json"))
        return httpx.Response(404, json={"message": "not found"})

    client = httpx.Client(
        base_url="https://paper-api.alpaca.markets",
        transport=httpx.MockTransport(handler),
    )
    adapter = AlpacaPaperAdapter(settings(), client=client)
    account = adapter.account()
    assert account.options_level == 3
    assert account.approved_options_level == 3
    assert adapter.list_orders()[0].paper_account == "PAPER-ACCOUNT-FIXTURE"
    assert adapter.list_positions() == ()
    activities = adapter.activities(datetime(2026, 8, 1, tzinfo=UTC))
    assert len(activities) == 2
    assert seen_headers["apca-api-key-id"] == "fixture-key"
    redacted = sanitize_http_data(dict(seen_headers))
    assert redacted["apca-api-key-id"] == "[REDACTED]"
    assert redacted["apca-api-secret-key"] == "[REDACTED]"


def test_account_mismatch_fails_read_only_diagnostic() -> None:
    payload = fixture("account.json")
    payload["id"] = "OTHER-PAPER"
    client = httpx.Client(
        base_url="https://paper-api.alpaca.markets",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
    )
    with pytest.raises(PermissionError, match="does not match"):
        AlpacaPaperAdapter(settings(), client=client).account()


def test_explicit_order_account_mismatch_is_not_overwritten() -> None:
    payload = fixture("order_mleg.json")
    payload["account_id"] = "OTHER-PAPER"
    client = httpx.Client(
        base_url="https://paper-api.alpaca.markets",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[payload])),
    )
    with pytest.raises(PermissionError, match="order response account ID mismatch"):
        AlpacaPaperAdapter(settings(), client=client).list_orders()


def test_mocked_paper_transmission_requires_all_gates_and_level_three() -> None:
    def handler(http_request: httpx.Request) -> httpx.Response:
        if http_request.url.path == "/v2/account":
            return httpx.Response(200, json=fixture("account.json"))
        if http_request.url.path == "/v2/orders" and http_request.method == "POST":
            payload = fixture("order_mleg.json")
            submitted = json.loads(http_request.content)
            assert submitted["limit_price"] == "-0.20"
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    client = httpx.Client(
        base_url="https://paper-api.alpaca.markets",
        transport=httpx.MockTransport(handler),
    )
    adapter = AlpacaPaperAdapter(settings(enabled=True), client=client)
    permit = PaperTransmissionPermit.issue(
        order_intent_id="intent-fixture",
        operation="submit_open",
        request=request(),
        base_url="https://paper-api.alpaca.markets",
        valid_until=NOW + timedelta(minutes=10),
        event_revision_current=True,
        quotes_fresh=True,
        feed_acceptable=True,
        reconciliation_fresh=True,
        database_kill_switch_clear=True,
        account_state_certain=True,
        broker_connected=True,
    )
    result = adapter.transmit_paper_order(request(), permit, order_intent_id="intent-fixture")
    assert result.state is BrokerOrderState.ACCEPTED

    blocked = PaperTransmissionPermit.issue(
        order_intent_id="intent-fixture",
        operation="submit_open",
        request=request(),
        base_url="https://paper-api.alpaca.markets",
        valid_until=NOW + timedelta(minutes=10),
        event_revision_current=True,
        quotes_fresh=False,
        feed_acceptable=True,
        reconciliation_fresh=True,
        database_kill_switch_clear=True,
        account_state_certain=True,
        broker_connected=True,
    )
    with pytest.raises(PermissionError, match="failed safety gate"):
        adapter.transmit_paper_order(request(), blocked, order_intent_id="intent-fixture")


def test_injected_live_http_client_is_rejected_before_any_request() -> None:
    called = False

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=fixture("account.json"))

    live_client = httpx.Client(
        base_url="https://api.alpaca.markets",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(PermissionError, match="origin does not match"):
        AlpacaPaperAdapter(settings(enabled=True), client=live_client)
    assert not called


def test_permit_integrity_and_order_intent_binding_fail_closed() -> None:
    order = request()
    permit = PaperTransmissionPermit.issue(
        order_intent_id="intent-fixture",
        operation="submit_open",
        request=order,
        base_url="https://paper-api.alpaca.markets",
        valid_until=NOW + timedelta(minutes=10),
        event_revision_current=True,
        quotes_fresh=True,
        feed_acceptable=True,
        reconciliation_fresh=True,
        database_kill_switch_clear=True,
        account_state_certain=True,
        broker_connected=True,
    )
    with pytest.raises(PermissionError, match="order intent ID mismatch"):
        permit.assert_valid(
            request=order,
            order_intent_id="other-intent",
            operation="submit_open",
            now=NOW,
        )

    forged = replace(permit, quotes_fresh=False)
    with pytest.raises(PermissionError, match="integrity check failed"):
        forged.assert_valid(
            request=order,
            order_intent_id="intent-fixture",
            operation="submit_open",
            now=NOW,
        )

    altered_request = replace(order, limit_price=Decimal("0.19"))
    with pytest.raises(PermissionError, match="request digest mismatch"):
        permit.assert_valid(
            request=altered_request,
            order_intent_id="intent-fixture",
            operation="submit_open",
            now=NOW,
        )


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("pending_replace", BrokerOrderState.REPLACE_PENDING),
        ("replaced", BrokerOrderState.REPLACED),
        ("accepted_for_bidding", BrokerOrderState.WORKING),
        ("suspended", BrokerOrderState.UNKNOWN),
        ("calculated", BrokerOrderState.UNKNOWN),
    ],
)
def test_rare_order_states_are_explicitly_mapped(status: str, expected: BrokerOrderState) -> None:
    payload = fixture("order_mleg.json")
    payload["status"] = status
    assert parse_order(payload).state is expected


def test_ambiguous_post_timeout_is_recovered_by_client_order_id_without_retry() -> None:
    post_calls = 0

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal post_calls
        if http_request.url.path == "/v2/account":
            return httpx.Response(200, json=fixture("account.json"))
        if http_request.url.path == "/v2/orders" and http_request.method == "POST":
            post_calls += 1
            raise httpx.ReadTimeout("ambiguous paper response", request=http_request)
        if http_request.url.path == "/v2/orders:by_client_order_id":
            return httpx.Response(200, json=fixture("order_mleg.json"))
        return httpx.Response(404)

    adapter = AlpacaPaperAdapter(
        settings(enabled=True),
        client=httpx.Client(
            base_url="https://paper-api.alpaca.markets",
            transport=httpx.MockTransport(handler),
        ),
    )
    order = request()
    permit = PaperTransmissionPermit.issue(
        order_intent_id="intent-fixture",
        operation="submit_open",
        request=order,
        base_url="https://paper-api.alpaca.markets",
        valid_until=NOW + timedelta(minutes=10),
        event_revision_current=True,
        quotes_fresh=True,
        feed_acceptable=True,
        reconciliation_fresh=True,
        database_kill_switch_clear=True,
        account_state_certain=True,
        broker_connected=True,
    )
    assert (
        adapter.transmit_paper_order(
            order, permit, order_intent_id="intent-fixture"
        ).broker_order_id
        == "11111111-1111-4111-8111-111111111111"
    )
    assert post_calls == 1


def test_auth_failure_during_client_order_lookup_is_not_misreported_as_absent() -> None:
    adapter = AlpacaPaperAdapter(
        settings(),
        client=httpx.Client(
            base_url="https://paper-api.alpaca.markets",
            transport=httpx.MockTransport(
                lambda _: httpx.Response(401, json={"message": "unauthorized"})
            ),
        ),
    )
    with pytest.raises(PermanentBrokerError, match="HTTP 401"):
        adapter.get_order_by_client_id("sfv2-fixture-order")


def test_replace_permit_binds_target_and_derives_credit_sign_from_request() -> None:
    seen_patch: dict[str, object] = {}

    def handler(http_request: httpx.Request) -> httpx.Response:
        if http_request.method == "GET" and http_request.url.path.startswith("/v2/orders/"):
            return httpx.Response(200, json=fixture("order_mleg.json"))
        if http_request.method == "PATCH":
            seen_patch.update(json.loads(http_request.content))
            return httpx.Response(200, json=fixture("order_mleg.json"))
        return httpx.Response(404)

    adapter = AlpacaPaperAdapter(
        settings(enabled=True),
        client=httpx.Client(
            base_url="https://paper-api.alpaca.markets",
            transport=httpx.MockTransport(handler),
        ),
    )
    order = request()
    target = "11111111-1111-4111-8111-111111111111"
    permit = PaperTransmissionPermit.issue(
        order_intent_id="intent-fixture",
        operation="replace_open",
        request=order,
        base_url="https://paper-api.alpaca.markets",
        valid_until=NOW + timedelta(minutes=10),
        target_broker_order_id=target,
        replacement_limit_price=Decimal("0.18"),
        event_revision_current=True,
        quotes_fresh=True,
        feed_acceptable=True,
        reconciliation_fresh=True,
        database_kill_switch_clear=True,
        account_state_certain=True,
        broker_connected=True,
    )
    adapter.replace_with_permit(
        target,
        Decimal("0.18"),
        permit=permit,
        request=order,
        order_intent_id="intent-fixture",
    )
    assert seen_patch == {"limit_price": "-0.18"}

    with pytest.raises(PermissionError, match="target broker order mismatch"):
        adapter.replace_with_permit(
            "other-order",
            Decimal("0.18"),
            permit=permit,
            request=order,
            order_intent_id="intent-fixture",
        )


def test_replace_rejects_target_with_different_contract_legs() -> None:
    mismatched = fixture("order_mleg.json")
    mismatched["legs"][1]["symbol"] = "ACME  260828P00087000"

    def handler(http_request: httpx.Request) -> httpx.Response:
        if http_request.method == "GET":
            return httpx.Response(200, json=mismatched)
        pytest.fail("replacement must not be sent after a leg mismatch")

    adapter = AlpacaPaperAdapter(
        settings(enabled=True),
        client=httpx.Client(
            base_url="https://paper-api.alpaca.markets",
            transport=httpx.MockTransport(handler),
        ),
    )
    order = request()
    target = "11111111-1111-4111-8111-111111111111"
    permit = PaperTransmissionPermit.issue(
        order_intent_id="intent-fixture",
        operation="replace_open",
        request=order,
        base_url="https://paper-api.alpaca.markets",
        valid_until=NOW + timedelta(minutes=10),
        target_broker_order_id=target,
        replacement_limit_price=Decimal("0.18"),
        event_revision_current=True,
        quotes_fresh=True,
        feed_acceptable=True,
        reconciliation_fresh=True,
        database_kill_switch_clear=True,
        account_state_certain=True,
        broker_connected=True,
    )

    with pytest.raises(PermissionError, match="legs do not match"):
        adapter.replace_with_permit(
            target,
            Decimal("0.18"),
            permit=permit,
            request=order,
            order_intent_id="intent-fixture",
        )


def test_activity_pagination_uses_last_activity_id_as_next_token() -> None:
    pages = 0
    first_page = [
        {
            "id": f"activity-{index:03d}",
            "activity_type": "FEE",
            "net_amount": "-0.01",
            "date": "2026-08-25",
        }
        for index in range(100)
    ]

    def handler(http_request: httpx.Request) -> httpx.Response:
        nonlocal pages
        pages += 1
        if http_request.url.params.get("page_token"):
            assert http_request.url.params["page_token"] == "activity-099"
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "activity-100",
                        "activity_type": "PTC",
                        "net_amount": "-0.02",
                        "date": "2026-08-25",
                    }
                ],
            )
        return httpx.Response(200, json=first_page)

    adapter = AlpacaPaperAdapter(
        settings(),
        client=httpx.Client(
            base_url="https://paper-api.alpaca.markets",
            transport=httpx.MockTransport(handler),
        ),
    )
    activities = adapter.activities(datetime(2026, 8, 1, tzinfo=UTC))
    assert len(activities) == 101
    assert activities[-1].activity_type.value == "fee"
    assert pages == 2
