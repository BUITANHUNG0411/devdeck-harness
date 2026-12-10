import os
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "coder-sandbox.sh"
UID = os.getuid()


def _pasta_usable():
    return bool(shutil.which("pasta")) and os.path.exists("/dev/net/tun")


def _bound_home_entries():
    home = os.path.expanduser("~")
    bound = {
        ".opencode",
        ".config",
        ".gitconfig",
        ".local",
        ".cache",
        ".gemini",
        ".ssh",
        ".gnupg",
        ".claude",
        ".password-store",
        ".aws",
        ".docker",
        ".claude.json",
        ".git-credentials",
        ".netrc",
    }
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry.startswith(home + os.sep):
            continue
        bound.add(os.path.relpath(entry, home).split(os.sep)[0])
        if not os.path.isdir(entry):
            continue
        for link in Path(entry).glob("*"):
            if not link.is_symlink():
                continue
            target = os.path.realpath(link)
            if target.startswith(home + os.sep):
                target_dir = os.path.dirname(target)
                bound.add(os.path.relpath(target_dir, home).split(os.sep)[0])
    return home, bound


@unittest.skipUnless(shutil.which("bwrap"), "BLOCKED: bwrap not installed")
@unittest.skipUnless(
    _pasta_usable(), "BLOCKED: pasta cannot create a tap device (/dev/net/tun missing)"
)
class CoderSandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.worktree = Path(self.tmp) / "wt"
        self.worktree.mkdir()
        subprocess.run(["git", "init", "-q", str(self.worktree)], check=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cmd(self, cmd_str, cap="30", claude_auth=False):
        env = dict(os.environ)
        env.update(
            SSH_AUTH_SOCK=f"/run/user/{UID}/ssh-agent.socket",
            GH_TOKEN="x",
            GITHUB_TOKEN="x",
            ANTHROPIC_API_KEY="x",
        )
        flag = ["--claude-auth"] if claude_auth else []
        return subprocess.run(
            ["bash", str(SCRIPT), *flag, str(self.worktree), cap, "sh", "-c", cmd_str],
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

    def test_uid_matches_host(self):
        result = self.run_cmd("id -u")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), str(UID))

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

    def test_claude_auth_flag_exposes_only_credentials_file(self):
        creds = os.path.expanduser("~/.claude/.credentials.json")
        if not os.path.exists(creds):
            self.skipTest("no ~/.claude/.credentials.json on this host")
        probe_name = "dh-probe-" + uuid.uuid4().hex
        probe_host = os.path.expanduser("~/.claude/" + probe_name)
        try:
            result = self.run_cmd('test -e "$HOME/.claude/.credentials.json" && echo present || echo absent')
            self.assertEqual(result.stdout.strip(), "absent", result.stderr)

            result = self.run_cmd(
                'test -e "$HOME/.claude/.credentials.json" && echo present || echo absent',
                claude_auth=True,
            )
            self.assertEqual(result.stdout.strip(), "present", result.stderr)

            result = self.run_cmd(
                '( : >> "$HOME/.claude/.credentials.json" ) 2>/dev/null && echo writable || echo readonly',
                claude_auth=True,
            )
            self.assertEqual(result.stdout.strip(), "readonly", result.stderr)

            result = self.run_cmd('ls -A "$HOME/.claude"', claude_auth=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), ".credentials.json", result.stdout)

            result = self.run_cmd('cat "$HOME/.claude.json" 2>/dev/null | wc -c', claude_auth=True)
            self.assertEqual(result.stdout.strip(), "0", result.stderr)

            self.run_cmd(f'touch "$HOME/.claude/{probe_name}"', claude_auth=True)
            self.assertFalse(os.path.exists(probe_host), "probe leaked to host ~/.claude")
        finally:
            if os.path.exists(probe_host):
                os.remove(probe_host)

    def test_git_push_fails(self):
        result = self.run_cmd("GIT_TERMINAL_PROMPT=0 git push")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_run_has_no_host_sockets(self):
        result = self.run_cmd("find /run -type s")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_home_has_no_host_sockets(self):
        result = self.run_cmd(
            "find / \\( -path /proc -o -path /sys \\) -prune -o -type s -print 2>/dev/null"
        )
        self.assertEqual(result.stdout, "", "host unix sockets exposed:\n" + result.stdout)

    def test_home_hides_host_only_entries(self):
        home, bound = _bound_home_entries()
        host_only = None
        try:
            try:
                host_only = tempfile.mkdtemp(dir=home)
            except OSError:
                host_only = None
            result = self.run_cmd('ls -A "$HOME"')
            self.assertEqual(result.returncode, 0, result.stderr)
            entries = set(result.stdout.splitlines())
            if host_only is not None:
                self.assertNotIn(os.path.basename(host_only), entries)
            else:
                leaked = (set(os.listdir(home)) - bound) & entries
                self.assertEqual(leaked, set(), f"host-only $HOME entries visible: {leaked}")
        finally:
            if host_only is not None:
                shutil.rmtree(host_only, ignore_errors=True)

    def test_abstract_x11_socket_unreachable(self):
        cmd = (
            "python3 -c 'import socket; "
            "socket.socket(socket.AF_UNIX).connect(\"\\0/tmp/.X11-unix/X0\")'"
        )
        result = self.run_cmd(cmd)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_host_tcp_listener_unreachable(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        try:
            port = listener.getsockname()[1]
            cmd = (
                "python3 -c 'import socket; s=socket.socket(); s.settimeout(5); "
                's.connect(("127.0.0.1", %d))\'' % port
            )
            result = self.run_cmd(cmd)
        finally:
            listener.close()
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

    @unittest.skipUnless(shutil.which("pgrep"), "pgrep not installed")
    def test_cap_kills_whole_process_tree(self):
        marker = f"100.{os.getpid()}{time.time_ns()}"
        child_pid = self.worktree / "child.pid"
        cmd = (
            "sh -c 'sleep %s & echo $! > %s; sleep %s'"
            % (marker, shlex.quote(str(child_pid)), marker)
        )

        started = time.monotonic()
        result = self.run_cmd(cmd, cap="3")
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 20, result.stdout + result.stderr)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

        deadline = time.monotonic() + 5
        while True:
            pgrep = subprocess.run(
                ["pgrep", "-f", marker], capture_output=True, text=True
            )
            if pgrep.returncode == 1:
                break
            self.assertEqual(pgrep.returncode, 0, pgrep.stderr)
            if time.monotonic() >= deadline:
                self.fail("processes survived the time cap: " + pgrep.stdout)
            time.sleep(0.1)

    def _popen_sandbox(self, cmd_str, cap="60"):
        # Started like the adapter does: own session/process group, stdin closed.
        return subprocess.Popen(
            ["bash", str(SCRIPT), str(self.worktree), cap, "sh", "-c", cmd_str],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def test_killpg_of_caller_group_kills_whole_tree(self):
        # R10 regression (S2): timeout inside pasta must stay in the caller's process group.
        marker = f"100.{os.getpid()}{int(time.time() * 1000) % 100000}"
        proc = self._popen_sandbox(f"sleep {marker} & sleep {marker}")
        try:
            deadline = time.time() + 15
            while time.time() < deadline:
                # Anchor on the sleep itself: the wrapper's own argv also contains the marker.
                if subprocess.run(["pgrep", "-f", f"^sleep {marker}"], capture_output=True).returncode == 0:
                    time.sleep(1)
                    break
                time.sleep(0.2)
            else:
                self.fail("sandboxed sleeps never started")
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
            deadline = time.time() + 5
            while time.time() < deadline:
                if subprocess.run(["pgrep", "-f", marker], capture_output=True).returncode != 0:
                    break
                time.sleep(0.2)
            left = subprocess.run(["pgrep", "-af", marker], capture_output=True, text=True).stdout
            self.assertEqual(left, "", "processes survived killpg")
        finally:
            subprocess.run(["pkill", "-KILL", "-f", marker])

    def test_fails_closed_without_pasta(self):
        bindir = Path(self.tmp) / "bin"
        bindir.mkdir()
        os.symlink(shutil.which("realpath"), bindir / "realpath")
        result = subprocess.run(
            [shutil.which("bash"), str(SCRIPT), str(self.worktree), "10", "true"],
            capture_output=True, text=True, timeout=30,
            env={"PATH": str(bindir), "HOME": os.path.expanduser("~")},
        )
        self.assertEqual(result.returncode, 70, result.stderr)
        self.assertIn("pasta not installed", result.stderr)

    def test_listener_inside_unreachable_from_host(self):
        # No port forwarding: a server started inside must not be reachable on host loopback.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        proc = self._popen_sandbox(
            "python3 -c 'import socket,time; s=socket.socket(); "
            "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); "
            's.bind(("0.0.0.0", %d)); s.listen(1); time.sleep(20)\'' % port
        )
        try:
            time.sleep(3)
            with socket.socket() as c:
                c.settimeout(3)
                self.assertNotEqual(c.connect_ex(("127.0.0.1", port)), 0)
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
