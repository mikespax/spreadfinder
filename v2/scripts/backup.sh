#!/usr/bin/env bash
set -euo pipefail

project_name="${SPREADFINDER_COMPOSE_PROJECT:-spreadfinder-paper-v2}"
env_file="${SPREADFINDER_ENV_FILE:-.env}"
backup_root="${SPREADFINDER_BACKUP_DIR:-/root/backups/spreadfinder-paper-v2}"
if [[ "$backup_root" != /* || "$backup_root" == "/" ]]; then
  echo "backup directory must be an explicit absolute non-root path" >&2
  exit 2
fi
if [[ ! -f "$env_file" ]]; then
  echo "deployment environment file is missing: $env_file" >&2
  exit 3
fi

compose_db_admin() {
  docker compose --env-file "$env_file" -p "$project_name" exec -T db \
    sh -ceu 'export PGUSER="$POSTGRES_USER"; exec "$@"' sh "$@"
}

umask 077
mkdir -p -- "$backup_root"
chmod 700 "$backup_root"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
output="$backup_root/spreadfinder-$timestamp.dump"
temporary="$output.partial"
trap 'rm -f -- "$temporary"' EXIT

compose_db_admin pg_dump --dbname=spreadfinder --format=custom >"$temporary"
test -s "$temporary"
mv -- "$temporary" "$output"
sha256sum "$output" >"$output.sha256"
chmod 600 "$output" "$output.sha256"
compose_db_admin psql --dbname=spreadfinder --set=ON_ERROR_STOP=1 \
  --command="INSERT INTO provider_health
    (id, provider, checked_at, status, latency_ms, failure_count, details, created_at)
    VALUES (gen_random_uuid(), 'backup', now(), 'healthy', NULL, 0,
      json_build_object('completed_at', now(), 'protected_storage', true), now());" \
  >/dev/null
trap - EXIT
echo "$output"
