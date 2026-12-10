import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from devdeck_harness.cli import COMMANDS, main

ROOT = Path(__file__).resolve().parents[1]
DH = ROOT / "bin" / "dh"


class CliTests(unittest.TestCase):
    def test_launcher_help_lists_subcommands(self):
        result = subprocess.run(
            [str(DH), "--help"], cwd=ROOT, capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0)
        for name in COMMANDS:
            self.assertIn(name, result.stdout)

    def test_run_without_harness_reports_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(main(["--repo", tmp, "--state-dir", tmp, "run"]), 1)

    def test_no_command_returns_2(self):
        self.assertEqual(main([]), 2)

    def test_module_help(self):
        result = subprocess.run(
            [sys.executable, "-m", "devdeck_harness", "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
