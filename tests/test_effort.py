"""T19 effort configuration: legacy defaults, propagation, rejection,
manual preservation, and journal migration/recording."""

import io
import sqlite3
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli as cli_module
from devdeck_harness.adapters import (
    AgyAdapter,
    ClaudeHaikuAdapter,
    OpenCodeFreeAdapter,
    registry,
)
from devdeck_harness.config import (
    ConfigError,
    load_harness,
    merge_roles_toml,
    render_roles_toml,
)
from devdeck_harness.journal import SCHEMA_VERSION, connect, snapshot
from devdeck_harness.review import run_review

BASE = """
[project]
name = "demo"

[gates.build]
commands = ["echo build"]
"""

DEEPSEEK = "opencode/deepseek-v4.1-flash-free"


class LegacyDefaultTests(unittest.TestCase):
    def test_default_commands_unchanged(self):
        self.assertEqual(
            registry()["claude-haiku"].command("brief"),
            [
                "claude",
                "-p",
                "brief",
                "--model",
                "haiku",
                "--permission-mode",
                "acceptEdits",
                "--tools",
                "Read,Edit,Write,Glob,Grep",
                "--strict-mcp-config",
                "--setting-sources",
                "user",
            ],
        )
        self.assertEqual(
            registry()["opencode-free"].command("brief"),
            ["opencode", "run", "--auto", "-m", DEEPSEEK, "brief"],
        )
        self.assertEqual(
            registry()["agy"].command("brief"),
            ["agy", "-p", "brief", "--mode", "accept-edits"],
        )
        for name in ("claude-haiku", "opencode-free", "agy"):
            argv = registry()[name].command("brief")
            self.assertNotIn("--effort", argv)
            self.assertNotIn("--variant", argv)

    def test_legacy_config_has_no_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.toml"
            path.write_text(BASE + '[roles]\nreviewer = "sonnet"\n')
            harness = load_harness(path)
        self.assertEqual(
            harness["effort"],
            {"planner": None, "reviewer": None, "supervisor": None},
        )
        self.assertEqual(harness["coder_effort"], {})


class CoderEffortPropagationTests(unittest.TestCase):
    def test_claude_effort_reaches_command(self):
        adapter = ClaudeHaikuAdapter(model="sonnet", effort="high")
        argv = adapter.command("brief")
        self.assertEqual(argv[argv.index("--model") + 1], "sonnet")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        # sandbox permission flags preserved
        self.assertIn("--permission-mode", argv)
        self.assertIn("acceptEdits", argv)

    def test_claude_haiku_alias_with_effort(self):
        argv = ClaudeHaikuAdapter(effort="low").command("brief")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")

    def test_opencode_variant_reaches_command(self):
        adapter = OpenCodeFreeAdapter(model=DEEPSEEK, effort="max")
        argv = adapter.command("brief")
        self.assertEqual(argv[argv.index("--variant") + 1], "max")
        self.assertIn("--auto", argv)

    def test_run_goes_through_sandbox_with_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = mock.Mock(returncode=0)
            proc.communicate.return_value = ("", "")
            with mock.patch(
                "devdeck_harness.adapters.subprocess.Popen", return_value=proc
            ) as popen:
                OpenCodeFreeAdapter(model=DEEPSEEK, effort="low").run(
                    "brief", Path(tmp), 7
                )
                launched = popen.call_args.args[0]
        self.assertTrue(launched[0].endswith("scripts/coder-sandbox.sh"))
        self.assertIn("--variant", launched)
        self.assertEqual(launched[launched.index("--variant") + 1], "low")


class UnsupportedEffortTests(unittest.TestCase):
    def test_bad_claude_effort_rejected_before_command(self):
        with self.assertRaises(ValueError):
            ClaudeHaikuAdapter(effort="turbo").command("brief")

    def test_unsupported_claude_model_rejected(self):
        with self.assertRaises(ValueError):
            ClaudeHaikuAdapter(model="claude-opus-9")

    def test_opencode_variant_not_offered_by_model_rejected(self):
        # deepseek offers low/high/max only — medium is not a variant there
        with self.assertRaises(ValueError):
            OpenCodeFreeAdapter(model=DEEPSEEK, effort="medium").command("brief")

    def test_opencode_unknown_model_effort_rejected(self):
        with self.assertRaises(ValueError):
            OpenCodeFreeAdapter(
                model="opencode/big-pickle", effort="high"
            ).command("brief")

    def test_agy_effort_rejected(self):
        adapter = AgyAdapter()
        adapter.effort = "high"
        with self.assertRaises(ValueError):
            adapter.command("brief")

    def test_run_validates_before_spawning(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "devdeck_harness.adapters.subprocess.Popen"
            ) as popen:
                with self.assertRaises(ValueError):
                    ClaudeHaikuAdapter(effort="turbo").run(
                        "brief", Path(tmp), 5
                    )
            popen.assert_not_called()

    def test_invalid_config_effort_rejected_at_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.toml"
            path.write_text(BASE + '[effort]\nreviewer = "turbo"\n')
            with self.assertRaises(ConfigError):
                load_harness(path)


