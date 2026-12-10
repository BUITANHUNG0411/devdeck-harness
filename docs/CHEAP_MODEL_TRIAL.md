# Cheap-model trial: Nemotron via Beeknoee (DESIGN §11.8)

Model: `beeknoee/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` (opencode, inside `coder-sandbox.sh`).
Date: 2026-12-10. Round 1 stopped on "insufficient API balance; billed per request (~5 VND)" although the
name ends in `:free`; the owner topped up the quota and round 2 ran.

## Runs

| Run | Work | Time | Result | Notes |
| --- | --- | --- | --- | --- |
| T8 item 4 | systemd units + test (whole task, 3 files) | 318 s | gate PASS | Test hard-codes the scratch path; content checks only `Description`. Needs a fix. |
| T7 repair | post-gate scope check (medium, security) | 1808 s (cap) | TIMEOUT | Rewrote 132 lines of runner.py, 8 tests broken. Redone by Haiku in ~1 min. |
| Split i1 | `write_decision_request` body | 98 s | FAIL | Broke the module (escaped `\"\"\"` docstring → SyntaxError); then billing error. |
| Split i2 | `validate_answer` body | 355 s | FAIL (1/9 tests) | Stalled 5 min, killed. |
| Split i3 | `resolve_choice` body | 128 s | FAIL (import error) | Billing error mid-run. |
| Split i1 r2 | `write_decision_request` | 617 s | tests PASS 14/14, over the 600 s cap | Counted as a failure (cap); code kept, it passes. |
| Split i2 r2 | `validate_answer` | 117 s | PASS 9/9 | |
| Split i3 r2 | `resolve_choice` | 137 s | FAIL (missing `import datetime`) | 2nd failure → Haiku: PASS 16/16 in 10 s, 38 694 tokens. |
| Split i4 r1 | `maybe_wake` | 108 s | PASS 20/20 | |
| Split i5 r1 | `find_alarms` | 348 s | PASS 23/23 | |

No run changed a test or a file outside its scope.

## Split method (owner request)

- Haiku wrote tests + signatures for 5 items in one session: **74 175 tokens**, 133 s.
- Haiku coding whole items directly in this session: 38 000–66 000 tokens per small item
  (e.g. S5 parts 40–48 k, T7 small parts 38–65 k).
- Nemotron split bodies: 3 of 8 runs passed in time (i2, i4, i5); i1 passed only over the cap; i3
  needed Haiku. Per item: 4 of 5 items ended with Nemotron code that passes (one over cap).
- After the top-up there were no billing errors; parallel 3 sessions worked.
- Medium repair (T7): 0/1. Whole small task: 1/1 with a weak test.
- Cost side: Haiku tests+signatures 74 175 tokens for 5 items (~15 k per item) vs. ~38–66 k when Haiku
  codes an item itself; Nemotron runs cost Beeknoee credit (amount not measured here).

## Conclusion

1. Splitting works for Nemotron once the item is one function with a precise test: 4/5 items done,
   and Haiku spends ~15 k tokens per item on tests instead of ~40–60 k to code it, so it saves Claude quota.
2. Nemotron is slow (2–10 min per function vs. seconds for Haiku), makes careless errors (missing
   import, broken quoting) and fails on larger edits; keep it to split, test-first single functions.
3. Worth it only when Claude quota is the bottleneck and Beeknoee credit is cheap; it is billed per
   request, so it stays out of the default chain until the owner decides (review of DESIGN §11.8).
