# Historical replay

`spreadfinder.replay` applies the same confirmed point-in-time event,
market-calendar expiration, data-quality, candidate, and deterministic ranking
logic used by the paper experiment.

The engine refuses symbol mismatches; decisions outside the registered AMC/BMO
entry window; event revisions, snapshots, or provider responses observed after
the decision; and settlement observations before the selected expiration close.
It records dataset provider/version, universe scope, corporate-action resolution,
adjusted-contract support, quote-path observations, unfilled attempts, and missing
expiration data.

Three pre-registered price models are produced:

1. midpoint research;
2. conservative displayed executable;
3. conservative displayed less adverse slippage.

Each modeled fill requires a contemporaneous executable-credit observation after
the configured latency, within the order deadline, with sufficient strategy-unit
size. Price-specific credit, return-on-risk, and maximum-loss filters are re-run.
Each filled result constructs both legs and calculates actual vertical expiration
payoff, multiplier, fees, and costs. A result is not labeled a spread backtest when
the quote path, contemporaneous two-leg quotes, timed expiration data,
corporate-action resolution, or adjusted-contract support are missing.

No historical options dataset is bundled. A meaningful study remains blocked
on a licensed point-in-time options dataset with bid, ask, quote timestamp,
open interest, Greeks, contract adjustments, and survivorship documentation.
Future optimization must pre-register configurations, retain nonfills and all
attempts, split training/validation/untouched test periods, and report costs,
confidence intervals, drawdown, and regimes.
