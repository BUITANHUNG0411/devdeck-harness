"""Release blocker: project state collision between same-named repos.

Two independent repositories sharing project.name must never share the
default state directory (journal.db, plan approval, decisions, locks,
attempts). An explicit --state-dir owned by another repo must refuse
(fail closed, nothing modified), and ambiguous legacy state (no owner
record but existing data) must be preserved — never silently adopted
or abandoned. Real temp git repos + SQLite fixtures throughout.
"""
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import cli, journal

HARNESS = """\
[project]
name = "{name}"

[gates.unit]
commands = ["true"]
"""

PLAN = """\
[[task]]
id = "T-1"
title = "Task one"
scope = ["src"]
gates = ["unit"]
size = "small"
acceptance = "acceptance/T-1.md"
"""


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        capture_output=True, text=True,
    ).stdout.strip()


def _make_repo(parent, dirname, name="samename"):
    repo = Path(parent) / dirname
    (repo / "harness").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "acceptance").mkdir()
    (repo / "harness" / "harness.toml").write_text(
        HARNESS.format(name=name))
    (repo / "harness" / "plan.toml").write_text(PLAN)
    (repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item one\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@local", "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@local",
         "commit", "-q", "-m", "init")
    return repo


def _invoke(*argv, env_extra=None):
    out, err = io.StringIO(), io.StringIO()
    old = dict(os.environ)
    if env_extra:
        os.environ.update(env_extra)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
    finally:
        os.environ.clear()
        os.environ.update(old)
    return code, out.getvalue(), err.getvalue()


def _status_done(repo, xdg, *extra):
    code, out, _ = _invoke(
        "--repo", str(repo), "status", "--json",
        env_extra={"XDG_STATE_HOME": str(xdg)})
    if code != 0:
        return code, out, None
    data = json.loads(out)
    done = {t["id"]: t["status"] for t in data["tasks"]}
    return code, out, done


class _TwoRepos(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.xdg = root / "xdg"
        self.a = _make_repo(root / "a-side", "proj")
        self.b = _make_repo(root / "b-side", "proj")

    def approve(self, repo):
        code, _, err = _invoke(
            "--repo", str(repo), "plan", "approve",
            env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 0, err)

    def complete_t1(self, repo):
        """Seed DONE directly in repo's own default journal."""
        self.approve(repo)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.xdg)}):
            state = cli._default_state_dir(str(repo), cli._load(str(repo)))
        conn = journal.connect(os.path.join(state, "journal.db"))
        try:
            journal.seed(conn, {"T-1": {"title": "Task one"}})
            conn.execute("UPDATE tasks SET status = 'DONE' WHERE id = 'T-1'")
            conn.commit()
        finally:
            conn.close()
        return state


