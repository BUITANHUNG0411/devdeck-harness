import os
import subprocess
import tempfile
import unittest

from devdeck_harness import journal
from devdeck_harness.integrate import BranchMoved, fast_forward, record_alarm

IDENT = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", repo, *args],
        check=True,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    ).stdout.strip()


def commit(repo, name, text, msg):
    with open(os.path.join(repo, name), "w", encoding="utf-8") as f:
        f.write(text)
    git(repo, "add", name)
    subprocess.run(
        ["git", "-C", repo, *IDENT, "commit", "-q", "-m", msg],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return git(repo, "rev-parse", "HEAD")


class IntegrateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.repo = os.path.join(self.dir, "repo")
        os.mkdir(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        self.base = commit(self.repo, "a.txt", "base\n", "base")

    def test_checked_out_branch_fast_forwards_worktree(self):
        git(self.repo, "checkout", "-q", "-b", "cand")
        cand = commit(self.repo, "a.txt", "candidate\n", "cand")
        git(self.repo, "checkout", "-q", "main")

        result = fast_forward(self.repo, "main", self.base, cand)

        self.assertEqual(result, cand)
        self.assertEqual(git(self.repo, "rev-parse", "refs/heads/main"), cand)
        with open(os.path.join(self.repo, "a.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "candidate\n")

    def test_branch_not_checked_out_uses_update_ref(self):
        git(self.repo, "branch", "cand")
        git(self.repo, "checkout", "-q", "cand")
        cand = commit(self.repo, "a.txt", "candidate\n", "cand")
        git(self.repo, "checkout", "-q", "-b", "dev", "main")

        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/dev")
        fast_forward(self.repo, "main", self.base, cand)

        self.assertEqual(git(self.repo, "rev-parse", "refs/heads/main"), cand)
        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD"), "refs/heads/dev")

    def test_branch_moved_by_someone_else_is_not_merged(self):
        git(self.repo, "branch", "cand")
        git(self.repo, "checkout", "-q", "cand")
        cand = commit(self.repo, "a.txt", "candidate\n", "cand")
        git(self.repo, "checkout", "-q", "main")
        other = commit(self.repo, "b.txt", "other\n", "other")

        with self.assertRaises(BranchMoved):
            fast_forward(self.repo, "main", self.base, cand)

        self.assertEqual(git(self.repo, "rev-parse", "refs/heads/main"), other)

    def test_non_descendant_new_commit_raises(self):
        git(self.repo, "branch", "side")
        git(self.repo, "checkout", "-q", "side")
        side = commit(self.repo, "s.txt", "side\n", "side")
        git(self.repo, "checkout", "-q", "main")
        main_now = commit(self.repo, "m.txt", "main\n", "main")

        with self.assertRaises(BranchMoved):
            fast_forward(self.repo, "main", main_now, side)

        self.assertEqual(git(self.repo, "rev-parse", "refs/heads/main"), main_now)

    def test_record_alarm_writes_alarm_and_event(self):
        conn = journal.connect(os.path.join(self.dir, "journal.db"))
        self.addCleanup(conn.close)

        record_alarm(conn, "T7", "main moved: expected a, found b", "2026-12-10T00:00:00+00:00")

        alarms = conn.execute(
            "SELECT at, kind, task, detail FROM alarms"
        ).fetchall()
        self.assertEqual(
            alarms,
            [("2026-12-10T00:00:00+00:00", "branch_moved", "T7", "main moved: expected a, found b")],
        )
        events = conn.execute(
            "SELECT actor, task, kind, detail FROM events"
        ).fetchall()
        self.assertEqual(
            events,
            [("runner", "T7", "alarm", "main moved: expected a, found b")],
        )


if __name__ == "__main__":
    unittest.main()
