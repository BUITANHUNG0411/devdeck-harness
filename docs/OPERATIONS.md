# Operations

## Start / stop

Start the runner for a project (default cap 12 hours):

```
scripts/start.sh <repo-dir> [max-hours]
```

If the runner is already running, the script prints `already running: dh-run-<name>` and exits 0.

Stop the running task:

```
dh stop
```

Check the unit:

```
systemctl --user status dh-run-<name>
journalctl --user -u dh-run-<name>
```

`<name>` is the sanitized project folder name plus the repository fingerprint (`-<sha256(realpath)[:16]>`, same identity as the state dir in `docs/DESIGN.md` §3.1), so same-named folders under different parents get distinct units.

## What the unit does

- The runner starts as a transient systemd user unit (`systemd-run --user`). It is not tied to the terminal.
- Sleep and idle are inhibited while it runs (`systemd-inhibit --what=sleep:idle`), so the laptop does not suspend mid-task.
- `RuntimeMaxSec` caps the run at the given hours (default 12). When the cap is reached, systemd stops the unit and the attempt is recorded as INTERRUPTED and not counted. Partial work is kept.
- The runner never powers off, reboots or suspends the machine.

## Watchdog (systemd user timer)

The watchdog checks one product project every 2 minutes (template unit `devdeck-harness-watchdog@NAME.timer`; NAME is the sanitized project folder name plus `-<sha256(realpath)[:16]>`, the same fingerprint as the state dir). The harness never installs it. The owner runs one command, from this repo's root:

```
scripts/install.sh /path/to/project
```

The project must contain `harness/harness.toml`. The script links `dh` into `~/.local/bin`, writes `~/.config/devdeck-harness/NAME.env` (DH_REPO, DH_BIN), copies the units to `~/.config/systemd/user/`, enables the timer and runs one check. It is safe to run twice. Without an argument it only installs `dh` and prints instructions.

Check it:

```
systemctl --user list-timers 'devdeck-harness-watchdog@*'
journalctl --user -u devdeck-harness-watchdog@NAME.service
```

Remove it:

```
systemctl --user disable --now devdeck-harness-watchdog@NAME.timer
rm ~/.config/devdeck-harness/NAME.env
```

## Guide for the project owner

**Start the runner**

1. Open a terminal.
2. Run (substituting your project path):
   `scripts/start.sh <project-path>`
3. If the machine reports `already running`, it is already running; nothing else to do.

**Stop**

1. Open a terminal.
2. Run: `dh stop`

**Check status**

1. Run: `systemctl --user status dh-run-<project-name>`
2. For the detailed log: `journalctl --user -u dh-run-<project-name>`

**When a question needs your decision**

1. The harness creates a file in the `decisions/` directory, named like `D-....md`. Open the `.md` file to read the question (in Vietnamese — owner-facing decision text).
2. Pick one option from the list, then create an answer file with the same name plus the `.answer.json` suffix (for example `D-....answer.json`) whose `"choice"` field is the option code you picked.
3. The harness reads the answer at its next step. You do not need to restart it.
4. If you do not answer by the deadline (stated in the file), the harness applies the default option.

**Enable the automatic watchdog (once; the harness never does this itself)**

1. Open a terminal in the `devdeck-harness` directory.
2. Run one command: `scripts/install.sh <project-path>` (the project must contain `harness/harness.toml`).
3. Verify: `systemctl --user list-timers 'devdeck-harness-watchdog@*'`.
4. To disable: `systemctl --user disable --now devdeck-harness-watchdog@<NAME>.timer`, then delete `~/.config/devdeck-harness/<NAME>.env`. NAME is the project folder name with characters outside `A-Za-z0-9_-` replaced by `-`, plus the repository fingerprint (see step 3 to list the exact unit name).
