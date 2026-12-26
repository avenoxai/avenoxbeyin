"""Regression tests for single-string aliases across MemoryStore and passage search."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3
import beyin_v3_passage
from beyin_v3 import MemoryStore


class AliasesStrContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.note = self.vault / 'notes' / 'mehmet.md'
        self.note.parent.mkdir(parents=True)
        self.note.write_text('---\naliases: Zekeriya\n---\nProje lideri notu.\n', encoding='utf-8')
        self.store = MemoryStore(self.state, self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def _insert_legacy_str_alias(self, alias='Zekeriya'):
        rec = {
            'id': 'legacy-1',
            'revision': 1,
            'source': 'notes/mehmet.md',
            'title': 'Mehmet Yilmaz',
            'aliases': alias,
            'facts': {},
            'kind': 'note',
            'visibility': 'internal',
            'trust': 'trusted',
            'updated_at': '2026-12-20',
            'text': 'Proje lideri notu.',
        }
        # Simulate a pre-v3.38.0 row stored directly in SQLite before sync normalized aliases.
        import hashlib
        rec['source_sha256'] = hashlib.sha256(self.note.read_bytes()).hexdigest()
        with self.store._connect() as db:
            db.execute(
                'INSERT OR REPLACE INTO records (id, payload) VALUES (?, ?)',
                (rec['id'], json.dumps(rec, ensure_ascii=False)),
            )
        return rec

    def test_name_candidates_accepts_single_string_alias(self):
        rec = {'source': 'notes/mehmet.md', 'title': 'Mehmet Yilmaz', 'aliases': 'Zekeriya'}
        self.assertIn('Zekeriya', beyin_v3._name_candidates(rec))

    def test_passage_meta_indexes_single_string_alias(self):
        rec = {'source': 'notes/mehmet.md', 'title': 'Mehmet Yilmaz', 'aliases': 'Zekeriya', 'text': 'Proje notu.'}
        self.assertTrue(beyin_v3_passage._passage_tokens('Zekeriya') <= beyin_v3_passage._meta(rec))

    def test_validate_normalizes_single_string_alias_to_list(self):
        validated = self.store._validate({
            'id': 'n1',
            'source': 'notes/mehmet.md',
            'title': 'Mehmet Yilmaz',
            'aliases': 'Zekeriya',
            'text': 'Proje lideri notu.',
        })
        self.assertEqual(validated['aliases'], ['Zekeriya'])

    def test_retrieve_finds_legacy_indexed_record_with_string_alias(self):
        self._insert_legacy_str_alias('Zekeriya')
        res = self.store.retrieve('Zekeriya', audience='internal', limit=5)
        ids = [r['id'] for r in res['records']]
        self.assertIn('legacy-1', ids)

    def test_passage_context_finds_legacy_indexed_record_with_string_alias(self):
        self._insert_legacy_str_alias('Zekeriya')
        res = beyin_v3_passage.context_for(self.store, 'claude', 'Zekeriya', audience='internal', limit=5)
        ids = [r['id'] for r in res['records']]
        self.assertIn('legacy-1', ids)

    def test_blank_person_form_still_ignores_empty_string_alias(self):
        rec = {'source': MemoryStore.PERSON_TEMPLATE, 'title': '', 'aliases': '   ', 'text': '', 'facts': {}}
        self.assertTrue(beyin_v3.blank_person_form(rec))
        validated = self.store._validate({
            'id': 'n2',
            'source': 'notes/mehmet.md',
            'title': 'Mehmet Yilmaz',
            'aliases': '   ',
            'text': 'Proje lideri notu.',
        })
        self.assertEqual(validated['aliases'], [])


if __name__ == '__main__':
    unittest.main()