class ReviewerEffortTests(unittest.TestCase):
    def _capture_argv(self, **kwargs):
        seen = []

        def runner(argv, cwd, cap_s):
            seen.append(argv)
            return 1, "", ""

        with tempfile.TemporaryDirectory() as worktree:
            run_review(worktree, "PASS", "brief", 60, runner=runner, **kwargs)
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_reviewer_effort_propagates(self):
        argv = self._capture_argv(effort="xhigh")
        self.assertEqual(argv[argv.index("--effort") + 1], "xhigh")
        self.assertEqual(argv[-2], "--")
        self.assertEqual(argv[-1], "brief")

    def test_reviewer_without_effort_unchanged(self):
        argv = self._capture_argv()
        self.assertNotIn("--effort", argv)

    def test_bad_reviewer_effort_rejected(self):
        with self.assertRaises(ValueError):
            self._capture_argv(effort="turbo")

    def test_reviewer_effort_for_non_claude_model_rejected(self):
        # reviewer runs via the claude binary: an effort configured for a
        # non-claude alias must be rejected, never sent as --effort
        with self.assertRaises(ValueError):
            self._capture_argv(model="gemini-2.5-pro", effort="high")
        with self.assertRaises(ValueError):
            self._capture_argv(model="claude-opus-9", effort="high")

    def test_reviewer_no_effort_for_non_claude_model_rejected(self):
        # No explicit effort does not make an incompatible model legal:
        # the reviewer runs via the claude binary (haiku/sonnet/opus only).
        with self.assertRaises(ValueError):
            self._capture_argv(model="gemini-2.5-pro")

    def test_reviewer_effort_applies_to_escalated_opus(self):
        argv = self._capture_argv(
            model="sonnet",
            effort="low",
            changed_paths=["harness/x.py"],
            sensitive_paths=["harness/"],
            allow_sensitive_escalation=True,
        )
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")

    def test_cli_reviewer_passes_configured_effort(self):
        harness = {
            "roles": {"reviewer": "sonnet"},
            "effort": {"reviewer": "high"},
        }
        seen = {}

        def fake_run_review(worktree, gate, brief, cap, **kw):
            seen.update(kw)
            return {"status": "OK"}

        with tempfile.TemporaryDirectory() as repo:
            (Path(repo) / "harness").mkdir()
            (Path(repo) / "harness" / "harness.toml").write_text(BASE)
            with mock.patch.object(
                cli_module.review_module, "run_review", fake_run_review
            ):
                reviewer = cli_module._reviewer(repo, harness)
                reviewer(repo, "brief", [])
        self.assertEqual(seen.get("effort"), "high")
        self.assertEqual(seen.get("model"), "sonnet")


