"""Pure alarm rules for the watchdog (DESIGN section 7).

No I/O: the caller builds the snapshot and keeps the set of alarms already written.
"""


def find_alarms(snap, now, existing):
    """Return the new alarms raised by ``snap`` at time ``now``.

    Arguments:
    - snap: dict with all of these keys:
        run_status: "RUNNING" or "STOPPED";
        runner_active: bool;
        attempts: list of {"task", "started_at", "cap_s", "ended_at"}; started_at is an
          aware ISO 8601 str, cap_s a number of seconds, ended_at None while running;
        in_progress: list of task ids that are IN_PROGRESS;
        last_event_at: {task: aware ISO 8601 str} for tasks in in_progress;
        free_gb, stop_gb, clean_gb: floats;
        leftover_pids: {task: [pid, ...]};
        open_decisions: list of {"id", "task"};
        blocked_tasks: list of task ids;
        disabled_providers: list of provider names.
    - now: timezone-aware datetime.
    - existing: set of (kind, key) tuples already written. Not modified.

    Alarms, as (kind, key) tuples, checked in this order:
    1. ("runner_inactive", None): run_status is "RUNNING" and runner_active is False.
    2. ("attempt_over_cap", task): for each attempt with ended_at None whose age
       (now - started_at) is strictly greater than cap_s seconds.
    3. ("no_progress", task): for each task in in_progress whose last_event_at is
       strictly more than 30 minutes before now. A task with no last_event_at entry
       raises nothing.
    4. ("disk_low", None): free_gb < clean_gb or free_gb < stop_gb. At most one.
    5. ("leftover_processes", task): for each task in leftover_pids with a non-empty pid list.
    6. ("decision_open", id): for each open decision.
    7. ("task_blocked", task): for each blocked task.
    8. ("provider_disabled", name): for each disabled provider.

    Within one kind, alarms follow the order of the snapshot list or dict.
    A (kind, key) pair is returned at most once: pairs already in ``existing`` are
    skipped, and repeats within the snapshot are reported once. Matching is on the
    full (kind, key) pair, so ("task_blocked", None) does not suppress
    ("task_blocked", "T-5").
    A healthy snapshot returns [].
    """
    from datetime import datetime, timedelta, timezone
    alarms = []
    seen = set()
    # runner_inactive
    if snap.get('run_status') == 'RUNNING' and not snap.get('runner_active', False):
        alarm = ('runner_inactive', None)
        if alarm not in existing and alarm not in seen:
            alarms.append(alarm)
            seen.add(alarm)
    # attempt_over_cap
    for attempt in snap.get('attempts', []):
        if attempt.get('ended_at') is None:
            age = now - datetime.fromisoformat(attempt['started_at'])
            if age.total_seconds() > attempt['cap_s']:
                key = attempt['task']
                alarm = ('attempt_over_cap', key)
                if alarm not in existing and alarm not in seen:
                    alarms.append(alarm)
                    seen.add(alarm)
    # no_progress
    for task_id in snap.get('in_progress', []):
        last_event_at_str = snap.get('last_event_at', {}).get(task_id)
        if last_event_at_str is not None:
            last_event_at = datetime.fromisoformat(last_event_at_str)
            if now - last_event_at > timedelta(minutes=30):
                alarm = ('no_progress', task_id)
                if alarm not in existing and alarm not in seen:
                    alarms.append(alarm)
                    seen.add(alarm)
    # disk_low
    free_gb = snap.get('free_gb', 0)
    clean_gb = snap.get('clean_gb', 0)
    stop_gb = snap.get('stop_gb', 0)
    if free_gb < clean_gb or free_gb < stop_gb:
        alarm = ('disk_low', None)
        if alarm not in existing and alarm not in seen:
            alarms.append(alarm)
            seen.add(alarm)
    # leftover_processes
    for task, pids in snap.get('leftover_pids', {}).items():
        if pids:
            alarm = ('leftover_processes', task)
            if alarm not in existing and alarm not in seen:
                alarms.append(alarm)
                seen.add(alarm)
    # decision_open
    for decision in snap.get('open_decisions', []):
        alarm = ('decision_open', decision['id'])
        if alarm not in existing and alarm not in seen:
            alarms.append(alarm)
            seen.add(alarm)
    # task_blocked
    for task in snap.get('blocked_tasks', []):
        alarm = ('task_blocked', task)
        if alarm not in existing and alarm not in seen:
            alarms.append(alarm)
            seen.add(alarm)
    # provider_disabled
    for provider in snap.get('disabled_providers', []):
        alarm = ('provider_disabled', provider)
        if alarm not in existing and alarm not in seen:
            alarms.append(alarm)
            seen.add(alarm)
    return alarms
