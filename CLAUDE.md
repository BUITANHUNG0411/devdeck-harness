# devdeck-harness — Claude Code instructions

Reusable harness for AI-driven app development: a supervisor, cheap coder workers, an
independent reviewer and deterministic gates. See `docs/DESIGN.md` and `docs/ROADMAP.md`.

## Owner

- The owner is non-technical. Reports go in Vietnamese and stay short.

## Current phase: PHASE 0, design only

- Do not write harness code and do not install anything.
- Do not change anything outside this repository.
- `~/Github_Project/DevCheck*` folders are read-only.

## Working rules

- Make small commits. Never commit secrets.
- Never send secrets, tokens, `~/.ssh` or `gh` auth to any model provider.
- Never run `cd X && rm *`. Delete by absolute path, or work in a `mktemp -d` directory.
- Give every background wait a timeout, and reap it afterwards.
- Prefer borrowing proven open-source pieces to writing new ones. Record the source and the
  licence in `docs/THIRD_PARTY.md`.

## Budget

- Claude Pro is near its limit. Keep context lean and read only what you need.

## Source of truth

- The final rule set will live in `docs/DESIGN.md` §6.
- Once the owner approves the design, regenerate this `CLAUDE.md` from it.
- Keep a single source of truth. Do not create duplicate rule files.
