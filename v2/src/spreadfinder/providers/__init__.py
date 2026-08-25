"""Provider-neutral data contracts."""

from spreadfinder.providers.earnings import (
    EarningsEligibility,
    EarningsEventData,
    EarningsProvider,
    FixtureEarningsProvider,
    ManualConfirmedEarningsProvider,
    ManualEarningsRecord,
    evaluate_earnings_eligibility,
)
from spreadfinder.providers.market import (
    DataQualityAssessment,
    EntitlementClassification,
    MarketDataProvider,
    MarketSnapshotData,
    MarketStatus,
    OptionSnapshot,
    UnderlyingQuote,
    evaluate_market_snapshot,
)

__all__ = [
    "DataQualityAssessment",
    "EarningsEligibility",
    "EarningsEventData",
    "EarningsProvider",
    "EntitlementClassification",
    "FixtureEarningsProvider",
    "ManualConfirmedEarningsProvider",
    "ManualEarningsRecord",
    "MarketDataProvider",
    "MarketSnapshotData",
    "MarketStatus",
    "OptionSnapshot",
    "UnderlyingQuote",
    "evaluate_earnings_eligibility",
    "evaluate_market_snapshot",
]
