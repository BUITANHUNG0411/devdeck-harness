import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from devdeck_harness import cli, journal

ROOT = Path(__file__).resolve().parents[1]
TOP_LEVEL_KEYS = {"schema_version", "tasks", "decisions"}


class StatusTests(unittest.TestCase):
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
        conn.execute(
            "INSERT INTO attempts"
            " (task, n, role, provider, model, started_at, ended_at, outcome,"
            " counted) VALUES ('T-1', 1, 'code', 'fake', 'fake-model',"
            " '2026-12-10T00:00:00Z', '2026-12-10T00:01:00Z', 'IMPL_FAIL', 1)"
        )
        conn.execute(
            "INSERT INTO decisions (id, task, kind, status, created_at)"
            " VALUES ('D-1', 'T-1', 'new_dependency', 'OPEN',"
            " '2026-12-10T00:02:00Z')"
        )
        conn.execute(
            "INSERT INTO decisions (id, task, kind, status, created_at)"
            " VALUES ('D-2', 'T-2', 'new_dependency', 'ANSWERED',"
            " '2026-12-10T00:03:00Z')"
        )
        conn.commit()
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

    def test_text_lists_task_and_attempt(self):
        code, out, err = self._invoke("status")
        self.assertEqual(code, 0, err)
        self.assertIn("T-1", out)
        self.assertIn("TODO", out)
        self.assertIn("attempt 1", out)
        self.assertIn("fake", out)
        self.assertIn("D-1", out)
        self.assertNotIn("D-2", out)

    def test_json_is_stable_and_documented(self):
        code, first, err = self._invoke("status", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(first)
        self.assertEqual(set(data), TOP_LEVEL_KEYS)
        self.assertEqual(data["schema_version"], 4)

        tasks = {task["id"]: task for task in data["tasks"]}
        self.assertEqual(list(tasks), sorted(tasks))
        self.assertEqual(len(tasks["T-1"]["attempts"]), 1)
        attempt = tasks["T-1"]["attempts"][0]
        self.assertEqual(attempt["provider"], "fake")
        self.assertEqual(attempt["outcome"], "IMPL_FAIL")
        self.assertEqual([d["id"] for d in data["decisions"]], ["D-1"])

        code, second, err = self._invoke("status", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(first, second)

        docs = (ROOT / "docs" / "STATE_API.md").read_text()
        for key in data:
            self.assertIn(key, docs)


if __name__ == "__main__":
    unittest.main()
