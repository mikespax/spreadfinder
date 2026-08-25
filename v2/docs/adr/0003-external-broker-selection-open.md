# ADR 0003: External broker selection remains open

- Status: Accepted
- Date: 2026-08-25

## Decision

All strategy, risk, order intent, broker event, fill, position, reconciliation, P&L,
reporting, and durable-job behavior remains behind provider-neutral contracts. The
Alpaca paper adapter is optional, disabled by default, and isolated under
`spreadfinder.brokers.alpaca`; it is not the product architecture or final broker choice.

External broker selection remains open. Robinhood is also under consideration because
the owner already has a long-standing Robinhood account and may prefer to avoid additional
data costs. Robinhood capabilities must be independently verified before implementation.

No Robinhood integration will be started in this implementation run. A subsequent
read-only capability audit must verify an official supported API, paper-trading support,
multi-leg option combinations, account/geographic restrictions, market-data entitlements,
order/fill/position/activity interfaces, authentication terms, and automation permission.
Absence of an official paper and multi-leg contract is a stop condition, not permission to
use private or reverse-engineered endpoints.

## Consequences

Replacing Alpaca should require a new adapter, parsers, sanitized fixtures, state mappings,
contract tests, and owner configuration. It must not require changes to domain models,
risk policy, signal selection, P&L, reporting, durable jobs, or reconciliation semantics.
Synthetic acceptance remains the required broker-independent reference implementation.
