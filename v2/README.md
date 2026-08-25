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
make test-integration
make e2e-synthetic
make compose-validate
make smoke
```

Integration and E2E targets require an explicit disposable
`SPREADFINDER_TEST_DATABASE_URL`. Ordinary tests are offline and use fixtures.

## Private deployment

The deployment is one image with `api`, `scheduler`, `worker`, `reconciler`, and
`reporter` roles plus a dedicated PostgreSQL volume. PostgreSQL has no host port;
the API host port defaults to `127.0.0.1:8766`. External paper orders and the
Alpaca adapter remain disabled in the generated deployment configuration.

```bash
scripts/generate-deployment-env.sh .env
docker compose --env-file .env -p spreadfinder-paper-v2 build
docker compose --env-file .env -p spreadfinder-paper-v2 run --rm migrate
docker compose --env-file .env -p spreadfinder-paper-v2 run --rm api initialize-safety-state
docker compose --env-file .env -p spreadfinder-paper-v2 up -d
```

Do not print or commit `.env`. Access the dashboard by sending the bearer token
from that protected file over a localhost SSH tunnel or a separately authenticated
private proxy. There is no live-trading mode or live endpoint.

See `docs/IMPLEMENTATION_STATUS.md` for the current phase and exact continuation
point. Architecture, strategy, risk, provenance, broker, replay, security, and
operations documents live in `docs/`.
