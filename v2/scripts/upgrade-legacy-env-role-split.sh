#!/usr/bin/env bash
set -euo pipefail

target_path="${1:-.env}"
confirmation="${2:-}"
if [[ "$target_path" != ".env" && "$target_path" != /* ]]; then
  echo "environment path must be .env or an absolute path" >&2
  exit 2
fi
if [[ "$confirmation" != "--confirm-existing-volume" ]]; then
  echo "usage: scripts/upgrade-legacy-env-role-split.sh .env --confirm-existing-volume" >&2
  exit 3
fi
if [[ ! -f "$target_path" || -L "$target_path" ]]; then
  echo "legacy environment must be an existing regular non-symlink file" >&2
  exit 4
fi
if [[ "$(stat -c '%a' "$target_path")" != "600" ]]; then
  echo "legacy environment must have mode 600" >&2
  exit 5
fi
if grep -Eq '^SPREADFINDER_DB_(ADMIN|APP)_(USER|PASSWORD)=' "$target_path"; then
  echo "refusing a partial or repeated role-split environment upgrade" >&2
  exit 6
fi
if [[ "$(grep -c '^SPREADFINDER_DB_PASSWORD=' "$target_path")" -ne 1 ]]; then
  echo "legacy environment must contain exactly one SPREADFINDER_DB_PASSWORD" >&2
  exit 7
fi
if ! command -v openssl >/dev/null 2>&1; then
  echo "openssl is required" >&2
  exit 8
fi

legacy_password_line="$(grep '^SPREADFINDER_DB_PASSWORD=' "$target_path")"
legacy_password="${legacy_password_line#*=}"
if [[ -z "$legacy_password" ]]; then
  echo "legacy database password is empty" >&2
  exit 9
fi

umask 077
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_path="$target_path.before-role-split.$timestamp"
temporary_path="$(mktemp "${target_path}.tmp.XXXXXX")"
trap 'rm -f -- "$temporary_path"' EXIT
if [[ -e "$backup_path" ]]; then
  echo "refusing to overwrite existing protected rollback copy: $backup_path" >&2
  exit 10
fi
cp --preserve=mode -- "$target_path" "$backup_path"
awk '!/^SPREADFINDER_DB_PASSWORD=/' "$target_path" >"$temporary_path"
{
  echo "SPREADFINDER_DB_ADMIN_USER=spreadfinder"
  echo "SPREADFINDER_DB_ADMIN_PASSWORD=$legacy_password"
  echo "SPREADFINDER_DB_APP_USER=spreadfinder_app"
  echo "SPREADFINDER_DB_APP_PASSWORD=$(openssl rand -hex 32)"
} >>"$temporary_path"
chmod 600 "$temporary_path" "$backup_path"
mv -- "$temporary_path" "$target_path"
trap - EXIT
echo "upgraded protected environment for the existing volume; rollback copy: $backup_path"
