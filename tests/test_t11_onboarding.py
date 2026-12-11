"""T11 onboarding E2E (Phase B): temp repos, mocked subprocesses, fake adapters.

Scenarios from the task (B7):
1. Claude-only (Haiku coder, Sonnet backup, Opus reviewer, independent effort)
2. OpenCode multiple discovered models (explicit approval, manual order,
   rejection of unapproved unknown)
3. Mixed CLI (role capabilities + exact routing)
4. No supported CLI (clear instructions, nothing invented, no inference)
5. Existing project (preserve config/journal/task state/approvals/choices)
6. Invalid model/effort + cancellation (no inference, no writes, no budget)
7. Plan approval (valid starts runner; failed never starts)
"""
import io
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli as cli_module
from devdeck_harness.journal import connect, snapshot

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _detect(*names):
    return [{"name": n, "path": f"/fake/bin/{n}", "logged_in": True} for n in names]


def _run_init(repo, state, *extra, detected=None, discovered=None, inputs=None):
    out, err = io.StringIO(), io.StringIO()
    patches = []
    patches.append(mock.patch.object(
        cli_module, "detect_clis", return_value=detected if detected is not None else []))
    if discovered is not None:
        patches.append(mock.patch.object(cli_module, "discover_models", return_value=discovered))
    for p in patches:
        p.start()
    old_in, old_out, old_err = __import__("sys").stdin, __import__("sys").stdout, __import__("sys").stderr
    import sys
    fake_in = io.StringIO(inputs) if inputs is not None else io.StringIO("")
    try:
        sys.stdin = fake_in
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = cli_module.main(
                ["--repo", str(repo), "--state-dir", str(state), "init", *extra]
            )
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.stdin = old_in
        for p in patches:
            p.stop()
    return code, out.getvalue() + err.getvalue()


def _harness_toml(repo):
    return Path(repo, "harness", "harness.toml")


def _load(repo):
    return tomllib.loads(_harness_toml(repo).read_text())


class InitScaffoldTests(unittest.TestCase):
    def test_fresh_init_creates_structure_and_preserves_on_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            _git(repo, "init", "-q", "-b", "main")
            (repo / "package.json").write_text(
                '{"name": "demo-app", "scripts": {"test": "node --test"}}'
            )
            detected = _detect("claude")
            code, out = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                detected=detected, discovered=[],
            )
            self.assertEqual(code, 0, out)
            self.assertTrue((repo / "harness" / "harness.toml").exists())
            self.assertTrue((repo / "harness" / "plan.toml").exists())
            self.assertTrue((repo / "AGENTS.md").exists())
            self.assertTrue((repo / "CLAUDE.md").exists())
            self.assertTrue((repo / ".claude" / "rules" / "harness.md").exists())
            self.assertTrue((repo / ".claude" / "agents" / "reviewer.md").exists())
            data = _load(repo)
            self.assertIn("project", data)
            self.assertIn("gates", data)
            # never overwrite operator edits on rerun
            agents = (repo / "AGENTS.md").read_text()
            (repo / "AGENTS.md").write_text(agents + "\nKEEPME\n")
            code2, out2 = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                detected=detected, discovered=[],
            )
            self.assertEqual(code2, 0, out2)
            self.assertIn("KEEPME", (repo / "AGENTS.md").read_text())


class ClaudeOnlyTests(unittest.TestCase):
    def test_claude_only_haiku_sonnet_opus_independent_effort(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "custom",
                "--reviewer", "opus",
                "--coder", "haiku", "--coder", "sonnet",
                "--effort-reviewer", "high",
                "--coder-effort", "haiku=low", "--coder-effort", "sonnet=medium",
                "--project-name", "claude-app", "--integration-branch", "main",
                "--gate", "python3 -m unittest discover -s tests",
                "--allow-sensitive-escalation",
                detected=_detect("claude"), discovered=[],
            )
            self.assertEqual(code, 0, out)
            data = _load(repo)
            self.assertEqual(data["roles"]["reviewer"], "opus")
            self.assertEqual(data["coder_chain"]["coder_order"], ["haiku", "sonnet"])
            self.assertEqual(data["effort"]["reviewer"], "high")
            self.assertEqual(data["coder_chain"]["models"]["haiku"], "low")
            self.assertEqual(data["coder_chain"]["models"]["sonnet"], "medium")
            self.assertTrue(data["review"]["allow_sensitive_escalation"])


