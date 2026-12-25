"""Tests that beyin_v3_hatirla reads kopyalar.jsonl with a UTF-8 BOM cleanly."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hatirla  # noqa: E402


class HatirlaLogBomTest(unittest.TestCase):
    def test_settle_matches_first_line_with_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            path = beyin_v3_hatirla.log_path(state)
            path.parent.mkdir(parents=True)
            entry = {
                "zaman": "2026-12-25T08:00:00+00:00",
                "eylem": beyin_v3_hatirla.RESERVED,
                "kayit": "rec-1",
                "surum": "abc123",
                "islem": "op1234567890abcd",
            }
            path.write_bytes(("\ufeff" + json.dumps(entry) + "\n").encode("utf-8"))

            beyin_v3_hatirla.settle(state, "op1234567890abcd", beyin_v3_hatirla.COPIED)

            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["eylem"], beyin_v3_hatirla.COPIED)

    def test_kept_expires_old_first_line_with_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            path = beyin_v3_hatirla.log_path(state)
            path.parent.mkdir(parents=True)
            now = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
            old = now - timedelta(days=beyin_v3_hatirla.LOG_DAYS + 5)
            old_entry = {
                "zaman": old.isoformat(timespec="seconds"),
                "eylem": beyin_v3_hatirla.COPIED,
                "kayit": "rec-old",
                "surum": "oldhash",
                "islem": "op00000000000001",
            }
            path.write_bytes(("\ufeff" + json.dumps(old_entry) + "\n").encode("utf-8"))

            beyin_v3_hatirla.reserve(state, {"id": "rec-new", "surum": "newhash"}, now=now)

            lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["kayit"], "rec-new")


if __name__ == "__main__":
    unittest.main()
