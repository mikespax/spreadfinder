#!/usr/bin/env bash
set -euo pipefail

project_name="spreadfinder-paper-v2-smoke"
temporary_root="$(mktemp -d /var/tmp/spreadfinder-smoke.XXXXXX)"
env_file="$temporary_root/smoke.env"
backup_root="$temporary_root/backups"
volume_name="spreadfinder-paper-v2-smoke-db-${RANDOM}"
host_port="18766"

cleanup() {
  SPREADFINDER_DB_VOLUME_NAME="$volume_name" \
    docker compose --env-file "$env_file" -p "$project_name" down --volumes \
    --remove-orphans >/dev/null 2>&1 || true
  while IFS= read -r image_name; do
    [[ -z "$image_name" ]] || docker image rm "$image_name" >/dev/null 2>&1 || true
  done < <(docker image ls --format '{{.Repository}}' | grep -E "^${project_name}-" || true)
  rm -rf -- "$temporary_root"
}
trap cleanup EXIT

umask 077
{
  echo "SPREADFINDER_DB_ADMIN_USER=spreadfinder_admin"
  echo "SPREADFINDER_DB_ADMIN_PASSWORD=smoke-admin-password"
  echo "SPREADFINDER_DB_APP_USER=spreadfinder_app"
  echo "SPREADFINDER_DB_APP_PASSWORD=smoke-app-password"
  echo "SPREADFINDER_DASHBOARD_TOKEN=smoke-dashboard-token"
  echo "SPREADFINDER_EXECUTION_MODE=simulated"
  echo "SPREADFINDER_BROKER_LEVEL=disabled"
  echo "SPREADFINDER_ALLOW_EXTERNAL_PAPER_ORDERS=false"
  echo "SPREADFINDER_PAPER_ACCOUNT_ALLOWLIST_CSV="
  echo "SPREADFINDER_DEPLOYMENT_KILL_SWITCH=true"
  echo "SPREADFINDER_HOST_BIND=127.0.0.1"
  echo "SPREADFINDER_HOST_PORT=$host_port"
  echo "SPREADFINDER_DB_VOLUME_NAME=$volume_name"
} >"$env_file"

docker compose --env-file "$env_file" -p "$project_name" build
docker compose --env-file "$env_file" -p "$project_name" up -d db
docker compose --env-file "$env_file" -p "$project_name" run --rm db-role-init
docker compose --env-file "$env_file" -p "$project_name" run --rm migrate
role_invariants="$(
  docker compose --env-file "$env_file" -p "$project_name" exec -T db \
    psql --username=spreadfinder_admin --dbname=spreadfinder --tuples-only --no-align \
    --set=ON_ERROR_STOP=1 \
    --command="SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolcanlogin,
      has_schema_privilege('spreadfinder_app', 'public', 'CREATE')
      FROM pg_roles WHERE rolname = 'spreadfinder_app';"
)"
test "$role_invariants" = "f|f|f|f|t|f"
docker compose --env-file "$env_file" -p "$project_name" exec -T db \
  psql --username=spreadfinder_admin --dbname=spreadfinder --set=ON_ERROR_STOP=1 \
  --command="INSERT INTO risk_state
    (id, scope, open_risk, new_risk_today, active_kill_switch, reason, changed_by, created_at)
    VALUES (gen_random_uuid(), 'global', 0, 0, false,
      'isolated synthetic acceptance harness authorization',
      'synthetic_acceptance_harness', now());" \
  >/dev/null
first_acceptance="$(
  docker compose --env-file "$env_file" -p "$project_name" run --rm api \
    synthetic-acceptance --code-commit smoke
)"
second_acceptance="$(
  docker compose --env-file "$env_file" -p "$project_name" run --rm api \
    synthetic-acceptance --code-commit smoke
)"
grep -F '"rerun": false' <<<"$first_acceptance" >/dev/null
grep -F '"rerun": true' <<<"$second_acceptance" >/dev/null
docker compose --env-file "$env_file" -p "$project_name" run --rm scheduler service scheduler --once
docker compose --env-file "$env_file" -p "$project_name" run --rm worker service worker --once
docker compose --env-file "$env_file" -p "$project_name" run --rm reconciler service reconciler --once
docker compose --env-file "$env_file" -p "$project_name" run --rm reporter service reporter --once
docker compose --env-file "$env_file" -p "$project_name" up -d api

for _ in $(seq 1 30); do
  if curl --fail --silent "http://127.0.0.1:$host_port/readyz" >/dev/null; then
    break
  fi
  sleep 1
done
curl --fail --silent "http://127.0.0.1:$host_port/readyz" >/dev/null
unauthorized_status="$(
  curl --silent --output /dev/null --write-out '%{http_code}' \
    "http://127.0.0.1:$host_port/"
)"
test "$unauthorized_status" = "401"
curl --fail --silent --header "Authorization: Bearer smoke-dashboard-token" \
  "http://127.0.0.1:$host_port/" | grep -F "PAPER RESEARCH ONLY — NO LIVE TRADING" >/dev/null

SPREADFINDER_ENV_FILE="$env_file" SPREADFINDER_BACKUP_DIR="$backup_root" \
  SPREADFINDER_COMPOSE_PROJECT="$project_name" scripts/backup.sh >/dev/null
backup_file="$(find "$backup_root" -maxdepth 1 -name '*.dump' -type f -print -quit)"
SPREADFINDER_ENV_FILE="$env_file" SPREADFINDER_COMPOSE_PROJECT="$project_name" \
  SPREADFINDER_RESTORE_TEST_CONFIRM=drop-and-recreate:spreadfinder_restore_test \
  scripts/restore-test.sh "$backup_file" >/dev/null

echo "compose smoke passed: role isolation, migrations, synthetic lifecycle, rerun safety, role loops, private API, auth, backup, restore"
