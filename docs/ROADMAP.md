# devdeck-harness — Roadmap

Status: T1–T8 complete (owner-approved 2026-12-10; frozen acceptance criteria per DESIGN R11), plus T19 (model management) and T11 (onboarding/terminal UX) implemented. Deferred items below are **not** complete — see `README.md` §Roadmap and limitations. This file is historical task text; the shipped behaviour is described in `README.md`.

## Rules for every task

- Python 3 standard library only; no installs. Code in `devdeck_harness/`, tests in `tests/`.
- Test command (the gate for every task): `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests` → PASS.
- Workers and adapters are tested with a **fake adapter** and recorded output fixtures; no task's
  tests call a real LLM or the network.
- Porting from DevCheck is read-only: copy from `~/Github_Project/DevCheck-runner`, never edit it.
- Before copying external code, record its licence in `docs/THIRD_PARTY.md`; if unknown, borrow the idea only.
- Each task ends with a local commit and a 5-item report in Vietnamese.

## MVP (8 tasks)

MVP done = `dh run` takes a tiny demo project (`examples/demo/`) with 3 tasks through code → gates →
review → integrate, unattended, with real `claude-haiku` and `opencode-free` adapters available, and
the watchdog and decision files working.

### T1 — Skeleton, config and plan loader
Deps: none. Size: small.
- [ ] `dh --help` lists subcommands `init, plan, run, stop, status, grant, accept, block, note, requeue, decide, watchdog, canary`, each stub exiting 2 with "not implemented" except those done here.
- [ ] `harness.toml` and `plan.toml` parsed with `tomllib`; invalid files (unknown task in deps, cycle, missing scope, unknown gate set, path escaping the repo) are rejected with a message naming the field. One test per case.
- [ ] `dh plan digest` prints the SHA-256; `dh plan approve` records it; `dh run` refuses a plan whose digest differs from the approved one (test).
- [ ] `examples/demo/` contains a valid plan with 3 tasks and gate commands that need only `python3`.

### T2 — Journal and admin commands
Deps: T1. Size: medium.
- [ ] Creates the schema of DESIGN §3.2 with `meta.schema_version = 1`; WAL and `synchronous=FULL`; reopening is idempotent (test).
- [ ] `seed` adds new plan tasks as TODO and never changes existing rows (test).
- [ ] `grant`, `accept --evidence`, `block --reason`, `note`, `requeue [--candidate PATCH]` each: take the lock, write `journal-backup-<ts>.db`, validate (e.g. `accept` refuses when the latest gate run is not PASS; `grant` refuses a second grant), change state in one transaction and write exactly one `events` row (tests for each, including the refusals).
- [ ] `dh status` prints tasks, attempts and open decisions; `--json` output is stable and documented in `docs/STATE_API.md`.
- [ ] `TASKS.md` is regenerated from the journal; regenerating twice gives identical bytes (test).
- [ ] A second process opening the journal with `?mode=ro` while the runner writes reads consistent data (test).

### T3 — Worker adapters and failure classifier
Deps: T1. Size: medium.
- [ ] `Adapter` interface as DESIGN §4.1; adapters `fake`, `claude-haiku`, `opencode-free`; `agy` present, `available()` false when the binary is missing.
- [ ] Every adapter runs with `stdin=/dev/null`, inside its worktree, with an environment that contains no `GH_TOKEN`, `GITHUB_TOKEN`, `SSH_AUTH_SOCK` or `ANTHROPIC_API_KEY` (test inspects the env passed to `subprocess`).
- [ ] `classify()` maps recorded fixtures to `OK, IMPL_FAIL, QUOTA, RATE_LIMIT, OUTAGE, AUTH, STARTUP, TIMEOUT`; at least one fixture per outcome per real adapter (fixtures may be hand-written from documented error text; mark them so).
- [ ] An adapter never reports a diff; the runner takes `git diff` from the worktree (test: worker claims a change it did not make → no diff → `IMPL_FAIL`).

