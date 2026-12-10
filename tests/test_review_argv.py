import tempfile
import unittest
from pathlib import Path

from devdeck_harness.review import run_review


class ReviewArgvTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.worktree = Path(self._tmp.name) / "work"
        self.worktree.mkdir()
        (self.worktree / "hello.txt").write_text("hi\n")

    def _capture(self, brief):
        seen = []

        def runner(argv, cwd, cap_s):
            seen.append(argv)
            return 1, "", ""

        run_review(self.worktree, "PASS", brief, 5, runner=runner)
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_brief_is_last_after_double_dash(self):
        for brief in ("review this", "--model opus"):
            argv = self._capture(brief)
            self.assertEqual(argv[-2], "--")
            self.assertEqual(argv[-1], brief)

    def test_strict_mcp_config_present(self):
        self.assertIn("--strict-mcp-config", self._capture("brief"))

    def test_permission_mode_default(self):
        argv = self._capture("brief")
        self.assertIn("--permission-mode", argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "default")

    def test_allowed_tools_unchanged(self):
        argv = self._capture("brief")
        self.assertEqual(argv[argv.index("--allowedTools") + 1], "Read,Grep,Glob")


if __name__ == "__main__":
    unittest.main()
