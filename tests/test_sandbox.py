import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "coder-sandbox.sh"
UID = os.getuid()


@unittest.skipUnless(shutil.which("bwrap"), "BLOCKED: bwrap not installed")
class CoderSandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.worktree = Path(self.tmp) / "wt"
        self.worktree.mkdir()
        subprocess.run(["git", "init", "-q", str(self.worktree)], check=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cmd(self, cmd_str):
        env = dict(os.environ)
        env.update(
            SSH_AUTH_SOCK=f"/run/user/{UID}/ssh-agent.socket",
            GH_TOKEN="x",
            GITHUB_TOKEN="x",
            ANTHROPIC_API_KEY="x",
        )
        return subprocess.run(
            ["bash", str(SCRIPT), str(self.worktree), "30", "sh", "-c", cmd_str],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )

    @unittest.skipIf(shutil.which("ssh-add") is None, "ssh-add not installed")
    def test_ssh_agent_unreachable(self):
        cmd = f"SSH_AUTH_SOCK=/run/user/{UID}/ssh-agent.socket ssh-add -l"
        result = self.run_cmd(cmd)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_env_scrubbed(self):
        result = self.run_cmd("env")
        self.assertEqual(result.returncode, 0, result.stderr)
        names = {line.split("=", 1)[0] for line in result.stdout.splitlines() if "=" in line}
        for name in (
            "XDG_RUNTIME_DIR",
            "SSH_AUTH_SOCK",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "ANTHROPIC_API_KEY",
        ):
            self.assertNotIn(name, names)

    def test_run_user_empty(self):
        result = self.run_cmd("ls -A /run/user/$(id -u)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_credential_paths_hidden(self):
        for rel in (".ssh", ".config/gh", ".aws", ".docker", ".gnupg"):
            path = os.path.expanduser("~/" + rel)
            if not os.path.isdir(path):
                continue
            result = self.run_cmd(f"ls -A {shlex.quote(path)}")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "", f"{path} not hidden")
        for rel in (".netrc", ".git-credentials", ".config/git/credentials"):
            path = os.path.expanduser("~/" + rel)
            if not os.path.exists(path):
                continue
            result = self.run_cmd(f"cat {shlex.quote(path)}")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "", f"{path} not hidden")

    def test_git_push_fails(self):
        result = self.run_cmd("GIT_TERMINAL_PROMPT=0 git push")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_write_outside_worktree_fails(self):
        probe = os.path.expanduser("~/.dh_sandbox_probe")
        try:
            result = self.run_cmd(f"touch {shlex.quote(probe)}")
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse(os.path.exists(probe))
        finally:
            if os.path.exists(probe):
                os.remove(probe)

        ok = self.worktree / "ok"
        result = self.run_cmd(f"touch {shlex.quote(str(ok))}")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(ok.exists())


if __name__ == "__main__":
    unittest.main()
