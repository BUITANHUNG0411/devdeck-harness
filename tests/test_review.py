import os
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.review import run_review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.worktree = Path(self._tmp.name) / "work"
        (self.worktree / "pkg").mkdir(parents=True)
        (self.worktree / "hello.txt").write_text("hi\n")
        (self.worktree / "pkg" / "mod.py").write_text("x = 1\n")
        (self.worktree / ".git").mkdir()
        (self.worktree / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

    def test_gate_not_pass_skips_and_never_calls_runner(self):
        for gate_result in ("FAIL", "BLOCKED", "NOT_RUN"):
            calls = []
            result = run_review(
                self.worktree,
                gate_result,
                "review brief",
                5,
                runner=lambda *args: calls.append(args),
            )
            self.assertEqual(result, {"status": "SKIPPED"})
            self.assertEqual(calls, [])

    def test_gate_pass_runs_reviewer_once_on_read_only_copy(self):
        seen = []

        def runner(argv, cwd, cap_s):
            seen.append((argv, cwd, cap_s))
            self.assertTrue((Path(cwd) / "hello.txt").is_file())
            self.assertFalse((Path(cwd) / ".git").exists())
            return 7, "out", "err"

        result = run_review(self.worktree, "PASS", "review this", 42, runner=runner)
        self.assertEqual(
            result,
            {"status": "UNAVAILABLE", "reason": "reviewer exit 7", "requested_model": None, "effective_model": "sonnet", "requested_effort": None},
        )
        self.assertEqual(len(seen), 1)
        argv, cwd, cap_s = seen[0]
        self.assertNotEqual(
            os.path.realpath(cwd), os.path.realpath(self.worktree)
        )
        self.assertEqual(argv[0], "claude")
        self.assertIn("-p", argv)
        self.assertEqual(argv[-2], "--")
        self.assertEqual(argv[-1], "review this")
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(
            argv[argv.index("--allowedTools") + 1], "Read,Grep,Glob"
        )
        self.assertEqual(
            argv[argv.index("--disallowedTools") + 1],
            "Edit,Write,Bash,NotebookEdit",
        )
        self.assertEqual(cap_s, 42)

    def test_copy_rejects_new_file(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores write permission bits")

        def runner(argv, cwd, cap_s):
            with self.assertRaises(PermissionError):
                Path(cwd, "new.txt").write_text("nope")
            return 0, "", ""

        run_review(self.worktree, "PASS", "brief", 5, runner=runner)

    def test_copy_removed_and_worktree_untouched_afterwards(self):
        captured = {}

        def runner(argv, cwd, cap_s):
            captured["cwd"] = cwd
            return 0, "", ""

        run_review(self.worktree, "PASS", "brief", 5, runner=runner)
        copy = Path(captured["cwd"])
        self.assertFalse(copy.exists())
        self.assertFalse(copy.parent.exists())
        (self.worktree / "after.txt").write_text("still writable")

    def test_escaping_symlink_removed_from_copy_internal_kept(self):
        with tempfile.TemporaryDirectory() as outside_dir:
            outside = Path(outside_dir) / "secret.txt"
            outside.write_text("outside original\n")
            os.symlink(outside, self.worktree / "escape")
            os.symlink("hello.txt", self.worktree / "inner")
            seen = {}

            def runner(argv, cwd, cap_s):
                seen["escape"] = os.path.lexists(os.path.join(cwd, "escape"))
                seen["inner"] = os.path.lexists(os.path.join(cwd, "inner"))
                return 1, "", ""

            result = run_review(self.worktree, "PASS", "brief", 5, runner=runner)
            self.assertEqual(result, {"status": "UNAVAILABLE", "reason": "reviewer exit 1", "requested_model": None, "effective_model": "sonnet", "requested_effort": None})
            self.assertFalse(seen["escape"])
            self.assertTrue(seen["inner"])
            self.assertEqual(outside.read_text(), "outside original\n")


if __name__ == "__main__":
    unittest.main()
