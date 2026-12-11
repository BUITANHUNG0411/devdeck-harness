# DevDeck Harness

DevDeck Harness is a deterministic, local-first, provider-agnostic AI
development orchestrator. **The harness is the hands; external AI CLIs are
the brains.** It does not pretend to be another AI model: it plans nothing
by itself, writes no code by itself, and calls no model API directly. It
runs whatever coding CLIs you install and log in to — `claude`, `opencode`,
`agy` — inside a sandbox, checks their work with your own quality gates and
an independent reviewer, and only then integrates. Everything it does is
recorded in a local SQLite journal you can audit at any time.

> Status: MVP complete (T1–T8), plus T19 (model management) and T11
> (onboarding / terminal UX). This README describes the implementation as
> it exists today, not an aspiration. See [Roadmap and limitations](#roadmap-and-limitations).

## Product philosophy

An AI coding loop that nobody can audit is just hope with a prompt. DevDeck
Harness exists so a non-technical owner can let cheap AI coders work
unattended on a real project without giving up control:

- **Deterministic state.** One SQLite journal (`journal.db`, WAL,
  `synchronous=FULL`) is the single source of truth for every task, attempt,
  gate result, review and decision. Same journal + same plan ⇒ same next
  step. No hidden chat history, no "the agent said so".
- **Quality gates you own.** Every candidate must pass the project's own
  test/build commands (`harness.toml` gates) before anything else. The
  runner takes the diff from git, never from the worker's report, and a
  missing tool is `BLOCKED`, never a pass.
- **Independent review.** A separate, read-only reviewer invocation judges
  a gate-passing candidate against the frozen acceptance list. Findings
  that cite no acceptance item, regression or security issue never block;
  they become follow-ups. No review means no accept.
- **Controlled integration.** Only the runner integrates, by fast-forwarding
  the integration branch. Workers never merge, never push, and can only
  write inside their task's declared scope.
- **Owners decide, files answer.** Anything the harness cannot decide
  (budget grants, sensitive escalation, provider outages) becomes a
  decision file with options, a recommendation and a default — never an
  interactive prompt the loop waits on.

## Architecture

```
 owner (answers decision files)        DevDeck GUI (later, read-only)
          │                                      │
          ▼                                      ▼
 ┌────────────────── state dir ──────────────────────────────┐
 │ journal.db   decisions/*   attempts/<task>/<n>/   stop     │
 └──────▲───────────────▲──────────────────▲─────────────────┘
        │ writes        │ reads            │ reads (stop marker)
   ┌────┴─────┐   ┌─────┴──────┐    ┌──────┴────────┐
   │ dh run   │   │ watchdog   │    │ dh status     │
   │ (Runner) │   │ (no LLM)   │    │ (read-only)   │
   └────┬─────┘   └────────────┘    └───────────────┘
        ├─► coder CLIs (bwrap sandbox, auto-approve inside only)
        ├─► quality gates (project commands, candidate worktree)
        └─► reviewer (claude, read-only copy, JSON verdict)
              │
              └─► integrate: fast-forward integration branch (runner only)
```

| Component | File(s) | Role |
| --- | --- | --- |
| CLI `dh` | `devdeck_harness/cli.py`, `bin/dh` | Subcommands: `init`, `setup`, `plan`, `run`, `stop`, `status`, `grant`, `accept`, `block`, `note`, `requeue`, `decide`, `watchdog`, `canary`. Python 3 standard library only. |
| Project config | `harness/harness.toml`, `devdeck_harness/config.py` | Project name, integration branch, gates, disk thresholds, roles, efforts, coder order, approvals. Validated fail-closed at load. |
| Task plan | `harness/plan.toml`, `config.load_plan` | Task graph: id, title, deps, write scope, gate sets, size, acceptance file. SHA-256 digest must match the approved one. |
| Plan approval | `dh plan digest` / `dh plan approve [--start]` | Records the digest in the journal; `dh run` refuses a changed plan. |
| Runner | `devdeck_harness/runner.py`, `runner_state.py` | pick → prepare → code → scope → gates → review → decide → integrate → clean. Reads the `stop` marker and decision answers between steps. |
| Coder adapters | `devdeck_harness/adapters.py`, `generic_adapter.py` | One interface per CLI: `fake`, `claude-haiku`, `opencode-free`, `agy`, plus a config-declared generic adapter. Each runs with `stdin=/dev/null`, a scrubbed environment and a time cap. |
| Model discovery & catalog | `devdeck_harness/detect.py`, `models.toml` | Detects CLIs on `PATH`, probes login state, and (OpenCode only) discovers model IDs. Shipped catalog with ranks, role fit and verified efforts. |
| Model selection & routing | `devdeck_harness/ranking.py`, `chain.py`, `runner._coder_entries` | Recommended ranking, journal-history demotion, ordered fallback with per-model cooldown/disable/tier-up. |
| Quality gates | `devdeck_harness/gates.py` | Runs configured commands in order; records `PASS` / `FAIL` / `BLOCKED` / `NOT_RUN` with the exact command and a log path. |
| Reviewer | `devdeck_harness/review.py` | Fresh `claude` invocation on a write-protected copy; read-only tools; JSON-schema verdict; sensitive-path escalation to `opus` only when explicitly authorised. |
| SQLite journal | `devdeck_harness/journal.py` | Schema v4, WAL, `synchronous=FULL`, additive migrations. `dh status --json` is the stable read API (`docs/STATE_API.md`). |
| Decision system | `decision_files.py`, `decision_validate.py`, `decision_deadline.py`, `runner_state.py` | Atomic request/answer files, validation, deadlines with defaults (never for `spending` / `external_security` / `credentials`). |
| Sandbox & write scope | `scripts/coder-sandbox.sh`, `scope.py`, `safegit.py`, `worktree.py` | `bwrap` isolation: host read-only, only the attempt worktree writable, no credentials, no push access. Changed paths outside the task scope fail the attempt. |
| Git integration | `devdeck_harness/integrate.py`, `secretscan.py` | Runner-only fast-forward; refuses if the branch moved or the diff contains token-like additions or a binary patch. |
| Watchdog | `devdeck_harness/watchdog.py`, `watchdog_rules.py`, `wake.py`, `systemd/` | Token-free alarms every 2 min; desktop notification; optional supervisor wake (off by default, max 3/day). |

One attempt, step by step:

```mermaid
flowchart TD
    A[Pick ready task] --> B[Worktree at integration head]
    B --> C[Coder CLI in sandbox]
    C --> D{Scope check}
    D -- fail --> F[Counted failure → retry / tier-up / grant]
    D -- pass --> E[Gates PASS?]
    E -- FAIL --> F
    E -- BLOCKED --> G[Task BLOCKED + decision]
    E -- PASS --> H[Independent review]
    H -- ACCEPT --> I[Integrate fast-forward → DONE]
    H -- REPAIR --> J[Repair round / owner decision]
    H -- UNAVAILABLE --> K[Wait, not counted]
    F --> A
```

## Quick start

Requirements: Python 3.11+ (standard library only — nothing to install),
`git`, and at least one AI CLI logged in (`claude`, `opencode` or `agy`).
`bwrap` (bubblewrap) is required for sandboxed coder and gate execution.
`scripts/install.sh` links `bin/dh` into `~/.local/bin` and can install the
watchdog timer for a project.

### 1. Prepare a repository

```bash
git init my-app && cd my-app
git config user.email you@example.com && git config user.name You
git commit --allow-empty -m "initial commit"
```

An initial commit on the integration branch is **required**: onboarding
refuses to approve a plan whose integration branch has no commit (unborn
`HEAD`), and `dh run` needs a base commit to create attempt worktrees.

### 2. Run `dh init`

```bash
dh --repo . init                # interactive wizard
dh --repo . init --non-interactive --yes --mode recommended   # scripted
dh --repo . init --non-interactive --yes --mode custom \
    --reviewer haiku --effort-reviewer low \
    --coder opencode/deepseek-v4.1-flash-free
```

`--repo` and `--state-dir` are global options and come **before** the
subcommand (`dh --help`).

- **Recommended** ranks the models your detected, logged-in CLIs can run
  from the shipped catalog (`models.toml`), demoted by journal history, and
  pre-fills planner/reviewer/supervisor and the coder order. You confirm or
  edit; nothing is written until you confirm.
- **Custom** lets you pick the exact reviewer, planner, supervisor, ordered
  coders and per-model efforts yourself.

Both modes detect CLIs on `PATH` and check login state first. A detected
CLI whose authentication is unknown is shown but never auto-recommended;
authorize it explicitly with `--allow-unverified-clis <cli>` (or
interactively). Discovered models that are not in the catalog need explicit
approval: `--approve-model <model-id>` (repeatable) or the interactive
prompt. An unknown-cost discovered model is never silently selected
(`dh setup --approve-model`).

Re-running `dh init` or `dh setup` on an existing project preserves
everything else in `harness.toml`: only `[roles]`, `[effort]`,
`[coder_chain]` and `[review]` are replaced/merged; gates, disk and other
tables survive. See [Configuration](#configuration-reference).

### 3. Configure quality gates

`dh init` scaffolds a default `unit` gate from project detection. Edit
`harness/harness.toml` to match your project, e.g.:

```toml
[gates.unit]
commands = ["node --test"]
cap_minutes = 5
```

### 4. Prepare a task plan

Write `harness/plan.toml` (see [Live example](#live-example-observed-not-simulated) below) and one
acceptance file per task. Tasks need: `id`, `title`, `deps`, non-empty
`scope` (paths inside the repo), `gates` (names defined in `harness.toml`),
`size` (`small`/`medium`/`large`) and `acceptance` (path to the checklist).

### 5. Approve and start

```bash
dh --repo . plan digest
dh --repo . plan approve            # or: dh --repo . plan approve --start
dh --repo . run
```

`dh run` refuses (exit 3) when no plan is approved or the plan file changed
since approval. For unattended runs use `scripts/start.sh <repo> [hours]`,
which starts the runner as a transient systemd user unit under
`systemd-inhibit --what=sleep:idle` with a `RuntimeMaxSec` cap (see
`docs/OPERATIONS.md`).

### 6. Inspect, stop, resume

```bash
dh --repo . status                  # tasks, attempts, open decisions
dh --repo . status --json           # stable machine-readable state
dh --repo . stop                    # takes effect after the current step
dh --repo . run                     # resume: interrupted attempts are
                                    # marked INTERRUPTED (not counted),
                                    # partial diffs kept
```

`dh run` prints one of `IDLE` / `WAIT` / `PAUSE` / `STOPPED` when it
stops; exit code 5 means `ALARM`. Admin commands (`grant`, `accept
--evidence`, `block --reason`, `note`, `requeue [--candidate PATCH]`) take
the state lock, write a journal backup first, and record exactly one event
per change.

## Live example (observed, not simulated)

The deterministic canary (`dh canary`, fake adapter) proves the loop
offline. The observed live smoke below used a real `opencode` coder and a
real `claude` reviewer end-to-end (2026-12-11). Only one live task was
exercised; real-provider fallback and quota behaviour are separate
acceptance scenarios.

Project: JavaScript / Node.js, integration branch `develop`, gate
`node --test`.

`harness/plan.toml`:

```toml
[[task]]
id = "T-1"
title = "Implement multiplication"
deps = []
scope = ["src/math.js", "test/math.test.js"]
gates = ["unit"]
size = "small"
acceptance = "acceptance/T-1.md"
```

`harness/harness.toml` (Custom onboarding):

```toml
[project]
name = "haha"
integration_branch = "develop"

[gates.unit]
commands = ["node --test"]
cap_minutes = 5

[roles]
planner = "opus"
reviewer = "haiku"
supervisor = "opus"

[effort]
reviewer = "low"

[coder_chain]
coder_order = ["opencode/deepseek-v4.1-flash-free"]
allow_clis = ["opencode"]

[review]
allow_sensitive_escalation = false
```

Run: `dh plan approve` → `dh run`. Outcome, read back from the journal in
read-only mode: task `T-1` `DONE`, one code attempt (`OK`, 0 counted
failures), four gate tests passed, one review record (`ACCEPT`), only
`src/math.js` changed, integration commit `4f9b501` on `develop`.

> **Journal semantics note.** On that attempt row, `model` and the
> `coder_*` fields describe the **coder**
> (`opencode/deepseek-v4.1-flash-free` with `coder_effort_requested = null`:
> no effort was configured, so the provider default was explicitly
> selected and nothing was passed to its `--variant`), while the
> `reviewer_*` fields describe the **reviewer** (`haiku`, effort `low`)
> that reviewed this code attempt. Since schema v4 coder and reviewer
> metadata are stored separately (coder on the attempt, reviewer on the
> attempt's review row) and a review never overwrites coder metadata.
> The legacy `model_requested` / `model_effective` / `effort_requested`
> keys are still exposed verbatim for existing consumers: pre-v4 rows
> keep whatever the old writer left there (reviewer values overwrote the
> coder values after review), and `metadata_status = legacy_ambiguous`
> marks those rows whose coder effort was lost — it is never fabricated.
> All of these are requested/selected values, never observed token usage
> or provider-observed execution.

For an offline walkthrough use the bundled demo instead:
`examples/demo/` (3-task Python plan, `python3 -m unittest` gate) — see
`examples/demo/README.md`.

## Models and providers

**Detected ≠ runnable, discovered ≠ available, `-free` ≠ verified pricing.**
Detection reports CLIs on `PATH` and a best-effort login hint; only CLIs
with a real runtime adapter can run as coders, and only the `claude` binary
runs the reviewer. Discovery (`opencode models`) lists model IDs the CLI
claims to offer — it does not prove the model will answer a live request.
A `-free` suffix in a model name proves nothing about verified pricing;
the harness never infers prices or token limits.

| | Implemented (runnable today) | Configuration-only | Not implemented |
| --- | --- | --- | --- |
| Coder CLIs | `claude` (via `claude-haiku` adapter, aliases `haiku`/`sonnet`/`opus`), `opencode` (`opencode-free` adapter, any catalog/approved model with verified variants), `agy` (`agy` adapter) | `codex`, `ollama` (detected; named in legacy chains; no runtime adapter) | — |
| Reviewer | `claude` binary only, aliases `haiku`/`sonnet`/`opus`, optional `--effort` | — | Other reviewer CLIs |
| Planner / supervisor | — | Stored in `[roles]` / `[effort]`; suggested by `dh setup`; **no runner consumer** | Autonomous planning/supervision |

- **Catalog.** `devdeck_harness/models.toml` ships ranks (lower = stronger),
  role fit and verified effort levels. Claude aliases accept
  `low, medium, high, xhigh, max`; OpenCode variants are per exact model
  (e.g. `opencode/deepseek-v4.1-flash-free`: `low, high, max`). An explicit
  effort for an unsupported pair is rejected **before inference** (task
  pauses with a decision file), never guessed. Absent effort = the CLI's
  own default; legacy commands are unchanged.
- **Recommended ranking.** Eligible = CLI detected **and** login verified
  (or explicitly authorized). Journal history demotes a coder by one
  position per net implementation failure (`fail − pass`, implementation
  outcomes only — quota/auth/network never demote).
- **Custom selection.** Exact model identity matters: in `coder_order` a
  model is the unit of routing, cooldown, disable and tier-up. A model
  whose metadata names a CLI with no adapter (or whose CLI is outside
  `allow_clis`) is dropped, never rerouted through another CLI; if every
  entry is dropped the loop pauses instead of falling back.
- **Unknown models.** `dh setup`/`dh init` match discovered IDs against
  the catalog. Unknowns carry no invented metadata and need explicit
  approval (`--approve-model`), persisted as
  `[[coder_chain.approved_models]]` with their explicit `cli`. They run
  only through `opencode-free` (when `cli = "opencode"`) with no verified
  effort claim — an explicit effort is rejected.
- **Fallback & retry accounting.** Ordered fallback on classified outcomes
  only. `IMPL_FAIL` / `TIMEOUT` / `SCOPE` are *counted* against the task
  budget (default 6; 2 counted failures on one model tier the next attempt
  up). `QUOTA` cools down 6 h (or the provider's reset time);
  `RATE_LIMIT` / `OUTAGE` cool down 15 min doubling to 2 h; `AUTH` /
  `STARTUP` disable the model and open a decision. Counted failures are
  **not token usage** — token columns stay `NULL` unless a provider reports
  them, and the harness never invents them.
- **Allowed coder CLIs.** `[coder_chain].allow_clis` (absent/empty =
  unrestricted) filters every identity by its resolved CLI binary; a chain
  emptied by the filter pauses — it never widens to a disallowed CLI.
- **Reviewer escalation.** A diff touching `sensitive_paths` (top-level
  list in `harness.toml`) requires the stronger `opus` reviewer. That
  switch happens only with explicit `[review].allow_sensitive_escalation =
  true`; otherwise the runner pauses with a decision file — it never
  silently downgrades or switches models.

## Configuration reference

`harness/harness.toml` is parsed with `tomllib` and validated fail-closed
(`devdeck_harness/config.py`): unknown roles, bad efforts, empty gates,
malformed chains/approvals all raise `ConfigError` naming the field.

| Key | Meaning |
| --- | --- |
| `[project] name` (required) | Project name. Optional `integration_branch` (default `main` in writers; the loader itself only requires `name` — onboarding and `dh run` require a real branch with a commit). |
| `[gates.<set>]` (≥1 required) | `commands` (non-empty list, run in order), `cap_minutes` (default 30). Gate names must match the plan. |
| `[disk]` | `clean_gb` (default 10), `stop_gb` (default 3, must be ≤ `clean_gb`). Checked before each task. |
| `[chain]` (legacy) | Per-size provider lists (`small`/`medium`/`large`) from `PROVIDERS = opencode-free, agy, claude-haiku, codex, ollama, fake`. Used when `coder_order` is absent. Defaults: small `opencode-free → agy → claude-haiku → ollama`; medium `agy → claude-haiku → opencode-free`; large `claude-haiku`. |
| `[roles]` | `planner` / `reviewer` / `supervisor` model names. Defaults: reviewer `sonnet`, others unset. Planner/supervisor have no runner consumer yet. |
| `[effort]` | Optional per-role effort: one of `low, medium, high, xhigh, max, minimal, none`. Absent = CLI default. |
| `[coder_chain].coder_order` | Ordered exact model names (routing identities). When present it replaces `[chain]` for every size. |
| `[coder_chain].allow_clis` | CLI allowlist (absent/empty = unrestricted). Invalid shapes fail closed. |
| `[coder_chain].models` | Per-coder-model effort map: `{ "<exact model>" = "high", ... }`. Validated per entry. |
| `[[coder_chain.approved_models]]` | Owner-approved discovered models: `{cli, model}` tables (explicit CLI identity stored). |
| `[review].allow_sensitive_escalation` | `bool`, default `false`. Authorises `opus` escalation on sensitive changes. |
| `sensitive_paths` (top-level) | Paths/globs that trigger the escalation policy. Read directly by the reviewer loader, not by `load_harness`. |

Valid starting points (portable — replace names/models with yours):

```toml
# 1. Claude-only
[project]
name = "my-app"
integration_branch = "main"

[gates.unit]
commands = ["python3 -m unittest discover -s tests"]
cap_minutes = 30

[roles]
reviewer = "sonnet"

[coder_chain]
coder_order = ["haiku"]
```

```toml
# 2. OpenCode coder + Claude reviewer (reviewer effort explicit)
[project]
name = "my-app"
integration_branch = "develop"

[gates.unit]
commands = ["node --test"]
cap_minutes = 5

[roles]
reviewer = "haiku"

[effort]
reviewer = "low"

[coder_chain]
coder_order = ["opencode/deepseek-v4.1-flash-free"]
allow_clis = ["opencode"]
```

```toml
# 3. Multiple OpenCode models with explicit approvals and per-model effort
[project]
name = "my-app"
integration_branch = "main"

[gates.unit]
commands = ["python3 -m unittest discover -s tests"]

[roles]
reviewer = "sonnet"

[coder_chain]
coder_order = ["opencode/deepseek-v4.1-flash-free", "opencode/some-other-model"]
models = { "opencode/deepseek-v4.1-flash-free" = "high" }

[[coder_chain.approved_models]]
cli = "opencode"
model = "opencode/some-other-model"
```

```toml
# 4. Mixed supported-CLI fallback (ordered; first eligible wins)
[project]
name = "my-app"
integration_branch = "main"

[gates.unit]
commands = ["python3 -m unittest discover -s tests"]

[roles]
reviewer = "sonnet"

[coder_chain]
coder_order = ["opencode/deepseek-v4.1-flash-free", "agy", "haiku"]
allow_clis = ["opencode", "agy", "claude"]
```

Existing projects: `dh setup` / `dh init` merge into the file atomically
and preserve `[project]`, `[gates]`, `[disk]`, `[chain]` and any previously
stored approvals/efforts except where you explicitly change them. Journal
schema migrations are additive (v1 → v2 → v3 add nullable columns; legacy
rows keep `NULL`; read-only opens of pre-migration DBs keep working).

## Execution and safety

- **Plan approval & digest.** `dh plan approve` stores the SHA-256 of
  `plan.toml` in the journal. `dh run` recomputes it and refuses on any
  mismatch (exit 3). Gate commands and the plan itself are outside every
  task write scope.
- **Write scope.** Each task declares `scope`; the scope check runs before
  gates **and again after gates** (a gate that writes outside scope fails
  the attempt). Absolute paths, `..`, escaping symlinks and tampered/nested
  `.git` are `SCOPE` failures (counted). The runner never trusts the
  worktree's own git metadata (`safegit.py`).
- **Isolated execution.** Coders and (by default) gates run under
  `scripts/coder-sandbox.sh` (`bwrap`): host read-only, only the attempt
  worktree writable, credentials hidden (one narrow exception: the
  `claude-haiku` adapter may bind the Claude login read-only, per DESIGN
  §11.7), no push access, no `GH_TOKEN` / `SSH_AUTH_SOCK` in the
  environment, `stdin=/dev/null`, whole process group killed at the cap
  (default 20 min; partial diff kept as `diff.patch`). This is strong
  isolation, **not a claim of absolute sandbox security**: the network is
  on (providers need it), secretscan is a regex list, and a worker can
  still try to exfiltrate its own worktree. Treat transcripts and logs as
  untrusted data.
- **Independent review.** Only gate-passing candidates are reviewed, on a
  `chmod -R a-w` copy, read-only tools, JSON-schema reply. Invalid/missing
  reply → `UNAVAILABLE` (task waits, not counted). Findings citing no
  acceptance item/regression/security issue become follow-ups → backlog.
- **Repair rounds & loop check.** `REPAIR` → one repair round; still
  `REPAIR` with gates passing → accept only by owner decision, findings to
  backlog. The loop check stops repairing when the blocking count does not
  drop or the same area fails twice. Never accept with failing gates, an
  open external security finding or an unfixed regression.
- **Failure classification & retries.** Outcomes: `OK, IMPL_FAIL, QUOTA,
  RATE_LIMIT, OUTAGE, AUTH, STARTUP, TIMEOUT, SCOPE, INTERRUPTED`. Only
  `IMPL_FAIL`/`TIMEOUT`/`SCOPE` count against the 6-failure budget (+1 by
  `dh grant`, once). Provider/infrastructure/review failures never count.
  Counted failures are attempt accounting, **not token usage**.
- **Quota & providers.** Exhaustion cools the model down (see Models) and
  tries the next eligible coder; with none eligible the task waits without
  consuming budget, and if nothing is runnable the loop pauses with a
  decision file. `AUTH`/`STARTUP` disable the model until the owner fixes
  it (decision `allow` re-enables).
- **Decisions & acceptance.** Owner questions are files (request JSON +
  Vietnamese Markdown + atomic `.answer.json`). Deadlines apply the
  recorded `default` except for `spending` / `external_security` /
  `credentials`, which never default. `dh accept --evidence` refuses when
  the latest gate run is not `PASS`.
- **Git operations during normal execution.** The harness creates an
  attempt worktree at the integration head, reads diffs with a trusted
  git dir, and on `ACCEPT` fast-forwards the integration branch by one
  commit (runner only; if the branch moved, it stops with an alarm instead
  of merging). It never pushes, force-pushes, rebases or rewrites history.
  `scripts/integrate.sh` is a manual convenience script, not used by the
  runner.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| CLI not detected | Install it and put it on `PATH`; re-run `dh setup` (preview) or `dh init`. Detection is `shutil.which` only. |
| Authentication unavailable / unverified | Log in with the CLI itself (`claude auth status`, etc.), then re-run setup. Unknown-auth CLIs are never auto-recommended; authorize with `--allow-unverified-clis <cli>`. |
| Unsupported runtime adapter | That CLI has no adapter (e.g. `codex`, `ollama` as coders; any non-`claude` reviewer). Pick a supported alias/model, or remove it from `coder_order`. Detected ≠ runnable. |
| Model not discovered | Discovery currently covers `opencode` only (`opencode models`). Other CLIs contribute catalog models only. A listed model still needs a runnable adapter + (if unknown) approval. |
| Unknown model approval required | Approve explicitly: `dh setup --approve-model <id>` / `dh init --approve-model <id>`, which persists `[[coder_chain.approved_models]]`. Never inferred. |
| Invalid effort | Efforts are per-exact-model verified sets (Claude aliases: five levels; OpenCode: per-model variants; `agy`: none). Remove the effort or pick a verified one; the harness refuses before inference rather than guessing. |
| No available coder | Check every `coder_order` model: CLI detected + adapter present + CLI allowed by `allow_clis` + not disabled/cooled down. An emptied chain pauses (see `dh status`). |
| Invalid integration branch | `[project].integration_branch` must name an existing branch with at least one commit. Fix the name or create the branch + initial commit. |
| Repository has no initial commit | Onboarding refuses (unborn `HEAD`). `git commit --allow-empty -m "initial commit"` on the integration branch, then re-run. |
| Missing / invalid quality gate | Every plan gate must exist in `[gates]` and run a non-empty command list. A gate whose tool is missing records `BLOCKED` (never waived) and opens a decision. Fix the command/toolchain. |
| Invalid or unapproved plan | `dh --repo . plan digest`, fix `plan.toml` (unknown dep/gate, cycle, escaping scope), then `dh plan approve`. `dh run` exit 3 = not approved or changed since approval. |
| Runner returns `IDLE` | Nothing is runnable: all tasks `DONE`/`BLOCKED`/`DEFERRED`, or deps unmet. Check `dh status`; `IDLE` at `max_cycles` is also normal for bounded runs. `WAIT` = waiting (cooldown/deadline); `PAUSE` = a decision/disk stop needs you. |
| Task `BLOCKED` / `PAUSE` | Read the blocked reason in `dh status --json`, answer the open decision file in `<state-dir>/decisions/`, then `dh requeue <task>` if needed. |
| Provider quota exhaustion | Automatic: cooldown + next coder. Check planned resets in provider errors; `dh status` shows outcomes. To force a retry sooner, wait out the cooldown or fix quota, then re-run. |
| Review escalation requires approval | A sensitive-path change needs `opus` review. Set `[review] allow_sensitive_escalation = true` deliberately, or answer the `spending` decision. The harness never switches silently. |

Inspect state with actual commands:

```bash
dh --repo <project> status            # human-readable tasks/attempts/decisions
dh --repo <project> status --json     # stable JSON (docs/STATE_API.md)
sqlite3 -readonly <state-dir>/journal.db "SELECT ... "   # read-only journal metadata
git -C <project> log --oneline <integration-branch>       # integration history
```

State dir: `--state-dir`, else `$DH_STATE_DIR`, else
`$XDG_STATE_HOME/devdeck-harness/<fingerprint>/` (default
`~/.local/state/devdeck-harness/<fingerprint>/`), outside the repo, where
`<fingerprint>` is the first 16 hex chars of `sha256(realpath(repo))`.
Two repositories that share a `project.name` therefore never share a
journal, approval, decisions or attempts; renaming `project.name` keeps
your progress. Each state dir records its owner in `owner.json`: a
`--state-dir` owned by a different repository is refused (fail closed,
nothing modified). A pre-fix directory (data but no `owner.json`) is
ambiguous legacy state — preserved untouched and refused with recovery
instructions; dh never adopts or abandons it automatically. Moving the
repository folder changes its default state dir (fresh start unless you
copy the old state and its `owner.json` by hand).

## Repository layout

| Path | What it is |
| --- | --- |
| `README.md` (this file) | Product overview, quick start, config reference, troubleshooting. |
| `CLAUDE.md` | Agent/session operating rules for this repo (frozen criteria, safety). Owner-facing reports are in Vietnamese per project rules. |
| `devdeck_harness/` | The `dh` package (see `devdeck_harness/README.md`). |
| `docs/DESIGN.md` | Architecture, rules R1–R36, owner decisions §11. Source of truth on conflicts. |
| `docs/OPERATIONS.md` | systemd start/stop, watchdog install, Vietnamese owner section. |
| `docs/STATE_API.md` | `dh status --json` field reference + decision-file protocol. |
| `docs/ROADMAP.md`, `docs/BACKLOG.md`, `docs/RUN_LOG.md` | Task history, deferred items, run evidence. |
| `docs/CHEAP_MODEL_TRIAL.md` | Historical cheap-model trial evidence (2026-12-10); results are dated observations, not current guarantees. |
| `examples/demo/` | Bundled 3-task Python demo + acceptance files (see its README). |
| `bin/dh`, `scripts/` | Launcher and host helpers (`start.sh`, `install.sh`, `coder-sandbox.sh`, …). |
| `systemd/` | Watchdog user units (template; installed per project by `scripts/install.sh`). |
| `tests/` | Regression suite: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests`. |

## Roadmap and limitations

Implemented: T1–T8 (MVP), T19 (model management: detection, ranking,
`dh setup`, generic adapter, approved models, per-model effort), T11
(`dh init` onboarding, recommended/custom modes, terminal UX).

Known onboarding limitations:

- Some menu errors cancel the wizard instead of re-prompting.
- Enter-key behaviour may be inconsistent in some menus.
- Keeping the default coder in Custom mode may skip effort selection.
- Planner/supervisor are configuration-only (no execution consumer).

Deferred (not implemented — do not mistake the backlog for shipped features):

- Deterministic Task Context Packages; leader quota optimization; adaptive
  reasoning effort; token-usage analytics; model performance history
  beyond rank demotion by pass/fail; additional runtime adapters and role
  engines; CLI UX polish. See `docs/BACKLOG.md` and `docs/ROADMAP.md`.

Live-smoke limitations: only one successful live task was exercised
(above). Real-provider fallback, quota/cooldown under live load, and other
providers were not verified by that smoke test; the deterministic canary
covers the loop offline with fakes.

## Validation

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests   # regression gate
dh canary                                                          # deterministic end-to-end proof
```

Both ship with the repo and are run in `tests/test_canary.py` /
`tests/test_demo.py`. Report every check as PASS / FAIL / BLOCKED / NOT RUN
with the exact command; see `docs/RUN_LOG.md` for historical evidence.
