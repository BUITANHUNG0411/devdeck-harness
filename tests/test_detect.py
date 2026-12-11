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


class DiscoverModelsTest(unittest.TestCase):
    def _run_output(self, stdout, returncode=0):
        proc = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")
        with mock.patch.object(detect.subprocess, "run", return_value=proc) as run:
            got = detect.discover_models("opencode", path="/fake/bin/opencode")
        return got, run

    def test_returns_full_ids_with_explicit_cli_identity(self):
        got, run = self._run_output(
            "opencode/deepseek-v4.1-flash-free\nbeeknoee/meta/muse-ember-1.1:free\n"
        )
        self.assertEqual(
            got,
            [
                {"cli": "opencode", "model": "opencode/deepseek-v4.1-flash-free"},
                {"cli": "opencode", "model": "beeknoee/meta/muse-ember-1.1:free"},
            ],
        )
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["/fake/bin/opencode", "models"])
        self.assertEqual(kwargs["timeout"], detect.MODEL_DISCOVERY_TIMEOUT)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["capture_output"])

    def test_uses_which_when_path_omitted(self):
        proc = subprocess.CompletedProcess([], 0, stdout="opencode/big-pickle\n", stderr="")
        with (
            mock.patch.object(detect.shutil, "which", return_value="/fake/bin/opencode"),
            mock.patch.object(detect.subprocess, "run", return_value=proc) as run,
        ):
            got = detect.discover_models("opencode")
        self.assertEqual(got, [{"cli": "opencode", "model": "opencode/big-pickle"}])
        self.assertEqual(run.call_args.args[0][0], "/fake/bin/opencode")

    def test_missing_cli_returns_empty_without_running(self):
        with (
            mock.patch.object(detect.shutil, "which", return_value=None),
            mock.patch.object(detect.subprocess, "run") as run,
        ):
            self.assertEqual(detect.discover_models("opencode"), [])
        run.assert_not_called()

    def test_unsupported_cli_returns_empty_without_running(self):
        with mock.patch.object(detect.subprocess, "run") as run:
            self.assertEqual(detect.discover_models("claude", path="/fake/bin/claude"), [])
            self.assertEqual(detect.discover_models("agy", path="/fake/bin/agy"), [])
        run.assert_not_called()

    def test_duplicates_removed_order_preserved(self):
        got, _ = self._run_output("opencode/a\nopencode/b\nopencode/a\nopencode/b\nopencode/a\n")
        self.assertEqual(
            got,
            [
                {"cli": "opencode", "model": "opencode/a"},
                {"cli": "opencode", "model": "opencode/b"},
            ],
        )

    def test_malformed_lines_rejected(self):
        got, _ = self._run_output(
            "\n"
            "   \n"
            "noslash\n"
            "/leading\n"
            "trailing/\n"
            "has space/model\n"
            "tab\t/model\n"
            "opencode/ok-model\n"
            "  opencode/padded-model  \n"
            "opencode/with:colons-and_dashes\n"
        )
        self.assertEqual(
            got,
            [
                {"cli": "opencode", "model": "opencode/ok-model"},
                {"cli": "opencode", "model": "opencode/padded-model"},
                {"cli": "opencode", "model": "opencode/with:colons-and_dashes"},
            ],
        )

    def test_nonzero_exit_returns_empty(self):
        got, _ = self._run_output("opencode/should-not-appear\n", returncode=1)
        self.assertEqual(got, [])

    def test_timeout_returns_empty(self):
        with mock.patch.object(
            detect.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired("opencode models", detect.MODEL_DISCOVERY_TIMEOUT),
        ):
            self.assertEqual(
                detect.discover_models("opencode", path="/fake/bin/opencode"), []
            )

    def test_oserror_returns_empty(self):
        with mock.patch.object(detect.subprocess, "run", side_effect=OSError("cannot run")):
            self.assertEqual(
                detect.discover_models("opencode", path="/fake/bin/opencode"), []
            )

    def test_empty_output_returns_empty(self):
        got, _ = self._run_output("")
        self.assertEqual(got, [])


if __name__ == "__main__":
    unittest.main()
