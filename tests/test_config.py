import tempfile
import unittest
from pathlib import Path

import tomllib

from devdeck_harness.config import (
    ConfigError,
    load_harness,
    load_plan,
    merge_roles_toml,
    plan_digest,
)


def _fmt(value):
    if isinstance(value, str):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, list):
        return "[" + ", ".join(_fmt(v) for v in value) + "]"
    return str(value)


def _task(**overrides):
    task = {
        "id": "T-001",
        "title": "first task",
        "scope": ["src/a.py"],
        "gates": ["build"],
        "size": "small",
        "acceptance": "docs/a.md",
    }
    task.update(overrides)
    return task


def _plan_toml(tasks):
    lines = []
    for task in tasks:
        lines.append("[[task]]")
        for key, value in task.items():
            lines.append(f"{key} = {_fmt(value)}")
        lines.append("")
    return "\n".join(lines)


HARNESS_TOML = """
[project]
name = "demo"

[gates.build]
commands = ["echo build"]
"""


class RolesConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "harness.toml"

    def _load(self, extra=""):
        self.path.write_text(HARNESS_TOML + extra)
        return load_harness(self.path)

    def test_roles_defaults_when_absent(self):
        harness = self._load()
        self.assertEqual(
            harness["roles"],
            {"planner": None, "reviewer": "sonnet", "supervisor": None},
        )

    def test_coder_order_is_none_when_absent(self):
        self.assertIsNone(self._load()["coder_order"])

    def test_roles_and_coder_order_read(self):
        harness = self._load(
            """
[roles]
planner = "opus"
reviewer = "gemini-2.5-pro"
supervisor = "sonnet"

[coder_chain]
coder_order = ["haiku", "agy-default"]
"""
        )
        self.assertEqual(
            harness["roles"],
            {
                "planner": "opus",
                "reviewer": "gemini-2.5-pro",
                "supervisor": "sonnet",
            },
        )
        self.assertEqual(harness["coder_order"], ["haiku", "agy-default"])

    def test_partial_roles_keep_safe_defaults(self):
        harness = self._load('[roles]\nreviewer = "opus"\n')
        self.assertEqual(harness["roles"]["reviewer"], "opus")
        self.assertIsNone(harness["roles"]["planner"])
        self.assertIsNone(harness["roles"]["supervisor"])

    def test_coder_chain_without_coder_order_is_none(self):
        self.assertIsNone(self._load("[coder_chain]\nother = 1\n")["coder_order"])

    def test_unknown_role_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load('[roles]\nboss = "opus"\n')
        self.assertIn("roles.boss", str(ctx.exception))

    def test_non_string_role_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load("[roles]\nreviewer = 3\n")
        self.assertIn("roles.reviewer", str(ctx.exception))

    def test_empty_coder_order_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            self._load("[coder_chain]\ncoder_order = []\n")
        self.assertIn("coder_chain.coder_order", str(ctx.exception))

    def test_roles_section_must_be_table(self):
        # top-level key before any section header, so it is not swallowed by
        # the preceding [gates.build] table in HARNESS_TOML
        self.path.write_text('roles = "opus"\n\n' + HARNESS_TOML)
        with self.assertRaises(ConfigError) as ctx:
            load_harness(self.path)
        self.assertIn("roles", str(ctx.exception))


class ApprovedModelsConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "harness.toml"

    def _load(self, extra=""):
        self.path.write_text(HARNESS_TOML + extra)
        return load_harness(self.path)

    def test_approved_models_parsed_with_explicit_cli(self):
        harness = self._load(
            """
[coder_chain]
coder_order = ["haiku"]

[[coder_chain.approved_models]]
cli = "opencode"
model = "custom/owner-model:free"
"""
        )
        self.assertEqual(
            harness["approved_models"],
            [{"cli": "opencode", "model": "custom/owner-model:free"}],
        )

    def test_approved_models_defaults_empty(self):
        self.assertEqual(self._load()["approved_models"], [])

    def test_allow_clis_parsed_by_config(self):
        harness = self._load('[coder_chain]\nallow_clis = ["opencode", "agy"]\n')
        self.assertEqual(harness["allow_clis"], ["opencode", "agy"])
        self.assertIsNone(self._load()["allow_clis"])
        self.assertIsNone(
            self._load('[coder_chain]\nallow_clis = []\n')["allow_clis"]
        )

    def test_invalid_allow_clis_fails_closed_at_load(self):
        for bad in (
            '[coder_chain]\nallow_clis = "opencode"\n',
            '[coder_chain]\nallow_clis = [1, 2]\n',
            '[coder_chain]\nallow_clis = [""]\n',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError) as ctx:
                    self._load(bad)
                self.assertIn("allow_clis", str(ctx.exception))

    def test_invalid_approved_models_fails_closed_at_load(self):
        for bad in (
            '[coder_chain]\napproved_models = "custom/model"\n',
            '[[coder_chain.approved_models]]\nmodel = "custom/model"\n',
            '[[coder_chain.approved_models]]\ncli = "opencode"\n',
            '[[coder_chain.approved_models]]\ncli = ""\nmodel = "custom/model"\n',
            '[[coder_chain.approved_models]]\ncli = "opencode"\nmodel = ""\n',
            '[[coder_chain.approved_models]]\ncli = "opencode"\nmodel = "custom/model"\nextra = 1\n',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError) as ctx:
                    self._load(bad)
                self.assertIn("approved_models", str(ctx.exception))

    def test_approved_models_deduped(self):
        harness = self._load(
            """
[[coder_chain.approved_models]]
cli = "opencode"
model = "custom/owner-model:free"

[[coder_chain.approved_models]]
cli = "opencode"
model = "custom/owner-model:free"
"""
        )
        self.assertEqual(len(harness["approved_models"]), 1)


