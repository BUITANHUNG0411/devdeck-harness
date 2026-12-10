"""Fast-forward integration of a branch. Only the runner calls this.

A branch that moved since the runner read it is never merged over:
fast_forward raises BranchMoved and the caller records an alarm.
"""

import os
import subprocess


class BranchMoved(Exception):
    pass


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        env=dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0"),
    )


def fast_forward(repo, branch, expected_old, new):
    actual = _git(repo, "rev-parse", "--verify", f"refs/heads/{branch}").stdout.strip()
    if actual != expected_old:
        raise BranchMoved(
            f"{branch} moved: expected {expected_old}, found {actual}"
        )

    ancestor = _git(repo, "merge-base", "--is-ancestor", expected_old, new)
    if ancestor.returncode != 0:
        raise BranchMoved(
            f"not a fast-forward: {new} does not descend from {expected_old}"
        )

    head = _git(repo, "symbolic-ref", "-q", "HEAD").stdout.strip()
    if head == f"refs/heads/{branch}":
        result = _git(repo, "merge", "--ff-only", "--no-edit", new)
    else:
        result = _git(repo, "update-ref", f"refs/heads/{branch}", new, expected_old)
    if result.returncode != 0:
        raise BranchMoved(result.stderr.strip())
    return new


def record_alarm(conn, task, detail, now_iso):
    conn.execute(
        "INSERT INTO alarms (at, kind, task, detail) VALUES (?, 'branch_moved', ?, ?)",
        (now_iso, task, detail),
    )
    conn.execute(
        "INSERT INTO events (actor, task, kind, detail) VALUES ('runner', ?, 'alarm', ?)",
        (task, detail),
    )
