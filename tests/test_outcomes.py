import datetime
import json
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.chain import choose_provider, record_outcome
from devdeck_harness.journal import connect, seed

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


class _Stub:
    def __init__(self, name, available=True):
        self.name = name
        self._available = available

    def available(self):
        return self._available


class RecordOutcomeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.conn = connect(self.root / "journal.db")
        self.addCleanup(self.conn.close)
        seed(self.conn, {"T-1": {"id": "T-1", "title": "task one"}})

    def _counted(self):
        return self.conn.execute(
            "SELECT attempts_counted FROM tasks WHERE id = 'T-1'"
        ).fetchone()[0]

    def _state(self, provider):
        return self.conn.execute(
            "SELECT last_outcome, cooldown_until FROM provider_state"
            " WHERE provider = ?",
            (provider,),
        ).fetchone()

    def _cooldown(self, provider):
        _last, until = self._state(provider)
        return datetime.datetime.fromisoformat(until)

    def test_impl_fail_is_counted(self):
        record_outcome(self.conn, "T-1", "agy", "IMPL_FAIL", NOW)
        self.assertEqual(self._counted(), 1)

    def test_timeout_is_counted(self):
        record_outcome(self.conn, "T-1", "agy", "TIMEOUT", NOW)
        self.assertEqual(self._counted(), 1)

    def test_quota_uses_reset_at_when_given(self):
        reset = NOW + datetime.timedelta(hours=2)
        record_outcome(self.conn, "T-1", "agy", "QUOTA", NOW, reset_at=reset)
        self.assertEqual(self._state("agy")[0], "QUOTA")
        self.assertEqual(self._cooldown("agy"), reset)
        self.assertEqual(self._counted(), 0)

    def test_quota_without_reset_at_cools_down_six_hours(self):
        record_outcome(self.conn, "T-1", "agy", "QUOTA", NOW)
        self.assertEqual(
            self._cooldown("agy"), NOW + datetime.timedelta(hours=6)
        )
        self.assertEqual(self._counted(), 0)

    def test_rate_limit_doubles_from_15_to_120_minutes(self):
        expected = [15, 30, 60, 120, 120]
        now = NOW
        for minutes in expected:
            record_outcome(self.conn, "T-1", "agy", "RATE_LIMIT", now)
            self.assertEqual(
                self._cooldown("agy"),
                now + datetime.timedelta(minutes=minutes),
            )
            now = now + datetime.timedelta(minutes=minutes)

    def test_ok_resets_the_rate_limit_doubling(self):
        record_outcome(self.conn, "T-1", "agy", "RATE_LIMIT", NOW)
        record_outcome(
            self.conn,
            "T-1",
            "agy",
            "RATE_LIMIT",
            NOW + datetime.timedelta(minutes=15),
        )
        record_outcome(
            self.conn,
            "T-1",
            "agy",
            "OK",
            NOW + datetime.timedelta(minutes=45),
        )
        record_outcome(
            self.conn,
            "T-1",
            "agy",
            "RATE_LIMIT",
            NOW + datetime.timedelta(minutes=45),
        )
        self.assertEqual(
            self._cooldown("agy"), NOW + datetime.timedelta(minutes=60)
        )

    def test_outage_cools_down_15_minutes(self):
        record_outcome(self.conn, "T-1", "agy", "OUTAGE", NOW)
        self.assertEqual(self._state("agy")[0], "OUTAGE")
        self.assertEqual(
            self._cooldown("agy"), NOW + datetime.timedelta(minutes=15)
        )
        self.assertEqual(self._counted(), 0)

    def _assert_disabled_with_decision(self, outcome):
        provider = "agy"
        record_outcome(self.conn, "T-1", provider, outcome, NOW)

        last_outcome, cooldown_until = self._state(provider)
        self.assertEqual(last_outcome, outcome)
        self.assertIsNone(cooldown_until)

        adapters = {provider: _Stub(provider, True)}
        chosen = choose_provider(
            "small", {"small": [provider]}, adapters, self.conn, NOW
        )
        self.assertIsNone(chosen)

        decisions = self.conn.execute(
            "SELECT id, task, kind, status FROM decisions"
        ).fetchall()
        self.assertEqual(len(decisions), 1)
        decision_id, task, kind, status = decisions[0]
        self.assertEqual(task, "T-1")
        self.assertEqual(status, "OPEN")

        path = self.root / "decisions" / (decision_id + ".json")
        self.assertTrue(path.exists())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["id"], decision_id)
        self.assertEqual(data["task"], "T-1")
        self.assertEqual(data["kind"], kind)
        self.assertEqual(data["status"], "OPEN")

    def test_auth_disables_provider_and_opens_decision(self):
        self._assert_disabled_with_decision("AUTH")

    def test_startup_disables_provider_and_opens_decision(self):
        self._assert_disabled_with_decision("STARTUP")

    def test_non_counted_outcomes_do_not_change_counted_failures(self):
        record_outcome(self.conn, "T-1", "agy", "IMPL_FAIL", NOW)
        self.assertEqual(self._counted(), 1)
        for index, outcome in enumerate(
            ("QUOTA", "RATE_LIMIT", "OUTAGE", "AUTH", "STARTUP")
        ):
            record_outcome(
                self.conn, "T-1", "provider-{}".format(index), outcome, NOW
            )
            self.assertEqual(self._counted(), 1)


if __name__ == "__main__":
    unittest.main()
