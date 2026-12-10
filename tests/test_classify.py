import json
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.adapters import _run_process, classify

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

    def test_exit_zero_unauthorized_component_is_ok(self):
        self.assertEqual(
            classify("fake", 0, "render <Unauthorized /> component", "", False),
            "OK",
        )

    def test_exit_zero_quota_word_in_output_is_ok(self):
        self.assertEqual(
            classify("fake", 0, "Implemented quota tracking in quota.py", "", False),
            "OK",
        )

    def test_exit_zero_status_401_in_output_is_ok(self):
        self.assertEqual(
            classify("fake", 0, "if resp.status == 401: raise Unauthorized", "", False),
            "OK",
        )

    def test_exit_one_unauthorized_component_is_impl_fail(self):
        self.assertEqual(
            classify("fake", 1, "render <Unauthorized /> component", "", False),
            "IMPL_FAIL",
        )

    def test_large_test_count_is_not_outage(self):
        self.assertEqual(classify("fake", 1, "Ran 500 tests", "", False), "IMPL_FAIL")

    def test_startup_text_in_coder_output_is_not_startup(self):
        self.assertEqual(
            classify("fake", 1, "", "No such file or directory", False),
            "IMPL_FAIL",
        )

    def test_exit_127_is_startup(self):
        self.assertEqual(classify("fake", 127, "", "", False), "STARTUP")

    def test_launch_error_is_startup(self):
        self.assertEqual(classify("fake", 1, "", "", False, started=False), "STARTUP")

    def test_http_503_is_outage(self):
        self.assertEqual(
            classify("fake", 1, "", "HTTP 503 Service Unavailable", False),
            "OUTAGE",
        )

    def test_quota_exceeded(self):
        self.assertEqual(classify("fake", 1, "", "quota exceeded", False), "QUOTA")

    def test_ran_401_tests_is_not_auth(self):
        self.assertEqual(classify("fake", 1, "Ran 401 tests", "", False), "IMPL_FAIL")

    def test_403_items_processed_is_not_auth(self):
        self.assertEqual(classify("fake", 1, "403 items processed", "", False), "IMPL_FAIL")

    def test_429_lines_changed_is_not_rate_limit(self):
        self.assertEqual(classify("fake", 1, "429 lines changed", "", False), "IMPL_FAIL")

    def test_http_401_is_auth(self):
        self.assertEqual(classify("fake", 1, "HTTP 401 Unauthorized", "", False), "AUTH")

    def test_429_too_many_requests_is_rate_limit(self):
        self.assertEqual(classify("fake", 1, "429 Too Many Requests", "", False), "RATE_LIMIT")

    def test_long_transcript_auth_test_failure_is_impl_fail(self):
        transcript = "\n".join(f"step {i} ok" for i in range(29))
        transcript += "\ntest_admin returns HTTP 403 ... FAIL"
        self.assertEqual(classify("fake", 1, transcript, "", False), "IMPL_FAIL")

    def test_long_transcript_error_403_assertion_is_impl_fail(self):
        transcript = "\n".join(f"step {i} ok" for i in range(29))
        transcript += "\nError: 403 expected, got 200"
        self.assertEqual(classify("fake", 1, transcript, "", False), "IMPL_FAIL")

    def test_long_transcript_json_status_401_assertion_is_impl_fail(self):
        transcript = "\n".join(f"step {i} ok" for i in range(29))
        transcript += '\n{"status": 401} expected in body'
        self.assertEqual(classify("fake", 1, transcript, "", False), "IMPL_FAIL")

    def test_short_stdout_auth_failure_is_auth(self):
        self.assertEqual(
            classify("fake", 1, "Not logged in · Please run /login", "", False),
            "AUTH",
        )

    def test_stderr_auth_failure_wins_over_long_stdout(self):
        transcript = "\n".join(f"step {i} ok" for i in range(30))
        self.assertEqual(
            classify("fake", 1, transcript, "HTTP 401 Unauthorized", False),
            "AUTH",
        )


class LaunchTests(unittest.TestCase):
    def test_missing_binary_reports_not_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_process(
                ["/definitely/not/a/real-binary-xyz"], Path(tmp), 5, "fake"
            )
        self.assertFalse(result.started)
        self.assertEqual(result.outcome, "STARTUP")


class FixtureClassifyTests(unittest.TestCase):
    def test_coder_text_about_auth_status_is_not_auth(self):
        # R10 regression: AUTH disables a provider, so a failing test's message must not trigger it.
        for text in (
            "expected status code 401, got 200",
            "expected status 403 but got 500",
            "AssertionError: 403 != 200 (status code)",
            "FAIL: test_login returns code: 401",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify("agy", 1, text, "", False), "IMPL_FAIL")

    def test_provider_auth_error_forms_are_auth(self):
        for text in (
            "Error: 401 Unauthorized",
            "HTTP 403 Forbidden",
            '{"type":"error","error":{"type":"authentication_error"}}',
            '{"status": 401, "message": "bad key"}',
        ):
            with self.subTest(text=text):
                self.assertEqual(classify("claude-haiku", 1, "", text, False), "AUTH")

    def test_exit_zero_wins_over_auth_text(self):
        self.assertEqual(classify("agy", 0, "HTTP 401 Unauthorized", "", False), "OK")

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
