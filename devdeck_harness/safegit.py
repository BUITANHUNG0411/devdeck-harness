import os
import subprocess
from pathlib import Path


def trusted_git_dir(repo, worktree):
    common = subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "rev-parse",
            "--path-format=absolute",
            "--git-common-dir",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    target = str(Path(worktree).resolve() / ".git")
    for d in sorted(Path(common).glob("worktrees/*")):
        if not d.is_dir():
            continue
        try:
            gitdir = (d / "gitdir").read_text().strip()
        except OSError:
            continue
        if gitdir == target:
            return d
    raise ValueError(f"no trusted git dir for worktree {worktree}")


def git_entry_intact(repo, worktree):
    """True when <worktree>/.git is a regular file pointing at the trusted git dir."""
    entry = Path(worktree) / ".git"
    if entry.is_symlink() or not entry.is_file():
        return False
    try:
        content = entry.read_text().strip()
    except OSError:
        return False
    return content == f"gitdir: {trusted_git_dir(repo, worktree)}"


def safe_git(repo, worktree, *args, **kwargs):
    argv = [
        "git",
        f"--git-dir={trusted_git_dir(repo, worktree)}",
        f"--work-tree={worktree}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "diff.external=",
        "-c",
        "core.pager=cat",
        "-c",
        "diff.noprefix=false",
        "-c",
        "diff.mnemonicPrefix=false",
        "-c",
        "submodule.recurse=false",
        "-c",
        "diff.ignoreSubmodules=all",
        "-c",
        "status.submoduleSummary=false",
        *args,
    ]
    env = dict(
        os.environ,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_TERMINAL_PROMPT="0",
    )
    kwargs.setdefault("timeout", 60)
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    return subprocess.run(argv, env=env, **kwargs)
