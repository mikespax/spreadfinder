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
