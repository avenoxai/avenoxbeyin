"""Tests for day-first inline dates and write_journey() contract in beyin_v3_journey."""
from datetime import date
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
_TEMPLATE_SCRIPTS = str(ROOT / 'template/.claude/scripts')
if _TEMPLATE_SCRIPTS not in sys.path:
    sys.path.insert(0, _TEMPLATE_SCRIPTS)

import beyin_v3_journey as journey


class JourneyDmyWriteContractTest(unittest.TestCase):
    def test_extract_inline_dates_accepts_all_day_first_separators(self):
        expected = [date(2026, 12, 25)]
        for text in ('25.12.2026', '25/12/2026', '25-12-2026', '## Not 25/12/2026', '## Gunluk 25-12-2026'):
            with self.subTest(text=text):
                self.assertEqual(journey._extract_inline_dates(text), expected)

    def test_extract_inline_dates_rejects_mixed_separators_and_digit_runs(self):
        for text in ('25/12-2026', '25.12/2026', '925/12/2026', '25-12-20260', '32/12/2026'):
            with self.subTest(text=text):
                self.assertEqual(journey._extract_inline_dates(text), [])

    def test_write_journey_without_opened_threads_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            state = Path(tmp) / 'state'
            vault.mkdir()
            state.mkdir()
            result = {
                'months': [],
                'totals': {
                    'months': 0,
                    'notes': 0,
                    'knowledge_notes': 0,
                    'completed_tasks': 0,
                    'closed_threads': 0,
                    'journal_entries': 0,
                    'receipts': 0,
                    'total': 0,
                },
                'omitted': {
                    'undated': {'total': 0},
                    'missing_receipt_sources': 0,
                },
            }
            written = journey.write_journey(vault, state, result)
            self.assertEqual(written['status'], 'ok')
            self.assertTrue((vault / 'knowledge' / 'v3' / 'journey.md').is_file())


if __name__ == '__main__':
    unittest.main()
