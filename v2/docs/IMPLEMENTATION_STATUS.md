# Implementation status

## Current phase

Phase 6 — complete and privately deployed. Phase 7 is prepared but remains
owner-gated and unexecuted.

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
- Added a direct typed Alpaca paper Trading API adapter with disabled, read-only, and
  explicitly gated paper-order levels; no external request or order was transmitted.
- Added a fixed paper-origin allowlist, account allowlist, permit-bound multi-leg request
  construction, ownership checks for replace/cancel, timeout recovery by client order ID,
  polling reconciliation, activity pagination, sanitized fixtures, and diagnostics.
- Resolved independent broker review findings for injected live origins, replayable or
  mutable permits, compact OCC symbols, missing client IDs, contract-level positions,
  rare states, account approval levels, fee activity, and risk-reducing cancellation.
- Added broker-neutral scheduler, worker, reconciler, and reporter roles using durable
  PostgreSQL jobs, structured JSON logs, service health, immutable report runs, and an
  explicit fail-closed result when no eligible market-data or broker adapter is configured.
- Added the authenticated read-only dashboard, health/readiness probes, private metrics,
  event/candidate/order/position/kill-switch ledgers, daily operations reports, and weekly
  experiment/counterfactual reports.
- Added a production-code synthetic acceptance scenario covering an XNYS early close,
  confirmed AMC event, both spread sides, rejected candidates, delayed fill, worker restart,
  reconciliation, marks, expiry safety, costs/P&L, reports, and idempotent rerun.
- Added Compose isolation, explicit migrations, nonroot/read-only application containers,
  loopback publishing, bounded logs, disk health, protected backup, isolated restore test,
  rollback documentation, and a self-cleaning smoke project.
- Accepted ADR 0003: external broker selection remains open; Robinhood requires a later
  official, read-only capability audit. No Robinhood implementation was started.
- Deployed the dedicated Compose project on the VPS with API at `127.0.0.1:8766`,
  unpublished PostgreSQL, an active deployment kill switch, an active global database
  kill switch, disabled external broker, empty paper-account allowlist, and no credentials.
- Resolved the independent Phase 6 review: bounded reconstructable telemetry, freshness/dead
  service detection, exact report cohorts, optional broker configuration passthrough, separate
  database roles, fail-closed synthetic acceptance, and auditable restore cleanup.
- Split the deployed database runtime to `spreadfinder_app`, verified it is not a superuser and
  cannot create databases or roles, and retained the bootstrap role only for explicit tools.
- Verified the production backup checksum and restored 25 tables into the isolated
  `spreadfinder_restore_test` database. The test database was removed after verification,
  requested/completed actions were audited, and protected backup files remain mode 0600.

## Commit hashes

- Base: `654a342eb1aebc2feff285e5c69d2072edbb86dd`
- Phase 0: `206a1e67ef10d4ced9adef49678e703a65651e46`
- Phase 1: `10e56817cc9a3033a6ba0794861f741acf280612`
- Phase 2: `1ca20af`
- Phase 3: `1c0ee9a`
- Phase 4: `b3735876d5cb0e70ff59ba981eef9f5982fa03c1`
- Phase 5: `2c444ed19a3e14dd322ec509d0565029ecdb6d31`
- Dashboard and reports: `2ee6bde`
- Phase 6 runtime/deployment: `cee5c22d43277726860358e8ed037ecadcb0e4c9`
- Fail-closed deployment initialization: `bbb0d9a4954e8a77c54ff3e99e2dc4815ab66d8b`
- Healthy private deployment configuration: `29eeb9a6276de9a11e558ad0fdf1f91e79bac2d5`
- Deployment and broker-selection handoff: `2cb2dfccfbdfce69c31803d50ec853840c7dad4c`
- Operational health/report hardening: `b70eab6c6f86221ce60a7c867420c3cfeccb783c`,
  `b33550f302581ed9c995dce4f13354d7d78b1783`
- Database-role and restore hardening: `40bd714abddcf828dc4a3b1fe63e477048fbe4b4`
- Fail-closed synthetic acceptance and restore portability:
  `e7599b068507427e9a255acf35a1b2c1d53d0674`

## Verification commands

```bash
python3 -m unittest discover -s v2/tests/legacy -v
cd v2 && make format-check lint typecheck test test-safety
SPREADFINDER_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55433/spreadfinder_test make test-integration
SPREADFINDER_TEST_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:55433/spreadfinder_test make e2e-synthetic
make compose-validate
make smoke
git -C /options status --short
sha256sum /options/static/styles.css /options/watchlist.csv
```

## Known failures

- The legacy virtual environment is broken and is intentionally not repaired.
- No external earnings feed is eligible or tested.
- No external broker account or entitlement is tested.
- The Alpaca adapter is fixture-tested and disabled by default; read-only diagnostics,
  market-data entitlement, polling behavior, and paper fills remain externally unverified.
- Alpaca broker streaming is not implemented; the initial adapter uses bounded polling.
- The ordinary suite has one non-failing upstream Starlette/httpx TestClient deprecation warning.
- Confidence intervals and market-regime labels require a larger frozen paper dataset.
- Host root usage is 79% after the hardened Compose build; monitoring warns at 85%.
- The deployed experiment contains no real events, signals, orders, fills, or positions;
  it cannot run the paper experiment until eligible external event and market data exist.

## External blockers

- Confirmed automated earnings provider subscription/credentials.
- Owner-created Alpaca paper account, options approval, account allowlist, and keys.
- Explicit external paper-canary authorization. External paper transmission remains disabled.
- Official Robinhood capability evidence; unofficial or reverse-engineered APIs are prohibited.

## Decisions that must not be silently revisited

- Live execution is prohibited; no live endpoint or mode may be added.
- `/options` and its dirty files remain untouched.
- PostgreSQL is the v2 source of truth; no other application's database is reused.
- Estimated, conflicting, unknown, stale, superseded, and during-market events are ineligible.
- LLMs and opaque legacy scores cannot control trading decisions.
- Strategy/risk/management versions are immutable after use.
- External broker choice remains open; adapter-specific concepts must not enter core ledgers,
  risk, reconciliation, P&L, durable jobs, or reporting.

## Next exact action

Keep Phase 7 disabled. The next implementation task is a read-only external capability
audit: compare official Alpaca and Robinhood paper/options automation contracts and a
licensed confirmed-earnings plus real-time options feed. Do not use credentials or private
endpoints. Select an adapter only after official paper, multi-leg, activity, entitlement,
and Hungary-access facts are verified.
