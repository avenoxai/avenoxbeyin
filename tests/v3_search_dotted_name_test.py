"""Links and dotted names (a domain, a file) in strict passage search: what counts as a word, and what ranks first."""
import importlib.util
import sys
import time
import types
import unittest
from unittest.mock import patch

from tests import v3_passage_test

passage = v3_passage_test.passage
PAD = 'Ek teknik ayrıntılar ve bağlam notları bu bölümde tutulur. ' * 6
OLDEST, MIDDLE, NEWEST = '2026-09-10T10:00:00Z', '2026-09-20T10:00:00Z', '2026-10-01T10:00:00Z'


class SearchDottedNamePriorityTest(v3_passage_test.Vault):
    def add(self, note_id, title, text, at=MIDDLE):
        self.ingest(note_id, f'# {title}\n\n{text}', f'notes/{note_id}.md', updated_at=at)

    def test_exact_beats_subpart_beats_scattered(self):
        cases = [
            (('api.fxtwitter.com', 'https://api.fxtwitter.com/user/status/1'),
             ('api.fxtwitter.com', 'fxtwitter.com api', 'Fxtwitter api notu.')),
            (('next.config.ts',), ('next.config.ts ayarı', 'next.config.mjs ts ayarı', 'Next ts config baktım.')),
        ]
        for idx, (queries, (exact_txt, part_txt, loose_txt)) in enumerate(cases):
            self.add(f'e{idx}', 'Tam', f'{exact_txt}. {PAD}', OLDEST)
            self.add(f'p{idx}', 'Parça', f'{part_txt}. {PAD}')
            self.add(f's{idx}', 'Kısa', loose_txt, NEWEST)
            for query in queries:
                with self.subTest(query=query):
                    self.assertEqual(self.sources(query), [f'notes/e{idx}.md', f'notes/p{idx}.md', f'notes/s{idx}.md'])
        self.assertEqual(passage.loose_ranking(self.store, 'next.config.ts', limit=3)[:2], ['e1', 'p1'])

    def test_two_label_domain_and_cctld_guards(self):
        for i in range(10):
            self.add(f'bg{i}', f'Arka {i}', f'Farklı proje konusu {i}.')
        self.add('ex', 'Ana', f'Doğrudan fxtwitter.com. {PAD}', OLDEST)
        self.add('sub', 'Alt', f'JSON için api.fxtwitter.com. {PAD}')
        self.add('sc', 'Kısa', 'Fxtwitter notu.', NEWEST)
        self.assertEqual(self.sources('fxtwitter.com'), ['notes/ex.md', 'notes/sub.md', 'notes/sc.md'])
        self.add('bbc', 'Haber', f'Kaynak www.bbc.co.uk/news adresi. {PAD}')
        self.add('uk', 'Kısa', 'Bbc news example.co.uk notu.', NEWEST)
        self.assertEqual(self.sources('https://www.bbc.co.uk/news'), ['notes/bbc.md', 'notes/uk.md'])

    def test_section_selection_admission_and_closed_task_gates(self):
        text = '# Rehber\n\n## Genel\n\nNext ts config özeti.\n\n'
        text += f'## Ayar\n\nÜretimde next.config.ts strictMode açık. {PAD}\n'
        self.ingest('guide', text, 'notes/guide.md')
        found = passage.context_for(self.store, 'claude', 'next.config.ts', budget_chars=900)
        self.assertIn('strictMode açık', found['records'][0]['text'])
        self.ingest('closed', '# Eski\n\nTamamlandı: next.config.ts.', 'tasks/old.md',
                    kind='task', status='done', updated_at=NEWEST)
        self.assertEqual(self.sources('next.config.ts'), ['notes/guide.md', 'tasks/old.md'])
        self.assertEqual(self.sources('https://api.fxtwitter.com/user/status/1'), [])

    def test_unicode_names_stay_whole_and_versions_are_not_names(self):
        self.assertEqual(passage._query_dotted_names('türkçe.com dosya.çalışma.py İŞLEM.dev v3.24.0'),
                         ('türkçe.com', 'dosya.çalışma.py', 'işlem.dev'))
        for name in ('e.com', 'ma.py'):
            exact, partial = passage._compile_dotted_patterns((name,))[0]
            for pattern in (exact, partial):
                self.assertIsNone(pattern.search('türkçe.com dosya.çalışma.py'))
        patterns = passage._compile_dotted_patterns(passage._query_dotted_names('İŞLEM.dev'))
        record = {'id': 'x', 'text': 'işlem.dev'}
        self.assertEqual(passage._dotted_match_score((record, '', 0, len(record['text']), ''), patterns, {}), 2)

    def test_metadata_is_scored_once_and_does_not_hide_a_better_passage(self):
        record = {'id': 'guide', 'title': 'next.config', 'text': 'prefix next.config.ts'}
        patterns = passage._compile_dotted_patterns(('next.config.ts',))
        cache = {}
        for end, expected in ((6, 1), (len(record['text']), 2), (6, 1)):
            self.assertEqual(passage._dotted_match_score((record, '', 0, end, ''), patterns, cache), expected)
        self.assertEqual(cache, {'guide': (1,)})

    def test_attached_link_cannot_steal_a_thematic_query(self):
        self.ingest('guide', 'İşlemci sıcaklık ölçümü için iki dakika bekle.', 'notes/a.md')
        self.ingest('media', 'İşlemci https://www.example.com/play/foo', 'notes/b.md', title='Example')
        self.ingest('hidden', 'İşlemci sıcaklık ölçümü https://www.example.com/play/bar',
                    'notes/private.md', visibility='private')
        prompt = 'İşlemci sıcaklık ölçümü https://www.example.com/play/bar'
        for result in (self.strict(prompt), self.store.retrieve(prompt, strict=True),
                       self.store.retrieve(prompt, explicit=True)):
            self.assertEqual([r['id'] for r in result['records']], ['guide', 'media'])
        self.assertEqual(self.sources('https://www.example.com/play/foo'), ['notes/b.md'])
        self.assertEqual(self.sources('Example https://www.example.com/play/foo')[0], 'notes/b.md')

    def test_explicit_dotted_name_uses_only_already_admitted_records(self):
        self.ingest('manual', 'The runtime uses maple.site.json during startup.', 'notes/a.md')
        self.ingest('filler', 'Site maple json', 'notes/b.md')
        self.ingest('hidden', 'maple.site.json', 'notes/c.md', visibility='private')
        for flags in ({}, {'list_mode': True}):
            result = self.store.retrieve('maple.site.json', explicit=True, **flags)
            self.assertEqual([r['id'] for r in result['records']], ['manual', 'filler'])
        self.assertEqual(self.store.retrieve('venus.harbor.dev', explicit=True)['records'], [])

    def test_query_dotted_names_and_subparts(self):
        for query, expected in [
            ('https://api.fxtwitter.com/user/status/1', ('api.fxtwitter.com',)),
            ('https://www.bbc.co.uk/news', ('bbc.co.uk',)),
            ('https://user.name@example.com/path/config.json', ('example.com', 'config.json')),
            ('http://192.168.1.5:8080/x sürüm 3.24.0 oran 0.20', ()),
            ("api.fxtwitter.com'den ve next.config.ts", ('api.fxtwitter.com', 'next.config.ts')),
        ]:
            with self.subTest(query=query):
                self.assertEqual(passage._query_dotted_names(query), expected)
        self.assertEqual((passage._dotted_subparts('bbc.co.uk'), passage._dotted_subparts('news.bbc.co.uk')),
                         ((), ('bbc.co.uk', 'news.bbc')))


