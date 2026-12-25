"""Exercise explicit forgetting and durable cross-device identity with installed clients."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import unittest
from contextlib import closing
from pathlib import Path

from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python, snapshot


class ReceiptForgetTest(unittest.TestCase):
    def setUp(self):
        scratch = ScratchDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.env = isolated_env(self.root / 'home')
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.assertEqual(install(self.vault, self.state, self.env).returncode, 0)
        (self.vault / 'note.md').write_text('Synthetic note', encoding='utf-8')
        self.secret = 'Synthetic test detail to forget'
        self.key = 'synthetic-private-id'
        self.digest = hashlib.sha256(self.key.encode()).hexdigest()
        self.source = self.vault / 'receipts' / (self.digest + '.md')
        self.command('receipt', '--event-id', self.key, '--ref', 'note.md', '--summary', self.secret)

    def command(self, *args, failure=False, vault=None):
        vault = vault or self.vault
        done = run_python(vault / 'beyin.py', ['--json', *args], vault, self.env)
        self.assertEqual(done.returncode == 0, not failure, done.stdout + done.stderr)
        return json.loads(done.stdout if not failure else done.stderr)

    def test_installed_forget_and_remote_reimport_block(self):
        original = self.source.read_bytes()
        views = [*self.vault.glob('daily/v3/*.md'), self.vault / 'knowledge/v3/outcomes.md']
        self.assertTrue(any(self.secret in p.read_text(encoding='utf-8') for p in views if p.exists()))
        before = snapshot(self.root)
        plan = self.command('receipt-forget', '--event-id', self.key)
        self.assertFalse(plan['marker_present'])
        self.assertEqual(plan['indexed_rows'], 1)
        self.assertNotIn(self.key, json.dumps(plan))
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.command('receipt-forget', '--hash', self.digest, '--apply')['status'], 'forgotten')
        self.assertFalse(self.source.exists())
        self.assertFalse(any(self.secret in p.read_text(encoding='utf-8') for p in views if p.exists()))
        self.assertFalse(self.secret.encode() in (self.state / 'memory.sqlite3').read_bytes())
        marker = self.source.with_suffix('.forgotten')
        self.assertEqual(marker.read_bytes(), b'')
        self.assertEqual(self.command('receipt-forget', '--hash', self.digest, '--apply')['source_removed'], False)
        self.command('receipt', '--event-id', self.key, '--ref', 'note.md', '--summary', self.secret, failure=True)
        self.assertFalse(self.source.exists())
        other = self.root / 'other'; other.mkdir()
        state = self.root / 'other-state'
        self.assertEqual(install(other, state, self.env).returncode, 0)
        (other / 'note.md').write_text('Existing local note', encoding='utf-8')
        target = other / 'receipts' / self.source.name
        target.parent.mkdir(exist_ok=True); target.write_bytes(original)
        self.command('sync', vault=other)
        self.assertEqual(self.command('receipt-forget-preview', '--hash', self.digest, vault=other)['indexed_rows'], 1)
        shutil.copy2(marker, target.parent / marker.name)
        self.command('sync', vault=other)
        self.assertEqual(self.command('receipt-forget-preview', '--hash', self.digest, vault=other)['indexed_rows'], 0)
        self.assertFalse(self.secret.encode() in (state / 'memory.sqlite3').read_bytes())
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(self.command('receipt-forget', '--hash', self.digest, '--apply', vault=other)['source_removed'], True)
        self.assertEqual((other / 'note.md').read_text(), 'Existing local note')

    def test_the_kept_journal_of_a_receipt_goes_with_it(self):
        journal = self.state / 'markdown-journal'
        kept = {name: journal / (name + '.diverged') for name in ('forgotten', 'other', 'note', 'broken')}
        for name, key in (('forgotten', self.key), ('other', 'another-id')):
            kept[name].write_text(json.dumps({'kind': 'receipt', 'source': 'receipts/x.md', 'content': self.secret,
                                              'event': {'event_id': key, 'summary': self.secret}}), encoding='utf-8')
        kept['note'].write_text(json.dumps({'kind': 'note', 'source': 'note.md', 'content': 'x'}), encoding='utf-8')
        kept['broken'].write_text('{', encoding='utf-8')
        self.command('sync')
        self.assertTrue(all(path.exists() for path in kept.values()))
        self.command('receipt-forget', '--event-id', self.key, '--apply')
        self.assertEqual([name for name, path in kept.items() if path.exists()], ['other', 'note', 'broken'])

    def test_missing_source_and_git_local_history(self):
        git = shutil.which('git')
        self.assertIsNotNone(git, 'Git is required for the local history fixture')
        self.env['PATH'] = os.pathsep.join((str(Path(git).parent), self.env['PATH']))
        for args in (['init', '-q'], ['add','--', self.source.relative_to(self.vault).as_posix()],
                     ['-c','user.name=fixture','-c','user.email=fixture@example.invalid','commit','-qm','one receipt']):
            subprocess.run([git, *args], cwd=self.vault, env=self.env, check=True, capture_output=True)
        self.source.unlink()
        history = self.command('receipt-forget', '--hash', self.digest)['git']
        self.assertEqual(history['status'], 'checked_local_refs')
        self.assertTrue(history['seen_in_local_refs'])
        self.assertFalse(history['seen_in_remote_tracking_refs'])
        self.assertEqual(self.command('receipt-forget','--hash',self.digest,'--apply')['status'], 'forgotten')
        with closing(sqlite3.connect(self.state/'memory.sqlite3')) as db:
            self.assertIsNone(db.execute('SELECT id FROM receipts WHERE id=?',(self.key,)).fetchone())

    @unittest.skipIf(os.name == 'nt', 'the fixture hook is a POSIX shell script')
    def test_preview_does_not_run_programs_named_in_git_config(self):
        git = shutil.which('git')
        self.assertIsNotNone(git, 'Git is required for the local history fixture')
        self.env['PATH'] = os.pathsep.join((str(Path(git).parent), self.env['PATH']))
        ran = self.root / 'ran'
        for name in ('monitor', 'verify'):
            script = self.root / name
            script.write_text('#!/bin/sh\necho ' + name + ' >> "' + str(ran) + '"\nexit 1\n', encoding='utf-8')
            script.chmod(0o755)
        for args in (['init', '-q'], ['add', '--', self.source.relative_to(self.vault).as_posix()],
                     ['-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'one receipt'],
                     ['config', 'core.fsmonitor', str(self.root / 'monitor')],
                     ['config', 'log.showSignature', 'true'],
                     ['config', 'gpg.program', str(self.root / 'verify')]):
            subprocess.run([git, *args], cwd=self.vault, env=self.env, check=True, capture_output=True)
        history = self.command('receipt-forget', '--hash', self.digest)['git']
        self.assertEqual(history['status'], 'checked_local_refs')
        self.assertTrue(history['seen_in_local_refs'])
        self.assertFalse(ran.exists(), ran.read_text(encoding='utf-8') if ran.exists() else '')

    def test_preview_never_lazy_fetches_from_a_partial_clone_remote(self):
        git = shutil.which('git')
        self.assertIsNotNone(git, 'Git is required for the partial clone fixture')
        self.env['PATH'] = os.pathsep.join((str(Path(git).parent), self.env['PATH']))
        origin = self.root / 'origin'
        name = self.source.relative_to(self.vault).as_posix()
        (origin / 'receipts').mkdir(parents=True)
        (origin / name).write_bytes(self.source.read_bytes())
        author = ['-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid']
        for cwd, args in ((origin, ['init', '-q']), (origin, ['add', '--', name]),
                          (origin, [*author, 'commit', '-qm', 'one receipt']),
                          (origin, ['config', 'uploadpack.allowFilter', 'true']),
                          (self.vault, ['init', '-q']),
                          # fetch starts a detached `git maintenance`, which writes to .git on its own time.
                          (self.vault, ['config', 'maintenance.auto', 'false']),
                          (self.vault, ['remote', 'add', 'origin', origin.as_uri()]),
                          (self.vault, ['fetch', '-q', '--filter=tree:0', 'origin'])):
            subprocess.run([git, *args], cwd=cwd, env=self.env, check=True, capture_output=True)
        before = snapshot(self.vault / '.git')
        # Trees are missing locally; reading history must not ask the remote for them.
        self.assertNotEqual(self.command('receipt-forget', '--hash', self.digest)['git'].get('seen_in_remote_tracking_refs'), True)
        self.assertEqual(snapshot(self.vault / '.git'), before)

    def test_preview_with_git_unavailable_preserves_local_footprint(self):
        self.env['PATH'] = str(self.root / 'missing-tools')
        preview = self.command('receipt-forget', '--hash', self.digest)
        self.assertEqual(preview['git'], {'status': 'unavailable'})
        self.assertEqual(preview['indexed_rows'], 1)
        self.assertEqual(preview['source_file_count'], 1)

    def test_outside_apply_keeps_raw_receipt_identity_out_of_outputs_and_marker(self):
        for flags in ([], ['--apply']):
            result = run_python(self.vault / 'beyin.py',
                                ['--json', 'receipt-forget', '--event-id', self.key, *flags],
                                self.root, self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(self.key.encode(), result.stdout + result.stderr)
            self.assertNotIn(self.secret.encode(), result.stdout + result.stderr)
            self.assertEqual(self.source.exists(), not flags)
        self.assertEqual(self.source.with_suffix('.forgotten').read_bytes(), b'')

    def test_retry_after_source_was_parked(self):
        marker = self.source.with_suffix('.forgotten')
        marker.touch()
        pending = self.source.parent / ('.' + self.digest + '.forget-pending')
        pending.mkdir()
        self.source.rename(pending / 'source')
        self.assertEqual(self.command('receipt-forget', '--hash', self.digest, '--apply')['status'], 'forgotten')
        self.assertFalse(pending.exists())
        self.assertFalse(self.source.exists())
        self.assertTrue(marker.is_file())

    def test_changed_source_preserved_and_unknown_refused(self):
        self.source.write_bytes(b'Manual replacement')
        out = self.command('receipt-forget','--event-id',self.key,'--apply', failure=True)
        self.assertNotIn(self.key, str(out))
        self.assertEqual(self.source.read_bytes(), b'Manual replacement')
        self.assertFalse(self.source.with_suffix('.forgotten').exists())
        self.command('receipt-forget','--hash','0'*64,'--apply',failure=True)
        self.assertFalse((self.source.parent / ('0'*64+'.forgotten')).exists())

    def test_record_local_preserves_previous_digests_with_utf8_bom(self):
        previous = 'a' * 64
        record = self.state / 'receipt-forget-local.json'
        record.write_bytes(b'\xef\xbb\xbf' + json.dumps({'schema': 1, 'digests': [previous]}).encode('utf-8'))
        self.assertEqual(self.command('receipt-forget', '--event-id', self.key, '--apply')['status'], 'forgotten')
        saved = json.loads(record.read_text(encoding='utf-8'))
        self.assertEqual(saved['digests'], [previous, self.digest])


if __name__ == '__main__':
    unittest.main()
