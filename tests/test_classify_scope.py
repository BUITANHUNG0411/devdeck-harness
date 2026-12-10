import unittest

from devdeck_harness.adapters import classify

LONG_STDOUT = "\n".join(
    [
        "working on the task",
        "quota exceeded",
        "rate limit",
        "429",
        "connection refused",
    ]
    + [f"line {i} of the coder transcript" for i in range(30)]
)


class ClassifyScopeTests(unittest.TestCase):
    def test_long_stdout_phrases_are_not_provider_errors(self):
        self.assertEqual(classify("claude-haiku", 1, LONG_STDOUT, "", False), "IMPL_FAIL")

    def test_quota_in_stderr_is_quota(self):
        self.assertEqual(classify("claude-haiku", 1, "", "quota exceeded", False), "QUOTA")

    def test_rate_limit_in_stderr_is_rate_limit(self):
        self.assertEqual(classify("claude-haiku", 1, "", "rate limit", False), "RATE_LIMIT")

    def test_connection_refused_in_stderr_is_outage(self):
        self.assertEqual(
            classify("claude-haiku", 1, "", "connection refused", False), "OUTAGE"
        )

    def test_short_stdout_quota_is_quota(self):
        self.assertEqual(
            classify("claude-haiku", 1, "quota exceeded", "", False), "QUOTA"
        )


if __name__ == "__main__":
    unittest.main()
