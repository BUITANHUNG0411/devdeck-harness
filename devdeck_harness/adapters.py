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


# Effort the installed claude binary documents for its current aliases
# (opus/sonnet/haiku -> newest model, all five levels; see models.toml).
# Any other exact Claude model id has no verified claim and is rejected
# before inference instead of guessing a flag/value.
CLAUDE_EFFORTS = frozenset(("low", "medium", "high", "xhigh", "max"))
_CLAUDE_MODELS = frozenset(("haiku", "sonnet", "opus"))


class _CliAdapter(Adapter):
    binary = ""
    sandbox_flags = ()
    model = None
    effort = None

    def __init__(self, which=None):
        self._which = which or shutil.which

    def validate_effort(self):
        """Raise ValueError when the configured effort is not supported
        for this exact model + CLI. Checked before any inference; None
        (legacy default) always passes and changes nothing. Subclasses
        with no verified effort claim reject any configured effort."""
        if getattr(self, "effort", None) is not None:
            raise ValueError(
                f"unsupported effort {self.effort!r} for adapter {self.name!r}"
            )

    def available(self) -> bool:
        return self._which(self.binary) is not None

    def command(self, brief):
        raise NotImplementedError

    def run(self, brief, workdir, cap_s):
        self.validate_effort()
        argv = _sandbox_command(
            self.command(brief), workdir, cap_s, sandbox_flags=self.sandbox_flags
        )
        return _run_process(argv, workdir, cap_s, self.name)

    def classify(self, exit_code, stdout, stderr):
        return classify(self.name, exit_code, stdout, stderr, False)


class ClaudeHaikuAdapter(_CliAdapter):
    name = "claude-haiku"
    binary = "claude"
    # class-level defaults; instances may be rebound by the runner to any
    # explicitly selected supported Claude alias (haiku/sonnet/opus).
    model = "haiku"
    effort = None
    sandbox_flags = ("--claude-auth",)

    def __init__(self, model=None, effort=None, which=None):
        super().__init__(which=which)
        if model is not None:
            if model not in _CLAUDE_MODELS:
                raise ValueError(f"unsupported Claude coder model {model!r}")
            self.model = model
        self.effort = effort

    def validate_effort(self):
        if self.effort is None:
            return
        if self.model not in _CLAUDE_MODELS or self.effort not in CLAUDE_EFFORTS:
            raise ValueError(
                f"unsupported effort {self.effort!r} for model {self.model!r}"
            )

    def command(self, brief):
        self.validate_effort()
        argv = [
            self.binary,
            "-p",
            brief,
            "--model",
            self.model,
            "--permission-mode",
            "acceptEdits",
            "--tools",
            "Read,Edit,Write,Glob,Grep",
            "--strict-mcp-config",
            "--setting-sources",
            "user",
        ]
        if self.effort:
            argv += ["--effort", self.effort]
        return argv


# OpenCode effort is the model --variant. Which variants a model accepts
# is verified per exact model id (opencode models --verbose); unknown
# models have no verified claim and an explicit effort is rejected.
_OPENCODE_VARIANTS = {
    "opencode/deepseek-v4.1-flash-free": frozenset(("low", "high", "max")),
    "opencode/muse-ember-1.1-free": frozenset(
        ("minimal", "low", "medium", "high", "xhigh", "max")
    ),
    "opencode/hy4-flash-free": frozenset(("none", "high")),
    "opencode/subq-savant-1.4-free": frozenset(("low", "high", "max")),
    "opencode/nemotron-3.5-super-vl-free": frozenset(
        ("none", "minimal", "low", "medium", "high", "xhigh")
    ),
    "opencode/seaglass-alpha-free": frozenset(
        ("minimal", "low", "medium", "high", "xhigh", "max")
    ),
    "opencode/tidepool-alpha-free": frozenset(
        ("minimal", "low", "medium", "high", "xhigh", "max")
    ),
}


class OpenCodeFreeAdapter(_CliAdapter):
    name = "opencode-free"
    binary = "opencode"
    effort = None

    def __init__(
        self,
        model="opencode/deepseek-v4.1-flash-free",
        effort=None,
        which=None,
    ):
        super().__init__(which=which)
        self.model = model
        self.effort = effort

    def validate_effort(self):
        if self.effort is None:
            return
        variants = _OPENCODE_VARIANTS.get(self.model)
        if variants is None or self.effort not in variants:
            raise ValueError(
                f"unsupported effort {self.effort!r} for model {self.model!r}"
            )

    def command(self, brief):
        self.validate_effort()
        argv = [
            self.binary,
            "run",
            "--auto",
            "-m",
            self.model,
            brief,
        ]
        if self.effort:
            argv += ["--variant", self.effort]
        return argv


class AgyAdapter(_CliAdapter):
    name = "agy"
    binary = "agy"
    effort = None

    def validate_effort(self):
        # `agy --help` lists --effort, but the runner's model "agy" encodes
        # no verified level: reject an explicit effort before inference
        # rather than inventing a flag/value.
        if self.effort is not None:
            raise ValueError(
                f"unsupported effort {self.effort!r} for model 'agy'"
            )

    def command(self, brief):
        self.validate_effort()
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
