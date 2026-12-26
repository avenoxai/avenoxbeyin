"""Regression tests: hygiene cap scans must fail closed when index exclusions cannot be verified."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hygiene as hygiene


class HygieneExclusionsFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.secret_dir = self.vault / 'excluded_proj'
        self.secret_dir.mkdir()
        self.note = self.secret_dir / 'gizli_dosya.md'
        self.note.write_text('# Gizli\n' + ('kelime ' * 50), encoding='utf-8')

    def test_cap_scan_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        report = hygiene.cap_scan(self.vault, cap=10, state=self.state)
        self.assertEqual(report.get('status'), 'unavailable')
        self.assertEqual(report.get('reason'), 'index_exclusions_invalid')
        self.assertEqual(report['over'], [])
        self.assertEqual(report['over_count'], 0)
        self.assertNotIn('gizli_dosya.md', str(report))

    def test_cap_scan_fails_closed_on_corrupt_index_root_json(self):
        (self.state / 'index-root.json').write_text('{corrupt', encoding='utf-8')
        report = hygiene.cap_scan(self.vault, cap=10, state=self.state)
        self.assertEqual(report.get('status'), 'unavailable')
        self.assertEqual(report.get('reason'), 'index_exclusions_invalid')
        self.assertEqual(report['over'], [])

    def test_cap_scan_fails_closed_when_exclusions_raises(self):
        with patch('beyin_v3_index.exclusions', side_effect=OSError('unreadable')):
            report = hygiene.cap_scan(self.vault, cap=10, state=self.state)
        self.assertEqual(report.get('status'), 'unavailable')
        self.assertEqual(report.get('reason'), 'index_exclusions_invalid')
        self.assertEqual(report['over'], [])
        self.assertNotIn('gizli_dosya.md', str(report))

    def test_file_over_cap_returns_none_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        self.assertIsNone(hygiene.file_over_cap(self.vault, self.note, cap=10, state=self.state))


if __name__ == '__main__':
    unittest.main()
