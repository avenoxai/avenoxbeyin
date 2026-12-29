"""An interrupted update always has a working exit and leaves nothing of its own behind."""
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from v3_in_process import run_here
from v3_package_helpers import INSTALLER, ROOT, rewrite_zip, run_python, snapshot
from v3_update_test import InstalledUpdate, PreparedFolder, release_file


def release(version, marker):
    """The shared 3.0.1 fixture, re-stamped as another version with one more runtime change."""
    def change(files):
        name = 'template/.claude/scripts/beyin_v3.py'
        files[name] += ('\n# ' + marker + '\n').encode()
        manifest = json.loads(files['manifest.json'])
        manifest['files'][name] = hashlib.sha256(files[name]).hexdigest()
        manifest['version'] = version
        files['manifest.json'] = json.dumps(manifest).encode()
    return change


# Runs the real installer and stops the process for good at its last step, after the cutover
# receipt, the version stamp and last-update.json are written: a closed terminal or power loss.
KILLED_INSTALL = r'''
import os, runpy, sys
real = os.unlink
def unlink(path, *args, **kwargs):
    if os.path.basename(path) == 'update-journal.json':
        os._exit(137)
    return real(path, *args, **kwargs)
os.unlink = unlink
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
'''


class RecoveryExitsTest(InstalledUpdate):
    cutover_note = True

    def new_vault(self):
        self.vault = self.base / 'new'
        self.state = self.base / 'new-state'
        self.note = self.vault / 'notes/Proje.md'
        self.note.parent.mkdir(parents=True)
        self.note.write_bytes(b'# Proje\nSynthetic note recorded by the cutover.\n')
        self.journal_path = self.state / 'update-journal.json'
        self.backup = self.state / 'last-update.json'

    def installed(self):
        result = self.install(self.vault, self.state)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def journal(self):
        return json.loads(self.journal_path.read_bytes())

    def test_a_damaged_journal_is_named_and_the_target_release_installs_over_it(self):
        self.interrupt(self.update, after=4)
        journal = self.journal_path
        for damage in (b'', b'{"schema": 1, "vault": ', b'[]', b'{}'):
            journal.write_bytes(damage)
            for action in (self.recover, self.rollback, self.update):
                with self.subTest(damage=damage, action=action), self.assertRaisesRegex(ValueError, r'update-journal\.json .* damaged'):
                    action()
        release = self.base / 'release'
        with zipfile.ZipFile(self.package) as archive:
            archive.extractall(release)
        command = [release / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state], self.base, self.env]
        refused = run_here(*command)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn(b'update-journal.json', refused.stderr)
        os.replace(journal, self.base / 'journal.old')
        done = run_here(*command)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(self.version(), '3.0.1')
        # A damaged backup says so on rollback and does not stop a reinstall of the same release.
        self.backup.write_bytes(b'{"schema": ')
        with self.assertRaisesRegex(ValueError, r'last-update\.json .* damaged'):
            self.rollback()
        done = run_here(*command)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual([path.read_bytes() for path in self.state.glob('last-update.abandoned-*.json')],
                         [b'{"schema": '])  # kept: a reinstall brings no newer backup

    @unittest.skipIf(os.name == 'nt', 'a folder without the write permission is POSIX')
    def test_a_state_folder_that_cannot_be_written_is_not_called_busy(self):
        if os.geteuid() == 0:
            self.skipTest('root writes everywhere')
        self.update()
        lock = self.state / 'update-lock.sqlite3'
        before = snapshot(self.vault)
        for _ in range(2):  # with and without a lock file
            self.state.chmod(0o500)
            try:
                for action in (self.rollback, self.recover):
                    with self.assertRaisesRegex(ValueError, 'cannot write to the state folder'):
                        action()
                for command in ('rollback', 'recover'):
                    said = run_here(self.vault / 'beyin.py', ['--human', command], self.vault, self.env)
                    self.assertEqual(said.returncode, 1, said.stdout)
                    self.assertIn('state klasörüne yazamıyor', (said.stdout + said.stderr).decode('utf-8'))
            finally:
                self.state.chmod(0o700)
            if lock.exists():
                os.replace(lock, self.base / 'lock.old')
        self.assertEqual(snapshot(self.vault), before)

    def test_only_a_held_lock_is_called_busy(self):
        connect = sqlite3.connect
        with contextlib.closing(connect(self.state / 'update-lock.sqlite3')) as held:
            held.execute('BEGIN IMMEDIATE')
            with patch.object(self.module.sqlite3, 'connect', side_effect=lambda path, **options:
                              connect(path, **(options | {'timeout': 0}))):
                with self.assertRaisesRegex(ValueError, 'busy'):
                    self.rollback()
        with self.assertRaisesRegex(sqlite3.OperationalError, 'no such table'):
            with self.module.locked(self.vault, self.state):
                with contextlib.closing(connect(':memory:')) as db:
                    db.execute('SELECT * FROM missing')

    def test_one_damaged_payload_stops_before_any_file_is_written(self):
        self.new_vault()
        agents = self.vault / 'AGENTS.md'
        agents.write_text('# Kurallarım\n', encoding='utf-8')
        self.installed()
        self.update()
        backup, journal = self.backup, self.journal_path
        whole = backup.read_bytes()
        before = snapshot(self.vault)
        # Invalid alphabet, trailing junk, missing padding and non-text across both directions.
        for name, field, damage in [('AGENTS.md', 'old', '!!!!'), ('.codex/hooks.json', 'new', 'YWJj?'),
                                   ('.beyin-version', 'old', 'YWJ'), ('.beyin-version', 'new', 7)]:
            data = json.loads(whole)
            next(item for item in data['operations'] if item['name'] == name)[field] = damage
            written = json.dumps(data).encode()
            for path, action in ((backup, self.rollback), (journal, self.rollback), (journal, self.recover)):
                with self.subTest(name=name, damage=damage, path=path.name, action=action):
                    path.write_bytes(written)
                    with self.assertRaisesRegex(ValueError, path.name.replace('.', r'\.') + ' .* damaged'):
                        action()
                    self.assertEqual(snapshot(self.vault), before)
                    self.assertTrue(path.read_bytes() == written)
            journal.unlink()
        backup.write_bytes(whole)
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        self.assertIn('# Kurallarım', agents.read_text(encoding='utf-8'))

    def leftover(self, folder):
        fd, name = tempfile.mkstemp(dir=folder, prefix='.beyin-update-')
        with os.fdopen(fd, 'wb') as handle:
            handle.write(b'full copy of a managed file')
        return Path(name)

    def test_recover_rollback_and_update_remove_the_temp_copies_a_killed_writer_left(self):
        self.interrupt(self.update)
        folders = [self.vault, self.vault / '.claude/scripts', self.vault / '.agents/skills/beyin']
        leftovers = [self.leftover(folder) for folder in folders]
        # Not the updater's: a user note with the same prefix, a folder of that shape, the
        # same name in a folder no managed file lives in, and a link that leads elsewhere.
        outside = self.base / 'outside.txt'
        outside.write_text('keep', encoding='utf-8')
        kept = [self.vault / '.beyin-update-notes.md', self.vault / 'notes/.beyin-update-abcd1234']
        for path in kept:
            path.write_text('user text', encoding='utf-8')
        folder = self.vault / '.claude/scripts/.beyin-update-fold1234'
        folder.mkdir()
        link = self.vault / '.beyin-update-link1234'
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            link = None
        self.assertEqual(self.recover()['status'], 'recovered')
        self.assertEqual([path for path in leftovers if path.exists()], [])
        for path in kept:
            self.assertEqual(path.read_text(encoding='utf-8'), 'user text')
        self.assertTrue(folder.is_dir())
        if link is not None:
            self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_text(encoding='utf-8'), 'keep')
        # rollback and a later update sweep the same folders.
        for run in (self.rollback, self.update):
            stray = self.leftover(self.vault / '.claude/scripts')
            run()
            self.assertFalse(stray.exists())

    def test_killed_installer_preserves_later_edits_on_recovery_or_rerun(self):
        self.new_vault()
        result = subprocess.run([sys.executable, '-c', KILLED_INSTALL, str(INSTALLER), '--vault', str(self.vault),
                                 '--state', str(self.state), '--version', '3.0.0'],
                                cwd=ROOT, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 137, result.stderr)
        marker = (self.state / 'v2-migration.json').read_bytes()
        self.assertEqual(json.loads(marker)['status'], 'succeeded')
        self.assertEqual(json.loads(marker)['cutover_at'], self.journal()['migration_plan']['cutover_at'])
        edit = b'# Proje\nEdited after the interrupted install.\n'
        self.note.write_bytes(edit)
        interrupted = PreparedFolder(self.base)
        self.assertEqual(self.cli('recover')['status'], 'recovered')
        self.assertFalse(self.journal_path.exists())
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual((self.state / 'v2-migration.json').read_bytes(), marker)
        self.assertEqual(self.note.read_bytes(), edit)
        self.assertEqual(base64.b64decode(json.loads(self.backup.read_bytes())['migration_result']), marker)
        self.installed()
        interrupted.restore()
        self.assertTrue(self.installed()['install_resumed'])
        self.assertFalse(self.journal_path.exists())
        self.assertEqual(self.note.read_bytes(), edit)

    def test_installer_rerun_finishes_a_stopped_rollback_of_the_first_install(self):
        journal, hooks = self.state / 'update-journal.json', self.vault / '.codex/hooks.json'
        def crash(phase, index=None):
            if phase == 'after_replace' and not (self.vault / 'beyin.py').exists():
                raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash), self.assertRaises(OSError):
            self.rollback()
        self.assertTrue(journal.exists())
        own = json.dumps({'benim': 1})  # edited before anyone retries, and no beyin.py left to run rollback with
        hooks.parent.mkdir(exist_ok=True)
        hooks.write_text(own, encoding='utf-8')
        self.installed()
        self.assertFalse(journal.exists())
        self.assertEqual(hooks.read_text(encoding='utf-8'), own)
        self.installed()
        self.assertEqual(json.loads(hooks.read_text(encoding='utf-8'))['benim'], 1)

    def test_update_goes_on_after_a_rollback_that_stopped_with_the_older_helpers_back(self):
        self.installed()
        self.update()
        self.interrupt(self.rollback)
        # 3.36.0 and older have no installed_vault in beyin_v3_managed.py.
        with patch.object(self.module, '_managed_helpers', return_value=object()):
            result = self.update()
        self.assertEqual((result['status'], result.get('from_version')), ('updated', '3.0.0'))
        self.assertFalse(self.journal_path.exists())
        self.assertEqual(self.version(), '3.0.1')

    def test_cutover_receipt_recovery_and_rollback(self):
        # The receipt is durable but the journal hasn't recorded it yet.
        (self.state / 'v2-migration.json').unlink()
        real, calls = self.module.atomic, []
        def atomic(path, data, *recheck):
            if Path(path).name == 'update-journal.json':
                calls.append(path)
                if len(calls) == 2:
                    raise OSError('Synthetic interruption after the cutover receipt')
            return real(path, data, *recheck)
        with patch.object(self.module, 'atomic', atomic):
            with self.assertRaises(OSError):
                self.update()
        self.assertNotIn('migration_result', self.journal())
        self.assertEqual(json.loads((self.state / 'v2-migration.json').read_text(encoding='utf-8'))['cutover_at'],
                         self.journal()['migration_plan']['cutover_at'])

        interrupted = PreparedFolder(self.base)
        self.note.write_text('# Proje\nEdited after the interruption.\n', encoding='utf-8')
        self.assertEqual(self.recover()['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')

        interrupted.restore()
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')
        self.assertFalse((self.state / 'v2-migration.json').exists())

    def test_cancelling_an_update_consumes_only_its_own_backup(self):
        self.assertEqual(self.update()['status'], 'updated')
        backup = self.backup.read_bytes()
        later = rewrite_zip(self.package, self.base / 'release-3.0.2.zip', release('3.0.2', 'later'))
        updated = PreparedFolder(self.base)
        self.interrupt(lambda: self.update(later))
        self.assertEqual(self.rollback()['version'], '3.0.1')
        self.assertEqual(self.backup.read_bytes(), backup)
        self.assertEqual(self.rollback()['version'], '3.0.0')
        self.assertFalse(self.backup.exists())

        updated.restore()
        real = os.unlink
        def unlink(path, *args, **kwargs):
            if Path(path).name == 'update-journal.json':
                raise OSError('before removing journal')
            return real(path, *args, **kwargs)
        with patch.object(os, 'unlink', unlink), self.assertRaisesRegex(OSError, 'before removing'):
            self.update(later)
        self.assertEqual(json.loads(self.backup.read_bytes())['to_version'], '3.0.2')
        self.assertEqual(self.rollback()['version'], '3.0.1')
        self.assertFalse(self.backup.exists())

    def scripts_ops(self):
        return [operation['name'] for operation in self.journal()['operations']
                if operation['name'].startswith('.claude/scripts/beyin_v3_') and operation['name'].endswith('.py')]

    def test_rollback_cancels_a_pending_update_whose_targets_changed_since(self):
        original = self.core.read_bytes()
        names, seen = [], []
        def stop(phase, index=None):
            if phase != 'after_replace':
                return
            if not names:
                names.extend(item['name'] for item in self.journal()['operations'])
            if names[index].startswith('.claude/scripts/beyin_v3_') and names[index].endswith('.py'):
                seen.append(names[index])
                if len(seen) == 2:
                    raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', stop), self.assertRaisesRegex(OSError, 'Synthetic'):
            self.update()
        pending = self.journal_path.read_bytes()
        written, later = seen[-1], self.scripts_ops()[2]
        changed = {}
        for name in (written, later):
            path = self.vault / name
            path.write_bytes(path.read_bytes() + b'\n# third version from another device\n')
            changed[name] = path.read_bytes()
        with self.assertRaises(ValueError) as raised:
            self.recover()
        self.assertIn('managed target changed', str(raised.exception))
        self.assertIn('beyin.py rollback', str(raised.exception))
        result = self.cli('rollback', runner=run_here)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertEqual(result['kept_conflicts'], sorted(changed))
        for name, data in changed.items():
            self.assertEqual((self.vault / name).read_bytes(), data)
        self.assertEqual(self.core.read_bytes(), original)
        self.assertFalse(self.journal_path.exists())
        # The journal holds the only copy of the bytes it recorded: kept, never deleted.
        self.assertEqual((self.state / result['abandoned_journal']).read_bytes(), pending)
        self.assertEqual(self.cli('update', '--check', '--package', self.package, runner=run_here)['status'], 'available')
        with self.assertRaisesRegex(ValueError, 'Reinstall conflict'):
            self.update()
        self.assertFalse(self.journal_path.exists())

    def pending_rollback(self):
        self.update()
        self.interrupt(self.rollback)
        self.assertEqual(self.journal()['direction'], 'rollback')
        return self.scripts_ops()[-1]

    def assert_finished(self, result):
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertNotIn(b'Synthetic offline release change', self.core.read_bytes())
        self.assertFalse(self.journal_path.exists())

    def test_rollback_finishes_a_pending_rollback_whose_target_changed_since(self):
        target = self.pending_rollback()
        path = self.vault / target
        changed = path.read_bytes() + b'\n# third version\n'
        path.write_bytes(changed)
        result = self.rollback()
        self.assert_finished(result)
        self.assertEqual(result['kept_conflicts'], [target])
        self.assertEqual(path.read_bytes(), changed)

    def test_rollback_accepts_a_crlf_conversion_on_retry(self):
        target = self.pending_rollback()
        restore = base64.b64decode(next(item['new'] for item in self.journal()['operations']
                                        if item['name'] == target))
        path = self.vault / target
        # git core.autocrlf or an editor on a synced device: line endings only, which is no edit.
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        # A second stop before writing must leave a journal that accepts the actual CRLF bytes.
        with patch.object(self.module, '_apply', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.rollback()
        saved = next(item for item in self.journal()['operations'] if item['name'] == target)
        self.assertEqual(base64.b64decode(saved['old']), path.read_bytes())
        result = self.cli('rollback', runner=run_here)
        self.assert_finished(result)
        self.assertNotIn('kept_conflicts', result)
        self.assertNotIn('abandoned_journal', result)
        self.assertEqual(path.read_bytes(), restore)
        self.assertEqual(list(self.state.glob('update-journal.abandoned-*')), [])
        self.assertEqual(self.recover()['status'], 'noop')

    def test_rollback_of_a_finished_update_still_refuses_a_changed_file(self):
        self.update()
        path = self.vault / '.claude/scripts/beyin_v3_hook.py'
        path.write_bytes(path.read_bytes() + b'\n# user edit\n')
        before = snapshot(self.vault)
        with self.assertRaisesRegex(ValueError, 'rollback conflict: changed managed file'):
            self.rollback()
        self.assertEqual(snapshot(self.vault), before)
        self.assertTrue(self.backup.exists())

    def test_rollback_keeps_the_hooks_of_the_user_when_the_update_rewrote_the_beyin_commands(self):
        def new_command(files):
            name = 'template/.claude/scripts/beyin_v3_managed.py'
            changed = files[name]
            for old, new in ((b'" ; exit 0"', b'" ; exit 0 "'), (b'"; exit $LASTEXITCODE"', b'"; exit $LASTEXITCODE "')):
                self.assertIn(old, changed)
                changed = changed.replace(old, new)
            release_file(name, changed)(files)
        package = self.base / 'release-command.zip'
        rewrite_zip(self.package, package, new_command)
        config = self.vault / '.claude/settings.local.json'
        before = json.loads(config.read_text(encoding='utf-8'))
        self.module.update(self.vault, self.state, package)
        after = json.loads(config.read_text(encoding='utf-8'))
        self.assertNotEqual(after, before)
        own = {'hooks': [{'type': 'command', 'command': 'echo mine'}]}
        for data in (after, before):
            data['hooks']['SessionStart'].append(own)
            data['hooks']['Stop'][0]['hooks'][0]['timeout'] = 77
        config.write_text(json.dumps(after), encoding='utf-8')
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        self.assertEqual(json.loads(config.read_text(encoding='utf-8')), before)

    def test_a_command_of_another_event_is_not_taken_for_a_rewritten_one(self):
        def config(**events):
            return json.dumps({'hooks': {event: [{'hooks': [{'type': 'command', 'command': command}]}]
                                         for event, command in events.items()}}).encode()
        # The update removed UserPromptSubmit and added Stop; the user copied the new command to a third event.
        base, target = config(Stop='new'), config(UserPromptSubmit='old')
        current = config(Stop='new', Notification='new')
        self.assertEqual(self.module._with_old_commands(base, current, target), (base, current))


RECOVER = 'beyin.py recover'


class PendingJournalEntryTest(InstalledUpdate):
    def setUp(self):
        super().setUp()
        self.scripts = self.vault / '.claude/scripts'
        self.env['BROWSER'] = 'true'
        self.journal_path.write_text(json.dumps(dict(schema=1, vault=str(self.vault.resolve()),
                                                direction='rollback', operations=[])), encoding='utf-8')

    def drop_name(self, module, name):
        with (self.scripts / module).open('a', encoding='utf-8') as f:
            f.write(f'\ndel {name}\n')

    def error(self, *args):
        result = run_here(self.vault / 'beyin.py', [*args, '--json'], self.vault, self.env)
        self.assertEqual(result.returncode, 1, result.stderr)
        error = json.loads(result.stderr.strip().splitlines()[-1])
        self.assertEqual(error['error'], 'ImportError')
        return error

    def needs_recovery(self, *args):
        error = self.error(*args)
        self.assertEqual(error['status'], 'recovery_required')
        self.assertIn(RECOVER, error['hint'])
        human = run_here(self.vault / 'beyin.py', [*args, '--human'], self.vault, self.env)
        self.assertEqual(human.returncode, 1)
        self.assertIn(RECOVER.encode(), human.stderr)
        return error

    def test_an_older_secret_filter_beside_the_new_commands_names_the_recovery(self):
        (self.vault / '.beyin-preferences.json').write_text('{"secret_filter": true}', encoding='utf-8')
        with (self.scripts / 'beyin_v3_secrets.py').open('a', encoding='utf-8') as f:
            f.write("\n_new = redact\n\n\ndef redact(text, *args, **options):\n    if not isinstance(text, str):\n"
                    "        raise ValueError('secret filter input must be text')\n    return _new(text, *args, **options)\n")
        for command in ('doctor', 'recap'):
            result = run_here(self.vault / 'beyin.py', [command, '--json'], self.vault, self.env)
            error = json.loads(result.stderr.strip().splitlines()[-1])
            self.assertEqual((result.returncode, error['status']), (1, 'recovery_required'), error)
            self.assertIn(RECOVER, error['hint'])

    def hook(self, event):
        payload = {'hook_event_name': event, 'session_id': 'pending-journal', 'cwd': str(self.vault),
                   'prompt': 'proje durumu nedir'}
        args = ['--vault', self.vault, '--state', self.state, '--harness', 'claude']
        return run_here(self.scripts / 'beyin_v3_hook.py', args, self.vault, self.env, payload)

    def test_commands_need_recovery_only_with_pending_journal(self):
        self.drop_name('beyin_v3.py', 'normalize_trust_metadata')
        for command in (['sync'], ['context', 'proje'], ['doctor']):
            with self.subTest(command=command):
                self.assertEqual(self.needs_recovery(*command)['command'], RECOVER)
        self.journal_path.unlink()
        error = self.error('sync')
        self.assertNotIn('status', error)
        self.assertNotIn('hint', error)

    def test_entry_imports_name_recover_for_a_mixed_runtime(self):
        # beyin.py imports the capture module itself, before any CLI code runs.
        path = self.scripts / 'beyin_v3_yakala.py'
        path.write_text('from beyin_v3 import name_of_a_later_release\n' + path.read_text(encoding='utf-8'),
                        encoding='utf-8')
        error = self.needs_recovery('yakala', 'durum')
        pin = self.vault / '.beyin-runtime.json'
        pin.write_bytes(b'\xef\xbb\xbf' + pin.read_bytes())
        self.assertEqual(self.error('yakala', 'durum'), error)

    def test_hook_stays_quiet_for_a_mixed_runtime(self):
        self.drop_name('beyin_v3_preferences.py', 'SKIP_REFUSED')  # a name the hook imports before its own handler
        for event in ('SessionStart', 'UserPromptSubmit', 'Stop'):
            with self.subTest(event=event):
                result = self.hook(event)
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
                self.assertEqual(result.stdout.decode('utf-8').strip(), '{}')
                self.assertNotIn(b'Traceback', result.stderr)
        self.assertEqual(json.loads((self.state / 'hook-error.json').read_text(encoding='utf-8'))['error'], 'ImportError')


if __name__ == '__main__':
    unittest.main()
