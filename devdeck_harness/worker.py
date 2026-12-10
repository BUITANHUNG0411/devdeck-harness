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


def run_worker(adapter, worktree, brief, cap, attempt_dir=None):
    worktree = Path(worktree)
    result = adapter.run(brief, worktree, cap)
    diff_text = _git_diff(worktree)
    if attempt_dir is not None:
        attempt_dir = Path(attempt_dir)
        attempt_dir.mkdir(parents=True, exist_ok=True)
        (attempt_dir / "diff.patch").write_text(diff_text)
    outcome = result.outcome
    if outcome == "OK" and not diff_text.strip():
        outcome = "IMPL_FAIL"
    return outcome, diff_text
