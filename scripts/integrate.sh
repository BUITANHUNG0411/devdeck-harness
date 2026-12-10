#!/usr/bin/env bash
# integrate.sh <clone> <base> ; applies candidate diff to main repo, runs gate + secret scan
# Supervisor helper (bootstrap until `dh run`, T7). Usage: integrate.sh <clone> <base-commit>
set -eu
R=$(cd "$(dirname "$0")/.." && pwd)
"$R/scripts/clone-git.sh" "$1" diff --no-ext-diff --binary "$2" HEAD > "$1/../cand.patch"
if ! python3 -I "$R/devdeck_harness/secretscan.py" "$1/../cand.patch"; then echo "integrate: refused (token-like content)" >&2; exit 3; fi
git -C "$R" apply --index "$1/../cand.patch"
cd "$R"; PYTHONDONTWRITEBYTECODE=1 timeout 600 python3 -m unittest discover -s tests 2>&1 | grep -E "^(Ran|OK|FAILED)"
echo "--- scan:"; git diff --cached | grep -iE 'token|secret|key|password|BEGIN .*PRIVATE' | grep -vE '^\+\s*#' | head -20 || true
