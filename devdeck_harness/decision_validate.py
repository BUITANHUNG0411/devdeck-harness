"""Validate an owner's answer to a decision request (DESIGN section 3.3).

The answer file is <id>.answer.json, for example
{"schema": 1, "id": "D-20261210-001", "choice": "allow", "note_vi": "", "by": "owner", "at": "..."}.
"""


def validate_answer(request, answer):
    """Return None when ``answer`` is a valid answer to ``request``, else a short reason.

    ``request`` is a decision request dict (DESIGN section 3.3), assumed well formed.
    ``answer`` is the parsed content of the answer file. It is valid when all of:
    - it is a dict;
    - answer["schema"] is the int 1 (a bool is rejected);
    - answer["id"] equals request["id"];
    - answer["choice"] equals one of the option ids in request["options"];
    - answer["by"] is a non-empty str.
    A missing key counts as invalid. Other keys (note_vi, at, ...) are not checked.
    The reason is a non-empty str of at most about 80 characters naming the problem.
    The function does not modify its arguments.
    """
    if not isinstance(answer, dict):
        return "answer must be a dict"
    if "schema" not in answer or type(answer["schema"]) is not int or answer["schema"] != 1:
        return "schema must be 1"
    if "id" not in answer or answer["id"] != request["id"]:
        return "id mismatch"
    options_ids = [opt["id"] for opt in request["options"]]
    if "choice" not in answer or answer["choice"] not in options_ids:
        return "choice not in options"
    if "by" not in answer or not isinstance(answer["by"], str) or answer["by"] == "":
        return "by is empty"
    return None
