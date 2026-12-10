import dataclasses
import os
import re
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
    started: bool = True


# Provider auth errors only: a line starting with "error: 401", "HTTP 401", a JSON status field,
# or fixed provider phrases. Never bare numbers in the coder's own text (AUTH disables a provider).
_AUTH_RE = re.compile(
    r"^\s*(?:api\s+)?error:?\s*(?:401|403)\b"
    r"|\bhttp\s*(?:401|403)\b"
    r"|\"(?:status|status_code|error_code)\"\s*:\s*(?:401|403)\b"
    r"|\bauthentication_error\b|\bnot logged in\b|\binvalid api key\b|\bauth login\b",
    re.I | re.M,
)
_QUOTA_RE = re.compile(
    r"\bquota\b|\bresource_exhausted\b|\blimit reached\b",
    re.I,
)
_RATE_LIMIT_RE = re.compile(
    r"\b(?:http|status|status_code|code|error)\b\s*[:=]?\s*\b429\b"
    r"|\b429\b\s+too many requests"
    r"|\brate limit\b",
    re.I,
)
_OUTAGE_RE = re.compile(
    r"\b(?:http|status|status_code|code)\b\s*[:=]?\s*\b(?:500|502|503)\b"
    r"|\b(?:500|502|503)\b\s+"
    r"(?:service unavailable|bad gateway|internal server error|gateway timeout)"
    r"|\boverloaded\b|\bconnection reset\b|\bconnection refused\b|\btimed out connecting\b",
    re.I,
)


def classify(adapter_name, exit_code, stdout, stderr, timed_out, started=True):
    stdout = stdout or ""
    stderr = stderr or ""
    text = f"{stdout}\n{stderr}"
    if timed_out:
        return "TIMEOUT"
    if not started or exit_code in (126, 127):
        return "STARTUP"
    if exit_code == 0:
        return "OK"
    # A real provider failure is short and at startup. A coder's own transcript may mention
    # 401/403, quota, rate limit or connection refused while working, so only trust stdout
    # when it is brief; stderr is always trusted. The same scope applies to every provider class.
    short_stdout = sum(1 for line in stdout.splitlines() if line.strip()) <= 20
    scoped_text = text if short_stdout else stderr
    if _AUTH_RE.search(scoped_text):
        return "AUTH"
    if _QUOTA_RE.search(scoped_text):
        return "QUOTA"
    if _RATE_LIMIT_RE.search(scoped_text):
        return "RATE_LIMIT"
    if _OUTAGE_RE.search(scoped_text):
        return "OUTAGE"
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


SANDBOX_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "coder-sandbox.sh"


def _sandbox_command(command, workdir, cap_s, sandbox_flags=()):
    return [str(SANDBOX_SCRIPT), *sandbox_flags, str(workdir), str(cap_s), *command]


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
    except (FileNotFoundError, PermissionError) as exc:
        return Result(
            outcome="STARTUP",
            exit_code=-1,
            stderr=str(exc),
            wall_s=time.monotonic() - started,
            started=False,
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
    sandbox_flags = ()

    def __init__(self, which=None):
        self._which = which or shutil.which

    def available(self) -> bool:
        return self._which(self.binary) is not None

    def command(self, brief):
        raise NotImplementedError

    def run(self, brief, workdir, cap_s):
        argv = _sandbox_command(
            self.command(brief), workdir, cap_s, sandbox_flags=self.sandbox_flags
        )
        return _run_process(argv, workdir, cap_s, self.name)

    def classify(self, exit_code, stdout, stderr):
        return classify(self.name, exit_code, stdout, stderr, False)


class ClaudeHaikuAdapter(_CliAdapter):
    name = "claude-haiku"
    binary = "claude"
    sandbox_flags = ("--claude-auth",)

    def command(self, brief):
        return [
            self.binary,
            "-p",
            brief,
            "--model",
            "haiku",
            "--permission-mode",
            "acceptEdits",
            "--tools",
            "Read,Edit,Write,Glob,Grep",
            "--strict-mcp-config",
            "--setting-sources",
            "user",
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
