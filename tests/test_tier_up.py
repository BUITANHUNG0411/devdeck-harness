import datetime
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.chain import choose_provider
from devdeck_harness.journal import connect, seed

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


class _Stub:
    def __init__(self, name, available=True):
        self.name = name
        self._available = available

    def available(self):
        return self._available


class TierUpTests(unittest.TestCase):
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

    def _adapters(self):
        return {
            "opencode-free": _Stub("opencode-free"),
            "agy": _Stub("agy"),
            "claude-haiku": _Stub("claude-haiku"),
        }

    def _attempt(self, task, provider, outcome, counted, n=1):
        self.conn.execute(
            "INSERT INTO attempts"
            " (task, n, role, provider, started_at, outcome, counted)"
            " VALUES (?, ?, 'code', ?, ?, ?, ?)",
            (task, n, provider, NOW.isoformat(), outcome, counted),
        )
        self.conn.commit()

    def _choose(self, task="T-1"):
        return choose_provider(
            "small",
            {"small": ["opencode-free", "agy"]},
            self._adapters(),
            self.conn,
            NOW,
            task=task,
        )

    def assertChosen(self, name, task="T-1"):
        chosen = self._choose(task)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.name, name)

    def test_one_counted_failure_keeps_same_provider(self):
        self._attempt("T-1", "opencode-free", "IMPL_FAIL", 1)
        self.assertChosen("opencode-free")

    def test_two_counted_failures_move_up_one_tier(self):
        self._attempt("T-1", "opencode-free", "IMPL_FAIL", 1, n=1)
        self._attempt("T-1", "opencode-free", "TIMEOUT", 1, n=2)
        self.assertChosen("agy")

    def test_non_counted_outcomes_do_not_move_up(self):
        self._attempt("T-1", "opencode-free", "QUOTA", 0, n=1)
        self._attempt("T-1", "opencode-free", "RATE_LIMIT", 0, n=2)
        self.assertChosen("opencode-free")

    def test_failures_of_another_task_do_not_move_up(self):
        self._attempt("T-2", "opencode-free", "IMPL_FAIL", 1, n=1)
        self._attempt("T-2", "opencode-free", "IMPL_FAIL", 1, n=2)
        self.assertChosen("opencode-free", task="T-1")

    def test_without_task_the_chain_is_unchanged(self):
        self._attempt("T-1", "opencode-free", "IMPL_FAIL", 1, n=1)
        self._attempt("T-1", "opencode-free", "IMPL_FAIL", 1, n=2)
        chosen = choose_provider(
            "small",
            {"small": ["opencode-free", "agy"]},
            self._adapters(),
            self.conn,
            NOW,
        )
        self.assertEqual(chosen.name, "opencode-free")

    def test_claude_coder_model_tiers_up_by_exact_identity(self):
        # a sonnet coder (claude-haiku|sonnet identity) that failed twice
        # must tier up to the next coder, like an opencode per-model one
        self.conn.execute(
            "INSERT INTO attempts"
            " (task, n, role, provider, model, started_at, outcome, counted)"
            " VALUES ('T-1', 1, 'code', 'claude-haiku', 'sonnet', ?, 'IMPL_FAIL', 1)",
            (NOW.isoformat(),),
        )
        self.conn.execute(
            "INSERT INTO attempts"
            " (task, n, role, provider, model, started_at, outcome, counted)"
            " VALUES ('T-1', 2, 'code', 'claude-haiku', 'sonnet', ?, 'TIMEOUT', 1)",
            (NOW.isoformat(),),
        )
        self.conn.commit()
        sonnet = _Stub("claude-haiku")
        sonnet.model = "sonnet"
        adapters = dict(self._adapters())
        adapters["claude-haiku|sonnet"] = sonnet
        chosen = choose_provider(
            "small",
            {"small": ["claude-haiku|sonnet", "agy"]},
            adapters,
            self.conn,
            NOW,
            task="T-1",
        )
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.name, "agy")

    def test_last_provider_still_chosen_after_two_failures(self):
        self._attempt("T-1", "claude-haiku", "IMPL_FAIL", 1, n=1)
        self._attempt("T-1", "claude-haiku", "IMPL_FAIL", 1, n=2)
        chosen = choose_provider(
            "large",
            {"large": ["claude-haiku"]},
            self._adapters(),
            self.conn,
            NOW,
            task="T-1",
        )
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.name, "claude-haiku")


if __name__ == "__main__":
    unittest.main()
