#!/usr/bin/env bash
# Run a coder CLI in a bwrap sandbox (DESIGN §4.1, R15a).
# Usage: coder-sandbox.sh <worktree> <cap-seconds> <command> [args...]
# - the host is read-only; only <worktree> and the coder's own state dirs are writable
# - credential dirs (~/.ssh, gh, gnupg, claude, keyrings) are hidden behind empty tmpfs
# - stdin is /dev/null, the environment is scrubbed, the whole process tree dies at the cap
set -euo pipefail
[ $# -ge 3 ] || { echo "usage: $0 <worktree> <cap-seconds> <command> [args...]" >&2; exit 64; }
wt=$(realpath "$1"); cap=$2; shift 2
[ -d "$wt/.git" ] || [ -f "$wt/.git" ] || { echo "not a git worktree: $wt" >&2; exit 64; }

args=(--ro-bind / / --tmpfs "/run/user/$(id -u)" --dev /dev --proc /proc --tmpfs /tmp
      --bind "$wt" "$wt" --unshare-pid --die-with-parent --new-session --chdir "$wt"
      --unsetenv XDG_RUNTIME_DIR --unsetenv SSH_AUTH_SOCK --unsetenv GH_TOKEN
      --unsetenv GITHUB_TOKEN --unsetenv ANTHROPIC_API_KEY)
# Writable state the coder CLIs need (only those that exist).
for d in .local/share/opencode .local/state/opencode .cache/opencode .config/Antigravity .gemini; do
  [ -d "$HOME/$d" ] && args+=(--bind "$HOME/$d" "$HOME/$d")
done
# Hidden credentials and push paths.
for d in .ssh .gnupg .config/gh .claude .local/share/keyrings .password-store .aws .docker; do
  [ -d "$HOME/$d" ] && args+=(--tmpfs "$HOME/$d")
done
for f in .claude.json .git-credentials .netrc .config/git/credentials; do
  [ -e "$HOME/$f" ] && args+=(--ro-bind /dev/null "$HOME/$f")
done
# Use a standalone clone (git clone --local, origin removed) as <worktree>, not a linked worktree.

exec timeout --kill-after=10 "$cap" env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
  bwrap "${args[@]}" -- "$@" < /dev/null
