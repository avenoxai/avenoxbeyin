import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_learning as learning


class LearningBomTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-learn-bom-"))
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.ledger = self.state / learning.LEARNING_STATE_FILE
        self.row = {
            "id": "cand1234567890ab",
            "created_at": "2026-12-25T07:00:00+00:00",
            "session": "sess1",
            "candidate": "UTF-8 BOM ile kaydedilen aday kaybolmamalı",
            "source": "",
            "scope": "global",
            "status": "candidate",
        }

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_bom_ledger(self, row=None):
        data = row if row is not None else self.row
        self.ledger.write_bytes(
            b"\xef\xbb\xbf" + (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
        )

    def test_list_and_summary_keep_first_row_with_utf8_bom(self):
        self._write_bom_ledger()
        items = learning.list_candidates(self.state, strict=True)
        self.assertEqual([item["id"] for item in items], [self.row["id"]])
        self.assertEqual(learning.has_candidates(self.state, session="sess1"), True)
        count, oldest = learning.open_candidates_summary(self.state)
        self.assertEqual(count, 1)
        self.assertEqual(oldest, "2026-12-25")

    def test_deduplicate_append_sees_first_row_with_utf8_bom(self):
        self._write_bom_ledger()
        result = learning._atomic_append(self.ledger, dict(self.row), deduplicate=True)
        self.assertTrue(result.get("idempotent"))
        self.assertEqual(len(learning.list_candidates(self.state, strict=True)), 1)

    def test_resolve_candidates_updates_first_row_with_utf8_bom(self):
        self._write_bom_ledger()
        count = learning.resolve_candidates(
            self.state, session="sess1", target_status="distilled", strict=True
        )
        self.assertEqual(count, 1)
        self.assertEqual(learning.list_candidates(self.state, status="candidate", strict=True), [])
        resolved = learning.list_candidates(self.state, status="distilled", strict=True)
        self.assertEqual([item["id"] for item in resolved], [self.row["id"]])


if __name__ == "__main__":
    unittest.main()
