import hashlib
import tomllib
from pathlib import Path

from .chain import DEFAULT_CHAINS, PROVIDERS, SIZES


class ConfigError(ValueError):
    pass


def _check_project_name(name):
    """Reject names unsafe as any state path/systemd component (F-09).

    The state directory no longer embeds the name (fingerprint-only), but
    the name is still a display identity (systemd unit suffixes, env files,
    logs). A traversal/absolute/separator name must fail closed at load
    time, not only in the wizard: load_harness is the one boundary every
    command passes through.
    """
    stripped = name.strip()
    if not stripped or stripped != name or name in (".", ".."):
        raise ConfigError(f"project.name: invalid project name {name!r}")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in name):
        raise ConfigError(f"project.name: {name!r} contains control characters")
    if "/" in name or "\\" in name:
        raise ConfigError(
            f"project.name: {name!r} must not contain a path separator"
        )
    if name.startswith("/") or name.startswith("."):
        raise ConfigError(f"project.name: {name!r} must not be an absolute path")


def validate_project_name(name):
    """Public wrapper: raise ConfigError for an unsafe project name."""
    if not isinstance(name, str):
        raise ConfigError("project.name: must be a string")
    _check_project_name(name)
    return name


ROLE_KEYS = ("planner", "reviewer", "supervisor")

# Safe defaults when [roles] is absent: the reviewer keeps its pre-existing
# model (review.REVIEW_MODEL); planner/supervisor have no runner consumer yet,
# so they stay None instead of inventing a model.
DEFAULT_ROLES = {"planner": None, "reviewer": "sonnet", "supervisor": None}

# T19: an effort value is an optional per-role / per-coder-model request, never
# a hardcoded owner preference. Absent [effort] = None everywhere (legacy
# commands unchanged); a present effort is validated against the known
# supported levels here and against the exact model later, before inference.
VALID_EFFORTS = frozenset(("low", "medium", "high", "xhigh", "max", "minimal", "none"))


def _check_effort(field, value):
    if value is None:
        return None
    if not isinstance(value, str) or value not in VALID_EFFORTS:
        raise ConfigError(
            f"{field}: effort must be one of {sorted(VALID_EFFORTS)}"
        )
    return value


def _load_efforts(data):
    """[effort] role overrides: {planner, reviewer, supervisor} -> effort|None."""
    raw = data.get("effort")
    if raw is None:
        return {key: None for key in ROLE_KEYS}
    if not isinstance(raw, dict):
        raise ConfigError("effort: must be a table")
    efforts = {key: None for key in ROLE_KEYS}
    for key, value in raw.items():
        field = f"effort.{key}"
        if key not in ROLE_KEYS:
            raise ConfigError(f"{field}: unknown role")
        efforts[key] = _check_effort(field, value)
    return efforts


def _load_coder_efforts(chain):
    """[coder_chain].models: one optional effort per coder model (MVP).

    Shape: ``models = { "<model id>" = "high", ... }`` — a table mapping the
    exact coder_order/approved model name to a single effort level. Absent
    = {} (every coder runs its legacy default). Unknown keys are fine: the
    map is keyed by model name, validated per entry.
    """
    if chain is None or "models" not in chain:
        return {}
    raw = chain["models"]
    if not isinstance(raw, dict):
        raise ConfigError("coder_chain.models: must be a table of model -> effort")
    efforts = {}
    for model, value in raw.items():
        if not isinstance(model, str) or not model:
            raise ConfigError("coder_chain.models: model names must be non-empty")
        efforts[model] = _check_effort(f"coder_chain.models.{model}", value)
    return efforts


def _load_roles(data):
    raw = data.get("roles")
    if raw is None:
        return dict(DEFAULT_ROLES)
    if not isinstance(raw, dict):
        raise ConfigError("roles: must be a table")
    roles = dict(DEFAULT_ROLES)
    for key, value in raw.items():
        field = f"roles.{key}"
        if key not in ROLE_KEYS:
            raise ConfigError(f"{field}: unknown role")
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{field}: must be a non-empty model name")
        roles[key] = value
    return roles


