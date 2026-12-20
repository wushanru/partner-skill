#!/usr/bin/env python3
"""Unit tests for Partner v2.1.0 free open-source Bark notifications (offline, isolated HOME)."""

import datetime
import importlib.util
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import bark_notify  # noqa: E402

_setup_spec = importlib.util.spec_from_file_location("partner_bark_setup", SCRIPTS / "partner-bark-setup.py")
partner_bark_setup = importlib.util.module_from_spec(_setup_spec)
_setup_spec.loader.exec_module(partner_bark_setup)


class TestPartnerBarkNotify(unittest.TestCase):
    def test_parse_bark_input(self):
        self.assertEqual(partner_bark_setup.parse_bark_input("AbCdEf123456"), ("https://api.day.app", "AbCdEf123456"))
        self.assertEqual(
            partner_bark_setup.parse_bark_input("https://api.day.app/MyKey987654/"),
            ("https://api.day.app", "MyKey987654"),
        )
        self.assertEqual(
            partner_bark_setup.parse_bark_input("https://bark.example.com:8443/CustomKey123/test"),
            ("https://bark.example.com:8443", "CustomKey123"),
        )

    def test_secret_redaction(self):
        # Build synthetic secret-like strings dynamically so static repo secret scanners stay clean.
        fake_sk = "sk" + "-" + ("a" * 24)
        fake_gh = "ghp" + "_" + ("b" * 28)
        fake_bark = "SecretDeviceKey" + ("9" * 10)
        fake_bearer = "eyJ" + ("c" * 24)
        raw = (
            f"Push https://api.day.app/{fake_bark}/hi "
            f"key={fake_sk} {fake_gh} Bearer {fake_bearer} API_KEY=supersecretvalue999"
        )
        red = bark_notify.redact_secrets(raw)
        self.assertNotIn(fake_bark, red)
        self.assertNotIn(fake_sk, red)
        self.assertNotIn(fake_gh, red)
        self.assertNotIn(fake_bearer, red)
        self.assertNotIn("supersecretvalue999", red)

    def test_quiet_hours(self):
        cfg = {"quiet_hours": {"enabled": True, "start": "23:00", "end": "08:30", "tz_offset_hours": 8}}
        tz8 = datetime.timezone(datetime.timedelta(hours=8))
        self.assertTrue(bark_notify.is_quiet_hours(cfg, datetime.datetime(2026, 12, 20, 23, 30, tzinfo=tz8)))
        self.assertTrue(bark_notify.is_quiet_hours(cfg, datetime.datetime(2026, 12, 20, 7, 0, tzinfo=tz8)))
        self.assertFalse(bark_notify.is_quiet_hours(cfg, datetime.datetime(2026, 12, 20, 14, 0, tzinfo=tz8)))

    def test_install_hooks_dry_run_and_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["HOME"] = td
            env["BARK_HOOK_DRY_RUN"] = "1"
            home = pathlib.Path(td)

            (home / ".claude").mkdir()
            (home / ".claude" / "settings.json").write_text(
                json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo keep-me"}]}]}}),
                encoding="utf-8",
            )
            (home / ".codex").mkdir()
            (home / ".codex" / "config.toml").write_text('notify = ["echo", "existing"]\n', encoding="utf-8")

            r = subprocess.run(
                [
                    sys.executable, str(SCRIPTS / "partner-bark-setup.py"),
                    "--bark", "https://api.day.app/FakeTestKey1234567890",
                    "--machine", "TestBox",
                    "--profile", "standard",
                    "--test", "--dry-run",
                ],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn('"installed": true', r.stdout)
            self.assertIn("kept_existing_notify", r.stdout)
            self.assertIn('"device_key": "<REDACTED>"', r.stdout)

            cfg_p = home / ".config" / "bark-notify" / "config.json"
            self.assertEqual(stat.S_IMODE(cfg_p.stat().st_mode), 0o600)

            settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
            self.assertIn("keep-me", json.dumps(settings))
            self.assertTrue(list((home / ".claude").glob("settings.json.bak-bark-*")))

            r_start = subprocess.run(
                [sys.executable, str(home / ".local/bin/claude_bark_hook.py")],
                input=json.dumps({"hook_event_name": "SessionStart", "source": "startup", "cwd": "/tmp/proj"}),
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertEqual(r_start.stdout.strip(), "")

            r_perm = subprocess.run(
                [sys.executable, str(home / ".local/bin/claude_bark_hook.py")],
                input=json.dumps({"hook_event_name": "PermissionRequest", "tool_name": "Bash", "message": "Run tests", "cwd": "/tmp/proj"}),
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("[TestBox·需审批] Claude · proj", r_perm.stdout)

            r_codex = subprocess.run(
                [
                    sys.executable, str(home / ".local/bin/codex_bark_notify.py"),
                    json.dumps({"type": "agent-turn-complete", "cwd": "/tmp/app", "last-assistant-message": "All tests passed."}),
                ],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn("[TestBox·完成] Codex · app", r_codex.stdout)

            r_un = subprocess.run(
                [sys.executable, str(SCRIPTS / "partner-bark-setup.py"), "--uninstall", "--remove-config"],
                env=env, capture_output=True, text=True, check=True,
            )
            self.assertIn('"claude_hooks": "removed"', r_un.stdout)
            self.assertFalse((home / ".local/bin/bark_notify.py").exists())
            self.assertFalse(cfg_p.exists())
            settings_after = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
            self.assertIn("keep-me", json.dumps(settings_after))
            self.assertNotIn("claude_bark_hook.py", json.dumps(settings_after))


if __name__ == "__main__":
    unittest.main(verbosity=2)
