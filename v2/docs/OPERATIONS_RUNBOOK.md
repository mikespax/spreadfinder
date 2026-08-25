# Operations runbook

## Boundary

This deployment is private paper research. It must remain bound to host loopback,
must not replace legacy Nginx routing, and must not be given a live broker URL.
All commands below run from `/root/src/spreadfinder-paper-v2/v2`.

## First deployment

```bash
scripts/generate-deployment-env.sh .env
make compose-validate
docker compose --env-file .env -p spreadfinder-paper-v2 build
docker compose --env-file .env -p spreadfinder-paper-v2 up -d db
docker compose --env-file .env -p spreadfinder-paper-v2 run --rm migrate
docker compose --env-file .env -p spreadfinder-paper-v2 run --rm api initialize-safety-state
docker compose --env-file .env -p spreadfinder-paper-v2 up -d
docker compose --env-file .env -p spreadfinder-paper-v2 ps
curl --fail http://127.0.0.1:8766/readyz
```

The protected bearer token is read from `.env` by the owner or private proxy; do not put
it in shell history, URLs, screenshots, or reports. PostgreSQL has no published port.

## Start, stop, and status

```bash
docker compose --env-file .env -p spreadfinder-paper-v2 start
docker compose --env-file .env -p spreadfinder-paper-v2 stop
docker compose --env-file .env -p spreadfinder-paper-v2 ps
docker compose --env-file .env -p spreadfinder-paper-v2 logs --since=30m
```

`stop` preserves the database volume. Never use `down --volumes` on the deployed project.

## Upgrade and rollback

Before upgrade, run the complete verification suite and take a backup. Build the exact
commit, run migrations explicitly, then replace application processes:

```bash
scripts/backup.sh
docker compose --env-file .env -p spreadfinder-paper-v2 build
docker compose --env-file .env -p spreadfinder-paper-v2 run --rm migrate
docker compose --env-file .env -p spreadfinder-paper-v2 up -d --no-deps api scheduler worker reconciler reporter
curl --fail http://127.0.0.1:8766/readyz
```

For code rollback, check out the previously verified commit in this isolated worktree,
rebuild, and replace application containers. Do not downgrade a database migration until
its Alembic downgrade was tested against a restored copy. If a migration is not safely
reversible, keep the database at the newer schema and roll forward.

## Backup and restore verification

```bash
scripts/backup.sh
SPREADFINDER_ENV_FILE=.env scripts/restore-test.sh /absolute/path/to/spreadfinder-TIMESTAMP.dump
```

Backups default to `/root/backups/spreadfinder-paper-v2`. The restore test destroys and
recreates only `spreadfinder_restore_test`. A successful backup writes a database health
record used for backup-age reporting.

## Monitoring and recovery

- `/healthz` proves the API process is alive; `/readyz` also checks PostgreSQL.
- The private dashboard and `/metrics` show queue depth, failures, reconciliation age,
  provider/service health, kill switches, open risk, disk status, and backup age.
- `reporter` records disk percentage every minute; `scripts/disk-check.sh` is the host-side
  alert-compatible probe and exits nonzero at the threshold (85% by default).
- Repeated provider failures, unknown broker state, or reconciliation discrepancy must
  leave entries blocked. Never clear the database kill switch without a documented clean
  reconciliation result.
- If an entry order cannot be confirmed canceled, leave the kill switch active and run
  reconciliation continuously. Do not submit a replacement until terminal state is proven.

### Operational telemetry retention and freshness

- Repetitive service heartbeats are coalesced into five-minute observations. Status
  transitions create new rows, and repeated degraded observations retain a failure count.
- The scheduler removes only completed health-probe jobs older than seven days, routine
  healthy/disabled service observations older than 30 days, and disabled-broker skip runs
  older than 30 days. Failed jobs, degraded health, provider-specific health, broker
  events, real reconciliation runs, and audit records are never pruned by this policy.
- Scheduler and worker heartbeats are marked dead after 90 seconds. Reporter heartbeats
  are stale after 180 seconds; broker, market-data, and earnings checks use the configured
  reconciliation health-age threshold. Queue lag is reported separately from scheduler
  heartbeat lag so worker backlog cannot masquerade as a dead scheduler.

## Deterministic smoke

```bash
make smoke
```

Smoke uses an isolated project, volume, port 18766, generated temporary environment,
migrations, role one-shots, authenticated API checks, backup, and restore. Its trap removes
only those explicitly named smoke resources.
