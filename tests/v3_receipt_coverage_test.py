"""Which sessions still lack a receipt: coverage, gaps, the opening warning and the edit window (#78, #212)."""
from contextlib import chdir, closing
from datetime import datetime, timezone
import hashlib
import json
import os
import sqlite3
import sys
import time
import unittest
from unittest.mock import patch

from v3_product_test import InstalledVault, VaultCase, load_script
from v3_in_process import run_here
from v3_package_helpers import ROOT, clean_environ, inherited_env, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

cli_beyin_v3 = load_script(ROOT / 'scripts/beyin_v3.py')
import beyin_entry
import beyin_v3_hook as hook
from beyin_v3_projections import receipt_coverage, _checkpoint_schema
from beyin_v3_sync import SyncEngine

import beyin_v3_chat_trace as chat_trace
DAY = 86400
HOOK = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'

def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()

def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

class CoverageFixture(VaultCase):
    def setUp(self):
        super().setUp()
        self.state.mkdir()
        # mark_session_edit reads BEYIN_V3_NO_RECEIPT_REMINDER from os.environ in process (#887).
        self.enterContext(clean_environ())
        self.now = time.time()

    def enqueue(self, event, session, at, harness='claude', **extra):
        queue = self.state / 'hook-queue'
        queue.mkdir(parents=True, exist_ok=True)
        payload = {'harness': harness, 'event': event, 'session': session, 'at': at, **extra}
        (queue / f'{int(at * 1000)}-{os.urandom(4).hex()}.json').write_text(json.dumps(payload), encoding='utf-8')

    def turn(self, session, at, *, prompt=True, edit=False, end='Stop', harness='claude'):
        """One session with a single turn, ten seconds between its events."""
        events = ['SessionStart', *['UserPromptSubmit'] * prompt, *['PostToolUse'] * edit, end]
        for index, event in enumerate(events):
            self.enqueue(event, session, at + index * 10, harness)

    def drain(self):
        """Process the queue; what receipt-gaps.json then says."""
        hook.drain_queue(self.vault, self.state)
        return self.gaps()

    def gaps(self):
        return json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))

    def engine_with_note(self):
        engine = SyncEngine(self.vault, self.state)
        if not (self.vault / 'notes/task.md').exists():
            engine.note_create('notes/task.md', 'Work.', {'id': 'task'})
        return engine

    def doctor(self, run=run_here):
        done = run(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'doctor'],
                   ROOT, inherited_env())
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

class DoctorGapListTest(CoverageFixture):
    """An agent reads the whole doctor report, so a long list must not push the rest out of its sight."""

    def write_gaps(self, rows):
        report = {'potential_missing_receipts': len(rows), 'checkpoints': rows}
        (self.state / 'receipt-gaps.json').write_text(json.dumps(report), encoding='utf-8')

    def row(self, number, **extra):
        return {'harness': 'claude', 'session': f'{number:024x}', 'checkpoint_at': self.now - number,
                'turn_at': self.now - number, 'scope': 'turn', 'project': 'demo', 'project_id': 'a' * 16, **extra}

    def shown(self):
        report = self.doctor()['receipt-gaps.json']
        return [int(row['session'], 16) for row in report['checkpoints']], report.get('checkpoints_omitted')

    def test_doctor_shows_edited_sessions_first_then_the_newest_and_counts_the_rest(self):
        self.engine_with_note()
        # Index order is not time order, and the two sessions with a seen edit are the oldest.
        order = [*range(100, 200), *range(100)]
        rows = [self.row(n, **({} if n in (150, 190) else {'no_observed_edit': True})) for n in order]
        self.write_gaps(rows)
        before = (self.state / 'receipt-gaps.json').read_bytes()
        self.assertEqual(self.shown(), ([150, 190, *range(8)], 190))
        doc = self.doctor()
        self.assertEqual(doc['receipt-gaps.json']['potential_missing_receipts'], 200)
        self.assertEqual(doc['receipt-gaps.json']['checkpoints'][0], self.row(150))
        self.assertLess(len(json.dumps(doc['receipt-gaps.json'], indent=2)), 4000)
        self.assertEqual((self.state / 'receipt-gaps.json').read_bytes(), before)

    def test_a_short_list_stays_as_it_is(self):
        self.engine_with_note()
        for count in (0, 1, 10):
            with self.subTest(count=count):
                self.write_gaps([self.row(n) for n in reversed(range(count))])
                self.assertEqual(self.shown(), (list(reversed(range(count))), None))
        self.write_gaps([self.row(n) for n in range(11)])
        self.assertEqual(self.shown(), (list(range(10)), 1))

    def test_a_damaged_list_does_not_stop_doctor(self):
        self.engine_with_note()
        rows = [self.row(n) for n in range(12)]
        bad = [None, 'x', 7, [], {}, self.row(12, checkpoint_at=None), self.row(13, checkpoint_at='2026'),
               self.row(14, checkpoint_at=float('nan')), self.row(15, checkpoint_at=float('inf'))]
        self.write_gaps(bad + rows)
        self.assertEqual(self.shown(), (list(range(10)), 11))
        for value in (None, 'x' * 50, {'a': 1}, 3):
            with self.subTest(value=value):
                (self.state / 'receipt-gaps.json').write_text(json.dumps({'checkpoints': value}), encoding='utf-8')
                self.assertEqual(self.doctor()['receipt-gaps.json'], {'checkpoints': value})

