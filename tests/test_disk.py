import datetime
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.config import ConfigError, load_harness
from devdeck_harness.disk import clean_done_builds, disk_guard
from devdeck_harness.journal import connect

MINIMAL = """
[project]
name = "demo"

[gates.test]
commands = ["true"]
"""

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)
DISK = {"clean_gb": 10, "stop_gb": 3}


class CleanDoneBuildsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT)"
        )
        self.conn.executemany(
            "INSERT INTO tasks (id, status) VALUES (?, ?)",
            [("done-task", "DONE"), ("todo-task", "TODO")],
        )
        self.conn.commit()
        for task in ("done-task", "todo-task"):
            (self.state_dir / "build" / task).mkdir(parents=True)
            (self.state_dir / "build" / task / "out.txt").write_text("x")
            attempt = self.state_dir / "attempts" / task / "a1" / "build"
            attempt.mkdir(parents=True)
            (attempt / "out.txt").write_text("x")
        self.other = self.state_dir / "attempts" / "done-task" / "a1" / "log.txt"
        self.other.write_text("keep")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_deletes_only_done_task_dirs(self):
        deleted = clean_done_builds(self.conn, self.state_dir)

        self.assertFalse((self.state_dir / "build" / "done-task").exists())
        self.assertFalse(
            (self.state_dir / "attempts" / "done-task" / "a1" / "build").exists()
        )
        self.assertTrue((self.state_dir / "build" / "todo-task").exists())
        self.assertTrue(
            (self.state_dir / "attempts" / "todo-task" / "a1" / "build").exists()
        )
        self.assertTrue(self.other.exists())
        self.assertEqual(
            sorted(deleted),
            sorted(
                [
                    str(self.state_dir / "build" / "done-task"),
                    str(self.state_dir / "attempts" / "done-task" / "a1" / "build"),
                ]
            ),
        )


class DiskGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        self.conn = connect(self.state_dir / "journal.db")
        # Real journal schema: the task state lives in tasks.status.
        self.conn.executemany(
            "INSERT INTO tasks (id, title, status, updated_at)"
            " VALUES (?, 'x', ?, '2026-01-01T00:00:00+00:00')",
            [("done-task", "DONE"), ("todo-task", "TODO")],
        )
        self.conn.commit()
        for task in ("done-task", "todo-task"):
            build = self.state_dir / "build" / task
            build.mkdir(parents=True)
            (build / "out.txt").write_text("x")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _guard(self, free_values):
        values = iter(free_values)
        return disk_guard(
            self.conn,
            self.state_dir,
            DISK,
            free_gb_fn=lambda: next(values),
            now=NOW,
        )

    def _decisions(self):
        return self.conn.execute(
            "SELECT id, task, kind, status FROM decisions"
        ).fetchall()

    def test_plenty_of_space_returns_ok_and_keeps_done_build(self):
        result = self._guard([50.0])

        self.assertEqual(result, "OK")
        self.assertTrue((self.state_dir / "build" / "done-task").exists())
        self.assertEqual(self._decisions(), [])

    def test_cleaning_frees_enough_returns_cleaned(self):
        result = self._guard([1.0, 12.0])

        self.assertEqual(result, "CLEANED")
        self.assertFalse((self.state_dir / "build" / "done-task").exists())
        self.assertTrue((self.state_dir / "build" / "todo-task").exists())
        self.assertEqual(self._decisions(), [])

    def test_still_below_stop_opens_one_open_disk_low_decision(self):
        result = self._guard([1.0, 1.0])

        self.assertEqual(result, "STOP")
        rows = self._decisions()
        self.assertEqual(len(rows), 1)
        decision_id, task, kind, status = rows[0]
        self.assertEqual((task, kind, status), (None, "disk_low", "OPEN"))
        path = self.state_dir / "decisions" / (decision_id + ".json")
        self.assertTrue(path.exists())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["id"], decision_id)
        self.assertEqual(data["kind"], "disk_low")
        self.assertEqual(data["status"], "OPEN")
        self.assertTrue(data["question_vi"])
        self.assertTrue(data["context_vi"])
        self.assertEqual(
            [option["id"] for option in data["options"]], ["retry", "stop"]
        )

    def test_second_call_keeps_single_disk_low_decision(self):
        self.assertEqual(self._guard([1.0, 1.0]), "STOP")
        self.assertEqual(self._guard([1.0, 1.0]), "STOP")

        self.assertEqual(len(self._decisions()), 1)
        files = list((self.state_dir / "decisions").glob("*.json"))
        self.assertEqual(len(files), 1)


class DiskConfigTest(unittest.TestCase):
    def _load(self, disk_block=""):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".toml", delete=False
        ) as f:
            f.write(MINIMAL + disk_block)
            path = f.name
        try:
            return load_harness(path)
        finally:
            Path(path).unlink()

    def test_disk_defaults_when_absent(self):
        harness = self._load()
        self.assertEqual(harness["disk"], {"clean_gb": 10, "stop_gb": 3})

    def test_disk_custom_values_read(self):
        harness = self._load('[disk]\nclean_gb = 20.5\nstop_gb = 4\n')
        self.assertEqual(harness["disk"], {"clean_gb": 20.5, "stop_gb": 4})

    def test_stop_gb_greater_than_clean_gb_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load("[disk]\nclean_gb = 10\nstop_gb = 11\n")
        self.assertIn("disk.stop_gb", str(ctx.exception))

    def test_non_number_field_rejected_naming_field(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load("[disk]\nclean_gb = true\n")
        self.assertIn("disk.clean_gb", str(ctx.exception))
        with self.assertRaises(ConfigError) as ctx:
            self._load('[disk]\nstop_gb = "3"\n')
        self.assertIn("disk.stop_gb", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
