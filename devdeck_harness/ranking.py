"""Rank detected CLIs' models into suggested harness roles (T19 item 4).

Pure functions over the shipped ``models.toml``: the only I/O is reading
that file. A model is eligible only when its CLI was detected and is
logged in (``logged_in`` may be None for CLIs needing no probe, e.g. ollama;
those are available). Lower ``rank`` is stronger. ``journal_stats``
{model: {pass, fail}} demotes a model by 1 rank point per net failure
(fail - pass), but never below its static rank 1 floor.
"""

import tomllib
from pathlib import Path

_ROLES = ("planner", "reviewer", "coder")
_MODELS_PATH = Path(__file__).parent / "models.toml"


def load_models(path=None):
    """Return the models table from models.toml as a list of dicts."""
    with open(path or _MODELS_PATH, "rb") as f:
        return tomllib.load(f)["models"]


def _effective_rank(entry, stats):
    rank = entry["rank"]
    if not stats:
        return rank
    s = stats.get(entry["model"]) or {}
    # shortcut: 1 net fail = 1 rank point; upgrade to a pass-rate weight when
    # journal history is large enough to be meaningful.
    return max(1, rank + max(0, s.get("fail", 0) - s.get("pass", 0)))


def _available_clis(detected_clis):
    names = set()
    for cli in detected_clis or ():
        if isinstance(cli, dict) and cli.get("name") and cli.get("logged_in") is not False:
            names.add(cli["name"])
        elif isinstance(cli, str) and cli:
            names.add(cli)
    return names


def rank_models(detected_clis, journal_stats=None, models=None, allowed_coder_clis=None):
    """Return {planner, reviewer, supervisor, coder_order} for the CLIs found.

    planner/reviewer/supervisor = strongest available model with matching
    role_fit (supervisor = strongest overall); None when nothing fits.
    coder_order = coder-fit models cheapest first (weakest rank first).
    When ``allowed_coder_clis`` is a non-empty list, coder_order keeps only
    models whose ``cli`` is in it (planner/reviewer/supervisor unchanged);
    None or empty means no restriction.
    """
    available = _available_clis(detected_clis)
    entries = [
        e
        for e in (models if models is not None else load_models())
        if e.get("cli") in available
    ]
    scored = sorted(entries, key=lambda e: (_effective_rank(e, journal_stats), e["model"]))

    def strongest(role):
        for e in scored:
            if (e.get("role_fit") or {}).get(role):
                return e["model"]
        return None

    allow = set(allowed_coder_clis) if allowed_coder_clis else None
    return {
        "planner": strongest("planner"),
        "reviewer": strongest("reviewer"),
        "supervisor": scored[0]["model"] if scored else None,
        "coder_order": [
            e["model"]
            for e in reversed(scored)
            if (e.get("role_fit") or {}).get("coder")
            and (allow is None or e.get("cli") in allow)
        ],
    }
