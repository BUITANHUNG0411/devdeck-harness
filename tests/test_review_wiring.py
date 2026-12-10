import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli
from devdeck_harness.review import (
    build_review_prompt,
    parse_review,
    review_json_schema,
    run_review,
)

VALID_REVIEW = {
    "verdict": "ACCEPT",
    "findings": [
        {
            "id": "F1",
            "severity": "NON_BLOCKING",
            "category": "OTHER",
            "acceptance_item": None,
            "file": "hello.txt",
            "text": "minor naming nit",
        }
    ],
    "summary": "looks fine",
}


class SchemaArgvTests(unittest.TestCase):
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

    def test_json_schema_flag_carries_schema(self):
        argv = self._capture("brief")
        schema = json.loads(argv[argv.index("--json-schema") + 1])
        self.assertIsInstance(schema, dict)
        self.assertIn("verdict", schema["required"])
        self.assertEqual(schema, review_json_schema())

    def test_prompt_is_last_after_double_dash(self):
        argv = self._capture("review this")
        self.assertEqual(argv[-2], "--")
        self.assertEqual(argv[-1], "review this")
        self.assertLess(argv.index("--json-schema"), argv.index("--"))


class ParseStructuredOutputTests(unittest.TestCase):
    def test_structured_output_wins_over_prose_result(self):
        stdout = json.dumps({"result": "prose", "structured_output": VALID_REVIEW})
        self.assertEqual(parse_review(stdout), {"status": "OK", "review": VALID_REVIEW})

    def test_structured_output_missing_required_key_is_unavailable(self):
        broken = {k: v for k, v in VALID_REVIEW.items() if k != "verdict"}
        stdout = json.dumps({"result": "prose", "structured_output": broken})
        result = parse_review(stdout)
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertIn("verdict", result["reason"])

    def test_old_path_result_json_text_still_works(self):
        stdout = json.dumps({"result": json.dumps(VALID_REVIEW)})
        self.assertEqual(parse_review(stdout), {"status": "OK", "review": VALID_REVIEW})


class ReviewPromptTests(unittest.TestCase):
    def test_prompt_lists_acceptance_paths_and_rules(self):
        acceptance = "- AC1: parser handles empty input\n- AC2: exit code 0 on success"
        paths = ["devdeck_harness/review.py", "tests/test_review_wiring.py"]
        prompt = build_review_prompt("T8", acceptance, paths, "coder brief text")
        for line in acceptance.splitlines():
            self.assertIn(line, prompt)
        for path in paths:
            self.assertIn(path, prompt)
        self.assertIn("BLOCKING", prompt)
        self.assertIn("JSON", prompt)
        self.assertIn("Task brief given to the coder:", prompt)
        self.assertTrue(prompt.rstrip().endswith("coder brief text"))


class ReviewerWiringTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = self._tmp.name
        os.makedirs(os.path.join(self.repo, "harness"))
        with open(os.path.join(self.repo, "harness", "harness.toml"), "w") as handle:
            handle.write("sensitive_paths = []\n")

    def test_reviewer_passes_prompt_not_raw_brief(self):
        brief = "Task T8: acceptance A1 wire the reviewer"
        with mock.patch("devdeck_harness.review.run_review") as patched:
            patched.return_value = {"status": "OK", "review": VALID_REVIEW}
            reviewer = cli._reviewer(self.repo, {})
            result = reviewer("/some/worktree", brief, ["devdeck_harness/cli.py"])
        self.assertEqual(result, {"status": "OK", "review": VALID_REVIEW})
        args, kwargs = patched.call_args
        self.assertEqual(args[0], "/some/worktree")
        self.assertEqual(args[1], "PASS")
        prompt = args[2]
        self.assertIn("independent", prompt)
        self.assertIn(brief, prompt)
        self.assertNotEqual(prompt, brief)
        self.assertIn("devdeck_harness/cli.py", prompt)


if __name__ == "__main__":
    unittest.main()
