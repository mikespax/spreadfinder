#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: scripts/restore-test.sh /absolute/path/to/backup.dump" >&2
  exit 2
fi
backup_path="$1"
checksum_path="$backup_path.sha256"
project_name="${SPREADFINDER_COMPOSE_PROJECT:-spreadfinder-paper-v2}"
env_file="${SPREADFINDER_ENV_FILE:-.env}"
restore_database="${SPREADFINDER_RESTORE_TEST_DATABASE:-spreadfinder_restore_test}"
expected_revision="${SPREADFINDER_EXPECTED_ALEMBIC_REVISION:-20260825_0002}"
required_confirmation="drop-and-recreate:$restore_database"
if [[ "$backup_path" != /* || ! -s "$backup_path" ]]; then
  echo "backup must be an existing nonempty absolute path" >&2
  exit 3
fi
if [[ ! -f "$env_file" ]]; then
  echo "deployment environment file is missing: $env_file" >&2
  exit 4
fi

compose_db_admin() {
  docker compose --env-file "$env_file" -p "$project_name" exec -T db \
    sh -ceu 'export PGUSER="$POSTGRES_USER"; exec "$@"' sh "$@"
}
audit_restore_action() {
  local action="$1"
  local details="$2"
  compose_db_admin psql --dbname=spreadfinder --no-psqlrc --set=ON_ERROR_STOP=1 \
    --command="INSERT INTO audit_log (
      actor, action, object_type, object_id, correlation_id, details, id, created_at
    ) VALUES (
      'restore_test_script', '$action', 'database_restore_test', '$restore_database',
      NULL, '$details'::json, gen_random_uuid(), now()
    );" >/dev/null
}
if [[ ! "$restore_database" =~ ^spreadfinder_restore_test(_[a-z0-9_]+)?$ ]]; then
  echo "restore-test database must use the isolated spreadfinder_restore_test namespace" >&2
  exit 5
fi
if [[ "${SPREADFINDER_RESTORE_TEST_CONFIRM:-}" != "$required_confirmation" ]]; then
  echo "refusing database recreation; set SPREADFINDER_RESTORE_TEST_CONFIRM=$required_confirmation" >&2
  exit 6
fi
if [[ ! -s "$checksum_path" || "$(wc -l <"$checksum_path")" -ne 1 ]]; then
  echo "backup SHA-256 sidecar is missing or malformed: $checksum_path" >&2
  exit 7
fi
read -r expected_checksum checksum_target <"$checksum_path"
if [[ ! "$expected_checksum" =~ ^[0-9a-fA-F]{64}$ || "$checksum_target" != "$backup_path" ]]; then
  echo "backup SHA-256 sidecar does not identify the requested dump" >&2
  exit 8
fi
actual_checksum="$(sha256sum "$backup_path" | awk '{print $1}')"
if [[ "$actual_checksum" != "$expected_checksum" ]]; then
  echo "backup SHA-256 verification failed" >&2
  exit 9
fi

restore_exists=false
cleanup_restore_database() {
  if [[ "$restore_exists" == true ]]; then
    compose_db_admin dropdb --if-exists --force "$restore_database" >/dev/null 2>&1 || true
  fi
}
trap cleanup_restore_database EXIT

audit_restore_action "restore_test.requested" '{"explicit_confirmation":true}'
compose_db_admin dropdb --if-exists --force "$restore_database"
compose_db_admin createdb "$restore_database"
restore_exists=true
compose_db_admin pg_restore --dbname="$restore_database" --exit-on-error <"$backup_path"

restored_revision="$(
  compose_db_admin psql --dbname="$restore_database" \
    --tuples-only --no-align --set=ON_ERROR_STOP=1 \
    --command="SELECT version_num FROM alembic_version;"
)"
if [[ "$restored_revision" != "$expected_revision" ]]; then
  echo "restore has migration $restored_revision; expected $expected_revision" >&2
  exit 10
fi

missing_tables="$(
  compose_db_admin psql --dbname="$restore_database" \
    --tuples-only --no-align --set=ON_ERROR_STOP=1 \
    --command="SELECT string_agg(name, ',' ORDER BY name)
      FROM unnest(ARRAY[
        'earnings_event_revision', 'strategy_version', 'market_snapshot', 'candidate',
        'signal', 'order_intent', 'broker_event', 'fill', 'position', 'position_mark',
        'durable_job', 'risk_state', 'reconciliation_run', 'report_run'
      ]) AS required(name)
      WHERE to_regclass('public.' || name) IS NULL;"
)"
if [[ -n "$missing_tables" ]]; then
  echo "restore is missing required tables: $missing_tables" >&2
  exit 11
fi

table_count="$(
  compose_db_admin psql --dbname="$restore_database" --tuples-only --no-align \
    --set=ON_ERROR_STOP=1 \
    --command="SELECT count(*) FROM information_schema.tables WHERE table_schema='public';"
)"
if [[ ! "$table_count" =~ ^[2-9][0-9]$|^[1-9][0-9]{2,}$ ]]; then
  echo "restore verification found an implausible public table count: $table_count" >&2
  exit 12
fi

compose_db_admin dropdb --if-exists --force "$restore_database"
restore_exists=false
database_still_exists="$(
  compose_db_admin psql --dbname=spreadfinder \
    --tuples-only --no-align --set=ON_ERROR_STOP=1 \
    --command="SELECT count(*) FROM pg_database WHERE datname = '$restore_database';"
)"
if [[ "$database_still_exists" != "0" ]]; then
  echo "restore-test database cleanup could not be verified" >&2
  exit 13
fi
audit_restore_action "restore_test.completed" '{"cleanup_verified":true}'
trap - EXIT
echo "restore verified at migration $restored_revision with $table_count public tables; isolated database removed"
