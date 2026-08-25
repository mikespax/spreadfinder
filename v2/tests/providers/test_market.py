import hashlib
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from spreadfinder.db.enums import FeedType, OptionType
from spreadfinder.providers.market import (
    EntitlementClassification,
    FixtureMarketDataProvider,
    MarketSnapshotData,
    MarketStatus,
    OptionSnapshot,
    UnderlyingQuote,
    evaluate_market_snapshot,
)

NOW = datetime(2026, 10, 28, 19, 40, tzinfo=UTC)


def option(
    occ_symbol: str = "ACME261030P00095000",
    *,
    quote_at: datetime | None = NOW,
    bid: Decimal | None = Decimal("0.20"),
    ask: Decimal | None = Decimal("0.25"),
    delta: Decimal | None = Decimal("-0.05"),
    multiplier: int | None = 100,
    open_interest: int | None = 300,
    flags: tuple[str, ...] = (),
) -> OptionSnapshot:
    return OptionSnapshot(
        occ_symbol=occ_symbol,
        underlying="ACME",
        option_type=OptionType.PUT,
        strike=Decimal("95"),
        expiration=date(2026, 10, 30),
        multiplier=multiplier,
        bid=bid,
        ask=ask,
        bid_size=10,
        ask_size=12,
        last=Decimal("0.22"),
        volume=500,
        open_interest=open_interest,
        implied_volatility=Decimal("0.70"),
        delta=delta,
        gamma=Decimal("0.01"),
        theta=Decimal("-0.03"),
        vega=Decimal("0.02"),
        quote_at=quote_at,
        trade_at=quote_at,
        greeks_at=quote_at,
        source_feed="fixture",
        corporate_action_flags=flags,
    )


def snapshot(
    *,
    feed: FeedType = FeedType.FIXTURE,
    entitlement: EntitlementClassification = EntitlementClassification.FIXTURE,
    market_status: MarketStatus = MarketStatus.OPEN,
    underlying_quote_at: datetime = NOW,
    options: tuple[OptionSnapshot, ...] | None = None,
) -> MarketSnapshotData:
    return MarketSnapshotData(
        symbol="ACME",
        snapshot_at=NOW,
        provider_response_at=NOW,
        source="fixture",
        feed_type=feed,
        entitlement=entitlement,
        maximum_known_delay_seconds=0,
        market_status=market_status,
        underlying=UnderlyingQuote(
            symbol="ACME",
            bid=Decimal("99.99"),
            ask=Decimal("100.01"),
            last=Decimal("100"),
            bid_size=100,
            ask_size=100,
            quote_at=underlying_quote_at,
            source="fixture",
        ),
        options=options if options is not None else (option(),),
        raw_response_hash=hashlib.sha256(b"fixture").hexdigest(),
    )


def test_fixture_provider_refuses_lookahead_and_lists_only_observed_expirations() -> None:
    data = snapshot()
    provider = FixtureMarketDataProvider({("ACME", date(2026, 10, 30)): data})
    assert provider.supported_expirations("acme", as_of=NOW) == (date(2026, 10, 30),)
    assert provider.get_snapshot("ACME", date(2026, 10, 30), as_of=NOW) is data
    with pytest.raises(LookupError, match="after the requested point"):
        provider.get_snapshot("ACME", date(2026, 10, 30), as_of=NOW - timedelta(seconds=1))


def test_fresh_fixture_snapshot_is_acceptable() -> None:
    result = evaluate_market_snapshot(snapshot(), as_of=NOW, maximum_quote_age_seconds=10)

    assert result.acceptable
    assert result.flags == ()
    assert result.underlying_age_seconds == 0


def test_delayed_and_unverified_data_are_explicitly_rejected() -> None:
    result = evaluate_market_snapshot(
        snapshot(feed=FeedType.DELAYED, entitlement=EntitlementClassification.UNVERIFIED),
        as_of=NOW,
        maximum_quote_age_seconds=10,
    )

    assert not result.acceptable
    assert "feed_delayed_not_allowed" in result.flags
    assert "entitlement_unverified_not_acceptable" in result.flags


def test_staleness_is_evaluated_from_observation_timestamps() -> None:
    old = NOW - timedelta(seconds=11)
    result = evaluate_market_snapshot(
        snapshot(underlying_quote_at=old, options=(option(quote_at=old),)),
        as_of=NOW,
        maximum_quote_age_seconds=10,
    )

    assert "underlying_quote_stale" in result.flags
    assert "ACME261030P00095000:quote_stale" in result.flags
    assert result.maximum_option_quote_age_seconds == 11


def test_stale_greeks_and_future_quote_are_rejected() -> None:
    stale = NOW - timedelta(seconds=11)
    future = NOW + timedelta(seconds=1)
    stale_option = replace(option(quote_at=future), greeks_at=stale)

    result = evaluate_market_snapshot(
        snapshot(options=(stale_option,)), as_of=NOW, maximum_quote_age_seconds=10
    )

    assert "ACME261030P00095000:quote_timestamp_in_future" in result.flags
    assert "ACME261030P00095000:greeks_stale" in result.flags


def test_missing_required_contract_data_is_rejected_not_invented() -> None:
    result = evaluate_market_snapshot(
        snapshot(options=(option(delta=None, multiplier=None, open_interest=None),)),
        as_of=NOW,
        maximum_quote_age_seconds=10,
    )

    assert "ACME261030P00095000:delta_missing" in result.flags
    assert "ACME261030P00095000:multiplier_missing" in result.flags
    assert "ACME261030P00095000:open_interest_missing" in result.flags


def test_invalid_quotes_and_corporate_actions_are_reported() -> None:
    result = evaluate_market_snapshot(
        snapshot(
            options=(
                option(
                    bid=Decimal("0.30"),
                    ask=Decimal("0.20"),
                    flags=("pending_split",),
                ),
            )
        ),
        as_of=NOW,
        maximum_quote_age_seconds=10,
    )

    assert "ACME261030P00095000:bid_above_ask" in result.flags
    assert "ACME261030P00095000:corporate_action_unresolved" in result.flags


def test_provider_records_are_immutable() -> None:
    record = snapshot()

    with pytest.raises(FrozenInstanceError):
        record.symbol = "CHANGED"  # type: ignore[misc]


def test_snapshot_rejects_mismatched_underlyings() -> None:
    wrong = replace(option(), underlying="OTHER")

    with pytest.raises(ValueError, match="share the snapshot underlying"):
        snapshot(options=(wrong,))


def test_utc_normalization_is_required() -> None:
    with pytest.raises(ValueError, match="quote_at must be timezone-aware"):
        snapshot(underlying_quote_at=datetime(2026, 10, 28, 19, 40))
