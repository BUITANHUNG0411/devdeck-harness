"""T19 closure acceptance (Phase A): reviewer compatibility, explicit
cost authorisation, journal observability, routing and preview TOML."""
import datetime
import io
import sqlite3
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli as cli_module
from devdeck_harness.chain import choose_provider
from devdeck_harness.config import load_harness
from devdeck_harness.journal import SCHEMA_VERSION, connect, connect_readonly, snapshot
from devdeck_harness.review import ReviewConfigError, run_review

NOW = datetime.datetime(2026, 1, 1, 12, 0, tzinfo=datetime.timezone.utc)


class _Stub:
    def __init__(self, name, model=None, available=True):
        self.name = name
        self.model = model
        self._available = available

    def available(self):
        return self._available


class ReviewerCompatTests(unittest.TestCase):
    def _run(self, **kw):
        def runner(argv, cwd, cap_s):
            return 1, "", ""

        with tempfile.TemporaryDirectory() as worktree:
            return run_review(worktree, "PASS", "brief", 60, runner=runner, **kw)

    def test_incompatible_model_without_effort_rejected(self):
        with self.assertRaises(ReviewConfigError):
            self._run(model="gemini-2.5-pro")

    def test_incompatible_model_with_effort_rejected(self):
        with self.assertRaises(ReviewConfigError):
            self._run(model="claude-opus-9", effort="high")

    def test_compatible_models_accepted_with_and_without_effort(self):
        for model in ("haiku", "sonnet", "opus"):
            for effort in (None, "low", "max"):
                with self.subTest(model=model, effort=effort):
                    result = self._run(model=model, effort=effort)
                    self.assertEqual(result["status"], "UNAVAILABLE")
                    self.assertEqual(result["requested_model"], model)
                    self.assertEqual(result["effective_model"], model)
                    self.assertEqual(result["requested_effort"], effort)

    def test_bad_effort_rejected(self):
        with self.assertRaises(ValueError):
            self._run(effort="turbo")

    def test_sensitive_without_authorisation_pauses(self):
        with self.assertRaises(ReviewConfigError):
            self._run(changed_paths=["harness/x.toml"],
                      sensitive_paths=["harness/"])

    def test_sensitive_with_authorisation_escalates_and_records(self):
        result = self._run(model="sonnet", effort="high",
                           changed_paths=["harness/x.toml"],
                           sensitive_paths=["harness/"],
                           allow_sensitive_escalation=True)
        self.assertEqual(result["effective_model"], "opus")
        self.assertEqual(result["requested_model"], "sonnet")
        self.assertEqual(result["requested_effort"], "high")

    def test_cli_reviewer_rejects_incompatible_before_inference(self):
        harness = {"roles": {"reviewer": "gemini-2.5-pro"}}
        with tempfile.TemporaryDirectory() as repo:
            (Path(repo) / "harness").mkdir()
            (Path(repo) / "harness" / "harness.toml").write_text(
                '[project]\nname = "x"\n'
            )
            with self.assertRaises(ValueError):
                cli_module._reviewer(repo, harness)


