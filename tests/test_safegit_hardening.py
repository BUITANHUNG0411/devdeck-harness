import subprocess
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness.safegit import safe_git


class SafeGitHardeningTests(unittest.TestCase):
    def _call(self, **kwargs):
        fake = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch(
            "devdeck_harness.safegit.trusted_git_dir",
            return_value=Path("/nonexistent/gitdir"),
        ), mock.patch(
            "devdeck_harness.safegit.subprocess.run", return_value=fake
        ) as run:
            safe_git("/nonexistent/repo", "/nonexistent/wt", "status", **kwargs)
        return run

    def test_global_git_config_disabled(self):
        run = self._call()
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")

    def test_default_timeout_is_60(self):
        run = self._call()
        self.assertEqual(run.call_args.kwargs["timeout"], 60)

    def test_explicit_timeout_is_kept(self):
        run = self._call(timeout=5)
        self.assertEqual(run.call_args.kwargs["timeout"], 5)


if __name__ == "__main__":
    unittest.main()
