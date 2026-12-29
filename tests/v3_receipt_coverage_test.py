"""Which sessions still lack a receipt: coverage, gaps, the opening warning and the edit window (#78, #212)."""
from contextlib import chdir, closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from datetime import date
import io
import tempfile
import unicodedata
from unittest.mock import patch

from v3_product_test import InstalledVault, VaultCase, load_script
from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, clean_environ, inherited_env, isolated_env, run_python, snapshot
from v3_update_test import PreparedFolder

sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

cli_beyin_v3 = load_script(ROOT / 'scripts/beyin_v3.py')
import beyin_entry
import beyin_v3_hook as hook
from beyin_v3_index import dir_key
import beyin_v3_projections as projections
from beyin_v3_projections import _hidden_ref_sources, latest_receipts, recent_receipts, receipt_coverage, _checkpoint_schema
from beyin_v3_sync import SyncEngine
from v3_sync_test import MODULE, load_module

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

    def test_doctor_shows_edited_sessions_first_then_the_newest_and_the_file_keeps_all(self):
        # The two sessions with a seen edit are the oldest.
        for n in range(14):
            self.turn(f's{n:02}', self.now - 100 * (n + 1), edit=n > 11)
        kept = self.drain()
        shown = self.doctor()['receipt-gaps.json']
        self.assertEqual([row['session'] for row in shown['checkpoints']], ['s12', 's13', *(f's{n:02}' for n in range(8))])
        self.assertEqual((shown['potential_missing_receipts'], len(kept['checkpoints'])), (14, 14))
        self.assertEqual(shown['checkpoints'][0], kept['checkpoints'][0])
        self.assertEqual(self.gaps(), kept)

    def test_a_damaged_list_does_not_stop_doctor(self):
        self.engine_with_note()
        for value in (None, 'x' * 50, {'a': 1}, 3, [], [None, 'x', 7]):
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

    @classmethod
    def setUpClass(cls):
        cls._temp = ScratchDirectory(prefix='v3-receipt-scope-')
        cls.addClassCleanup(cls._temp.cleanup)
        cls.root = Path(cls._temp.name).resolve()
        cls.vault = cls.root / cls.NAME
        cls.vault.mkdir()
        cls.state = cls.root / 'state'
        cls.env = isolated_env(cls.root / 'home')
        cls.env['BEYIN_UPDATES_OFF'] = '1'
        done = install_here(cls.vault, cls.state, cls.env, repeated=False)
        if done.returncode:
            raise AssertionError(done.stderr.decode('utf-8', errors='replace'))
        cls.outside = cls.root / 'outside'
        cls.outside.mkdir()
        cls._prepared = PreparedFolder(cls.root)

    def setUp(self):
        self._prepared.restore()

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

