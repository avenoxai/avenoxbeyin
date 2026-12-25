#!/usr/bin/env python3
"""Regression tests for malformed hook-done marker types in summary()."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3_hook_done as ledger  # noqa: E402


class HookDoneSummaryTypesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="v3-hook-done-types-")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name).resolve() / "state"
        self.done = self.state / "hook-done"
        self.done.mkdir(parents=True)

    def write_marker(self, name, payload):
        key = hashlib.sha256(name.encode("utf-8")).hexdigest()
        path = self.done / f"{key}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_summary_tolerates_unhashable_and_non_string_fields(self):
        self.write_marker("valid", {"harness": "claude", "event": "SessionStart"})
        self.write_marker("list-harness", {"harness": ["claude"], "event": "Stop"})
        self.write_marker("dict-harness", {"harness": {"name": "claude"}, "event": "Stop"})
        self.write_marker("dict-event", {"harness": "claude", "event": {"name": "Stop"}})
        self.write_marker("int-event", {"harness": "claude", "event": 123})
        self.write_marker("none-event", {"harness": "claude", "event": None})

        report = ledger.summary(self.state, ("claude", "codex"))
        self.assertEqual(report["lifecycle"]["claude"]["status"], "observed_metadata")
        self.assertEqual(report["lifecycle"]["claude"]["events"], ["SessionStart"])
        self.assertEqual(report["lifecycle"]["codex"]["status"], "never_seen")
        self.assertEqual(report["acknowledged_events"], 6)

    def test_summary_skips_non_regular_marker_without_reading(self):
        self.write_marker("valid", {"harness": "claude", "event": "Stop"})
        special = self.write_marker("special", {"harness": "claude", "event": "SessionEnd"})
        real_lstat = Path.lstat
        fake_stat = os.stat_result((stat.S_IFIFO | 0o600, 0, 0, 1, 0, 0, 0, 0, 0, 0))

        def fake_lstat(path, *args, **kwargs):
            if path == special:
                return fake_stat
            return real_lstat(path, *args, **kwargs)

        real_read_text = Path.read_text

        def guard_read(path, *args, **kwargs):
            if path == special:
                raise AssertionError("non-regular marker must not be read")
            return real_read_text(path, *args, **kwargs)

        with patch.object(Path, "lstat", fake_lstat), patch.object(Path, "read_text", guard_read):
            report = ledger.summary(self.state, ("claude",))
        self.assertEqual(report["acknowledged_events"], 1)
        self.assertEqual(report["lifecycle"]["claude"]["events"], ["Stop"])


if __name__ == "__main__":
    unittest.main()
