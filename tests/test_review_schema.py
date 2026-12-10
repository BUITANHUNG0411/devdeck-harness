import json
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.review import parse_review, run_review

VALID_ANSWER = {
    "verdict": "ACCEPT",
    "findings": [
        {
            "id": "F1",
            "severity": "NON_BLOCKING",
            "category": "OTHER",
            "acceptance_item": "1",
            "file": "pkg/mod.py",
            "text": "a nit",
        },
        {
            "id": "F2",
            "severity": "BLOCKING",
            "category": "SECURITY",
            "acceptance_item": None,
            "file": None,
            "text": "blocking finding",
        },
    ],
    "summary": "looks good",
}


def envelope(answer):
    return json.dumps({"result": json.dumps(answer)})


class ParseReviewTests(unittest.TestCase):
    def assert_unavailable(self, stdout, fragment=None):
        result = parse_review(stdout)
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertNotIn("review", result)
        self.assertTrue(result.get("reason"))
        if fragment is not None:
            self.assertIn(fragment, result["reason"])

    def test_valid_envelope_is_ok(self):
        result = parse_review(envelope(VALID_ANSWER))
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["review"], VALID_ANSWER)

    def test_fenced_json_in_result_is_ok(self):
        fenced = "```json\n" + json.dumps(VALID_ANSWER) + "\n```"
        result = parse_review(json.dumps({"result": fenced}))
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["review"], VALID_ANSWER)

    def test_unknown_extra_fields_allowed(self):
        answer = dict(VALID_ANSWER, confidence=0.9)
        result = parse_review(envelope(answer))
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["review"], answer)

    def test_missing_verdict(self):
        answer = dict(VALID_ANSWER)
        del answer["verdict"]
        self.assert_unavailable(envelope(answer), "verdict")

    def test_bad_severity(self):
        answer = dict(VALID_ANSWER)
        answer["findings"] = [
            dict(VALID_ANSWER["findings"][0], severity="HIGH")
        ]
        self.assert_unavailable(envelope(answer), "severity")

    def test_findings_not_a_list(self):
        answer = dict(VALID_ANSWER, findings={"id": "F1"})
        self.assert_unavailable(envelope(answer), "findings")

    def test_non_json_stdout(self):
        self.assert_unavailable("claude: quota exceeded")

    def test_empty_stdout(self):
        self.assert_unavailable("")
        self.assert_unavailable("   \n")

    def test_envelope_without_result(self):
        self.assert_unavailable(json.dumps({"is_error": False}))


class RunReviewSchemaTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.worktree = Path(self._tmp.name) / "work"
        self.worktree.mkdir()
        (self.worktree / "hello.txt").write_text("hi\n")

    def test_non_zero_exit_is_unavailable(self):
        result = run_review(
            self.worktree,
            "PASS",
            "brief",
            5,
            runner=lambda argv, cwd, cap_s: (1, envelope(VALID_ANSWER), "err"),
        )
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertIn("exit", result["reason"])

    def test_valid_reply_returns_ok(self):
        result = run_review(
            self.worktree,
            "PASS",
            "brief",
            5,
            runner=lambda argv, cwd, cap_s: (0, envelope(VALID_ANSWER), ""),
        )
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["review"], VALID_ANSWER)


if __name__ == "__main__":
    unittest.main()
