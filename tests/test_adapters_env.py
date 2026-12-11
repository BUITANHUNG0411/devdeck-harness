import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness.adapters import registry

REAL = ("claude-haiku", "opencode-free", "agy")
SECRETS = ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "ANTHROPIC_API_KEY")


class AdapterEnvTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.workdir = Path(self._tmp.name)

    def _fake_proc(self):
        proc = mock.Mock(returncode=0)
        proc.communicate.return_value = ("", "")
        return proc

    def test_run_isolation_for_each_adapter(self):
        secrets = {name: "secret-value" for name in SECRETS}
        for name in REAL:
            with self.subTest(adapter=name):
                adapter = registry()[name]
                with mock.patch.dict(os.environ, secrets):
                    with mock.patch(
                        "devdeck_harness.adapters.subprocess.Popen",
                        return_value=self._fake_proc(),
                    ) as popen:
                        adapter.run("brief", self.workdir, cap_s=5)
                popen.assert_called_once()
                args, kwargs = popen.call_args
                self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
                self.assertEqual(kwargs["cwd"], self.workdir)
                self.assertTrue(kwargs["start_new_session"])
                env = kwargs["env"]
                for secret in SECRETS:
                    self.assertNotIn(secret, env)

    def test_env_allowlist_keeps_benign_vars(self):
        with mock.patch.dict(
            os.environ,
            {"HOME": "/home/x", "PATH": "/usr/bin", "LANG": "C.UTF-8", "TERM": "xterm"},
        ):
            with mock.patch(
                "devdeck_harness.adapters.subprocess.Popen",
                return_value=self._fake_proc(),
            ) as popen:
                registry()["agy"].run("brief", self.workdir, cap_s=5)
        env = popen.call_args.kwargs["env"]
        for name in ("HOME", "PATH", "LANG", "TERM"):
            self.assertIn(name, env)


class OpenCodeModelTests(unittest.TestCase):
    def test_default_model_is_real_free_id(self):
        adapter = registry()["opencode-free"]
        self.assertEqual(adapter.model, "opencode/deepseek-v4.1-flash-free")

    def test_custom_model_is_routed_to_opencode_argv(self):
        from devdeck_harness.adapters import OpenCodeFreeAdapter

        adapter = OpenCodeFreeAdapter(model="beeknoee/meta/muse-ember-1.1:free")
        command = adapter.command("brief")
        self.assertIn("beeknoee/meta/muse-ember-1.1:free", command)
        self.assertEqual(command[command.index("-m") + 1], "beeknoee/meta/muse-ember-1.1:free")

    def test_deepseek_default_command_unchanged(self):
        command = registry()["opencode-free"].command("brief")
        self.assertEqual(command[command.index("-m") + 1], "opencode/deepseek-v4.1-flash-free")


if __name__ == "__main__":
    unittest.main()
