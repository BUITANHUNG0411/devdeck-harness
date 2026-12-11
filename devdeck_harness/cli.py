import argparse
import datetime
import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tomllib

from .canary import run_canary
from .config import (
    ConfigError,
    load_harness,
    load_plan,
    plan_digest,
    render_roles_toml,
    write_roles,
)
from .detect import detect_clis
from .ranking import rank_models
from . import adapters as adapters_module
from . import review as review_module
from . import watchdog as watchdog_module
from .journal import SCHEMA_VERSION, connect, connect_readonly, seed, snapshot
from .runner import Runner
from .runner_state import request_stop

COMMANDS = {
    "init": "create the harness directory",
    "plan": "manage the plan",
    "run": "run the next task",
    "stop": "stop the running task",
    "status": "show harness status",
    "grant": "record an owner grant",
    "accept": "accept a reviewed task",
    "block": "block a task",
    "note": "append a journal note",
    "requeue": "requeue a task",
    "decide": "answer a decision file",
    "watchdog": "check for stalled runs",
    "canary": "run a canary check",
    "setup": "detect CLIs and write harness roles",
}

PLAN_COMMANDS = {
    "digest": "print the plan digest",
    "approve": "approve the plan digest",
}


def _not_implemented(name):
    def handler(args):
        print(f"dh {name}: not implemented", file=sys.stderr)
        return 2

    return handler


def _harness_path(repo):
    return os.path.join(repo, "harness", "harness.toml")


def _plan_path(repo):
    return os.path.join(repo, "harness", "plan.toml")


def _load(repo):
    harness = load_harness(_harness_path(repo))
    load_plan(_plan_path(repo), harness, repo)
    return harness


def _state_dir(args, harness):
    if args.state_dir:
        return os.path.expanduser(args.state_dir)
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "devdeck-harness", harness["project"]["name"])


def _fail(message):
    print(f"dh: {message}", file=sys.stderr)
    return 1


def _plan_digest(args):
    try:
        _load(args.repo)
        digest = plan_digest(_plan_path(args.repo))
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    print(digest)
    return 0


def _plan_approve(args):
    try:
        harness = _load(args.repo)
        digest = plan_digest(_plan_path(args.repo))
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    state = _state_dir(args, harness)
    os.makedirs(state, exist_ok=True)
    target = os.path.join(state, "plan-approved.sha256")
    tmp = target + ".tmp"
    with open(tmp, "w") as f:
        f.write(digest + "\n")
    os.replace(tmp, target)
    print(f"approved {digest}")
    return 0


def _run(args):
    try:
        harness = _load(args.repo)
        digest = plan_digest(_plan_path(args.repo))
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    approved_path = os.path.join(_state_dir(args, harness), "plan-approved.sha256")
    try:
        with open(approved_path) as f:
            approved = f.read().strip()
    except FileNotFoundError:
        print("dh run: plan not approved; run 'dh plan approve'", file=sys.stderr)
        return 3
    if approved != digest:
        print(
            f"dh run: plan changed since approval (approved {approved}, now {digest});"
            " run 'dh plan approve'",
            file=sys.stderr,
        )
        return 3
    state = _state_dir(args, harness)
    try:
        plan = load_plan(_plan_path(args.repo), harness, args.repo)
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    os.makedirs(state, exist_ok=True)
    fd = _lock(state)
    if fd is None:
        print("dh run: another runner holds the lock", file=sys.stderr)
        return 4
    conn = None
    try:
        conn = connect(os.path.join(state, "journal.db"))
        if conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0:
            seed(conn, plan)
        runner = Runner(
            args.repo,
            state,
            harness,
            plan,
            conn,
            adapters_module.registry(),
            _reviewer(args.repo, harness),
        )
        result = runner.run()
    except (subprocess.CalledProcessError, OSError, sqlite3.Error, ConfigError) as exc:
        return _fail(f"run: {exc}")
    finally:
        if conn is not None:
            conn.close()
        _unlock(fd)
    print(f"dh run: {result}")
    return 5 if result == "ALARM" else 0


def _reviewer(repo, harness):
    sensitive = review_module.load_sensitive_paths(_harness_path(repo))
    # [roles].reviewer is the preferred reviewer model (load_harness defaults
    # it to "sonnet" when [roles] is absent, so behaviour is unchanged then);
    # sensitive changes still escalate to opus inside run_review. Hand-built
    # harness dicts without "roles" fall back the same way.
    model = (harness.get("roles") or {}).get("reviewer")

    def reviewer(worktree, brief, changed):
        # the brief already holds title and acceptance text, so it stands in for both
        prompt = review_module.build_review_prompt(
            task_title="",
            acceptance_text=brief,
            changed_paths=changed,
            coder_brief=brief,
        )
        return review_module.run_review(
            worktree,
            "PASS",
            prompt,
            1800,
            changed_paths=changed,
            sensitive_paths=sensitive,
            model=model,
        )

    return reviewer