def parse_allow_clis(chain):
    """[coder_chain].allow_clis as a list, or None when absent/empty.

    Any other shape raises ConfigError so invalid configuration fails
    closed at load time instead of being silently widened downstream.
    An empty allowlist means unrestricted (documented semantics).
    """
    if chain is None or "allow_clis" not in chain:
        return None
    value = chain["allow_clis"]
    if not isinstance(value, list):
        raise ConfigError("coder_chain.allow_clis: must be a list of CLI names")
    if not value:
        return None
    if not all(isinstance(x, str) and x for x in value):
        raise ConfigError("coder_chain.allow_clis: must be a list of CLI names")
    return list(value)


def parse_approved_models(chain):
    """[coder_chain].approved_models: owner-approved discovered models.

    Each entry is {"cli": <cli binary>, "model": <full model id>}; the CLI
    identity is stored explicitly so the runner never guesses it from the
    model name. Returns [] when absent; ConfigError on malformed entries.
    """
    if chain is None or "approved_models" not in chain:
        return []
    value = chain["approved_models"]
    if not isinstance(value, list):
        raise ConfigError(
            "coder_chain.approved_models: must be a list of {cli, model} tables"
        )
    approved, seen = [], set()
    for index, entry in enumerate(value):
        field = f"coder_chain.approved_models[{index}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{field}: must be a table with cli and model")
        unknown = sorted(set(entry) - {"cli", "model"})
        if unknown:
            raise ConfigError(f"{field}: unknown keys {unknown}")
        cli, model = entry.get("cli"), entry.get("model")
        if (
            not isinstance(cli, str)
            or not cli
            or not isinstance(model, str)
            or not model
        ):
            raise ConfigError(f"{field}: cli and model must be non-empty strings")
        if (cli, model) not in seen:
            seen.add((cli, model))
            approved.append({"cli": cli, "model": model})
    return approved


def _load_review(data):
    """[review] table: explicit authorisation for sensitive escalation.

    Sensitive changes escalate the reviewer to opus, which costs more;
    that authorisation is a project decision and must be stated
    explicitly in this project's harness.toml. Absent = False (no
    authorisation): the runner pauses on a sensitive change instead of
    silently switching models. Never inferred from an owner preference.
    """
    raw = data.get("review")
    if raw is None:
        return {"allow_sensitive_escalation": False}
    if not isinstance(raw, dict):
        raise ConfigError("review: must be a table")
    for key in raw:
        if key != "allow_sensitive_escalation":
            raise ConfigError(f"review.{key}: unknown key")
    value = raw.get("allow_sensitive_escalation", False)
    if not isinstance(value, bool):
        raise ConfigError(
            "review.allow_sensitive_escalation: must be true or false"
        )
    return {"allow_sensitive_escalation": value}


def _load_coder_chain(data):
    raw = data.get("coder_chain")
    if raw is None:
        return None, None, [], {}
    if not isinstance(raw, dict):
        raise ConfigError("coder_chain: must be a table")
    order = None
    if "coder_order" in raw:
        value = raw["coder_order"]
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(m, str) and m for m in value)
        ):
            raise ConfigError(
                "coder_chain.coder_order: must be a non-empty list of model names"
            )
        order = list(value)
    return (
        order,
        parse_allow_clis(raw),
        parse_approved_models(raw),
        _load_coder_efforts(raw),
    )


def _load_chain(data):
    raw = data.get("chain")
    chain = {size: list(DEFAULT_CHAINS[size]) for size in SIZES}
    if raw is None:
        return chain
    if not isinstance(raw, dict):
        raise ConfigError("chain: must be a table")
    for size, providers in raw.items():
        field = f"chain.{size}"
        if size not in SIZES:
            raise ConfigError(f"{field}: unknown task size")
        if (
            not isinstance(providers, list)
            or not providers
            or not all(isinstance(p, str) for p in providers)
        ):
            raise ConfigError(
                f"{field}: must be a non-empty list of provider names"
            )
        for provider in providers:
            if provider not in PROVIDERS:
                raise ConfigError(f"{field}: unknown provider '{provider}'")
        chain[size] = providers
    return chain


