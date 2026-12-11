import io
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli as cli_module


def _detect(*names):
    return [{"name": n, "path": f"/fake/bin/{n}", "logged_in": True} for n in names]


def _run_setup(repo, tmp, *extra):
    # Discovery is mocked to the shipped catalog's OpenCode model so the
    # suggested coder_order matches the pre-discovery expectations; tests
    # that exercise discovery itself patch it explicitly.
    out = io.StringIO()
    with mock.patch.object(cli_module, "detect_clis", return_value=_detect("claude", "opencode", "codex")):
        with mock.patch.object(
            cli_module,
            "discover_models",
            return_value=[
                {"cli": "opencode", "model": "opencode/deepseek-v4.1-flash-free"}
            ],
        ):
            with mock.patch("sys.stdout", out):
                code = cli_module.main(
                    ["--repo", str(repo), "--state-dir", str(repo), "setup", *extra]
                )
    return code, out.getvalue()


class SetupCliTest(unittest.TestCase):
    def test_dry_run(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            harness_dir = repo / "harness"
            harness_dir.mkdir(parents=True)
            original = '[project]\nname = "x"\nsecret = "shh"\n'
            (harness_dir / "harness.toml").write_text(original)
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            self.assertEqual((harness_dir / "harness.toml").read_text(), original)
            self.assertIn("Planner: opus", out)
            self.assertIn("Reviewer: opus", out)
            self.assertIn("Supervisor: opus", out)
            self.assertIn("Coder order", out)
            self.assertIn("[roles]", out)
            self.assertIn("[coder_chain]", out)
            self.assertNotIn("/fake/bin", out)
            self.assertNotIn("shh", out)

    def test_preview_shows_preserved_effort(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            harness_dir = repo / "harness"
            harness_dir.mkdir(parents=True)
            original = (
                '[project]\nname = "x"\n\n'
                '[roles]\nreviewer = "sonnet"\n\n'
                '[effort]\nreviewer = "xhigh"\n\n'
                "[coder_chain]\n"
                'coder_order = ["haiku"]\n'
                'models = { "haiku" = "low" }\n'
            )
            (harness_dir / "harness.toml").write_text(original)
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            # preview must show exactly what --yes would preserve
            self.assertIn("[effort]", out)
            self.assertIn('reviewer = "xhigh"', out)
            self.assertIn('models = {', out)
            self.assertIn('"haiku" = "low"', out)
            self.assertEqual((harness_dir / "harness.toml").read_text(), original)

    def test_yes_writes_and_preserves_existing_keys(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            harness_dir = repo / "harness"
            harness_dir.mkdir(parents=True)
            (harness_dir / "harness.toml").write_text(
                '[project]\nname = "x"\nkeep = 42\n\n[roles]\nplanner = "old"\n'
                '\nstill_keep = "yes"\n'
            )
            # note: still_keep belongs to [roles] and is replaced (section swap)
            code, out = _run_setup(repo, tmp, "--yes")
            self.assertEqual(code, 0)
            data = tomllib.loads((harness_dir / "harness.toml").read_text())
            self.assertEqual(data["project"]["name"], "x")
            self.assertEqual(data["project"]["keep"], 42)
            self.assertNotIn("still_keep", data.get("project", {}))
            # user-selected planner survives a rerun; missing roles are filled
            self.assertEqual(data["roles"]["planner"], "old")
            self.assertEqual(data["roles"]["reviewer"], "opus")
            self.assertEqual(data["roles"]["supervisor"], "opus")
            self.assertEqual(len(data["coder_chain"]["coder_order"]), 2)
            self.assertEqual(data["coder_chain"]["coder_order"][0], "opencode/deepseek-v4.1-flash-free")

    def test_yes_creates_file_when_missing(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            code, out = _run_setup(repo, tmp, "--yes")
            self.assertEqual(code, 0)
            text = (repo / "harness" / "harness.toml").read_text()
            self.assertIn("[roles]", text)
            self.assertIn("[coder_chain]", text)

    def test_no_clis_found(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            out = io.StringIO()
            with mock.patch.object(cli_module, "detect_clis", return_value=[]):
                with mock.patch("sys.stdout", out):
                    code = cli_module.main(
                        ["--repo", str(repo), "--state-dir", str(repo), "setup"]
                    )
            self.assertEqual(code, 0)
            text = out.getvalue()
            # No recommendation at all: the role section is omitted
            # entirely (T11 cleanup), not shown as empty lines.
            self.assertNotIn("Gợi ý vai trò", text)
            self.assertNotIn("Planner:", text)
            self.assertIn("[coder_chain]", text)

    def test_allow_clis_restricts_coder_order(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            harness_dir = repo / "harness"
            harness_dir.mkdir(parents=True)
            (harness_dir / "harness.toml").write_text(
                '[project]\nname = "x"\n\n[coder_chain]\nallow_clis = ["opencode"]\n'
            )
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            self.assertIn("Coder order: opencode/deepseek-v4.1-flash-free", out)
            self.assertNotIn("haiku", out)

    def test_allow_clis_filtering_to_empty_warns(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            harness_dir = repo / "harness"
            harness_dir.mkdir(parents=True)
            (harness_dir / "harness.toml").write_text(
                '[project]\nname = "x"\n\n[coder_chain]\nallow_clis = ["codex"]\n'
            )
            # detected clis are claude/opencode/codex; codex has no coder-fit
            # model in models.toml, so coder_order is filtered to empty.
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            self.assertIn("warning", out)
            self.assertIn("allow_clis", out)
            # Roles exist but the coder line is empty: the section shows
            # roles only (no misleading empty "Coder order:" line).
            self.assertIn("Planner: opus", out)
            self.assertNotIn("Coder order:", out)

    def test_yes_with_empty_coder_order_does_not_write(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            harness_dir = repo / "harness"
            harness_dir.mkdir(parents=True)
            original = '[project]\nname = "x"\n\n[coder_chain]\nallow_clis = ["codex"]\n'
            (harness_dir / "harness.toml").write_text(original)
            code, out = _run_setup(repo, tmp, "--yes")
            self.assertEqual(code, 1)
            self.assertIn("warning", out)
            self.assertIn("Không ghi", out)
            self.assertEqual((harness_dir / "harness.toml").read_text(), original)

    def test_yes_preserves_allow_clis(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            harness_dir = repo / "harness"
            harness_dir.mkdir(parents=True)
            (harness_dir / "harness.toml").write_text(
                '[project]\nname = "x"\n\n[coder_chain]\nallow_clis = ["opencode"]\n'
            )
            code, out = _run_setup(repo, tmp, "--yes")
            self.assertEqual(code, 0)
            data = tomllib.loads((harness_dir / "harness.toml").read_text())
            self.assertEqual(data["coder_chain"]["allow_clis"], ["opencode"])
            self.assertEqual(
                data["coder_chain"]["coder_order"],
                ["opencode/deepseek-v4.1-flash-free"],
            )

    def test_setup_listed_in_help(self):
        self.assertIn("setup", cli_module.COMMANDS)

    def test_journal_failures_demote_suggested_roles(self):
        import tempfile

        from devdeck_harness import journal as journal_module

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            # harness.toml so the default state-dir keying works; state dir is
            # passed explicitly too (as in _run_setup).
            (repo / "harness").mkdir()
            (repo / "harness" / "harness.toml").write_text(
                '[project]\nname = "x"\n'
            )
            conn = journal_module.connect(str(repo / "journal.db"))
            journal_module.seed(conn, {"T-1": {"id": "T-1", "title": "one"}})
            for n in (1, 2, 3):
                conn.execute(
                    "INSERT INTO attempts (task, n, role, provider, model,"
                    " started_at, outcome, counted)"
                    " VALUES ('T-1', ?, 'code', 'claude-haiku', 'opus',"
                    " '2026-12-10T00:00:00Z', 'IMPL_FAIL', 1)",
                    (n,),
                )
                att_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute(
                    "INSERT INTO gate_runs (attempt, gate, command, result)"
                    " VALUES (?, 'unit', 'true', 'FAIL')",
                    (att_id,),
                )
            conn.commit()
            conn.close()
            # Explicit --state-dir == repo in _run_setup: bind owner.
            import hashlib as _hashlib, json as _json

            _canon = str(repo.resolve())
            (repo / "owner.json").write_text(_json.dumps({"repo": _canon, "fingerprint": _hashlib.sha256(_canon.encode()).hexdigest()[:16]}))
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            # opus (rank 1 + 3 net fails = 4) sinks below sonnet (rank 2)
            self.assertIn("Planner: sonnet", out)
            self.assertIn("Reviewer: sonnet", out)
            self.assertIn("Supervisor: sonnet", out)

    def test_timeout_only_attempts_do_not_demote(self):
        # Requirement 9: TIMEOUT (and other provider/environment outcomes)
        # are not implementation failures and must not change ranking.
        import tempfile

        from devdeck_harness import journal as journal_module

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "harness").mkdir()
            (repo / "harness" / "harness.toml").write_text(
                '[project]\nname = "x"\n'
            )
            conn = journal_module.connect(str(repo / "journal.db"))
            journal_module.seed(conn, {"T-1": {"id": "T-1", "title": "one"}})
            for n in (1, 2, 3):
                conn.execute(
                    "INSERT INTO attempts (task, n, role, provider, model,"
                    " started_at, outcome, counted)"
                    " VALUES ('T-1', ?, 'code', 'claude-haiku', 'opus',"
                    " '2026-12-10T00:00:00Z', 'TIMEOUT', 1)",
                    (n,),
                )
            conn.commit()
            conn.close()
            # Explicit --state-dir == repo in _run_setup: bind owner.
            import hashlib as _hashlib, json as _json

            _canon = str(repo.resolve())
            (repo / "owner.json").write_text(_json.dumps({"repo": _canon, "fingerprint": _hashlib.sha256(_canon.encode()).hexdigest()[:16]}))
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            # opus stays on top: timeouts never demote coding priority.
            self.assertIn("Planner: opus", out)
            self.assertIn("Reviewer: opus", out)
            self.assertIn("Supervisor: opus", out)

    def test_scope_attempts_still_demote(self):
        # Genuine scope violations remain implementation failures.
        import tempfile

        from devdeck_harness import journal as journal_module

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "harness").mkdir()
            (repo / "harness" / "harness.toml").write_text(
                '[project]\nname = "x"\n'
            )
            conn = journal_module.connect(str(repo / "journal.db"))
            journal_module.seed(conn, {"T-1": {"id": "T-1", "title": "one"}})
            for n in (1, 2, 3):
                conn.execute(
                    "INSERT INTO attempts (task, n, role, provider, model,"
                    " started_at, outcome, counted)"
                    " VALUES ('T-1', ?, 'code', 'claude-haiku', 'opus',"
                    " '2026-12-10T00:00:00Z', 'SCOPE', 1)",
                    (n,),
                )
            conn.commit()
            conn.close()
            # Explicit --state-dir == repo in _run_setup: bind owner.
            import hashlib as _hashlib, json as _json

            _canon = str(repo.resolve())
            (repo / "owner.json").write_text(_json.dumps({"repo": _canon, "fingerprint": _hashlib.sha256(_canon.encode()).hexdigest()[:16]}))
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            self.assertIn("Planner: sonnet", out)
            self.assertIn("Supervisor: sonnet", out)

    def test_discovery_shows_known_and_unknown_unselected(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            out = io.StringIO()
            with mock.patch.object(
                cli_module, "detect_clis", return_value=_detect("claude", "opencode")
            ):
                with mock.patch.object(
                    cli_module,
                    "discover_models",
                    return_value=[
                        {"cli": "opencode", "model": "opencode/deepseek-v4.1-flash-free"},
                        {"cli": "opencode", "model": "custom/owner-model:free"},
                    ],
                ):
                    with mock.patch("sys.stdout", out):
                        code = cli_module.main(
                            ["--repo", str(repo), "--state-dir", str(repo), "setup"]
                        )
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("opencode/deepseek-v4.1-flash-free", text)
            self.assertIn("custom/owner-model:free", text)
            # unknown-cost model is displayed but never auto-selected
            self.assertIn("Coder order: opencode/deepseek-v4.1-flash-free", text)
            self.assertNotIn(
                'coder_order = ["custom/owner-model:free"]', text
            )

    def test_discovery_failure_excludes_discoverable_catalog(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            out = io.StringIO()
            with mock.patch.object(
                cli_module, "detect_clis", return_value=_detect("claude", "opencode")
            ):
                with mock.patch.object(
                    cli_module, "discover_models", return_value=[]
                ):
                    with mock.patch("sys.stdout", out):
                        code = cli_module.main(
                            ["--repo", str(repo), "--state-dir", str(repo), "setup"]
                        )
            self.assertEqual(code, 0)
            text = out.getvalue()
            # unverified, not invented availability
            self.assertIn("chưa được xác minh", text)
            self.assertNotIn("opencode/deepseek-v4.1-flash-free", text.split("Coder order:")[1].splitlines()[0])
            # non-discoverable CLIs still rank on detection alone
            self.assertIn("Planner: opus", text)

    def test_approve_model_persists_explicit_cli(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "harness").mkdir()
            (repo / "harness" / "harness.toml").write_text('[project]\nname = "x"\n')
            out = io.StringIO()
            with mock.patch.object(
                cli_module, "detect_clis", return_value=_detect("claude", "opencode")
            ):
                with mock.patch.object(
                    cli_module,
                    "discover_models",
                    return_value=[
                        {"cli": "opencode", "model": "opencode/deepseek-v4.1-flash-free"},
                        {"cli": "opencode", "model": "custom/owner-model:free"},
                    ],
                ):
                    with mock.patch("sys.stdout", out):
                        code = cli_module.main(
                            [
                                "--repo", str(repo), "--state-dir", str(repo),
                                "setup", "--yes",
                                "--approve-model", "custom/owner-model:free",
                            ]
                        )
            self.assertEqual(code, 0)
            data = tomllib.loads((repo / "harness" / "harness.toml").read_text())
            self.assertEqual(
                data["coder_chain"]["approved_models"],
                [{"cli": "opencode", "model": "custom/owner-model:free"}],
            )
            # approved != auto-selected into coder_order
            self.assertNotIn(
                "custom/owner-model:free", data["coder_chain"]["coder_order"]
            )

    def test_approve_model_rejects_undiscovered(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "harness").mkdir()
            (repo / "harness" / "harness.toml").write_text('[project]\nname = "x"\n')
            out = io.StringIO()
            with mock.patch.object(
                cli_module, "detect_clis", return_value=_detect("claude", "opencode")
            ):
                with mock.patch.object(
                    cli_module, "discover_models", return_value=[]
                ):
                    with mock.patch("sys.stdout", out):
                        code = cli_module.main(
                            [
                                "--repo", str(repo), "--state-dir", str(repo),
                                "setup", "--yes",
                                "--approve-model", "custom/owner-model:free",
                            ]
                        )
            text = out.getvalue()
            self.assertIn("không phê duyệt", text)
            data = tomllib.loads((repo / "harness" / "harness.toml").read_text())
            self.assertNotIn("approved_models", data.get("coder_chain", {}))

    def test_rerun_yes_preserves_manual_roles_coder_order_and_extras(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "harness").mkdir()
            (repo / "harness" / "harness.toml").write_text(
                '[project]\nname = "x"\n\n[roles]\n'
                'planner = "my-planner"\nreviewer = "my-review"\n'
                'supervisor = "my-boss"\n\n[coder_chain]\n'
                'allow_clis = ["claude"]\n'
                'coder_order = ["haiku", "agy"]\n\n'
                "[[coder_chain.approved_models]]\n"
                'cli = "opencode"\nmodel = "custom/keep-me:free"\n'
            )
            code, out = _run_setup(repo, tmp, "--yes")
            self.assertEqual(code, 0)
            data = tomllib.loads((repo / "harness" / "harness.toml").read_text())
            self.assertEqual(data["roles"]["planner"], "my-planner")
            self.assertEqual(data["roles"]["reviewer"], "my-review")
            self.assertEqual(data["roles"]["supervisor"], "my-boss")
            self.assertEqual(data["coder_chain"]["coder_order"], ["haiku", "agy"])
            self.assertEqual(data["coder_chain"]["allow_clis"], ["claude"])
            self.assertEqual(
                data["coder_chain"]["approved_models"],
                [{"cli": "opencode", "model": "custom/keep-me:free"}],
            )

    def test_partial_discovery_excludes_absent_catalog_model(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            out = io.StringIO()
            with mock.patch.object(
                cli_module, "detect_clis", return_value=_detect("claude", "opencode")
            ):
                with mock.patch.object(
                    cli_module,
                    "discover_models",
                    return_value=[
                        {"cli": "opencode", "model": "someoneelse/other:free"}
                    ],
                ):
                    with mock.patch("sys.stdout", out):
                        code = cli_module.main(
                            ["--repo", str(repo), "--state-dir", str(repo), "setup"]
                        )
            self.assertEqual(code, 0)
            text = out.getvalue()
            # absent catalog model reported, never silently recommended
            self.assertIn(
                "Model trong danh mục không phát hiện qua CLI", text
            )
            self.assertIn("opencode/deepseek-v4.1-flash-free", text)
            coder_line = text.split("Coder order:")[1].splitlines()[0]
            self.assertNotIn("opencode/deepseek-v4.1-flash-free", coder_line)
            self.assertIn("Planner: opus", text)

    def test_no_journal_behaves_as_before(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            code, out = _run_setup(repo, tmp)
            self.assertEqual(code, 0)
            self.assertIn("Planner: opus", out)
            self.assertIn("Supervisor: opus", out)
            # setup must not create a journal just to suggest roles
            self.assertFalse((repo / "journal.db").exists())


class MergeRolesTomlTest(unittest.TestCase):
    def test_replaces_only_roles_and_coder_chain(self):
        from devdeck_harness.config import merge_roles_toml

        existing = (
            '[project]\nname = "x"\n\n[gates.unit]\n'
            'commands = ["true"]\n\n[roles]\nplanner = "old"\n\n'
            '[coder_chain]\ncoder_order = ["old"]\n\n[other]\nkeep = 1\n'
        )
        merged = merge_roles_toml(
            existing,
            {"planner": "opus", "reviewer": None, "supervisor": "sonnet"},
            ["haiku"],
        )
        data = tomllib.loads(merged)
        self.assertEqual(data["project"]["name"], "x")
        self.assertEqual(data["other"]["keep"], 1)
        self.assertEqual(data["gates"]["unit"]["commands"], ["true"])
        self.assertEqual(data["roles"], {"planner": "opus", "supervisor": "sonnet"})
        self.assertEqual(data["coder_chain"]["coder_order"], ["haiku"])

    def test_append_to_empty(self):
        from devdeck_harness.config import merge_roles_toml

        data = tomllib.loads(merge_roles_toml("", {"planner": "opus"}, []))
        self.assertEqual(data["roles"]["planner"], "opus")
        self.assertEqual(data["coder_chain"]["coder_order"], [])
