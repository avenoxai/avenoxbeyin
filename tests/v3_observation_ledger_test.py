#!/usr/bin/env python3
"""Pending observations in a machine-local ledger, the user's decisions as notes (Refs #94).

`observation add` keeps what the user showed in a session (the agent's one-line reading and the
user's exact words) as a pending row of `state/observations.jsonl`. `observation approve` or
`reject` writes one ordinary `kind: inference` note under notes/gozlemler/ and then appends the
decision row. No receipt changes. Synthetic vaults only: the engine tests run in process, the
CLI tests go through the installed public entry point.
"""
from contextlib import closing
import errno
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'

SESSION = hashlib.sha256(b'synthetic-client-session').hexdigest()[:24]
QUOTE = 'Please never send the weekly digest before Monday noon'
TEXT = 'Prefers the weekly digest after Monday noon'
OTHER_TEXT = 'Wants plain words, no jargon'
OTHER_QUOTE = 'Stop using jargon with me'
FOLDER = 'notes/gozlemler'
LEDGER = 'observations.jsonl'


def observation_id(session, kind, text, quote):
    return 'o-' + hashlib.sha256('\u0000'.join((session, kind, text, quote)).encode('utf-8')).hexdigest()[:12]


class EngineCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-observation-ledger-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'Synthetic Vault'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/task.md').write_text('# Synthetic task\n', encoding='utf-8')
        self.state = self.root / 'state'
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        import beyin_v3_sync
        self.sync_module = beyin_v3_sync
        self.engine = beyin_v3_sync.SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
        self.engine.sync()
        import beyin_v3_observations
        self.observations = beyin_v3_observations

    def add(self, kind='tendency', text=TEXT, quote=QUOTE, session=SESSION):
        return self.observations.add(self.vault, self.state, session, kind, text, quote)

    def listed(self, include_decided=False):
        return self.observations.list_items(self.vault, self.state, include_decided=include_decided)

    def decide(self, ident, decision, reason=None):
        """The user's decision as the CLI passes it: an approval names the code list shows for that row."""
        confirm = None
        if decision == 'approve':
            shown = {item['id']: item['confirm'] for item in self.listed(include_decided=True)}
            confirm = shown.get(ident)
        return self.observations.decide(self.engine, ident, decision, reason=reason, confirm=confirm)

    def rows(self):
        path = self.state / LEDGER
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]

    def decision_notes(self):
        folder = self.vault / FOLDER
        return sorted(path.relative_to(self.vault).as_posix() for path in folder.glob('*.md')) if folder.is_dir() else []

    def record(self, source):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id WHERE m.source=?',
                             (source,)).fetchone()
        return json.loads(row[0]) if row else None


