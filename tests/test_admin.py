import contextlib
import fcntl
import io
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from devdeck_harness import cli, journal


class AdminTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name) / "state"
        self.state.mkdir()
        self.journal = self.state / "journal.db"
        conn = journal.connect(self.journal)
        journal.seed(
            conn,
            {
                "T-1": {"id": "T-1", "title": "one"},
                "T-2": {"id": "T-2", "title": "two"},
            },
        )
        conn.close()
        # Fixtures seed the journal directly; record the owner binding
        # the explicit --state-dir now requires (no assertion changes).
        import hashlib, json as _json, os as _os
        _canon = _os.path.realpath(_os.getcwd())
        (self.state / "owner.json").write_text(_json.dumps({"repo": _canon, "fingerprint": hashlib.sha256(_canon.encode()).hexdigest()[:16]}))

    def _invoke(self, *argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--state-dir", str(self.state), *argv])
        return code, out.getvalue(), err.getvalue()

    def _query(self, sql, params=()):
        conn = sqlite3.connect(self.journal)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def _events(self):
        return self._query("SELECT count(*) FROM events")[0][0]

    def _backups(self):
        return sorted(self.state.glob("journal-backup-*.db"))

    def _add_gate_run(self, task, result):
        conn = sqlite3.connect(self.journal)
        try:
            cur = conn.execute(
                "INSERT INTO attempts (task, n, role, provider, started_at)"
                " VALUES (?, 1, 'code', 'fake', '2026-12-10T00:00:00Z')",
                (task,),
            )
            conn.execute(
                "INSERT INTO gate_runs (attempt, gate, command, result)"
                " VALUES (?, 'unit', 'true', ?)",
                (cur.lastrowid, result),
            )
            conn.commit()
        finally:
            conn.close()

    def test_grant_success(self):
        code, _, err = self._invoke("grant", "T-1")
        self.assertEqual(code, 0, err)
        self.assertEqual(self._events(), 1)
        self.assertEqual(len(self._backups()), 1)
        self.assertEqual(
            self._query("SELECT attempt_budget FROM tasks WHERE id = 'T-1'"),
            [(7,)],
        )

    def test_accept_success(self):
        self._add_gate_run("T-1", "PASS")
        code, _, err = self._invoke(
            "accept", "T-1", "--evidence", "all checks pass"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(self._events(), 1)
        self.assertEqual(len(self._backups()), 1)
        self.assertEqual(
            self._query("SELECT status, evidence FROM tasks WHERE id = 'T-1'"),
            [("DONE", "all checks pass")],
        )

    def test_block_success(self):
        code, _, err = self._invoke("block", "T-1", "--reason", "needs tool")
        self.assertEqual(code, 0, err)
        self.assertEqual(self._events(), 1)
        self.assertEqual(len(self._backups()), 1)
        self.assertEqual(
            self._query(
                "SELECT status, blocked_reason FROM tasks WHERE id = 'T-1'"
            ),
            [("BLOCKED", "needs tool")],
        )

    def test_note_success(self):
        code, _, err = self._invoke("note", "T-1", "owner says hi")
        self.assertEqual(code, 0, err)
        self.assertEqual(self._events(), 1)
        self.assertEqual(len(self._backups()), 1)
        self.assertEqual(
            self._query("SELECT status FROM tasks WHERE id = 'T-1'"), [("TODO",)]
        )

    def test_requeue_success(self):
        conn = sqlite3.connect(self.journal)
        conn.execute(
            "UPDATE tasks SET status = 'BLOCKED', blocked_reason = 'x'"
            " WHERE id = 'T-1'"
        )
        conn.commit()
        conn.close()
        code, _, err = self._invoke(
            "requeue", "T-1", "--candidate", "attempts/T-1/1/diff.patch"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(self._events(), 1)
        self.assertEqual(len(self._backups()), 1)
        self.assertEqual(
            self._query(
                "SELECT status, candidate, blocked_reason FROM tasks"
                " WHERE id = 'T-1'"
            ),
            [("TODO", "attempts/T-1/1/diff.patch", None)],
        )

    def test_unknown_task_is_refused_for_every_command(self):
        cases = [
            ("grant", "T-9"),
            ("accept", "T-9", "--evidence", "x"),
            ("block", "T-9", "--reason", "x"),
            ("note", "T-9", "text"),
            ("requeue", "T-9"),
        ]
        for argv in cases:
            with self.subTest(command=argv[0]):
                code, _, _ = self._invoke(*argv)
                self.assertNotEqual(code, 0)
                self.assertEqual(self._events(), 0)

    def test_accept_refused_without_a_pass_gate(self):
        self._add_gate_run("T-1", "FAIL")
        code, _, _ = self._invoke("accept", "T-1", "--evidence", "x")
        self.assertNotEqual(code, 0)
        self.assertEqual(self._events(), 0)
        code, _, _ = self._invoke("accept", "T-2", "--evidence", "x")
        self.assertNotEqual(code, 0)
        self.assertEqual(self._events(), 0)

    def test_grant_refuses_second_grant(self):
        self.assertEqual(self._invoke("grant", "T-1")[0], 0)
        code, _, _ = self._invoke("grant", "T-1")
        self.assertNotEqual(code, 0)
        self.assertEqual(self._events(), 1)
        self.assertEqual(
            self._query("SELECT attempt_budget FROM tasks WHERE id = 'T-1'"),
            [(7,)],
        )

    def test_lock_held_refuses_and_changes_nothing(self):
        fd = os.open(self.state / "lock", os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            code, _, err = self._invoke("grant", "T-1")
            self.assertNotEqual(code, 0)
            self.assertIn("locked", err)
            self.assertEqual(self._events(), 0)
            self.assertEqual(len(self._backups()), 0)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
