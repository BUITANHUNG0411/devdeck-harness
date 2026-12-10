import hashlib
import tomllib
from pathlib import Path

from .chain import DEFAULT_CHAINS, PROVIDERS, SIZES


class ConfigError(ValueError):
    pass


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
