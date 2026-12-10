import contextlib
import io
import json
import os
import tempfile
import unittest

from devdeck_harness import journal
from devdeck_harness.cli import main
from devdeck_harness.runner_state import (
    clear_stop,
    open_decision,
    read_answers,
    recover_interrupted,
    request_stop,
    stop_requested,
)

HARNESS_TOML = """
[project]
name = "demo"

[gates.build]
commands = ["echo build"]
"""

NOW = "2026-01-01T00:00:00+00:00"


class _Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = os.path.join(tmp.name, "state")
        os.makedirs(self.state)
        self.conn = journal.connect(os.path.join(tmp.name, "journal.db"))
        self.addCleanup(self.conn.close)

    def add_task(self, tid, status="TODO"):
        self.conn.execute(
            "INSERT INTO tasks (id, title, status, updated_at) VALUES (?, 't', ?, 'x')",
            (tid, status),
        )

    def add_attempt(self, task, n, ended_at=None):
        cur = self.conn.execute(
            "INSERT INTO attempts (task, n, role, provider, started_at, ended_at)"
            " VALUES (?, ?, 'code', 'opencode', 'start', ?)",
            (task, n, ended_at),
        )
        return cur.lastrowid

    def events(self):
        return self.conn.execute(
            "SELECT actor, task, kind FROM events ORDER BY number"
        ).fetchall()

    def write_file(self, *parts, text):
        path = os.path.join(self.state, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path


class StopMarkerTests(_Base):
    def test_request_check_and_clear(self):
        self.assertFalse(stop_requested(self.state))
        request_stop(self.state)
        self.assertTrue(stop_requested(self.state))
        self.assertEqual(os.listdir(self.state), ["stop"])
        clear_stop(self.state)
        self.assertFalse(stop_requested(self.state))
        clear_stop(self.state)

    def test_dh_stop_writes_marker(self):
        with tempfile.TemporaryDirectory() as repo:
            os.makedirs(os.path.join(repo, "harness"))
            with open(os.path.join(repo, "harness", "harness.toml"), "w") as f:
                f.write(HARNESS_TOML)
            with open(os.path.join(repo, "harness", "plan.toml"), "w") as f:
                f.write("task = []\n")
            state = os.path.join(repo, "state")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["--repo", repo, "--state-dir", state, "stop"])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().strip(), "stop requested")
            self.assertTrue(stop_requested(state))


class DecisionTests(_Base):
    def setUp(self):
        super().setUp()
        self.add_task("T-001", "IN_PROGRESS")

    def answer(self, decision_id, choice, by="owner"):
        return {"schema": 1, "id": decision_id, "choice": choice, "by": by}

    def test_open_decision_writes_row_file_and_event(self):
        first = open_decision(self.conn, self.state, "T-001", "merge", ["a", "b"], NOW)
        second = open_decision(self.conn, self.state, "T-001", "merge", ["a"], NOW)
        self.assertEqual(first, "D-T-001-merge-1")
        self.assertEqual(second, "D-T-001-merge-2")
        row = self.conn.execute(
            "SELECT task, kind, status, created_at FROM decisions WHERE id = ?",
            (first,),
        ).fetchone()
        self.assertEqual(row, ("T-001", "merge", "OPEN", NOW))
        with open(os.path.join(self.state, "decisions", first + ".json")) as f:
            data = json.load(f)
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["id"], first)
        self.assertEqual(data["task"], "T-001")
        self.assertEqual(data["kind"], "merge")
        self.assertEqual([o["id"] for o in data["options"]], ["a", "b"])
        self.assertEqual(data["status"], "OPEN")
        self.assertEqual(
            [e for e in self.events() if e[2] == "decision_open"],
            [("runner", "T-001", "decision_open")] * 2,
        )

    def test_valid_answer_is_applied_once(self):
        decision = open_decision(self.conn, self.state, "T-001", "merge", ["a", "b"], NOW)
        self.write_file(
            "decisions",
            decision + ".answer.json",
            text=json.dumps(self.answer(decision, "b")),
        )
        self.assertEqual(
            read_answers(self.conn, self.state, NOW),
            [(decision, "T-001", "merge", "b")],
        )
        row = self.conn.execute(
            "SELECT status, answer, answered_by FROM decisions WHERE id = ?",
            (decision,),
        ).fetchone()
        self.assertEqual(row, ("ANSWERED", "b", "owner"))
        self.assertEqual(
            self.events()[-1], ("runner", "T-001", "decision_answer")
        )
        self.assertEqual(read_answers(self.conn, self.state, NOW), [])

    def test_answered_by_comes_from_file(self):
        decision = open_decision(self.conn, self.state, "T-001", "merge", ["a"], NOW)
        self.write_file(
            "decisions",
            decision + ".answer.json",
            text=json.dumps(self.answer(decision, "a", by="reviewer")),
        )
        read_answers(self.conn, self.state, NOW)
        self.assertEqual(
            self.conn.execute(
                "SELECT answered_by FROM decisions WHERE id = ?", (decision,)
            ).fetchone(),
            ("reviewer",),
        )

    def test_invalid_choice_stays_open(self):
        decision = open_decision(self.conn, self.state, "T-001", "merge", ["a"], NOW)
        self.write_file(
            "decisions",
            decision + ".answer.json",
            text=json.dumps(self.answer(decision, "zzz")),
        )
        self.assertEqual(read_answers(self.conn, self.state, NOW), [])
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM decisions WHERE id = ?", (decision,)
            ).fetchone(),
            ("OPEN",),
        )
        self.assertEqual(self.events()[-1], ("runner", "T-001", "decision_invalid"))

    def test_invalid_json_stays_open(self):
        decision = open_decision(self.conn, self.state, "T-001", "merge", ["a"], NOW)
        self.write_file("decisions", decision + ".answer.json", text="{not json")
        self.assertEqual(read_answers(self.conn, self.state, NOW), [])
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM decisions WHERE id = ?", (decision,)
            ).fetchone(),
            ("OPEN",),
        )
        self.assertEqual(self.events()[-1], ("runner", "T-001", "decision_invalid"))

    def test_missing_answer_file_is_silent(self):
        open_decision(self.conn, self.state, "T-001", "merge", ["a"], NOW)
        before = len(self.events())
        self.assertEqual(read_answers(self.conn, self.state, NOW), [])
        self.assertEqual(len(self.events()), before)


