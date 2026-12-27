"""Which words of a query count: one spelling clue is one hit, and a query without a term reads no note text."""
import unicodedata
from unittest.mock import patch

from tests import v3_passage_test

core, advisor = v3_passage_test.runtime, v3_passage_test.advisor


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
        self.assertEqual(self.ids('ışık'), ['noise'])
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

    def test_dates_need_an_exact_adjacent_day_and_month_in_one_visible_field(self):
        rows = [(1, {'id': 'one', 'title': '07 Eylül 2026', 'text': ''}),
                (1, {'id': 'two', 'text': '7 EYLÜL 2025'}),
                (1, {'id': 'three', 'title': '7', 'text': 'Eylül 2026'}),
                (1, {'id': 'four', 'text': '17 Eylül 2026. Durak 7.'}),
                (1, {'id': 'five', 'text': '09.7 Eylül 2026.'}),
                (1, {'id': 'six', 'text': 'Eylül 2026', 'updated_at': '2026-09-07'})]
        for query in ('7 Eylül', '07 eylul', "7 EYLÜL'deki", unicodedata.normalize('NFD', '7 Eylül')):
            with self.subTest(query=query):
                self.assertEqual(core._named_day_hits(query, rows), {'one', 'two'})
        self.assertEqual(core._named_day_hits('7 Eylül 2026', rows), {'one'})
        for query in ('7 Eylül ve 17 Eylül', '7 Eylül-17 Eylül', '7 Eylül/17 Eylül', '7 Eylül,17 Eylül',
                      'Eylül', 'Eylül 7', '7 Ekim', '07.09.2026', 'v2.7 Eylül'):
            with self.subTest(query=query):
                self.assertFalse(core._named_day_hits(query, rows))

    def test_an_actual_word_or_filename_is_not_an_ending(self):
        for query in ("O'Neill", "D'Arcy", "Bu 'de' ayrı", "alpha'de.py", "Alpha'da da", "7'de de"):
            with self.subTest(query=query):
                self.assertEqual(core._explicit_query_tokens(query), core._tokens(query))
        for query, suffix in (("Kumsal'dan", 'dan'), ('Meriç’te', 'te'), ("İzmir'in", 'in'),
                              ("D-68'i", 'i'), ("Ayşe'yle", 'yle'), ("Ankara'ya", 'ya'),
                              ("Sinan'la", 'la'), ("Meriç'le", 'le')):
            self.assertEqual(core._explicit_query_tokens(query), core._tokens(query) - {suffix})

    def test_exact_query_and_unique_corrected_terms_retain_their_weight(self):
        # The two guesses cannot both multiply the credit for the same typo.
        self.assertEqual(core._guess_weights({'missing': {'x', 'y'}}, {'x', 'y'}), {'x': .5, 'y': .5})
        self.assertEqual(core._guess_weights({'missing': {'x', 'y'}, 'another': {'x'}}, {'x', 'y'}),
                         {'x': 1, 'y': .5})
        self.assertEqual(core._guess_weights({'first': {'x', 'y'}, 'second': set()}, {'y'}), {'y': .5})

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
        self.assertNotIn('stray', self.ids("Rıhtım'da https://foo.example/da"))
        self.assertIn('stray', self.ids("Rıhtım'da da https://foo.example/da"))
        url = "https://foo.example/Rıhtım'da/kule"
        self.assertEqual(core._explicit_query_tokens(url), core._tokens(url))
        (self.store.state_dir / 'retrieval.json').write_text('{"unscoped_min_shared":2}', encoding='utf-8')
        self.assertEqual(self.ids("Rıhtım'da"), self.ids('Rıhtım'))
        self.assertEqual(self.ids("Rıhtım'da kule"), ['right'])

    def test_decomposed_text_gets_the_same_day_match(self):
        text = unicodedata.normalize('NFD', '7 Ağustos 2026')
        self.assertEqual(core._named_day_hits('7 Ağustos 2026', [(0, {'id': 'right', 'text': text})]), {'right'})
        self.assertEqual(core._named_day_hits(text, [(0, {'id': 'right', 'text': '7 Ağustos 2026'})]), {'right'})

    def test_short_field_probe_cannot_invent_a_word_boundary(self):
        for field, limit in (('title', 160), ('text', 2048)):
            for query, tail in (('8 Mart', 'ta'), ('1 Ocak 2026', 'xyz')):
                text = ' ' * (limit - len(query)) + query
                row = {'id': 'check', 'text': '', field: text + tail}
                self.assertFalse(core._named_day_hits(query, [(0, row)]))
                row[field] = text + '.'
                self.assertEqual(core._named_day_hits(query, [(0, row)]), {'check'})


