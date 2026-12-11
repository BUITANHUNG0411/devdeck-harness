"""Journal metadata release blocker (schema v4): coder and reviewer
model/effort metadata are recorded independently and a review never
overwrites coder metadata. Legacy v1/v2/v3 rows keep their historical
values, are marked legacy_ambiguous, and no coder effort is fabricated.
"""

import contextlib
import datetime
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli as cli_module
from devdeck_harness import journal, review as review_module, runner as runner_module
from devdeck_harness.adapters import FakeAdapter, Result
from devdeck_harness.journal import SCHEMA_VERSION, connect, connect_readonly, snapshot

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]
CODER_MODEL = "opencode/deepseek-v4.1-flash-free"


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def reviewer_result(status="OK", requested="haiku", effective="haiku", effort="low",
                    verdict="ACCEPT"):
    result = {
        "requested_model": requested,
        "effective_model": effective,
        "requested_effort": effort,
    }
    if status == "OK":
        result["status"] = "OK"
        result["review"] = {"verdict": verdict, "findings": [], "summary": "ok"}
    else:
        result["status"] = status
        result["reason"] = "reviewer down"
    return result


class _BoundFake(FakeAdapter):
    """FakeAdapter bound to a model/effort like a real coder adapter."""

    def __init__(self, model=None, effort=None, **kw):
        super().__init__(**kw)
        self.model = model
        self.effort = effort


class JournalMetadataRunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.state = Path(tmp.name) / "state"
        self.repo.mkdir()
        self.state.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "x.py").write_text("X = 0\n")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_ok.py").write_text(
            "import unittest\n\n\nclass OkTest(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n"
        )
        (self.repo / "acceptance").mkdir()
        (self.repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item one\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.harness = {
            "project": {"name": "demo"},
            "gates": {
                "unit": {
                    "commands": [
                        "PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests"
                    ],
                    "cap_minutes": 5,
                }
            },
            "chain": {"small": ["fake"], "medium": ["fake"], "large": ["fake"]},
        }
        self.plan = {
            "T-1": {
                "id": "T-1",
                "title": "Task one",
                "deps": [],
                "scope": ["src"],
                "gates": ["unit"],
                "size": "small",
                "acceptance": "acceptance/T-1.md",
            }
        }
        self.conn = journal.connect(str(self.state / "journal.db"))
        self.addCleanup(self.conn.close)
        journal.seed(self.conn, self.plan)

    def make_runner(self, adapter, reviewer):
        return runner_module.Runner(
            self.repo,
            self.state,
            self.harness,
            self.plan,
            self.conn,
            {"fake": adapter},
            reviewer,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
        )

    def attempts(self):
        return snapshot(self.conn)["tasks"][0]["attempts"]

    def run_cycle(self, adapter, reviewer):
        code_adapter = _BoundFake(
            model=adapter.get("model"), effort=adapter.get("effort"),
            edits={"src/x.py": "X = 1\n"},
        )
        return self.make_runner(
            code_adapter, lambda wt, brief, changed: reviewer()
        )

    # --- brief cases 1-3: coder default/low x reviewer efforts --------

    def test_coder_default_effort_plus_reviewer_low(self):
        runner = self.run_cycle(
            {"model": CODER_MODEL, "effort": None},
            lambda: reviewer_result(effort="low"),
        )
        runner.run()
        attempt = self.attempts()[0]
        self.assertEqual(attempt["coder_model_requested"], CODER_MODEL)
        self.assertIsNone(attempt["coder_effort_requested"])
        self.assertEqual(attempt["metadata_status"], "recorded")
        self.assertEqual(attempt["reviewer_model_requested"], "haiku")
        self.assertEqual(attempt["reviewer_model_effective"], "haiku")
        self.assertEqual(attempt["reviewer_effort_requested"], "low")
        # Legacy compat columns are not written by v4 code.
        self.assertIsNone(attempt["effort_requested"])
        self.assertIsNone(attempt["model_requested"])
        self.assertIsNone(attempt["model_effective"])

    def test_coder_low_plus_reviewer_high(self):
        runner = self.run_cycle(
            {"model": CODER_MODEL, "effort": "low"},
            lambda: reviewer_result(effort="high"),
        )
        runner.run()
        attempt = self.attempts()[0]
        self.assertEqual(attempt["coder_effort_requested"], "low")
        self.assertEqual(attempt["reviewer_effort_requested"], "high")

    def test_reviewer_default_effort_does_not_erase_coder_effort(self):
        runner = self.run_cycle(
            {"model": CODER_MODEL, "effort": "max"},
            lambda: reviewer_result(effort=None),
        )
        runner.run()
        attempt = self.attempts()[0]
        self.assertEqual(attempt["coder_effort_requested"], "max")
        self.assertIsNone(attempt["reviewer_effort_requested"])

    # --- brief case 4: authorized sensitive escalation Sonnet -> Opus --

    def test_requested_reviewer_sonnet_with_authorized_opus_escalation(self):
        def reviewer_fn(worktree, brief, changed):
            return review_module.run_review(
                worktree, "PASS", "review this", 5,
                runner=lambda argv, cwd, cap: (1, "", ""),
                model="sonnet", effort="high",
                changed_paths=["harness/x.py"], sensitive_paths=["harness/"],
                allow_sensitive_escalation=True,
            )

        runner = self.make_runner(
            _BoundFake(model=CODER_MODEL, effort="low", edits={"src/x.py": "X = 1\n"}),
            reviewer_fn,
        )
        with mock.patch.object(
            runner_module.scope, "changed_paths_from_diff",
            return_value=["harness/x.py"],
        ):
            runner.run()
        attempt = self.attempts()[0]
        self.assertEqual(attempt["coder_effort_requested"], "low")
        self.assertEqual(attempt["coder_model_requested"], CODER_MODEL)
        self.assertEqual(attempt["reviewer_model_requested"], "sonnet")
        self.assertEqual(attempt["reviewer_model_effective"], "opus")
        self.assertEqual(attempt["reviewer_effort_requested"], "high")

    # --- brief case 5: unauthorized escalation --------------------------

    def test_unauthorized_escalation_pauses_and_preserves_coder_metadata(self):
        def reviewer_fn(worktree, brief, changed):
            return review_module.run_review(
                worktree, "PASS", "review this", 5,
                runner=lambda argv, cwd, cap: (1, "", ""),
                model="sonnet", effort="high",
                changed_paths=["harness/x.py"], sensitive_paths=["harness/"],
                allow_sensitive_escalation=False,
            )

        runner = self.make_runner(
            _BoundFake(model=CODER_MODEL, effort="low", edits={"src/x.py": "X = 1\n"}),
            reviewer_fn,
        )
        with mock.patch.object(
            runner_module.scope, "changed_paths_from_diff",
            return_value=["harness/x.py"],
        ):
            result = runner.run()
        self.assertEqual(result, "PAUSE")
        rows = self.conn.execute(
            "SELECT coder_model_requested, coder_effort_requested, metadata_status,"
            " effort_requested, model_requested, model_effective FROM attempts"
        ).fetchall()
        self.assertEqual(rows, [(CODER_MODEL, "low", "recorded", None, None, None)])
        # No review row was written for the refused escalation.
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0], 0
        )

    # --- brief case 6: repair round -------------------------------------

    def test_repair_round_preserves_independent_metadata(self):
        calls = {"n": 0}

        def reviewer_fn(worktree, brief, changed):
            calls["n"] += 1
            if calls["n"] == 1:
                finding = {
                    "id": "F1", "severity": "BLOCKING", "category": "ITEM",
                    "acceptance_item": "item one", "file": "src/x.py",
                    "text": "does not meet the first item",
                }
                return {
                    "status": "OK",
                    "requested_model": "sonnet",
                    "effective_model": "sonnet",
                    "requested_effort": "high",
                    "review": {
                        "verdict": "REPAIR", "findings": [finding],
                        "summary": "fix it",
                    },
                }
            return reviewer_result(requested="sonnet", effective="sonnet",
                                   effort="high")

        adapter = _BoundFake(model=CODER_MODEL, effort="medium",
                             edits={"src/x.py": "X = 1\n"})
        runner = self.make_runner(adapter, reviewer_fn)
        runner.run()
        attempts = self.attempts()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0]["role"], "code")
        self.assertEqual(attempts[1]["role"], "repair")
        for attempt in attempts:
            self.assertEqual(attempt["coder_model_requested"], CODER_MODEL)
            self.assertEqual(attempt["coder_effort_requested"], "medium")
            self.assertEqual(attempt["reviewer_model_requested"], "sonnet")
            self.assertEqual(attempt["reviewer_effort_requested"], "high")

    # --- brief requirement 5: failed/unavailable review, interrupted ---

    def test_unavailable_review_preserves_coder_metadata(self):
        runner = self.run_cycle(
            {"model": CODER_MODEL, "effort": "low"},
            lambda: reviewer_result(status="UNAVAILABLE", effort="high"),
        )
        runner.run()
        attempt = self.attempts()[0]
        self.assertEqual(attempt["coder_effort_requested"], "low")
        self.assertEqual(attempt["reviewer_effort_requested"], "high")
        row = self.conn.execute(
            "SELECT verdict FROM reviews WHERE attempt = ?", (attempt["id"],)
        ).fetchone()
        self.assertEqual(row, ("UNAVAILABLE",))

    def test_failed_review_preserves_coder_metadata(self):
        def reviewer_fn(worktree, brief, changed):
            raise RuntimeError("reviewer crashed")

        runner = self.make_runner(
            _BoundFake(model=CODER_MODEL, effort="low", edits={"src/x.py": "X = 1\n"}),
            reviewer_fn,
        )
        with self.assertRaises(RuntimeError):
            runner.run()
        attempt = self.attempts()[0]
        self.assertEqual(attempt["coder_model_requested"], CODER_MODEL)
        self.assertEqual(attempt["coder_effort_requested"], "low")
        self.assertEqual(attempt["metadata_status"], "recorded")
        self.assertIsNone(attempt["reviewer_model_requested"])

    def test_interrupted_attempt_keeps_coder_metadata(self):
        adapter = _BoundFake(model=CODER_MODEL, effort="low",
                             edits={"src/x.py": "X = 1\n"})
        runner = self.make_runner(
            adapter, lambda wt, brief, changed: reviewer_result()
        )
        att = runner._prepare("T-1", adapter)
        runner._interrupt(att)
        attempt = self.attempts()[0]
        self.assertEqual(attempt["outcome"], "INTERRUPTED")
        self.assertEqual(attempt["coder_model_requested"], CODER_MODEL)
        self.assertEqual(attempt["coder_effort_requested"], "low")
        self.assertEqual(attempt["metadata_status"], "recorded")

    # --- brief case 9: JSON status exposes role-specific metadata -------

    def test_json_status_exposes_role_specific_metadata(self):
        runner = self.run_cycle(
            {"model": CODER_MODEL, "effort": "low"},
            lambda: reviewer_result(effort="high"),
        )
        runner.run()
        # Fixture seeded journal directly; bind the owner record the
        # explicit --state-dir status now requires (no assertion changes).
        import hashlib as _hashlib

        _canon = str(self.repo.resolve())
        (self.state / "owner.json").write_text(
            json.dumps(
                {
                    "repo": _canon,
                    "fingerprint": _hashlib.sha256(_canon.encode()).hexdigest()[:16],
                }
            )
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_module.main(
                ["--repo", str(self.repo), "--state-dir", str(self.state),
                 "status", "--json"]
            )
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        attempt = data["tasks"][0]["attempts"][0]
        self.assertEqual(attempt["coder_model_requested"], CODER_MODEL)
        self.assertEqual(attempt["coder_effort_requested"], "low")
        self.assertEqual(attempt["reviewer_model_requested"], "haiku")
        self.assertEqual(attempt["reviewer_model_effective"], "haiku")
        self.assertEqual(attempt["reviewer_effort_requested"], "high")
        self.assertEqual(attempt["metadata_status"], "recorded")
        self.assertEqual(data["schema_version"], 4)


def _legacy_db(path, version, extra_columns="", extra_inserts=""):
    raw = sqlite3.connect(path)
    raw.executescript(
        f"""
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO meta VALUES ('schema_version', '{version}');
        CREATE TABLE tasks (
          id TEXT PRIMARY KEY, title TEXT NOT NULL,
          status TEXT NOT NULL, attempts_counted INTEGER NOT NULL DEFAULT 0,
          attempt_budget INTEGER NOT NULL DEFAULT 6,
          repair_rounds INTEGER NOT NULL DEFAULT 0,
          base TEXT, candidate TEXT, evidence TEXT NOT NULL DEFAULT '',
          blocked_reason TEXT, decision_id TEXT, updated_at TEXT NOT NULL
        );
        CREATE TABLE attempts (
          id INTEGER PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id),
          n INTEGER NOT NULL, role TEXT NOT NULL,
          provider TEXT NOT NULL, model TEXT, started_at TEXT NOT NULL,
          ended_at TEXT, outcome TEXT, counted INTEGER NOT NULL DEFAULT 0,
          pid INTEGER, unit TEXT, patch_path TEXT, patch_sha256 TEXT,
          tokens_in INTEGER, tokens_out INTEGER {extra_columns}
        );
        CREATE TABLE reviews (
          id INTEGER PRIMARY KEY, attempt INTEGER NOT NULL REFERENCES attempts(id),
          verdict TEXT NOT NULL, blocking INTEGER NOT NULL,
          findings_json TEXT NOT NULL
        );
        CREATE TABLE decisions (
          id TEXT PRIMARY KEY, task TEXT, kind TEXT NOT NULL,
          status TEXT NOT NULL, created_at TEXT NOT NULL, deadline TEXT,
          answer TEXT, answered_by TEXT
        );
        INSERT INTO tasks (id, title, status, updated_at)
          VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z');
        {extra_inserts}
        """
    )
    raw.commit()
    raw.close()


class LegacyMigrationTests(unittest.TestCase):
    def test_v3_historical_row_kept_and_marked_legacy_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "journal.db")
            # The pre-v4 writer left reviewer values in the legacy columns
            # (coder effort was overwritten after review).
            _legacy_db(
                path, "3",
                extra_columns=", effort_requested TEXT,"
                " model_requested TEXT, model_effective TEXT",
                extra_inserts=(
                    "INSERT INTO attempts (task, n, role, provider, model,"
                    " started_at, outcome, effort_requested, model_requested,"
                    " model_effective) VALUES ('T-1', 1, 'code', 'opencode-free',"
                    f" '{CODER_MODEL}', '2026-01-01T00:00:00Z', 'OK', 'low',"
                    " 'haiku', 'haiku');"
                ),
            )
            # Read-only legacy read before migration: works, marked legacy.
            ro = connect_readonly(path)
            self.addCleanup(ro.close)
            snap = snapshot(ro)
            attempt = snap["tasks"][0]["attempts"][0]
            self.assertEqual(snap["schema_version"], 3)
            self.assertEqual(attempt["metadata_status"], "legacy_ambiguous")
            self.assertIsNone(attempt["coder_effort_requested"])
            self.assertIsNone(attempt["coder_model_requested"])
            self.assertEqual(attempt["effort_requested"], "low")
            self.assertEqual(attempt["model_requested"], "haiku")
            self.assertEqual(attempt["model_effective"], "haiku")
            self.assertIsNone(attempt["reviewer_effort_requested"])
            ro.close()

            # Writable connect migrates additively to v4; nothing fabricated.
            conn = connect(path)
            self.addCleanup(conn.close)
            self.assertEqual(SCHEMA_VERSION, 4)
            self.assertEqual(
                conn.execute(
                    "SELECT value FROM meta WHERE key = 'schema_version'"
                ).fetchone()[0],
                "4",
            )
            row = conn.execute(
                "SELECT coder_model_requested, coder_effort_requested,"
                " metadata_status, effort_requested, model_requested,"
                " model_effective, model FROM attempts"
            ).fetchone()
            self.assertEqual(
                row,
                (None, None, "legacy_ambiguous", "low", "haiku", "haiku",
                 CODER_MODEL),
            )
            attempt = snapshot(conn)["tasks"][0]["attempts"][0]
            self.assertIsNone(attempt["coder_effort_requested"])
            self.assertIsNone(attempt["reviewer_effort_requested"])

    def test_v1_and_v2_dbs_migrate_to_v4(self):
        for version, cols in (
            ("1", ""),
            ("2", ", effort_requested TEXT"),
        ):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                path = str(Path(tmp) / "journal.db")
                _legacy_db(
                    path, version, extra_columns=cols,
                    extra_inserts=(
                        "INSERT INTO attempts (task, n, role, provider, model,"
                        " started_at) VALUES ('T-1', 1, 'code', 'fake', NULL,"
                        " '2026-01-01T00:00:00Z');"
                    ),
                )
                conn = connect(path)
                self.addCleanup(conn.close)
                attempt_cols = {
                    r[1] for r in conn.execute("PRAGMA table_info(attempts)")
                }
                self.assertIn("coder_model_requested", attempt_cols)
                self.assertIn("coder_effort_requested", attempt_cols)
                self.assertIn("metadata_status", attempt_cols)
                review_cols = {
                    r[1] for r in conn.execute("PRAGMA table_info(reviews)")
                }
                self.assertIn("reviewer_model_requested", review_cols)
                self.assertIn("reviewer_model_effective", review_cols)
                self.assertIn("reviewer_effort_requested", review_cols)
                self.assertEqual(
                    conn.execute(
                        "SELECT value FROM meta WHERE key = 'schema_version'"
                    ).fetchone()[0],
                    "4",
                )
                attempt = snapshot(conn)["tasks"][0]["attempts"][0]
                self.assertEqual(attempt["metadata_status"], "legacy_ambiguous")
                self.assertIsNone(attempt["coder_effort_requested"])

    def test_recorded_default_effort_differs_from_legacy(self):
        # A v4 'recorded' row with NULL coder effort means the provider
        # default was explicitly selected at prepare time; a legacy row
        # with the same NULL is 'legacy_ambiguous' (unrecoverable).
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(str(Path(tmp) / "journal.db"))
            self.addCleanup(conn.close)
            conn.execute(
                "INSERT INTO tasks (id, title, status, updated_at)"
                " VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO attempts (task, n, role, provider, model,"
                " started_at, coder_effort_requested, metadata_status)"
                " VALUES ('T-1', 1, 'code', 'fake', NULL,"
                " '2026-01-01T00:00:00Z', NULL, 'recorded')"
            )
            conn.execute(
                "INSERT INTO attempts (task, n, role, provider, model,"
                " started_at, coder_effort_requested, metadata_status)"
                " VALUES ('T-1', 2, 'code', 'fake', NULL,"
                " '2026-01-01T00:00:00Z', NULL, 'legacy_ambiguous')"
            )
            conn.commit()
            attempts = snapshot(conn)["tasks"][0]["attempts"]
            recorded, legacy = attempts
            self.assertEqual(recorded["metadata_status"], "recorded")
            self.assertIsNone(recorded["coder_effort_requested"])
            self.assertEqual(legacy["metadata_status"], "legacy_ambiguous")
            self.assertIsNone(legacy["coder_effort_requested"])


if __name__ == "__main__":
    unittest.main()
