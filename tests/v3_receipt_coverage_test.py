"""Receipt coverage ratio tests (Issue #78)."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from v3_package_helpers import clean_environ, inherited_env

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

cli_spec = importlib.util.spec_from_file_location('cli_beyin_v3', ROOT / 'scripts/beyin_v3.py')
cli_beyin_v3 = importlib.util.module_from_spec(cli_spec)
cli_spec.loader.exec_module(cli_beyin_v3)
mark_session_edit = cli_beyin_v3.mark_session_edit
import beyin_entry
import beyin_v3_hook as hook
from beyin_v3_projections import EDIT_OBSERVING_HARNESSES, receipt_coverage, _checkpoint_schema
from beyin_v3_sync import SyncEngine


class ReceiptCoverageTest(unittest.TestCase):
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

    def _enqueue(self, event, session_id, at=None, harness='claude', **extra):
        queue_dir = self.state / 'hook-queue'
        queue_dir.mkdir(parents=True, exist_ok=True)
        t = time.time() if at is None else at
        payload = {
            'harness': harness,
            'event': event,
            'session': session_id,
            'at': t,
            **extra,
        }
        item_path = queue_dir / f"{int(t * 1000)}-{os.urandom(4).hex()}.json"
        item_path.write_text(json.dumps(payload), encoding='utf-8')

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
        self._enqueue('UserPromptSubmit', 'f' * 24)
        with patch.object(sqlite3, 'connect', lambda *args, **kwargs: connect(*args, **dict(kwargs, factory=Worker))):
            result = hook.drain_queue(self.vault, self.state)
        self.assertTrue(raced)
        self.assertEqual((result['processed'], result['failed']), (1, 0))
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_coverage_counts_sessions_with_user_prompt_submit(self):
        """Only sessions with at least one UserPromptSubmit are counted in coverage (Issue #78)."""
        engine = SyncEngine(self.vault, self.state)

        # 1. Interactive Session 1: Has UserPromptSubmit + has a receipt
        now = time.time()
        self._enqueue('SessionStart', 'sess_interactive_1', at=now - 100)
        self._enqueue('UserPromptSubmit', 'sess_interactive_1', at=now - 90)
        self._enqueue('Stop', 'sess_interactive_1', at=now - 80)

        # Drain to create checkpoint
        hook.drain_queue(self.vault, self.state)
        gaps_data = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        sess1_hashed = gaps_data['checkpoints'][0]['session']

        # Add matching receipt for Session 1
        engine.note_create('notes/work.md', 'Work completed.', {'id': 'work-1'})
        engine.receipt('evt_1', 'Completed work', ['notes/work.md'], 'claude', session=sess1_hashed)
        engine.sync()

        # 2. Interactive Session 2: Has UserPromptSubmit but NO receipt
        self._enqueue('SessionStart', 'sess_interactive_2', at=now - 50)
        self._enqueue('UserPromptSubmit', 'sess_interactive_2', at=now - 40)
        self._enqueue('Stop', 'sess_interactive_2', at=now - 30)

        # 3. Non-interactive Session 3: SessionStart + Stop only (NO UserPromptSubmit)
        self._enqueue('SessionStart', 'sess_empty_3', at=now - 20)
        self._enqueue('Stop', 'sess_empty_3', at=now - 10)

        hook.drain_queue(self.vault, self.state)

        # Verify receipt-gaps.json
        gaps_file = self.state / 'receipt-gaps.json'
        self.assertTrue(gaps_file.exists())
        data = json.loads(gaps_file.read_text(encoding='utf-8'))

        coverage = data.get('receipt_coverage')
        self.assertIsNotNone(coverage)
        # Empty session 3 without UserPromptSubmit must NOT be in coverage!
        self.assertEqual(coverage['total'], 2, "Total should count only sessions with UserPromptSubmit")
        self.assertEqual(coverage['covered'], 1, "Only sess_interactive_1 has a receipt")
        self.assertEqual(coverage['missing'], 1, "sess_interactive_2 is missing a receipt")
        self.assertEqual(coverage['ratio'], 0.5)
        self.assertEqual(data['potential_missing_receipts'], coverage['missing'])
        self.assertEqual(len(data['checkpoints']), 1,
                         'promptless sessions must not inflate the gap count (#212)')

    def test_coverage_zero_sessions_returns_none_ratio(self):
        """When there are zero sessions with user prompts, ratio is None."""
        engine = SyncEngine(self.vault, self.state)
        with engine.store._connect() as db:
            cov = receipt_coverage(db, now=time.time())
        self.assertEqual(cov['total'], 0)
        self.assertEqual(cov['covered'], 0)
        self.assertEqual(cov['missing'], 0)
        self.assertIsNone(cov['ratio'])
        self.assertIsNone(cov['last_7d']['ratio'])
        self.assertIsNone(cov['last_30d']['ratio'])

    def test_coverage_time_windows_measured_from_reference_now(self):
        """7-day and 30-day windows must be measured relative to the reference timestamp."""
        engine = SyncEngine(self.vault, self.state)
        now = 1800000000.0  # Fixed reference point

        # Session A: 3 days ago (within 7d, within 30d, all_time)
        t_a = now - 3 * 86400
        self._enqueue('SessionStart', 'sess_a', at=t_a)
        self._enqueue('UserPromptSubmit', 'sess_a', at=t_a + 1)
        self._enqueue('Stop', 'sess_a', at=t_a + 2)

        # Session B: 15 days ago (outside 7d, within 30d, all_time)
        t_b = now - 15 * 86400
        self._enqueue('SessionStart', 'sess_b', at=t_b)
        self._enqueue('UserPromptSubmit', 'sess_b', at=t_b + 1)
        self._enqueue('Stop', 'sess_b', at=t_b + 2)

        # Session C: 45 days ago (outside 7d, outside 30d, all_time)
        t_c = now - 45 * 86400
        self._enqueue('SessionStart', 'sess_c', at=t_c)
        self._enqueue('UserPromptSubmit', 'sess_c', at=t_c + 1)
        self._enqueue('Stop', 'sess_c', at=t_c + 2)

        # Session D: recorded while the clock was a year ahead (all_time only)
        t_d = now + 365 * 86400
        self._enqueue('UserPromptSubmit', 'sess_d', at=t_d)
        self._enqueue('Stop', 'sess_d', at=t_d + 1)

        hook.drain_queue(self.vault, self.state)

        with engine.store._connect() as db:
            cov = receipt_coverage(db, now=now)

        self.assertEqual(cov['total'], 4)
        self.assertEqual(cov['last_30d']['total'], 2)  # A and B
        self.assertEqual(cov['last_7d']['total'], 1)   # A only

    def test_doctor_reports_none_for_missing_gaps_file(self):
        """Review Point 6: doctor must report potential_missing_receipts=None when receipt-gaps.json does not exist."""
        cmd = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), 'doctor']
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True, env=inherited_env())
        doc = json.loads(proc.stdout)
        self.assertIsNone(doc.get('potential_missing_receipts'))
        self.assertIsNone(doc.get('receipt_coverage'))
        self.assertEqual(doc['knowledge_freshness']['total_receipts'], 0)
        self.assertEqual(doc['review']['due_count'], 0)
        self.assertEqual(doc['supersedes']['dead_count'], 0)
        # Doctor reads through its own store; it must not build a SyncEngine and its journal.
        self.assertFalse((self.state / 'markdown-journal').exists())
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
        cmd = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), 'doctor']
        doc = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True,
                                        env=inherited_env()).stdout)
        self.assertEqual(doc['receipt_coverage']['hermes_without_terminal'], 0)
        self.assertEqual(engine.store.database.read_bytes(), before)

    def test_doctor_dynamic_coverage_and_human_output(self):
        """Review Point 5 & Human Rendering: doctor computes coverage dynamically at invocation time."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()

        self._enqueue('SessionStart', 'doc_sess_1', at=now - 50)
        self._enqueue('UserPromptSubmit', 'doc_sess_1', at=now - 40)
        self._enqueue('Stop', 'doc_sess_1', at=now - 30)

        hook.drain_queue(self.vault, self.state)
        gaps_data = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        sess1_hashed = gaps_data['checkpoints'][0]['session']

        engine.note_create('notes/doc.md', 'Doctor test note.', {'id': 'doc-1'})
        engine.receipt('evt_doc', 'Doctor receipt', ['notes/doc.md'], 'claude', session=sess1_hashed)
        engine.sync()

        # Add second session without receipt
        self._enqueue('SessionStart', 'doc_sess_2', at=now - 20)
        self._enqueue('UserPromptSubmit', 'doc_sess_2', at=now - 10)
        self._enqueue('Stop', 'doc_sess_2', at=now)
        hook.drain_queue(self.vault, self.state)

        cmd = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), 'doctor']
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True, env=inherited_env())
        doc = json.loads(proc.stdout)

        self.assertEqual(doc.get('potential_missing_receipts'), 1)
        cov = doc.get('receipt_coverage')
        self.assertIsNotNone(cov)
        self.assertEqual(cov['total'], 2)
        self.assertEqual(cov['covered'], 1)
        self.assertEqual(cov['ratio'], 0.5)

        # Human rendering test
        human_text = beyin_entry.human_result(doc, 'doctor')
        self.assertIn('Oturum kaydı kapsamı: %50 (1/2 oturum, son 7 gün: %50)', human_text)

    def test_doctor_reports_hermes_terminal_observation_without_expanding_gaps(self):
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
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

        cmd = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), 'doctor']
        doc = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True,
                                        env=inherited_env()).stdout)
        coverage = doc['receipt_coverage']
        self.assertEqual(coverage.pop('hermes_without_terminal'), 2)
        self.assertEqual(coverage, base_coverage)
        coverage['hermes_without_terminal'] = 2
        rendered = beyin_entry.human_result(doc, 'doctor')
        self.assertIn('Hermes: 2 oturumda son tur için kapanış sinyali gözlenmedi', rendered)
        self.assertNotIn('synthetic-never-final', rendered)
        self.assertNotIn('synthetic-later-turn', rendered)
        self.assertEqual(gaps_path.read_bytes(), before)

        # The diagnostic is still useful when there is no eligible coverage denominator.
        with engine.store._connect() as db:
            db.execute("DELETE FROM receipt_checkpoints WHERE session = 'synthetic-finalized'")
        engine.sync()
        doc = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True,
                                        env=inherited_env()).stdout)
        self.assertEqual(doc['receipt_coverage']['total'], 0)
        self.assertIsNone(doc['receipt_coverage']['ratio'])
        self.assertEqual(doc['receipt_coverage']['hermes_without_terminal'], 2)
        self.assertIn('Hermes: 2 oturumda son tur için kapanış sinyali gözlenmedi',
                      beyin_entry.human_result(doc, 'doctor'))

        gaps_path.unlink()
        doc = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True,
                                        env=inherited_env()).stdout)
        self.assertIsNone(doc['potential_missing_receipts'])
        self.assertEqual(doc['receipt_coverage'], {'hermes_without_terminal': 2})
        self.assertFalse(gaps_path.exists())

    def test_first_prompt_delivered_as_session_start_counts(self):
        """Hermes and OpenCode send the first user prompt as SessionStart; a one-prompt session still counts."""
        flows = {'opencode': ('SessionStart', 'Stop'), 'hermes': ('SessionStart', 'SessionEnd'),
                 'antigravity': ('SessionStart', 'SessionEnd')}
        for harness, (start, end) in flows.items():
            payload = {'hook_event_name': start, 'session_id': 'one-' + harness, 'event_id': harness + '-start'}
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
        self.assertEqual(cov['total'], 2)
        self.assertEqual(cov['missing'], 2)

    def test_unreadable_receipt_created_at_is_skipped_not_fatal(self):
        """A receipt row with a missing, null or malformed created_at never covers a session and never breaks sync or doctor."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        for session in ('sess_ok', 'sess_bad'):
            self._enqueue('UserPromptSubmit', session, at=now - 60)
            self._enqueue('Stop', session, at=now - 50)
        hook.drain_queue(self.vault, self.state)
        later = datetime.fromtimestamp(now - 10, timezone.utc).isoformat().replace('+00:00', 'Z')
        rows = {'ok': {'session': 'sess_ok', 'created_at': later},
                'null': {'session': 'sess_bad', 'created_at': None},
                'missing': {'session': 'sess_bad'},
                'malformed': {'session': 'sess_bad', 'created_at': '2026-13-45T00:00:00+00:00'}}
        with engine.store._connect() as db:
            for event_id, fields in rows.items():
                receipt = dict(fields, event_id=event_id, summary='s', refs=['notes/x.md'], harness='claude')
                db.execute('INSERT INTO receipts VALUES (?,?)', (event_id, json.dumps(receipt)))
        self.assertNotEqual(engine.sync()['status'], 'conflict')
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual([item['session'] for item in gaps['checkpoints']], ['sess_bad'])
        self.assertEqual((gaps['receipt_coverage']['covered'], gaps['receipt_coverage']['total']), (1, 2))
        cmd = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), 'doctor']
        doc = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True, env=inherited_env()).stdout)
        self.assertEqual(doc['potential_missing_receipts'], 1)
        self.assertEqual((doc['receipt_coverage']['covered'], doc['receipt_coverage']['missing']), (1, 1))

    def test_schema_migration_adds_prompt_at_cleanly(self):
        """Legacy receipt_checkpoints table without prompt_at column is migrated without errors."""
        engine = SyncEngine(self.vault, self.state)
        with engine.store._connect() as db:
            db.execute('DROP TABLE IF EXISTS receipt_checkpoints')
            db.execute('CREATE TABLE receipt_checkpoints(harness TEXT, session TEXT, at REAL, turn_at REAL DEFAULT 0, PRIMARY KEY(harness,session))')
            db.execute("INSERT INTO receipt_checkpoints VALUES ('claude', 'legacy_sess', 100.0, 50.0)")

        # Calling _checkpoint_schema or sync should migrate schema
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            cols = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
            self.assertIn('prompt_at', cols)
            self.assertIn('edit_at', cols)

    def _edit_session(self, session, now, receipt_turns, turns, harness='claude'):
        """One session: each turn is a prompt, optional edit and optional receipt, drained after its Stop."""
        engine = SyncEngine(self.vault, self.state)
        if not (self.vault / 'notes/task.md').exists():
            engine.note_create('notes/task.md', 'Work.', {'id': 'task'})
        for index, edits in enumerate(turns):
            start = now + index * 100
            self._enqueue('UserPromptSubmit', session, at=start, harness=harness)
            if edits:
                self._enqueue('PostToolUse', session, at=start + 10, harness=harness)
            hook.drain_queue(self.vault, self.state)
            if index in receipt_turns:
                event_id = f'{session}-{index}'
                engine.receipt(event_id, 'Bitti.', ['notes/task.md'], harness, session=session)
                stamp = datetime.fromtimestamp(start + 30, timezone.utc).isoformat()
                with engine.store._connect() as db:
                    db.execute("UPDATE receipts SET payload=json_set(payload,'$.created_at',?) WHERE id=?", (stamp, event_id))
            self._enqueue('Stop', session, at=start + 50, harness=harness)
            hook.drain_queue(self.vault, self.state)
        return json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))

    def test_question_after_the_receipt_keeps_the_session_covered(self):
        """A "thanks" or status turn after the receipt does not reopen finished work (#212)."""
        now = time.time() - 1000
        # Edit + receipt, then a question; also two edit turns closed by one receipt, then a question.
        data = self._edit_session('late_thanks', now, {0}, [True, False])
        data = self._edit_session('two_edit_turns', now, {1}, [True, True, False])
        self.assertEqual(data['potential_missing_receipts'], 0)
        self.assertEqual((data['receipt_coverage']['covered'], data['receipt_coverage']['total']), (2, 2))

    def test_later_edit_turn_still_needs_its_own_receipt(self):
        """A receipt from an earlier turn never covers a later turn that edited again (#212)."""
        data = self._edit_session('next_edit', time.time() - 1000, {0}, [True, True])
        self.assertEqual([item['session'] for item in data['checkpoints']], ['next_edit'])
        self.assertEqual(data['receipt_coverage']['missing'], 1)

    def test_backfill_edit_at_from_hook_done(self):
        """Historical checkpoints without edit_at are backfilled from hook-done events (#212)."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time() - 1000
        engine.note_create('notes/task.md', 'Work.', {'id': 'task'})

        # Insert legacy checkpoint without edit_at (edit_at=0), turn_at=now+100 (second turn: thanks)
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            db.execute("INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at,edit_at) VALUES ('claude','legacy_sess',?,?,?,0)",
                       (now + 150, now + 100, now + 100))
            # Receipt written at now + 50 (after turn 1 edit, before turn 2 thanks)
            event_id = 'legacy-receipt'
            receipt = {
                'event_id': event_id,
                'harness': 'claude',
                'session': 'legacy_sess',
                'summary': 'Done work.',
                'refs': ['notes/task.md'],
                'created_at': datetime.fromtimestamp(now + 50, timezone.utc).isoformat()
            }
            db.execute("INSERT INTO receipts VALUES (?,?)", (event_id, json.dumps(receipt)))

        # Before backfill: receipt at now+50 does NOT cover threshold turn_at=now+100
        with engine.store._connect() as db:
            cov = receipt_coverage(db, now=now + 200)
            self.assertEqual(cov['covered'], 0)
            self.assertEqual(cov['missing'], 1)

        # Place historical events in state/hook-done
        done_dir = self.state / 'hook-done'
        done_dir.mkdir(parents=True, exist_ok=True)
        t1_prompt = {'harness': 'claude', 'session': 'legacy_sess', 'event': 'UserPromptSubmit', 'at': now}
        t1_edit = {'harness': 'claude', 'session': 'legacy_sess', 'event': 'PostToolUse', 'at': now + 10}
        t2_prompt = {'harness': 'claude', 'session': 'legacy_sess', 'event': 'UserPromptSubmit', 'at': now + 100}
        (done_dir / 'ev1.json').write_text(json.dumps(t1_prompt), encoding='utf-8')
        (done_dir / 'ev2.json').write_text(json.dumps(t1_edit), encoding='utf-8')
        (done_dir / 'ev3.json').write_text(json.dumps(t2_prompt), encoding='utf-8')

        # Run receipt_coverage with state provided (triggers backfill)
        with engine.store._connect() as db:
            cov = receipt_coverage(db, now=now + 200, state=self.state)
            self.assertEqual(cov['covered'], 1)
            self.assertEqual(cov['missing'], 0)
            row = db.execute("SELECT edit_at FROM receipt_checkpoints WHERE session='legacy_sess'").fetchone()
            self.assertEqual(row[0], now)

        # Marker exists preventing repeated disk scan
        with engine.store._connect() as db:
            self.assertTrue(db.execute("SELECT value FROM metadata WHERE key='edit_at_backfilled'").fetchone())

    def test_backfill_preserves_harness_identity_and_rejects_invalid_events(self):
        engine = SyncEngine(self.vault, self.state)
        done = self.state / 'hook-done'
        done.mkdir()
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            for harness in ('claude', 'codex'):
                db.execute("INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at,edit_at) VALUES (?, 'shared', 300, 200, 200, 0)", (harness,))
            events = [[], {'harness': 'claude', 'session': 'shared', 'event': 'PostToolUse', 'at': 'bad'},
                      {'harness': 'claude', 'session': 'shared', 'event': 'UserPromptSubmit', 'at': 100},
                      {'harness': 'claude', 'session': 'shared', 'event': 'PostToolUse', 'at': 110},
                      {'harness': 'codex', 'session': 'shared', 'event': 'PostToolUse', 'at': 120, 'no_memory': True}]
            for index, event in enumerate(events):
                (done / f'{index}.json').write_text(json.dumps(event))
            receipt_coverage(db, now=400, state=self.state)
            values = dict(db.execute("SELECT harness,edit_at FROM receipt_checkpoints"))
            self.assertEqual(values, {'claude': 100, 'codex': 0})

    def test_coverage_reports_no_observed_edit(self):
        """Doctor coverage reports sessions without observed edits (#212, #462)."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        # Session 1: edit session
        self._enqueue('SessionStart', 'sess_edit', at=now - 50)
        self._enqueue('UserPromptSubmit', 'sess_edit', at=now - 40)
        self._enqueue('PostToolUse', 'sess_edit', at=now - 30)
        self._enqueue('Stop', 'sess_edit', at=now - 20)
        # Session 2: question-only session (no edit)
        self._enqueue('SessionStart', 'sess_no_edit', at=now - 45)
        self._enqueue('UserPromptSubmit', 'sess_no_edit', at=now - 35)
        self._enqueue('Stop', 'sess_no_edit', at=now - 25)

        hook.drain_queue(self.vault, self.state)
        with engine.store._connect() as db:
            cov = receipt_coverage(db, now=now, state=self.state)
            self.assertEqual(cov['total'], 2)
            self.assertEqual(cov['no_observed_edit'], 1)
            self.assertEqual(cov['missing_no_observed_edit'], 1)
            self.assertEqual(cov['last_7d']['no_observed_edit'], 1)
            self.assertEqual(cov['last_7d']['missing_no_observed_edit'], 1)

    def test_opening_warning_and_gaps_report_no_observed_edit_separately(self):
        """Checkpoints without observed edits are tagged in gaps and reported separately in opening warning (#462)."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        # 1. Edit session without receipt (Claude)
        self._enqueue('SessionStart', 'sess_edit_only', at=now - 60)
        self._enqueue('UserPromptSubmit', 'sess_edit_only', at=now - 55)
        self._enqueue('PostToolUse', 'sess_edit_only', at=now - 50)
        self._enqueue('Stop', 'sess_edit_only', at=now - 45)

        # 2. Read-only session without receipt (Claude: no PostToolUse)
        self._enqueue('SessionStart', 'sess_read_only', at=now - 40)
        self._enqueue('UserPromptSubmit', 'sess_read_only', at=now - 35)
        self._enqueue('Stop', 'sess_read_only', at=now - 30)

        # 3. Harness without edit observation (Hermes: no PostToolUse hook)
        self._enqueue('SessionStart', 'sess_hermes', at=now - 25, harness='hermes')
        self._enqueue('UserPromptSubmit', 'sess_hermes', at=now - 23, harness='hermes')
        self._enqueue('SessionEnd', 'sess_hermes', at=now - 20, harness='hermes')

        hook.drain_queue(self.vault, self.state)

        # Check receipt-gaps.json
        gaps_path = self.state / 'receipt-gaps.json'
        self.assertTrue(gaps_path.exists())
        gaps_data = json.loads(gaps_path.read_text(encoding='utf-8'))
        self.assertEqual(gaps_data['potential_missing_receipts'], 3)
        self.assertEqual(gaps_data['no_observed_edit'], 1)

        # Checkpoints in gaps: read-only has no_observed_edit=True
        gap_items = {g['session']: g for g in gaps_data['checkpoints']}
        self.assertTrue(gap_items['sess_read_only'].get('no_observed_edit'))
        self.assertNotIn('no_observed_edit', gap_items['sess_edit_only'])
        self.assertNotIn('no_observed_edit', gap_items['sess_hermes'])

        # Check hook-health.json
        health_data = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))
        sync_result = health_data.get('sync', {})
        self.assertEqual(sync_result.get('recent_missing_receipts'), 3)
        self.assertEqual(sync_result.get('recent_no_observed_edit'), 1)

        # Verify hook warning output
        hook_path = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'
        cmd = [sys.executable, str(hook_path), '--vault', str(self.vault),
               '--state', str(self.state), '--harness', 'claude']
        payload = {'hook_event_name': 'SessionStart', 'session_id': 'sess_check_warning'}
        # This assertion reads the gaps drained above, not worker scheduling. A detached
        # worker can outlive the hook and race TemporaryDirectory cleanup on slower CI.
        proc = subprocess.run(cmd, input=json.dumps(payload), capture_output=True, text=True, check=True,
                              env=inherited_env(BEYIN_V3_NO_SPAWN='1'))
        out = json.loads(proc.stdout)
        context = out.get('hookSpecificOutput', {}).get('additionalContext', '')
        self.assertIn('Prior checkpoints may lack structured receipts (2 with possible edits in the last 7 days, '
                      '1 more without observed edits)', context)

    def opening(self, session):
        proc = subprocess.run([sys.executable, str(ROOT / 'template/.claude/scripts/beyin_v3_hook.py'),
                               '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude'],
                              input=json.dumps({'hook_event_name': 'SessionStart', 'session_id': session}),
                              capture_output=True, text=True, check=True, env=inherited_env(BEYIN_V3_NO_SPAWN='1'))
        return json.loads(proc.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_opening_is_silent_until_a_gap_has_an_edit(self):
        """Headless `agy -p` runs leave gaps without edits; alone they say nothing at the opening (#1749)."""
        warning = 'Prior checkpoints may lack structured receipts'
        SyncEngine(self.vault, self.state)
        now = time.time()
        for index in range(2):
            self._enqueue('SessionStart', f'agy_{index}', at=now - 60 + index, harness='antigravity', prompted=True)
            self._enqueue('Stop', f'agy_{index}', at=now - 50 + index, harness='antigravity')
        hook.drain_queue(self.vault, self.state)
        self.assertNotIn(warning, self.opening('only_without_edits'))
        # The counts stay in the files doctor reads.
        recent = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))['receipt_coverage']['last_7d']
        self.assertEqual((recent['missing'], recent['missing_no_observed_edit']), (2, 2))

        self._enqueue('SessionStart', 'edited', at=now - 40)
        self._enqueue('UserPromptSubmit', 'edited', at=now - 35)
        self._enqueue('PostToolUse', 'edited', at=now - 30)
        self._enqueue('Stop', 'edited', at=now - 25)
        hook.drain_queue(self.vault, self.state)
        self.assertIn(warning + ' (1 with possible edits in the last 7 days, 2 more without observed edits)',
                      self.opening('mixed'))

    def test_opening_names_gaps_that_all_have_edits_as_before(self):
        SyncEngine(self.vault, self.state)
        now = time.time()
        self._enqueue('SessionStart', 'edited', at=now - 40)
        self._enqueue('UserPromptSubmit', 'edited', at=now - 35)
        self._enqueue('PostToolUse', 'edited', at=now - 30)
        self._enqueue('Stop', 'edited', at=now - 25)
        hook.drain_queue(self.vault, self.state)
        self.assertIn('Prior checkpoints may lack structured receipts (1 in the last 7 days); ',
                      self.opening('only_with_edits'))

    def test_antigravity_read_only_turn_reports_no_observed_edit_and_turn_scope(self):
        """Antigravity observes file edits and per-turn boundaries (#903): read-only turns report no_observed_edit and scope='turn'."""
        self.assertIn('antigravity', EDIT_OBSERVING_HARNESSES)
        self.assertNotIn('hermes', EDIT_OBSERVING_HARNESSES)
        engine = SyncEngine(self.vault, self.state)
        now = time.time()

        # 1. Multi-turn / UserPromptSubmit read-only Antigravity session (no PostToolUse)
        self._enqueue('SessionStart', 'ag_read_prompt', at=now - 60, harness='antigravity')
        self._enqueue('UserPromptSubmit', 'ag_read_prompt', at=now - 50, harness='antigravity')
        self._enqueue('Stop', 'ag_read_prompt', at=now - 40, harness='antigravity')

        # 2. Single-turn Antigravity session whose first prompt arrived on SessionStart (no PostToolUse)
        self._enqueue('SessionStart', 'ag_read_first', at=now - 30, harness='antigravity', prompted=True)
        self._enqueue('Stop', 'ag_read_first', at=now - 20, harness='antigravity')

        hook.drain_queue(self.vault, self.state)

        gaps_data = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual(gaps_data['potential_missing_receipts'], 2)
        self.assertEqual(gaps_data['no_observed_edit'], 2)
        self.assertNotIn('antigravity', gaps_data['scope_limits'])
        self.assertEqual(
            gaps_data['scope_limits'],
            {'missing_prompt_event': 'terminal_only; receipt attribution may be incomplete'},
        )

        gap_items = {item['session']: item for item in gaps_data['checkpoints']}
        self.assertEqual(set(gap_items), {'ag_read_prompt', 'ag_read_first'})
        for session_id in ('ag_read_prompt', 'ag_read_first'):
            self.assertEqual(gap_items[session_id]['harness'], 'antigravity')
            self.assertEqual(gap_items[session_id]['scope'], 'turn')
            self.assertIs(gap_items[session_id].get('no_observed_edit'), True)

        cov = gaps_data['receipt_coverage']
        self.assertEqual((cov['total'], cov['covered'], cov['missing']), (2, 0, 2))
        self.assertEqual(cov['no_observed_edit'], 2)
        self.assertEqual(cov['missing_no_observed_edit'], 2)
        self.assertEqual(cov['last_7d']['no_observed_edit'], 2)
        self.assertEqual(cov['last_7d']['missing_no_observed_edit'], 2)
        self.assertEqual(cov['last_30d']['no_observed_edit'], 2)
        self.assertEqual(cov['last_30d']['missing_no_observed_edit'], 2)

        with engine.store._connect() as db:
            direct = receipt_coverage(db, now=now, state=self.state)
            self.assertEqual(direct['no_observed_edit'], 2)
            self.assertEqual(direct['missing_no_observed_edit'], 2)

    def test_antigravity_edited_turn_uses_turn_scope_and_is_covered_by_receipt(self):
        """An edited Antigravity turn omits no_observed_edit, uses scope='turn', and closes on a later receipt."""
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('notes/task.md', 'Work.', {'id': 'task'})
        now = time.time()

        self._enqueue('SessionStart', 'ag_edit', at=now - 60, harness='antigravity')
        self._enqueue('UserPromptSubmit', 'ag_edit', at=now - 50, harness='antigravity')
        self._enqueue('PostToolUse', 'ag_edit', at=now - 40, harness='antigravity')
        self._enqueue('Stop', 'ag_edit', at=now - 30, harness='antigravity')
        hook.drain_queue(self.vault, self.state)

        before = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual(before['potential_missing_receipts'], 1)
        self.assertEqual(before['no_observed_edit'], 0)
        self.assertNotIn('antigravity', before['scope_limits'])
        self.assertEqual(len(before['checkpoints']), 1)
        gap = before['checkpoints'][0]
        self.assertEqual((gap['harness'], gap['session'], gap['scope']), ('antigravity', 'ag_edit', 'turn'))
        self.assertNotIn('no_observed_edit', gap)
        self.assertEqual(before['receipt_coverage']['no_observed_edit'], 0)
        self.assertEqual(before['receipt_coverage']['missing_no_observed_edit'], 0)

        engine.receipt('ag-edit-receipt', 'Antigravity work done.', ['notes/task.md'], 'antigravity', session='ag_edit')
        engine.sync()

        after = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual(after['potential_missing_receipts'], 0)
        self.assertEqual(after['checkpoints'], [])
        self.assertEqual((after['receipt_coverage']['covered'], after['receipt_coverage']['total'], after['receipt_coverage']['missing']), (1, 1, 0))

    def test_antigravity_followup_question_keeps_covered_session_closed_and_later_edit_reopens(self):
        """A later question-only Antigravity turn does not reopen a covered edit session; a new edit does (#212, #903)."""
        now = time.time() - 1000
        self._edit_session('ag_late_thanks', now, {0}, [True, False], harness='antigravity')
        data = self._edit_session('ag_two_edit_turns', now, {1}, [True, True, False], harness='antigravity')
        self.assertEqual(data['potential_missing_receipts'], 0)
        self.assertEqual((data['receipt_coverage']['covered'], data['receipt_coverage']['total']), (2, 2))
        self.assertNotIn('antigravity', data['scope_limits'])

        reopened = self._edit_session('ag_next_edit', now, {0}, [True, True], harness='antigravity')
        self.assertEqual([item['session'] for item in reopened['checkpoints']], ['ag_next_edit'])
        self.assertEqual(reopened['checkpoints'][0]['scope'], 'turn')
        self.assertNotIn('no_observed_edit', reopened['checkpoints'][0])
        self.assertEqual((reopened['receipt_coverage']['covered'], reopened['receipt_coverage']['missing'], reopened['receipt_coverage']['total']), (2, 1, 3))

    def test_antigravity_checkpoint_without_turn_at_uses_terminal_only_scope(self):
        """An Antigravity row lacking turn_at falls back to terminal_only, never session_only."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        with engine.store._connect() as db:
            _checkpoint_schema(db)
            db.execute(
                "INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at,edit_at) VALUES ('antigravity','ag_terminal',?,0,?,0)",
                (now - 10, now - 20),
            )
        engine.sync()
        gaps_data = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual(len(gaps_data['checkpoints']), 1)
        gap = gaps_data['checkpoints'][0]
        self.assertEqual(gap['scope'], 'terminal_only')
        self.assertIs(gap.get('no_observed_edit'), True)
        self.assertNotIn('antigravity', gaps_data['scope_limits'])

    def test_coverage_counts_sessions_without_prompt_separately(self):
        """Bridge sessions see no UserPromptSubmit: kept out of the ratio, but counted."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        self._enqueue('SessionStart', 'sess_vault', at=now - 50)
        self._enqueue('UserPromptSubmit', 'sess_vault', at=now - 40)
        self._enqueue('Stop', 'sess_vault', at=now - 30)
        # The global bridge installs SessionStart, Stop, PreCompact and SessionEnd only.
        for session in ('sess_bridge_receipt', 'sess_bridge_quiet'):
            self._enqueue('SessionStart', session, at=now - 45)
            self._enqueue('Stop', session, at=now - 20)
        hook.drain_queue(self.vault, self.state)
        with engine.store._connect() as db:
            receipt = {'event_id': 'bridge-receipt', 'harness': 'claude', 'session': 'sess_bridge_receipt',
                       'summary': 'Done work.', 'refs': ['notes/task.md'],
                       'created_at': datetime.fromtimestamp(now - 10, timezone.utc).isoformat()}
            db.execute("INSERT INTO receipts VALUES (?,?)", ('bridge-receipt', json.dumps(receipt)))
            cov = receipt_coverage(db, now=now, state=self.state)
        self.assertEqual((cov['total'], cov['covered'], cov['missing']), (1, 0, 1))
        self.assertEqual(cov['without_prompt'], 2)
        self.assertEqual(cov['without_prompt_with_receipt'], 1)
        self.assertEqual(cov['last_7d']['without_prompt'], 2)
        self.assertEqual(cov['last_30d']['without_prompt_with_receipt'], 1)

    def test_mark_session_edit_records_session_marker(self):
        """mark_session_edit creates a receipt reminder marker for the active Claude session (#212)."""
        session_id = "test-session-uuid-1234"
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session_id}, clear=False):
            mark_session_edit(self.state)

        reminders_dir = self.state / "receipt-reminders"
        self.assertTrue(reminders_dir.is_dir())
        expected_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        marker_file = reminders_dir / f"{expected_hash}.edited"
        self.assertTrue(marker_file.is_file())
        data = json.loads(marker_file.read_text(encoding="utf-8"))
        self.assertIn("at", data)
        original_mtime = marker_file.stat().st_mtime_ns

        # Second call is idempotent and returns early
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session_id}, clear=False):
            mark_session_edit(self.state)
        self.assertEqual(marker_file.stat().st_mtime_ns, original_mtime)

    def test_the_lesson_written_after_the_receipt_does_not_move_the_last_edit(self):
        """The Stop hook reads the marker's file time as the last edit; note-create of the lesson is none."""
        note = self.vault / 'knowledge/concepts/kilit.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text('# Kilit\n', encoding='utf-8')
        marker = self.state / 'receipt-reminders' / (hashlib.sha256(b'lesson').hexdigest() + '.edited')
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'lesson'}, clear=False):
            mark_session_edit(self.state, self.vault)
            os.utime(marker, (1700000000, 1700000000))
            mark_session_edit(self.state, self.vault, 'knowledge/concepts/kilit.md')
        self.assertIs(json.loads(marker.read_text(encoding='utf-8')).get('knowledge'), True)
        self.assertEqual(marker.stat().st_mtime, 1700000000)

    def test_mark_session_edit_skips_when_env_unset_or_suppressed(self):
        """mark_session_edit no-ops if session id is missing or reminder is disabled."""
        reminders_dir = self.state / "receipt-reminders"

        # Missing session environment variables
        env_without_session = {k: v for k, v in os.environ.items()
                               if k not in ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "PI_SESSION_ID")}
        with patch.dict(os.environ, env_without_session, clear=True):
            mark_session_edit(self.state)
        self.assertFalse(reminders_dir.exists())

        # BEYIN_V3_NO_RECEIPT_REMINDER is set
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-abc", "BEYIN_V3_NO_RECEIPT_REMINDER": "1"}, clear=False):
            mark_session_edit(self.state)
        self.assertFalse(reminders_dir.exists())
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "ag-abc", "BEYIN_V3_NO_RECEIPT_REMINDER": "1"}, clear=False):
            mark_session_edit(self.state)
        self.assertFalse(reminders_dir.exists())

    def test_mark_session_edit_handles_oserror_gracefully(self):
        """mark_session_edit never raises on filesystem errors."""
        invalid_state = self.state / "nonexistent" / "file.txt"
        invalid_state.parent.mkdir(parents=True, exist_ok=True)
        invalid_state.write_text("not a directory", encoding="utf-8")
        # Passing a file as state causes folder.mkdir to fail with NotADirectoryError / OSError
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "sess-xyz"}, clear=False):
            # Must not raise
            mark_session_edit(invalid_state)
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "ag-xyz"}, clear=False):
            mark_session_edit(invalid_state)

    def test_mark_session_edit_records_antigravity_marker_cli_and_knowledge(self):
        """mark_session_edit records .edited, .cli and knowledge=True for ANTIGRAVITY_CONVERSATION_ID."""
        conv_id = "ag-conv-uuid-5678"
        concept = self.vault / "knowledge" / "concepts" / "pattern.md"
        concept.parent.mkdir(parents=True, exist_ok=True)
        concept.write_text("# Pattern\n", encoding="utf-8")
        reminders_dir = self.state / "receipt-reminders"
        expected_hash = hashlib.sha256(conv_id.encode("utf-8")).hexdigest()
        original_cwd = os.getcwd()
        os.chdir(self.vault)
        try:
            with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": conv_id}, clear=False):
                mark_session_edit(self.state, self.vault, "knowledge/concepts/pattern.md")
        finally:
            os.chdir(original_cwd)
        edited = reminders_dir / f"{expected_hash}.edited"
        cli_flag = reminders_dir / f"{expected_hash}.cli"
        self.assertTrue(edited.is_file())
        self.assertTrue(cli_flag.is_file())
        edited_data = json.loads(edited.read_text(encoding="utf-8"))
        cli_data = json.loads(cli_flag.read_text(encoding="utf-8"))
        self.assertIn("at", edited_data)
        self.assertIs(edited_data.get("knowledge"), True)
        self.assertIn("at", cli_data)

    def test_mark_session_edit_marks_all_present_nested_client_sessions(self):
        """Nested client IDs mark every present session so reverse nesting never drops a reminder."""
        concept = self.vault / "knowledge" / "concepts" / "nested.md"
        concept.parent.mkdir(parents=True, exist_ok=True)
        concept.write_text("# Nested\n", encoding="utf-8")
        reminders_dir = self.state / "receipt-reminders"
        claude_hash = hashlib.sha256(b"claude-inner").hexdigest()
        ag_hash = hashlib.sha256(b"ag-inner").hexdigest()
        pi_hash = hashlib.sha256(b"pi-outer").hexdigest()
        # Corrupt one existing marker to verify per-session isolation does not block siblings.
        reminders_dir.mkdir(parents=True, exist_ok=True)
        (reminders_dir / f"{claude_hash}.edited").write_text("{corrupt", encoding="utf-8")
        original_cwd = os.getcwd()
        os.chdir(self.vault)
        try:
            with patch.dict(os.environ, {
                "PI_SESSION_ID": "pi-outer",
                "CLAUDE_CODE_SESSION_ID": "claude-inner",
                "ANTIGRAVITY_CONVERSATION_ID": "ag-inner",
            }, clear=False):
                mark_session_edit(self.state, self.vault, "knowledge/concepts/nested.md")
        finally:
            os.chdir(original_cwd)
        # Siblings must still be marked even though Claude's .edited file had invalid JSON.
        self.assertTrue((reminders_dir / f"{claude_hash}.cli").is_file())
        self.assertTrue((reminders_dir / f"{ag_hash}.cli").is_file())
        self.assertFalse((reminders_dir / f"{pi_hash}.cli").exists())
        for digest in (ag_hash, pi_hash):
            data = json.loads((reminders_dir / f"{digest}.edited").read_text(encoding="utf-8"))
            self.assertIn("at", data)
            self.assertIs(data.get("knowledge"), True)
        # Clean Claude marker and confirm reverse nesting marks Claude .edited + .cli and Pi .edited.
        (reminders_dir / f"{claude_hash}.edited").unlink()
        os.chdir(self.vault)
        try:
            with patch.dict(os.environ, {
                "PI_SESSION_ID": "pi-outer",
                "CLAUDE_CODE_SESSION_ID": "claude-inner",
            }, clear=False):
                mark_session_edit(self.state, self.vault, "knowledge/concepts/nested.md")
        finally:
            os.chdir(original_cwd)
        claude_data = json.loads((reminders_dir / f"{claude_hash}.edited").read_text(encoding="utf-8"))
        self.assertIs(claude_data.get("knowledge"), True)
        self.assertTrue((reminders_dir / f"{claude_hash}.cli").is_file())

    def test_env_session_resolves_antigravity_and_isolates_harnesses(self):
        """env_session('antigravity') uses ANTIGRAVITY_CONVERSATION_ID even inside a Claude shell."""
        env_session = cli_beyin_v3.env_session
        ag_digest = hashlib.sha256(b"ag-inner").hexdigest()[:24]
        claude_digest = hashlib.sha256(b"claude-outer").hexdigest()[:24]
        pi_digest = hashlib.sha256(b"pi-inner").hexdigest()[:24]
        explicit_digest = hashlib.sha256(b"explicit-sess").hexdigest()[:24]

        with patch.dict(os.environ, {
            "CLAUDE_CODE_SESSION_ID": "claude-outer",
            "ANTIGRAVITY_CONVERSATION_ID": "ag-inner",
            "PI_SESSION_ID": "pi-inner",
        }, clear=True):
            self.assertEqual(env_session("antigravity"), ag_digest)
            self.assertEqual(env_session("claude"), claude_digest)
            self.assertEqual(env_session("pi"), pi_digest)
            self.assertEqual(env_session(None), claude_digest)

        # Without CLAUDE_CODE_SESSION_ID, harness=None resolves ANTIGRAVITY_CONVERSATION_ID before PI_SESSION_ID.
        with patch.dict(os.environ, {
            "ANTIGRAVITY_CONVERSATION_ID": "ag-inner",
            "PI_SESSION_ID": "pi-inner",
        }, clear=True):
            self.assertEqual(env_session("antigravity"), ag_digest)
            self.assertEqual(env_session(None), ag_digest)
            self.assertIsNone(env_session("claude"))

        # Fallback to BEYIN_V3_SESSION_ID when ANTIGRAVITY_CONVERSATION_ID is absent, never CLAUDE_CODE_SESSION_ID.
        with patch.dict(os.environ, {
            "CLAUDE_CODE_SESSION_ID": "claude-outer",
            "BEYIN_V3_SESSION_ID": "explicit-sess",
        }, clear=True):
            self.assertEqual(env_session("antigravity"), explicit_digest)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "claude-outer"}, clear=True):
            self.assertIsNone(env_session("antigravity"))


if __name__ == '__main__':
    unittest.main()

