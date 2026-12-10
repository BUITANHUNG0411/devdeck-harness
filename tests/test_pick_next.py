import datetime
import json
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.chain import PAUSE, PAUSE_KIND, WAIT, pick_next
from devdeck_harness.journal import connect, seed

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


class _Stub:
    def __init__(self, name, available=True):
        self.name = name
        self._available = available

    def available(self):
        return self._available


class PickNextTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.conn = connect(self.root / "journal.db")
        self.addCleanup(self.conn.close)
        seed(
            self.conn,
            {
                "T-1": {"id": "T-1", "title": "one"},
                "T-2": {"id": "T-2", "title": "two"},
            },
        )

    def _cooldown(self, provider, until):
        self.conn.execute(
            "INSERT INTO provider_state (provider, last_outcome, cooldown_until)"
            " VALUES (?, 'QUOTA', ?)",
            (provider, until.isoformat()),
        )
        self.conn.commit()

    def _disabled(self, provider):
        self.conn.execute(
            "INSERT INTO provider_state (provider, last_outcome)"
            " VALUES (?, 'AUTH')",
            (provider,),
        )
        self.conn.commit()

    def _status(self, task):
        return self.conn.execute(
            "SELECT status, attempts_counted FROM tasks WHERE id = ?", (task,)
        ).fetchone()

    def _attempts(self):
        return self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]

    def _decisions(self):
        return self.conn.execute(
            "SELECT id, task, kind, status FROM decisions"
        ).fetchall()

    def _pick(self, tasks, chain, adapters):
        return pick_next(
            self.conn, tasks, chain, adapters, NOW, self.root
        )

    def test_all_providers_in_cooldown_task_waits_without_budget(self):
        until = NOW + datetime.timedelta(hours=1)
        self._cooldown("opencode-free", until)
        self._cooldown("agy", until)
        adapters = {
            "opencode-free": _Stub("opencode-free"),
            "agy": _Stub("agy"),
        }
        result = self._pick(
            [("T-1", "small")],
            {"small": ["opencode-free", "agy"]},
            adapters,
        )
        self.assertEqual(result, (WAIT, None))
        self.assertEqual(self._status("T-1"), ("TODO", 0))
        self.assertEqual(self._attempts(), 0)

    def test_all_providers_disabled_pauses_with_one_decision(self):
        providers = ["agy", "claude-haiku", "opencode-free"]
        for name in providers:
            self._disabled(name)
        adapters = {name: _Stub(name) for name in providers}

        result = self._pick(
            [("T-1", "medium")],
            {"medium": providers},
            adapters,
        )

        self.assertEqual(result[0], PAUSE)
        decision_id = result[1]
        self.assertTrue(decision_id)
        rows = self._decisions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], (decision_id, None, PAUSE_KIND, "OPEN"))
        self.assertEqual(self._status("T-1"), ("TODO", 0))
        self.assertEqual(self._attempts(), 0)

    def test_one_cooldown_and_others_disabled_waits(self):
        self._cooldown("agy", NOW + datetime.timedelta(minutes=15))
        self._disabled("claude-haiku")
        self._disabled("opencode-free")
        providers = ["agy", "claude-haiku", "opencode-free"]
        adapters = {name: _Stub(name) for name in providers}

        result = self._pick(
            [("T-1", "medium")],
            {"medium": providers},
            adapters,
        )

        self.assertEqual(result, (WAIT, None))
        self.assertEqual(self._status("T-1"), ("TODO", 0))
        self.assertEqual(self._attempts(), 0)

    def test_no_runnable_task_pauses_with_one_decision(self):
        self.conn.execute("UPDATE tasks SET status = 'DONE' WHERE id = 'T-1'")
        self.conn.execute(
            "UPDATE tasks SET status = 'BLOCKED' WHERE id = 'T-2'"
        )
        self.conn.commit()
        adapters = {"opencode-free": _Stub("opencode-free")}

        result = self._pick(
            [("T-1", "small"), ("T-2", "small")],
            {"small": ["opencode-free"]},
            adapters,
        )

        self.assertEqual(result[0], PAUSE)
        decision_id = result[1]
        self.assertTrue(decision_id)
        rows = self._decisions()
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0], (decision_id, None, PAUSE_KIND, "OPEN")
        )
        path = self.root / "decisions" / (decision_id + ".json")
        self.assertTrue(path.exists())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["id"], decision_id)
        self.assertEqual(data["kind"], PAUSE_KIND)
        self.assertEqual(data["blocks"], "loop")
        self.assertEqual(data["status"], "OPEN")
        self.assertEqual(self._attempts(), 0)

    def test_second_call_does_not_open_a_second_pause_decision(self):
        adapters = {"opencode-free": _Stub("opencode-free")}
        tasks = [{"id": "T-1", "size": "small", "status": "DONE"}]

        first = self._pick(tasks, {"small": ["opencode-free"]}, adapters)
        second = self._pick(tasks, {"small": ["opencode-free"]}, adapters)

        self.assertEqual(first, second)
        self.assertEqual(first[0], PAUSE)
        self.assertEqual(len(self._decisions()), 1)
        files = list((self.root / "decisions").glob("*.json"))
        self.assertEqual(len(files), 1)

    def test_runnable_task_is_chosen_while_another_waits(self):
        adapters = {
            "opencode-free": _Stub("opencode-free", available=False),
            "agy": _Stub("agy", available=True),
        }
        tasks = [
            {"id": "T-1", "size": "small"},
            {"id": "T-2", "size": "medium"},
        ]
        result = self._pick(
            tasks,
            {"small": ["opencode-free"], "medium": ["agy"]},
            adapters,
        )

        task, provider = result
        self.assertEqual(task, "T-2")
        self.assertIs(provider, adapters["agy"])
        self.assertEqual(self._status("T-1"), ("TODO", 0))
        self.assertEqual(self._status("T-2"), ("TODO", 0))
        self.assertEqual(self._attempts(), 0)


if __name__ == "__main__":
    unittest.main()