class AddTest(EngineCase):
    def test_add_appends_one_pending_row_and_the_same_input_is_unchanged(self):
        ident = observation_id(SESSION, 'tendency', TEXT, QUOTE)
        self.assertEqual(self.add(), {'status': 'added', 'id': ident, 'decision': 'pending'})
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(list(row), ['id', 'session', 'type', 'text', 'quote', 'created_at', 'status', 'note'])
        self.assertEqual({k: v for k, v in row.items() if k != 'created_at'},
                         {'id': ident, 'session': SESSION, 'type': 'tendency', 'text': TEXT, 'quote': QUOTE,
                          'status': 'pending', 'note': None})
        self.assertIsNotNone(self.sync_module.datetime.fromisoformat(row['created_at']).tzinfo)
        before = (self.state / LEDGER).read_bytes()
        self.assertEqual(self.add(), {'status': 'unchanged', 'id': ident, 'decision': 'pending'})
        self.assertEqual((self.state / LEDGER).read_bytes(), before)
        listed = self.listed()
        self.assertEqual([(i['id'], i['type'], i['text'], i['quote'], i['decision'], i['note']) for i in listed],
                         [(ident, 'tendency', TEXT, QUOTE, 'pending', None)])
        self.assertRegex(listed[0]['date'], r'^\d{4}-\d{2}-\d{2}$')
        # Another session, type, text or quote is another observation.
        other = hashlib.sha256(b'other-session').hexdigest()[:24]
        self.assertEqual(self.add(session=other)['status'], 'added')
        self.assertEqual(self.add(kind='reaction')['status'], 'added')
        self.assertEqual(len(self.rows()), 3)
        # No vault file and no receipt: the ledger is state.
        self.assertFalse((self.vault / FOLDER).exists())
        self.assertFalse((self.vault / 'receipts').exists())

    def test_line_breaks_in_the_quote_fold_to_one_space(self):
        result = self.add(quote='Please never send\r\n\r\nthe weekly digest before\x85Monday\vnoon')
        folded = 'Please never send the weekly digest before Monday noon'
        self.assertEqual(result['id'], observation_id(SESSION, 'tendency', TEXT, folded))
        self.assertEqual(self.rows()[0]['quote'], folded)
        self.assertEqual(self.add(quote=folded)['status'], 'unchanged')

    def test_invalid_input_is_refused_and_nothing_is_written(self):
        cases = [
            dict(kind='opinion'), dict(kind=None), dict(text=''), dict(text='   '), dict(text='two\nlines'),
            dict(text='x' * 301), dict(quote=''), dict(quote=' \r\n '), dict(quote='y' * 501),
            dict(session='not-a-session-key'), dict(session=SESSION.upper()), dict(session=''),
            dict(text='broken \udc80 text'), dict(quote='broken \ud83d quote'), dict(text=7),
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.add(**case)
        self.assertFalse((self.state / LEDGER).exists())
        # The limits are inclusive.
        self.assertEqual(self.add(text='x' * 300, quote='y' * 500)['status'], 'added')

    def test_secret_in_the_original_or_the_folded_text_is_refused(self):
        # Matches the detector only before folding: the header value must end the line.
        original_only = 'Use authorization: apikey Zq7Yw3Vb9Tx2\r\nwhen you call it'
        # Matches only after folding: a custom literal with a space.
        (self.state / 'secret-patterns.txt').write_text('violet harbor\n', encoding='utf-8')
        folded_only = 'the phrase violet\nharbor opens it'
        for case in (dict(quote=original_only), dict(quote=folded_only), dict(text='token ghp_' + 'A1b2C3d4' * 4)):
            with self.subTest(case=case):
                with self.assertRaises(ValueError) as caught:
                    self.add(**case)
                self.assertEqual(str(caught.exception), 'observation contains a secret')
        self.assertFalse((self.state / LEDGER).exists())

    def test_the_51st_pending_observation_is_refused_until_one_is_decided(self):
        first = None
        for number in range(50):
            result = self.add(text=f'Synthetic reading {number}')
            first = first or result['id']
        before = (self.state / LEDGER).read_bytes()
        with self.assertRaises(ValueError) as caught:
            self.add(text='Synthetic reading 50')
        self.assertEqual(str(caught.exception), 'at most 50 observations can wait for a decision')
        self.assertEqual((self.state / LEDGER).read_bytes(), before)
        # A repeat of a waiting one is still answered.
        self.assertEqual(self.add(text='Synthetic reading 0')['status'], 'unchanged')
        self.decide(first, 'approve')
        self.assertEqual(self.add(text='Synthetic reading 50')['status'], 'added')

    def test_a_torn_last_line_is_skipped_and_the_next_row_starts_on_its_own_line(self):
        kept = self.add()['id']
        ledger = self.state / LEDGER
        with ledger.open('ab') as handle:
            handle.write(b'{"id": "o-0123456789ab", "session": "' + SESSION.encode() + b'", "type": "tend')
        self.assertEqual([item['id'] for item in self.listed()], [kept])
        added = self.add(text=OTHER_TEXT, quote=OTHER_QUOTE)['id']
        self.assertEqual([item['id'] for item in self.listed()], [kept, added])
        lines = ledger.read_bytes().split(b'\n')
        self.assertEqual(lines[-1], b'')
        self.assertEqual(json.loads(lines[-2])['id'], added)
        self.assertTrue(lines[1].endswith(b'"tend'))


    def test_a_torn_multibyte_line_and_foreign_rows_never_hide_a_valid_row(self):
        kept = self.add(text='Prefers Turkish words: şimdi')['id']
        ledger = self.state / LEDGER
        with ledger.open('ab') as handle:
            handle.write('{"id": "o-0123456789ab", "text": "ş'.encode('utf-8')[:-1])
        self.assertEqual([item['id'] for item in self.listed()], [kept])
        with ledger.open('ab') as handle:
            handle.write(b'\n' + json.dumps({'id': kept}).encode() + b'\n')
            row = dict(self.observations._rows(self.state)[kept], text='Other words', status='approved')
            handle.write(json.dumps(row).encode() + b'\n')
        listed = self.listed()
        self.assertEqual([(item['id'], item['text'], item['decision']) for item in listed],
                         [(kept, 'Prefers Turkish words: şimdi', 'pending')])
        self.assertEqual(self.decide(kept, 'approve')['status'], 'written')

    def test_an_id_collision_is_refused_not_reported_as_a_repeat(self):
        first = self.add()['id']
        with mock.patch.object(self.observations, '_identity', return_value=first):
            with self.assertRaisesRegex(ValueError, 'collision'):
                self.add(text=OTHER_TEXT, quote=OTHER_QUOTE)
        self.assertEqual([(row['text'], row['quote']) for row in self.rows()], [(TEXT, QUOTE)])


class DecisionTest(EngineCase):
    def test_approve_writes_the_decision_note_then_the_ledger_row(self):
        ident = self.add()['id']
        other = self.add(kind='correction', text=OTHER_TEXT, quote=OTHER_QUOTE)['id']
        result = self.decide(ident, 'approve')
        source = f'{FOLDER}/{ident}.md'
        self.assertEqual((result['status'], result['decision'], result['id'], result['source']),
                         ('written', 'approved', ident, source))
        self.assertEqual(result['source_sync']['status'], 'succeeded')
        self.assertEqual(self.decision_notes(), [source])
        raw = (self.vault / source).read_bytes()
        self.assertEqual(result['sha256'], hashlib.sha256(raw).hexdigest())
        metadata, _ = self.sync_module.parse(raw.decode('utf-8'))
        approved_at = metadata['approved_at']
        self.assertIsNotNone(self.sync_module.datetime.fromisoformat(approved_at).tzinfo)
        expected = self.sync_module.render(
            {'kind': 'inference', 'validity': 'current', 'approved_at': approved_at, 'observation_type': 'tendency',
             'observation_of': ident, 'evidence': [{'session': SESSION, 'quote': QUOTE}], 'visibility': 'internal'},
            f'# {TEXT}\n\n{TEXT}\n\nKanıt: "{QUOTE}"\n')
        self.assertEqual(raw, expected.encode('utf-8'))
        self.assertEqual(self.record(source)['validity'], 'current')
        last = self.rows()[-1]
        self.assertEqual((last['id'], last['status'], last['note']), (ident, 'approved', source))
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual([item['id'] for item in self.listed()], [other])
        every = {item['id']: (item['decision'], item['note']) for item in self.listed(include_decided=True)}
        self.assertEqual(every, {ident: ('approved', source), other: ('pending', None)})
        # Measured, not changed here: an approved inference note is retrievable like any note.
        self.assertIn(TEXT, json.dumps(self.engine.store.retrieve('weekly digest Monday noon', explicit=True),
                                       ensure_ascii=False))

    def test_reject_keeps_the_users_words_out_of_the_vault(self):
        self.add()
        marker_text, marker_quote = 'Markerreading 5521 likes it', 'Markerquote 7730 said once'
        ident = self.add(kind='correction', text=marker_text, quote=marker_quote)['id']
        result = self.decide(ident, 'reject', reason='Only said once, as a joke')
        self.assertEqual(result, {'status': 'recorded', 'decision': 'rejected', 'id': ident})
        self.assertFalse((self.vault / FOLDER).exists())
        for path in self.vault.rglob('*'):  # only the shared note-writer lock folder may appear
            if path.is_file():
                self.assertNotIn(b'Marker', path.read_bytes(), path)
        last = self.rows()[-1]
        self.assertEqual((last['id'], last['status'], last['note'], last['reason']),
                         (ident, 'rejected', None, 'Only said once, as a joke'))
        self.assertNotIn('Markerquote', json.dumps(self.engine.store.retrieve('Markerquote said once', explicit=True)))
        pending = self.listed()[0]['id']
        for reason in (None, '', '   '):
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                self.decide(pending, 'reject', reason=reason)
        with self.assertRaises(ValueError) as caught:
            self.decide(pending, 'reject', reason='token ghp_' + 'A1b2C3d4' * 4)
        self.assertEqual(str(caught.exception), 'reason contains a secret')

    def test_repeat_is_idempotent_and_the_other_decision_is_refused(self):
        first_id = self.add()['id']
        second_id = self.add(kind='correction', text=OTHER_TEXT, quote=OTHER_QUOTE)['id']
        first = self.decide(first_id, 'approve')
        before = (snapshot(self.vault), (self.state / LEDGER).read_bytes())
        again = self.decide(first_id, 'approve')
        self.assertEqual((again['status'], again['decision'], again['source'], again['sha256']),
                         ('unchanged', 'approved', first['source'], first['sha256']))
        with self.assertRaisesRegex(ValueError, 'already approved; withdraw it with note-edit'):
            self.decide(first_id, 'reject', reason='Changed my mind')
        self.assertEqual((snapshot(self.vault), (self.state / LEDGER).read_bytes()), before)
        self.decide(second_id, 'reject', reason='Not me')
        before = (snapshot(self.vault), (self.state / LEDGER).read_bytes())
        with self.assertRaisesRegex(ValueError, 'already rejected'):
            self.decide(second_id, 'approve')
        self.assertEqual(self.decide(second_id, 'reject', reason='Other words')['status'], 'unchanged')
        self.assertEqual((snapshot(self.vault), (self.state / LEDGER).read_bytes()), before)
        # The ledger keeps the decision: a removed or unreadable approval note never makes it pending again.
        (self.vault / first['source']).write_text('---\n{"kind": \n---\n', encoding='utf-8')
        self.assertEqual({i['id']: i['decision'] for i in self.listed(include_decided=True)}[first_id], 'approved')
        (self.vault / first['source']).unlink()
        self.assertEqual({i['id']: i['decision'] for i in self.listed(include_decided=True)}[first_id], 'approved')
        self.assertEqual(self.listed(), [])

    def test_the_note_name_comes_from_the_id_so_every_reading_has_a_valid_name(self):
        for number, text in enumerate(('CON', 'Config', 'Setup Monday', TEXT, TEXT)):
            session = hashlib.sha256(f'session {number}'.encode()).hexdigest()[:24]
            ident = self.add(text=text, session=session)['id']
            self.assertEqual(self.decide(ident, 'approve')['source'], f'{FOLDER}/{ident}.md')
        self.assertEqual(len(self.decision_notes()), 5)

    def test_unknown_and_malformed_ids_are_refused_alike(self):
        known = self.add()['id']
        before = (snapshot(self.vault), (self.state / LEDGER).read_bytes())
        for ident in ('o-000000000000', known.upper(), known + '0', known[2:], 'o-', '', None, known + '#0'):
            for decision, reason in (('approve', None), ('reject', 'No')):
                with self.subTest(ident=ident, decision=decision):
                    with self.assertRaises(ValueError) as caught:
                        self.decide(ident, decision, reason=reason)
                    self.assertEqual(str(caught.exception), 'unknown observation id')
        self.assertEqual((snapshot(self.vault), (self.state / LEDGER).read_bytes()), before)
        self.assertFalse((self.vault / FOLDER).exists())

    def test_approve_checks_confirmation_in_one_pre_lock_snapshot(self):
        ident = self.add()['id']
        rows = self.observations._rows(self.state)
        before = snapshot(self.vault)
        with mock.patch.object(self.observations, '_rows', side_effect=[rows, {}]):
            with self.assertRaisesRegex(ValueError, 'approve needs --confirm'):
                self.observations.decide(self.engine, ident, 'approve', confirm='invalid')
        self.assertEqual(snapshot(self.vault), before)

    def test_malformed_id_is_refused_without_reading_the_ledger(self):
        with mock.patch.object(self.observations, '_rows', side_effect=AssertionError('unexpected ledger read')):
            with self.assertRaisesRegex(ValueError, '^unknown observation id$'):
                self.observations.decide(self.engine, 'malformed', 'approve')

    def test_observation_missing_at_locked_read_is_refused(self):
        ident = self.add()['id']
        rows = self.observations._rows(self.state)
        confirm = self.observations.confirmation(rows[ident])
        before = (self.state / LEDGER).read_bytes()
        with mock.patch.object(self.observations, '_rows', side_effect=[rows, {}]):
            with self.assertRaisesRegex(ValueError, '^unknown observation id$'):
                self.observations.decide(self.engine, ident, 'approve', confirm=confirm)
        self.assertEqual(self.decision_notes(), [])
        self.assertEqual((self.state / LEDGER).read_bytes(), before)

    def test_a_crash_between_the_note_and_the_ledger_row_is_reconciled_from_the_note(self):
        ident = self.add()['id']
        other = self.add(kind='correction', text=OTHER_TEXT, quote=OTHER_QUOTE)['id']
        with mock.patch.object(self.observations, '_append', side_effect=OSError('simulated crash')):
            with self.assertRaises(OSError):
                self.decide(ident, 'approve')
        note = f'{FOLDER}/{ident}.md'
        self.assertEqual(self.decision_notes(), [note])
        self.assertEqual(self.rows()[-1]['status'], 'pending')  # the ledger missed the decision
        # The next list reads the approval note and records it.
        self.assertEqual([item['id'] for item in self.listed()], [other])
        last = self.rows()[-1]
        self.assertEqual((last['id'], last['status'], last['note']), (ident, 'approved', note))
        count = len(self.rows())
        self.listed()
        self.assertEqual(len(self.rows()), count)  # reconciled once
        self.assertEqual(self.decide(ident, 'approve')['status'], 'unchanged')
        with self.assertRaisesRegex(ValueError, 'already approved'):
            self.decide(ident, 'reject', reason='No')

    def test_only_the_notes_own_file_can_decide_a_row(self):
        ident = self.add()['id']
        folder = self.vault / FOLDER
        folder.mkdir(parents=True)
        # A foreign note that claims the id in another file decides nothing.
        (folder / 'foreign.md').write_text(self.sync_module.render(
            {'kind': 'inference', 'observation_of': ident}, '# Foreign\n'), encoding='utf-8')
        self.assertEqual([item['id'] for item in self.listed()], [ident])
        # An unreadable file at the id's own path decides nothing either, and blocks the approval loudly.
        (folder / f'{ident}.md').write_text('---\n{"kind": \n---\n', encoding='utf-8')
        self.assertEqual([item['id'] for item in self.listed()], [ident])
        with self.assertRaisesRegex(ValueError, 'source exists'):
            self.decide(ident, 'approve')
        self.assertEqual(self.rows()[-1]['status'], 'pending')

    def test_a_list_during_an_approval_records_the_decision_once(self):
        ident = self.add()['id']
        create = self.engine.note_create
        def create_then_list(*args, **kwargs):
            written = create(*args, **kwargs)
            self.listed()  # another process lists after the note lands, before the writer's row
            return written
        with mock.patch.object(self.engine, 'note_create', side_effect=create_then_list):
            self.decide(ident, 'approve')
        self.assertEqual([row['status'] for row in self.rows()], ['pending', 'approved'])

    def test_a_secret_rule_added_after_add_stops_the_approval(self):
        ident = self.add(quote='the codeword violet harbor opens it')['id']
        (self.state / 'secret-patterns.txt').write_text('violet harbor\n', encoding='utf-8')
        with self.assertRaises(ValueError) as caught:
            self.decide(ident, 'approve')
        self.assertEqual(str(caught.exception), 'observation contains a secret')
        self.assertFalse((self.vault / FOLDER).exists())
        self.assertEqual(self.rows()[-1]['status'], 'pending')


class CliCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-observation-ledger-cli-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'Synthetic Vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8'))
        self.vault = self.vault.resolve()
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/task.md').write_text('# Task\n', encoding='utf-8')

    def cli(self, *args, env=None, cwd=None):
        return run_here(self.vault / 'beyin.py', list(args), cwd or self.vault, dict(self.env, **(env or {})))

    def json(self, *args, **kwargs):
        done = self.cli(*args, '--json', **kwargs)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8') + done.stdout.decode('utf-8'))
        return json.loads(done.stdout.decode('utf-8'))

    def add(self, text=TEXT, quote=QUOTE, kind='tendency', session=SESSION, **kwargs):
        return self.json('observation', 'add', '--session', session, '--type', kind, '--text', text, '--quote', quote,
                         **kwargs)

    def rows(self):
        return [json.loads(line) for line in (self.state / LEDGER).read_text(encoding='utf-8').splitlines() if line]

    def confirm(self, ident):
        return {item['id']: item['confirm'] for item in self.json('observation', 'list', '--all')['observations']}[ident]


