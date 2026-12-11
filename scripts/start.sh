#!/usr/bin/env bash
# Start the devdeck-harness runner as a transient systemd user unit.
# Usage: start.sh <repo-dir> [max-hours]   (max-hours defaults to 12)
# Env:   DH_DRY_RUN=1  print the systemd-run command instead of running it.
set -euo pipefail

usage() {
  echo "usage: start.sh <repo-dir> [max-hours]" >&2
  echo "  repo-dir   existing project directory" >&2
  echo "  max-hours  positive integer, default 12 (run is stopped after this)" >&2
  exit 64
}

[[ $# -ge 1 && $# -le 2 ]] || usage
REPO_IN="$1"
HOURS="${2:-12}"

[[ "$HOURS" =~ ^[1-9][0-9]*$ ]] || { echo "start.sh: max-hours must be a positive integer: $HOURS" >&2; usage; }
[[ -d "$REPO_IN" ]] || { echo "start.sh: repo-dir not found: $REPO_IN" >&2; usage; }

REPO="$(cd "$REPO_IN" && pwd)"
R="$(cd "$(dirname "$(realpath "$0")")/.." && pwd)"

NAME_RAW="$(basename "$REPO")"
NAME="$(printf '%s' "$NAME_RAW" | tr -cd 'A-Za-z0-9_-')"
[[ -n "$NAME" ]] || NAME="project"
# Repo fingerprint suffix (same sha256(realpath)[:16] as Python) so
# same-named folders under different parents get distinct units.
REPO_CANON="$(realpath "$REPO")"
FP="$(printf '%s' "$REPO_CANON" | sha256sum | cut -c1-16)"
UNIT="dh-run-$NAME-$FP"

if [[ "${DH_DRY_RUN:-0}" != "1" ]]; then
  if systemctl --user is-active --quiet "$UNIT"; then
    echo "already running: $UNIT"
    exit 0
  fi
fi

ARGV=(
  systemd-run --user --unit "$UNIT" --collect
  -p "RuntimeMaxSec=$((HOURS * 3600))" -p KillMode=control-group
  --working-directory "$REPO"
  systemd-inhibit --what=sleep:idle --why="devdeck-harness run"
  "$R/bin/dh" --repo "$REPO" run
)

if [[ "${DH_DRY_RUN:-0}" == "1" ]]; then
  printf '%q ' "${ARGV[@]}"
  printf '\n'
  exit 0
fi

exec "${ARGV[@]}"
