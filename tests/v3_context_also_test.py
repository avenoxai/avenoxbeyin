"""Issue #973 through the installed, local beyin.py entry point."""
import json
from pathlib import Path
import sys
import unittest

from v3_in_process import run_here
from v3_package_helpers import ROOT, ScratchDirectory, install, isolated_env, run_python, snapshot

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

class AlternateContextTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-also-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def note(self, rid, text, **metadata):
        meta = dict(id=rid, kind='fact', project='household', visibility='public')
        meta.update(metadata)
        path = self.vault / 'notes' / (rid + '.md')
        path.write_text('---\n' + json.dumps(meta) + '\n---\n' + text + '\n', encoding='utf-8')
        return path

    def cli(self, *args):
        return run_here(self.vault / 'beyin.py', ['context', *args], self.vault, self.env)

    def search(self, *args):
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_json_audience_cannot_open_private_notes(self):
        self.note('hidden', 'Falcon PRIVATE_BODY_MARK', visibility='private')
        self.note('shared', 'Falcon OBSERVATORY', visibility='internal')
        path = self.vault.parent / 'request.json'
        for value in ('private', 'PRIVATE', ['private'], None, 'internal', 'public'):
            with self.subTest(value=value):
                path.write_text(json.dumps({'query': 'Falcon', 'audience': value}), encoding='utf-8')
                result = self.cli('--file', path)
                self.assertEqual(result.returncode == 0, value in ('internal', 'public'))
                self.assertEqual(b'OBSERVATORY' in result.stdout, value == 'internal')
                self.assertNotIn(b'PRIVATE_BODY_MARK', result.stdout + result.stderr)
        refused = self.cli('Falcon', '--audience', 'private')
        self.assertEqual(refused.returncode, 2)
        self.assertNotIn(b'PRIVATE_BODY_MARK', refused.stdout)

    def test_a_plain_number_finds_the_note_that_writes_it_with_dots(self):
        for rid, text in (('kira', 'Ofis kira bedeli aylık 18.500 TL.'), ('cati', 'Çatı teklifi 18.500.000 TL, 500 kiremit.'),
                          ('kiler', 'Pirinç 45 TL, 500 gram.'), ('defter', 'Defterin 18 yaprağı, 500 satırı var.')):
            self.note(rid, text)
        for query, ids in (('18500', ['kira']), ('18500000', ['cati']), ('28500', []), ('2000 yılı', [])):
            with self.subTest(query=query):
                found = self.search(query)
                self.assertEqual([r['id'] for r in found['records']], ids)
                self.assertEqual(found['unmatched_terms'], [] if ids else sorted(query.replace('ı', 'i').split()))
        found = self.search('18500 TL')
        self.assertEqual((found['records'][0]['id'], found['unmatched_terms']), ('kira', []))
        found = self.search('ofis aidatı', '--also', 'ofis 18500')
        self.assertEqual((found['unmatched_terms'], found['also_unmatched_terms']), (['aidati'], []))

    def test_a_case_ending_after_the_possessive_finds_the_plain_word(self):
        for rid, text in (('fatura', 'Fatura tarihi her ayın beşi.'), ('sunucu', 'Sunucu Ankara ofisinde duruyor.'),
                          ('tez', 'Tez konusu: arılar.'), ('liste', 'Toplantıda üç konu konuşuldu.')):
            self.note(rid, text)
        for query, ids, missing in (('faturasını', ['fatura'], []), ('müşterinin faturasını bul', ['fatura'], ['musterinin']),
                                    ('sunucusunu', ['sunucu'], []), ('konusunu', ['tez'], []), ('kasasını', [], ['kasasini'])):
            with self.subTest(query=query):
                found = self.search(query)
                self.assertEqual(([r['id'] for r in found['records']][:1], found['unmatched_terms']), (ids, missing))

    def test_reported_boiler_search_and_single_query_contract(self):
        self.note('schedule', 'The boiler is serviced in October.')
        primary, alternate = 'Kombi bakımı ne zaman', 'boiler service'
        flags = ('--project', 'household')
        plain = self.search(primary, *flags)
        self.assertTrue(plain['abstained'])
        self.assertNotIn('also_unmatched_terms', plain)
        found = self.search(alternate, *flags)
        both = self.search(primary, '--also', alternate, *flags)
        self.assertEqual([r['id'] for r in both['records']], ['schedule'])
        self.assertEqual(both['records'], found['records'])
        self.assertEqual(both['citations'], found['citations'])
        self.assertFalse(both['abstained'])
        self.assertEqual(both['unmatched_terms'], plain['unmatched_terms'])
        self.assertEqual(both['also_unmatched_terms'], found['unmatched_terms'])
        filtered = self.search(primary + ' hakkında', '--also', alternate + ' hakkında', '--strip-fillers', *flags)
        self.assertEqual(filtered, both)
        unscoped = self.search(primary, '--also', alternate)
        self.assertIn('schedule', [r['id'] for r in unscoped['records']])
        repeated = self.search(alternate, '--also', alternate, *flags)
        self.assertEqual(repeated.pop('also_unmatched_terms'), found['unmatched_terms'])
        self.assertEqual(repeated, found)
        human = self.cli(primary, '--also', alternate, *flags, '--human')
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn(b'The boiler is serviced in October.', human.stdout)

    def test_installed_note_language_hint_is_independent_of_hidden_notes(self):
        def command(*args):
            result = run_python(self.vault / 'beyin.py', list(args), self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        query = 'Kombi bakımı ne zaman'
        self.assertNotIn('hint', self.search(query))
        self.assertEqual(command('preferences', '--note-language', 'en')['note_language'], 'en')
        self.assertEqual(command('doctor')['note_language'], 'en')
        self.note('schedule', 'The boiler is serviced in October.')
        empty = self.search(query)
        self.assertIn('note language is en', empty['hint'])
        self.assertIn(b'--also', self.cli(query, '--human').stdout)
        doctor = run_python(self.vault / 'beyin.py', ['doctor', '--human'], self.vault, self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertIn(b'Not dili: en', doctor.stdout)
        self.note('hidden', query, visibility='private')
        self.assertEqual(self.search(query), empty)
        found = self.search(query, '--also', 'boiler service')
        self.assertEqual([item['id'] for item in found['records']], ['schedule'])
        self.assertNotIn('hint', found)
        command('preferences', '--note-language', '')
        self.assertNotIn('hint', self.search(query))

    def test_explicit_near_name_and_user_dictation(self):
        self.note('manual', '# Zorblat pump manual\n\nIrrigation requirements.')
        asked = 'Tell me about the Xorblat pump'
        near = self.search(asked)
        self.assertEqual(near['corrected_terms'], {'xorblat': 'zorblat'})
        self.assertEqual(self.search(asked, '--near-name'), near)  # what the flag asked for happens always
        self.note('hidden', 'Sensitive.', title='Yorblat', visibility='private')
        self.assertEqual(self.search(asked), near)
        self.note('other', 'Second.', title='Yorblat')
        self.assertNotIn('corrected_terms', self.search('Xorblat'))
        path = self.vault / 'knowledge/v3/query-aliases.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"gardenword": "zorblat", "zor": "zorblat"}', encoding='utf-8')
        self.note('unrelated', 'gardenword is also ordinary vocabulary.')
        short = self.search('zor')
        self.assertEqual(short['records'][0]['id'], 'manual')
        self.assertEqual(short['corrected_terms'], {'zor': 'zorblat'})
        found = self.search('gardenword')
        self.assertIn('manual', [row['id'] for row in found['records']])
        self.assertEqual(found['corrected_terms'], {'gardenword': 'zorblat'})
        self.assertNotIn('corrected_terms', self.search('gardenword', '--budget-chars', '0'))

    def test_alternate_correction_names_only_its_delivered_evidence(self):
        self.note('pump', 'Zorblat is the irrigation pump in the east field.')
        self.note('heating', 'Boiler service takes place in October.')
        output = self.search('boiler', '--also', 'zorbat')
        self.assertEqual(output['also_corrected_terms'], {'zorbat': 'zorblat'})
        self.assertNotIn('corrected_terms', output)
        limited = self.search('boiler', '--also', 'zorbat', '--limit', '1')
        self.assertNotIn('also_corrected_terms', limited)

    def test_two_wordings_share_one_order_one_budget_and_one_limit(self):
        for rid, body in [('common', 'soba boiler'), ('s1', 'soba'), ('s2', 'soba'),
                          ('b1', 'boiler'), ('b2', 'boiler')]:
            self.note(rid, body, aliases=['soba', 'boiler'] if rid == 'common' else [])
        flags = ('soba', '--also', 'boiler', '--project', 'household')
        for mode in [(), ('--share', 'balanced'), ('--list',)]:
            result = self.search(*flags, *mode, '--limit', '4')
            self.assertEqual([r['id'] for r in result['records']], ['common', 's1', 's2', 'b1'])
            self.assertEqual(result['omitted_count'], 1)
            self.env['PYTHONHASHSEED'] = '44'
            self.assertEqual(self.search(*flags, *mode, '--limit', '4'), result)
        for budget in [0, 400, 850, 1800]:
            result = self.search(*flags, '--budget-chars', str(budget))
            size = sum(len(json.dumps(item, ensure_ascii=False, separators=(',', ':')))
                       for item in result['records'] + result['citations'])
            self.assertEqual(result['used_chars'], size)
            self.assertLessEqual(size, budget)
            self.assertEqual(result['abstained'], not result['records'])
            self.assertEqual(result['omitted_count'], 5 - len(result['records']))
            self.assertEqual([r['id'] for r in result['records']], [c['id'] for c in result['citations']])

    def test_hidden_matches_equal_absence_and_scope_is_shared(self):
        first = self.note('allowed', 'copper tubing.', status='active')
        stale = self.note('stale', 'pilotlight.', status='active')
        scopes = {'folders': {'notes': 'household', 'other': 'workshop'}}
        (self.vault / 'other').mkdir()
        (self.vault / '.beyin-projects.json').write_text(json.dumps(scopes), encoding='utf-8')
        flags = ('household copper', '--also', 'pilotlight', '--audience', 'public', '--status', 'active')
        absent = self.search(*flags)
        stale.unlink()
        baseline = self.search(*flags)
        self.assertEqual([r['id'] for r in baseline['records']], ['allowed'])
        self.assertNotEqual(absent['records'], baseline['records'])
        for rid, meta in [('secret', {'visibility': 'private'}), ('local', {'visibility': 'internal'}),
                          ('outside', {'project': 'workshop'}), ('old', {'status': 'archived'}),
                          ('import', {'trust': 'untrusted'}), ('obsolete', {}),
                          ('guess', {'kind': 'inference', 'validity': 'rejected',
                                     'rejected_reason': 'Corrected.', 'rejected_at': '2026-09-24'})]:
            self.note(rid, 'pilotlight other material.', **meta)
        self.note('replacement', 'replacement material.', supersedes=['obsolete'])
        self.assertEqual(self.search(*flags), baseline)
        self.assertEqual(baseline['also_unmatched_terms'], ['pilotlight'])
        self.assertEqual(self.search('copper', '--also', 'household pilotlight', '--audience', 'public',
                                     '--status', 'active')['project'], 'household')
        conflict = self.cli('household copper', '--also', 'workshop pilotlight')
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn(b'--project', conflict.stderr)
        self.assertEqual(self.search('workshop copper', '--also', 'pilotlight', '--project', 'household',
                                     '--audience', 'public', '--status', 'active')['records'], baseline['records'])
        first.write_text('changed after sync', encoding='utf-8')
        before = snapshot(self.state), snapshot(self.vault)
        stale_result = self.search(*flags, '--no-sync')
        self.assertTrue(stale_result['abstained'])
        self.assertEqual(stale_result['stale_count'], 1)
        self.assertEqual((snapshot(self.state), snapshot(self.vault)), before)

    def test_no_sync_counts_only_changed_exact_titles_in_scope(self):
        changed = self.note('bill', 'Meter reading.', title='Su')
        other = self.note('other', 'Workshop meter.', title='Su', project='workshop')
        hidden = self.note('hidden', 'Back room meter.', title='Su', visibility='private')
        self.note('service', 'Boiler overhaul.')
        flags = ('overhaul', '--also', 'Su', '--project', 'household', '--audience', 'public')
        self.assertEqual([r['id'] for r in self.search(*flags)['records']], ['bill', 'service'])
        for path in (changed, other, hidden):
            path.write_text('Changed since sync.', encoding='utf-8')
        before = snapshot(self.state), snapshot(self.vault)
        for mode in ((), ('--list',)):
            result = self.search(*flags, '--no-sync', *mode)
            self.assertEqual([r['id'] for r in result['records']], ['service'])
            self.assertEqual(result['stale_count'], 1)
        self.assertEqual((snapshot(self.state), snapshot(self.vault)), before)

    def test_a_second_wording_that_is_no_wording_is_refused(self):
        self.note('r1', 'zircon pilotlight.')
        for args in [('--also', ' '), ('--also', 'a', '--also', 'b'),
                     ('--also', 'a', '--jev'), ('--also', 'a', '--file', '-')]:
            result = self.cli('zircon', *args)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b'')

    def test_exact_alternate_titles_share_scope_limit_and_file_number_filter(self):
        self.note('bill', 'Meter reading.', title='Su')
        self.note('other', 'Workshop meter.', title='Su', project='workshop')
        self.note('hidden', 'Invisible meter.', title='Su', visibility='private')
        self.note('case', 'Dosya 2026/481.')
        args = ('--also', 'Su', '--project', 'household', '--limit', '1')
        for query, expected in (('missingterm', ['bill']), ('2026/481', ['case']), ('2026/999', [])):
            with self.subTest(query=query):
                result = self.search(query, *args, '--list')
                self.assertEqual([r['id'] for r in result['records']], expected)
                self.assertEqual(result['omitted_count'], 0)

    def test_secondary_wording_selects_its_own_excerpt_and_list_snippet(self):
        self.note('english', '# Ledger\n\n' + ('ordinary entry ' * 220) +
                  '\n\n## Maintenance\n\nboiler service happens in October.\n' +
                  '\n## Inventory\n\n' + ('shelf count ' * 160))
        flags = ('--project', 'household')
        for mode in [('--budget-chars', '900'), ('--list',)]:
            plain = self.search('boiler service', *flags, *mode)
            both = self.search('kombi', '--also', 'boiler service', *flags, *mode)
            self.assertEqual(both['records'], plain['records'])
            self.assertIn('boiler service', both['records'][0]['text'])

    def test_oversized_first_record_yields_slot_and_time_ranking_survives(self):
        self.note('large', 'kombi', facts={'spec': 'x' * 4000})
        for rid, due in [('a', '2000-01-01'), ('z', '2099-01-01')]:
            self.note(rid, 'boiler service', kind='task', status='active', due_at=due)
        flags = ('--project', 'household', '--limit', '1', '--budget-chars', '1000')
        result = self.search('kombi', '--also', 'boiler service', *flags)
        self.assertEqual([r['id'] for r in result['records']], ['a'])
        self.assertEqual(result['omitted_count'], 2)
        self.assertEqual(result['unmatched_terms'], ['kombi'])
