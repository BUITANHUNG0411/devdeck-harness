import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from devdeck_harness import chain

DISK_KIND = "disk_low"


def clean_done_builds(conn, state_dir) -> list[str]:
    state_dir = Path(state_dir)
    deleted = []
    rows = conn.execute("SELECT id FROM tasks WHERE status = 'DONE'").fetchall()
    for (task,) in rows:
        build = state_dir / "build" / task
        if build.is_dir():
            shutil.rmtree(build)
            deleted.append(str(build))
        attempts = state_dir / "attempts" / task
        if attempts.is_dir():
            for attempt_build in sorted(attempts.glob("*/build")):
                if attempt_build.is_dir():
                    shutil.rmtree(attempt_build)
                    deleted.append(str(attempt_build))
    return deleted


def disk_guard(conn, state_dir, disk_cfg, free_gb_fn=None, now=None) -> str:
    if free_gb_fn is None:
        free_gb_fn = lambda: shutil.disk_usage(state_dir).free / 1e9
    if now is None:
        now = datetime.now(timezone.utc)
    if free_gb_fn() >= disk_cfg["clean_gb"]:
        return "OK"
    clean_done_builds(conn, state_dir)
    if free_gb_fn() >= disk_cfg["stop_gb"]:
        return "CLEANED"
    _open_disk_low(conn, now, state_dir)
    return "STOP"


def _open_disk_low(conn, now_dt, state_dir):
    row = conn.execute(
        "SELECT id FROM decisions WHERE kind = ? AND status = 'OPEN'"
        " ORDER BY id LIMIT 1",
        (DISK_KIND,),
    ).fetchone()
    if row is not None:
        return row[0]

    decision_id = chain._next_decision_id(conn, now_dt)
    deadline = (now_dt + timedelta(days=2)).isoformat()
    conn.execute(
        "INSERT INTO decisions (id, task, kind, status, created_at, deadline)"
        " VALUES (?, NULL, ?, 'OPEN', ?, ?)",
        (decision_id, DISK_KIND, now_dt.isoformat(), deadline),
    )
    decision = {
        "schema": 1,
        "id": decision_id,
        "task": None,
        "kind": DISK_KIND,
        "question_vi": (
            "Dung lượng đĩa còn thấp. Thử lại hay dừng vòng lặp?"
        ),
        "context_vi": (
            "Đĩa còn dưới ngưỡng dừng (stop_gb) sau khi đã dọn thư mục build"
            " của các task DONE. Vòng lặp không khởi động task mới cho đến khi"
            " có câu trả lời."
        ),
        "options": [
            {"id": "retry", "label_vi": "Thử lại sau"},
            {"id": "stop", "label_vi": "Dừng vòng lặp"},
        ],
        "recommendation": "retry",
        "default": "retry",
        "deadline": deadline,
        "blocks": "loop",
        "status": "OPEN",
        "evidence": [],
    }
    chain._write_decision_file(state_dir, decision)
    return decision_id
