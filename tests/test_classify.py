import json
import unittest
from pathlib import Path

from devdeck_harness.adapters import classify

FIXTURES = Path(__file__).parent / "fixtures" / "adapters"
ADAPTERS = ("claude-haiku", "opencode-free", "agy")
FIXTURE_OUTCOMES = (
    "OK",
    "IMPL_FAIL",
    "QUOTA",
    "RATE_LIMIT",
    "OUTAGE",
    "AUTH",
    "STARTUP",
    "TIMEOUT",
)


class ClassifyTests(unittest.TestCase):
    def test_timeout(self):
        self.assertEqual(classify("fake", -1, "", "", True), "TIMEOUT")

    def test_startup(self):
        self.assertEqual(classify("fake", 127, "", "command not found", False), "STARTUP")

    def test_auth(self):
        self.assertEqual(classify("fake", 1, "", "invalid api key", False), "AUTH")

    def test_quota(self):
        self.assertEqual(classify("agy", 3, "", "RESOURCE_EXHAUSTED", False), "QUOTA")

    def test_rate_limit(self):
        self.assertEqual(classify("opencode-free", 1, "", "rate limit exceeded", False), "RATE_LIMIT")

    def test_outage(self):
        self.assertEqual(classify("fake", 1, "", "connection refused", False), "OUTAGE")

    def test_ok(self):
        self.assertEqual(classify("fake", 0, "done", "", False), "OK")

    def test_impl_fail(self):
        self.assertEqual(classify("fake", 1, "boom", "", False), "IMPL_FAIL")


class FixtureClassifyTests(unittest.TestCase):
    def test_every_fixture_classifies_as_its_named_outcome(self):
        seen = {adapter: set() for adapter in ADAPTERS}
        for adapter in ADAPTERS:
            for path in sorted((FIXTURES / adapter).glob("*.json")):
                outcome = path.stem.rsplit("-", 1)[0]
                data = json.loads(path.read_text())
                with self.subTest(adapter=adapter, fixture=path.name):
                    self.assertEqual(
                        classify(
                            adapter,
                            data["exit_code"],
                            data["stdout"],
                            data["stderr"],
                            data["timed_out"],
                        ),
                        outcome,
                    )
                seen[adapter].add(outcome)
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter):
                self.assertEqual(seen[adapter], set(FIXTURE_OUTCOMES))


if __name__ == "__main__":
    unittest.main()
