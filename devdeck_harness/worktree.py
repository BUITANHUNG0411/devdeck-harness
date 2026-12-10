import subprocess
from pathlib import Path


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _attempt_dir(state_dir, task, n):
    return Path(state_dir) / "attempts" / str(task) / str(n)


def create_attempt_worktree(repo, state_dir, task, n, head="HEAD"):
    attempt_dir = _attempt_dir(state_dir, task, n)
    if attempt_dir.exists():
        raise FileExistsError(f"attempt already exists: {attempt_dir}")
    worktree = attempt_dir / "work"
    attempt_dir.mkdir(parents=True)
    _git(repo, "worktree", "add", "--detach", str(worktree), head)
    (attempt_dir / "brief.md").write_text(f"# {task} attempt {n}\n")
    return worktree


def remove_attempt_worktree(repo, attempt_dir):
    worktree = Path(attempt_dir) / "work"
    _git(repo, "worktree", "remove", "--force", str(worktree))
    _git(repo, "worktree", "prune")
