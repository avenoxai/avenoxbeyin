"""Dotted-name ranking priority in strict passage search (Refs #1235)."""
import time
from tests import v3_passage_test

passage = v3_passage_test.passage
PAD = 'Ek teknik ayrıntılar ve bağlam notları bu bölümde tutulur. ' * 6


class SearchDottedNamePriorityTest(v3_passage_test.Vault):
    def test_exact_beats_subpart_beats_scattered(self):
        cases = [
            (('api.fxtwitter.com', 'https://api.fxtwitter.com/user/status/1'),
             ('api.fxtwitter.com', 'fxtwitter.com api', 'Fxtwitter api notu.')),
            (('next.config.ts',), ('next.config.ts ayarı', 'next.config.mjs ts ayarı', 'Next ts config baktım.')),
        ]
        for idx, (queries, (exact_txt, part_txt, loose_txt)) in enumerate(cases):
            self.ingest(f'e{idx}', f'# Tam\n\n{exact_txt}. {PAD}', f'notes/e{idx}.md', updated_at='2026-09-10T10:00:00Z')
            self.ingest(f'p{idx}', f'# Parça\n\n{part_txt}. {PAD}', f'notes/p{idx}.md', updated_at='2026-09-20T10:00:00Z')
            self.ingest(f's{idx}', f'# Kısa\n\n{loose_txt}', f'notes/s{idx}.md', updated_at='2026-10-01T10:00:00Z')
            for query in queries:
                with self.subTest(query=query):
                    self.assertOrder(query, f'e{idx}', f'p{idx}', f's{idx}')

    def assertOrder(self, query, *ids):
        """The search asked for brings all in this order, an automatic turn the first one."""
        self.assertEqual([r['id'] for r in self.store.retrieve(query, explicit=True)['records']], list(ids))
        self.assertEqual(self.sources(query)[0], f'notes/{ids[0]}.md')

    def test_two_label_domain_and_cctld_guards(self):
        for i in range(10):
            self.ingest(f'bg{i}', f'# Arka {i}\n\nFarklı proje konusu {i}.', f'notes/bg{i}.md')
        self.ingest('ex', f'# Ana\n\nDoğrudan fxtwitter.com. {PAD}', 'notes/ex.md', updated_at='2026-09-10T10:00:00Z')
        self.ingest('sub', f'# Alt\n\nJSON için api.fxtwitter.com. {PAD}', 'notes/sub.md', updated_at='2026-09-20T10:00:00Z')
        self.ingest('sc', '# Kısa\n\nFxtwitter notu.', 'notes/sc.md', updated_at='2026-10-01T10:00:00Z')
        self.assertOrder('fxtwitter.com', 'ex', 'sub', 'sc')
        self.ingest('bbc', f'# Haber\n\nKaynak www.bbc.co.uk/news adresi. {PAD}', 'notes/bbc.md', updated_at='2026-09-20T10:00:00Z')
        self.ingest('uk', '# Kısa\n\nBbc news example.co.uk notu.', 'notes/uk.md', updated_at='2026-10-01T10:00:00Z')
        self.assertOrder('https://www.bbc.co.uk/news', 'bbc', 'uk')

    def test_dotted_names_keep_turkish_letters_and_ignore_unrelated_numbers(self):
        query = 'türkçe.com İŞLEM.dev v3.24.0 192.168.1.5 https://user.name@www.bbc.co.uk/path/config.json'
        self.assertEqual(passage._query_dotted_names(query), ('türkçe.com', 'işlem.dev', 'bbc.co.uk', 'config.json'))
        for pattern in passage._compile_dotted_patterns(('e.com',))[0]:
            self.assertIsNone(pattern.search('türkçe.com'))
        self.assertCountEqual(passage._dotted_subparts('news.bbc.co.uk'), ('bbc.co.uk', 'news.bbc'))

    def test_section_selection_admission_and_closed_task_gates(self):
        text = f'# Rehber\n\n## Genel\n\nNext ts config özeti.\n\n## Ayar\n\nÜretimde next.config.ts strictMode açık. {PAD}\n'
        self.ingest('guide', text, 'notes/guide.md')
        self.assertIn('strictMode açık', self.strict('next.config.ts', budget_chars=900)['records'][0]['text'])
        self.ingest('closed', '# Eski\n\nTamamlandı: next.config.ts.', 'tasks/old.md', kind='task', status='done', updated_at='2026-10-01T10:00:00Z')
        self.assertOrder('next.config.ts', 'guide', 'closed')
        self.assertEqual(self.sources('https://api.fxtwitter.com/user/status/1'), [])

    def test_attached_link_cannot_steal_a_thematic_query(self):
        self.ingest('guide', 'İşlemci sıcaklık ölçümü için iki dakika bekle.', 'notes/a.md')
        self.ingest('media', 'İşlemci https://www.example.com/play/foo', 'notes/b.md', title='Example')
        self.ingest('hidden', 'İşlemci sıcaklık ölçümü https://www.example.com/play/bar',
                    'notes/private.md', visibility='private')
        prompt = 'İşlemci sıcaklık ölçümü https://www.example.com/play/bar'
        self.assertEqual([r['id'] for r in self.strict(prompt)['records']], ['guide'])
        self.assertEqual([r['id'] for r in self.store.retrieve(prompt, explicit=True)['records']], ['guide', 'media'])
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

    def test_unrelated_url_does_not_match(self):
        self.ingest('other', '# Başka\n\nBağlantı https://example.com/other', 'notes/other.md')
        self.ingest('target', '# Fxtwitter\n\nApi fxtwitter status kullanıcı paylaşımı.', 'notes/target.md')
        url = 'https://api.fxtwitter.com/user/status/1'
        self.assertNotIn('notes/other.md', self.sources(url))
        self.assertEqual([r['source'] for r in self.store.context_for('codex', url, explicit=True)['records']], ['notes/target.md'])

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

    def test_a_tracking_parameter_or_fragment_does_not_select_another_page(self):
        self.ingest('right', 'https://catalog.example.com?id=AB42 Ürün: lamba.', 'notes/product.md')
        self.ingest('other', 'https://catalog.example.com?id=CD73 Tanıtım kampanya utm_source arsiv.example.net.',
                    'notes/campaign.md')
        for url in ('catalog.example.com?utm_source=kampanya&id=AB42',
                    'https://catalog.example.com?id=AB42&utm_source=arsiv.example.net',
                    'https://catalog.example.com?id=AB42&ref=https://go.example.org/?id=CD73',
                    'https://catalog.example.com?id=AB42#step&id=CD73'):
            with self.subTest(url=url):
                listed = self.store.retrieve(url, explicit=True, list_mode=True, limit=1)
                self.assertEqual([record['id'] for record in listed['records']], ['right'])
                self.assertEqual(self.sources(url), ['notes/product.md'])
        self.assertEqual(passage._query_dotted_names('https://catalog.example.com/#old.md current.md'),
                         ('catalog.example.com', 'current.md'))

    def test_a_page_id_keeps_its_dotted_suffix(self):
        self.ingest('other', 'https://catalog.example.com?id=AB42.2', 'notes/other.md')
        self.ingest('right', 'https://catalog.example.com?id=AB42.1 Ürün lamba mevcut.', 'notes/product.md')
        url = 'https://catalog.example.com?id=AB42.1'
        for opts in ({'explicit': True, 'list_mode': True}, {'strict': True}):
            with self.subTest(opts=opts):
                result = self.store.retrieve(url, limit=1, **opts)
                self.assertEqual([record['id'] for record in result['records']], ['right'])
        self.assertEqual(passage._query_dotted_names(url + '&ref=archive.example.org'), ('catalog.example.com', 'ab42.1'))

    def test_a_query_string_ends_before_the_next_markdown_link(self):
        self.ingest('other', 'https://catalog.example.com', 'notes/other.md')
        self.ingest('both', 'https://catalog.example.com https://b.com Ürün lamba mevcut.', 'notes/both.md')
        query = '[one](https://catalog.example.com?x=1)[two](https://b.com)'
        for opts in ({'explicit': True, 'list_mode': True}, {'strict': True}):
            with self.subTest(opts=opts):
                result = self.store.retrieve(query, limit=1, **opts)
                self.assertEqual([record['id'] for record in result['records']], ['both'])
        self.assertEqual(passage._query_dotted_names(query), ('catalog.example.com', 'b.com'))
        self.assertEqual(passage._clean_query_urls(query), '[one](catalog example )[two](b )')

    def test_tracking_terms_do_not_move_the_excerpt_to_another_product(self):
        text = ('https://catalog.example.com?id=CD73&utm_source=kampanya Lamba tükendi.\n'
                + 'Olağan işler. ' * 42 + '\nhttps://catalog.example.com?id=AB42 Lamba stokta.')
        self.ingest('prices', text, 'notes/catalog.md')
        url = 'https://catalog.example.com?id=AB42&utm_source=kampanya'
        for opts in ({'explicit': True}, {'explicit': True, 'list_mode': True}, {'strict': True}):
            with self.subTest(opts=opts):
                excerpt = self.store.retrieve(url, budget_chars=700, **opts)['records'][0]['text']
                self.assertIn('AB42 Lamba stokta', excerpt)
                self.assertNotIn('CD73', excerpt)

    def test_address_noise_is_not_part_of_the_query(self):
        # Never turn a user name, secret parameter or fragment into an extra search term.
        plain = 'config.json main.py app.ts ali@example.com'
        self.assertEqual(passage._clean_query_urls(plain), plain)
        self.assertEqual(passage._clean_query_urls('(http://localhost:3000/item?id=77)'), '(localhost /item 77)')
        for url, query in (
            ('example.com/path?utm_source=test', 'example /path'), ('foo.dev#başlık', 'foo #başlık'),
            ('foo.com.tr', 'foo'), ('www.example.de', 'example'),
            ('https://user.name@api.example.com/cb?access_token=abcxyz&state=qq', 'api example /cb'),
            ('https://a.com/x?a=(b)c&token=zz', 'a /x'),
            ('(https://a.com/item?id=77&token=zz)', '(a /item 77)'),
            ('https://a.com/cb?id_token=zz&valid=1&uid=2', 'a /cb'),
            ('https://example.com/x?q=["tok"]&t=zz', 'example /x'),
            ('svn+ssh://user@example.com/path#x', 'example /path'),
            ('https://example.com?mail=a@b.com', 'example'),
            ('https://a.com/x#v=1', 'a /x'),
            ('http://192.168.1.5:8080/x#fragment', ''),
            ('[README.md#x](https://a.com/p?token=zz)', '[README.md#x](a /p)'),
            ('git+https://user@example.com/path?x=1', 'example /path'),
            ('https://www.bbc.co.uk/news', 'bbc news'),
            ('https://m.youtube.com/watch?app=desktop&v=dQw4w9WgXcQ#t=9', 'm youtube /watch dQw4w9WgXcQ'),
        ):
            with self.subTest(url=url):
                self.assertEqual(passage._query_terms(url, set())[0], passage._query_terms(query, set())[0])

    def test_url_cleanup_is_linear(self):
        for query in ('a+' * 50000, '?' + 'a.com/,' * 14286,
                      '?' + 'https://a.com/|' * 6667, 'a.com,' * 16666 + '?',
                      '?' + 'a.com/,' * 28572, 'https://a.com/?' + 'v=a&' * 40000):
            with self.subTest(prefix=query[:15]):
                start = time.monotonic()
                passage._clean_query_urls(query)
                self.assertLess(time.monotonic() - start, 5)
