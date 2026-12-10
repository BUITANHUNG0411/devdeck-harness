import tempfile
import unittest
from pathlib import Path

from devdeck_harness.config import ConfigError, load_harness, load_plan, plan_digest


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
