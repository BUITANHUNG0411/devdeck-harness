import tempfile
import time
import unittest
from pathlib import Path

from devdeck_harness.gates import run_gate_set
from devdeck_harness.journal import connect, seed


class GateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        self.log_dir = self.root / "gates"
        self.conn = connect(self.root / "journal.db")
        self.addCleanup(self.conn.close)
        seed(self.conn, {"T-1": {"id": "T-1", "title": "one"}})
        cur = self.conn.execute(
            "INSERT INTO attempts (task, n, role, provider, started_at)"
            " VALUES ('T-1', 1, 'code', 'fake', '2026-12-10T00:00:00Z')"
        )
        self.attempt = cur.lastrowid
        self.conn.commit()

    def _run(self, commands, cap_s=10):
        cfg = {"unit": {"commands": commands, "cap_minutes": 30}}
        return run_gate_set(
            self.conn, self.attempt, "unit", cfg, self.cwd, self.log_dir, cap_s
        )

    def _rows(self):
        return self.conn.execute(
            "SELECT gate, command, result, log_path, seconds FROM gate_runs"
            " ORDER BY id"
        ).fetchall()

    def test_pass(self):
        self.assertEqual(self._run(["true", "true"]), "PASS")
        self.assertEqual([r[2] for r in self._rows()], ["PASS", "PASS"])

    def test_fail(self):
        self.assertEqual(self._run(["true", "false"]), "FAIL")
        self.assertEqual([r[2] for r in self._rows()], ["PASS", "FAIL"])

    def test_blocked_missing_command(self):
        self.assertEqual(self._run(["devdeck-gate-missing-xyz"]), "BLOCKED")
        self.assertEqual([r[2] for r in self._rows()], ["BLOCKED"])

    def test_not_run_after_failure(self):
        marker = self.cwd / "marker.txt"
        self.assertEqual(self._run(["false", f"touch {marker}"]), "FAIL")
        self.assertEqual([r[2] for r in self._rows()], ["FAIL", "NOT_RUN"])
        self.assertFalse(marker.exists())

    def test_cap_kills_and_fails(self):
        started = time.monotonic()
        self.assertEqual(self._run(["sleep 30"], cap_s=1), "FAIL")
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual([r[2] for r in self._rows()], ["FAIL"])

    def test_log_file_and_exact_command(self):
        command = "echo gate-output-marker"
        self.assertEqual(self._run([command]), "PASS")
        row = self._rows()[0]
        self.assertEqual(row[1], command)
        log_path = Path(row[3])
        self.assertEqual(log_path, self.log_dir / "1-unit.log")
        self.assertTrue(log_path.exists())
        self.assertIn("gate-output-marker", log_path.read_text())


if __name__ == "__main__":
    unittest.main()
