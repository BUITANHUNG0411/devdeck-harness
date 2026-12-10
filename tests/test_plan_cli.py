import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from devdeck_harness import cli

HARNESS = """
[project]
name = "demo"

[gates.unit]
commands = ["true"]
"""

PLAN = """
[[task]]
id = "T-1"
title = "one"
scope = ["src"]
gates = ["unit"]
size = "small"
acceptance = "acceptance/T-1.md"
"""


class PlanCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name)
        (self.repo / "harness").mkdir()
        (self.repo / "harness" / "harness.toml").write_text(HARNESS)
        self.plan = self.repo / "harness" / "plan.toml"
        self.plan.write_text(PLAN)
        self.state = str(self.repo / "state")

    def _run(self, *argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(
                ["--repo", str(self.repo), "--state-dir", self.state, *argv]
            )
        return code, out.getvalue(), err.getvalue()

    def test_digest_prints_hex(self):
        code, out, _ = self._run("plan", "digest")
        self.assertEqual(code, 0)
        digest = out.strip()
        self.assertEqual(len(digest), 64)
        int(digest, 16)

    def test_run_before_approve(self):
        code, _, _ = self._run("run")
        self.assertEqual(code, 3)

    def test_approve_then_run(self):
        code, _, _ = self._run("plan", "approve")
        self.assertEqual(code, 0)
        code, _, _ = self._run("run")
        self.assertEqual(code, 1)  # approved plan passes the check; temp dir is not a git repo -> clean error

    def test_run_after_plan_change(self):
        self.assertEqual(self._run("plan", "approve")[0], 0)
        self.plan.write_text(PLAN.replace("title = \"one\"", "title = \"two\""))
        code, _, err = self._run("run")
        self.assertEqual(code, 3)
        self.assertIn("plan changed", err)

    def test_invalid_plan(self):
        self.plan.write_text(PLAN.replace('gates = ["unit"]', 'gates = ["nope"]'))
        code, _, _ = self._run("plan", "digest")
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
