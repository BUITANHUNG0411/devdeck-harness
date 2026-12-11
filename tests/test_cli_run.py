import contextlib
import datetime
import fcntl
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import journal, runner
from devdeck_harness.adapters import FakeAdapter
from devdeck_harness.cli import main

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]

HARNESS_TOML = """\
[project]
name = "demo"

[gates.unit]
commands = ["PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests"]
cap_minutes = 5
"""

PLAN_TOML = """\
[[task]]
id = "T-1"
title = "Task one"
scope = ["devdeck_harness"]
gates = ["unit"]
size = "small"
acceptance = "acceptance/T-1.md"
"""

UNAVAILABLE_REVIEW = {"status": "UNAVAILABLE", "reason": "reviewer exit 1"}


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class RepoTest(unittest.TestCase):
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
        (self.repo / "harness").mkdir()
        (self.repo / "harness" / "harness.toml").write_text(HARNESS_TOML)
        (self.repo / "harness" / "plan.toml").write_text(PLAN_TOML)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")

    def approve_plan(self):
        code = main(
            ["--repo", str(self.repo), "--state-dir", str(self.state), "plan", "approve"]
        )
        self.assertEqual(code, 0)


class RunWaitTest(RepoTest):
    def test_unavailable_review_returns_wait_after_one_attempt(self):
        conn = journal.connect(str(self.state / "journal.db"))
        self.addCleanup(conn.close)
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
        harness = {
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
        journal.seed(conn, plan)
        edits = {"devdeck_harness/feature.py": "X = 1\n"}
        run = runner.Runner(
            self.repo,
            self.state,
            harness,
            plan,
            conn,
            {"fake": FakeAdapter(edits=edits)},
            lambda worktree, brief, changed: UNAVAILABLE_REVIEW,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
        )

        self.assertEqual(run.run(), "WAIT")

        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1
        )
        status, counted = conn.execute(
            "SELECT status, attempts_counted FROM tasks WHERE id = 'T-1'"
        ).fetchone()
        self.assertEqual(status, "TODO")
        self.assertEqual(counted, 0)


class CliRunTest(RepoTest):
    def test_held_lock_returns_4(self):
        self.approve_plan()
        fd = os.open(str(self.state / "lock"), os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        err = io.StringIO()

        with contextlib.redirect_stderr(err):
            code = main(
                ["--repo", str(self.repo), "--state-dir", str(self.state), "run"]
            )

        self.assertEqual(code, 4)
        self.assertIn("another runner holds the lock", err.getvalue())

    def test_run_prints_result_and_returns_0(self):
        self.approve_plan()
        out = io.StringIO()

        with mock.patch("devdeck_harness.runner.Runner.run", return_value="IDLE"):
            with contextlib.redirect_stdout(out):
                code = main(
                    ["--repo", str(self.repo), "--state-dir", str(self.state), "run"]
                )

        self.assertEqual(code, 0)
        self.assertIn("dh run: IDLE", out.getvalue())

    def test_run_seeds_tasks_added_to_plan_after_first_run(self):
        # journal already has T-1, set to a known state
        conn = journal.connect(str(self.state / "journal.db"))
        self.addCleanup(conn.close)
        journal.seed(conn, {"T-1": {"id": "T-1", "title": "Task one"}})
        conn.execute("UPDATE tasks SET status = 'DONE', title = 'Task one (old)'")
        conn.commit()

        plan = {
            "T-1": {
                "id": "T-1",
                "title": "Task one",
                "deps": [],
                "scope": ["devdeck_harness"],
                "gates": ["unit"],
                "size": "small",
                "acceptance": "acceptance/T-1.md",
            },
            "T-2": {
                "id": "T-2",
                "title": "Task two",
                "deps": [],
                "scope": ["devdeck_harness"],
                "gates": ["unit"],
                "size": "small",
                "acceptance": "acceptance/T-1.md",
            },
        }
        (self.repo / "acceptance" / "T-2.md").write_text("# T-2\n\n- item one\n")
        plan["T-2"]["acceptance"] = "acceptance/T-2.md"
        harness = {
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

        with mock.patch("devdeck_harness.runner.Runner._loop", return_value="IDLE"):
            run = runner.Runner(
                self.repo,
                self.state,
                harness,
                plan,
                conn,
                {"fake": FakeAdapter(edits={})},
                lambda worktree, brief, changed: UNAVAILABLE_REVIEW,
                now=lambda: datetime.datetime.now(datetime.timezone.utc),
                sandbox_gates=False,
                cap_s=60,
            )
            self.assertEqual(run.run(max_cycles=0), "IDLE")

        rows = dict(conn.execute("SELECT id, title || '|' || status FROM tasks"))
        self.assertEqual(rows["T-1"], "Task one (old)|DONE")
        self.assertEqual(rows["T-2"], "Task two|TODO")

        # a second run must not reset or duplicate rows
        with mock.patch("devdeck_harness.runner.Runner._loop", return_value="IDLE"):
            run.run(max_cycles=0)
        rows = dict(conn.execute("SELECT id, title || '|' || status FROM tasks"))
        self.assertEqual(rows["T-1"], "Task one (old)|DONE")
        self.assertEqual(rows["T-2"], "Task two|TODO")

    def test_sensitive_paths_from_harness_reach_run_review(self):
        (self.repo / "harness" / "harness.toml").write_text(
            'sensitive_paths = ["harness/"]\n' + HARNESS_TOML
        )
        self.approve_plan()

        with mock.patch("devdeck_harness.cli.Runner") as fake_runner:
            fake_runner.return_value.run.return_value = "IDLE"
            code = main(
                ["--repo", str(self.repo), "--state-dir", str(self.state), "run"]
            )
        self.assertEqual(code, 0)
        reviewer = fake_runner.call_args.args[6]

        with mock.patch(
            "devdeck_harness.review.run_review", return_value={"status": "OK"}
        ) as run_review:
            reviewer("worktree", "brief", ["harness/x.toml"])

        self.assertEqual(run_review.call_args.kwargs["sensitive_paths"], ["harness/"])

    def test_roles_reviewer_model_reaches_run_review(self):
        (self.repo / "harness" / "harness.toml").write_text(
            HARNESS_TOML + '\n[roles]\nreviewer = "gemini-2.5-pro"\n'
        )
        self.approve_plan()

        with mock.patch("devdeck_harness.cli.Runner") as fake_runner:
            fake_runner.return_value.run.return_value = "IDLE"
            code = main(
                ["--repo", str(self.repo), "--state-dir", str(self.state), "run"]
            )
        self.assertEqual(code, 0)
        reviewer = fake_runner.call_args.args[6]

        with mock.patch(
            "devdeck_harness.review.run_review", return_value={"status": "OK"}
        ) as run_review:
            reviewer("worktree", "brief", ["src/x.py"])

        self.assertEqual(run_review.call_args.kwargs["model"], "gemini-2.5-pro")

    def test_absent_roles_defaults_reviewer_to_sonnet(self):
        self.approve_plan()

        with mock.patch("devdeck_harness.cli.Runner") as fake_runner:
            fake_runner.return_value.run.return_value = "IDLE"
            code = main(
                ["--repo", str(self.repo), "--state-dir", str(self.state), "run"]
            )
        self.assertEqual(code, 0)
        reviewer = fake_runner.call_args.args[6]

        with mock.patch(
            "devdeck_harness.review.run_review", return_value={"status": "OK"}
        ) as run_review:
            reviewer("worktree", "brief", ["src/x.py"])

        self.assertEqual(run_review.call_args.kwargs["model"], "sonnet")


if __name__ == "__main__":
    unittest.main()
