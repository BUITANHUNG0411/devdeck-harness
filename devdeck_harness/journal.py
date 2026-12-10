import datetime
import os
import sqlite3
import tempfile
import urllib.parse

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, title TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('TODO','IN_PROGRESS','REVIEW','DONE','BLOCKED','DEFERRED')),
  attempts_counted INTEGER NOT NULL DEFAULT 0,
  attempt_budget INTEGER NOT NULL DEFAULT 6,
  repair_rounds INTEGER NOT NULL DEFAULT 0,
  base TEXT, candidate TEXT, evidence TEXT NOT NULL DEFAULT '',
  blocked_reason TEXT, decision_id TEXT, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), n INTEGER NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('code','repair','review')),
  provider TEXT NOT NULL, model TEXT, started_at TEXT NOT NULL, ended_at TEXT,
  outcome TEXT,
  counted INTEGER NOT NULL DEFAULT 0,
  pid INTEGER, unit TEXT, patch_path TEXT, patch_sha256 TEXT, tokens_in INTEGER, tokens_out INTEGER
);
CREATE TABLE IF NOT EXISTS gate_runs (
  id INTEGER PRIMARY KEY, attempt INTEGER NOT NULL REFERENCES attempts(id),
  gate TEXT NOT NULL, command TEXT NOT NULL,
  result TEXT NOT NULL CHECK (result IN ('PASS','FAIL','BLOCKED','NOT_RUN')),
  seconds REAL, log_path TEXT
);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY, attempt INTEGER NOT NULL REFERENCES attempts(id),
  verdict TEXT NOT NULL CHECK (verdict IN ('ACCEPT','REPAIR','UNAVAILABLE')),
  blocking INTEGER NOT NULL, findings_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_state (
  provider TEXT PRIMARY KEY, last_outcome TEXT, cooldown_until TEXT,
  quota_remaining TEXT NOT NULL DEFAULT 'unknown', checked_at TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY, task TEXT, kind TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('OPEN','ANSWERED','APPLIED','EXPIRED')),
  created_at TEXT NOT NULL, deadline TEXT, answer TEXT, answered_by TEXT
);
CREATE TABLE IF NOT EXISTS alarms (
  id INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, task TEXT,
  detail TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS backlog (
  id TEXT PRIMARY KEY, task TEXT, area TEXT, severity TEXT, text TEXT NOT NULL,
  reason TEXT NOT NULL, owner_accepted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  number INTEGER PRIMARY KEY, at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  actor TEXT NOT NULL, task TEXT, kind TEXT NOT NULL, detail TEXT NOT NULL
);
"""


def connect(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()
    return conn


def connect_readonly(path):
    uri = "file:{}?mode=ro".format(urllib.parse.quote(os.path.abspath(path)))
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.execute("PRAGMA query_only=ON")
    return conn


def seed(conn, plan):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    for tid, task in plan.items():
        conn.execute(
            "INSERT OR IGNORE INTO tasks (id, title, status, updated_at)"
            " VALUES (?, ?, 'TODO', ?)",
            (tid, task["title"], now),
        )
    conn.commit()


def render_tasks_md(conn):
    lines = [
        "# Tasks",
        "",
        "<!-- generated from the journal; do not edit -->",
        "",
    ]
    for tid, title, status in conn.execute(
        "SELECT id, title, status FROM tasks ORDER BY id"
    ):
        lines.append(f"- {tid} {status} {title}")
    lines.append("")
    return "\n".join(lines)


def write_tasks_md(conn, path):
    text = render_tasks_md(conn)
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".tasks-", suffix=".md", dir=directory)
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


def snapshot(conn):
    attempts = {}
    rows = conn.execute(
        "SELECT id, task, n, role, provider, model, started_at, ended_at,"
        " outcome, counted, pid, unit, patch_path, patch_sha256,"
        " tokens_in, tokens_out FROM attempts ORDER BY task, n, id"
    ).fetchall()
    for row in rows:
        attempts.setdefault(row[1], []).append(
            {
                "id": row[0],
                "task": row[1],
                "n": row[2],
                "role": row[3],
                "provider": row[4],
                "model": row[5],
                "started_at": row[6],
                "ended_at": row[7],
                "outcome": row[8],
                "counted": row[9],
                "pid": row[10],
                "unit": row[11],
                "patch_path": row[12],
                "patch_sha256": row[13],
                "tokens_in": row[14],
                "tokens_out": row[15],
            }
        )
    tasks = []
    rows = conn.execute(
        "SELECT id, title, status, attempts_counted, attempt_budget,"
        " repair_rounds, base, candidate, evidence, blocked_reason,"
        " decision_id, updated_at FROM tasks ORDER BY id"
    ).fetchall()
    for row in rows:
        tasks.append(
            {
                "id": row[0],
                "title": row[1],
                "status": row[2],
                "attempts_counted": row[3],
                "attempt_budget": row[4],
                "repair_rounds": row[5],
                "base": row[6],
                "candidate": row[7],
                "evidence": row[8],
                "blocked_reason": row[9],
                "decision_id": row[10],
                "updated_at": row[11],
                "attempts": attempts.get(row[0], []),
            }
        )
    decisions = [
        {
            "id": row[0],
            "task": row[1],
            "kind": row[2],
            "status": row[3],
            "created_at": row[4],
            "deadline": row[5],
            "answer": row[6],
            "answered_by": row[7],
        }
        for row in conn.execute(
            "SELECT id, task, kind, status, created_at, deadline, answer,"
            " answered_by FROM decisions WHERE status = 'OPEN' ORDER BY id"
        )
    ]
    return {"schema_version": SCHEMA_VERSION, "tasks": tasks, "decisions": decisions}
