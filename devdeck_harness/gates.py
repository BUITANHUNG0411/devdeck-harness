import os
import shlex
import signal
import subprocess
import time
from pathlib import Path

from .adapters import _signal_group


def _wrap_command(command, wrapper):
    # no __pycache__ from gates: a project without a .gitignore would see it as SCOPE
    if not wrapper:
        return "PYTHONDONTWRITEBYTECODE=1 sh -c " + shlex.quote(command)
    # the sandbox wrapper scrubs the environment (env -i), so the variable goes inside it
    return shlex.join(
        list(wrapper) + ["env", "PYTHONDONTWRITEBYTECODE=1", "sh", "-c", command]
    )


def _reap_leftovers(proc, log_path):
    try:
        os.killpg(proc.pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(f"leftover processes in group {proc.pid}\n")
    _signal_group(proc.pid, signal.SIGTERM)
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.killpg(proc.pid, 0)
        except (ProcessLookupError, PermissionError):
            return True
        time.sleep(0.05)
    _signal_group(proc.pid, signal.SIGKILL)
    return True


def _run_one(command, cwd, cap_s, log_path):
    started = time.monotonic()
    with open(log_path, "w", encoding="utf-8") as log:
        try:
            proc = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                shell=True,
                text=True,
                start_new_session=True,
            )
        except (FileNotFoundError, PermissionError):
            return "BLOCKED", time.monotonic() - started
        try:
            proc.communicate(timeout=cap_s)
        except subprocess.TimeoutExpired:
            _signal_group(proc.pid, signal.SIGTERM)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                _signal_group(proc.pid, signal.SIGKILL)
                try:
                    proc.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.wait(timeout=1)
            _reap_leftovers(proc, log_path)
            return "FAIL", time.monotonic() - started
    code = proc.returncode
    if code == 0:
        result = "PASS"
    elif code == 127:
        result = "BLOCKED"
    else:
        result = "FAIL"
    if _reap_leftovers(proc, log_path):
        result = "FAIL"
    return result, time.monotonic() - started


def run_gate_set(
    conn, attempt_id, gate_set_name, gates_cfg, cwd, log_dir, cap_s, wrapper=None
):
    commands = gates_cfg[gate_set_name]["commands"]
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    overall = "PASS"
    stopped = False
    for index, command in enumerate(commands, start=1):
        log_path = log_dir / f"{index}-{gate_set_name}.log"
        if stopped:
            result = "NOT_RUN"
            seconds = None
            stored_log = None
        else:
            result, seconds = _run_one(
                _wrap_command(command, wrapper), cwd, cap_s, log_path
            )
            stored_log = str(log_path)
            if result != "PASS":
                overall = result
                stopped = True
        conn.execute(
            "INSERT INTO gate_runs"
            " (attempt, gate, command, result, seconds, log_path)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (attempt_id, gate_set_name, command, result, seconds, stored_log),
        )
    conn.commit()
    return overall
