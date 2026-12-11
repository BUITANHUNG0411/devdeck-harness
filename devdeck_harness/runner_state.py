import datetime
import hashlib
import json
import os
import tempfile

from .decision_deadline import resolve_choice
from .decision_files import write_decision_request
from .decision_validate import validate_answer

DEADLINE_HOURS = 48

# Vietnamese question and context per kind; {task} is filled in.
_PROMPTS = {
    "grant": (
        "Task {task} đã dùng hết số lần thử. Cho thêm 1 lần thử không?",
        "Task đã dùng hết ngân sách lần thử. Nếu cho thêm 1 lần, task sẽ được thử lại.",
    ),
    "gate_blocked": (
        "Một gate của task {task} không chạy được (thiếu công cụ). Thử lại hay để sau?",
        "Gate không chạy được vì thiếu công cụ. Gate không bị bỏ qua.",
    ),
    "pause": (
        "Task {task} còn lỗi bảo mật hoặc hồi quy sau khi sửa. Chấp nhận hay chặn?",
        "Vẫn còn lỗi bảo mật hoặc hồi quy sau lần sửa. Nếu không trả lời, task bị chặn.",
    ),
    "spending": (
        "Task {task}: cấu hình reviewer chưa được phép. Cho phép leo thang reviewer nhạy cảm không?",
        "Reviewer nhạy cảm cần model mạnh hơn. Bạn phải tự thêm "
        "[review].allow_sensitive_escalation = true vào harness.toml; "
        "harness không tự chuyển model.",
    ),
}
_LABELS = {
    "grant": "Cho thêm 1 lần thử",
    "deny": "Không cho thêm",
    "retry": "Thử lại",
    "defer": "Để sau (BACKLOG)",
    "accept": "Chấp nhận",
    "block": "Chặn task",
    "allow": "Đã thêm allow_sensitive_escalation = true",
}
# (recommendation, default) per kind; any other kind uses the first option for both.
_RECOMMEND = {
    "grant": ("grant", "deny"),
    "gate_blocked": ("retry", "defer"),
    "pause": ("block", "block"),
    # spending never takes its default silently (decision_deadline):
    # with no answer the task simply stays blocked (no default applied
    # by the runner beyond this file's declared default).
    "spending": ("deny", "deny"),
}


# Stop marker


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


def _parse_now(now_iso):
    now = datetime.datetime.fromisoformat(now_iso)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    return now


def _decision_path(state_dir, decision_id):
    return os.path.join(state_dir, "decisions", f"{decision_id}.json")


def _answer_path(state_dir, decision_id):
    return os.path.join(state_dir, "decisions", f"{decision_id}.answer.json")


def _build_request(decision_id, task, kind, option_ids, now):
    if kind in _PROMPTS:
        question, context = (text.format(task=task) for text in _PROMPTS[kind])
    else:
        question = f"Task {task} cần quyết định: {kind}. Chọn một phương án."
        context = ""
    recommendation, default = _RECOMMEND.get(kind, (option_ids[0], option_ids[0]))
    if recommendation not in option_ids:
        recommendation = option_ids[0]
    if default not in option_ids:
        default = option_ids[0]
    return {
        "schema": 1,
        "id": decision_id,
        "task": task,
        "kind": kind,
        "question_vi": question,
        "context_vi": context,
        "options": [{"id": o, "label_vi": _LABELS.get(o, o)} for o in option_ids],
        "recommendation": recommendation,
        "default": default,
        "deadline": (now + datetime.timedelta(hours=DEADLINE_HOURS)).isoformat(),
        "blocks": "task",
        "status": "OPEN",
        "evidence": [],
    }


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
    request = _build_request(decision_id, task, kind, list(options), _parse_now(now_iso))
    write_decision_request(state_dir, request)
    _event(conn, task, "decision_open", decision_id)
    return decision_id


def _read_raw(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _check_answer(request, raw):
    """Return (answer, None) when valid, else (None, reason)."""
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None, "invalid json"
    reason = validate_answer(request, data)
    if reason is None:
        return data, None
    return None, reason


def read_answers(conn, state_dir, now_iso):
    answered = []
    now = _parse_now(now_iso)
    rows = conn.execute(
        "SELECT id, task, kind FROM decisions WHERE status = 'OPEN' ORDER BY id"
    ).fetchall()
    for decision_id, task, kind in rows:
        try:
            request = _load_json(_decision_path(state_dir, decision_id))
        except (OSError, ValueError):
            continue
        if not isinstance(request, dict):
            continue
        answer = None
        raw = _read_raw(_answer_path(state_dir, decision_id))
        if raw is not None:
            answer, reason = _check_answer(request, raw)
            if reason is not None:
                detail = f"{decision_id} {hashlib.sha256(raw).hexdigest()[:16]} {reason}"
                seen = conn.execute(
                    "SELECT 1 FROM events WHERE kind = 'decision_invalid' AND detail = ?",
                    (detail,),
                ).fetchone()
                if seen is None:
                    _event(conn, task, "decision_invalid", detail)
        choice = resolve_choice(request, answer, now)
        if choice is None:
            continue
        if answer is not None:
            answered_by = answer["by"]
            event_kind = "decision_answer"
        else:
            answered_by = "default"
            event_kind = "decision_default"
        conn.execute(
            "UPDATE decisions SET status = 'ANSWERED', answer = ?, answered_by = ?"
            " WHERE id = ?",
            (choice, answered_by, decision_id),
        )
        _event(conn, task, event_kind, f"{decision_id} {choice}")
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
