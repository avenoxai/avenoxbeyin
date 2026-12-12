#!/usr/bin/env python3
"""The term dictionary (knowledge/Sozluk.md) costs bounded work and never moves a direct match's snippet.

A line that repeats one word thousands of times inside the 64 KiB read must not make the explicit
`context` search quadratic, and a synonym must not pull the `--list` excerpt of a note that
matched the typed word away from that word.
"""
import importlib.util
from pathlib import Path
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('v3_term_dictionary_bounds_evaluator', ROOT / 'scripts/evaluate_v3.py')
evaluator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluator)

# Generous for a loaded CI runner; the unbounded expansion took tens of seconds on these lines.
TIME_LIMIT = 5.0


class TermDictionaryBoundsTest(unittest.TestCase):
    def setUp(self):
        self.module = evaluator.load_runtime()
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-term-dictionary-bounds-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = self.module.MemoryStore(root / 'runtime', self.vault)
        self.addCleanup(lambda: evaluator.close_store(self.store))

    def ingest(self, id, text, source, **extra):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                           'text': text, 'facts': {}, 'source': source, 'project': 'p',
                           'updated_at': '2026-09-01T10:00:00Z', **extra})

    def parse(self, text):
        return self.module._term_dictionary([{'id': 'dict', 'source': 'knowledge/Sozluk.md',
                                              'text': text, 'status': 'active'}])

    def timed_search(self, query, dictionary):
        self.ingest('note', 'PR 1357 merged after review.', 'notes/pr.md')
        self.ingest('dict', dictionary, 'knowledge/Sozluk.md')
        self.assertLessEqual(len(dictionary.encode('utf-8')), self.module.TERM_DICTIONARY_MAX_BYTES)
        started = time.perf_counter()
        ids = [r['id'] for r in self.store._retrieve(query, explicit=True, term_dictionary=True,
                                                    candidate_only=True)]
        elapsed = time.perf_counter() - started
        self.assertIn('note', ids)
        self.assertLess(elapsed, TIME_LIMIT, f'dictionary expansion took {elapsed:.1f}s')

    def test_one_line_repeating_the_query_word_is_not_quadratic(self):
        count = (self.module.TERM_DICTIONARY_MAX_BYTES - 4) // 3
        self.timed_search('pr 1357', '- ' + '='.join(['pr'] * count) + '\n')

    def test_one_line_repeating_a_digit_is_not_quadratic(self):
        count = (self.module.TERM_DICTIONARY_MAX_BYTES - 4) // 2
        self.timed_search('pr 3', '- ' + '='.join(['3'] * count) + '\n')

    def test_one_line_of_distinct_query_word_pairs_is_bounded(self):
        # Many different parts that all match a long query: no per-line pair walk without limit.
        words = [f'w{i}' for i in range(60)]
        parts, size = [], 4
        for i, left in enumerate(words):
            for right in words[i + 1:]:
                part = f'{left} {right}'
                if size + len(part) + 1 > self.module.TERM_DICTIONARY_MAX_BYTES:
                    break
                parts.append(part)
                size += len(part) + 1
        self.timed_search('pr 1357 ' + ' '.join(words), '- ' + '='.join(parts) + '\n')

    def test_repeated_parts_do_not_change_the_expansion(self):
        stem = self.module._stem
        once = self.parse('- auth = kimlik dogrulama = login\n')
        repeated = self.parse('- auth = ' + ' = '.join(['kimlik dogrulama', 'login', 'auth'] * 500) + '\n')
        self.assertEqual(repeated, once)
        self.assertEqual(self.module._dictionary_expansion(repeated, {stem('auth')}),
                         self.module._dictionary_expansion(once, {stem('auth')}))

    def test_caps_still_hold_across_lines(self):
        a = [f'aaa{i}' for i in range(6)]
        b = [f'bbb{i}' for i in range(6)]
        parsed = self.parse('- root = ' + ' = '.join(a) + '\n- root = ' + ' = '.join(b) + '\n')
        expanded = self.module._dictionary_expansion(parsed, {self.module._stem('root')})
        stems = [self.module._stem(word) for word in a + b]
        self.assertEqual(expanded, set(stems[:self.module.TERM_DICTIONARY_CAP]))

    def list_text(self, query, rid):
        records = self.store._retrieve(query, explicit=True, term_dictionary=True, limit=32,
                                       list_mode=True)['records']
        found = [r for r in records if r['id'] == rid]
        self.assertTrue(found, f'{rid} missing from the list')
        return found[0]['text']

    def test_direct_match_snippet_keeps_the_typed_word(self):
        body = ('alpha beta gamma delta ' * 3 + 'filler text here. ' * 80
                + 'The deploy password rotates on Friday.\n')
        self.ingest('ops', body, 'knowledge/ops.md')
        before = self.list_text('password', 'ops')
        self.assertIn('password', before)
        self.ingest('dict', '- password = alpha beta gamma delta\n', 'knowledge/Sozluk.md')
        self.assertEqual(self.list_text('password', 'ops'), before)

    def test_synonym_only_snippet_still_centers_on_the_synonym(self):
        self.ingest('direct', 'Auth notes: the auth service rotates keys monthly.', 'knowledge/auth.md')
        body = 'filler text here. ' * 40 + 'Kimlik dogrulama akisi token ile yapilir. ' + 'more filler. ' * 40
        self.ingest('synonym', body, 'knowledge/kimlik.md')
        self.ingest('dict', '- auth = kimlik dogrulama = login\n', 'knowledge/Sozluk.md')
        self.assertIn('Kimlik dogrulama', self.list_text('auth', 'synonym'))
        self.assertIn('auth', self.list_text('auth', 'direct'))


if __name__ == '__main__':
    unittest.main()
