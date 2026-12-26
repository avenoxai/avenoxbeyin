"""Which sessions still lack a receipt: coverage, gaps, the opening warning and the edit window (#78, #212)."""
from contextlib import chdir, closing
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import (ROOT, ScratchDirectory, clean_environ, inherited_env, isolated_env, run_installer,
                                run_python)

sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

cli_spec = importlib.util.spec_from_file_location('cli_beyin_v3', ROOT / 'scripts/beyin_v3.py')
cli_beyin_v3 = importlib.util.module_from_spec(cli_spec)
cli_spec.loader.exec_module(cli_beyin_v3)
import beyin_entry
import beyin_v3_hook as hook
from beyin_v3_projections import receipt_coverage, _checkpoint_schema
from beyin_v3_sync import SyncEngine

DAY = 86400
HOOK = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat()


def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class CoverageFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.state.mkdir()
        # mark_session_edit reads BEYIN_V3_NO_RECEIPT_REMINDER from os.environ in process (#887).
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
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


class ReceiptCoverageTest(CoverageFixture):
    def test_two_workers_can_prepare_a_new_index_at_the_same_time(self):
        """A second worker that adds the checkpoint columns first must not fail this one's drain."""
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
        data = self.drain()

        coverage = data['receipt_coverage']
        self.assertEqual([coverage[key] for key in ('total', 'covered', 'missing', 'ratio')], [2, 1, 1, 0.5])
        self.assertEqual(data['potential_missing_receipts'], 1)
        self.assertEqual(len(data['checkpoints']), 1, 'promptless sessions must not inflate the gap count (#212)')

        doc = self.doctor(run=run_python)
        self.assertEqual(doc['potential_missing_receipts'], 1)
        coverage = doc['receipt_coverage']
        self.assertEqual([coverage[key] for key in ('total', 'covered', 'ratio')], [2, 1, 0.5])
        self.assertIn('Oturum kaydı kapsamı: %50 (1/2 oturum, son 7 gün: %50)',
                      beyin_entry.human_result(doc, 'doctor'))

    def test_coverage_zero_sessions_returns_none_ratio(self):
        with SyncEngine(self.vault, self.state).store._connect() as db:
            cov = receipt_coverage(db, now=self.now)
        self.assertEqual((cov['total'], cov['covered'], cov['missing']), (0, 0, 0))
        self.assertIsNone(cov['ratio'])
        self.assertIsNone(cov['last_7d']['ratio'])
        self.assertIsNone(cov['last_30d']['ratio'])

    def test_coverage_time_windows_measured_from_reference_now(self):
        now = 1800000000.0
        # The last one was recorded while the clock was a year ahead: it counts in the total only.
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
        self.assertEqual(doc['knowledge_freshness']['total_receipts'], 0)
        self.assertEqual(doc['review']['due_count'], 0)
        self.assertEqual(doc['supersedes']['dead_count'], 0)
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
        fixtures = (
            ('hermes', 'synthetic-never-final', 0, now - 60, now - 60),
            ('hermes', 'synthetic-later-turn', now - 90, now - 50, now - 50),
            ('hermes', 'synthetic-finalized', now - 40, now - 80, now - 80),
            ('hermes', 'synthetic-no-prompt', 0, now - 30, 0),
            ('claude', 'synthetic-other-harness', 0, now - 20, now - 20),
        )
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            db.executemany('INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at) '
                           'VALUES (?,?,?,?,?)', fixtures)
        engine.sync()
        gaps_path = self.state / 'receipt-gaps.json'
        before = gaps_path.read_bytes()
        gaps = json.loads(before)
        base_coverage = gaps['receipt_coverage']
        self.assertEqual((base_coverage['total'], base_coverage['missing']), (1, 1))
        self.assertEqual(gaps['potential_missing_receipts'], 1)
        self.assertNotIn('hermes_without_terminal', base_coverage)

        warning = 'Hermes: 2 oturumda son tur için kapanış sinyali gözlenmedi'
        doc = self.doctor()
        self.assertEqual(doc['receipt_coverage'], dict(base_coverage, hermes_without_terminal=2))
        rendered = beyin_entry.human_result(doc, 'doctor')
        self.assertIn(warning, rendered)
        self.assertNotIn('synthetic-never-final', rendered)
        self.assertNotIn('synthetic-later-turn', rendered)
        self.assertEqual(gaps_path.read_bytes(), before)

        # The diagnostic is still useful when there is no eligible coverage denominator.
        with engine.store._connect() as db:
            db.execute("DELETE FROM receipt_checkpoints WHERE session = 'synthetic-finalized'")
        engine.sync()
        doc = self.doctor()
        self.assertEqual(doc['receipt_coverage']['total'], 0)
        self.assertIsNone(doc['receipt_coverage']['ratio'])
        self.assertEqual(doc['receipt_coverage']['hermes_without_terminal'], 2)
        self.assertIn(warning, beyin_entry.human_result(doc, 'doctor'))

        gaps_path.unlink()
        doc = self.doctor()
        self.assertIsNone(doc['potential_missing_receipts'])
        self.assertEqual(doc['receipt_coverage'], {'hermes_without_terminal': 2})
        self.assertFalse(gaps_path.exists())

    def test_first_prompt_delivered_as_session_start_counts(self):
        """Hermes and OpenCode send the first user prompt as SessionStart; a one-prompt session still counts."""
        for harness, end in (('opencode', 'Stop'), ('hermes', 'SessionEnd'), ('antigravity', 'SessionEnd')):
            payload = {'hook_event_name': 'SessionStart', 'session_id': 'one-' + harness,
                       'event_id': harness + '-start'}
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
        """Such a receipt never covers a session and never breaks sync or doctor."""
        engine = SyncEngine(self.vault, self.state)
        for session in ('sess_ok', 'sess_bad'):
            self.turn(session, self.now - 60)
        self.drain()
        rows = {'ok': {'session': 'sess_ok', 'created_at': iso(self.now - 10).replace('+00:00', 'Z')},
                'null': {'session': 'sess_bad', 'created_at': None},
                'missing': {'session': 'sess_bad'},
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

    def test_schema_migration_adds_prompt_at_and_edit_at(self):
        with SyncEngine(self.vault, self.state).store._connect() as db:
            db.execute('DROP TABLE IF EXISTS receipt_checkpoints')
            db.execute('CREATE TABLE receipt_checkpoints(harness TEXT, session TEXT, at REAL, '
                       'turn_at REAL DEFAULT 0, PRIMARY KEY(harness,session))')
            db.execute("INSERT INTO receipt_checkpoints VALUES ('claude', 'legacy_sess', 100.0, 50.0)")
            _checkpoint_schema(db)
            columns = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
        self.assertLessEqual({'prompt_at', 'edit_at'}, columns)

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
        # The marker prevents a repeated scan of the folder.
        with engine.store._connect() as db:
            self.assertTrue(db.execute("SELECT value FROM metadata WHERE key='edit_at_backfilled'").fetchone())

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
        # The warning comes from the gaps drained before. A detached worker could outlive the test's folder.
        done = run(HOOK, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], ROOT,
                   inherited_env(BEYIN_V3_NO_SPAWN='1'), {'hook_event_name': 'SessionStart', 'session_id': 'opening'})
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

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
            self.assertEqual((window['total'], window['no_observed_edit'], window['missing_no_observed_edit']),
                             (3, 1, 1))
        health = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']
        self.assertEqual((health['recent_missing_receipts'], health['recent_no_observed_edit']), (3, 1))
        self.assertIn('Prior checkpoints may lack structured receipts (2 with possible edits in the last 7 days, '
                      '1 more without observed edits)', self.opening(run=run_python))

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
        # The first prompt of a single-turn session arrives on SessionStart.
        self.enqueue('SessionStart', 'ag_read_first', self.now - 30, 'antigravity', prompted=True)
        self.enqueue('Stop', 'ag_read_first', self.now - 20, 'antigravity')
        data = self.drain()
        self.assertEqual((data['potential_missing_receipts'], data['no_observed_edit']), (2, 2))
        self.assertEqual(data['scope_limits'],
                         {'missing_prompt_event': 'terminal_only; receipt attribution may be incomplete'})
        self.assertEqual({(gap['session'], gap['harness'], gap['scope'], gap.get('no_observed_edit'))
                          for gap in data['checkpoints']},
                         {('ag_read_prompt', 'antigravity', 'turn', True),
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

    def test_coverage_counts_sessions_without_prompt_separately(self):
        """The global bridge has no UserPromptSubmit event: kept out of the ratio, but counted."""
        self.turn('sess_vault', self.now - 50)
        for session in ('sess_bridge_receipt', 'sess_bridge_quiet'):
            self.turn(session, self.now - 45, prompt=False)
        self.drain()
        receipt = {'event_id': 'bridge-receipt', 'harness': 'claude', 'session': 'sess_bridge_receipt',
                   'summary': 'Done work.', 'refs': ['notes/task.md'], 'created_at': iso(self.now - 10)}
        with SyncEngine(self.vault, self.state).store._connect() as db:
            db.execute('INSERT INTO receipts VALUES (?,?)', ('bridge-receipt', json.dumps(receipt)))
            cov = receipt_coverage(db, now=self.now, state=self.state)
        self.assertEqual((cov['total'], cov['covered'], cov['missing']), (1, 0, 1))
        self.assertEqual((cov['without_prompt'], cov['without_prompt_with_receipt']), (2, 1))
        self.assertEqual(cov['last_7d']['without_prompt'], 2)
        self.assertEqual(cov['last_30d']['without_prompt_with_receipt'], 1)


class SessionEditMarkerTest(CoverageFixture):
    """A CLI write opens the Stop reminder window of the client session it runs in (#212)."""

    def setUp(self):
        super().setUp()
        self.markers = self.state / 'receipt-reminders'
        note = self.vault / 'knowledge/concepts/kilit.md'
        note.parent.mkdir(parents=True)
        note.write_text('# Kilit\n', encoding='utf-8')

    def mark(self, *source, state=None, **environment):
        # Outside the vault the session belongs to a project of the global bridge.
        with patch.dict(os.environ, environment), chdir(self.vault):
            cli_beyin_v3.mark_session_edit(state or self.state, self.vault, *source)

    def marker(self, session, kind='edited'):
        return self.markers / f'{sha(session)}.{kind}'

    def data(self, session, kind='edited'):
        return json.loads(self.marker(session, kind).read_text(encoding='utf-8'))

    def test_a_later_write_adds_its_lesson_but_does_not_move_the_last_edit(self):
        """The Stop hook reads the marker's file time as the last edit; note-create of the lesson is none."""
        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID='session'):
            cli_beyin_v3.mark_session_edit(self.state)  # a caller without a vault
        self.assertIn('at', self.data('session'))
        os.utime(self.marker('session'), (1700000000, 1700000000))
        self.mark(CLAUDE_CODE_SESSION_ID='session')
        self.assertEqual(self.marker('session').stat().st_mtime, 1700000000)
        self.mark('knowledge/concepts/kilit.md', CLAUDE_CODE_SESSION_ID='session')
        self.assertIs(self.data('session').get('knowledge'), True)
        self.assertEqual(self.marker('session').stat().st_mtime, 1700000000)

    def test_no_marker_without_a_session_or_with_reminders_off(self):
        self.mark()
        for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID'):
            self.mark(**{name: 'session', 'BEYIN_V3_NO_RECEIPT_REMINDER': '1'})
        self.assertFalse(self.markers.exists())

    def test_a_filesystem_error_never_reaches_the_write(self):
        blocked = self.state / 'file.txt'
        blocked.write_text('not a directory', encoding='utf-8')
        for name in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID'):
            self.mark(state=blocked, **{name: 'session'})

    def test_an_antigravity_write_leaves_edited_cli_and_knowledge(self):
        self.mark('knowledge/concepts/kilit.md', ANTIGRAVITY_CONVERSATION_ID='ag')
        self.assertIn('at', self.data('ag'))
        self.assertIs(self.data('ag').get('knowledge'), True)
        self.assertIn('at', self.data('ag', 'cli'))

    def test_nested_clients_each_get_their_marker(self):
        outer = {'PI_SESSION_ID': 'pi', 'CLAUDE_CODE_SESSION_ID': 'claude'}
        # An unreadable marker of one session must not block the others.
        self.markers.mkdir()
        self.marker('claude').write_text('{corrupt', encoding='utf-8')
        self.mark('knowledge/concepts/kilit.md', ANTIGRAVITY_CONVERSATION_ID='ag', **outer)
        self.assertTrue(self.marker('claude', 'cli').is_file())
        self.assertTrue(self.marker('ag', 'cli').is_file())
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
        for environment, harness, session in (
            (claude | inner, 'antigravity', 'ag'),
            (claude | inner, 'claude', 'claude'),
            (claude | inner, 'pi', 'pi'),
            (claude | inner, None, 'claude'),
            (inner, 'antigravity', 'ag'),
            (inner, None, 'ag'),
            (inner, 'claude', None),
            (claude | {'BEYIN_V3_SESSION_ID': 'explicit'}, 'antigravity', 'explicit'),
            (claude, 'antigravity', None),
        ):
            with self.subTest(environment=environment, harness=harness), \
                    patch.dict(os.environ, environment, clear=True):
                self.assertEqual(cli_beyin_v3.env_session(harness), session and sha(session)[:24])


class ReceiptScopeTest(unittest.TestCase):
    """Receipt reminders ignore known edits outside the vault (#567), with real installs."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-receipt-scope-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'Synthetic Vault'
        self.state = self.root / 'state'
        self.outside = self.root / 'outside'
        for folder in (self.vault, self.outside):
            folder.mkdir()
        self.env = isolated_env(self.root / 'home')
        result = run_installer(self.vault, self.state, self.env, text=True, errors='replace')
        self.assertEqual(result.returncode, 0, result.stderr)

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
        cases = [
            ('outside', {'file_path': output}, False, {}),
            ('sibling-prefix', {'path': str(self.root / 'Synthetic Vault sibling' / 'out.txt')}, False, {}),
            ('outside-notebook', {'notebook_path': str(self.outside / 'notebook.ipynb')}, False, {}),
            ('relative-outside', {'file_path': 'output.txt'}, False, {'cwd': str(self.outside)}),
            ('traversal', {'file_path': '../outside/output.txt'}, False, {'cwd': str(self.vault)}),
            ('inside', {'file_path': str(self.vault / 'note.md')}, True, {}),
            ('relative-inside', {'file_path': 'note.md'}, True, {'cwd': str(self.vault)}),
            ('unknown', {}, True, {}),
            ('patch-unknown-cwd', {'command': '*** Begin Patch\n*** Delete File: ' +
                                 str(self.outside / 'old.md') + '\n*** End Patch'}, True, {}),
            ('relative-unknown-cwd', {'file_path': 'note.md'}, True, {}),
            ('mixed-unknown-relative', {'file_path': output, 'path': 'note.md'}, True, {}),
            ('mixed-malformed', {'file_path': output, 'path': []}, True, {}),
            ('malformed-command', {'file_path': output, 'command': []}, True, {}),
        ]
        for session, tool_input, expected, fields in cases:
            with self.subTest(session=session):
                self.check_edit(session, tool_input, expected, **fields)

    def test_patch_deletions_moves_and_mixed_paths(self):
        cases = [
            ('delete-outside', '*** Delete File: ../outside/deleted.md', False),
            ('delete-inside', '*** Delete File: deleted.md', True),
            ('move-outside', '*** Update File: ../outside/old.md\n*** Move to: ../outside/new.md', False),
            ('move-inside-out', '*** Update File: old.md\n*** Move to: ../outside/new.md', True),
            ('move-out-inside', '*** Update File: ../outside/old.md\n*** Move to: new.md', True),
            ('mixed', '*** Add File: ../outside/out.md\n+x\n*** Add File: inside.md\n+y', True),
            ('malformed-patch-header', '*** Update File: ../outside/out.md\n*** Delete File:', True),
            ('unsupported-patch-header', '*** Update File: ../outside/out.md\n*** Unknown File: inside.md', True),
            ('outside-add-update', '*** Add File: ../outside/out.md\n+x\n*** Update File: ../outside/other.md', False),
        ]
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


if __name__ == '__main__':
    unittest.main()
