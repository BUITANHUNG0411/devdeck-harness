# Backlog

Findings outside frozen acceptance criteria. Not done until scheduled.

## Release preflight (2026-12-11)

- RESOLVED (schema v4): journal observability semantics. The pre-v4 writer
  (`runner.py:_prepare` then `runner.py:_review`) overwrote coder
  model/effort on the attempt row with reviewer values after review.
  Schema v4 separates them permanently: coder requested model/effort live
  on `attempts.coder_model_requested`/`coder_effort_requested`, reviewer
  requested/selected model and requested effort live on the attempt's
  `reviews` row (`reviewer_model_requested`/`reviewer_model_effective`/
  `reviewer_effort_requested`); a review never overwrites coder metadata.
  Legacy `model_requested`/`model_effective`/`effort_requested` stay exposed
  verbatim for existing consumers; pre-v4 rows are marked
  `metadata_status = 'legacy_ambiguous'` (coder effort lost to the old
  overwrite — never fabricated), while a `recorded` row's `null` coder
  effort means the provider default was explicitly selected. Regression
  tests: `tests/test_journal_metadata.py`.
- Deferred features (not implemented): Deterministic Task Context
  Packages, leader quota optimization, adaptive reasoning effort, token
  usage analytics, model performance history beyond pass/fail rank
  demotion, additional runtime adapters/role engines, CLI UX polish.
- Onboarding limitations to fix in a later UX pass: some menu errors
  cancel the wizard; Enter behaviour inconsistent in menus; keeping the
  default coder may skip effort selection; planner/supervisor lack
  execution consumers.

## From S0 review
- test_ssh_agent_unreachable should assert rc==2 / "Error connecting" (now passes also when agent has no identities).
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
- Pause decision text says "có nhà cung cấp khả dụng" ("a provider is available") — wrong when providers are disabled.
- AUTH recorded twice opens two provider_disabled decisions; no alarm row on AUTH/STARTUP.
- RATE_LIMIT doubling never resets with time.
- A worker can escape the group kill with setsid (systemd-run --scope later).

## For T9 — AGY (owner decision 2026-12-10: not now; AGY in QUOTA until ~2026-12-15)
- SECURITY: ~/.gemini (config/mcp_config.json, plugins, skills, bin) and ~/.config/Antigravity are bound read-write into the sandbox; a coder could plant an MCP server/plugin that runs later outside the sandbox. Planned fix: `--overlay-src X --tmp-overlay X` for both, read-write bind only ~/.gemini/antigravity-cli; verify agy still runs.

## For T7 — review (owner decision 2026-12-10)
- LOOP: QUOTA / RATE_LIMIT / OUTAGE still scan long coder transcripts ("quota", "rate limit", "connection refused") → wrong cooldowns; apply the AUTH rule (stderr or short stdout).

## From S1 reviews (non-blocking)
- OUTAGE on coder text "Connection refused"/"status_code 500"; QUOTA on "limit reached" (self-ending cooldowns only).
- Missed AUTH forms: Google `"status":"UNAUTHENTICATED"`, ai-sdk `Unauthorized (statusCode: 401)` (fall to IMPL_FAIL, safe side).
- Sandbox wrapper errors (exit 64 no .git, bwrap execvp failure) classified IMPL_FAIL; wrapper timeout exit 124 races Python cap → IMPL_FAIL not TIMEOUT.

## From S2 reviews (non-blocking)
- Coder can reach the LAN (gateway 192.168.1.1) — outbound internet is by design; consider blocking RFC1918.
- stderr always trusted for AUTH; a CLI streaming its transcript to stderr could still mis-classify.
- pasta present but /dev/net/tun missing → pasta's own error, not exit 70 (still fails closed).
- PATH binds repeat in mountinfo (dedupe); `${PATH//:/ }` unquoted; test_home_has_no_host_sockets ignores rc; inbound-listener test port race.

