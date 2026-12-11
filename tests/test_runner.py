import datetime
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from devdeck_harness import chain, journal, ranking, runner, runner_state
from devdeck_harness.adapters import FakeAdapter, OpenCodeFreeAdapter, Result

MUSE_MODEL_META = [
    {
        "model": "beeknoee/meta/muse-ember-1.1:free",
        "cli": "opencode",
        "rank": 7,
        "role_fit": {"planner": False, "reviewer": False, "coder": True},
    },
    {
        "model": "opencode/deepseek-v4.1-flash-free",
        "cli": "opencode",
        "rank": 7,
        "role_fit": {"planner": False, "reviewer": False, "coder": True},
    },
]

GIT_ID = ["-c", "user.name=test", "-c", "user.email=test@localhost"]

ACCEPT_REVIEW = {
    "status": "OK",
    "review": {"verdict": "ACCEPT", "findings": [], "summary": "ok"},
}
REPAIR_REVIEW = {
    "status": "OK",
    "review": {
        "verdict": "REPAIR",
        "findings": [
            {
                "id": "F1",
                "severity": "BLOCKING",
                "category": "ITEM",
                "acceptance_item": "item one",
                "file": "devdeck_harness/feature.py",
                "text": "item one is not met",
            }
        ],
        "summary": "fix item one",
    },
}


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *GIT_ID, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def accept_reviewer(worktree, brief, changed):
    return ACCEPT_REVIEW


class _ModelStub:
    """Minimal adapter stub with a model (for per-model routing tests)."""

    def __init__(self, name, model):
        self.name = name
        self.model = model

    def available(self):
        return True