class OpenCodeCustomTests(unittest.TestCase):
    DISCOVERED = [
        {"cli": "opencode", "model": "opencode/deepseek-v4.1-flash-free"},
        {"cli": "opencode", "model": "custom/owner-model:free"},
    ]

    def test_custom_approval_and_manual_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "custom",
                "--coder", "custom/owner-model:free",
                "--coder", "opencode/deepseek-v4.1-flash-free",
                "--approve-model", "custom/owner-model:free",
                "--project-name", "oc-app", "--integration-branch", "main",
                "--gate", "python3 -m unittest discover -s tests",
                detected=_detect("opencode"), discovered=list(self.DISCOVERED),
            )
            self.assertEqual(code, 0, out)
            data = _load(repo)
            self.assertIn(
                {"cli": "opencode", "model": "custom/owner-model:free"},
                data["coder_chain"]["approved_models"],
            )
            self.assertEqual(
                data["coder_chain"]["coder_order"],
                ["custom/owner-model:free", "opencode/deepseek-v4.1-flash-free"],
            )

    def test_unapproved_unknown_model_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "custom",
                "--coder", "custom/owner-model:free",
                "--project-name", "oc-app", "--integration-branch", "main",
                "--gate", "python3 -m unittest discover -s tests",
                detected=_detect("opencode"), discovered=list(self.DISCOVERED),
            )
            self.assertEqual(code, 2, out)
            self.assertFalse(_harness_toml(repo).exists())


class MixedCliTests(unittest.TestCase):
    def test_role_capabilities_and_exact_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                "--project-name", "mixed-app", "--integration-branch", "main",
                "--gate", "python3 -m unittest discover -s tests",
                detected=_detect("claude", "opencode", "agy"),
                discovered=[{"cli": "opencode",
                             "model": "opencode/deepseek-v4.1-flash-free"}],
            )
            self.assertEqual(code, 0, out)
            data = _load(repo)
            # Reviewer must be runnable (claude alias), never gemini/etc.
            self.assertIn(data["roles"]["reviewer"], ("haiku", "sonnet", "opus"))
            self.assertTrue(data["coder_chain"]["coder_order"])
            # Exact routing: runner identities per model.
            from devdeck_harness.config import load_harness
            from devdeck_harness.runner import Runner

            harness = load_harness(_harness_toml(repo))
            runner = Runner.__new__(Runner)
            runner.harness = harness
            identities = [i for (i, _p) in runner._coder_entries()]
            self.assertTrue(identities)
            for identity in identities:
                self.assertTrue(
                    "|" in identity or identity in
                    ("claude-haiku", "agy", "opencode-free", "codex", "ollama", "fake"),
                    identity,
                )


class NoCliTests(unittest.TestCase):
    def test_no_supported_cli_no_invented_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                detected=[], discovered=[],
            )
            self.assertEqual(code, 1, out)
            self.assertIn("Không phát hiện CLI", out)
            self.assertFalse(_harness_toml(repo).exists())
            self.assertFalse((repo / "AGENTS.md").exists())