class ConfigEffortTests(unittest.TestCase):
    def _load(self, extra):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.toml"
            path.write_text(BASE + extra)
            return load_harness(path)

    def test_role_and_coder_effort_parsed(self):
        harness = self._load(
            '[effort]\nplanner = "max"\nreviewer = "high"\n\n'
            "[coder_chain]\n"
            'coder_order = ["haiku", "'
            + DEEPSEEK
            + '"]\n'
            f'models = {{ "haiku" = "low", "{DEEPSEEK}" = "max" }}\n'
        )
        self.assertEqual(harness["effort"]["reviewer"], "high")
        self.assertEqual(harness["effort"]["planner"], "max")
        self.assertEqual(harness["coder_effort"]["haiku"], "low")
        self.assertEqual(harness["coder_effort"][DEEPSEEK], "max")

    def test_unknown_role_effort_rejected(self):
        with self.assertRaises(ConfigError):
            self._load('[effort]\nboss = "high"\n')

    def test_bad_coder_effort_rejected(self):
        with self.assertRaises(ConfigError):
            self._load('[coder_chain]\nmodels = { "haiku" = "turbo" }\n')

    def test_render_round_trip_and_allow_clis_order(self):
        text = render_roles_toml(
            {"reviewer": "sonnet"},
            ["haiku"],
            approved_models=[{"cli": "opencode", "model": "custom/x:free"}],
            effort={"reviewer": "high"},
            coder_effort={"haiku": "low"},
        )
        data = tomllib.loads(text)
        self.assertEqual(data["effort"]["reviewer"], "high")
        self.assertEqual(data["coder_chain"]["models"], {"haiku": "low"})
        self.assertEqual(
            data["coder_chain"]["approved_models"][0]["model"], "custom/x:free"
        )

    def test_render_escapes_control_characters(self):
        for value in ("a\nb", "a\rb", "a\tb", "a\x01b", 'a"b\\c'):
            with self.subTest(value=value):
                text = render_roles_toml({"planner": value}, ["haiku"])
                data = tomllib.loads(text)
                self.assertEqual(data["roles"]["planner"], value)

    def test_setup_rerun_preserves_manual_effort(self):
        existing = (
            '[project]\nname = "x"\n\n[roles]\nplanner = "my-planner"\n\n'
            '[effort]\nplanner = "low"\nreviewer = "xhigh"\n\n'
            "[coder_chain]\n"
            'allow_clis = ["opencode"]\n'
            'coder_order = ["haiku"]\n'
            f'models = {{ "haiku" = "medium" }}\n\n'
            "[[coder_chain.approved_models]]\n"
            'cli = "opencode"\nmodel = "custom/keep:free"\n'
        )
        merged = merge_roles_toml(existing, {"planner": "my-planner"}, ["haiku"])
        data = tomllib.loads(merged)
        self.assertEqual(data["effort"], {"planner": "low", "reviewer": "xhigh"})
        self.assertEqual(
            data["coder_chain"]["models"], {"haiku": "medium"}
        )
        self.assertEqual(data["coder_chain"]["allow_clis"], ["opencode"])
        # allow_clis must render before the approved_models tables (valid TOML)
        self.assertLess(
            merged.index("allow_clis"), merged.index("[[coder_chain.approved_models]]")
        )

    def test_setup_preview_honest_about_unused_roles(self):
        # With CLIs detected the role suggestion stays and must honestly
        # say planner/supervisor have no consumer yet.
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as repo:
            with mock.patch.object(
                cli_module, "detect_clis",
                return_value=[{"name": "claude", "path": "/fake/claude",
                               "logged_in": True}],
            ):
                with mock.patch.object(cli_module, "discover_models", return_value=[]):
                    with mock.patch("sys.stdout", out):
                        code = cli_module.main(
                            ["--repo", repo, "--state-dir", repo, "setup"]
                        )
        self.assertEqual(code, 0)
        self.assertIn("chưa có consumer", out.getvalue())
        # With nothing detected the whole (empty) section is omitted.
        out2 = io.StringIO()
        with tempfile.TemporaryDirectory() as repo:
            with mock.patch.object(cli_module, "detect_clis", return_value=[]):
                with mock.patch("sys.stdout", out2):
                    code2 = cli_module.main(
                        ["--repo", repo, "--state-dir", repo, "setup"]
                    )
        self.assertEqual(code2, 0)
        self.assertNotIn("Gợi ý vai trò", out2.getvalue())


class JournalEffortTests(unittest.TestCase):
    def test_fresh_db_is_v4_with_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(str(Path(tmp) / "journal.db"))
            self.addCleanup(conn.close)
            self.assertEqual(SCHEMA_VERSION, 4)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(attempts)")}
            self.assertIn("effort_requested", cols)
            self.assertIn("model_requested", cols)
            self.assertIn("model_effective", cols)
            self.assertIn("coder_model_requested", cols)
            self.assertIn("coder_effort_requested", cols)
            self.assertIn("metadata_status", cols)
            review_cols = {r[1] for r in conn.execute("PRAGMA table_info(reviews)")}
            self.assertIn("reviewer_model_requested", review_cols)
            self.assertIn("reviewer_model_effective", review_cols)
            self.assertIn("reviewer_effort_requested", review_cols)
            version = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()[0]
            self.assertEqual(version, "4")

    def test_v1_db_migrates_additively(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "journal.db")
            raw = sqlite3.connect(path)
            raw.executescript(
                """
                CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO meta VALUES ('schema_version', '1');
                CREATE TABLE tasks (
                  id TEXT PRIMARY KEY, title TEXT NOT NULL,
                  status TEXT NOT NULL,
                  attempts_counted INTEGER NOT NULL DEFAULT 0,
                  attempt_budget INTEGER NOT NULL DEFAULT 6,
                  repair_rounds INTEGER NOT NULL DEFAULT 0,
                  base TEXT, candidate TEXT, evidence TEXT NOT NULL DEFAULT '',
                  blocked_reason TEXT, decision_id TEXT, updated_at TEXT NOT NULL
                );
                CREATE TABLE attempts (
                  id INTEGER PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id),
                  n INTEGER NOT NULL, role TEXT NOT NULL,
                  provider TEXT NOT NULL, model TEXT, started_at TEXT NOT NULL,
                  ended_at TEXT, outcome TEXT,
                  counted INTEGER NOT NULL DEFAULT 0,
                  pid INTEGER, unit TEXT, patch_path TEXT, patch_sha256 TEXT,
                  tokens_in INTEGER, tokens_out INTEGER
                );
                INSERT INTO tasks (id, title, status, updated_at)
                  VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z');
                INSERT INTO attempts (task, n, role, provider, model, started_at)
                  VALUES ('T-1', 1, 'code', 'fake', NULL, '2026-01-01T00:00:00Z');
                """
            )
            raw.commit()
            raw.close()
            conn = connect(path)
            self.addCleanup(conn.close)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(attempts)")}
            self.assertIn("effort_requested", cols)
            self.assertIn("model_requested", cols)
            self.assertIn("model_effective", cols)
            # legacy row untouched: requested stays NULL, never "observed"
            self.assertIsNone(
                conn.execute("SELECT effort_requested FROM attempts").fetchone()[0]
            )
            version = conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()[0]
            self.assertEqual(version, "4")

    def test_requested_effort_recorded_and_in_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(str(Path(tmp) / "journal.db"))
            self.addCleanup(conn.close)
            conn.execute(
                "INSERT INTO tasks (id, title, status, updated_at)"
                " VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO attempts (task, n, role, provider, model,"
                " started_at, effort_requested)"
                " VALUES ('T-1', 1, 'code', 'opencode-free', ?,"
                " '2026-01-01T00:00:00Z', 'max')",
                (DEEPSEEK,),
            )
            conn.commit()
            snap = snapshot(conn)
            effort = snap["tasks"][0]["attempts"][0]["effort_requested"]
            self.assertEqual(effort, "max")


