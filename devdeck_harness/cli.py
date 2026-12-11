import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

from .canary import run_canary
from .config import (
    ConfigError,
    load_harness,
    load_plan,
    merge_roles_toml,
    plan_digest,
    render_roles_toml,
    validate_project_name,
    write_roles,
)
from .detect import detect_clis, discover_models
from .ranking import match_discovered, rank_models
from . import adapters as adapters_module
from . import projectdetect as projectdetect_module
from . import review as review_module
from . import terminal as term
from . import watchdog as watchdog_module
from .journal import SCHEMA_VERSION, connect, connect_readonly, seed, snapshot
from .runner import Runner
from .runner_state import request_stop

COMMANDS = {
    "init": "create the harness directory",
    "plan": "manage the plan",
    "run": "run the next task",
    "stop": "stop the running task",
    "status": "show harness status",
    "grant": "record an owner grant",
    "accept": "accept a reviewed task",
    "block": "block a task",
    "note": "append a journal note",
    "requeue": "requeue a task",
    "decide": "answer a decision file",
    "watchdog": "check for stalled runs",
    "canary": "run a canary check",
    "setup": "detect CLIs and write harness roles",
}

PLAN_COMMANDS = {
    "digest": "print the plan digest",
    "approve": "approve the plan digest",
}


def _not_implemented(name):
    def handler(args):
        print(f"dh {name}: not implemented", file=sys.stderr)
        return 2

    return handler


def _harness_path(repo):
    return os.path.join(repo, "harness", "harness.toml")


def _plan_path(repo):
    return os.path.join(repo, "harness", "plan.toml")


def _load(repo):
    harness = load_harness(_harness_path(repo))
    load_plan(_plan_path(repo), harness, repo)
    # Existing configurations are validated before execution paths use
    # them: a configured integration branch must at least be a valid
    # branch name (existence/commit gates live in plan approve / run).
    _branch = (harness.get("project") or {}).get("integration_branch")
    if _branch is not None:
        _ok, _reason = projectdetect_module.validate_integration_branch(
            repo, _branch, allow_current_unborn=True)
        if not _ok:
            raise ConfigError(_reason)
    return harness


def _repo_identity(repo):
    """(canonical_path, fingerprint) for a repository directory.

    Identity is the resolved absolute path only — never project.name alone,
    a remote URL, a branch, or HEAD — so two repos sharing a display name
    cannot collide (release-blocker fix), while relative/absolute/symlink
    spellings of the same directory resolve identically (os.path.realpath).
    """
    canonical = os.path.realpath(os.path.expanduser(str(repo)))
    fingerprint = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return canonical, fingerprint


def _default_state_dir(repo, harness=None):
    """Default state dir: <XDG>/devdeck-harness/<fingerprint>.

    Fingerprint-only on purpose: the directory must not depend on
    project.name at all, so same-named repositories separate AND a
    display-name change never orphans recorded progress. (Human-readable
    names were tried as a prefix; they break rename-independence, so
    readability lives in owner.json's "repo" field instead.)
    An explicitly supplied --state-dir/DH_STATE_DIR wins unchanged.
    """
    _, fingerprint = _repo_identity(repo)
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "devdeck-harness", fingerprint)


def _state_dir(args, harness):
    if getattr(args, "state_dir", None):
        return os.path.expanduser(args.state_dir)
    return _default_state_dir(args.repo, harness)


_OWNER_FILE = "owner.json"
_OWNER_LOCK = "owner.lock"


class _StateOwnershipError(RuntimeError):
    pass


def _owner_record(args):
    canonical, fingerprint = _repo_identity(args.repo)
    return {"repo": canonical, "fingerprint": fingerprint}


