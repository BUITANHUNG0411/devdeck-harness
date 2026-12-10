#!/usr/bin/env bash
# integrate.sh <clone> <base> ; applies candidate diff to main repo, runs gate + secret scan
# Supervisor helper (bootstrap until `dh run`, T7). Usage: integrate.sh <clone> <base-commit>
set -eu
R=$(cd "$(dirname "$0")/.." && pwd)
git -C "$1" diff --binary "$2" HEAD > "$1/../cand.patch"
git -C "$R" apply --index "$1/../cand.patch"
cd "$R"; PYTHONDONTWRITEBYTECODE=1 timeout 600 python3 -m unittest discover -s tests 2>&1 | grep -E "^(Ran|OK|FAILED)"
echo "--- scan:"; git diff --cached | grep -iE 'token|secret|key|password|BEGIN .*PRIVATE' | grep -vE '^\+\s*#' | head -20 || true
