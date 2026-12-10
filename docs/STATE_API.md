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
