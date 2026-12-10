"""`dh canary`: run the demo project end to end with a scripted coder and reviewer.

The MVP proof: 3 tasks reach DONE, T-2 passes through one REPAIR round, and T-3 is
BLOCKED on a grant decision that the canary answers, then DONE. Nothing here calls
a real model; the coder and the reviewer are scripted.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .adapters import FakeAdapter, Result
from .config import load_harness, load_plan
from .journal import connect, seed
from .runner import Runner

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"
MAX_RUNS = 20
GATE_T3_TASK = "T-3"

SLUG_PY = '''import re


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
'''

TEST_SLUG = '''import unittest

from calc.slug import slugify


class SlugifyTest(unittest.TestCase):
    def test_lowercases_and_joins_words(self):
        self.assertEqual(slugify("Hello World"), "hello-world")

    def test_strips_edges_and_collapses_separators(self):
        self.assertEqual(slugify("  Hi,  there!! "), "hi-there")
'''

WORDS_PY = '''def word_count(text):
    return len(text.split())
'''

TEST_WORDS = '''import unittest

from calc.words import word_count


class WordCountTest(unittest.TestCase):
    def test_counts_words(self):
        self.assertEqual(word_count("hello world"), 2)

    def test_empty_string_is_zero(self):
        self.assertEqual(word_count(""), 0)

    def test_extra_whitespace_does_not_add(self):
        self.assertEqual(word_count("  hello   world  "), 2)
'''

MAIN_PY = '''import sys

from calc.slug import slugify
from calc.words import word_count


def main(argv=None):
    text = " ".join(sys.argv[1:] if argv is None else argv)
    print(slugify(text))
    print(word_count(text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

TEST_MAIN = '''import contextlib
import io
import unittest

from calc.__main__ import main


class MainTest(unittest.TestCase):
    def test_prints_slug_and_word_count(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["Hello", "World"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().split(), ["hello-world", "2"])
'''

# The first T-3 attempt expects the wrong count, so its gates FAIL.
TEST_MAIN_WRONG = TEST_MAIN.replace('"2"]', '"3"]')

IMPL = {
    "T-1": {"calc/slug.py": SLUG_PY, "tests/test_slug.py": TEST_SLUG},
    "T-2": {"calc/words.py": WORDS_PY, "tests/test_words.py": TEST_WORDS},
    "T-3": {"calc/__main__.py": MAIN_PY, "tests/test_main.py": TEST_MAIN},
}


class CanaryAdapter(FakeAdapter):
    """Scripted coder: writes correct code per task; T-3's first attempt fails its test."""

    def __init__(self, titles):
        super().__init__()
        self.titles = titles
        self.attempts = {}

    def run(self, brief, workdir, cap_s):
        task = self.titles[brief.splitlines()[0]]
        self.attempts[task] = self.attempts.get(task, 0) + 1
        files = dict(IMPL[task])
        if task == GATE_T3_TASK and self.attempts[task] == 1:
            files["tests/test_main.py"] = TEST_MAIN_WRONG
        for rel, text in files.items():
            target = Path(workdir) / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return Result(outcome="OK", exit_code=0)


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _init_repo(repo):
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c", "user.name=canary",
        "-c", "user.email=canary@localhost",
        "commit", "-q", "-m", "demo: initial",
    )


def _acceptance_items(path):
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("- ") and stripped[2:].strip():
            items.append(stripped[2:].strip())
    return items


def _open_grant(conn, task):
    row = conn.execute(
        "SELECT d.id FROM decisions d JOIN tasks t ON t.id = d.task"
        " WHERE d.task = ? AND d.kind = 'grant' AND d.status = 'OPEN'"
        " AND t.status = 'BLOCKED' ORDER BY d.id LIMIT 1",
        (task,),
    ).fetchone()
    return None if row is None else row[0]


