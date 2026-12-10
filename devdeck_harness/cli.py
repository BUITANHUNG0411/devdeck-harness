import argparse
import os
import sys

from .config import ConfigError, load_harness, load_plan, plan_digest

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
    print("dh run: not implemented", file=sys.stderr)
    return 2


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

    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    return handler(args)
