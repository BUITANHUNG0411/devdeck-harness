import os
import tempfile
import unittest

from devdeck_harness.review import (
    choose_reviewer_model,
    load_sensitive_paths,
    run_review,
)


class ChooseReviewerModelTests(unittest.TestCase):
    def test_table(self):
        rows = [
            (["src/x.py"], [], "sonnet"),
            (["harness/x.py"], ["harness/"], "opus"),
            (["harness/x.py"], ["harness"], "opus"),
            (["a/b.toml"], ["*.toml"], "opus"),
            (["src/x.py"], ["docs/"], "sonnet"),
            (["harnessy/x.py"], ["harness"], "sonnet"),
        ]
        for changed, sensitive, expected in rows:
            with self.subTest(changed=changed, sensitive=sensitive):
                self.assertEqual(choose_reviewer_model(changed, sensitive), expected)


class RunReviewModelTests(unittest.TestCase):
    def _model_for(self, changed_paths, sensitive_paths, model=None):
        seen = []

        def runner(argv, cwd, cap_s):
            seen.append(argv)
            return 1, "", ""

        with tempfile.TemporaryDirectory() as worktree:
            run_review(
                worktree,
                "PASS",
                "brief",
                60,
                runner=runner,
                changed_paths=changed_paths,
                sensitive_paths=sensitive_paths,
                model=model,
            )
        self.assertEqual(len(seen), 1)
        argv = seen[0]
        return argv[argv.index("--model") + 1]

    def test_sensitive_change_uses_opus(self):
        self.assertEqual(self._model_for(["harness/x.py"], ["harness/"]), "opus")

    def test_plain_change_uses_sonnet(self):
        self.assertEqual(self._model_for(["src/x.py"], ["harness/"]), "sonnet")

    def test_configured_model_wins_for_plain_change(self):
        self.assertEqual(
            self._model_for(["src/x.py"], ["harness/"], model="gemini-2.5-pro"),
            "gemini-2.5-pro",
        )

    def test_sensitive_change_still_escalates_over_configured_model(self):
        self.assertEqual(
            self._model_for(["harness/x.py"], ["harness/"], model="gemini-2.5-pro"),
            "opus",
        )


class LoadSensitivePathsTests(unittest.TestCase):
    def _load(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "harness.toml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)
            return load_sensitive_paths(path)

    def test_missing_key_returns_empty_list(self):
        self.assertEqual(self._load("name = 'x'\n"), [])

    def test_valid_list_is_returned(self):
        self.assertEqual(
            self._load('sensitive_paths = ["harness/", "*.toml"]\n'),
            ["harness/", "*.toml"],
        )

    def test_string_value_raises(self):
        with self.assertRaises(ValueError) as ctx:
            self._load('sensitive_paths = "harness/"\n')
        self.assertIn("sensitive_paths", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
