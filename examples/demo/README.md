# Demo project

Bundled end-to-end example for `dh canary` and manual runs. Intentionally
tiny: a Python package `calc` with a 3-task plan whose gate needs only
`python3`.

## Layout

| Path | What it is |
| --- | --- |
| `harness/harness.toml` | Project `demo`, integration branch `main`, gate `unit` = `python3 -m unittest discover -s tests` (cap 5 min). |
| `harness/plan.toml` | Tasks `T-1` (`slugify`), `T-2` (`word_count`, depends on `T-1`), `T-3` (CLI, depends on `T-1`+`T-2`); each with a write `scope` and gate set `unit`. |
| `acceptance/T-1.md` … `T-3.md` | Frozen acceptance checklists the reviewer cites. |
| `calc/` | Starting package (empty `__init__.py`); coders add the functions. |
| `tests/test_smoke.py` | Smoke test that `calc` imports. |

## Run it

Deterministic (fake coder + fake reviewer, used by the test suite):

```bash
dh --repo examples/demo canary
```

Manual live run (real CLIs must be detected/logged in via `dh setup`):

```bash
dh --repo examples/demo plan digest
dh --repo examples/demo plan approve
dh --repo examples/demo run
dh --repo examples/demo status
```

Expected shape: `T-1` → `T-2` → `T-3` complete through code → gates →
review → integrate, each diff confined to its declared scope. A `REPAIR`
verdict exercises one repair round; a `BLOCKED` task asks through a
decision file. See the root `README.md` (§Live example) for the observed
JavaScript live smoke and its limits — this demo itself is the offline
fixture, not live evidence.

## Invariants & limitations

- Acceptance files are frozen: findings that cite no item never block.
- The plan digest gates execution: edit `plan.toml` and you must
  re-approve.
- Simplified on purpose: one gate set, `small` tasks, no roles/effort
  config. For the full `harness.toml` schema see the root README
  (§Configuration reference).