class ObservationCliTest(CliCase):
    def test_add_list_approve_reject_through_the_entry_point(self):
        first = self.add()
        second = self.add(OTHER_TEXT, OTHER_QUOTE, 'correction')
        self.assertEqual(first['id'], observation_id(SESSION, 'tendency', TEXT, QUOTE))
        listed = self.json('observation', 'list')['observations']
        self.assertEqual([(i['id'], i['type'], i['text'], i['quote']) for i in listed],
                         [(first['id'], 'tendency', TEXT, QUOTE), (second['id'], 'correction', OTHER_TEXT, OTHER_QUOTE)])
        approved = self.json('observation', 'approve', first['id'], '--confirm', self.confirm(first['id']))
        self.assertEqual((approved['status'], approved['decision']), ('written', 'approved'))
        rejected = self.json('observation', 'reject', second['id'], '--reason', 'Said once')
        self.assertEqual(rejected['decision'], 'rejected')
        self.assertEqual(self.json('observation', 'list')['observations'], [])
        every = self.json('observation', 'list', '--all')['observations']
        self.assertEqual([(i['id'], i['decision'], i['note']) for i in every],
                         [(first['id'], 'approved', approved['source']), (second['id'], 'rejected', None)])
        self.assertEqual(self.add()['status'], 'unchanged')
        before = snapshot(self.vault)
        for args in (('observation', 'reject', first['id'], '--reason', 'No'),
                     ('observation', 'approve', 'o-000000000000', '--confirm', '00000000'),
                     ('observation', 'approve', 'other', '--confirm', '00000000')):
            with self.subTest(args=args):
                done = self.cli(*args)
                self.assertEqual(done.returncode, 1, done.stdout.decode('utf-8'))
        for args in (('observation', 'reject', first['id']), ('observation', 'approve'),
                     ('observation', 'approve', first['id'], '--reason', 'x'), ('observation', 'list', first['id']),
                     ('observation', 'add', '--session', SESSION, '--type', 'tendency', '--text', TEXT),
                     ('observation', 'list', '--text', TEXT)):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args).returncode, 2)
        self.assertEqual(snapshot(self.vault), before)

    def test_usage_errors_never_echo_the_arguments(self):
        marker_text, marker_quote = 'MARKERTEXT7319', 'MARKERQUOTE8426'
        cases = (
            ('observation', 'add', '--session', SESSION, '--type', 'tendency', '--text', marker_text,
             '--quoet', marker_quote),
            ('observation', 'add', '--session', SESSION, '--type', marker_text, '--text', marker_text,
             '--quote', marker_quote),
            ('observation', 'add', '--session', SESSION, '--type', 'tendency', '--text', marker_text),
            ('observation', 'add', marker_text, '--quote', marker_quote),
            ('observation', marker_text, '--quote', marker_quote),
        )
        for args in cases:
            for extra in ((), ('--json',)):
                with self.subTest(args=args, extra=extra):
                    done = self.cli(*args, *extra)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    output = done.stdout + done.stderr
                    self.assertNotIn(marker_text.encode(), output)
                    self.assertNotIn(marker_quote.encode(), output)
                    self.assertIn(b'observation usage:', output)
        self.assertFalse((self.state / LEDGER).exists())

    def test_a_secret_is_refused_without_echo_and_nothing_is_stored(self):
        secret = 'ghp_' + 'Q9w8E7r6' * 4
        for args, where in (((TEXT, 'He said ' + secret), 'quote'), (('Uses ' + secret, QUOTE), 'text')):
            with self.subTest(where=where):
                done = self.cli('observation', 'add', '--session', SESSION, '--type', 'tendency',
                                '--text', args[0], '--quote', args[1])
                self.assertEqual(done.returncode, 1)
                self.assertNotIn(secret.encode(), done.stdout + done.stderr)
                self.assertFalse((self.state / LEDGER).exists())

    def test_session_key_is_made_as_the_write_log_makes_it(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        from beyin_v3_writelog import session_key
        # The 24-hex value the hook prints is kept as given.
        self.add(text='hook key')
        # A raw client ID inside the vault is hashed as the write log hashes it.
        self.add(text='raw inside', session='raw-client-session')
        # From a folder outside the vault the raw ID is scoped to that folder first.
        outside = self.root / 'project'
        outside.mkdir()
        self.add(text='raw outside', session='raw-client-session', cwd=outside)
        # No --session: this shell's client session, also when Pi runs inside a Claude Code shell.
        nested = {'CLAUDE_CODE_SESSION_ID': 'outer-claude', 'PI_SESSION_ID': 'inner-pi'}
        done = self.cli('observation', 'add', '--type', 'tendency', '--text', 'env claude', '--quote', QUOTE, '--json',
                        env={'CLAUDE_CODE_SESSION_ID': 'outer-claude'})
        self.assertEqual(done.returncode, 0, done.stderr)
        done = self.cli('observation', 'add', '--harness', 'pi', '--type', 'tendency', '--text', 'env nested pi',
                        '--quote', QUOTE, '--json', env=nested)
        self.assertEqual(done.returncode, 0, done.stderr)
        sessions = {row['text']: row['session'] for row in self.rows()}
        self.assertEqual(sessions['hook key'], SESSION)
        self.assertEqual(sessions['raw inside'], hashlib.sha256(b'raw-client-session').hexdigest()[:24])
        self.assertEqual(sessions['raw inside'], session_key('raw-client-session', self.vault, self.vault))
        self.assertEqual(sessions['raw outside'], hashlib.sha256(
            json.dumps([str(outside.resolve()), 'raw-client-session']).encode('utf-8')).hexdigest()[:24])
        self.assertEqual(sessions['env claude'], hashlib.sha256(b'outer-claude').hexdigest()[:24])
        self.assertEqual(sessions['env nested pi'], hashlib.sha256(b'inner-pi').hexdigest()[:24])
        # No session anywhere: refused, nothing guessed.
        count = len(self.rows())
        done = self.cli('observation', 'add', '--type', 'tendency', '--text', 'no session', '--quote', QUOTE)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(self.rows()), count)

    def test_a_decision_from_a_client_shell_is_in_the_write_log(self):
        ident = self.add()['id']
        approved = self.json('observation', 'approve', ident, '--confirm', self.confirm(ident),
                             env={'CLAUDE_CODE_SESSION_ID': 'deciding-session'})
        writes = self.json('session-writes', '--session', 'deciding-session')['writes']
        self.assertEqual([row['source'] for row in writes], [approved['source']])

    def test_concurrent_approve_and_reject_write_exactly_one_note(self):
        ident = self.add()['id']
        command = [sys.executable, str(self.vault / 'beyin.py'), 'observation']
        processes = [subprocess.Popen(command + args, cwd=self.vault, env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE)
                     for args in (['approve', ident, '--confirm', self.confirm(ident)],
                                  ['reject', ident, '--reason', 'Not me'])]
        outcomes = [process.communicate(timeout=120) + (process.returncode,) for process in processes]
        codes = sorted(code for *_, code in outcomes)
        self.assertEqual(codes, [0, 1], outcomes)
        winner = next(json.loads(out.decode('utf-8')) for out, _, code in outcomes if code == 0)
        notes = sorted((self.vault / FOLDER).glob('*.md')) if (self.vault / FOLDER).is_dir() else []
        self.assertEqual(len(notes), 1 if winner['decision'] == 'approved' else 0, outcomes)
        loser = next(err.decode('utf-8') for _, err, code in outcomes if code == 1)
        self.assertIn('already ' + winner['decision'], loser)
        every = self.json('observation', 'list', '--all')['observations']
        self.assertEqual(every[0]['decision'], winner['decision'])
        decided = [row for row in self.rows() if row['status'] != 'pending']
        self.assertEqual([row['status'] for row in decided], [winner['decision']])