## Must before T7 wiring (from T5/S4 reviews; loop/security, owner rule 2)
- safe_git has no timeout: a FIFO named .gitattributes/.gitignore or nested .git/HEAD hangs the runner. Add a default timeout.
- run_worker runs _git_diff before the scope check and `add -N .` writes gitlinks into the worktree index: T7 must call check_attempt_scope first.
- Set GIT_CONFIG_GLOBAL=/dev/null in safe_git so future lfs/filter settings in ~/.gitconfig cannot run on coder files.
- Pass the integration SHA as `base`, not "HEAD", so coder commits are not missed.
- Coders inside the sandbox cannot run git (worktree .git points to a hidden admin dir); coder-sandbox.sh comment still says "standalone clone".

- From T6 reviews: `decide()` R9 area check reads `area`, findings carry `file` — map in T7 or the R9 same-area rule never fires.
- From T6 reviews: T7 must pass `decide()` the verdict from `apply_acceptance` (not the raw reviewer verdict) and reset the verdict each attempt (stale UNAVAILABLE + failing gates → WAIT).
- From T6 reviews: `_safe_env` may strip what `claude -p` needs to log in → every real review UNAVAILABLE → task waits forever; check when wiring the reviewer (T7/T8).
- From T6 reviews: pass the review brief via stdin or after `--` (a brief starting with `-` becomes a flag); add `--permission-mode default` and `--strict-mcp-config` to the reviewer argv.

## From T5/S4 reviews (non-blocking)
- changed_paths_from_diff/_DIFF_HEADER unused by the runner (test-only) — remove.
- Leftover check misses processes that call setsid (cgroup / systemd-run --scope later).
- disk_guard / pick_next do not commit decision rows (caller must commit).
- run_gate_set ignores cap_minutes from config; cap is per command, not per set.
- fnmatch `*` matches across `/` in scope globs.
- Failed `git worktree add` leaves the attempt dir → retry of same n raises FileExistsError.
- Task ids not validated for path characters (disk guard rmtree paths).
- Ignored files are not reported by the scope check (matters if gates run in the worktree).
- Overrides test does not check status.submoduleSummary / core.pager / prefix settings.

## From T6 reviews (non-blocking)
- `run_review`: a FIFO/special file in the worktree makes `copytree` raise instead of returning UNAVAILABLE.
- `_cites_acceptance`: substring match is loose ("1" matches "AC-10"); prefer exact/ID match (errs toward blocking).
- `parse_review`: catch RecursionError on deeply nested JSON → UNAVAILABLE; `is_error: true` envelopes still parsed as OK.
- `follow_ups_to_backlog`: a finding with `text: None` now raises TypeError.
- `decide()`: R9 rows don't assert the reason, so R9 logic itself is untested; unknown verdict → REPAIR (WAIT safer).

## From S5 reviews (residual risks, owner-accepted design)
- secretscan is a regex list: base64/split/encoded tokens pass by design; Haiku's Read tool can read the credential; the sandbox network is on (needed for the API).
- An OAuth refresh inside the sandbox may rotate the refresh token and log out the host login (write-back fails: file is read-only).
- `\b` is Unicode-aware: a letter like "é" right before `AKIA…`/`ghp_…`/`xox…` stops the match.
- integrate.sh: the grep pipe hides the unittest exit code (pre-existing).

## From T7 reviews
- Fix in T8 (LOOP, owner rule 2): a coder/gate that overwrites the worktree `.git` file makes `_finish` crash on `worktree remove` before the outcome is saved → crash loop on every restart. Save first; fall back to prune + rm.
- Fix in T8 (LOOP, owner rule 2): gates writing `__pycache__` in a project without a matching `.gitignore` make every task fail as SCOPE (examples/demo has none; canary adds one). Run gates with PYTHONDONTWRITEBYTECODE=1 and/or add `.gitignore` to the demo.
- No test for the pre-integrate tree check (a reviewer editing the tree); `_scope_close` does not record which paths broke scope; saved diff lacks `--binary`.
- `loop_paused` decision never closed when a task becomes runnable; decision files written before commit; no events row for provider-state changes; leftover process-group members not killed after a normal worker exit.
- Reviewer/adapter exceptions end `dh run` with a traceback (recovered next run); a bad `sensitive_paths` ValueError is not caught.
- start.sh does not loop: after IDLE/WAIT/PAUSE the runner exits; resumption after an answer or cooldown needs a restart (T8 watchdog/start).
- OPERATIONS.md:32 says a RuntimeMaxSec-stopped attempt is "counted"; it is INTERRUPTED, not counted. Worktrees of interrupted attempts are not removed on recovery. `loop_paused` answers retry/stop are marked APPLIED but not acted on. No tests for the grant-corrected budget or the sandbox_gates default.