### T4 — Fallback chain, cooldowns and time caps
Deps: T2, T3. Size: medium.
- [ ] Chain per task size read from `harness.toml`; first eligible provider is chosen (`available()` and not in cooldown).
- [ ] Outcome table of DESIGN §4.2 implemented: counted vs. not counted, cooldown lengths, doubling with a maximum, `AUTH`/`STARTUP` disable the provider and open a decision; one test per row.
- [ ] Two counted failures on one provider move the next attempt one tier up (test).
- [ ] An attempt over its cap is killed as a whole process group within 10 s of the cap, recorded `TIMEOUT`, counted, and its partial diff kept as `diff.patch` (test with a fake worker that sleeps and spawns a child; no child survives).
- [ ] No eligible provider → task waits without consuming budget; no runnable task → loop pause with a decision file (test).

### T5 — Worktrees, scope check and gate runner
Deps: T2. Size: medium.
- [ ] Each attempt gets a clean `git worktree` at the integration head under `attempts/<task>/<n>/work`; it is removed afterwards while `diff.patch`, logs and `brief.md` remain (test).
- [ ] Changed paths outside the write scope, absolute paths, `..` or symlinks escaping the scope → `SCOPE` failure, counted (port of `writable_path`; tests).
- [ ] Gate sets from `harness.toml` run in order with a cap; results PASS / FAIL / BLOCKED (command not found) / NOT_RUN (after an earlier FAIL) stored in `gate_runs` with the exact command and a log path (tests for all four).
- [ ] Gate config and the plan are outside every write scope; an attempt that modifies them fails `SCOPE` (test).
- [ ] Leftover processes started by a gate are detected and reported; the gate result becomes FAIL (test).
- [ ] Disk guard: below `clean_gb` delete shared/private build dirs of DONE tasks only; below `stop_gb` open a loop decision and refuse to start the task (test with an injected free-space function).

### T6 — Reviewer and acceptance rules
Deps: T5. Size: medium.
- [ ] Review runs only when all gates PASS; on a `chmod -R a-w` copy; the reviewer command has read-only tools only (test inspects argv; test that a write attempt in the copy fails).
- [ ] Reply must match the review JSON schema (ported `REVIEW_SCHEMA`); invalid or missing reply → `UNAVAILABLE`, not counted, task waits (tests).
- [ ] Findings citing no acceptance item, regression or security issue become `FOLLOW-UP` and go to `backlog` (port of `apply_acceptance`; tests).
- [ ] One-round rule (R8), loop check (R9), budget and +1 grant (R7) implemented as a pure decision function with a table-driven test covering every branch, including "never accept with failing gates / open external security finding / unfixed regression".
- [ ] Reviewer model is `sonnet` by default and `opus` when the diff touches paths listed under `sensitive_paths` in `harness.toml` (test).

### T7 — Runner loop, integration and unattended start
Deps: T4, T5, T6. Size: medium.
- [ ] `dh run` loops pick → prepare → code → scope → gates → review → decide → integrate → clean, reading the `stop` marker and decision answers between steps; `dh stop` ends it after the current step (test).
- [ ] Only the runner integrates, by fast-forward of the integration branch; a branch moved by someone else stops the run with an alarm instead of merging (test).
- [ ] Interrupted run (kill -9 mid-attempt) resumes with `dh run`: the attempt is `INTERRUPTED`, not counted, its partial diff kept (test).
- [ ] `scripts/start.sh` starts the runner as a transient user unit under `systemd-inhibit --what=sleep:idle` with `RuntimeMaxSec`; it is committed and documented in `docs/OPERATIONS.md` (Vietnamese section for the owner).
- [ ] `dh canary` runs the demo project end to end with the fake adapter and a fake reviewer: 3 tasks DONE, one passing through a REPAIR round, one BLOCKED → decision → answered → DONE; exits 0 (this is the MVP proof; it runs in the test suite).

