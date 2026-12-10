import os
import shlex
import stat
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.gates import run_gate_set
from devdeck_harness.journal import connect, seed


class GateWrapperTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        self.log_dir = self.root / "gates"
        self.logf = self.root / "wrapper-argv.txt"
        self.script = self.root / "wrapper.sh"
        self.script.write_text(
            "#!/bin/sh\n"
            f"LOGF={shlex.quote(str(self.logf))}\n"
            'printf "%s\\n" "$@" > "$LOGF"\n'
            "shift 2\n"
            'exec "$@"\n',
            encoding="utf-8",
        )
        os.chmod(self.script, stat.S_IRWXU)
        self.conn = connect(self.root / "journal.db")
        self.addCleanup(self.conn.close)
        seed(self.conn, {"T-1": {"id": "T-1", "title": "one"}})
        cur = self.conn.execute(
            "INSERT INTO attempts (task, n, role, provider, started_at)"
            " VALUES ('T-1', 1, 'code', 'fake', '2026-12-10T00:00:00Z')"
        )
        self.attempt = cur.lastrowid
        self.conn.commit()

    def _run(self, cmd, wrapper, cap_s=10):
        cfg = {"unit": {"commands": [cmd], "cap_minutes": 30}}
        return run_gate_set(
            self.conn,
            self.attempt,
            "unit",
            cfg,
            self.cwd,
            self.log_dir,
            cap_s,
            wrapper=wrapper,
        )

    def test_wrapper_called_with_worktree_cap_then_sh_c_cmd(self):
        cmd = "echo wrapped-ok"
        wrapper = [str(self.script), str(self.cwd), "600"]
        overall = self._run(cmd, wrapper, cap_s=600)
        self.assertEqual(overall, "PASS")
        argv = self.logf.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            argv,
            [str(self.cwd), "600", "env", "PYTHONDONTWRITEBYTECODE=1", "sh", "-c", cmd],
        )
        rows = self.conn.execute(
            "SELECT command, result FROM gate_runs ORDER BY id"
        ).fetchall()
        self.assertEqual(rows, [(cmd, "PASS")])

    def test_no_wrapper_does_not_call_script(self):
        overall = self._run("echo plain-ok", None)
        self.assertEqual(overall, "PASS")
        self.assertFalse(self.logf.exists())
        rows = self.conn.execute(
            "SELECT command, result FROM gate_runs ORDER BY id"
        ).fetchall()
        self.assertEqual(rows, [("echo plain-ok", "PASS")])


if __name__ == "__main__":
    unittest.main()