def windows_sddl(path):
    """The owner and DACL of a file as Windows itself reports them (SDDL), read apart from the runtime."""
    import ctypes
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor, text = ctypes.c_void_p(), wintypes.LPWSTR()
    error = advapi.GetNamedSecurityInfoW(ctypes.c_wchar_p(str(path)), 1, 5, None, None, None, None,
                                         ctypes.byref(descriptor))
    if error:
        raise ctypes.WinError(error)
    try:
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 5, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.LocalFree(descriptor)


def windows_user_sid():
    done = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], capture_output=True, text=True, check=True)
    return done.stdout.strip().rsplit(',', 1)[1].strip('"')


def windows_sddl_name(sid):
    """The SID as Windows writes it in SDDL: some accounts get a short alias (`LA` for RID 500)."""
    import ctypes
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    descriptor, text = ctypes.c_void_p(), wintypes.LPWSTR()
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(f'O:{sid}', 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 1, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value.removeprefix('O:')
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.LocalFree(descriptor)


def owner_only(path):
    """True when the platform reports that only the current user can open the file."""
    if os.stat(path).st_nlink != 1:
        return False  # a second name can sit anywhere, also in the vault
    if os.name == 'nt':
        owner, _, dacl = windows_sddl(path).partition('D:')
        flags, _, aces = dacl.partition('(')
        entries = ('(' + aces).strip('()').split(')(') if aces else []
        sid = windows_sddl_name(windows_user_sid())
        return (owner == 'O:' + sid and 'P' in flags and bool(entries)
                and all(entry.split(';')[0] == 'A' and entry.split(';')[-1] == sid for entry in entries))
    info = os.stat(path)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        return False
    if sys.platform == 'darwin':
        done = subprocess.run(['ls', '-le', str(path)], capture_output=True, text=True, check=True)
        return len(done.stdout.strip().splitlines()) == 1  # `ls -le` lists each extended ACL entry below
    if hasattr(os, 'listxattr'):
        try:
            return 'system.posix_acl_access' not in os.listxattr(path)
        except OSError as error:
            if error.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                return True  # no extended attributes on this file system, so no extended ACL
            raise
    return True


class OwnerOnlyLedgerTest(EngineCase):
    """The pending ledger holds the user's raw words: only the user's own account may open it."""

    def test_the_ledger_is_owner_only_on_the_platforms_own_check(self):
        self.add()
        self.assertTrue(owner_only(self.state / LEDGER), windows_sddl(self.state / LEDGER) if os.name == 'nt' else '')

    @unittest.skipUnless(os.name == 'nt', 'Windows SDDL')
    def test_the_owner_check_reads_the_users_sid_as_windows_writes_it(self):
        # The GitHub Windows runner runs as the machine's built-in administrator (RID 500); Windows writes that SID as `LA`.
        self.state.mkdir(parents=True, exist_ok=True)
        path = self.state / 'probe'
        path.write_bytes(b'')
        machine = windows_user_sid().rsplit('-', 1)[0]
        module = sys.modules[owner_only.__module__]
        with mock.patch.object(module, 'windows_sddl', return_value='O:LAD:P(A;;FA;;;LA)'):
            with mock.patch.object(module, 'windows_user_sid', return_value=machine + '-500'):
                self.assertTrue(owner_only(path))
            # An ordinary account of the same machine; the user that runs the test can be RID 500 itself.
            with mock.patch.object(module, 'windows_user_sid', return_value=machine + '-1000'):
                self.assertFalse(owner_only(path))

    def test_an_older_ledger_with_wider_access_is_narrowed_before_the_next_row(self):
        path = self.state / LEDGER
        self.state.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'')  # as an earlier build or a copy left it: inherited ACL or umask mode
        if os.name != 'nt':
            os.chmod(path, 0o644)
        self.assertFalse(owner_only(path))  # the setup really widened the file
        self.add()
        self.assertTrue(owner_only(path))
        self.assertEqual([row['quote'] for row in self.rows()], [QUOTE])

    def test_a_reader_of_the_older_ledger_never_sees_a_new_row(self):
        path = self.state / LEDGER
        self.state.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'')
        if os.name != 'nt':
            os.chmod(path, 0o644)
        self.assertFalse(owner_only(path))
        with open(path, 'rb') as reader:  # another reader opened it while it was still wide
            try:
                self.add()
                added = True
            except ValueError as error:
                self.assertEqual(str(error), 'observation ledger cannot be made private to this user')
                added = False
            self.assertNotIn(QUOTE.encode(), reader.read())
        if os.name != 'nt':
            self.assertTrue(added)  # the rows moved to a fresh private file; the reader keeps the old one
        if added:
            self.assertTrue(owner_only(path))
            self.assertEqual([row['quote'] for row in self.rows()], [QUOTE])

    def test_a_ledger_with_a_second_name_takes_no_row(self):
        self.add()
        copy = self.vault / 'notes/ledger-copy.jsonl'
        os.link(self.state / LEDGER, copy)  # a hard link into the vault
        with self.assertRaises(ValueError) as caught:
            self.add(text=OTHER_TEXT, quote=OTHER_QUOTE)
        self.assertEqual(str(caught.exception), 'observation ledger cannot be made private to this user')
        self.assertNotIn(OTHER_QUOTE.encode(), copy.read_bytes())
        self.assertNotIn(OTHER_QUOTE.encode(), (self.state / LEDGER).read_bytes())

    @unittest.skipUnless(sys.platform.startswith('linux'), 'the ACL attributes are read with listxattr on Linux')
    def test_an_nfs4_or_rich_acl_and_a_platform_without_acl_reading_are_no_proof(self):
        path = self.state / LEDGER
        for case, patcher in (('nfs4', mock.patch.object(os, 'listxattr', return_value=['system.nfs4_acl'])),
                              ('richacl', mock.patch.object(os, 'listxattr', return_value=['system.richacl'])),
                              ('no listxattr', mock.patch.object(os, 'listxattr', create=False, new=None))):
            with self.subTest(case=case):
                with patcher:
                    if case == 'no listxattr':
                        del os.listxattr
                    with self.assertRaises(ValueError):
                        self.add()
                self.assertTrue(hasattr(os, 'listxattr'))
                self.assertFalse(path.exists() and QUOTE.encode() in path.read_bytes())

    def test_a_new_private_file_whose_check_fails_is_not_left_behind(self):
        target = self.root / 'new-output.json'
        with mock.patch.object(os, 'fstat', side_effect=OSError(errno.EIO, 'simulated inspection error')):
            with self.assertRaises((OSError, ValueError)):
                self.observations.open_private_new(target)
        self.assertFalse(target.exists())

    def test_pre_creation_error_in_open_private_new_preserves_existing_ledger(self):
        self.add()
        ledger = self.state / LEDGER
        before = ledger.read_bytes()
        if os.name == 'nt':
            with mock.patch.object(self.observations, '_windows_open', side_effect=PermissionError('access denied')):
                with self.assertRaises(PermissionError):
                    self.observations.open_private_new(ledger)
                self.assertTrue(ledger.exists())
                self.assertEqual(ledger.read_bytes(), before)
                with self.assertRaises(ValueError):
                    self.add(text=OTHER_TEXT, quote=OTHER_QUOTE)
        else:
            real_open = os.open

            def fail_ledger(path, flags, *args, **kwargs):
                if Path(path) == ledger and (flags & os.O_CREAT):
                    raise PermissionError('access denied')
                return real_open(path, flags, *args, **kwargs)

            with mock.patch.object(os, 'open', side_effect=fail_ledger):
                with self.assertRaises(PermissionError):
                    self.observations.open_private_new(ledger)
                self.assertTrue(ledger.exists())
                self.assertEqual(ledger.read_bytes(), before)
                with self.assertRaises(ValueError):
                    self.add(text=OTHER_TEXT, quote=OTHER_QUOTE)
        self.assertTrue(ledger.exists())
        self.assertEqual(ledger.read_bytes(), before)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'the POSIX ACL attribute is read with listxattr on Linux')
    def test_no_row_is_written_when_the_acl_cannot_be_read(self):
        with mock.patch.object(os, 'listxattr', side_effect=OSError(errno.EIO, 'simulated read error')), \
                self.assertRaises(ValueError) as caught:
            self.add()
        self.assertEqual(str(caught.exception), 'observation ledger cannot be made private to this user')
        path = self.state / LEDGER
        self.assertFalse(path.exists() and QUOTE.encode() in path.read_bytes())


