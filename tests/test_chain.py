import datetime
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.chain import DEFAULT_CHAINS, choose_provider
from devdeck_harness.config import ConfigError, load_harness
from devdeck_harness.journal import connect

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)

HARNESS = """
[project]
name = "demo"

[gates.unit]
commands = ["true"]
"""


class _Stub:
    def __init__(self, name, available=True):
        self.name = name
        self._available = available

    def available(self):
        return self._available


class ChooseProviderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.conn = connect(self.root / "journal.db")
        self.addCleanup(self.conn.close)

    def _adapters(self, **availability):
        return {
            name: _Stub(name, available)
            for name, available in availability.items()
        }

    def _cooldown(self, name, until, outcome=None):
        self.conn.execute(
            "INSERT INTO provider_state (provider, last_outcome, cooldown_until)"
            " VALUES (?, ?, ?)",
            (name, outcome, until),
        )
        self.conn.commit()

    def test_first_available_is_chosen(self):
        adapters = self._adapters(**{"opencode-free": True, "agy": True})
        chosen = choose_provider(
            "small",
            {"small": ["opencode-free", "agy"]},
            adapters,
            self.conn,
            NOW,
        )
        self.assertIs(chosen, adapters["opencode-free"])

    def test_unavailable_is_skipped(self):
        adapters = self._adapters(**{"opencode-free": False, "agy": True})
        chosen = choose_provider(
            "small",
            {"small": ["opencode-free", "agy"]},
            adapters,
            self.conn,
            NOW,
        )
        self.assertIs(chosen, adapters["agy"])

    def test_provider_in_cooldown_is_skipped(self):
        self._cooldown(
            "opencode-free", (NOW + datetime.timedelta(minutes=15)).isoformat()
        )
        adapters = self._adapters(**{"opencode-free": True, "agy": True})
        chosen = choose_provider(
            "small",
            {"small": ["opencode-free", "agy"]},
            adapters,
            self.conn,
            NOW,
        )
        self.assertIs(chosen, adapters["agy"])

    def test_cooldown_expired_is_eligible_again(self):
        self._cooldown(
            "opencode-free", (NOW - datetime.timedelta(minutes=1)).isoformat()
        )
        adapters = self._adapters(**{"opencode-free": True, "agy": True})
        chosen = choose_provider(
            "small",
            {"small": ["opencode-free", "agy"]},
            adapters,
            self.conn,
            NOW,
        )
        self.assertIs(chosen, adapters["opencode-free"])

    def test_no_eligible_provider_returns_none(self):
        adapters = self._adapters(**{"opencode-free": False})
        chosen = choose_provider(
            "small", {"small": ["opencode-free"]}, adapters, self.conn, NOW
        )
        self.assertIsNone(chosen)


class ChainConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _load(self, extra=""):
        path = self.root / "harness.toml"
        path.write_text(HARNESS + extra)
        return load_harness(path)

    def test_chain_read_from_toml_per_size(self):
        harness = self._load(
            """
[chain]
small = ["opencode-free", "agy", "claude-haiku"]
medium = ["agy", "claude-haiku", "opencode-free"]
large = ["claude-haiku"]
"""
        )
        self.assertEqual(
            harness["chain"]["small"], ["opencode-free", "agy", "claude-haiku"]
        )
        self.assertEqual(
            harness["chain"]["medium"], ["agy", "claude-haiku", "opencode-free"]
        )
        self.assertEqual(harness["chain"]["large"], ["claude-haiku"])

    def test_chain_defaults_when_absent(self):
        harness = self._load()
        self.assertEqual(harness["chain"], DEFAULT_CHAINS)

    def test_unknown_provider_name_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load(
                """
[chain]
small = ["opencode-free", "no-such-provider"]
"""
            )
        message = str(ctx.exception)
        self.assertIn("chain.small", message)
        self.assertIn("no-such-provider", message)


if __name__ == "__main__":
    unittest.main()
