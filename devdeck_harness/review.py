import fnmatch
import hashlib
import json
import os
import shutil
import stat
import tempfile
import tomllib

from .adapters import _run_process

REVIEW_MODEL = "sonnet"
SENSITIVE_MODEL = "opus"
ALLOWED_TOOLS = "Read,Grep,Glob"
DISALLOWED_TOOLS = "Edit,Write,Bash,NotebookEdit"

REVIEW_SCHEMA = {
    "verdict": {"type": "str", "enum": ["ACCEPT", "REPAIR"]},
    "findings": {
        "type": "list",
        "items": {
            "id": {"type": "str"},
            "severity": {"type": "str", "enum": ["BLOCKING", "NON_BLOCKING"]},
            "category": {
                "type": "str",
                "enum": ["ITEM", "REGRESSION", "SECURITY", "OTHER"],
            },
            "acceptance_item": {"type": ["str", "null"]},
            "file": {"type": ["str", "null"]},
            "text": {"type": "str", "min_length": 1},
        },
    },
    "summary": {"type": "str"},
}


def review_json_schema():
    """JSON Schema (draft-07 style) equivalent to REVIEW_SCHEMA, for claude --json-schema."""
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["ACCEPT", "REPAIR"]},
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "severity": {
                            "type": "string",
                            "enum": ["BLOCKING", "NON_BLOCKING"],
                        },
                        "category": {
                            "type": "string",
                            "enum": ["ITEM", "REGRESSION", "SECURITY", "OTHER"],
                        },
                        "acceptance_item": {"type": ["string", "null"]},
                        "file": {"type": ["string", "null"]},
                        "text": {"type": "string", "minLength": 1},
                    },
                    "required": [
                        "id",
                        "severity",
                        "category",
                        "acceptance_item",
                        "file",
                        "text",
                    ],
                },
            },
            "summary": {"type": "string"},
        },
        "required": ["verdict", "findings", "summary"],
    }


def build_review_prompt(task_title, acceptance_text, changed_paths, coder_brief):
    """Prompt for the reviewer: its role, the acceptance items and the coder brief."""
    paths = "\n".join(f"- {path}" for path in changed_paths) or "- (none)"
    return (
        "You are an independent, read-only reviewer of the files in your current "
        "directory. You did not write this code. Do not edit anything.\n"
        f"\nTask: {task_title}\n"
        "\nAcceptance items (the frozen criteria for this task):\n"
        f"{acceptance_text}\n"
        "\nChanged paths:\n"
        f"{paths}\n"
        "\nRules:\n"
        "- Mark a finding BLOCKING only if it breaks a listed acceptance item (put that"
        " item's text in acceptance_item), is a regression, or is a security issue.\n"
        "- Everything else is NON_BLOCKING.\n"
        "- verdict is ACCEPT when there is no BLOCKING finding, otherwise REPAIR.\n"
        "- Reply only with the JSON object of the schema, no prose.\n"
        "\nTask brief given to the coder:\n"
        f"{coder_brief}\n"
    )


def _matches(value, type_name):
    if type_name == "str":
        return isinstance(value, str)
    if type_name == "null":
        return value is None
    if type_name == "list":
        return isinstance(value, list)
    return False


def _check(value, spec, label):
    types = spec.get("type")
    if types is not None:
        if not isinstance(types, list):
            types = [types]
        if not any(_matches(value, name) for name in types):
            return f"{label}: wrong type"
    if "enum" in spec and value not in spec["enum"]:
        return f"{label}: must be one of {spec['enum']}"
    minimum = spec.get("min_length")
    if minimum is not None and isinstance(value, str) and len(value) < minimum:
        return f"{label}: empty string"
    if "items" in spec and isinstance(value, list):
        for element in value:
            error = _check_fields(element, spec["items"], label)
            if error:
                return error
    return None


def _check_fields(value, fields, label):
    if not isinstance(value, dict):
        return f"{label}: not an object"
    for key, spec in fields.items():
        if key not in value:
            return f"{label}.{key}: missing"
        error = _check(value[key], spec, f"{label}.{key}")
        if error:
            return error
    return None


