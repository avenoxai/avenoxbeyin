"""URL noise must not admit unrelated notes into strict search."""
import time
import unittest

from tests import v3_passage_test

passage = v3_passage_test.passage


class SearchUrlNoiseTest(v3_passage_test.Vault):
    def test_unrelated_url_does_not_match(self):
        self.ingest('other', '# Başka\n\nBağlantı https://example.com/other', 'notes/other.md')
        self.ingest('target', '# Fxtwitter\n\nApi fxtwitter status kullanıcı paylaşımı.', 'notes/target.md')
        url = 'https://api.fxtwitter.com/user/status/1'
        self.assertNotIn('notes/other.md', self.sources(url))
        self.assertEqual([r['source'] for r in self.store.context_for('codex', url, explicit=True)['records']], ['notes/target.md'])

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

    def test_punctuation_and_userinfo(self):
        for query, expected in [
            ('https://example.com.', 'example .'),
            ('example.com.', 'example .'),
            ('(https://example.com)', '(example )'),
            ('[a](https://example.com/x)', '[a](example /x)'),
            ('x, example.com, y', 'x, example , y'),
            ('https://user@example.com/path', 'example /path'),
            ('ali@example.com', 'ali@example.com'),
        ]:
            with self.subTest(query=query):
                self.assertEqual(passage._clean_query_urls(query), expected)

    def test_query_and_fragment_noise(self):
        for query, expected in [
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
        for query, expected in [
            ('https://m.youtube.com/watch?app=desktop&v=dQw4w9WgXcQ#t=9', 'm youtube /watch dQw4w9WgXcQ'),
            ('(https://a.com/item?id=77&token=zz)', '(a /item 77)'),
            ('https://a.com/cb?id_token=zz&valid=1&uid=2', 'a /cb'),
            ('https://a.com/x#v=1', 'a /x'),
        ]:
            with self.subTest(query=query):
                self.assertEqual(passage._clean_query_urls(query), expected)

    def test_url_cleanup_is_linear(self):
        for query in ('a+' * 50000, '?' + 'a.com/,' * 14286,
                      '?' + 'https://a.com/|' * 6667, 'a.com,' * 16666 + '?',
                      '?' + 'a.com/,' * 28572, 'https://a.com/?' + 'v=a&' * 40000):
            with self.subTest(prefix=query[:15]):
                start = time.monotonic()
                passage._clean_query_urls(query)
                self.assertLess(time.monotonic() - start, 5)


if __name__ == '__main__':
    unittest.main()