class SearchUrlNoiseTest(v3_passage_test.Vault):
    def test_unrelated_url_does_not_match(self):
        self.ingest('other', '# Başka\n\nBağlantı https://example.com/other', 'notes/other.md')
        self.ingest('target', '# Fxtwitter\n\nApi fxtwitter status kullanıcı paylaşımı.', 'notes/target.md')
        self.assertEqual(self.sources('https://api.fxtwitter.com/user/status/1'), ['notes/target.md'])

    def test_url_terms(self):
        for query, expected in [
            ('https://www.bbc.co.uk/news', {'bbc', 'news'}),
            ('foo.com.tr', {'foo'}),
            ('http://192.168.1.5:8080/x', set()),
            ('http://localhost:3000', {'localhost'}),
            ('https://github.com/user/config.json', {'githup', 'user', 'confik', 'json'}),
            ('api.fxtwitter.com', {'api', 'fxtwitter'}),
            ('www.example.de', {'example'}),
        ]:
            with self.subTest(query=query):
                self.assertEqual(passage._query_terms(query, set())[0], expected)

    def test_non_url_query_unchanged(self):
        query = 'Kombi bakımı config.json main.py README.md notes.yaml run.sh app.ts site.de'
        terms = passage._query_terms(query, set())
        self.assertEqual(terms, (passage._strict_terms(passage._particle_stripped_tokens(query)), {}))

    def test_what_is_left_of_a_link(self):
        for query, expected in [
            ('https://example.com.', 'example .'),
            ('example.com.', 'example .'),
            ('(https://example.com)', '(example )'),
            ('[a](https://example.com/x)', '[a](example /x)'),
            ('x, example.com, y', 'x, example , y'),
            ('https://user@example.com/path', 'example /path'),
            ('ali@example.com', 'ali@example.com'),
            ('https://api.example.com/cb?access_token=abcxyz&state=qq', 'api example /cb'),
            ('https://example.com?x=1', 'example '),
            ('http://localhost:3000/#/a', 'localhost /'),
            ('http://192.168.1.5/x#fragment', ' /x'),
            ('example.com/path?utm_source=test', 'example /path'),
            ('example.com?utm_source=test', 'example ?utm_source=test'),
            ('site.de/path?x=1', 'site.de/path?x=1'),
            ('https://example.com?mail=a@b.com', 'example '),
            ('(https://example.com/x?a=b)', '(example /x)'),
            ('[a](https://example.com/x?a=b)', '[a](example /x)'),
            ('https://example.com/x?a=b, next', 'example /x, next'),
            ('https://example.com/x?a=b. next', 'example /x. next'),
            ('svn+ssh://user@example.com/path#x', 'example /path'),
            ('git+https://user@example.com/path?x=1', 'example /path'),
            ('https://example.com/x?a=(b)c&token=zz', 'example /x'),
            ('https://example.com/x?q=["tok"]&t=zz', 'example /x'),
            ('https://en.wikipedia.org/wiki/A_(b)?utm_source=x', 'en wikipedia /wiki/A_(b)'),
            ('https://a.com/x,https://b.com/y?t=1', 'a /x,b /y'),
            ('https://a.com/x|https://b.com/y?t=1', 'a /x|b /y'),
            ('[README.md#x](https://a.com/p?token=zz)', '[README.md#x](a /p)'),
            ('+https://api.example.com/cb?access_token=abcxyz', '+api example /cb'),
            ('foo+example.com', 'foo+example '),
            ('https://a.com+https://b.com', 'a +b '),
            ('README.md#x file.py#L10 docs/README.md#x src/file.py?x',
             'README.md#x file.py#L10 docs/README.md#x src/file.py?x'),
            # The identifier of a page stays, other parameters go.
            ('https://m.youtube.com/watch?app=desktop&v=dQw4w9WgXcQ#t=9', 'm youtube /watch dQw4w9WgXcQ'),
            ('(https://a.com/item?id=77&token=zz)', '(a /item 77)'),
            ('https://a.com/cb?id_token=zz&valid=1&uid=2', 'a /cb'),
            ('https://a.com/x#v=1', 'a /x'),
        ]:
            with self.subTest(query=query):
                self.assertEqual(passage._clean_query_urls(query), expected)
        terms, _ = passage._query_terms('https://api.example.com/cb?access_token=abcxyz&state=qq', set())
        self.assertEqual(terms, passage._query_terms('api example /cb', set())[0])

    def test_link_with_a_page_id_finds_its_own_note(self):
        # Six other notes hold a link to the same site; the limit is five records.
        for site, own, other in (('https://www.youtube.com/watch?v=', 'dQw4w9WgXcQ', 'Zx81kLmN0p{}'),
                                 ('https://news.ycombinator.com/item?id=', '38471822', '4000000{}')):
            with self.subTest(site=site):
                self.ingest('a' + own, f'# Ekmek\n\n{site}{own} hamur soğukta bekler.', f'notes/{own}.md')
                for number in range(6):
                    page = other.format(number)
                    self.ingest('b' + page, f'# Zincir\n\n{site}{page} zincir ayda bir yağlanır.', f'notes/{page}.md')
                self.assertEqual(self.sources(site + own + '&t=42s&utm_source=x')[0], f'notes/{own}.md')

    def test_url_cleanup_is_linear(self):
        for query in ('a+' * 50000, '?' + 'a.com/,' * 14286,
                      '?' + 'https://a.com/|' * 6667, 'a.com,' * 16666 + '?',
                      '?' + 'a.com/,' * 28572, 'https://a.com/?' + 'v=a&' * 40000):
            with self.subTest(prefix=query[:15]):
                start = time.monotonic()
                passage._clean_query_urls(query)
                self.assertLess(time.monotonic() - start, 5)


