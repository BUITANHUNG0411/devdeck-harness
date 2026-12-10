import fnmatch
import os
import re

from devdeck_harness.safegit import git_entry_intact, safe_git

_DIFF_HEADER = re.compile(r'^diff --git "?a/(.+?)"? "?b/(.+?)"?$')

_PROTECTED = ("harness", "harness/harness.toml", "harness/plan.toml")


def _posix(path):
    return os.fspath(path).replace(os.sep, "/")


def _normalize(path):
    rel = _posix(path).lstrip("/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel


def protected_paths(repo_root, harness_cfg=None):
    """Return repo-relative paths no task may change, whatever its scope."""
    return list(_PROTECTED)


def _is_protected(rel_path, protected):
    rel = _normalize(rel_path)
    for entry in protected:
        pattern = _posix(entry).strip("/")
        if rel == pattern or rel.startswith(pattern + "/"):
            return True
    return False


def _has_parent_component(path):
    return ".." in _posix(path).split("/")


def _within(child, parent):
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def _in_scope(rel_path, scope):
    rel = _normalize(rel_path)
    for entry in scope:
        pattern = _posix(entry).strip("/")
        if pattern in ("", "."):
            return True
        if rel == pattern or rel.startswith(pattern + "/"):
            return True
        if fnmatch.fnmatch(rel, pattern):
            return True
    return False


def writable_path(path, scope, repo_root):
    """Return True when path is inside the task's write scope."""
    text = _posix(path)
    if os.path.isabs(os.fspath(path)):
        return False
    if _has_parent_component(text):
        return False

    root = os.path.realpath(os.fspath(repo_root))
    joined = os.path.join(root, os.fspath(path))
    resolved = os.path.realpath(joined)
    if not _within(resolved, root):
        return False
    protected = protected_paths(repo_root)
    if _is_protected(text, protected):
        return False
    if not _in_scope(text, scope):
        return False
    if os.path.islink(joined):
        target = os.path.relpath(resolved, root)
        if _is_protected(target, protected):
            return False
        if not _in_scope(target, scope):
            return False
    return True


def check_scope(changed_paths, scope, repo_root):
    """Return changed paths outside the write scope or protected from edits."""
    return [
        path
        for path in changed_paths
        if not writable_path(path, scope, repo_root)
    ]


def _nested_git_violations(worktree):
    """Return worktree-relative paths of nested .git entries, skipping the top level."""
    found = []
    root = os.fspath(worktree)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in list(dirnames) + filenames:
            if name != ".git":
                continue
            if name in dirnames:
                dirnames.remove(name)  # never descend into any .git
            rel = _normalize(os.path.relpath(os.path.join(dirpath, name), root))
            if rel != ".git":
                found.append(rel)
    return found


def _gitlink_violations(repo, worktree):
    """Return index paths stored as gitlinks (mode 160000)."""
    out = safe_git(
        repo, worktree, "ls-files", "-s", "-z", check=True, text=False
    ).stdout
    found = []
    for record in out.split(b"\0"):
        if not record.startswith(b"160000 "):
            continue
        parts = record.split(b"\t", 1)
        if len(parts) == 2:
            found.append(_normalize(os.fsdecode(parts[1])))
    return found


def check_attempt_scope(repo, worktree, scope, repo_root, base="HEAD"):
    """Return violations for one coder attempt, without trusting a tampered .git."""
    if not git_entry_intact(repo, worktree):
        return [".git"]
    nested = _nested_git_violations(worktree)
    if nested:
        return sorted(nested)
    paths = changed_paths_from_git(repo, worktree, base)
    violations = check_scope(paths, scope, repo_root)
    for path in _gitlink_violations(repo, worktree):
        if path not in violations:
            violations.append(path)
    return violations


def changed_paths_from_diff(diff_text):
    """Return repo-relative paths from `diff --git a/X b/Y` headers."""
    paths = []
    for line in diff_text.splitlines():
        match = _DIFF_HEADER.match(line)
        if match is None:
            continue
        for candidate in (match.group(1), match.group(2)):
            if candidate not in paths:
                paths.append(candidate)
    return paths


def changed_paths_from_git(repo, worktree, base="HEAD"):
    """Return repo-relative changed paths straight from git, not diff text."""

    def run(args):
        return safe_git(
            repo,
            worktree,
            "-c",
            "core.quotepath=false",
            *args,
            check=True,
            text=False,
        ).stdout

    paths = []

    def add(token):
        path = os.fsdecode(token)
        if path not in paths:
            paths.append(path)

    # -M keeps rename/copy detection on; R/C records carry old then new path.
    tokens = [
        token
        for token in run(
            [
                "diff",
                "-z",
                "--name-status",
                "-M",
                "--no-ext-diff",
                "--ignore-submodules=all",
                base,
            ]
        ).split(b"\0")
        if token
    ]
    index = 0
    while index < len(tokens) - 1:
        status = tokens[index]
        if status[:1] in (b"R", b"C") and index + 2 <= len(tokens) - 1:
            found = tokens[index + 1 : index + 3]
            index += 3
        else:
            found = tokens[index + 1 : index + 2]
            index += 2
        for token in found:
            add(token)

    for token in run(
        ["ls-files", "-z", "--others", "--exclude-standard"]
    ).split(b"\0"):
        if token:
            add(token)
    return paths
