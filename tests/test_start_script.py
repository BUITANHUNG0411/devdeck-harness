import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "start.sh"
DOC = ROOT / "docs" / "OPERATIONS.md"


def _run(args, extra_env=None):
    env = dict(os.environ)
    env["DH_DRY_RUN"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(SCRIPT)] + list(args),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


class StartScriptTest(unittest.TestCase):
    def test_dry_run_default_hours(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "my-proj"
            repo.mkdir()
            import hashlib as _hl
            fp = _hl.sha256(str(repo.resolve()).encode()).hexdigest()[:16]
            r = _run([str(repo)])
            self.assertEqual(r.returncode, 0, r.stderr)
            out = r.stdout
            for needle in (
                "systemd-run",
                "--user",
                "RuntimeMaxSec=43200",
                "systemd-inhibit",
                "--what=sleep:idle",
                f"dh-run-my-proj-{fp}",
                " run",
            ):
                self.assertIn(needle, out)
            self.assertEqual(out.count("\n"), 1)

    def test_dry_run_two_hours(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "app"
            repo.mkdir()
            import hashlib as _hl
            fp = _hl.sha256(str(repo.resolve()).encode()).hexdigest()[:16]
            r = _run([str(repo), "2"])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("RuntimeMaxSec=7200", r.stdout)
            self.assertIn(f"dh-run-app-{fp}", r.stdout)

    def test_unit_name_sanitized(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "a b.c"
            repo.mkdir()
            import hashlib as _hl
            fp = _hl.sha256(str(repo.resolve()).encode()).hexdigest()[:16]
            r = _run([str(repo)])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"dh-run-abc-{fp}", r.stdout)

    def test_missing_repo_exits_64(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = _run([str(Path(tmp) / "nope")])
            self.assertEqual(r.returncode, 64)

    def test_bad_hours_exit_64(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("0", "abc", "-1", "1.5"):
                with self.subTest(hours=bad):
                    r = _run([tmp, bad])
                    self.assertEqual(r.returncode, 64)

    def test_no_args_exits_64(self):
        r = _run([])
        self.assertEqual(r.returncode, 64)

    def test_dry_run_calls_dh_directly_not_via_python(self):
        dh = ROOT / "bin" / "dh"
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "proj"
            repo.mkdir()
            r = _run([str(repo)])
            self.assertEqual(r.returncode, 0, r.stderr)
            out = r.stdout
            self.assertIn(str(dh), out)
            before = out[: out.index(str(dh))].split()
            self.assertTrue(before)
            self.assertNotEqual(before[-1], "python3")
            self.assertNotIn("python3 " + str(dh), out)

    def test_bin_dh_help_is_runnable(self):
        r = subprocess.run(
            [str(ROOT / "bin" / "dh"), "--help"],
            capture_output=True,
            text=True,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_script_is_executable(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))

    def test_operations_doc(self):
        self.assertTrue(DOC.is_file())
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("## Guide for the project owner", text)
        self.assertIn("start.sh", text)


if __name__ == "__main__":
    unittest.main()