class StopAdapter(FakeAdapter):
    def __init__(self, state_dir, edits):
        super().__init__(edits=edits)
        self.state_dir = state_dir

    def run(self, brief, workdir, cap_s):
        runner_state.request_stop(self.state_dir)
        return super().run(brief, workdir, cap_s)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.repo = root / "repo"
        self.state = root / "state"
        self.repo.mkdir()
        self.state.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "devdeck_harness").mkdir()
        (self.repo / "devdeck_harness" / "__init__.py").write_text("")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_ok.py").write_text(
            "import unittest\n\n\nclass OkTest(unittest.TestCase):\n"
            "    def test_ok(self):\n        self.assertTrue(True)\n"
        )
        (self.repo / "acceptance").mkdir()
        (self.repo / "acceptance" / "T-1.md").write_text("# T-1\n\n- item one\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.base_sha = git(self.repo, "rev-parse", "main")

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
                "scope": ["devdeck_harness"],
                "gates": ["unit"],
                "size": "small",
                "acceptance": "acceptance/T-1.md",
            }
        }
        self.conn = journal.connect(str(self.state / "journal.db"))
        self.addCleanup(self.conn.close)
        journal.seed(self.conn, self.plan)
        self.edits = {"devdeck_harness/feature.py": "X = 1\n"}

    def make_runner(self, adapter, reviewer):
        return runner.Runner(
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

    def task_row(self):
        return self.conn.execute(
            "SELECT status, attempts_counted, repair_rounds FROM tasks WHERE id = 'T-1'"
        ).fetchone()

    def test_single_task_is_integrated_and_cleaned(self):
        result = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer).run()

        self.assertEqual(result, "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")
        main = git(self.repo, "rev-parse", "main")
        self.assertNotEqual(main, self.base_sha)
        self.assertIn(
            "devdeck_harness/feature.py",
            git(self.repo, "show", "--name-only", "--format=", "main"),
        )
        self.assertEqual(
            (self.repo / "devdeck_harness" / "feature.py").read_text(), "X = 1\n"
        )
        outcome = self.conn.execute("SELECT outcome, counted FROM attempts").fetchone()
        self.assertEqual(outcome, ("OK", 0))
        attempt_dir = self.state / "attempts" / "T-1" / "1"
        self.assertFalse((attempt_dir / "work").exists())
        self.assertTrue((attempt_dir / "diff.patch").exists())

    def test_stop_interrupts_the_attempt_and_clears_the_marker(self):
        before = git(self.repo, "rev-parse", "main")
        adapter = StopAdapter(self.state, self.edits)

        result = self.make_runner(adapter, accept_reviewer).run()

        self.assertEqual(result, "STOPPED")
        outcome = self.conn.execute("SELECT outcome, counted FROM attempts").fetchone()
        self.assertEqual(outcome, ("INTERRUPTED", 0))
        self.assertEqual(self.task_row()[1], 0)
        self.assertFalse(runner_state.stop_requested(self.state))
        self.assertEqual(git(self.repo, "rev-parse", "main"), before)

    def test_branch_moved_raises_alarm_and_does_not_merge(self):
        moved = {}

        def reviewer(worktree, brief, changed):
            git(self.repo, "commit", "--allow-empty", "-q", "-m", "moved")
            moved["sha"] = git(self.repo, "rev-parse", "main")
            return ACCEPT_REVIEW

        result = self.make_runner(FakeAdapter(edits=self.edits), reviewer).run()

        self.assertEqual(result, "ALARM")
        alarms = self.conn.execute("SELECT kind FROM alarms").fetchall()
        self.assertEqual(alarms, [("branch_moved",)])
        self.assertEqual(git(self.repo, "rev-parse", "main"), moved["sha"])

    def test_coder_order_overrides_chain_and_maps_models(self):
        # [coder_chain].coder_order names models; the runner must map them to
        # provider names and use that order instead of harness["chain"].
        self.harness["coder_order"] = ["haiku", "fake"]
        self.harness["chain"] = {
            "small": ["fake"],
            "medium": ["fake"],
            "large": ["fake"],
        }
        run = self.make_runner(
            FakeAdapter(edits=self.edits),
            accept_reviewer,
        )
        # "haiku" -> "claude-haiku" (no adapter here) is skipped, "fake" runs;
        # without the override the chain alone would pick "fake" too, so also
        # check the resolved config directly.
        self.assertEqual(
            run._coder_chain_cfg(),
            {
                "small": ["claude-haiku", "fake"],
                "medium": ["claude-haiku", "fake"],
                "large": ["claude-haiku", "fake"],
            },
        )
        self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")

    def test_coder_order_maps_realt_claude_and_agy_names(self):
        # models.toml coder names "claude"/"agy" must resolve to adapters.
        self.harness["coder_order"] = ["claude", "agy", "fake"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertEqual(
            run._coder_chain_cfg(),
            {
                "small": ["claude-haiku", "agy", "fake"],
                "medium": ["claude-haiku", "agy", "fake"],
                "large": ["claude-haiku", "agy", "fake"],
            },
        )

    def test_without_coder_order_uses_existing_chain(self):
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertEqual(run._coder_chain_cfg(), self.harness["chain"])
        self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")

    def test_coder_order_routes_opencode_model_and_records_it(self):
        # A selected OpenCode model (any provider/model id) must be routed to
        # the opencode adapter and recorded in attempts.model, not hardcoded
        # to the DeepSeek default.
        from devdeck_harness.adapters import OpenCodeFreeAdapter

        self.harness["coder_order"] = ["beeknoee/meta/muse-ember-1.1:free", "fake"]
        seen = {}
        real_run = OpenCodeFreeAdapter.run

        def recording_run(self_adapter, brief, workdir, cap_s):
            seen["model"] = self_adapter.model
            seen["command"] = self_adapter.command(brief)
            edits = {"devdeck_harness/feature.py": "X = 1\n"}
            for rel, content in edits.items():
                target = Path(workdir) / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            from devdeck_harness.adapters import Result

            return Result(outcome="OK", exit_code=0)

        adapter = OpenCodeFreeAdapter(model="opencode/deepseek-v4.1-flash-free")
        run = runner.Runner(
            self.repo,
            self.state,
            self.harness,
            self.plan,
            self.conn,
            {"opencode-free": adapter, "fake": FakeAdapter(edits=self.edits)},
            accept_reviewer,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
        )
        with (
            unittest.mock.patch.object(
                ranking, "load_models", return_value=MUSE_MODEL_META
            ),
            unittest.mock.patch.object(OpenCodeFreeAdapter, "run", recording_run),
        ):
            self.assertEqual(run.run(), "IDLE")
        self.assertEqual(seen["model"], "beeknoee/meta/muse-ember-1.1:free")
        self.assertIn("beeknoee/meta/muse-ember-1.1:free", seen["command"])
        row = self.conn.execute(
            "SELECT provider, model FROM attempts ORDER BY n LIMIT 1"
        ).fetchone()
        self.assertEqual(row, ("opencode-free", "beeknoee/meta/muse-ember-1.1:free"))
        # registry adapter itself is not mutated by routing
        self.assertEqual(adapter.model, "opencode/deepseek-v4.1-flash-free")

    def test_coder_order_deepseek_stays_default_model(self):
        self.harness["coder_order"] = ["opencode/deepseek-v4.1-flash-free", "fake"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        # OpenCode models are routed by stable provider|model identity,
        # never collapsed to the bare provider name.
        self.assertEqual(
            run._coder_chain_cfg(),
            {
                "small": [
                    "opencode-free|opencode/deepseek-v4.1-flash-free",
                    "fake",
                ],
                "medium": [
                    "opencode-free|opencode/deepseek-v4.1-flash-free",
                    "fake",
                ],
                "large": [
                    "opencode-free|opencode/deepseek-v4.1-flash-free",
                    "fake",
                ],
            },
        )

    def test_opencode_unavailable_falls_back_to_next_coder(self):
        # Provider-order fallback is unchanged: an unavailable opencode-free
        # entry is skipped and the next coder in coder_order runs.
        self.harness["coder_order"] = [
            "beeknoee/meta/muse-ember-1.1:free",
            "fake",
        ]
        from devdeck_harness.adapters import OpenCodeFreeAdapter

        unavailable = OpenCodeFreeAdapter(
            model="opencode/deepseek-v4.1-flash-free", which=lambda _name: None
        )
        run = runner.Runner(
            self.repo,
            self.state,
            self.harness,
            self.plan,
            self.conn,
            {"opencode-free": unavailable, "fake": FakeAdapter(edits=self.edits)},
            accept_reviewer,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
        )
        with unittest.mock.patch.object(
            ranking, "load_models", return_value=MUSE_MODEL_META
        ):
            self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")
        row = self.conn.execute("SELECT provider, model FROM attempts").fetchone()
        self.assertEqual(row, ("fake", None))

    # --- regression: exact coder_order priority, per-model routing ---

    MUSE = "beeknoee/meta/muse-ember-1.1:free"
    DEEPSEEK = "opencode/deepseek-v4.1-flash-free"

    def _opencode_runner(self, order, adapter=None):
        from devdeck_harness.adapters import OpenCodeFreeAdapter as _OC

        self.harness["coder_order"] = order
        if adapter is None:
            adapter = _OC(model=self.DEEPSEEK)
        seen = {"models": [], "commands": []}

        def recording_run(self_adapter, brief, workdir, cap_s):
            seen["models"].append(self_adapter.model)
            seen["commands"].append(self_adapter.command(brief))
            for rel, content in {"devdeck_harness/feature.py": "X = 1\n"}.items():
                target = Path(workdir) / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            return Result(outcome="OK", exit_code=0)
        run = runner.Runner(
            self.repo,
            self.state,
            self.harness,
            self.plan,
            self.conn,
            {"opencode-free": adapter, "fake": FakeAdapter(edits=self.edits)},
            accept_reviewer,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
        )
        return run, adapter, seen, recording_run, _OC

    def _mock_muse(self):
        return unittest.mock.patch.object(
            ranking, "load_models", return_value=MUSE_MODEL_META
        )

    def test_muse_before_deepseek_selects_muse(self):
        run, adapter, seen, recording_run, _OC = self._opencode_runner(
            [self.MUSE, self.DEEPSEEK, "fake"]
        )
        with self._mock_muse(), unittest.mock.patch.object(_OC, "run", recording_run):
            self.assertEqual(run.run(), "IDLE")
        self.assertEqual(seen["models"], ["beeknoee/meta/muse-ember-1.1:free"])
        self.assertIn("beeknoee/meta/muse-ember-1.1:free", seen["commands"][0])
        self.assertEqual(adapter.model, self.DEEPSEEK)

    def test_deepseek_before_muse_selects_deepseek(self):
        run, adapter, seen, recording_run, _OC = self._opencode_runner(
            [self.DEEPSEEK, self.MUSE, "fake"]
        )
        with self._mock_muse(), unittest.mock.patch.object(_OC, "run", recording_run):
            self.assertEqual(run.run(), "IDLE")
        self.assertEqual(seen["models"], ["opencode/deepseek-v4.1-flash-free"])
        self.assertIn("opencode/deepseek-v4.1-flash-free", seen["commands"][0])
        self.assertEqual(adapter.model, self.DEEPSEEK)

    def test_fallback_between_two_opencode_models(self):
        # First OpenCode model in cooldown -> second OpenCode model runs,
        # via the same CLI adapter.
        from devdeck_harness.chain import record_outcome

        run, adapter, seen, recording_run, _OC = self._opencode_runner(
            [self.MUSE, self.DEEPSEEK, "fake"]
        )
        record_outcome(
            self.conn, "T-1", "opencode-free", "QUOTA",
            datetime.datetime.now(datetime.timezone.utc),
            model=self.MUSE,
        )
        self.conn.commit()
        with self._mock_muse(), unittest.mock.patch.object(_OC, "run", recording_run):
            self.assertEqual(run.run(), "IDLE")
        self.assertEqual(seen["models"], ["opencode/deepseek-v4.1-flash-free"])
        rows = self.conn.execute("SELECT model FROM attempts").fetchall()
        self.assertEqual(rows, [("opencode/deepseek-v4.1-flash-free",)])

    def test_independent_model_cooldowns(self):
        # Muse in QUOTA cooldown must not disable DeepSeek (same CLI).
        from devdeck_harness.chain import pick_next

        identity = "opencode-free|" + self.MUSE
        until = (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(hours=1)
        ).isoformat()
        self.conn.execute(
            "INSERT INTO provider_state (provider, last_outcome, cooldown_until)"
            " VALUES (?, 'QUOTA', ?)",
            (identity, until),
        )
        self.conn.commit()
        cfg = {
            "small": [identity, "opencode-free|" + self.DEEPSEEK],
            "medium": [identity, "opencode-free|" + self.DEEPSEEK],
            "large": [identity, "opencode-free|" + self.DEEPSEEK],
        }
        # DeepSeek is not in cooldown: a pick must succeed, not WAIT/PAUSE.
        task, chosen = pick_next(
            self.conn,
            [{"id": "T-1", "size": "small", "status": "TODO", "deps": []}],
            cfg,
            {
                identity: _ModelStub("opencode-free", self.MUSE),
                "opencode-free|" + self.DEEPSEEK: _ModelStub(
                    "opencode-free", self.DEEPSEEK
                ),
            },
            datetime.datetime.now(datetime.timezone.utc),
            self.state,
        )
        self.assertEqual(task, "T-1")
        self.assertEqual(chosen.model, self.DEEPSEEK)

    def test_wait_and_pause_before_adapter_attributes(self):
        # WAIT: all identities in cooldown -> (WAIT, None), no crash.
        # PAUSE: needs a decision id, never an adapter: the runner's
        # _pick must return it untouched without reading .name/.model.
        from devdeck_harness.chain import pick_next

        until = (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(hours=1)
        ).isoformat()
        for model in (self.MUSE, self.DEEPSEEK):
            self.conn.execute(
                "INSERT INTO provider_state (provider, last_outcome, cooldown_until)"
                " VALUES (?, 'QUOTA', ?)",
                ("opencode-free|" + model, until),
            )
        self.conn.commit()
        run, _adapter, _seen, _rec, _OC = self._opencode_runner(
            [self.MUSE, self.DEEPSEEK]
        )
        with self._mock_muse():
            task, second = run._pick()
            self.assertEqual(task, chain.WAIT)
            self.assertIsNone(second)
            # _loop returns "WAIT" without running a coder.
            self.assertEqual(run.run(max_cycles=1), "WAIT")
        # PAUSE: clear cooldowns, disable every identity with AUTH.
        self.conn.execute("DELETE FROM provider_state")
        for model in (self.MUSE, self.DEEPSEEK):
            self.conn.execute(
                "INSERT INTO provider_state (provider, last_outcome)"
                " VALUES (?, 'AUTH')",
                ("opencode-free|" + model,),
            )
        self.conn.commit()
        with self._mock_muse():
            task, second = run._pick()
            self.assertEqual(task, chain.PAUSE)
            self.assertIsInstance(second, str)
            self.assertTrue(second)
            self.assertFalse(hasattr(second, "name"))
            self.assertEqual(run.run(max_cycles=1), "PAUSE")
        rows = self.conn.execute(
            "SELECT id, kind FROM decisions WHERE kind = 'loop_paused'"
        ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], second)

    def test_journal_records_chosen_model(self):
        run, adapter, seen, recording_run, _OC = self._opencode_runner(
            [self.MUSE, self.DEEPSEEK, "fake"]
        )
        with self._mock_muse(), unittest.mock.patch.object(_OC, "run", recording_run):
            self.assertEqual(run.run(), "IDLE")
        row = self.conn.execute(
            "SELECT provider, model FROM attempts ORDER BY n LIMIT 1"
        ).fetchone()
        self.assertEqual(row, ("opencode-free", "beeknoee/meta/muse-ember-1.1:free"))
        self.assertEqual(adapter.model, self.DEEPSEEK)

    def test_attempts_model_records_adapter_model_without_coder_order(self):
        # Without coder_order the journal still records the adapter's model.
        from devdeck_harness.adapters import OpenCodeFreeAdapter

        adapter = OpenCodeFreeAdapter(model="opencode/deepseek-v4.1-flash-free")
        run = runner.Runner(
            self.repo,
            self.state,
            self.harness,
            self.plan,
            self.conn,
            {"opencode-free": adapter},
            accept_reviewer,
            now=lambda: datetime.datetime.now(datetime.timezone.utc),
            sandbox_gates=False,
            cap_s=60,
        )
        run.harness["chain"] = {
            "small": ["opencode-free"],
            "medium": ["opencode-free"],
            "large": ["opencode-free"],
        }
        att = run._prepare("T-1", adapter)
        row = self.conn.execute(
            "SELECT provider, model FROM attempts WHERE id = ?", (att["id"],)
        ).fetchone()
        self.assertEqual(row, ("opencode-free", "opencode/deepseek-v4.1-flash-free"))

    def test_repair_then_accept(self):
        replies = iter([REPAIR_REVIEW, ACCEPT_REVIEW])

        def reviewer(worktree, brief, changed):
            return next(replies)

        result = self.make_runner(FakeAdapter(edits=self.edits), reviewer).run()

        self.assertEqual(result, "IDLE")
        status, counted, repair_rounds = self.task_row()
        self.assertEqual(status, "DONE")
        self.assertEqual(repair_rounds, 1)
        self.assertEqual(counted, 0)
        roles = self.conn.execute(
            "SELECT role FROM attempts ORDER BY n"
        ).fetchall()
        self.assertEqual(roles, [("code",), ("repair",)])

    # --- T19 routing policy repair (R1/R2) ---

    CUSTOM_OC = "custom/opencode-model:free"
    CUSTOM_META = [
        {
            "model": CUSTOM_OC,
            "cli": "opencode",
            "rank": 7,
            "role_fit": {"planner": False, "reviewer": False, "coder": True},
        }
    ]

    def test_explicit_opencode_metadata_routes_custom_model(self):
        # R1/test1: a custom OpenCode model with explicit cli=opencode metadata
        # is routed to opencode-free by its full model id.
        self.harness["coder_order"] = [self.CUSTOM_OC, "fake"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        with unittest.mock.patch.object(
            ranking, "load_models", return_value=self.CUSTOM_META
        ):
            identities = run._coder_chain_cfg()["small"]
        self.assertIn("opencode-free|" + self.CUSTOM_OC, identities)

    def test_unknown_slash_model_rejected(self):
        # R1/test2: "/" alone must not route a model through OpenCode.
        self.harness["coder_order"] = ["unknown/some-model:free", "fake"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        identities = run._coder_chain_cfg()["small"]
        self.assertNotIn("opencode-free|unknown/some-model:free", identities)
        self.assertEqual(identities, ["fake"])
        self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")
        rows = self.conn.execute("SELECT provider, model FROM attempts").fetchall()
        self.assertEqual(rows, [("fake", None)])

    def test_other_cli_model_not_routed_through_opencode(self):
        # R1/test3: a model whose metadata names another CLI is dropped,
        # never silently sent through the opencode-free adapter.
        self.harness["coder_order"] = ["some/codex-model", "fake"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        with unittest.mock.patch.object(
            ranking,
            "load_models",
            return_value=[
                {
                    "model": "some/codex-model",
                    "cli": "codex",
                    "rank": 3,
                    "role_fit": {
                        "planner": False,
                        "reviewer": False,
                        "coder": True,
                    },
                }
            ],
        ):
            identities = run._coder_chain_cfg()["small"]
        self.assertNotIn("opencode-free|some/codex-model", identities)
        self.assertEqual(identities, ["fake"])
        self.assertEqual(run.run(), "IDLE")
        rows = self.conn.execute("SELECT provider, model FROM attempts").fetchall()
        self.assertEqual(rows, [("fake", None)])

    def test_allow_clis_blocks_coder_order(self):
        # R2/test4: allow_clis=[claude] blocks opencode-free in coder_order;
        # the loop pauses instead of running the disallowed coder.
        self.harness["coder_order"] = [self.DEEPSEEK, "fake"]
        self.harness["allow_clis"] = ["claude"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        cfg = run._coder_chain_cfg()
        self.assertNotIn("opencode-free|" + self.DEEPSEEK, cfg["small"])
        self.assertEqual(run._pick()[0], chain.PAUSE)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
        )

    def test_allow_clis_blocks_legacy_chain(self):
        # R2/test5: allow_clis=[claude] blocks opencode-free in the legacy
        # [chain] path too (no coder_order).
        self.harness["chain"] = {
            "small": ["opencode-free"],
            "medium": ["opencode-free"],
            "large": ["opencode-free"],
        }
        self.harness["allow_clis"] = ["claude"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertNotIn("opencode-free", run._coder_chain_cfg()["small"])
        self.assertEqual(run._pick()[0], chain.PAUSE)

    def test_no_allow_clis_is_unrestricted(self):
        # R2/test6: absent allow_clis leaves both paths unrestricted.
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertEqual(run._coder_chain_cfg(), self.harness["chain"])
        self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")

    def test_model_a_fails_twice_then_model_b_selected(self):
        # T19 routing regression (integration): model A fails twice
        # (counted IMPL_FAIL); model B on the same CLI must be picked
        # next with budget left - the tier-up must not kill the task.
        run, _adapter, seen, recording_run, _OC = self._opencode_runner(
            [self.MUSE, self.DEEPSEEK, "fake"]
        )

        def failing_run(self_adapter, brief, workdir, cap_s):
            seen["models"].append(self_adapter.model)
            seen["commands"].append(self_adapter.command(brief))
            return Result(outcome="IMPL_FAIL", exit_code=1)

        with self._mock_muse():
            with unittest.mock.patch.object(_OC, "run", failing_run):
                with unittest.mock.patch.object(
                    _OC, "run", failing_run
                ):
                    # budget of 6 counted attempts; set it explicitly so the
                    # two failures leave room for the third attempt.
                    self.conn.execute(
                        "UPDATE tasks SET attempt_budget = 6 WHERE id = 'T-1'"
                    )
                    self.conn.commit()
                    self.assertIsNone(run._cycle("T-1", self._picked_adapter(run)))
                    self.assertIsNone(run._cycle("T-1", self._picked_adapter(run)))
            self.assertEqual(seen["models"], [self.MUSE, self.MUSE])
            # After two counted failures tier-up skips model A; model B on the
            # same CLI is selected next, still with budget left.
            picked = self._picked_adapter(run)
            self.assertEqual(picked.model, self.DEEPSEEK)
            with unittest.mock.patch.object(_OC, "run", recording_run):
                self.assertIsNone(run._cycle("T-1", picked))
        self.assertEqual(seen["models"], [self.MUSE, self.MUSE, self.DEEPSEEK])
        self.assertEqual(self.task_row()[0], "DONE")
        rows = self.conn.execute(
            "SELECT provider, model, counted FROM attempts ORDER BY n"
        ).fetchall()
        self.assertEqual(
            rows,
            [
                ("opencode-free", self.MUSE, 1),
                ("opencode-free", self.MUSE, 1),
                ("opencode-free", self.DEEPSEEK, 0),
            ],
        )

    def _picked_adapter(self, run):
        task, adapter = run._pick()
        self.assertEqual(task, "T-1")
        return adapter

    def test_legacy_provider_cooldown_blocks_model_identities(self):
        # A bare legacy provider_state row (QUOTA, live cooldown) blocks
        # every model identity on that CLI; the next CLI runs instead.
        from devdeck_harness.chain import pick_next

        until = (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(hours=1)
        ).isoformat()
        self.conn.execute(
            "INSERT INTO provider_state (provider, last_outcome, cooldown_until)"
            " VALUES ('opencode-free', 'QUOTA', ?)",
            (until,),
        )
        self.conn.commit()
        cfg = {
            "small": ["opencode-free|" + self.MUSE, "fake"],
            "medium": ["opencode-free|" + self.MUSE, "fake"],
            "large": ["opencode-free|" + self.MUSE, "fake"],
        }
        task, chosen = pick_next(
            self.conn,
            [{"id": "T-1", "size": "small", "status": "TODO", "deps": []}],
            cfg,
            {
                "opencode-free|" + self.MUSE: _ModelStub(
                    "opencode-free", self.MUSE
                ),
                "fake": FakeAdapter(edits=self.edits),
            },
            datetime.datetime.now(datetime.timezone.utc),
            self.state,
        )
        self.assertEqual(task, "T-1")
        self.assertEqual(chosen.name, "fake")

    def test_invalid_allow_clis_fails_closed(self):
        # A present-but-unusable allowlist must not silently widen to
        # unrestricted: the chain pauses, no coder runs.
        self.harness["chain"] = {
            "small": ["fake"],
            "medium": ["fake"],
            "large": ["fake"],
        }
        self.harness["allow_clis"] = "claude"  # not a list
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertEqual(run._coder_chain_cfg()["small"], ["__no_allowed_coder__"])
        self.assertEqual(run._pick()[0], chain.PAUSE)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
        )

    def test_empty_allow_clis_is_unrestricted(self):
        # Documented semantics: empty allowlist = no restriction.
        self.harness["allow_clis"] = []
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        self.assertEqual(run._coder_chain_cfg(), self.harness["chain"])
        self.assertEqual(run.run(), "IDLE")
        self.assertEqual(self.task_row()[0], "DONE")

    def test_approved_custom_model_selected_at_runtime(self):
        # Owner-approved discovered model: explicit CLI identity comes from
        # project config (approved_models), never guessed from the id.
        self.harness["coder_order"] = [self.CUSTOM_OC, "fake"]
        self.harness["approved_models"] = [
            {"cli": "opencode", "model": self.CUSTOM_OC}
        ]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        # No catalog metadata patched: load_models has no such entry.
        identities = run._coder_chain_cfg()["small"]
        self.assertIn("opencode-free|" + self.CUSTOM_OC, identities)

    def test_unapproved_custom_model_still_rejected(self):
        # Same slash id without approval/catalog metadata: never routed.
        self.harness["coder_order"] = [self.CUSTOM_OC, "fake"]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        identities = run._coder_chain_cfg()["small"]
        self.assertNotIn("opencode-free|" + self.CUSTOM_OC, identities)
        self.assertEqual(identities, ["fake"])

    def test_approved_model_for_other_cli_not_rerouted(self):
        # Approval naming another CLI must not send the model through
        # opencode-free.
        self.harness["coder_order"] = [self.CUSTOM_OC, "fake"]
        self.harness["approved_models"] = [
            {"cli": "codex", "model": self.CUSTOM_OC}
        ]
        run = self.make_runner(FakeAdapter(edits=self.edits), accept_reviewer)
        identities = run._coder_chain_cfg()["small"]
        self.assertNotIn("opencode-free|" + self.CUSTOM_OC, identities)


if __name__ == "__main__":
    unittest.main()