def _or_none(value):
    return value if value else "(không có)"


# Attempts record the adapter/provider name; map it back to the models.toml
# model name that `dh setup` writes into [coder_chain].coder_order.
_PROVIDER_TO_MODEL = {
    "opencode-free": "opencode/deepseek-v4.1-flash-free",
    "agy": "agy",
    "claude-haiku": "haiku",
}


def _setup_state_dir(args):
    """_state_dir(args, harness) when harness.toml loads; else --state-dir/XDG base.

    Setup must work before any harness.toml exists (it creates one), so a
    missing/unreadable file falls back instead of failing.
    """
    try:
        return _state_dir(args, load_harness(_harness_path(args.repo)))
    except (ConfigError, OSError):
        if args.state_dir:
            return os.path.expanduser(args.state_dir)
        base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
        return os.path.join(base, "devdeck-harness")


def _journal_stats(args):
    """{model: {pass, fail}} from the journal, or None (act as if no journal).

    Only reads: a missing/unreadable journal must never break setup, and
    setup must not create one just to suggest roles.
    """
    path = os.path.join(_setup_state_dir(args), "journal.db")
    if not os.path.exists(path):
        return None
    conn = None
    try:
        conn = connect_readonly(path)
        rows = conn.execute(
            "SELECT model, provider, outcome FROM attempts"
            " WHERE outcome IN ('OK', 'IMPL_FAIL', 'TIMEOUT', 'SCOPE')"
        ).fetchall()
        stats = {}
        for model, provider, result in rows:
            key = model or _PROVIDER_TO_MODEL.get(provider)
            if not key:
                continue
            entry = stats.setdefault(key, {"pass": 0, "fail": 0})
            is_pass = result == "OK"
            entry["pass" if is_pass else "fail"] += 1
        return stats or None
    except (OSError, sqlite3.Error):
        return None
    finally:
        if conn is not None:
            conn.close()


def _setup_summary(detected, ranked):
    lines = ["Đã phát hiện các CLI:"]
    if detected:
        for cli in detected:
            state = {True: "đã đăng nhập", False: "chưa đăng nhập", None: "không rõ"}[cli.get("logged_in")]
            lines.append(f"  - {cli.get('name')}: {state}")
    else:
        lines.append("  - (không phát hiện CLI nào)")
    lines.append("")
    lines.append("Gợi ý vai trò:")
    lines.append(f"  Planner: {_or_none(ranked['planner'])}")
    lines.append(f"  Reviewer: {_or_none(ranked['reviewer'])}")
    lines.append(f"  Supervisor: {_or_none(ranked['supervisor'])}")
    coder = ", ".join(ranked["coder_order"]) or "(không có)"
    lines.append(f"  Coder order: {coder}")
    return "\n".join(lines)


