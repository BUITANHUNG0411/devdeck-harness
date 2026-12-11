import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import detect


def _which_only(*names):
    return lambda name: f"/fake/bin/{name}" if name in names else None


class DetectClisTest(unittest.TestCase):
    def test_missing_clis_are_omitted(self):
        with (
            mock.patch.object(detect.shutil, "which", return_value=None),
            mock.patch.object(detect.subprocess, "run") as run,
        ):
            self.assertEqual(detect.detect_clis(), [])
        run.assert_not_called()

    def test_only_installed_clis_are_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(
                    detect.shutil,
                    "which",
                    side_effect=_which_only("opencode", "ollama"),
                ),
                mock.patch.object(detect.Path, "home", return_value=Path(tmp)),
                mock.patch.object(detect.subprocess, "run") as run,
            ):
                run.return_value = subprocess.CompletedProcess([], 0)
                result = detect.detect_clis()

        self.assertEqual(
            result,
            [
                {"name": "opencode", "path": "/fake/bin/opencode", "logged_in": False},
                {"name": "ollama", "path": "/fake/bin/ollama", "logged_in": True},
            ],
        )

    def test_existing_config_means_logged_in_without_running_probe(self):
        for tmp_config, name in (
            (".claude/.credentials.json", "claude"),
            (".local/share/opencode/auth.json", "opencode"),
        ):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                config = Path(tmp) / tmp_config
                config.parent.mkdir(parents=True)
                config.write_text("secret")
                with (
                    mock.patch.object(
                        detect.shutil, "which", side_effect=_which_only(name)
                    ),
                    mock.patch.object(detect.Path, "home", return_value=Path(tmp)),
                    mock.patch.object(detect.subprocess, "run") as run,
                ):
                    result = detect.detect_clis()
                self.assertEqual(result[0]["logged_in"], True)
                run.assert_not_called()

    def test_claude_auth_probe_result_and_timeout(self):
        def probe(returncode):
            return subprocess.CompletedProcess([], returncode)

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(
                    detect.shutil, "which", side_effect=_which_only("claude")
                ),
                mock.patch.object(detect.Path, "home", return_value=Path(tmp)),
            ):
                with mock.patch.object(
                    detect.subprocess, "run", return_value=probe(0)
                ) as run:
                    self.assertEqual(detect.detect_clis()[0]["logged_in"], True)
                    args, kwargs = run.call_args
                    self.assertEqual(args[0], ["/fake/bin/claude", "auth", "status"])
                    self.assertEqual(kwargs["timeout"], 10)
                    self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
                    self.assertTrue(kwargs["capture_output"])

                with mock.patch.object(
                    detect.subprocess, "run", return_value=probe(1)
                ):
                    self.assertEqual(detect.detect_clis()[0]["logged_in"], False)

                with mock.patch.object(
                    detect.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired("claude auth status", 10),
                ):
                    self.assertIsNone(detect.detect_clis()[0]["logged_in"])

                with mock.patch.object(
                    detect.subprocess, "run", side_effect=OSError("cannot run")
                ):
                    self.assertIsNone(detect.detect_clis()[0]["logged_in"])

    def test_known_config_absence_and_probe_absence(self):
        self.assertIsNone(detect._logged_in("/fake/bin/agy", (), None))
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(detect.Path, "home", return_value=Path(tmp)):
                self.assertIsNone(detect._logged_in("/fake/bin/agy", (), None))
                self.assertIsNone(detect._logged_in("/fake/bin/aider", (), None))


if __name__ == "__main__":
    unittest.main()
