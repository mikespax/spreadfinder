# Security and threat model

## Permanent boundary

Spreadfinder v2 is paper research software. Live-money execution is prohibited.
The application recognizes only `simulated` and `paper`; a live-like value is a
startup error. There is no dashboard control or endpoint that changes execution
mode.

## Primary threats and controls

| Threat | Control |
| --- | --- |
| Live or unknown broker URL | Exact paper URL allowlist validated at startup and again before submission |
| Credentials mistaken for authority | Separate adapter level, external-order boolean, account allowlist, and database kill switch |
| Duplicate order after retry/crash | Durable idempotency key, client order ID, broker lookup before retry, unique database constraints |
| Naked short option | Same-order two-leg vertical validation; no single-leg entry path |
| Stale or estimated event | Immutable event revisions and eligibility gate; revalidation immediately before order intent/submission |
| Stale/indicative market data | Timestamp, feed, entitlement, and strategy policy validation |
| Broker/internal divergence | Broker-authoritative reconciliation and automatic kill switch |
| Secret disclosure | Environment-only secrets, redaction, no query-string tokens, fixture-only tests, repository secret scan |
| Public exposure | API binds to localhost by default; no Nginx/domain change in the initial deployment |
| Cross-application data access | Dedicated Compose project, PostgreSQL database, user, network, and volume |
| Destructive administration | Explicit confirmation, append-only audit record, and documented recovery path |

## Trust boundaries

Untrusted inputs include provider payloads, broker responses, timestamps, option
symbols, operator-supplied manual events, HTTP requests, and environment values.
Broker state is authoritative only for broker orders and positions; it is not
authoritative for strategy eligibility. Database strategy and signal records are
immutable after use.

## Secrets

`.env.example` contains placeholders only. Real environment files are ignored.
Authorization headers, account identifiers in logs, and sensitive query values
are redacted. Secret values must never be passed in URLs.

The committed `.env.example` has placeholders only. `scripts/generate-deployment-env.sh`
creates a mode-0600 file with independent random database and dashboard secrets and refuses
to overwrite an existing file. Docker log rotation is bounded to five 10 MiB files per
service. Application containers run as UID/GID 10001, read-only, with all capabilities
dropped and `no-new-privileges`.

Backups are PostgreSQL custom-format dumps stored under an explicit mode-0700 protected
directory with mode-0600 files and SHA-256 sidecars. No backup is advertised as healthy
until the dump is nonempty. `scripts/restore-test.sh` restores only into the fixed isolated
database `spreadfinder_restore_test`; it never targets the source-of-truth database.

## Clearing safety state

A reconciliation kill switch cannot be cleared merely through the dashboard. A
successful documented reconciliation run must identify the actor, reason, and
evidence before clearance.