class ReceiptReader(unittest.TestCase):
    def setUp(self):
        self.vault = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.vault / 'receipts').mkdir()
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE records(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE markdown_sources(id TEXT PRIMARY KEY, source TEXT NOT NULL);
            CREATE INDEX source_lookup ON markdown_sources(source);
            CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
        ''')
        self.scans = []
        self.db.set_trace_callback(lambda sql: self.scans.append(sql)
                                  if sql == 'SELECT source FROM markdown_sources' else None)

    def clear(self):
        for table in ('records', 'markdown_sources', 'receipts', 'metadata'):
            self.db.execute('DELETE FROM ' + table)

    def record(self, source, **metadata):
        self.db.execute('INSERT OR REPLACE INTO records VALUES (?,?)',
                        (source, json.dumps({'source': source, **metadata})))
        self.db.execute('INSERT OR REPLACE INTO markdown_sources VALUES (?,?)', (source, source))

    def setting(self, key, values):
        self.db.execute('INSERT INTO metadata VALUES (?,?)', (key, json.dumps(values)))

    def receipt(self, number, ref='notes/public.md', session='selected'):
        ident = f'event-{number:03d}'
        event = {'event_id': ident, 'summary': ident, 'refs': [ref] if isinstance(ref, str) else ref,
                 'created_at': '2026-10-31T12:00:00Z', 'session': session}
        self.db.execute('INSERT INTO receipts VALUES (?,?)', (ident, json.dumps(event)))
        path = self.vault / 'receipts' / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
        path.write_text('Synthetic receipt.\n', encoding='utf-8')
        return path

    def test_excluded_ancestors_in_any_spelling(self):
        alias = unicodedata.normalize('NFD', 'ARÇLAR-i-ı')
        self.setting(projections.EXCLUDED_DIRS_ROW, [dir_key('araclar'), dir_key('Arçlar-İ-I')])
        below = ['araclar/arac.py', 'araclar/not.md', 'araclar/NOT.MD', 'araclar/veri.json', 'ARACLAR/alt/arac.sh',
                 alias + '/NOT.MD', alias + '/ARAC.PY', alias + '\\veri.json']
        beside = ['notlar/arac.py', 'notlar/not.md', 'araclar.md', 'notlar/araclar']
        self.assertEqual(_hidden_ref_sources(self.db, below + beside), set(below))
        self.db.execute('DROP TABLE markdown_sources')
        self.assertEqual(_hidden_ref_sources(self.db, below), set(below))

    def test_latest_skips_missing_refs_but_stops_after_a_bounded_walk(self):
        live = 'notlar/genel.md'
        self.record(live, visibility='internal')
        (self.vault / 'notlar').mkdir()
        (self.vault / live).write_text('Genel not.\n', encoding='utf-8')
        self.receipt(0, live)
        for number in range(1, 3001):
            self.receipt(number, [live, f'eski/not-{number}.md'])
            if number == 100:
                self.assertEqual(next(latest_receipts(self.db, self.vault))[1]['event_id'], 'event-000')
        with patch.object(projections, '_hidden_ref_sources', wraps=_hidden_ref_sources) as gate:
            self.assertIsNone(next(latest_receipts(self.db, self.vault), None))
        self.assertLessEqual(sum(len(call.args[1]) for call in gate.call_args_list), 3 * 1024)

    def test_alias_scans_stay_bounded_across_hidden_batches(self):
        for number in range(1000):
            self.record(f'notes/{number}.md', visibility='private' if number else 'public')
        for spelling, expected in [('notes/0.md', 'event-199'), ('notes/1.md', 'event-000'), ('NOTES/1.MD', 'event-000')]:
            with self.subTest(spelling=spelling):
                self.db.execute('DELETE FROM receipts')
                for number in range(200):
                    self.receipt(number, spelling if number else 'notes/0.md')
                self.scans.clear()
                _, event = next(latest_receipts(self.db, self.vault))
                self.assertEqual(event['event_id'], expected)
                self.assertLessEqual(len(self.scans), 1 if expected == 'event-199' else 5)

    def test_privacy_and_sources_are_rechecked_after_each_yield(self):
        changes = ('visibility', 'alias-index', 'unreadable', 'provenance',
                   'excluded-directory', 'excluded-script', 'missing-source', 'symlink-source')
        for change in changes:
            with self.subTest(change=change):
                self.clear()
                self.record('notes/public.md', visibility='public')
                if change not in ('alias-index', 'excluded-script'):
                    self.record('vendor/target.md', visibility='public')
                # First skip a private receipt so the first yielded public receipt
                # comes from an expanded batch that also inspected the next target.
                self.record('notes/hidden.md', visibility='private')
                self.receipt(4, 'notes/hidden.md')
                self.receipt(3)
                target = self.receipt(2, 'VENDOR/TARGET.MD' if change == 'alias-index'
                                      else 'vendor/target.py' if change == 'excluded-script' else 'vendor/target.md')
                self.receipt(1)
                reader = latest_receipts(self.db, self.vault)
                self.assertEqual(next(reader)[1]['event_id'], 'event-003')
                if change in ('visibility', 'alias-index'):
                    self.record('vendor/target.md', visibility='private')
                elif change == 'missing-source':
                    target.unlink()
                elif change == 'symlink-source':
                    replacement = self.vault / 'replacement.md'
                    replacement.write_text('Synthetic replacement.\n', encoding='utf-8')
                    target.unlink()
                    try:
                        target.symlink_to(replacement)
                    except OSError as exc:
                        self.skipTest('Symlinks unavailable: ' + str(exc))
                elif change.startswith('excluded-'):
                    self.setting('index_excluded_dirs', ['vendor'])
                else:
                    self.setting({'unreadable': 'index_unreadable_sources',
                                  'provenance': 'receipt_view_sources'}[change], ['vendor/target.md'])
                self.assertEqual([event['event_id'] for _, event in reader], ['event-001'])

    def test_sessions_order_and_missing_sources_stay_filtered(self):
        self.record('notes/public.md', visibility='public')
        self.receipt(5, session='other')
        self.receipt(4).unlink()
        self.receipt(3)
        self.receipt(2, session='other')
        self.receipt(1)
        self.assertEqual([event['event_id'] for _, event in latest_receipts(
            self.db, self.vault, {'selected'})], ['event-003', 'event-001'])

    def test_private_and_untrusted_aliases_use_unicode_casefold(self):
        source = 'knowledge/Özel-öğüşç-İ-ı-ß.md'
        alias = 'KNOWLEDGE/öZEL-ÖĞÜŞÇ-i\u0307-ı-SS.MD'
        for metadata in ({'visibility': 'private'}, {'trust': 'untrusted'}, {'trusted': False},
                         {'status': 'untrusted'}, {'kind': 'untrusted'}):
            with self.subTest(metadata=metadata):
                self.record(source, **metadata)
                self.assertEqual(_hidden_ref_sources(self.db, [source, alias]), {source, alias})

    def test_private_and_unreadable_sources_are_hidden_under_every_spelling(self):
        pairs = (('case', 'knowledge/ozel.md', 'KNOWLEDGE/OZEL.MD'),
            ('nfc-nfd', 'knowledge/Özel.md', unicodedata.normalize('NFD', 'knowledge/Özel.md')),
            ('İ-i', 'knowledge/İstanbul.md', 'knowledge/istanbul.md'), ('I-ı', 'knowledge/Işık.md', 'knowledge/ışık.md'),
            ('ı-i', 'knowledge/ısı.md', 'knowledge/isi.md'),)
        for name, source, alias in pairs:
            for state in ('private', 'unreadable', 'public'):
                with self.subTest(name=name, state=state):
                    self.clear()
                    if state == 'unreadable':
                        self.setting('index_unreadable_sources', [source])
                    else:
                        self.record(source, visibility=state)
                    for refs in ([alias], [alias, source]):
                        self.assertEqual(_hidden_ref_sources(self.db, refs), set() if state == 'public' else set(refs))

    def test_alias_lookup_works_while_a_caller_iterates_the_same_connection(self):
        # SQLite cannot register a function while a statement is open on the connection.
        self.record('knowledge/ozel.md', visibility='private')
        self.db.execute('INSERT INTO receipts VALUES (?,?)', ('r', json.dumps({'refs': ['KNOWLEDGE/OZEL.MD']})))
        for ident in 'stuv':  # the cursor reads one row ahead: later calls run with it still open
            self.db.execute('INSERT INTO receipts VALUES (?,?)', (ident, json.dumps({'refs': ['knowledge/yok.md']})))
        hidden = [_hidden_ref_sources(self.db, json.loads(payload)['refs'])
                  for (payload,) in self.db.execute('SELECT payload FROM receipts ORDER BY id')]
        self.assertEqual(hidden, [{'KNOWLEDGE/OZEL.MD'}] + [set()] * 4)

    def test_existing_receipt_alias_is_hidden_without_sync_or_rewrite(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/ozel.md').write_text('Synthetic private note.\n', encoding='utf-8')
        self.record('knowledge/ozel.md', visibility='private')
        self.receipt(1, 'KNOWLEDGE/OZEL.MD')
        before = self.db.execute('SELECT payload FROM receipts').fetchall()
        self.assertEqual(list(latest_receipts(self.db, self.vault)), [])
        item, = recent_receipts(self.db, vault=self.vault, today=date(2026, 10, 31))['items']
        self.assertEqual((item['refs'], item['refs_withheld']), ([], {'private': 1, 'missing': 0}))
        self.assertEqual(self.db.execute('SELECT payload FROM receipts').fetchall(), before)

    def test_large_ref_batch_only_withholds_private_aliases(self):
        visibilities = ({'visibility': 'private'}, {}, {'visibility': 'internal'}, {'visibility': 'public'})
        refs, hidden = ['knowledge/missing.md'], set()
        for number in range(505):
            source = 'knowledge/note-%d.md' % number
            metadata = visibilities[number % 4]
            self.record(source, **metadata)
            refs += [source, source.upper()]
            if metadata.get('visibility') == 'private':
                hidden.update(refs[-2:])
        self.assertEqual(_hidden_ref_sources(self.db, refs), hidden)

class ReceiptHeadTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'receipts').mkdir(parents=True)
        for ref in ('one.md', 'two.md'):
            (self.vault / ref).write_text('Public control.', encoding='utf-8')
        self.engine = load_module().SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.db = sqlite3.connect(self.state / 'memory.sqlite3')
        self.addCleanup(self.db.close)

    def add(self, ident, stamp='2026-05-06T00:00:00Z', *, ref='one.md', session='alpha', legacy=False):
        event = dict(event_id=ident, created_at=stamp, session=session, harness='claude',
                     refs=[ref], summary='Claim for ' + ident)
        path = self.vault / 'receipts' / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
        path.write_text(projections.render_receipt(event), encoding='utf-8')
        if legacy:
            self.change('INSERT OR REPLACE INTO receipts VALUES (?,?)', ident, json.dumps(event))
        return path

    def change(self, statement, *values):
        with self.db:
            self.db.execute(statement, values)

    def sync(self):
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')

    def latest(self, sessions=None, *, reads=None):
        loaded = []
        original = json.loads

        def decode(payload, *args, **kwargs):
            obj = original(payload, *args, **kwargs)
            if isinstance(obj, dict) and 'event_id' in obj and 'summary' in obj:
                loaded.append(obj['event_id'])
            return obj
        with patch.object(projections.json, 'loads', decode):
            result = projections.current_receipt(self.db, self.vault, self.state, sessions)
        if reads is not None:
            self.assertEqual(len(loaded), reads)
        return result[1]['event_id'] if result else None

    def test_warm_session_loads_one_claim_even_for_equal_instants(self):
        for i in range(40):
            self.add(f'b-{i:03d}')
        self.add('c', '2026-05-05T22:00:00-02:00', session='beta')
        self.add('z', '2026-05-06T01:59:59.999999+02:00')
        self.add('a', '2026-05-06T00:00:00')
        self.sync()
        self.db.execute('PRAGMA query_only=ON')
        self.assertEqual(self.latest(reads=1), 'c')
        self.assertEqual(self.latest({'beta'}, reads=1), 'c')
        self.assertEqual(self.latest({'alpha'}), 'b-039')
        self.assertIsNone(self.latest(set()))

    def test_old_writer_replay_edit_and_forget_invalidate_even_before_sync(self):
        self.add('initial')
        self.sync()
        self.add('z-last', legacy=True)
        self.assertEqual(self.latest(), 'z-last')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'z-last')
        raw, = self.db.execute("SELECT payload FROM receipts WHERE id='initial'").fetchone()
        self.change("UPDATE receipts SET payload=? WHERE id='initial'", raw.replace('2026-05-06', '2026-05-07'))
        self.assertEqual(self.latest(), 'initial')
        self.add('initial', legacy=True)
        self.assertEqual(self.latest(), 'z-last')
        self.sync()
        self.change("DELETE FROM receipts WHERE id='z-last'")
        self.assertEqual(self.latest(), 'initial')
        self.assertFalse(self.db.execute("SELECT 1 FROM metadata WHERE key='receipt_head_v1'").fetchone())

    def test_private_changed_removed_and_quarantined_heads_do_not_shadow_other_work(self):
        self.add('earlier')
        head = self.add('newest', ref='two.md')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'newest')
        other = self.vault / 'two.md'
        original = other.read_bytes()
        other.write_text('---\nvisibility: private\n---\nNo longer visible.', encoding='utf-8')
        self.assertEqual(self.latest(), 'earlier')
        other.write_bytes(original)
        self.assertEqual(self.latest(reads=1), 'newest')
        raw = head.read_bytes()
        head.write_bytes(raw.replace(b'"internal"', b'"private"'))
        self.assertEqual(self.latest(), 'earlier')
        head.unlink()
        self.assertEqual(self.latest(), 'earlier')
        head.write_bytes(raw)
        self.change("INSERT INTO receipt_view_receipts VALUES ('newest')")
        self.assertEqual(self.latest(), 'earlier')

    def test_a_receipt_from_a_clock_that_ran_ahead_is_not_the_latest(self):
        now = 1_778_000_000  # 2026-05-05
        with patch.object(projections.time, 'time', lambda: now + 365 * 86400):
            self.add('earlier', '2026-05-04T10:00:00Z')
            self.add('wrong-year', '2027-05-05T10:00:00Z')
            self.sync()
            self.assertEqual(self.latest(), 'wrong-year')
        with patch.object(projections.time, 'time', lambda: now):
            self.assertEqual(self.latest(), 'earlier')  # the stored hint still names the other one
            self.add('today', '2026-05-05T16:00:00Z')
            self.engine.sync(full=True)  # reports the stored sync time in the future once
            self.assertEqual(self.latest(reads=1), 'today')
            self.assertEqual(self.latest({'alpha'}), 'today')
        with patch.object(projections.time, 'time', lambda: now - 7 * 365 * 86400):
            self.assertIsNotNone(self.latest())  # a clock that runs behind still shows a receipt

    def test_rollback_corrupt_or_missing_hints_and_disabled_trigger_are_safe(self):
        self.add('earlier')
        self.sync()
        query = "SELECT value FROM metadata WHERE key='receipt_head_v1'"
        restored, = self.db.execute(query).fetchone()
        self.add('newest')
        self.sync()
        hint, = self.db.execute(query).fetchone()
        self.assertRegex(hint, r'^[0-9]+:[0-9a-f]{64}$')
        with self.assertRaises(RuntimeError), self.db:
            self.db.execute("DELETE FROM receipts WHERE id='newest'")
            self.assertEqual(self.latest(), 'earlier')
            raise RuntimeError('abort')
        self.assertEqual(self.latest(reads=1), 'newest')
        older = self.db.execute("SELECT rowid FROM receipts WHERE id='earlier'").fetchone()[0]
        for bad in ('', 'not a locator', str(older) + ':' + hint.split(':')[1], restored):
            with self.subTest(hint=bad):
                self.change("UPDATE metadata SET value=? WHERE key='receipt_head_v1'", bad)
                self.assertEqual(self.latest(), 'newest')
                self.sync()  # a full sync repairs it
                self.assertEqual(self.latest(reads=1), 'newest')
        self.change("DELETE FROM metadata WHERE key='receipt_head_v1'")
        self.assertEqual(self.latest(), 'newest')
        self.sync()
        self.change('DROP TRIGGER invalidate_receipt_head_insert')
        self.add('z-new', legacy=True)
        self.assertEqual(self.latest(), 'z-new')
        self.sync()
        self.assertEqual(self.latest(reads=1), 'z-new')

    def test_hint_does_not_extend_candidate_or_reference_budget(self):
        self.add('earlier')
        path = self.add('newest')
        self.sync()
        path.unlink()
        with patch.object(projections, 'LATEST_RECEIPT_CANDIDATES', 1):
            self.assertIsNone(self.latest())
        with patch.object(projections, 'LATEST_RECEIPT_REFS', 3):
            self.assertIsNone(self.latest())
        self.assertEqual(self.latest(), 'earlier')


TOKEN = 'github_pat_' + 'A1b2C3d4E5' * 4

def session_key(raw):
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]

class ReceiptCliTest(InstalledVault):
    NAME = 'Beyin Ölçüm'

    @classmethod
    def setUpClass(cls):
        cls._temp = ScratchDirectory(prefix='v3-receipt-cli-')
        cls.addClassCleanup(cls._temp.cleanup)
        cls.root = Path(cls._temp.name).resolve()
        cls.vault = cls.root / cls.NAME
        cls.vault.mkdir()
        cls.state = cls.root / 'state'
        cls.env = isolated_env(cls.root / 'home')
        cls.env['BEYIN_UPDATES_OFF'] = '1'
        done = install_here(cls.vault, cls.state, cls.env, repeated=False)
        if done.returncode:
            raise AssertionError(done.stderr.decode('utf-8', errors='replace'))
        notes = cls.vault / 'notes'
        notes.mkdir(parents=True, exist_ok=True)
        for name in ('ilk.md', 'ikinci.md'):
            (notes / name).write_text('# Kaynak\n', encoding='utf-8')
        cls._prepared = PreparedFolder(cls.root)

    def setUp(self):
        self._prepared.restore()

    def beyin(self, *args, payload=None, env=None, cwd=None, run=run_here):
        return run(self.vault / 'beyin.py', args, cwd or self.vault, env or self.env, payload)

    def cli(self, *args, **options):
        return self.beyin('receipt', *args, **options)

    def submit(self, *args, **options):
        result = self.cli(*args, **options)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8'))
        return json.loads(result.stdout)

    def saved(self, event_id):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
        self.assertIsNotNone(row)
        return json.loads(row[0])

    def test_embedded_receipt_preserves_caller_output_encoding(self):
        cli = load_script(Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py')
        for encoding in ('ascii', 'cp1252'):
            with self.subTest(encoding=encoding):
                with closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='backslashreplace')) as stdout, \
                     closing(io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='backslashreplace')) as stderr:
                    before = (stdout.encoding, stdout.errors, stderr.encoding, stderr.errors)
                    with patch.object(sys, 'stdout', stdout), patch.object(sys, 'stderr', stderr), \
                         patch.object(sys, 'stdin', io.StringIO()):
                        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                            'receipt', '--event-id', 'embedded-' + encoding,
                            '--summary', 'Ölçüm kaydedildi. Öğrenilen: yok', '--ref', 'notes/ilk.md'], return_result=True)
                    self.assertEqual((code, result['status']), (0, 'succeeded'))
                    self.assertEqual((stdout.encoding, stdout.errors, stderr.encoding, stderr.errors), before)
                    self.assertEqual((stdout.buffer.getvalue(), stderr.buffer.getvalue()), (b'', b''))

    def test_flags_file_and_stdin_give_the_same_receipt(self):
        payload = {'event_id': 'same-payload', 'summary': 'Doğrulandı.\nÖğrenilen: yok',
                   'refs': ['notes/ikinci.md', 'notes/ilk.md'], 'session': 'claude-session'}
        flags = self.submit('--harness', 'claude', '--session', payload['session'],
                            '--event-id', payload['event_id'], '--summary', payload['summary'],
                            '--ref', payload['refs'][0], '--ref', payload['refs'][1])
        saved = self.saved(payload['event_id'])
        self.assertEqual({key: value for key, value in saved.items() if key != 'created_at'},
                         dict(payload, harness='claude'))
        source = self.vault / flags['source']
        original = source.read_bytes()
        receipt_json = self.root / 'receipt.json'
        receipt_json.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(self.submit('--harness', 'claude', '--file', receipt_json), flags)
        self.assertEqual(self.submit('--harness', 'claude', payload=payload), flags)
        self.assertEqual(self.saved(payload['event_id']), saved)
        self.assertEqual(source.read_bytes(), original)

    def test_long_raw_session_uses_the_checkpoint_key_in_flags_and_json(self):
        # #1415 uses the same session id as checkpoint.
        raw = 'local-' + 'ab' * 32
        payload = {'event_id': 'long-session', 'summary': 'Synthetic result', 'refs': ['notes/ilk.md'], 'session': raw}

        def submit(**changes):
            return self.submit('--harness', 'hermes', '--file', '-', payload=dict(payload, **changes))
        result = self.submit('--harness', 'hermes', '--session', raw,
                             '--event-id', payload['event_id'], '--summary', payload['summary'],
                             '--ref', payload['refs'][0])
        self.assertEqual(self.saved(payload['event_id'])['session'], session_key(raw))
        self.assertEqual(submit(), result)
        self.assertEqual(submit(session=session_key(raw)), result)
        accepted = 'a_b-' * 16
        submit(event_id='session-at-limit', session=accepted)
        self.assertEqual(self.saved('session-at-limit')['session'], accepted)
        submit(event_id='session-over-limit', session=accepted + 'z')
        self.assertEqual(self.saved('session-over-limit')['session'], session_key(accepted + 'z'))

    def test_raw_channel_session_joins_its_checkpoint_and_learning_candidate(self):
        raw = 'telegram:42'
        checkpoint = self.root / 'checkpoint.json'
        checkpoint.write_text(json.dumps({'receipt': {'event_id': 'from-checkpoint', 'summary': 'Synthetic result',
                                                      'refs': ['notes/ilk.md']}}), encoding='utf-8')
        done = self.beyin('checkpoint', '--file', checkpoint, '--harness', 'hermes', '--session', raw)
        self.assertEqual(json.loads(done.stdout)['steps']['receipt'], 'succeeded', done.stdout)
        staged = self.beyin('learn', '--candidate', 'Synthetic lesson', '--source', 'notes/ikinci.md', '--session', raw)
        self.assertEqual(staged.returncode, 0, staged.stderr.decode('utf-8'))
        result = self.submit('--harness', 'hermes', '--session', raw, '--event-id', 'bare',
                             '--summary', 'Synthetic result', '--ref', 'notes/ikinci.md')
        self.assertEqual(self.saved('bare')['session'], session_key(raw))
        self.assertEqual(self.saved('from-checkpoint')['session'], session_key(raw))
        self.assertEqual(result.get('candidates_resolved'), 1)
        for blank in ('', '  ', 5):
            with self.subTest(session=blank):
                refused = self.cli('--harness', 'hermes', '--file', '-', payload={
                    'event_id': 'blank', 'summary': 'Synthetic result', 'refs': ['notes/ilk.md'], 'session': blank})
                self.assertNotEqual(refused.returncode, 0)
                self.assertIn('invalid receipt session', (refused.stdout + refused.stderr).decode('utf-8'))

    def test_summary_text_is_saved_as_written(self):
        turkish = 'İş tamamlandı; çığ ve şüphe kontrol edildi.\nDoğrulama: geçti.\nÖğrenilen: yok'
        literal = r'Doğrulandı.\nÖğrenilen: yok'
        mixed = 'İlk satır.\r\nİkinci satır.\nÖğrenilen: yok'
        for event, text, saved in (('turkish', turkish, turkish), ('literal-backslash-n', literal, literal)):
            with self.subTest(event):
                result = self.submit('--event-id', event, '--summary', text, '--ref', 'notes/ilk.md')
                self.assertEqual(self.saved(event)['summary'], saved)
                self.assertIn((saved + '\n').encode('utf-8'), (self.vault / result['source']).read_bytes())
        # Windows PowerShell 5.1 `Set-Content -Encoding UTF8` and `Out-File` write a BOM.
        for event, raw, saved in (('line-endings', mixed.encode('utf-8'), mixed.replace('\r\n', '\n')),
                                  ('bom', b'\xef\xbb\xbf' + turkish.encode('utf-8'), turkish)):
            with self.subTest(event):
                summary_file = self.root / 'özet.txt'
                summary_file.write_bytes(raw)
                self.submit('--event-id', event, '--summary-file', summary_file, '--ref', 'notes/ilk.md')
                self.assertEqual(self.saved(event)['summary'], saved)
        self.submit('--file', '-', payload={'event_id': 'line-endings', 'summary': mixed, 'refs': ['notes/ilk.md']})

    def test_an_input_file_that_is_not_utf8_is_named(self):
        ansi = self.root / 'ansi.txt'
        ansi.write_bytes('Toplantı özeti şöyle'.encode('cp1254'))
        before = snapshot(self.vault)
        flags = ['--event-id', 'ansi', '--summary-file', ansi, '--ref', 'notes/ilk.md']
        for command, option in ((['receipt', *flags], '--summary-file'),
                                (['chat-trace', 'write', '--harness', 'claude', '--session', 'a' * 24,
                                  '--file', ansi], '--file')):
            # Outside the vault the secret check reads the file first.
            for cwd in (self.vault, self.root):
                with self.subTest(command=command[0], outside=cwd == self.root):
                    result = self.beyin(*command, cwd=cwd)
                    self.assertEqual(result.returncode, 1)
                    error = json.loads(result.stdout.decode('utf-8') or result.stderr.decode('utf-8'))
                    self.assertEqual(error['error'], 'Utf8InputError', error)
                    self.assertIn(f'{option} {ansi} is not valid UTF-8', error['message'])
        self.assertEqual(snapshot(self.vault), before)

    def test_harness_and_session_come_from_flag_then_payload_then_environment(self):
        stdin, codex = ('--file', '-'), ('--harness', 'codex')
        file = ('--file', self.root / 'receipt.json')
        antigravity = {'harness': 'antigravity', 'session': 'ag-session-1'}
        in_claude = session_key('synthetic-claude')
        cases = (  # name, inside a Claude shell, arguments, payload fields (None: flags), harness, session
            ('flags', False, (), None, 'codex', None),
            # A bare receipt in a Claude-only shell is that session's receipt (#212, #368).
            ('flags-in-claude', True, (), None, 'claude', in_claude),
            ('flags-codex-in-claude', True, codex, None, 'codex', None), ('json', False, stdin, {}, 'codex', None),
            ('json-in-claude', True, stdin, {}, 'claude', in_claude),
            ('json-flag-codex-in-claude', True, (*codex, *stdin), {}, 'codex', None),
            ('json-codex-in-claude', True, stdin, {'harness': 'codex'}, 'codex', None),
            ('json-claude-in-claude', True, stdin, {'harness': 'claude'}, 'claude', in_claude),
            ('json-session-in-claude', True, stdin, {'session': 'manual'}, 'codex', 'manual'),
            ('json-antigravity-bare', False, (), antigravity, 'antigravity', 'ag-session-1'),
            ('json-antigravity-dash', False, stdin, antigravity, 'antigravity', 'ag-session-1'),
            ('json-antigravity-file', False, file, antigravity, 'antigravity', 'ag-session-1'),
            ('json-flag-wins', False, ('--harness', 'claude', *stdin), {'harness': 'antigravity'}, 'claude', None),)
        for name, claude, args, fields, harness, session in cases:
            with self.subTest(name):
                env = dict(self.env, CLAUDE_CODE_SESSION_ID='synthetic-claude') if claude else self.env
                wanted = {'event_id': name, 'summary': 'Doğrulandı.\nÖğrenilen: yok', 'refs': ['notes/ilk.md']}
                if fields is None:
                    result = self.submit(*args, '--event-id', name, '--summary', wanted['summary'],
                                         '--ref', 'notes/ilk.md', env=env)
                else:
                    payload = dict(wanted, **fields)
                    file[1].write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
                    result = self.submit(*args, env=env, payload=None if args is file else payload)
                wanted['harness'] = harness
                if session:
                    wanted['session'] = session
                saved = self.saved(name)
                saved.pop('created_at')
                self.assertEqual(saved, wanted)
                self.assertIn(f'"harness": "{harness}"', (self.vault / result['source']).read_text(encoding='utf-8'))

    def test_json_payload_without_a_required_field_or_object_says_so(self):
        good = {'event_id': 'alan', 'summary': 'Öğrenilen: yok', 'refs': ['notes/ilk.md']}
        cases = [({k: v for k, v in good.items() if k != name}, 'event id and summary required')
                 for name in ('event_id', 'summary')]
        cases += [(value, 'receipt payload must be a JSON object') for value in (['alan'], 'alan', 5)]
        for harness in ((), ('--harness', 'codex')):
            for payload, message in cases:
                with self.subTest(payload=payload, harness=harness):
                    before = snapshot(self.vault)
                    result = self.cli(*harness, '--file', '-', payload=payload)
                    self.assertEqual(result.returncode, 1, result.stdout.decode('utf-8'))
                    self.assertEqual(json.loads(result.stderr.decode('utf-8')),
                                     {'error': 'ValueError', 'message': message})
                    self.assertEqual(snapshot(self.vault), before)
        self.submit('--file', '-', payload=good)

    def test_help_lists_file_and_link_options(self):
        help_text = self.cli('--help').stdout
        for flag in (b'--summary-file', b'--link'):
            self.assertIn(flag, help_text)

    def test_wrong_flags_exit_two_and_write_nothing(self):
        event, summary, ref = ('--event-id', 'wrong'), ('--summary', 'Summary'), ('--ref', 'notes/ilk.md')
        summary_file, session = ('--summary-file', 'unused.txt'), ('--session', 'session')
        cases = [((*summary, *ref), b'--event-id is required'),
                 ((*event, *ref), b'--summary or --summary-file is required'),
                 ((*event, *summary, *summary_file, *ref), b'use exactly one of --summary and --summary-file'),
                 ((*event, *summary), b'--ref is required')]
        for flag in (event, summary, summary_file, ref, session):
            cases.append((flag[:1], flag[0].encode()))
            cases.extend((('--file', path, *flag), b'--file cannot be combined') for path in ('-', 'receipt.json'))
        before = snapshot(self.vault), snapshot(self.state)
        for args, message in cases:
            result = self.cli(*args)
            self.assertEqual((result.returncode, result.stdout), (2, b''), args)
            self.assertIn(message, result.stderr, args)
            self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_links_name_external_results_beside_vault_refs(self):
        pull = 'https://github.com/avenoxai/avenoxbeyin/pull/320#issuecomment-1'
        flags = self.submit('--harness', 'claude', '--event-id', 'linked', '--summary', 'PR açıldı.',
                            '--ref', 'notes/ilk.md', '--link', pull, '--link', 'http://örnek.test/a:b', '--link', pull)
        saved = self.saved('linked')
        self.assertEqual(saved['links'], [pull, 'http://örnek.test/a:b'])  # kept in order, once each
        self.assertEqual(saved['refs'], ['notes/ilk.md'])
        self.assertIn(pull, (self.vault / flags['source']).read_text(encoding='utf-8'))
        payload = {'event_id': 'linked', 'summary': 'PR açıldı.', 'refs': ['notes/ilk.md'],
                   'links': [pull, 'http://örnek.test/a:b']}
        self.assertEqual(self.submit('--harness', 'claude', '--file', '-', payload=payload), flags)
        changed = self.cli('--harness', 'claude', '--file', '-', payload=dict(payload, links=[pull]))
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn('collision', changed.stderr.decode('utf-8') + changed.stdout.decode('utf-8'))
        recap = self.beyin('recap')
        self.assertEqual(recap.returncode, 0, recap.stderr.decode('utf-8'))
        item = next(item for item in json.loads(recap.stdout)['items'] if item['source'] == flags['source'])
        self.assertEqual(item['links'], saved['links'])
        (self.state / 'memory.sqlite3').unlink()
        rebuilt = self.beyin('sync')
        self.assertEqual(rebuilt.returncode, 0, rebuilt.stderr.decode('utf-8'))
        self.assertEqual(self.saved('linked')['links'], saved['links'])

        plain = self.submit('--event-id', 'no-links', '--summary', 'Öğrenilen: yok', '--ref', 'notes/ilk.md')
        self.assertNotIn('links', self.saved('no-links'))
        self.assertNotIn('"links"', (self.vault / plain['source']).read_text(encoding='utf-8'))

    def test_unsafe_links_are_refused_and_nothing_is_written(self):
        cases = [[link] for link in (
            'notes/ilk.md', 'ftp://example.com/a', 'javascript:alert(1)', 'https://user:pw@example.com/',
            'https://example.com/a b', 'https://example.com/\x07', 'https:///no-host',
            'https://example.com/?token=' + TOKEN, 'https://example.com/' + 'a' * 2048)]
        cases.append(['https://example.com/' + str(n) for n in range(21)])
        before = snapshot(self.vault)
        for links in cases:
            with self.subTest(link=links[0][:40], count=len(links)):
                flags = [part for link in links for part in ('--link', link)]
                result = self.cli('--event-id', 'unsafe', '--summary', 'Özet', '--ref', 'notes/ilk.md', *flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(snapshot(self.vault), before)  # no receipt source; state may hold a first sync

    def test_synced_links_have_the_same_secret_and_count_gate(self):
        cases = [['https://example.com/?token=' + TOKEN], ['https://example.com/?token=' + TOKEN.replace('_', '%5F')],
            ['https://example.com/' + str(n) for n in range(21)],]
        receipts = self.vault / 'receipts'
        receipts.mkdir(exist_ok=True)
        for index, links in enumerate(cases):
            ident = 'remote-unsafe-' + str(index)
            path = receipts / (hashlib.sha256(ident.encode()).hexdigest() + '.md')
            data = {'kind': 'receipt', 'event_id': ident, 'harness': 'codex', 'refs': ['notes/ilk.md'],
                    'links': links, 'visibility': 'internal', 'created_at': '2026-10-12T12:00:00+00:00'}
            path.write_text('---\n' + json.dumps(data) + '\n---\nRemote outcome\n', encoding='utf-8')
        before = snapshot(receipts)
        result = self.beyin('sync')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'degraded')
        self.assertEqual(snapshot(receipts), before)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 0)
        recap = self.beyin('recap')
        self.assertNotIn(TOKEN.encode(), recap.stdout)
        self.assertEqual(json.loads(recap.stdout)['items'], [])

    def test_an_invalid_json_harness_writes_neither_vault_nor_state(self):
        unused = self.root / 'unused-state'
        before = snapshot(self.vault)
        for bad in ('', None, 123, ['claude'], 'unknown-client', 'manual'):
            payload = {'event_id': 'bad-harness', 'harness': bad, 'summary': 'Özet', 'refs': ['notes/ilk.md']}
            for options in ((), ('--state', unused)):
                with self.subTest(harness=bad, options=options):
                    result = self.beyin(*options, 'receipt', '--file', '-', payload=payload)
                    self.assertEqual(result.returncode, 1, result.stderr.decode('utf-8'))
                    self.assertEqual(json.loads(result.stderr),
                                     {'error': 'ValueError', 'message': 'invalid receipt harness'})
                    self.assertFalse(unused.exists())
                    self.assertEqual(snapshot(self.vault), before)

    def test_explicit_harness_reports_state_failure_before_reading_json(self):
        state = self.root / 'blocked-state'
        state.write_bytes(b'not a directory')
        result = self.beyin('--state', state, 'receipt', '--harness', 'claude', '--file', self.root / 'missing.json')
        self.assertEqual(result.returncode, 1, result.stderr.decode('utf-8'))
        self.assertEqual(json.loads(result.stderr)['error'], 'FileExistsError')


if __name__ == '__main__':
    unittest.main()
