import configparser
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYSTEMD = ROOT / "systemd"
SERVICE = SYSTEMD / "devdeck-harness-watchdog@.service"
TIMER = SYSTEMD / "devdeck-harness-watchdog@.timer"
OLD_SERVICE = SYSTEMD / "devdeck-harness-watchdog.service"
OLD_TIMER = SYSTEMD / "devdeck-harness-watchdog.timer"
INSTALL_SH = ROOT / "scripts" / "install.sh"
OPERATIONS = ROOT / "docs" / "OPERATIONS.md"
FORBIDDEN = ["poweroff", "reboot", "suspend", "claude"]


class TestSystemdUnits(unittest.TestCase):
    def assert_no_forbidden_words(self, path):
        text = path.read_text(encoding="utf-8").lower()
        for word in FORBIDDEN:
            self.assertNotIn(word, text, f"{path.name} contains {word!r}")

    def load(self, path):
        config = configparser.ConfigParser(interpolation=None)
        with open(path, encoding="utf-8") as f:
            config.read_file(f)
        return config

    def test_service_file(self):
        config = self.load(SERVICE)
        self.assertEqual(config['Unit']['Description'], 'devdeck-harness watchdog (one check)')
        self.assertEqual(config['Service']['Type'], 'oneshot')
        self.assertEqual(
            config['Service']['EnvironmentFile'],
            '%h/.config/devdeck-harness/%i.env',
        )
        self.assertIn('%i', config['Service']['EnvironmentFile'])
        exec_start = config['Service']['ExecStart']
        self.assertIn('watchdog --once', exec_start)
        self.assertIn('DH_REPO', exec_start)
        self.assertIn('DH_BIN', exec_start)
        self.assertEqual(config['Service']['TimeoutStartSec'], '120')
        self.assertEqual(config['Service']['Nice'], '10')
        self.assertEqual(config['Service']['NoNewPrivileges'], 'yes')
        self.assertNotIn('Install', config)
        self.assert_no_forbidden_words(SERVICE)

    def test_timer_file(self):
        config = self.load(TIMER)
        self.assertEqual(config['Unit']['Description'], 'Run the devdeck-harness watchdog every 2 minutes.')
        self.assertEqual(config['Timer']['OnBootSec'], '2min')
        self.assertEqual(config['Timer']['OnUnitActiveSec'], '2min')
        self.assertEqual(config['Timer']['Persistent'], 'true')
        self.assertEqual(config['Timer']['Unit'], 'devdeck-harness-watchdog@%i.service')
        self.assertEqual(config['Install']['WantedBy'], 'timers.target')
        self.assert_no_forbidden_words(TIMER)

    def test_old_non_template_files_gone(self):
        self.assertFalse(OLD_SERVICE.exists())
        self.assertFalse(OLD_TIMER.exists())

    def test_operations_doc_has_timer_enable_command(self):
        text = OPERATIONS.read_text(encoding="utf-8")
        self.assertIn("scripts/install.sh", text)
        self.assertIn("devdeck-harness-watchdog@", text)
        self.assertNotIn("devdeck-harness-watchdog.timer", text)


