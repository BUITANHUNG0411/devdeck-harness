import datetime
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from devdeck_harness import journal, runner
from devdeck_harness.adapters import FakeAdapter

ROOT = Path(__file__).resolve().parents[1]
GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]

CHILD_SCRIPT = '''\
import datetime
import sys
from pathlib import Path

from devdeck_harness import journal, runner
from devdeck_harness.adapters import FakeAdapter

repo, state, pidfile = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
harness = {
    "project": {"name": "demo"},
    "gates": {"unit": {"commands": ["true"], "cap_minutes": 5}},
    "chain": {"small": ["fake"], "medium": ["fake"], "large": ["fake"]},
}
plan = {
    "T-1": {
        "id": "T-1",
        "title": "Task one",
        "deps": [],
        "scope": ["devdeck_harness"],
        "gates": ["unit"],
        "size": "small",
        "acceptance": "acceptance/T-1.md",
    }
}
conn = journal.connect(str(state / "journal.db"))
journal.seed(conn, plan)
adapter = FakeAdapter(
    command=["sh", "-c", 'echo $$ > "$0"; echo partial > f.txt; exec sleep 60', pidfile]
)
runner.Runner(
    repo,
    state,
    harness,
    plan,
    conn,
    {"fake": adapter},
    lambda worktree, brief, changed: {"status": "OK", "review": {}},
    now=lambda: datetime.datetime.now(datetime.timezone.utc),
    sandbox_gates=False,
    cap_s=600,
).run()
'''


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


ACCEPT_REVIEW = {
    "status": "OK",
    "review": {"verdict": "ACCEPT", "findings": [], "summary": "ok"},
}


def accept_reviewer(worktree, brief, changed):
    return ACCEPT_REVIEW


class KillResumeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo = root / "repo"
        self.state = root / "state"
        self.repo.mkdir()
        self.state.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "devdeck_harness").mkdir()
        (self.repo / "devdeck_harness" / "__init__.py").write_text("")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_ok.py").write_text(
            "import unittest\n\n\nclass OkTest(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n"
        )
        (self.repo / "acceptance").mkdir()
        (self.repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item one\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")

        self.harness = {
            "project": {"name": "demo"},
            "gates": {
                "unit": {
                    "commands": [
                        "PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests"
                    ],
                    "cap_minutes": 5,
                }
            },
            "chain": {"small": ["fake"], "medium": ["fake"], "large": ["fake"]},
        }
        self.plan = {
            "T-1": {
                "id": "T-1",
                "title": "Task one",
                "deps": [],
                "scope": ["devdeck_harness"],
                "gates": ["unit"],
                "size": "small",
                "acceptance": "acceptance/T-1.md",
            }
        }
        self.conn = journal.connect(str(self.state / "journal.db"))
        self.addCleanup(self.conn.close)
        journal.seed(self.conn, self.plan)

        self.script = root / "child.py"
        self.script.write_text(CHILD_SCRIPT)
        self.pidfile = root / "coder.pid"
        self.child = None
        self.addCleanup(self._kill_child)
        self.addCleanup(self._kill_coder)

    def _kill_child(self):
        if self.child is None:
            return
        try:
            os.killpg(self.child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self.child.wait(timeout=10)

    def _kill_coder(self):
        # the fake coder runs in its own session and outlives the killed runner
        if not self.pidfile.exists():
            return
        try:
            os.killpg(int(self.pidfile.read_text().strip()), signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_kill_mid_attempt_is_interrupted_and_resumed(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        self.child = subprocess.Popen(
            [
                sys.executable,
                str(self.script),
                str(self.repo),
                str(self.state),
                str(self.pidfile),
            ],
            start_new_session=True,
            cwd=str(ROOT),
            env=env,
        )
        marker = self.state / "attempts" / "T-1" / "1" / "work" / "f.txt"
        deadline = time.monotonic() + 30
        while not marker.exists():
            if time.monotonic() > deadline:
                self.fail("child never wrote f.txt")
            if self.child.poll() is not None:
                self.fail(f"child exited early with {self.child.returncode}")
            time.sleep(0.1)

        os.killpg(self.child.pid, signal.SIGKILL)
        self.child.wait(timeout=10)
        self.child = None

        edits = {"devdeck_harness/feature.py": "X = 1\n"}
        run = runner.Runner(
            self.repo,
            self.state,
            self.harness,
            self.plan,
            self.conn,
            {"fake": FakeAdapter(edits=edits)},
            accept_reviewer,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
        )
        self.assertEqual(run.run(), "IDLE")

        outcome, counted = self.conn.execute(
            "SELECT outcome, counted FROM attempts WHERE n = 1"
        ).fetchone()
        self.assertEqual((outcome, counted), ("INTERRUPTED", 0))
        patch = self.state / "attempts" / "T-1" / "1" / "diff.patch"
        self.assertTrue(patch.exists())
        self.assertIn("f.txt", patch.read_text())
        status, attempts_counted = self.conn.execute(
            "SELECT status, attempts_counted FROM tasks WHERE id = 'T-1'"
        ).fetchone()
        self.assertEqual(attempts_counted, 0)
        self.assertEqual(status, "DONE")
        later = self.conn.execute(
            "SELECT outcome FROM attempts WHERE n > 1 ORDER BY n DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(later, ("OK",))


if __name__ == "__main__":
    unittest.main()
