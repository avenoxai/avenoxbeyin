"""Regression tests for UTF-8 BOM handling in beyin_v3_context_fill.load_session_state."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_context_fill as cf


class ContextFillStateBomTest(unittest.TestCase):
    def test_load_session_state_reads_utf8_bom_without_dropping_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            folder = state_dir / cf.CONTEXT_FILL_DIR
            folder.mkdir(parents=True)
            digest = cf._session_digest("session-kasa-Sule")
            payload = {
                "tokens": 165000,
                "last_reminded_at": 1700000000.0,
                "last_reminded_tokens": 160000,
                "reminders_sent": 2,
                "checkpoint_step": 42,
            }
            (folder / f"{digest}.json").write_text(json.dumps(payload), encoding="utf-8-sig")

            loaded = cf.load_session_state(state_dir, digest)

        self.assertEqual(loaded["reminders_sent"], 2)
        self.assertEqual(loaded["last_reminded_tokens"], 160000)
        self.assertEqual(loaded["tokens"], 165000)
        self.assertEqual(loaded["checkpoint_step"], 42)


if __name__ == "__main__":
    unittest.main()
