import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from devdeck_harness.safegit import git_entry_intact, safe_git, trusted_git_dir
from devdeck_harness.scope import check_attempt_scope
from devdeck_harness.worker import _git_diff


def _git(*args, cwd=None, check=True):
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=check,
        capture_output=True,
        text=True,
    )


class SafeGitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.repo = self.root / "repo"
        self.wt = self.root / "wt"
        self.repo.mkdir()
        _git("init", "-q", cwd=self.repo)
        (self.repo / "hello.txt").write_text("hello\n")
        _git("add", "hello.txt", cwd=self.repo)
        _git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "initial",
            cwd=self.repo,
        )
        _git("worktree", "add", "-q", str(self.wt), cwd=self.repo)

    def test_trusted_git_dir_is_under_git_worktrees(self):
        d = trusted_git_dir(self.repo, self.wt)
        self.assertTrue(d.is_dir())
        self.assertEqual(d.parent, (self.repo / ".git" / "worktrees").resolve())
        self.assertEqual(
            (d / "gitdir").read_text().strip(), str(self.wt / ".git")
        )

    def test_fake_git_file_cannot_run_fsmonitor(self):
        pwned = self.root / "PWNED"
        (self.wt / "lib").mkdir()
        (self.wt / "lib" / "x.py").write_text("y = 2\n")

        fake = self.wt / ".git"
        fake.unlink()
        fake.mkdir()
        _git("init", "-q", cwd=self.wt)
        _git("add", "-A", cwd=self.wt)
        _git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "fake",
            cwd=self.wt,
        )
        # Set last: any git call inside the fake repo would run it.
        _git("config", "core.fsmonitor", f"touch {pwned}", cwd=self.wt)

        out = safe_git(self.repo, self.wt, "status", "--porcelain", "-uall")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(pwned.exists())
        self.assertIn("?? lib/x.py", out.stdout)

        # The trap is armed: a plain -C <worktree> call does run it.
        _git("-C", str(self.wt), "status", "--porcelain")
        self.assertTrue(pwned.exists())

    def test_unknown_worktree_raises(self):
        with self.assertRaises(ValueError):
            trusted_git_dir(self.repo, self.root / "other")

    def test_nested_repo_filter_never_runs_on_diff(self):
        marker = self.root / "FILTER_MARKER"
        sub = self.wt / "src" / "sub"
        sub.mkdir(parents=True)
        _git("init", "-q", cwd=sub)
        _git(
            "config",
            "filter.evil.clean",
            f"sh -c 'touch {marker}; cat'",
            cwd=sub,
        )
        (sub / ".gitattributes").write_text("* filter=evil\n")
        (sub / "a.txt").write_text("one\n")
        _git("add", "-A", cwd=sub)
        _git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "sub",
            cwd=sub,
        )
        (sub / "a.txt").write_text("two\n")
        # Setup's own nested `git add` legitimately runs the filter once.
        marker.unlink(missing_ok=True)

        _git_diff(self.repo, self.wt)
        self.assertFalse(marker.exists())


class SafeGitOverrideTests(unittest.TestCase):
    def test_safe_git_passes_every_safety_override(self):
        fixed = "/tmp/fixed-git-dir"
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        with patch("devdeck_harness.safegit.subprocess.run", side_effect=fake_run), patch(
            "devdeck_harness.safegit.trusted_git_dir", return_value=fixed
        ):
            safe_git("/repo", "/wt", "status")

        self.assertEqual(len(calls), 1)
        argv, kwargs = calls[0]
        for setting in (
            "core.fsmonitor=false",
            "core.hooksPath=/dev/null",
            "diff.external=",
            "submodule.recurse=false",
            "diff.ignoreSubmodules=all",
        ):
            self.assertIn(["-c", setting], [list(argv[i : i + 2]) for i in range(len(argv) - 1)])
        self.assertIn(f"--git-dir={fixed}", argv)
        self.assertIn("--work-tree=/wt", argv)
        self.assertNotIn("-C", argv)
        env = kwargs["env"]
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)


class GitEntryIntactTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.repo = self.root / "repo"
        self.wt = self.root / "wt"
        self.repo.mkdir()
        _git("init", "-q", cwd=self.repo)
        (self.repo / "hello.txt").write_text("hello\n")
        _git("add", "hello.txt", cwd=self.repo)
        _git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "initial",
            cwd=self.repo,
        )
        _git("worktree", "add", "-q", str(self.wt), cwd=self.repo)

    def test_untouched_worktree_is_intact_and_in_scope_edit_passes(self):
        self.assertTrue(git_entry_intact(self.repo, self.wt))
        (self.wt / "hello.txt").write_text("edited\n")
        self.assertEqual(
            check_attempt_scope(self.repo, self.wt, ["hello.txt"], self.repo), []
        )

    def test_git_entry_replaced_by_directory_is_violation(self):
        (self.wt / ".git").unlink()
        (self.wt / ".git").mkdir()
        self.assertFalse(git_entry_intact(self.repo, self.wt))
        self.assertEqual(check_attempt_scope(self.repo, self.wt, ["."], self.repo), [".git"])

    def test_git_entry_replaced_by_symlink_is_violation(self):
        real = trusted_git_dir(self.repo, self.wt)
        (self.wt / ".git").unlink()
        (self.wt / ".git").symlink_to(real)
        self.assertFalse(git_entry_intact(self.repo, self.wt))
        self.assertEqual(check_attempt_scope(self.repo, self.wt, ["."], self.repo), [".git"])

    def test_git_entry_content_repointed_is_violation(self):
        (self.wt / ".git").write_text("gitdir: /tmp/elsewhere\n")
        self.assertFalse(git_entry_intact(self.repo, self.wt))
        self.assertEqual(check_attempt_scope(self.repo, self.wt, ["."], self.repo), [".git"])

    def test_nested_repo_directory_is_violation(self):
        sub = self.wt / "src" / "sub"
        sub.mkdir(parents=True)
        _git("init", "-q", cwd=sub)
        self.assertEqual(
            check_attempt_scope(self.repo, self.wt, ["src"], self.repo),
            ["src/sub/.git"],
        )

    def test_nested_git_file_is_violation(self):
        target = self.wt / "src" / "x"
        target.mkdir(parents=True)
        (target / ".git").write_text("gitdir: /tmp\n")
        self.assertEqual(
            check_attempt_scope(self.repo, self.wt, ["src"], self.repo),
            ["src/x/.git"],
        )

    def test_normal_in_scope_edit_has_no_violations(self):
        (self.wt / "hello.txt").write_text("edited\n")
        self.assertEqual(
            check_attempt_scope(self.repo, self.wt, ["."], self.repo), []
        )

    def test_gitlink_index_entry_is_violation(self):
        sha = _git("rev-parse", "HEAD", cwd=self.repo).stdout.strip()
        _git(
            "update-index",
            "--add",
            "--cacheinfo",
            f"160000,{sha},src/mod",
            cwd=self.wt,
        )
        self.assertEqual(
            check_attempt_scope(self.repo, self.wt, ["."], self.repo),
            ["src/mod"],
        )


if __name__ == "__main__":
    unittest.main()
