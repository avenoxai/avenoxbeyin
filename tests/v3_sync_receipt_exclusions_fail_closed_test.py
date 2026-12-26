"""Regression tests: SyncEngine._protect_receipt_refs must fail closed on invalid index exclusions."""

from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_projections as projections
import beyin_v3_sync as sync_mod


def _make_engine(vault: Path, state: Path):
    engine = sync_mod.SyncEngine.__new__(sync_mod.SyncEngine)
    engine.root = vault
    engine.state = state
    engine.store = SimpleNamespace(_validate=lambda rec: rec)
    return engine


class SyncReceiptExclusionsFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.folder = self.vault / 'excluded_proj'
        self.folder.mkdir()
        self.note = self.folder / 'gizli.md'
        self.note.write_text(
            '---\n{"id": "note-1", "kind": "note", "visibility": "internal", "title": "Gizli"}\n---\nbody\n',
            encoding='utf-8',
        )
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.engine = _make_engine(self.vault, self.state)
        self.event = {
            'event_id': 'evt-1',
            'summary': 'done',
            'refs': ['excluded_proj/gizli.md'],
        }

    def test_protect_receipt_refs_marks_private_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        marked = []
        with patch.object(projections, 'private_ref_marker', side_effect=lambda *a: marked.append(a) or True):
            self.engine._protect_receipt_refs(self.db, self.event)
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0][2], 0)
        self.assertEqual(marked[0][3], '-')

    def test_protect_receipt_refs_marks_private_on_corrupt_index_root_json(self):
        (self.state / 'index-root.json').write_text('{corrupt', encoding='utf-8')
        marked = []
        with patch.object(projections, 'private_ref_marker', side_effect=lambda *a: marked.append(a) or True):
            self.engine._protect_receipt_refs(self.db, self.event)
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0][2], 0)
        self.assertEqual(marked[0][3], '-')

    def test_protect_receipt_refs_marks_private_when_exclusions_raises(self):
        marked = []
        with patch.object(sync_mod, 'index_exclusions', side_effect=OSError('unreadable')), \
             patch.object(projections, 'private_ref_marker', side_effect=lambda *a: marked.append(a) or True):
            self.engine._protect_receipt_refs(self.db, self.event)
        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0][2], 0)
        self.assertEqual(marked[0][3], '-')


if __name__ == '__main__':
    unittest.main()
