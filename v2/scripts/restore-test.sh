#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: scripts/restore-test.sh /absolute/path/to/backup.dump" >&2
  exit 2
fi
backup_path="$1"
project_name="${SPREADFINDER_COMPOSE_PROJECT:-spreadfinder-paper-v2}"
env_file="${SPREADFINDER_ENV_FILE:-.env}"
restore_database="spreadfinder_restore_test"
if [[ "$backup_path" != /* || ! -s "$backup_path" ]]; then
  echo "backup must be an existing nonempty absolute path" >&2
  exit 3
fi
if [[ ! -f "$env_file" ]]; then
  echo "deployment environment file is missing: $env_file" >&2
  exit 4
fi

docker compose --env-file "$env_file" -p "$project_name" exec -T db \
  dropdb --username=spreadfinder --if-exists "$restore_database"
docker compose --env-file "$env_file" -p "$project_name" exec -T db \
  createdb --username=spreadfinder "$restore_database"
docker compose --env-file "$env_file" -p "$project_name" exec -T db \
  pg_restore --username=spreadfinder --dbname="$restore_database" --exit-on-error <"$backup_path"
table_count="$(
  docker compose --env-file "$env_file" -p "$project_name" exec -T db \
    psql --username=spreadfinder --dbname="$restore_database" --tuples-only --no-align \
    --command="SELECT count(*) FROM information_schema.tables WHERE table_schema='public';"
)"
if [[ ! "$table_count" =~ ^[1-9][0-9]*$ ]]; then
  echo "restore verification found no public tables" >&2
  exit 5
fi
echo "restore verified in isolated database $restore_database with $table_count public tables"
