import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness.adapters import Adapter
from devdeck_harness.generic_adapter import build_adapter_from_config

CFG = {
    "name": "my-coder",
    "command_template": "my-coder run -p {brief} --mode accept-edits",
    "quota_error_patterns": ["quota exhausted", "RESOURCE_EXHAUSTED"],
    "auth_error_patterns": ["not logged in", "401"],
}


def _which_only(*names):
    return lambda name: f"/fake/bin/{name}" if name in names else None


class BuildAdapterTests(unittest.TestCase):
    def test_returns_adapter_with_same_interface(self):
        adapter = build_adapter_from_config(CFG)
        self.assertIsInstance(adapter, Adapter)
        self.assertEqual(adapter.name, "my-coder")
        self.assertTrue(callable(adapter.available))
        self.assertTrue(callable(adapter.run))
        self.assertTrue(callable(adapter.classify))
        self.assertTrue(callable(adapter.command))

    def test_command_substitutes_brief_in_place(self):
        adapter = build_adapter_from_config(CFG)
        self.assertEqual(
            adapter.command("hello world"),
            ["my-coder", "run", "-p", "hello world", "--mode", "accept-edits"],
        )

    def test_brief_appended_last_when_no_placeholder(self):
        adapter = build_adapter_from_config(
            {"name": "x", "command_template": "x run"}, which=_which_only()
        )
        self.assertEqual(adapter.command("brief"), ["x", "run", "brief"])

    def test_list_template_and_prompt_placeholder(self):
        adapter = build_adapter_from_config(
            {"name": "y", "command_template": ["y", "go", "{prompt}"]},
            which=_which_only(),
        )
        self.assertEqual(adapter.command("B"), ["y", "go", "B"])

    def test_brief_is_one_arg_even_with_spaces(self):
        adapter = build_adapter_from_config(CFG)
        argv = adapter.command("fix the bug and run tests")
        self.assertEqual(argv[3], "fix the bug and run tests")
        self.assertNotIn("fix", argv)

    def test_quoted_brief_text_in_command_string(self):
        adapter = build_adapter_from_config(
            {
                "name": "q",
                "command_template": 'q "fix everything" {brief}',
            },
            which=_which_only(),
        )
        self.assertEqual(adapter.command("B"), ["q", "fix everything", "B"])

    def test_missing_name_or_command_rejected(self):
        for cfg, field in (
            ({}, "name"),
            ({"name": "x"}, "command_template"),
            ({"name": "x", "command_template": ""}, "command_template"),
            ({"name": "x", "command_template": []}, "command_template"),
        ):
            with self.subTest(cfg=cfg):
                with self.assertRaises(ValueError) as ctx:
                    build_adapter_from_config(cfg)
                self.assertIn(field, str(ctx.exception))

    def test_non_dict_and_bad_pattern_types_rejected(self):
        with self.assertRaises(ValueError):
            build_adapter_from_config("my-coder")
        with self.assertRaises(ValueError) as ctx:
            build_adapter_from_config(
                {**CFG, "quota_error_patterns": 3}
            )
        self.assertIn("quota_error_patterns", str(ctx.exception))


class AvailabilityTests(unittest.TestCase):
    def test_available_when_binary_on_path(self):
        adapter = build_adapter_from_config(CFG, which=_which_only("my-coder"))
        self.assertTrue(adapter.available())

    def test_unavailable_when_binary_missing(self):
        adapter = build_adapter_from_config(CFG, which=lambda _: None)
        self.assertFalse(adapter.available())

    def test_empty_path_is_not_available_by_default(self):
        with mock.patch.dict(os.environ, {"PATH": ""}):
            self.assertFalse(build_adapter_from_config(CFG).available())


class ClassifyTests(unittest.TestCase):
    def setUp(self):
        self.adapter = build_adapter_from_config(CFG, which=_which_only())

    def test_quota_pattern_on_stderr(self):
        self.assertEqual(
            self.adapter.classify(1, "", "error: quota exhausted"), "QUOTA"
        )
        self.assertEqual(
            self.adapter.classify(1, "", "RESOURCE_EXHAUSTED (429)"), "QUOTA"
        )

    def test_regex_pattern_on_stderr(self):
        adapter = build_adapter_from_config(
            {
                "name": "z",
                "command_template": "z -p {brief}",
                "quota_error_patterns": [r"limit\s+reset.*\d+"],
            },
            which=_which_only(),
        )
        self.assertEqual(
            adapter.classify(1, "", "limit reset at 12"), "QUOTA"
        )

    def test_auth_pattern_on_stderr(self):
        self.assertEqual(
            self.adapter.classify(1, "", "please log in: not logged in"),
            "AUTH",
        )

    def test_exit_zero_is_ok_even_with_quota_on_stderr(self):
        self.assertEqual(
            self.adapter.classify(0, "", "quota exhausted"), "OK"
        )

    def test_quota_on_stdout_only_is_not_quota(self):
        # Config patterns match stderr only. A long stdout transcript
        # mentioning them is coder output, not a provider failure.
        long_stdout = "\n".join(f"step {i} ok" for i in range(30))
        self.assertEqual(
            self.adapter.classify(1, long_stdout + "\nquota exhausted", ""),
            "IMPL_FAIL",
        )
        self.assertEqual(
            self.adapter.classify(1, long_stdout + "\nnot logged in", ""),
            "IMPL_FAIL",
        )

    def test_auth_wins_over_quota_when_both_present(self):
        self.assertEqual(
            self.adapter.classify(1, "", "not logged in; quota exhausted"),
            "AUTH",
        )

    def test_falls_back_to_shared_classify(self):
        self.assertEqual(self.adapter.classify(127, "", ""), "STARTUP")
        self.assertEqual(
            self.adapter.classify(1, "", "connection refused"), "OUTAGE"
        )
        self.assertEqual(
            self.adapter.classify(1, "boom", "something else"), "IMPL_FAIL"
        )

    def test_no_patterns_falls_back_to_shared_classify(self):
        adapter = build_adapter_from_config(
            {"name": "n", "command_template": "n -p {brief}"},
            which=_which_only(),
        )
        self.assertEqual(adapter.classify(1, "", "quota exhausted"), "QUOTA")
        self.assertEqual(adapter.classify(1, "", "HTTP 401"), "AUTH")


class RunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def _fake_proc(self, returncode=0, stdout="", stderr=""):
        proc = mock.Mock(returncode=returncode)
        proc.communicate.return_value = (stdout, stderr)
        return proc

    def test_run_launches_through_sandbox_script(self):
        adapter = build_adapter_from_config(CFG, which=_which_only("my-coder"))
        with mock.patch(
            "devdeck_harness.adapters.subprocess.Popen",
            return_value=self._fake_proc(0),
        ) as popen:
            result = adapter.run("brief text", self.workdir, cap_s=7)
        argv = popen.call_args.args[0]
        self.assertTrue(os.path.isabs(argv[0]), argv)
        self.assertTrue(argv[0].endswith("scripts/coder-sandbox.sh"), argv)
        self.assertEqual(argv[1], str(self.workdir))
        self.assertEqual(argv[2], "7")
        self.assertEqual(argv[3], "my-coder")
        self.assertEqual(argv[4:], adapter.command("brief text")[1:])
        self.assertEqual(result.outcome, "OK")
        self.assertNotIn("--claude-auth", argv)

    def test_run_strips_secrets_and_sets_isolation(self):
        adapter = build_adapter_from_config(CFG, which=_which_only())
        with mock.patch.dict(
            os.environ,
            {
                "GH_TOKEN": "x",
                "ANTHROPIC_API_KEY": "y",
                "PATH": "/usr/bin",
            },
        ):
            with mock.patch(
                "devdeck_harness.adapters.subprocess.Popen",
                return_value=self._fake_proc(0),
            ) as popen:
                adapter.run("brief", self.workdir, cap_s=5)
        kwargs = popen.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["cwd"], self.workdir)
        self.assertTrue(kwargs["start_new_session"])
        self.assertNotIn("GH_TOKEN", kwargs["env"])
        self.assertNotIn("ANTHROPIC_API_KEY", kwargs["env"])

    def test_run_classifies_custom_quota_pattern_from_stderr(self):
        adapter = build_adapter_from_config(
            {
                "name": "my-coder",
                "command_template": "my-coder -p {brief}",
                "quota_error_patterns": ["myquota-xyz-signal"],
                "auth_error_patterns": ["myauth-xyz-signal"],
            },
            which=_which_only(),
        )
        # "myquota-xyz-signal" is not matched by the shared classifier,
        # so QUOTA here can only come from the config patterns.
        with mock.patch(
            "devdeck_harness.adapters.subprocess.Popen",
            return_value=self._fake_proc(3, "", "myquota-xyz-signal"),
        ):
            result = adapter.run("brief", self.workdir, cap_s=5)
        self.assertEqual(result.outcome, "QUOTA")
        self.assertEqual(result.exit_code, 3)

    def test_run_classifies_custom_auth_pattern_from_stderr(self):
        adapter = build_adapter_from_config(
            {
                "name": "my-coder",
                "command_template": "my-coder -p {brief}",
                "quota_error_patterns": ["myquota-xyz-signal"],
                "auth_error_patterns": ["myauth-xyz-signal"],
            },
            which=_which_only(),
        )
        with mock.patch(
            "devdeck_harness.adapters.subprocess.Popen",
            return_value=self._fake_proc(1, "", "myauth-xyz-signal"),
        ):
            result = adapter.run("brief", self.workdir, cap_s=5)
        self.assertEqual(result.outcome, "AUTH")

    def test_run_missing_binary_is_startup(self):
        from devdeck_harness.adapters import _run_process

        adapter = build_adapter_from_config(CFG, which=_which_only())
        missing = Path(self._tmp.name) / "nope-bin"
        result = _run_process([str(missing)], self.workdir, 5, adapter.name)
        self.assertFalse(result.started)
        self.assertEqual(result.outcome, "STARTUP")

    def test_brief_stays_one_argument(self):
        adapter = build_adapter_from_config(CFG)
        argv = adapter.command("fix the bug; rm -rf /")
        self.assertIn("fix the bug; rm -rf /", argv)
        self.assertEqual(len(argv), 6)


if __name__ == "__main__":
    unittest.main()
