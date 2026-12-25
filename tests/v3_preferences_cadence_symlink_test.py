import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_preferences as preferences  # noqa: E402


class PreferencesCadenceSymlinkTest(unittest.TestCase):
    def test_check_due_refuses_symlink_cadence_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            cadence = state / "check-cadence.sqlite3"
            settings = {"auto_sync": True, "interval_minutes": 15}
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj):
                if path_obj == cadence:
                    return True
                return real_is_symlink(path_obj)

            skip_reason = []
            with mock.patch.object(Path, "is_symlink", fake_is_symlink), \
                    mock.patch.object(preferences.sqlite3, "connect", side_effect=AssertionError("sqlite3.connect called on symlink")):
                due = preferences.claim_check(
                    state,
                    settings,
                    "Stop",
                    now=1000.0,
                    skip_reason=skip_reason,
                )

            self.assertFalse(due)
            self.assertEqual(skip_reason, [preferences.SKIP_REFUSED])
            self.assertFalse(cadence.exists())

    def test_check_due_runs_for_regular_cadence_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            settings = {"auto_sync": True, "interval_minutes": 15}
            skip_reason = []
            due = preferences.claim_check(
                state,
                settings,
                "Stop",
                now=1000.0,
                skip_reason=skip_reason,
            )
            self.assertTrue(due)
            self.assertEqual(skip_reason, [])
            self.assertTrue((state / "check-cadence.sqlite3").is_file())


if __name__ == "__main__":
    unittest.main()
