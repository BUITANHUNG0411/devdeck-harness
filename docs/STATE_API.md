# devdeck-harness state API

`dh status` reads `journal.db` and prints the current state as readable text.
`dh status --json` prints the same state as a stable JSON document for the GUI
and other tools. This file documents every JSON field.

## Stability guarantees

- The document is printed with sorted object keys and two-space indentation.
- Tasks are ordered by `id`, attempts inside a task by `n` then `id`, and
  decisions by `id`. Two runs over an unchanged journal produce byte-identical
  output.
- Only decisions whose `status` is `OPEN` are listed.
- `schema_version` is the journal schema version (`1`). It changes only with a
  migration of the journal schema.

## Top-level keys

| Key | Type | Meaning |
| --- | --- | --- |
| `schema_version` | integer | Journal schema version; currently `1`. |
| `tasks` | array of task objects | Every task in the journal, ordered by `id`. |
| `decisions` | array of decision objects | Open decisions, ordered by `id`. |

## Task object

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | Task id from the plan (for example `T-1`). |
| `title` | string | Task title. |
| `status` | string | One of `TODO`, `IN_PROGRESS`, `REVIEW`, `DONE`, `BLOCKED`, `DEFERRED`. |
| `attempts_counted` | integer | Counted implementation failures used against the budget. |
| `attempt_budget` | integer | Maximum counted failures before the task stops (can be raised by a grant). |
| `repair_rounds` | integer | Repair rounds spent on this task. |
| `base` | string or null | Integration commit the task started from. |
| `candidate` | string or null | Path or ref of the candidate patch being reviewed. |
| `evidence` | string | Acceptance evidence; empty until the task is accepted. |
| `blocked_reason` | string or null | Why the task is blocked, when `status` is `BLOCKED`. |
| `decision_id` | string or null | Decision currently blocking this task, if any. |
| `updated_at` | string | ISO-8601 time of the last task change. |
| `attempts` | array of attempt objects | Attempts for this task, ordered by `n` then `id`. |

## Attempt object

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | integer | Row id of the attempt. |
| `task` | string | Task id this attempt belongs to. |
| `n` | integer | Attempt number within the task (starts at `1`). |
| `role` | string | One of `code`, `repair`, `review`. |
| `provider` | string | Adapter/provider that ran the attempt. |
| `model` | string or null | Model name reported by the provider. |
| `started_at` | string | ISO-8601 start time. |
| `ended_at` | string or null | ISO-8601 end time; null while the attempt is running. |
| `outcome` | string or null | One of `OK`, `IMPL_FAIL`, `QUOTA`, `RATE_LIMIT`, `OUTAGE`, `AUTH`, `STARTUP`, `TIMEOUT`, `SCOPE`, `INTERRUPTED`; null while running. |
| `counted` | integer | `1` only when the attempt counts as an implementation failure, else `0`. |
| `pid` | integer or null | Process id of the worker, when known. |
| `unit` | string or null | systemd unit (or equivalent) that ran the worker, when known. |
| `patch_path` | string or null | Path of the saved diff for this attempt. |
| `patch_sha256` | string or null | SHA-256 of the saved diff. |
| `tokens_in` | integer or null | Input tokens reported by the provider, when known. |
| `tokens_out` | integer or null | Output tokens reported by the provider, when known. |

## Decision object

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | Decision id (for example `D-20261210-001`). |
| `task` | string or null | Task that waits on the decision, if any. |
| `kind` | string | Decision kind (for example `new_dependency`). |
| `status` | string | Always `OPEN` in this document; other states are filtered out. |
| `created_at` | string | ISO-8601 time the decision was created. |
| `deadline` | string or null | ISO-8601 deadline after which the default applies. |
| `answer` | string or null | Recorded answer choice, if any. |
| `answered_by` | string or null | Who answered (`owner`, `supervisor`, `gui`), if any. |

## Text output

Without `--json`, `dh status` prints one line per task with its `id`, `status`
and title, one indented line per attempt with its `n`, role, provider, model,
outcome and counted flag, and one line per open decision with its `id`, `task`
and `kind`. Empty sections print `tasks: none` or `open decisions: none`.

