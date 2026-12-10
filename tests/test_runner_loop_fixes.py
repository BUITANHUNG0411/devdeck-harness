import datetime
import subprocess
import tempfile
import unittest
from pathlib import Path

from devdeck_harness import journal, runner
from devdeck_harness.adapters import FakeAdapter

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]

ACCEPT_REVIEW = {
    "status": "OK",
    "review": {"verdict": "ACCEPT", "findings": [], "summary": "ok"},
}


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def accept_reviewer(worktree, brief, changed):
    return ACCEPT_REVIEW


class BrokenWorktreeAdapter(FakeAdapter):
    # the coder overwrites the worktree's .git file, which breaks every later git call there
    def run(self, brief, workdir, cap_s):
        (Path(workdir) / ".git").write_text("garbage\n")
        return super().run(brief, workdir, cap_s)


class RecordingAdapter(FakeAdapter):
    def __init__(self, conn, edits):
        super().__init__(edits=edits)
        self.conn = conn
        self.seen_status = None

    def run(self, brief, workdir, cap_s):
        self.seen_status = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'run_status'"
        ).fetchone()
        return super().run(brief, workdir, cap_s)


class RunnerLoopFixesTest(unittest.TestCase):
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
        self.edits = {"devdeck_harness/feature.py": "X = 1\n"}

    def make_runner(self, adapter, reviewer=accept_reviewer, **kwargs):
        return runner.Runner(
            self.repo,
            self.state,
            self.harness,
            self.plan,
            self.conn,
            {"fake": adapter},
            reviewer,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
            **kwargs,
        )

    def task_status(self):
        return self.conn.execute("SELECT status FROM tasks WHERE id = 'T-1'").fetchone()[0]

    def test_broken_worktree_does_not_crash_the_loop(self):
        self.make_runner(BrokenWorktreeAdapter(edits=self.edits)).run()

        outcome, ended_at = self.conn.execute(
            "SELECT outcome, ended_at FROM attempts WHERE task = 'T-1' AND n = 1"
        ).fetchone()
        self.assertIsNotNone(outcome)
        self.assertIsNotNone(ended_at)
        attempt_dir = self.state / "attempts" / "T-1" / "1"
        self.assertFalse((attempt_dir / "work").exists())
        self.assertTrue((attempt_dir / "brief.md").exists())

        # a restart must not repeat the crash
        self.make_runner(FakeAdapter(edits=self.edits)).run()

    def test_gate_bytecode_does_not_cause_scope_failure(self):
        (self.repo / "pkg").mkdir()
        (self.repo / "pkg" / "__init__.py").write_text("")
        (self.repo / "pkg" / "mod.py").write_text("VALUE = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "add pkg")
        self.assertFalse((self.repo / ".gitignore").exists())
        self.harness["gates"]["unit"]["commands"] = ['python3 -c "import pkg.mod"']

        self.make_runner(FakeAdapter(edits=self.edits)).run()

        self.assertEqual(self.task_status(), "DONE")
        outcome = self.conn.execute("SELECT outcome FROM attempts").fetchone()[0]
        self.assertEqual(outcome, "OK")

    def test_run_status_is_running_during_attempt_and_stopped_after(self):
        adapter = RecordingAdapter(self.conn, self.edits)

        self.make_runner(adapter).run()

        self.assertEqual(adapter.seen_status, ("RUNNING",))
        status = self.conn.execute(
            "SELECT value FROM meta WHERE key = 'run_status'"
        ).fetchone()
        self.assertEqual(status, ("STOPPED",))

    def test_low_disk_stops_loop_before_any_attempt(self):
        self.harness["disk"] = {"clean_gb": 10, "stop_gb": 3}

        result = self.make_runner(
            FakeAdapter(edits=self.edits), disk_free_gb=lambda: 1.0
        ).run()

        self.assertEqual(result, "PAUSE")
        attempts = self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        self.assertEqual(attempts, 0)
        rows = self.conn.execute(
            "SELECT id, task, kind, status FROM decisions"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        decision_id, task, kind, status = rows[0]
        self.assertEqual((task, kind, status), (None, "disk_low", "OPEN"))
        self.assertTrue((self.state / "decisions" / f"{decision_id}.json").exists())
        self.assertEqual(self.task_status(), "TODO")


if __name__ == "__main__":
    unittest.main()
