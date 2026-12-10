# Cheap-model trial: Nemotron via Beeknoee (DESIGN §11.8)

Model: `beeknoee/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` (opencode, inside `coder-sandbox.sh`).
Date: 2026-12-10. Status: **stopped** — the provider answered "insufficient API balance; this model is
billed per request (~5 VND)", although the name ends in `:free`. Spending is an owner decision.

## Runs

| Run | Work | Time | Result | Notes |
| --- | --- | --- | --- | --- |
| T8 item 4 | systemd units + test (whole task, 3 files) | 318 s | gate PASS | Test hard-codes the scratch path; content checks only `Description`. Needs a fix. |
| T7 repair | post-gate scope check (medium, security) | 1808 s (cap) | TIMEOUT | Rewrote 132 lines of runner.py, 8 tests broken. Redone by Haiku in ~1 min. |
| Split i1 | `write_decision_request` body | 98 s | FAIL | Broke the module (escaped `\"\"\"` docstring → SyntaxError); then billing error. |
| Split i2 | `validate_answer` body | 355 s | FAIL (1/9 tests) | Stalled 5 min, killed. |
| Split i3 | `resolve_choice` body | 128 s | FAIL (import error) | Billing error mid-run. |
| Split i4, i5 | `maybe_wake`, `find_alarms` | — | NOT RUN | Stopped on the billing error. |

No run changed a test or a file outside its scope.

## Split method (owner request)

- Haiku wrote tests + signatures for 5 items in one session: **74 175 tokens**, 133 s.
- Haiku coding whole items directly in this session: 38 000–66 000 tokens per small item
  (e.g. S5 parts 40–48 k, T7 small parts 38–65 k).
- Nemotron PASS rate: whole small task 1/1 (with a weak test), split bodies 0/3, medium repair 0/1.

## Conclusion

1. Splitting did not pay off: the test-writing step already costs about what Haiku needs to code
   the item, and Nemotron then passed 0 of 3 split bodies.
2. Nemotron is slow (2–30 min vs. 20 s–3 min for Haiku) and breaks existing code on larger edits.
3. It is not free (billed per request); do not add it to any chain. Review of the §11.8 exception:
   recommend closing it.
