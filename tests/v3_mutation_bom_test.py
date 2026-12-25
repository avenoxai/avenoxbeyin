import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_mutation as mutation


class MutationBomTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-mut-bom-"))
        self.state = self.tmp / "state"
        self.state.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_device_json_with_utf8_bom_preserves_machine_id(self):
        device_id = "a" * 32
        (self.state / mutation.DEVICE_FILE).write_bytes(
            b"\xef\xbb\xbf" + json.dumps({"schema": 1, "device": device_id}).encode("utf-8")
        )
        self.assertEqual(mutation.get_machine_id(self.state, create=False), device_id)
        self.assertEqual(mutation.get_machine_id(self.state, create=True), device_id)

    def test_presence_and_queue_read_the_same_bom_identity(self):
        import beyin_v3_parallel as parallel
        device_id = "b" * 32
        (self.state / mutation.PRESENCE_DEVICE_FILE).write_bytes(
            b"\xef\xbb\xbf" + json.dumps({"schema": 1, "device": device_id}).encode("utf-8")
        )
        self.assertEqual(parallel._state_key(self.state), device_id)
        self.assertEqual(mutation.get_machine_id(self.state, create=False), device_id)

    def test_queue_jsonl_with_utf8_bom_lists_and_reports_status(self):
        row = {
            "schema": 1,
            "mutation_id": "m1234567",
            "action": "note_create",
            "source": "notes/bom.md",
            "payload": {"text": "Türkçe içerik"},
            "status": "pending",
        }
        (self.state / mutation.MUTATION_QUEUE_FILE).write_bytes(
            b"\xef\xbb\xbf" + (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        )
        items = mutation.list_mutations(self.state)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["mutation_id"], "m1234567")
        self.assertEqual(items[0]["payload"]["text"], "Türkçe içerik")
        self.assertEqual(mutation.status(self.state)["pending_count"], 1)

    def test_tombstones_json_with_utf8_bom_reads_cleanly(self):
        entry = {
            "mutation_id": "t1234567",
            "action": "note_create",
            "source": "notes/eski.md",
            "status": "applied",
            "payload_sha256": "0" * 64,
        }
        (self.state / mutation.TOMBSTONE_FILE).write_bytes(
            b"\xef\xbb\xbf" + json.dumps([entry]).encode("utf-8")
        )
        tombstones = mutation._read_tombstones(self.state)
        self.assertEqual(len(tombstones), 1)
        self.assertEqual(tombstones[0]["mutation_id"], "t1234567")
        self.assertNotEqual(mutation.status(self.state)["status"], "invalid")


if __name__ == "__main__":
    unittest.main()
