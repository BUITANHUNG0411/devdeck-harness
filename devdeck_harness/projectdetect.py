"""Deterministic project inspection for `dh init` (T11 finalization).

Reads only local evidence: git state (read-only commands), manifest
files, existing test configuration. It never installs dependencies,
never executes project scripts, and never invents a branch, a project
name or a test command: anything without local evidence is reported as
unknown (``None`` / empty) so the caller can ask the owner or fail
clearly. Detected gate commands are *proposals* (untrusted manifest
data); the caller must get owner confirmation before saving them.

Keep this module boring: pure parsing of files on disk plus three
read-only git queries. No network, no subprocess beyond git.
"""

import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

GIT_TIMEOUT = 10
_MAX_MANIFEST_BYTES = 1_048_576  # 1 MiB; larger files are not parsed

_NOOP_COMMANDS = frozenset({
    "", "true", ":", "echo", "echo ok", "pass", "nop", "noop",
    "true #", "exit 0", "exit 0;", "ok",
})


def is_noop_gate(command):
    """True for no-op commands that must never become a saved gate."""
    if not isinstance(command, str):
        return True
    stripped = command.strip().strip(";").strip()
    if stripped in _NOOP_COMMANDS:
        return True
    # `true ...`, `: ...`, `echo ...` with no real work behind them.
    head = stripped.split(None, 1)[0] if stripped else ""
    return head in ("true", ":", "echo")


def _git(repo, *args):
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if done.returncode != 0:
        return None
    return (done.stdout or "").strip()


def _git_ok(repo, *args):
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return done.returncode == 0


def _branch_exists(repo, branch):
    return _git_ok(repo, "rev-parse", "--verify", "--quiet",
                   f"refs/heads/{branch}^{{commit}}") is True