class MixedPassageInstallTest(v3_passage_test.Vault):
    def test_old_core_keeps_evidence_and_stale_source_gates(self):
        """A partial update can leave the 3.25.2 core beside a new passage reader."""
        self.ingest('guide', '# Quartz\n\nQuartz calibration owner Alpha.', 'notes/guide.md')
        core = v3_passage_test.runtime
        legacy = types.ModuleType('beyin_v3')
        optional = {'_detail_terms', '_specific_names', '_link_topic', '_link_weight',
                    'asks_about_topic', 'empty_question', 'strip_query_fillers', 'blank_person_form'}
        legacy.__dict__.update({key: value for key, value in vars(core).items() if key not in optional})
        spec = importlib.util.spec_from_file_location('mixed_passage', passage.__file__)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'beyin_v3': legacy}):
            spec.loader.exec_module(module)
            query = 'Quartz calibration owner'
            result = module.context_for(self.store, 'codex', query)
            self.assertEqual([row['id'] for row in result['records']], ['guide'])
            self.assertEqual(module.loose_ranking(self.store, query), ['guide'])
            (self.vault / 'notes/guide.md').write_text('changed', encoding='utf-8')
            self.assertEqual(module.context_for(self.store, 'codex', query)['records'], [])


if __name__ == '__main__':
    unittest.main()
