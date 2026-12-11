"""T11 branch-validation hotfix regressions.

Cases: existing valid branch, current unborn branch, nonexistent
branch, invalid syntax, detached HEAD, existing invalid config,
no runner startup without an integration commit. Temp repos only;
no inference, no writes to the owner repository.
"""
import io
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli as cli_module
from devdeck_harness import projectdetect

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _detect(*names):
    return [{"name": n, "path": f"/fake/bin/{n}", "logged_in": True}
            for n in names]


def _run_init(repo, state, *extra, detected=None, discovered=None, inputs=None):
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
        for p in patches:
            p.stop()
    return code, out.getvalue() + err.getvalue()


def _js_repo(tmp, branch="develop", commit=False):
    repo = Path(tmp) / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", branch)
    (repo / "package.json").write_text(
        json.dumps({"name": "demo-app",
                    "scripts": {"test": "node --test"}}) + "\n")
    if commit:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "init")
    return repo


def _harness(repo):
    return Path(repo) / "harness" / "harness.toml"


def _load(repo):
    return tomllib.loads(_harness(repo).read_text())


class BranchValidateUnitTests(unittest.TestCase):
    def test_valid_existing_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="main", commit=True)
            ok, _ = projectdetect.validate_integration_branch(repo, "main")
            self.assertTrue(ok)
            self.assertTrue(
                (repo / ".git" / "refs" / "heads" / "main").exists()
                or _git(repo, "rev-parse", "--verify", "refs/heads/main"))

    def test_current_unborn_branch_allowed_at_init_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="develop", commit=False)
            ok, _ = projectdetect.validate_integration_branch(
                repo, "develop", allow_current_unborn=True)
            self.assertTrue(ok)
            # ...but no commit exists for execution gates.
            self.assertIsNotNone(
                projectdetect.integration_commit_error(repo, "develop"))

    def test_nonexistent_branch_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="develop", commit=False)
            ok, reason = projectdetect.validate_integration_branch(
                repo, "haha1")
            self.assertFalse(ok)
            self.assertIn("does not exist", reason)

    def test_invalid_syntax_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="main", commit=True)
            for bad in ("bad..name", "-dash", "@", "HEAD", "foo.lock",
                        "foo/", "foo//bar", "a~b", "@{1}", " ", ""):
                ok, reason = projectdetect.validate_integration_branch(
                    repo, bad)
                self.assertFalse(ok, bad)

    def test_detached_head_does_not_validate_nonexistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="main", commit=True)
            sha = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "-q", sha)
            state = projectdetect.git_state(repo)
            self.assertTrue(state["detached"])
            self.assertIsNone(state["branch"])
            ok, _ = projectdetect.validate_integration_branch(
                repo, "nonexistent-xyz")
            self.assertFalse(ok)
            # The real branch still validates from detached HEAD.
            ok2, _ = projectdetect.validate_integration_branch(repo, "main")
            self.assertTrue(ok2)


class InitBranchGateTests(unittest.TestCase):
    def test_nonexistent_branch_noninteractive_no_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="develop", commit=False)
            state = Path(tmp) / "state"
            code, out = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                "--integration-branch", "haha1",
                detected=_detect("claude"), discovered=[])
            self.assertNotEqual(code, 0, out)
            self.assertIn("does not exist", out)
            self.assertFalse(_harness(repo).exists())
            # Never auto-created the branch either.
            self.assertEqual(
                _git(repo, "branch", "--list", "haha1"), "")

    def test_invalid_syntax_noninteractive_no_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="develop", commit=False)
            state = Path(tmp) / "state"
            code, out = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                "--integration-branch", "bad..name",
                detected=_detect("claude"), discovered=[])
            self.assertNotEqual(code, 0, out)
            self.assertFalse(_harness(repo).exists())

    def test_unborn_current_branch_accepted_at_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="develop", commit=False)
            state = Path(tmp) / "state"
            code, out = _run_init(
                repo, state, "--yes", "--mode", "recommended",
                detected=_detect("claude"), discovered=[])
            self.assertEqual(code, 0, out)
            self.assertEqual(
                _load(repo)["project"]["integration_branch"], "develop")

    def test_interactive_retries_after_invalid_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _js_repo(tmp, branch="develop", commit=False)
            state = Path(tmp) / "state"
            # recommended prompt flow: mode=1, edit=n, name keep,
            # branch: type nonexistent (haha1) -> error+retry, then
            # empty keeps current (develop), gate=y, confirm=1.
            inputs = "\n".join([
                "1",        # mode recommended
                "n",        # don't edit suggestion
                "",         # project name keep
                "haha1",    # invalid branch: must explain + retry
                "",         # retry: keep current develop
                "y",        # use proposed gate
                "1",        # confirm and save
            ]) + "\n"
            code, out = _run_init(
                repo, state, detected=_detect("claude"), discovered=[],
                inputs=inputs)
            self.assertEqual(code, 0, out)
            self.assertIn("haha1", out)
            self.assertIn("does not exist", out)
            self.assertEqual(
                _load(repo)["project"]["integration_branch"], "develop")