def load_harness(path):
    with open(path, "rb") as f:
        data = tomllib.load(f)

    project = data.get("project")
    if not isinstance(project, dict) or not isinstance(project.get("name"), str):
        raise ConfigError("project: missing or invalid name")
    _check_project_name(project["name"])

    gates = data.get("gates")
    if not isinstance(gates, dict) or not gates:
        raise ConfigError("gates: at least one gate set is required")

    result = {}
    for name, gate in gates.items():
        if not isinstance(gate, dict):
            raise ConfigError(f"gates.{name}: must be a table")
        commands = gate.get("commands")
        if (
            not isinstance(commands, list)
            or not commands
            or not all(isinstance(c, str) for c in commands)
        ):
            raise ConfigError(
                f"gates.{name}: commands: must be a non-empty list of strings"
            )
        cap = gate.get("cap_minutes", 30)
        if not isinstance(cap, int) or isinstance(cap, bool):
            raise ConfigError(f"gates.{name}: cap_minutes: must be an integer")
        result[name] = {"commands": commands, "cap_minutes": cap}

    disk_raw = data.get("disk", {})
    if not isinstance(disk_raw, dict):
        raise ConfigError("disk: must be a table")
    disk = {"clean_gb": 10, "stop_gb": 3}
    for key in ("clean_gb", "stop_gb"):
        if key not in disk_raw:
            continue
        value = disk_raw[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"disk.{key}: must be a number")
        disk[key] = value
    if disk["stop_gb"] > disk["clean_gb"]:
        raise ConfigError("disk.stop_gb: must be <= disk.clean_gb")

    coder_order, allow_clis, approved_models, coder_efforts = _load_coder_chain(
        data
    )
    return {
        "project": project,
        "gates": result,
        "chain": _load_chain(data),
        "disk": disk,
        "roles": _load_roles(data),
        "effort": _load_efforts(data),
        "coder_order": coder_order,
        "allow_clis": allow_clis,
        "approved_models": approved_models,
        "coder_effort": coder_efforts,
        "review": _load_review(data),
    }


def _check_path(tid, field, value, repo_root):
    if not isinstance(value, str) or not value:
        raise ConfigError(f"task {tid}: {field}: must be a relative path")
    p = Path(value)
    if p.is_absolute() or ".." in p.parts:
        raise ConfigError(
            f"task {tid}: {field}: path '{value}' is outside the repository"
        )
    if not (repo_root / p).resolve().is_relative_to(repo_root):
        raise ConfigError(
            f"task {tid}: {field}: path '{value}' is outside the repository"
        )


