import random
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from devdeck_harness.gates import run_gate_set
from devdeck_harness.journal import connect, seed


class LeftoverGateTests(unittest.TestCase):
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

    def test_leftover_fails_and_is_killed(self):
        marker = str(random.randint(10**8, 10**9 - 1))
        command = f"sh -c 'sleep 30.{marker} & exit 0'"
        self.assertEqual(self._run([command]), "FAIL")
        row = self._rows()[0]
        self.assertEqual(row[2], "FAIL")
        log = Path(row[3]).read_text()
        self.assertIn("leftover processes", log)
        deadline = time.monotonic() + 3
        found = None
        while True:
            found = subprocess.run(
                ["pgrep", "-f", f"^sleep 30.{marker}"],
                capture_output=True,
                text=True,
            )
            if found.returncode != 0 or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        self.assertEqual(found.returncode, 1, found.stdout)

    def test_no_leftover_passes(self):
        self.assertEqual(self._run(["true"]), "PASS")
        log = Path(self._rows()[0][3]).read_text()
        self.assertNotIn("leftover processes", log)


if __name__ == "__main__":
    unittest.main()
