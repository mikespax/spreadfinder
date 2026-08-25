# Implementation status

## Current phase

Phase 4 — autonomous synthetic lifecycle complete; gated external adapter hardening is next.

## Completed

- Verified the audited legacy commit and dirty-file status.
- Recorded and rechecked dirty-file SHA-256 hashes before and after worktree creation.
- Created isolated worktree `/root/src/spreadfinder-paper-v2`.
- Created branch `feature/earnings-paper-v2` from the audited commit.
- Added source-only legacy characterization tests.
- Accepted ADR 0001 and documented the initial threat model.
- Added a locked Python 3.12 package and isolated Compose topology.
- Added exact Decimal credit-spread mathematics with property tests.
- Added normalized execution-ledger tables and two reversible Alembic migrations.
- Added PostgreSQL-backed idempotent durable jobs and lease recovery.
- Added fail-closed runtime settings and paper endpoint/account gates.
- Added immutable confirmed earnings revisions, conflict invalidation, XNYS scheduling,
  early-close/DST handling, immutable snapshots, and provider-neutral data contracts.
- Added versioned `er_credit_hold_v1`, transparent candidate rejection, implied move,
  deterministic cross-side ranking, risk reservation, and immutable signals.
- Added deterministic/adversarial synthetic broker scenarios and durable order/fill events.
- Added accepted-before-timeout recovery, duplicate protection, bounded repricing,
  cancellation races, broker-authoritative reconciliation, and discrepancy kill switches.
- Added exact combined-close and explicit natural-expiration lifecycles, assignment/exercise
  failure handling, position marks, fees, reconstructed P&L, and conservative adjusted P&L.
- Added `hold_with_expiry_safety_v1` plus seven point-in-time counterfactual policies.
- Added point-in-time replay with registered entry windows, quote-path/latency/nonfill
  modeling, three price models, and explicit non-backtest limitations.
- Resolved independent review findings for wrong-direction/unequal exposure, regressed
  order events, fill-side contradictions, stale recovered orders, mark lookahead, and
  incomplete counterfactual sampling.

## Commit hashes

- Base: `654a342eb1aebc2feff285e5c69d2072edbb86dd`
- Phase 0: `206a1e67ef10d4ced9adef49678e703a65651e46`
- Phase 1: `10e56817cc9a3033a6ba0794861f741acf280612`
- Phase 2: `1ca20af`
- Phase 3: `1c0ee9a`
- Phase 4: recorded after this coherent commit.

## Verification commands

```bash
python3 -m unittest discover -s v2/tests/legacy -v
cd v2 && make format-check lint typecheck test test-safety
SPREADFINDER_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/spreadfinder make test-integration
SPREADFINDER_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55432/spreadfinder make e2e-synthetic
git -C /options status --short
sha256sum /options/static/styles.css /options/watchlist.csv
```

## Known failures

- The legacy virtual environment is broken and is intentionally not repaired.
- No external earnings feed is eligible or tested.
- No external broker account or entitlement is tested.
- External paper adapter remains disabled and is not yet accepted for a canary.

## External blockers

- Confirmed automated earnings provider subscription/credentials.
- Owner-created Alpaca paper account, options approval, account allowlist, and keys.
- Explicit external paper-canary authorization. External paper transmission remains disabled.

## Decisions that must not be silently revisited

- Live execution is prohibited; no live endpoint or mode may be added.
- `/options` and its dirty files remain untouched.
- PostgreSQL is the v2 source of truth; no other application's database is reused.
- Estimated, conflicting, unknown, stale, superseded, and during-market events are ineligible.
- LLMs and opaque legacy scores cannot control trading decisions.
- Strategy/risk/management versions are immutable after use.

## Next exact action

Finish the Alpaca paper adapter hardening against the independent broker-contract
review, keep it disabled, then implement reports, private dashboard, service loops,
Compose smoke test, backup/restore, and private deployment.
