import ast
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import adapters
from devdeck_harness.adapters import registry

REAL = {"claude-haiku": "claude", "opencode-free": "opencode", "agy": "agy"}
AUTO_FLAGS = ("--auto", "acceptEdits", "accept-edits")


class SandboxArgvTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def _fake_proc(self):
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = ("", "")
        return proc

    def _run(self, name, cap_s=7):
        with mock.patch(
            "devdeck_harness.adapters.subprocess.Popen",
            return_value=self._fake_proc(),
        ) as popen:
            registry()[name].run("brief", self.workdir, cap_s)
        popen.assert_called_once()
        return popen.call_args.args[0]

    def test_every_real_adapter_launches_through_the_sandbox_script(self):
        for name, binary in REAL.items():
            with self.subTest(adapter=name):
                offset = len(registry()[name].sandbox_flags)
                argv = self._run(name, cap_s=7)
                script = argv[0]
                self.assertTrue(os.path.isabs(script), script)
                self.assertTrue(script.endswith("scripts/coder-sandbox.sh"), script)
                self.assertTrue(Path(script).is_file(), script)
                self.assertEqual(argv[1 + offset], str(self.workdir))
                self.assertEqual(argv[2 + offset], "7")
                self.assertEqual(argv[3 + offset], binary)

    def test_cli_arguments_follow_the_sandbox_prefix(self):
        for name in REAL:
            with self.subTest(adapter=name):
                adapter = registry()[name]
                offset = len(adapter.sandbox_flags)
                argv = self._run(name)
                self.assertEqual(argv[4 + offset :], adapter.command("brief")[1:])

    def test_only_claude_haiku_gets_claude_auth_right_after_the_script(self):
        for name in REAL:
            with self.subTest(adapter=name):
                argv = self._run(name)
                if name == "claude-haiku":
                    self.assertEqual(argv[1], "--claude-auth")
                else:
                    self.assertNotIn("--claude-auth", argv)

    def test_claude_haiku_tool_allowlist_has_no_bash(self):
        command = registry()["claude-haiku"].command("brief")
        idx = command.index("--tools")
        self.assertEqual(command[idx + 1], "Read,Edit,Write,Glob,Grep")
        self.assertIn("--strict-mcp-config", command)
        idx = command.index("--setting-sources")
        self.assertEqual(command[idx + 1], "user")
        argv = self._run("claude-haiku")
        self.assertFalse(any("Bash" in arg for arg in argv), argv)


class SourceScanTests(unittest.TestCase):
    def setUp(self):
        self.source = Path(adapters.__file__).read_text()
        self.tree = ast.parse(self.source)

    def test_auto_approve_flags_only_live_in_command_builders(self):
        found = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if any(flag in node.value for flag in AUTO_FLAGS):
                    owners = [
                        child
                        for child in ast.walk(self.tree)
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and child.lineno <= node.lineno <= child.end_lineno
                    ]
                    nearest = max(owners, key=lambda fn: fn.lineno)
                    self.assertEqual(nearest.name, "command", node.value)
                    found.add(nearest.name)
        self.assertTrue(found)

    def test_single_popen_call_site_is_fed_by_the_sandbox_wrapper(self):
        popen_calls = [
            node
            for node in ast.walk(self.tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "Popen"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
        ]
        self.assertEqual(len(popen_calls), 1)

        cli = next(
            node
            for node in ast.walk(self.tree)
            if isinstance(node, ast.ClassDef) and node.name == "_CliAdapter"
        )
        cli_run = next(
            node
            for node in cli.body
            if isinstance(node, ast.FunctionDef) and node.name == "run"
        )
        wrap_calls = [
            node
            for node in ast.walk(cli_run)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_sandbox_command"
        ]
        self.assertEqual(len(wrap_calls), 1)
        wrapped = wrap_calls[0].args[0]
        self.assertIsInstance(wrapped, ast.Call)
        self.assertEqual(getattr(wrapped.func, "attr", None), "command")

        run_process = next(
            node
            for node in ast.walk(self.tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_run_process"
        )
        self.assertIn(popen_calls[0], list(ast.walk(run_process)))


if __name__ == "__main__":
    unittest.main()
