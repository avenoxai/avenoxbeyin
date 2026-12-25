"""Regression tests for corrupt controls validation in beyin_v3_selftest."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as runtime
import beyin_v3_selftest as selftest


class SelftestControlsValidationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-selftest-controls-")
        self.vault = Path(self.tmp.name) / "vault"
        self.state = Path(self.tmp.name) / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        (self.vault / "notes").mkdir()
        text = "# Beta\n\nDeployment uses blue-green rollout.\n"
        (self.vault / "notes" / "beta.md").write_text(text, encoding="utf-8")
        self.store.ingest({
            "id": "beta-1",
            "kind": "note",
            "visibility": "internal",
            "text": text,
            "source": "notes/beta.md",
            "updated_at": "2026-12-01T00:00:00Z",
        })
        self.questions_path = self.vault / "knowledge" / "v3" / "selftest.json"
        self.questions_path.parent.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, controls):
        payload = {
            "questions": [{"query": "blue-green rollout", "source": "notes/beta.md"}],
            "controls": controls,
        }
        self.questions_path.write_text(json.dumps(payload), encoding="utf-8")

    def test_non_list_or_non_dict_controls_returns_error(self):
        for bad in ("not-a-list", 42, None, True):
            with self.subTest(controls=bad):
                self._write(bad)
                res = selftest.run_selftest(self.vault, self.state)
                self.assertEqual(res["status"], "error")

    def test_dict_controls_with_non_list_group_returns_error(self):
        self._write({"group": "not-a-list"})
        res = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res["status"], "error")

    def test_control_entries_must_be_non_empty_strings(self):
        for bad in ([123], ["  "], {"group": [""]}, {"group": [None]}):
            with self.subTest(controls=bad):
                self._write(bad)
                res = selftest.run_selftest(self.vault, self.state)
                self.assertEqual(res["status"], "error")

    def test_valid_controls_still_pass(self):
        self._write({"unrelated": ["quantum toaster"]})
        res = selftest.run_selftest(self.vault, self.state)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["controls_total"], 1)
        self.assertEqual(res["controls_passed"], 1)


if __name__ == "__main__":
    unittest.main()
