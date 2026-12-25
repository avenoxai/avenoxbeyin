#!/usr/bin/env python3
"""Tests for issue #323: receipt projection conflict resilience, view recovery, and context preservation."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from v3_package_helpers import isolated_env, patient_hook

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_sync import SyncEngine, render_receipt
from beyin_v3_projections import is_receipt_view_conflict


class ReceiptProjectionConflictTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-proj-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.env['BEYIN_UPDATES_OFF'] = '1'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/canary.md').write_text(
            '---\nkind: fact\nvisibility: internal\n---\n# Nebula memory canary\nNebula memory canary code is NC-7319.\n',
            encoding='utf-8',
        )

    def _invoke_hook(self, vault, state, prompt='What is the Nebula memory canary code?', scripts=SCRIPTS,
                     completed_sync=False):
        env = self.env
        command = [sys.executable, str(scripts / 'beyin_v3_hook.py'), '--vault', str(vault),
                   '--state', str(state), '--harness', 'codex']
        if completed_sync:
            # Inspect completed sync diagnostics, independently of the hook's 1.5 s
            # foreground budget. Wait for the real worker and prevent a detached
            # replacement from racing assertions or temporary-directory cleanup.
            env = dict(env, BEYIN_V3_NO_SPAWN='1')
            worker = subprocess.run(command + ['--worker'], text=True, capture_output=True,
                                    encoding='utf-8', env=env, timeout=60)
            self.assertEqual(worker.returncode, 0, worker.stderr)
            self.assertTrue((state / 'hook-health.json').is_file(), worker.stdout)
            self.assertFalse((state / 'hook-error.json').exists(), worker.stdout)
        payload = {
            'hook_event_name': 'UserPromptSubmit',
            'session_id': 'isolated-session',
            'event_id': 'isolated-prompt',
            'cwd': str(vault),
            'prompt': prompt,
        }
        command = [sys.executable, str(patient_hook(self.root, scripts / 'beyin_v3_hook.py')),
                   '--vault', str(vault), '--state', str(state), '--harness', 'codex']
        # These tests assert the completed sync's warnings, not the bounded pending-sync path.
        # Queue the real event and drain synchronously, then read the acknowledged event's context.
        # A detached worker can outlive SYNC_WAIT on Windows and keep SQLite open during cleanup.
        queued = subprocess.run(command + ['--metadata-only'], input=json.dumps(payload),
                                text=True, capture_output=True, env=env, timeout=60)
        self.assertEqual(queued.returncode, 0, queued.stderr)
        drained = subprocess.run(command + ['--drain-queue'], capture_output=True, text=True,
                                 env=env, timeout=60)
        self.assertEqual(drained.returncode, 0, drained.stderr)
        self.assertEqual(json.loads(drained.stdout)['failed'], 0)
        return subprocess.run(
            command,
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            timeout=20,
        )

    def assert_receipt_refused_before_writing(self, summary, message):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        event_id = 'invalid-receipt'
        source = self.vault / 'receipts' / (hashlib.sha256(event_id.encode()).hexdigest() + '.md')
        try:
            outcome = engine.receipt(event_id, summary, ['notes/canary.md'], 'codex')['status']
        except ValueError as exc:
            outcome = str(exc)
        with engine.store._connect() as db:
            indexed = db.execute('SELECT 1 FROM receipts WHERE id=?', (event_id,)).fetchone()
        journal = list((self.state / 'markdown-journal').glob('*.json'))
        self.assertEqual((source.exists(), bool(journal), indexed), (False, False, None), outcome)
        self.assertIn(message, outcome)

    def test_receipt_refuses_git_conflict_markers_before_writing(self):
        self.assert_receipt_refused_before_writing(
            'Summary\n<<<<<<< HEAD\nfirst\n=======\nsecond\n>>>>>>> branch',
            'unresolved git conflict markers',
        )

    def test_receipt_refuses_oversized_utf8_before_writing(self):
        self.assert_receipt_refused_before_writing('é' * (8 * 1024 * 1024), 'source too large to index')

    def test_an_oversized_receipt_pending_since_an_earlier_version_does_not_block_later_ones(self):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()
        event = {'event_id': 'legacy-oversized', 'summary': 'é' * (8 * 1024 * 1024),
                 'refs': ['notes/canary.md'], 'harness': 'codex'}
        relative = 'receipts/' + hashlib.sha256(event['event_id'].encode()).hexdigest() + '.md'
        source = self.vault / relative
        # Use the real intent writer without the new validation in receipt().
        with patch('beyin_v3_note_metadata.publish_new', side_effect=OSError('interrupted before publish')):
            with self.assertRaisesRegex(OSError, 'interrupted before publish'):
                engine._intent(relative, None, render_receipt(event), 'receipt', event)
        journal, = engine.journal.glob('*.json')
        self.assertFalse(source.exists())

        # The earlier version accepted this summary. Refusing it here would leave a conflict in every
        # sync, and with it no other receipt could be submitted on this machine.
        self.assertEqual(engine.sync()['conflicts'], [])
        self.assertEqual((source.exists(), journal.exists()), (True, False))
        later = engine.receipt('after-update', 'Ordinary summary', ['notes/canary.md'], 'codex')
        self.assertEqual(later['status'], 'succeeded')

    def test_a_pending_receipt_that_cannot_be_read_back_is_set_aside_and_does_not_block_later_ones(self):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync()

        def interrupt(event_id, summary):
            event = {'event_id': event_id, 'summary': summary, 'refs': ['notes/canary.md'], 'harness': 'codex'}
            relative = 'receipts/' + hashlib.sha256(event_id.encode()).hexdigest() + '.md'
            with patch('beyin_v3_note_metadata.publish_new', side_effect=OSError('interrupted before publish')):
                with self.assertRaisesRegex(OSError, 'interrupted before publish'):
                    engine._intent(relative, None, render_receipt(event), 'receipt', event)
            return relative

        # 3.1.0 accepted this summary; the reader has refused such text since.
        unreadable = interrupt('legacy-markers', 'Example\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> branch')
        journal, = engine.journal.glob('*.json')
        before = journal.read_bytes()
        healthy = interrupt('legacy-healthy', 'Ordinary pending summary')

        result = engine.sync()
        self.assertEqual(result['conflicts'], [])
        warning, = result['warnings']
        self.assertEqual((warning['source'], warning['kind']), (unreadable, 'receipt_journal_unreadable'))
        self.assertIn('unresolved git conflict markers', warning['reason'])
        self.assertEqual((engine.journal / warning['journal']).read_bytes(), before)
        self.assertEqual(list(engine.journal.glob('*.json')), [])
        self.assertEqual(((self.vault / unreadable).exists(), (self.vault / healthy).exists()), (False, True))

        # Said once; the event can be recorded again with a readable summary.
        self.assertEqual(engine.sync()['warnings'], [])
        for event_id in ('after-update', 'legacy-markers'):
            self.assertEqual(engine.receipt(event_id, 'Ordinary summary', ['notes/canary.md'], 'codex')['status'], 'succeeded')

    def test_clean_control(self):
        """Clean control: canary note indexed, seed and second receipts succeed, hook contains canary."""
        engine = SyncEngine(self.vault, self.state)
        sync1 = engine.sync()
        self.assertEqual(sync1['status'], 'succeeded')

        first = engine.receipt('seed', 'Synthetic initial result', ['notes/canary.md'], 'codex', 'isolated-session')
        self.assertEqual(first['status'], 'succeeded')

        second = engine.receipt('second', 'Synthetic second result', ['notes/canary.md'], 'codex', 'isolated-session')
        self.assertEqual(second['status'], 'succeeded')

        hook = self._invoke_hook(self.vault, self.state)
        self.assertEqual(hook.returncode, 0)
        self.assertIn('NC-7319', hook.stdout)
        pending = list((self.state / 'hook-queue').glob('*.json'))
        self.assertEqual(len(pending), 0)

    def test_manual_edit_does_not_block_notes_or_subsequent_receipt(self):
        """Manual edit to outcomes.md is preserved, does not block canary from hook context or second receipt."""
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        first = engine.receipt('seed', 'Synthetic initial result', ['notes/canary.md'], 'codex', 'isolated-session')
        self.assertEqual(first['status'], 'succeeded')

        view = self.vault / 'knowledge/v3/outcomes.md'
        self.assertTrue(view.exists())
        with view.open('a', encoding='utf-8') as out:
            out.write('\nSynthetic manual annotation to preserve.\n')
        before_bytes = view.read_bytes()

        # Sync reports a typed warning and preserves the file
        sync_res = engine.sync()
        self.assertEqual(sync_res['status'], 'degraded')
        self.assertEqual(sync_res['conflicts'], [])
        self.assertEqual(sync_res['warnings'], [{'source': 'knowledge/v3/outcomes.md', 'reason': 'manual receipt view edit preserved', 'kind': 'receipt_view'}])
        self.assertEqual(view.read_bytes(), before_bytes)

        # Second receipt succeeds without ReceiptConflict, reports source_sync warnings
        second = engine.receipt('second', 'Synthetic second result', ['notes/canary.md'], 'codex', 'isolated-session')
        self.assertEqual(second['status'], 'succeeded')
        self.assertTrue((self.vault / ('receipts/' + hashlib.sha256(b'second').hexdigest() + '.md')).exists())
        self.assertTrue(any(is_receipt_view_conflict(c) for c in second['source_sync']['warnings']))

        # Hook delivers healthy canary note to model context despite view conflict
        hook = self._invoke_hook(self.vault, self.state)
        self.assertEqual(hook.returncode, 0)
        self.assertIn('NC-7319', hook.stdout)
        self.assertIn('V3 sync needs attention', hook.stdout)
        self.assertIn('V3 receipt view preserved', hook.stdout)
        self.assertEqual(view.read_bytes(), before_bytes)

        # Lifecycle events were acknowledged
        pending = list((self.state / 'hook-queue').glob('*.json'))
        self.assertEqual(len(pending), 0)

    def test_restored_state_distinguishes_untracked_receipt_view(self):
        """Restored/copied vault with fresh state diagnoses untracked view without claiming manual edit."""
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.receipt('seed', 'Synthetic initial result', ['notes/canary.md'], 'codex', 'isolated-session')
        view = self.vault / 'knowledge/v3/outcomes.md'
        before_bytes = view.read_bytes()

        # Simulate restored vault with fresh runtime state and incoming receipt
        fresh_state = self.root / 'fresh-state'
        engine2 = SyncEngine(self.vault, fresh_state)
        incoming = self.vault / ('receipts/' + hashlib.sha256(b'incoming').hexdigest() + '.md')
        incoming.write_text(
            '---\n' + json.dumps({'kind': 'receipt', 'event_id': 'incoming', 'harness': 'codex', 'refs': ['notes/canary.md'], 'visibility': 'internal', 'created_at': '2026-10-12T12:00:00+00:00'}) + '\n---\nSynthetic incoming result\n',
            encoding='utf-8',
        )

        sync_res = engine2.sync()
        self.assertEqual(sync_res['status'], 'degraded')
        # All warnings must be diagnosed as untracked view, not manual edit
        self.assertTrue(sync_res['warnings'])
        self.assertEqual(sync_res['conflicts'], [])
        for conf in sync_res['warnings']:
            self.assertEqual(conf['reason'], 'untracked receipt view preserved')
            self.assertTrue(is_receipt_view_conflict(conf))
        self.assertEqual(view.read_bytes(), before_bytes)

        # Subsequent receipt succeeds
        second = engine2.receipt('second', 'Synthetic second result', ['notes/canary.md'], 'codex', 'isolated-session')
        self.assertEqual(second['status'], 'succeeded')

        # Hook contains canary
        hook = self._invoke_hook(self.vault, fresh_state)
        self.assertEqual(hook.returncode, 0)
        self.assertIn('NC-7319', hook.stdout)
        pending = list((fresh_state / 'hook-queue').glob('*.json'))
        self.assertEqual(len(pending), 0)

    def test_sync_recover_views_archives_and_regenerates_cleanly(self):
        """sync(recover_views=True) archives modified views to .archive/ and cleanly regenerates views."""
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.receipt('seed', 'First seed outcome', ['notes/canary.md'], 'codex')
        engine.receipt('seed2', 'Second seed outcome', ['notes/canary.md'], 'codex')

        view = self.vault / 'knowledge/v3/outcomes.md'
        view.write_text(view.read_text(encoding='utf-8') + '\nUser hand-crafted note to be archived.\n', encoding='utf-8')

        # Normal sync reports a warning
        sync_before = engine.sync()
        self.assertEqual(sync_before['status'], 'degraded')
        self.assertEqual(sync_before['warnings'][0]['reason'], 'manual receipt view edit preserved')

        # Recover views
        sync_recovered = engine.sync(recover_views=True)
        self.assertEqual(sync_recovered['status'], 'succeeded')
        self.assertEqual(sync_recovered['conflicts'], [])
        self.assertTrue(sync_recovered.get('recovered_views'))

        # Check archive file
        archive_entry = sync_recovered['recovered_views'][0]
        self.assertEqual(archive_entry['source'], 'knowledge/v3/outcomes.md')
        archived_file = self.vault / archive_entry['archive']
        self.assertTrue(archived_file.exists())
        self.assertIn('User hand-crafted note to be archived.', archived_file.read_text(encoding='utf-8'))

        # Check new view
        clean_view_text = view.read_text(encoding='utf-8')
        self.assertNotIn('User hand-crafted note to be archived.', clean_view_text)
        self.assertIn('First seed outcome', clean_view_text)
        self.assertIn('Second seed outcome', clean_view_text)

        # Subsequent sync is clean
        sync_after = engine.sync()
        self.assertEqual(sync_after['status'], 'succeeded')
        self.assertEqual(sync_after['conflicts'], [])

    def test_cli_recover_views_command(self):
        """CLI recover-views subcommand and sync --recover-views archive and restore."""
        cli = ROOT / 'scripts/beyin_v3.py'
        subprocess.run([sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'init'], check=True, env=self.env)
        subprocess.run([sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'sync'], check=True, env=self.env)

        receipt_data = {'event_id': 'cli-ev', 'summary': 'CLI seed outcome', 'refs': ['notes/canary.md']}
        r_file = self.root / 'receipt.json'
        r_file.write_text(json.dumps(receipt_data), encoding='utf-8')
        subprocess.run([sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'receipt', '--file', str(r_file)], check=True, env=self.env)

        view = self.vault / 'knowledge/v3/outcomes.md'
        view.write_text(view.read_text(encoding='utf-8') + '\nManual CLI modification.\n', encoding='utf-8')

        # CLI recover-views
        res = subprocess.run(
            [sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'recover-views'],
            capture_output=True,
            text=True,
            check=True, env=self.env,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data['status'], 'succeeded')
        self.assertEqual(data['conflicts'], [])
        self.assertEqual(len(data['recovered_views']), 1)

    def test_cli_recap_and_context_not_blocked_by_receipt_view_conflict(self):
        """CLI recap and context work when only receipt view conflicts exist."""
        cli = ROOT / 'scripts/beyin_v3.py'
        subprocess.run([sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'init'], check=True, env=self.env)
        subprocess.run([sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'sync'], check=True, env=self.env)

        receipt_data = {'event_id': 'cli-ev2', 'summary': 'CLI outcome for recap', 'refs': ['notes/canary.md']}
        r_file = self.root / 'receipt2.json'
        r_file.write_text(json.dumps(receipt_data), encoding='utf-8')
        subprocess.run([sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'receipt', '--file', str(r_file)], check=True, env=self.env)

        view = self.vault / 'knowledge/v3/outcomes.md'
        view.write_text(view.read_text(encoding='utf-8') + '\nTampered view.\n', encoding='utf-8')

        # recap succeeds
        recap_res = subprocess.run(
            [sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'recap', '--limit', '5'],
            capture_output=True,
            text=True,
            check=True, env=self.env,
        )
        recap_data = json.loads(recap_res.stdout)
        self.assertTrue(any('CLI outcome for recap' in item['summary'] for item in recap_data.get('items', [])))

        # context succeeds
        ctx_res = subprocess.run(
            [sys.executable, str(cli), '--vault', str(self.vault), '--state', str(self.state), 'context', 'Nebula memory canary'],
            capture_output=True,
            text=True,
            check=True, env=self.env,
        )
        ctx_data = json.loads(ctx_res.stdout)
        self.assertTrue(any('NC-7319' in r.get('text', '') for r in ctx_data.get('records', [])))

    def test_true_source_conflicts_still_block_queue_drain(self):
        """Adversarial check: a genuine source note conflict (an id another writer owns) still blocks queue drain."""
        (self.vault / 'notes/owner.md').write_text('# Owner\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.store.ingest({'id': 'collision-id', 'text': 'Another writer.', 'source': 'notes/owner.md'})
        (self.vault / 'notes/collision.md').write_text(
            '---\nid: collision-id\nkind: fact\nvisibility: internal\n---\n# Note A\n',
            encoding='utf-8',
        )
        sync_res = engine.sync()
        self.assertEqual(sync_res['status'], 'conflict')
        self.assertEqual([c['reason'] for c in sync_res['conflicts']], ['id already owned by another record'])

        from beyin_v3_hook import enqueue_event, drain_queue
        enqueue_event(self.vault, self.state, {'hook_event_name': 'SessionStart', 'session_id': 'conflict'}, 'codex')
        self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), 1)

        result = drain_queue(self.vault, self.state)
        # Because of genuine source conflict, drain must fail and keep queue intact
        self.assertEqual(result['failed'], 1)
        self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), 1)


    def test_a_copied_note_does_not_block_queue_drain(self):
        for name in ('a', 'b'):
            (self.vault / f'notes/duplicate_{name}.md').write_text(
                f'---\nid: collision-id\nkind: fact\nvisibility: internal\n---\n# Note {name}\n', encoding='utf-8')
        from beyin_v3_hook import enqueue_event, drain_queue
        enqueue_event(self.vault, self.state, {'hook_event_name': 'SessionStart', 'session_id': 'copy'}, 'codex')
        result = drain_queue(self.vault, self.state)
        self.assertEqual((result['processed'], result['failed'], result['pending']), (1, 0, 0))

    def test_view_classification_requires_both_known_path_and_reason(self):
        self.assertFalse(is_receipt_view_conflict({'source': 'daily/v3/user.md', 'reason': 'manual receipt view edit preserved'}))
        self.assertFalse(is_receipt_view_conflict({'source': 'knowledge/v3/outcomes.md', 'reason': 'receipt divergence'}))
        self.assertFalse(is_receipt_view_conflict({'kind': 'receipt_view_conflict', 'source': 'notes/source.md'}))

    def test_installed_cli_and_hook_deliver_turkish_source_with_preserved_view(self):
        installed = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault),
                                    '--state', str(self.state)], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        note = self.vault / 'Paylaşım/Özet.md'
        note.parent.mkdir()
        note.write_text('---\nkind: fact\nvisibility: internal\n---\n# Nebula memory canary\nNebula memory canary code is NC-7319.\n', encoding='utf-8')
        receipt_file = self.root / 'receipt-installed.json'
        receipt_file.write_text(json.dumps({'event_id': 'installed-seed', 'summary': 'Installed outcome',
                                           'refs': ['Paylaşım/Özet.md']}), encoding='utf-8')
        entry = self.vault / 'beyin.py'
        receipt = subprocess.run([sys.executable, str(entry), 'receipt', '--file', str(receipt_file)], env=self.env,
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        view = self.vault / 'knowledge/v3/outcomes.md'
        view.write_bytes(view.read_bytes() + b'\nInstalled user annotation')
        before = view.read_bytes()
        context = subprocess.run([sys.executable, str(entry), 'context', 'Nebula memory canary'], env=self.env,
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(context.returncode, 0, context.stderr)
        result = json.loads(context.stdout)
        self.assertTrue(any(row['source'] == 'Paylaşım/Özet.md' for row in result['records']))
        self.assertEqual(result['source_sync']['warnings'][0]['source'], 'knowledge/v3/outcomes.md')
        hook = self._invoke_hook(self.vault, self.state, scripts=self.vault / '.claude/scripts',
                                 completed_sync=True)
        self.assertEqual(hook.returncode, 0, hook.stderr)
        self.assertIn('NC-7319', hook.stdout)
        self.assertIn('V3 receipt view preserved', hook.stdout)
        self.assertEqual(view.read_bytes(), before)
        with SyncEngine(self.vault, self.state).store._connect() as db:
            self.assertIsNotNone(db.execute('SELECT id FROM markdown_sources WHERE source=?', ('Paylaşım/Özet.md',)).fetchone())

    def test_repeated_recovery_keeps_every_archive_in_the_same_second(self):
        engine = SyncEngine(self.vault, self.state)
        engine.receipt('seed', 'Seed', ['notes/canary.md'], 'codex')
        view = self.vault / 'knowledge/v3/outcomes.md'
        archives = []
        with patch('beyin_v3_projections.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)
            for suffix in ('First user annotation', 'Second user annotation'):
                view.write_bytes(view.read_bytes() + ('\n' + suffix).encode())
                raw = view.read_bytes()
                result = engine.sync(recover_views=True)
                self.assertEqual(result['status'], 'succeeded')
                archive = self.vault / result['recovered_views'][0]['archive']
                archives.append((archive, raw))
        self.assertNotEqual(archives[0][0], archives[1][0])
        for archive, raw in archives:
            self.assertEqual(archive.read_bytes(), raw)

    def test_recovery_rejects_archive_symlink_without_touching_user_data(self):
        engine = SyncEngine(self.vault, self.state)
        engine.receipt('seed', 'Seed', ['notes/canary.md'], 'codex')
        view = self.vault / 'knowledge/v3/outcomes.md'
        view.write_bytes(view.read_bytes() + b'\nUser annotation')
        before = view.read_bytes()
        outside = self.root / 'outside-archive'
        outside.mkdir()
        try:
            (view.parent / '.archive').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        result = engine.sync(recover_views=True)
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(any(w.get('kind') == 'receipt_view' for w in result['warnings']))
        self.assertEqual(view.read_bytes(), before)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(result['recovered_views'], [])

    def test_recovery_preserves_user_edit_during_archive(self):
        engine = SyncEngine(self.vault, self.state)
        engine.receipt('seed', 'Seed', ['notes/canary.md'], 'codex')
        view = self.vault / 'knowledge/v3/outcomes.md'
        view.write_bytes(view.read_bytes() + b'\nFirst user annotation')
        raw = view.read_bytes()
        fsync = os.fsync
        def editing(fd):
            fsync(fd)
            view.write_bytes(raw + b'\nConcurrent user annotation')
        with patch('beyin_v3_projections.os.fsync', editing):
            result = engine.sync(recover_views=True)
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(any(w.get('kind') == 'receipt_view' for w in result['warnings']))
        self.assertTrue(view.read_bytes().endswith(b'Concurrent user annotation'))
        self.assertEqual(next((view.parent / '.archive').iterdir()).read_bytes(), raw)

    def test_stale_recovery_unlink_failure_keeps_tracking_and_conflict(self):
        engine = SyncEngine(self.vault, self.state)
        engine.receipt('seed', 'Seed', ['notes/canary.md'], 'codex')
        view = self.vault / 'knowledge/v3/outcomes.md'
        view.write_bytes(view.read_bytes() + b'\nUser annotation')
        raw = view.read_bytes()
        (self.state / 'v2-migration.json').write_text(json.dumps({'historical_receipts': [
            'receipts/' + hashlib.sha256(b'seed').hexdigest() + '.md'
        ]}), encoding='utf-8')
        unlink = Path.unlink
        def deny(path, *args, **kwargs):
            if path == view:
                raise PermissionError('User view cannot be removed')
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', deny):
            result = engine.sync(recover_views=True)
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(any(w.get('kind') == 'receipt_view' for w in result['warnings']))
        self.assertEqual(view.read_bytes(), raw)
        with engine.store._connect() as db:
            self.assertIsNotNone(db.execute('SELECT hash FROM receipt_views WHERE path=?', ('knowledge/v3/outcomes.md',)).fetchone())

if __name__ == '__main__':
    unittest.main()
