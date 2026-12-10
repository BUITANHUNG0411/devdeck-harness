import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from devdeck_harness.wake import maybe_wake

CMD = ["claude", "-p", "Read the alarm, act by the skills, then stop."]
KINDS = ["runner_inactive", "decision_open"]
NOW = datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc)


class FakeRun:
    """Records argv lists instead of starting a process."""

    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def __call__(self, argv):
        self.calls.append(list(argv))
        if self.error is not None:
            raise self.error
        return 0


def make_cfg(**overrides):
    cfg = {"wake": True, "wake_per_day": 1, "wake_command": list(CMD),
           "wake_kinds": list(KINDS)}
    cfg.update(overrides)
    return cfg


def without(d, key):
    d = dict(d)
    del d[key]
    return d


class MaybeWakeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = pathlib.Path(tmp.name)
        self.count_file = self.state / "wake-count.json"

    def read_count(self):
        with open(self.count_file, encoding="utf-8") as f:
            return json.load(f)

    def write_count(self, date, count):
        self.count_file.write_text(json.dumps({"date": date, "count": count}), encoding="utf-8")

    def test_wake_is_off_by_default(self):
        run = FakeRun()
        self.assertFalse(maybe_wake(self.state, without(make_cfg(), "wake"),
                                    "runner_inactive", NOW, run))
        self.assertEqual(run.calls, [])
        self.assertFalse(self.count_file.exists())

    def test_wake_false_returns_false(self):
        run = FakeRun()
        self.assertFalse(maybe_wake(self.state, make_cfg(wake=False),
                                    "runner_inactive", NOW, run))
        self.assertEqual(run.calls, [])
        self.assertFalse(self.count_file.exists())

    def test_allowed_kind_calls_run_once_with_alarm_kind_appended(self):
        run = FakeRun()
        self.assertTrue(maybe_wake(self.state, make_cfg(), "runner_inactive", NOW, run))
        self.assertEqual(run.calls, [CMD + ["runner_inactive"]])

    def test_records_count_for_utc_date(self):
        maybe_wake(self.state, make_cfg(), "runner_inactive", NOW, FakeRun())
        self.assertEqual(self.read_count(), {"date": "2026-12-10", "count": 1})

    def test_kind_not_in_wake_kinds_is_refused_without_file(self):
        run = FakeRun()
        self.assertFalse(maybe_wake(self.state, make_cfg(), "disk_low", NOW, run))
        self.assertEqual(run.calls, [])
        self.assertFalse(self.count_file.exists())

    def test_missing_wake_kinds_refuses_every_kind(self):
        run = FakeRun()
        cfg = without(make_cfg(), "wake_kinds")
        self.assertFalse(maybe_wake(self.state, cfg, "runner_inactive", NOW, run))
        self.assertEqual(run.calls, [])

    def test_default_limit_is_one_per_day(self):
        run = FakeRun()
        cfg = without(make_cfg(), "wake_per_day")
        self.assertTrue(maybe_wake(self.state, cfg, "runner_inactive", NOW, run))
        self.assertFalse(maybe_wake(self.state, cfg, "runner_inactive", NOW + timedelta(hours=1), run))
        self.assertEqual(len(run.calls), 1)
        self.assertEqual(self.read_count()["count"], 1)

    def test_limit_two_allows_two_wakes(self):
        run = FakeRun()
        cfg = make_cfg(wake_per_day=2)
        results = [maybe_wake(self.state, cfg, "decision_open", NOW, run) for _ in range(3)]
        self.assertEqual(results, [True, True, False])
        self.assertEqual(len(run.calls), 2)

    def test_limit_zero_allows_no_wake(self):
        run = FakeRun()
        self.assertFalse(maybe_wake(self.state, make_cfg(wake_per_day=0),
                                    "runner_inactive", NOW, run))
        self.assertEqual(run.calls, [])

    def test_limit_above_three_is_capped_at_three(self):
        run = FakeRun()
        cfg = make_cfg(wake_per_day=5)
        results = [maybe_wake(self.state, cfg, "runner_inactive", NOW, run) for _ in range(4)]
        self.assertEqual(results, [True, True, True, False])
        self.assertEqual(len(run.calls), 3)
        self.assertEqual(self.read_count()["count"], 3)

    def test_limit_three_is_allowed(self):
        run = FakeRun()
        cfg = make_cfg(wake_per_day=3)
        results = [maybe_wake(self.state, cfg, "runner_inactive", NOW, run) for _ in range(4)]
        self.assertEqual(results, [True, True, True, False])

    def test_existing_count_at_limit_refuses_without_run_or_write(self):
        self.write_count("2026-12-10", 1)
        run = FakeRun()
        self.assertFalse(maybe_wake(self.state, make_cfg(), "runner_inactive", NOW, run))
        self.assertEqual(run.calls, [])
        self.assertEqual(self.read_count(), {"date": "2026-12-10", "count": 1})

    def test_existing_count_below_limit_is_incremented(self):
        self.write_count("2026-12-10", 1)
        run = FakeRun()
        cfg = make_cfg(wake_per_day=2)
        self.assertTrue(maybe_wake(self.state, cfg, "runner_inactive", NOW, run))
        self.assertEqual(self.read_count(), {"date": "2026-12-10", "count": 2})

    def test_new_utc_date_resets_count(self):
        self.write_count("2026-12-09", 1)
        run = FakeRun()
        self.assertTrue(maybe_wake(self.state, make_cfg(), "runner_inactive", NOW, run))
        self.assertEqual(self.read_count(), {"date": "2026-12-10", "count": 1})

    def test_next_day_allows_a_wake_after_limit_was_reached(self):
        run = FakeRun()
        cfg = make_cfg()
        self.assertTrue(maybe_wake(self.state, cfg, "runner_inactive", NOW, run))
        self.assertFalse(maybe_wake(self.state, cfg, "runner_inactive", NOW, run))
        tomorrow = datetime(2026, 12, 11, 0, 30, tzinfo=timezone.utc)
        self.assertTrue(maybe_wake(self.state, cfg, "runner_inactive", tomorrow, run))
        self.assertEqual(self.read_count(), {"date": "2026-12-11", "count": 1})
        self.assertEqual(len(run.calls), 2)

    def test_day_uses_utc_not_local_offset(self):
        # 23:30 at UTC-5 is 04:30 the next day in UTC.
        late_local = datetime(2026, 12, 10, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
        self.assertTrue(maybe_wake(self.state, make_cfg(), "runner_inactive", late_local, FakeRun()))
        self.assertEqual(self.read_count()["date"], "2026-12-11")

    def test_early_morning_plus_seven_is_previous_utc_day(self):
        early_local = datetime(2026, 12, 10, 6, 0, tzinfo=timezone(timedelta(hours=7)))
        self.assertTrue(maybe_wake(self.state, make_cfg(), "runner_inactive", early_local, FakeRun()))
        self.assertEqual(self.read_count()["date"], "2026-12-09")

    def test_run_receives_fresh_list_and_cfg_is_not_modified(self):
        cfg = make_cfg()
        before = json.loads(json.dumps(cfg))
        run = FakeRun()
        maybe_wake(self.state, cfg, "runner_inactive", NOW, run)
        self.assertEqual(cfg, before)
        run.calls[0].append("extra")
        self.assertEqual(cfg["wake_command"], CMD)

    def test_failing_run_propagates_and_records_nothing(self):
        run = FakeRun(error=RuntimeError("boom"))
        with self.assertRaises(RuntimeError):
            maybe_wake(self.state, make_cfg(), "runner_inactive", NOW, run)
        self.assertEqual(len(run.calls), 1)
        self.assertFalse(self.count_file.exists())

    def test_no_temp_file_left_behind(self):
        maybe_wake(self.state, make_cfg(), "runner_inactive", NOW, FakeRun())
        self.assertEqual([p.name for p in self.state.iterdir()], ["wake-count.json"])


if __name__ == "__main__":
    unittest.main()
