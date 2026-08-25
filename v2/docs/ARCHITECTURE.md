# Architecture

Spreadfinder v2 is one Python image with separate `api`, `scheduler`, `worker`,
`reconciler`, and `reporter` commands. PostgreSQL is the only order-critical
coordination and source-of-truth system; Redis and process-local schedulers are
not used.

```text
event revision -> durable scan job -> immutable market snapshot
                                      -> candidates and rejection ledger
                                      -> immutable selected signal
                                      -> risk gate -> order intent
                                      -> broker event/fill ledger -> position
                                      -> marks/expiry safety -> P&L/reports
```

Schedulers insert unique durable jobs. Workers claim due rows using
`FOR UPDATE SKIP LOCKED`, leases, attempts, retry times, and terminal failure.
Signal, intent, broker event, fill, and logical-position constraints prevent
duplicates after retries or crashes.

The broker port has synthetic and Alpaca paper implementations. The Alpaca
implementation is disabled by default and every external transmission rechecks
URL, mode, adapter level, boolean authorization, account allowlist, reconciliation,
event revision, quote, risk, and kill-switch state.

The FastAPI interface is server-rendered and binds to localhost by default. The
Compose database has no host port. Deployment does not alter legacy Nginx routes.

## Runtime roles

- `scheduler` computes XNYS-aware scan/revalidation times and inserts uniquely keyed jobs.
- `worker` claims bounded batches with transactional leases. With no eligible market-data
  adapter, a scan becomes an explicit terminal failure and can never create a signal.
- `reconciler` records a degraded, no-request result while the broker is disabled. It does
  not silently infer broker state.
- `reporter` records process and disk health and generates immutable report runs.
- `api` is a read-only private operations and experiment surface.

The internal database network is isolated. Application processes also receive a distinct
egress network so a future explicitly configured read-only provider can work without
publishing PostgreSQL. The only published socket is the API on host loopback.
