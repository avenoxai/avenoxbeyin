"""Tests for _parse_timestamp() separator consistency and digit boundaries."""
from datetime import datetime
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE_SCRIPTS = str(ROOT / 'template/.claude/scripts')
if _TEMPLATE_SCRIPTS not in sys.path:
    sys.path.insert(0, _TEMPLATE_SCRIPTS)

import beyin_v3_triage as triage


class TriageParseTimestampContractTest(unittest.TestCase):
    def test_valid_consistent_formats_still_parse(self):
        expected = datetime(2026, 10, 12).timestamp()
        for value in ('12.10.2026', '12/10/2026', '12-10-2026', '2026/10/12', '2026-10-12'):
            with self.subTest(value=value):
                self.assertEqual(triage._parse_timestamp(value), expected)

    def test_mixed_or_space_separators_are_rejected(self):
        for value in ('12-10/2026', '12.10-2026', '12/10.2026', '12 10 2026', '12 10.2026'):
            with self.subTest(value=value):
                self.assertIsNone(triage._parse_timestamp(value))

    def test_digit_runs_are_not_truncated(self):
        for value in ('12.10.20269', '9912.10.2026', '12026/10/12', '2026/10/129', '12/10/20260'):
            with self.subTest(value=value):
                self.assertIsNone(triage._parse_timestamp(value))


if __name__ == '__main__':
    unittest.main()
