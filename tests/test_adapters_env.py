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

    def test_run_isolation_for_each_adapter(self):
        secrets = {name: "secret-value" for name in SECRETS}
        proc = mock.Mock(returncode=0, stdout="", stderr="")
        for name in REAL:
            with self.subTest(adapter=name):
                adapter = registry()[name]
                with mock.patch.dict(os.environ, secrets):
                    with mock.patch(
                        "devdeck_harness.adapters.subprocess.run",
                        return_value=proc,
                    ) as run:
                        adapter.run("brief", self.workdir, cap_s=5)
                run.assert_called_once()
                args, kwargs = run.call_args
                self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
                self.assertEqual(kwargs["cwd"], self.workdir)
                env = kwargs["env"]
                for secret in SECRETS:
                    self.assertNotIn(secret, env)

    def test_env_allowlist_keeps_benign_vars(self):
        with mock.patch.dict(
            os.environ,
            {"HOME": "/home/x", "PATH": "/usr/bin", "LANG": "C.UTF-8", "TERM": "xterm"},
        ):
            with mock.patch(
                "devdeck_harness.adapters.subprocess.run",
                return_value=mock.Mock(returncode=0, stdout="", stderr=""),
            ) as run:
                registry()["agy"].run("brief", self.workdir, cap_s=5)
        env = run.call_args.kwargs["env"]
        for name in ("HOME", "PATH", "LANG", "TERM"):
            self.assertIn(name, env)


class OpenCodeModelTests(unittest.TestCase):
    def test_default_model_is_real_free_id(self):
        adapter = registry()["opencode-free"]
        self.assertEqual(adapter.model, "opencode/deepseek-v4.1-flash-free")


if __name__ == "__main__":
    unittest.main()
