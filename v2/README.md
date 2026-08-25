# Spreadfinder v2

Spreadfinder v2 is an autonomous **paper-research-only** system for testing
defined-risk options credit spreads around confirmed earnings releases.

> PAPER RESEARCH ONLY — NO LIVE TRADING

The system rejects live-like execution modes and unknown broker URLs. External
paper orders are disabled by default and require independent configuration,
account allowlisting, reconciliation, and kill-switch gates.

## Local developer commands

```bash
make sync
make format-check
make lint
make typecheck
make test
make test-safety
make compose-validate
```

See `docs/IMPLEMENTATION_STATUS.md` for the current phase and exact continuation
point. Architecture, strategy, risk, provenance, broker, replay, security, and
operations documents live in `docs/`.
