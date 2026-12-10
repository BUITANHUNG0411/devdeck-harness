import os
import subprocess
import sys
import unittest
from pathlib import Path

from devdeck_harness.config import load_harness, load_plan

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "demo"


class DemoTests(unittest.TestCase):
    def test_plan_has_three_tasks(self):
        harness = load_harness(DEMO / "harness" / "harness.toml")
        plan = load_plan(DEMO / "harness" / "plan.toml", harness, DEMO)
        self.assertEqual(list(plan), ["T-1", "T-2", "T-3"])

    def test_gate_passes(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
            cwd=DEMO,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
