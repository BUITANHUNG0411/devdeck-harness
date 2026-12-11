import hashlib
import tomllib
from pathlib import Path

from .chain import DEFAULT_CHAINS, PROVIDERS, SIZES


class ConfigError(ValueError):
    pass


ROLE_KEYS = ("planner", "reviewer", "supervisor")

# Safe defaults when [roles] is absent: the reviewer keeps its pre-existing
# model (review.REVIEW_MODEL); planner/supervisor have no runner consumer yet,
# so they stay None instead of inventing a model.
DEFAULT_ROLES = {"planner": None, "reviewer": "sonnet", "supervisor": None}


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


def _load_coder_order(data):
    raw = data.get("coder_chain")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("coder_chain: must be a table")
    if "coder_order" not in raw:
        return None
    value = raw["coder_order"]
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(m, str) and m for m in value)
    ):
        raise ConfigError(
            "coder_chain.coder_order: must be a non-empty list of model names"
        )
    return list(value)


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

    return {
        "project": project,
        "gates": result,
        "chain": _load_chain(data),
        "disk": disk,
        "roles": _load_roles(data),
        "coder_order": _load_coder_order(data),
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
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_roles_toml(roles, coder_chain):
    """Render the [roles] + [coder_chain] tables for harness.toml.

    ``roles`` maps planner/reviewer/supervisor to a model name or None
    (None keys are omitted); ``coder_chain`` is a list of model names.
    """
    lines = ["[roles]"]
    for key in ("planner", "reviewer", "supervisor"):
        value = roles.get(key)
        if value is not None:
            lines.append(f"{key} = {_toml_string(value)}")
    lines.append("")
    lines.append("[coder_chain]")
    order = ", ".join(_toml_string(m) for m in coder_chain)
    lines.append(f"coder_order = [{order}]")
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


def _extract_allow_clis(text):
    """Existing [coder_chain].allow_clis line(s), or None."""
    if not text:
        return None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    chain = data.get("coder_chain")
    if not isinstance(chain, dict):
        return None
    allow = chain.get("allow_clis")
    if not isinstance(allow, list) or not allow:
        return None
    values = [x for x in allow if isinstance(x, str) and x]
    if not values:
        return None
    rendered = ", ".join(_toml_string(v) for v in values)
    return f"allow_clis = [{rendered}]"


def merge_roles_toml(existing_text, roles, coder_chain):
    """Return TOML text with [roles]/[coder_chain] replaced, rest untouched.

    An existing [coder_chain].allow_clis survives: only coder_order is
    replaced; allow_clis is re-rendered into the new [coder_chain] block.
    """
    allow_line = _extract_allow_clis(existing_text or "")
    base = _strip_tables(existing_text or "", ("roles", "coder_chain"))
    block = render_roles_toml(roles, coder_chain)
    if allow_line:
        block = block.rstrip("\n") + "\n" + allow_line + "\n"
    if not base:
        return block
    return base + "\n\n" + block


def write_roles(path, roles, coder_chain):
    """Merge [roles]/[coder_chain] into ``path`` atomically, keeping the rest."""
    try:
        with open(path, encoding="utf-8") as f:
            existing = f.read()
    except FileNotFoundError:
        existing = ""
    merged = merge_roles_toml(existing, roles, coder_chain)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(merged, encoding="utf-8")
    tmp.replace(path)
    return merged