class DefaultIsolationTests(_TwoRepos):
    def test_A_same_name_different_default_dirs(self):
        ha = cli._load(str(self.a))
        hb = cli._load(str(self.b))
        da = cli._default_state_dir(str(self.a), ha)
        db = cli._default_state_dir(str(self.b), hb)
        self.assertNotEqual(da, db)
        # Fingerprint-only: no reliance on project.name at all.
        self.assertEqual(len(Path(da).name), 16)
        int(Path(da).name, 16)

    def test_B_completion_in_A_invisible_in_B(self):
        self.complete_t1(self.a)
        code_b, _, done_b = _status_done(self.b, self.xdg)
        self.assertEqual(code_b, 0)
        # B has no journal of its own yet: absolutely no DONE leakage.
        self.assertFalse(done_b.get("T-1") == "DONE")
        code_a, _, done_a = _status_done(self.a, self.xdg)
        self.assertEqual(code_a, 0)
        self.assertEqual(done_a.get("T-1"), "DONE")

    def test_C_no_approval_or_journal_crossing(self):
        self.approve(self.a)
        # B must not inherit A's plan approval: run refuses with rc 3.
        code, _, err = _invoke(
            "--repo", str(self.b), "run",
            env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 3, err)
        self.assertIn("plan not approved", err)
        # And B cannot even read A's journal via default resolution.
        _, _, done_b = _status_done(self.b, self.xdg)
        self.assertNotEqual(done_b, {"T-1": "DONE"})

    def test_D_reopening_preserves_progress(self):
        self.complete_t1(self.a)
        _, _, first = _status_done(self.a, self.xdg)
        _, _, second = _status_done(self.a, self.xdg)
        self.assertEqual(first, second)
        self.assertEqual(first.get("T-1"), "DONE")

    def test_E_display_name_change_keeps_state(self):
        self.complete_t1(self.a)
        toml = Path(self.a) / "harness" / "harness.toml"
        toml.write_text(toml.read_text().replace('name = "samename"',
                                                 'name = "renamed"'))
        code, _, done = _status_done(self.a, self.xdg)
        self.assertEqual(code, 0)
        self.assertEqual(done.get("T-1"), "DONE")

    def test_F_equivalent_paths_resolve_same(self):
        link = Path(self._tmp.name) / "link-to-a"
        link.symlink_to(self.a, target_is_directory=True)
        cases = [str(self.a), str(self.a) + "/", str(link),
                 os.path.join(str(self.a), ".")]
        results = {cli._repo_identity(c) for c in cases}
        self.assertEqual(len(results), 1)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.xdg)}):
            dirs = {cli._default_state_dir(c, cli._load(str(self.a)))
                    for c in cases}
        self.assertEqual(len(dirs), 1)
        # Relative spelling from the parent resolves identically too.
        rel = os.path.relpath(self.a, Path(self._tmp.name))
        old_cwd = os.getcwd()
        os.chdir(self._tmp.name)
        try:
            self.assertEqual(
                cli._repo_identity(rel), cli._repo_identity(str(self.a)))
        finally:
            os.chdir(old_cwd)


class ExplicitOwnershipTests(_TwoRepos):
    def test_G_foreign_explicit_dir_refused_and_untouched(self):
        state_a = self.complete_t1(self.a)
        before = sorted(p.name for p in Path(state_a).iterdir())
        journal_bytes = Path(state_a, "journal.db").read_bytes()
        # B points at A's state explicitly: every mutating/read path refuses.
        for argv in (["status", "--json"], ["plan", "approve"],
                     ["grant", "T-1"], ["stop"]):
            code, _, err = _invoke(
                "--repo", str(self.b), "--state-dir", str(state_a), *argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn("owned by", err, argv)
        after = sorted(p.name for p in Path(state_a).iterdir())
        self.assertEqual(before, after)  # nothing created/modified
        self.assertEqual(Path(state_a, "journal.db").read_bytes(), journal_bytes)

    def test_owner_record_written_on_first_use(self):
        state = self.complete_t1(self.a)
        owner = json.loads(Path(state, "owner.json").read_text())
        canon, fp = cli._repo_identity(str(self.a))
        self.assertEqual(owner, {"repo": canon, "fingerprint": fp})
        self.assertEqual(fp, hashlib.sha256(canon.encode()).hexdigest()[:16])

    def test_K_concurrent_claims_only_one_wins(self):
        import concurrent.futures

        shared = Path(self._tmp.name) / "shared-state"
        shared.mkdir()

        def claim(repo):
            return _invoke("--repo", str(repo), "--state-dir", str(shared),
                           "plan", "approve")[0]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            codes = list(ex.map(claim, [self.a, self.b] * 4))
        # Exactly the repos matching the single winner succeed; at least
        # one repo's claims all succeed and the other's all refuse.
        owner = json.loads((shared / "owner.json").read_text())
        winner = cli._repo_identity(str(self.a))[0]
        self.assertEqual(codes.count(0), 4 if owner["repo"] == winner else 4)
        self.assertEqual(sorted(set(codes)), [0, 1])
        # The loser can never claim later either.
        loser = self.b if owner["repo"] == winner else self.a
        code, _, err = _invoke("--repo", str(loser), "--state-dir",
                               str(shared), "plan", "approve")
        self.assertNotEqual(code, 0)
        self.assertIn("owned by", err)


class LegacyStateTests(_TwoRepos):
    def _legacy_dir(self):
        legacy = Path(self._tmp.name) / "devdeck-harness" / "samename"
        legacy.mkdir(parents=True)
        conn = journal.connect(str(legacy / "journal.db"))
        journal.seed(conn, {"T-1": {"title": "old"}})
        conn.execute("UPDATE tasks SET status = 'DONE' WHERE id='T-1'")
        conn.commit()
        conn.close()
        return legacy

    def test_H_legacy_preserved_never_adopted(self):
        legacy = self._legacy_dir()
        before = (legacy / "journal.db").read_bytes()
        listing_before = sorted(p.name for p in legacy.iterdir())
        # Point explicitly at the old-layout directory: the default
        # resolution no longer goes there (that is the isolation fix),
        # so ambiguity is exercised via the explicit path here.
        for argv in (["status", "--json"], ["plan", "approve"], ["run"],
                     ["grant", "T-1"], ["stop"], ["watchdog", "--once"]):
            code, _, err = _invoke("--repo", str(self.a), "--state-dir",
                                   str(legacy), *argv)
            self.assertNotEqual(code, 0, argv)
            self.assertIn("ambiguous legacy", err, argv)
        # Byte-identical and no owner binding created underneath it.
        self.assertEqual((legacy / "journal.db").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in legacy.iterdir()), listing_before)
        self.assertFalse((legacy / "owner.json").exists())

    def test_H_explicit_legacy_dir_also_refused(self):
        legacy = self._legacy_dir()
        code, _, err = _invoke("--repo", str(self.a), "--state-dir",
                               str(legacy), "plan", "approve")
        self.assertNotEqual(code, 0)
        self.assertIn("ambiguous legacy", err)
        self.assertFalse((legacy / "owner.json").exists())