class ApprovalBoundaryTest(EngineCase):
    """An approval names one observation and the code list shows beside its reading and quote."""

    def test_a_note_with_other_evidence_never_decides_the_row(self):
        ident = self.add()['id']
        # A note at the id's own path, of the id, but with words the user never confirmed.
        self.engine.note_create(f'{FOLDER}/{ident}.md', '# Some reading', {
            'kind': 'inference', 'validity': 'current', 'approved_at': '2026-12-01T00:00:00+00:00',
            'observation_type': 'tendency', 'observation_of': ident,
            'evidence': [{'session': SESSION, 'quote': 'Words nobody confirmed'}], 'visibility': 'internal'})
        self.assertEqual([(item['id'], item['decision']) for item in self.listed()], [(ident, 'pending')])
        self.assertEqual([row['status'] for row in self.rows()], ['pending'])

    def test_recovery_requires_the_same_reading_as_well_as_its_quote(self):
        ident = self.add()['id']
        self.engine.note_create(f'{FOLDER}/{ident}.md', '# Another reading', {
            'kind': 'inference', 'observation_of': ident, 'observation_type': 'tendency',
            'evidence': [{'session': SESSION, 'quote': QUOTE}], 'visibility': 'internal'})
        self.assertEqual([(item['id'], item['decision']) for item in self.listed()], [(ident, 'pending')])
        self.assertEqual([row['status'] for row in self.rows()], ['pending'])

    def test_an_approval_never_publishes_the_quote_when_the_ledger_cannot_take_the_decision(self):
        ident = self.add()['id']
        os.link(self.state / LEDGER, self.root / 'outside-copy.jsonl')  # the ledger now fails the check
        with self.assertRaises(ValueError) as caught:
            self.decide(ident, 'approve')
        self.assertEqual(str(caught.exception), 'observation ledger cannot be made private to this user')
        self.assertFalse((self.vault / FOLDER).exists())
        self.assertEqual([row['status'] for row in self.rows()], ['pending'])

    def test_approve_without_the_shown_code_writes_nothing(self):
        ident = self.add()['id']
        other = self.add(kind='correction', text=OTHER_TEXT, quote=OTHER_QUOTE)['id']
        shown = {item['id']: item['confirm'] for item in self.listed()}
        self.assertRegex(shown[ident], r'^[0-9a-f]{8}$')
        self.assertNotEqual(shown[ident], shown[other])
        before = (snapshot(self.vault), (self.state / LEDGER).read_bytes())
        for confirm in (None, '', shown[other], shown[ident].upper(), shown[ident] + '0', ident):
            with self.subTest(confirm=confirm), self.assertRaises(ValueError) as caught:
                self.observations.decide(self.engine, ident, 'approve', confirm=confirm)
            self.assertEqual(str(caught.exception),
                             'approve needs --confirm with the code that observation list shows for this reading and quote')
        self.assertEqual((snapshot(self.vault), (self.state / LEDGER).read_bytes()), before)
        self.assertFalse((self.vault / FOLDER).exists())
        written = self.observations.decide(self.engine, ident, 'approve', confirm=shown[ident])
        self.assertEqual(written['status'], 'written')
        # The code of one row never approves another, also after the first is decided.
        with self.assertRaises(ValueError):
            self.observations.decide(self.engine, other, 'approve', confirm=shown[ident])
        self.assertEqual(self.decision_notes(), [f'{FOLDER}/{ident}.md'])
        # Reject keeps the user's words out of the vault, so it needs only the reason.
        self.assertEqual(self.observations.decide(self.engine, other, 'reject', reason='No')['decision'], 'rejected')
        with self.assertRaises(ValueError):
            self.observations.decide(self.engine, other, 'reject', reason='No', confirm=shown[other])