def validate_integration_branch(repo, branch, *, allow_current_unborn=True):
    """Validate an integration branch for *repo*. Returns (ok, reason).

    Rules (T11 hotfix):
    - syntax must be a valid local branch name (git check-ref-format);
    - when *repo* is a git repo, the branch must exist as
      ``refs/heads/<branch>`` ( ``git rev-parse --verify`` ), UNLESS it
      is the current branch of an unborn repo (HEAD -> refs/heads/<branch>
      but no commit yet) and *allow_current_unborn* — that is the only
      nonexistent branch ever accepted, and only during configuration.
    - a detached HEAD never makes a nonexistent branch valid.
    - outside a repo, only syntax is checked here; callers that need a
      real commit (plan approve / runner) additionally require one via
      :func:`integration_commit_error`.

    Never creates branches or commits; read-only git queries only.
    """
    if not isinstance(branch, str) or not branch:
        return False, "integration_branch: missing"
    # Syntax first (repo-independent): rejects "..", leading "-", "@", ...
    try:
        done = subprocess.run(
            ["git", "check-ref-format", f"refs/heads/{branch}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=GIT_TIMEOUT, check=False,
        )
        syntax_ok = done.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        syntax_ok = False
    if not syntax_ok or branch.startswith("-") or branch == "@" or branch == "HEAD":
        return False, f"integration_branch {branch!r}: invalid branch syntax"
    # Existence (only meaningful inside a repo).
    state = git_state(repo)
    if not state["is_repo"]:
        return True, ""
    if _branch_exists(repo, branch):
        return True, ""
    if allow_current_unborn and state["branch"] == branch and state["head"] is None:
        return True, ""
    return False, (
        f"integration_branch {branch!r}: branch does not exist "
        "(no refs/heads entry); dh never creates branches"
    )


def integration_commit_error(repo, branch):
    """None when *branch* resolves to a commit; else an error string.

    Required before plan approval / runner startup: an unborn branch
    has no commit to integrate against, so execution must refuse
    (without creating anything) until the owner commits.
    """
    state = git_state(repo)
    if state["is_repo"] and not state["detached"] and state["head"] is None \
            and not _branch_exists(repo, branch):
        return (
            f"integration_branch {branch!r}: no commit yet "
            "(branch is unborn); make an initial commit before approving"
            " the plan or starting the runner"
        )
    ok, reason = validate_integration_branch(
        repo, branch, allow_current_unborn=False)
    if not ok:
        return reason
    if _branch_exists(repo, branch):
        return None
    return (
        f"integration_branch {branch!r}: no commit yet "
        "(branch has no commit); make an initial commit before approving"
        " the plan or starting the runner"
    )


def git_branch(repo):
    """Current branch name, including unborn branches; None otherwise.

    Detached HEAD and a missing repository both yield None (the caller
    must not guess ``main``).
    """
    branch = _git(repo, "branch", "--show-current")
    if branch:
        return branch
    # `branch --show-current` is empty on a detached HEAD and outside a
    # repo. Distinguish: inside a repo with a detached HEAD -> None;
    # outside a repo -> None as well. Either way: no invented branch.
    return None


def git_state(repo):
    """{"is_repo", "branch", "detached", "head"} — read-only, never raises."""
    inside = _git(repo, "rev-parse", "--is-inside-work-tree")
    if inside != "true":
        return {"is_repo": False, "branch": None, "detached": False, "head": None}
    branch = _git(repo, "branch", "--show-current") or None
    head = _git(repo, "rev-parse", "--verify", "HEAD")
    return {
        "is_repo": True,
        "branch": branch,
        "detached": branch is None,
        "head": head,  # None on an unborn branch: correct, not an error
    }


def _read_json(path):
    try:
        if path.stat().st_size > _MAX_MANIFEST_BYTES:
            return None
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_toml(path):
    try:
        if path.stat().st_size > _MAX_MANIFEST_BYTES:
            return None
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _valid_project_name(name):
    if not isinstance(name, str):
        return None
    name = name.strip()
    if not name or len(name) > 120 or any(ord(c) < 0x20 for c in name):
        return None
    return name


def _js_test_command(scripts):
    """Proposal from an actual package.json ``test`` script, or None.

    The manifest script is data, not trusted code: it is only ever
    *proposed* to the owner. Sanitized: quotes/newlines stripped.
    """
    if not isinstance(scripts, dict):
        return None
    script = scripts.get("test")
    if not isinstance(script, str) or not script.strip():
        return None
    script = script.strip()
    if any(ord(c) < 0x20 for c in script) or len(script) > 500:
        return None
    return script


def _detect_js(repo, found):
    manifest = Path(repo) / "package.json"
    if not manifest.is_file():
        return
    data = _read_json(manifest)
    tech = {"kind": "javascript", "manifest": "package.json"}
    if data:
        name = _valid_project_name(data.get("name"))
        if name:
            tech["name"] = name
        pm = _package_manager(repo)
        if pm:
            tech["package_manager"] = pm
        test_cmd = _js_test_command(data.get("scripts"))
        if test_cmd:
            tech["test_command"] = test_cmd
            tech["test_source"] = "package.json scripts.test"
        # TypeScript evidence: tsconfig.json or a typescript devDependency.
        if (Path(repo) / "tsconfig.json").is_file():
            tech["typescript"] = True
        dev = data.get("devDependencies") or {}
        deps = data.get("dependencies") or {}
        if isinstance(dev, dict) and "typescript" in dev:
            tech["typescript"] = True
        if isinstance(deps, dict) and "typescript" in deps:
            tech["typescript"] = True
    found.append(tech)


def _package_manager(repo):
    for lock, pm in (
        ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"),
        ("bun.lockb", "bun"), ("package-lock.json", "npm"),
    ):
        if (Path(repo) / lock).is_file():
            return pm
    # package.json itself implies npm only in the sense that npm ships
    # with Node; do not claim a manager from absence of lockfiles.
    return None


def _detect_python(repo, found):
    proposed = None
    evidence = []
    pyproject = Path(repo) / "pyproject.toml"
    if pyproject.is_file():
        data = _read_toml(pyproject)
        tech = {"kind": "python", "manifest": "pyproject.toml"}
        if data:
            project = data.get("project") or {}
            if isinstance(project, dict):
                name = _valid_project_name(project.get("name"))
                if name:
                    tech["name"] = name
            tool = data.get("tool") or {}
            if isinstance(tool, dict):
                if "pytest" in tool:
                    evidence.append("pyproject.toml [tool.pytest]")
                    proposed = "python3 -m pytest"
                if "ruff" in tool or "mypy" in tool or "coverage" in tool:
                    pass  # tooling evidence only; never a gate by itself
        found.append(tech)
    elif (Path(repo) / "setup.py").is_file() or (Path(repo) / "setup.cfg").is_file():
        found.append({"kind": "python", "manifest": "setup.py"})
    # Existing test configuration is local evidence.
    for cfg, note in (
        ("pytest.ini", "pytest.ini"), ("tox.ini", "tox.ini"),
        ("conftest.py", "conftest.py"), ("tests", "tests/"),
    ):
        if (Path(repo) / cfg).exists():
            evidence.append(note)
    if evidence and proposed is None:
        # A tests/ dir alone proves little; only propose pytest when a
        # pytest config exists, else report evidence without inventing.
        if any(e in ("pytest.ini", "pyproject.toml [tool.pytest]") for e in evidence):
            proposed = "python3 -m pytest"
    if proposed and found and found[-1]["kind"] == "python":
        found[-1]["test_command"] = proposed
        found[-1]["test_source"] = ", ".join(evidence)
    elif proposed and not any(t["kind"] == "python" for t in found):
        found.append({"kind": "python", "test_command": proposed,
                      "test_source": ", ".join(evidence)})


def _detect_rust(repo, found):
    manifest = Path(repo) / "Cargo.toml"
    if not manifest.is_file():
        return
    data = _read_toml(manifest)
    tech = {"kind": "rust", "manifest": "Cargo.toml",
            "test_command": "cargo test"}
    if data:
        package = data.get("package") or {}
        if isinstance(package, dict):
            name = _valid_project_name(package.get("name"))
            if name:
                tech["name"] = name
        workspace = data.get("workspace")
        if isinstance(workspace, dict):
            tech["workspace"] = True
    found.append(tech)


def _detect_go(repo, found):
    manifest = Path(repo) / "go.mod"
    if not manifest.is_file():
        return
    tech = {"kind": "go", "manifest": "go.mod", "test_command": "go test ./..."}
    try:
        first = manifest.read_text(encoding="utf-8", errors="replace").splitlines()[:3]
        for line in first:
            line = line.strip()
            if line.startswith("module "):
                module = line[len("module "):].strip().strip('"')
                if module:
                    tech["module"] = module
                    base = module.rsplit("/", 1)[-1]
                    name = _valid_project_name(base)
                    if name:
                        tech["name"] = name
                break
    except OSError:
        pass
    found.append(tech)


def _detect_cmake(repo, found):
    manifest = Path(repo) / "CMakeLists.txt"
    if not manifest.is_file():
        return
    tech = {"kind": "c-cpp", "manifest": "CMakeLists.txt"}
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")[:65536]
    except OSError:
        text = ""
    m = re.search(r"project\s*\(\s*([A-Za-z0-9_.-]+)", text)
    if m:
        name = _valid_project_name(m.group(1))
        if name:
            tech["name"] = name
    if "enable_testing" in text:
        tech["test_command"] = "ctest --test-dir build"
        tech["test_source"] = "CMakeLists.txt enable_testing()"
    found.append(tech)


def _detect_java(repo, found):
    if (Path(repo) / "pom.xml").is_file():
        tech = {"kind": "java", "manifest": "pom.xml",
                "test_command": "mvn -q test"}
        try:
            text = (Path(repo) / "pom.xml").read_text(
                encoding="utf-8", errors="replace")[:65536]
        except OSError:
            text = ""
        m = re.search(r"<artifactId>([^<]+)</artifactId>", text)
        if m:
            name = _valid_project_name(m.group(1))
            if name:
                tech["name"] = name
        found.append(tech)
        return
    gradle = None
    for candidate in ("build.gradle", "build.gradle.kts", "settings.gradle",
                      "settings.gradle.kts"):
        if (Path(repo) / candidate).is_file():
            gradle = candidate
            break
    if gradle:
        found.append({"kind": "java", "manifest": gradle,
                      "test_command": "./gradlew test"})


def detect_project(repo):
    """Inspect *repo* deterministically. Never raises, never executes.

    Returns a dict::

        {repo, name, branch, detached, is_repo, technologies,
         proposed_gates, gate_sources, missing}

    ``proposed_gates`` is a list of {"name", "commands", "source"} dicts
    built *only* from existing local evidence (manifests / test config);
    empty when no evidence exists (the caller must ask the owner).
    ``missing`` lists what still needs owner input: "project_name",
    "integration_branch", "quality_gates".
    """
    repo = Path(repo)
    state = git_state(repo)
    found = []
    if repo.is_dir():
        _detect_js(repo, found)
        _detect_python(repo, found)
        _detect_rust(repo, found)
        _detect_go(repo, found)
        _detect_cmake(repo, found)
        _detect_java(repo, found)

    name = None
    for tech in found:
        if tech.get("name"):
            name = tech["name"]
            break
    if name is None:
        name = _valid_project_name(repo.name)
        # Directory-derived names are a last resort and *flagged* as such:
        # the caller shows them as editable proposals, never silent truth.
        name_source = "directory"
    else:
        name_source = "manifest"

    proposed = []
    for tech in found:
        cmd = tech.get("test_command")
        if cmd and not is_noop_gate(cmd):
            proposed.append({
                "name": tech["kind"],
                "commands": [cmd],
                "source": tech.get("test_source") or f"{tech.get('manifest', tech['kind'])}",
                "kind": tech["kind"],
            })
    missing = []
    if not name:
        missing.append("project_name")
    if state["is_repo"] and not state["branch"]:
        missing.append("integration_branch")
    elif not state["is_repo"]:
        missing.append("integration_branch")
    if not proposed:
        missing.append("quality_gates")
    return {
        "repo": str(repo),
        "name": name,
        "name_source": name_source if name else None,
        "branch": state["branch"],
        "detached": state["detached"],
        "is_repo": state["is_repo"],
        "head": state["head"],
        "technologies": found,
        "proposed_gates": proposed,
        "missing": missing,
    }


def proposed_gate_commands(info):
    """Flat ordered list of (gate_name, command, source) proposals."""
    out = []
    for gate in info.get("proposed_gates") or []:
        for cmd in gate.get("commands") or []:
            out.append((gate.get("name", "unit"), cmd, gate.get("source", "")))
    return out