def parse_review(stdout):
    """Validate the reviewer's CLI reply; unknown extra fields are allowed."""
    if not stdout or not stdout.strip():
        return {"status": "UNAVAILABLE", "reason": "empty stdout"}
    try:
        envelope = json.loads(stdout)
    except ValueError:
        return {"status": "UNAVAILABLE", "reason": "stdout is not JSON"}
    if not isinstance(envelope, dict):
        return {"status": "UNAVAILABLE", "reason": "envelope without result string"}
    if isinstance(envelope.get("structured_output"), dict):
        # --json-schema puts the parsed object here; "result" is only prose
        answer = envelope["structured_output"]
    else:
        if not isinstance(envelope.get("result"), str):
            return {"status": "UNAVAILABLE", "reason": "envelope without result string"}
        text = envelope["result"].strip()
        if text.startswith("```"):
            lines = text.splitlines()[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        try:
            answer = json.loads(text)
        except ValueError:
            return {"status": "UNAVAILABLE", "reason": "review reply is not JSON"}
    error = _check_fields(answer, REVIEW_SCHEMA, "review")
    if error:
        return {"status": "UNAVAILABLE", "reason": error}
    return {"status": "OK", "review": answer}


def _cites_acceptance(finding, acceptance_items):
    cited = finding.get("acceptance_item")
    if not isinstance(cited, str) or not cited:
        return False
    return any(cited == item or cited in item for item in acceptance_items)


def apply_acceptance(review, acceptance_items):
    """R11: only a listed acceptance item, a regression or a security issue blocks."""
    acceptance_items = acceptance_items or []
    blocking = []
    follow_up = []
    for finding in review.get("findings") or []:
        category = finding.get("category")
        keep = finding.get("severity") == "BLOCKING" and (
            category in ("SECURITY", "REGRESSION")
            or (
                category == "ITEM"
                and _cites_acceptance(finding, acceptance_items)
            )
        )
        (blocking if keep else follow_up).append(finding)
    return {
        "blocking": blocking,
        "follow_up": follow_up,
        "verdict": "REPAIR" if blocking else "ACCEPT",
    }


def follow_ups_to_backlog(conn, task, follow_up):
    for finding in follow_up:
        # reviewers renumber F1, F2... each round, so the id also carries a content hash
        digest = hashlib.sha256(
            (str(finding.get("file")) + "\n" + finding.get("text", "")).encode()
        ).hexdigest()[:12]
        conn.execute(
            "INSERT OR IGNORE INTO backlog (id, task, area, severity, text, reason)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                f"{task}-{finding.get('id')}-{digest}",
                task,
                finding.get("file"),
                finding.get("severity"),
                finding.get("text", ""),
                "review follow-up",
            ),
        )
    conn.commit()


def _default_runner(argv, cwd, cap_s):
    result = _run_process(argv, cwd, cap_s, "review")
    return result.exit_code, result.stdout, result.stderr


def _ignore_top_git(root):
    root = os.path.abspath(os.fspath(root))

    def ignore(path, names):
        if os.path.abspath(path) == root:
            return [name for name in names if name == ".git"]
        return []

    return ignore


def _chmod_write(path, writable):
    mode = stat.S_IMODE(os.lstat(path).st_mode)
    os.chmod(path, (mode | 0o222) if writable else (mode & ~0o222))


def _drop_escaping_symlinks(root):
    # a link pointing outside the copy would let chmod-based read-only checks be bypassed
    root = os.path.realpath(root)
    doomed = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                continue
            target = os.path.realpath(path)
            if target != root and not target.startswith(root + os.sep):
                doomed.append(path)
    for path in doomed:
        os.unlink(path)


def _set_writable(root, writable):
    # symlinks are skipped: chmod would change the target outside the copy
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                _chmod_write(path, writable)
    if not os.path.islink(root):
        _chmod_write(root, writable)


def load_sensitive_paths(harness_toml_path):
    with open(harness_toml_path, "rb") as handle:
        config = tomllib.load(handle)
    paths = config.get("sensitive_paths", [])
    if not isinstance(paths, list) or not all(
        isinstance(entry, str) and entry for entry in paths
    ):
        raise ValueError("sensitive_paths: must be a list of non-empty strings")
    return paths


def _path_is_sensitive(path, entry):
    prefix = entry.rstrip("/")
    return (
        path == prefix
        or path.startswith(prefix + "/")
        or fnmatch.fnmatchcase(path, entry)
    )


def choose_reviewer_model(changed_paths, sensitive_paths):
    for path in changed_paths:
        for entry in sensitive_paths:
            if _path_is_sensitive(path, entry):
                return SENSITIVE_MODEL
    return REVIEW_MODEL


def run_review(
    worktree,
    gate_result,
    brief,
    cap_s,
    runner=None,
    changed_paths=(),
    sensitive_paths=(),
    model=None,
):
    if gate_result != "PASS":
        return {"status": "SKIPPED"}
    runner = runner or _default_runner
    worktree = os.fspath(worktree)
    tmp = tempfile.mkdtemp(prefix="devdeck-review-")
    copy = os.path.join(tmp, "copy")
    try:
        shutil.copytree(
            worktree, copy, symlinks=True, ignore=_ignore_top_git(worktree)
        )
        _drop_escaping_symlinks(copy)
        _set_writable(copy, writable=False)
        # flags first, then "--", then the brief as the final element, so a brief that
        # starts with "-" can never be parsed as a CLI flag
        chosen = choose_reviewer_model(changed_paths, sensitive_paths)
        if model and chosen == REVIEW_MODEL:
            # a configured [roles].reviewer wins for plain changes; sensitive
            # paths still escalate to opus
            chosen = model
        argv = [
            "claude",
            "-p",
            "--model",
            chosen,
            "--output-format",
            "json",
            "--allowedTools",
            ALLOWED_TOOLS,
            "--disallowedTools",
            DISALLOWED_TOOLS,
            "--permission-mode",
            "default",
            "--strict-mcp-config",
            "--setting-sources",
            "user",
            "--json-schema",
            json.dumps(review_json_schema()),
            "--",
            brief,
        ]
        exit_code, stdout, stderr = runner(argv, copy, cap_s)
        if exit_code != 0:
            return {"status": "UNAVAILABLE", "reason": f"reviewer exit {exit_code}"}
        return parse_review(stdout)
    finally:
        if os.path.exists(copy):
            _set_writable(copy, writable=True)
        shutil.rmtree(tmp, ignore_errors=True)
