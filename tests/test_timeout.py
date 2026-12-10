import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from devdeck_harness.adapters import FakeAdapter
from devdeck_harness.worker import run_worker

CAP = 2
CHILD_SCRIPT = (
    "import os, time\n"
    "open('child.pid', 'w').write(str(os.getpid()))\n"
    "time.sleep(60)\n"
)
PARENT_SCRIPT = (
    "import subprocess, sys, time\n"
    "open('edited.txt', 'w').write('partial work\\n')\n"
    "subprocess.Popen([sys.executable, '-c', %r])\n"
    "time.sleep(60)\n" % CHILD_SCRIPT
)
STUBBORN_CHILD_SCRIPT = (
    "import os, signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "open('stubborn.pid', 'w').write(str(os.getpid()))\n"
    "time.sleep(60)\n"
)
STUBBORN_PARENT_SCRIPT = (
    "import subprocess, sys, time\n"
    "subprocess.Popen(\n"
    "    [sys.executable, '-c', %r],\n"
    "    stdout=subprocess.DEVNULL,\n"
    "    stderr=subprocess.DEVNULL,\n"
    ")\n"
    "time.sleep(60)\n" % STUBBORN_CHILD_SCRIPT
)


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


class TimeoutTests(unittest.TestCase):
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

    @staticmethod
    def _kill_if_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_over_cap_kills_group_and_keeps_partial_diff(self):
        adapter = FakeAdapter(command=[sys.executable, "-c", PARENT_SCRIPT])
        attempt_dir = self.worktree / "attempts" / "T-1" / "1"

        started = time.monotonic()
        outcome, _ = run_worker(
            adapter, self.repo, self.worktree, "brief", CAP,
            attempt_dir=attempt_dir,
        )
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, CAP + 10)
        self.assertEqual(outcome, "TIMEOUT")

        patch = attempt_dir / "diff.patch"
        self.assertTrue(patch.exists())
        text = patch.read_text()
        self.assertIn("edited.txt", text)
        self.assertIn("partial work", text)

        pid_path = self.worktree / "child.pid"
        deadline = time.monotonic() + 2
        while not pid_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(pid_path.exists(), "child never wrote its pid")
        pid = int(pid_path.read_text())
        self.addCleanup(self._kill_if_alive, pid)

        deadline = time.monotonic() + 2
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            if time.monotonic() >= deadline:
                self.fail("child process %d survived the timeout" % pid)
            time.sleep(0.05)

    def test_over_cap_kills_child_that_ignores_sigterm(self):
        adapter = FakeAdapter(command=[sys.executable, "-c", STUBBORN_PARENT_SCRIPT])
        attempt_dir = self.worktree / "attempts" / "T-2" / "1"

        started = time.monotonic()
        outcome, _ = run_worker(
            adapter, self.repo, self.worktree, "brief", CAP,
            attempt_dir=attempt_dir,
        )
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, CAP + 10)
        self.assertEqual(outcome, "TIMEOUT")

        pid_path = self.worktree / "stubborn.pid"
        deadline = time.monotonic() + 2
        while not pid_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(pid_path.exists(), "child never wrote its pid")
        pid = int(pid_path.read_text())
        self.addCleanup(self._kill_if_alive, pid)

        deadline = time.monotonic() + 2
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            if time.monotonic() >= deadline:
                self.fail("child process %d survived the timeout" % pid)
            time.sleep(0.05)


if __name__ == "__main__":
    unittest.main()
