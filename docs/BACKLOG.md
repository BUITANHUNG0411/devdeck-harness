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
- subprocess timeout kills only the direct child, not the process group (T4 scope).
- claude-haiku lacks --allowedTools/--output-format json; agy lacks --print-timeout/--output-format json (vs DESIGN §4.1 sketches).
- Result.transcript and token counts never filled; worker.py ignores `git add -N` return code.

## Constraints T7 must honour (from T4 review; not optional)
- Pass a timezone-aware `now` to chain functions (naive local time is read as UTC).
- Do not increment `attempts_counted` again: record_outcome already does; tier-up reads the attempts table.
- record_outcome/pick_next do not commit and write no events row: T7 must commit and write one events row per change; write decision file after commit.
- Close the `loop_paused` decision when a task becomes runnable again.
- Kill leftover process-group members after a worker exits normally (T5/T7 leftover-process check).

## From T4 review (non-blocking)
- Pause decision text says "có nhà cung cấp khả dụng" — wrong when providers are disabled.
- AUTH recorded twice opens two provider_disabled decisions; no alarm row on AUTH/STARTUP.
- RATE_LIMIT doubling never resets with time.
- A worker can escape the group kill with setsid (systemd-run --scope later).

## Scheduled for S2 (owner rule 2: security / loop items are fixed next, not parked)
- Sandbox: other /run sockets reachable (Kerberos KCM, gssproxy, systemd varlink). X11 abstract socket needs --unshare-net + a proxy → owner decision if no local tool.
- classify(): residual AUTH false positives from coder text ("returns HTTP 403 ... FAIL", line starting "Error: 403 expected", `{"status": 401} expected`).

## From S1 reviews (non-blocking)
- OUTAGE on coder text "Connection refused"/"status_code 500"; QUOTA on "limit reached" (self-ending cooldowns only).
- Missed AUTH forms: Google `"status":"UNAUTHENTICATED"`, ai-sdk `Unauthorized (statusCode: 401)` (fall to IMPL_FAIL, safe side).
- Sandbox wrapper errors (exit 64 no .git, bwrap execvp failure) classified IMPL_FAIL; wrapper timeout exit 124 races Python cap → IMPL_FAIL not TIMEOUT.