PENDING_MARK = ('Pendingreading Kvatea Kvbtea', 'Pendingquote Kvctea Kvdtea')
REJECTED_MARK = ('Rejectedreading Kvecoffee Kvfcoffee', 'Rejectedquote Kvgcoffee Kvhcoffee')
APPROVED_MARK = ('Approvedreading Kviwater Kvjwater', 'Approvedquote Kvkwater Kvlwater')


class FlowBoundaryCase(CliCase):
    """One vault with a pending, a rejected and an approved observation, made through the entry point."""

    def setUp(self):
        super().setUp()
        self.pending = self.add(*PENDING_MARK)['id']
        self.rejected = self.add(*REJECTED_MARK, kind='correction')['id']
        self.json('observation', 'reject', self.rejected, '--reason', 'Not true')
        self.approved = self.add(*APPROVED_MARK, kind='reaction')['id']

    def vault_bytes(self):
        return b'\n'.join(path.read_bytes() for path in sorted(self.vault.rglob('*')) if path.is_file())

    def assert_withheld(self, output, label):
        for marker in (*PENDING_MARK, *REJECTED_MARK):
            for word in marker.split():
                self.assertNotIn(word.encode(), output, label)

    def approve_with_code(self):
        approved = self.json('observation', 'approve', self.approved, '--confirm', self.confirm(self.approved))
        self.assertEqual(approved['status'], 'written')
        return approved


