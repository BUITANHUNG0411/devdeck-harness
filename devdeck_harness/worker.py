import subprocess
from pathlib import Path


def _git_diff(worktree):
    subprocess.run(
        ["git", "-C", str(worktree), "add", "-N", "."],
        capture_output=True,
        text=True,
    )
    return subprocess.run(
        ["git", "-C", str(worktree), "diff", "HEAD"],
        capture_output=True,
        text=True,
    ).stdout


def run_worker(adapter, worktree, brief, cap):
    worktree = Path(worktree)
    result = adapter.run(brief, worktree, cap)
    diff_text = _git_diff(worktree)
    outcome = result.outcome
    if outcome == "OK" and not diff_text.strip():
        outcome = "IMPL_FAIL"
    return outcome, diff_text
