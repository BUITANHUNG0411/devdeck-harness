import subprocess
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.worktree import create_attempt_worktree, remove_attempt_worktree


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


class WorktreeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.state = Path(self._tmp.name) / "state"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        (self.repo / "calc.py").write_text("x = 1\n")
        _git(self.repo, "add", "calc.py")
        _git(
            self.repo,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "-m",
            "initial",
        )
        self.head = _git(self.repo, "rev-parse", "HEAD").strip()

    def test_worktree_is_clean_at_head(self):
        work = create_attempt_worktree(self.repo, self.state, "T-1", 1)
        self.assertEqual(work, self.state / "attempts" / "T-1" / "1" / "work")
        self.assertTrue(work.is_dir())
        self.assertEqual((work / "calc.py").read_text(), "x = 1\n")
        self.assertEqual(_git(work, "status", "--porcelain"), "")
        self.assertEqual(_git(work, "rev-parse", "HEAD").strip(), self.head)
        self.assertTrue((work.parent / "brief.md").is_file())

    def test_remove_keeps_evidence_and_unregisters_worktree(self):
        work = create_attempt_worktree(self.repo, self.state, "T-1", 1)
        attempt_dir = work.parent
        (attempt_dir / "diff.patch").write_text("diff\n")
        (attempt_dir / "transcript.log").write_text("log\n")
        remove_attempt_worktree(self.repo, attempt_dir)
        self.assertFalse(work.exists())
        self.assertEqual((attempt_dir / "diff.patch").read_text(), "diff\n")
        self.assertEqual((attempt_dir / "transcript.log").read_text(), "log\n")
        self.assertTrue((attempt_dir / "brief.md").is_file())
        self.assertNotIn(str(work), _git(self.repo, "worktree", "list"))

    def test_same_attempt_twice_fails(self):
        create_attempt_worktree(self.repo, self.state, "T-1", 1)
        with self.assertRaises(FileExistsError):
            create_attempt_worktree(self.repo, self.state, "T-1", 1)


if __name__ == "__main__":
    unittest.main()