class ReceiptCoverageTest(CoverageFixture):
    def test_two_workers_can_prepare_a_new_index_at_the_same_time(self):
        connect, raced = sqlite3.connect, []
        SyncEngine(self.vault, self.state)

        class Worker(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql.startswith('ALTER TABLE receipt_checkpoints') and not raced:
                    raced.append(sql)
                    with closing(connect(database, timeout=0)) as other:
                        try:
                            _checkpoint_schema(other)
                            other.commit()
                        except sqlite3.OperationalError as exc:
                            if 'locked' not in str(exc):
                                raise
                return super().execute(sql, *args)

        database = self.state / 'memory.sqlite3'
        self.enqueue('UserPromptSubmit', 'f' * 24, self.now)
        with patch.object(sqlite3, 'connect', lambda *args, **kwargs: connect(*args, **dict(kwargs, factory=Worker))):
            result = hook.drain_queue(self.vault, self.state)
        self.assertTrue(raced)
        self.assertEqual((result['processed'], result['failed']), (1, 0))
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_only_sessions_with_a_prompt_count_in_gaps_and_doctor(self):
        engine = self.engine_with_note()
        self.turn('with-receipt', self.now - 100)
        session = self.drain()['checkpoints'][0]['session']
        engine.receipt('evt_1', 'Completed work', ['notes/task.md'], 'claude', session=session)
        engine.sync()
        self.turn('without-receipt', self.now - 50)
        self.turn('without-prompt', self.now - 20, prompt=False)
        self.turn('bridge', self.now - 45, prompt=False)
        self.drain()
        engine.receipt('bridge', 'Done work.', ['notes/task.md'], 'claude', session='bridge')
        engine.sync()
        data = self.gaps()
        coverage = data['receipt_coverage']
        self.assertEqual((coverage['without_prompt'], coverage['without_prompt_with_receipt']), (2, 1))
        self.assertEqual(coverage['last_7d']['without_prompt'], 2)
        self.assertEqual(coverage['last_30d']['without_prompt_with_receipt'], 1)
        self.assertEqual([coverage[key] for key in ('total', 'covered', 'missing', 'ratio')], [2, 1, 1, 0.5])
        self.assertEqual(data['potential_missing_receipts'], 1)
        self.assertEqual(len(data['checkpoints']), 1, 'promptless sessions must not inflate the gap count (#212)')
        doc = self.doctor(run=run_python)
        self.assertEqual(doc['potential_missing_receipts'], 1)
        self.assertEqual(doc['receipt_coverage'], dict(coverage, hermes_without_terminal=0))
        self.assertIn('%50', beyin_entry.human_result(doc, 'doctor'))

    def test_coverage_windows_and_empty_denominators(self):
        with SyncEngine(self.vault, self.state).store._connect() as db:
            cov = receipt_coverage(db, now=self.now)
        self.assertEqual((cov['total'], cov['covered'], cov['missing']), (0, 0, 0))
        for window in (cov, cov['last_7d'], cov['last_30d']):
            self.assertIsNone(window['ratio'])
        now = 1800000000.0
        for session, days in (('sess_a', -3), ('sess_b', -15), ('sess_c', -45), ('sess_d', 365)):
            self.turn(session, now + days * DAY)
        self.drain()
        with SyncEngine(self.vault, self.state).store._connect() as db:
            cov = receipt_coverage(db, now=now)
        self.assertEqual((cov['total'], cov['last_30d']['total'], cov['last_7d']['total']), (4, 2, 1))

    def test_doctor_without_a_gaps_file_reports_none_and_creates_nothing(self):
        doc = self.doctor()
        self.assertIsNone(doc.get('potential_missing_receipts'))
        self.assertIsNone(doc.get('receipt_coverage'))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_doctor_does_not_migrate_legacy_checkpoint_schema(self):
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        with engine.store._connect() as db:
            db.execute('DROP TABLE receipt_checkpoints')
            db.execute('CREATE TABLE receipt_checkpoints(harness TEXT, session TEXT, at REAL, '
                       'PRIMARY KEY(harness, session))')
            db.execute("INSERT INTO receipt_checkpoints VALUES ('hermes', 'legacy', 0)")
        before = engine.store.database.read_bytes()
        self.assertEqual(self.doctor()['receipt_coverage']['hermes_without_terminal'], 0)
        self.assertEqual(engine.store.database.read_bytes(), before)

    def test_doctor_reports_hermes_terminal_observation_without_expanding_gaps(self):
        engine = SyncEngine(self.vault, self.state)
        now = self.now
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            for harness, session, end, turn, prompt in [
                    ('hermes', 'never-final', 0, 60, 60), ('hermes', 'later-turn', 90, 50, 50),
                    ('hermes', 'finalized', 40, 80, 80), ('hermes', 'no-prompt', 0, 30, 0), ('claude', 'other', 0, 20, 20)]:
                db.execute('INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at) VALUES (?,?,?,?,?)',
                           (harness, session, now - end if end else 0, now - turn, now - prompt if prompt else 0))
        gaps_path = self.state / 'receipt-gaps.json'
        for expected in (1, 0):
            engine.sync()
            before = gaps_path.read_bytes()
            gaps = json.loads(before)
            self.assertEqual(gaps['potential_missing_receipts'], expected)
            self.assertNotIn('hermes_without_terminal', gaps['receipt_coverage'])
            doc = self.doctor()
            self.assertEqual(doc['receipt_coverage'], dict(gaps['receipt_coverage'], hermes_without_terminal=2))
            rendered = beyin_entry.human_result(doc, 'doctor')
            self.assertIn('Hermes: 2', rendered)
            self.assertNotRegex(rendered, 'never-final|later-turn')
            self.assertEqual(gaps_path.read_bytes(), before)
            with engine.store._connect() as db:
                db.execute("DELETE FROM receipt_checkpoints WHERE session='finalized'")
        gaps_path.unlink()
        doc = self.doctor()
        self.assertIsNone(doc['potential_missing_receipts'])
        self.assertEqual(doc['receipt_coverage'], {'hermes_without_terminal': 2})
        self.assertFalse(gaps_path.exists())

    def test_first_prompt_delivered_as_session_start_counts(self):
        for harness, end in (('opencode', 'Stop'), ('hermes', 'SessionEnd'), ('antigravity', 'SessionEnd')):
            payload = {'hook_event_name': 'SessionStart', 'session_id': 'one-' + harness, 'event_id': harness + '-start'}
            if harness != 'antigravity':
                payload['prompt'] = 'tek istem'
            hook.enqueue_event(self.vault, self.state, payload, harness)
            hook.enqueue_event(self.vault, self.state, {'hook_event_name': end, 'session_id': 'one-' + harness,
                                                        'event_id': harness + '-end'}, harness)
        queued = [json.loads(path.read_text(encoding='utf-8')) for path in (self.state / 'hook-queue').glob('*.json')]
        self.assertFalse(any('prompt' in item for item in queued))
        hook.drain_queue(self.vault, self.state)
        with SyncEngine(self.vault, self.state).store._connect() as db:
            cov = receipt_coverage(db, now=time.time())
        self.assertEqual((cov['total'], cov['missing']), (2, 2))

    def test_unreadable_receipt_created_at_is_skipped_not_fatal(self):
        engine = SyncEngine(self.vault, self.state)
        for session in ('sess_ok', 'sess_bad'):
            self.turn(session, self.now - 60)
        self.drain()
        rows = {'ok': {'session': 'sess_ok', 'created_at': iso(self.now - 10).replace('+00:00', 'Z')},
                'null': {'session': 'sess_bad', 'created_at': None}, 'missing': {'session': 'sess_bad'},
                'malformed': {'session': 'sess_bad', 'created_at': '2026-13-45T00:00:00+00:00'}}
        with engine.store._connect() as db:
            for event_id, fields in rows.items():
                receipt = dict(fields, event_id=event_id, summary='s', refs=['notes/x.md'], harness='claude')
                db.execute('INSERT INTO receipts VALUES (?,?)', (event_id, json.dumps(receipt)))
        self.assertNotEqual(engine.sync()['status'], 'conflict')
        gaps = self.gaps()
        self.assertEqual([item['session'] for item in gaps['checkpoints']], ['sess_bad'])
        self.assertEqual((gaps['receipt_coverage']['covered'], gaps['receipt_coverage']['total']), (1, 2))
        doc = self.doctor()
        self.assertEqual(doc['potential_missing_receipts'], 1)
        self.assertEqual((doc['receipt_coverage']['covered'], doc['receipt_coverage']['missing']), (1, 1))

    def edit_session(self, session, receipt_turn, turns, harness):
        """One session: each turn is a prompt, an edit or none, and in one turn a receipt before its Stop."""
        engine = self.engine_with_note()
        for index, edits in enumerate(turns):
            start = self.now - 1000 + index * 100
            self.enqueue('UserPromptSubmit', session, start, harness)
            if edits:
                self.enqueue('PostToolUse', session, start + 10, harness)
            hook.drain_queue(self.vault, self.state)
            if index == receipt_turn:
                engine.receipt(session, 'Bitti.', ['notes/task.md'], harness, session=session)
                with engine.store._connect() as db:
                    db.execute("UPDATE receipts SET payload=json_set(payload,'$.created_at',?) WHERE id=?",
                               (iso(start + 30), session))
            self.enqueue('Stop', session, start + 50, harness)
            data = self.drain()
        return data

    def assert_a_receipt_covers_until_the_next_edit(self, harness):
        # A question or "thanks" after the receipt does not reopen finished work (#212).
        self.edit_session('late_thanks', 0, [True, False], harness)
        data = self.edit_session('two_edit_turns', 1, [True, True, False], harness)
        coverage = data['receipt_coverage']
        self.assertEqual(data['potential_missing_receipts'], 0)
        self.assertEqual((coverage['covered'], coverage['total']), (2, 2))
        self.assertNotIn(harness, data['scope_limits'])
        data = self.edit_session('next_edit', 0, [True, True], harness)
        coverage, (gap,) = data['receipt_coverage'], data['checkpoints']
        self.assertEqual((gap['session'], gap['scope']), ('next_edit', 'turn'))
        self.assertNotIn('no_observed_edit', gap)
        self.assertEqual((coverage['covered'], coverage['missing'], coverage['total']), (2, 1, 3))

    def test_a_claude_receipt_covers_until_the_next_edit(self):
        self.assert_a_receipt_covers_until_the_next_edit('claude')

    # #903 observes real edit boundaries on Antigravity too.
    def test_an_antigravity_receipt_covers_until_the_next_edit(self):
        self.assert_a_receipt_covers_until_the_next_edit('antigravity')

    def test_backfill_edit_at_from_hook_done(self):
        """Historical checkpoints without edit_at are backfilled from hook-done events (#212)."""
        engine = SyncEngine(self.vault, self.state)
        now = self.now - 1000
        receipt = {'event_id': 'legacy-receipt', 'harness': 'claude', 'session': 'legacy_sess',
                   'summary': 'Done work.', 'refs': ['notes/task.md'], 'created_at': iso(now + 50)}
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            db.execute('INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at,edit_at) '
                       "VALUES ('claude','legacy_sess',?,?,?,0)", (now + 150, now + 100, now + 100))
            db.execute('INSERT INTO receipts VALUES (?,?)', ('legacy-receipt', json.dumps(receipt)))
            # Written after the edit of turn 1, but before the "thanks" of turn 2.
            cov = receipt_coverage(db, now=now + 200)
        self.assertEqual((cov['covered'], cov['missing']), (0, 1))

        done = self.state / 'hook-done'
        done.mkdir(parents=True, exist_ok=True)
        for index, (event, at) in enumerate((('UserPromptSubmit', now), ('PostToolUse', now + 10),
                                             ('UserPromptSubmit', now + 100))):
            (done / f'{index}.json').write_text(json.dumps(
                {'harness': 'claude', 'session': 'legacy_sess', 'event': event, 'at': at}), encoding='utf-8')
        with engine.store._connect() as db:
            cov = receipt_coverage(db, now=now + 200, state=self.state)
            self.assertEqual((cov['covered'], cov['missing']), (1, 0))
            row = db.execute("SELECT edit_at FROM receipt_checkpoints WHERE session='legacy_sess'").fetchone()
            self.assertEqual(row[0], now)

    def test_backfill_preserves_harness_identity_and_rejects_invalid_events(self):
        done = self.state / 'hook-done'
        done.mkdir()
        claude = {'harness': 'claude', 'session': 'shared'}
        events = [[], dict(claude, event='PostToolUse', at='bad'), dict(claude, event='UserPromptSubmit', at=100),
                  dict(claude, event='PostToolUse', at=110),
                  {'harness': 'codex', 'session': 'shared', 'event': 'PostToolUse', 'at': 120, 'no_memory': True},
                  dict(claude, session='no-checkpoint', event='PostToolUse', at=130)]
        for index, event in enumerate(events):
            (done / f'{index}.json').write_text(json.dumps(event), encoding='utf-8')
        with SyncEngine(self.vault, self.state).store._connect() as db:
            _checkpoint_schema(db)
            for harness in ('claude', 'codex'):
                db.execute('INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at,edit_at) '
                           "VALUES (?, 'shared', 300, 200, 200, 0)", (harness,))
            receipt_coverage(db, now=400, state=self.state)
            values = dict(db.execute('SELECT harness,edit_at FROM receipt_checkpoints'))
        self.assertEqual(values, {'claude': 100, 'codex': 0})

    def opening(self, run=run_here):
        done = run(HOOK, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], ROOT,
                   inherited_env(BEYIN_V3_NO_SPAWN='1'), {'hook_event_name': 'SessionStart', 'session_id': 'opening'})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    # #462 reports read-only turns separately.
    def test_sessions_without_an_observed_edit_are_tagged_and_warned_separately(self):
        self.turn('sess_edit', self.now - 60, edit=True)
        self.turn('sess_read_only', self.now - 60)
        # Hermes has no hook that would report an edit.
        self.turn('sess_hermes', self.now - 60, end='SessionEnd', harness='hermes')
        data = self.drain()
        self.assertEqual((data['potential_missing_receipts'], data['no_observed_edit']), (3, 1))
        gaps = {gap['session']: gap for gap in data['checkpoints']}
        self.assertTrue(gaps['sess_read_only'].get('no_observed_edit'))
        self.assertNotIn('no_observed_edit', gaps['sess_edit'])
        self.assertNotIn('no_observed_edit', gaps['sess_hermes'])
        for window in (data['receipt_coverage'], data['receipt_coverage']['last_7d']):
            self.assertEqual((window['total'], window['no_observed_edit'], window['missing_no_observed_edit']), (3, 1, 1))
        health = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']
        self.assertEqual((health['recent_missing_receipts'], health['recent_no_observed_edit']), (3, 1))
        self.assertRegex(self.opening(run=run_python), r'2 with possible edits.*1 more without observed edits')

    def test_opening_is_silent_until_a_gap_has_an_edit(self):
        """Headless `agy -p` runs leave gaps without edits; alone they say nothing at the opening (#1749)."""
        warning = 'Prior checkpoints may lack structured receipts'
        for index in range(2):
            self.enqueue('SessionStart', f'agy_{index}', self.now - 60, 'antigravity', prompted=True)
            self.enqueue('Stop', f'agy_{index}', self.now - 50, 'antigravity')
        recent = self.drain()['receipt_coverage']['last_7d']
        self.assertNotIn(warning, self.opening())
        # The counts stay in the files doctor reads.
        self.assertEqual((recent['missing'], recent['missing_no_observed_edit']), (2, 2))
        self.turn('edited', self.now - 40, edit=True)
        self.drain()
        self.assertIn(warning + ' (1 with possible edits in the last 7 days, 2 more without observed edits)',
                      self.opening())

    def test_opening_names_gaps_that_all_have_edits_as_before(self):
        self.turn('edited', self.now - 40, edit=True)
        self.drain()
        self.assertIn('Prior checkpoints may lack structured receipts (1 in the last 7 days); ', self.opening())

    def test_antigravity_read_only_turn_reports_no_observed_edit_and_turn_scope(self):
        self.turn('ag_read_prompt', self.now - 60, harness='antigravity')
        self.enqueue('SessionStart', 'ag_read_first', self.now - 30, 'antigravity', prompted=True)
        self.enqueue('Stop', 'ag_read_first', self.now - 20, 'antigravity')
        data = self.drain()
        self.assertEqual((data['potential_missing_receipts'], data['no_observed_edit']), (2, 2))
        self.assertEqual(set(data['scope_limits']), {'missing_prompt_event'})
        self.assertEqual({(gap['session'], gap['harness'], gap['scope'], gap.get('no_observed_edit'))
                          for gap in data['checkpoints']}, {('ag_read_prompt', 'antigravity', 'turn', True),
                          ('ag_read_first', 'antigravity', 'turn', True)})
        coverage = data['receipt_coverage']
        self.assertEqual((coverage['total'], coverage['covered'], coverage['missing']), (2, 0, 2))
        for window in (coverage, coverage['last_7d'], coverage['last_30d']):
            self.assertEqual((window['no_observed_edit'], window['missing_no_observed_edit']), (2, 2))

    def test_antigravity_checkpoint_without_turn_at_uses_terminal_only_scope(self):
        engine = SyncEngine(self.vault, self.state)
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            db.execute('INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at,edit_at) '
                       "VALUES ('antigravity','ag_terminal',?,0,?,0)", (self.now - 10, self.now - 20))
        engine.sync()
        data = self.gaps()
        gap, = data['checkpoints']
        self.assertEqual(gap['scope'], 'terminal_only')
        self.assertIs(gap.get('no_observed_edit'), True)
        self.assertNotIn('antigravity', data['scope_limits'])

