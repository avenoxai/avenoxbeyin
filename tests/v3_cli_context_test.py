"""Context must refresh source state without lifecycle hooks."""
from datetime import datetime, timezone
from contextlib import closing
import json
import hashlib
import os
import sqlite3
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import unicodedata

from v3_in_process import as_text, fresh_runtime, run_here
from v3_package_helpers import ROOT, inherited_env, snapshot


class ContextRefreshTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.source = self.vault / 'notes/decision.md'
        self.write('Initial synthetic calibration value.')

    def note(self, relative, metadata, body):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + json.dumps(metadata) + '\n---\n' + body + '\n', encoding='utf-8')

    def write(self, body, **extra):
        meta = dict(id='calibration', kind='fact', project='demo', visibility='internal')
        self.note('notes/decision.md', dict(meta, **extra), body)

    def ids(self, query, *args):
        return [r['id'] for r in self.ok('context', query, *args)['records']]

    def run_cli(self, *args, fresh=False):
        cli = ROOT / 'scripts/beyin_v3.py'
        argv = ['--vault', self.vault, '--state', self.state, *args]
        if fresh:  # PYTHONHASHSEED takes effect at interpreter startup.
            return subprocess.run([sys.executable, cli, *argv], capture_output=True, text=True,
                                  encoding='utf-8', env=inherited_env())
        return as_text(run_here(cli, argv, ROOT, inherited_env()))

    def ok(self, *args, **options):
        done = self.run_cli(*args, **options)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_a_cut_note_shows_no_part_of_a_key_while_the_secret_filter_is_on(self):
        rows = [hashlib.sha512(b'%d' % row).hexdigest()[:64] for row in range(24)]
        key = '\n'.join(['-----BEGIN RSA PRIVATE KEY-----', *rows, '-----END RSA PRIVATE KEY-----'])
        talk = 'Bakım pazar sabahı yapılır, sonra herkese yazılır. ' * 30
        for number in range(5):
            self.note(f'notes/sunucu-{number}.md', {'visibility': 'internal'},
                      '\n\n'.join([talk, key, 'Sunucu girişi bununla.', talk, 'Sunucu girişi eskiden de böyleydi.', key]))
        self.ok('preferences', '--secret-filter', 'on')
        for options in ([], ['--share', 'balanced'], ['--budget-chars', '3000'], ['--list']):
            with self.subTest(options=options):
                texts = [record['text'] for record in self.ok('context', 'sunucu girişi', *options)['records']]
                self.assertTrue(texts and all('Sunucu girişi' in text and '[REDACTED]' in text for text in texts), texts)
                self.assertEqual([row for row in rows if any(row[:9] in text or row[-9:] in text for text in texts)], [])
                self.assertIn('Bakım pazar' if '--list' not in options else 'Sunucu', texts[0])  # the rest stays

    def test_context_opt_in_filters_question_wrappers_but_keeps_topic_stems(self):
        self.write('softmax hak not')
        self.note('notes/wrapper.md', {'visibility': 'internal'}, 'Hakkında ne biliyoruz, notlarda ve neler?')
        self.ok('sync')
        query = 'softmax HAKKINDA ne BİLİYORUZ, hak not notlarda?'
        ordinary = self.ok('context', query, '--no-sync')
        self.assertIn('notes/wrapper.md', [record['source'] for record in ordinary['records']])
        filtered = self.ok('context', query, '--strip-fillers', '--no-sync')
        # Compare to the equivalent literal topical query, including homonymous stems.
        explicit = self.ok('context', 'softmax hak not', '--no-sync')
        self.assertEqual(filtered['records'], explicit['records'])
        self.assertEqual(filtered['unmatched_terms'], explicit['unmatched_terms'])
        self.assertIn('calibration', [record['id'] for record in filtered['records']])

    def write_task(self, slug, *, body='Waiting on the consulate.', **fields):
        metadata = dict(id=slug, title='Passport renewal', status='waiting', due_at='2020-11-01', visibility='internal')
        self.note(f'tasks/{slug}.md', dict(metadata, **fields), body)

    def test_unscoped_context_uses_due_date_to_break_relevance_ties(self):
        text = 'Replace the toner cartridge.'
        self.write_task('due', body=text, updated_at='2025-01-01')
        self.write_task('field-hit', body='', next_action=text, updated_at='2025-02-01')
        self.write_task('future', body=text, due_at='2099-01-01', updated_at='2025-03-01')
        records = self.ok('context', 'toner cartridge', '--list')['records']
        self.assertEqual([r['id'] for r in records], ['due', 'future', 'field-hit'])
        self.assertEqual(records[0]['score'], records[1]['score'])

    def test_unscoped_due_tie_survives_term_iteration_order(self):
        from unittest.mock import patch
        # Equal lengths and document frequencies give the same three BM25 contributions
        # in reverse order. A one-ulp difference can hide the tie on Python 3.11.
        self.source.unlink()
        self.write_task('due', body='nebula quartz quartz orbit orbit orbit orbit orbit')
        self.write_task('future', body='nebula nebula nebula nebula nebula quartz quartz orbit', due_at='2099-01-01')
        for seed in ('1', '3'):
            with self.subTest(seed=seed), patch.dict('os.environ', PYTHONHASHSEED=seed):
                records = self.ok('context', 'nebula quartz orbit', '--list', fresh=True)['records']
                self.assertEqual([r['id'] for r in records], ['due', 'future'])
                self.assertEqual(records[0]['score'], records[1]['score'])

    def test_context_retrieves_task_fields_without_overdue_boosting_a_metadata_only_match(self):
        self.write('Espresso descaling instructions: descale the machine with a descaling solution.')
        self.write_task('renew-passport', next_action='Print the descaling form.',
                        completion_criterion='Confirm the hologram is legible.')
        for flags in ((), ('--list', '--no-sync')):
            for query in ('hologram', 'espresso descaling', 'passport renewal'):
                with self.subTest(query=query, flags=flags):
                    output = self.ok('context', query, *flags)
                    expected = ['calibration'] if 'espresso' in query else []
                    self.assertEqual([r['id'] for r in output['records']], expected + ['renew-passport'])
                    self.assertEqual(output['unmatched_terms'], ['hologram'] if flags and query == 'hologram' else [])

    def test_compact_json_says_the_same_without_the_index_fields(self):
        self.write('Toner is ordered in March.', created='2026-03-02', updated='2026-04-01', supersedes=['old'],
                   local_feedback='wrong', facts={'price': '40'})
        self.write_task('toner-task', body='Order the toner.', kind='task', revision=3)
        full, compact = (self.ok('context', 'toner', '--also', 'cartridge', *flag) for flag in ((), ('--compact-json',)))
        self.assertEqual(sorted(r['id'] for r in full['records']), ['calibration', 'toner-task'])
        for whole, shown in zip(full['records'], compact['records'], strict=True):
            self.assertEqual(shown, {k: whole[k] for k in shown})
            left = {'source_sha256', 'visibility', 'supersedes', 'local_feedback', 'facts', 'revision'}
            left -= {'revision'} if whole['id'] == 'toner-task' else {'facts'}  # task-update asks for the revision
            self.assertEqual(whole.keys() - shown.keys(), left & whole.keys())
        self.assertEqual({k: v for k, v in full.items() if k not in ('records', 'citations', 'used_chars', 'budget_chars')},
                         {k: v for k, v in compact.items() if k != 'records'})  # counts of nothing stay, they are documented
        nothing = self.ok('context', 'zeppelin', '--compact-json')
        self.assertEqual((nothing['records'], nothing['abstained'], nothing['omitted_count']), ([], True, 0))

    def test_compact_json_spends_the_budget_on_the_notes_it_prints(self):
        for i in range(12):
            self.note(f'notes/toner{i}.md', dict(id=f'toner{i}', visibility='internal'),
                      f'Toner {i} is ordered. ' + 'The printer stands in the hall. ' * 60)
        for budget, least in ((2000, 1700), (8000, 7600)):
            with self.subTest(budget=budget):
                answer = self.ok('context', 'toner', '--compact-json', '--budget-chars', str(budget))
                size = len(json.dumps(answer['records'], ensure_ascii=False, separators=(',', ':')))
                self.assertTrue(least < size <= budget + 2 + len(answer['records']), size)
        self.assertEqual(len(answer['records']), 10)
        self.assertEqual(len(self.ok('context', 'toner')['records']), 5)

    def test_context_task_field_search_respects_visibility_and_secret_screening(self):
        self.ok('preferences', '--secret-filter', 'on')
        token_suffix = 'syntheticonly' * 3
        self.write_task('private-task', visibility='private', next_action='xylophone')
        self.write_task('public-task', completion_criterion='Proof includes sk-' + token_suffix)
        self.ok('sync')
        for query in ('xylophone', token_suffix):
            with self.subTest(query=query):
                output = self.ok('context', query, '--no-sync')
                self.assertEqual(output['records'], [])
                self.assertEqual(output['unmatched_terms'], [query])
        output = self.ok('context', 'proof', '--no-sync')
        self.assertEqual([record['id'] for record in output['records']], ['public-task'])
        self.assertNotIn(token_suffix, json.dumps(output))

    def test_the_words_of_a_wallet_in_the_facts_are_masked_in_every_answer(self):
        words = 'abandon ability able about above absent absorb abstract absurd abuse access accident'.split()
        for facts in ({'kurtarma_kelimeleri': words}, {'kurtarma_kelimeleri': ' '.join(words)},
                      {f'kelime{at}': word for at, word in enumerate(words, 1)}):
            with self.subTest(facts=facts):
                self.write('Ledger in the drawer.', title='Calibration wallet', supersedes=['notes/abandon.md'],
                           facts=dict(facts, place='drawer'))
                self.ok('preferences', '--secret-filter', 'off')
                before = self.ok('context', 'calibration')['records'][0]
                self.assertEqual(before['facts'], dict(facts, place='drawer'))
                self.ok('preferences', '--secret-filter', 'on')
                shown = self.ok('context', 'calibration')['records'][0]
                self.assertEqual({k: v for k, v in shown.items() if k != 'facts'},
                                 {k: v for k, v in before.items() if k != 'facts'})
                self.assertEqual((shown['facts'].keys(), shown['facts']['place']), (before['facts'].keys(), 'drawer'))
                for answer in (shown['facts'], self.ok('history', 'calibration')):
                    self.assertFalse([word for word in words[1:] if word in json.dumps(answer)])

    def test_every_answer_but_note_read_is_masked_and_a_filter_that_cannot_run_stops_first(self):
        key = 'ghp_' + 'A1b2' * 9
        self.write('Calibration token ' + key + '.', title='Calibration ' + key)
        before = self.ok('context', 'calibration')
        self.assertIn(key, before['records'][0]['text'])
        self.ok('preferences', '--secret-filter', 'on')
        shown = self.ok('context', 'calibration')['records'][0]
        self.assertEqual((shown['text'].strip(), shown['title']), ('Calibration token [REDACTED].', 'Calibration [REDACTED]'))
        self.assertEqual({k: shown[k] for k in ('id', 'source', 'source_sha256')},
                         {k: before['records'][0][k] for k in ('id', 'source', 'source_sha256')})
        self.assertNotIn(key, json.dumps(self.ok('history', 'calibration')))
        self.assertIn(key, self.ok('note-read', 'notes/decision.md')['content'])  # note-edit compares this text
        self.write_task('t1', revision=1, status='active')
        self.ok('sync')
        (self.state / 'secret-patterns.txt').write_text('abc\n', encoding='utf-8')
        task = self.vault / 'tasks/t1.md'
        saved = snapshot(self.vault)
        for command in (('context', 'calibration'), ('doctor',), ('sync',)):
            refused = self.run_cli(*command)
            self.assertEqual(refused.returncode, 1)
            self.assertIn('secret-patterns.txt', refused.stderr)
        self.assertEqual(snapshot(self.vault), saved)
        (self.state / 'secret-patterns.txt').write_text('abcd\n', encoding='utf-8')
        (self.state / 'secret-patterns.txt').chmod(0)
        if not os.access(self.state / 'secret-patterns.txt', os.R_OK):  # Windows and root read it all the same
            for command in (('context', 'calibration'), ('sync',)):
                error = json.loads(self.run_cli(*command).stderr)
                self.assertEqual(Path(error['file']).name, 'secret-patterns.txt')
                self.assertIn('okuma iznini geri verin', error['hint'])
        self.ok('note-read', 'notes/decision.md')
        self.ok('preferences', '--interval-minutes', '5')  # a setting that was written is not reported as a failure
        self.ok('preferences', '--secret-filter', 'off')
        self.assertIn(key, json.dumps(self.ok('context', 'calibration')))

    def test_explicit_typo_diagnostics_report_the_expansion_used_by_search(self):
        self.write('Zorblat pump manual. Operating pressure is 4 bar.')
        for query, flags, unmatched, correction in (
                ('Tell me about the Zorbat pump', (), ['me', 'zorbat'], {'zorbat': 'zorblat'}),
                ('ZORBALT', ('--no-sync',), ['zorbalt'], {'zorbalt': 'zorblat'}),
                ('Zorblatt', ('--list',), ['zorblatt'], {'zorblatt': 'zorblat'}),
                ('Zorblat', (), [], None),
                ('Zorblat Zorbat', (), ['zorbat'], None),
                ('Sorblat', (), ['sorblat'], {'sorblat': 'zorblat'}),  # no note knows the word: one letter off is a typo
                ('Vexnor', (), ['vexnor'], None)):
            with self.subTest(query=query, flags=flags):
                output = self.ok('context', query, *flags)
                ids = [] if query == 'Vexnor' else ['calibration']
                self.assertEqual([r['id'] for r in output['records']], ids)
                self.assertEqual(output['abstained'], not ids)
                self.assertEqual(output['unmatched_terms'], unmatched)
                self.assertEqual(output.get('corrected_terms'), correction)

    def test_explicit_typo_diagnostics_abstain_on_competing_search_terms(self):
        self.write('Zorblat pump manual.')
        second = self.vault / 'notes/service.md'
        second.write_text('Zorbast pump manual.', encoding='utf-8')
        for limit in ('1', '2'):
            output = self.ok('context', 'Zorbat', '--limit', limit)
            self.assertEqual(len(output['records']), int(limit))
            self.assertNotIn('corrected_terms', output)

    def test_explicit_typo_diagnostics_require_delivered_evidence(self):
        self.write('pump ' * 2000 + ' Zorblat truncated')
        query = 'pump Zorbat truncatd'
        clipped = self.ok('context', query, '--budget-chars', '1500')
        self.assertEqual([r['id'] for r in clipped['records']], ['calibration'])
        self.assertTrue(clipped['records'][0]['text_truncated'])
        # The excerpt is cut around the word that was meant, and only what it shows is named.
        self.assertIn('Zorblat', clipped['records'][0]['text'])
        self.assertEqual(clipped['corrected_terms'], {'zorbat': 'zorblat', 'truncatd': 'truncated'})
        empty = self.ok('context', query, '--budget-chars', '0')
        self.assertTrue(empty['abstained'])
        self.assertNotIn('corrected_terms', empty)

    def test_explicit_typo_diagnostics_require_a_scored_and_selected_expansion(self):
        for chart, manual, expected in (('', 'Zorblat', None), ('Zorblat', 'Zorblat', {'zorbat': 'zorblat'}),
                                        ('Zorblat', 'Zorbat', None)):
            self.write('Operating limits. ' + chart, id='chart', title='Pressure chart')
            self.note('notes/manual.md', {}, manual + ' manual.')
            output = self.ok('context', 'Pressure chart Zorbat', '--limit', '1')
            self.assertEqual([r['id'] for r in output['records']], ['chart'])
            self.assertEqual(output.get('corrected_terms'), expected)

    def test_explicit_typo_diagnostics_use_visible_alias_spelling(self):
        self.write('Pump operating pressure.', title='Manual', aliases=['Zorblatlar'])
        full = self.ok('context', 'Zorbat')
        self.assertEqual(full['corrected_terms'], {'zorbat': 'zorblatlar'})
        listed = self.ok('context', 'Zorbat', '--list')
        self.assertEqual([r['id'] for r in listed['records']], ['calibration'])
        self.assertNotIn('aliases', listed['records'][0])
        self.assertNotIn('corrected_terms', listed)

    def test_private_note_matches_and_typos_are_indistinguishable_from_absence(self):
        # #959 Even the empty response must not reveal private vocabulary.
        self.write('Pump operating pressure. Synthetic supplier.')
        query = ('greenhouse heating paraffin heater', '--limit', '3')
        cases = [query, (*query, '--list'),
                 ('pump Zorbat',), ('melamin supplier',), ('melamin supplier', '--budget-chars', '0')]
        before = [self.run_cli('context', *args).stdout for args in cases]
        self.assertTrue(json.loads(before[0])['abstained'])
        self.assertEqual(json.loads(before[2])['records'][0]['id'], 'calibration')
        self.assertEqual(json.loads(before[3])['unmatched_terms'], ['melamin'])
        self.assertEqual(json.loads(before[4])['unmatched_terms'], ['melamin', 'supplier'])
        for visibility in ('private', 'internal'):
            meta = dict(id='hidden', kind='fact', title='Greenhouse heating plan', visibility=visibility)
            self.note('notes/greenhouse-plan.md', meta,
                      'The greenhouse heating uses a paraffin heater in winter. Zorblat pump manual. Melamin supplier.')
            if visibility == 'private':
                for args, baseline in zip(cases, before):
                    self.assertEqual(self.run_cli('context', *args).stdout, baseline)
            else:
                self.assertIn('hidden', self.ids(*cases[0]))

    def test_unmatched_terms_do_not_use_clipped_text(self):
        # The excerpt shows the place with two of the words; the third stands far behind it, and there is no room for both.
        self.write('supplier melamin\n' + 'delivery ' * 2000 + ' zircon')
        output = self.ok('context', 'supplier melamin zircon', '--budget-chars', '1000')
        self.assertTrue(output['records'][0]['text_truncated'])
        self.assertNotIn('zircon', output['records'][0]['text'])
        self.assertEqual(output['unmatched_terms'], ['zircon'])

    def test_unmatched_terms_use_visible_text_and_metadata(self):
        self.write('İTHAL supplier\nzircon\tproduct\n', title='zinc', aliases=['cobalt'], facts={'metal': 'copper\nnickel'})
        query = 'ithal supplier zircon product zinc cobalt copper nickel and melamin melamin'
        for flags in ((), ('--no-sync',)):
            output = self.ok('context', query, *flags)
            self.assertEqual([r['id'] for r in output['records']], ['calibration'])
            self.assertEqual(output['unmatched_terms'], ['melamin'])

    def test_unmatched_terms_know_the_file_name_and_the_project(self):
        self.note('notes/Kombi bakımı.md', {'project': 'yazlık'}, 'Ahmet Usta her kasım gelir.')
        for query, missing in (('kombi bakımı', []), ('kombi bakımını', []), ('yazlık kombi borusu', ['borusu'])):
            with self.subTest(query=query):
                output = self.ok('context', query)
                self.assertEqual([r['source'] for r in output['records']], ['notes/Kombi bakımı.md'])
                self.assertEqual(output['unmatched_terms'], missing)

    def test_external_edit_refreshes_without_hook(self):
        self.ok('sync')
        self.write('Current synthetic calibration value CHANGED.')
        output = self.ok('context', 'synthetic calibration', '--project', 'demo')
        self.assertIn('CHANGED', output['records'][0]['text'])
        self.assertNotIn('Initial', json.dumps(output))

    def test_no_sync_source_cli_does_not_create_bytecode(self):
        self.ok('sync')
        checkout = self.root / 'read-only checkout'
        for name in ('scripts/beyin_v3.py', *('template/.claude/scripts/beyin_v3' + part + '.py' for part in (
                '', '_search', '_passage', '_evidence', '_files', '_index', '_companion', '_source_paths'))):
            target = checkout / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        # The standalone reader still enforces folder privacy on an older persisted row.
        private = self.vault / 'notes/Özel/decision.md'
        private.parent.mkdir()
        private.write_text('synthetic calibration PRIVATE_CANARY', encoding='utf-8')
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            payload = json.loads(db.execute('SELECT payload FROM records WHERE id=?', ('calibration',)).fetchone()[0])
            payload.update(id='private-old-row', source='notes/Özel/decision.md',
                           text=private.read_text(encoding='utf-8'),
                           source_sha256=hashlib.sha256(private.read_bytes()).hexdigest())
            db.execute('INSERT INTO records VALUES (?,?)', (payload['id'], json.dumps(payload)))
        before = snapshot(checkout), snapshot(self.vault), snapshot(self.state)
        env = inherited_env()
        env.pop('PYTHONDONTWRITEBYTECODE', None)
        env.pop('PYTHONPYCACHEPREFIX', None)
        result = subprocess.run(
            [sys.executable, str(checkout / 'scripts/beyin_v3.py'),
             '--vault', str(self.vault), '--state', str(self.state),
             'context', 'synthetic calibration', '--no-sync'],
            env=env, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([r['id'] for r in json.loads(result.stdout)['records']], ['calibration'])
        self.assertEqual((snapshot(checkout), snapshot(self.vault), snapshot(self.state)), before)

    def test_no_sync_missing_runtime_and_jev_rejection_do_not_write(self):
        missing = self.root / 'missing runtime'
        for extra in ([], ['--jev']):
            with self.subTest(extra=extra):
                before = snapshot(self.vault)
                result = subprocess.run(
                    [sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
                     '--vault', str(self.vault), '--state', str(missing),
                     'context', 'synthetic calibration', '--no-sync', *extra],
                    capture_output=True, text=True, encoding='utf-8')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')
                self.assertIn('cannot be combined' if extra else 'not initialized', result.stderr)
                self.assertFalse(missing.exists())
                self.assertEqual(snapshot(self.vault), before)

    def test_context_serves_fresh_healthy_subset_with_explicit_degraded_warning(self):
        self.ok('sync')
        healthy = self.vault/'notes/healthy.md'
        healthy.write_text('Current healthy nebula calibration note.\n', encoding='utf-8')
        self.source.write_text('---\nunsupported:\n  nested:\n    deeper: metadata\n---\nChanged source', encoding='utf-8')
        output = self.ok('context', 'nebula calibration')
        self.assertTrue(output['partial'])
        sync = output['source_sync']
        self.assertEqual((sync['status'], sync['warning_count']), ('degraded', 1))
        self.assertEqual(Path(sync['warnings'][0]['source']).parts, ('notes', 'decision.md'))
        self.assertEqual([r['source'] for r in output['records']], ['notes/healthy.md'])
        self.assertNotIn('Initial', json.dumps(output))

    def test_conflict_never_returns_stale_results(self):
        self.ok('sync')
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'template/.claude/scripts'))
        from beyin_v3_sync import SyncEngine
        engine = SyncEngine(self.vault, self.state)
        engine.store.ingest({'id': 'taken', 'text': 'Another writer.', 'source': 'notes/decision.md'})
        (self.vault/'notes/taken.md').write_text('---\nid: taken\n---\nSynthetic calibration note.\n', encoding='utf-8')

        for args in (('history', 'calibration'), ('context', 'synthetic calibration')):
            with self.subTest(args=args):
                result = self.run_cli(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')
                self.assertIn('conflict', result.stderr.lower())

    def test_a_copied_note_leaves_context_without_a_stale_result(self):
        self.ok('sync')
        self.note('notes/other.md', {}, 'Synthetic calibration of another note.')
        (self.vault / 'notes/duplicate.md').write_bytes(self.source.read_bytes())
        report = self.ok('context', 'synthetic calibration')
        self.assertEqual([row['source'] for row in report['records']], ['notes/other.md'])
        self.assertEqual(report['source_sync']['status'], 'degraded')

    def test_untrusted_rejected_and_whole_word_markers(self):
        notes = {
            'kept': 'kind: preference', 'custom-kind': 'kind: untrusted-source-review',
            'custom-status': 'kind: preference\nstatus: rejected-then-approved',
            'durum-untrusted': 'durum: Untrusted', 'durum-rejected': 'kind: preference\ndurum: Rejected',
            'kind-upper': 'kind: Preference\nstatus: Rejected', 'pref-upper': 'kind: preference\nstatus: Rejected',
            'status-upper': 'status: Untrusted', 'trust-upper': 'trust: Untrusted', 'untrusted': 'kind: Untrusted',
            'victim': 'kind: fact', 'hijack': 'kind: UNTRUSTED\nsupersedes: victim',
            'inference': 'kind: Inference\nvalidity: rejected\nrejected_reason: Wrong.\nrejected_at: 2026-09-24T10:00:00Z',
        }
        for name, front in notes.items():
            (self.vault / f'notes/{name}.md').write_text(
                f'---\nid: {name}\n{front}\n---\nSynthetic okapi marmalade {name}.\n', encoding='utf-8')
        self.assertEqual(self.ok('sync')['status'], 'succeeded')
        self.assertCountEqual(self.ids('okapi marmalade', '--no-sync', '--limit', '20'),
                              ['custom-kind', 'custom-status', 'kept', 'victim'])
        self.assertEqual(self.ok('doctor')['validity']['ignored_rejection_count'], 0)
        self.assertEqual(self.ok('history', 'inference')[-1]['record']['rejected_at'], '2026-09-24T10:00:00Z')

    def test_doctor_reports_rejection_on_a_note_without_inference_kind(self):
        rejection = {'validity': 'rejected', 'rejected_reason': 'User corrected this.', 'rejected_at': '2026-09-24'}
        for name, kind in (('plain', None), ('fact', 'fact'), ('inference', 'inference')):
            metadata = dict(rejection, id=name, **({'kind': kind} if kind else {}))
            self.note(f'notes/{name}.md', metadata, f'User prefers {name} diagrams.')
        self.ok('sync')
        report = self.ok('doctor')
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual(report['validity']['ignored_rejection_count'], 2)
        self.assertEqual([(row['id'], row['kind']) for row in report['validity']['ignored_rejections']],
                         [('fact', 'fact'), ('plain', 'note')])

    rejected = {'kind': 'inference', 'validity': 'rejected', 'rejected_reason': 'User corrected this.',
                'rejected_at': '2026-09-24'}

    def test_doctor_lists_current_notes_that_link_to_a_rejected_inference(self):
        write, rejected = self.note, self.rejected
        write('profile/amber.md', dict(rejected, id='amber'), 'Synthetic user prefers amber diagrams.')
        write('profile/teal.md', {'id': 'teal', 'kind': 'inference'}, 'Synthetic user prefers teal diagrams.')
        write('profile/olive.md', dict(rejected, id='olive'), 'Synthetic user prefers olive diagrams.')
        write('archive/olive.md', {'id': 'olive-old'}, 'An older olive note with the same file name.')
        write('notes/wiki.md', {'id': 'wiki'}, 'Diagram choice.\n\n## Support\n\n- [[amber|the amber note]]')
        write('projects/plan.md', {'id': 'plan'}, 'Plan rests on [amber](../profile/amber.md#claim).')
        write('notes/current.md', {'id': 'current'}, 'Rests on [[teal]] and [web](https://example.com/amber.md).')
        write('notes/replacement.md', {'id': 'replacement', 'supersedes': ['[[amber]]']}, 'Replaces [[amber]].')
        write('notes/retired.md', {'id': 'retired', 'status': 'archived'}, 'Old plan, cited [[amber]].')
        write('notes/unsure.md', {'id': 'unsure'}, 'Cites [[olive]] by a name two notes share.')
        # macOS/iCloud can store a file name decomposed (NFD) while a typed link is composed (NFC).
        write(unicodedata.normalize('NFD', 'profil/Çıkarım Özeti.md'), dict(rejected, id='ozet'), 'Synthetic claim.')
        write('notes/typed.md', {'id': 'typed'}, 'Rests on [[çıkarım özeti]].')
        write('notes/angle.md', {'id': 'angle'}, 'Rests on [claim](<../profil/Çıkarım Özeti.md>).')
        # The old plan is retired by the new one through supersedes, not by a status word.
        write('notes/old-plan.md', {'id': 'old-plan'}, 'Old plan cited [[Çıkarım Özeti]].')
        write('notes/new-plan.md', {'id': 'new-plan', 'supersedes': ['[[old-plan]]']}, 'New plan, no claim.')
        write('profile/Toplanti (eski).md', dict(rejected, id='eski'), 'Synthetic claim.')
        link = '[a](../profile/Toplanti%20(eski).md)'
        write('notes/prose.md', {'id': 'prose'}, 'Rests on ' + link + '.')
        write('notes/fenced.md', {'id': 'fenced'}, 'Example:\n\n```md\n' + link + '\n```')
        write('notes/inline.md', {'id': 'inline'}, 'Write `' + link + '` like this.')
        write('notes/escaped.md', {'id': 'escaped'}, 'Plain text \\' + link + '.')
        self.assertEqual(self.ok('sync')['status'], 'succeeded')
        report = self.ok('doctor')
        validity = report['validity']
        self.assertEqual(validity['rejected_dependent_count'], 5)
        self.assertCountEqual([(row['source'], row['link']) for row in validity['rejected_dependents']],
                              [('notes/wiki.md', '[[amber|the amber note]]'),
                               ('projects/plan.md', '[amber](../profile/amber.md#claim)'),
                               ('notes/prose.md', link), ('notes/typed.md', '[[çıkarım özeti]]'),
                               ('notes/angle.md', '[claim](<../profil/Çıkarım Özeti.md>)')])
        self.assertEqual(sum(r['rejected_source'] == 'profile/amber.md' for r in validity['rejected_dependents']), 2)
        self.assertEqual([(row['source'], row['candidates']) for row in validity['ambiguous_rejected_links']],
                         [('notes/unsure.md', ['archive/olive.md', 'profile/olive.md'])])
        # A citation can be legitimate (it may explain why the claim fell): listed, never a health failure.
        self.assertEqual(validity['ignored_rejection_count'], 0)
        self.assertNotEqual(report['status'], 'needs_attention')

    def test_review_dates_ignore_cleared_templated_and_retired_notes(self):
        for name, value in [('old', '2020-01-05'), ('time', '2020-03-01T10:00:00Z'), ('later', '2999-01-01'),
                            ('typo', '2026-13-40'), ('number', 20200105), ('junk', '2020-01-05Tlater')]:
            self.note(f'notes/{name}.md', dict(id=name, review_at=value), name)
        for name, extra in [('archived', dict(status='archived')), ('rejected', self.rejected), ('retired', {})]:
            self.note(f'notes/{name}.md', dict(id=name, review_at='2020-01-05', **extra), name)
        self.note('notes/new.md', dict(supersedes=['[[retired]]']), 'New.')
        for name, value in (('cleared', ''), ('template', ' {{date:YYYY-MM-DD}}')):
            self.source.with_name(name + '.md').write_text(f'---\nid: {name}\nreview_at:{value}\n---\nIdea.\n')
        self.assertEqual(self.ok('sync')['status'], 'succeeded')
        report = self.ok('doctor')
        review = report['review']
        self.assertEqual([(row['id'], row['review_at']) for row in review['due']],
                         [('old', '2020-01-05'), ('time', '2020-03-01')])
        self.assertGreater(review['due'][0]['days_overdue'], review['due'][1]['days_overdue'])
        self.assertCountEqual([row['id'] for row in review['invalid']], ['junk', 'number', 'typo'])
        self.assertNotEqual(report['status'], 'needs_attention')
        with fresh_runtime(ROOT, inherited_env(), ROOT / 'scripts'):
            sys.path.append(str(ROOT / 'template/.claude/scripts'))  # beyin_v3_human, as beside an installed beyin.py
            from beyin_entry import human_result
            human = human_result(report, 'doctor')
        self.assertIn('notes/old.md (', human)
        self.assertIn('notes/typo.md', human)

    def test_history_syncs_edits_and_keeps_deleted_audit_trail(self):
        def write(name, **metadata):
            self.note(f'notes/{name}.md', dict(id=name, kind='inference', **metadata), f'User prefers {name} diagrams.')
        write('amber', validity='current')
        write('teal', validity='current')
        self.assertIn('amber', self.ids('amber diagrams'))
        write('amber', validity='rejected', rejected_reason='User corrected this inference.', rejected_at='2026-09-24')
        events = self.ok('history', 'amber')
        self.assertEqual([e['event_type'] for e in events], ['ingest', 'update'])
        self.assertEqual([e['record']['validity'] for e in events], ['current', 'rejected'])
        before = snapshot(self.vault), snapshot(self.state)
        for extra in ([], ['--status', 'rejected']):
            self.assertNotIn('amber', self.ids('amber diagrams', '--no-sync', *extra))
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)
        (self.vault / 'notes/amber.md').unlink()
        self.assertEqual([e['event_type'] for e in self.ok('history', 'amber')], ['ingest', 'update', 'delete'])
        # and history shows the drop instead of an empty list.
        write('teal', validity='rejected', rejected_at='2026-09-24')
        events = self.ok('history', 'teal')
        self.assertEqual([e['event_type'] for e in events], ['ingest', 'delete'])
        self.assertEqual(events[-1]['record']['validity'], 'current')
        self.assertNotIn('teal', self.ids('teal diagrams', '--no-sync'))
        self.note('notes/private.md', dict(id='hidden', visibility='private'), 'Synthetic private canary.')
        self.ok('sync')
        self.source.with_name('private.md').unlink()
        self.assertEqual(self.ok('history', 'hidden'), [])

    def test_recap_with_since_and_until_filters_correctly(self):
        out = self.ok('recap', '--since', '2026-09-20', '--until', '2026-09-24T12:00:00Z')
        # from/through stay dates, as in the --days window: the local calendar day of each bound.
        self.assertEqual(out['from'], '2026-09-20')
        self.assertEqual(out['through'], datetime(2026, 9, 24, 12, tzinfo=timezone.utc).astimezone().date().isoformat())
        self.assertEqual(out['timezone'], 'local')

    def test_invalid_recap_dates_exit_cleanly(self):
        for args, problem in ((['--since', 'invalid-date'], 'invalid date format'),
                              (['--since', '2026-09-20', '--until', '2026-09-10'], 'must not be after')):
            with self.subTest(args=args):
                result = self.run_cli('recap', *args)
                self.assertEqual((result.returncode, result.stdout), (2, ''))
                self.assertIn(problem, result.stderr)


if __name__ == '__main__':
    unittest.main()
