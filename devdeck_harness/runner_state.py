import json
import os
import tempfile


def _atomic_write(path, text):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _event(conn, task, kind, detail):
    conn.execute(
        "INSERT INTO events (actor, task, kind, detail) VALUES ('runner', ?, ?, ?)",
        (task, kind, detail),
    )


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# Stop marker


def request_stop(state_dir):
    _atomic_write(os.path.join(state_dir, "stop"), "stop\n")


def stop_requested(state_dir):
    return os.path.exists(os.path.join(state_dir, "stop"))


def clear_stop(state_dir):
    try:
        os.unlink(os.path.join(state_dir, "stop"))
    except FileNotFoundError:
        pass


# Decisions


def _decision_path(state_dir, decision_id):
    return os.path.join(state_dir, "decisions", f"{decision_id}.json")


def _options(state_dir, decision_id):
    try:
        request = _load_json(_decision_path(state_dir, decision_id))
        return {option["id"] for option in request["options"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def open_decision(conn, state_dir, task, kind, options, now_iso):
    count = conn.execute(
        "SELECT COUNT(*) FROM decisions WHERE task = ? AND kind = ?", (task, kind)
    ).fetchone()[0]
    decision_id = f"D-{task}-{kind}-{count + 1}"
    conn.execute(
        "INSERT INTO decisions (id, task, kind, status, created_at)"
        " VALUES (?, ?, ?, 'OPEN', ?)",
        (decision_id, task, kind, now_iso),
    )
    request = {
        "schema": 1,
        "id": decision_id,
        "task": task,
        "kind": kind,
        "options": [{"id": option} for option in options],
        "status": "OPEN",
    }
    _atomic_write(
        _decision_path(state_dir, decision_id),
        json.dumps(request, indent=2, sort_keys=True) + "\n",
    )
    _event(conn, task, "decision_open", decision_id)
    return decision_id


def read_answers(conn, state_dir, now_iso):
    answered = []
    rows = conn.execute(
        "SELECT id, task, kind FROM decisions WHERE status = 'OPEN' ORDER BY id"
    ).fetchall()
    for decision_id, task, kind in rows:
        answer_path = os.path.join(
            state_dir, "decisions", f"{decision_id}.answer.json"
        )
        try:
            with open(answer_path, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        options = _options(state_dir, decision_id)
        try:
            data = json.loads(text)
            choice = data["choice"]
            valid = options is not None and choice in options
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            _event(conn, task, "decision_invalid", decision_id)
            continue
        by = data.get("by")
        answered_by = by if isinstance(by, str) and by else "owner"
        conn.execute(
            "UPDATE decisions SET status = 'ANSWERED', answer = ?, answered_by = ?"
            " WHERE id = ?",
            (choice, answered_by, decision_id),
        )
        _event(conn, task, "decision_answer", f"{decision_id} {choice}")
        answered.append((decision_id, task, kind, choice))
    return answered


# Interrupted attempts


def _keep_partial_diff(attempt_dir, text):
    path = os.path.join(attempt_dir, "diff.patch")
    try:
        if os.path.getsize(path) > 0:
            return
    except FileNotFoundError:
        pass
    _atomic_write(path, text)


def recover_interrupted(conn, state_dir, now_iso, git_diff=None):
    rows = conn.execute(
        "SELECT id, task, n FROM attempts WHERE ended_at IS NULL ORDER BY id"
    ).fetchall()
    recovered = []
    for attempt_id, task, n in rows:
        conn.execute(
            "UPDATE attempts SET outcome = 'INTERRUPTED', counted = 0, ended_at = ?"
            " WHERE id = ?",
            (now_iso, attempt_id),
        )
        attempt_dir = os.path.join(state_dir, "attempts", task, str(n))
        work = os.path.join(attempt_dir, "work")
        if git_diff is not None and os.path.isdir(work):
            _keep_partial_diff(attempt_dir, git_diff(work))
        conn.execute(
            "UPDATE tasks SET status = 'TODO', updated_at = ?"
            " WHERE id = ? AND status IN ('IN_PROGRESS', 'REVIEW')",
            (now_iso, task),
        )
        _event(conn, task, "interrupted", f"attempt {attempt_id} (n={n}) INTERRUPTED")
        recovered.append(attempt_id)
    return recovered
