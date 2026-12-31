"""Recovery, source conflicts and pending receipts (#323)."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import isolated_env, run_installer, run_python
from v3_receipt_view_isolation_test import ReceiptViewFixture, subject, receipt_path, view_warnings, retire, TASK, VIEW

class ConflictTest(ReceiptViewFixture):
    def test_an_id_of_another_writer_blocks_the_queue_but_a_copied_note_does_not(self):
        for name in ('a', 'b'):
            self.seed(f'notes/copy_{name}.md', subject.render({'id': 'copied'}, '# Note ' + name))
        drained = self.drain_session_start()
        self.assertEqual((drained['processed'], drained['failed'], drained['pending']), (1, 0, 0))
        self.seed('notes/owner.md', '# Owner\n')
        self.engine.store.ingest({'id': 'collision-id', 'text': 'Another writer.', 'source': 'notes/owner.md'})
        self.seed('notes/collision.md', subject.render({'id': 'collision-id', 'kind': 'fact'}, '# Note'))
        result = self.engine.sync()
        self.assertEqual(result['status'], 'conflict')
        self.assertEqual([c['reason'] for c in result['conflicts']], ['id already owned by another record'])
        self.assertEqual(self.drain_session_start()['failed'], 1)
        self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), 1)

    def test_installed_cli_and_hook_deliver_turkish_source_with_preserved_view(self):
        vault, state = self.root / 'installed', self.root / 'installed-state'
        env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        vault.mkdir()
        installed = install_here(vault, state, env, repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        note = vault / 'Paylaşım/Özet.md'
        note.parent.mkdir()
        note.write_text('---\nkind: fact\nvisibility: internal\n---\n# Nebula memory canary\n'
                        'Nebula memory canary code is NC-7319.\n', encoding='utf-8')

        def beyin(*args, payload=None):
            result = run_here(vault / 'beyin.py', args, self.root, env, payload)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        beyin('receipt', payload={'event_id': 'installed-seed', 'summary': 'Installed outcome',
                                  'refs': ['Paylaşım/Özet.md']})
        view = vault / VIEW
        view.write_bytes(view.read_bytes() + b'\nInstalled user annotation')
        before = view.read_bytes()
        result = beyin('context', 'Nebula memory canary')
        self.assertIn('Paylaşım/Özet.md', [row['source'] for row in result['records']])
        self.assertEqual(result['source_sync']['warnings'][0]['source'], VIEW)

        scripts = vault / '.claude/scripts'
        worker = run_here(scripts / 'beyin_v3_hook.py',
                          ['--vault', vault, '--state', state, '--harness', 'codex', '--worker'], self.root, env)
        self.assertEqual(worker.returncode, 0, worker.stderr)
        self.assertTrue((state / 'hook-health.json').is_file(), worker.stdout)
        self.assertFalse((state / 'hook-error.json').exists(), worker.stdout)

        def prompt(*flags):
            return self.prompt_hook('What is the Nebula memory canary code?', *flags, scripts=scripts, vault=vault,
                                    state=state, env=env, run=run_here)
        # Queue the event, drain it, and send it again: the same event is not queued a second time.
        prompt('--metadata-only')
        self.assertEqual(len(list((state / 'hook-queue').glob('*.json'))), 1)
        drained = json.loads(prompt('--drain-queue'))
        self.assertEqual((drained['processed'], drained['failed']), (1, 0))
        shown = prompt()
        self.assertEqual(list((state / 'hook-queue').glob('*.json')), [])
        for text in ('NC-7319', 'V3 sync needs attention', 'V3 receipt view preserved'):
            self.assertIn(text, shown)
        self.assertEqual(view.read_bytes(), before)

    def test_view_classification_requires_both_known_path_and_reason(self):
        from beyin_v3_projections import is_receipt_view_conflict
        for issue in ({'source': 'daily/v3/user.md', 'reason': 'manual receipt view edit preserved'},
                      {'source': VIEW, 'reason': 'receipt divergence'},
                      {'kind': 'receipt_view_conflict', 'source': 'notes/source.md'}):
            self.assertFalse(is_receipt_view_conflict(issue), issue)

class ReceiptSubmissionTest(ReceiptViewFixture):
    def test_receipt_that_cannot_be_read_back_is_refused_before_writing(self):
        for summary, message in (
            ('Summary\n<<<<<<< HEAD\nfirst\n=======\nsecond\n>>>>>>> branch', 'unresolved git conflict markers'),
            ('é' * (8 * 1024 * 1024), 'source too large to index'),):
            with self.subTest(message):
                self.assertRaisesRegex(ValueError, message, self.receipt, 'invalid', summary)
                self.assertFalse((self.vault / receipt_path('invalid')).exists())
                self.assertFalse(self.indexed('invalid'))
                self.assertEqual(list(self.engine.journal.glob('*.json')), [])

    def interrupt(self, event_id, summary):
        """Leave a receipt pending, as an earlier version did: written without the present validation."""
        from beyin_v3_projections import render_receipt
        event = {'event_id': event_id, 'summary': summary, 'refs': [TASK], 'harness': 'codex'}
        with patch('beyin_v3_note_metadata.publish_new', side_effect=OSError('interrupted before publish')):
            with self.assertRaisesRegex(OSError, 'interrupted before publish'):
                self.engine._intent(receipt_path(event_id), None, render_receipt(event), 'receipt', event)
        return self.vault / receipt_path(event_id)

    def test_an_oversized_receipt_pending_since_an_earlier_version_does_not_block_later_ones(self):
        source = self.interrupt('legacy-oversized', 'é' * (8 * 1024 * 1024))
        journal, = self.engine.journal.glob('*.json')
        self.assertFalse(source.exists())
        # Refusing it here would leave a conflict in every sync, and with it no other receipt
        # could be submitted on this machine.
        self.assertEqual(self.engine.sync()['conflicts'], [])
        self.assertEqual((source.exists(), journal.exists()), (True, False))
        self.assertEqual(self.receipt('after-update')['status'], 'succeeded')

    def test_a_pending_receipt_that_cannot_be_read_back_is_set_aside_and_does_not_block_later_ones(self):
        # 3.1.0 accepted this summary; the reader has refused such text since.
        unreadable = self.interrupt('legacy-markers', 'Example\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> branch')
        journal, = self.engine.journal.glob('*.json')
        before = journal.read_bytes()
        healthy = self.interrupt('legacy-healthy', 'Ordinary pending summary')
        result = self.engine.sync()
        self.assertEqual(result['conflicts'], [])
        warning, = result['warnings']
        self.assertEqual((warning['source'], warning['kind']),
                         (receipt_path('legacy-markers'), 'receipt_journal_unreadable'))
        self.assertIn('unresolved git conflict markers', warning['reason'])
        self.assertEqual((self.engine.journal / warning['journal']).read_bytes(), before)
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        self.assertEqual((unreadable.exists(), healthy.exists()), (False, True))

        self.assertEqual(self.engine.sync()['warnings'], [])
        for event_id in ('after-update', 'legacy-markers'):
            self.assertEqual(self.receipt(event_id)['status'], 'succeeded')

class ReceiptViewRecoveryTest(ReceiptViewFixture):
    def annotate(self, text):
        self.seed_view()
        self.view.write_bytes(self.view.read_bytes() + b'\n' + text)
        return self.view.read_bytes()

    def archives(self):
        return [path.read_bytes() for path in (self.view.parent / '.archive').iterdir()]

    def test_repeated_recovery_keeps_every_archive_and_regenerates_the_view(self):
        self.receipt('second', 'Second seed outcome')
        archived = []
        with patch('beyin_v3_projections.datetime', wraps=datetime) as clock:  # both in the same second
            clock.now.return_value = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)
            for text in (b'First user annotation', b'Second user annotation'):
                raw = self.annotate(text)
                result = self.engine.sync(recover_views=True)
                self.assertEqual((result['status'], result['conflicts']), ('succeeded', []))
                entry, = result['recovered_views']
                self.assertEqual(entry['source'], VIEW)
                archived.append((self.vault / entry['archive'], raw))
        self.assertNotEqual(archived[0][0], archived[1][0])
        for path, raw in archived:
            self.assertEqual(path.read_bytes(), raw)
        clean = self.view.read_text(encoding='utf-8')
        self.assertNotIn('user annotation', clean)
        self.assertIn('Initial synthetic outcome.', clean)
        self.assertIn('Second seed outcome', clean)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_cli_recover_views_command(self):
        for run, command in ((run_python, ('recover-views',)), (run_here, ('sync', '--recover-views'))):
            with self.subTest(command=command):
                raw = self.annotate(b'Manual CLI modification.')
                result = self.cli(*command, run=run)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual((data['status'], data['conflicts']), ('succeeded', []))
                self.assertEqual(len(data['recovered_views']), 1)
                self.assertIn(raw, self.archives())

    def assert_not_recovered(self, result):
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(view_warnings(result))

    def test_recovery_rejects_archive_symlink_without_touching_user_data(self):
        before = self.annotate(b'User annotation')
        outside = self.root / 'outside-archive'
        outside.mkdir()
        try:
            (self.view.parent / '.archive').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        result = self.engine.sync(recover_views=True)
        self.assert_not_recovered(result)
        self.assertEqual(self.view.read_bytes(), before)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(result['recovered_views'], [])

    def test_recovery_preserves_user_edit_during_archive(self):
        raw = self.annotate(b'First user annotation')
        fsync = os.fsync

        def editing(fd):
            fsync(fd)
            self.view.write_bytes(raw + b'\nConcurrent user annotation')
        with patch('beyin_v3_projections.os.fsync', editing):
            self.assert_not_recovered(self.engine.sync(recover_views=True))
        self.assertTrue(self.view.read_bytes().endswith(b'Concurrent user annotation'))
        self.assertEqual(self.archives()[0], raw)

    def test_stale_recovery_unlink_failure_keeps_tracking_and_conflict(self):
        raw = self.annotate(b'User annotation')
        (self.vault / receipt_path('initial')).unlink()
        self.rows('DELETE FROM receipts')
        unlink = os.unlink

        def deny(path, *args, **kwargs):
            if Path(path) == self.view:
                raise PermissionError('User view cannot be removed')
            return unlink(path, *args, **kwargs)
        with patch('os.unlink', deny):
            self.assert_not_recovered(self.engine.sync(recover_views=True))
        self.assertEqual(self.view.read_bytes(), raw)
        self.assertTrue(self.tracked())

    def drop_archives(self):
        for archive in self.vault.glob('*/v3/.archive'):
            shutil.rmtree(archive)

    def assert_barriers_precede_the_change(self, view):
        for retired in (False, True):
            with self.subTest(retired=retired):
                self.drop_archives()
                original = self.damage_view()
                if retired:
                    retire(self, receipt_path('initial'))
                events = []
                fsync, replace, unlink = os.fsync, os.replace, os.unlink

                def flush(fd):
                    info = os.fstat(fd)
                    events.append(('directory' if stat.S_ISDIR(info.st_mode) else 'file', info.st_ino))
                    return fsync(fd)

                def before_destroy(path):
                    if Path(path).resolve() != view.resolve():
                        return
                    events.append(('destroy', None))
                    folder = view.parent / '.archive'
                    archive = next(p for p in folder.iterdir() if p.read_bytes() == original)
                    order = [events.index(('file', archive.stat().st_ino)),
                             events.index(('directory', folder.stat().st_ino)),
                             events.index(('directory', view.parent.stat().st_ino))]
                    self.assertEqual(order, sorted(order))

                def replacing(source, target):
                    before_destroy(target)
                    return replace(source, target)

                def removing(path, *args, **kwargs):
                    before_destroy(path)
                    return unlink(path, *args, **kwargs)
                with patch('os.fsync', flush), patch('os.replace', replacing), patch('os.unlink', removing):
                    result = self.engine.sync(recover_views=True)
                self.assertEqual(result['status'], 'succeeded', result)
                self.assertIn(('destroy', None), events)

    @unittest.skipUnless(os.name == 'posix', 'Directory fsync barriers require POSIX')
    def test_archive_directory_barriers_precede_replacement_and_retirement(self):
        self.assert_barriers_precede_the_change(self.view)

    @unittest.skipUnless(os.name == 'posix', 'Directory fsync barriers require POSIX')
    def test_archive_barriers_with_alternate_vault_spelling(self):
        alias = self.root / 'vault-spelling'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:
            self.skipTest('Directory symlinks unavailable: ' + str(exc))
        self.assert_barriers_precede_the_change(alias / VIEW)

    @unittest.skipUnless(os.name == 'posix', 'Directory fsync barriers require POSIX')
    def test_failed_archive_directory_barrier_preserves_original_and_tracking(self):
        fsync = os.fsync
        for folder in ('.archive', '.'):
            for retired in (False, True):
                with self.subTest(folder=folder, retired=retired):
                    self.drop_archives()
                    original = self.damage_view()
                    history = retire(self, receipt_path('initial')) if retired else None
                    tracked = self.tracked()

                    def fail(fd):
                        target = self.view.parent / folder
                        if stat.S_ISDIR(os.fstat(fd).st_mode) and os.fstat(fd).st_ino == target.stat().st_ino:
                            raise OSError('injected directory durability failure')
                        return fsync(fd)
                    with patch('os.fsync', fail):
                        result = self.engine.sync(recover_views=True)
                    self.assertEqual(self.view.read_bytes(), original)
                    self.assertIn('receipt view recovery failed; preserved', [w['reason'] for w in result['warnings']])
                    self.assertEqual(self.tracked(), tracked)
                    if history:
                        history.stop()

if __name__ == '__main__':
    unittest.main()