class TerminalFlowBoundaryTest(FlowBoundaryCase):
    def test_list_on_a_terminal_shows_the_reading_quote_and_code_together(self):
        done = self.cli('observation', 'list', '--human')
        self.assertEqual(done.returncode, 0, done.stderr)
        listed = {item['id']: item for item in json.loads(done.stdout.decode('utf-8'))['observations']}
        self.assertEqual({key: listed[self.approved][key] for key in ('text', 'quote', 'confirm')},
                         {'text': APPROVED_MARK[0], 'quote': APPROVED_MARK[1], 'confirm': self.confirm(self.approved)})

    def test_terminal_commands_never_carry_pending_or_rejected_words_and_approve_needs_the_code(self):
        ledger = (self.state / LEDGER).read_bytes()
        before = snapshot(self.vault)
        # The approval boundary: no code, a wrong code or another row's code changes nothing.
        self.assertEqual(self.cli('observation', 'approve', self.approved).returncode, 2)
        for code in ('00000000', self.confirm(self.pending)):
            done = self.cli('observation', 'approve', self.approved, '--confirm', code)
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn(b'approve needs --confirm', done.stderr)
        self.assertEqual(self.cli('observation', 'reject', self.pending, '--reason', 'x', '--confirm', 'x').returncode, 2)
        self.assertEqual((snapshot(self.vault), (self.state / LEDGER).read_bytes()), (before, ledger))
        approved = self.approve_with_code()
        # Context, sync, recap and doctor in the terminal: no pending or rejected word, in output or vault.
        for args in (('context', 'tea coffee water'), ('context', 'Kvatea Kvgcoffee'),
                     ('sync',), ('recap', '--days', '7'), ('doctor',)):
            with self.subTest(args=args):
                done = self.cli(*args)
                self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
                self.assert_withheld(done.stdout + done.stderr, args)
        self.assert_withheld(self.vault_bytes(), 'vault')
        self.assertIn(APPROVED_MARK[1].encode(), (self.vault / approved['source']).read_bytes())
        decided = {item['id']: item['decision'] for item in self.json('observation', 'list', '--all')['observations']}
        self.assertEqual(decided, {self.pending: 'pending', self.rejected: 'rejected', self.approved: 'approved'})


