#!/usr/bin/env bash
set -euo pipefail

threshold="${SPREADFINDER_DISK_WARNING_PERCENT:-85}"
target="${SPREADFINDER_DISK_PATH:-/}"
if [[ ! "$threshold" =~ ^[0-9]+$ || "$threshold" -lt 1 || "$threshold" -gt 99 ]]; then
  echo "disk threshold must be an integer from 1 through 99" >&2
  exit 2
fi
used="$(df -P "$target" | awk 'NR==2 {gsub(/%/, "", $5); print $5}')"
if [[ ! "$used" =~ ^[0-9]+$ ]]; then
  echo "could not parse disk usage" >&2
  exit 3
fi
if (( used >= threshold )); then
  echo "disk usage warning: ${used}% used at $target (threshold ${threshold}%)" >&2
  exit 1
fi
echo "disk usage healthy: ${used}% used at $target"
