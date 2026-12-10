"""Resolve the choice of a decision request once its deadline has passed (DESIGN section 3.3).

The deadline is an ISO 8601 string with an offset, for example "2026-12-12T09:00:00+07:00".
"""

from datetime import datetime

# Kinds that never take the default when the deadline passes.
NEVER_DEFAULT = frozenset({"spending", "external_security", "credentials"})


def resolve_choice(request, answer, now):
    """Return the choice that applies to ``request`` now, or None.

    ``now`` is a timezone-aware datetime. ``request`` is a decision request dict.
    ``answer`` is the parsed answer file, or None when there is none.

    Contract, in order:
    1. If ``answer`` is valid, return answer["choice"]. Validity uses the same rules
       as validate_answer: a dict, schema is the int 1 (a bool is rejected),
       id equals request["id"], choice is one of the option ids, by is a non-empty str.
       This holds before and after the deadline.
    2. Otherwise, if request["deadline"] is None, return None.
    3. Otherwise parse the deadline with datetime.fromisoformat and compare instants.
       If now >= deadline (equal counts as passed):
       - when request["kind"] is in NEVER_DEFAULT, return None;
       - otherwise return request["default"].
    4. Otherwise return None.

    The function does not modify its arguments.
    """
    if _is_valid_answer(request, answer):
        return answer["choice"]

    deadline_text = request.get("deadline")
    if deadline_text is None:
        return None

    deadline = datetime.fromisoformat(deadline_text)
    if now >= deadline:
        if request.get("kind") in NEVER_DEFAULT:
            return None
        return request.get("default")
    return None


def _is_valid_answer(request, answer):
    """Same rules as validate_answer: a dict with a valid schema, id, choice and by."""
    if not isinstance(answer, dict):
        return False
    schema = answer.get("schema")
    if type(schema) is not int or schema != 1:
        return False
    if answer.get("id") != request.get("id"):
        return False
    option_ids = {option.get("id") for option in request.get("options", [])}
    choice = answer.get("choice")
    if not isinstance(choice, str) or choice not in option_ids:
        return False
    by = answer.get("by")
    return isinstance(by, str) and by != ""
