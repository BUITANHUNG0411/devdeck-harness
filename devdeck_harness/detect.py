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