def _write_answer(state, decision_id):
    directory = state / "decisions"
    target = directory / f"{decision_id}.answer.json"
    fd, tmp = tempfile.mkstemp(prefix=".answer-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(
                {"schema": 1, "id": decision_id, "choice": "grant", "by": "canary"},
                f,
            )
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _drive(repo, state, out):
    shutil.copytree(DEMO, repo, dirs_exist_ok=True)
    _init_repo(repo)
    initial = _git(repo, "rev-parse", "refs/heads/main")

    harness = load_harness(str(repo / "harness" / "harness.toml"))
    plan = load_plan(str(repo / "harness" / "plan.toml"), harness, repo)
    harness["chain"] = {size: ["fake"] for size in ("small", "medium", "large")}

    titles = {spec["title"]: tid for tid, spec in plan.items()}
    t2_title = plan["T-2"]["title"]
    t2_item = _acceptance_items(repo / plan["T-2"]["acceptance"])[0]
    repaired = []

    def reviewer(worktree, brief, changed):
        if brief.splitlines()[0] == t2_title and not repaired:
            repaired.append(True)
            finding = {
                "id": "F1",
                "severity": "BLOCKING",
                "category": "ITEM",
                "acceptance_item": t2_item,
                "file": "calc/words.py",
                "text": "word_count does not meet the first acceptance item",
            }
            return {
                "status": "OK",
                "review": {
                    "verdict": "REPAIR",
                    "findings": [finding],
                    "summary": "fix the first acceptance item",
                },
            }
        return {
            "status": "OK",
            "review": {"verdict": "ACCEPT", "findings": [], "summary": "ok"},
        }

    conn = connect(str(state / "journal.db"))
    try:
        seed(conn, plan)
        conn.execute("UPDATE tasks SET attempt_budget = 1 WHERE id = ?", (GATE_T3_TASK,))
        conn.commit()

        runner = Runner(
            repo,
            state,
            harness,
            plan,
            conn,
            {"fake": CanaryAdapter(titles)},
            reviewer,
            sandbox_gates=False,
        )
        results = []
        answered = False
        for _ in range(MAX_RUNS):
            result = runner.run()
            results.append(result)
            if result != "IDLE" or answered:
                break
            decision_id = _open_grant(conn, GATE_T3_TASK)
            if decision_id is None:
                break
            _write_answer(state, decision_id)
            answered = True
        print(f"runs: {' '.join(results)}", file=out)

        statuses = dict(conn.execute("SELECT id, status FROM tasks").fetchall())
        repair_rounds = conn.execute(
            "SELECT repair_rounds FROM tasks WHERE id = 'T-2'"
        ).fetchone()[0]
        grant_statuses = [
            row[0]
            for row in conn.execute(
                "SELECT status FROM decisions WHERE task = ? AND kind = 'grant'",
                (GATE_T3_TASK,),
            )
        ]
    finally:
        conn.close()
    commits = int(_git(repo, "rev-list", "--count", f"{initial}..refs/heads/main"))

    checks = [
        (
            "all 3 tasks DONE",
            len(plan) == 3 and all(statuses.get(tid) == "DONE" for tid in plan),
        ),
        ("T-2 repair_rounds == 1", repair_rounds == 1),
        (
            "T-3 grant decision APPLIED",
            any(status in ("APPLIED", "ANSWERED") for status in grant_statuses),
        ),
        ("main has 3 new commits over the initial one", commits == 3),
    ]
    failed = 0
    for label, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'} {label}", file=out)
        failed += 0 if ok else 1
    return 0 if failed == 0 else 1


def run_canary(workdir=None, out=sys.stdout):
    tmp = Path(tempfile.mkdtemp(prefix="dh-canary-"))
    repo = tmp / "repo" if workdir is None else Path(workdir)
    state = tmp / "state"
    try:
        state.mkdir(parents=True, exist_ok=True)
        if workdir is not None:
            repo.mkdir(parents=True, exist_ok=True)
        return _drive(repo, state, out)
    finally:
        if workdir is None:
            shutil.rmtree(tmp, ignore_errors=True)
