"""Watchdog runner for `dh watchdog --once` (DESIGN section 7).

Builds the alarm snapshot from the journal, raises the alarms that are new (the pure rules
live in watchdog_rules.py), writes them to the journal and to alarms/*.json, then notifies
and optionally wakes the supervisor. No LLM and no network. System facts (runner unit,
free disk, leftover processes) are injected so the module runs in tests without the host.
"""

import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone

from . import wake as wake_module
from .watchdog_rules import find_alarms

DEFAULT_ATTEMPT_CAP_S = 5400
DEFAULT_STOP_GB = 5.0
DEFAULT_CLEAN_GB = 10.0
NOTIFY_TIMEOUT_S = 10
# Alarm kinds whose key is a task id; their events row carries the task.
TASK_KINDS = ("attempt_over_cap", "no_progress", "leftover_processes", "task_blocked")


def _parse(text):
    """Parse an ISO 8601 timestamp; a naive one (SQLite CURRENT_TIMESTAMP) is UTC."""
    value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _snapshot(conn, harness_raw, unit_active, free_gb, leftover_pids):
    watchdog_cfg = harness_raw.get("watchdog", {})
    disk_cfg = harness_raw.get("disk", {})
    cap_s = watchdog_cfg.get("attempt_cap_s", DEFAULT_ATTEMPT_CAP_S)

    run_row = conn.execute("SELECT value FROM meta WHERE key = 'run_status'").fetchone()
    in_progress = [
        row[0]
        for row in conn.execute("SELECT id FROM tasks WHERE status = 'IN_PROGRESS' ORDER BY id")
    ]
    last_event_at = {}
    for task in in_progress:
        times = [
            _parse(row[0])
            for row in conn.execute("SELECT at FROM events WHERE task = ?", (task,))
        ]
        if times:
            last_event_at[task] = max(times).isoformat()
    attempts = [
        {
            "task": task,
            "started_at": _parse(started_at).isoformat(),
            "cap_s": cap_s,
            "ended_at": None,
        }
        for task, started_at in conn.execute(
            "SELECT task, started_at FROM attempts WHERE ended_at IS NULL ORDER BY id"
        )
    ]
    return {
        "run_status": run_row[0] if run_row else "STOPPED",
        "runner_active": bool(unit_active()),
        "attempts": attempts,
        "in_progress": in_progress,
        "last_event_at": last_event_at,
        "free_gb": float(free_gb()),
        "stop_gb": float(disk_cfg.get("stop_gb", DEFAULT_STOP_GB)),
        "clean_gb": float(disk_cfg.get("clean_gb", DEFAULT_CLEAN_GB)),
        "leftover_pids": dict(leftover_pids()),
        "open_decisions": [
            {"id": row[0], "task": row[1]}
            for row in conn.execute(
                "SELECT id, task FROM decisions WHERE status = 'OPEN' ORDER BY id"
            )
        ],
        "blocked_tasks": [
            row[0] for row in conn.execute("SELECT id FROM tasks WHERE status = 'BLOCKED' ORDER BY id")
        ],
        "disabled_providers": [
            row[0]
            for row in conn.execute(
                "SELECT provider FROM provider_state"
                " WHERE last_outcome IN ('AUTH', 'STARTUP') ORDER BY provider"
            )
        ],
    }


def _detail(kind, key, snap):
    if kind == "runner_inactive":
        return "runner unit is not active while the run is RUNNING"
    if kind == "attempt_over_cap":
        return f"attempt on {key} is older than its cap"
    if kind == "no_progress":
        return f"no event on {key} for more than 30 minutes"
    if kind == "disk_low":
        return f"free disk {snap['free_gb']:.2f} GB is below a threshold"
    if kind == "leftover_processes":
        return f"leftover pids {snap['leftover_pids'][key]} after an attempt on {key}"
    if kind == "decision_open":
        return f"decision {key} is open and waits for the owner"
    if kind == "task_blocked":
        return f"task {key} is BLOCKED"
    return f"provider {key} is disabled (AUTH or STARTUP)"


def _write_json_atomic(path, obj):
    directory = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix=".alarm-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, sort_keys=True, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _alarm_path(alarm_dir, stamp, kind):
    base = f"{stamp}-{kind}"
    path = os.path.join(alarm_dir, base + ".json")
    number = 2
    while os.path.exists(path):
        path = os.path.join(alarm_dir, f"{base}-{number}.json")
        number += 1
    return path


def notify_desktop(title, body):
    """Desktop notification via notify-send; a missing or failing notifier is ignored."""
    try:
        subprocess.run(
            ["notify-send", "-t", str(NOTIFY_TIMEOUT_S * 1000), title, body],
            timeout=NOTIFY_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def run_once(
    conn,
    state_dir,
    harness_raw,
    now,
    *,
    unit_active,
    free_gb,
    leftover_pids,
    notify,
    wake_run,
    wake_flag=False,
):
    """Raise the new watchdog alarms once. Returns [(kind, key, detail), ...].

    The alarm key is stored in the alarms.task column (NULL for runner_inactive and
    disk_low); it is the dedup key together with kind.
    """
    snap = _snapshot(conn, harness_raw, unit_active, free_gb, leftover_pids)
    existing = set(conn.execute("SELECT kind, task FROM alarms").fetchall())
    found = find_alarms(snap, now, existing)

    now_utc = now.astimezone(timezone.utc)
    at = now_utc.isoformat()
    stamp = now_utc.strftime("%Y%m%dT%H%M%S")
    alarm_dir = os.path.join(state_dir, "alarms")
    os.makedirs(alarm_dir, exist_ok=True)

    raised = []
    for kind, key in found:
        detail = _detail(kind, key, snap)
        conn.execute(
            "INSERT INTO alarms (at, kind, task, detail) VALUES (?, ?, ?, ?)",
            (at, kind, key, detail),
        )
        conn.execute(
            "INSERT INTO events (at, actor, task, kind, detail) VALUES (?, 'watchdog', ?, 'alarm', ?)",
            (at, key if kind in TASK_KINDS else None, detail),
        )
        _write_json_atomic(
            _alarm_path(alarm_dir, stamp, kind),
            {"kind": kind, "task": key, "at": at, "detail": detail},
        )
        raised.append((kind, key, detail))
    conn.commit()

    # Notify and wake only after the alarms are committed.
    wake_cfg = dict(harness_raw.get("watchdog", {}))
    wake_cfg["wake"] = bool(wake_flag or wake_cfg.get("wake", False))
    for kind, _key, detail in raised:
        notify(f"dh watchdog: {kind}", detail)
        wake_module.maybe_wake(state_dir, wake_cfg, kind, now, wake_run)
    return raised