class MergeRolesAllowClisTests(unittest.TestCase):
    def test_allow_clis_survives_merge(self):
        existing = (
            '[project]\nname = "x"\n\n[coder_chain]\n'
            'allow_clis = ["opencode", "agy"]\ncoder_order = ["old"]\n'
        )
        merged = merge_roles_toml(existing, {"planner": "opus"}, ["haiku"])
        data = tomllib.loads(merged)
        self.assertEqual(data["coder_chain"]["allow_clis"], ["opencode", "agy"])
        self.assertEqual(data["coder_chain"]["coder_order"], ["haiku"])

    def test_approved_models_survive_and_merge(self):
        existing = (
            '[project]\nname = "x"\n\n[coder_chain]\n'
            'allow_clis = ["opencode"]\ncoder_order = ["old"]\n\n'
            '[[coder_chain.approved_models]]\ncli = "opencode"\nmodel = "custom/a:free"\n'
        )
        merged = merge_roles_toml(
            existing,
            {"planner": "opus"},
            ["haiku"],
            approved_models=[
                {"cli": "opencode", "model": "custom/b:free"},
                {"cli": "opencode", "model": "custom/a:free"},
            ],
        )
        data = tomllib.loads(merged)
        self.assertEqual(data["coder_chain"]["allow_clis"], ["opencode"])
        self.assertEqual(
            data["coder_chain"]["approved_models"],
            [
                {"cli": "opencode", "model": "custom/a:free"},
                {"cli": "opencode", "model": "custom/b:free"},
            ],
        )


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.harness_path = self.root / "harness.toml"
        self.harness_path.write_text(HARNESS_TOML)
        self.harness = load_harness(self.harness_path)

    def _write_plan(self, tasks):
        path = self.root / "plan.toml"
        path.write_text(_plan_toml(tasks))
        return path

    def _assert_error(self, tasks, field, *extra):
        path = self._write_plan(tasks)
        with self.assertRaises(ConfigError) as cm:
            load_plan(path, self.harness, self.root)
        message = str(cm.exception)
        self.assertIn("T-001", message)
        if field:
            self.assertIn(field, message)
        for text in extra:
            self.assertIn(text, message)

    def test_valid_plan_loads(self):
        path = self._write_plan(
            [
                _task(),
                _task(id="T-002", title="second", deps=["T-001"], size="medium"),
            ]
        )
        plan = load_plan(path, self.harness, self.root)
        self.assertEqual(list(plan), ["T-001", "T-002"])
        self.assertEqual(plan["T-001"]["deps"], [])
        self.assertEqual(plan["T-002"]["deps"], ["T-001"])

    def test_unknown_dep(self):
        self._assert_error([_task(deps=["T-999"])], "deps", "unknown")

    def test_dependency_cycle(self):
        self._assert_error([_task(deps=["T-001"])], "deps", "cycle")

    def test_missing_scope(self):
        self._assert_error([_task(scope=[])], "scope")

    def test_unknown_gate_set(self):
        self._assert_error([_task(gates=["nope"])], "gates")

    def test_scope_outside_repository(self):
        self._assert_error(
            [_task(scope=["../escape.py"])], "scope", "outside the repository"
        )

    def test_acceptance_outside_repository(self):
        self._assert_error(
            [_task(acceptance="/etc/passwd")], "acceptance", "outside the repository"
        )

    def test_duplicate_id(self):
        self._assert_error([_task(), _task()], "id")

    def test_invalid_size(self):
        self._assert_error([_task(size="huge")], "size")

    def test_plan_digest_changes(self):
        path = self._write_plan([_task()])
        first = plan_digest(path)
        path.write_text(_plan_toml([_task(title="changed")]))
        self.assertNotEqual(first, plan_digest(path))


if __name__ == "__main__":
    unittest.main()