class SessionEditMarkerTest(CoverageFixture):
    """A CLI write opens the Stop reminder window of the client session it runs in (#212)."""

    def setUp(self):
        super().setUp()
        self.markers = self.state / 'receipt-reminders'
        self.seed('knowledge/concepts/kilit.md', '# Kilit\n')

    def mark(self, *source, state=None, **environment):
        with patch.dict(os.environ, environment), chdir(self.vault):
            cli_beyin_v3.mark_session_edit(state or self.state, self.vault, *source)

    def marker(self, session, kind='edited'):
        return self.markers / f'{sha(session)}.{kind}'

    def data(self, session, kind='edited'):
        return json.loads(self.marker(session, kind).read_text(encoding='utf-8'))

    def test_a_later_write_adds_its_lesson_but_does_not_move_the_last_edit(self):
        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID='session'):
            cli_beyin_v3.mark_session_edit(self.state)  # a caller without a vault
        self.assertIn('at', self.data('session'))
        os.utime(self.marker('session'), (1700000000, 1700000000))
        self.mark(CLAUDE_CODE_SESSION_ID='session')
        self.assertEqual(self.marker('session').stat().st_mtime, 1700000000)
        self.mark('knowledge/concepts/kilit.md', CLAUDE_CODE_SESSION_ID='session')
        self.assertIs(self.data('session').get('knowledge'), True)
        self.assertEqual(self.marker('session').stat().st_mtime, 1700000000)

    def test_cli_write_outside_the_vault_still_marks_the_session(self):
        env = dict(isolated_env(self.root / 'home'), CLAUDE_CODE_SESSION_ID='external')
        with patch.dict(os.environ, env, clear=True), chdir(self.root):
            cli_beyin_v3.mark_session_edit(self.state, self.vault)
        self.assertEqual(len(list(self.markers.glob('*.edited'))), 1)

    def test_no_marker_without_a_session_or_with_reminders_off(self):
        self.mark()
        blocked = self.state / 'file.txt'
        blocked.write_text('not a directory', encoding='utf-8')
        for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID'):
            self.mark(**{name: 'session', 'BEYIN_V3_NO_RECEIPT_REMINDER': '1'})
            self.mark(state=blocked, **{name: 'session'})
        self.assertFalse(self.markers.exists())

    def test_nested_clients_each_get_their_marker(self):
        outer = {'PI_SESSION_ID': 'pi', 'CLAUDE_CODE_SESSION_ID': 'claude'}
        # An unreadable marker of one session must not block the others.
        self.markers.mkdir()
        self.marker('claude').write_text('{corrupt', encoding='utf-8')
        self.mark('knowledge/concepts/kilit.md', ANTIGRAVITY_CONVERSATION_ID='ag', **outer)
        self.assertTrue(self.marker('claude', 'cli').is_file())
        self.assertIn('at', self.data('ag', 'cli'))
        self.assertFalse(self.marker('pi', 'cli').exists())
        for session in ('ag', 'pi'):
            self.assertIn('at', self.data(session))
            self.assertIs(self.data(session).get('knowledge'), True)
        self.marker('claude').unlink()
        self.mark('knowledge/concepts/kilit.md', **outer)
        self.assertIs(self.data('claude').get('knowledge'), True)
        self.assertTrue(self.marker('claude', 'cli').is_file())

    def test_env_session_never_answers_with_another_clients_session(self):
        claude = {'CLAUDE_CODE_SESSION_ID': 'claude'}
        inner = {'ANTIGRAVITY_CONVERSATION_ID': 'ag', 'PI_SESSION_ID': 'pi'}
        for environment, harness, session in ((claude | inner, 'antigravity', 'ag'), (claude | inner, 'claude', 'claude'),
            (claude | inner, 'pi', 'pi'), (claude | inner, None, 'claude'), (inner, 'antigravity', 'ag'),
            (inner, None, 'ag'), (inner, 'claude', None),
            (claude | {'BEYIN_V3_SESSION_ID': 'explicit'}, 'antigravity', 'explicit'), (claude, 'antigravity', None),):
            with self.subTest(environment=environment, harness=harness), patch.dict(os.environ, environment, clear=True):
                self.assertEqual(cli_beyin_v3.env_session(harness), session and sha(session)[:24])