def _read_owner_file(state):
    path = os.path.join(state, _OWNER_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def _state_has_existing_data(state):
    """True when the directory already holds journal/approval artifacts."""
    markers = ("journal.db", "plan-approved.sha256", "lock", "stop")
    for name in markers:
        if os.path.exists(os.path.join(state, name)):
            return True
    for name in ("decisions", "attempts", "alarms"):
        if os.path.isdir(os.path.join(state, name)):
            return True
    try:
        import glob as _glob

        return bool(_glob.glob(os.path.join(state, "journal-backup-*.db")))
    except OSError:
        return False


def _legacy_hint(state, harness):
    """Explain how to recover an ambiguous legacy state directory."""
    return (
        "refusing to use ambiguous legacy state directory "
        f"{state!r} (no ownership record, but it already holds project"
        " state from before the isolation fix; it has NOT been modified"
        " or adopted). To recover manually, confirm this state really"
        " belongs to this repository, then either (a) point --state-dir"
        " at a fresh empty directory, or (b) move the old directory to"
        " the new default "
        f"{_default_state_dir('.') if harness else '<default>'}"
        " location and create an owner.json ({\"repo\": <canonical repo"
        " path>, \"fingerprint\": <sha256(repo)[:16]>}) only after you"
        " have verified ownership yourself; never let dh guess."
    )


def _check_owner(args, state, harness=None, *, mutating):
    """Validate (and, when safe, create) the ownership binding.

    - Existing owner.json: this repo must match it, else fail closed.
    - No owner.json + pre-existing project data: ambiguous legacy state.
      A mutating caller leaves it untouched and fails; a read-only caller
      (_journal_stats) must not bind it either — fail closed the same way.
    - No owner.json + no existing data: fresh directory; bind it under the
      directory lock only when ``mutating`` (writes are about to happen).
    """
    owner = _read_owner_file(state)
    expected = _owner_record(args)
    if owner is not None:
        if owner.get("repo") != expected["repo"] or (
            owner.get("fingerprint") and owner.get("fingerprint") != expected["fingerprint"]
        ):
            raise _StateOwnershipError(
                "state directory "
                f"{state!r} is owned by repository {owner.get('repo')!r},"
                f" not {expected['repo']!r}; refusing (fail closed, nothing"
                " modified). If this is a deliberate move, copy the state"
                " yourself and verify the owner.json content first."
            )
        return
    if _state_has_existing_data(state):
        raise _StateOwnershipError(_legacy_hint(state, harness))
    if not mutating:
        return
    # First-time bind under an exclusive file lock so two repos racing on
    # the same empty explicit --state-dir cannot both claim it.
    os.makedirs(state, exist_ok=True)
    lock_path = os.path.join(state, _OWNER_LOCK)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        current = _read_owner_file(state)
        if current is not None:
            if current.get("repo") != expected["repo"]:
                raise _StateOwnershipError(
                    "state directory "
                    f"{state!r} was just claimed by repository"
                    f" {current.get('repo')!r}; refusing {expected['repo']!r}"
                )
            return
        if _state_has_existing_data(state):
            raise _StateOwnershipError(_legacy_hint(state, harness))
        tmp_path = os.path.join(state, _OWNER_FILE + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(expected, f, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, os.path.join(state, _OWNER_FILE))
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _resolve_state(args, harness, *, mutating):
    """The one shared resolution path every command uses."""
    state = _state_dir(args, harness)
    _check_owner(args, state, harness, mutating=mutating)
    return state


def _fail(message):
    print(f"dh: {message}", file=sys.stderr)
    return 1


def _integration_gate(repo, harness=None):
    """""Error string when the integration branch has no valid commit.

    Called before plan approval and runner startup. A harness without
    ``integration_branch`` (legacy files/tests) is not invented here:
    only a configured branch is checked, and only when the repo is a
    git repo with a resolvable branch ref. Never creates anything.
    """
    registry = harness if harness is not None else None
    if harness is None:
        try:
            harness = _load(repo)
        except (ConfigError, OSError):
            return None  # _load error is reported by the caller path
    branch = (harness.get("project") or {}).get("integration_branch")
    if not branch:
        return None
    state = projectdetect_module.git_state(repo)
    if not state["is_repo"]:
        return None
    return projectdetect_module.integration_commit_error(repo, branch)


def _plan_digest(args):
    try:
        _load(args.repo)
        digest = plan_digest(_plan_path(args.repo))
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    print(digest)
    return 0


def _plan_approve(args):
    # Reuse _run's approval logic first (digest check + state dir); only
    # a successful approval may start the runner. A failed approval
    # never starts inference and writes nothing beyond the digest file
    # on success.
    if getattr(args, "start", False):
        code = _approve_digest(args)
        if code != 0:
            return code
        print("dh plan approve --start: đã phê duyệt; đang khởi động runner.")
        return _run(args)
    return _approve_digest(args)


def _approve_digest(args):
    try:
        harness = _load(args.repo)
        digest = plan_digest(_plan_path(args.repo))
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    gate = _integration_gate(args.repo, harness)
    if gate:
        return _fail(gate)
    try:
        state = _resolve_state(args, harness, mutating=True)
    except _StateOwnershipError as exc:
        return _fail(exc)
    os.makedirs(state, exist_ok=True)
    target = os.path.join(state, "plan-approved.sha256")
    # Unique temp name: same-PID threads racing on one state dir must not
    # clobber each other's approval write before os.replace.
    import tempfile as _tempfile

    fd, tmp = _tempfile.mkstemp(prefix="plan-approved-", dir=state)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(digest + "\n")
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    print(f"approved {digest}")
    return 0


def _run(args):
    try:
        harness = _load(args.repo)
        digest = plan_digest(_plan_path(args.repo))
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    gate = _integration_gate(args.repo, harness)
    if gate:
        return _fail(gate)
    try:
        state = _resolve_state(args, harness, mutating=False)
    except _StateOwnershipError as exc:
        return _fail(exc)
    approved_path = os.path.join(state, "plan-approved.sha256")
    try:
        with open(approved_path) as f:
            approved = f.read().strip()
    except FileNotFoundError:
        print("dh run: plan not approved; run 'dh plan approve'", file=sys.stderr)
        return 3
    if approved != digest:
        print(
            f"dh run: plan changed since approval (approved {approved}, now {digest});"
            " run 'dh plan approve'",
            file=sys.stderr,
        )
        return 3
    try:
        state = _resolve_state(args, harness, mutating=True)
    except _StateOwnershipError as exc:
        return _fail(exc)
    try:
        plan = load_plan(_plan_path(args.repo), harness, args.repo)
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    os.makedirs(state, exist_ok=True)
    fd = _lock(state)
    if fd is None:
        print("dh run: another runner holds the lock", file=sys.stderr)
        return 4
    conn = None
    try:
        conn = connect(os.path.join(state, "journal.db"))
        if conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0:
            seed(conn, plan)
        runner = Runner(
            args.repo,
            state,
            harness,
            plan,
            conn,
            adapters_module.registry(),
            _reviewer(args.repo, harness),
        )
        result = runner.run()
    except (subprocess.CalledProcessError, OSError, sqlite3.Error, ConfigError, ValueError) as exc:
        return _fail(f"run: {exc}")
    finally:
        if conn is not None:
            conn.close()
        _unlock(fd)
    print(f"dh run: {result}")
    return 5 if result == "ALARM" else 0


def _reviewer(repo, harness):
    sensitive = review_module.load_sensitive_paths(_harness_path(repo))
    # [roles].reviewer is the preferred reviewer model (load_harness defaults
    # it to "sonnet" when [roles] is absent, so behaviour is unchanged then).
    # Hand-built harness dicts without "roles" fall back the same way.
    # [effort].reviewer is passed through only when explicitly configured
    # (None = legacy argv). Sensitive-path escalation to opus requires the
    # explicit project authorisation [review].allow_sensitive_escalation;
    # without it the reviewer refuses before inference and the runner
    # pauses (decision file, no budget consumed, no silent model switch).
    model = (harness.get("roles") or {}).get("reviewer")
    effort = (harness.get("effort") or {}).get("reviewer")
    allow_escalation = bool(
        (harness.get("review") or {}).get("allow_sensitive_escalation", False)
    )
    # Fail before any coder inference when the configured reviewer
    # model/effort pair is unsupported (run_review re-checks too).
    review_module.validate_reviewer_compat(model, effort)

    def reviewer(worktree, brief, changed):
        # the brief already holds title and acceptance text, so it stands in for both
        prompt = review_module.build_review_prompt(
            task_title="",
            acceptance_text=brief,
            changed_paths=changed,
            coder_brief=brief,
        )
        return review_module.run_review(
            worktree,
            "PASS",
            prompt,
            1800,
            changed_paths=changed,
            sensitive_paths=sensitive,
            model=model,
            effort=effort,
            allow_sensitive_escalation=allow_escalation,
        )

    return reviewer


def _or_none(value):
    return value if value else "(không có)"


# Attempts record the adapter/provider name; map it back to the models.toml
# model name that `dh setup` writes into [coder_chain].coder_order.
_PROVIDER_TO_MODEL = {
    "opencode-free": "opencode/deepseek-v4.1-flash-free",
    "agy": "agy",
    "claude-haiku": "haiku",
}


def _setup_state_dir(args):
    """Resolved read-only state dir for setup history (never binds).

    Setup must work before any harness.toml exists (it creates one), so a
    missing/unreadable file falls back instead of failing. When harness
    loads, the shared default resolution applies (same-name repos no
    longer share setup history). Ownership is checked read-only: an
    explicit --state-dir owned by another repo, or ambiguous legacy
    state, yields None so setup history silently reads nothing foreign
    instead of another project's journal.
    """
    try:
        harness = load_harness(_harness_path(args.repo))
    except (ConfigError, OSError):
        if getattr(args, "state_dir", None):
            state = os.path.expanduser(args.state_dir)
            try:
                _check_owner(args, state, None, mutating=False)
            except _StateOwnershipError:
                return None
            return state
        base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
        return os.path.join(base, "devdeck-harness")
    try:
        return _resolve_state(args, harness, mutating=False)
    except _StateOwnershipError:
        return None


# Attempts that reflect coding ability: OK passes; IMPL_FAIL and genuine
# SCOPE violations fail. Everything else (QUOTA, RATE_LIMIT, OUTAGE,
# AUTH, STARTUP, TIMEOUT, INTERRUPTED, null) is a provider/environment
# outcome and must never demote a model's coding priority.
_IMPL_OUTCOMES = ("OK", "IMPL_FAIL", "SCOPE")


def _journal_stats(args):
    """{model: {pass, fail}} from the journal, or None (act as if no journal).

    Only implementation outcomes count (see _IMPL_OUTCOMES); quota,
    timeout, network, auth and provider failures are excluded outright.
    Only reads: a missing/unreadable journal must never break setup, and
    setup must not create one just to suggest roles. Foreign/ambiguous
    state also yields None (never another project's history).
    """
    state = _setup_state_dir(args)
    if state is None:
        return None
    path = os.path.join(state, "journal.db")
    if not os.path.exists(path):
        return None
    conn = None
    try:
        conn = connect_readonly(path)
        rows = conn.execute(
            "SELECT model, provider, outcome FROM attempts"
            " WHERE outcome IN ('OK', 'IMPL_FAIL', 'SCOPE')"
        ).fetchall()
        stats = {}
        for model, provider, result in rows:
            key = model or _PROVIDER_TO_MODEL.get(provider)
            if not key:
                continue
            entry = stats.setdefault(key, {"pass": 0, "fail": 0})
            is_pass = result == "OK"
            entry["pass" if is_pass else "fail"] += 1
        return stats or None
    except (OSError, sqlite3.Error):
        return None
    finally:
        if conn is not None:
            conn.close()


def _cli_capability(name):
    """(adapter_supported, label) for a detected CLI name — inventory only.

    ``adapter_supported`` is True when the runner can actually execute a
    coder through this CLI today (registry adapters / generic routing).
    Detection never implies support, and support never implies login:
    all three axes are reported separately (T11 §4).
    """
    supported = {
        "claude": "Adapter supported: coder + reviewer",
        "opencode": "Adapter supported: coder (opencode-free)",
        "agy": "Adapter supported: coder (agy)",
        "codex": "Not integrated",
        "ollama": "Adapter supported: coder (ollama tier, sau)",
        "gemini": "Not integrated",
        "kimi": "Not integrated",
        "aider": "Not integrated",
    }
    runnable = name in ("claude", "opencode", "agy", "ollama")
    return runnable, supported.get(name, "Not integrated")


def _inventory_rows(detected, known=None, unknown=None, unavailable=None,
                      catalog_only=None, verified_effort=None):
    """Compact (CLI, Auth, Adapter, Models) rows — one inventory (§4)."""
    known_by_cli, unknown_by_cli, unavail_by_cli = {}, {}, {}
    for e in known or ():
        known_by_cli.setdefault(e.get("cli"), []).append(e.get("model"))
    for e in unknown or ():
        unknown_by_cli.setdefault(e.get("cli"), []).append(e.get("model"))
    for e in unavailable or ():
        unavail_by_cli.setdefault(e.get("cli"), []).append(e.get("model"))
    catalog_by_cli = {}
    for e in catalog_only or ():
        catalog_by_cli.setdefault(e.get("cli"), []).append(e.get("model"))
    rows = []
    for cli in detected or ():
        name = cli.get("name") if isinstance(cli, dict) else str(cli)
        auth = {True: "login hint: đã đăng nhập",
                False: "login hint: chưa đăng nhập",
                None: "login hint: không rõ (chưa xác minh)"}[
            cli.get("logged_in") if isinstance(cli, dict) else True
        ]
        runnable, label = _cli_capability(name)
        notes = []
        if known_by_cli.get(name):
            notes.append(f"đã phát hiện: {', '.join(known_by_cli[name])}")
        if unknown_by_cli.get(name):
            notes.append(f"chưa biết cost ({len(unknown_by_cli[name])})")
        if unavail_by_cli.get(name):
            notes.append(f"danh mục chưa phát hiện ({len(unavail_by_cli[name])})")
        if catalog_by_cli.get(name) and name not in known_by_cli:
            notes.append("chỉ trong danh mục (chưa phát hiện)")
        rows.append([name, auth, label, "; ".join(notes) or "—"])
    return rows


def _environment_inventory(detected, ranked=None, known=None, unavailable=None,
                             discovery_failed=False):
    """One compact environment inventory block (setup/init share it).

    ``ranked`` empty (all roles None, no coder order) omits the role
    recommendation section entirely — an empty recommendation block is
    noise, not information. Auth columns stay ``login hint``: detection
    is a hint, never verified access.
    """
    ranked = ranked or {}
    unknown = ranked.get("unknown_models") or []
    lines = [term.heading("Môi trường (đã phát hiện)")]
    if detected:
        lines.append(term.table(
            ["CLI", "Login hint", "Adapter supported", "Model"],
            _inventory_rows(detected, known=known, unknown=unknown,
                            unavailable=unavailable)))
        lines.append("  Ghi chú: phát hiện ≠ login hint ≠ adapter chạy được."
                     " Model trong danh mục mà chưa phát hiện qua CLI"
                     " không bao giờ được tự chọn.")
    else:
        lines.append("  (không phát hiện CLI nào)")
    if discovery_failed:
        lines.append(term.warn("  Phát hiện model qua CLI thất bại: trạng thái"
                               " model chưa được xác minh (không tự suy đoán)."))
    has_roles = any(ranked.get(r) for r in ("planner", "reviewer", "supervisor"))
    has_coders = bool(ranked.get("coder_order"))
    if has_roles or has_coders:
        lines.append("")
        lines.append(term.heading("Gợi ý vai trò"))
        if has_roles:
            for role in ("planner", "reviewer", "supervisor"):
                lines.append(
                    f"  {role.capitalize()}: {_or_none(ranked.get(role))}")
            lines.append(
                "  Lưu ý: planner/supervisor chỉ lưu cấu hình"
                " — chưa có consumer thực thi.")
        if has_coders:
            coder = ", ".join(ranked.get("coder_order") or [])
            lines.append(f"  Coder order: {coder}")
    return "\n".join(lines)


def _setup_summary(detected, ranked, known=None, discovery_failed=False, unavailable=None):
    """Back-compat wrapper: the frozen setup tests match on role lines."""
    text = _environment_inventory(
        detected, ranked, known=known, unavailable=unavailable,
        discovery_failed=discovery_failed)
    # The inventory table lists counts; keep the exact full model IDs
    # for the unknown/catalog sections tests rely on.
    extra = []
    unknown = ranked.get("unknown_models") or []
    if unknown:
        extra.append("Model chưa biết (cost chưa rõ, không tự chọn):")
        extra.extend(f"  - {e.get('cli')}: {e.get('model')}" for e in unknown)
        extra.append("")
    unavail = (unavailable if unavailable is not None
               else ranked.get("unavailable_models") or [])
    if unavail:
        extra.append("Model trong danh mục không phát hiện qua CLI (không chọn tự động):")
        extra.extend(f"  - {e.get('cli')}: {e.get('model')}" for e in unavail)
        extra.append("")
    return "\n".join([text] + extra) if extra else text


def _load_chain_extras(args):
    """(allow_clis, approved_models) parsed via config.py, or (None, []).

    Reads the raw TOML only to hand the [coder_chain] table to config's
    parsers; invalid values fail closed (ConfigError) instead of being
    silently treated as unrestricted. Missing file/table = no restriction.
    """
    from .config import parse_allow_clis, parse_approved_models

    try:
        with open(_harness_path(args.repo), "rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        return None, []
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"coder_chain: cannot read harness.toml: {exc}") from exc
    chain = raw.get("coder_chain")
    if chain is None:
        return None, []
    if not isinstance(chain, dict):
        raise ConfigError("coder_chain: must be a table")
    return parse_allow_clis(chain), parse_approved_models(chain)


def _load_existing_roles(args):
    """({planner, reviewer, supervisor}, [coder_order]) from harness.toml.

    Malformed/absent is ({}, []) — never a reason to fail setup. Setup
    keeps these user-selected values when rewriting so a rerun preserves
    manual choices; ranking only fills what is missing.
    """
    try:
        with open(_harness_path(args.repo), "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}, []
    raw_roles = data.get("roles")
    roles = {}
    if isinstance(raw_roles, dict):
        roles = {
            k: v
            for k, v in raw_roles.items()
            if k in ("planner", "reviewer", "supervisor")
            and isinstance(v, str)
            and v
        }
    # Stored effort also survives a rerun (manual preservation): it is
    # re-rendered by merge_roles_toml from the existing file text, so here
    # it only needs to stay attached to the roles dict for the preview.
    chain = data.get("coder_chain")
    order = []
    if isinstance(chain, dict):
        value = chain.get("coder_order")
        if isinstance(value, list):
            order = [v for v in value if isinstance(v, str) and v]
    return roles, order


def _discover(detected):
    """discover_models per detected CLI; (models, attempted, failed).

    Only CLIs that support model discovery count as attempted: other
    CLIs' catalog models stay selectable on CLI detection alone.
    ``failed`` is True when a supported CLI was present but every
    discovery returned nothing: its model availability is unverified.
    """
    from . import detect as detect_module

    models, attempted = [], False
    for cli in detected or ():
        name = cli.get("name") if isinstance(cli, dict) else cli
        path = cli.get("path") if isinstance(cli, dict) else None
        if not name or name not in getattr(detect_module, "_MODEL_COMMANDS", {}):
            continue
        attempted = True
        try:
            models.extend(discover_models(name, path=path))
        except Exception:
            pass
    return models, attempted, attempted and not models


def _setup(args):
    # detect_clis only ever reports name/path/logged_in, never file contents.
    detected = detect_clis()
    try:
        allowed, _ = _load_chain_extras(args)
    except ConfigError as exc:
        return _fail(f"setup: {exc}")
    # Unknown-auth CLIs are never auto-recommended (§4/§5) unless the
    # owner named them with --allow-unverified-clis.
    authorized = set(getattr(args, "allow_unverified_clis", None) or [])
    discovered, attempted, discovery_failed = _discover(detected)
    known = None
    models = None
    if attempted:
        from . import detect as detect_module
        from .ranking import load_models

        matched = match_discovered(discovered, detected_clis=detected,
                                   authorized_clis=authorized or None)
        known = matched["known"]
        if discovery_failed:
            # Discovery was supplied but failed/empty: never invent
            # availability for the discoverable CLI's catalog models.
            # The summary reports them unverified instead.
            catalog = load_models()
            discoverable = set(getattr(detect_module, "_MODEL_COMMANDS", {}))
            models = [e for e in catalog if e.get("cli") not in discoverable]
    ranked = rank_models(
        detected,
        journal_stats=_journal_stats(args),
        allowed_coder_clis=allowed,
        models=models,
        discovered_models=discovered if attempted else None,
        authorized_clis=authorized or None,
    )
    ranked.setdefault("unknown_models", [])
    # Explicit owner approval: only discovered models may be approved, and
    # only with their explicit CLI identity from discovery. Unknown-cost
    # models are never auto-selected; approval just persists them so the
    # runner may use them (they stay out of the suggested coder_order
    # until the owner adds them by hand).
    approved_new = []
    for model_id in getattr(args, "approve_model", None) or ():
        match = next(
            (e for e in ranked["unknown_models"] if e["model"] == model_id), None
        )
        if match is None:
            print(
                f"dh setup: warning: model {model_id!r} không nằm trong danh"
                " sách model chưa biết đã phát hiện; không phê duyệt."
            )
            continue
        approved_new.append({"cli": match["cli"], "model": match["model"]})
    expected_roles, existing_order = _load_existing_roles(args)
    # Build the effective selection BEFORE warning/gating: a rerun keeps
    # user-selected roles/coder_order from harness.toml; ranking only
    # fills what is missing. Empty stays empty (gated below).
    for key in ("planner", "reviewer", "supervisor"):
        if expected_roles.get(key):
            ranked[key] = expected_roles[key]
    suggested_order = list(ranked["coder_order"])
    if existing_order:
        ranked["coder_order"] = existing_order
    warned_empty = bool(allowed and not ranked["coder_order"])
    if warned_empty:
        print(
            "dh setup: warning: [coder_chain].allow_clis lọc hết coder "
            f"(allow_clis={allowed}); không còn coder nào khả dụng."
        )
    print(_setup_summary(detected, ranked, known=known, discovery_failed=discovery_failed))
    if args.yes and not ranked["coder_order"] and not approved_new:
        print("Không ghi harness.toml vì coder_order trống.")
        return 1
    if not args.yes:
        # Preview exactly what write_roles would merge: manual choices,
        # allow_clis and approvals preserved, not just the new block.
        try:
            with open(_harness_path(args.repo)) as f:
                existing_text = f.read()
        except (OSError, UnicodeDecodeError):
            existing_text = ""
        effective = merge_roles_toml(
            existing_text,
            ranked,
            ranked["coder_order"],
            approved_models=approved_new,
        )
        # Print only the merged [roles]/[coder_chain] block: the existing
        # file may hold secrets that must not leak into the preview.
        try:
            merged_data = tomllib.loads(effective)
        except tomllib.TOMLDecodeError:
            merged_data = {}
        print("\nChế độ xem trước — TOML sẽ ghi (chưa ghi file):")
        # Print the exact merged block write_roles would write (roles /
        # effort / coder_chain incl. allow_clis BEFORE any
        # [[coder_chain.approved_models]] tables). Appending allow_clis
        # after the approved tables would nest it inside the last
        # approved_models entry (invalid preview TOML).
        chain_data = merged_data.get("coder_chain") or {}
        block = render_roles_toml(
            merged_data.get("roles") or ranked,
            chain_data.get("coder_order") or ranked["coder_order"],
            approved_models=chain_data.get("approved_models") or approved_new,
            effort=merged_data.get("effort"),
            coder_effort=chain_data.get("models"),
        )
        if chain_data.get("allow_clis"):
            from .config import _toml_string

            rendered = ", ".join(
                _toml_string(v) for v in chain_data["allow_clis"]
            )
            allow_line = f"allow_clis = [{rendered}]"
            lines = block.splitlines()
            index = next(
                (i for i, line in enumerate(lines)
                 if line.startswith("coder_order")),
                len(lines) - 1,
            )
            lines.insert(index + 1, allow_line)
            block = "\n".join(lines) + "\n"
        print(block.rstrip())
        print("Chạy lại với --yes để ghi vào harness/harness.toml.")
        return 0
    # --yes: write the suggestions as the harness roles.
    path = _harness_path(args.repo)
    try:
        write_roles(
            path,
            ranked,
            ranked["coder_order"],
            approved_models=approved_new,
        )
    except OSError as exc:
        return _fail(f"setup: {exc}")
    print("\nĐã ghi vào harness/harness.toml.")
    return 0



# ---------------------------------------------------------------------------
# dh init (T11 finalization): one-command first-run onboarding.
#
# Project facts come from local evidence only (projectdetect); CLI/model
# facts come from detection + discovery. Nothing is invented: a missing
# branch/gate/name fails clearly or asks the owner. Interactive by
# default; --yes / --mode / --reviewer / --coder / --effort-* /
# --approve-model / --project-* / --gate make it automation-friendly
# (stdin is never read when non-interactive; EOF/cancel never writes).
# ---------------------------------------------------------------------------

_CATALOG_CLI_FALLBACK = {
    "haiku": "claude", "sonnet": "claude", "opus": "claude",
    "agy": "agy", "agy-default": "agy",
    "opencode/deepseek-v4.1-flash-free": "opencode",
    "opencode-free": "opencode", "claude-haiku": "claude",
    "codex": "codex", "ollama": "ollama", "fake": "fake",
}

_MENU_PAGE = 10
_CANCEL = object()  # internal sentinel: user cancelled (no write)


def _catalog_entries():
    try:
        from .ranking import load_models

        return list(load_models())
    except Exception:
        return []


def _catalog_pairs():
    pairs, models = set(), set()
    for e in _catalog_entries():
        if e.get("cli") and e.get("model"):
            pairs.add((e.get("cli"), e.get("model")))
        if e.get("model"):
            models.add(e.get("model"))
    return pairs, models


def _model_cli(model, discovered=None):
    """CLI identity for an exact model: discovery first, then catalog."""
    for e in discovered or ():
        if e.get("model") == model and e.get("cli"):
            return e.get("cli")
    for e in _catalog_entries():
        if e.get("model") == model and e.get("cli"):
            return e.get("cli")
    return _CATALOG_CLI_FALLBACK.get(model)


_AUTH_LABEL = {True: "login hint: đã đăng nhập",
               False: "login hint: chưa đăng nhập",
               None: "login hint: không rõ (chưa xác minh)"}


def _read_line(prompt, out=None):
    """One interactive line via builtins.input (tests patch sys.stdin)."""
    out = sys.stdout if out is None else out
    try:
        print(prompt, end="", file=out, flush=True)
    except Exception:
        pass
    return input().strip()


def _ask_yes_no(prompt, default_no=True):
    """Explicit consent helper: returns True only for y/yes."""
    try:
        ans = _read_line(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        raise
    if ans in ("y", "yes", "true"):
        return True
    if ans in ("", "n", "no", "false"):
        return False if default_no else True
    return False


def _ask_choice(prompt, labels, allow_empty=True):
    """Numbered choice; returns 0-based index, None for empty, _CANCEL."""
    try:
        raw = _read_line(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        raise
    if raw == "":
        return None if allow_empty else _CANCEL
    if raw.isdigit():
        n = int(raw)
        if 1 <= n <= len(labels):
            return n - 1
    if raw in labels:
        return labels.index(raw)
    return _CANCEL


def _call_with_retry(fn):
    """Run an interactive picker; EOF/Ctrl-C propagates, _CANCEL aborts."""
    return fn()


def _pick_numbered(title, options, current=None, allow_skip=True,
                   page_size=_MENU_PAGE, context=None):
    """Numbered (paginated, filterable) selection menu.

    options: list of dicts {value, label, sub?}.
    Returns the chosen value, None when the user keeps current/skips,
    or _CANCEL on invalid input. Commands inside the menu:
    ``/text`` filter, ``n``/``p`` page, ``0``/empty keep current,
    ``q`` cancel. EOF/Ctrl-C raise (caller converts to exit 130).
    """
    items = list(options)
    if not items:
        return None
    filt, page = "", 0

    def view():
        if not filt:
            return items
        needle = filt.lower()
        return [o for o in items
                if needle in str(o.get("value", "")).lower()
                or needle in str(o.get("label", "")).lower()]

    while True:
        shown = view()
        pages = max(1, (len(shown) + page_size - 1) // page_size)
        page = min(page, pages - 1)
        chunk = shown[page * page_size:(page + 1) * page_size]
        print(term.heading(title))
        if filt:
            print(f"  Lọc: {term.sanitize(filt)} ({len(shown)} mục)")
        for i, opt in enumerate(chunk, 1):
            sub = f"  {term.sanitize(opt.get('sub', ''))}" if opt.get("sub") else ""
            mark = "  ← hiện tại" if current is not None and opt.get("value") == current else ""
            print(f"  {page * page_size + i}. {term.sanitize(opt.get('label') or opt.get('value'))}{sub}{mark}")
        if pages > 1:
            print(f"  (trang {page + 1}/{pages}; gõ n/p để chuyển trang)")
        print("  Gõ /<text> để lọc, 0 hoặc trống để giữ nguyên, q để huỷ.")
        try:
            raw = _read_line("  > ").strip()
        except (EOFError, KeyboardInterrupt):
            raise
        if raw in ("q", "quit"):
            return _CANCEL
        if raw in ("", "0"):
            return None
        if raw.startswith("/"):
            filt, page = raw[1:].strip(), 0
            continue
        if raw == "n" and pages > 1:
            page = min(page + 1, pages - 1)
            continue
        if raw == "p" and pages > 1:
            page = max(page - 1, 0)
            continue
        if raw.isdigit():
            n = int(raw)
            if 1 <= n <= len(chunk):
                return chunk[n - 1].get("value")
            print(term.error(f"  Số không hợp lệ: {n} (có {len(chunk)} mục ở trang này)"))
            continue
        # Exact value typed (still numbered-menu-first; exact IDs preserved).
        hit = next((o for o in shown if o.get("value") == raw), None)
        if hit is not None:
            return hit.get("value")
        print(term.error(f"  Lựa chọn không hợp lệ: {term.sanitize(raw)}"))
        return _CANCEL


def _pick_effort(model, cli=None, current=None, title=None):
    """Effort menu: provider default + verified levels only (T11 §7)."""
    opts = _validated_effort_options(model, cli)
    labels = ["default (mặc định nhà cung cấp)"] + list(opts)
    print(term.heading(title or f"Effort cho {model}"))
    if current:
        print(f"  hiện tại: {current}")
    if not opts:
        print("  Model này chưa có effort đã xác minh: chỉ dùng mặc định của nhà cung cấp.")
        return _CANCEL if False else None  # provider default, honest
    for i, lab in enumerate(labels, 1):
        print(f"  {i}. {lab}")
    print("  Gõ số hoặc tên effort; trống = mặc định nhà cung cấp.")
    try:
        raw = _read_line("  > ").strip()
    except (EOFError, KeyboardInterrupt):
        raise
    if raw == "":
        return None
    if raw == "default":
        return None
    if raw.isdigit():
        idx = int(raw) - 1
        if 0 <= idx < len(labels):
            return None if idx == 0 else labels[idx]
        return _CANCEL
    if raw in opts:
        return raw
    err = _validate_effort_choice(model, raw, cli)
    print(term.error(f"  {err or 'effort không hợp lệ'}"))
    return _CANCEL


def _discovered_models(detected, authorized=None):
    """(discovered, attempted, failed) using authorized unknown-auth CLIs."""
    from .ranking import match_discovered as _md  # noqa: F401 (compat)

    return _discover(detected)


def _init_discovery(args, detected, authorized=None):
    """(known, unknown, unavailable, discovered, attempted, failed)."""
    from .ranking import match_discovered, load_models
    from . import detect as detect_module

    discovered, attempted, discovery_failed = _discover(detected)
    known, unknown, unavailable = [], [], []
    if attempted and not discovery_failed:
        matched = match_discovered(discovered, detected_clis=detected,
                                   authorized_clis=authorized)
        known = matched["known"]
        unknown = matched["unknown"]
        discovered_ids = {(e.get("cli"), e.get("model")) for e in discovered}
        available_names = {
            c.get("name") for c in detected
            if isinstance(c, dict)
            and (c.get("logged_in") is True or c.get("name") in (authorized or set()))
        }
        for entry in load_models():
            key = (entry.get("cli"), entry.get("model"))
            if entry.get("cli") in available_names and key not in discovered_ids:
                if entry.get("cli") in getattr(detect_module, "_MODEL_COMMANDS", {}):
                    unavailable.append(
                        {"cli": entry.get("cli"), "model": entry.get("model")})
    elif attempted and discovery_failed:
        discoverable = set(getattr(detect_module, "_MODEL_COMMANDS", {}))
        for entry in load_models():
            if entry.get("cli") in discoverable:
                unavailable.append(
                    {"cli": entry.get("cli"), "model": entry.get("model")})
    return known, unknown, unavailable, discovered, attempted, discovery_failed


def _harness_text_of(repo):
    try:
        with open(_harness_path(repo), encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


def _harness_data_of(repo):
    text = _harness_text_of(repo)
    if not text:
        return {}
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}


def _validated_effort_options(model, cli=None):
    """Verified effort levels for an exact model, or [] when none."""
    options = []
    if model in ("haiku", "sonnet", "opus"):
        try:
            from .ranking import load_models

            for entry in load_models():
                if entry.get("model") == model and entry.get("cli") == "claude":
                    raw = entry.get("effort") or []
                    options = [e for e in raw if isinstance(e, str)]
                    if options:
                        return options
        except Exception:
            pass
        return sorted(adapters_module.CLAUDE_EFFORTS)
    try:
        from .ranking import load_models

        for entry in load_models():
            if entry.get("model") == model:
                raw = entry.get("effort") or []
                options = [e for e in raw if isinstance(e, str)]
                break
    except Exception:
        options = []
    if options:
        return options
    variants = getattr(adapters_module, "_OPENCODE_VARIANTS", {}) or {}
    found = variants.get(model)
    if found:
        return sorted(found)
    return []


def _validate_effort_choice(model, effort, cli=None):
    """None when (model, effort) is supported; else an error message."""
    if effort is None:
        return None
    if effort not in ("low", "medium", "high", "xhigh", "max",
                       "minimal", "none"):
        return f"effort {effort!r} không hợp lệ"
    if model in ("haiku", "sonnet", "opus"):
        return None
    options = _validated_effort_options(model, cli)
    if effort in options:
        return None
    return (
        f"effort {effort!r} không được xác minh cho model {model!r}; "
        "chỉ dùng mặc định của nhà cung cấp hoặc chọn effort đã xác minh"
    )


def _render_project_block(project_name, branch, gate_commands):
    """[project] + [gates.unit] text written by the scaffold."""
    t = term
    lines = ["[project]"]
    lines.append(f"name = {_toml_string(project_name)}")
    if branch:
        lines.append(f"integration_branch = {_toml_string(branch)}")
    lines.append("")
    lines.append("[gates.unit]")
    rendered = ", ".join(_toml_string(c) for c in gate_commands)
    lines.append(f"commands = [{rendered}]")
    lines.append("cap_minutes = 5")
    return "\n".join(lines) + "\n"


def _init_scaffold(repo, project_name, branch=None, gate_commands=None,
                   existing_data=None):
    """Write the required harness structure if missing (never overwrite).

    ``branch``/``gate_commands`` come from local evidence or owner input;
    when either is falsy the scaffold still writes plan/AGENTS/CLAUDE/
    rules/reviewer files but leaves harness.toml *absent* for the roles
    writer (existing files are never overwritten, §9). Returns created.
    """
    created = []
    harness_dir = Path(repo) / "harness"
    harness_dir.mkdir(parents=True, exist_ok=True)
    harness_path = harness_dir / "harness.toml"
    existing_data = existing_data or {}
    if not harness_path.exists():
        if branch and gate_commands:
            harness_path.write_text(
                _render_project_block(project_name, branch, gate_commands),
                encoding="utf-8")
            created.append(str(harness_path))
        elif existing_data.get("project") or existing_data.get("gates"):
            # Preserve existing project/gates verbatim in the new file:
            # render exactly them, nothing invented.
            proj = existing_data.get("project") or {}
            name = proj.get("name") or project_name
            br = proj.get("integration_branch") or branch
            gates = existing_data.get("gates") or {}
            unit = gates.get("unit") or {}
            cmds = list(unit.get("commands") or []) if isinstance(unit, dict) else []
            if br and cmds:
                harness_path.write_text(
                    _render_project_block(name, br, cmds), encoding="utf-8")
                created.append(str(harness_path))
    plan_path = harness_dir / "plan.toml"
    if not plan_path.exists():
        plan_path.write_text(
            "# Plan for this project: add [[task]] entries, then run"
            " 'dh plan approve'.\n"
            "# Fields per task: id, title, deps, scope, gates, size,"
            " acceptance.\n",
            encoding="utf-8",
        )
        created.append(str(plan_path))
    agents_path = Path(repo) / "AGENTS.md"
    if not agents_path.exists():
        agents_path.write_text(
            "# AGENTS.md — devdeck-harness project\n\n"
            "This project is developed by the `dh` runner from an approved"
            " plan.\n"
            "Coders edit only their write scope; gates verify; an"
            " independent reviewer reviews.\n"
            "See docs/DESIGN.md in the harness repository for the rules.\n",
            encoding="utf-8",
        )
        created.append(str(agents_path))
    claude_path = Path(repo) / "CLAUDE.md"
    if not claude_path.exists():
        text = agents_path.read_text(encoding="utf-8") if agents_path.exists() else ""
        claude_path.write_text(
            text or "# CLAUDE.md — devdeck-harness project\n",
            encoding="utf-8",
        )
        created.append(str(claude_path))
    rules_dir = Path(repo) / ".claude" / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    rules_path = rules_dir / "harness.md"
    if not rules_path.exists():
        rules_path.write_text(
            "# Harness rules\n\n"
            "Follow docs/DESIGN.md §6. Never commit secrets. Gates are the"
            " source of truth, not a worker report.\n",
            encoding="utf-8",
        )
        created.append(str(rules_path))
    agents_dir = Path(repo) / ".claude" / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    reviewer_path = agents_dir / "reviewer.md"
    if not reviewer_path.exists():
        reviewer_path.write_text(
            "---\nname: reviewer\ndescription: Independent read-only"
            " reviewer\ntools: Read, Grep, Glob\n---\n"
            "You are an independent, read-only reviewer. Reply only with"
            " the review JSON schema. Never edit files.\n",
            encoding="utf-8",
        )
        created.append(str(reviewer_path))
    return created


def _toml_string(value):
    from .config import _toml_string as _ts

    return _ts(value)


def _effective_allow_clis(existing_allowed, selected):
    if selected is not None:
        return list(selected) if selected else None
    return list(existing_allowed) if existing_allowed else None


def _verify_config(repo, project_name, branch, gate_commands, roles,
                   coder_order, approved, effort, coder_effort,
                   allow_clis, allow_escalation, discovered=None):
    """Validate the full merged config before writing (§8). Returns text."""
    if not project_name:
        raise ConfigError("project.name: missing")
    if branch is None or branch == "":
        raise ConfigError("project.integration_branch: missing (owner phải chỉ định)")
    _b_ok, _b_reason = projectdetect_module.validate_integration_branch(
        repo, branch, allow_current_unborn=True)
    if not _b_ok:
        raise ConfigError(_b_reason)
    if not gate_commands:
        raise ConfigError("gates.unit.commands: missing (owner phải chỉ định chất lượng gate)")
    for cmd in gate_commands:
        if projectdetect_module.is_noop_gate(cmd):
            raise ConfigError(f"gates.unit.commands: no-op gate {cmd!r} bị cấm")
    reviewer = roles.get("reviewer")
    if reviewer is not None and reviewer not in ("haiku", "sonnet", "opus"):
        raise ConfigError(
            f"roles.reviewer {reviewer!r} không chạy được qua claude "
            "(chỉ haiku/sonnet/opus)")
    err = _validate_effort_choice(reviewer, (effort or {}).get("reviewer"), "claude")
    if err:
        raise ConfigError(err)
    for model_id, level in (coder_effort or {}).items():
        if level is None:
            continue
        err = _validate_effort_choice(model_id, level, _model_cli(model_id))
        if err:
            raise ConfigError(err)
    for role in ("planner", "supervisor"):
        level = (effort or {}).get(role)
        if level is not None:
            err = _validate_effort_choice(roles.get(role), level)
            if err:
                raise ConfigError(err)
    approved_pairs = {(e.get("cli"), e.get("model")) for e in approved or ()}
    catalog_pairs, catalog_models = _catalog_pairs()
    for model_id in coder_order or ():
        cli = _model_cli(model_id, discovered)
        if cli is None:
            raise ConfigError(f"coder {model_id!r}: không rõ CLI (chỉ chọn model đã phát hiện/danh mục)")
        if (cli, model_id) not in catalog_pairs and model_id not in catalog_models:
            if (cli, model_id) not in approved_pairs:
                raise ConfigError(
                    f"coder {model_id!r} chưa biết chi phí và chưa được "
                    "phê duyệt; không ghi gì.")
    text = _render_project_block(project_name, branch, list(gate_commands))
    merged = merge_roles_toml(
        text, roles, list(coder_order or []),
        approved_models=list(approved or []), effort=effort,
        coder_effort=coder_effort, allow_clis=allow_clis,
        review={"allow_sensitive_escalation": bool(allow_escalation)},
    )
    parsed = tomllib.loads(merged)  # must parse (else ConfigError via caller)
    load_harness_from_text = parsed  # parsed already; load_harness needs a file
    # Full semantic validation through the real loader on a temp string:
    # validate the shapes load_harness enforces, without touching disk.
    from .config import _load_roles, _load_efforts, _load_coder_chain, _load_review
    _load_roles(parsed)
    _load_efforts(parsed)
    _load_coder_chain(parsed)
    _load_review(parsed)
    return merged


def _final_review_text(proj, roles, coder_order, approved, effort,
                       coder_effort, allow_clis, allow_escalation,
                       gate_source=""):
    """Complete compact summary before any write (§8). Accurate to disk."""
    lines = [term.heading("Xem lại cấu hình cuối")]
    lines.append(term.heading("Project"))
    lines.append(f"  Tên: {term.sanitize(proj.get('name') or '(chưa đặt)')}")
    techs = ", ".join(term.sanitize(t.get("kind", "")) for t in proj.get("technologies", []) if t.get("kind"))
    lines.append(f"  Công nghệ: {techs or 'chưa rõ'}")
    lines.append(f"  Nhánh tích hợp: {term.sanitize(proj.get('branch') or '(chưa đặt)')}")
    cmds = proj.get("gate_commands") or []
    if cmds:
        lines.append(f"  Quality gate ({gate_source or 'đã cấu hình'}):")
        for c in cmds:
            lines.append(f"    - {term.sanitize(c)}")
    else:
        lines.append("  Quality gate: (chưa có — cần khai báo)")
    lines.append("  Gate chưa được chạy thử (unverified): dh init không chạy lệnh nào.")
    lines.append("")
    lines.append(term.heading("AI team"))
    catalog, _ = _catalog_pairs(), set()
    rows = []
    for role in ("planner", "reviewer", "supervisor"):
        model = roles.get(role)
        eff = (effort or {}).get(role) or "default"
        cli = _model_cli(model) if model else "—"
        cap = ("Adapter supported" if role == "reviewer" and model in ("haiku", "sonnet", "opus")
               else "chỉ cấu hình" if role in ("planner", "supervisor") else "—")
        rows.append([role, cli or "—", model or "(không có)", eff, cap, "—"])
    for i, model in enumerate(coder_order or [], 1):
        eff = (coder_effort or {}).get(model) or "default"
        rows.append(["coder", _model_cli(model) or "—", model, eff,
                     "Adapter supported" if _model_cli(model) in ("claude", "opencode", "agy", "ollama") else "Not integrated",
                     str(i)])
    lines.append(term.table(
        ["Vai trò", "CLI", "Model", "Effort", "Trạng thái", "Thứ tự"], rows))
    lines.append("")
    lines.append(term.heading("Chính sách"))
    lines.append(f"  Coder CLI được phép: {', '.join(allow_clis) if allow_clis else '(không giới hạn)'}")
    if approved:
        lines.append("  Model đã phê duyệt chi phí chưa rõ:")
        for e in approved:
            lines.append(f"    - {e.get('cli')}: {e.get('model')}")
    else:
        lines.append("  Model đã phê duyệt chi phí chưa rõ: (không có)")
    lines.append(
        "  Leo thang nhạy cảm lên opus: "
        + ("ĐÃ cho phép ([review].allow_sensitive_escalation = true)"
           if allow_escalation else
           "CHƯA cho phép — thay đổi nhạy cảm tạm dừng chờ quyết định"))
    lines.append("  Quyền: coder chỉ sửa trong write scope; gates là nguồn đúng duy nhất; không push.")
    lines.append("  Chi phí: độ mạnh model không suy ra giá; availability chưa xác minh được ghi rõ.")
    lines.append("  planner/supervisor: chỉ lưu cấu hình (chưa có consumer thực thi).")
    return "\n".join(lines)


def _init_preview_text(repo, args, roles, coder_order, approved, effort,
                       coder_effort, allow_sensitive_escalation,
                       config_only_note=True):
    """Back-compat preview (frozen tests match on lines); uses §8 review."""
    # Kept for internal callers; the §8 final review is the primary UI.
    lines = ["Cấu hình sẽ lưu:"]
    if roles.get("planner") is not None:
        lines.append(f"  planner   = {roles.get('planner')} (chỉ lưu cấu hình — chưa có consumer thực thi tự động)")
    else:
        lines.append("  planner   = (không có) (chỉ lưu cấu hình — chưa có consumer thực thi tự động)")
    if roles.get("reviewer") is not None:
        lines.append(f"  reviewer  = {roles.get('reviewer')}")
    else:
        lines.append("  reviewer  = (mặc định sonnet)")
    if roles.get("supervisor") is not None:
        lines.append(f"  supervisor= {roles.get('supervisor')} (chỉ lưu cấu hình — chưa có consumer thực thi tự động)")
    else:
        lines.append("  supervisor= (không có) (chỉ lưu cấu hình — chưa có consumer thực thi tự động)")
    lines.append(f"  coder_order = {', '.join(coder_order) if coder_order else '(không có)'}")
    for model in coder_order:
        eff = (coder_effort or {}).get(model)
        if eff:
            lines.append(f"    - {model} effort={eff}")
    if approved:
        lines.append("  approved_models (đã phê duyệt thủ công):")
        for entry in approved:
            lines.append(f"    - {entry.get('cli')}: {entry.get('model')}")
    lines.append(
        "  sensitive escalation: "
        + ("đã được phép ([review].allow_sensitive_escalation = true)"
           if allow_sensitive_escalation else
           "CHƯA được phép — thay đổi nhạy cảm sẽ tạm dừng chờ quyết định, không tự chuyển model")
    )
    lines.append(
        "  Quyền/nhiệm vụ: coder chỉ được sửa trong write scope của task;"
        " gates là nguồn đúng duy nhất; không push."
    )
    lines.append(
        "  Chi phí: độ mạnh model không suy ra giá; model chưa biết chi phí"
        " không bao giờ tự chọn."
    )
    return "\n".join(lines)


def _cancelled(msg="Đã huỷ; không ghi gì."):
    print(msg)
    return 130


def _init(args):
    """dh init — one-command first-run onboarding (T11 finalization)."""
    repo = Path(args.repo)
    harness_dir = repo / "harness"
    is_existing = harness_dir.exists() and (harness_dir / "harness.toml").exists()
    detected = detect_clis()
    existing_data = _harness_data_of(args.repo)
    existing_project = existing_data.get("project") or {}
    existing_gates = (existing_data.get("gates") or {}).get("unit") or {}
    proj_info = projectdetect_module.detect_project(args.repo)
    existing_name = existing_project.get("name") or proj_info.get("name")
    existing_branch = existing_project.get("integration_branch") or proj_info.get("branch")
    existing_gate_cmds = list(existing_gates.get("commands") or []) if isinstance(existing_gates, dict) else []
    if not existing_gate_cmds and not proj_info.get("proposed_gates"):
        # Evidence only: no invented gate. (Empty repo -> owner must supply.)
        pass
    proposed_cmds = [c for (_n, c, _s) in projectdetect_module.proposed_gate_commands(proj_info)]
    gate_source = "từ cấu hình hiện có" if existing_gate_cmds else (
        "đề xuất từ manifest (chưa xác minh)" if proposed_cmds else "chưa có")
    initial_gate_cmds = list(existing_gate_cmds or proposed_cmds)

    try:
        allowed_existing, existing_approved = _load_chain_extras(args)
    except ConfigError as exc:
        return _fail(f"init: {exc}")
    existing_roles, existing_order = _load_existing_roles(args)
    existing_effort = existing_data.get("effort") or {}
    existing_coder_effort = (existing_data.get("coder_chain") or {}).get("models") or {}
    existing_review = existing_data.get("review") or {}
    has_explicit_cli_flags = bool(
        getattr(args, "coder", None) or getattr(args, "reviewer", None)
        or getattr(args, "planner", None) or getattr(args, "supervisor", None)
        or getattr(args, "approve_model", None)
        or getattr(args, "allow_clis", None)
    )

    # --- banner: one compact inventory (§4) ---
    print("devdeck-harness — thiết lập lần đầu (dh init)")
    print("")
    if is_existing:
        print("Dự án đã có cấu hình harness. Mọi lựa chọn thủ công, journal"
              " và quyết định hiện có được giữ nguyên.")
    else:
        print(f"Dự án: {repo}")
    detected_names = [c.get("name") for c in detected if isinstance(c, dict)]
    unknown_auth = {c.get("name") for c in detected
                    if isinstance(c, dict) and c.get("logged_in") is None}
    # Authorized set: explicit flag, or interactive confirmation below.
    authorized = set(getattr(args, "allow_unverified_clis", None) or [])
    interactive = (not getattr(args, "yes", False)
                   and not getattr(args, "non_interactive", False))
    # First discovery pass (for the inventory); refined after authorization.
    known, unknown, unavailable, discovered, attempted, discovery_failed = (
        _init_discovery(args, detected, authorized=authorized))
    print(_environment_inventory(
        detected,
        {"planner": None, "reviewer": None, "supervisor": None,
         "coder_order": [], "unknown_models": unknown},
        known=known, unavailable=unavailable,
        discovery_failed=discovery_failed))
    print("Gợi ý đăng nhập: chạy lệnh đăng nhập của từng CLI (ví dụ"
          " 'claude auth login', 'opencode auth login') nếu chưa đăng nhập."
          " dh không đọc hay hiển thị bí mật xác thực.")
    print("")
    # Project facts from evidence (never invented).
    print(term.heading("Project (tự phát hiện)"))
    name_hint = f" (từ {proj_info.get('name_source')})" if proj_info.get("name") else ""
    print(f"  Tên: {term.sanitize(existing_name or '(chưa có)')}{name_hint}")
    tech_line = ", ".join(term.sanitize(t.get("kind", "?")) for t in proj_info.get("technologies", []))
    print(f"  Công nghệ: {tech_line or 'chưa rõ'}")
    if proj_info.get("is_repo"):
        if proj_info.get("branch"):
            print(f"  Nhánh hiện tại: {term.sanitize(proj_info['branch'])}")
        elif proj_info.get("detached"):
            print(term.warn("  HEAD rời rạc (detached): chưa có nhánh — cần chỉ định nhánh tích hợp."))
        else:
            print(term.warn("  Nhánh chưa đặt."))
    else:
        print(term.warn("  Không phải git repository: cần chỉ định nhánh tích hợp."))
    if initial_gate_cmds:
        print(f"  Gate đề xuất ({gate_source}, chưa chạy thử): {'; '.join(term.sanitize(c) for c in initial_gate_cmds)}")
    else:
        print(term.warn("  Chưa có gate nào được phát hiện: cần khai báo gate chất lượng."))
    print("")

    # No supported CLI at all -> honest instructions, nothing written.
    if not detected:
        print("Không phát hiện CLI AI nào được hỗ trợ. Cài đặt một trong:"
              " claude, opencode, codex, gemini, agy, kimi, aider, ollama;"
              " rồi đăng nhập, sau đó chạy lại 'dh init'.")
        print("Không tạo cấu hình nào; không chạy inference; không có fallback không an toàn.")
        return 1

    mode = getattr(args, "mode", None)
    if not interactive and mode is None:
        mode = "recommended"
    if interactive and mode is None and not has_explicit_cli_flags:
        print(term.heading("Chế độ thiết lập"))
        print("  1. Recommended — thứ hạng xác định, chỉ tổ hợp chạy được đã xác minh đăng nhập.")
        print("  2. Custom — tự chọn CLI được phép, coder chính/fallback, effort từng vai trò, reviewer, chính sách.")
        try:
            choice = _read_line("Chế độ [1]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
            return 130
        if choice in ("", "1"):
            mode = "recommended"
        elif choice == "2":
            mode = "custom"
        else:
            print(f"dh init: lựa chọn không hợp lệ {term.sanitize(choice)!r}; không ghi gì.")
            return 2
    if interactive and mode is None:
        mode = "custom" if has_explicit_cli_flags else "recommended"

    # Unknown-auth authorization (interactive only; never with --yes).
    if interactive and unknown_auth and not (authorized & unknown_auth):
        print(term.heading("CLI chưa xác minh đăng nhập"))
        for name in sorted(unknown_auth):
            print(f"  - {name}: không rõ trạng thái đăng nhập; sẽ không được gợi ý tự động.")
        try:
            ans = _read_line("Cho phép dùng CLI chưa xác minh đăng nhập này trong gợi ý? [n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
            return 130
        if ans in ("y", "yes", "true"):
            authorized |= set(unknown_auth)
            known, unknown, unavailable, discovered, attempted, discovery_failed = (
                _init_discovery(args, detected, authorized=authorized))

    # --- ranking (recommended source) ---
    try:
        allowed_models_for_rank = None
        if attempted and discovery_failed:
            from .ranking import load_models
            from . import detect as detect_module

            catalog = load_models()
            discoverable = set(getattr(detect_module, "_MODEL_COMMANDS", {}))
            allowed_models_for_rank = [
                e for e in catalog if e.get("cli") not in discoverable]
        ranked = rank_models(
            detected,
            journal_stats=_journal_stats(args),
            allowed_coder_clis=allowed_existing,
            models=allowed_models_for_rank,
            discovered_models=discovered if attempted else None,
            authorized_clis=authorized or None,
        )
    except Exception as exc:  # ranking must never crash init
        print(f"dh init: warning: gợi ý thất bại ({exc}); tiếp tục không có gợi ý.")
        ranked = {"planner": None, "reviewer": None, "supervisor": None,
                  "coder_order": [], "unknown_models": unknown}
    ranked.setdefault("unknown_models", unknown)

    # --- base selection: existing manual settings win; ranking fills gaps ---
    roles = {
        "planner": existing_roles.get("planner", ranked.get("planner")),
        "reviewer": existing_roles.get("reviewer", ranked.get("reviewer")),
        "supervisor": existing_roles.get("supervisor", ranked.get("supervisor")),
    }
    coder_order = list(existing_order or ranked.get("coder_order") or [])
    approved = list(existing_approved)
    effort = {k: existing_effort.get(k) for k in ("planner", "reviewer", "supervisor")}
    coder_effort = dict(existing_coder_effort)
    allow_escalation = bool(existing_review.get("allow_sensitive_escalation", False))
    allow_clis_sel = (list(allowed_existing) if allowed_existing else None)
    project_name = existing_name
    branch = existing_branch
    gate_commands = list(initial_gate_cmds)
    gate_touched = bool(existing_gate_cmds)

    def _branch_error(b):
        if not b:
            return "project.integration_branch: missing"
        ok, reason = projectdetect_module.validate_integration_branch(
            args.repo, b, allow_current_unborn=True)
        return None if ok else reason

    def _prompt_branch(current):
        """Interactive prompt: explain the error and retry (same path).

        The default kept on empty input is the last *valid* value (the
        original when valid); an invalid entry never becomes the new
        default, so pressing Enter after a typo re-offers the valid one.
        """
        valid_default = current if (current and not _branch_error(current)) else None
        while True:
            prompt = (f"Nhánh tích hợp [{valid_default}]: " if valid_default
                      else "Nhánh tích hợp (ví dụ main): ")
            try:
                raw = _read_line(prompt).strip()
            except (EOFError, KeyboardInterrupt):
                print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                raise
            if raw == "":
                if valid_default:
                    return valid_default
                print(term.error(
                    "dh init: project.integration_branch: missing;"
                    " nhập tên nhánh hiện có (ví dụ nhánh hiện tại)."))
                continue
            err = _branch_error(raw)
            if err is None:
                return raw
            print(term.error(f"dh init: {err}; nhập lại nhánh hợp lệ."))

    # --- CLI flags (automation) win over defaults when given ---
    if getattr(args, "project_name", None):
        try:
            validate_project_name(args.project_name)
        except ConfigError as exc:
            return _fail(f"init: {exc}")
        project_name = args.project_name
    if getattr(args, "integration_branch", None):
        branch = args.integration_branch
    if getattr(args, "gate", None):
        gate_commands = list(args.gate)
        gate_touched = True
    if getattr(args, "reviewer", None):
        roles["reviewer"] = args.reviewer
    if getattr(args, "planner", None):
        roles["planner"] = args.planner
    if getattr(args, "supervisor", None):
        roles["supervisor"] = args.supervisor
    if getattr(args, "coder", None):
        coder_order = list(args.coder)
    if getattr(args, "allow_clis", None):
        allow_clis_sel = list(args.allow_clis)
    if getattr(args, "approve_model", None):
        for model_id in args.approve_model:
            match = next(
                (e for e in (ranked.get("unknown_models") or [])
                 if e.get("model") == model_id), None)
            if match is None:
                print(f"dh init: cảnh báo: model {model_id!r} không nằm trong"
                      " danh sách model chưa biết đã phát hiện; không phê duyệt.")
                continue
            entry = {"cli": match["cli"], "model": match["model"]}
            if entry not in approved:
                approved.append(entry)
    if getattr(args, "effort_reviewer", None) is not None:
        effort["reviewer"] = args.effort_reviewer
    if getattr(args, "effort_planner", None) is not None:
        effort["planner"] = args.effort_planner
    if getattr(args, "effort_supervisor", None) is not None:
        effort["supervisor"] = args.effort_supervisor
    if getattr(args, "coder_effort", None):
        for pair in args.coder_effort:
            if "=" not in pair:
                return _fail(f"init: --coder-effort phải dạng MODEL=LEVEL ({pair!r})")
            model_id, level = pair.rsplit("=", 1)
            coder_effort[model_id] = level
    if getattr(args, "allow_sensitive_escalation", False):
        allow_escalation = True

    def _catalog_by_cli(cli_name):
        return [e for e in _catalog_entries() if e.get("cli") == cli_name]

    def _runnable_coder_options(cli_name):
        opts, seen = [], set()
        for e in _catalog_by_cli(cli_name):
            model = e.get("model")
            if not model or model in seen:
                continue
            seen.add(model)
            # A coder-position model: catalog role_fit coder OR a Claude
            # alias (aliases run through the Claude coder adapter).
            if (e.get("role_fit") or {}).get("coder") or model in ("haiku", "sonnet", "opus"):
                sub = "đã xác minh" if e.get("logged_in", True) is not False else ""
                opts.append({"value": model, "label": model, "sub": sub})
        # Discovered unknown-cost models for this CLI (approval-gated).
        for e in unknown or ():
            if e.get("cli") == cli_name and e.get("model") not in seen:
                seen.add(e.get("model"))
                opts.append({"value": e.get("model"),
                             "label": e.get("model"),
                             "sub": "cost chưa rõ — cần phê duyệt"})
        # Discovered known models of this CLI not yet listed.
        for e in known or ():
            if e.get("cli") == cli_name and e.get("model") not in seen:
                seen.add(e.get("model"))
                opts.append({"value": e.get("model"), "label": e.get("model"),
                             "sub": "đã phát hiện"})
        return opts

    def _is_unknown_cost(model, cli_name):
        catalog_pairs, catalog_models = _catalog_pairs()
        if (cli_name, model) in catalog_pairs or model in catalog_models:
            return False
        return any(e.get("model") == model and e.get("cli") == cli_name
                   for e in unknown or ())

    # Custom interactive selection (§5/§6): allow_clis → primary/fallback
    # coders (each: CLI, model, unknown-cost approval, effort) → reviewer
    # → planner/supervisor (config-only) → sensitive policy.
    if interactive and mode == "custom" and not has_explicit_cli_flags:
        try:
            # 1. Allowed coder CLIs (supported adapters only).
            supported_names = [n for n in detected_names
                               if _cli_capability(n)[0] and n != "fake"]
            if not supported_names:
                supported_names = [n for n in detected_names if n != "fake"]
            print(term.heading("1. Coder CLI được phép"))
            for i, n in enumerate(supported_names, 1):
                det = next((c for c in detected if isinstance(c, dict) and c.get("name") == n), {})
                print(f"  {i}. {n}  [{_AUTH_LABEL.get(det.get('logged_in'), 'không rõ')}]"
                      f"  {_cli_capability(n)[1]}")
            print("  Gõ số cách nhau bởi dấu phẩy, hoặc trống = mọi CLI hỗ trợ đã phát hiện.")
            try:
                raw = _read_line("  > ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                return 130
            if raw:
                picked = []
                for tok in [t.strip() for t in raw.split(",") if t.strip()]:
                    if tok.isdigit() and 1 <= int(tok) <= len(supported_names):
                        picked.append(supported_names[int(tok) - 1])
                    elif tok in supported_names:
                        picked.append(tok)
                    else:
                        print(term.error(f"dh init: CLI không hợp lệ {term.sanitize(tok)!r}; không ghi gì."))
                        return 2
                allow_clis_sel = picked or None
            allowed_set = set(allow_clis_sel) if allow_clis_sel else None

            # 2–4. Primary + ordered fallbacks, one picker at a time.
            def pick_one_coder(position_label, exclude):
                # CLI menu (supported + allowed only).
                cli_opts = []
                for n in supported_names:
                    if allowed_set is not None and n not in allowed_set:
                        continue
                    det = next((c for c in detected if isinstance(c, dict) and c.get("name") == n), {})
                    # Never auto-offer an unauthenticated CLI as runnable.
                    if det.get("logged_in") is False:
                        continue
                    cli_opts.append({"value": n, "label": n,
                                     "sub": _cli_capability(n)[1]})
                if not cli_opts:
                    print(term.error("  Không có CLI coder khả dụng (đã phát hiện hỗ trợ)."))
                    return _CANCEL
                cli_pick = _pick_numbered(
                    f"{position_label} — chọn CLI", cli_opts, allow_skip=False)
                if cli_pick is _CANCEL or cli_pick is None:
                    return _CANCEL
                cli_name = cli_pick
                model_opts = []
                for o in _runnable_coder_options(cli_name):
                    if o["value"] in exclude:
                        continue
                    model_opts.append(o)
                if not model_opts:
                    print(term.error("  CLI này không có model coder khả dụng."))
                    return _CANCEL
                model_pick = _pick_numbered(
                    f"{position_label} — chọn model ({cli_name})", model_opts)
                if model_pick is _CANCEL:
                    return _CANCEL
                if model_pick is None:
                    return None  # keep current for this position
                model_id = model_pick
                # Unknown-cost approval: per exact model, default No.
                if _is_unknown_cost(model_id, cli_name):
                    print(term.warn(
                        f"  Model {cli_name}: {model_id} — chi phí CHƯA được xác minh."))
                    try:
                        ans = _read_line(
                            f"  Phê duyệt model chính xác này? [n]: ").strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        raise
                    if ans not in ("y", "yes", "true"):
                        print("  Không phê duyệt; chọn lại model.")
                        return pick_one_coder(position_label, exclude)
                    entry = {"cli": cli_name, "model": model_id}
                    if entry not in approved:
                        approved.append(entry)
                eff = _pick_effort(model_id, cli_name,
                                   current=coder_effort.get(model_id),
                                   title=f"{position_label} — effort ({model_id})")
                if eff is _CANCEL:
                    return _CANCEL
                if eff is not None:
                    coder_effort[model_id] = eff
                return model_id

            print(term.heading("2. Coder chính và fallback (theo thứ tự)"))
            chosen, seen_models = [], set()
            existing_pos = list(coder_order)
            # Primary: keep existing/ranked by default (empty keeps).
            first = pick_one_coder("Coder chính", seen_models)
            if first is _CANCEL:
                print(term.sanitize("Đã huỷ; không ghi gì."))
                return 130
            if first:
                chosen.append(first)
                seen_models.add(first)
            elif existing_pos:
                chosen.append(existing_pos[0])
                seen_models.add(existing_pos[0])
            # Fallbacks.
            idx = 1
            while True:
                try:
                    ans = _read_line("  Thêm coder fallback nữa? [n]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                    return 130
                if ans not in ("y", "yes", "true"):
                    break
                nxt = pick_one_coder(f"Fallback {idx}", seen_models)
                if nxt is _CANCEL:
                    print("Đã huỷ; không ghi gì.")
                    return 130
                if nxt:
                    if nxt in seen_models:
                        print(term.error(f"  Trùng model {nxt!r}; bỏ qua (không thêm trùng)."))
                        continue
                    chosen.append(nxt)
                    seen_models.add(nxt)
                    idx += 1
            if chosen:
                coder_order = chosen
            # Reorder/remove current order (simple, explicit).
            if coder_order:
                print("  Thứ tự hiện tại: " + " → ".join(term.sanitize(m) for m in coder_order))
                try:
                    raw = _read_line(
                        "  Đổi thứ tự? Gõ số thứ tự mới cách nhau dấu phẩy"
                        " (trống = giữ nguyên): ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                    return 130
                if raw:
                    toks = [t.strip() for t in raw.split(",") if t.strip()]
                    if all(t.isdigit() for t in toks) and sorted(map(int, toks)) == list(range(1, len(coder_order) + 1)):
                        coder_order = [coder_order[int(t) - 1] for t in toks]

            # 5. Reviewer: ALL compatible Claude aliases (Haiku included),
            #    never restricted by role_fit recommendation metadata.
            print(term.heading("3. Reviewer (qua claude: haiku/sonnet/opus)"))
            rev_opts = [{"value": m, "label": m,
                         "sub": "effort: " + ", ".join(_validated_effort_options(m)) or ""}
                        for m in ("haiku", "sonnet", "opus")]
            rev_pick = _pick_numbered("Reviewer", rev_opts,
                                      current=roles.get("reviewer"))
            if rev_pick is _CANCEL:
                print("Đã huỷ; không ghi gì.")
                return 130
            if rev_pick:
                roles["reviewer"] = rev_pick
            if roles.get("reviewer"):
                eff = _pick_effort(roles["reviewer"], "claude",
                                   current=effort.get("reviewer"),
                                   title="Reviewer — effort")
                if eff is _CANCEL:
                    print("Đã huỷ; không ghi gì.")
                    return 130
                effort["reviewer"] = eff

            # 6. Planner/supervisor: configuration-only, skippable.
            for role in ("planner", "supervisor"):
                print(term.heading(
                    f"  {role.capitalize()} (chỉ lưu cấu hình — chưa có consumer thực thi)"))
                try:
                    ans = _read_line(
                        f"  Cấu hình {role} bây giờ? [n]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                    return 130
                if ans not in ("y", "yes", "true"):
                    continue
                # Any detected model (catalog + discovered), config-only.
                pool = []
                for e in _catalog_entries():
                    if e.get("model") and e.get("model") not in pool:
                        pool.append(e.get("model"))
                for e in (known or []) + (unknown or []):
                    m = e.get("model")
                    if m and m not in pool:
                        pool.append(m)
                if ranked.get(role) and ranked[role] not in pool:
                    pool.insert(0, ranked[role])
                opts = [{"value": m, "label": m} for m in pool]
                pick = _pick_numbered(role.capitalize(), opts,
                                      current=roles.get(role))
                if pick is _CANCEL:
                    print("Đã huỷ; không ghi gì.")
                    return 130
                if pick:
                    roles[role] = pick
                    eff = _pick_effort(pick, _model_cli(pick),
                                       current=effort.get(role),
                                       title=f"{role.capitalize()} — effort (chỉ lưu cấu hình)")
                    if eff is _CANCEL:
                        print("Đã huỷ; không ghi gì.")
                        return 130
                    effort[role] = eff

            # 7. Sensitive-review escalation policy (explicit, default No).
            print(term.heading("4. Chính sách leo thang nhạy cảm"))
            print("  Leo thang reviewer lên opus cho thay đổi nhạy cảm tốn thêm chi phí.")
            if allow_escalation:
                print("  Hiện tại: ĐÃ cho phép.")
            else:
                print("  Hiện tại: CHƯA cho phép (thay đổi nhạy cảm sẽ tạm dừng).")
            try:
                ans = _read_line("  Cho phép leo thang lên opus? [n]: ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                return 130
            if ans in ("y", "yes", "true"):
                allow_escalation = True
        except (EOFError, KeyboardInterrupt):
            print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
            return 130

    # Recommended interactive editing (§5): show exact picks, allow edits.
    if interactive and mode == "recommended" and not has_explicit_cli_flags:
        print(term.heading("Gợi ý (Recommended)"))
        print("  Planner (chỉ cấu hình): " + term.sanitize(roles.get("planner") or "(không có)"))
        print("  Reviewer (chạy được): " + term.sanitize(roles.get("reviewer") or "(không có)"))
        print("  Supervisor (chỉ cấu hình): " + term.sanitize(roles.get("supervisor") or "(không có)"))
        print("  Coder order: " + (", ".join(term.sanitize(m) for m in coder_order) or "(không có)"))
        try:
            ans = _read_line("  Sửa gợi ý này? [n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
            return 130
        if ans in ("y", "yes", "true"):
            # Delegate to the same numbered pickers (custom flow, no flags).
            return _init_recommended_edit(
                args, detected, ranked, roles, coder_order, approved,
                effort, coder_effort, allow_escalation, allow_clis_sel,
                project_name, branch, gate_commands, gate_source,
                existing_data)

    # Project settings: ask only for what evidence/existing config lacks.
    if interactive:
        try:
            if not project_name:
                raw = _read_line("Tên project: ").strip()
                if raw:
                    project_name = raw
            else:
                raw = _read_line(f"Tên project [{project_name}]: ").strip()
                if raw:
                    project_name = raw
            branch = _prompt_branch(branch)  # explains + retries on error
            if not gate_commands:
                print(term.warn("  Chưa có gate được phát hiện. Nhập lệnh gate thật"
                                " (ví dụ: npm test) — không dùng lệnh no-op."))
                raw = _read_line("Lệnh gate: ").strip()
                if raw:
                    if projectdetect_module.is_noop_gate(raw):
                        print(term.error("dh init: lệnh no-op không được dùng làm gate; không ghi gì."))
                        return 2
                    gate_commands = [raw]
                    gate_touched = True
                    gate_source = "người dùng nhập"
            elif not gate_touched and proposed_cmds:
                try:
                    ans = _read_line(
                        f"Dùng gate đề xuất ({'; '.join(term.sanitize(c) for c in gate_commands)})? [y/N]: "
                    ).strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                    return 130
                if ans in ("y", "yes", "true"):
                    gate_touched = True
                elif ans in ("", "n", "no", "false"):
                    # Declined proposal: owner must supply a real gate.
                    raw = _read_line("Lệnh gate thay thế: ").strip()
                    if raw and not projectdetect_module.is_noop_gate(raw):
                        gate_commands = [raw]
                        gate_source = "người dùng nhập"
                        gate_touched = True
                    else:
                        gate_commands = []
                        gate_source = "chưa có"
        except (EOFError, KeyboardInterrupt):
            print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
            return 130

    # Non-interactive preview (no --yes): show the review, write nothing.
    # Missing essentials are reported, not invented (§9).
    if not interactive and not getattr(args, "yes", False):
        proj_for_review = {
            "name": project_name, "branch": branch,
            "technologies": proj_info.get("technologies", []),
            "gate_commands": gate_commands,
        }
        print("")
        print(_final_review_text(
            proj_for_review, roles, coder_order, approved, effort,
            coder_effort,
            _effective_allow_clis(allowed_existing, allow_clis_sel),
            allow_escalation, gate_source=gate_source))
        missing = []
        if not project_name:
            missing.append("Tên project")
        branch_err = _branch_error(branch) if branch else "missing"
        if not branch:
            missing.append("nhánh tích hợp (integration_branch)")
        elif branch_err:
            missing.append(f"nhánh tích hợp (integration_branch): {branch_err}")
        if not gate_commands:
            missing.append("lệnh quality gate")
        if missing:
            print(term.warn("Thiếu thông tin thiết yếu: " + ", ".join(missing)
                            + " — bổ sung bằng --project-name /"
                            " --integration-branch / --gate rồi chạy lại."))
        print("Chế độ không tương tác: chỉ xem trước, không ghi."
              " Dùng --yes để ghi cấu hình đã chọn.")
        # Reject (no writes) when the branch itself is invalid, even in
        # preview mode, so callers never proceed on a bad preview.
        if branch and branch_err:
            return 2
        return 0

    # Non-interactive --yes: reject an invalid branch before any write.
    if not interactive and branch:
        _b_err = _branch_error(branch)
        if _b_err:
            print(term.error(f"dh init: {_b_err}; không ghi gì."))
            return 2

    # --- validation before writing (never burn budget, never infer) ---
    try:
        merged_text = _verify_config(
            args.repo, project_name, branch, gate_commands, roles,
            coder_order, approved, effort, coder_effort,
            _effective_allow_clis(allowed_existing, allow_clis_sel),
            allow_escalation, discovered=discovered)
    except (ConfigError, tomllib.TOMLDecodeError) as exc:
        print(term.error(f"dh init: {exc}; không ghi gì."))
        return 2

    proj_for_review = {
        "name": project_name, "branch": branch,
        "technologies": proj_info.get("technologies", []),
        "gate_commands": gate_commands,
    }
    print("")
    print(_final_review_text(
        proj_for_review, roles, coder_order, approved, effort, coder_effort,
        _effective_allow_clis(allowed_existing, allow_clis_sel),
        allow_escalation, gate_source=gate_source))

    if interactive:
        while True:
            print(term.heading("Xác nhận"))
            print("  1. Confirm and save")
            print("  2. Edit project settings")
            print("  3. Edit AI configuration")
            print("  4. Edit permissions and cost policy")
            print("  5. Cancel")
            try:
                choice = _read_line("Chọn [1]: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                return 130
            if choice in ("", "1"):
                break
            if choice == "5":
                print("Đã huỷ; không ghi gì. Cấu hình cũ (nếu có) giữ nguyên.")
                return 130
            if choice == "2":
                # Edit project settings, then re-review (loop).
                try:
                    raw = _read_line(f"Tên project [{project_name}]: ").strip()
                    if raw:
                        project_name = raw
                    branch = _prompt_branch(branch)
                    raw = _read_line("Lệnh gate (trống = giữ): ").strip()
                    if raw and not projectdetect_module.is_noop_gate(raw):
                        gate_commands = [raw]
                        gate_source = "người dùng nhập"
                except (EOFError, KeyboardInterrupt):
                    print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                    return 130
                try:
                    merged_text = _verify_config(
                        args.repo, project_name, branch, gate_commands,
                        roles, coder_order, approved, effort, coder_effort,
                        _effective_allow_clis(allowed_existing, allow_clis_sel),
                        allow_escalation, discovered=discovered)
                except (ConfigError, tomllib.TOMLDecodeError) as exc:
                    print(term.error(f"dh init: {exc}; không ghi gì."))
                    return 2
                proj_for_review = {
                    "name": project_name, "branch": branch,
                    "technologies": proj_info.get("technologies", []),
                    "gate_commands": gate_commands,
                }
                print(_final_review_text(
                    proj_for_review, roles, coder_order, approved, effort,
                    coder_effort,
                    _effective_allow_clis(allowed_existing, allow_clis_sel),
                    allow_escalation, gate_source=gate_source))
                continue
            if choice == "3":
                # AI configuration edits reuse the flag-free custom pickers:
                # cheapest correct path = re-run the custom block by
                # delegating to the edit helper with current state.
                edited = _init_recommended_edit(
                    args, detected, ranked, roles, coder_order, approved,
                    effort, coder_effort, allow_escalation, allow_clis_sel,
                    project_name, branch, gate_commands, gate_source,
                    existing_data, _from_final_review=True)
                if edited is _CANCEL:
                    print("Đã huỷ; không ghi gì.")
                    return 130
                if isinstance(edited, int):
                    return edited
                (roles, coder_order, approved, effort, coder_effort,
                 allow_escalation, allow_clis_sel) = edited
                try:
                    merged_text = _verify_config(
                        args.repo, project_name, branch, gate_commands,
                        roles, coder_order, approved, effort, coder_effort,
                        _effective_allow_clis(allowed_existing, allow_clis_sel),
                        allow_escalation, discovered=discovered)
                except (ConfigError, tomllib.TOMLDecodeError) as exc:
                    print(term.error(f"dh init: {exc}; không ghi gì."))
                    return 2
                proj_for_review = {
                    "name": project_name, "branch": branch,
                    "technologies": proj_info.get("technologies", []),
                    "gate_commands": gate_commands,
                }
                print(_final_review_text(
                    proj_for_review, roles, coder_order, approved, effort,
                    coder_effort,
                    _effective_allow_clis(allowed_existing, allow_clis_sel),
                    allow_escalation, gate_source=gate_source))
                continue
            if choice == "4":
                print(term.heading("Chính sách"))
                print("  Leo thang nhạy cảm lên opus tốn thêm chi phí.")
                try:
                    ans = _read_line("  Cho phép leo thang? [n]: ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
                    return 130
                allow_escalation = ans in ("y", "yes", "true")
                try:
                    merged_text = _verify_config(
                        args.repo, project_name, branch, gate_commands,
                        roles, coder_order, approved, effort, coder_effort,
                        _effective_allow_clis(allowed_existing, allow_clis_sel),
                        allow_escalation, discovered=discovered)
                except (ConfigError, tomllib.TOMLDecodeError) as exc:
                    print(term.error(f"dh init: {exc}; không ghi gì."))
                    return 2
                proj_for_review = {
                    "name": project_name, "branch": branch,
                    "technologies": proj_info.get("technologies", []),
                    "gate_commands": gate_commands,
                }
                print(_final_review_text(
                    proj_for_review, roles, coder_order, approved, effort,
                    coder_effort,
                    _effective_allow_clis(allowed_existing, allow_clis_sel),
                    allow_escalation, gate_source=gate_source))
                continue
            print(term.error(f"dh init: lựa chọn không hợp lệ {term.sanitize(choice)!r}; không ghi gì."))
            return 2
    elif not getattr(args, "yes", False):
        # --non-interactive without --yes: preview only, never write.
        print("Chế độ không tương tác: chỉ xem trước, không ghi."
              " Dùng --yes để ghi cấu hình đã chọn.")
        return 0

    # --- scaffold (never overwrites) + atomic config write ---
    created = _init_scaffold(
        args.repo, project_name, branch=branch,
        gate_commands=gate_commands, existing_data=existing_data)
    for path in created:
        print(f"Đã tạo {path}")
    try:
        write_roles(
            _harness_path(args.repo),
            roles,
            coder_order,
            approved_models=approved,
            effort=effort,
            coder_effort=coder_effort,
            allow_clis=_effective_allow_clis(allowed_existing, allow_clis_sel),
            review={"allow_sensitive_escalation": bool(allow_escalation)},
        )
    except OSError as exc:
        return _fail(f"init: {exc}")
    print("")
    print(term.ok("Đã ghi harness/harness.toml."))
    print("Lưu ý: planner/supervisor chỉ lưu cấu hình — chưa có consumer"
          " thực thi tự động (không tự chạy). Reviewer/coder mới áp dụng được.")
    print("Tiếp theo: tạo hoặc sửa harness/plan.toml, rồi chạy"
          " 'dh plan approve --start'.")
    return 0


def _init_recommended_edit(args, detected, ranked, roles, coder_order,
                           approved, effort, coder_effort, allow_escalation,
                           allow_clis_sel, project_name, branch,
                           gate_commands, gate_source, existing_data,
                           _from_final_review=False):
    """Edit a Recommended selection before saving (numbered pickers).

    Returns the edited tuple, _CANCEL, or an exit code (130 on EOF).
    Kept small: reviewer + coder chain + sensitive policy only; the
    project block is edited from the final-review loop separately.
    """
    try:
        print(term.heading("Sửa gợi ý"))
        rev_opts = [{"value": m, "label": m} for m in ("haiku", "sonnet", "opus")]
        pick = _pick_numbered("Reviewer", rev_opts, current=roles.get("reviewer"))
        if pick is _CANCEL:
            return _CANCEL
        if pick:
            roles = dict(roles)
            roles["reviewer"] = pick
            eff = _pick_effort(pick, "claude", current=effort.get("reviewer"))
            if eff is _CANCEL:
                return _CANCEL
            effort = dict(effort)
            effort["reviewer"] = eff
        # Coder order: keep, or rebuild via the primary/fallback flow is
        # heavy; offer explicit reorder by typed positions.
        if coder_order:
            print("  Coder order hiện tại: " + " → ".join(term.sanitize(m) for m in coder_order))
            raw = _read_line("  Đổi thứ tự (số, cách nhau dấu phẩy; trống = giữ): ").strip()
            if raw:
                toks = [t.strip() for t in raw.split(",") if t.strip()]
                if all(t.isdigit() for t in toks) and sorted(map(int, toks)) == list(range(1, len(coder_order) + 1)):
                    coder_order = [coder_order[int(t) - 1] for t in toks]
        ans = _read_line("  Cho phép leo thang nhạy cảm lên opus? [n]: ").strip().lower()
        allow_escalation = ans in ("y", "yes", "true")
    except (EOFError, KeyboardInterrupt):
        print("\nĐã huỷ do hết đầu vào (EOF); không ghi gì.")
        return 130
    return (roles, coder_order, approved, effort, coder_effort,
            allow_escalation, allow_clis_sel)


def _stop(args):
    try:
        harness = _load(args.repo)
    except (ConfigError, OSError) as exc:
        return _fail(exc)
    try:
        state = _resolve_state(args, harness, mutating=True)
    except _StateOwnershipError as exc:
        return _fail(exc)
    request_stop(state)
    print("stop requested")
    return 0


class _Refused(Exception):
    pass


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _admin_state(args, *, mutating):
    """Shared resolution for status/admin; explicit --state-dir also checks.

    Without --state-dir this needs harness.toml (project name for the
    human-readable prefix); with --state-dir it must not — status/admin
    on an explicit dir previously skipped loading entirely. Ownership is
    still enforced: a foreign explicit dir is refused, never read/written.
    """
    if getattr(args, "state_dir", None):
        state = os.path.expanduser(args.state_dir)
        try:
            harness = load_harness(_harness_path(args.repo))
        except (ConfigError, OSError):
            harness = None
        _check_owner(args, state, harness, mutating=mutating)
        return state
    return _resolve_state(
        args, load_harness(_harness_path(args.repo)), mutating=mutating
    )


def _lock(state):
    fd = os.open(os.path.join(state, "lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _unlock(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _backup(conn, state):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )
    target = os.path.join(state, f"journal-backup-{stamp}.db")
    dest = sqlite3.connect(target)
    try:
        conn.backup(dest)
    finally:
        dest.close()


def _require_task(conn, task):
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task,)).fetchone() is None:
        raise _Refused(f"unknown task {task}")


def _event(conn, task, kind, detail):
    conn.execute(
        "INSERT INTO events (actor, task, kind, detail) VALUES (?, ?, ?, ?)",
        ("supervisor", task, kind, detail),
    )


def _grant(conn, args):
    _require_task(conn, args.task)
    if conn.execute(
        "SELECT 1 FROM events WHERE task = ? AND kind = 'grant'", (args.task,)
    ).fetchone():
        raise _Refused(f"task {args.task} was already granted")
    budget = conn.execute(
        "SELECT attempt_budget FROM tasks WHERE id = ?", (args.task,)
    ).fetchone()[0]
    conn.execute(
        "UPDATE tasks SET attempt_budget = attempt_budget + 1, updated_at = ?"
        " WHERE id = ?",
        (_now(), args.task),
    )
    _event(conn, args.task, "grant", f"attempt budget {budget} -> {budget + 1}")


def _accept(conn, args):
    _require_task(conn, args.task)
    latest = conn.execute(
        "SELECT gate_runs.result FROM gate_runs"
        " JOIN attempts ON gate_runs.attempt = attempts.id"
        " WHERE attempts.task = ? ORDER BY gate_runs.id DESC LIMIT 1",
        (args.task,),
    ).fetchone()
    if latest is None or latest[0] != "PASS":
        raise _Refused("accept refused: latest gate run is not PASS")
    conn.execute(
        "UPDATE tasks SET status = 'DONE', evidence = ?, updated_at = ?"
        " WHERE id = ?",
        (args.evidence, _now(), args.task),
    )
    _event(conn, args.task, "accept", args.evidence)


def _block(conn, args):
    _require_task(conn, args.task)
    conn.execute(
        "UPDATE tasks SET status = 'BLOCKED', blocked_reason = ?, updated_at = ?"
        " WHERE id = ?",
        (args.reason, _now(), args.task),
    )
    _event(conn, args.task, "block", args.reason)


def _note(conn, args):
    _require_task(conn, args.task)
    _event(conn, args.task, "note", args.text)


def _requeue(conn, args):
    _require_task(conn, args.task)
    if args.candidate is None:
        conn.execute(
            "UPDATE tasks SET status = 'TODO', blocked_reason = NULL,"
            " decision_id = NULL, updated_at = ? WHERE id = ?",
            (_now(), args.task),
        )
    else:
        conn.execute(
            "UPDATE tasks SET status = 'TODO', candidate = ?, blocked_reason = NULL,"
            " decision_id = NULL, updated_at = ? WHERE id = ?",
            (args.candidate, _now(), args.task),
        )
    _event(conn, args.task, "requeue", args.candidate or "requeued")


def _print_status(data):
    print(f"schema version {data['schema_version']}")
    if not data["tasks"]:
        print("tasks: none")
    else:
        print("tasks:")
        for task in data["tasks"]:
            print(
                f"  {task['id']}  {task['status']}  {task['title']}"
                f"  ({task['attempts_counted']}/{task['attempt_budget']} counted)"
            )
            for attempt in task["attempts"]:
                print(
                    f"    attempt {attempt['n']}: role={attempt['role']}"
                    f" provider={attempt['provider']} model={attempt['model']}"
                    f" outcome={attempt['outcome']}"
                    f" counted={attempt['counted']}"
                )
    if not data["decisions"]:
        print("open decisions: none")
    else:
        print("open decisions:")
        for decision in data["decisions"]:
            print(
                f"  {decision['id']}  task={decision['task']}"
                f"  kind={decision['kind']}"
            )


def _status(args):
    # Read-only by contract (F-03): status must never create, migrate, or
    # claim ownership of a journal. A pre-migration database is reported as
    # it is (snapshot handles missing columns/truthful version); the next
    # mutating command (run/admin) performs the migration after its own
    # ownership check, with a backup (_admin) or schema-additive writes.
    try:
        state = _admin_state(args, mutating=False)
    except (ConfigError, OSError, _StateOwnershipError) as exc:
        return _fail(exc)
    path = os.path.join(state, "journal.db")
    if os.path.exists(path):
        conn = None
        try:
            conn = connect_readonly(path)
            data = snapshot(conn)
        except sqlite3.Error as exc:
            return _fail(f"status: {exc}")
        finally:
            if conn is not None:
                conn.close()
    else:
        data = {"schema_version": SCHEMA_VERSION, "tasks": [], "decisions": []}
    if args.json:
        print(json.dumps(data, sort_keys=True, indent=2))
    else:
        _print_status(data)
    return 0


def _unit_active(unit):
    try:
        result = subprocess.run(
            ["systemctl", "--user", "is-active", "--quiet", unit],
            timeout=10,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _wake_run(argv):
    try:
        subprocess.run(argv, timeout=300, stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        # The wake still counts against the daily limit.
        print(f"dh watchdog: wake failed: {exc}", file=sys.stderr)


def _watchdog(args):
    if not args.once:
        print("usage: dh watchdog --once [--wake]", file=sys.stderr)
        return 64
    try:
        with open(_harness_path(args.repo), "rb") as f:
            raw = tomllib.load(f)
        try:
            state = _resolve_state(args, raw, mutating=True)
        except _StateOwnershipError as exc:
            return _fail(f"watchdog: {exc}")
        os.makedirs(state, exist_ok=True)
        # Same identity as scripts/start.sh: dh-run-<basename>-<fingerprint>
        # (sha256(realpath)[:16]). Same-basename repos must not wake/control
        # each other's runner unit.
        _, _fp = _repo_identity(args.repo)
        _base = re.sub(
            r"[^A-Za-z0-9_-]+", "", os.path.basename(os.path.abspath(args.repo))
        ) or "project"
        unit = f"dh-run-{_base}-{_fp}"
        conn = connect(os.path.join(state, "journal.db"))
    except (OSError, tomllib.TOMLDecodeError, KeyError, sqlite3.Error) as exc:
        return _fail(f"watchdog: {exc}")
    try:
        raised = watchdog_module.run_once(
            conn,
            state,
            raw,
            datetime.datetime.now(datetime.timezone.utc),
            unit_active=lambda: _unit_active(unit),
            free_gb=lambda: shutil.disk_usage(state).free / 1e9,
            leftover_pids=lambda: {},
            notify=watchdog_module.notify_desktop,
            wake_run=_wake_run,
            wake_flag=args.wake,
        )
    except (OSError, sqlite3.Error) as exc:
        return _fail(f"watchdog: {exc}")
    finally:
        conn.close()
    for kind, key, detail in raised:
        print(f"alarm {kind} {key or '-'}: {detail}")
    return 0


def _admin(args, action):
    try:
        state = _admin_state(args, mutating=True)
    except (ConfigError, OSError, _StateOwnershipError) as exc:
        return _fail(exc)
    os.makedirs(state, exist_ok=True)
    fd = _lock(state)
    if fd is None:
        return _fail("state directory is locked")
    conn = None
    try:
        conn = connect(os.path.join(state, "journal.db"))
        _backup(conn, state)
        try:
            action(conn, args)
        except _Refused as exc:
            conn.rollback()
            return _fail(exc)
        conn.commit()
        return 0
    finally:
        if conn is not None:
            conn.close()
        _unlock(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dh")
    parser.add_argument("--repo", default=os.getcwd(), help="repository path")
    parser.add_argument(
        "--state-dir",
        default=os.environ.get("DH_STATE_DIR"),
        help="state directory",
    )
    subs = parser.add_subparsers(dest="command")
    for name, text in COMMANDS.items():
        sub = subs.add_parser(name, help=text)
        sub.set_defaults(handler=_not_implemented(name))

    subs.choices["plan"].set_defaults(handler=None)
    plan_subs = subs.choices["plan"].add_subparsers(dest="plan_command")
    for name, text in PLAN_COMMANDS.items():
        sub = plan_subs.add_parser(name, help=text)
        handler = _plan_digest if name == "digest" else _plan_approve
        sub.set_defaults(handler=handler)
        if name == "approve":
            sub.add_argument(
                "--start", action="store_true",
                help="start the runner after a successful approval",
            )
            sub.set_defaults(start=False)

    subs.choices["run"].set_defaults(handler=_run)
    subs.choices["stop"].set_defaults(handler=_stop)
    subs.choices["canary"].set_defaults(handler=lambda args: run_canary())

    subs.choices["setup"].add_argument(
        "--yes", action="store_true", help="accept the suggestions and write them"
    )
    subs.choices["setup"].add_argument(
        "--approve-model",
        action="append",
        default=[],
        metavar="MODEL_ID",
        help="explicitly approve a discovered unknown model (repeatable)",
    )
    subs.choices["setup"].add_argument(
        "--allow-unverified-clis",
        action="append",
        default=[],
        metavar="CLI",
        help="explicitly authorize a detected CLI with unknown authentication",
    )
    subs.choices["setup"].add_argument(
        "--non-interactive",
        action="store_true",
        help="never read stdin (preview only unless --yes)",
    )
    subs.choices["setup"].set_defaults(handler=_setup)

    subs.choices["init"].add_argument(
        "--yes", action="store_true", help="confirm the shown configuration"
    )
    subs.choices["init"].add_argument(
        "--non-interactive", action="store_true",
        help="never read stdin (preview only unless --yes)",
    )
    subs.choices["init"].add_argument(
        "--mode", choices=["recommended", "custom"], default=None,
        help="setup mode (default: ask interactively, recommended otherwise)",
    )
    subs.choices["init"].add_argument("--project-name", default=None)
    subs.choices["init"].add_argument("--integration-branch", default=None)
    subs.choices["init"].add_argument("--gate", action="append", default=[])
    subs.choices["init"].add_argument("--allow-clis", action="append", default=[])
    subs.choices["init"].add_argument("--allow-unverified-clis", action="append", default=[])
    subs.choices["init"].add_argument("--reviewer", default=None)
    subs.choices["init"].add_argument("--planner", default=None)
    subs.choices["init"].add_argument("--supervisor", default=None)
    subs.choices["init"].add_argument("--coder", action="append", default=[])
    subs.choices["init"].add_argument("--approve-model", action="append", default=[])
    subs.choices["init"].add_argument("--effort-reviewer", default=None)
    subs.choices["init"].add_argument("--effort-planner", default=None)
    subs.choices["init"].add_argument("--effort-supervisor", default=None)
    subs.choices["init"].add_argument("--coder-effort", action="append", default=[])
    subs.choices["init"].add_argument(
        "--allow-sensitive-escalation", action="store_true",
        help="explicitly authorise opus escalation for sensitive changes",
    )
    subs.choices["init"].set_defaults(handler=_init)

    subs.choices["watchdog"].add_argument(
        "--once", action="store_true", help="check once and exit"
    )
    subs.choices["watchdog"].add_argument(
        "--wake", action="store_true", help="allow a supervisor wake (max 3 per day)"
    )
    subs.choices["watchdog"].set_defaults(handler=_watchdog)

    subs.choices["status"].add_argument(
        "--json", action="store_true", help="print stable JSON"
    )
    subs.choices["status"].set_defaults(handler=_status)

    subs.choices["grant"].add_argument("task")
    subs.choices["grant"].set_defaults(handler=lambda a: _admin(a, _grant))
    subs.choices["accept"].add_argument("task")
    subs.choices["accept"].add_argument("--evidence", required=True)
    subs.choices["accept"].set_defaults(handler=lambda a: _admin(a, _accept))
    subs.choices["block"].add_argument("task")
    subs.choices["block"].add_argument("--reason", required=True)
    subs.choices["block"].set_defaults(handler=lambda a: _admin(a, _block))
    subs.choices["note"].add_argument("task")
    subs.choices["note"].add_argument("text")
    subs.choices["note"].set_defaults(handler=lambda a: _admin(a, _note))
    subs.choices["requeue"].add_argument("task")
    subs.choices["requeue"].add_argument("--candidate")
    subs.choices["requeue"].set_defaults(handler=lambda a: _admin(a, _requeue))

    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    return handler(args)