class JournalObservabilityTests(unittest.TestCase):
    def test_v3_migration_and_readonly_legacy(self):
        self.assertEqual(SCHEMA_VERSION, 4)
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "journal.db")
            raw = sqlite3.connect(path)
            raw.executescript(
                """
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO meta VALUES ('schema_version', '1');
                CREATE TABLE tasks (
                  id TEXT PRIMARY KEY, title TEXT NOT NULL,
                  status TEXT NOT NULL CHECK (status IN ('TODO','IN_PROGRESS','REVIEW','DONE','BLOCKED','DEFERRED')),
                  attempts_counted INTEGER NOT NULL DEFAULT 0,
                  attempt_budget INTEGER NOT NULL DEFAULT 6,
                  repair_rounds INTEGER NOT NULL DEFAULT 0,
                  base TEXT, candidate TEXT, evidence TEXT NOT NULL DEFAULT '',
                  blocked_reason TEXT, decision_id TEXT, updated_at TEXT NOT NULL
                );
                CREATE TABLE attempts (
                  id INTEGER PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id),
                  n INTEGER NOT NULL,
                  role TEXT NOT NULL CHECK (role IN ('code','repair','review')),
                  provider TEXT NOT NULL, model TEXT, started_at TEXT NOT NULL, ended_at TEXT,
                  outcome TEXT, counted INTEGER NOT NULL DEFAULT 0,
                  pid INTEGER, unit TEXT, patch_path TEXT, patch_sha256 TEXT,
                  tokens_in INTEGER, tokens_out INTEGER
                );
                CREATE TABLE decisions (
                  id TEXT PRIMARY KEY, task TEXT, kind TEXT NOT NULL,
                  status TEXT NOT NULL CHECK (status IN ('OPEN','ANSWERED','APPLIED','EXPIRED')),
                  created_at TEXT NOT NULL, deadline TEXT, answer TEXT, answered_by TEXT
                );
                INSERT INTO tasks (id, title, status, updated_at)
                  VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z');
                INSERT INTO attempts (task, n, role, provider, model, started_at)
                  VALUES ('T-1', 1, 'code', 'fake', NULL, '2026-01-01T00:00:00Z');
                """
            )
            raw.commit()
            raw.close()
            # Read-only legacy read before any writable connect: must work.
            ro = connect_readonly(path)
            self.addCleanup(ro.close)
            snap = snapshot(ro)
            attempt = snap["tasks"][0]["attempts"][0]
            self.assertIsNone(attempt["model_requested"])
            self.assertIsNone(attempt["model_effective"])
            self.assertEqual(snap["schema_version"], 1)
            ro.close()
            conn = connect(path)
            self.addCleanup(conn.close)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(attempts)")}
            self.assertIn("model_requested", cols)
            self.assertIn("model_effective", cols)
            self.assertEqual(
                conn.execute(
                    "SELECT value FROM meta WHERE key = 'schema_version'"
                ).fetchone()[0],
                "4",
            )
            # Legacy attempt row untouched.
            self.assertIsNone(
                conn.execute("SELECT model_requested FROM attempts").fetchone()[0]
            )

    def test_requested_and_effective_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(str(Path(tmp) / "journal.db"))
            self.addCleanup(conn.close)
            conn.execute(
                "INSERT INTO tasks (id, title, status, updated_at)"
                " VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO attempts (task, n, role, provider, model, started_at,"
                " model_requested, model_effective, effort_requested, outcome)"
                " VALUES ('T-1', 1, 'code', 'claude-haiku', 'sonnet',"
                " '2026-01-01T00:00:00Z', 'sonnet', 'opus', 'high', 'OK')"
            )
            conn.commit()
            attempt = snapshot(conn)["tasks"][0]["attempts"][0]
            self.assertEqual(attempt["model_requested"], "sonnet")
            self.assertEqual(attempt["model_effective"], "opus")
            self.assertEqual(attempt["effort_requested"], "high")
            self.assertIsNone(attempt["tokens_in"])


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.conn = connect(Path(self._tmp.name) / "journal.db")
        self.addCleanup(self.conn.close)
        self.conn.execute(
            "INSERT INTO tasks (id, title, status, updated_at)"
            " VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z')"
        )
        self.conn.commit()

    def _attempt(self, provider, model, outcome="IMPL_FAIL", counted=1, n=1):
        self.conn.execute(
            "INSERT INTO attempts"
            " (task, n, role, provider, model, started_at, outcome, counted)"
            " VALUES ('T-1', ?, 'code', ?, ?, ?, ?, ?)",
            (n, provider, model, NOW.isoformat(), outcome, counted),
        )
        self.conn.commit()

    def test_two_counted_failures_tier_claude_exact_identity(self):
        self._attempt("claude-haiku", "sonnet", n=1)
        self._attempt("claude-haiku", "sonnet", outcome="TIMEOUT", n=2)
        sonnet = _Stub("claude-haiku", model="sonnet")
        adapters = {
            "claude-haiku|sonnet": sonnet,
            "agy": _Stub("agy"),
        }
        chosen = choose_provider(
            "small", {"small": ["claude-haiku|sonnet", "agy"]},
            adapters, self.conn, NOW, task="T-1",
        )
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.name, "agy")

    def test_legacy_bare_provider_rows_tier_exact_model(self):
        # Legacy rows: provider claude-haiku, model sonnet (or NULL model
        # under the claude channel) must still tier the exact identity.
        self._attempt("claude-haiku", "sonnet", n=1)
        self._attempt("claude", "sonnet", n=2)
        sonnet = _Stub("claude-haiku", model="sonnet")
        adapters = {
            "claude-haiku|sonnet": sonnet,
            "agy": _Stub("agy"),
        }
        chosen = choose_provider(
            "small", {"small": ["claude-haiku|sonnet", "agy"]},
            adapters, self.conn, NOW, task="T-1",
        )
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.name, "agy")

    def test_one_failure_keeps_exact_identity(self):
        self._attempt("claude-haiku", "sonnet", n=1)
        sonnet = _Stub("claude-haiku", model="sonnet")
        adapters = {"claude-haiku|sonnet": sonnet, "agy": _Stub("agy")}
        chosen = choose_provider(
            "small", {"small": ["claude-haiku|sonnet", "agy"]},
            adapters, self.conn, NOW, task="T-1",
        )
        self.assertIs(chosen, sonnet)

    def test_runner_entries_exact_for_sonnet_opus_bare_for_haiku(self):
        from devdeck_harness.runner import Runner

        runner = Runner.__new__(Runner)
        runner.harness = {
            "coder_order": ["haiku", "sonnet", "opus"],
            "approved_models": [],
        }
        entries = runner._coder_entries()
        self.assertIn(("claude-haiku", "claude-haiku"), entries)
        self.assertIn(("claude-haiku|sonnet", "claude-haiku"), entries)
        self.assertIn(("claude-haiku|opus", "claude-haiku"), entries)


