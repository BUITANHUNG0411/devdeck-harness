import datetime
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from devdeck_harness import chain, journal, review, runner
from devdeck_harness.adapters import FakeAdapter

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]
# built at runtime so the source holds no token-like literal
FAKE_TOKEN = "sk-" + "ant-" + "a" * 40
NOW = "2026-12-10T10:00:00+00:00"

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


class FinalRepairTest(unittest.TestCase):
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

    def make_runner(self, adapter, reviewer=accept_reviewer):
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

    def task_status(self):
        return self.conn.execute(
            "SELECT status FROM tasks WHERE id = 'T-1'"
        ).fetchone()[0]

    # 1. secret scan before integration

    def test_token_in_diff_blocks_task_and_keeps_main(self):
        edits = {"devdeck_harness/feature.py": "X = '" + FAKE_TOKEN + "'\n"}

        self.make_runner(FakeAdapter(edits=edits)).run()

        self.assertEqual(self.task_status(), "BLOCKED")
        alarms = self.conn.execute("SELECT kind, detail FROM alarms").fetchall()
        self.assertEqual(len(alarms), 1)
        kind, detail = alarms[0]
        self.assertEqual(kind, "secret_in_diff")
        self.assertEqual(detail, "secret_in_diff: anthropic")
        self.assertNotIn(FAKE_TOKEN, detail)
        self.assertEqual(git(self.repo, "rev-parse", "main"), self.base_sha)

    def test_clean_edit_still_reaches_done(self):
        edits = {"devdeck_harness/feature.py": "X = 1\n"}

        result = self.make_runner(FakeAdapter(edits=edits)).run()

        self.assertEqual(result, "IDLE")
        self.assertEqual(self.task_status(), "DONE")
        self.assertNotEqual(git(self.repo, "rev-parse", "main"), self.base_sha)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM alarms").fetchone()[0], 0)

    # 2. provider_disabled answered 'allow' re-enables the provider

    def test_allow_answer_reenables_disabled_provider(self):
        chain.record_outcome(self.conn, "T-1", "fake", "AUTH", NOW)
        self.conn.commit()
        decision_id = self.conn.execute("SELECT id FROM decisions").fetchone()[0]
        answer = {"schema": 1, "id": decision_id, "choice": "allow", "by": "owner"}
        (self.state / "decisions" / (decision_id + ".answer.json")).write_text(
            json.dumps(answer), encoding="utf-8"
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT last_outcome FROM provider_state WHERE provider = 'fake'"
            ).fetchone()[0],
            "AUTH",
        )

        result = self.make_runner(FakeAdapter(edits={"devdeck_harness/feature.py": "X = 1\n"})).run()

        state = self.conn.execute(
            "SELECT last_outcome, cooldown_until FROM provider_state WHERE provider = 'fake'"
        ).fetchone()
        self.assertEqual(state, (None, None))
        self.assertEqual(
            self.conn.execute(
                "SELECT status, answer FROM decisions WHERE id = ?", (decision_id,)
            ).fetchone(),
            ("APPLIED", "allow"),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM events WHERE kind = 'provider_enabled' AND detail = 'fake'"
            ).fetchone()[0],
            1,
        )
        self.assertEqual(result, "IDLE")
        self.assertEqual(self.task_status(), "DONE")

    def _answer(self, decision_id, choice):
        answer = {"schema": 1, "id": decision_id, "choice": choice, "by": "owner"}
        (self.state / "decisions" / (decision_id + ".answer.json")).write_text(
            json.dumps(answer), encoding="utf-8"
        )

    def _decision_for(self, provider):
        rows = self.conn.execute(
            "SELECT id FROM decisions WHERE kind = 'provider_disabled'"
        ).fetchall()
        matches = [r[0] for r in rows if chain.provider_of_decision(r[0]) == provider]
        self.assertEqual(len(matches), 1)
        return matches[0]

    def _provider_state(self, provider):
        return self.conn.execute(
            "SELECT last_outcome, cooldown_until FROM provider_state WHERE provider = ?",
            (provider,),
        ).fetchone()

    def test_two_providers_disabled_same_instant_only_allowed_one_reenabled(self):
        chain.record_outcome(self.conn, "T-1", "fake", "AUTH", NOW)
        chain.record_outcome(self.conn, "T-1", "agy", "AUTH", NOW)
        self.conn.commit()
        fake_id = self._decision_for("fake")
        agy_id = self._decision_for("agy")
        self.assertNotEqual(fake_id, agy_id)
        self._answer(fake_id, "allow")
        self._answer(agy_id, "deny")

        result = self.make_runner(FakeAdapter(edits={"devdeck_harness/feature.py": "X = 1\n"})).run()

        self.assertEqual(self._provider_state("fake"), (None, None))
        self.assertEqual(self._provider_state("agy")[0], "AUTH")
        self.assertEqual(
            self.conn.execute(
                "SELECT status, answer FROM decisions WHERE id = ?", (agy_id,)
            ).fetchone(),
            ("APPLIED", "deny"),
        )
        enabled = self.conn.execute(
            "SELECT detail FROM events WHERE kind = 'provider_enabled'"
        ).fetchall()
        self.assertEqual(enabled, [("fake",)])
        self.assertEqual(result, "IDLE")
        self.assertEqual(self.task_status(), "DONE")

    def test_allow_does_not_touch_provider_whose_outcome_changed_meanwhile(self):
        chain.record_outcome(self.conn, "T-1", "agy", "AUTH", NOW)
        chain.record_outcome(self.conn, "T-1", "agy", "IMPL_FAIL", NOW)
        self.conn.commit()
        agy_id = self._decision_for("agy")
        self._answer(agy_id, "allow")

        self.make_runner(FakeAdapter(edits={"devdeck_harness/feature.py": "X = 1\n"})).run()

        self.assertEqual(self._provider_state("agy")[0], "IMPL_FAIL")
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM events WHERE kind = 'provider_enabled' AND detail = 'agy'"
            ).fetchone()[0],
            0,
        )

    def test_provider_of_decision_parses_ids_with_hyphens(self):
        self.assertEqual(
            chain.provider_of_decision("D-20261210-001-opencode-free"), "opencode-free"
        )
        self.assertIsNone(chain.provider_of_decision("D-20261210-001"))
        self.assertIsNone(chain.provider_of_decision(None))


class ReviewerSettingSourcesTest(unittest.TestCase):
    def test_reviewer_argv_limits_setting_sources_to_user(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        worktree = Path(tmp.name) / "work"
        worktree.mkdir()
        (worktree / "hello.txt").write_text("hi\n")
        seen = []

        def fake_runner(argv, cwd, cap_s):
            seen.append(argv)
            return 1, "", ""

        review.run_review(worktree, "PASS", "review this", 5, runner=fake_runner)

        argv = seen[0]
        idx = argv.index("--setting-sources")
        self.assertEqual(argv[idx + 1], "user")
        self.assertLess(idx, argv.index("--"))
        self.assertEqual(argv[-2:], ["--", "review this"])


if __name__ == "__main__":
    unittest.main()