## Decision files

A decision is a question the owner (or supervisor, or GUI) answers. The
runner writes the request; the answer is written by someone else. Both live in
`<state_dir>/decisions/` (the state directory is described in `DESIGN.md` §3.1).

### Paths

| File | Written by | Meaning |
| --- | --- | --- |
| `decisions/<id>.json` | runner | Request, machine-readable. |
| `decisions/<id>.md` | runner | Same request as a short Vietnamese page for the owner. |
| `decisions/<id>.answer.json` | owner, supervisor or GUI | Answer. Optional until answered. |

`<id>` is the decision id, for example `D-T-001-grant-1`. It is a plain file
name: no path separators.

### Request fields (`<id>.json`)

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | Always `1`. |
| `id` | string | Decision id; equals the file name. |
| `task` | string | Task that waits on the decision. |
| `kind` | string | Decision kind, for example `grant`, `gate_blocked`, `pause`, `credentials`. |
| `question_vi` | string | Question in Vietnamese, one line. |
| `context_vi` | string | Short Vietnamese context; may be empty. |
| `options` | array of objects | Each `{"id": string, "label_vi": string}`. Non-empty. |
| `recommendation` | string | One of the option ids. |
| `default` | string | One of the option ids; applied after the deadline unless the kind is never-default. |
| `deadline` | string or null | ISO-8601 time with offset, 48 hours after creation (for example `2026-12-12T09:00:00+07:00`). |
| `blocks` | string | `task` (only that task waits) or `loop` (nothing runnable). |
| `status` | string | `OPEN` when written. |
| `evidence` | array | Paths or references to evidence; may be empty. |

Recommendation and default per kind:

| Kind | Options | `recommendation` | `default` |
| --- | --- | --- | --- |
| `grant` | `grant`, `deny` | `grant` | `deny` |
| `gate_blocked` | `retry`, `defer` | `retry` | `defer` |
| `pause` | `accept`, `block` | `block` | `block` |
| any other | as given | first option | first option |

### Answer fields (`<id>.answer.json`)

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | Must be `1` (a boolean is rejected). |
| `id` | string | Must equal the request `id`. |
| `choice` | string | Must equal one of the request option ids. |
| `by` | string | Non-empty; recorded as `answered_by`. |
| `note_vi` | string | Optional note. Not checked. |
| `at` | string | Optional ISO-8601 time. Not checked. |

Any other keys are ignored.

### Atomic writes

Every writer, the runner and any answer writer, writes a file by creating a
temporary file in the same `decisions/` folder and then renaming it over the
target with `os.replace`. A reader never sees a half-written file. A failed
write removes its temporary file.

### Validation

An answer is valid when all checks pass: it is a JSON object; `schema` is `1`;
`id` equals the request `id`; `choice` is an option id; `by` is a non-empty
string. A file that is not JSON, or fails any check, is invalid. The runner
leaves the decision `OPEN` and records one `decision_invalid` event per
distinct answer file content (the event detail holds the decision id, a short
SHA-256 of the file and the reason). Reading the same invalid file again adds
no event.

### Deadline and default

The runner checks answers between steps. Order:

1. A valid answer applies at any time; its `choice` is recorded.
2. Otherwise, if `deadline` is `null`, nothing happens.
3. Otherwise, if the current time is at or after `deadline`, the `default`
   applies, except for the never-default kinds `spending`,
   `external_security` and `credentials`. For those, the decision stays `OPEN`
   after the deadline until someone answers.
4. Otherwise the decision stays `OPEN`.

A valid answer is recorded with `answered_by` = its `by` and an event
`decision_answer`. A default is recorded with `answered_by` = `default` and an
event `decision_default`.

### Statuses

| Status | Meaning |
| --- | --- |
| `OPEN` | Waiting for an answer or the default. |
| `ANSWERED` | A choice was recorded (`answer`, `answered_by`). Set by the runner. |
| `APPLIED` | The choice has been carried out. Defined in the schema; the decision module does not set it yet. |
| `EXPIRED` | Defined in the schema; the decision module does not set it yet. |
