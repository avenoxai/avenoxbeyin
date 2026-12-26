"""Regression tests: checkpoint _withheld_refs must fail closed on invalid index exclusions."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_checkpoint as checkpoint


class CheckpointExclusionsFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.secret_dir = self.vault / 'excluded_proj'
        self.secret_dir.mkdir()
        self.note = self.secret_dir / 'gizli.md'
        self.note.write_text('# Public-looking note in excluded folder\nhello\n', encoding='utf-8')
        self.refs = ['excluded_proj/gizli.md']

    def test_withheld_refs_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        self.assertEqual(checkpoint._withheld_refs(self.vault, self.state, self.refs), self.refs)

    def test_withheld_refs_fails_closed_on_corrupt_index_root_json(self):
        (self.state / 'index-root.json').write_text('{corrupt', encoding='utf-8')
        self.assertEqual(checkpoint._withheld_refs(self.vault, self.state, self.refs), self.refs)

    def test_withheld_refs_fails_closed_when_exclusions_raises(self):
        with patch('beyin_v3_index.exclusions', side_effect=OSError('unreadable')):
            self.assertEqual(checkpoint._withheld_refs(self.vault, self.state, self.refs), self.refs)

    def test_withheld_refs_allows_normal_note_when_exclusions_valid(self):
        (self.state / 'index.json').write_text('{"excluded_dirs": ["other"]}', encoding='utf-8')
        self.assertEqual(checkpoint._withheld_refs(self.vault, self.state, self.refs), [])


if __name__ == '__main__':
    unittest.main()
