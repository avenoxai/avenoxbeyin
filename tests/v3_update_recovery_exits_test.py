"""An interrupted update always has a working exit and leaves nothing of its own behind.

recover, rollback and a later update clean up the temp copies a killed writer left beside the
managed files; a cutover whose receipt was already written finishes after a note changes;
rollback cancels a pending journal whose target changed since, without touching that file;
and cancelling an interrupted update keeps the backup of the previous successful one.
"""
import base64
import contextlib
import hashlib
import importlib.util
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

from v3_package_helpers import (ROOT, changed_runtime_release, isolated_env, rewrite_zip, run_installer, run_python,
                                snapshot)
from v3_update_test import PreparedFolder, prove_releases_once

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'
INSTALLER = ROOT / 'scripts/install_v3.py'


def load_updater():
    spec = importlib.util.spec_from_file_location('beyin_v3_update_recovery_exits_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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


class RecoveryExitsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Two folders: 'ready' holds an installation for every test, 'new' only the vault before one."""
        tmp = tempfile.TemporaryDirectory(prefix='v3-update-exits-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        for name in ('ready', 'new'):
            base = cls.root / name
            note = base / 'Synthetic Vault/notes/Proje.md'
            note.parent.mkdir(parents=True)
            note.write_text('# Proje\nSynthetic note recorded by the cutover.\n', encoding='utf-8')
            (base / 'release-3.0.1.zip').write_bytes(changed_runtime_release())
            isolated_env(base / 'home')
        ready = cls.root / 'ready'
        result = run_installer(ready / 'Synthetic Vault', ready / 'runtime', isolated_env(ready / 'home'),
                               '--version', '3.0.0')
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', errors='replace'))
        cls.prepared = {name: PreparedFolder(cls.root / name) for name in ('ready', 'new')}

    def setUp(self):
        self.module = load_updater()
        prove_releases_once(self.module)
        self.use('ready')

    def use(self, name):
        self.prepared[name].restore()
        self.base = self.root / name
        self.vault = self.base / 'Synthetic Vault'
        self.state = self.base / 'runtime'
        self.env = isolated_env(self.base / 'home')
        self.note = self.vault / 'notes/Proje.md'
        self.package = self.base / 'release-3.0.1.zip'

    def install(self):
        return run_installer(self.vault, self.state, self.env, '--version', '3.0.0', bytecode=False)

    def installed(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))

    def killed_install(self):
        return subprocess.run([sys.executable, '-c', KILLED_INSTALL, str(INSTALLER), '--vault', str(self.vault),
                               '--state', str(self.state), '--version', '3.0.0'],
                              cwd=ROOT, env=self.env, capture_output=True, timeout=120)

    def version(self):
        return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

    def journal(self):
        return json.loads((self.state / 'update-journal.json').read_text(encoding='utf-8'))

    def interrupted(self, package, stop):
        """Run update until stop(index, name) answers True after a replacement, as a crash there."""
        journal, names = self.state / 'update-journal.json', []
        def crash(phase, index=None):
            if phase == 'after_replace':
                if not names:  # megabytes, and the same list at every file
                    names.extend(item['name'] for item in json.loads(journal.read_text(encoding='utf-8'))['operations'])
                if stop(index, names[index]):
                    raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, package)
        self.assertTrue(journal.exists())

    def test_a_damaged_journal_is_named_and_the_target_release_installs_over_it(self):
        self.interrupted(self.package, lambda index, name: index == 4)
        journal = self.state / 'update-journal.json'
        for damage in (b'', b'{"schema": 1, "vault": ', b'[]', b'{}'):
            journal.write_bytes(damage)
            for operation in (self.module.recover, self.module.rollback,
                              lambda vault, state: self.module.update(vault, state, self.package)):
                with self.subTest(damage=damage, operation=operation):
                    with self.assertRaisesRegex(ValueError, r'update-journal\.json .* damaged'):
                        operation(self.vault, self.state)
        release = self.base / 'release'
        with zipfile.ZipFile(self.package) as archive:
            archive.extractall(release)
        command = [release / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state], self.base, self.env]
        refused = run_python(*command)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn(b'update-journal.json', refused.stderr)
        os.replace(journal, self.base / 'journal.old')
        done = run_python(*command)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(self.version(), '3.0.1')
        # A damaged backup says so on rollback and does not stop a reinstall of the same release.
        (self.state / 'last-update.json').write_bytes(b'{"schema": ')
        with self.assertRaisesRegex(ValueError, r'last-update\.json .* damaged'):
            self.module.rollback(self.vault, self.state)
        done = run_python(*command)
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
        self.use('new')
        agents = self.vault / 'AGENTS.md'
        agents.write_text('# Kurallarım\n', encoding='utf-8')
        self.installed()
        self.module.update(self.vault, self.state, self.package)
        backup, journal = self.state / 'last-update.json', self.state / 'update-journal.json'
        whole = backup.read_bytes()
        before = snapshot(self.vault)
        for name, field in (('AGENTS.md', 'old'), ('.codex/hooks.json', 'new'), ('.beyin-version', 'old')):
            for damage in ('!!!!', 'YWJj?', 'YWJ', 7):
                data = json.loads(whole)
                next(item for item in data['operations'] if item['name'] == name)[field] = damage
                written = json.dumps(data).encode('utf-8')
                for path, calls in ((backup, (self.module.rollback,)), (journal, (self.module.rollback, self.module.recover))):
                    path.write_bytes(written)
                    for call in calls:
                        with self.subTest(name=name, damage=damage, path=path.name, call=call.__name__):
                            with self.assertRaisesRegex(ValueError, path.name.replace('.', r'\.') + ' .* damaged'):
                                call(self.vault, self.state)
                            self.assertEqual(snapshot(self.vault), before)
                            self.assertTrue(path.read_bytes() == written)  # no diff of megabytes on failure
                os.replace(journal, self.base / 'journal.old')
        backup.write_bytes(whole)
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertIn('# Kurallarım', agents.read_text(encoding='utf-8'))

    # fuzz-update-rollback F2 ------------------------------------------------------------------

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

    # w2-update-migration F1 -------------------------------------------------------------------

    def test_recover_finishes_a_cutover_whose_receipt_was_written_before_the_kill(self):
        self.use('new')
        killed = self.killed_install()
        self.assertEqual(killed.returncode, 137, killed.stderr.decode('utf-8', errors='replace'))
        self.assertTrue((self.state / 'update-journal.json').exists())
        receipt = json.loads((self.state / 'v2-migration.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['status'], 'succeeded')
        self.assertEqual(receipt['cutover_at'], self.journal()['migration_plan']['cutover_at'])
        marker = (self.state / 'v2-migration.json').read_bytes()
        # The user goes on writing before anyone retries.
        self.note.write_text('# Proje\nEdited after the interrupted install.\n', encoding='utf-8')
        result = run_python(self.vault / 'beyin.py', ['--json', 'recover'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'recovered')
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual((self.state / 'v2-migration.json').read_bytes(), marker)
        self.assertEqual(self.note.read_text(encoding='utf-8'), '# Proje\nEdited after the interrupted install.\n')
        last = json.loads((self.state / 'last-update.json').read_text(encoding='utf-8'))
        self.assertEqual(base64.b64decode(last['migration_result']), marker)
        # And the installer rerun, the other documented exit, now has nothing left to resume.
        self.installed()

    def test_installer_rerun_finishes_a_cutover_whose_receipt_was_written_before_the_kill(self):
        self.use('new')
        killed = self.killed_install()
        self.assertEqual(killed.returncode, 137, killed.stderr.decode('utf-8', errors='replace'))
        self.note.write_text('# Proje\nEdited after the interrupted install.\n', encoding='utf-8')
        rerun = self.install()
        self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
        self.assertTrue(json.loads(rerun.stdout).get('install_resumed'))
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_installer_rerun_finishes_a_stopped_rollback_of_the_first_install(self):
        journal, hooks = self.state / 'update-journal.json', self.vault / '.codex/hooks.json'
        def crash(phase, index=None):
            if phase == 'after_replace' and not (self.vault / 'beyin.py').exists():
                raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash), self.assertRaises(OSError):
            self.module.rollback(self.vault, self.state)
        self.assertTrue(journal.exists())
        own = json.dumps({'benim': 1})  # edited before anyone retries, and no beyin.py left to run rollback with
        hooks.parent.mkdir(exist_ok=True)
        hooks.write_text(own, encoding='utf-8')
        rerun = self.install()
        self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
        self.assertFalse(journal.exists())
        self.assertEqual(hooks.read_text(encoding='utf-8'), own)
        self.installed()
        self.assertEqual(json.loads(hooks.read_text(encoding='utf-8'))['benim'], 1)

    def test_update_goes_on_after_a_rollback_that_stopped_with_the_older_helpers_back(self):
        self.installed()
        self.module.update(self.vault, self.state, self.package)
        with patch.object(self.module, 'transaction_hook', side_effect=OSError('Synthetic interruption')), \
                self.assertRaises(OSError):
            self.module.rollback(self.vault, self.state)
        # 3.36.0 and older have no installed_vault in beyin_v3_managed.py.
        with patch.object(self.module, '_managed_helpers', return_value=object()):
            result = self.module.update(self.vault, self.state, self.package)
        self.assertEqual((result['status'], result.get('from_version')), ('updated', '3.0.0'))
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual(self.version(), '3.0.1')

    def crash_after_cutover_receipt(self):
        """An update that cuts over again (its receipt was removed) and stops right after
        writing the new receipt, before the journal records it."""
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
                self.module.update(self.vault, self.state, self.package)
        self.assertNotIn('migration_result', self.journal())
        self.assertEqual(json.loads((self.state / 'v2-migration.json').read_text(encoding='utf-8'))['cutover_at'],
                         self.journal()['migration_plan']['cutover_at'])

    def test_update_journal_with_its_own_cutover_receipt_recovers_after_a_note_edit(self):
        self.crash_after_cutover_receipt()
        self.note.write_text('# Proje\nEdited after the interruption.\n', encoding='utf-8')
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')

    def test_rollback_of_that_journal_removes_the_receipt_it_wrote(self):
        self.crash_after_cutover_receipt()
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')
        # Rolled back to before the cutover: a receipt left behind would let the next install
        # skip its own cutover receipt and legacy state copy.
        self.assertFalse((self.state / 'v2-migration.json').exists())

    # w2-update-migration F3 -------------------------------------------------------------------

    def test_cancelling_an_interrupted_update_keeps_the_previous_update_backup(self):
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
        backup = (self.state / 'last-update.json').read_bytes()
        later = rewrite_zip(self.package, self.base / 'release-3.0.2.zip', release('3.0.2', 'later'))
        self.interrupted(later, lambda index, name: index == 0)
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.1'))
        self.assertEqual((self.state / 'last-update.json').read_bytes(), backup)
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertFalse((self.state / 'last-update.json').exists())

    def test_cancelling_an_update_that_already_wrote_its_backup_consumes_that_backup(self):
        self.module.update(self.vault, self.state, self.package)
        later = rewrite_zip(self.package, self.base / 'release-3.0.2.zip', release('3.0.2', 'later'))
        real = os.unlink
        def unlink(path, *args, **kwargs):
            if Path(path).name == 'update-journal.json':
                raise OSError('Synthetic interruption before the journal is removed')
            return real(path, *args, **kwargs)
        with patch.object(os, 'unlink', unlink):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, later)
        self.assertEqual(json.loads((self.state / 'last-update.json').read_text())['to_version'], '3.0.2')
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.1'))
        # That backup described the very update just cancelled; nothing older is left to restore.
        self.assertFalse((self.state / 'last-update.json').exists())

    # w2-update-migration F2 -------------------------------------------------------------------

    def scripts_ops(self):
        return [operation['name'] for operation in self.journal()['operations']
                if operation['name'].startswith('.claude/scripts/beyin_v3_') and operation['name'].endswith('.py')]

    def test_rollback_cancels_a_pending_update_whose_targets_changed_since(self):
        core = self.vault / '.claude/scripts/beyin_v3.py'
        original = core.read_bytes()
        seen = []
        def stop(index, name):
            if name.startswith('.claude/scripts/beyin_v3_') and name.endswith('.py'):
                seen.append(name)
            return len(seen) == 2
        self.interrupted(self.package, stop)
        pending = (self.state / 'update-journal.json').read_bytes()
        written = seen[-1]
        later = next(name for name in self.scripts_ops()[self.scripts_ops().index(written) + 1:]
                     if name != '.claude/scripts/beyin_v3.py')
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
        self.assertFalse((self.state / 'update-journal.json').exists())
        # The journal holds the only copy of the bytes it recorded: kept, never deleted.
        self.assertEqual((self.state / result['abandoned_journal']).read_bytes(), pending)
        # Checked against the local package: a bare `update --check` asks GitHub for the latest release,
        # and a test must not depend on that answer (a rate-limited runner gets an error, not a status).
        check = run_python(self.vault / 'beyin.py', ['--json', 'update', '--check', '--package', str(self.package)],
                           self.vault, self.env)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertEqual(json.loads(check.stdout).get('status'), 'available')  # not 'recovery_required'
        # What is left is the documented reinstall conflict on those files, not a wedged journal.
        with self.assertRaisesRegex(ValueError, 'Reinstall conflict'):
            self.module.update(self.vault, self.state, self.package)
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_rollback_finishes_a_pending_rollback_whose_target_changed_since(self):
        self.module.update(self.vault, self.state, self.package)
        core = self.vault / '.claude/scripts/beyin_v3.py'
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic rollback interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.rollback(self.vault, self.state)
        self.assertEqual(self.journal()['direction'], 'rollback')
        target = self.scripts_ops()[-1]
        path = self.vault / target
        path.write_bytes(path.read_bytes() + b'\n# third version\n')
        changed = path.read_bytes()
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertEqual(result['kept_conflicts'], [target])
        self.assertEqual(path.read_bytes(), changed)
        self.assertNotIn(b'Synthetic offline release change', core.read_bytes())
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_rollback_finishes_a_pending_rollback_whose_target_only_got_crlf_line_endings(self):
        self.module.update(self.vault, self.state, self.package)
        core = self.vault / '.claude/scripts/beyin_v3.py'
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic rollback interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.rollback(self.vault, self.state)
        self.assertEqual(self.journal()['direction'], 'rollback')
        target = self.scripts_ops()[-1]
        restore = base64.b64decode(next(item['new'] for item in self.journal()['operations']
                                        if item['name'] == target))
        path = self.vault / target
        # git core.autocrlf or an editor on a synced device: line endings only, which is no edit.
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        # A second stop before writing must leave a journal that accepts the actual CRLF bytes.
        with patch.object(self.module, '_apply', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.module.rollback(self.vault, self.state)
        saved = next(item for item in self.journal()['operations'] if item['name'] == target)
        self.assertEqual(base64.b64decode(saved['old']), path.read_bytes())
        result = run_python(self.vault / 'beyin.py', ['--json', 'rollback'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = json.loads(result.stdout)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertNotIn('kept_conflicts', result)
        self.assertNotIn('abandoned_journal', result)
        self.assertEqual(path.read_bytes(), restore)
        self.assertNotIn(b'Synthetic offline release change', core.read_bytes())
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual(list(self.state.glob('update-journal.abandoned-*')), [])
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'noop')

    def test_rollback_of_a_finished_update_still_refuses_a_changed_file(self):
        self.module.update(self.vault, self.state, self.package)
        path = self.vault / '.claude/scripts/beyin_v3_hook.py'
        path.write_bytes(path.read_bytes() + b'\n# user edit\n')
        before = snapshot(self.vault)
        with self.assertRaisesRegex(ValueError, 'rollback conflict: changed managed file'):
            self.module.rollback(self.vault, self.state)
        self.assertEqual(snapshot(self.vault), before)
        self.assertTrue((self.state / 'last-update.json').exists())

    def test_rollback_keeps_the_hooks_of_the_user_when_the_update_rewrote_the_beyin_commands(self):
        def new_command(files):
            name = 'template/.claude/scripts/beyin_v3_managed.py'
            changed = files[name]
            for old, new in ((b'" ; exit 0"', b'" ; exit 0 "'), (b'"; exit $LASTEXITCODE"', b'"; exit $LASTEXITCODE "')):
                self.assertIn(old, changed)
                changed = changed.replace(old, new)
            files[name] = changed
            manifest = json.loads(files['manifest.json'])
            if name in manifest['files']:
                manifest['files'][name] = hashlib.sha256(changed).hexdigest()
            files['manifest.json'] = json.dumps(manifest).encode()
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


if __name__ == '__main__':
    unittest.main()
