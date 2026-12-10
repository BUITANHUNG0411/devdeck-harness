from pathlib import Path

from devdeck_harness.safegit import safe_git


def _git_diff(repo, worktree):
    safe_git(repo, worktree, "add", "-N", ".")
    return safe_git(
        repo, worktree, "diff", "--no-ext-diff", "--ignore-submodules=all", "HEAD"
    ).stdout


def run_worker(adapter, repo, worktree, brief, cap, attempt_dir=None):
    worktree = Path(worktree)
    result = adapter.run(brief, worktree, cap)
    diff_text = _git_diff(repo, worktree)
    if attempt_dir is not None:
        attempt_dir = Path(attempt_dir)
        attempt_dir.mkdir(parents=True, exist_ok=True)
        (attempt_dir / "diff.patch").write_text(diff_text)
    outcome = result.outcome
    if outcome == "OK" and not diff_text.strip():
        outcome = "IMPL_FAIL"
    return outcome, diff_text
