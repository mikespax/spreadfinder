# ADR 0001: Isolated paper-only Spreadfinder v2

- Status: accepted
- Date: 2026-08-25
- Base commit: `654a342eb1aebc2feff285e5c69d2072edbb86dd`

## Context

The legacy Flask application combines research, mutable SQLite state, external
analysis, and process-local scheduling. Its working checkout contains owner
changes that must not be disturbed. It has no broker lifecycle and its future
earnings source is not an eligible confirmed execution trigger.

## Decision

Build v2 under `v2/` in an isolated Git worktree. V2 is a separate Python 3.12
package and import graph. PostgreSQL is the source of truth, monetary values use
`Decimal`, persisted timestamps use UTC, and US market scheduling uses
`America/New_York`.

Only `simulated` and `paper` execution modes exist. External paper transmission
requires all of: an explicitly allowlisted paper URL, an allowlisted account,
adapter level `paper_order_enabled`, `ALLOW_EXTERNAL_PAPER_ORDERS=true`, a clear
database kill switch, and fresh reconciliation. No live URL or live mode is
represented in the domain.

The system uses PostgreSQL-backed jobs with unique idempotency keys and leased
row claims. LLMs, legacy max-pain, safety, sentiment, and opaque composite scores
are excluded from selection and execution.

## Consequences

- Legacy behavior is read only and may be characterized without importing it.
- External services are represented through typed contracts and offline fixtures.
- Paper broker payloads are disabled by default even when credentials exist.
- Strategy, risk, management, and data contracts are immutable versioned records.
- Deployment remains private and does not take over existing domains or routes.