class ReceiptScopeTest(InstalledVault):
    """Receipt reminders ignore known edits outside the vault (#567), with real installs."""
    NAME = 'Synthetic Vault'

    def setUp(self):
        super().setUp()
        self.outside = self.root / 'outside'
        self.outside.mkdir()

    def invoke(self, event, session, harness='claude', run=run_here, **fields):
        result = run(self.vault / '.claude/scripts/beyin_v3_hook.py',
                     ['--vault', self.vault, '--state', self.state, '--harness', harness], self.vault, self.env,
                     dict(hook_event_name=event, session_id=session, **fields))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def check_edit(self, session, tool_input, expected, harness='claude', run=run_here, **fields):
        self.assertEqual(self.invoke('PostToolUse', session, harness, run,
                                     tool_name='apply_patch' if 'command' in tool_input else 'Write',
                                     tool_input=tool_input, **fields), {})
        marker = self.state / 'receipt-reminders' / (sha(session) + '.edited')
        self.assertEqual(marker.exists(), expected, session)
        stop = self.invoke('Stop', session, harness, run)
        self.assertEqual(stop.get('decision') == 'block', expected, stop)

    def test_absolute_relative_and_traversal_paths(self):
        (self.outside / 'output.txt').write_text('synthetic output', encoding='utf-8')
        (self.vault / 'note.md').write_text('# synthetic note', encoding='utf-8')
        output = str(self.outside / 'output.txt')
        cases = [('outside', {'file_path': output}, False, {}),
            ('sibling-prefix', {'path': str(self.root / 'Synthetic Vault sibling' / 'out.txt')}, False, {}),
            ('outside-notebook', {'notebook_path': str(self.outside / 'notebook.ipynb')}, False, {}),
            ('relative-outside', {'file_path': 'output.txt'}, False, {'cwd': str(self.outside)}),
            ('traversal', {'file_path': '../outside/output.txt'}, False, {'cwd': str(self.vault)}),
            ('inside', {'file_path': str(self.vault / 'note.md')}, True, {}),
            ('relative-inside', {'file_path': 'note.md'}, True, {'cwd': str(self.vault)}), ('unknown', {}, True, {}),
            ('patch-unknown-cwd', {'command': '*** Begin Patch\n*** Delete File: ' +
                                 str(self.outside / 'old.md') + '\n*** End Patch'}, True, {}),
            ('relative-unknown-cwd', {'file_path': 'note.md'}, True, {}),
            ('mixed-unknown-relative', {'file_path': output, 'path': 'note.md'}, True, {}),
            ('mixed-malformed', {'file_path': output, 'path': []}, True, {}),
            ('malformed-command', {'file_path': output, 'command': []}, True, {}),]
        for session, tool_input, expected, fields in cases:
            with self.subTest(session=session):
                self.check_edit(session, tool_input, expected, **fields)

    def test_patch_deletions_moves_and_mixed_paths(self):
        cases = [('delete-outside', '*** Delete File: ../outside/deleted.md', False),
            ('delete-inside', '*** Delete File: deleted.md', True),
            ('move-outside', '*** Update File: ../outside/old.md\n*** Move to: ../outside/new.md', False),
            ('move-inside-out', '*** Update File: old.md\n*** Move to: ../outside/new.md', True),
            ('move-out-inside', '*** Update File: ../outside/old.md\n*** Move to: new.md', True),
            ('mixed', '*** Add File: ../outside/out.md\n+x\n*** Add File: inside.md\n+y', True),
            ('malformed-patch-header', '*** Update File: ../outside/out.md\n*** Delete File:', True),
            ('unsupported-patch-header', '*** Update File: ../outside/out.md\n*** Unknown File: inside.md', True),
            ('outside-add-update', '*** Add File: ../outside/out.md\n+x\n*** Update File: ../outside/other.md', False),]
        for session, headers, expected in cases:
            with self.subTest(session=session):
                self.check_edit(session, {'command': '*** Begin Patch\n' + headers + '\n*** End Patch'},
                                expected, harness='codex', cwd=str(self.vault))

    def test_outside_edits_do_not_close_or_prevent_a_real_edit_window(self):
        outside = {'file_path': str(self.outside / 'output.txt')}
        inside = {'file_path': str(self.vault / 'note.md')}
        self.check_edit('outside-then-inside', outside, False, run=run_python)
        self.check_edit('outside-then-inside', inside, True, run=run_python)
        self.invoke('PostToolUse', 'inside-then-outside', tool_input=inside)
        self.check_edit('inside-then-outside', outside, True)

    def test_symlink_escape_and_inside_target(self):
        (self.outside / 'file.md').write_text('# outside', encoding='utf-8')
        (self.vault / 'file.md').write_text('# inside', encoding='utf-8')
        try:
            (self.vault / 'escape').symlink_to(self.outside, target_is_directory=True)
            (self.outside / 'into-vault').symlink_to(self.vault, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlink creation unavailable: ' + str(exc))
        self.check_edit('symlink-out', {'file_path': str(self.vault / 'escape/file.md')}, False)
        self.check_edit('symlink-in', {'file_path': str(self.outside / 'into-vault/file.md')}, True)

OWN = '3f2a9c1e-8b7d-4e2f-9a1b-0c5d6e7f8a9b'
OTHER = '7c1d2e3f-0a9b-4c8d-8e7f-6a5b4c3d2e1f'

class RawSessionReceiptTest(CoverageFixture):
    # The client's own ID must close its reminder and coverage gap (#1415).
    def setUp(self):
        super().setUp()
        self.seed('notes/is.md', '# İş\n')
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.engine.sync()

    def remind(self, event, session, harness='claude'):
        payload = {'session_id': session, 'hook_event_name': event, 'cwd': str(self.vault)}
        if event == 'PostToolUse':
            payload.update(tool_name='Edit', tool_input={'file_path': str(self.vault / 'notes/is.md')})
        return hook.receipt_reminder(payload, self.state, harness, event, vault=self.vault)

    def receipt(self, ident, session, harness='claude'):
        self.engine.receipt(ident, 'Bitti.\nKavram: [[is]]', ['notes/is.md'], harness, session=session)

    def test_stop_accepts_the_clients_own_id_and_no_other(self):
        for harness, session in (('claude', OWN), ('codex', '019b4a7e-5c21-7d30-9f42-1b8e6c0a5d73')):
            with self.subTest(harness=harness):
                self.remind('PostToolUse', session, harness)
                self.receipt('other-' + harness, OTHER, harness)
                self.receipt('client-' + harness, session, 'pi')
                self.assertIn('--session ' + sha(session)[:24], json.dumps(self.remind('Stop', session, harness)),
                              'another session or client proves nothing')
                self.remind('PostToolUse', session + 'b', harness)
                self.receipt('own-' + harness, session + 'b', harness)
                self.assertNotIn('--session ' + sha(session + 'b')[:24], json.dumps(self.remind('Stop', session + 'b', harness)))
        with self.engine.store._connect() as db:
            stored = json.loads(db.execute("SELECT payload FROM receipts WHERE id='own-claude'").fetchone()[0])
        self.assertEqual(stored['session'], OWN + 'b', 'the receipt keeps the ID it was given')

    def test_stop_checks_both_ends_of_the_edit_window_in_one_scan(self):
        self.remind('PostToolUse', OWN)
        self.receipt('own', OWN)
        statements, connect = [], sqlite3.connect

        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db
        with patch.object(sqlite3, 'connect', traced):
            self.assertIsNone(self.remind('Stop', OWN))
        self.assertEqual(sum('from receipts' in sql.lower() for sql in statements), 1)

    def test_a_receipt_of_the_same_clock_tick_follows_the_edit(self):
        # Python before 3.13 reads a clock on Windows that moves in steps of up to 16 ms.
        self.receipt('own', OWN)
        database = self.state / 'memory.sqlite3'
        with self.engine.store._connect() as db:
            stored = json.loads(db.execute("SELECT payload FROM receipts WHERE id='own'").fetchone()[0])
        written = datetime.fromisoformat(stored['created_at']).timestamp()
        for edited, count in ((written, 1), (written + 7e-7, 1), (written + 0.001, 0)):
            with self.subTest(edited=edited - written):
                self.assertEqual(len(hook._get_session_receipts(database, 'claude', sha(OWN)[:24], edited, OWN)), count)

    def test_the_gap_report_counts_it_for_its_own_session_only(self):
        now = time.time()
        queue = self.state / 'hook-queue'
        queue.mkdir(exist_ok=True)
        for session in (OWN, OTHER):
            for step, event in enumerate(('UserPromptSubmit', 'PostToolUse', 'Stop')):
                (queue / f'{session[:4]}-{step}.json').write_text(json.dumps(
                    {'harness': 'claude', 'event': event, 'session': sha(session)[:24], 'at': now - 60 + step}), encoding='utf-8')
        self.receipt('own', OWN)
        hook.drain_queue(self.vault, self.state)
        report = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual([row['session'] for row in report['checkpoints']], [sha(OTHER)[:24]])
        self.assertEqual((report['receipt_coverage']['covered'], report['receipt_coverage']['total']), (1, 2))

    def test_chat_trace_counts_the_turns_as_covered(self):
        # Only a turn a human typed is counted; the client says so in its environment.
        os.environ['CLAUDE_CODE_ENTRYPOINT'] = 'claude-desktop'
        os.environ.pop('CLAUDE_CODE_SESSION_ATTENDED', None)
        chat_trace.configure(self.state, enabled=True)
        ask = lambda turn: chat_trace.hint(self.state, 'claude', {'session_id': OWN, 'turn_id': str(turn), 'prompt': f'Soru {turn}'})
        ask(1)
        self.receipt('own', OWN)
        ask(2)
        marker = self.state / chat_trace.SESSIONS / ('claude-' + sha(OWN)[:24] + '.json')
        self.assertEqual(json.loads(marker.read_text(encoding='utf-8'))['covered'], 1)

if __name__ == '__main__':
    unittest.main()