class RunnerEffortBindingTests(unittest.TestCase):
    def _make(self, harness):
        from devdeck_harness.runner import Runner

        runner = Runner.__new__(Runner)
        runner.harness = harness
        return runner

    def test_unsupported_coder_effort_pauses_before_attempt(self):
        # agy has no verified effort: configuring one must pause with a
        # decision file, not crash mid-cycle or burn attempt budget
        import datetime

        from devdeck_harness.adapters import AgyAdapter
        from devdeck_harness.journal import connect
        from devdeck_harness.runner import Runner

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            conn = connect(str(state / "journal.db"))
            self.addCleanup(conn.close)
            conn.execute(
                "INSERT INTO tasks (id, title, status, updated_at)"
                " VALUES ('T-1', 'one', 'TODO', '2026-01-01T00:00:00Z')"
            )
            conn.commit()
            runner = Runner.__new__(Runner)
            runner.repo = Path(tmp)
            runner.state_dir = state
            runner.harness = {"project": {}, "gates": {}, "chain": {}, "disk": {}}
            runner.plan = {
                "T-1": {
                    "title": "one",
                    "acceptance": "a.md",
                    "scope": ["x.py"],
                    "gates": [],
                    "size": "small",
                    "deps": [],
                }
            }
            runner.conn = conn
            runner.adapters = {}
            runner.reviewer = None
            runner.branch = "main"
            runner.now = lambda: datetime.datetime.now(datetime.timezone.utc)
            runner.cap_s = 5
            runner.sandbox_gates = False
            runner.disk_free_gb = None
            agy = AgyAdapter()
            agy.effort = "high"
            outcome = runner._cycle("T-1", agy)
            self.assertEqual(outcome, "PAUSE")
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute("SELECT status FROM tasks WHERE id = 'T-1'").fetchone()[0],
                "BLOCKED",
            )
            kinds = conn.execute("SELECT kind FROM decisions").fetchall()
            self.assertEqual(kinds, [("pause",)])

    def test_claude_sonnet_coder_entry_bound(self):
        runner = self._make(
            {
                "coder_order": ["sonnet"],
                "coder_effort": {"sonnet": "high"},
                "approved_models": [],
            }
        )
        entries = runner._coder_entries()
        self.assertIn(("claude-haiku|sonnet", "claude-haiku"), entries)

    def test_opencode_effort_bound_to_copy_not_registry(self):
        runner = self._make(
            {
                "coder_order": [DEEPSEEK],
                "coder_effort": {DEEPSEEK: "max"},
                "approved_models": [],
            }
        )
        base = registry()["opencode-free"]
        bound = runner._adapter_for_model(
            "T-1", base, "opencode-free|" + DEEPSEEK
        )
        self.assertEqual(bound.model, DEEPSEEK)
        self.assertEqual(bound.effort, "max")
        self.assertIsNone(base.effort)


if __name__ == "__main__":
    unittest.main()
