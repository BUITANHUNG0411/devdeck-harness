import dataclasses
import os
import shutil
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

    def __init__(self, stdout="", stderr="", exit_code=0, edits=None, outcome=None):
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.edits = edits or {}
        self._outcome = outcome

    def available(self) -> bool:
        return True

    def run(self, brief, workdir, cap_s):
        workdir = Path(workdir)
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


class _CliAdapter(Adapter):
    binary = ""

    def __init__(self, which=None):
        self._which = which or shutil.which

    def available(self) -> bool:
        return self._which(self.binary) is not None

    def command(self, brief):
        raise NotImplementedError

    def run(self, brief, workdir, cap_s):
        started = time.monotonic()
        try:
            proc = subprocess.run(
                self.command(brief),
                cwd=workdir,
                stdin=subprocess.DEVNULL,
                env=_safe_env(),
                capture_output=True,
                text=True,
                timeout=cap_s,
            )
        except subprocess.TimeoutExpired as exc:
            return Result(
                outcome="TIMEOUT",
                exit_code=-1,
                stdout=_text(exc.stdout),
                stderr=_text(exc.stderr),
                wall_s=time.monotonic() - started,
            )
        except FileNotFoundError as exc:
            return Result(
                outcome="STARTUP",
                exit_code=-1,
                stderr=str(exc),
                wall_s=time.monotonic() - started,
            )
        return Result(
            outcome=self.classify(proc.returncode, proc.stdout, proc.stderr),
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            wall_s=time.monotonic() - started,
        )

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
