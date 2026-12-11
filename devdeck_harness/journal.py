import datetime
import os
import sqlite3
import tempfile
import urllib.parse

SCHEMA_VERSION = 4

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
  pid INTEGER, unit TEXT, patch_path TEXT, patch_sha256 TEXT, tokens_in INTEGER, tokens_out INTEGER,
  effort_requested TEXT, model_requested TEXT, model_effective TEXT,
  coder_model_requested TEXT, coder_effort_requested TEXT,
  metadata_status TEXT NOT NULL DEFAULT 'recorded'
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
  blocking INTEGER NOT NULL, findings_json TEXT NOT NULL,
  reviewer_model_requested TEXT, reviewer_model_effective TEXT,
  reviewer_effort_requested TEXT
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


def _migrate(conn):
    """Additive migrations.

    v1 -> v2: attempts.effort_requested (nullable).
    v2 -> v3: attempts.model_requested / model_effective (nullable).
    v3 -> v4: separate coder and reviewer metadata permanently. The
    pre-v4 writer stored coder model/effort at prepare time on
    attempts.model_requested / effort_requested, then overwrote those
    columns with reviewer values after review; coder effort is therefore
    unrecoverable for rows that were reviewed. v4 adds
    attempts.coder_model_requested / coder_effort_requested /
    metadata_status and reviews.reviewer_model_requested /
    reviewer_model_effective / reviewer_effort_requested. Existing rows
    keep every old value untouched: rows that existed before this
    migration are marked metadata_status='legacy_ambiguous' (their stored
    attempt fields may describe the reviewer, and no coder effort is
    fabricated). New rows get 'recorded', where a NULL coder effort means
    the adapter explicitly ran with no configured effort (provider
    default). Legacy attempts.model_requested / model_effective /
    effort_requested keep their historical (ambiguous, review-overwritten)
    values as a compatibility view only; new science never writes them.

    The meta version only advances after the columns exist; rerunning
    connect is a no-op. Read-only opens of a pre-migration database never
    run this (see snapshot).
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(attempts)")}
    if "effort_requested" not in cols:
        conn.execute("ALTER TABLE attempts ADD COLUMN effort_requested TEXT")
    if "model_requested" not in cols:
        conn.execute("ALTER TABLE attempts ADD COLUMN model_requested TEXT")
    if "model_effective" not in cols:
        conn.execute("ALTER TABLE attempts ADD COLUMN model_effective TEXT")
    for col in ("coder_model_requested", "coder_effort_requested"):
        if col not in cols:
            conn.execute(f"ALTER TABLE attempts ADD COLUMN {col} TEXT")
    if "metadata_status" not in cols:
        conn.execute(
            "ALTER TABLE attempts ADD COLUMN metadata_status TEXT NOT NULL"
            " DEFAULT 'legacy_ambiguous'"
        )
        # Every row that predates v4 was written by the ambiguous writer;
        # mark them once. ANALYZE-free UPDATE over the full table is
        # idempotent on reruns because the column then already exists.
        conn.execute(
            "UPDATE attempts SET metadata_status = 'legacy_ambiguous'"
        )
    review_cols = {row[1] for row in conn.execute("PRAGMA table_info(reviews)")}
    for col in (
        "reviewer_model_requested",
        "reviewer_model_effective",
        "reviewer_effort_requested",
    ):
        if col not in review_cols:
            conn.execute(f"ALTER TABLE reviews ADD COLUMN {col} TEXT")
    conn.execute(
        "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()


def connect(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.executescript(SCHEMA)
    _migrate(conn)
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
    # A read-only connection to a pre-migration (v1/v2/v3) database may
    # lack the newer attempts columns; select NULL for them instead of
    # failing, and report the database's actual schema version. Writable
    # connect() migrates first, so this only matters for legacy reads.
    #
    # v4 role-specific metadata: coder_model_requested /
    # coder_effort_requested live on the attempt; reviewer metadata lives
    # on the reviews row (one review per attempt in practice — if several
    # exist the latest by id wins, matching runner._last_review).
    # metadata_status distinguishes a recorded attempt ('recorded', NULL
    # coder effort = provider default was explicitly selected) from a
    # pre-v4 row ('legacy_ambiguous', coder effort unrecoverable from the
    # review-overwritten legacy columns — never fabricated here). On a
    # pre-v4 READ that has not been migrated (read-only open), every row
    # is reported legacy_ambiguous because the column does not exist yet.
    # The legacy effort_requested / model_requested / model_effective keys
    # are preserved verbatim for existing consumers; since v4 their values
    # are the historical compatibility view (written only by the pre-v4
    # writer) and are NULL for attempts written after the migration.
    cols = {row[1] for row in conn.execute("PRAGMA table_info(attempts)")}
    effort_expr = (
        "effort_requested" if "effort_requested" in cols else "NULL"
    )
    requested_expr = (
        "model_requested" if "model_requested" in cols else "NULL"
    )
    effective_expr = (
        "model_effective" if "model_effective" in cols else "NULL"
    )
    coder_model_expr = (
        "coder_model_requested" if "coder_model_requested" in cols else "NULL"
    )
    coder_effort_expr = (
        "coder_effort_requested" if "coder_effort_requested" in cols else "NULL"
    )
    if "metadata_status" in cols:
        status_expr = "COALESCE(metadata_status, 'legacy_ambiguous')"
    else:
        status_expr = "'legacy_ambiguous'"
    version_row = conn.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'"
    ).fetchone()
    try:
        version = int(version_row[0]) if version_row else SCHEMA_VERSION
    except (TypeError, ValueError):
        version = SCHEMA_VERSION
    attempts = {}
    rows = conn.execute(
        "SELECT id, task, n, role, provider, model, started_at, ended_at,"
        " outcome, counted, pid, unit, patch_path, patch_sha256,"
        f" tokens_in, tokens_out, {effort_expr}, {requested_expr},"
        f" {effective_expr}, {coder_model_expr}, {coder_effort_expr},"
        f" {status_expr} FROM attempts ORDER BY task, n, id"
    ).fetchall()
    # Latest review per attempt carries the reviewer metadata (v4 columns;
    # NULL on a pre-v4 database opened read-only).
    reviewer_by_attempt = {}
    review_cols = {row[1] for row in conn.execute("PRAGMA table_info(reviews)")}
    if review_cols:
        req_expr = (
            "reviewer_model_requested"
            if "reviewer_model_requested" in review_cols
            else "NULL"
        )
        eff_expr = (
            "reviewer_model_effective"
            if "reviewer_model_effective" in review_cols
            else "NULL"
        )
        rev_effort_expr = (
            "reviewer_effort_requested"
            if "reviewer_effort_requested" in review_cols
            else "NULL"
        )
        for attempt_id, req, eff, rev_effort in conn.execute(
            f"SELECT attempt, {req_expr}, {eff_expr}, {rev_effort_expr}"
            " FROM reviews ORDER BY id"
        ):
            reviewer_by_attempt[attempt_id] = (req, eff, rev_effort)
    for row in rows:
        req_model, eff_model, rev_effort = reviewer_by_attempt.get(
            row[0], (None, None, None)
        )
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
                # Legacy compatibility view, preserved verbatim: pre-v4
                # rows hold whatever the ambiguous writer left (reviewer
                # values after review overwrote the coder values);
                # post-v4 rows are NULL here. Use the role-specific keys
                # below for the unambiguous meaning. Never an observed
                # effort or token usage.
                "effort_requested": row[16],
                "model_requested": row[17],
                "model_effective": row[18],
                # Role-specific metadata (schema v4). Coder fields are
                # written once at prepare time and never overwritten by
                # review; reviewer fields come from this attempt's review
                # row. Requested/selected values only — never claimed as
                # provider-observed execution or token usage.
                "coder_model_requested": row[19],
                "coder_effort_requested": row[20],
                "reviewer_model_requested": req_model,
                "reviewer_model_effective": eff_model,
                "reviewer_effort_requested": rev_effort,
                "metadata_status": row[21],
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
    return {"schema_version": version, "tasks": tasks, "decisions": decisions}
