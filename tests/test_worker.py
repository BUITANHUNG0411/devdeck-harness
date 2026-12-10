import subprocess
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.adapters import FakeAdapter
from devdeck_harness.worker import run_worker


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


class RunWorkerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.repo = base / "main"
        self.worktree = base / "wt"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        (self.repo / "calc.py").write_text("x = 1\n")
        _git(self.repo, "add", "calc.py")
        _git(
            self.repo,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-q",
            "-m",
            "initial",
        )
        _git(self.repo, "worktree", "add", "-q", str(self.worktree))

    def test_claimed_but_no_edit_is_impl_fail(self):
        adapter = FakeAdapter(stdout="I changed calc.py")
        outcome, diff = run_worker(
            adapter, self.repo, self.worktree, "brief", 5
        )
        self.assertEqual(outcome, "IMPL_FAIL")
        self.assertEqual(diff, "")

    def test_real_edit_is_ok_and_in_diff(self):
        adapter = FakeAdapter(edits={"calc.py": "x = 2\n"})
        outcome, diff = run_worker(
            adapter, self.repo, self.worktree, "brief", 5
        )
        self.assertEqual(outcome, "OK")
        self.assertIn("+x = 2", diff)

    def test_fake_fsmonitor_repo_never_runs(self):
        marker = Path(self._tmp.name) / "PWNED"
        fake = self.worktree / ".git"
        fake.unlink()
        fake.mkdir()
        _git(self.worktree, "init", "-q")
        _git(self.worktree, "add", "-A")
        _git(
            self.worktree,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "fake",
        )
        # Set last: any git call inside the fake repo would run it.
        _git(self.worktree, "config", "core.fsmonitor", f"touch {marker}")

        adapter = FakeAdapter(edits={"calc.py": "x = 2\n"})
        outcome, diff = run_worker(
            adapter, self.repo, self.worktree, "brief", 5
        )
        self.assertEqual(outcome, "OK")
        self.assertIn("+x = 2", diff)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
