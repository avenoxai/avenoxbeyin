"""An interrupted update always has a working exit and leaves nothing of its own behind.

recover, rollback and a later update clean up the temp copies a killed writer left beside the
managed files; a cutover whose receipt was already written finishes after a note changes;
rollback cancels a pending journal whose target changed since, without touching that file;
and cancelling an interrupted update keeps the backup of the previous successful one.
"""
import base64
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, run_here
from v3_package_helpers import INSTALLER, ROOT, rewrite_zip, run_python, snapshot
from v3_update_test import CORE, UpdateCase, load_updater, with_file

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


def new_commands(source):
    """The managed helpers of a release that writes every Windows hook command in another way."""
    for old, new in ((b'" ; exit 0"', b'" ; exit 0 "'), (b'"; exit $LASTEXITCODE"', b'"; exit $LASTEXITCODE "')):
        if old not in source:
            raise AssertionError('no command to rewrite')
        source = source.replace(old, new)
    return source


class RecoveryExitsTest(UpdateCase):
    @classmethod
    def before_install(cls, vault):
        (vault / 'notes').mkdir()
        (vault / 'notes/Proje.md').write_text('# Proje\nSynthetic note recorded by the cutover.\n', encoding='utf-8')
        (vault / 'AGENTS.md').write_text('# Kurallarım\n', encoding='utf-8')

    def setUp(self):
        super().setUp()
        self.note = self.vault / 'notes/Proje.md'
        self.pending = self.state / 'update-journal.json'

    def later_release(self):
        name = 'template/.claude/scripts/beyin_v3_managed.py'
        return rewrite_zip(self.package, self.base / 'release-3.0.2.zip', with_file(name, new_commands, '3.0.2'))

    def journal(self):
        return json.loads(self.pending.read_text(encoding='utf-8'))

    def interrupted(self, package, stop):
        """Run update until stop(index, name) answers True after a replacement, as a crash there."""
        names = []

        def crash(phase, index=None):
            if phase == 'after_replace':
                if not names:  # megabytes, and the same list at every file
                    names.extend(item['name'] for item in self.journal()['operations'])
                if stop(index, names[index]):
                    raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, package)
        self.assertTrue(self.pending.exists())

    def stopped_rollback(self):
        def reach():
            self.updated()
            with patch.object(self.module, 'transaction_hook', side_effect=OSError('Synthetic interruption')), \
                    self.assertRaises(OSError):
                self.module.rollback(self.vault, self.state)
        self.at('stopped rollback', reach)
        self.assertEqual(self.journal()['direction'], 'rollback')

    def test_a_damaged_journal_is_named_and_the_target_release_installs_over_it(self):
        self.interrupted(self.package, lambda index, name: index == 4)
        for damage in (b'', b'{"schema": 1, "vault": ', b'[]', b'{}'):
            self.pending.write_bytes(damage)
            for operation in (self.module.recover, self.module.rollback,
                              lambda vault, state: self.module.update(vault, state, self.package)):
                with self.subTest(damage=damage, operation=operation):
                    with self.assertRaisesRegex(ValueError, r'update-journal\.json .* damaged'):
                        operation(self.vault, self.state)
        command = [self.extracted() / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                   self.base, self.env]
        refused = run_here(*command)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn(b'update-journal.json', refused.stderr)
        os.replace(self.pending, self.base / 'journal.old')
        done = run_here(*command)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(self.version(), '3.0.1')
        # A damaged backup says so on rollback and does not stop a reinstall of the same release.
        (self.state / 'last-update.json').write_bytes(b'{"schema": ')
        with self.assertRaisesRegex(ValueError, r'last-update\.json .* damaged'):
            self.module.rollback(self.vault, self.state)
        done = run_here(*command)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual([path.read_bytes() for path in self.state.glob('last-update.abandoned-*.json')],
                         [b'{"schema": '])  # kept: a reinstall brings no newer backup

    @unittest.skipIf(os.name == 'nt', 'a folder without the write permission is POSIX')
    def test_a_state_folder_that_cannot_be_written_is_not_called_busy(self):
        if os.geteuid() == 0:
            self.skipTest('root writes everywhere')
        self.module.update(self.vault, self.state, self.package)
        lock = self.state / 'update-lock.sqlite3'
        before = snapshot(self.vault)
        for code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN):  # with the lock file and without it
            self.state.chmod(0o500)
            try:
                with self.assertRaises(sqlite3.OperationalError) as real:
                    with contextlib.closing(sqlite3.connect(lock)) as db:
                        db.execute('BEGIN IMMEDIATE')
                self.assertEqual(real.exception.sqlite_errorcode & 0xff, code)
                for operation in (self.module.rollback, self.module.recover,
                                  lambda vault, state: self.module.update(vault, state, self.package)):
                    with self.assertRaisesRegex(ValueError, 'cannot write to the state folder'):
                        operation(self.vault, self.state)
                for command in ('rollback', 'recover'):
                    said = run_python(self.vault / 'beyin.py', ['--human', command], self.vault, self.env)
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
                    self.module.rollback(self.vault, self.state)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'no such table'):
            with self.module.locked(self.vault, self.state):
                with contextlib.closing(connect(':memory:')) as db:
                    db.execute('SELECT * FROM missing')

    def test_one_damaged_payload_stops_before_any_file_is_written(self):
        self.updated()
        backup = self.state / 'last-update.json'
        whole = backup.read_bytes()
        before = snapshot(self.vault)
        damaged = (('AGENTS.md', 'old'), ('.codex/hooks.json', 'new'), ('.beyin-version', 'old'))
        for name, field in damaged:
            for damage in ('!!!!', 'YWJj?', 'YWJ', 7):
                data = json.loads(whole)
                data['operations'] = [item for item in data['operations'] if item['name'] in dict(damaged)]
                next(item for item in data['operations'] if item['name'] == name)[field] = damage
                written = json.dumps(data).encode('utf-8')
                for path, calls in ((backup, (self.module.rollback,)),
                                    (self.pending, (self.module.rollback, self.module.recover))):
                    path.write_bytes(written)
                    for call in calls:
                        with self.subTest(name=name, damage=damage, path=path.name, call=call.__name__):
                            with self.assertRaisesRegex(ValueError, path.name.replace('.', r'\.') + ' .* damaged'):
                                call(self.vault, self.state)
                            self.assertEqual(snapshot(self.vault), before)
                            self.assertEqual(path.read_bytes(), written)
                os.replace(self.pending, self.base / 'journal.old')
        backup.write_bytes(whole)
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertIn('# Kurallarım', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))

    def leftover(self, folder):
        fd, name = tempfile.mkstemp(dir=folder, prefix='.beyin-update-')
        with os.fdopen(fd, 'wb') as handle:
            handle.write(b'full copy of a managed file')
        return Path(name)

    def test_recover_rollback_and_update_remove_the_temp_copies_a_killed_writer_left(self):
        self.interrupted(self.package, lambda index, name: index == 0)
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
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'recovered')
        self.assertEqual([path for path in leftovers if path.exists()], [])
        for path in kept:
            self.assertEqual(path.read_text(encoding='utf-8'), 'user text')
        self.assertTrue(folder.is_dir())
        if link is not None:
            self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_text(encoding='utf-8'), 'keep')
        # rollback and a later update sweep the same folders.
        for run in (lambda: self.module.rollback(self.vault, self.state),
                    lambda: self.module.update(self.vault, self.state, self.package)):
            stray = self.leftover(self.vault / '.claude/scripts')
            run()
            self.assertFalse(stray.exists())

    def test_recover_or_the_installer_finishes_a_cutover_whose_receipt_was_written_before_the_kill(self):
        self.vault, self.state = self.base / 'New Vault', self.base / 'new-runtime'
        self.note, self.pending = self.vault / 'Proje.md', self.state / 'update-journal.json'

        def kill():
            self.vault.mkdir()
            self.note.write_text('# Proje\n', encoding='utf-8')
            killed = subprocess.run([sys.executable, '-c', KILLED_INSTALL, str(INSTALLER), '--vault', str(self.vault),
                                     '--state', str(self.state), '--version', '3.0.0'],
                                    cwd=ROOT, env=self.env, capture_output=True, timeout=120)
            self.assertEqual(killed.returncode, 137, killed.stderr.decode('utf-8', errors='replace'))
            # The user goes on writing before anyone retries.
            self.note.write_text('# Proje\nEdited after the interrupted install.\n', encoding='utf-8')

        def recover():
            result = run_python(self.vault / 'beyin.py', ['--json', 'recover'], self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)['status'], 'recovered')

        def install_again():
            self.assertTrue(json.loads(self.install(self.vault, self.state).stdout).get('install_resumed'))

        for finish in (recover, install_again):
            with self.subTest(finish=finish.__name__):
                self.at('killed install', kill)
                marker = (self.state / 'v2-migration.json').read_bytes()
                receipt = json.loads(marker)
                self.assertEqual(receipt['status'], 'succeeded')
                self.assertEqual(receipt['cutover_at'], self.journal()['migration_plan']['cutover_at'])
                finish()
                self.assertFalse(self.pending.exists())
                self.assertEqual(self.version(), '3.0.0')
                self.assertEqual((self.state / 'v2-migration.json').read_bytes(), marker)
                self.assertEqual(self.note.read_text(encoding='utf-8'),
                                 '# Proje\nEdited after the interrupted install.\n')
                last = json.loads((self.state / 'last-update.json').read_text(encoding='utf-8'))
                self.assertEqual(base64.b64decode(last['migration_result']), marker)
                self.install(self.vault, self.state)  # nothing is left to resume

    def test_installer_rerun_finishes_a_stopped_rollback_of_the_first_install(self):
        hooks = self.vault / '.codex/hooks.json'

        def crash(phase, index=None):
            if phase == 'after_replace' and not (self.vault / 'beyin.py').exists():
                raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash), self.assertRaises(OSError):
            self.module.rollback(self.vault, self.state)
        self.assertTrue(self.pending.exists())
        own = json.dumps({'benim': 1})  # edited before anyone retries, and no beyin.py left to run rollback with
        hooks.parent.mkdir(exist_ok=True)
        hooks.write_text(own, encoding='utf-8')
        self.install(self.vault, self.state)
        self.assertFalse(self.pending.exists())
        self.assertEqual(hooks.read_text(encoding='utf-8'), own)
        self.install(self.vault, self.state)
        self.assertEqual(json.loads(hooks.read_text(encoding='utf-8'))['benim'], 1)

    def test_update_goes_on_after_a_rollback_that_stopped_with_the_older_helpers_back(self):
        self.stopped_rollback()
        # 3.36.0 and older have no installed_vault in beyin_v3_managed.py.
        with patch.object(self.module, '_managed_helpers', return_value=object()):
            result = self.module.update(self.vault, self.state, self.package)
        self.assertEqual((result['status'], result.get('from_version')), ('updated', '3.0.0'))
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.version(), '3.0.1')

    def test_an_update_stopped_right_after_its_own_cutover_receipt_goes_on_or_back(self):
        receipt = self.state / 'v2-migration.json'

        def crash():
            """A new cutover (its receipt was removed) stops before the journal records the new receipt."""
            receipt.unlink()
            real, calls = self.module.atomic, []

            def atomic(path, data, *recheck):
                if Path(path).name == 'update-journal.json':
                    calls.append(path)
                    if len(calls) == 2:
                        raise OSError('Synthetic interruption after the cutover receipt')
                return real(path, data, *recheck)
            with patch.object(self.module, 'atomic', atomic), self.assertRaises(OSError):
                self.module.update(self.vault, self.state, self.package)
        for finish, status, version in ((self.module.recover, 'recovered', '3.0.1'),
                                        (self.module.rollback, 'rolled_back', '3.0.0')):
            with self.subTest(status=status):
                self.at('stopped after the receipt', crash)
                self.assertNotIn('migration_result', self.journal())
                self.assertEqual(json.loads(receipt.read_text(encoding='utf-8'))['cutover_at'],
                                 self.journal()['migration_plan']['cutover_at'])
                self.note.write_text('# Proje\nEdited after the interruption.\n', encoding='utf-8')
                self.assertEqual(finish(self.vault, self.state)['status'], status)
                self.assertEqual(self.version(), version)
                # Back before the cutover: a receipt left behind would let the next install skip its own
                # cutover receipt and legacy state copy.
                self.assertEqual(receipt.exists(), status == 'recovered')

    def test_cancelling_an_interrupted_update_keeps_the_previous_update_backup(self):
        self.updated()
        backup, files = (self.state / 'last-update.json').read_bytes(), snapshot(self.vault)
        later = self.later_release()
        self.interrupted(later, lambda index, name: index == 0)
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.1'))
        self.assertEqual((self.state / 'last-update.json').read_bytes(), backup)
        self.assertEqual(snapshot(self.vault), files)

        # Stopped only after it wrote its own backup: that one describes the update cancelled here,
        # and nothing older is left to restore.
        real = os.unlink

        def unlink(path, *args, **kwargs):
            if Path(path).name == 'update-journal.json':
                raise OSError('Synthetic interruption before the journal is removed')
            return real(path, *args, **kwargs)
        with patch.object(os, 'unlink', unlink), self.assertRaises(OSError):
            self.module.update(self.vault, self.state, later)
        self.assertEqual(json.loads((self.state / 'last-update.json').read_text())['to_version'], '3.0.2')
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.1'))
        self.assertEqual(snapshot(self.vault), files)
        self.assertFalse((self.state / 'last-update.json').exists())

    def scripts_ops(self):
        return [operation['name'] for operation in self.journal()['operations']
                if operation['name'].startswith('.claude/scripts/beyin_v3_') and operation['name'].endswith('.py')]

    def test_rollback_cancels_a_pending_update_whose_targets_changed_since(self):
        core = self.vault / CORE
        original = core.read_bytes()
        seen = []
        def stop(index, name):
            if name.startswith('.claude/scripts/beyin_v3_') and name.endswith('.py'):
                seen.append(name)
            return len(seen) == 2
        self.interrupted(self.package, stop)
        pending = self.pending.read_bytes()
        written = seen[-1]
        later = next(name for name in self.scripts_ops()[self.scripts_ops().index(written) + 1:]
                     if name != CORE)
        changed = {}
        for name in (written, later):
            path = self.vault / name
            path.write_bytes(path.read_bytes() + b'\n# third version from another device\n')
            changed[name] = path.read_bytes()
        with self.assertRaises(ValueError) as raised:
            self.module.recover(self.vault, self.state)
        self.assertIn('managed target changed', str(raised.exception))
        self.assertIn('beyin.py rollback', str(raised.exception))
        result = run_python(self.vault / 'beyin.py', ['--json', 'rollback'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = json.loads(result.stdout)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertEqual(result['kept_conflicts'], sorted(changed))
        for name, data in changed.items():
            self.assertEqual((self.vault / name).read_bytes(), data)
        self.assertEqual(core.read_bytes(), original)
        self.assertFalse(self.pending.exists())
        # The journal holds the only copy of the bytes it recorded: kept, never deleted.
        self.assertEqual((self.state / result['abandoned_journal']).read_bytes(), pending)
        # Checked against the local package: a bare `update --check` asks GitHub for the latest release,
        # and a test must not depend on that answer (a rate-limited runner gets an error, not a status).
        check = beyin_here(self.vault, self.env, '--json', 'update', '--check', '--package', str(self.package))
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertEqual(json.loads(check.stdout).get('status'), 'available')  # not 'recovery_required'
        # What is left is the documented reinstall conflict on those files, not a wedged journal.
        with self.assertRaisesRegex(ValueError, 'Reinstall conflict'):
            self.module.update(self.vault, self.state, self.package)
        self.assertFalse(self.pending.exists())

    def test_rollback_finishes_a_pending_rollback_whose_target_changed_since(self):
        core, new_note = self.vault / CORE, self.vault / 'after-update.md'
        self.stopped_rollback()
        target = self.scripts_ops()[-1]
        path = self.vault / target
        path.write_bytes(path.read_bytes() + b'\n# third version\n')
        changed = path.read_bytes()
        new_note.write_text('Synthetic note survives rollback retry.')
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertEqual(result['kept_conflicts'], [target])
        self.assertEqual(path.read_bytes(), changed)
        self.assertEqual(new_note.read_text(), 'Synthetic note survives rollback retry.')
        self.assertNotIn(b'Synthetic offline release change', core.read_bytes())
        self.assertFalse(self.pending.exists())

    def test_rollback_finishes_a_pending_rollback_whose_target_only_got_crlf_line_endings(self):
        core = self.vault / CORE
        self.stopped_rollback()
        target = self.scripts_ops()[-1]

        def recorded(field):
            return base64.b64decode(next(item[field] for item in self.journal()['operations']
                                         if item['name'] == target))
        restore, path = recorded('new'), self.vault / target
        # git core.autocrlf or an editor on a synced device: line endings only, which is no edit.
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        # A second stop before writing must leave a journal that accepts the actual CRLF bytes.
        with patch.object(self.module, '_apply', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.module.rollback(self.vault, self.state)
        self.assertEqual(recorded('old'), path.read_bytes())
        result = beyin_here(self.vault, self.env, '--json', 'rollback')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = json.loads(result.stdout)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertNotIn('kept_conflicts', result)
        self.assertNotIn('abandoned_journal', result)
        self.assertEqual(path.read_bytes(), restore)
        self.assertNotIn(b'Synthetic offline release change', core.read_bytes())
        self.assertFalse(self.pending.exists())
        self.assertFalse((self.state / 'last-update.json').exists())
        self.assertEqual(list(self.state.glob('update-journal.abandoned-*')), [])
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'noop')

    def test_rollback_of_a_finished_update_still_refuses_a_changed_file(self):
        self.updated()
        path = self.vault / '.claude/scripts/beyin_v3_hook.py'
        path.write_bytes(path.read_bytes() + b'\n# user edit\n')
        before = snapshot(self.vault)
        with self.assertRaisesRegex(ValueError, 'rollback conflict: changed managed file'):
            self.module.rollback(self.vault, self.state)
        self.assertEqual(snapshot(self.vault), before)
        self.assertTrue((self.state / 'last-update.json').exists())

    def test_rollback_keeps_the_hooks_of_the_user_when_the_update_rewrote_the_beyin_commands(self):
        config = self.vault / '.claude/settings.local.json'
        before = json.loads(config.read_text(encoding='utf-8'))
        self.module.update(self.vault, self.state, self.later_release())
        after = json.loads(config.read_text(encoding='utf-8'))
        self.assertNotEqual(after, before)
        own = {'hooks': [{'type': 'command', 'command': 'echo mine'}]}
        for data in (after, before):
            data['hooks']['SessionStart'].append(own)
            data['hooks']['Stop'][0]['hooks'][0]['timeout'] = 77
        config.write_text(json.dumps(after), encoding='utf-8')
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(json.loads(config.read_text(encoding='utf-8')), before)

    def test_a_command_of_another_event_is_not_taken_for_a_rewritten_one(self):
        def config(**events):
            return json.dumps({'hooks': {event: [{'hooks': [{'type': 'command', 'command': command}]}]
                                         for event, command in events.items()}}).encode()
        # The update removed UserPromptSubmit and added Stop; the user copied the new command to a third event.
        base, target = config(Stop='new'), config(UserPromptSubmit='old')
        current = config(Stop='new', Notification='new')
        self.assertEqual(self.module._with_old_commands(base, current, target), (base, current))


class HomepageRollbackGuardTest(unittest.TestCase):
    """Only a real bound homepage blocks a rollback to a release without the homepage policy, not a text that
    quotes the words; the block names the notes, and special files never hang the scan."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.updater = load_updater()
        # The current runtime carries the policy; the rollback target has no homepage reader.
        self.module = self.vault / '.claude/scripts/beyin_v3_homepages.py'
        self.module.parent.mkdir(parents=True)
        self.module.write_bytes(b'HOMEPAGE_ROLLBACK_POLICY = 1\n')
        backup = dict(schema=1, vault=str(self.vault), direction='update', operations=[
            dict(scope='vault', name='.claude/scripts/beyin_v3_homepages.py',
                 old=None, new=self.updater.encode(self.module.read_bytes()))])
        (self.state / 'last-update.json').write_text(json.dumps(backup))

    def write(self, relative, text):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def assert_rolls_back(self):
        result = self.updater.rollback(self.vault, self.state)
        self.assertEqual(result['status'], 'uninstalled')
        self.assertFalse(self.module.exists())

    def assert_blocked(self, *names):
        with self.assertRaisesRegex(ValueError, 'rollback blocked') as caught:
            self.updater.rollback(self.vault, self.state)
        for name in names:
            self.assertIn(name, str(caught.exception))
        self.assertTrue(self.module.exists())
        self.assertFalse((self.state / 'update-journal.json').exists())
        return str(caught.exception)

    def test_quoted_words_and_trees_no_runtime_indexes_do_not_block(self):
        quote = 'Forum alintisi: ayarlarda workspace_homepage: true yazinca ana sayfa acilir.'
        self.write('Inbox/Yakala/kart.md',
                   '---\ntur: "yakala"\nbaslik: "' + quote + '"\nvisibility: "private"\n---\n\n'
                   '# ' + quote + '\n\n## Secim\n\n> ' + quote + '\n')
        self.write('notes/Ayar.md', 'Obsidian icin `workspace_homepage: true` ve "workspace_homepage": True yaz.\n')
        self.write('notes/Json.md', '---\n{"title": "\'workspace_homepage\': true"}\n---\nBody.\n')
        self.write('notes/Bos.md', '---\nworkspace_homepage: false\n---\nworkspace_homepage: true\n')
        self.write('notes/Kart.md', '---\nbaslik: "<!-- beyin-field: alintisi"\n---\nGovde.\n')
        for relative in ('.git/notes/x.md', 'node_modules/pkg/README.md', 'Inbox/.ham/kayit.md'):
            self.write(relative, '---\nworkspace_homepage: true\n---\n<!-- beyin-field:{} -->\n')
        self.assert_rolls_back()

    def test_bound_homepage_frontmatter_blocks_and_is_named(self):
        self.write('notes/Ana Sayfa.md', '---\ntitle: Ana\nworkspace_homepage: true\n---\n# Ana\n')
        self.write('notes/Diger.md', 'Ordinary note.\n')
        message = self.assert_blocked('notes/Ana Sayfa.md')
        self.assertNotIn('Diger', message)

    def test_every_spelling_of_a_bound_homepage_blocks(self):
        cell = ('- **Tarih:** <!-- beyin-field:{"field": "facts.tarih", "record_id": "x", '
                '"source": "notes/Kaynak.md"} -->12 Nisan<!-- /beyin-field --> _(salt okunur)_\n')
        for text in (
                # BOM, CRLF and a trailing comment as the runtime reads them, JSON frontmatter on one or
                # several lines, and an unterminated header (unknown Markdown fails closed).
                '\ufeff---\r\ntitle: Ana\r\nworkspace_homepage: true # baglandi\r\n---\r\nGovde\r\n',
                '---\n{"title": "Ana", "workspace_homepage": true}\n---\nOld copied value\n',
                '---\n{"workspace_homepage":\n  true}\n---\n',
                '---\ntitle: Ana\nworkspace_homepage: true\n',
                # A binding or creation marker in the body, without the flag.
                '---\ntitle: Ana\n---\n' + cell,
                '# Ana\n\n' + cell,
                '---\ntitle: Ana\n---\n<!-- beyin-homepage-create:' + '0' * 64 + ' -->\n',
                # Past the first read and split across two later reads.
                '---\ntitle: Ana\n---\n' + 'x' * (1024 * 1024 + 65536 - 10) + cell):
            with self.subTest(text=text[:120]):
                self.write('notes/Page.md', text)
                self.assert_blocked('notes/Page.md')

    def test_block_lists_a_bounded_number_of_notes(self):
        for index in range(7):
            self.write(f'notes/Sayfa{index}.md', '---\nworkspace_homepage: true\n---\n')
        message = self.assert_blocked()
        self.assertEqual(sum(f'notes/Sayfa{index}.md' in message for index in range(7)), 5)
        self.assertIn('2 more', message)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'FIFOs are a POSIX file type')
    def test_fifo_named_markdown_does_not_hang_rollback(self):
        self.write('notes/Page.md', 'Human note.\n')
        fifo = self.vault / 'notes/x.md'
        os.mkfifo(fifo)
        outcome = {}

        def run():
            try:
                outcome['result'] = self.updater.rollback(self.vault, self.state)
            except BaseException as exc:  # reported below on the main thread
                outcome['error'] = exc

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(120)
        if worker.is_alive():
            # Release the blocked reader so the test process can exit.
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(30)
            self.fail('rollback blocked on a FIFO named *.md')
        self.assertNotIn('error', outcome, outcome.get('error'))
        self.assertEqual(outcome['result']['status'], 'uninstalled')
        self.assertTrue(fifo.exists())


if __name__ == '__main__':
    unittest.main()
