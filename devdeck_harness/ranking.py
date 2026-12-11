"""Rank detected CLIs' models into suggested harness roles (T19 item 4).

Pure functions over the shipped ``models.toml``: the only I/O is reading
that file. A model is eligible only when its CLI was detected and is
logged in (``logged_in`` may be None for CLIs needing no probe, e.g. ollama;
those are available). Lower ``rank`` is stronger.

Journal history (``journal_stats`` {model: {pass, fail[, <other>]}}) demotes
a coder by 1 position per net *implementation* failure (fail - pass) in
``coder_order``: later means tried later, so a failing coder loses priority.
Failures recorded under other keys (quota, network, auth, rate_limit,
outage, timeout, ...) are not implementation failures and never change
priority. The static ``rank`` (lower = stronger) is unaffected by history
for planner/reviewer/supervisor selection beyond that same demotion of
the effective rank used to sort.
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
    # Only "fail"/"pass" buckets are implementation outcomes; quota,
    # network and provider buckets (quota/network/auth/... keys) are
    # deliberately ignored so they never demote coding ability.
    # shortcut: 1 net impl fail = 1 rank point; upgrade to a pass-rate
    # weight when journal history is large enough to be meaningful.
    return max(1, rank + max(0, s.get("fail", 0) - s.get("pass", 0)))


def _available_clis(detected_clis, authorized_clis=None):
    """CLIs that may be auto-recommended (T11: verified auth only).

    A dict entry counts when ``logged_in`` is True. ``logged_in is
    None`` means *unknown* authentication (e.g. agy, whose probe is
    absent): detection does not prove login, so such a CLI is shown in
    the inventory but never auto-recommended unless the owner named it
    in ``authorized_clis`` (``--allow-unverified-clis`` / interactive
    confirmation). Plain string names count as available, preserving
    the pre-existing contract for hand-built inputs.
    """
    authorized = set(authorized_clis or ())
    names = set()
    for cli in detected_clis or ():
        if isinstance(cli, dict) and cli.get("name"):
            if cli.get("logged_in") is True or cli["name"] in authorized:
                names.add(cli["name"])
        elif isinstance(cli, str) and cli:
            names.add(cli)
    return names


def match_discovered(discovered_models, catalog=None, detected_clis=None,
                     authorized_clis=None):
    """Match discovered models against the static catalog.

    ``discovered_models`` is a list of {"cli", "model"} dicts (see
    ``detect.discover_models``). Returns::

        {"known": [<catalog entry copies augmented with "discovered": True>],
         "unknown": [{"cli", "model"}, ...]}

    Known entries keep their full catalog metadata (rank, role_fit, ...).
    Unknown entries carry only cli+model: no invented rank, role_fit,
    capability or cost metadata. A discovered model whose CLI is not an
    available detected CLI is ignored entirely (not known, not unknown);
    pass ``authorized_clis`` for explicitly authorized unknown-auth CLIs.
    """
    if not discovered_models:
        return {"known": [], "unknown": []}
    available = (_available_clis(detected_clis, authorized_clis)
                 if detected_clis is not None else None)
    catalog = list(catalog if catalog is not None else load_models())
    by_key = {}
    for entry in catalog:
        by_key.setdefault((entry.get("cli"), entry.get("model")), entry)

    seen = set()
    known = []
    known_keys = set()
    unknown = []
    for item in discovered_models:
        if not isinstance(item, dict):
            continue
        cli = item.get("cli")
        model = item.get("model")
        if not cli or not model:
            continue
        if available is not None and cli not in available:
            continue
        key = (cli, model)
        if key in seen:
            continue
        seen.add(key)
        entry = by_key.get(key)
        if entry is not None:
            if key not in known_keys:
                known_keys.add(key)
                known.append({**entry, "discovered": True})
        else:
            unknown.append({"cli": cli, "model": model})
    return {"known": known, "unknown": unknown}


def rank_models(
    detected_clis,
    journal_stats=None,
    models=None,
    allowed_coder_clis=None,
    discovered_models=None,
    authorized_clis=None,
):
    """Return {planner, reviewer, supervisor, coder_order[, unknown_models]}.

    planner/reviewer/supervisor = strongest available model with matching
    role_fit (supervisor = strongest overall); None when nothing fits.
    coder_order = coder-fit models cheapest first (weakest static rank
    first, as before). Implementation failures demote a coder later in
    that list (tried later = lower priority), never earlier; quota,
    network and provider failures do not move it at all.

    When ``discovered_models`` ({"cli", "model"} dicts from
    ``detect.discover_models``) is given, the result also carries
    ``unknown_models``: discovered models with no catalog entry, exposed
    as {"cli", "model"} dicts only. Unknown models are never auto-selected
    for any role. Known discovered models add nothing beyond the catalog
    entry they matched (no duplicate selection). Successful OpenCode
    discovery filters the catalog: OpenCode catalog entries absent from
    the discovered list are excluded from automatic recommendations (and
    reported in ``unavailable_models``); other CLIs keep catalog
    eligibility on detection alone.
    When ``allowed_coder_clis`` is a non-empty list, coder_order keeps only
    models whose ``cli`` is in it (planner/reviewer/supervisor unchanged);
    None or empty means no restriction.

    ``authorized_clis`` names detected CLIs with unknown authentication
    the owner explicitly authorized for recommendation (T11). Without
    it, only verified-login CLIs are recommended.
    """
    available = _available_clis(detected_clis, authorized_clis)
    catalog = models if models is not None else load_models()
    # Successful OpenCode discovery means OpenCode already answered:
    # its catalog models missing from the list are unavailable and must
    # not be auto-recommended (reported in unavailable_models). Other
    # CLIs have no discovery and keep detection-based eligibility.
    opencode_discovered = {
        item["model"]
        for item in discovered_models or ()
        if isinstance(item, dict) and item.get("cli") == "opencode" and item.get("model")
    }
    catalog = list(catalog)
    entries = [
        e
        for e in catalog
        if e.get("cli") in available
        and not (
            e.get("cli") == "opencode"
            and opencode_discovered
            and e.get("model") not in opencode_discovered
        )
    ]
    unavailable = [
        {"cli": "opencode", "model": e.get("model")}
        for e in catalog
        if e.get("cli") in available
        and e.get("cli") == "opencode"
        and opencode_discovered
        and e.get("model") not in opencode_discovered
    ]
    scored = sorted(entries, key=lambda e: (_effective_rank(e, journal_stats), e["model"]))
    # Runnable-only recommendations (T11 B2): planner/supervisor are
    # configuration-only today (no execution consumer), and the reviewer
    # executes ONLY through the claude binary (haiku/sonnet/opus aliases).
    # A model of another CLI (e.g. gemini-2.5-pro) must never be handed
    # to claude --model: it is reported as config-only/unavailable
    # instead of recommended as runnable. Planner/supervisor keep their
    # strongest-available suggestion as configuration-only picks, but
    # the reviewer recommendation is runnable-only.
    _RUNNABLE_REVIEWER = {"haiku", "sonnet", "opus"}

    def strongest_runnable_reviewer():
        for e in scored:
            if (
                (e.get("role_fit") or {}).get("reviewer")
                and e.get("model") in _RUNNABLE_REVIEWER
                and e.get("cli") == "claude"
            ):
                return e["model"]
        return None

    def strongest(role):
        for e in scored:
            if (e.get("role_fit") or {}).get(role):
                return e["model"]
        return None

    allow = set(allowed_coder_clis) if allowed_coder_clis else None
    # Base order: cheapest first (weakest static rank first), unchanged.
    base_entries = [
        e
        for e in sorted(entries, key=lambda e: (-e["rank"], e["model"]))
        if (e.get("role_fit") or {}).get("coder")
        and (allow is None or e.get("cli") in allow)
    ]
    # Implementation failures demote: shift a failing coder later by one
    # slot per net failure (later in coder_order = lower priority).
    # Quota/network/provider buckets never enter _effective_rank and
    # never move a coder. Python's sort is stable, so equal keys keep
    # their relative order.
    def _coder_sort_key(index_entry):
        index, e = index_entry
        demotion = _effective_rank(e, journal_stats) - e["rank"]
        return index + demotion

    coder_order = [
        e["model"]
        for _i, e in sorted(
            enumerate(base_entries), key=_coder_sort_key
        )
    ]
    result = {
        "planner": strongest("planner"),
        "reviewer": strongest_runnable_reviewer(),
        "supervisor": scored[0]["model"] if scored else None,
        "coder_order": coder_order,
    }
    # Models that fit a brain role but cannot run through the reviewer
    # channel (config-only today): reported, never silently recommended
    # as runnable. Cost is never inferred from rank alone.
    result["config_only_models"] = [
        {"cli": e.get("cli"), "model": e.get("model")}
        for e in scored
        if e.get("model") not in _RUNNABLE_REVIEWER
        and any((e.get("role_fit") or {}).get(r)
                for r in ("planner", "reviewer", "supervisor"))
    ]
    if discovered_models is not None:
        result["unknown_models"] = match_discovered(
            discovered_models, catalog=catalog, detected_clis=detected_clis,
            authorized_clis=authorized_clis,
        )["unknown"]
        if opencode_discovered:
            result["unavailable_models"] = unavailable
    return result