### T8 — Watchdog and decision files
Deps: T2, T7. Size: medium.
- [ ] Decision request/answer files exactly as DESIGN §3.3, with `docs/STATE_API.md` describing both for the GUI; writes are atomic (temp + rename) (test).
- [ ] Answers are validated against `options`; an invalid answer is rejected with an event and the decision stays OPEN (test). Deadline → `default` applies, except kinds `spending`, `external_security`, `credentials`, which never default (test).
- [ ] `dh watchdog --once` raises each alarm kind of DESIGN §7 from a prepared state, once per kind + task (deduplicated) (tests); it uses no LLM and no network.
- [ ] `systemd/devdeck-harness-watchdog.{service,timer}` committed; `docs/OPERATIONS.md` shows the install command for the owner to run (not run by the harness).
- [ ] Supervisor wake is off by default; when enabled it calls a configured command at most `wake_per_day` times (test with a fake command).
- [ ] Manual check recorded in the task report: a real run of the demo with `claude-haiku` or `opencode-free` reaches DONE for at least one task (or NOT RUN with the reason if quota is empty).

## After the MVP (T19 and T11 implemented; remainder deferred)

T19 (model management) and T11 (`dh init` onboarding, `dh plan approve --start`, templates) are implemented — see `README.md`. The remaining rows are backlog, in an order still to be decided. Two further deferred directions tracked in `docs/BACKLOG.md` / owner notes: Deterministic Task Context Packages, leader quota optimization, adaptive reasoning effort, token usage analytics, model performance history beyond rank demotion, additional runtime adapters/role engines, and CLI UX polish. None of these is implemented. Planned onboarding limitations (wizard errors cancelling, inconsistent Enter behaviour, possible effort-selection skip when keeping the default coder, planner/supervisor without execution consumers) are documented in `README.md`.

| # | Task | Notes |
| --- | --- | --- |
| T19 | `dh setup` + generic adapter: (1) scan `PATH` for AI CLIs (claude, codex, opencode, gemini, agy, kimi, aider, ollama, ...) and check each login; (2) suggest the three "brain" roles (plan, review, supervisor = the strongest model available) and the coder order; the user edits, the result is saved to `harness.toml`; (3) a generic adapter: any CLI declared in the toml (command + quota/auth error patterns), configurable reviewer; (4) ranking from `models.toml` (from public leaderboards, updated with each release) plus automatic demotion from PASS/FAIL history in the journal — no benchmark runs | Owner decision 2026-12-10 (DESIGN §11.9). First after the MVP. |
| T9 | AGY adapter: real-run verification and quota reader (`agy usage`) | Owner decision 2 (corrected): AGY replaces Gemini CLI. |
| T10 | Quota meters (`dh quota`, degrade to `unknown`) | DESIGN §8. |
| T11 | Templates: `dh init` writes generic `AGENTS.md`/`CLAUDE.md` + parameter block, `.claude/rules`, reviewer agent (from claude-code-templates `code-reviewer`), supervisor skills; `dh plan approve --start` (approve the plan and start the runner) | Unifies the three drifted DevCheck `CLAUDE.md` files. Second after the MVP (after T19). |
| T12 | Supervisor hooks: vendor selected `claude-code-templates` security / pre-tool hooks (block `sudo`, `rm` with relative globs, force-push) | Licence MIT; review each file. |
| T13 | Migrate DevCheck: import old `journal.db` (tasks/events) into schema v1, write DevCheck's `harness.toml` and gate sets | DevCheck becomes the first user. Only after the other session has finished. |
| T14 | Verifier kit: shared-build helper, WebDriver helpers, podman clean-install runner | From DevCheck `tools/devdeck_verify`. |
| T15 | Ollama tier for `small` tasks | Owner decision 1: later. |
| T16 | Codex adapter (port `exec_codex`) | Only if Codex credits return. |
| T17 | Two workers in parallel with disjoint scopes | Only if RAM and quota allow. |
| T18 | Telegram bot for the owner (status, decision answers) | Later (owner decision 2026-12-10). |