## After T19 (owner decision 2026-12-10)
- Automatic split mode: Haiku writes tests + signatures (one function per item, one file), a cheap
  coder (e.g. Beeknoee Nemotron, DESIGN §11.8) writes only the bodies; 2 failures → Haiku. See
  docs/CHEAP_MODEL_TRIAL.md.

## From T8 reviews (non-blocking)
- Review prompt: say BLOCKING acceptance findings need category ITEM (apply_acceptance downgrades others) and that acceptance_item omits the leading "- "; cli passes the whole coder brief as acceptance text (duplicated, includes scope lines) and an empty task title.
- test_gate_bytecode is masked when the outer gate sets PYTHONDONTWRITEBYTECODE; scope/_tree_unchanged exception paths untested.
- Watchdog unit name skips start.sh's character filter; `dh run` started without systemd gives a false runner_inactive alarm; leftover_pids always empty in the CLI; over-cap attempts only alarm (no kill/TIMEOUT); dedup is permanent per kind+task.
- Plan task ids not validated ('/' breaks open_decision after the DB insert); wake.py fixed temp name, corrupt wake-count.json raises; malformed hand-edited deadline makes read_answers raise.

## From the final overall review (non-blocking)
- disk_guard is never called by Runner/`dh run` (stop_gb works only as a function) — wire before pick.
- `dh run` seeds tasks only into an empty journal; tasks added to the plan later are never seeded.
- No runner-level test for binary/file-name secret cases; `--ignore-submodules=all` hides gitlinks from the scan (scope should refuse them); secret-blocked attempt closes as "OK" (a SECRET outcome would be clearer).
- Docs: decision id examples (STATE_API.md, DESIGN §3.3) lack the `-<provider>` suffix of provider_disabled ids; assert provider names contain no "/".

## Must fix before installing the watchdog (found 2026-12-10)
- `systemd/devdeck-harness-watchdog.service` runs `dh --repo ~/Github_Project/devdeck-harness watchdog --once`, but the harness repo has no `harness/harness.toml` → rc=1 every 2 min. The unit needs the PRODUCT project path (e.g. a template unit `devdeck-harness-watchdog@.service` or an EnvironmentFile with DH_REPO); install script must take the project path.

## Audit backlog (independent Claude Opus audit, 2026-12-11) — DEFERRED

Recorded verbatim from the audit; NOT implemented in the F-01/F-03/F-09 hotfix
(feature freeze). Each item keeps its audit ID and severity.

MEDIUM:
- F-02: escaping symlink scope enforcement.
- F-04: stderr provider failure misclassification.
- F-05: acceptance file protection.
- F-06: reviewer lacks OS-level sandbox isolation.
- F-07: future journal schema version downgrade.
- F-08: approval digest excludes acceptance contents.

LOW:
- F-10: fresh/migrated metadata_status default mismatch.
- F-11: overly permissive acceptance citation matching.
- F-12: incorrect security script comment.
- F-13: missing pasta classified as gate failure.
- F-14: writable persistent provider state.
- F-15: inaccurate escaping symlink documentation.

Also deferred: orphaned review-copy cleanup after SIGKILL (a killed runner
can leave a stale review copy under `<state_dir>/attempts/`; cleanup runs on
the next start at the earliest).

Resolved by this hotfix (for reference): F-01 (HIGH, state collision between
same-named repositories — fingerprint state dirs + `owner.json` binding),
F-03 (MEDIUM, `dh status` opened the journal writable and silently
migrated it — now `connect_readonly`), F-09 (LOW, unsafe `project.name`
accepted as a path component — now validated in `load_harness`).

## From the install.sh reviews (non-blocking)
- install.sh: refuse a project path ending in a space (systemd trims env values → timer would fail); NAME collisions (`a.b` vs `a-b`) silently overwrite the env file; no cleanup trap for the temp env file; error message should list allowed characters.
- ROADMAP.md / DESIGN.md still name the old non-template watchdog units.
