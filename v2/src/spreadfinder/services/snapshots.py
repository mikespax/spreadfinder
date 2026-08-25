"""Persistence for immutable provider-neutral market snapshots."""

from __future__ import annotations

from datetime import UTC, datetime, time

from sqlalchemy.orm import Session

from spreadfinder.db.models import MarketSnapshot, OptionLegSnapshot
from spreadfinder.providers.market import MarketSnapshotData, evaluate_market_snapshot


def persist_market_snapshot(
    session: Session,
    data: MarketSnapshotData,
    *,
    as_of: datetime,
    maximum_quote_age_seconds: int,
) -> MarketSnapshot:
    assessment = evaluate_market_snapshot(
        data, as_of=as_of, maximum_quote_age_seconds=maximum_quote_age_seconds
    )
    expirations = sorted({option.expiration for option in data.options})
    expiration = (
        datetime.combine(expirations[0], time(), tzinfo=UTC) if len(expirations) == 1 else None
    )
    snapshot = MarketSnapshot(
        symbol=data.symbol,
        snapshot_at=data.snapshot_at,
        provider_response_at=data.provider_response_at,
        source=data.source,
        feed_type=data.feed_type,
        entitlement=data.entitlement.value,
        known_delay_seconds=data.maximum_known_delay_seconds,
        stock_bid=data.underlying.bid,
        stock_ask=data.underlying.ask,
        stock_last=data.underlying.last,
        stock_bid_size=data.underlying.bid_size,
        stock_ask_size=data.underlying.ask_size,
        stock_quote_at=data.underlying.quote_at,
        option_expiration=expiration,
        raw_response_hash=data.raw_response_hash,
        staleness_seconds=max(
            assessment.underlying_age_seconds,
            assessment.maximum_option_quote_age_seconds or 0,
        ),
        market_status=data.market_status.value,
        data_quality_flags=list(assessment.flags),
    )
    session.add(snapshot)
    session.flush()
    for option in data.options:
        session.add(
            OptionLegSnapshot(
                snapshot_id=snapshot.id,
                occ_symbol=option.occ_symbol,
                underlying=option.underlying,
                option_type=option.option_type,
                strike=option.strike,
                expiration=datetime.combine(option.expiration, time(), tzinfo=UTC),
                multiplier=option.multiplier,
                bid=option.bid,
                ask=option.ask,
                bid_size=option.bid_size,
                ask_size=option.ask_size,
                last=option.last,
                volume=option.volume,
                open_interest=option.open_interest,
                implied_volatility=option.implied_volatility,
                delta=option.delta,
                gamma=option.gamma,
                theta=option.theta,
                vega=option.vega,
                quote_at=option.quote_at,
                trade_at=option.trade_at,
                greeks_at=option.greeks_at,
                source_feed=option.source_feed,
                broker_supported=option.broker_supported,
                corporate_action_flags=list(option.corporate_action_flags),
            )
        )
    session.flush()
    return snapshot
