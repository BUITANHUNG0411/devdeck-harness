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

# the coder's feature module; importing it (as a gate does) writes outside its scope
EVIL_FEATURE = (
    "from pathlib import Path\n"
    "Path('evil.txt').write_text('evil\\n')\n"
    "Path('other.txt').write_text('rewritten\\n')\n"
    "X = 1\n"
)
CLEAN_FEATURE = "X = 1\n"
IMPORT_GATE = "PYTHONDONTWRITEBYTECODE=1 python3 -c 'import pkg.feature'"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class PostGateScopeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo = root / "repo"
        self.state = root / "state"
        self.repo.mkdir()
        self.state.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "pkg").mkdir()
        (self.repo / "pkg" / "__init__.py").write_text("")
        (self.repo / "other.txt").write_text("original\n")
        (self.repo / "acceptance").mkdir()
        (self.repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item one\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.base_sha = git(self.repo, "rev-parse", "main")

        self.harness = {
            "project": {"name": "demo"},
            "gates": {"unit": {"commands": [IMPORT_GATE], "cap_minutes": 5}},
            "chain": {"small": ["fake"], "medium": ["fake"], "large": ["fake"]},
        }
        self.plan = {
            "T-1": {
                "id": "T-1",
                "title": "Task one",
                "deps": [],
                "scope": ["pkg"],
                "gates": ["unit"],
                "size": "small",
                "acceptance": "acceptance/T-1.md",
            }
        }
        self.conn = journal.connect(str(self.state / "journal.db"))
        self.addCleanup(self.conn.close)
        journal.seed(self.conn, self.plan)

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
            "SELECT status, attempts_counted FROM tasks WHERE id = 'T-1'"
        ).fetchone()

    def test_gate_writes_outside_scope_is_rejected_before_review(self):
        reviews = []

        def reviewer(worktree, brief, changed):
            reviews.append(changed)
            return ACCEPT_REVIEW

        adapter = FakeAdapter(edits={"pkg/feature.py": EVIL_FEATURE})
        self.make_runner(adapter, reviewer).run(max_cycles=1)

        outcome = self.conn.execute("SELECT outcome, counted FROM attempts").fetchone()
        self.assertEqual(outcome, ("SCOPE", 1))
        self.assertEqual(self.task_row()[1], 1)
        self.assertEqual(git(self.repo, "rev-parse", "main"), self.base_sha)
        self.assertEqual(reviews, [])
        self.assertNotEqual(self.task_row()[0], "DONE")

    def test_in_scope_edit_with_clean_gate_is_done(self):
        adapter = FakeAdapter(edits={"pkg/feature.py": CLEAN_FEATURE})
        result = self.make_runner(adapter, lambda w, b, c: ACCEPT_REVIEW).run()

        self.assertEqual(result, "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")
        self.assertNotEqual(git(self.repo, "rev-parse", "main"), self.base_sha)


if __name__ == "__main__":
    unittest.main()
