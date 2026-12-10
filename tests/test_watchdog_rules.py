import copy
import unittest
from datetime import datetime, timedelta, timezone

from devdeck_harness.watchdog_rules import find_alarms

NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def healthy():
    return {
        "run_status": "RUNNING",
        "runner_active": True,
        "attempts": [],
        "in_progress": [],
        "last_event_at": {},
        "free_gb": 50.0,
        "stop_gb": 5.0,
        "clean_gb": 10.0,
        "leftover_pids": {},
        "open_decisions": [],
        "blocked_tasks": [],
        "disabled_providers": [],
    }


def attempt(task, age_s, cap_s=60, ended=False):
    return {
        "task": task,
        "started_at": (NOW - timedelta(seconds=age_s)).isoformat(),
        "cap_s": cap_s,
        "ended_at": (NOW - timedelta(seconds=1)).isoformat() if ended else None,
    }


class FindAlarmsTest(unittest.TestCase):
    def test_healthy_snapshot_raises_nothing(self):
        self.assertEqual(find_alarms(healthy(), NOW, set()), [])

    def test_runner_inactive_when_running_but_not_active(self):
        snap = healthy()
        snap["runner_active"] = False
        self.assertEqual(find_alarms(snap, NOW, set()), [("runner_inactive", None)])

    def test_stopped_run_with_inactive_runner_is_not_an_alarm(self):
        snap = healthy()
        snap["run_status"] = "STOPPED"
        snap["runner_active"] = False
        self.assertEqual(find_alarms(snap, NOW, set()), [])

    def test_attempt_over_cap(self):
        snap = healthy()
        snap["attempts"] = [attempt("T-1", age_s=61, cap_s=60)]
        self.assertEqual(find_alarms(snap, NOW, set()), [("attempt_over_cap", "T-1")])

    def test_attempt_exactly_at_cap_is_not_an_alarm(self):
        snap = healthy()
        snap["attempts"] = [attempt("T-1", age_s=60, cap_s=60)]
        self.assertEqual(find_alarms(snap, NOW, set()), [])

    def test_ended_attempt_is_not_an_alarm(self):
        snap = healthy()
        snap["attempts"] = [attempt("T-1", age_s=3600, cap_s=60, ended=True)]
        self.assertEqual(find_alarms(snap, NOW, set()), [])

    def test_no_progress_after_thirty_minutes(self):
        snap = healthy()
        snap["in_progress"] = ["T-2"]
        snap["last_event_at"] = {"T-2": (NOW - timedelta(minutes=31)).isoformat()}
        self.assertEqual(find_alarms(snap, NOW, set()), [("no_progress", "T-2")])

    def test_no_progress_exactly_thirty_minutes_is_not_an_alarm(self):
        snap = healthy()
        snap["in_progress"] = ["T-2"]
        snap["last_event_at"] = {"T-2": (NOW - timedelta(minutes=30)).isoformat()}
        self.assertEqual(find_alarms(snap, NOW, set()), [])

    def test_no_progress_uses_offset_aware_times(self):
        # 19:00 at +07:00 is 12:00 UTC; the last event 18:00 at +07:00 is 60 minutes old.
        snap = healthy()
        snap["in_progress"] = ["T-2"]
        snap["last_event_at"] = {"T-2": "2026-12-10T18:00:00+07:00"}
        self.assertEqual(find_alarms(snap, NOW, set()), [("no_progress", "T-2")])

    def test_in_progress_task_without_event_time_raises_nothing(self):
        snap = healthy()
        snap["in_progress"] = ["T-7"]
        snap["last_event_at"] = {}
        self.assertEqual(find_alarms(snap, NOW, set()), [])

    def test_disk_low_below_clean_threshold(self):
        snap = healthy()
        snap["free_gb"] = 9.9
        self.assertEqual(find_alarms(snap, NOW, set()), [("disk_low", None)])

    def test_disk_exactly_at_clean_threshold_is_not_an_alarm(self):
        snap = healthy()
        snap["free_gb"] = 10.0
        self.assertEqual(find_alarms(snap, NOW, set()), [])

    def test_disk_below_stop_threshold_is_one_alarm(self):
        snap = healthy()
        snap["free_gb"] = 4.0
        self.assertEqual(find_alarms(snap, NOW, set()), [("disk_low", None)])

    def test_leftover_processes(self):
        snap = healthy()
        snap["leftover_pids"] = {"T-3": [123, 456]}
        self.assertEqual(find_alarms(snap, NOW, set()), [("leftover_processes", "T-3")])

    def test_empty_pid_list_is_not_an_alarm(self):
        snap = healthy()
        snap["leftover_pids"] = {"T-3": []}
        self.assertEqual(find_alarms(snap, NOW, set()), [])

    def test_decision_open(self):
        snap = healthy()
        snap["open_decisions"] = [{"id": "D-20261210-001", "task": "T-012"}]
        self.assertEqual(find_alarms(snap, NOW, set()), [("decision_open", "D-20261210-001")])

    def test_task_blocked(self):
        snap = healthy()
        snap["blocked_tasks"] = ["T-5"]
        self.assertEqual(find_alarms(snap, NOW, set()), [("task_blocked", "T-5")])

    def test_provider_disabled(self):
        snap = healthy()
        snap["disabled_providers"] = ["agy"]
        self.assertEqual(find_alarms(snap, NOW, set()), [("provider_disabled", "agy")])

    def full_snapshot(self):
        snap = healthy()
        snap["runner_active"] = False
        snap["attempts"] = [attempt("T-1", age_s=61, cap_s=60), attempt("T-9", age_s=120, cap_s=60)]
        snap["in_progress"] = ["T-2", "T-4"]
        snap["last_event_at"] = {
            "T-2": (NOW - timedelta(minutes=31)).isoformat(),
            "T-4": (NOW - timedelta(minutes=40)).isoformat(),
        }
        snap["free_gb"] = 1.0
        snap["leftover_pids"] = {"T-3": [123]}
        snap["open_decisions"] = [{"id": "D-1", "task": "T-1"}]
        snap["blocked_tasks"] = ["T-5"]
        snap["disabled_providers"] = ["agy"]
        return snap

    def test_full_snapshot_returns_all_kinds_in_listed_order(self):
        expected = [
            ("runner_inactive", None),
            ("attempt_over_cap", "T-1"),
            ("attempt_over_cap", "T-9"),
            ("no_progress", "T-2"),
            ("no_progress", "T-4"),
            ("disk_low", None),
            ("leftover_processes", "T-3"),
            ("decision_open", "D-1"),
            ("task_blocked", "T-5"),
            ("provider_disabled", "agy"),
        ]
        self.assertEqual(find_alarms(self.full_snapshot(), NOW, set()), expected)

    def test_existing_pairs_are_skipped(self):
        existing = {("runner_inactive", None), ("attempt_over_cap", "T-1"), ("disk_low", None)}
        before = copy.deepcopy(existing)
        result = find_alarms(self.full_snapshot(), NOW, existing)
        self.assertNotIn(("runner_inactive", None), result)
        self.assertNotIn(("attempt_over_cap", "T-1"), result)
        self.assertNotIn(("disk_low", None), result)
        self.assertIn(("attempt_over_cap", "T-9"), result)
        self.assertEqual(len(result), 7)
        self.assertEqual(existing, before)

    def test_existing_matches_full_pair_only(self):
        snap = healthy()
        snap["blocked_tasks"] = ["T-5"]
        self.assertEqual(find_alarms(snap, NOW, {("task_blocked", None)}),
                         [("task_blocked", "T-5")])
        self.assertEqual(find_alarms(snap, NOW, {("provider_disabled", "T-5")}),
                         [("task_blocked", "T-5")])
        self.assertEqual(find_alarms(snap, NOW, {("task_blocked", "T-5")}), [])

    def test_duplicates_in_snapshot_are_reported_once(self):
        snap = healthy()
        snap["open_decisions"] = [{"id": "D-1", "task": "T-1"}, {"id": "D-1", "task": "T-2"}]
        snap["blocked_tasks"] = ["T-5", "T-5"]
        snap["attempts"] = [attempt("T-1", age_s=61), attempt("T-1", age_s=90)]
        self.assertEqual(find_alarms(snap, NOW, set()), [
            ("attempt_over_cap", "T-1"),
            ("decision_open", "D-1"),
            ("task_blocked", "T-5"),
        ])

    def test_no_duplicates_even_when_existing_is_empty(self):
        result = find_alarms(self.full_snapshot(), NOW, set())
        self.assertEqual(len(result), len(set(result)))


if __name__ == "__main__":
    unittest.main()
