"""URL noise must not admit unrelated notes into strict search."""
import unittest

from tests import v3_passage_test

passage = v3_passage_test.passage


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


if __name__ == '__main__':
    unittest.main()
