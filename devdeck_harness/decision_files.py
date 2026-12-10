"""Write decision request files (DESIGN section 3.3).

A decision request lives in <state_dir>/decisions/ as two files: <id>.json (the
machine-readable request) and <id>.md (a short Vietnamese page for the owner).
The owner answers by writing <id>.answer.json in the same folder.
"""

import json
import os
import tempfile
import pathlib


def write_decision_request(state_dir, request):
    """Validate ``request`` and write it as a decision request.

    Contract:
    - Validation runs before anything is written. Any problem raises ValueError
      whose message names the offending key, for example "missing key: 'task'"
      or "invalid key: 'recommendation'".
      Required keys: schema, id, task, kind, question_vi, context_vi, options,
      recommendation, default, deadline, blocks, status, evidence.
    - schema must be the int 1 (a bool is rejected).
    - id, task, kind and question_vi must be non-empty str. id must also be a
      plain file name: no path separators, and not "." or "..".
      context_vi must be str (it may be empty).
    - options must be a non-empty list of dicts, each with str "id" and str "label_vi".
    - recommendation and default must each equal one of the option ids.
    - deadline must be None or str (stored as given).
    - blocks must be "task" or "loop".
    - status must be "OPEN".
    - evidence must be a list.
    - Extra keys are allowed and stored as given.

    Writes, creating <state_dir>/decisions/ when missing:
    - <id>.json: json.dumps(request, ensure_ascii=False, indent=2) plus a
      trailing newline, UTF-8.
    - <id>.md: Vietnamese markdown holding the question, the context, one line
      per option in the form "- `<id>`: <label_vi>", the recommendation, the
      default, the deadline (the text "none" when it is None), and how to
      answer: write <id>.answer.json in the same decisions/ folder.
    Each file is written atomically: a temp file in the same folder, then
    os.replace. The json is written before the md. An existing file with the
    same id is replaced. On a failed write the temp file is removed and the
    exception propagates.

    Returns the pathlib.Path of <state_dir>/decisions/<id>.json.
    """
# Validate request is dict
    if not isinstance(request, dict):
        raise ValueError('request must be a dict')
    required_keys = ["schema", "id", "task", "kind", "question_vi", "context_vi", "options",
                     "recommendation", "default", "deadline", "blocks", "status", "evidence"]
    for key in required_keys:
        if key not in request:
            raise ValueError(f"missing key: '{key}'")
    if type(request["schema"]) is not int or request["schema"] != 1:
        raise ValueError('invalid key: "schema"')
    id_val = request["id"]
    if not isinstance(id_val, str) or not id_val:
        raise ValueError('invalid key: "id"')
    if '/' in id_val or '\\' in id_val:
        raise ValueError('invalid key: "id"')
    if id_val in (".", ".."):
        raise ValueError('invalid key: "id"')
    for key in ["task", "kind", "question_vi"]:
        val = request[key]
        if not isinstance(val, str) or not val:
            raise ValueError(f"invalid key: '{key}'")
    if not isinstance(request["context_vi"], str):
        raise ValueError('invalid key: "context_vi"')
    options = request["options"]
    if not isinstance(options, list) or not options:
        raise ValueError('invalid key: "options"')
    for opt in options:
        if not isinstance(opt, dict):
            raise ValueError('invalid key: "options"')
        if "id" not in opt or "label_vi" not in opt:
            raise ValueError('invalid key: "options"')
        if not isinstance(opt["id"], str) or not isinstance(opt["label_vi"], str):
            raise ValueError('invalid key: "options"')
    option_ids = [opt["id"] for opt in options]
    if request["recommendation"] not in option_ids:
        raise ValueError('invalid key: "recommendation"')
    if request["default"] not in option_ids:
        raise ValueError('invalid key: "default"')
    deadline = request["deadline"]
    if deadline is not None and not isinstance(deadline, str):
        raise ValueError('invalid key: "deadline"')
    blocks = request["blocks"]
    if blocks not in ("task", "loop"):
        raise ValueError('invalid key: "blocks"')
    if request["status"] != "OPEN":
        raise ValueError('invalid key: "status"')
    if not isinstance(request["evidence"], list):
        raise ValueError('invalid key: "evidence"')

    decisions_dir = pathlib.Path(state_dir) / 'decisions'
    decisions_dir.mkdir(parents=True, exist_ok=True)
    json_path = decisions_dir / f'{id_val}.json'
    md_path = decisions_dir / f'{id_val}.md'

    # Write json atomically
    json_content = json.dumps(request, ensure_ascii=False, indent=2) + '\n'
    with tempfile.NamedTemporaryFile(mode="w", delete=False, dir=decisions_dir, encoding="utf-8") as tmp_json:
        tmp_json.write(json_content)
        tmp_json.flush()
        try:
            os.replace(tmp_json.name, json_path)
        finally:
            try:
                os.unlink(tmp_json.name)
            except OSError:
                pass

    # Write md atomically
    md_lines = []
    md_lines.append(request["question_vi"])
    if request["context_vi"]:
        md_lines.append("")
        md_lines.append(request["context_vi"])
    for opt in options:
        md_lines.append(f"- `{opt['id']}`: {opt['label_vi']}")
    md_lines.append("")
    md_lines.append(f"Recommendation: {request['recommendation']}")
    md_lines.append(f"Default: {request['default']}")
    md_lines.append(f"Deadline: {'none' if request['deadline'] is None else request['deadline']}")
    md_lines.append("")
    md_lines.append(f"Answer: write {id_val}.answer.json in the same decisions/ folder.")
    md_content = "\n".join(md_lines) + "\n"
    with tempfile.NamedTemporaryFile(mode="w", delete=False, dir=decisions_dir, encoding="utf-8") as tmp_md:
        tmp_md.write(md_content)
        tmp_md.flush()
        try:
            os.replace(tmp_md.name, md_path)
        finally:
            try:
                os.unlink(tmp_md.name)
            except OSError:
                pass

    return json_path
