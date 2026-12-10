import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from devdeck_harness import cli
from devdeck_harness import journal
from devdeck_harness.watchdog import run_once

NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
STAMP = "2026-12-10T12:00:00+00:00"


def _iso(delta):
    return (NOW - delta).isoformat()


class WatchdogTest(unittest.TestCase):
    def setUp(self):
        self.reset()

    def reset(self):
        """A new temp state dir and journal; cleaned up after the test."""
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state)
        self.conn = journal.connect(os.path.join(self.state, "journal.db"))
        self.addCleanup(self.conn.close)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.notified = []
        self.wakes = []
        self.raw = {"watchdog": {"attempt_cap_s": 60}}

    def add_task(self, task_id, status):
        self.conn.execute(
            "INSERT INTO tasks (id, title, status, updated_at) VALUES (?, 'x', ?, ?)",
            (task_id, status, STAMP),
        )

    def check(self, conn=None, raw=None, unit_active=True, free=50.0, leftover=None,
              wake_flag=False):
        return run_once(
            conn or self.conn,
            self.state,
            self.raw if raw is None else raw,
            NOW,
            unit_active=lambda: unit_active,
            free_gb=lambda: free,
            leftover_pids=lambda: dict(leftover or {}),
            notify=lambda title, body: self.notified.append((title, body)),
            wake_run=self.wakes.append,
            wake_flag=wake_flag,
        )

    def alarm_rows(self):
        return self.conn.execute("SELECT kind, task FROM alarms ORDER BY id").fetchall()

    def alarm_files(self):
        folder = os.path.join(self.state, "alarms")
        return sorted(name for name in os.listdir(folder) if name.endswith(".json"))

    # One prepared state per alarm kind. Each returns the kwargs for run_once.
    def prepare(self, kind):
        if kind == "runner_inactive":
            self.conn.execute("INSERT INTO meta (key, value) VALUES ('run_status', 'RUNNING')")
            return {"unit_active": False}
        if kind == "attempt_over_cap":
            self.add_task("T-1", "IN_PROGRESS")
            self.conn.execute(
                "INSERT INTO attempts (task, n, role, provider, started_at)"
                " VALUES ('T-1', 1, 'code', 'opencode-free', ?)",
                (_iso(timedelta(seconds=120)),),
            )
            return {}
        if kind == "no_progress":
            self.add_task("T-2", "IN_PROGRESS")
            # SQLite CURRENT_TIMESTAMP style (naive, UTC) must work too.
            old = NOW - timedelta(minutes=31)
            self.conn.execute(
                "INSERT INTO events (at, actor, task, kind, detail)"
                " VALUES (?, 'runner', 'T-2', 'note', 'x')",
                (old.strftime("%Y-%m-%d %H:%M:%S"),),
            )
            return {}
        if kind == "disk_low":
            return {"free": 1.0}
        if kind == "leftover_processes":
            return {"leftover": {"T-3": [123]}}
        if kind == "decision_open":
            self.conn.execute(
                "INSERT INTO decisions (id, task, kind, status, created_at)"
                " VALUES ('D-1', 'T-4', 'new_dependency', 'OPEN', ?)",
                (STAMP,),
            )
            return {}
        if kind == "task_blocked":
            self.add_task("T-5", "BLOCKED")
            return {}
        if kind == "provider_disabled":
            self.conn.execute(
                "INSERT INTO provider_state (provider, last_outcome) VALUES ('agy', 'AUTH')"
            )
            return {}
        raise AssertionError(kind)

    EXPECTED = {
        "runner_inactive": None,
        "attempt_over_cap": "T-1",
        "no_progress": "T-2",
        "disk_low": None,
        "leftover_processes": "T-3",
        "decision_open": "D-1",
        "task_blocked": "T-5",
        "provider_disabled": "agy",
    }

    def test_each_kind_raises_exactly_that_alarm(self):
        for kind, key in self.EXPECTED.items():
            with self.subTest(kind=kind):
                self.reset()
                kwargs = self.prepare(kind)
                raised = self.check(**kwargs)
                self.assertEqual([(k, key_) for k, key_, _ in raised], [(kind, key)])
                self.assertEqual(self.alarm_rows(), [(kind, key)])
                files = self.alarm_files()
                self.assertEqual(len(files), 1)
                with open(os.path.join(self.state, "alarms", files[0])) as f:
                    data = json.load(f)
                self.assertEqual(data["kind"], kind)
                self.assertEqual(data["task"], key)
                self.assertEqual(data["at"], STAMP)
                self.assertTrue(data["detail"])
                events = self.conn.execute(
                    "SELECT actor, kind FROM events WHERE kind = 'alarm'"
                ).fetchall()
                self.assertEqual(events, [("watchdog", "alarm")])
                self.assertEqual(len(self.notified), 1)

    def test_naive_event_time_is_read_as_utc(self):
        self.prepare("no_progress")
        self.assertEqual([k for k, _, _ in self.check()], ["no_progress"])

    def test_healthy_journal_raises_nothing(self):
        self.assertEqual(self.check(), [])
        self.assertEqual(self.alarm_rows(), [])
        self.assertEqual(self.notified, [])

    def test_second_run_raises_nothing_new(self):
        kwargs = self.prepare("attempt_over_cap")
        self.prepare("disk_low")
        kwargs["free"] = 1.0
        first = self.check(**kwargs)
        self.assertEqual(
            sorted((k, key) for k, key, _ in first),
            [("attempt_over_cap", "T-1"), ("disk_low", None)],
        )
        self.assertEqual(self.check(**kwargs), [])
        self.assertEqual(len(self.alarm_rows()), 2)
        self.assertEqual(len(self.alarm_files()), 2)
        self.assertEqual(len(self.notified), 2)

    def test_wake_is_off_by_default(self):
        kwargs = self.prepare("runner_inactive")
        self.raw = {"watchdog": {"wake_command": ["fake"], "wake_kinds": ["runner_inactive"]}}
        self.assertEqual(len(self.check(**kwargs)), 1)
        self.assertEqual(self.wakes, [])
        self.assertFalse(os.path.exists(os.path.join(self.state, "wake-count.json")))

    def test_wake_flag_alone_enables_wake(self):
        kwargs = self.prepare("runner_inactive")
        self.raw = {"watchdog": {"wake_command": ["fake"], "wake_kinds": ["runner_inactive"]}}
        self.check(wake_flag=True, **kwargs)
        self.assertEqual(self.wakes, [["fake", "runner_inactive"]])

    def test_wake_is_capped_per_day(self):
        self.raw = {"watchdog": {
            "wake": True,
            "wake_per_day": 2,
            "wake_command": ["fake"],
            "wake_kinds": ["runner_inactive"],
        }}
        for i in range(3):
            # A fresh journal per round, so runner_inactive is a new alarm each time.
            conn = journal.connect(os.path.join(self.tmp, f"journal-{i}.db"))
            try:
                conn.execute("INSERT INTO meta (key, value) VALUES ('run_status', 'RUNNING')")
                raised = self.check(conn=conn, unit_active=False)
            finally:
                conn.close()
            self.assertEqual([k for k, _, _ in raised], ["runner_inactive"])
        self.assertEqual(self.wakes, [["fake", "runner_inactive"]] * 2)

    def test_watchdog_without_once_returns_64(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["watchdog"]), 64)
        self.assertIn("usage", err.getvalue())


if __name__ == "__main__":
    unittest.main()