class ExecutionGateTests(unittest.TestCase):
    """Existing invalid config + no startup without an integration commit."""

    def _plan_repo(self, tmp, branch="develop", commit=False, config_branch=None):
        root = Path(tmp)
        repo, state = root / "repo", root / "state"
        repo.mkdir()
        state.mkdir()
        _git(repo, "init", "-q", "-b", branch)
        (repo / "devdeck_harness").mkdir()
        (repo / "devdeck_harness" / "__init__.py").write_text("")
        (repo / "tests").mkdir()
        (repo / "tests" / "test_ok.py").write_text("import unittest\n")
        (repo / "acceptance").mkdir()
        (repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item one\n")
        (repo / "harness").mkdir()
        cfg_branch = config_branch if config_branch is not None else branch
        (repo / "harness" / "harness.toml").write_text(
            '[project]\nname = "demo"\n'
            f'integration_branch = "{cfg_branch}"\n\n'
            "[gates.unit]\n"
            'commands = ["python3 -m unittest discover -s tests"]\n'
            "cap_minutes = 5\n")
        (repo / "harness" / "plan.toml").write_text(
            "[[task]]\nid = \"T-1\"\ntitle = \"One\"\n"
            'scope = ["devdeck_harness"]\ngates = ["unit"]\n'
            'size = "small"\nacceptance = "acceptance/T-1.md"\n')
        if commit:
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "init")
        return repo, state

    def test_existing_invalid_config_rejected_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = self._plan_repo(
                tmp, branch="develop", commit=False, config_branch="haha1")
            out = io.StringIO()
            with mock.patch("devdeck_harness.cli.Runner") as fake:
                with mock.patch("sys.stdout", out):
                    code = cli_module.main(
                        ["--repo", str(repo), "--state-dir", str(state),
                         "plan", "approve", "--start"])
            self.assertNotEqual(code, 0, out.getvalue())
            fake.assert_not_called()

    def test_no_runner_startup_without_integration_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = self._plan_repo(
                tmp, branch="develop", commit=False)
            out, err = io.StringIO(), io.StringIO()
            with mock.patch("devdeck_harness.cli.Runner") as fake:
                with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
                    code = cli_module.main(
                        ["--repo", str(repo), "--state-dir", str(state),
                         "plan", "approve", "--start"])
            both = out.getvalue() + err.getvalue()
            self.assertNotEqual(code, 0, both)
            self.assertIn("no commit", both)
            fake.assert_not_called()
            # And `dh run` directly refuses too (defense in depth).
            with mock.patch("devdeck_harness.cli.Runner") as fake2:
                code2 = cli_module.main(
                    ["--repo", str(repo), "--state-dir", str(state), "run"])
            self.assertNotEqual(code2, 0)
            fake2.assert_not_called()

    def test_valid_committed_branch_approves_and_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, state = self._plan_repo(tmp, branch="main", commit=True)
            out = io.StringIO()
            with mock.patch("devdeck_harness.cli.Runner") as fake:
                fake.return_value.run.return_value = "IDLE"
                with mock.patch("sys.stdout", out):
                    code = cli_module.main(
                        ["--repo", str(repo), "--state-dir", str(state),
                         "plan", "approve", "--start"])
            self.assertEqual(code, 0, out.getvalue())
            fake.return_value.run.assert_called_once()


class TerminalCleanupTests(unittest.TestCase):
    def test_empty_role_section_omitted(self):
        text = cli_module._environment_inventory(
            [{"name": "claude", "path": "/fake/claude", "logged_in": True}],
            {"planner": None, "reviewer": None, "supervisor": None,
             "coder_order": [], "unknown_models": []})
        self.assertNotIn("Gợi ý vai trò", text)

    def test_codex_not_integrated_and_adapter_supported_label(self):
        rows = cli_module._inventory_rows(
            [{"name": "codex", "path": "/fake/codex", "logged_in": True},
             {"name": "claude", "path": "/fake/claude", "logged_in": True}])
        joined = " ".join(" ".join(r) for r in rows)
        self.assertIn("Not integrated", joined)
        self.assertIn("Adapter supported", joined)

    def test_auth_is_hint_not_verified(self):
        rows = cli_module._inventory_rows(
            [{"name": "claude", "path": "/fake/claude", "logged_in": True}])
        self.assertIn("login hint", rows[0][1])


if __name__ == "__main__":
    unittest.main()
