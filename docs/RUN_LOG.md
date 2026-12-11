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

## T19 + T11 — Onboarding, model ranking, generic adapter
- Coder/supervisor: completed `dh setup`/`dh init` (CLI detection on PATH, model ranking, role suggestions, `allow_clis` filtering), `projectdetect.py`, `terminal.py`, the generic adapter, and the T11 branch hotfix.
- Gate: PASS — host test suite; canary PASS.

## Independent release audit (round 1) — REJECT
- Independent auditor (read-only): 682 tests PASS, canary PASS.
- 1 release blocker: **F-01** — the state dir/journal was keyed only by `project.name`, so two repositories sharing a name shared one journal and could report a false DONE.
- 7 MEDIUM findings (F-02…F-08) plus recorded LOW findings, none blocking release.

## State isolation fix (F-01, F-03, F-09)
- **F-01**: repository identity is `sha256(realpath(repo))[:16]`; the default state dir is keyed only by that fingerprint; the `owner.json` binding is written atomically under `flock`; every command path through `_resolve_state`/`_admin_state` checks ownership before any migration/backup/approval/seeding/admin/execution; foreign state is refused fail-closed and never touched. The systemd unit names (start.sh/install.sh) append the same fingerprint suffix.
- **F-03**: `dh status`/`--json` uses `connect_readonly` + `mutating=False`; it reports the actual schema version, never migrates, never creates a journal, and never claims ownership.
- **F-09**: `load_harness` rejects unsafe project names (traversal/separator/absolute/control/empty) at the boundary every command passes through; `dh init --project-name` validates too.

## Independent re-review (round 2) — ACCEPT
- Independently verified with probes on throwaway repositories (checking real journal state, not just directory names):
  - Two repositories with the same name → different state dirs; a task DONE in repo A does **not** leak into repo B.
  - A foreign `--state-dir` is refused on status/plan/grant/stop (exit 1, "owned by"); the other repo's `journal.db` stays **byte-identical** (untouched).
  - Equivalent paths (relative/absolute/symlink) resolve to the same dir; renaming the display name keeps progress; legacy state without `owner.json` is **never** auto-adopted.
- **Regression (actual exit codes):**
  - `python3 -m unittest tests.test_state_isolation` → 22 tests OK, **exit 0**.
  - `python3 -m unittest discover -s tests` → **704 tests OK, exit 0**.
  - `python3 -m devdeck_harness canary` → 4/4 PASS (3 tasks DONE, repair_rounds==1, grant APPLIED, 3 new commits), **exit 0**.
- No assertion was loosened (the test changes tighten: fingerprint in unit names, gemini reviewer banned → opus, schema 1→4).
- **Verdict: ACCEPT — DEVDECK HARNESS MVP RELEASE READY.**

## Remaining limitations (not blocking the MVP release)
- Open MEDIUM findings, fix-soon/backlog: F-02 (a symlink escaping the write scope is not blocked — the sandbox already mounts everything outside the worktree read-only), F-04 (stderr classification has no length bound), F-05 (acceptance files are not write-protected), F-06 (the reviewer runs without an OS sandbox), F-07 (a future schema version is downgraded), F-08 (the approval digest covers only `plan.toml`).
- LOW: a name-validation gap in the wizard's `_verify_config`; start.sh prefixes NAME from the raw basename (the fingerprint still follows realpath); other LOW items in `docs/BACKLOG.md`.
- **Owner state migration:** the old state at `~/.local/state/devdeck-harness/{demo,bootstrap}` is name-based (no `owner.json`), so after upgrading it will be treated as legacy and the tool will refuse to auto-adopt it. The owner must adopt it manually (see the release checklist) to keep the old progress.
