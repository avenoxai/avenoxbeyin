#!/usr/bin/env python3
"""A user term dictionary (knowledge/Sozluk.md) expands only the explicit local `context` search (#1353).

Hooks, Jev, candidates() and plain retrieve() never read it. Its cost is bounded, and a synonym never moves
a direct match or its snippet.
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
from beyin_v3_jev import advise_context  # noqa: E402

NOTE = 'Kimlik dogrulama akisi: oturum acma token ile yapilir.'
DIRECT = 'Auth notes: the auth service rotates keys monthly.'
DICTIONARY = '# Sozluk\n\n- auth = kimlik dogrulama = login\n- KDV = katma deger vergisi\n'
SOURCE = 'knowledge/Sozluk.md'
# Generous for a loaded CI runner; the unbounded expansion took tens of seconds on these lines.
TIME_LIMIT = 5.0


class VaultTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-term-dictionary-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.root / 'runtime', self.vault)
        self.addCleanup(self.store.close)

    def ingest(self, id, text, source, **extra):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                           'text': text, 'facts': {}, 'source': source, 'project': 'p',
                           'updated_at': '2026-09-01T10:00:00Z', **extra})

    def dictionary(self, text=DICTIONARY, **extra):
        self.ingest('dict', text, SOURCE, **extra)

    def ids(self, query, **options):
        """The explicit search, which opts in to the dictionary."""
        options = {'explicit': True, 'term_dictionary': True, **options}
        return [record['id'] for record in self.store._retrieve(query, candidate_only=True, **options)]

    def listed(self, query, **options):
        return self.store._retrieve(query, explicit=True, limit=32, **options)['records']


class TermDictionaryTest(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.ingest('note', NOTE, 'knowledge/kimlik.md')
        self.ingest('direct', DIRECT, 'knowledge/auth.md')
        self.ingest('filler', 'Grocery list for the weekend: apples, bread, olive oil.', 'notes/grocery.md')

    def test_synonyms_are_added_after_the_direct_matches(self):
        self.ingest('d2', 'Auth auth auth tokens and auth gateway auth.', 'notes/auth2.md')
        self.ingest('d3', 'Short auth line.', 'notes/auth3.md')
        self.assertNotIn('note', self.ids('login'))
        direct, unrelated = self.ids('auth', limit=32), self.ids('grocery bread')
        self.dictionary()
        self.assertIn('note', self.ids('login'))
        self.assertEqual(self.ids('grocery bread'), unrelated)
        after = self.ids('auth', limit=32)
        self.assertEqual(after[:len(direct)], direct)
        self.assertIn('note', after)
        self.assertEqual(self.ids('auth', limit=len(direct)), direct)  # synonyms only fill the remaining slots
        ranked = self.listed('auth', term_dictionary=True, list_mode=True)
        self.assertEqual({record['id'] for record in ranked[:len(direct)]}, set(direct))
        self.assertGreater(len(ranked), len(direct))
        scores = [record['score'] for record in ranked]
        self.assertEqual(scores, sorted(scores, reverse=True))
        # Two interleaved rankings would place synonym-only notes between the direct ones: --also is not expanded.
        self.assertEqual(*([record['id'] for record in self.listed('login', also='weekend', **options)]
                           for options in ({'term_dictionary': True}, {})))

    def test_a_dictionary_the_search_may_not_use_is_ignored(self):
        self.dictionary()
        self.ingest('newer', 'Replacement terms.', 'knowledge/Sozluk-2.md', supersedes=[SOURCE])
        self.assertIn('dict', self.store._superseded_ids())
        self.assertNotIn('note', self.ids('login'))
        for extra in ({'visibility': 'private'}, {'status': 'archived'}):
            with self.subTest(extra=extra):
                self.setUp()
                self.dictionary(**extra)
                self.assertNotIn('note', self.ids('login'))

    def test_bom_does_not_hide_the_first_line(self):
        # Windows editors save Markdown with a UTF-8 BOM; sync keeps it at the start of the text.
        self.dictionary('\ufeff- auth = kimlik dogrulama = login\n')
        self.assertIn('note', self.ids('login'))

    def test_expansion_is_capped_per_term(self):
        words = [f'syn{i}' for i in range(12)]
        self.dictionary('- root = ' + ' = '.join(words) + '\n')
        for i, word in enumerate(words):
            self.ingest(f'w{i}', f'Note about {word} only.', f'notes/w{i}.md')
        found = {id for id in self.ids('root', limit=32) if id.startswith('w')}
        self.assertEqual(found, {f'w{i}' for i in range(runtime.TERM_DICTIONARY_CAP)})

    def test_every_other_caller_gets_the_same_with_and_without_a_dictionary(self):
        with self.assertRaises(ValueError):
            self.ids('login', strict=True)

        def results(query):
            found = (self.store.candidates(query, project='p', limit=32),
                     self.store.candidates(query, project='p', strict=True, limit=32),
                     self.store._retrieve(query, candidate_only=True),
                     self.store._retrieve(query, candidate_only=True, explicit=True),
                     self.store._retrieve(query, candidate_only=True, strict=True),
                     self.store.retrieve(query, project='p')['records'],
                     self.store.context_for('claude', query, project='p', strict=True)['records'],
                     advise_context(self.store, query, project='p')['records'])
            # The dictionary is an ordinary note: it may match its own words, but adds no synonym.
            return [[record['id'] for record in records if record['id'] != 'dict'] for records in found]
        queries = ('login', 'auth', 'kimlik')
        before = [results(query) for query in queries]
        self.assertFalse(any('note' in found for found in before[0]))
        self.dictionary()
        for query, want in zip(queries, before):
            with self.subTest(query=query):
                self.assertEqual(results(query), want)

    def test_automatic_paths_never_parse_the_dictionary(self):
        # Without the opt-in the text is not parsed at all, so its size cannot add work to a hook or Jev.
        self.dictionary('- login = ' + ' = '.join(f'syn{i}' for i in range(4000)) + '\n')
        with patch.object(runtime, '_term_dictionary', side_effect=AssertionError('dictionary parsed')):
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
        self.dictionary()
        self.assertEqual(self.ids('auth sunucu kurulum', limit=32), before + ['synonym-and-word'])
        # One-word queries keep their single shared word, as without the dictionary.
        self.assertIn('note', self.ids('login', limit=32))

    def test_an_overdue_task_matched_by_a_synonym_stays_behind_the_better_note(self):
        # Neither the synonym only in its fields (#1382) nor one in its text earns the due bonus.
        self.dictionary()
        self.ingest('fields', 'Waiting on the consulate.', 'tasks/renew-passport.md', kind='task',
                    status='waiting', due_at='2020-11-01', next_action='Kimlik belgesini yazdir.')
        self.ingest('text', 'Kimlik belgesini yazdir.', 'tasks/print.md', kind='task', status='waiting',
                    due_at='2020-11-01')
        for query in ('login', 'auth'):
            ids = self.ids(query, limit=32, today='2026-12-11')
            with self.subTest(query=query):
                self.assertLess(ids.index('note'), min(ids.index('fields'), ids.index('text')))
        self.assertLess(ids.index('direct'), ids.index('note'))

    def test_cli_context_expands_and_orders_after_direct(self):
        (self.vault / SOURCE).write_text(DICTIONARY, encoding='utf-8')
        cli = ROOT / 'scripts/beyin_v3.py'
        options = ['--vault', str(self.vault), '--state', str(self.root / 'cli-state')]

        def sources(run):
            self.assertEqual(run.returncode, 0, run.stderr)
            return [record['source'] for record in json.loads(run.stdout)['records']]
        self.assertEqual(run_here(cli, [*options, 'sync'], ROOT, inherited_env()).returncode, 0)
        found = subprocess.run([sys.executable, str(cli), *options, 'context', 'login', '--list'], capture_output=True,
                               text=True, encoding='utf-8', env=inherited_env())
        self.assertIn('knowledge/kimlik.md', sources(found))
        direct = sources(run_here(cli, [*options, 'context', 'auth', '--list'], ROOT, inherited_env()))
        self.assertEqual(direct[0], 'knowledge/auth.md')
        self.assertIn('knowledge/kimlik.md', direct)


class DictionaryTextTest(unittest.TestCase):
    """What is read from the file, and how far one query word reaches."""

    def parse(self, text):
        return runtime._term_dictionary([{'id': 'dict', 'source': SOURCE, 'text': text, 'status': 'active'}])

    def expand(self, text, *words):
        return runtime._dictionary_expansion(self.parse(text), {runtime._stem(word) for word in words})

    def test_caps_hold_across_lines_and_for_the_whole_query(self):
        words = [f'aaa{i}' for i in range(6)] + [f'bbb{i}' for i in range(6)]
        expanded = self.expand('- root = ' + ' = '.join(words[:6]) + '\n- root = ' + ' = '.join(words[6:]) + '\n',
                               'root')
        self.assertEqual(expanded, {runtime._stem(word) for word in words[:runtime.TERM_DICTIONARY_CAP]})
        lines = ''.join(f'- key{i} = ' + ' = '.join(f'k{i}x{j}' for j in range(8)) + '\n' for i in range(4))
        self.assertEqual(len(self.expand(lines, 'key0', 'key1', 'key2', 'key3')), runtime.TERM_DICTIONARY_TOTAL_CAP)
        # One long multiword term: the cap must not keep whichever words a set happens to yield first.
        words = [f'{chr(97 + i)}word{i}' for i in range(20)]
        self.assertEqual(self.expand('- root = ' + ' '.join(reversed(words)) + '\n', 'root'),
                         set(sorted(runtime._stem(word) for word in words)[:runtime.TERM_DICTIONARY_CAP]))

    def test_repeated_parts_do_not_change_the_expansion(self):
        once = '- auth = kimlik dogrulama = login\n'
        repeated = '- auth = ' + ' = '.join(['kimlik dogrulama', 'login', 'auth'] * 500) + '\n'
        self.assertEqual(self.parse(repeated), self.parse(once))
        self.assertEqual(self.expand(repeated, 'auth'), self.expand(once, 'auth'))

    def test_line_limit(self):
        filler = '- zzz = qqq\n' * (runtime.TERM_DICTIONARY_MAX_LINES + 5)
        self.assertEqual(len(self.parse(filler + '- login = late\n')), runtime.TERM_DICTIONARY_MAX_LINES)

    def test_byte_limit_never_turns_a_cut_word_into_a_term(self):
        filler = ('- ' + 'x' * 200 + ' = ' + 'y' * 200 + '\n') * 161
        text = filler + '- login = ' + 'a' * 153 + ' = groceries\n'
        self.assertTrue(text.encode('utf-8')[:runtime.TERM_DICTIONARY_MAX_BYTES].endswith(b' = groc'))
        self.assertEqual((len(self.parse(text)), self.expand(text, 'login')), (161, set()))
        # A limit that ends right after a line break keeps that whole line.
        text = filler + '- login = ' + 'a' * 147 + ' = groceries\n- zzz = qqq\n'
        self.assertTrue(text.encode('utf-8')[:runtime.TERM_DICTIONARY_MAX_BYTES].endswith(b'groceries\n'))
        self.assertEqual(len(self.parse(text)), 162)
        self.assertIn(runtime._stem('groceries'), self.expand(text, 'login'))


class BoundsTest(VaultTestCase):
    def test_a_crowded_line_costs_bounded_work(self):
        size = runtime.TERM_DICTIONARY_MAX_BYTES - 4
        words = [f'w{i}' for i in range(60)]
        pairs = [f'{left} {right}' for i, left in enumerate(words) for right in words[i + 1:]]
        self.ingest('note', 'PR 1357 merged after review.', 'notes/pr.md')
        for number, (query, parts) in enumerate((
                ('pr 1357', ['pr'] * (size // 3)), ('pr 3', ['3'] * (size // 2)),
                # Many different parts that all match a long query: no per-line pair walk without limit.
                ('pr 1357 ' + ' '.join(words), pairs))):
            text = '- ' + '='.join(parts) + '\n'
            self.assertLessEqual(len(text.encode('utf-8')), runtime.TERM_DICTIONARY_MAX_BYTES)
            with self.subTest(query=query[:10], parts=len(parts)):
                if number:
                    self.setUp()
                    self.ingest('note', 'PR 1357 merged after review.', 'notes/pr.md')
                self.dictionary(text)
                started = time.perf_counter()
                ids = self.ids(query)
                elapsed = time.perf_counter() - started
                self.assertIn('note', ids)
                self.assertLess(elapsed, TIME_LIMIT, f'dictionary expansion took {elapsed:.1f}s')

    def text_of(self, id, query):
        return {record['id']: record['text'] for record in self.listed(query, term_dictionary=True, list_mode=True)}[id]

    def test_direct_match_snippet_keeps_the_typed_word(self):
        self.ingest('ops', 'alpha beta gamma delta ' * 3 + 'filler text here. ' * 80
                    + 'The deploy password rotates on Friday.\n', 'knowledge/ops.md')
        before = self.text_of('ops', 'password')
        self.assertIn('password', before)
        self.dictionary('- password = alpha beta gamma delta\n')
        self.assertEqual(self.text_of('ops', 'password'), before)

    def test_synonym_only_snippet_still_centers_on_the_synonym(self):
        self.ingest('direct', DIRECT, 'knowledge/auth.md')
        text = 'filler text here. ' * 40 + 'Kimlik dogrulama akisi token ile yapilir. ' + 'more filler. ' * 40
        self.ingest('synonym', text, 'knowledge/kimlik.md')
        self.dictionary()
        self.assertIn('Kimlik dogrulama', self.text_of('synonym', 'auth'))
        self.assertIn('auth', self.text_of('direct', 'auth'))


if __name__ == '__main__':
    unittest.main()