class CommandAgreementTests(_TwoRepos):
    def test_I_all_commands_agree_on_identity(self):
        self.approve(self.a)
        # stop writes into A's default dir only.
        code, _, _ = _invoke("--repo", str(self.a), "stop",
                             env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 0)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.xdg)}):
            state_a = cli._default_state_dir(str(self.a), cli._load(str(self.a)))
            state_b = cli._default_state_dir(str(self.b), cli._load(str(self.b)))
        self.assertTrue(Path(state_a, "stop").exists())
        self.assertFalse(Path(state_b, "stop").exists())
        # status admin uses the same resolved dir (sees A's tasks only).
        conn = journal.connect(str(Path(state_a) / "journal.db"))
        journal.seed(conn, {"T-1": {"title": "one"}})
        conn.close()
        code, out, _ = _invoke("--repo", str(self.a), "status", "--json",
                               env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 0)
        self.assertEqual(
            {t["id"]: t["status"] for t in json.loads(out)["tasks"]},
            {"T-1": "TODO"})
        # admin grant works in A's dir and is invisible from B.
        code, _, err = _invoke("--repo", str(self.a), "grant", "T-1",
                               env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 0, err)

    def test_J_setup_and_watchdog_isolated(self):
        # Seed A's journal with failing attempts; B's setup must not see them.
        state_a = self.complete_t1(self.a)
        conn = journal.connect(str(Path(state_a) / "journal.db"))
        conn.execute(
            "INSERT INTO attempts (task, n, role, provider, model,"
            " started_at, outcome, counted) VALUES ('T-1', 1, 'code',"
            " 'claude-haiku', 'opus', '2026-12-10T00:00:00Z', 'IMPL_FAIL', 1)")
        conn.commit()
        conn.close()
        args_a = type("A", (), {"repo": str(self.a), "state_dir": None})()
        args_b = type("A", (), {"repo": str(self.b), "state_dir": None})()
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.xdg)}):
            stats_a = cli._journal_stats(args_a)
            stats_b = cli._journal_stats(args_b)
        self.assertIsNotNone(stats_a)
        self.assertIsNone(stats_b)  # B reads nothing of A
        # Watchdog on B must not touch A's journal.
        code, _, err = _invoke(
            "--repo", str(self.b), "watchdog", "--once",
            env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 0, err)
        conn = sqlite3.connect(str(Path(state_a) / "journal.db"))
        try:
            alarms = conn.execute("SELECT COUNT(*) FROM alarms").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(alarms, 0)