class ExistingProjectTests(unittest.TestCase):
    def test_preserves_config_journal_and_choices(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            state.mkdir()
            (repo / "harness").mkdir()
            _harness_toml(repo).write_text(
                '[project]\nname = "keepme"\n\n'
                "[gates.unit]\n"
                'commands = ["python3 -m unittest discover -s tests"]\n\n'
                '[roles]\nreviewer = "haiku"\nplanner = "my-planner"\n\n'
                "[effort]\nreviewer = \"low\"\n\n"
                "[coder_chain]\n"
                'coder_order = ["haiku"]\nallow_clis = ["claude"]\n\n'
                "[[coder_chain.approved_models]]\n"
                'cli = "opencode"\nmodel = "custom/keep:free"\n'
            )
            conn = connect(str(state / "journal.db"))
            conn.execute(
                "INSERT INTO tasks (id, title, status, updated_at)"
                " VALUES ('T-9', 'keep', 'DONE', '2026-01-01T00:00:00Z')"
            )
            conn.commit()
            conn.close()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                "--integration-branch", "main",
                "--gate", "python3 -m unittest discover -s tests",
                detected=_detect("claude"), discovered=[],
            )
            self.assertEqual(code, 0, out)
            data = _load(repo)
            self.assertEqual(data["project"]["name"], "keepme")
            # Existing project keeps its gates/evidence (never invented,
            # never overwritten); the explicit --gate above is identical.
            self.assertEqual(
                data["gates"]["unit"]["commands"],
                ["python3 -m unittest discover -s tests"],
            )
            self.assertEqual(data["roles"]["reviewer"], "haiku")
            self.assertEqual(data["roles"]["planner"], "my-planner")
            self.assertEqual(data["effort"]["reviewer"], "low")
            self.assertEqual(data["coder_chain"]["coder_order"], ["haiku"])
            self.assertEqual(data["coder_chain"]["allow_clis"], ["claude"])
            self.assertEqual(
                data["coder_chain"]["approved_models"][0]["model"], "custom/keep:free"
            )
            ro = connect(str(state / "journal.db"))
            self.addCleanup(ro.close)
            snap = snapshot(ro)
            self.assertEqual([t["id"] for t in snap["tasks"]], ["T-9"])
            self.assertEqual(snap["tasks"][0]["status"], "DONE")


class InvalidAndCancelTests(unittest.TestCase):
    def test_invalid_reviewer_model_no_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "custom", "--reviewer", "gpt-5",
                "--project-name", "x-app", "--integration-branch", "main",
                "--gate", "python3 -m unittest discover -s tests",
                detected=_detect("claude"), discovered=[],
            )
            self.assertEqual(code, 2, out)
            self.assertFalse(_harness_toml(repo).exists())

    def test_invalid_effort_no_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--yes", "--mode", "custom",
                "--effort-reviewer", "turbo",
                "--project-name", "x-app", "--integration-branch", "main",
                "--gate", "python3 -m unittest discover -s tests",
                detected=_detect("claude"), discovered=[],
            )
            self.assertEqual(code, 2, out)
            self.assertFalse(_harness_toml(repo).exists())

    def test_interactive_cancel_and_eof_no_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            # EOF immediately at the mode prompt.
            code, out = _run_init(
                repo, state, detected=_detect("claude"), discovered=[], inputs="",
            )
            self.assertEqual(code, 130, out)
            self.assertFalse(_harness_toml(repo).exists())
            # Answer "n" at confirmation.
            code2, out2 = _run_init(
                repo, state, detected=_detect("claude"), discovered=[],
                inputs="1\nn\n",
            )
            self.assertEqual(code2, 130, out2)
            self.assertFalse(_harness_toml(repo).exists())

    def test_noninteractive_without_yes_never_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = Path(tmp) / "repo", Path(tmp) / "state"
            repo.mkdir()
            code, out = _run_init(
                repo, state, "--non-interactive",
                detected=_detect("claude"), discovered=[],
            )
            self.assertEqual(code, 0, out)
            self.assertIn("chỉ xem trước", out)
            self.assertFalse(_harness_toml(repo).exists())


class PlanApproveStartTests(unittest.TestCase):
    def _repo_with_plan(self, tmp):
        root = Path(tmp)
        repo, state = root / "repo", root / "state"
        repo.mkdir()
        state.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        (repo / "devdeck_harness").mkdir()
        (repo / "devdeck_harness" / "__init__.py").write_text("")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_ok.py").write_text("import unittest\n")
        (repo / "acceptance").mkdir()
        (repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item one\n")
        (repo / "harness").mkdir()
        (repo / "harness" / "harness.toml").write_text(
            '[project]\nname = "demo"\n\n'
            "[gates.unit]\n"
            'commands = ["true"]\ncap_minutes = 5\n'
        )
        (repo / "harness" / "plan.toml").write_text(
            "[[task]]\nid = \"T-1\"\ntitle = \"One\"\n"
            'scope = ["devdeck_harness"]\ngates = ["unit"]\n'
            'size = "small"\nacceptance = "acceptance/T-1.md"\n'
        )
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "init")
        return repo, state

    def test_valid_approve_start_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = self._repo_with_plan(tmp)
            out = io.StringIO()
            with mock.patch("devdeck_harness.cli.Runner") as fake_runner:
                fake_runner.return_value.run.return_value = "IDLE"
                with mock.patch("sys.stdout", out):
                    code = cli_module.main(
                        ["--repo", str(repo), "--state-dir", str(state),
                         "plan", "approve", "--start"]
                    )
            self.assertEqual(code, 0, out.getvalue())
            fake_runner.return_value.run.assert_called_once()
            self.assertIn("approved", out.getvalue())

    def test_failed_approval_never_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = self._repo_with_plan(tmp)
            # Break the plan (unknown gate) so approval fails validation.
            (repo / "harness" / "plan.toml").write_text(
                "[[task]]\nid = \"T-1\"\ntitle = \"One\"\n"
                'scope = ["devdeck_harness"]\ngates = ["nope"]\n'
                'size = "small"\nacceptance = "acceptance/T-1.md"\n'
            )
            with mock.patch("devdeck_harness.cli.Runner") as fake_runner:
                code = cli_module.main(
                    ["--repo", str(repo), "--state-dir", str(state),
                     "plan", "approve", "--start"]
                )
            self.assertNotEqual(code, 0)
            fake_runner.assert_not_called()


