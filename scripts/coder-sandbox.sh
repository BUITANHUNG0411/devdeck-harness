#!/usr/bin/env bash
# Run a coder CLI in a bwrap sandbox (DESIGN §4.1, R15a).
# Usage: coder-sandbox.sh [--claude-auth] <worktree> <cap-seconds> <command> [args...]
# - the host is read-only; only <worktree> and the coder's own state dirs are writable
# - credential dirs (~/.ssh, gh, gnupg, claude, keyrings) are hidden behind empty tmpfs
# - --claude-auth (claude-haiku coder only): expose ~/.claude/.credentials.json read-only
# - stdin is /dev/null, the environment is scrubbed, the whole process tree dies at the cap
set -euo pipefail
claude_auth=0
if [ "${1:-}" = "--claude-auth" ]; then claude_auth=1; shift; fi
[ $# -ge 3 ] || { echo "usage: $0 [--claude-auth] <worktree> <cap-seconds> <command> [args...]" >&2; exit 64; }
wt=$(realpath "$1"); cap=$2; shift 2
[ -d "$wt/.git" ] || [ -f "$wt/.git" ] || { echo "not a git worktree: $wt" >&2; exit 64; }

# Fail closed: pasta isolates the network namespace; without it the coder would see the host.
command -v pasta >/dev/null 2>&1 || { echo "pasta not installed: refusing to run without network isolation" >&2; exit 70; }
# /etc/resolv.conf may point into /run, so place the nameserver at its resolved target.
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
printf 'nameserver 169.254.1.1\n' > "$tmp"
resolv=$(readlink -f /etc/resolv.conf)
# Keep the host identity inside pasta's user namespace (there the host uid maps to 0).
uid=$(id -u); gid=$(id -g)

# Hide the host $HOME behind a tmpfs: a read-only bind still lets a coder connect()
# to host unix sockets (browser SingletonSocket, Flatpak app sockets). Bind back only
# the tooling coders need; the worktree bind below comes after this tmpfs.
home_mounts=(--tmpfs "$HOME")
add_home_ro() {
  if [ -e "$1" ]; then home_mounts+=(--ro-bind "$1" "$1"); fi
}
for p in ${PATH//:/ }; do
  case "$p" in "$HOME"/*) ;; *) continue ;; esac
  add_home_ro "$p"
  [ -d "$p" ] || continue
  # PATH entries may be symlinks into other $HOME dirs; bind their targets too.
  for link in "$p"/*; do
    [ -L "$link" ] || continue
    target=$(readlink -f "$link" 2>/dev/null) || continue
    [ -n "$target" ] || continue
    case "$(dirname "$target")" in
      "$HOME"/*) add_home_ro "$(dirname "$target")" ;;
    esac
  done
done
for d in .opencode .config/opencode .gitconfig .local/share/node; do
  add_home_ro "$HOME/$d"
done

args=(--ro-bind / /)
args+=("${home_mounts[@]}")
args+=(--tmpfs /run --dir "/run/user/$uid" --ro-bind "$tmp" "$resolv"
      --dev /dev --proc /proc --tmpfs /tmp
      --bind "$wt" "$wt" --unshare-pid --unshare-user --uid "$uid" --gid "$gid"
      --die-with-parent --new-session --chdir "$wt"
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
# Owner decision: only the claude-haiku coder gets the Claude login, read-only, as the one file in the ~/.claude tmpfs.
if [ "$claude_auth" = 1 ] && [ -e "$HOME/.claude/.credentials.json" ]; then
  args+=(--ro-bind "$HOME/.claude/.credentials.json" "$HOME/.claude/.credentials.json")
fi
# Nothing new may appear under $HOME: only the worktree and state binds stay writable.
args+=(--remount-ro "$HOME")
# Use a standalone clone (git clone --local, origin removed) as <worktree>, not a linked worktree.

# timeout must be bwrap's direct parent inside pasta (killing pasta would orphan bwrap), and must
# stay in the caller's process group (--foreground: no setpgid) so a killpg from the adapter reaches it;
# bwrap --die-with-parent + its PID namespace then take down every child.
env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
  pasta --config-net -q -t none -u none -T none -U none --no-map-gw --dns-forward 169.254.1.1 -- \
  timeout --foreground --kill-after=10 "$cap" bwrap "${args[@]}" -- "$@" < /dev/null
