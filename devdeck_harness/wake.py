"""Optional wake of the supervisor (DESIGN section 7).

A wake runs a fixed short command, given the alarm kind as its last argument,
at most a few times per UTC day. Its counter lives in <state_dir>/wake-count.json.
"""

import os
import json
from datetime import datetime, timezone

def maybe_wake(state_dir, cfg, alarm_kind, now, run):
    """Wake the supervisor for ``alarm_kind`` if the config and the daily count allow it.

    Arguments:
    - state_dir: an existing directory (str or pathlib.Path) holding wake-count.json.
    - cfg: dict with
        "wake" (bool, default False): wake is off unless True;
        "wake_per_day" (int, default 1): daily limit, capped at a hard maximum of 3
          (values above 3 act as 3; values <= 0 allow no wake);
        "wake_command" (list of str): argv of the wake command, required when wake is on;
        "wake_kinds" (list of str, default empty): alarm kinds allowed to wake.
    - alarm_kind: str.
    - now: timezone-aware datetime. The day is its UTC date, so
      2026-12-10T06:00+07:00 belongs to 2026-12-09.
    - run: callable taking one argument, an argv list. Injected so tests can fake it.

    Contract:
    - Return False without calling run and without touching any file when wake is
      off, when alarm_kind is not in wake_kinds, or when the count for the UTC day
      has already reached the limit.
    - The count is read from <state_dir>/wake-count.json, a JSON object
      {"date": "YYYY-MM-DD", "count": n}. A missing file, or a file whose date is
      not today's UTC date, counts as zero.
    - Otherwise call run(list(wake_command) + [alarm_kind]) exactly once, ignore its
      return value, then write {"date": <today>, "count": <previous count + 1>} to
      wake-count.json atomically (temp file in the same folder, then os.replace;
      no temp file left behind). Return True.
    - If run raises, the exception propagates and the count is not updated.
    - cfg and its lists are not modified.
    """
    # Determine if wake is enabled
    wake_enabled = cfg.get("wake", False)
    if not wake_enabled:
        return False

    # Check alarm kind
    allowed_kinds = cfg.get("wake_kinds", [])
    if alarm_kind not in allowed_kinds:
        return False

    # Compute daily limit
    limit = cfg.get("wake_per_day", 1)
    if limit > 3:
        limit = 3
    if limit <= 0:
        limit = 0

    # Compute today's UTC date
    today_utc_date = now.astimezone(timezone.utc).date().isoformat()

    # Load count
    count = 0
    count_path = os.path.join(state_dir, "wake-count.json")
    if os.path.exists(count_path):
        with open(count_path, "r") as f:
            data = json.load(f)
            if data.get("date") == today_utc_date:
                count = data.get("count", 0)

    if count >= limit:
        return False

    # Call run
    run(list(cfg["wake_command"]) + [alarm_kind])

    # Write new count atomically
    new_count = count + 1
    temp_path = os.path.join(state_dir, "wake-count.json.tmp")
    with open(temp_path, "w") as f:
        json.dump({"date": today_utc_date, "count": new_count}, f)
    os.replace(temp_path, count_path)

    return True