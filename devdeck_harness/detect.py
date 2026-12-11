"""Best-effort detection of installed AI CLIs and their login state (T19).

Only metadata is inspected: whether a known config file exists (stat only,
contents are never read) or a harmless auth-status probe whose output is
captured and discarded. Anything unknown is reported as None.
"""

import shutil
import subprocess
from pathlib import Path

# name -> (config files relative to the home dir, auth probe argv or None)
_SPECS = {
    "claude": ((".claude/.credentials.json", ".claude.json"), ("auth", "status")),
    "codex": ((".codex/auth.json",), ("login", "status")),
    "opencode": ((".local/share/opencode/auth.json",), None),
    "gemini": ((".gemini/oauth_creds.json",), None),
    "agy": ((), None),
    "kimi": ((".kimi/config.toml",), None),
    "aider": ((".aider.conf.yml",), None),
    # Ollama needs no login; the probe only confirms the binary runs.
    "ollama": ((), ("--version",)),
}


MODEL_DISCOVERY_TIMEOUT = 10
# CLI -> argv suffix whose stdout lists model IDs, one per line.
_MODEL_COMMANDS = {
    "opencode": ("models",),
}

def _valid_model_id(text):
    # Non-space, must contain '/', each '/'-separated part non-empty.
    # e.g. "opencode/deepseek-v4.1-flash-free", "beeknoee/meta/muse-ember-1.1:free".
    return (
        isinstance(text, str)
        and "/" in text
        and not any(ch.isspace() for ch in text)
        and all(part for part in text.split("/"))
    )


def discover_models(cli_name, path=None, timeout=MODEL_DISCOVERY_TIMEOUT):
    """Return [{"cli": cli_name, "model": <id>}, ...] found via the CLI.

    Only CLIs in _MODEL_COMMANDS are supported; anything else returns [].
    A missing binary, timeout, non-zero exit or malformed output yields []
    (never raises). Full IDs are preserved from stdout; duplicates removed.
    """
    argv_suffix = _MODEL_COMMANDS.get(cli_name)
    if argv_suffix is None:
        return []
    if path is None:
        path = shutil.which(cli_name)
        if path is None:
            return []
    try:
        done = subprocess.run(
            [path, *argv_suffix],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    if done.returncode != 0:
        return []
    seen = set()
    discovered = []
    for line in (done.stdout or "").splitlines():
        model_id = line.strip()
        if not _valid_model_id(model_id) or model_id in seen:
            continue
        seen.add(model_id)
        discovered.append({"cli": cli_name, "model": model_id})
    return discovered


def detect_clis() -> list[dict]:
    """Return one {name, path, logged_in} dict per CLI found on PATH."""
    found = []
    for name, (configs, probe) in _SPECS.items():
        path = shutil.which(name)
        if path is None:
            continue
        found.append(
            {
                "name": name,
                "path": str(path),
                "logged_in": _logged_in(str(path), configs, probe),
            }
        )
    return found


def _logged_in(path, configs, probe):
    if configs:
        try:
            home = Path.home()
        except RuntimeError:
            home = None
        if home is not None and any((home / rel).exists() for rel in configs):
            return True
        if probe is None:
            return False
    if probe is None:
        return None
    try:
        done = subprocess.run(
            [path, *probe],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return done.returncode == 0
