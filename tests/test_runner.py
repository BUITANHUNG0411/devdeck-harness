import datetime
import subprocess
import tempfile
import unittest
from pathlib import Path

from devdeck_harness import journal, runner, runner_state
from devdeck_harness.adapters import FakeAdapter

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]

ACCEPT_REVIEW = {
    "status": "OK",
    "review": {"verdict": "ACCEPT", "findings": [], "summary": "ok"},
}
REPAIR_REVIEW = {
    "status": "OK",
    "review": {
        "verdict": "REPAIR",
        "findings": [
            {
                "id": "F1",
                "severity": "BLOCKING",
                "category": "ITEM",
                "acceptance_item": "item one",
                "file": "devdeck_harness/feature.py",
                "text": "item one is not met",
            }
        ],
        "summary": "fix item one",
    },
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


class StopAdapter(FakeAdapter):
    def __init__(self, state_dir, edits):
        super().__init__(edits=edits)
        self.state_dir = state_dir

    def run(self, brief, workdir, cap_s):
        runner_state.request_stop(self.state_dir)
        return super().run(brief, workdir, cap_s)


class RunnerTest(unittest.TestCase):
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
        self.base_sha = git(self.repo, "rev-parse", "main")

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

    def make_runner(self, adapter, reviewer):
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
        )

    def task_row(self):
        return self.conn.execute(
            "SELECT status, attempts_counted, repair_rounds FROM tasks WHERE id = 'T-1'"
        ).fetchone()

    def test_single_task_is_integrated_and_cleaned(self):
        result = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer).run()

        self.assertEqual(result, "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")
        main = git(self.repo, "rev-parse", "main")
        self.assertNotEqual(main, self.base_sha)
        self.assertIn(
            "devdeck_harness/feature.py",
            git(self.repo, "show", "--name-only", "--format=", "main"),
        )
        self.assertEqual(
            (self.repo / "devdeck_harness" / "feature.py").read_text(), "X = 1\n"
        )
        outcome = self.conn.execute("SELECT outcome, counted FROM attempts").fetchone()
        self.assertEqual(outcome, ("OK", 0))
        attempt_dir = self.state / "attempts" / "T-1" / "1"
        self.assertFalse((attempt_dir / "work").exists())
        self.assertTrue((attempt_dir / "diff.patch").exists())

    def test_stop_interrupts_the_attempt_and_clears_the_marker(self):
        before = git(self.repo, "rev-parse", "main")
        adapter = StopAdapter(self.state, self.edits)

        result = self.make_runner(adapter, accept_reviewer).run()

        self.assertEqual(result, "STOPPED")
        outcome = self.conn.execute("SELECT outcome, counted FROM attempts").fetchone()
        self.assertEqual(outcome, ("INTERRUPTED", 0))
        self.assertEqual(self.task_row()[1], 0)
        self.assertFalse(runner_state.stop_requested(self.state))
        self.assertEqual(git(self.repo, "rev-parse", "main"), before)

    def test_branch_moved_raises_alarm_and_does_not_merge(self):
        moved = {}

        def reviewer(worktree, brief, changed):
            git(self.repo, "commit", "--allow-empty", "-q", "-m", "moved")
            moved["sha"] = git(self.repo, "rev-parse", "main")
            return ACCEPT_REVIEW

        result = self.make_runner(FakeAdapter(edits=self.edits), reviewer).run()

        self.assertEqual(result, "ALARM")
        alarms = self.conn.execute("SELECT kind FROM alarms").fetchall()
        self.assertEqual(alarms, [("branch_moved",)])
        self.assertEqual(git(self.repo, "rev-parse", "main"), moved["sha"])

    def test_coder_order_overrides_chain_and_maps_models(self):
        # [coder_chain].coder_order names models; the runner must map them to
        # provider names and use that order instead of harness["chain"].
        self.harness["coder_order"] = ["haiku", "fake"]
        self.harness["chain"] = {
            "small": ["fake"],
            "medium": ["fake"],
            "large": ["fake"],
        }
        run = self.make_runner(
            FakeAdapter(edits=self.edits),
            accept_reviewer,
        )
        # "haiku" -> "claude-haiku" (no adapter here) is skipped, "fake" runs;
        # without the override the chain alone would pick "fake" too, so also
        # check the resolved config directly.
        self.assertEqual(
            run._coder_chain_cfg(),
            {
                "small": ["claude-haiku", "fake"],
                "medium": ["claude-haiku", "fake"],
                "large": ["claude-haiku", "fake"],
            },
        )
        self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")

    def test_coder_order_maps_realt_claude_and_agy_names(self):
        # models.toml coder names "claude"/"agy" must resolve to adapters.
        self.harness["coder_order"] = ["claude", "agy", "fake"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertEqual(
            run._coder_chain_cfg(),
            {
                "small": ["claude-haiku", "agy", "fake"],
                "medium": ["claude-haiku", "agy", "fake"],
                "large": ["claude-haiku", "agy", "fake"],
            },
        )

    def test_without_coder_order_uses_existing_chain(self):
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertEqual(run._coder_chain_cfg(), self.harness["chain"])
        self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")

    def test_repair_then_accept(self):
        replies = iter([REPAIR_REVIEW, ACCEPT_REVIEW])

        def reviewer(worktree, brief, changed):
            return next(replies)

        result = self.make_runner(FakeAdapter(edits=self.edits), reviewer).run()

        self.assertEqual(result, "IDLE")
        status, counted, repair_rounds = self.task_row()
        self.assertEqual(status, "DONE")
        self.assertEqual(repair_rounds, 1)
        self.assertEqual(counted, 0)
        roles = self.conn.execute(
            "SELECT role FROM attempts ORDER BY n"
        ).fetchall()
        self.assertEqual(roles, [("code",), ("repair",)])


if __name__ == "__main__":
    unittest.main()