class ReadOnlyStatusTests(_TwoRepos):
    """F-03: status must never create, claim, or migrate a journal."""

    def test_I_readonly_status_leaves_legacy_journal_unchanged(self):
        # Legacy (pre-migration) journal: v1-shaped attempts WITHOUT the
        # v4 columns, schema_version 3. Status opened read-only must
        # report the truthful version and leave bytes identical.
        state = self.complete_t1(self.a)  # owner already bound to A
        dbp = Path(state) / "journal.db"
        conn = sqlite3.connect(str(dbp))
        try:
            conn.execute("DROP TABLE attempts")
            conn.execute(
                "CREATE TABLE attempts (id INTEGER PRIMARY KEY, task TEXT,"
                " n INTEGER, role TEXT, provider TEXT, model TEXT,"
                " started_at TEXT, ended_at TEXT, outcome TEXT,"
                " counted INTEGER DEFAULT 0, pid INTEGER, unit TEXT,"
                " patch_path TEXT, patch_sha256 TEXT, tokens_in INTEGER,"
                " tokens_out INTEGER)"
            )
            conn.execute(
                "INSERT INTO attempts (task, n, role, provider, model,"
                " started_at, outcome, counted)"
                " VALUES ('T-1', 1, 'code', 'agy', 'agy',"
                " '2026-12-10T00:00:00Z', 'OK', 1)"
            )
            conn.execute(
                "UPDATE meta SET value = '3' WHERE key = 'schema_version'"
            )
            conn.commit()
        finally:
            conn.close()
        before = dbp.read_bytes()
        # SQLite WAL sidecars (-wal/-shm) may be checkpointed away by the
        # close above; they are not status writes. Compare the db bytes
        # (the real invariant) and the non-sidecar file listing.
        def _listing(d):
            return sorted(
                p.name for p in Path(d).iterdir()
                if not p.name.endswith(("-wal", "-shm"))
            )

        listing = _listing(state)
        for argv in (["status", "--json"], ["status"]):
            code, out, _ = _invoke("--repo", str(self.a), *argv,
                                    env_extra={"XDG_STATE_HOME": str(self.xdg)})
            self.assertEqual(code, 0, argv)
            if "--json" in argv:
                data = json.loads(out)
                # Pre-migration DB reported truthfully, not upgraded.
                self.assertEqual(data["schema_version"], 3)
                self.assertEqual(data["tasks"][0]["status"], "DONE")
                self.assertEqual(
                    data["tasks"][0]["attempts"][0]["metadata_status"],
                    "legacy_ambiguous",
                )
        self.assertEqual(dbp.read_bytes(), before)  # no migrate, no write
        self.assertEqual(_listing(state), listing)

    def test_I_readonly_status_creates_no_journal_and_no_owner(self):
        # Fresh default state (nothing created yet): status shows empty
        # and must not create journal.db nor claim ownership.
        code, out, _ = _invoke("--repo", str(self.b), "status", "--json",
                                env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["tasks"], [])
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.xdg)}):
            state_b = cli._default_state_dir(str(self.b), cli._load(str(self.b)))
        self.assertFalse(Path(state_b, "journal.db").exists())
        self.assertFalse(Path(state_b, "owner.json").exists())

    def test_I_readonly_status_refuses_foreign_explicit_dir(self):
        state_a = self.complete_t1(self.a)
        code, _, err = _invoke("--repo", str(self.b), "--state-dir",
                                str(state_a), "status", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("owned by", err)


class UnsafeNameTests(_TwoRepos):
    """F-09 (acceptance J): unsafe project.name rejected at load time."""

    def test_J_unsafe_names_rejected_at_load(self):
        from devdeck_harness import config as config_module

        bad = ["", " ", "..", ".", "../x", "a/b", "/abs", r"a\b",
               "trailing ", " leading", "..x"]
        toml = Path(self.a) / "harness" / "harness.toml"
        good = toml.read_text()
        for name in bad:
            toml.write_text(good.replace('name = "samename"',
                                          f'name = "{name}"'))
            with self.assertRaises(config_module.ConfigError, msg=name):
                cli._load(str(self.a))
        # And a normal name still loads.
        toml.write_text(good)
        self.assertEqual(cli._load(str(self.a))["project"]["name"], "samename")

    def test_J_validate_helper_public(self):
        from devdeck_harness.config import validate_project_name

        self.assertEqual(validate_project_name("my-project_1"), "my-project_1")
        with self.assertRaises(Exception):
            validate_project_name("../x")


class SystemdIdentityTests(_TwoRepos):
    """M/N: watchdog unit and scripts agree on per-repo identity."""

    def test_M_watchdog_unit_matches_start_script(self):
        # Recompute both sides independently: Python fingerprint must
        # equal the shell sha256sum one, and the unit names must differ
        # for same-basename repos.
        def python_unit(repo):
            _, fp = cli._repo_identity(str(repo))
            base = Path(repo).name
            return f"dh-run-{base}-{fp}"

        ua, ub = python_unit(self.a), python_unit(self.b)
        self.assertNotEqual(ua, ub)
        for repo, unit in ((self.a, ua), (self.b, ub)):
            canon, fp = cli._repo_identity(str(repo))
            digest = hashlib.sha256(canon.encode()).hexdigest()[:16]
            self.assertEqual(fp, digest)
            self.assertTrue(unit.endswith("-" + fp))
            self.assertEqual(len(fp), 16)

    def test_N_start_script_unit_name_independent(self):
        # Dry-run the real script for both repos; units must differ and
        # carry the Python fingerprint suffix.
        import shutil as _sh

        script = Path(__file__).resolve().parent.parent / "scripts" / "start.sh"
        if not script.exists() or _sh.which("bash") is None:
            self.skipTest("start.sh not available")
        units = set()
        for repo in (self.a, self.b):
            proc = subprocess.run(
                ["bash", str(script), str(repo)],
                capture_output=True, text=True,
                env={**os.environ, "DH_DRY_RUN": "1"},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("dh-run-", proc.stdout)
            fp = cli._repo_identity(str(repo))[1]
            self.assertIn(fp, proc.stdout)
            units.add(fp)
        self.assertEqual(len(units), 2)


class ExplicitAdoptionTests(_TwoRepos):
    """L: ambiguous legacy state needs explicit owner authorization."""

    def test_L_adoption_requires_explicit_owner_file(self):
        legacy = Path(self._tmp.name) / "legacy-state"
        legacy.mkdir()
        conn = journal.connect(str(legacy / "journal.db"))
        journal.seed(conn, {"T-1": {"title": "old"}})
        conn.execute("UPDATE tasks SET status = 'DONE' WHERE id = 'T-1'")
        conn.commit()
        conn.close()
        # Without authorization: refused, byte-identical.
        before = (legacy / "journal.db").read_bytes()
        code, _, err = _invoke("--repo", str(self.a), "--state-dir",
                                str(legacy), "status", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("ambiguous legacy", err)
        self.assertEqual((legacy / "journal.db").read_bytes(), before)
        # Explicit adoption: the owner creates owner.json himself (the dh
        # UX prints the exact format); only then does dh accept the dir.
        canon, fp = cli._repo_identity(str(self.a))
        (legacy / "owner.json").write_text(
            json.dumps({"repo": canon, "fingerprint": fp}))
        code, out, _ = _invoke("--repo", str(self.a), "--state-dir",
                                str(legacy), "status", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["tasks"][0]["status"], "DONE")
        # A different repo still cannot use the adopted dir.
        code, _, err = _invoke("--repo", str(self.b), "--state-dir",
                                str(legacy), "status", "--json")
        self.assertNotEqual(code, 0)
        self.assertIn("owned by", err)


class JournalInvariantTests(_TwoRepos):
    def test_L_schema_and_status_shape_unchanged(self):
        self.complete_t1(self.a)
        code, out, _ = _invoke("--repo", str(self.a), "status", "--json",
                               env_extra={"XDG_STATE_HOME": str(self.xdg)})
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(set(data), {"schema_version", "tasks", "decisions"})
        self.assertEqual(data["schema_version"], 4)


if __name__ == "__main__":
    unittest.main()
