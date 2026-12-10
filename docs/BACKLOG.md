# Backlog

Findings outside frozen acceptance criteria. Not done until scheduled.

## From S0 review
- test_ssh_agent_unreachable should assert rc==2 / "Error connecting" (now passes also when agent has no identities).
- Other /run sockets (Kerberos KCM, gssproxy, systemd varlink) reachable in sandbox; X11 abstract socket reachable (no --unshare-net; coders need network → proxy).
- test_credential_paths_hidden does not cover .claude / .claude.json.

## From T2 review
- `dh status` should open the journal with connect_readonly.
- Wire `seed` and TASKS.md regeneration into a CLI path (expected in T7).
- `grant` does not check 6/6 counted attempts (R7); `accept` does not check review ACCEPT (T7).
- Backups written even on refusal; never rotated.
- `requeue --candidate` does not check the file exists or record its hash.
- Timestamp formats differ (events.at CURRENT_TIMESTAMP vs ISO with tz).

## Run environment
- claude-haiku cannot run inside coder-sandbox (Claude credentials hidden). Needs an owner decision if Haiku should be a usable fallback.

## From T3 review
- SECURITY (must before T4/T7 wiring): real adapters run auto-approve modes via plain subprocess, not inside scripts/coder-sandbox.sh.
- classify() substring matching too loose ("Ran 500 tests" → OUTAGE; coder's "No such file or directory" → STARTUP disables provider). Use anchored/word-boundary patterns.
- subprocess timeout kills only the direct child, not the process group (T4 scope).
- claude-haiku lacks --allowedTools/--output-format json; agy lacks --print-timeout/--output-format json (vs DESIGN §4.1 sketches).
- Result.transcript and token counts never filled; worker.py ignores `git add -N` return code.
