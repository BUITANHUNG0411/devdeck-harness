import multiprocessing
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from devdeck_harness.journal import connect, connect_readonly


def _write_many(path, count, started):
    conn = connect(path)
    try:
        for i in range(count):
            task = f"T-{i:05d}"
            conn.execute(
                "INSERT INTO tasks (id, title, status, updated_at)"
                " VALUES (?, ?, 'TODO', '2026-12-10T00:00:00Z')",
                (task, f"task {i}"),
            )
            conn.execute(
                "INSERT INTO events (actor, task, kind, detail)"
                " VALUES ('runner', ?, 'note', ?)",
                (task, f"note {i}"),
            )
            conn.commit()
            if i == 0:
                started.set()
            time.sleep(0.002)
    finally:
        conn.close()


def _missing_events(conn):
    return conn.execute(
        "SELECT COUNT(*) FROM tasks t WHERE NOT EXISTS"
        " (SELECT 1 FROM events e WHERE e.task = t.id)"
    ).fetchone()[0]


class JournalReadOnlyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "journal.db"
        conn = connect(self.path)
        conn.close()

    def test_reader_sees_consistent_transactions(self):
        ctx = multiprocessing.get_context("fork")
        started = ctx.Event()
        count = 200
        proc = ctx.Process(target=_write_many, args=(str(self.path), count, started))
        proc.start()
        self.addCleanup(lambda: proc.is_alive() and proc.terminate())
        try:
            self.assertTrue(started.wait(5), "writer did not start")
            reads = 0
            while proc.is_alive():
                conn = connect_readonly(self.path)
                try:
                    conn.execute("BEGIN")
                    try:
                        tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
                        missing = _missing_events(conn)
                    finally:
                        conn.rollback()
                finally:
                    conn.close()
                self.assertGreaterEqual(tasks, 1)
                self.assertEqual(missing, 0, "task visible without its events row")
                reads += 1
            proc.join(10)
            self.assertFalse(proc.is_alive(), "writer did not finish")
            self.assertEqual(proc.exitcode, 0)
            self.assertGreater(reads, 0)
        finally:
            if proc.is_alive():
                proc.terminate()
                proc.join(5)

        conn = connect_readonly(self.path)
        try:
            total = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            missing = _missing_events(conn)
        finally:
            conn.close()
        self.assertEqual(total, count)
        self.assertEqual(missing, 0)

    def test_writing_through_readonly_connection_fails(self):
        conn = connect_readonly(self.path)
        self.addCleanup(conn.close)
        with self.assertRaises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO events (actor, kind, detail)"
                " VALUES ('gui', 'note', 'should fail')"
            )


if __name__ == "__main__":
    unittest.main()
