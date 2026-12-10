import contextlib
import io
import unittest

from devdeck_harness import canary
from devdeck_harness.cli import main


class CanaryTest(unittest.TestCase):
    def test_run_canary_passes_and_reports_each_check(self):
        out = io.StringIO()
        self.assertEqual(canary.run_canary(out=out), 0)
        text = out.getvalue()
        for label in (
            "all 3 tasks DONE",
            "T-2 repair_rounds == 1",
            "T-3 grant decision APPLIED",
            "main has 3 new commits over the initial one",
        ):
            self.assertIn(f"PASS {label}", text)
        self.assertNotIn("FAIL ", text)

    def test_cli_canary_returns_zero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["canary"]), 0)


if __name__ == "__main__":
    unittest.main()
