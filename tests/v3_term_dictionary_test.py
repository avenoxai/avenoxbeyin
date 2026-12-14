#!/usr/bin/env python3
"""A user term dictionary (knowledge/Sozluk.md) expands only the explicit local `context` search (#1353).

Hooks, Jev, candidates() and plain retrieve() never read it; no file, no change.
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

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
        self.root = root
        self.store = self.module.MemoryStore(root / 'runtime', self.vault)
        self.addCleanup(lambda: evaluator.close_store(self.store))
        self.ingest('note', NOTE, 'knowledge/kimlik.md')
        self.ingest('direct', DIRECT, 'knowledge/auth.md')
        self.ingest('filler', FILLER, 'notes/grocery.md')

    def ingest(self, id, text, source, visibility='internal', **extra):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': visibility,
                           'text': text, 'facts': {}, 'source': source, 'project': 'p',
                           'updated_at': '2026-09-01T10:00:00Z', **extra})

    def ids(self, query, **kwargs):
        kwargs = {'explicit': True, 'term_dictionary': True, **kwargs}
        return [r['id'] for r in self.store._retrieve(query, candidate_only=True, **kwargs)]

    def plain_ids(self, query, **kwargs):
        # The same search as a hook, Jev or any other caller makes it: no opt-in.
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
        with self.assertRaises(ValueError):
            self.ids('login', strict=True)
        self.assertNotIn('note', self.plain_ids('login', strict=True))

    def test_cap_is_shared_across_lines_of_one_term(self):
        a = [f'aaa{i}' for i in range(6)]
        b = [f'bbb{i}' for i in range(6)]
        self.ingest('dict', '- root = ' + ' = '.join(a) + '\n- root = ' + ' = '.join(b) + '\n', 'knowledge/Sozluk.md')
        for i, word in enumerate(a + b):
            self.ingest(f'w{i}', f'Note about {word} only.', f'notes/w{i}.md')
        found = {rid for rid in self.ids('root', limit=32) if rid.startswith('w')}
        self.assertEqual(found, {f'w{i}' for i in range(self.module.TERM_DICTIONARY_CAP)})

    def test_total_cap_bounds_the_whole_query(self):
        lines = ''.join(f'- key{i} = ' + ' = '.join(f'k{i}x{j}' for j in range(8)) + '\n' for i in range(4))
        self.ingest('dict', lines, 'knowledge/Sozluk.md')
        expanded = self.module._dictionary_expansion(self.module._term_dictionary(
            [{'id': 'dict', 'source': 'knowledge/Sozluk.md', 'text': lines, 'status': 'active'}]),
            {self.module._stem(f'key{i}') for i in range(4)})
        self.assertEqual(len(expanded), self.module.TERM_DICTIONARY_TOTAL_CAP)

    def test_dictionary_read_is_bounded(self):
        filler = '- zzz = qqq\n' * (self.module.TERM_DICTIONARY_MAX_LINES + 5)
        self.ingest('dict', filler + '- login = late\n', 'knowledge/Sozluk.md')
        parsed = self.module._term_dictionary([{'id': 'dict', 'source': 'knowledge/Sozluk.md',
                                                'text': filler + '- login = late\n', 'status': 'active'}])
        self.assertEqual(len(parsed), self.module.TERM_DICTIONARY_MAX_LINES)

    def test_archived_dictionary_is_ignored(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md', status='archived')
        self.assertNotIn('note', self.ids('login'))

    def test_superseded_dictionary_is_ignored(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        self.ingest('newer', 'Replacement terms.', 'knowledge/Sozluk-2.md', supersedes=['knowledge/Sozluk.md'])
        self.assertIn('dict', self.store._superseded_ids())
        self.assertNotIn('note', self.ids('login'))

    def test_direct_results_keep_their_exact_order(self):
        self.ingest('d2', 'Auth auth auth tokens and auth gateway auth.', 'notes/auth2.md')
        self.ingest('d3', 'Short auth line.', 'notes/auth3.md')
        before = self.ids('auth', limit=32)
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        after = self.ids('auth', limit=32)
        self.assertEqual([i for i in after if i in before], [i for i in before])
        self.assertIn('note', after)
        self.assertLess(max(after.index(i) for i in before if i in after), after.index('note'))

    def test_synonym_candidates_only_fill_remaining_slots(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        direct = self.plain_ids('auth', limit=32)
        self.assertEqual(self.ids('auth', limit=len(direct)), direct)

    def test_list_mode_puts_every_direct_match_before_synonyms(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        ranked = self.store._retrieve('auth', explicit=True, term_dictionary=True, limit=32, list_mode=True)['records']
        direct = set(self.plain_ids('auth', limit=32))
        flags = [r['id'] in direct for r in ranked]
        self.assertIn(False, flags)
        self.assertEqual(flags, sorted(flags, reverse=True))
        scores = [r['score'] for r in ranked]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_also_query_is_not_expanded(self):
        # Two interleaved rankings would place synonym-only notes between the direct ones.
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        def records(**extra):
            return [r['id'] for r in self.store._retrieve('login', also='weekend', explicit=True, limit=32, **extra)['records']]
        self.assertEqual(records(term_dictionary=True), records())

    def test_other_callers_never_see_the_dictionary(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        self.assertNotIn('note', self.plain_ids('login'))
        self.assertNotIn('note', self.plain_ids('login', explicit=True))
        self.assertNotIn('note', [r['id'] for r in self.store.candidates('login', project='p')])
        self.assertNotIn('note', [r['id'] for r in self.store.retrieve('login', project='p')['records']])
        self.assertNotIn('note', [r['id'] for r in self.store.context_for('claude', 'login', project='p', strict=True)['records']])

    def test_hook_and_jev_results_are_identical_with_and_without_dictionary(self):
        from beyin_v3_jev import advise_context
        queries = ('login', 'auth', 'kimlik')

        def snapshot():
            out = {}
            for query in queries:
                out[query] = (
                    [r['id'] for r in self.store.candidates(query, project='p', limit=32)],
                    [r['id'] for r in self.store.candidates(query, project='p', strict=True, limit=32)],
                    [r['id'] for r in self.store.context_for('claude', query, project='p', strict=True)['records']],
                    [r['id'] for r in advise_context(self.store, query, project='p')['records']])
            return out
        before = snapshot()
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        after = snapshot()
        for query in queries:
            self.assertEqual([i for i in after[query][0] if i != 'dict'], [i for i in before[query][0] if i != 'dict'])
            # The dictionary is an ordinary note: it may match its own words, but adds no synonym.
            for got, want in zip(after[query][1:], before[query][1:]):
                self.assertEqual([i for i in got if i != 'dict'], want, query)

    def test_bom_does_not_hide_the_first_line(self):
        # Windows editors save Markdown with a UTF-8 BOM; sync keeps it at the start of the text.
        self.ingest('dict', '\ufeff- auth = kimlik dogrulama = login\n', 'knowledge/Sozluk.md')
        self.assertIn('note', self.ids('login'))

    def test_byte_limit_never_turns_a_cut_word_into_a_term(self):
        line = '- ' + 'x' * 200 + ' = ' + 'y' * 200 + '\n'
        filler = line * 161
        text = filler + '- login = ' + 'a' * 153 + ' = groceries\n'
        cut = text.encode('utf-8')[:self.module.TERM_DICTIONARY_MAX_BYTES]
        self.assertTrue(cut.endswith(b' = groc'))
        parsed = self.module._term_dictionary([{'id': 'dict', 'source': 'knowledge/Sozluk.md',
                                                'text': text, 'status': 'active'}])
        self.assertEqual(len(parsed), 161)
        self.assertEqual(self.module._dictionary_expansion(parsed, {self.module._stem('login')}), set())
        # A limit that ends right after a line break keeps that whole line.
        text = filler + '- login = ' + 'a' * 147 + ' = groceries\n- zzz = qqq\n'
        self.assertTrue(text.encode('utf-8')[:self.module.TERM_DICTIONARY_MAX_BYTES].endswith(b'groceries\n'))
        parsed = self.module._term_dictionary([{'id': 'dict', 'source': 'knowledge/Sozluk.md',
                                                'text': text, 'status': 'active'}])
        self.assertEqual(len(parsed), 162)
        self.assertIn(self.module._stem('groceries'),
                      self.module._dictionary_expansion(parsed, {self.module._stem('login')}))

    def test_cap_keeps_the_same_words_in_every_process(self):
        # One long multiword term: the cap must not keep whichever words a set happens to yield first.
        words = [f'{chr(97 + i)}word{i}' for i in range(20)]
        parsed = self.module._term_dictionary([{'id': 'dict', 'source': 'knowledge/Sozluk.md', 'status': 'active',
                                                'text': '- root = ' + ' '.join(reversed(words)) + '\n'}])
        stems = sorted(self.module._stem(word) for word in words)
        self.assertEqual(self.module._dictionary_expansion(parsed, {self.module._stem('root')}),
                         set(stems[:self.module.TERM_DICTIONARY_CAP]))

    def test_unscoped_admission_also_gates_synonym_candidates(self):
        # Opt-in "unscoped_min_shared": 2 (retrieval.json): a multiword query needs two of its words.
        # A synonym counts for the word it stands for, like a typo fix, never as a second word.
        (Path(self.store.state_dir) / 'retrieval.json').write_text(json.dumps({'unscoped_min_shared': 2}),
                                                                   encoding='utf-8')
        self.ingest('both', 'Auth sunucu kurulumu adimlari.', 'notes/both.md')
        self.ingest('synonym-and-word', 'Kimlik dogrulama sunucu ayarlari.', 'notes/synsun.md')
        self.ingest('synonym-only', 'Kimlik karti yenileme randevusu.', 'notes/kart.md')
        self.ingest('word-and-its-synonym', 'Auth ve kimlik ayni sey.', 'notes/ayni.md')
        before = self.ids('auth sunucu kurulum', limit=32)
        self.assertEqual(sorted(before), ['both', 'direct'])  # knowledge/auth.md: a full name match
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        self.assertEqual(self.ids('auth sunucu kurulum', limit=32), before + ['synonym-and-word'])
        # One-word queries keep their single shared word, as without the dictionary.
        self.assertIn('note', self.ids('login', limit=32))

    def test_overdue_task_matched_by_a_synonym_only_in_its_fields_gets_no_due_bonus(self):
        # #1382: a hit only in next_action/completion_criterion earns no overdue boost; a synonym
        # hit there must not lift the task ahead of the notes that hold the synonym either.
        self.ingest('task', 'Waiting on the consulate.', 'tasks/renew-passport.md', kind='task',
                    status='waiting', due_at='2020-11-01', next_action='Kimlik belgesini yazdir.')
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        ids = self.ids('login', limit=32)
        self.assertIn('task', ids)
        self.assertLess(ids.index('note'), ids.index('task'))

    def test_overdue_synonym_match_cannot_outrank_a_more_relevant_synonym_match(self):
        self.ingest('dict', DICTIONARY, 'knowledge/Sozluk.md')
        self.ingest('task', 'Kimlik belgesini yazdir.', 'tasks/renew-passport.md', kind='task',
                    status='waiting', due_at='2020-11-01')
        ids = self.ids('auth', limit=32, today='2026-12-11')
        self.assertLess(ids.index('direct'), ids.index('note'))
        self.assertLess(ids.index('note'), ids.index('task'))

    def test_automatic_paths_never_parse_the_dictionary(self):
        # Not only the same results: without the opt-in the dictionary text is not parsed at all,
        # so its size cannot add work to a hook, Jev, candidates() or a plain retrieve().
        from unittest import mock
        from beyin_v3_jev import advise_context
        self.ingest('dict', '- login = ' + ' = '.join(f'syn{i}' for i in range(4000)) + '\n', 'knowledge/Sozluk.md')
        with mock.patch.object(self.module, '_term_dictionary', side_effect=AssertionError('dictionary parsed')):
            self.store.candidates('login', project='p', limit=32)
            self.store.candidates('login', project='p', strict=True, limit=32)
            self.store.retrieve('login', project='p')
            self.store.retrieve('login', explicit=True)
            self.store.context_for('claude', 'login', project='p', strict=True)
            self.store.context_for('claude', 'login', project='p', strict=True, list_mode=True)
            advise_context(self.store, 'login', project='p')
            self.store._retrieve('login', also='weekend', explicit=True, term_dictionary=True)
            with self.assertRaises(AssertionError):
                self.ids('login')

    def test_cli_context_expands_and_orders_after_direct(self):
        vault, state = self.root / 'cli-vault', self.root / 'cli-state'
        (vault / 'knowledge').mkdir(parents=True)
        (vault / 'knowledge/Sozluk.md').write_text(DICTIONARY, encoding='utf-8')
        (vault / 'knowledge/kimlik.md').write_text(NOTE, encoding='utf-8')
        (vault / 'knowledge/auth.md').write_text(DIRECT, encoding='utf-8')

        def cli(*args):
            run = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(vault),
                                  '--state', str(state), *args], capture_output=True, text=True,
                                 encoding='utf-8', env=inherited_env())
            self.assertEqual(run.returncode, 0, run.stderr)
            return json.loads(run.stdout)
        cli('sync')
        sources = [r['source'] for r in cli('context', 'login', '--list')['records']]
        self.assertIn('knowledge/kimlik.md', sources)
        direct = [r['source'] for r in cli('context', 'auth', '--list')['records']]
        self.assertEqual(direct[0], 'knowledge/auth.md')
        self.assertIn('knowledge/kimlik.md', direct)


if __name__ == '__main__':
    unittest.main()
