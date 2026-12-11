# `devdeck_harness` package

The `dh` CLI and runner. Python 3 standard library only (`sqlite3`,
`subprocess`, `tomllib`, `json`, `hashlib`). Entry point: `bin/dh` →
`devdeck_harness.cli.main` (`python3 -m devdeck_harness` works too).

## Responsibility

Deterministic orchestration of external AI CLIs: load and validate
`harness/harness.toml` + `harness/plan.toml`, seed the SQLite journal, run
coder attempts in sandboxed worktrees, execute quality gates, obtain an
independent review, apply acceptance rules, and integrate by fast-forward.
The package contains **no model inference of its own** — coders and the
reviewer are external CLIs invoked as subprocesses.

## Modules

| Module | Role |
| --- | --- |
| `cli.py` | `dh` argument parsing and subcommands (`init`, `setup`, `plan`, `run`, `stop`, `status`, admin commands, `watchdog`, `canary`); onboarding wizard (Recommended/Custom); reviewer wiring. |
| `config.py` | `load_harness` / `load_plan` validation (fail-closed), plan digest, TOML rendering/merging that preserves existing project config. |
| `runner.py` | The loop: pick → prepare → code → scope → gates → review → decide → integrate → clean. Coder-entry translation (`_coder_entries`), allowlist enforcement, effort binding, journal observability writes. |
| `runner_state.py` | Journal status transitions, decision opening/answering, interrupted-attempt recovery. |
| `chain.py` | Fallback/cooldown/tier-up policy over classified outcomes; per-model provider state (OpenCode models keyed as `opencode-free\|<model>`). Counted outcomes: `IMPL_FAIL`, `TIMEOUT`, `SCOPE`. |
| `adapters.py` | Coder adapter interface + registry (`fake`, `claude-haiku`, `opencode-free`, `agy`), sandbox command construction, failure classification, per-model effort validation. |
| `generic_adapter.py` | Config-declared CLI adapter (`name` + `command_template` + quota/auth error patterns) — the T19 generic path. |
| `detect.py` | Best-effort CLI detection on `PATH`, login hints (config-file existence / harmless probes, contents never read), and OpenCode model discovery (`opencode models`). |
| `ranking.py` | Pure ranking over the shipped `models.toml`: eligibility (detected + verified login or explicit authorization), journal-history demotion, discovered-model matching. |
| `models.toml` | Shipped catalog: model, CLI, rank (lower = stronger), role fit, verified effort levels. Updated per release from public leaderboards; coder entries name only runnable models. |
| `review.py` | Reviewer: read-only copy, `claude` invocation with JSON schema, acceptance filtering (non-citing findings → follow-up/backlog), sensitive-path `opus` escalation policy, reviewer model/effort validation. |
| `journal.py` | SQLite schema v4 (WAL, `synchronous=FULL`), additive migrations, seeding, `TASKS.md` rendering, read-only snapshot for `dh status --json`. |
| `gates.py` | Quality-gate execution in the candidate worktree (sandbox-wrapped by default), leftover-process reaping, `PASS`/`FAIL`/`BLOCKED`/`NOT_RUN` records. |
| `scope.py`, `safegit.py`, `worktree.py`, `worker.py` | Write-scope enforcement, trusted git invocation (never trusts the worktree's `.git`), attempt worktree lifecycle, worker diff capture. |
| `secretscan.py`, `integrate.py` | Pre-integration token-shaped/binary-patch refusal; runner-only fast-forward integration. |
| `decide.py`, `decision_*.py` | R7 budget / R8 one-round / R9 loop-check decision function; decision-file write/validate/deadline handling. |
| `watchdog.py`, `watchdog_rules.py`, `wake.py`, `disk.py` | Token-free watchdog alarms, optional supervisor wake (off by default, ≤3/day), disk guard thresholds. |
| `terminal.py`, `projectdetect.py` | Terminal prompt helpers for the onboarding wizard; project/language/branch detection used by `dh init` scaffolding. |
| `canary.py` | Deterministic end-to-end proof with a fake adapter/reviewer (`dh canary`). |

## Public interfaces

- CLI: `dh [--repo REPO] [--state-dir DIR] <subcommand>` — see `dh --help`
  and the root README. Global options precede the subcommand.
- `config.load_harness(path)` → validated dict (`project`, `gates`,
  `chain`, `disk`, `roles`, `effort`, `coder_order`, `allow_clis`,
  `approved_models`, `coder_effort`, `review`). Raises `ConfigError`
  naming the offending field.
- `config.load_plan(path, harness, repo_root)` → `{task_id: spec}` with
  graph validation (unknown deps, cycles, escaping scope, unknown gates).
- `journal.snapshot(conn)` → the stable `dh status --json` document
  (`docs/STATE_API.md`).
- Adapter contract (`adapters.Adapter`): `available()`, `run(brief,
  workdir, cap_s)`, `classify(exit_code, stdout, stderr)`, optional
  `validate_effort()` / `command(brief)`. The runner owns the diff.

## Invariants

- Only `dh` writes the journal; each state change is one transaction plus
  one `events` row. Admin commands back up the journal before changing it.
- `dh run` refuses a plan whose digest differs from the approved one.
- Coders/gates run sandboxed with no credentials and no push access;
  auto-approve flags exist only inside that sandbox.
- An attempt row's `provider`/`model` and `coder_model_requested`/
  `coder_effort_requested` describe the **coder** (schema v4: recorded once
  at prepare time, never overwritten by review; a `null` coder effort on a
  `recorded` row means the provider default was explicitly selected). The
  attempt's `reviews` row carries the **reviewer** metadata
  (`reviewer_model_requested`/`reviewer_model_effective`/
  `reviewer_effort_requested`: requested model, effective model after any
  authorised escalation, requested effort). All are requested/selected
  values — token columns stay `NULL` unless a provider reports them. The
  legacy `model_requested`/`model_effective`/`effort_requested` keys stay
  exposed verbatim for existing consumers; pre-v4 rows are marked
  `metadata_status = legacy_ambiguous` (coder effort lost to the old
  review overwrite, never fabricated).
- Planner/supervisor roles are configuration-only: stored and suggested,
  not consumed by the runner.
- Detected ≠ runnable; discovered ≠ available; a `-free` suffix proves no
  pricing. Efforts are validated per exact model before inference.

## Tests

`tests/` at the repo root (`PYTHONDONTWRITEBYTECODE=1 python3 -m unittest
discover -s tests`). Adapter/runner tests use fakes and recorded fixtures —
no test calls a real LLM or the network. Relevant suites: `test_config`,
`test_effort`, `test_t19_closure`, `test_detect`, `test_ranking`,
`test_journal*`, `test_runner*`, `test_review*`, `test_chain`,
`test_canary`, `test_t11_*`.

## Limitations

Known onboarding limitations (some menu errors cancel the wizard,
inconsistent Enter behaviour in menus, default-coder effort skip) and the
journal-semantics note above are documented in the root README
("Roadmap and limitations") and `docs/BACKLOG.md`. Deferred features
(context packages, quota optimization, adaptive effort, token analytics)
are not implemented here.
