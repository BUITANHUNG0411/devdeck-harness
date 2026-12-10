import tempfile
import unittest
from pathlib import Path

from devdeck_harness.journal import SCHEMA_VERSION, connect, seed

TABLES = {
    "meta",
    "tasks",
    "attempts",
    "gate_runs",
    "reviews",
    "provider_state",
    "decisions",
    "alarms",
    "backlog",
    "events",
}


class JournalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "journal.db"

    def test_schema_tables_exist(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        self.assertEqual(TABLES, {name for (name,) in rows})

    def test_schema_version_is_1(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        value = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        self.assertEqual(value, (str(SCHEMA_VERSION),))
        self.assertEqual(SCHEMA_VERSION, 1)

    def test_journal_mode_wal_and_synchronous_full(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone(), ("wal",))
        self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (2,))

    def test_reopening_twice_keeps_data_and_version(self):
        conn = connect(self.path)
        conn.execute(
            "INSERT INTO tasks (id, title, status, updated_at)"
            " VALUES ('T-001', 'first', 'TODO', '2026-12-10T00:00:00Z')"
        )
        conn.commit()
        conn.close()

        for _ in range(2):
            conn = connect(self.path)
            rows = conn.execute("SELECT id, title FROM tasks").fetchall()
            self.assertEqual(rows, [("T-001", "first")])
            versions = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchall()
            self.assertEqual(versions, [("1",)])
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone(), ("wal",))
            self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (2,))
            conn.close()

    def test_seed_inserts_new_tasks_as_todo(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        seed(conn, {"T-001": {"id": "T-001", "title": "first"}})
        self.assertEqual(
            conn.execute("SELECT id, title, status FROM tasks").fetchall(),
            [("T-001", "first", "TODO")],
        )

    def test_reseeding_is_a_noop(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        plan = {"T-001": {"id": "T-001", "title": "first"}}
        seed(conn, plan)
        before = conn.execute(
            "SELECT id, title, status, updated_at FROM tasks"
        ).fetchall()
        seed(conn, plan)
        after = conn.execute(
            "SELECT id, title, status, updated_at FROM tasks"
        ).fetchall()
        self.assertEqual(before, after)

    def test_seed_leaves_existing_row_untouched(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        conn.execute(
            "INSERT INTO tasks (id, title, status, updated_at)"
            " VALUES ('T-001', 'old title', 'IN_PROGRESS', '2026-01-01T00:00:00Z')"
        )
        conn.commit()
        seed(conn, {"T-001": {"id": "T-001", "title": "new title"}})
        self.assertEqual(
            conn.execute(
                "SELECT id, title, status, updated_at FROM tasks"
            ).fetchall(),
            [("T-001", "old title", "IN_PROGRESS", "2026-01-01T00:00:00Z")],
        )

    def test_seed_inserts_task_added_to_plan_later(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        seed(conn, {"T-001": {"id": "T-001", "title": "first"}})
        seed(
            conn,
            {
                "T-001": {"id": "T-001", "title": "first"},
                "T-002": {"id": "T-002", "title": "second"},
            },
        )
        self.assertEqual(
            conn.execute("SELECT id, title, status FROM tasks ORDER BY id").fetchall(),
            [("T-001", "first", "TODO"), ("T-002", "second", "TODO")],
        )


if __name__ == "__main__":
    unittest.main()
