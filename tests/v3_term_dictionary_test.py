"""Explicit search can use the local term dictionary (#1353)."""
from itertools import combinations
import json
import sqlite3
import time
import unittest
from unittest import mock

from v3_in_process import run_here
from v3_package_helpers import isolated_env
from v3_strict_context_test import ROOT, SearchCase, runtime

NOTE = 'Kimlik dogrulama akisi: oturum acma token ile yapilir.'
DIRECT = 'Auth notes: the auth service rotates keys monthly.'
FILLER = 'Grocery list for the weekend: apples, bread, olive oil.'
DICTIONARY = '# Sozluk\n\n- auth = kimlik dogrulama = login\n- KDV = katma deger vergisi\n'


class TermDictionaryTest(SearchCase):
    def setUp(self):
        super().setUp()
        self.ingest('note', NOTE, 'knowledge/kimlik.md')
        self.ingest('direct', DIRECT, 'knowledge/auth.md')
        self.ingest('filler', FILLER, 'notes/grocery.md')

    def dictionary(self, text=DICTIONARY, **fields):
        self.ingest('dict', text, 'knowledge/Sozluk.md', **fields)

    def ids(self, query, **kwargs):
        return [r['id'] for r in self.store.candidates(query, limit=32, **kwargs)]

    def sync(self, text=None):
        """A second store on the same files, filled by sync alone: only then is its source map certified."""
        from beyin_v3_sync import SyncEngine
        if text is not None:
            (self.vault / 'knowledge/Sozluk.md').write_text(text, encoding='utf-8')
        state = self.state.parent / 'synced'
        SyncEngine(self.vault, state).sync()
        self.store = runtime.MemoryStore(state, self.vault)
        self.addCleanup(self.store.close)

    def certified(self):
        with self.store._connect() as db:
            return bool(runtime._certified_map(db))

    def sources(self, query):
        return [r['source'] for r in self.store.candidates(query, limit=32)]

    def test_a_synced_store_finds_the_dictionary_by_its_source(self):
        import beyin_v3_search
        self.sync(DICTIONARY)
        self.sources('login')  # builds the search index
        statements, connect = [], sqlite3.connect

        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        with mock.patch.object(sqlite3, 'connect', traced):
            self.assertIn('knowledge/kimlik.md', self.sources('login'))
        lookups = [sql for sql in statements if 'knowledge/Sozluk.md' in sql]
        self.assertTrue(lookups)
        with beyin_v3_search._open(self.store, 'ro') as db:
            for sql in lookups:
                plan = [row[-1] for row in db.execute('EXPLAIN QUERY PLAN ' + sql)]
                self.assertTrue(any('markdown_source_lookup' in step for step in plan), plan)
                self.assertFalse([step for step in plan if step.startswith('SCAN')], plan)

    def test_the_certified_lookup_and_the_full_read_agree(self):
        replacement = '---\nsupersedes: ["knowledge/Sozluk.md"]\n---\nReplacement terms.\n'
        for name, head, replaced, found in (('used', '', False, True),
                                            ('private', '---\nvisibility: private\n---\n', False, False),
                                            ('replaced', '', True, False)):
            with self.subTest(name):
                self.setUp()
                if replaced:
                    (self.vault / 'knowledge/newer.md').write_text(replacement, encoding='utf-8')
                self.sync(head + DICTIONARY)
                self.assertTrue(self.certified())
                certified = self.sources('login')
                self.assertEqual('knowledge/kimlik.md' in certified, found)
                # A record that sync did not write ends the certificate.
                self.ingest('other', 'Unrelated.', 'notes/other.md')
                self.assertFalse(self.certified())
                self.assertEqual(self.sources('login'), certified)

    def test_an_ingested_dictionary_is_used_in_a_synced_store(self):
        self.sync()
        self.assertTrue(self.certified())
        self.assertNotIn('knowledge/kimlik.md', self.sources('login'))
        self.dictionary()
        self.assertIn('knowledge/kimlik.md', self.sources('login'))

    def test_order_and_scope(self):
        self.ingest('d2', 'Auth auth auth tokens and auth gateway auth.')
        self.ingest('d3', 'Short auth line.')
        self.assertNotIn('note', self.ids('login'))
        before, grocery = self.ids('auth'), self.ids('grocery bread')
        self.dictionary('\ufeff- auth = kimlik dogrulama = login\n')
        self.assertIn('note', self.ids('login'))
        self.assertNotIn('note', self.ids('login', strict=True))
        self.assertEqual(self.ids('grocery bread'), grocery)
        after = self.ids('auth')
        self.assertEqual([i for i in after if i in before], before)
        self.assertLess(max(after.index(i) for i in before), after.index('note'))
        ranked = self.store.retrieve('auth', explicit=True, limit=32, list_mode=True)['records']
        self.assertEqual(ranked[-1]['id'], 'note')
        scores = [r['score'] for r in ranked]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_a_dictionary_serves_its_own_project_and_a_shared_one_serves_all(self):
        for owner, found in (('dava', []), (None, ['shop'])):
            with self.subTest(owner=owner):
                self.setUp()
                self.ingest('shop', 'Nergis kırtasiyeden zarflar alınacak.', 'notes/siparis.md', project='dukkan')
                self.ingest('court', 'Nergis duruşmaya gelecek.', 'notes/dosya.md', project='dava')
                self.dictionary('- müvekkil = Nergis\n', project=owner)
                self.assertIn('court', self.ids('müvekkil', project='dava'))
                self.assertEqual(self.ids('müvekkil', project='dukkan'), found)

    def test_private_dictionary_is_ignored(self):
        self.dictionary(visibility='private')
        self.assertNotIn('note', self.ids('login'))

    def test_archived_dictionary_is_ignored(self):
        self.dictionary(status='archived')
        self.assertNotIn('note', self.ids('login'))

    def test_replaced_dictionary_is_ignored(self):
        self.dictionary()
        self.assertIn('note', self.ids('login'))
        self.ingest('newer', 'Replacement terms.', supersedes=['knowledge/Sozluk.md'])
        self.assertNotIn('note', self.ids('login'))

    def test_cap_is_shared_across_lines(self):
        self.check_cap(6)

    def test_cap_on_a_single_line(self):
        self.check_cap(12)

    def check_cap(self, split):
        words = [f'syn{i}' for i in range(12)]
        for i, word in enumerate(words):
            self.ingest(f'w{i}', f'Note about {word} only.')
        self.dictionary(''.join('- root = ' + ' = '.join(words[i:i + split]) + '\n'
                                for i in range(0, 12, split)))
        found = {rid for rid in self.ids('root') if rid.startswith('w')}
        self.assertEqual(found, {f'w{i}' for i in range(8)})

    def test_expansion_boundaries(self):
        def expand(text, *queries):
            parsed = runtime._term_dictionary([dict(id='dict', source='knowledge/Sozluk.md', text=text, status='active')])
            return runtime._dictionary_expansion(parsed, {runtime._stem(q) for q in queries})

        keys = [f'key{i}' for i in range(4)]
        text = ''.join(f'- {k} = ' + ' = '.join(f'{k}x{j}' for j in range(8)) + '\n' for k in keys)
        self.assertEqual(len(expand(text, *keys)), 16)
        self.assertFalse(expand('- zzz = qqq\n' * 512 + '- login = late\n', 'login'))
        filler = ('- ' + 'x' * 200 + ' = ' + 'y' * 200 + '\n') * 161
        for count, whole in ((153, False), (147, True)):
            text = filler + '- login = ' + 'a' * count + ' = groceries\n- zzz = qqq\n'
            self.assertEqual(bool(expand(text, 'login')), whole)
        words = [f'{chr(97 + i)}word{i}' for i in range(20)]
        stems = sorted(runtime._stem(word) for word in words)
        self.assertEqual(expand('- root = ' + ' '.join(reversed(words)), 'root'), set(stems[:8]))
        self.assertFalse(expand('- ' + '='.join(f'term{i}' for i in range(40)), 'term39'))
        repeated = '- auth = ' + ' = '.join(['kimlik dogrulama', 'login', 'auth'] * 500)
        self.assertEqual(expand(repeated, 'auth'), expand(DICTIONARY, 'auth'))

    def timed_search(self, query, parts):
        self.ingest('pr', 'PR 1357 merged after review.')
        self.dictionary('- ' + '='.join(parts) + '\n')
        start = time.perf_counter()
        self.assertIn('pr', self.ids(query))
        self.assertLess(time.perf_counter() - start, 5)

    def test_repeated_word(self):
        self.timed_search('pr 1357', ['pr'] * 21844)

    def test_repeated_digit(self):
        self.timed_search('pr 3', ['3'] * 32766)

    def test_many_pairs(self):
        words = [f'w{i}' for i in range(60)]
        self.timed_search('pr 1357 ' + ' '.join(words), [' '.join(p) for p in combinations(words, 2)])

    def test_snippets_center_on_the_direct_term_or_the_synonym(self):
        def excerpt(key):
            records = self.store.retrieve('auth', explicit=True, limit=32, list_mode=True)['records']
            return next(r['text'] for r in records if r['id'] == key)

        self.ingest('ops', NOTE * 3 + 'filler text here. ' * 80 + 'The auth service rotates keys.')
        self.ingest('synonym', 'filler text here. ' * 40 + NOTE + 'more filler. ' * 40)
        before = excerpt('ops')
        self.assertIn('auth', before)
        self.dictionary()
        self.assertIn(before[-40:], excerpt('ops'))  # shorter when it is no longer among the first three
        self.assertIn('Kimlik dogrulama', excerpt('synonym'))

    def test_overdue_task_matched_by_a_synonym_only_in_its_fields_gets_no_due_bonus(self):
        # #1382: a hit only in next_action/completion_criterion earns no overdue boost; a synonym
        # hit there must not lift the task ahead of the notes that hold the synonym either.
        self.ingest('task', 'Waiting on the consulate.', 'tasks/renew-passport.md', kind='task',
                    status='waiting', due_at='2020-11-01', next_action='Kimlik belgesini yazdir.')
        self.dictionary()
        ids = self.ids('login')
        self.assertIn('task', ids)
        self.assertLess(ids.index('note'), ids.index('task'))

    def test_overdue_synonym_match_cannot_outrank_a_more_relevant_synonym_match(self):
        self.dictionary()
        self.ingest('task', 'Kimlik belgesini yazdir.', 'tasks/renew-passport.md', kind='task',
                    status='waiting', due_at='2020-11-01')
        ids = self.ids('auth', today='2026-12-11')
        self.assertLess(ids.index('direct'), ids.index('note'))
        self.assertLess(ids.index('note'), ids.index('task'))

    def test_automatic_paths_never_parse_the_dictionary(self):
        self.ingest('dict', '- login = ' + ' = '.join(f'syn{i}' for i in range(4000)) + '\n', 'knowledge/Sozluk.md')
        import beyin_v3_search
        with mock.patch.object(beyin_v3_search, '_term_dictionary', side_effect=AssertionError('dictionary parsed')):
            self.store.candidates('login', project='p', strict=True, limit=32)
            self.store.context_for('claude', 'login', project='p', strict=True)
            with self.assertRaises(AssertionError):
                self.ids('login')

    def test_cli_context_expands_and_orders_after_direct(self):
        self.dictionary()
        env = isolated_env(self.vault.parent / 'home')
        def cli(*args):
            result = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *args],
                              ROOT, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        cli('sync')
        sources = [r['source'] for r in cli('context', 'login', '--list')['records']]
        self.assertIn('knowledge/kimlik.md', sources)
        direct = [r['source'] for r in cli('context', 'auth', '--list')['records']]
        self.assertEqual(direct[0], 'knowledge/auth.md')
        self.assertIn('knowledge/kimlik.md', direct)


if __name__ == '__main__':
    unittest.main()