def _allow_coder_clis(args):
    """[coder_chain].allow_clis from harness.toml, or None (no file/key)."""
    try:
        with open(_harness_path(args.repo), "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    chain = raw.get("coder_chain")
    if not isinstance(chain, dict):
        return None
    allow = chain.get("allow_clis")
    if not isinstance(allow, list) or not allow:
        return None
    return [str(x) for x in allow if isinstance(x, str) and x]


def _setup(args):
    # detect_clis only ever reports name/path/logged_in, never file contents.
    detected = detect_clis()
    allowed = _allow_coder_clis(args)
    ranked = rank_models(
        detected,
        journal_stats=_journal_stats(args),
        allowed_coder_clis=allowed,
    )
    warned_empty = bool(allowed and not ranked["coder_order"])
    if warned_empty:
        print(
            "dh setup: warning: [coder_chain].allow_clis lọc hết coder "
            f"(allow_clis={allowed}); không còn coder nào khả dụng."
        )
    print(_setup_summary(detected, ranked))
    if args.yes and not ranked["coder_order"]:
        print("Không ghi harness.toml vì coder_order trống.")
        return 1
    if not args.yes:
        # Print only the new block: the existing file may hold secrets.
        print("\nChế độ xem trước — TOML sẽ ghi (chưa ghi file):")
        print(render_roles_toml(ranked, ranked["coder_order"]))
        print("Chạy lại với --yes để ghi vào harness/harness.toml.")
        return 0
    # --yes: write the suggestions as the harness roles.
    path = _harness_path(args.repo)
    try:
        write_roles(path, ranked, ranked["coder_order"])
    except OSError as exc:
        return _fail(f"setup: {exc}")
    print("\nĐã ghi vào harness/harness.toml.")
    return 0


def _stop(args):
    try:
        harness = _load(args.repo)
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    request_stop(_state_dir(args, harness))
    print("stop requested")
    return 0


class _Refused(Exception):
    pass


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _admin_state(args):
    if args.state_dir:
        return os.path.expanduser(args.state_dir)
    return _state_dir(args, load_harness(_harness_path(args.repo)))


def _lock(state):
    fd = os.open(os.path.join(state, "lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _unlock(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _backup(conn, state):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )
    target = os.path.join(state, f"journal-backup-{stamp}.db")
    dest = sqlite3.connect(target)
    try:
        conn.backup(dest)
    finally:
        dest.close()


def _require_task(conn, task):
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task,)).fetchone() is None:
        raise _Refused(f"unknown task {task}")


def _event(conn, task, kind, detail):
    conn.execute(
        "INSERT INTO events (actor, task, kind, detail) VALUES (?, ?, ?, ?)",
        ("supervisor", task, kind, detail),
    )


def _grant(conn, args):
    _require_task(conn, args.task)
    if conn.execute(
        "SELECT 1 FROM events WHERE task = ? AND kind = 'grant'", (args.task,)
    ).fetchone():
        raise _Refused(f"task {args.task} was already granted")
    budget = conn.execute(
        "SELECT attempt_budget FROM tasks WHERE id = ?", (args.task,)
    ).fetchone()[0]
    conn.execute(
        "UPDATE tasks SET attempt_budget = attempt_budget + 1, updated_at = ?"
        " WHERE id = ?",
        (_now(), args.task),
    )
    _event(conn, args.task, "grant", f"attempt budget {budget} -> {budget + 1}")


def _accept(conn, args):
    _require_task(conn, args.task)
    latest = conn.execute(
        "SELECT gate_runs.result FROM gate_runs"
        " JOIN attempts ON gate_runs.attempt = attempts.id"
        " WHERE attempts.task = ? ORDER BY gate_runs.id DESC LIMIT 1",
        (args.task,),
    ).fetchone()
    if latest is None or latest[0] != "PASS":
        raise _Refused("accept refused: latest gate run is not PASS")
    conn.execute(
        "UPDATE tasks SET status = 'DONE', evidence = ?, updated_at = ?"
        " WHERE id = ?",
        (args.evidence, _now(), args.task),
    )
    _event(conn, args.task, "accept", args.evidence)


def _block(conn, args):
    _require_task(conn, args.task)
    conn.execute(
        "UPDATE tasks SET status = 'BLOCKED', blocked_reason = ?, updated_at = ?"
        " WHERE id = ?",
        (args.reason, _now(), args.task),
    )
    _event(conn, args.task, "block", args.reason)


def _note(conn, args):
    _require_task(conn, args.task)
    _event(conn, args.task, "note", args.text)


def _requeue(conn, args):
    _require_task(conn, args.task)
    if args.candidate is None:
        conn.execute(
            "UPDATE tasks SET status = 'TODO', blocked_reason = NULL,"
            " decision_id = NULL, updated_at = ? WHERE id = ?",
            (_now(), args.task),
        )
    else:
        conn.execute(
            "UPDATE tasks SET status = 'TODO', candidate = ?, blocked_reason = NULL,"
            " decision_id = NULL, updated_at = ? WHERE id = ?",
            (args.candidate, _now(), args.task),
        )
    _event(conn, args.task, "requeue", args.candidate or "requeued")


def _print_status(data):
    print(f"schema version {data['schema_version']}")
    if not data["tasks"]:
        print("tasks: none")
    else:
        print("tasks:")
        for task in data["tasks"]:
            print(
                f"  {task['id']}  {task['status']}  {task['title']}"
                f"  ({task['attempts_counted']}/{task['attempt_budget']} counted)"
            )
            for attempt in task["attempts"]:
                print(
                    f"    attempt {attempt['n']}: role={attempt['role']}"
                    f" provider={attempt['provider']} model={attempt['model']}"
                    f" outcome={attempt['outcome']}"
                    f" counted={attempt['counted']}"
                )
    if not data["decisions"]:
        print("open decisions: none")
    else:
        print("open decisions:")
        for decision in data["decisions"]:
            print(
                f"  {decision['id']}  task={decision['task']}"
                f"  kind={decision['kind']}"
            )


def _status(args):
    try:
        state = _admin_state(args)
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    path = os.path.join(state, "journal.db")
    if os.path.exists(path):
        conn = connect(path)
        try:
            data = snapshot(conn)
        finally:
            conn.close()
    else:
        data = {"schema_version": SCHEMA_VERSION, "tasks": [], "decisions": []}
    if args.json:
        print(json.dumps(data, sort_keys=True, indent=2))
    else:
        _print_status(data)
    return 0


def _unit_active(unit):
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", unit],
            timeout=10,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _wake_run(argv):
    try:
        subprocess.run(argv, timeout=300, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        # The wake still counts against the daily limit.
        print(f"dh watchdog: wake failed: {exc}", file=sys.stderr)


def _watchdog(args):
    if not args.once:
        print("usage: dh watchdog --once [--wake]", file=sys.stderr)
        return 64
    try:
        with open(_harness_path(args.repo), "rb") as f:
            raw = tomllib.load(f)
        state = _state_dir(args, raw)
        os.makedirs(state, exist_ok=True)
        unit = "dh-run-" + os.path.basename(os.path.abspath(args.repo))
        conn = connect(os.path.join(state, "journal.db"))
    except (OSError, tomllib.TOMLDecodeError, KeyError, sqlite3.Error) as exc:
        return _fail(f"watchdog: {exc}")
    try:
        raised = watchdog_module.run_once(
            conn,
            state,
            raw,
            datetime.datetime.now(datetime.timezone.utc),
            unit_active=lambda: _unit_active(unit),
            free_gb=lambda: shutil.disk_usage(state).free / 1e9,
            leftover_pids=lambda: {},
            notify=watchdog_module.notify_desktop,
            wake_run=_wake_run,
            wake_flag=args.wake,
        )
    except (OSError, sqlite3.Error) as exc:
        return _fail(f"watchdog: {exc}")
    finally:
        conn.close()
    for kind, key, detail in raised:
        print(f"alarm {kind} {key or '-'}: {detail}")
    return 0


def _admin(args, action):
    try:
        state = _admin_state(args)
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    os.makedirs(state, exist_ok=True)
    fd = _lock(state)
    if fd is None:
        return _fail("state directory is locked")
    conn = None
    try:
        conn = connect(os.path.join(state, "journal.db"))
        _backup(conn, state)
        try:
            action(conn, args)
        except _Refused as exc:
            conn.rollback()
            return _fail(exc)
        conn.commit()
        return 0
    finally:
        if conn is not None:
            conn.close()
        _unlock(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dh")
    parser.add_argument("--repo", default=os.getcwd(), help="repository path")
    parser.add_argument(
        "--state-dir",
        default=os.environ.get("DH_STATE_DIR"),
        help="state directory",
    )
    subs = parser.add_subparsers(dest="command")
    for name, text in COMMANDS.items():
        sub = subs.add_parser(name, help=text)
        sub.set_defaults(handler=_not_implemented(name))

    subs.choices["plan"].set_defaults(handler=None)
    plan_subs = subs.choices["plan"].add_subparsers(dest="plan_command")
    for name, text in PLAN_COMMANDS.items():
        sub = plan_subs.add_parser(name, help=text)
        handler = _plan_digest if name == "digest" else _plan_approve
        sub.set_defaults(handler=handler)

    subs.choices["run"].set_defaults(handler=_run)
    subs.choices["stop"].set_defaults(handler=_stop)
    subs.choices["canary"].set_defaults(handler=lambda args: run_canary())

    subs.choices["setup"].add_argument(
        "--yes", action="store_true", help="accept the suggestions and write them"
    )
    subs.choices["setup"].set_defaults(handler=_setup)

    subs.choices["watchdog"].add_argument(
        "--once", action="store_true", help="check once and exit"
    )
    subs.choices["watchdog"].add_argument(
        "--wake", action="store_true", help="allow a supervisor wake (max 3 per day)"
    )
    subs.choices["watchdog"].set_defaults(handler=_watchdog)

    subs.choices["status"].add_argument(
        "--json", action="store_true", help="print stable JSON"
    )
    subs.choices["status"].set_defaults(handler=_status)

    subs.choices["grant"].add_argument("task")
    subs.choices["grant"].set_defaults(handler=lambda a: _admin(a, _grant))
    subs.choices["accept"].add_argument("task")
    subs.choices["accept"].add_argument("--evidence", required=True)
    subs.choices["accept"].set_defaults(handler=lambda a: _admin(a, _accept))
    subs.choices["block"].add_argument("task")
    subs.choices["block"].add_argument("--reason", required=True)
    subs.choices["block"].set_defaults(handler=lambda a: _admin(a, _block))
    subs.choices["note"].add_argument("task")
    subs.choices["note"].add_argument("text")
    subs.choices["note"].set_defaults(handler=lambda a: _admin(a, _note))
    subs.choices["requeue"].add_argument("task")
    subs.choices["requeue"].add_argument("--candidate")
    subs.choices["requeue"].set_defaults(handler=lambda a: _admin(a, _requeue))

    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    return handler(args)