class RecoverInterruptedTests(_Base):
    def setUp(self):
        super().setUp()
        self.add_task("T-001", "IN_PROGRESS")
        self.add_task("T-002", "REVIEW")
        self.add_task("T-003", "DONE")
        self.open1 = self.add_attempt("T-001", 1)
        self.open2 = self.add_attempt("T-002", 1)
        self.closed = self.add_attempt("T-003", 1, ended_at="done")

    def test_open_attempts_are_interrupted(self):
        self.write_file("attempts", "T-001", "1", "work", "f.txt", text="x")
        seen = []

        def fake_diff(path):
            seen.append(path)
            return "partial diff\n"

        recovered = recover_interrupted(self.conn, self.state, NOW, fake_diff)
        self.assertEqual(recovered, [self.open1, self.open2])
        self.assertEqual(
            seen, [os.path.join(self.state, "attempts", "T-001", "1", "work")]
        )
        with open(
            os.path.join(self.state, "attempts", "T-001", "1", "diff.patch")
        ) as f:
            self.assertEqual(f.read(), "partial diff\n")
        rows = self.conn.execute(
            "SELECT id, outcome, counted, ended_at FROM attempts ORDER BY id"
        ).fetchall()
        self.assertEqual(
            rows,
            [
                (self.open1, "INTERRUPTED", 0, NOW),
                (self.open2, "INTERRUPTED", 0, NOW),
                (self.closed, None, 0, "done"),
            ],
        )
        statuses = dict(self.conn.execute("SELECT id, status FROM tasks").fetchall())
        self.assertEqual(
            statuses, {"T-001": "TODO", "T-002": "TODO", "T-003": "DONE"}
        )
        interrupted = [e for e in self.events() if e[2] == "interrupted"]
        self.assertEqual(
            interrupted,
            [("runner", "T-001", "interrupted"), ("runner", "T-002", "interrupted")],
        )

    def test_attempts_counted_is_not_changed(self):
        self.conn.execute("UPDATE tasks SET attempts_counted = 2 WHERE id = 'T-001'")
        recover_interrupted(self.conn, self.state, NOW)
        self.assertEqual(
            self.conn.execute(
                "SELECT attempts_counted FROM tasks WHERE id = 'T-001'"
            ).fetchone(),
            (2,),
        )

    def test_non_empty_diff_is_kept(self):
        self.write_file("attempts", "T-002", "1", "work", "f.txt", text="x")
        self.write_file("attempts", "T-002", "1", "diff.patch", text="old\n")
        recover_interrupted(self.conn, self.state, NOW, lambda path: "new\n")
        with open(os.path.join(self.state, "attempts", "T-002", "1", "diff.patch")) as f:
            self.assertEqual(f.read(), "old\n")

    def test_empty_diff_is_replaced(self):
        self.write_file("attempts", "T-002", "1", "work", "f.txt", text="x")
        self.write_file("attempts", "T-002", "1", "diff.patch", text="")
        recover_interrupted(self.conn, self.state, NOW, lambda path: "new\n")
        with open(os.path.join(self.state, "attempts", "T-002", "1", "diff.patch")) as f:
            self.assertEqual(f.read(), "new\n")

    def test_no_diff_without_git_diff_or_work_dir(self):
        self.write_file("attempts", "T-002", "1", "work", "f.txt", text="x")
        recover_interrupted(self.conn, self.state, NOW)
        self.assertFalse(
            os.path.exists(os.path.join(self.state, "attempts", "T-001", "1", "diff.patch"))
        )
        self.assertFalse(
            os.path.exists(os.path.join(self.state, "attempts", "T-002", "1", "diff.patch"))
        )


if __name__ == "__main__":
    unittest.main()
