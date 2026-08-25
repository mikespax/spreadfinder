#!/usr/bin/env bash
set -euo pipefail

target_path="${1:-.env}"
if [[ "$target_path" != ".env" && "$target_path" != /* ]]; then
  echo "environment path must be .env or an absolute path" >&2
  exit 2
fi
if [[ -e "$target_path" ]]; then
  echo "refusing to overwrite existing environment file: $target_path" >&2
  exit 3
fi
if ! command -v openssl >/dev/null 2>&1; then
  echo "openssl is required" >&2
  exit 4
fi

umask 077
temporary_path="$(mktemp "${target_path}.tmp.XXXXXX")"
trap 'rm -f -- "$temporary_path"' EXIT
database_admin_password="$(openssl rand -hex 32)"
database_app_password="$(openssl rand -hex 32)"
dashboard_token="$(openssl rand -hex 32)"
{
  echo "SPREADFINDER_DB_ADMIN_USER=spreadfinder_admin"
  echo "SPREADFINDER_DB_ADMIN_PASSWORD=$database_admin_password"
  echo "SPREADFINDER_DB_APP_USER=spreadfinder_app"
  echo "SPREADFINDER_DB_APP_PASSWORD=$database_app_password"
  echo "SPREADFINDER_DASHBOARD_TOKEN=$dashboard_token"
  echo "SPREADFINDER_EXECUTION_MODE=simulated"
  echo "SPREADFINDER_BROKER_LEVEL=disabled"
  echo "SPREADFINDER_ALPACA_BASE_URL=https://paper-api.alpaca.markets"
  echo "SPREADFINDER_ALPACA_ACCOUNT_ID="
  echo "SPREADFINDER_ALPACA_API_KEY="
  echo "SPREADFINDER_ALPACA_SECRET_KEY="
  echo "SPREADFINDER_ALLOW_EXTERNAL_PAPER_ORDERS=false"
  echo "SPREADFINDER_PAPER_ACCOUNT_ALLOWLIST_CSV="
  echo "SPREADFINDER_DEPLOYMENT_KILL_SWITCH=true"
  echo "SPREADFINDER_HOST_BIND=127.0.0.1"
  echo "SPREADFINDER_HOST_PORT=8766"
  echo "SPREADFINDER_DB_VOLUME_NAME=spreadfinder-paper-v2-db"
} >"$temporary_path"
chmod 600 "$temporary_path"
mv -- "$temporary_path" "$target_path"
trap - EXIT
echo "created protected deployment environment at $target_path"