class SensitivePauseIntegrationTests(unittest.TestCase):
    def test_sensitive_change_without_authorisation_pauses_no_budget(self):
        from devdeck_harness import journal, runner as runner_module
        from devdeck_harness.adapters import FakeAdapter
        from devdeck_harness.config import load_plan

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo, state = root / "repo", root / "state"
            repo.mkdir(); state.mkdir()
            _git(repo, "init", "-q", "-b", "main")
            (repo / "devdeck_harness").mkdir()
            (repo / "devdeck_harness" / "__init__.py").write_text("")
            (repo / "tests").mkdir()
            (repo / "tests" / "test_ok.py").write_text("import unittest\n")
            (repo / "acceptance").mkdir()
            (repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item\n")
            (repo / "harness").mkdir()
            (repo / "harness" / "harness.toml").write_text(
                'sensitive_paths = ["devdeck_harness/"]\n'
                '[project]\nname = "demo"\n\n'
                '[gates.unit]\ncommands = ["true"]\ncap_minutes = 1\n\n'
                '[roles]\nreviewer = "sonnet"\n'
            )
            (repo / "harness" / "plan.toml").write_text(
                '[[task]]\nid = "T-1"\ntitle = "One"\n'
                'scope = ["devdeck_harness"]\ngates = ["unit"]\n'
                'size = "small"\nacceptance = "acceptance/T-1.md"\n'
            )
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "init")
            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                self.assertEqual(
                    cli_module.main(
                        ["--repo", str(repo), "--state-dir", str(state),
                         "plan", "approve"]
                    ),
                    0,
                )
                harness = cli_module._load(str(repo))
                self.assertFalse(
                    harness["review"]["allow_sensitive_escalation"]
                )
                plan = load_plan(
                    cli_module._plan_path(str(repo)), harness, str(repo)
                )
                conn = journal.connect(str(state / "journal.db"))
                self.addCleanup(conn.close)
                journal.seed(conn, plan)
                reviewer = cli_module._reviewer(str(repo), harness)
                adapters = {
                    "fake": FakeAdapter(edits={"devdeck_harness/x.py": "x = 1\n"})
                }
                harness2 = dict(harness)
                harness2["chain"] = {
                    "small": ["fake"], "medium": ["fake"], "large": ["fake"]
                }
                harness2.pop("coder_order", None)
                runner = runner_module.Runner(
                    str(repo), str(state), harness2, plan, conn, adapters,
                    reviewer, sandbox_gates=False,
                )
                result = runner.run(max_cycles=1)
            self.assertEqual(result, "PAUSE", out.getvalue())
            status, counted = conn.execute(
                "SELECT status, attempts_counted FROM tasks WHERE id = 'T-1'"
            ).fetchone()
            self.assertEqual(status, "BLOCKED")
            self.assertEqual(counted, 0)
            kinds = conn.execute("SELECT kind FROM decisions").fetchall()
            self.assertIn(("spending",), kinds)
            attempts = conn.execute(
                "SELECT outcome, counted FROM attempts"
            ).fetchall()
            self.assertEqual(len(attempts), 1)
            self.assertEqual(attempts[0][1], 0)


if __name__ == "__main__":
    unittest.main()