class EmptyQueryTokensTest(v3_passage_test.Vault):
    """A query without a term scores every record 0, so counting words cannot change the result.

    The oracle is the same call with one word that no record contains: it scores and orders like an
    empty query but still tokenises every note.
    """
    ABSENT = 'zzqxvterm'

    def setUp(self):
        super().setUp()
        self.texts = []
        self.add('current', 'Quartz observatory calibration awaits review.')
        self.add('waiting', 'Telescope mirror order is waiting on the supplier.', status='waiting')
        self.add('old', 'The deploy runbook lives in the wiki.')
        self.add('new', 'The deploy runbook moved into the repository.', supersedes=['old'])
        self.add('retired', 'Legacy backup schedule, nightly at two.', status='archived')
        self.add('untrusted', 'Imported claim from a pasted page.', trust='untrusted')
        self.add('private', 'Personal reminder kept out of shared context.', visibility='private')
        self.add('public', 'Public release notes for the quartz site.', visibility='public')
        self.add('beta', 'Another project tracks its own milestones.', project='beta')
        self.add('long', 'Calibration log entry with repeated detail. ' * 400)
        self.add('stale', 'This source changes after it was indexed.')
        (self.vault / 'notes/stale.md').write_text('Edited outside the index.', encoding='utf-8')

    def add(self, ident, text, **extra):
        self.texts.append(text)
        self.ingest(ident, text, 'notes/%s.md' % ident, title=ident, project=extra.pop('project', 'alpha'),
                    updated_at='2026-09-%02dT10:00:00Z' % len(self.texts), **extra)

    def tokenised(self, call):
        """call()'s result and how many note texts it passed to the tokeniser."""
        with patch.object(core, '_token_counts', wraps=core._token_counts) as spy:
            result = call()
        return result, sum(any(note in seen.args[0] for note in self.texts) for seen in spy.call_args_list)

    def test_no_query_term_tokenises_no_note(self):
        calls = {
            'snapshot': lambda: self.store.snapshot_context(project='alpha'),
            'eligibility': lambda: advisor._eligible(self.store, 'alpha'),
            'unscoped eligibility': lambda: advisor._eligible(self.store, None),
            'scoped listing': lambda: self.store.retrieve('alpha', project='alpha'),
            'stopwords only': lambda: self.store.candidates('what is the status'),
        }
        for name, call in calls.items():
            with self.subTest(name):
                _, notes = self.tokenised(call)
                self.assertEqual(notes, 0)
        self.assertTrue(self.store.retrieve('alpha', project='alpha')['records'])

    def test_result_is_what_the_tokenising_path_returns(self):
        for project in (None, 'alpha'):
            for audience in ('public', 'internal', 'private'):
                for statuses in (None, ('active', 'waiting')):
                    for limit, budget in ((100000, 10000000), (3, 1200)):
                        params = dict(project=project, audience=audience, statuses=statuses,
                                      limit=limit, budget_chars=budget, snapshot=True)
                        with self.subTest(**params):
                            fast, notes = self.tokenised(lambda: self.store._retrieve('', **params))
                            # The oracle tokenises on every call, whatever the persistent count cache holds.
                            with patch.object(core._CountCache, 'counts', lambda _, text: core._token_counts(text)):
                                oracle, oracle_notes = self.tokenised(
                                    lambda: self.store._retrieve(self.ABSENT, **params))
                            self.assertEqual(notes, 0)
                            self.assertGreater(oracle_notes, 0)
                            self.assertEqual(fast, oracle)
                            self.assertEqual(fast.sources, oracle.sources)

    def test_advisor_eligibility_keeps_every_gate(self):
        oracle = self.store._retrieve(self.ABSENT, project='alpha', audience='internal', limit=100000,
                                      budget_chars=10000000, snapshot=True)['records']
        eligible = advisor._eligible(self.store, 'alpha')
        self.assertEqual(eligible, {r['id']: r for r in oracle if not r.get('text_truncated')})
        self.assertEqual(sorted(eligible), ['current', 'long', 'new', 'public', 'waiting'])