class TestInstallSh(unittest.TestCase):
    def run_install(self, td, *args, extra_env=None):
        home = Path(td) / "home"
        home.mkdir(parents=True, exist_ok=True)
        bindir = Path(td) / "bin"
        bindir.mkdir(parents=True, exist_ok=True)
        log = Path(td) / "systemctl.log"
        fake = bindir / "systemctl"
        fake.write_text(
            '#!/bin/sh\necho "$@" >> "$SYSTEMCTL_LOG"\n',
            encoding="utf-8",
        )
        fake.chmod(0o755)
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["PATH"] = f"{bindir}:{env.get('PATH', '')}"
        env["SYSTEMCTL_LOG"] = str(log)
        env["DH_SKIP_WATCHDOG_RUN"] = "1"
        if extra_env:
            env.update(extra_env)
        result = subprocess.run(
            ["bash", str(INSTALL_SH), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return result, home, log

    def test_no_args_exits_zero_and_no_env_file(self):
        with tempfile.TemporaryDirectory() as td:
            result, home, _log = self.run_install(td)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("scripts/install.sh", result.stdout + result.stderr)
            envdir = home / ".config" / "devdeck-harness"
            env_files = list(envdir.glob("*.env")) if envdir.exists() else []
            self.assertEqual(env_files, [])
            # dh must still be linked (always step)
            self.assertTrue((home / ".local" / "bin" / "dh").exists())

    def test_dir_without_harness_toml_exits_64(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "notaproject"
            proj.mkdir()
            result, _home, _log = self.run_install(td, str(proj))
            self.assertEqual(result.returncode, 64, result.stdout + result.stderr)

    def test_valid_project_enables_template_timer(self):
        import hashlib as _hl
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "my.project"
            (proj / "harness").mkdir(parents=True)
            (proj / "harness" / "harness.toml").write_text("", encoding="utf-8")
            result, home, log = self.run_install(td, str(proj))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            # NAME sanitized: '.' -> '-', plus repo-fingerprint suffix
            fp = _hl.sha256(str(proj.resolve()).encode()).hexdigest()[:16]
            env_file = home / ".config" / "devdeck-harness" / f"my-project-{fp}.env"
            self.assertTrue(env_file.exists())
            env_text = env_file.read_text(encoding="utf-8")
            self.assertIn(f"DH_REPO={proj}", env_text)
            self.assertIn(f"DH_BIN={ROOT / 'bin' / 'dh'}", env_text)
            user_units = home / ".config" / "systemd" / "user"
            self.assertTrue((user_units / "devdeck-harness-watchdog@.service").exists())
            self.assertTrue((user_units / "devdeck-harness-watchdog@.timer").exists())
            self.assertTrue(log.exists())
            calls = log.read_text(encoding="utf-8")
            self.assertIn("--user daemon-reload", calls)
            self.assertIn(
                f"--user enable --now devdeck-harness-watchdog@my-project-{fp}.timer",
                calls,
            )

    def assert_rejected_before_any_env_file(self, td, proj, result, home):
        self.assertEqual(result.returncode, 64, result.stdout + result.stderr)
        self.assertIn("Đường dẫn dự án có ký tự không hỗ trợ", result.stdout + result.stderr)
        envdir = home / ".config" / "devdeck-harness"
        env_files = list(envdir.glob("*")) if envdir.exists() else []
        self.assertEqual(env_files, [])

    def test_dir_with_newline_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "bad\nname"
            (proj / "harness").mkdir(parents=True)
            (proj / "harness" / "harness.toml").write_text("", encoding="utf-8")
            result, home, _log = self.run_install(td, str(proj))
            self.assert_rejected_before_any_env_file(td, proj, result, home)

    def test_dir_with_single_quote_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "bad'name"
            (proj / "harness").mkdir(parents=True)
            (proj / "harness" / "harness.toml").write_text("", encoding="utf-8")
            result, home, _log = self.run_install(td, str(proj))
            self.assert_rejected_before_any_env_file(td, proj, result, home)

    def test_dir_with_double_quote_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / 'bad"name'
            (proj / "harness").mkdir(parents=True)
            (proj / "harness" / "harness.toml").write_text("", encoding="utf-8")
            result, home, _log = self.run_install(td, str(proj))
            self.assert_rejected_before_any_env_file(td, proj, result, home)

    def test_dir_with_backslash_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "bad\\name"
            (proj / "harness").mkdir(parents=True)
            (proj / "harness" / "harness.toml").write_text("", encoding="utf-8")
            result, home, _log = self.run_install(td, str(proj))
            self.assert_rejected_before_any_env_file(td, proj, result, home)

    def test_dir_with_dollar_paren_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "$(x)"
            (proj / "harness").mkdir(parents=True)
            (proj / "harness" / "harness.toml").write_text("", encoding="utf-8")
            result, home, _log = self.run_install(td, str(proj))
            self.assert_rejected_before_any_env_file(td, proj, result, home)

    def test_dir_with_space_allowed(self):
        import hashlib as _hl
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "my proj"
            (proj / "harness").mkdir(parents=True)
            (proj / "harness" / "harness.toml").write_text("", encoding="utf-8")
            result, home, log = self.run_install(td, str(proj))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fp = _hl.sha256(str(proj.resolve()).encode()).hexdigest()[:16]
            env_file = home / ".config" / "devdeck-harness" / f"my-proj-{fp}.env"
            self.assertTrue(env_file.exists())
            env_text = env_file.read_text(encoding="utf-8")
            self.assertIn(f"DH_REPO={proj}", env_text)


if __name__ == '__main__':
    unittest.main()
