"""Direct, typed Alpaca Trading API adapter restricted to paper operation.

The ordinary ``submit``/``replace``/``cancel`` methods intentionally refuse to
transmit. External mutation requires the explicit ``*_with_permit`` methods in
addition to all frozen settings gates. No live endpoint exists in this module.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from spreadfinder.brokers.base import (
    BrokerAccountSnapshot,
    BrokerActivity,
    BrokerActivityType,
    BrokerError,
    BrokerHealth,
    BrokerOrderRequest,
    BrokerOrderSnapshot,
    BrokerOrderState,
    BrokerPositionSnapshot,
    PermanentBrokerError,
    TemporaryBrokerError,
)
from spreadfinder.config import BrokerOperationalLevel, Settings
from spreadfinder.domain.occ import validate_occ_contract

ALPACA_TRADING_PAPER_URL = "https://paper-api.alpaca.markets"
_REDACTED_KEYS = frozenset(
    {
        "authorization",
        "apca-api-key-id",
        "apca-api-secret-key",
        "api_key",
        "access_token",
        "client_secret",
        "password",
        "credential",
        "secret_key",
        "token",
    }
)


class AlpacaNotFoundError(PermanentBrokerError):
    """The requested object is absent; authentication failures are never mapped here."""


@dataclass(frozen=True, slots=True)
class PaperTransmissionPermit:
    order_intent_id: str
    operation: str
    client_order_id: str
    paper_account: str
    base_url: str
    request_hash: str
    target_broker_order_id: str | None
    replacement_limit_price: Decimal | None
    valid_until: datetime
    event_revision_current: bool
    quotes_fresh: bool
    feed_acceptable: bool
    reconciliation_fresh: bool
    database_kill_switch_clear: bool
    account_state_certain: bool
    broker_connected: bool
    permit_hash: str

    def _hash_values(self) -> dict[str, object]:
        return {
            "order_intent_id": self.order_intent_id,
            "operation": self.operation,
            "client_order_id": self.client_order_id,
            "paper_account": self.paper_account,
            "base_url": self.base_url,
            "request_hash": self.request_hash,
            "target_broker_order_id": self.target_broker_order_id,
            "replacement_limit_price": (
                str(self.replacement_limit_price)
                if self.replacement_limit_price is not None
                else None
            ),
            "valid_until": self.valid_until.astimezone(UTC).isoformat(),
            "event_revision_current": self.event_revision_current,
            "quotes_fresh": self.quotes_fresh,
            "feed_acceptable": self.feed_acceptable,
            "reconciliation_fresh": self.reconciliation_fresh,
            "database_kill_switch_clear": self.database_kill_switch_clear,
            "account_state_certain": self.account_state_certain,
            "broker_connected": self.broker_connected,
        }

    @staticmethod
    def _digest(values: Mapping[str, object]) -> str:
        return hashlib.sha256(
            json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    @classmethod
    def issue(
        cls,
        *,
        order_intent_id: str,
        operation: str,
        request: BrokerOrderRequest,
        base_url: str,
        valid_until: datetime,
        target_broker_order_id: str | None = None,
        replacement_limit_price: Decimal | None = None,
        event_revision_current: bool,
        quotes_fresh: bool,
        feed_acceptable: bool,
        reconciliation_fresh: bool,
        database_kill_switch_clear: bool,
        account_state_certain: bool,
        broker_connected: bool,
    ) -> PaperTransmissionPermit:
        if operation not in {
            "submit_open",
            "submit_close",
            "replace_open",
            "replace_close",
            "cancel",
        }:
            raise ValueError("unsupported paper transmission permit operation")
        if operation.endswith("open") and request.action != "open_credit":
            raise ValueError("open permit operation requires an open-credit request")
        if operation.endswith("close") and request.action != "close_debit":
            raise ValueError("close permit operation requires a close-debit request")
        if valid_until.tzinfo is None:
            raise ValueError("paper transmission permit expiry must be timezone-aware")
        if operation in {"replace_open", "replace_close", "cancel"} and not target_broker_order_id:
            raise ValueError("paper mutation permit requires a target broker order ID")
        if operation.startswith("replace") and (
            replacement_limit_price is None or replacement_limit_price <= 0
        ):
            raise ValueError("replacement permit requires a positive replacement limit")
        if not operation.startswith("replace") and replacement_limit_price is not None:
            raise ValueError("only replacement permits may include a replacement limit")
        request_hash = _request_digest(request)
        hash_values = {
            "order_intent_id": order_intent_id,
            "operation": operation,
            "client_order_id": request.client_order_id,
            "paper_account": request.paper_account,
            "base_url": base_url,
            "request_hash": request_hash,
            "target_broker_order_id": target_broker_order_id,
            "replacement_limit_price": (
                str(replacement_limit_price) if replacement_limit_price is not None else None
            ),
            "valid_until": valid_until.astimezone(UTC).isoformat(),
            "event_revision_current": event_revision_current,
            "quotes_fresh": quotes_fresh,
            "feed_acceptable": feed_acceptable,
            "reconciliation_fresh": reconciliation_fresh,
            "database_kill_switch_clear": database_kill_switch_clear,
            "account_state_certain": account_state_certain,
            "broker_connected": broker_connected,
        }
        digest = cls._digest(hash_values)
        return cls(
            order_intent_id=order_intent_id,
            operation=operation,
            client_order_id=request.client_order_id,
            paper_account=request.paper_account,
            base_url=base_url,
            request_hash=request_hash,
            target_broker_order_id=target_broker_order_id,
            replacement_limit_price=replacement_limit_price,
            valid_until=valid_until.astimezone(UTC),
            event_revision_current=event_revision_current,
            quotes_fresh=quotes_fresh,
            feed_acceptable=feed_acceptable,
            reconciliation_fresh=reconciliation_fresh,
            database_kill_switch_clear=database_kill_switch_clear,
            account_state_certain=account_state_certain,
            broker_connected=broker_connected,
            permit_hash=digest,
        )

    def assert_valid(
        self,
        *,
        request: BrokerOrderRequest,
        order_intent_id: str,
        operation: str,
        now: datetime,
        target_broker_order_id: str | None = None,
        replacement_limit_price: Decimal | None = None,
    ) -> None:
        if now.tzinfo is None or self.valid_until.tzinfo is None:
            raise PermissionError("paper transmission permit timestamps must be timezone-aware")
        if self._digest(self._hash_values()) != self.permit_hash:
            raise PermissionError("paper transmission permit integrity check failed")
        if order_intent_id != self.order_intent_id:
            raise PermissionError("permit order intent ID mismatch")
        if operation != self.operation:
            raise PermissionError("permit operation mismatch")
        if _request_digest(request) != self.request_hash:
            raise PermissionError("permit request digest mismatch")
        if target_broker_order_id != self.target_broker_order_id:
            raise PermissionError("permit target broker order mismatch")
        if replacement_limit_price != self.replacement_limit_price:
            raise PermissionError("permit replacement limit mismatch")
        if now.astimezone(UTC) >= self.valid_until:
            raise PermissionError("paper transmission permit has expired")
        if request.client_order_id != self.client_order_id:
            raise PermissionError("permit client order ID mismatch")
        if request.paper_account != self.paper_account:
            raise PermissionError("permit paper account mismatch")
        gates: tuple[bool, ...]
        if operation == "cancel":
            gates = (self.account_state_certain, self.broker_connected)
        elif operation in {"submit_close", "replace_close"}:
            gates = (
                self.quotes_fresh,
                self.feed_acceptable,
                self.reconciliation_fresh,
                self.account_state_certain,
                self.broker_connected,
            )
        else:
            gates = (
                self.event_revision_current,
                self.quotes_fresh,
                self.feed_acceptable,
                self.reconciliation_fresh,
                self.database_kill_switch_clear,
                self.account_state_certain,
                self.broker_connected,
            )
        if not all(gates):
            raise PermissionError("paper transmission permit contains a failed safety gate")


def _request_digest(request: BrokerOrderRequest) -> str:
    values = {
        "client_order_id": request.client_order_id,
        "paper_account": request.paper_account,
        "action": request.action,
        "quantity": request.quantity,
        "limit_price": str(request.limit_price),
        "time_in_force": request.time_in_force,
        "submitted_at": request.submitted_at.astimezone(UTC).isoformat(),
        "legs": [
            {
                "occ_symbol": leg.occ_symbol,
                "option_type": leg.option_type.value,
                "strike": str(leg.strike),
                "expiration": leg.expiration.astimezone(UTC).isoformat(),
                "multiplier": leg.multiplier,
                "side": leg.side,
                "ratio_quantity": leg.ratio_quantity,
            }
            for leg in request.legs
        ],
    }
    return hashlib.sha256(
        json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def sanitize_http_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if key.lower() in _REDACTED_KEYS else sanitize_http_data(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [sanitize_http_data(item) for item in value]
    return value


def build_mleg_payload(request: BrokerOrderRequest) -> dict[str, object]:
    roots: set[str] = set()
    legs: list[dict[str, str]] = []
    for leg in request.legs:
        parsed = validate_occ_contract(
            leg.occ_symbol,
            option_type=leg.option_type,
            strike=leg.strike,
            expiration=leg.expiration.date(),
        )
        roots.add(parsed.root)
        if request.action == "open_credit":
            position_intent = "sell_to_open" if leg.side == "sell" else "buy_to_open"
        else:
            position_intent = "buy_to_close" if leg.side == "buy" else "sell_to_close"
        legs.append(
            {
                "symbol": leg.occ_symbol,
                "ratio_qty": str(leg.ratio_quantity),
                "side": leg.side,
                "position_intent": position_intent,
            }
        )
    if len(roots) != 1:
        raise ValueError("all Alpaca mleg contracts must share one OCC root")
    signed_limit = -request.limit_price if request.action == "open_credit" else request.limit_price
    return {
        "order_class": "mleg",
        "qty": str(request.quantity),
        "type": "limit",
        "limit_price": str(signed_limit),
        "time_in_force": "day",
        "extended_hours": False,
        "client_order_id": request.client_order_id,
        "legs": legs,
    }


_ORDER_STATES = {
    "new": BrokerOrderState.WORKING,
    "accepted": BrokerOrderState.ACCEPTED,
    "pending_new": BrokerOrderState.ACCEPTED,
    "partially_filled": BrokerOrderState.PARTIALLY_FILLED,
    "filled": BrokerOrderState.FILLED,
    "pending_cancel": BrokerOrderState.CANCEL_PENDING,
    "pending_replace": BrokerOrderState.REPLACE_PENDING,
    "canceled": BrokerOrderState.CANCELED,
    "expired": BrokerOrderState.EXPIRED,
    "replaced": BrokerOrderState.REPLACED,
    "rejected": BrokerOrderState.REJECTED,
    "done_for_day": BrokerOrderState.EXPIRED,
    "accepted_for_bidding": BrokerOrderState.WORKING,
    "held": BrokerOrderState.WORKING,
    "stopped": BrokerOrderState.WORKING,
    "suspended": BrokerOrderState.UNKNOWN,
    "calculated": BrokerOrderState.UNKNOWN,
}


def _decimal(value: object | None) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _timestamp(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_order(payload: dict[str, Any]) -> BrokerOrderSnapshot:
    raw_state = str(payload.get("status", "unknown"))
    return BrokerOrderSnapshot(
        broker_order_id=str(payload["id"]),
        client_order_id=str(payload["client_order_id"]),
        paper_account=str(payload.get("account_id", "")),
        state=_ORDER_STATES.get(raw_state, BrokerOrderState.UNKNOWN),
        requested_quantity=int(Decimal(str(payload.get("qty", "0")))),
        filled_quantity=int(Decimal(str(payload.get("filled_qty", "0")))),
        limit_price=abs(Decimal(str(payload.get("limit_price", "0")))),
        average_net_price=(
            abs(Decimal(str(payload["filled_avg_price"])))
            if payload.get("filled_avg_price") is not None
            else None
        ),
        updated_at=_timestamp(payload.get("updated_at") or payload["submitted_at"]),
        raw_payload=sanitize_http_data(payload),
    )


class AlpacaPaperAdapter:
    name = "alpaca_paper"

    def __init__(self, settings: Settings, *, client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._client = client or httpx.Client(
            base_url=settings.alpaca_base_url,
            headers=self._credential_headers(),
            timeout=httpx.Timeout(10.0),
            follow_redirects=False,
        )
        if client is not None:
            self._client.headers.update(self._credential_headers())
        self._assert_transport_origin()

    def _assert_transport_origin(self) -> None:
        actual = str(self._client.base_url).rstrip("/")
        if actual != self._settings.alpaca_base_url:
            raise PermissionError("HTTP client origin does not match the validated paper endpoint")
        if actual != ALPACA_TRADING_PAPER_URL:
            raise PermissionError("HTTP client origin is not the supported Alpaca paper endpoint")

    def _credential_headers(self) -> dict[str, str]:
        if self._settings.alpaca_api_key is None or self._settings.alpaca_secret_key is None:
            return {}
        return {
            "APCA-API-KEY-ID": self._settings.alpaca_api_key.get_secret_value(),
            "APCA-API-SECRET-KEY": self._settings.alpaca_secret_key.get_secret_value(),
        }

    def _require_read(self) -> None:
        if self._settings.broker_level is BrokerOperationalLevel.DISABLED:
            raise PermissionError("Alpaca adapter is disabled")
        if self._settings.alpaca_base_url != ALPACA_TRADING_PAPER_URL:
            raise PermissionError(
                "this adapter supports only the standard Alpaca paper Trading API"
            )
        if not self._credential_headers():
            raise PermissionError("Alpaca read-only diagnostics require both credential fields")

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, object] | None = None,
        params: dict[str, str | int | float | bool | None] | None = None,
    ) -> Any:
        self._require_read()
        self._assert_transport_origin()
        try:
            response = self._client.request(method, path, json=payload, params=params)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise TemporaryBrokerError("Alpaca paper API is temporarily unavailable") from exc
        if response.status_code == 429 or response.status_code >= 500:
            raise TemporaryBrokerError(f"Alpaca paper API temporary HTTP {response.status_code}")
        if response.status_code == 404:
            raise AlpacaNotFoundError("Alpaca paper API object was not found")
        if response.status_code >= 400:
            raise PermanentBrokerError(
                f"Alpaca paper API rejected request with HTTP {response.status_code}"
            )
        return response.json() if response.content else None

    def _parse_order(self, payload: dict[str, Any]) -> BrokerOrderSnapshot:
        parsed = parse_order(payload)
        configured = str(self._settings.alpaca_account_id or "")
        if parsed.paper_account and parsed.paper_account != configured:
            raise PermissionError("Alpaca order response account ID mismatch")
        return replace(parsed, paper_account=parsed.paper_account or configured)

    def account(self) -> BrokerAccountSnapshot:
        payload = self._request("GET", "/v2/account")
        assert isinstance(payload, dict)
        account_id = str(payload["id"])
        if account_id != self._settings.alpaca_account_id:
            raise PermissionError("Alpaca response account ID does not match configured account")
        return BrokerAccountSnapshot(
            account_id=account_id,
            status=str(payload.get("status", "unknown")),
            options_level=int(payload.get("options_trading_level") or 0),
            buying_power=Decimal(
                str(payload.get("options_buying_power") or payload.get("buying_power") or "0")
            ),
            paper=True,
            observed_at=datetime.now(UTC),
            approved_options_level=int(payload.get("options_approved_level") or 0),
        )

    def health(self) -> BrokerHealth:
        try:
            payload = self._request("GET", "/v2/clock")
        except (PermissionError, BrokerError):
            return BrokerHealth(False, False, datetime.now(UTC), ("paper_api_unavailable",))
        details = ["polling_only"]
        if isinstance(payload, dict):
            details.append(f"market_open:{bool(payload.get('is_open'))}")
            if payload.get("timestamp"):
                details.append(f"clock_timestamp:{payload['timestamp']}")
        return BrokerHealth(True, False, datetime.now(UTC), tuple(details))

    def submit(self, request: BrokerOrderRequest) -> BrokerOrderSnapshot:
        del request
        raise PermissionError("external paper submission requires transmit_paper_order with permit")

    def transmit_paper_order(
        self,
        request: BrokerOrderRequest,
        permit: PaperTransmissionPermit,
        *,
        order_intent_id: str,
    ) -> BrokerOrderSnapshot:
        self._settings.assert_external_paper_order_allowed(
            request.paper_account,
            self._settings.alpaca_base_url,
            risk_reducing=request.action == "close_debit",
        )
        permit.assert_valid(
            request=request,
            order_intent_id=order_intent_id,
            operation="submit_open" if request.action == "open_credit" else "submit_close",
            now=datetime.now(UTC),
        )
        if permit.base_url != self._settings.alpaca_base_url:
            raise PermissionError("permit base URL mismatch")
        account = self.account()
        if account.status != "ACTIVE" or account.options_level < 3:
            raise PermissionError("paper account is not active with spread permission level 3")
        try:
            payload = self._request("POST", "/v2/orders", payload=build_mleg_payload(request))
        except TemporaryBrokerError:
            recovered = self.get_order_by_client_id(request.client_order_id)
            if recovered is None:
                raise
            return recovered
        assert isinstance(payload, dict)
        return self._parse_order(payload)

    def get_order(self, broker_order_id: str) -> BrokerOrderSnapshot:
        payload = self._request("GET", f"/v2/orders/{broker_order_id}", params={"nested": True})
        assert isinstance(payload, dict)
        return self._parse_order(payload)

    def get_order_by_client_id(self, client_order_id: str) -> BrokerOrderSnapshot | None:
        try:
            payload = self._request(
                "GET", "/v2/orders:by_client_order_id", params={"client_order_id": client_order_id}
            )
        except AlpacaNotFoundError:
            return None
        assert isinstance(payload, dict)
        return self._parse_order(payload)

    def replace(self, broker_order_id: str, new_limit_price: Decimal) -> BrokerOrderSnapshot:
        del broker_order_id, new_limit_price
        raise PermissionError("external replacement requires replace_with_permit")

    def replace_with_permit(
        self,
        broker_order_id: str,
        new_limit_price: Decimal,
        *,
        permit: PaperTransmissionPermit,
        request: BrokerOrderRequest,
        order_intent_id: str,
    ) -> BrokerOrderSnapshot:
        self._settings.assert_external_paper_order_allowed(
            request.paper_account,
            self._settings.alpaca_base_url,
            risk_reducing=request.action == "close_debit",
        )
        if permit.base_url != self._settings.alpaca_base_url:
            raise PermissionError("permit base URL mismatch")
        permit.assert_valid(
            request=request,
            order_intent_id=order_intent_id,
            operation="replace_open" if request.action == "open_credit" else "replace_close",
            target_broker_order_id=broker_order_id,
            replacement_limit_price=new_limit_price,
            now=datetime.now(UTC),
        )
        owned = self.get_order(broker_order_id)
        self._assert_owned_order(owned, request)
        if new_limit_price <= 0:
            raise ValueError("replacement limit must be positive")
        signed = -new_limit_price if request.action == "open_credit" else new_limit_price
        payload = self._request(
            "PATCH", f"/v2/orders/{broker_order_id}", payload={"limit_price": str(signed)}
        )
        assert isinstance(payload, dict)
        return self._parse_order(payload)

    def cancel(self, broker_order_id: str) -> BrokerOrderSnapshot:
        del broker_order_id
        raise PermissionError("external cancellation requires cancel_with_permit")

    def cancel_with_permit(
        self,
        broker_order_id: str,
        *,
        permit: PaperTransmissionPermit,
        request: BrokerOrderRequest,
        order_intent_id: str,
    ) -> BrokerOrderSnapshot:
        self._settings.assert_external_paper_order_allowed(
            request.paper_account, self._settings.alpaca_base_url, risk_reducing=True
        )
        if permit.base_url != self._settings.alpaca_base_url:
            raise PermissionError("permit base URL mismatch")
        permit.assert_valid(
            request=request,
            order_intent_id=order_intent_id,
            operation="cancel",
            target_broker_order_id=broker_order_id,
            now=datetime.now(UTC),
        )
        owned = self.get_order(broker_order_id)
        self._assert_owned_order(owned, request)
        self._request("DELETE", f"/v2/orders/{broker_order_id}")
        return self.get_order(broker_order_id)

    @staticmethod
    def _assert_owned_order(observed: BrokerOrderSnapshot, request: BrokerOrderRequest) -> None:
        if observed.client_order_id != request.client_order_id:
            raise PermissionError("target broker order is not owned by the permitted intent")
        if observed.paper_account != request.paper_account:
            raise PermissionError("target broker order account mismatch")
        raw_legs = observed.raw_payload.get("legs")
        if not isinstance(raw_legs, list) or len(raw_legs) != len(request.legs):
            raise PermissionError("target broker order leg ownership cannot be verified")
        observed_legs: set[tuple[str, str]] = set()
        for raw_leg in raw_legs:
            if not isinstance(raw_leg, dict):
                raise PermissionError("target broker order leg ownership cannot be verified")
            symbol = raw_leg.get("symbol")
            side = raw_leg.get("side")
            if not isinstance(symbol, str) or side not in {"buy", "sell"}:
                raise PermissionError("target broker order leg ownership cannot be verified")
            observed_legs.add((symbol, side))
        requested_legs = {(leg.occ_symbol, leg.side) for leg in request.legs}
        if observed_legs != requested_legs:
            raise PermissionError("target broker order legs do not match the permitted intent")
        if observed.state in {
            BrokerOrderState.FILLED,
            BrokerOrderState.CANCELED,
            BrokerOrderState.REJECTED,
            BrokerOrderState.EXPIRED,
        }:
            raise PermissionError("target broker order is already terminal")

    def list_orders(self) -> tuple[BrokerOrderSnapshot, ...]:
        payload = self._request("GET", "/v2/orders", params={"status": "all", "nested": True})
        assert isinstance(payload, list)
        return tuple(self._parse_order(item) for item in payload)

    def list_positions(self) -> tuple[BrokerPositionSnapshot, ...]:
        payload = self._request("GET", "/v2/positions")
        assert isinstance(payload, list)
        result: list[BrokerPositionSnapshot] = []
        for item in payload:
            quantity = int(Decimal(str(item["qty"])))
            result.append(
                BrokerPositionSnapshot(
                    broker_position_id=str(item.get("asset_id") or item["symbol"]),
                    paper_account=str(self._settings.alpaca_account_id or ""),
                    client_order_id=None,
                    legs=((str(item["symbol"]), quantity),),
                    opened_at=datetime.now(UTC),
                    raw_payload=sanitize_http_data(item),
                )
            )
        return tuple(result)

    def activities(self, since: datetime) -> tuple[BrokerActivity, ...]:
        payload: list[dict[str, Any]] = []
        page_token: str | None = None
        seen_tokens: set[str] = set()
        for _ in range(100):
            page = self._request(
                "GET",
                "/v2/account/activities",
                params={
                    "after": since.astimezone(UTC).isoformat(),
                    "direction": "asc",
                    "page_size": 100,
                    "page_token": page_token,
                },
            )
            assert isinstance(page, list)
            payload.extend(page)
            if len(page) < 100:
                break
            next_token = str(page[-1]["id"])
            if next_token in seen_tokens:
                raise PermanentBrokerError("Alpaca activity pagination token repeated")
            seen_tokens.add(next_token)
            page_token = next_token
        else:
            raise PermanentBrokerError("Alpaca activity pagination exceeded the safety limit")
        mapping = {
            "FILL": BrokerActivityType.FILL,
            "OPASN": BrokerActivityType.ASSIGNMENT,
            "OPEXP": BrokerActivityType.EXPIRATION,
            "OPXRC": BrokerActivityType.EXERCISE,
            "OPEXC": BrokerActivityType.EXERCISE,
            "FEE": BrokerActivityType.FEE,
            "PTC": BrokerActivityType.FEE,
        }
        result: list[BrokerActivity] = []
        for item in payload:
            activity_type = mapping.get(
                str(item.get("activity_type")), BrokerActivityType.CORRECTION
            )
            result.append(
                BrokerActivity(
                    activity_id=str(item["id"]),
                    activity_type=activity_type,
                    broker_order_id=(str(item["order_id"]) if item.get("order_id") else None),
                    client_order_id=None,
                    occ_symbol=(str(item["symbol"]) if item.get("symbol") else None),
                    side=(str(item["side"]).lower() if item.get("side") else None),
                    quantity=(int(Decimal(str(item["qty"]))) if item.get("qty") else None),
                    price=_decimal(item.get("price")),
                    fee=abs(_decimal(item.get("net_amount")) or Decimal("0"))
                    if activity_type is BrokerActivityType.FEE
                    else Decimal("0"),
                    occurred_at=_timestamp(item.get("transaction_time") or item.get("date")),
                    raw_payload=sanitize_http_data(item),
                )
            )
        return tuple(result)
