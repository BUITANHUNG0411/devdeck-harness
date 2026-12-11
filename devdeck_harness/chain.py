import datetime
import json
import os
import tempfile
import urllib.parse

SIZES = ("small", "medium", "large")

PROVIDERS = (
    "opencode-free",
    "agy",
    "claude-haiku",
    "codex",
    "ollama",
    "fake",
)

DEFAULT_CHAINS = {
    "small": ["opencode-free", "agy", "claude-haiku", "ollama"],
    "medium": ["agy", "claude-haiku", "opencode-free"],
    "large": ["claude-haiku"],
}


def _as_datetime(value):
    if isinstance(value, datetime.datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def model_identity(adapter):
    """Stable routing identity for one adapter instance.

    OpenCode runs many models through one CLI/adapter, so failures,
    cooldowns and tier-up must be keyed per model, not per CLI. Every
    other adapter has a single model/identity, so its provider name is
    the identity (legacy behaviour, legacy provider_state rows).
    """
    name = getattr(adapter, "name", None)
    model = getattr(adapter, "model", None)
    if name == "opencode-free" and model:
        return "opencode-free|" + model
    return name


def _state(journal_conn, name):
    if journal_conn is None:
        return None
    return journal_conn.execute(
        "SELECT cooldown_until, last_outcome FROM provider_state WHERE provider = ?",
        (name,),
    ).fetchone()


COUNTED_OUTCOMES = ("IMPL_FAIL", "TIMEOUT", "SCOPE")
RATE_OUTCOMES = ("RATE_LIMIT", "OUTAGE")
DISABLED_OUTCOMES = ("AUTH", "STARTUP")

QUOTA_COOLDOWN = datetime.timedelta(hours=6)
RATE_LIMIT_BASE = datetime.timedelta(minutes=15)
RATE_LIMIT_MAX = datetime.timedelta(hours=2)


def _state_dir(conn):
    for _seq, name, path in conn.execute("PRAGMA database_list"):
        if name == "main" and path:
            return os.path.dirname(os.path.abspath(path))
    return None


def _next_decision_id(conn, now_dt):
    prefix = "D-{}-".format(now_dt.strftime("%Y%m%d"))
    seq = 0
    rows = conn.execute(
        "SELECT id FROM decisions WHERE id LIKE ?", (prefix + "%",)
    )
    for (decision_id,) in rows:
        head = decision_id[len(prefix):].split("-", 1)[0]
        if head.isdigit():
            seq = max(seq, int(head))
    return "{}{:03d}".format(prefix, seq + 1)


def provider_of_decision(decision_id):
    """Return the provider named in a provider_disabled decision id, or None.

    Such ids are "D-YYYYMMDD-NNN-<provider>"; the provider may contain
    hyphens. Per-model identities ("opencode-free|<model>") are URL-quoted
    in the id so "/" and "|" never reach a file path; unquote restores.
    """
    parts = (decision_id or "").split("-", 3)
    if len(parts) == 4 and parts[3]:
        return urllib.parse.unquote(parts[3])
    return None


def _write_decision_file(state_dir, decision):
    directory = os.path.join(state_dir, "decisions")
    os.makedirs(directory, exist_ok=True)
    target = os.path.join(directory, decision["id"] + ".json")
    fd, tmp = tempfile.mkstemp(
        prefix=".decision-", suffix=".json", dir=directory
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(decision, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _open_decision(conn, task, provider, outcome, now_dt):
    segment = (
        urllib.parse.quote(provider, safe="")
        if "|" in provider or "/" in provider
        else provider
    )
    decision_id = _next_decision_id(conn, now_dt) + "-" + segment
    deadline = (now_dt + datetime.timedelta(days=2)).isoformat()
    kind = "provider_disabled"
    conn.execute(
        "INSERT INTO decisions (id, task, kind, status, created_at, deadline)"
        " VALUES (?, ?, ?, 'OPEN', ?, ?)",
        (decision_id, task, kind, now_dt.isoformat(), deadline),
    )
    state_dir = _state_dir(conn)
    if state_dir is None:
        return
    decision = {
        "schema": 1,
        "id": decision_id,
        "task": task,
        "kind": kind,
        "question_vi": (
            "Nhà cung cấp {} bị lỗi {}. Bật lại hay giữ tắt?".format(
                provider, outcome
            )
        ),
        "context_vi": (
            "Lần chạy của {} trả về {}; harness đã tắt nhà cung cấp này."
        ).format(provider, outcome),
        "options": [
            {"id": "allow", "label_vi": "Đã sửa, bật lại"},
            {"id": "deny", "label_vi": "Giữ tắt"},
        ],
        "recommendation": "allow",
        "default": "deny",
        "deadline": deadline,
        "blocks": "task",
        "status": "OPEN",
        "evidence": [],
    }
    _write_decision_file(state_dir, decision)


def record_outcome(conn, task, provider, outcome, now, reset_at=None, model=None):
    now_dt = _as_datetime(now) or datetime.datetime.now(datetime.timezone.utc)
    now_iso = now_dt.isoformat()
    # Model-specific outcomes (OpenCode) are keyed by provider|model so
    # one model's quota/auth/failure never disables sibling models on
    # the same CLI. Legacy callers without a model keep the bare name.
    state_name = provider
    if provider == "opencode-free" and model:
        state_name = "opencode-free|" + model

    if outcome in COUNTED_OUTCOMES:
        conn.execute(
            "UPDATE tasks SET attempts_counted = attempts_counted + 1,"
            " updated_at = ? WHERE id = ?",
            (now_iso, task),
        )

    row = conn.execute(
        "SELECT last_outcome, cooldown_until, checked_at"
        " FROM provider_state WHERE provider = ?",
        (state_name,),
    ).fetchone()

    cooldown_until = None
    if outcome == "QUOTA":
        until = _as_datetime(reset_at) if reset_at is not None else None
        if until is None:
            until = now_dt + QUOTA_COOLDOWN
        cooldown_until = until.isoformat()
    elif outcome in RATE_OUTCOMES:
        previous = None
        if row is not None and row[0] in RATE_OUTCOMES:
            prev_until = _as_datetime(row[1])
            prev_checked = _as_datetime(row[2])
            if prev_until is not None and prev_checked is not None:
                previous = prev_until - prev_checked
        if previous is None or previous <= datetime.timedelta(0):
            delay = RATE_LIMIT_BASE
        else:
            delay = min(previous * 2, RATE_LIMIT_MAX)
        cooldown_until = (now_dt + delay).isoformat()

    conn.execute(
        "INSERT INTO provider_state"
        " (provider, last_outcome, cooldown_until, checked_at)"
        " VALUES (?, ?, ?, ?)"
        " ON CONFLICT(provider) DO UPDATE SET"
        " last_outcome = excluded.last_outcome,"
        " cooldown_until = excluded.cooldown_until,"
        " checked_at = excluded.checked_at",
        (state_name, outcome, cooldown_until, now_iso),
    )

    if outcome in DISABLED_OUTCOMES:
        _open_decision(conn, task, state_name, outcome, now_dt)


TIER_UP_FAILURES = 2


def tier_up_identity(provider, model):
    """Routing identity of a past attempt, for tier-up grouping.

    Rows recorded before model identities existed carry an OpenCode
    attempt with its model in attempts.model (when present) or the bare
    provider name; map those onto the same identity their adapter uses
    today so old counted failures still tier up correctly.

    Claude coder attempts recorded the adapter-bound alias in
    ``attempts.model`` (haiku/sonnet/opus) under every channel: the
    legacy ``claude-haiku`` adapter (model haiku) and the
    ``claude``-CLI channel (model sonnet/opus run through the same
    adapter). Both spellings map to the exact ``claude-haiku|<alias>``
    identity the runner routes on today, so failures recorded under a
    legacy bare provider still tier the exact model up.
    """
    if provider == "opencode-free" and model:
        return "opencode-free|" + model
    if provider in ("claude-haiku", "claude") and model:
        return "claude-haiku|" + model
    return provider


def _tier_up_providers(conn, task):
    if conn is None or task is None:
        return set()
    placeholders = ", ".join("?" for _ in COUNTED_OUTCOMES)
    rows = conn.execute(
        "SELECT provider, model FROM attempts WHERE task = ?"
        " AND (counted = 1 OR outcome IN (" + placeholders + "))",
        (task,) + COUNTED_OUTCOMES,
    ).fetchall()
    counts = {}
    for provider, model in rows:
        identity = tier_up_identity(provider, model)
        counts[identity] = counts.get(identity, 0) + 1
    return {identity for identity, n in counts.items() if n >= TIER_UP_FAILURES}


def _chain_for(size, chain_cfg):
    return (chain_cfg or {}).get(size) or DEFAULT_CHAINS.get(size, [])


def _adapter_list(adapters):
    if isinstance(adapters, dict):
        return list(adapters.values())
    return list(adapters or ())


def _by_name(adapters):
    if isinstance(adapters, dict):
        return adapters
    return {a.name: a for a in adapters}


def _in_cooldown(row, now_dt):
    if row is None:
        return False
    cooldown_until, last_outcome = row
    if last_outcome in DISABLED_OUTCOMES:
        return False
    until = _as_datetime(cooldown_until)
    return until is not None and until > now_dt


def _row_blocked(row, now_dt):
    if row is None:
        return False
    if row[1] in DISABLED_OUTCOMES:
        return True
    return _in_cooldown(row, now_dt)


def choose_provider(
    size, chain_cfg, adapters, journal_conn, now, task=None
):
    # Exact priority: walk the chain in order. An entry is either a
    # provider name (legacy [chain] tables, non-OpenCode coders) or a
    # "provider|model" routing identity / a full model id routed by the
    # runner (see runner._coder_chain_cfg). OpenCode retries go through
    # the single opencode-free adapter, rebound per model by the
    # runner; chain.py only decides *which identity* fills an attempt.
    chain = _chain_for(size, chain_cfg)
    now_dt = _as_datetime(now) or datetime.datetime.now(datetime.timezone.utc)
    skip = _tier_up_providers(journal_conn, task)
    all_adapters = _adapter_list(adapters)
    by_name = _by_name(adapters)

    for index, entry in enumerate(chain):
        identity = entry if "|" in entry else None
        name = entry.split("|", 1)[0] if identity else entry
        if identity is not None and identity in skip and index < len(chain) - 1:
            continue
        if identity is None and name in skip and index < len(chain) - 1:
            continue
        candidates = [a for a in all_adapters if getattr(a, "name", None) == name]
        if identity is not None:
            model = identity.split("|", 1)[1]
            candidates = [
                a for a in candidates if getattr(a, "model", None) == model
            ]
            if not candidates:
                # The runner rebinds the shared opencode-free adapter per
                # model; it is available for any model identity.
                candidates = [
                    a for a in all_adapters if getattr(a, "name", None) == name
                ]
        adapter = next((a for a in candidates if a.available()), None)
        if adapter is None:
            continue
        state_name = identity or name
        rows = [_state(journal_conn, state_name)]
        if identity is not None:
            # A legacy bare-provider row (written before per-model
            # identities) still blocks every model on that CLI: a
            # QUOTA/RATE_LIMIT cooldown is CLI-wide, and AUTH/STARTUP
            # disables the whole CLI until the owner re-enables it.
            rows.append(_state(journal_conn, name))
        if any(_row_blocked(row, now_dt) for row in rows):
            continue
        return adapter
    return None


def _provider_in_cooldown(conn, name, by_name, now_dt):
    # `name` may be a provider name, a "provider|model" identity, or a
    # full model id whose adapters the caller supplies via by_name; the
    # runner keeps by_name keyed by those entries (see runner._pick).
    adapter = None
    seen = set()
    if isinstance(by_name, dict):
        adapter = by_name.get(name)
        candidates = list(by_name.values())
    else:
        candidates = list(by_name or ())
    if adapter is None and "|" in name:
        provider, model = name.split("|", 1)
        for cand in candidates:
            if id(cand) in seen:
                continue
            seen.add(id(cand))
            if (
                getattr(cand, "name", None) == provider
                and getattr(cand, "model", None) == model
            ):
                adapter = cand
                break
    if adapter is None:
        return False
    if not adapter.available():
        return False
    provider = name.split("|", 1)[0] if "|" in name else name
    # WAIT only for a live cooldown (legacy bare-provider row included);
    # a disabled row never makes the task wait. Both checks are cooled
    # by _in_cooldown, disabled rows excluded.
    return _in_cooldown(_state(conn, name), now_dt) or (
        "|" in name and _in_cooldown(_state(conn, provider), now_dt)
    )


WAIT = "WAIT"
PAUSE = "PAUSE"
PAUSE_KIND = "loop_paused"


def _task_entry(entry):
    if isinstance(entry, dict):
        return (
            entry.get("id", entry.get("task")),
            entry.get("size"),
            entry.get("status"),
            entry.get("deps"),
        )
    if isinstance(entry, (tuple, list)):
        if len(entry) >= 3:
            return entry[0], entry[1], entry[2], None
        if len(entry) == 2:
            return entry[0], entry[1], None, None
    raise TypeError("invalid task entry: {!r}".format(entry))


def _is_ready(conn, task, size, status, deps):
    if size not in SIZES:
        return False
    if status is not None and status != "TODO":
        return False
    row = conn.execute(
        "SELECT status, attempts_counted, attempt_budget FROM tasks WHERE id = ?",
        (task,),
    ).fetchone()
    if row is not None:
        journal_status, counted, budget = row
        if journal_status != "TODO":
            return False
        if counted >= budget:
            return False
    for dep in deps or ():
        dep_row = conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (dep,)
        ).fetchone()
        if dep_row is None or dep_row[0] != "DONE":
            return False
    return True


def _open_pause(conn, now_dt, state_dir):
    row = conn.execute(
        "SELECT id FROM decisions WHERE kind = ? AND status = 'OPEN'"
        " ORDER BY id LIMIT 1",
        (PAUSE_KIND,),
    ).fetchone()
    if row is not None:
        return row[0]

    decision_id = _next_decision_id(conn, now_dt)
    deadline = (now_dt + datetime.timedelta(days=2)).isoformat()
    conn.execute(
        "INSERT INTO decisions (id, task, kind, status, created_at, deadline)"
        " VALUES (?, NULL, ?, 'OPEN', ?, ?)",
        (decision_id, PAUSE_KIND, now_dt.isoformat(), deadline),
    )

    state_dir = state_dir or _state_dir(conn)
    if state_dir is None:
        return decision_id
    decision = {
        "schema": 1,
        "id": decision_id,
        "task": None,
        "kind": PAUSE_KIND,
        "question_vi": (
            "Không còn task nào chạy được. Thử lại hay dừng vòng lặp?"
        ),
        "context_vi": (
            "Vòng lặp tạm dừng: không có task sẵn sàng và có nhà cung cấp"
            " khả dụng. Không có lần thử hay ngân sách nào bị tiêu."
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
    _write_decision_file(state_dir, decision)
    return decision_id


def pick_next(conn, tasks_with_sizes, chain_cfg, adapters, now, state_dir):
    """Return (task id, adapter), (WAIT, None) or (PAUSE, decision id).

    A task waits only while a provider in its chain is in a cooldown that will
    end; that consumes no attempt and no budget. A task whose providers are all
    disabled or unavailable is not runnable. The loop pauses only when no task
    is runnable and none is waiting, opening at most one OPEN pause decision.
    """
    now_dt = _as_datetime(now) or datetime.datetime.now(datetime.timezone.utc)
    by_name = adapters if isinstance(adapters, dict) else {
        a.name: a for a in adapters
    }
    waiting = False
    # WAIT/PAUSE are checked by the runner before touching adapter
    # attributes; the second element is then None (WAIT) or a decision
    # id string (PAUSE), never an adapter.

    for entry in tasks_with_sizes or ():
        task, size, status, deps = _task_entry(entry)
        if task is None or not _is_ready(conn, task, size, status, deps):
            continue
        adapter = choose_provider(
            size, chain_cfg, adapters, conn, now_dt, task=task
        )
        if adapter is not None:
            return task, adapter
        if any(
            _provider_in_cooldown(conn, name, by_name, now_dt)
            for name in _chain_for(size, chain_cfg)
        ):
            waiting = True

    if waiting:
        return WAIT, None
    return PAUSE, _open_pause(conn, now_dt, state_dir)
