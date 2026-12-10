#!/usr/bin/env bash
# clone-git.sh <clone> <git args...> : run git on a coder-writable candidate clone without trusting it.
# Refuses if the clone's .git/config changed since `clone-git.sh <clone> --seal` or if hooks/info/attributes appeared.
set -eu
c=$1; shift; seal="$c/../git-config.sha256"
if [ "${1:-}" = "--seal" ]; then sha256sum < "$c/.git/config" > "$seal"; exit 0; fi
[ -f "$seal" ] && sha256sum < "$c/.git/config" | cmp -s - "$seal" || { echo "clone-git: .git/config changed or unsealed: refusing" >&2; exit 90; }
if find "$c/.git/hooks" -type f ! -name '*.sample' | grep -q . || [ -e "$c/.git/info/attributes" ]; then echo "clone-git: hooks or info/attributes present: refusing" >&2; exit 90; fi
exec env GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -C "$c" -c core.fsmonitor=false -c core.hooksPath=/dev/null \
  -c diff.external= -c core.pager=cat -c submodule.recurse=false -c diff.ignoreSubmodules=all "$@"
