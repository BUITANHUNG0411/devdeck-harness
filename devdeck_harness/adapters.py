import dataclasses
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

OUTCOMES = (
    "OK",
    "IMPL_FAIL",
    "QUOTA",
    "RATE_LIMIT",
    "OUTAGE",
    "AUTH",
    "STARTUP",
    "TIMEOUT",
    "SCOPE",
    "INTERRUPTED",
)


@dataclasses.dataclass
class Result:
    outcome: str
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    wall_s: float = 0.0
    transcript: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    timed_out: bool = False


def classify(adapter_name, exit_code, stdout, stderr, timed_out):
    text = f"{stdout or ''}\n{stderr or ''}"
    low = text.lower()
    if timed_out:
        return "TIMEOUT"
    if exit_code in (126, 127) or "command not found" in low or "no such file or directory" in low:
        return "STARTUP"
    if "401" in text or "403" in text or "not logged in" in low or "invalid api key" in low or "unauthorized" in low:
        return "AUTH"
    if "quota" in low or "resource_exhausted" in low or "limit reached" in low:
        return "QUOTA"
    if "429" in text or "rate limit" in low:
        return "RATE_LIMIT"
    if "500" in text or "502" in text or "503" in text or "overloaded" in low or "connection reset" in low or "connection refused" in low or "timed out connecting" in low:
        return "OUTAGE"
    if exit_code == 0:
        return "OK"
    return "IMPL_FAIL"


class Adapter:
    name = ""

    def available(self) -> bool:
        raise NotImplementedError

    def run(self, brief: str, workdir: Path, cap_s: int) -> Result:
        raise NotImplementedError

    def classify(self, exit_code, stdout, stderr) -> str:
        raise NotImplementedError


class FakeAdapter(Adapter):
    name = "fake"

    def __init__(self, stdout="", stderr="", exit_code=0, edits=None, outcome=None, command=None):
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.edits = edits or {}
        self._outcome = outcome
        self.command = command

    def available(self) -> bool:
        return True

    def run(self, brief, workdir, cap_s):
        workdir = Path(workdir)
        if self.command is not None:
            return _run_process(self.command, workdir, cap_s, self.name)
        for rel, content in self.edits.items():
            target = workdir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        outcome = self._outcome or self.classify(self.exit_code, self.stdout, self.stderr)
        return Result(
            outcome=outcome,
            exit_code=self.exit_code,
            stdout=self.stdout,
            stderr=self.stderr,
        )

    def classify(self, exit_code, stdout, stderr):
        return "OK" if exit_code == 0 else "IMPL_FAIL"


ENV_ALLOWLIST = ("HOME", "PATH", "LANG", "TERM")
ENV_DENYLIST = ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK", "ANTHROPIC_API_KEY")


def _safe_env(environ=None):
    environ = os.environ if environ is None else environ
    env = {name: environ[name] for name in ENV_ALLOWLIST if name in environ}
    for name in ENV_DENYLIST:
        env.pop(name, None)
    return env


def _signal_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _run_process(command, workdir, cap_s, name):
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            command,
            cwd=workdir,
            stdin=subprocess.DEVNULL,
            env=_safe_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        return Result(
            outcome="STARTUP",
            exit_code=-1,
            stderr=str(exc),
            wall_s=time.monotonic() - started,
        )
    try:
        stdout, stderr = proc.communicate(timeout=cap_s)
    except subprocess.TimeoutExpired:
        _signal_group(proc.pid, signal.SIGTERM)
        drained = True
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            drained = False
        _signal_group(proc.pid, signal.SIGKILL)
        if not drained:
            try:
                stdout, stderr = proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
                stdout, stderr = "", ""
        return Result(
            outcome="TIMEOUT",
            exit_code=-1,
            stdout=_text(stdout),
            stderr=_text(stderr),
            wall_s=time.monotonic() - started,
            timed_out=True,
        )
    return Result(
        outcome=classify(name, proc.returncode, stdout, stderr, False),
        exit_code=proc.returncode,
        stdout=_text(stdout),
        stderr=_text(stderr),
        wall_s=time.monotonic() - started,
    )


class _CliAdapter(Adapter):
    binary = ""

    def __init__(self, which=None):
        self._which = which or shutil.which

    def available(self) -> bool:
        return self._which(self.binary) is not None

    def command(self, brief):
        raise NotImplementedError

    def run(self, brief, workdir, cap_s):
        return _run_process(self.command(brief), workdir, cap_s, self.name)

    def classify(self, exit_code, stdout, stderr):
        return classify(self.name, exit_code, stdout, stderr, False)


class ClaudeHaikuAdapter(_CliAdapter):
    name = "claude-haiku"
    binary = "claude"
    def command(self, brief):
        return [
            self.binary,
            "-p",
            brief,
            "--model",
            "haiku",
            "--permission-mode",
            "acceptEdits",
        ]


class OpenCodeFreeAdapter(_CliAdapter):
    name = "opencode-free"
    binary = "opencode"

    def __init__(self, model="opencode/deepseek-v4.1-flash-free", which=None):
        super().__init__(which=which)
        self.model = model

    def command(self, brief):
        return [
            self.binary,
            "run",
            "--auto",
            "-m",
            self.model,
            brief,
        ]


class AgyAdapter(_CliAdapter):
    name = "agy"
    binary = "agy"
    def command(self, brief):
        return [self.binary, "-p", brief, "--mode", "accept-edits"]


_ADAPTERS = {
    "fake": FakeAdapter,
    "claude-haiku": ClaudeHaikuAdapter,
    "opencode-free": OpenCodeFreeAdapter,
    "agy": AgyAdapter,
}


def registry():
    return {name: cls() for name, cls in _ADAPTERS.items()}


def get_adapter(name):
    return registry()[name]



def _text(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value
