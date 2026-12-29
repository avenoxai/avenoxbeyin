"""receipt-forget and its preview: what is removed, what stays, and what the output never says."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, snapshot
from v3_update_test import PreparedFolder

SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
HOOKS = ('post-index-change', 'reference-transaction', 'post-checkout', 'pre-commit', 'post-commit',
         'pre-auto-gc', 'fsmonitor-watchman', 'post-rewrite', 'push-to-checkout')
AUTHOR = ('-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid')
KEY = 'synthetic-private-id'
SECRET = 'Synthetic test detail to forget'
DIGEST = hashlib.sha256(KEY.encode()).hexdigest()

class InstalledReceipts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._temp = ScratchDirectory(prefix='v3-receipt-forget-')
        cls.addClassCleanup(cls._temp.cleanup)
        cls.root = Path(cls._temp.name).resolve()
        cls.env = isolated_env(cls.root / 'home')
        cls.vault, cls.state = cls.make_vault_in(cls.root, cls.env, 'vault')
        cls.source = cls.vault / 'receipts' / (DIGEST + '.md')
        cls.marker = cls.source.with_suffix('.forgotten')
        done = run_here(cls.vault / 'beyin.py', ['--json', 'receipt', '--event-id', KEY, '--ref', 'note.md', '--summary', SECRET],
                        cls.vault, cls.env)
        if done.returncode:
            raise AssertionError(done.stdout + done.stderr)
        cls._prepared = PreparedFolder(cls.root)

    @staticmethod
    def make_vault_in(root, env, name):
        vault, state = root / name, root / (name + '-state')
        vault.mkdir()
        done = install_here(vault, state, env, repeated=False)
        if done.returncode:
            raise AssertionError(done.stderr)
        (vault / 'note.md').write_text('Synthetic note', encoding='utf-8')
        return vault, state

    def setUp(self):
        self._prepared.restore()

    def make_vault(self, name):
        return self.make_vault_in(self.root, self.env, name)

    def command(self, *args, failure=False, vault=None, run=run_here, **options):
        vault = vault or self.vault
        done = run(vault / 'beyin.py', ['--json', *args], vault, self.env, **options)
        self.assertEqual(done.returncode == 0, not failure, done.stdout + done.stderr)
        return json.loads(done.stderr if failure else done.stdout)

    def receipt(self, key, summary, ref='note.md', **options):
        return self.command('receipt', '--event-id', key, '--ref', ref, '--summary', summary, **options)

    def forget(self, *selector, **options):
        return self.command('receipt-forget', *(selector or ('--hash', DIGEST)), '--apply', **options)

class ReceiptForgetTest(InstalledReceipts):
    def test_installed_forget_and_remote_reimport_block(self):
        original = self.source.read_bytes()
        views = [*self.vault.glob('daily/v3/*.md'), self.vault / 'knowledge/v3/outcomes.md']

        def shown():
            return any(SECRET in path.read_text(encoding='utf-8') for path in views if path.exists())

        self.assertTrue(shown())
        before = snapshot(self.root)
        plan = self.command('receipt-forget', '--event-id', KEY)
        self.assertFalse(plan['marker_present'])
        self.assertEqual(plan['indexed_rows'], 1)
        self.assertNotIn(KEY, json.dumps(plan))
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual(self.forget()['status'], 'forgotten')
        self.assertFalse(self.source.exists())
        self.assertFalse(shown())
        self.assertNotIn(SECRET.encode(), (self.state / 'memory.sqlite3').read_bytes())
        self.assertEqual(self.marker.read_bytes(), b'')
        self.assertEqual(self.forget()['source_removed'], False)
        self.receipt(KEY, SECRET, failure=True)
        self.assertFalse(self.source.exists())

        other, state = self.make_vault('other')
        target = other / 'receipts' / self.source.name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(original)
        for marked in (False, True):
            if marked:
                shutil.copy2(self.marker, target.parent / self.marker.name)
            self.command('sync', vault=other)
            preview = self.command('receipt-forget-preview', '--hash', DIGEST, vault=other)
            self.assertEqual(preview['indexed_rows'], 0 if marked else 1)
        self.assertNotIn(SECRET.encode(), (state / 'memory.sqlite3').read_bytes())
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(self.forget(vault=other)['source_removed'], True)
        self.assertEqual((other / 'note.md').read_text(encoding='utf-8'), 'Synthetic note')

    def test_the_kept_journal_of_a_receipt_goes_with_it(self):
        journal = self.state / 'markdown-journal'
        kept = {name: journal / (name + '.diverged') for name in ('forgotten', 'other', 'note', 'broken')}
        for name, key in (('forgotten', KEY), ('other', 'another-id')):
            kept[name].write_text(json.dumps({'kind': 'receipt', 'source': 'receipts/x.md', 'content': SECRET,
                                              'event': {'event_id': key, 'summary': SECRET}}), encoding='utf-8')
        kept['note'].write_text(json.dumps({'kind': 'note', 'source': 'note.md', 'content': 'x'}), encoding='utf-8')
        kept['broken'].write_text('{', encoding='utf-8')
        self.command('sync')
        self.assertTrue(all(path.exists() for path in kept.values()))
        self.forget('--event-id', KEY)
        self.assertEqual([name for name, path in kept.items() if path.exists()], ['other', 'note', 'broken'])

    def test_outside_apply_keeps_raw_receipt_identity_out_of_outputs_and_marker(self):
        for flags in ([], ['--apply']):
            result = run_here(self.vault / 'beyin.py', ['--json', 'receipt-forget', '--event-id', KEY, *flags],
                              self.root, self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(KEY.encode(), result.stdout + result.stderr)
            self.assertNotIn(SECRET.encode(), result.stdout + result.stderr)
            self.assertEqual(self.source.exists(), not flags)
        self.assertEqual(self.marker.read_bytes(), b'')

    def test_retry_after_source_was_parked(self):
        self.marker.touch()
        pending = self.source.parent / ('.' + DIGEST + '.forget-pending')
        pending.mkdir()
        self.source.rename(pending / 'source')
        self.assertEqual(self.forget()['status'], 'forgotten')
        self.assertFalse(pending.exists())
        self.assertFalse(self.source.exists())
        self.assertTrue(self.marker.is_file())

    def test_changed_source_preserved_and_unknown_refused(self):
        self.source.write_bytes(b'Manual replacement')
        out = self.forget('--event-id', KEY, failure=True)
        self.assertNotIn(KEY, str(out))
        self.assertEqual(self.source.read_bytes(), b'Manual replacement')
        self.assertFalse(self.marker.exists())
        self.forget('--hash', '0' * 64, failure=True)
        self.assertFalse((self.source.parent / ('0' * 64 + '.forgotten')).exists())

    def test_a_receipt_the_user_made_private_can_be_forgotten(self):
        private = self.source.read_bytes().replace(b'"visibility": "internal"', b'"visibility": "private"')
        self.source.write_bytes(private + b'added\n')
        self.forget(failure=True)
        self.assertEqual(self.source.read_bytes(), private + b'added\n')
        same_line = private.replace(SECRET.encode(), SECRET.encode() + b' My own sentence.')
        self.assertNotEqual(same_line, private)
        for edited in (private + b'added\n', same_line, private):
            with self.subTest(edited=edited[-40:]):  # the row is gone after sync: nothing tells what was added
                self.source.write_bytes(edited)
                self.command('sync')
                self.assertIn('set its visibility to internal', self.forget(failure=True)['message'])
                self.assertEqual((self.source.read_bytes(), self.marker.exists()), (edited, False))
        self.source.write_bytes(private.replace(b'"visibility": "private"', b'"visibility": "internal"'))
        self.command('sync')
        self.source.write_bytes(private)  # hidden, and the index still knows its text
        self.assertEqual(self.forget()['source_removed'], True)
        self.assertEqual((self.source.exists(), self.marker.exists()), (False, True))

    def test_record_local_preserves_previous_digests_with_utf8_bom(self):
        previous = 'a' * 64
        record = self.state / 'receipt-forget-local.json'
        record.write_bytes(b'\xef\xbb\xbf' + json.dumps({'schema': 1, 'digests': [previous]}).encode('utf-8'))
        self.assertEqual(self.forget('--event-id', KEY)['status'], 'forgotten')
        self.assertEqual(json.loads(record.read_text(encoding='utf-8'))['digests'], [previous, DIGEST])

class ReceiptForgetGitTest(InstalledReceipts):
    def use_git(self):
        self.git_path = shutil.which('git')
        self.assertIsNotNone(self.git_path, 'Git is required for the local history fixture')
        self.env['PATH'] = os.pathsep.join((str(Path(self.git_path).parent), self.env['PATH']))
        self.name = self.source.relative_to(self.vault).as_posix()

    def git(self, *args, cwd=None):
        subprocess.run([self.git_path, *args], cwd=cwd or self.vault, env=self.env, check=True, capture_output=True)

    def commit_receipt(self, folder):
        self.git('init', '-q', cwd=folder)
        self.git('add', '--', self.name, cwd=folder)
        self.git(*AUTHOR, 'commit', '-qm', 'one receipt', cwd=folder)

    def plant(self, script, label, code):
        self.ran = self.root / 'ran'
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(f'#!/bin/sh\necho "{label} $*" >> "{self.ran}"\nexit {code}\n', encoding='utf-8')
        script.chmod(0o755)

    def assert_nothing_ran(self):
        self.assertFalse(self.ran.exists(), self.ran.read_text(encoding='utf-8') if self.ran.exists() else '')

    @unittest.skipIf(os.name == 'nt', 'the planted git and hook fixtures are POSIX shell scripts')
    def test_untrusted_git_is_never_started(self):
        base = self.env['PATH']
        cases = (('relative entry in the vault', self.vault / 'tools', 'tools'),
            ('relative entry outside the vault', self.root / 'planted', os.path.join('..', 'planted')),
            ('empty entry (current folder)', self.vault, ''),
            ('absolute entry inside the vault', self.vault / 'bin', str(self.vault / 'bin')),)
        for label, folder, entry in cases:
            with self.subTest(label):
                self.plant(folder / 'git', label, 1)
                self.env['PATH'] = entry + os.pathsep + base
                self.command('receipt-forget-preview', '--hash', DIGEST)
                dry = self.command('receipt-forget', '--hash', DIGEST)
                self.assert_nothing_ran()
                self.assertIn(dry['git']['status'], ('unavailable', 'not_in_worktree_or_unavailable'))
                (folder / 'git').unlink()
        self.plant(self.vault / 'tools/git', 'apply', 1)
        self.env['PATH'] = 'tools' + os.pathsep + base
        self.assertEqual(self.forget(run=run_python)['status'], 'forgotten')
        self.assert_nothing_ran()

    @unittest.skipIf(os.name == 'nt', 'the planted git and hook fixtures are POSIX shell scripts')
    def test_real_git_evidence_unchanged_and_repository_programs_stay_off(self):
        self.use_git()
        self.commit_receipt(self.vault)
        hooks = self.root / 'hooks'
        for name in (*HOOKS, 'monitor'):
            self.plant(hooks / name, name, 0)
        self.plant(hooks / 'verify', 'verify', 1)
        for key, value in (('core.hooksPath', hooks), ('core.fsmonitor', hooks / 'monitor'),
                           ('core.untrackedCache', 'true'), ('log.showSignature', 'true'),
                           ('gpg.program', hooks / 'verify')):
            self.git('config', key, str(value))
        self.plant(self.vault / 'tools/git', 'planted', 1)
        self.env['PATH'] = 'tools' + os.pathsep + self.env['PATH']
        self.env['GIT_DIR'] = str(self.root / 'elsewhere.git')
        history = self.command('receipt-forget', '--hash', DIGEST, run=run_python)['git']
        self.assertEqual(history, {'status': 'checked_local_refs', 'in_index': True,
                                   'seen_in_local_refs': True, 'seen_in_remote_tracking_refs': False})
        self.assertEqual(self.forget()['status'], 'forgotten')
        self.assert_nothing_ran()

    def test_missing_source_and_git_local_history(self):
        self.use_git()
        self.commit_receipt(self.vault)
        self.source.unlink()
        history = self.command('receipt-forget', '--hash', DIGEST)['git']
        self.assertEqual(history['status'], 'checked_local_refs')
        self.assertTrue(history['seen_in_local_refs'])
        self.assertFalse(history['seen_in_remote_tracking_refs'])
        self.assertEqual(self.forget()['status'], 'forgotten')
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            self.assertIsNone(db.execute('SELECT id FROM receipts WHERE id=?', (KEY,)).fetchone())

    def test_preview_never_lazy_fetches_from_a_partial_clone_remote(self):
        self.use_git()
        origin = self.root / 'origin'
        (origin / 'receipts').mkdir(parents=True)
        (origin / self.name).write_bytes(self.source.read_bytes())
        self.commit_receipt(origin)
        self.git('config', 'uploadpack.allowFilter', 'true', cwd=origin)
        self.git('init', '-q')
        # fetch starts a detached `git maintenance`, which writes to .git on its own time.
        self.git('config', 'maintenance.auto', 'false')
        self.git('remote', 'add', 'origin', origin.as_uri())
        self.git('fetch', '-q', '--filter=tree:0', 'origin')
        before = snapshot(self.vault / '.git')
        # Trees are missing locally; reading history must not ask the remote for them.
        history = self.command('receipt-forget', '--hash', DIGEST)['git']
        self.assertNotEqual(history.get('seen_in_remote_tracking_refs'), True)
        self.assertEqual(snapshot(self.vault / '.git'), before)

    def test_preview_with_git_unavailable_preserves_local_footprint(self):
        self.env['PATH'] = str(self.root / 'missing-tools')
        preview = self.command('receipt-forget', '--hash', DIGEST)
        self.assertEqual((preview['git'], preview['indexed_rows']), ({'status': 'unavailable'}, 1))
        self.assertEqual(preview['source_file_count'], 1)

class ReceiptForgetGitInvocationTest(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_devices
        import beyin_v3_receipt_forget
        self.devices, self.module = beyin_v3_devices, beyin_v3_receipt_forget
        self.vault = Path(self.enterContext(ScratchDirectory())).resolve()

    def test_launch_uses_found_git_and_hardened_config(self):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, b'false\n', b'')
        found = str(self.vault.parent / ('git.exe' if os.name == 'nt' else 'git'))
        with mock.patch.object(self.devices, 'find_git', return_value=found) as finder, \
                mock.patch.object(self.module.subprocess, 'run', fake_run), \
                mock.patch.dict(os.environ, {'GIT_DIR': 'elsewhere', 'GIT_INDEX_FILE': 'other'}):
            self.assertEqual(self.module._evidence(self.vault, 'receipts/x.md'),
                             {'status': 'not_in_worktree_or_unavailable'})
        finder.assert_called_with(self.vault)
        argv, kwargs = calls[0]
        self.assertEqual(argv[0], found)
        config = self.devices.HARDENED_GIT_CONFIG
        for pair in zip(config[::2], config[1::2]):
            self.assertIn(pair, list(zip(argv, argv[1:])))
        self.assertIs(kwargs.get('stdin'), subprocess.DEVNULL)
        self.assertNotIn('GIT_DIR', kwargs['env'])
        self.assertNotIn('GIT_INDEX_FILE', kwargs['env'])
        if os.name == 'nt':
            self.assertEqual(kwargs['env'].get('NoDefaultCurrentDirectoryInExePath'), '1')

    def test_no_trusted_git_means_unavailable_without_a_launch(self):
        # An interrupted update can pair this module with a devices module that has no find_git.
        old = types.ModuleType('beyin_v3_devices')
        old._GIT_REPO_ENV = frozenset({'GIT_DIR'})
        for label, change in (('no git found', mock.patch.object(self.devices, 'find_git', return_value=None)),
                              ('older module', mock.patch.dict(sys.modules, {'beyin_v3_devices': old}))):
            with self.subTest(label), change, \
                    mock.patch.object(self.module.subprocess, 'run', side_effect=AssertionError('git started')):
                self.assertEqual(self.module._evidence(self.vault, 'receipts/x.md'), {'status': 'unavailable'})

def _state_hits(state, token):
    """Every state file, and every row of every memory.sqlite3 table, that still holds token."""
    hits = sorted(p.relative_to(state).as_posix() for p in state.rglob('*')
                  if p.is_file() and not p.is_symlink() and token.encode() in p.read_bytes())
    database = state / 'memory.sqlite3'
    if database.exists():
        with closing(sqlite3.connect(database)) as db:
            for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                for row in db.execute(f'SELECT * FROM "{table}"'):
                    if any(token in str(value) for value in row):
                        hits.append('table:' + table)
                        break
    return hits

class ReceiptForgetResidueTest(InstalledReceipts):
    def queue(self, mutation_id=None, **payload):
        """Put a receipt in the offline queue, as another client would."""
        request = self.root / 'request.json'
        entry = {'action': 'receipt', 'source': 'receipts', 'payload': dict(payload, refs=['note.md'])}
        if mutation_id:
            entry['mutation_id'] = mutation_id
        request.write_text(json.dumps(entry), encoding='utf-8')
        return self.command('mutation-queue', '--enqueue', '--file', str(request))

    def test_forgetting_clears_every_state_copy_here_and_on_a_synced_device(self):
        key = 'acquire-SYNTHETICCO-plan-CANARYID8'
        digest = hashlib.sha256(key.encode()).hexdigest()
        source = self.vault / 'receipts' / (digest + '.md')
        # A receipt citing a generated receipt view is also tracked in the view quarantine table.
        view = sorted((self.vault / 'daily/v3').glob('*.md'))[0].relative_to(self.vault).as_posix()
        self.receipt(key, 'Summary CANARYSUM8', ref=view)
        self.command('sync')
        other, other_state = self.make_vault('other')
        (other / 'receipts').mkdir(exist_ok=True)
        shutil.copy2(source, other / 'receipts' / source.name)
        self.command('sync', vault=other)
        for state in (self.state, other_state):
            self.assertIn('table:receipt_view_receipts', _state_hits(state, 'CANARYID8'))

        result = self.forget('--event-id', key)
        self.assertEqual(result['status'], 'forgotten')
        self.assertNotIn('CANARYID8', json.dumps(result))
        self.assertEqual(_state_hits(self.state, 'CANARYID8'), [])
        self.assertEqual(_state_hits(self.state, 'CANARYSUM8'), [])
        self.assertNotIn('receipt_forgotten_by_marker', json.dumps(self.command('sync', '--full')))

        shutil.copy2(source.with_suffix('.forgotten'), other / 'receipts')
        out = self.command('sync', vault=other)
        reported = [w for w in out['warnings'] if w.get('kind') == 'receipt_forgotten_by_marker']
        self.assertEqual([w['source'] for w in reported], ['receipts/' + digest + '.forgotten'], out)
        self.assertEqual(out['status'], 'degraded', out)
        self.assertNotIn('CANARYID8', json.dumps(out))
        self.assertEqual(_state_hits(other_state, 'CANARYID8'), [])
        self.assertEqual(self.command('receipt-forget-preview', '--hash', digest, vault=other)['indexed_rows'], 0)
        later = self.command('sync', '--full', vault=other)
        self.assertNotIn('receipt_forgotten_by_marker', json.dumps(later))
        self.assertEqual(later['status'], 'succeeded', later)

    def test_planted_markers_do_not_remove_receipts_silently(self):
        self.receipt('work-1', 'Important outcome')
        sources = sorted((self.vault / 'receipts').glob('*.md'))
        self.assertEqual(len(sources), 2)
        for path in sources:
            path.with_suffix('.forgotten').write_bytes(b'')
        out = self.command('sync')
        reported = sorted(w['source'] for w in out['warnings'] if w.get('kind') == 'receipt_forgotten_by_marker')
        self.assertEqual(reported, sorted('receipts/' + p.stem + '.forgotten' for p in sources), out)
        self.assertNotIn('work-1', json.dumps(out))

    def test_apply_scrubs_the_mutation_queue(self):
        self.command('mutation-queue', '--enable')
        payload = {'event_id': 'q-ev-CANARYQID', 'summary': 'Queued CANARYQ5150 outcome'}
        self.queue('client-0001', **payload)
        self.assertEqual(self.command('mutation-queue', '--replay')['applied'], 1)
        self.queue('client-0002', **dict(payload, summary='Pending CANARYQ5150'))
        self.queue(event_id='unrelated-1', summary='Unrelated KEEPME')
        plan = self.command('receipt-forget', '--event-id', 'q-ev-CANARYQID')
        self.assertEqual(plan['mutation_queue_records'], 2)
        self.assertNotIn('CANARYQ', json.dumps(plan))
        result = self.forget('--event-id', 'q-ev-CANARYQID')
        self.assertEqual((result['status'], result['queue_records_scrubbed']), ('forgotten', 2))
        self.assertNotIn('mutation_queue', result['uninspected'])
        self.assertEqual(_state_hits(self.state, 'CANARYQ'), [])
        listed = json.dumps(self.command('mutation-queue', '--list'))
        self.assertNotIn('CANARYQ', listed)
        self.assertIn('KEEPME', listed)
        # A resend of a scrubbed mutation stays a no-op instead of queueing the text again.
        again = self.queue('client-0001', **payload)
        self.assertTrue(again.get('duplicate'), again)
        self.assertEqual(_state_hits(self.state, 'CANARYQ'), [])

    def test_apply_forgets_and_scrubs_receipt_only_in_mutation_queue(self):
        self.command('mutation-queue', '--enable')
        event_id = 'q-only-CANARYQ2'
        digest = hashlib.sha256(event_id.encode()).hexdigest()
        self.queue('client-q-only', event_id=event_id, summary='Queued only CANARYQ2200 outcome')
        plan = self.command('receipt-forget', '--event-id', event_id)
        self.assertEqual((plan['source_file_count'], plan['indexed_rows'], plan['marker_present'],
                          plan['mutation_queue_records']), (0, 0, False, 1))
        result = self.forget('--event-id', event_id)
        self.assertEqual((result['status'], result['marker_present'], result['source_removed'],
                          result['indexed_row_removed'], result['queue_records_scrubbed']),
                         ('forgotten', True, False, False, 1))
        self.assertNotIn('mutation_queue', result['uninspected'])
        self.assertEqual(_state_hits(self.state, 'CANARYQ2'), [])
        self.assertTrue((self.vault / 'receipts' / (digest + '.forgotten')).exists())
        self.assertEqual(self.command('mutation-queue', '--replay')['applied'], 0)
        self.assertFalse((self.vault / 'receipts' / (digest + '.md')).exists())
        missing = self.forget('--event-id', 'never-seen-anywhere', failure=True)
        self.assertIn('No matching local receipt; no marker created', json.dumps(missing))
        self.assertFalse((self.vault / 'receipts' / (
            hashlib.sha256(b'never-seen-anywhere').hexdigest() + '.forgotten')).exists())

    def test_busy_queue_lock_never_aborts_a_committed_forget(self):
        """The queue is scrubbed after the forget is committed: a long replay that holds the queue lock
        must not turn it into an error with the generated views left as they were."""
        self.command('mutation-queue', '--enable')
        self.queue(event_id='unrelated-1', summary='Unrelated')

        def views():
            return [path for path in self.vault.rglob('*.md') if path.parent.name != 'receipts'
                    and SECRET in path.read_text(encoding='utf-8', errors='replace')]
        self.assertTrue(views())

        holder = subprocess.Popen([sys.executable, '-c', 'import sys; sys.path.insert(0, sys.argv[1]);'
             'from beyin_v3_mutation import _queue_lock;'
             'lock = _queue_lock(sys.argv[2]); lock.__enter__(); print("held", flush=True); sys.stdin.read()',
             str(self.vault / '.claude' / 'scripts'), str(self.state)],
            env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), 'held')

        def give_up_sooner():
            # Exercise the actual OS lock with a shorter timeout on the mutation queue only.
            from functools import partial
            sys.path.insert(0, str(self.vault / '.claude/scripts'))
            import beyin_v3_mutation as mutations
            mutations.vault_locked = partial(mutations.vault_locked, timeout=0.2)
        try:
            result = self.forget(prepare=give_up_sooner)
        finally:
            holder.stdin.close()
            holder.stdout.close()
        self.assertEqual(result['status'], 'forgotten', result)
        self.assertEqual(result['view_sync'], 'succeeded', result)
        self.assertIsNone(result['queue_records_scrubbed'], result)
        self.assertIn('mutation_queue', result['uninspected'])
        self.assertEqual(views(), [])
        self.assertNotIn(SECRET, json.dumps(result))

EVENT = 'synthetic-sensitive-selector'
NOTE = 'notes/synthetic-sensitive-ref.md'
SUMMARY = 'synthetic-sensitive-summary'
EVENT_DIGEST = hashlib.sha256(EVENT.encode()).hexdigest()

class ReceiptPreviewTest(unittest.TestCase):
    """#948: local scope inspection never reconciles content or echoes the selector."""

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.cli = ROOT / 'scripts/beyin_v3.py'
        self.prefix = ['--vault', self.vault, '--state', self.state]
        self.file = self.vault / 'receipts' / (EVENT_DIGEST + '.md')

    def preview(self, *args, success=True, run=run_here):
        before = snapshot(self.root)
        done = run(self.cli, [*self.prefix, 'receipt-forget-preview', *args], self.vault, self.env)
        self.assertEqual(snapshot(self.root), before)
        for secret in (EVENT, NOTE, SUMMARY, str(self.root)):
            self.assertNotIn(secret.encode(), done.stdout + done.stderr)
        self.assertEqual(done.returncode == 0, success, done.stdout + done.stderr)
        return json.loads(done.stdout if success else done.stderr)

    def change_index(self, *statement):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute(*statement)

    def old_index(self, payload):
        self.state.mkdir()
        self.change_index('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        self.change_index('CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        self.change_index("INSERT INTO metadata VALUES ('vault_root',?)", (str(self.vault),))
        self.change_index('INSERT INTO receipts VALUES (?,?)', (EVENT, json.dumps(payload)))

    def test_installed_preview_before_and_after_source_loss(self):
        self.assertEqual(install_here(self.vault, self.state, self.env, repeated=False).returncode, 0)
        self.cli, self.prefix = self.vault / 'beyin.py', []
        note = self.vault / NOTE
        note.parent.mkdir(exist_ok=True)
        note.write_text('---\nvisibility: private\n---\nSynthetic note.\n', encoding='utf-8')
        done = run_here(self.cli, ['receipt', '--event-id', EVENT, '--ref', NOTE, '--summary', SUMMARY],
                        self.vault, self.env)
        self.assertEqual(done.returncode, 0)
        report = self.preview('--event-id', EVENT)
        self.assertEqual((report['source_file_count'], report['indexed_rows']), (1, 1))
        self.assertEqual(self.preview('--hash', EVENT_DIGEST.upper()), report)
        views = report['candidate_views_from_index']
        self.assertIn('knowledge/v3/outcomes.md', views)
        self.assertTrue(any(path.startswith('daily/') and (self.vault / path).is_file() for path in views))
        self.file.unlink()
        self.assertEqual(self.preview('--hash', EVENT_DIGEST), dict(report, source_file_count=0))

    def test_unindexed_file_and_hardlink_alias(self):
        self.file.parent.mkdir()
        self.file.write_bytes(b'unknown source contents')
        os.link(self.file, self.vault / EVENT)
        report = self.preview('--hash', EVENT_DIGEST)
        self.assertIsNone(report['indexed_rows'])
        self.assertTrue(report['source_has_additional_hardlinks'])
        self.assertFalse(self.state.exists())

    def test_undated_legacy_row_exact_case_identity_and_source_without_row(self):
        self.old_index({'event_id': EVENT, 'summary': SUMMARY, 'refs': [NOTE], 'harness': 'manual'})
        self.assertEqual(self.preview('--hash', EVENT_DIGEST)['candidate_views_from_index'], [])
        self.assertEqual(self.preview('--event-id', EVENT)['indexed_rows'], 1)
        self.assertEqual(self.preview('--event-id', EVENT.upper())['indexed_rows'], 0)
        self.change_index('DELETE FROM receipts')
        self.file.parent.mkdir()
        self.file.write_text(SUMMARY, encoding='utf-8')
        report = self.preview('--event-id', EVENT)
        self.assertEqual((report['source_file_count'], report['indexed_rows']), (1, 0))

    def test_unsupported_row_schema_binding_or_active_database(self):
        def refused(selector, value):
            return self.preview(selector, value, success=False)['message']
        self.old_index({'unknown': SUMMARY})
        self.assertIn('format', refused('--event-id', EVENT))
        undated = {'event_id': EVENT, 'summary': SUMMARY, 'refs': [NOTE], 'created_at': SUMMARY}
        for message, statement in (('date format', ('UPDATE receipts SET payload=?', (json.dumps(undated),))),
            ('binding', ("UPDATE metadata SET value='other-vault'",)),
            ('schema', ('ALTER TABLE receipts RENAME TO older_receipts',)),):
            with self.subTest(message):
                self.change_index(*statement)
                self.assertIn(message, refused('--hash', EVENT_DIGEST))
        (self.state / 'memory.sqlite3-wal').touch()
        self.assertIn('sidecars', refused('--hash', EVENT_DIGEST))

    def test_private_usage_errors(self):
        for args in (('--hash', EVENT), ('--event-id', EVENT, '--apply', SUMMARY),
                     ('--event-id', EVENT, '--hash', EVENT_DIGEST)):
            self.preview(*args, success=False)

    def test_symlinked_receipt_directory(self):
        try:
            (self.vault / 'receipts').symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest('symlink creation unavailable')
        self.preview('--hash', EVENT_DIGEST, success=False)

if __name__ == '__main__':
    unittest.main()
