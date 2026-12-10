import tempfile
import unittest
from pathlib import Path

from devdeck_harness.scope import (
    changed_paths_from_diff,
    check_scope,
    protected_paths,
)


class ProtectedPathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        (self.root / "harness").mkdir()
        (self.root / "src").mkdir()
        (self.root / "harness" / "harness.toml").write_text("")
        (self.root / "harness" / "plan.toml").write_text("")

    def test_protected_paths_lists_config_plan_and_harness_dir(self):
        paths = protected_paths(self.root, {})
        self.assertIn("harness", paths)
        self.assertIn("harness/harness.toml", paths)
        self.assertIn("harness/plan.toml", paths)

    def test_diff_editing_harness_toml_is_a_violation_for_repo_scope(self):
        diff = (
            "diff --git a/harness/harness.toml b/harness/harness.toml\n"
            "--- a/harness/harness.toml\n"
            "+++ b/harness/harness.toml\n"
        )
        changed = changed_paths_from_diff(diff)
        self.assertEqual(
            check_scope(changed, ["."], self.root), ["harness/harness.toml"]
        )

    def test_diff_editing_plan_toml_is_a_violation_for_glob_scope(self):
        diff = (
            "diff --git a/harness/plan.toml b/harness/plan.toml\n"
            "--- a/harness/plan.toml\n"
            "+++ b/harness/plan.toml\n"
        )
        changed = changed_paths_from_diff(diff)
        self.assertEqual(
            check_scope(changed, ["**"], self.root), ["harness/plan.toml"]
        )

    def test_harness_scope_does_not_allow_gate_config(self):
        self.assertEqual(
            check_scope(["harness/harness.toml"], ["harness/"], self.root),
            ["harness/harness.toml"],
        )

    def test_normal_in_scope_file_is_not_a_violation(self):
        self.assertEqual(check_scope(["src/a.py"], ["."], self.root), [])
        self.assertEqual(check_scope(["src/a.py"], ["**"], self.root), [])

    def test_rename_that_moves_plan_toml_is_a_violation(self):
        diff = (
            "diff --git a/harness/plan.toml b/src/plan.toml\n"
            "similarity index 100%\n"
            "rename from harness/plan.toml\n"
            "rename to src/plan.toml\n"
        )
        changed = changed_paths_from_diff(diff)
        violations = check_scope(changed, ["**"], self.root)
        self.assertIn("harness/plan.toml", violations)


if __name__ == "__main__":
    unittest.main()
