import tempfile
import unittest
from pathlib import Path

from devdeck_harness.journal import connect, seed, write_tasks_md


class TasksMdTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "journal.db"
        self.tasks_md = self.dir / "TASKS.md"
        self.conn = connect(self.path)
        self.addCleanup(self.conn.close)
        seed(
            self.conn,
            {
                "T-1": {"id": "T-1", "title": "first task"},
                "T-2": {"id": "T-2", "title": "second task"},
            },
        )
        self.conn.execute(
            "UPDATE tasks SET status = 'IN_PROGRESS' WHERE id = 'T-2'"
        )
        self.conn.commit()

    def test_content_lists_each_task_id_and_state(self):
        write_tasks_md(self.conn, self.tasks_md)
        text = self.tasks_md.read_text()
        self.assertIn("T-1", text)
        self.assertIn("TODO", text)
        self.assertIn("T-2", text)
        self.assertIn("IN_PROGRESS", text)

    def test_two_regenerations_are_byte_identical(self):
        write_tasks_md(self.conn, self.tasks_md)
        first = self.tasks_md.read_bytes()
        write_tasks_md(self.conn, self.tasks_md)
        second = self.tasks_md.read_bytes()
        self.assertEqual(first, second)

    def test_changing_task_state_changes_file(self):
        write_tasks_md(self.conn, self.tasks_md)
        before = self.tasks_md.read_bytes()
        self.conn.execute(
            "UPDATE tasks SET status = 'DONE' WHERE id = 'T-1'"
        )
        self.conn.commit()
        write_tasks_md(self.conn, self.tasks_md)
        after = self.tasks_md.read_bytes()
        self.assertNotEqual(before, after)
        self.assertIn("DONE", after.decode())


if __name__ == "__main__":
    unittest.main()
