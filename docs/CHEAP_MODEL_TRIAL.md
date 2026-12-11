# Cheap-model trial: Nemotron via Beeknoee (DESIGN §11.8)

Model: `beeknoee/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free` (opencode, inside `coder-sandbox.sh`).
Date: 2026-12-10. Round 1 hit a billing error (the model is billed per request although named `:free`);
the owner topped up and round 2 ran without billing errors.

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

- Haiku wrote tests + signatures for 5 items in one session: 74 175 tokens (~15 k per item), 133 s.
- Haiku coding a small item itself in this session: ~38–66 k tokens.
- Round 2 (after the top-up): 4 of 5 function bodies by Nemotron pass their tests (i2, i4, i5 in
  time; i1 over the 600 s cap); i3 failed twice and Haiku finished it. Full gate 387 tests PASS.
- Beeknoee usage (opencode stats): 144 requests, 291 k input / 295 k output tokens. opencode has no
  price for this provider (shows $0.00); at the quoted minimum of ~5 VND per request the trial cost
  roughly 700–1 000 VND. The exact amount is on the Beeknoee billing page.

## Conclusion (round 2)

1. Splitting works: 4/5 function bodies PASS, and Haiku spends ~15 k tokens per item on tests and
   signatures instead of ~40–60 k to code it — about 60–70 % fewer Haiku tokens.
2. Nemotron is slow (2–10 min per function vs. seconds for Haiku), makes careless errors (missing
   import, broken quoting) and fails on larger edits (T7 repair: TIMEOUT).
3. It is billed per request. Owner decision (DESIGN §11.8): Beeknoee stays optional, small tasks on
   this public repo only, not in the default chain; automatic split mode is in BACKLOG (after T19).

## Round 3 — same brief, one file each (`scripts/install.sh`, 2026-12-10)

Brief: create an install script that follows docs/OPERATIONS.md. Each model got one run, sequentially, inside `coder-sandbox.sh` with a 10-minute cap. Each wrote to `scripts/install.<model>.sh`. The only check was `bash -n`; no script was run or committed.

| Model (price per request) | File created | `bash -n` | Time | Error |
| --- | --- | --- | --- | --- |
| nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free | no | — | 70 s | daily quota used up (resets 07:00 on 11/12, Vietnam time) |
| recursive/flint-v1.1:free (7 VND) | no | — | 73 s | daily quota used up (resets 07:00 on 11/12) |
| meta/muse-ember-1.1:free (7 VND) | **yes** (29 lines) | **OK** | 139 s | — |
| liquid/lfm-3-1.7b:free (5 VND) | no | — | 72 s | daily quota used up (resets 07:00 on 11/12) |
| ag/gpt-oss-120b-medium (15 VND), 2 tries | no | — | 84 s and 85 s | upstream 404 "Requested entity was not found" (listed by Beeknoee, but its upstream is broken) |

The muse-ember script is clean and does what the brief asked:
- links `bin/dh` into `~/.local/bin`, copies the units, runs daemon-reload, then `enable --now`;
- uses `mkdir -p` and `ln -sfn`, so running it twice is safe;
- prints short Vietnamese messages and uses no sudo.

Its last step, `dh watchdog --once`, fails (rc=1) because the harness repo has no `harness/harness.toml`. The cause is not the model: the committed `systemd/devdeck-harness-watchdog.service` points `--repo` at the harness repo itself, so the timer would fail every 2 minutes. That must be fixed before the owner installs anything (see BACKLOG).

Conclusion: muse-ember-1.1 is the only cheap model that worked today, and its output is usable. The other free models hit their daily quota, which makes them unreliable for an unattended loop.