def load_plan(path, harness, repo_root):
    with open(path, "rb") as f:
        data = tomllib.load(f)

    raw_tasks = data.get("task")
    if not isinstance(raw_tasks, list):
        raise ConfigError("plan: missing [[task]]")

    repo_root = Path(repo_root).resolve()
    known_gates = set(harness["gates"])
    plan = {}

    for raw in raw_tasks:
        if not isinstance(raw, dict):
            raise ConfigError("task: must be a table")
        tid = raw.get("id")
        if not isinstance(tid, str) or not tid:
            raise ConfigError("task: id: missing or invalid")
        if tid in plan:
            raise ConfigError(f"task {tid}: id: duplicate task id")

        title = raw.get("title")
        if not isinstance(title, str) or not title:
            raise ConfigError(f"task {tid}: title: missing or invalid")

        deps = raw.get("deps", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            raise ConfigError(f"task {tid}: deps: must be a list of task ids")

        scope = raw.get("scope")
        if (
            not isinstance(scope, list)
            or not scope
            or not all(isinstance(s, str) and s for s in scope)
        ):
            raise ConfigError(
                f"task {tid}: scope: must be a non-empty list of paths"
            )
        for entry in scope:
            _check_path(tid, "scope", entry, repo_root)

        gates = raw.get("gates")
        if (
            not isinstance(gates, list)
            or not gates
            or not all(isinstance(g, str) for g in gates)
        ):
            raise ConfigError(
                f"task {tid}: gates: must be a non-empty list of gate set names"
            )
        for gate in gates:
            if gate not in known_gates:
                raise ConfigError(f"task {tid}: gates: unknown gate set '{gate}'")

        size = raw.get("size")
        if size not in ("small", "medium", "large"):
            raise ConfigError(f"task {tid}: size: invalid size '{size}'")

        acceptance = raw.get("acceptance")
        _check_path(tid, "acceptance", acceptance, repo_root)

        plan[tid] = {
            "id": tid,
            "title": title,
            "deps": deps,
            "scope": scope,
            "gates": gates,
            "size": size,
            "acceptance": acceptance,
        }

    color = {tid: 0 for tid in plan}

    def visit(tid):
        color[tid] = 1
        for dep in plan[tid]["deps"]:
            if dep not in plan:
                raise ConfigError(f"task {tid}: deps: unknown task '{dep}'")
            if color[dep] == 1:
                raise ConfigError(f"task {tid}: deps: dependency cycle detected")
            if color[dep] == 0:
                visit(dep)
        color[tid] = 2

    for tid in plan:
        if color[tid] == 0:
            visit(tid)

    return plan


def plan_digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _toml_string(value):
    """Render a str as a TOML basic string."""
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _coder_models_line(coder_effort):
    """``models = {...}`` line for [coder_chain], or None when empty."""
    if not coder_effort:
        return None
    pairs = ", ".join(
        f"{_toml_string(model)} = {_toml_string(value)}"
        for model, value in sorted(coder_effort.items())
        if value is not None
    )
    return f"models = {{{pairs}}}" if pairs else None


def _effort_lines(effort):
    """[effort] role lines (empty when no role effort is set)."""
    role_lines = [
        f"{key} = {_toml_string(effort[key])}"
        for key in ("planner", "reviewer", "supervisor")
        if effort and effort.get(key) is not None
    ]
    return ["[effort]", *role_lines, ""] if role_lines else []


def render_roles_toml(
    roles, coder_chain, approved_models=None, effort=None, coder_effort=None,
    allow_clis=None, review=None,
):
    """Render the [roles] + [coder_chain] tables for harness.toml.

    ``roles`` maps planner/reviewer/supervisor to a model name or None
    (None keys are omitted); ``coder_chain`` is a list of model names.
    ``approved_models`` is a list of {"cli", "model"} dicts persisted as
    [[coder_chain.approved_models]] tables with the explicit CLI identity;
    omitted when empty. ``effort`` maps roles to an optional effort level;
    ``coder_effort`` maps one exact coder model to its single effort level.
    """
    lines = ["[roles]"]
    for key in ("planner", "reviewer", "supervisor"):
        value = roles.get(key)
        if value is not None:
            lines.append(f"{key} = {_toml_string(value)}")
    lines.append("")
    lines += _effort_lines(effort)
    lines.append("[coder_chain]")
    order = ", ".join(_toml_string(m) for m in coder_chain)
    lines.append(f"coder_order = [{order}]")
    if allow_clis:
        allowed = ", ".join(_toml_string(v) for v in allow_clis)
        lines.append(f"allow_clis = [{allowed}]")
    models_line = _coder_models_line(coder_effort)
    if models_line:
        lines.append(models_line)
    if review is not None:
        value = "true" if review.get("allow_sensitive_escalation") else "false"
        lines.append("")
        lines.append("[review]")
        lines.append(f"allow_sensitive_escalation = {value}")
    for entry in approved_models or ():
        lines.append("")
        lines.append("[[coder_chain.approved_models]]")
        lines.append(f"cli = {_toml_string(entry['cli'])}")
        lines.append(f"model = {_toml_string(entry['model'])}")
    return "\n".join(lines) + "\n"


def _strip_tables(text, names):
    """Drop existing [name] sections (and their keys) from TOML text."""
    kept, skipping = [], False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]") and not stripped.startswith("[["):
            skipping = stripped[1:-1].strip() in names
            if skipping:
                continue
        if not skipping:
            kept.append(line)
    return "\n".join(kept).rstrip("\n")


def _extract_chain_extras(text):
    """Existing [coder_chain] allow_clis line + approved_models, or (None, [])."""
    if not text:
        return None, []
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None, []
    chain = data.get("coder_chain")
    if not isinstance(chain, dict):
        return None, []
    allow_line = None
    allow = chain.get("allow_clis")
    if isinstance(allow, list) and allow:
        values = [x for x in allow if isinstance(x, str) and x]
        if values:
            rendered = ", ".join(_toml_string(v) for v in values)
            allow_line = f"allow_clis = [{rendered}]"
    approved = []
    raw = chain.get("approved_models")
    if isinstance(raw, list):
        try:
            approved = parse_approved_models(chain)
        except ConfigError:
            approved = []
    return allow_line, approved


def _extract_efforts(text):
    """Existing ([effort] role map, coder model map) from TOML text.

    Invalid shapes are ignored here (load_harness fails closed on real
    harness files); setup preservation must never crash on a malformed
    existing file, it just keeps nothing extra.
    """
    if not text:
        return {key: None for key in ROLE_KEYS}, {}
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {key: None for key in ROLE_KEYS}, {}
    try:
        role_effort = _load_efforts(data)
    except ConfigError:
        role_effort = {key: None for key in ROLE_KEYS}
    try:
        coder_effort = _load_coder_efforts(data.get("coder_chain"))
    except ConfigError:
        coder_effort = {}
    return role_effort, coder_effort


def merge_roles_toml(
    existing_text,
    roles,
    coder_chain,
    approved_models=None,
    effort=None,
    coder_effort=None,
    allow_clis=None,
    review=None,
):
    """Return TOML text with [roles]/[coder_chain] replaced, rest untouched.

    An existing [coder_chain].allow_clis survives: only coder_order is
    replaced; allow_clis is re-rendered into the new [coder_chain] block.
    Approved models survive too: the new argument list is appended after
    any previously stored approvals, de-duplicated by (cli, model).
    Effort survives too: an explicit argument wins per key, otherwise the
    stored [effort]/[coder_chain].models values are kept across reruns.
    """
    allow_line, existing_approved = _extract_chain_extras(existing_text or "")
    existing_allow = None
    if allow_line:
        try:
            existing_allow = tomllib.loads(allow_line).get("allow_clis")
        except Exception:
            existing_allow = None
    effective_allow = allow_clis if allow_clis is not None else existing_allow
    stored_review = _extract_review(existing_text or "")
    effective_review = dict(stored_review)
    if review is not None:
        effective_review.update(review)
    merged_approved = list(existing_approved)
    seen = {(e["cli"], e["model"]) for e in merged_approved}
    for entry in approved_models or ():
        key = (entry["cli"], entry["model"])
        if key not in seen:
            seen.add(key)
            merged_approved.append({"cli": entry["cli"], "model": entry["model"]})
    stored_effort, stored_coder_effort = _extract_efforts(existing_text or "")
    merged_effort = dict(stored_effort)
    for key, value in (effort or {}).items():
        if value is not None:
            merged_effort[key] = value
    merged_coder_effort = dict(stored_coder_effort)
    for model, value in (coder_effort or {}).items():
        if value is not None:
            merged_coder_effort[model] = value
    base = _strip_tables(
        existing_text or "",
        ("roles", "coder_chain", "effort", "review"),
    )
    # Render the review authorisation only when it was stored or
    # explicitly given; a fresh file without any [review] keeps the
    # fail-closed default (absent = not authorised) and stays clean.
    review_arg = effective_review if (review is not None or stored_review) else None
    block = render_roles_toml(
        roles,
        coder_chain,
        approved_models=merged_approved,
        effort=merged_effort,
        coder_effort=merged_coder_effort,
        allow_clis=effective_allow,
        review=review_arg,
    )
    if not base:
        return block
    return base + "\n\n" + block


def _extract_review(text):
    """Existing [review].allow_sensitive_escalation from TOML text.

    Invalid shapes yield {} (load_harness fails closed on real files);
    setup preservation must never crash on a malformed existing file.
    """
    if not text:
        return {}
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}
    try:
        loaded = _load_review(data)
    except ConfigError:
        return {}
    if loaded.get("allow_sensitive_escalation"):
        return loaded
    # Keep an explicitly-present false too: it documents the decision.
    raw = data.get("review")
    if isinstance(raw, dict) and "allow_sensitive_escalation" in raw:
        return loaded
    return {}


def write_roles(
    path, roles, coder_chain, approved_models=None, effort=None,
    coder_effort=None, allow_clis=None, review=None,
):
    """Merge [roles]/[coder_chain] into ``path`` atomically, keeping the rest."""
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    except FileNotFoundError:
        existing = ""
    merged = merge_roles_toml(
        existing,
        roles,
        coder_chain,
        approved_models=approved_models,
        effort=effort,
        coder_effort=coder_effort,
        allow_clis=allow_clis,
        review=review,
    )
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(merged, encoding="utf-8")
    tmp.replace(path)
    return merged
