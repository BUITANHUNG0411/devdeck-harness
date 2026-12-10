import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness.adapters import FakeAdapter, registry

REAL = ("claude-haiku", "opencode-free", "agy")


class RegistryTests(unittest.TestCase):
    def test_registry_has_four_names(self):
        self.assertEqual(
            set(registry()), {"fake", "claude-haiku", "opencode-free", "agy"}
        )

    def test_real_adapters_unavailable_with_empty_path(self):
        with mock.patch.dict(os.environ, {"PATH": ""}):
            adapters = registry()
            for name in REAL:
                self.assertFalse(adapters[name].available(), name)

    def test_fake_is_available(self):
        self.assertTrue(registry()["fake"].available())


class FakeAdapterTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def test_runs_and_returns_scripted_result(self):
        adapter = FakeAdapter(stdout="out", stderr="err", exit_code=0)
        result = adapter.run("brief", self.workdir, cap_s=5)
        self.assertEqual(result.outcome, "OK")
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout, "out")
        self.assertEqual(result.stderr, "err")

    def test_edits_written_into_workdir(self):
        adapter = FakeAdapter(edits={"src/a.txt": "hello"})
        adapter.run("brief", self.workdir, cap_s=5)
        self.assertEqual((self.workdir / "src/a.txt").read_text(), "hello")

    def test_nonzero_exit_classifies_impl_fail(self):
        result = FakeAdapter(exit_code=1).run("brief", self.workdir, cap_s=5)
        self.assertEqual(result.outcome, "IMPL_FAIL")
        self.assertEqual(result.exit_code, 1)


if __name__ == "__main__":
    unittest.main()
