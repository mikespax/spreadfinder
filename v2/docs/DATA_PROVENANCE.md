# Data provenance

Every earnings revision, market snapshot, option leg, candidate, and signal keeps
source identity, observation/quote time, raw-content hash, entitlement/feed
classification, data-quality flags, and the strategy/data-contract version.

## Earnings

Provider changes insert a new revision and supersede the old revision; records
are never overwritten. Manual confirmed fixtures require symbol, event time or
session, confirmation class, evidence, source reference, supplier identity, and
creation time. Manual data is a lifecycle test input, not an automated production
calendar.

MarketData.app future earnings are estimates and cannot be promoted to confirmed.
The real-provider scaffold therefore remains disabled until a defensible source
with confirmation semantics is configured.

## Market data

Adapters explicitly declare real-time, delayed, indicative, historical, fixture,
or unknown feed state; entitlement; quote/provider timestamps; and known maximum
delay. Configured credentials are not evidence of entitlement.

Option snapshots retain OCC symbol, right, strike, expiration, multiplier,
bid/ask/sizes, last, volume, OI, IV, Greeks, quote/trade/Greeks timestamps, and
feed. Invalid, partial, stale, indicative, or delayed inputs remain in the
rejection ledger but cannot create an external paper order under v1.

## No-lookahead rule

Replay can use only event revisions and quotes observed at or before the simulated
decision time. Later event corrections and future marks cannot alter an earlier
signal. Missing point-in-time legs make the replay interval ineligible.
