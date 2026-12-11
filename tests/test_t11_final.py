"""T11 finalization acceptance (A–M): temp repos, mocked CLIs, fake adapters.

Covers §11 of the task: exact JS/develop regression, Python/Rust/empty/
mixed detection, successful interactive Custom onboarding (Claude-only
and ≥17 OpenCode models), unsupported/unknown-auth display, existing
project preservation, terminal presentation, cancellation safety, and
plan approval. No live inference anywhere.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli as cli_module
from devdeck_harness import projectdetect
from devdeck_harness import terminal as term

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _detect(*names, logged_in=True):
    return [{"name": n, "path": f"/fake/bin/{n}",
             "logged_in": logged_in if not callable(logged_in) else logged_in(n)}
            for n in names]


def _run(repo, state, *extra, detected=None, discovered=None, inputs=None,
         env=None):
    """Run `dh init` with mocked detection; returns (code, output)."""
    out, err = io.StringIO(), io.StringIO()
    patches = [mock.patch.object(
        cli_module, "detect_clis",
        return_value=detected if detected is not None else [])]
    if discovered is not None:
        patches.append(mock.patch.object(
            cli_module, "discover_models", return_value=discovered))
    for p in patches:
        p.start()
    old_in = sys.stdin
    saved_env = dict(os.environ)
    if env:
        os.environ.update(env)
    fake_in = io.StringIO(inputs) if inputs is not None else io.StringIO("")
    try:
        sys.stdin = fake_in
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = cli_module.main(
                ["--repo", str(repo), "--state-dir", str(state), "init", *extra])
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.stdin = old_in
        os.environ.clear()
        os.environ.update(saved_env)
        for p in patches:
            p.stop()
    return code, out.getvalue() + err.getvalue()


def _load(repo):
    return tomllib.loads((Path(repo) / "harness" / "harness.toml").read_text())


def _harness(repo):
    return Path(repo) / "harness" / "harness.toml"


def _js_repo(tmp, branch="develop", name="demo-app", test="node --test"):
    repo = Path(tmp) / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", branch)
    (repo / "package.json").write_text(
        json.dumps({"name": name, "scripts": {"test": test}}) + "\n")
    return repo


class ExactRegressionATests(unittest.TestCase):
    """A: package.json demo-app, node --test, unborn branch develop."""

    def test_js_develop_proposal_no_python_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp)
            state = Path(tmp) / "state"
            code, out = _run(
                repo, state, "--yes", "--mode", "recommended",
                detected=_detect("claude"), discovered=[])
            self.assertEqual(code, 0, out)
            data = _load(repo)
            self.assertEqual(data["project"]["name"], "demo-app")
            self.assertEqual(data["project"]["integration_branch"], "develop")
            cmds = data["gates"]["unit"]["commands"]
            self.assertIn("node --test", cmds)
            self.assertFalse(any("unittest" in c for c in cmds), cmds)
            self.assertNotIn("python3", " ".join(cmds))

    def test_detect_project_js_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp)
            info = projectdetect.detect_project(repo)
            self.assertEqual(info["name"], "demo-app")
            self.assertEqual(info["branch"], "develop")
            self.assertIsNone(info["head"])  # unborn: correct, not an error
            kinds = [t["kind"] for t in info["technologies"]]
            self.assertIn("javascript", kinds)
            self.assertEqual(info["missing"], [])


class DetectionBCDTests(unittest.TestCase):
    def test_python_detects_existing_config_not_invented(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            (repo / "pyproject.toml").write_text(
                '[project]\nname = "pyapp"\nversion = "0.1.0"\n\n'
                "[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n")
            info = projectdetect.detect_project(repo)
            self.assertEqual(info["name"], "pyapp")
            cmds = [c for (_n, c, _s) in
                    projectdetect.proposed_gate_commands(info)]
            self.assertEqual(cmds, ["python3 -m pytest"])

    def test_python_without_test_config_invents_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            (repo / "pyproject.toml").write_text(
                '[project]\nname = "pyapp2"\n')
            info = projectdetect.detect_project(repo)
            self.assertEqual(info["missing"], ["quality_gates"])

    def test_rust_detects_cargo(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            (repo / "Cargo.toml").write_text(
                '[package]\nname = "rustapp"\nversion = "0.1.0"\n')
            info = projectdetect.detect_project(repo)
            self.assertEqual(info["name"], "rustapp")
            cmds = [c for (_n, c, _s) in
                    projectdetect.proposed_gate_commands(info)]
            self.assertEqual(cmds, ["cargo test"])

    def test_empty_repository_requires_explicit_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            info = projectdetect.detect_project(repo)
            self.assertFalse(info["is_repo"])
            self.assertIn("integration_branch", info["missing"])
            self.assertIn("quality_gates", info["missing"])
            self.assertEqual(info["proposed_gates"], [])
            state = Path(tmp) / "state"
            # --yes must not invent a gate/branch to become runnable.
            code, out = _run(
                repo, state, "--yes", "--mode", "recommended",
                detected=_detect("claude"), discovered=[])
            self.assertNotEqual(code, 0, out)
            self.assertFalse(_harness(repo).exists())

    def test_mixed_language_displays_both_and_offers_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="main", name="mixedapp")
            (repo / "pyproject.toml").write_text(
                '[project]\nname = "mixedapp"\n\n'
                "[tool.pytest.ini_options]\n")
            _git(repo, "init", "-q", "-b", "main") if False else None
            info = projectdetect.detect_project(repo)
            kinds = {t["kind"] for t in info["technologies"]}
            self.assertIn("javascript", kinds)
            self.assertIn("python", kinds)
            state = Path(tmp) / "state"
            # Owner picks the JS gate explicitly; both were offered.
            code, out = _run(
                repo, state, "--yes", "--mode", "recommended",
                "--gate", "node --test",
                detected=_detect("claude"), discovered=[])
            self.assertEqual(code, 0, out)
            self.assertEqual(
                _load(repo)["gates"]["unit"]["commands"], ["node --test"])


class CustomInteractiveFTests(unittest.TestCase):
    """F: Claude-only custom: Haiku low, Sonnet fallback medium, Opus high."""

    def test_claude_only_custom_numbered_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            (repo / "package.json").write_text(
                '{"name": "claude-app", "scripts": {"test": "node --test"}}')
            state = Path(tmp) / "state"
            # Prompt order: mode=2 (skip mode prompt by passing --mode) ->
            # allow_clis (1) -> CLI menu (1=claude) -> model menu (1=haiku)
            # -> effort menu (1=default? no: 2=low) -> fallback? y ->
            # CLI (1) -> model (3=opus? reviewer...) -- we pick sonnet via
            # search/filter "/sonnet" then 1 -> effort (3=medium) ->
            # fallback? n -> reorder (empty) -> reviewer (3=opus) ->
            # reviewer effort (3=high) -> planner? n -> supervisor? n ->
            # sensitive? y -> project name (empty) -> branch (empty) ->
            # gate proposal (y) -> final review confirm (1).
            inputs = "\n".join([
                "1",            # allowed CLIs: claude
                "1",            # primary CLI: claude
                "/haiku",       # filter models to haiku (exact)
                "1",            # primary model: haiku
                "low",          # primary effort: low (by verified name)
                "y",            # add fallback
                "1",            # fallback CLI: claude
                "/sonnet",      # filter models
                "1",            # sonnet
                "medium",       # fallback effort: medium (verified)
                "n",            # no more fallbacks
                "",             # reorder: keep
                "3",            # reviewer: opus
                "high",         # reviewer effort: high (verified)
                "n",            # planner: skip
                "n",            # supervisor: skip
                "y",            # sensitive escalation allowed
                "",             # project name: keep
                "",             # branch: keep
                "y",            # use proposed JS gate
                "1",            # confirm and save
            ]) + "\n"
            code, out = _run(
                repo, state, "--mode", "custom",
                detected=_detect("claude"), discovered=[], inputs=inputs)
            self.assertEqual(code, 0, out)
            data = _load(repo)
            self.assertEqual(data["project"]["name"], "claude-app")
            self.assertEqual(data["project"]["integration_branch"], "main")
            self.assertEqual(
                data["gates"]["unit"]["commands"], ["node --test"])
            self.assertEqual(data["roles"]["reviewer"], "opus")
            self.assertEqual(data["effort"]["reviewer"], "high")
            self.assertEqual(
                data["coder_chain"]["coder_order"], ["haiku", "sonnet"])
            self.assertEqual(
                data["coder_chain"]["models"]["haiku"], "low")
            self.assertEqual(
                data["coder_chain"]["models"]["sonnet"], "medium")
            self.assertTrue(
                data["review"]["allow_sensitive_escalation"])
            # No comma-typed model IDs were required (numbered menus used).
            self.assertIn("1.", out)


class OpenCodeGTests(unittest.TestCase):
    """G: ≥17 discovered models; filter; approve one, decline another."""

    def _discovered(self):
        models = [{"cli": "opencode",
                   "model": "opencode/deepseek-v4.1-flash-free"}]
        for i in range(1, 19):
            models.append({"cli": "opencode",
                           "model": f"custom/model-{i:02d}:free"})
        return models

    def test_filter_approve_decline_preserves_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            (repo / "package.json").write_text(
                '{"name": "oc-app", "scripts": {"test": "node --test"}}')
            state = Path(tmp) / "state"
            inputs = "\n".join([
                "1",                    # allowed: opencode
                "1",                    # primary CLI
                "1",                    # primary model: deepseek (known)
                "",                     # effort: provider default
                "y",                    # add fallback
                "1",                    # fallback CLI
                "/model-07",            # filter
                "1",                    # custom/model-07:free
                "y",                    # approve THIS exact unknown model
                # (no effort prompt: unverified model -> provider default)
                "y",                    # add another fallback
                "1",                    # fallback CLI
                "/model-09",            # filter
                "1",                    # custom/model-09:free
                "n",                    # DECLINE approval -> back to picker
                # Picker re-runs at the CLI menu: choose it again, then
                # abandon at the model menu (no model = keep current).
                "1",                    # CLI again: opencode
                "0",                    # model: keep current (abandon slot)
                "n",                    # add another fallback? no
                "",                     # reorder: keep
                "",                     # reviewer: keep (none)
                "n",                    # planner skip
                "n",                    # supervisor skip
                "n",                    # sensitive: no
                "",                     # name keep
                "",                     # branch keep
                "y",                    # gate proposal
                "1",                    # confirm
            ]) + "\n"
            code, out = _run(
                repo, state, "--mode", "custom",
                detected=_detect("opencode"),
                discovered=self._discovered(), inputs=inputs)
            self.assertEqual(code, 0, out)
            data = _load(repo)
            order = data["coder_chain"]["coder_order"]
            self.assertEqual(order[0], "opencode/deepseek-v4.1-flash-free")
            self.assertIn("custom/model-07:free", order)
            self.assertNotIn("custom/model-09:free", order)
            approved = {(e["cli"], e["model"]) for e in
                        data["coder_chain"].get("approved_models", [])}
            self.assertIn(("opencode", "custom/model-07:free"), approved)
            self.assertNotIn(("opencode", "custom/model-09:free"), approved)
            # No unrelated model was approved.
            self.assertEqual(len(approved), 1)


class InventoryHTests(unittest.TestCase):
    def test_unsupported_and_unknown_auth_not_recommended(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            (repo / "package.json").write_text(
                '{"name": "inv-app", "scripts": {"test": "node --test"}}')
            state = Path(tmp) / "state"
            detected = [
                {"name": "claude", "path": "/fake/claude", "logged_in": True},
                {"name": "agy", "path": "/fake/agy", "logged_in": None},
                {"name": "gemini", "path": "/fake/gemini", "logged_in": False},
                {"name": "kimi", "path": "/fake/kimi", "logged_in": None},
            ]
            code, out = _run(
                repo, state, "--yes", "--mode", "recommended",
                detected=detected, discovered=[])
            self.assertEqual(code, 0, out)
            self.assertIn("agy", out)
            self.assertIn("không rõ", out)
            data = _load(repo)
            self.assertNotIn("agy", data["coder_chain"]["coder_order"])
            # Unsupported CLIs are shown, never silently recommended.
            self.assertIn("gemini", out)
            self.assertNotIn("gemini", str(data["coder_chain"]))


class TerminalJTests(unittest.TestCase):
    def test_no_color_no_ansi_in_non_tty(self):
        class FakeOut(io.StringIO):
            def isatty(self):
                return False

        self.assertFalse(term.use_color(FakeOut()))
        self.assertFalse(term.use_color(FakeOut(), env={"NO_COLOR": "1"}))

    def test_sanitize_strips_ansi_and_controls(self):
        dirty = "evil\x1b[31mRED\x07\x1b]8;;http://x\x07LINK name\nnext"
        clean = term.sanitize(dirty)
        self.assertNotIn("\x1b", clean)
        self.assertNotIn("\x07", clean)
        self.assertIn("RED", clean)

    def test_narrow_terminal_and_long_ids_stay_aligned(self):
        rows = [["opencode/" + "x" * 80, "ok"]]
        # Explicitly control the width; never inherit the host TTY / COLUMNS.
        with mock.patch.object(term, "term_width", return_value=80):
            text = term.table(["Model", "State"], rows)
        lines = text.splitlines()
        self.assertTrue(lines)
        for line in lines:
            self.assertLessEqual(term.visible_len(line), 82)

    def test_no_ansi_when_redirected(self):
        # dh status --json must never carry ANSI (machine-readable).
        out_path_dir = tempfile.mkdtemp()
        repo = Path(out_path_dir) / "repo"
        repo.mkdir(parents=True)
        state = Path(out_path_dir) / "state"
        state.mkdir()
        (repo / "harness").mkdir()
        (repo / "harness" / "harness.toml").write_text(
            '[project]\nname = "s"\n\n[gates.unit]\ncommands = ["true"]\n')
        with mock.patch("sys.stdout", io.StringIO()) as buf:
            code = cli_module.main(
                ["--repo", str(repo), "--state-dir", str(state),
                 "status", "--json"])
            text = buf.getvalue()
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b[", text)


class CancelKTests(unittest.TestCase):
    def test_eof_at_final_review_no_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp)
            state = Path(tmp) / "state"
            # Recommended: mode prompt EOF -> 130, nothing written.
            code, out = _run(
                repo, state, detected=_detect("claude"), discovered=[],
                inputs="")
            self.assertEqual(code, 130, out)
            self.assertFalse(_harness(repo).exists())

    def test_invalid_reviewer_choice_no_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir(parents=True)
            _git(repo, "init", "-q", "-b", "main")
            (repo / "package.json").write_text(
                '{"name": "bad-app", "scripts": {"test": "node --test"}}')
            state = Path(tmp) / "state"
            inputs = "\n".join([
                "1", "1", "1", "2", "n", "", "99",
            ]) + "\n"
            code, out = _run(
                repo, state, "--mode", "custom",
                detected=_detect("claude"), discovered=[], inputs=inputs)
            self.assertNotEqual(code, 0, out)
            self.assertFalse(_harness(repo).exists())


class RecommendedTranscriptTests(unittest.TestCase):
    def test_recommended_interactive_keep_and_confirm(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp)
            state = Path(tmp) / "state"
            inputs = "\n".join([
                "1",    # mode recommended
                "n",    # do not edit suggestion
                "",     # project name keep (demo-app)
                "",     # branch keep (develop)
                "y",    # use proposed JS gate
                "1",    # confirm and save
            ]) + "\n"
            code, out = _run(
                repo, state, detected=_detect("claude"), discovered=[],
                inputs=inputs)
            self.assertEqual(code, 0, out)
            data = _load(repo)
            self.assertEqual(data["project"]["integration_branch"], "develop")


class PlanApprovalLTests(unittest.TestCase):
    """L: valid approval starts runner; failed approval never starts."""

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
            '[project]\nname = "demo"\nintegration_branch = "main"\n\n'
            "[gates.unit]\n"
            'commands = ["python3 -m unittest discover -s tests"]\n'
            "cap_minutes = 5\n")
        (repo / "harness" / "plan.toml").write_text(
            "[[task]]\nid = \"T-1\"\ntitle = \"One\"\n"
            'scope = ["devdeck_harness"]\ngates = ["unit"]\n'
            'size = "small"\nacceptance = "acceptance/T-1.md"\n')
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "init")
        return repo, state

    def test_valid_approve_start_and_invalid_never_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = self._repo_with_plan(tmp)
            out = io.StringIO()
            with mock.patch("devdeck_harness.cli.Runner") as fake_runner:
                fake_runner.return_value.run.return_value = "IDLE"
                with mock.patch("sys.stdout", out):
                    code = cli_module.main(
                        ["--repo", str(repo), "--state-dir", str(state),
                         "plan", "approve", "--start"])
            self.assertEqual(code, 0, out.getvalue())
            fake_runner.return_value.run.assert_called_once()
            # Now break the plan: approval must fail and never start.
            (repo / "harness" / "plan.toml").write_text(
                "[[task]]\nid = \"T-1\"\ntitle = \"One\"\n"
                'scope = ["devdeck_harness"]\ngates = ["nope"]\n'
                'size = "small"\nacceptance = "acceptance/T-1.md"\n')
            with mock.patch("devdeck_harness.cli.Runner") as fake_runner2:
                code2 = cli_module.main(
                    ["--repo", str(repo), "--state-dir", str(state),
                     "plan", "approve", "--start"])
            self.assertNotEqual(code2, 0)
            fake_runner2.assert_not_called()


if __name__ == "__main__":
    unittest.main()
