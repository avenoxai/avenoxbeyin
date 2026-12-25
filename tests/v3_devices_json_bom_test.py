import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_devices as dev


class DevicesJsonBomTest(unittest.TestCase):
    def test_read_last_sync_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            state.mkdir()
            payload = {
                "status": "synced",
                "at": "2026-12-25T07:00:00+00:00",
                "conflicts_count": 0,
                "pushed": True,
                "rebased": False,
            }
            (state / dev.LAST_SYNC_FILE).write_bytes(
                b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8")
            )
            got = dev._read_last_sync(state)
            self.assertIsNotNone(got)
            self.assertEqual(got["status"], "synced")
            self.assertTrue(got["pushed"])

    def test_obsidian_core_plugins_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            (vault / ".obsidian").mkdir(parents=True)
            (vault / ".obsidian" / "core-plugins.json").write_bytes(
                b"\xef\xbb\xbf" + json.dumps({"sync": True}).encode("utf-8")
            )
            got = dev._obsidian(vault)
            self.assertTrue(got["vault"])
            self.assertTrue(got["sync_plugin"])


if __name__ == "__main__":
    unittest.main()
