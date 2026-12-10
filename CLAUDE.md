# devdeck-harness — Claude Code instructions

<!-- Generated from docs/DESIGN.md (§6 rules, §11 owner decisions). Not a second rule source:
     if this file and DESIGN.md conflict, DESIGN.md wins. Update this file whenever DESIGN changes. -->

Reusable harness for AI-driven app development: a runner, cheap coder workers, an independent
reviewer and deterministic gates.

## Owner

- The owner is non-technical. Report in Vietnamese: short, outcome first.
- Stop and ask only for real decisions. Ask through a decision file (DESIGN §3.3), never interactively.

## Phase and sources

- Current phase: MVP, tasks T1–T8 in `docs/ROADMAP.md`. Their acceptance criteria are frozen.
- The full rules are in `docs/DESIGN.md` §6 and the owner decisions in §11.
- After each task: run the gates, get a review (see Roles), commit, push `main`, and write a short Vietnamese report.

## Roles (DESIGN §2, §11)

- The runner `dh` does the mechanics: picks tasks, keeps the journal, runs gates and integrates.
- Claude is supervisor and reviewer only, never the default coder.
- Coder order:
  - `small` tasks: OpenCode free → AGY → Haiku.
  - `medium` tasks: AGY → Haiku → OpenCode free.
  - Haiku is a fallback only.
- Reviewer: Sonnet by default. Use Opus for security, data or harness changes.
  - No review means no accept.
  - If Claude's quota is out, the task waits.
- The watchdog never wakes Claude by default. It writes an alarm file and shows a desktop
  notification. Waking Claude is an optional flag, at most 3 times per day.
- Until `dh run` works (T7), the supervisor runs the loop by hand under the same rules.

## Safety (R15, R15a, R25, R31, R33, R34)

- Never commit secrets.
- Never send secrets, tokens, `~/.ssh` or `gh` auth to any model provider.
- Run coders with auto-approve (`--mode accept-edits`, `--auto`, `acceptEdits`) only inside the isolated `bwrap`
  sandbox. In it, only the worktree is writable, there are no credentials and there is no push access.
- Never run `cd X && rm *`. Use `mktemp -d` or absolute paths.
- Give every background wait a timeout, and reap it afterwards.
- Run loops under `systemd-inhibit --what=sleep:idle`. Never power off, reboot or suspend.
- `~/Github_Project/DevCheck*` folders are read-only.
- Never force-push, rebase, reset, clean or rewrite history. Stage only the intended paths.

## Engineering (R6, R7–R13, R17, R19, R21, R35a)

- Acceptance criteria are frozen. A review blocks only on a listed item, a regression or a security issue.
- Give each coder brief one acceptance item. Verify the result with gates, not with the worker's report.
- Cap the time of every attempt. Going over the cap counts as a failed attempt; keep the partial work.
- Build once, test many.
- When a test fails repeatedly, compare base with candidate before calling it flaky.
- Never weaken a gate, delete assertions or edit a test to match wrong code.
- Report every check as PASS, FAIL, BLOCKED or NOT RUN, with the exact command.
- Before copying any code, record its source and licence in `docs/THIRD_PARTY.md`.
- Gate: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests`.

## Budget

- Claude Pro is near its limit. Keep context lean and read only what you need.