class HookFlowBoundaryTest(FlowBoundaryCase):
    def hook(self, event, *options, **extra):
        payload = dict(hook_event_name=event, session_id='synthetic-observation-hook', **extra)
        done = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py',
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude', *options],
                          self.vault, self.env, payload=payload)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
        return done.stdout + done.stderr

    def test_the_automatic_hooks_never_carry_pending_or_rejected_words_and_never_approve(self):
        ledger = (self.state / LEDGER).read_bytes()
        opening = self.hook('SessionStart')
        self.assertIn(b'V3 source-backed context', opening)  # a real opening, not an empty answer
        self.assert_withheld(opening, 'first SessionStart')
        for _ in range(2):
            for event, extra in (('SessionStart', {}),
                                 ('UserPromptSubmit', {'prompt': 'Do I like tea or coffee?'}),
                                 ('PostToolUse', {'tool_name': 'Read', 'tool_input': {'file_path': str(self.vault / 'notes/task.md')}}),
                                 ('Stop', {}), ('PreCompact', {}), ('SessionEnd', {})):
                with self.subTest(event=event):
                    self.assert_withheld(self.hook(event, **extra), event)
            # The background worker (sync and queued work) runs in the foreground here.
            self.assert_withheld(self.hook('Stop', '--drain-queue'), 'worker')
        # No hook decides: every row keeps its state and no decision note appears.
        self.assertEqual((self.state / LEDGER).read_bytes(), ledger)
        self.assertFalse((self.vault / FOLDER).exists())
        self.assert_withheld(self.vault_bytes(), 'vault')
        # After the user's approval with the code, the hooks still carry no pending or rejected word.
        self.approve_with_code()
        self.assert_withheld(self.hook('SessionStart'), 'SessionStart after approval')
        self.assert_withheld(self.hook('UserPromptSubmit', prompt='tea coffee water'), 'prompt after approval')
        self.assert_withheld(self.vault_bytes(), 'vault after approval')


if __name__ == '__main__':
    unittest.main()
