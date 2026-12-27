"""One explicit spelling clue should not masquerade as several independent hits."""
import unicodedata

from tests import v3_passage_test

core = v3_passage_test.runtime


class ExplicitQueryCluesTest(v3_passage_test.Vault):
    def ids(self, query, **options):
        result = self.store.retrieve(query, explicit=True, **options)
        return [row['id'] for row in result['records']]

    def test_apostrophe_case_ending_does_not_beat_the_requested_topic(self):
        self.ingest('about', 'Kumsal parkur mola yeri köprünün yanında.', 'notes/1.md')
        self.ingest('noise', 'Kumsal da kapandı.', 'notes/2.md')
        for query in ("Kumsal'da parkur", 'Kumsal’da parkur', "Kumsal'DA parkur"):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), self.ids('Kumsal parkur'))
        # Same letters used as a separate term are still a real query.
        self.assertEqual(self.ids("Kumsal'da da parkur"), self.ids('Kumsal da parkur'))
        self.assertEqual(self.ids("Kumsal'da da parkur")[0], 'noise')

    def test_single_typo_is_one_clue_even_with_two_plausible_targets(self):
        self.ingest('topic', 'Lavanta çekim çekim.', 'notes/1.md')
        self.ingest('noise', 'Kişi işi çekim.', 'notes/2.md')
        self.ingest('other', 'Bambu koltuk.', 'notes/3.md')
        self.assertEqual(self.ids('lavanta ışık çekim'), ['topic', 'noise'])
        self.assertEqual(self.ids('kişi işi çekim')[0], 'noise')
        self.assertEqual(self.strict('ışık')['records'], [])

    def test_named_day_disambiguates_otherwise_similar_entries(self):
        self.ingest('right', '7 Ağustos liman teslim günü değişti.', 'notes/1.md')
        self.ingest('wrong', '17 Ağustos liman teslim saat 7.', 'notes/2.md',
                    updated_at='2026-09-21T10:00:00Z')
        self.ingest('hidden', '7 Ağustos liman teslim.', 'notes/3.md', visibility='private')
        for query in ('7 Ağustos liman teslim', "07 AGUSTOS'ta liman teslim", '7 Ağustos’ta liman teslim'):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), ['right', 'wrong'])
        self.assertEqual(self.ids('17 Ağustos liman teslim')[0], 'wrong')
        self.assertEqual(self.ids('liman teslim')[0], 'wrong')

    def test_a_date_is_the_day_beside_its_month(self):
        for name, text in (('one', '07 Eylül 2026'), ('other', '17 Eylül 2026. Durak 7.'), ('point', '09.7 Eylül 2026.')):
            self.ingest(name, text, f'notes/{name}.md')
        for query in ('7 Eylül', '07 eylul', "7 EYLÜL'deki", unicodedata.normalize('NFD', '7 Eylül')):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query)[0], 'one')
        self.assertEqual(self.ids('17 Eylül')[0], 'other')

    def test_an_actual_word_or_filename_is_not_an_ending(self):
        for query in ("O'Neill", "D'Arcy", "Bu 'de' ayrı", "alpha'de.py", "Alpha'da da", "7'de de"):
            with self.subTest(query=query):
                self.assertEqual(core._explicit_query_tokens(query), core._tokens(query))
        for query, suffix in (("Kumsal'dan", 'dan'), ('Meriç’te', 'te'), ("İzmir'in", 'in'),
                              ("D-68'i", 'i'), ("Ayşe'yle", 'yle'), ("Ankara'ya", 'ya'),
                              ("Sinan'la", 'la'), ("Meriç'le", 'le')):
            self.assertEqual(core._explicit_query_tokens(query), core._tokens(query) - {suffix})

    def test_score_signals_do_not_bypass_scope_status_freshness_or_privacy(self):
        for name, fields in [('private', {'visibility': 'private'}), ('untrusted', {'trust': 'untrusted'}),
                             ('archived', {'status': 'archived'}), ('other', {'project': 'elsewhere'}),
                             ('stale', {})]:
            self.ingest(name, '8 Kasım zeytin hasadı', f'notes/{name}.md', **dict({'project': 'flora'}, **fields))
        (self.vault / 'notes/stale.md').write_text('8 Kasım değiştirilmiş', encoding='utf-8')
        self.ingest('ok', 'Zeytin hasadı.', 'notes/ok.md', project='flora')
        self.assertEqual(self.ids('8 Kasım’da zeytin hasadı', project='flora'), ['ok'])
        self.assertFalse(self.ids('8 Kasım', project='flora'))

    def test_an_ending_cannot_admit_a_stray_result_or_consume_the_second_term(self):
        self.ingest('right', 'Rıhtım kule kapanacak gün belirlendi.', 'notes/1.md')
        self.ingest('other', 'Rıhtım da kapandı.', 'notes/2.md')
        self.ingest('stray', 'Yarın da kar yağacak.', 'notes/3.md')
        self.assertEqual(self.ids("Rıhtım'da"), self.ids('Rıhtım'))
        self.assertFalse(self.ids("Zirhekent'da"))
        self.assertEqual(self.ids("Rıhtım'da kule https://foo.example/da")[0], 'right')
        self.assertIn('stray', self.ids("Rıhtım'da da https://foo.example/da"))
        url = "https://foo.example/Rıhtım'da/kule"
        self.assertEqual(core._explicit_query_tokens(url), core._tokens(url))
