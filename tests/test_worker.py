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
        self.repo = Path(self._tmp.name)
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

    def test_claimed_but_no_edit_is_impl_fail(self):
        adapter = FakeAdapter(stdout="I changed calc.py")
        outcome, diff = run_worker(adapter, self.repo, "brief", 5)
        self.assertEqual(outcome, "IMPL_FAIL")
        self.assertEqual(diff, "")

    def test_real_edit_is_ok_and_in_diff(self):
        adapter = FakeAdapter(edits={"calc.py": "x = 2\n"})
        outcome, diff = run_worker(adapter, self.repo, "brief", 5)
        self.assertEqual(outcome, "OK")
        self.assertIn("+x = 2", diff)


if __name__ == "__main__":
    unittest.main()
