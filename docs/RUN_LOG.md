# Run log

Three lines per task: task, coder/attempts, result.

## T2 — Journal and admin commands
- Coder: opencode-free (deepseek-v4.1-flash-free); agy QUOTA (resets ~2026-12-15), claude-haiku AUTH in sandbox (credentials hidden by design).
- Attempts: 6 briefs, 6 attempts, 0 counted failures; gate PASS (51 tests).
- Result: PASS — Opus review ACCEPT, no repair round.

## T3 — Worker adapters and failure classifier
- Coder: opencode-free (deepseek-v4.1-flash-free); agy QUOTA, claude-haiku AUTH in sandbox (unchanged).
- Attempts: 6 attempts, 1 counted failure (item 3 stalled 19 min → killed, TIMEOUT, no diff; split into 3a/3b); gate PASS (71 tests).
- Result: PASS — Opus review ACCEPT, no repair round.

## T4 — Fallback chain, cooldowns and time caps
- Coder: opencode-free (deepseek-v4.1-flash-free); 5 item briefs + 2 repair briefs = 7 attempts.
- Counted failures: 2 (items 2 and 5 STALL → killed, TIMEOUT; partial diffs kept and accepted as candidates); gate PASS (103 tests).
- Result: PASS — Opus review REPAIR (3 blocking: kill not guaranteed, 2 wait-forever loop bugs) → repair round → Opus ACCEPT (86 s, rerun per rule 3) → deep Opus ACCEPT (2m46s, 8/8 mutations caught).

## S1 — Adapters only via sandbox; strict classify (security, owner task)
- Coder: opencode-free; 3 briefs + 1 repair = 4 attempts, 0 counted failures; supervisor R10 fix (AUTH provider-forms regex + regression tests).
- Reviews: Opus REPAIR (AUTH on coder text) → repair → Opus REPAIR same area (R9 loop check: stop) → R10 direct fix → limited Opus ACCEPT (5/5 mutation failures caught).
- Result: PASS — gate 126 tests; residual AUTH false positives scheduled into S2.

## S2 — Sandbox network/socket isolation; AUTH only on short output (security, supervisor-scheduled per owner rule 2)
- Coder: opencode-free; 2 items + 1 retry + 2 repairs = 5 attempts, 1 counted failure (uid 0 inside pasta userns); supervisor R10 fix (timeout --foreground + killpg/fail-closed/inbound tests).
- Reviews: Opus REPAIR (HOME sockets, cap regression) → repair → Opus REPAIR (killpg regression same area; R9 stop) → R10 fix → limited Opus ACCEPT (mutations caught).
- Result: PASS — gate 141 tests; pasta netns + tmpfs /run and $HOME; .gemini write access and QUOTA/RATE/OUTAGE scoping scheduled into S3.

## S3 — cancelled by owner (2026-12-10)
- 1 attempt started (opencode-free) and killed on owner instruction; no diff integrated, not counted.
- Items moved to BACKLOG: .gemini/Antigravity write access → T9 (AGY); QUOTA/RATE/OUTAGE transcript scoping → T7.

## T5 — Worktrees, scope check and gate runner
- Coder: opencode-free; deepseek-v4.1-flash-free (items 1–4), then mimo-v2.6-flash-free after 2 stalls; 6 items + 1 repair = 11 attempts (splits included), 3 counted failures (STALL → TIMEOUT x3). DevCheck `writable_path` not on this machine → written from description. Supervisor fix: tasks.status column (6 lines, brief error).
- Reviews: Opus REPAIR (diff-header scope bypass) → repair → Opus REPAIR (fake .git → runner exec; R9 stop) → T5 paused, S4 opened.
- Result: PASS together with S4 — gate 196 tests.

## S4 — Runner git never trusts the worktree (security, supervisor-scheduled per owner rule 2)
- Coder: opencode-free mimo-v2.6-flash-free; 2 items + 1 repair = 8 attempts (splits), 2 counted failures (STALL).
- Reviews: Opus REPAIR (nested repo filter driver → runner exec) → repair (ignore submodules, nested .git → SCOPE, override tests) → Opus ACCEPT (5/5 mutations).
- Result: PASS — safegit.py (trusted --git-dir, overrides), tampered/nested .git → SCOPE; manual-loop scripts hardened (clone-git.sh, gate in sandbox).

## T6 — Reviewer and acceptance rules
- Coder: opencode-free (deepseek/mimo) items 1–4; item 5 + repairs by claude-haiku-subagent (owner order, OpenCode free outage 2026-12-10); 2 counted failures (STALL on item 5).
- Reviews: Opus REPAIR (decide accepted BLOCKED/NOT_RUN gates; escaping symlinks in review copy) → repair → Opus ACCEPT (87 s, rerun per rule 3) → deep Opus REPAIR (backlog id collision across rounds) → R10 fix → limited Opus ACCEPT.
- Result: PASS — gate 229 tests (host).

## S5 — claude-haiku read-only login (owner decision, DESIGN §11.7)
- Coder: claude-haiku-subagent (OpenCode free outage); 3 items + 1 repair + 2 R10 fixes = 6 attempts, 0 counted failures.
- Reviews: Opus REPAIR (++ lines / file names / binary patches bypass scan) → repair → Opus REPAIR (splitlines bypass; R9 stop) → R10 → limited REPAIR (universal newlines) → R10 → limited Opus ACCEPT.
- Result: PASS — gate 250 tests (host, sandbox tests run).

## T7 — Runner loop, integration and unattended start
- Coder: claude-haiku-subagent (OpenCode free outage) in 10 small briefs; repair round 1 by Nemotron (beeknoee, owner trial) = TIMEOUT at 30 min, broke 8 tests → counted, diff kept, redone by Haiku. 1 counted failure.
- Reviews: Opus REPAIR (gate-run code wrote out of scope → integrated) → repair (re-check scope + diff after gates and before integrate) → Opus ACCEPT (all 5 items, canary PASS).
- Result: PASS — gate 305 tests (host); `dh canary` exit 0.

## T8 — Watchdog and decision files
- Coder: functions i1/i2/i4/i5 by Nemotron (beeknoee trial, split mode), i3 + wiring by claude-haiku-subagent; systemd units by Nemotron, test fixed by Haiku. Counted failures: Nemotron i1 (cap), i3 x2.
- Reviews: Opus ACCEPT (items 1–5; 12/13 mutations caught).
- Result: items 1–5 PASS — gate 409 tests (host), canary PASS. Item 6 (real demo run): first run → T-1 coded OK by claude-haiku, gates PASS, review UNAVAILABLE (reviewer got the coder brief, no JSON schema) → fixed (reviewer prompt + `--json-schema`, limited Opus review ACCEPT) → re-run: **T-1, T-2, T-3 DONE in 73 s** with claude-haiku (sandbox) + Sonnet reviewer (3 ACCEPT), fast-forwarded onto the demo `main`. Item 6 PASS.

## Final overall review T2–T8 (MASTER RUN addition 3)
- Opus overall review: all T2–T8 criteria PASS (15/18 mutations caught); REPAIR on 2 blocking: `dh run` integrated without secretscan (SECURITY), provider_disabled "allow" never re-enabled the provider (LOOP).
- Repair (claude-haiku-subagent): secretscan before integrate → BLOCKED + alarm; reviewer `--setting-sources user`; re-review REPAIR (provider matched by timestamp) → R10: provider name in the decision id → limited Opus ACCEPT.
- Result: PASS — gate 423 tests (host), canary PASS.
