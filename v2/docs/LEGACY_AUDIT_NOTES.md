# Legacy audit notes

## Preserved baseline

- Checkout: `/options`
- Commit: `654a342eb1aebc2feff285e5c69d2072edbb86dd`
- Owner-modified files: `static/styles.css`, `watchlist.csv`
- Pre-worktree SHA-256:
  - `static/styles.css`: `d8df20095969a46a4d4683c53baff97ecf54000d5f27ba8d068587c873d38817`
  - `watchlist.csv`: `b22a8d4180c74dfd2e83b53c7f73720f793c8c49ed3f8dbb7d0b6861438343dd`

The v2 worktree was created from the committed base, not from the dirty legacy
working tree. Nothing under `/options` is a v2 deployment dependency.

## Characterized unsafe behavior

The Phase 0 tests intentionally preserve evidence that the legacy code:

- Uses MarketData future `reportDate` plus broad `reportTime` without an explicit
  confirmation classification.
- Calls max-pain with one mixed chain as both puts and calls and uses reversed
  payoff directions.
- Uses a normal-distance POP proxy and a full-win/full-loss EV expression.
- Evaluates backtest success only as whether the short option expires OTM.
- Starts a process-local scheduler and tears it down on application-context
  teardown, while duplicating important jobs.
- Has no durable broker order/fill/position lifecycle.

These are characterization tests, not desired v2 behavior. V2 does not import the
legacy Flask application.