class ConfigAndPreviewTests(unittest.TestCase):
    def test_review_authorisation_parsed_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.toml"
            base = (
                '[project]\nname = "x"\n\n'
                '[gates.build]\ncommands = ["true"]\n'
            )
            path.write_text(base)
            self.assertFalse(
                load_harness(path)["review"]["allow_sensitive_escalation"]
            )
            path.write_text(
                base + "\n[review]\nallow_sensitive_escalation = true\n"
            )
            self.assertTrue(
                load_harness(path)["review"]["allow_sensitive_escalation"]
            )
            path.write_text(base + '\n[review]\nallow_sensitive_escalation = "yes"\n')
            with self.assertRaises(ValueError):
                load_harness(path)

    def test_setup_preview_toml_parses_with_allow_clis_at_top_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "harness").mkdir(parents=True)
            (repo / "harness" / "harness.toml").write_text(
                '[project]\nname = "x"\n\n[coder_chain]\n'
                'allow_clis = ["opencode"]\ncoder_order = ["haiku"]\n\n'
                "[[coder_chain.approved_models]]\n"
                'cli = "opencode"\nmodel = "custom/x:free"\n'
            )
            out = io.StringIO()
            with mock.patch.object(
                cli_module, "detect_clis",
                return_value=[{"name": "opencode", "path": "/fake/opencode",
                               "logged_in": True}],
            ):
                with mock.patch.object(cli_module, "discover_models", return_value=[]):
                    with mock.patch("sys.stdout", out):
                        code = cli_module.main(
                            ["--repo", str(repo), "--state-dir", str(repo), "setup"]
                        )
            self.assertEqual(code, 0)
            text = out.getvalue()
            block = text[text.find("[roles]"):]
            block = block.split("Chạy lại")[0].strip()
            data = tomllib.loads(block)
            self.assertEqual(data["coder_chain"]["allow_clis"], ["opencode"])
            self.assertEqual(
                data["coder_chain"]["approved_models"][0]["model"], "custom/x:free"
            )
            self.assertNotIn(
                "allow_clis", data["coder_chain"]["approved_models"][0]
            )


if __name__ == "__main__":
    unittest.main()
