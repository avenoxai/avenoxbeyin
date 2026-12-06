#!/usr/bin/env python3
"""A user term dictionary (knowledge/Sozluk.md) expands non-strict queries; no file, no change (#1353)."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('v3_term_dictionary_evaluator', ROOT / 'scripts/evaluate_v3.py')
evaluator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluator)

NOTE = 'Kimlik dogrulama akisi: oturum acma token ile yapilir.'
DIRECT = 'Auth notes: the auth service rotates keys monthly.'
FILLER = 'Grocery list for the weekend: apples, bread, olive oil.'
DICTIONARY = '# Sozluk\n\n- auth = kimlik dogrulama = login\n- KDV = katma deger vergisi\n'


class TermDictionaryTest(unittest.TestCase):
    def setUp(self):
        self.module = evaluator.load_runtime()
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-term-dictionary-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = self.module.MemoryStore(root / 'runtime', self.vault)
        self.addCleanup(lambda: evaluator.close_store(self.store))
        self.ingest('note', NOTE, 'knowledge/kimlik.md')
        self.ingest('direct', DIRECT, 'knowledge/auth.md')
        self.ingest('filler', FILLER, 'notes/grocery.md')

    def ingest(self, id, text, source, visibility='internal'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': visibility,
                           'text': text, 'facts': {}, 'source': source, 'updated_at': '2026-09-01T10:00:00Z'})

    def ids(self, query, **kwargs):
        return [r['id'] for r in self.store._retrieve(query, candidate_only=True, **kwargs)]

    def test_without_dictionary_the_synonym_is_not_found(self):
        self.assertNotIn('note', self.ids('login'))

    def test_dictionary_line_adds_the_other_terms_as_candidates(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        self.assertIn('note', self.ids('login'))

    def test_original_term_keeps_ranking_priority(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        ids = self.ids('auth')
        self.assertLess(ids.index('direct'), ids.index('note'))

    def test_unrelated_query_is_unchanged_by_the_dictionary(self):
        before = self.ids('grocery bread')
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        self.assertEqual(self.ids('grocery bread'), before)

    def test_expansion_is_capped_per_term(self):
        words = [f'syn{i}' for i in range(12)]
        self.ingest('dict', '- root = ' + ' = '.join(words) + '\n', 'knowledge/Sozluk.md')
        for i, word in enumerate(words):
            self.ingest(f'w{i}', f'Note about {word} only.', f'notes/w{i}.md')
        found = {rid for rid in self.ids('root', limit=32) if rid.startswith('w')}
        self.assertEqual(found, {f'w{i}' for i in range(self.module.TERM_DICTIONARY_CAP)})

    def test_private_dictionary_is_not_used_for_internal_queries(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md', visibility='private')
        self.assertNotIn('note', self.ids('login'))

    def test_strict_hook_path_never_expands(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        self.assertNotIn('note', self.ids('login', strict=True))


if __name__ == '__main__':
    unittest.main()
