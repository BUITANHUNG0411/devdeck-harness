import datetime
import subprocess
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.chain import record_outcome
from devdeck_harness.journal import connect, seed
from devdeck_harness.scope import (
    changed_paths_from_diff,
    changed_paths_from_git,
    check_scope,
    writable_path,
)

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / "src").mkdir()
        (self.root / "lib").mkdir()

    def test_path_inside_directory_scope_is_ok(self):
        self.assertTrue(writable_path("src/a.py", ["src"], self.root))
        self.assertTrue(writable_path("src/sub/a.py", ["src"], self.root))

    def test_path_outside_scope_is_a_violation(self):
        self.assertFalse(writable_path("other.py", ["src"], self.root))
        self.assertEqual(
            check_scope(["src/a.py", "other.py"], ["src"], self.root),
            ["other.py"],
        )

    def test_absolute_path_is_a_violation(self):
        self.assertFalse(writable_path("/etc/passwd", ["src"], self.root))

    def test_parent_components_are_a_violation(self):
        self.assertFalse(
            writable_path("src/../../etc/passwd", ["src"], self.root)
        )

    def test_symlink_pointing_outside_repo_is_a_violation(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / "secret.txt"
        target.write_text("secret")
        (self.root / "src" / "link").symlink_to(target)
        self.assertFalse(writable_path("src/link", ["src"], self.root))

    def test_symlink_to_outside_scope_inside_repo_is_a_violation(self):
        target = self.root / "lib" / "file.py"
        target.write_text("x")
        (self.root / "src" / "link").symlink_to(target)
        self.assertFalse(writable_path("src/link", ["src"], self.root))

    def test_symlink_to_inside_scope_is_ok(self):
        target = self.root / "src" / "file.py"
        target.write_text("x")
        (self.root / "src" / "link").symlink_to(target)
        self.assertTrue(writable_path("src/link", ["src"], self.root))

    def test_glob_scope(self):
        self.assertTrue(writable_path("src/a.py", ["src/*.py"], self.root))
        self.assertFalse(writable_path("src/a.txt", ["src/*.py"], self.root))

    def test_rename_into_out_of_scope_is_a_violation(self):
        diff = (
            "diff --git a/src/a.py b/other/a.py\n"
            "similarity index 100%\n"
            "rename from src/a.py\n"
            "rename to other/a.py\n"
        )
        changed = changed_paths_from_diff(diff)
        self.assertIn("other/a.py", changed)
        violations = check_scope(changed, ["src"], self.root)
        self.assertIn("other/a.py", violations)

    def test_changed_paths_from_diff_handles_modify_and_delete(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "--- a/src/a.py\n"
            "+++ b/src/a.py\n"
            "diff --git a/src/gone.py b/src/gone.py\n"
            "deleted file mode 100644\n"
        )
        self.assertEqual(
            changed_paths_from_diff(diff), ["src/a.py", "src/gone.py"]
        )


class GitScopeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.repo = base / "main"
        self.root = base / "wt"
        self.repo.mkdir()
        self._git("init", "-q", cwd=self.repo)
        self._git("config", "user.email", "t@example.com", cwd=self.repo)
        self._git("config", "user.name", "tester", cwd=self.repo)
        (self.repo / "src").mkdir()
        (self.repo / "src" / "a.py").write_text("x\n")
        (self.repo / "lib").mkdir()
        (self.repo / "lib" / "base.py").write_text("b\n")
        self._git("add", "-A", cwd=self.repo)
        self._git("commit", "-qm", "init", cwd=self.repo)
        self._git("worktree", "add", "-q", str(self.root), cwd=self.repo)

    def _git(self, *args, cwd=None):
        subprocess.run(
            ["git", "-C", str(self.root if cwd is None else cwd), *args],
            check=True,
            capture_output=True,
        )

    def test_untracked_path_with_spaces_stays_out_of_scope(self):
        nested = self.root / "src b" / "src"
        nested.mkdir(parents=True)
        (nested / "y").write_text("y\n")
        changed = changed_paths_from_git(self.repo, self.root)
        self.assertIn("src b/src/y", changed)
        self.assertEqual(
            check_scope(changed, ["src"], self.root), ["src b/src/y"]
        )

    def test_rename_out_of_scope_returns_both_paths_and_fails(self):
        (self.root / "other").mkdir()
        self._git("mv", "src/a.py", "other/a.py")
        changed = changed_paths_from_git(self.repo, self.root)
        self.assertIn("src/a.py", changed)
        self.assertIn("other/a.py", changed)
        self.assertEqual(
            check_scope(changed, ["src"], self.root), ["other/a.py"]
        )

    def test_noprefix_config_does_not_hide_out_of_scope_edit(self):
        self._git("config", "diff.noprefix", "true")
        (self.root / "lib" / "base.py").write_text("changed\n")
        changed = changed_paths_from_git(self.repo, self.root)
        self.assertEqual(
            check_scope(changed, ["src"], self.root), ["lib/base.py"]
        )

    def test_parent_component_path_is_a_violation(self):
        self.assertEqual(
            check_scope(["src/../lib/x"], ["src"], self.root),
            ["src/../lib/x"],
        )
        # same directory after resolution: only the ".." rule rejects it
        self.assertEqual(
            check_scope(["src/../src/a.py"], ["src"], self.root),
            ["src/../src/a.py"],
        )


class ScopeOutcomeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = connect(Path(self._tmp.name) / "journal.db")
        self.addCleanup(self.conn.close)
        seed(self.conn, {"T-1": {"id": "T-1", "title": "one"}})

    def test_scope_outcome_is_counted(self):
        record_outcome(self.conn, "T-1", "agy", "SCOPE", NOW)
        counted = self.conn.execute(
            "SELECT attempts_counted FROM tasks WHERE id = 'T-1'"
        ).fetchone()[0]
        self.assertEqual(counted, 1)


if __name__ == "__main__":
    unittest.main()
