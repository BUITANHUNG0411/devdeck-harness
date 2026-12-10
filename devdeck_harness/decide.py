"""R7 budget, R8 one-round rule and R9 loop check as a pure decision function."""


def decide(state):
    """Apply rules R7-R9 to a step outcome; no I/O, returns action and reason.

    Never returns ACCEPT or ACCEPT_OWNER_DECISION while gates fail or a
    SECURITY/REGRESSION blocking finding is open.
    """
    gates = state["gates"]
    verdict = state["review_verdict"]
    blocking = state["blocking"]
    granted = state["granted"]
    limit = state["budget"] + (1 if granted else 0)

    if verdict == "UNAVAILABLE":
        return {"action": "WAIT", "reason": "review unavailable, not counted"}

    if gates != "PASS":
        if state["counted_failures"] < limit:
            return {"action": "RETRY", "reason": "gates fail, budget left"}
        if not granted:
            return {"action": "ASK_GRANT", "reason": "budget used, +1 grant once"}
        return {"action": "BLOCKED", "reason": "budget used after grant"}

    if verdict is None:
        return {"action": "WAIT", "reason": "no review result yet"}

    if verdict == "ACCEPT" and not blocking:
        return {"action": "ACCEPT", "reason": "gates pass, review accepted"}

    danger = any(f.get("category") in ("SECURITY", "REGRESSION") for f in blocking)
    if state["repair_rounds"] == 0:
        return {"action": "REPAIR", "reason": "gates pass, review repair"}

    prev_counts = state["prev_blocking_counts"]
    no_drop = bool(prev_counts) and len(blocking) >= prev_counts[-1]
    prev_areas = state["prev_areas"]
    repeat = False
    if len(prev_areas) >= 2:
        areas = {f.get("area") for f in blocking}
        repeat = any(a in prev_areas[-2] and a in prev_areas[-1] for a in areas)
    if no_drop or repeat:
        why = "R9 loop check: blocking stalled"
    else:
        why = "R8 one-round rule: still repair"
    if danger:
        return {"action": "PAUSE", "reason": why + ", security/regression open"}
    return {"action": "ACCEPT_OWNER_DECISION", "reason": why + ", findings to backlog"}
