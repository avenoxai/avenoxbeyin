"""Hermes platform symlink guard and case-normalized matching tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hermes as hermes


class HermesPlatformsGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _settings_path(self):
        return self.state / hermes.SETTINGS_FILE

    def test_save_platforms_refuses_symlink(self):
        target = self.root / "outside.json"
        target_raw = json.dumps({"schema": 1, "attended": ["slack"], "unattended": []})
        target.write_text(target_raw, encoding="utf-8")
        link = self._settings_path()
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable in this environment")
        with self.assertRaises(ValueError):
            hermes.save_platforms(self.state, attended=["telegram"])
        self.assertTrue(link.is_symlink())
        self.assertEqual(target.read_text(encoding="utf-8"), target_raw)

    def test_save_platforms_allows_recovery_from_invalid_regular_file(self):
        path = self._settings_path()
        path.write_text("{corrupt", encoding="utf-8")
        result = hermes.save_platforms(self.state, attended=["slack"])
        self.assertEqual(result["attended"], ["slack"])
        loaded, valid = hermes.read_platforms(self.state)
        self.assertTrue(valid)
        self.assertEqual(loaded["attended"], ["slack"])

    def test_save_platforms_reset_still_clears_corrupt_file(self):
        path = self._settings_path()
        path.write_text("{corrupt", encoding="utf-8")
        result = hermes.save_platforms(self.state, reset=True)
        self.assertFalse(path.exists())
        self.assertEqual(result["attended"], [])
        self.assertEqual(result["unattended"], [])

    def test_make_hooks_normalizes_platform_case_and_whitespace(self):
        hermes.save_platforms(self.state, attended=["Custom-Bot"])
        calls = []

        def fake_run_hook(vault, state, payload, python=None, timeout=None):
            calls.append(dict(payload))
            return "ctx"

        hooks = hermes.make_hooks(self.vault, self.state)
        with mock.patch.object(hermes, "run_hook", side_effect=fake_run_hook):
            reply = hooks["pre_llm_call"](
                session_id="sess-mixed",
                turn_id="1",
                user_message="hello",
                is_first_turn=True,
                platform="  Custom-Bot  ",
            )
            hooks["on_session_finalize"](session_id="sess-mixed", platform="gateway")

        self.assertEqual(reply, {"context": "ctx"})
        events = [c["hook_event_name"] for c in calls]
        self.assertEqual(events, ["SessionStart", "SessionEnd"])

    def test_make_hooks_unattended_reminder_matches_normalized_platform(self):
        calls = []

        def fake_run_hook(vault, state, payload, python=None, timeout=None):
            calls.append(dict(payload))
            return ""

        hooks = hermes.make_hooks(self.vault, self.state)
        with mock.patch.object(hermes, "run_hook", side_effect=fake_run_hook):
            last_reply = None
            for turn in range(1, hermes.REMINDER_EVERY + 1):
                last_reply = hooks["pre_llm_call"](
                    session_id="sess-tg-upper",
                    turn_id=str(turn),
                    user_message="ping",
                    is_first_turn=(turn == 1),
                    platform="Telegram",
                )
            hooks["on_session_finalize"](session_id="sess-tg-upper", platform="gateway")

        # Telegram is unattended by default: no reminder and no SessionEnd checkpoint.
        self.assertIsNone(last_reply)
        self.assertEqual(len(calls), hermes.REMINDER_EVERY)
        self.assertNotIn("SessionEnd", [c["hook_event_name"] for c in calls])


if __name__ == "__main__":
    unittest.main()
