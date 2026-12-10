import configparser
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SYSTEMD = ROOT / "systemd"
SERVICE = SYSTEMD / "devdeck-harness-watchdog.service"
TIMER = SYSTEMD / "devdeck-harness-watchdog.timer"
OPERATIONS = ROOT / "docs" / "OPERATIONS.md"
FORBIDDEN = ["poweroff", "reboot", "suspend", "claude"]


class TestSystemdUnits(unittest.TestCase):
    def assert_no_forbidden_words(self, path):
        text = path.read_text(encoding="utf-8").lower()
        for word in FORBIDDEN:
            self.assertNotIn(word, text, f"{path.name} contains {word!r}")

    def test_service_file(self):
        config = configparser.ConfigParser(interpolation=None)
        with open(SERVICE, encoding="utf-8") as f:
            config.read_file(f)
        self.assertEqual(config['Unit']['Description'], 'devdeck-harness watchdog (one check)')
        self.assertEqual(config['Service']['Type'], 'oneshot')
        self.assertIn(
            'dh --repo %h/Github_Project/devdeck-harness watchdog --once',
            config['Service']['ExecStart'],
        )
        self.assertEqual(config['Service']['TimeoutStartSec'], '120')
        self.assertNotIn('poweroff', config['Unit']['Description'])
        self.assertNotIn('reboot', config['Unit']['Description'])
        self.assertNotIn('suspend', config['Unit']['Description'])
        self.assertNotIn('claude', config['Unit']['Description'])
        self.assert_no_forbidden_words(SERVICE)

    def test_timer_file(self):
        config = configparser.ConfigParser(interpolation=None)
        with open(TIMER, encoding="utf-8") as f:
            config.read_file(f)
        self.assertEqual(config['Unit']['Description'], 'Run the devdeck-harness watchdog every 2 minutes.')
        self.assertEqual(config['Timer']['OnUnitActiveSec'], '2min')
        self.assertEqual(config['Timer']['Unit'], 'devdeck-harness-watchdog.service')
        self.assertEqual(config['Install']['WantedBy'], 'timers.target')
        self.assertNotIn('poweroff', config['Unit']['Description'])
        self.assertNotIn('reboot', config['Unit']['Description'])
        self.assertNotIn('suspend', config['Unit']['Description'])
        self.assertNotIn('claude', config['Unit']['Description'])
        self.assert_no_forbidden_words(TIMER)

    def test_operations_doc_has_timer_enable_command(self):
        text = OPERATIONS.read_text(encoding="utf-8")
        self.assertIn('systemctl --user enable --now devdeck-harness-watchdog.timer', text)


if __name__ == '__main__':
    unittest.main()
