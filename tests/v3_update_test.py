"""Offline package updates, rollback and recovery."""
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from unittest.mock import patch
import zipfile
from concurrent.futures import ThreadPoolExecutor

from v3_in_process import install_here, run_here
from v3_package_helpers import (ROOT, build_package, changed_runtime_release, clean_environ, isolated_env, rewrite_zip,
                                 run_installer, run_python, snapshot)

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_updater():
    return load(MODULE, 'beyin_v3_update_test_subject')


def release_file(name, data):
    def change(files):
        files[name] = data
        manifest = json.loads(files['manifest.json'])
        manifest['files'][name] = hashlib.sha256(data).hexdigest()
        files['manifest.json'] = json.dumps(manifest).encode()
    return change


def writable(path):
    """The owner's write bit; os.access answers True to root whatever the mode says."""
    return bool(os.stat(path).st_mode & stat.S_IWRITE)


_STAGES = None
_PROVEN = {}
_PROVING = threading.Lock()


def prove_releases_once(module):
    """Probe each distinct release once. Failed probes never populate the cache."""
    preflight, install_from, guard = module._preflight, module._release_install, module._migration_guard
    proven = {}  # the folder this update would have unpacked into: the one that passed

    def preflight_once(stage, files):
        global _STAGES
        # after-update.json is text for the user: validate_package read it before, no probe or installer does.
        key = frozenset((name, module.digest(data)) for name, data in files.items() if name != 'after-update.json')
        with _PROVING:
            if key not in _PROVEN:
                if _STAGES is None:
                    _STAGES = tempfile.TemporaryDirectory(prefix='v3-update-stages-')
                kept = Path(tempfile.mkdtemp(dir=_STAGES.name)) / stage.name
                preflight(kept, files)
                _PROVEN[key] = kept
            proven[stage] = _PROVEN[key]

    def migration_guard(vault, state, directory, *original):
        for stage, kept in list(proven.items()):
            if directory.is_relative_to(stage):
                directory = kept / directory.relative_to(stage)
        return guard(vault, state, directory, *original)

    module._preflight = preflight_once
    module._release_install = lambda stage, *args, **options: install_from(proven[stage], *args, **options)
    module._migration_guard = migration_guard


class PreparedFolder:
    """Reset changed files, modes and times between tests without recopying the installation."""
    def __init__(self, root):
        self.root = str(root)
        self.saved = self.scan()

    def scan(self):
        found, folders = {}, [self.root]
        while folders:
            with os.scandir(folders.pop()) as entries:
                for path in [entry.path for entry in entries]:
                    info = os.lstat(path)
                    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0):  # or a Windows junction
                        kind, content = 'link', os.readlink(path)
                    elif stat.S_ISDIR(info.st_mode):
                        kind, content = 'folder', None
                        folders.append(path)
                    else:
                        kind, content = 'file', Path(path).read_bytes()
                    found[path] = kind, content, stat.S_IMODE(info.st_mode), info.st_mtime_ns
        return found

    def restore(self):
        now = self.scan()
        for path in sorted(now, reverse=True):  # what is in a folder before the folder
            kind = now[path][0]
            if path in self.saved and (kind == self.saved[path][0] != 'link' or now[path][:2] == self.saved[path][:2]):
                continue
            if kind == 'folder' or kind == 'link' and os.name == 'nt' and os.path.isdir(path):
                os.rmdir(path)
            else:
                if kind == 'file':
                    os.chmod(path, 0o600)  # Windows deletes no read-only file
                os.unlink(path)
            del now[path]
        for path, (kind, content, mode, _) in sorted(self.saved.items()):
            if path in now and now[path][1] == content:
                continue
            if kind == 'folder':
                os.mkdir(path, mode)
            elif kind == 'link':
                os.symlink(content, path)
            else:
                if path in now:
                    os.chmod(path, 0o600)
                Path(path).write_bytes(content)
        for path in sorted(self.saved, reverse=True):  # a folder's time after its content
            kind, _, mode, changed = self.saved[path]
            if kind != 'link':
                if os.lstat(path).st_mtime_ns != changed:
                    os.utime(path, ns=(changed, changed))
                if stat.S_IMODE(os.lstat(path).st_mode) != mode:  # last: it may lock the file
                    os.chmod(path, mode)


class InstalledUpdate(unittest.TestCase):
    changed = True
    cutover_note = False

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-update-test-')
        cls.addClassCleanup(tmp.cleanup)
        base = cls.base = Path(tmp.name)
        vault = base / 'Synthetic Vault Ölçüm'
        vault.mkdir()
        if cls.cutover_note:
            (vault / 'notes').mkdir()
            (vault / 'notes/Proje.md').write_bytes(b'# Proje\nSynthetic note recorded by the cutover.\n')
        result = run_installer(vault, base / 'runtime', isolated_env(base / 'home'), '--version', '3.0.0')
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', errors='replace'))
        if cls.changed:
            if not cls.cutover_note:
                (vault / 'user-note.md').write_text('Synthetic original user note.\n')
            (base / 'release.zip').write_bytes(changed_runtime_release())
        else:
            build_package(base / 'release.zip', '3.0.1', isolated_env(base / 'home'))
        cls.prepared, cls.with_index = PreparedFolder(base), {}

    def setUp(self):
        self.prepared.restore()
        self.enterContext(patch.object(sys, 'path', [str(MODULE.parent), *sys.path]))
        self.module = load_updater()
        prove_releases_once(self.module)
        self.vault = self.base / 'Synthetic Vault Ölçüm'
        self.state = self.base / 'runtime'
        self.env = isolated_env(self.base / 'home')
        self.note = self.vault / ('notes/Proje.md' if self.cutover_note else 'user-note.md')
        self.package = self.base / 'release.zip'
        self.journal_path = self.state / 'update-journal.json'
        self.core = self.vault / '.claude/scripts/beyin_v3.py'
        self.backup = self.state / 'last-update.json'
        self.assertEqual(self.version(), '3.0.0')

    def install(self, vault, state):
        """A real installation of 3.0.0 for the tests that need another vault."""
        return install_here(vault, state, self.env, '--version', '3.0.0', repeated=False)

    def version(self):
        return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

    def update(self, package=None, **options):
        return self.module.update(self.vault, self.state, package or self.package, **options)

    def rollback(self):
        return self.module.rollback(self.vault, self.state)

    def recover(self):
        return self.module.recover(self.vault, self.state)

    def interrupt(self, action, after=0):
        def stop(phase, index=None):
            if phase == 'after_replace' and index == after:
                raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', stop), self.assertRaisesRegex(OSError, 'Synthetic'):
            action()

    def cli(self, *args, runner=run_python):
        result = runner(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


class OfflineUpdateTest(InstalledUpdate):
    def snapshot(self):
        return snapshot(self.vault), snapshot(self.state)

    def reinstall(self, *options):
        package = self.base / 'extracted'
        if not package.exists():
            with zipfile.ZipFile(self.package) as archive:
                archive.extractall(package)
        result = run_here(package / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state, *options],
                          package, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        backup = json.loads(self.backup.read_bytes())
        self.assertEqual((backup['from_version'], backup['to_version']), ('3.0.0', '3.0.1'))
        return json.loads(result.stdout)

    def test_current_version_with_bom(self):
        stamp = self.vault / '.beyin-version'
        for ending in ('\n', '\r\n'):
            stamp.write_bytes(('3.34.0' + ending).encode('utf-8-sig'))
            self.assertEqual(self.module.current_version(self.vault), '3.34.0')
        stamp.write_bytes('invalid'.encode('utf-8-sig'))
        with self.assertRaisesRegex(ValueError, r'\.beyin-version is damaged'):
            self.module.current_version(self.vault)

    def test_extracted_reinstall_keeps_previous_release_rollback(self):
        original = self.core.read_bytes()
        self.assertEqual(self.update()['status'], 'updated')
        self.assertEqual(self.version(), '3.0.1')
        files = snapshot(self.vault)
        self.assertEqual(self.update()['status'], 'noop')
        self.assertEqual(snapshot(self.vault), files)
        self.assertNotEqual(self.core.read_bytes(), original)
        self.backup.write_bytes(b'\xef\xbb\xbf' + self.backup.read_bytes())  # Windows editor
        before = self.snapshot()
        plan = self.reinstall('--plan')
        self.assertEqual(before, self.snapshot())
        self.reinstall()
        self.reinstall('--exclude-component', 'launchers')
        self.assertEqual(plan['preserved_rollback_version'], '3.0.0')
        new = self.vault / 'after-update.md'
        new.write_bytes(b'New note')
        self.note.write_bytes(b'Updated note')
        self.interrupt(self.rollback)
        self.assertEqual(json.loads(self.journal_path.read_bytes())['direction'], 'rollback')
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(self.core.read_bytes(), original)
        self.assertEqual((new.read_bytes(), self.note.read_bytes()), (b'New note', b'Updated note'))
        self.assertFalse(self.journal_path.exists())
        self.assertFalse(self.backup.exists())

    def test_deleted_files_put_back_by_the_installer_keep_the_way_back(self):
        config = self.vault / '.codex/config.toml'
        config.write_bytes(b'model = "m"\n' + config.read_bytes())

        def files():  # without the compiled modules that the helper adds to a first installation
            return {name: value for name, value in snapshot(self.vault).items() if '__pycache__' not in name}
        before = files()
        for case, updated, lost in (('stamp and a shared file after the update', True, ('.beyin-version', '.codex/config.toml')),
                                    ('stamp before it', False, ('.beyin-version',)),
                                    ('runtime folder and stamp before it', False, ('.beyin-version', '.claude'))):
            with self.subTest(case=case):
                if updated:
                    self.update()
                for name in lost:
                    path = self.vault / name
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
                self.assertIn('.beyin-version', self.reinstall()['restored_deleted'])
                self.assertEqual(self.version(), '3.0.1')
                self.assertEqual(self.rollback(), {'status': 'rolled_back', 'version': '3.0.0'})
                self.assertEqual(files(), before)

    def test_check_plan_and_rejected_runtime_edit_are_read_only(self):
        name = '.claude/scripts/beyin_v3.py'
        before = self.snapshot()
        self.assertEqual(self.update(check=True)['status'], 'available')
        self.assertEqual(before, self.snapshot())
        report = self.cli('update', '--plan', '--package', self.package, runner=run_here)
        self.assertEqual((report['status'], report['files'][name], report['trust_review_files']), ('plan', 'updated', []))
        self.assertEqual(before, self.snapshot())
        target = self.vault / name
        target.write_bytes(target.read_bytes() + b'# local edit\n')
        before = self.snapshot()
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, 'Reinstall conflict'):
                self.update(preview=preview)
            self.assertEqual(before, self.snapshot())

    def test_plan_and_apply_refuse_all_conflicts_together(self):
        paths = [f'{root}/skills/{skill}/SKILL.md' for root in ('.agents', '.claude', '.kiro')
                 for skill in ('beyin-doktor', 'beyin-guncelle')]
        for name in paths:
            target = self.vault / name
            target.write_bytes(target.read_bytes() + b'local paragraph\n')
        deleted = '.claude/scripts/beyin_v3.py'
        (self.vault / deleted).unlink()
        before = self.snapshot()
        same = rewrite_zip(self.package, self.base / 'same.zip', lambda files: files.update(
            {'manifest.json': json.dumps(json.loads(files['manifest.json']) | {'version': self.version()}).encode()}))
        self.assertEqual(self.update(same, preview=True)['status'], 'noop')
        self.assertEqual(before, self.snapshot())
        manifest = self.state / 'v3-install.json'
        data = json.loads(manifest.read_bytes())
        unmanaged = '.claude/scripts/beyin_v3_triage.py'
        del data['files'][unmanaged]
        manifest.write_text(json.dumps(data), encoding='utf-8')
        (self.vault / unmanaged).write_bytes(b'# user-owned file\n')

        before = self.snapshot()
        for flags in (['--plan'], []):
            with self.subTest(flags=flags):
                result = run_here(self.vault / 'beyin.py', ['--json', 'update', *flags, '--package', self.package],
                                    self.vault, self.env)
                self.assertNotEqual(result.returncode, 0)
                error = json.loads(result.stderr)
                self.assertEqual(error['error'], 'ValueError')
                for name in paths:
                    self.assertIn(name + ' (content differs)', error['message'])
                self.assertIn(deleted + ' (deleted)', error['message'])
                self.assertIn('Unmanaged file conflict ' + unmanaged, error['message'])
                self.assertEqual(before, self.snapshot())

    def test_router_edit_during_or_after_planning_is_the_only_change(self):
        target = self.vault / 'AGENTS.md'
        plan, read = self.module._installation_plan, Path.open

        def after(*args, **kw):
            result = plan(*args, **kw)
            target.write_bytes(appended)
            return result

        def during(path, *args, **kw):
            # Between rendering AGENTS and checking all the planned files.
            nonlocal edited
            if not edited and path == self.vault.resolve() / 'CLAUDE.md':
                edited = True
                target.write_bytes(appended)
            return read(path, *args, **kw)

        for when, change in [('during', patch.object(Path, 'open', during)),
                             ('after', patch.object(self.module, '_installation_plan', after))]:
            with self.subTest(when=when), patch.dict(os.environ, self.env, clear=True):
                appended = target.read_bytes() + f'\r\n# Saved {when} planning.\r\n'.encode()
                edited = False
                expected, state = self.snapshot()
                expected['AGENTS.md'] = hashlib.sha256(appended).hexdigest()
                with change, self.assertRaisesRegex(ValueError, rf'changed {when} planning AGENTS\.md'):
                    self.update()
                self.assertEqual(target.read_bytes(), appended)
                self.assertEqual(self.snapshot(), (expected, state))
                self.assertFalse(self.journal_path.exists())

    def test_a_hanging_release_is_stopped_before_anything_is_installed(self):
        hang = release_file('scripts/beyin_v3.py', b'import time\ntime.sleep(300)\n')
        rewrite_zip(self.package, self.package, hang)
        before = self.snapshot()
        started = time.monotonic()
        with patch.object(self.module, 'PREFLIGHT_TIMEOUT', 0.5), \
                self.assertRaises(subprocess.TimeoutExpired) as stopped:
            self.update()
        self.assertEqual(stopped.exception.timeout, 0.5)
        self.assertLess(time.monotonic() - started, 240)
        self.assertEqual(self.snapshot(), before)

    def test_update_checks_the_resolved_version_stamp_and_keeps_the_link(self):
        vault, state = self.base / 'Linked Vault', self.base / 'linked-state'
        vault.mkdir()
        stamp = vault / '.beyin-version'
        try:
            stamp.symlink_to('stamp.txt')
        except (OSError, NotImplementedError):
            self.skipTest('file symlinks unavailable on this runner')
        result = self.install(vault, state)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(stamp.is_symlink())
        with patch.dict(os.environ, self.env, clear=True):
            with patch.object(self.module, '_runtime_health', side_effect=OSError('before stamp')):
                with self.assertRaisesRegex(OSError, 'before stamp'):
                    self.module.update(vault, state, self.package)
            self.assertTrue(stamp.is_symlink())
            self.assertEqual(stamp.read_bytes(), b'3.0.0\n')
            other = vault / 'other.txt'
            other.write_bytes(stamp.read_bytes())
            stamp.unlink()
            stamp.symlink_to(other.name)
            with self.assertRaisesRegex(ValueError, 'version stamp target changed'):
                self.module.recover(vault, state)
            self.assertEqual(other.read_bytes(), b'3.0.0\n')
            stamp.unlink()
            stamp.symlink_to('stamp.txt')
            self.assertEqual(self.module.recover(vault, state)['status'], 'recovered')
            self.assertTrue(stamp.is_symlink())
            self.assertEqual(stamp.read_bytes(), b'3.0.1\n')
            self.assertEqual(self.module.rollback(vault, state)['status'], 'rolled_back')
            self.assertTrue(stamp.is_symlink())
            self.assertEqual(stamp.read_bytes(), b'3.0.0\n')


    def test_a_package_of_the_installed_version_is_not_tried_out(self):
        same = rewrite_zip(self.package, self.base / 'same.zip', lambda files: files.update(
            {'manifest.json': json.dumps(json.loads(files['manifest.json']) | {'version': self.version()}).encode()}))
        with patch.object(self.module, '_preflight', side_effect=AssertionError('tried out')):
            self.assertEqual(self.update(same)['status'], 'noop')
            for options in ({'check': True}, {'restore_changed': True}):
                with self.assertRaisesRegex(AssertionError, 'tried out'):
                    self.update(same, **options)

    def update_that_brought_the_index(self, knows=False):
        """An installed update and its passage index; knows: the release before it had one too.
        The update runs for the first caller; the next ones get the whole folder as it left it."""
        state = self.state.resolve()  # as the updater names it: macOS and Windows hand out linked and short temp paths
        index = [state / ('search.sqlite3' + end) for end in ('', '-journal', '-wal', '-shm')]
        if knows in self.with_index:
            self.with_index[knows].restore()
            return index
        self.prepared.restore()
        self.update()
        journal = json.loads(self.backup.read_bytes())
        for operation in journal['operations']:
            if operation['name'].endswith('/beyin_v3_search.py') and not knows:
                operation['old'] = None
        self.backup.write_bytes(json.dumps(journal).encode())
        for path in index:
            path.write_bytes(b'words of notes')
        self.with_index[knows] = PreparedFolder(self.base)
        return index

    def test_rollback_takes_the_passage_index_along(self):
        # An older release never drops a deleted or private note's words from a file it does not know.
        index = self.update_that_brought_the_index()
        self.assertEqual(self.update()['status'], 'noop')
        self.assertEqual([path.exists() for path in index], [True] * 4)
        self.assertEqual(self.rollback(), {'status': 'rolled_back', 'version': '3.0.0'})
        self.assertEqual([path.exists() for path in index], [False] * 4)

    @unittest.skipIf(os.name == 'nt', 'needs POSIX directory symlinks')
    def test_rollback_finds_the_index_when_the_scripts_folder_leads_elsewhere(self):
        """The installer records each file under the folder a Windows junction leads to; it refuses a symlink there."""
        index = self.update_that_brought_the_index()
        scripts = self.core.parent
        scripts.rename(self.vault / '.runtime')
        scripts.symlink_to('../.runtime', target_is_directory=True)
        journal = json.loads(self.backup.read_bytes())
        for operation in journal['operations']:
            operation['name'] = operation['name'].replace('.claude/scripts/', '.runtime/')
        self.backup.write_bytes(json.dumps(journal).encode())
        there = []
        with patch.object(self.module, 'transaction_hook', lambda event, at: there.append(
                (self.vault / '.runtime/beyin_v3_search.py').exists())):
            self.assertEqual(self.rollback(), {'status': 'rolled_back', 'version': '3.0.0'})
        self.assertEqual([path.exists() for path in index], [False] * 4)
        self.assertFalse(there[0])  # the module that writes it went first

    def test_a_rollback_that_stops_anywhere_leaves_no_index_behind(self):
        """The updater that comes back knows nothing of the index, and it is the one that finishes the rollback."""
        store, updater = (self.vault / f'.claude/scripts/beyin_v3_{name}.py' for name in ('search', 'update'))

        class Stopped(BaseException):
            pass
        waiting, first, last = 'waiting for a held file', 'first file', 'last file'
        for moment in (waiting, first, updater.name, last):
            index = self.update_that_brought_the_index()
            new, journal, names = updater.read_bytes(), self.state / 'update-journal.json', []

            def stop(event, at):
                if not names:  # megabytes, and the same list at every file
                    names.extend(item['name'] for item in json.loads(journal.read_text(encoding='utf-8'))['operations'])
                if moment in (first if at == 0 else None, last if at == len(names) - 2 else None, Path(names[at]).name):
                    raise Stopped
            held = patch.object(self.module, '_remove_search_index', side_effect=Stopped) if moment == waiting else \
                patch.object(self.module, 'transaction_hook', stop)
            with self.subTest(moment):
                with held, self.assertRaises(Stopped):
                    self.rollback()
                if store.exists():  # a prompt before the recovery builds an index: its updater must still be here
                    self.assertEqual(updater.read_bytes(), new)
                else:
                    self.assertEqual([path.exists() for path in index], [False] * 4)
                self.recover()
                self.assertEqual((self.version(), [path.exists() for path in index]), ('3.0.0', [False] * 4))

    def test_rollback_leaves_the_index_to_a_release_that_has_one(self):
        index = self.update_that_brought_the_index(knows=True)
        self.assertEqual(self.rollback(), {'status': 'rolled_back', 'version': '3.0.0'})
        self.assertEqual([path.read_bytes() for path in index], [b'words of notes'] * 4)

    def test_rollback_waits_for_an_index_in_use_empties_it_or_says_so(self):
        # Windows deletes no file that another process has open.
        real, truncate = os.unlink, os.truncate
        for refusals, emptied in ((2, True), (10 ** 6, True), (10 ** 6, False)):
            with self.subTest(refusals=refusals, emptied=emptied):
                index = self.update_that_brought_the_index()
                tries = []

                def unlink(path, *args, **kwargs):
                    if Path(path) in index and len(tries) < refusals:
                        tries.append(path)
                        raise PermissionError(13, 'in use')
                    return real(path, *args, **kwargs)

                def empty(path, size):
                    if not emptied:
                        raise PermissionError(13, 'in use')
                    truncate(path, size)
                with patch.object(os, 'unlink', unlink), patch.object(self.module.os, 'truncate', empty), \
                        patch.object(self.module, 'INDEX_WAIT', 0.3 if refusals > 2 else 30):
                    result = self.rollback()
                self.assertEqual((result['status'], self.version()), ('rolled_back', '3.0.0'))
                self.assertEqual(result.get('search_index_left'), None if emptied else [str(path) for path in index])
                self.assertEqual([path.stat().st_size if path.exists() else 'gone' for path in index],
                                 ['gone' if refusals == 2 else 0 if emptied else 14] * 4)
                note = self.state / self.module.INDEX_LEFT  # stays when the message of the command is gone
                self.assertEqual(note.exists(), not emptied)
                if not emptied:
                    self.assertIn(str(index[0]), note.read_text(encoding='utf-8'))
                self.assertFalse(self.journal_path.exists())

    def test_a_rollback_names_the_index_it_could_not_take_along(self):
        entry = load(ROOT / 'scripts/beyin_entry.py', 'beyin_entry_rollback_message')
        for status in ('rolled_back', 'recovered'):
            quiet = entry.human_result({'status': status, 'version': '3.33.0'}, 'rollback', '3.34.0')
            self.assertNotIn('Arama dizini', quiet)
            told = entry.human_result({'status': status, 'version': '3.33.0', 'search_index_left': ['/durum/search.sqlite3']},
                                      'rollback', '3.34.0')
            self.assertIn('Arama dizini silinemedi', told)
            self.assertIn('/durum/search.sqlite3', told)

    def orphaned_flush(self, name, age=7200):
        """The record a stock V2 flush leaves when it dies mid-summary, beside its free lock."""
        legacy = self.vault / '.claude/scripts/.state'
        legacy.mkdir(parents=True, exist_ok=True)
        sentinel = legacy / (name + '.json')
        sentinel.write_bytes(json.dumps({'session_id': name, 'ts': int(time.time()) - age, 'status': 'inflight'}).encode('utf-8'))
        (legacy / (name + '.lock')).write_bytes(b'')
        return sentinel

    def test_recent_legacy_writers_block_updates(self):
        for create in (lambda: self.orphaned_flush('flush-example', age=30), lambda: self.lock_directory('a', days=0)):
            path = create()
            before = snapshot(self.vault)
            with self.subTest(path=path), self.assertRaises(RuntimeError) as caught:
                self.update()
            self.assertIn(path.name, str(caught.exception))
            self.assertIn('remove that empty directory' if path.is_dir() else '60 minutes old', str(caught.exception))
            self.assertTrue(path.exists())
            self.assertEqual(snapshot(self.vault), before)
            self.assertFalse(self.journal_path.exists())
            path.rmdir() if path.is_dir() else path.unlink()

    def test_update_does_not_repeat_sentinels_the_cutover_receipt_lists(self):
        self.vault = self.base / 'Synthetic Vault Devir'
        self.vault.mkdir()
        self.state = self.base / 'runtime-devir'
        self.orphaned_flush('flush-before')
        before = self.lock_directory('a', days=9)
        installed = self.install(self.vault, self.state)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        recorded = ['.claude/scripts/.state/flush-before.json']
        self.assertEqual(json.loads(installed.stdout)['orphaned_legacy_state'], recorded)
        receipt = (self.state / 'v2-migration.json').read_bytes()
        self.assertEqual(json.loads(receipt)['orphaned_legacy_state'], recorded)
        self.assertEqual(json.loads(installed.stdout)['stale_legacy_locks'], [before.relative_to(self.vault).as_posix()])
        orphan = self.orphaned_flush('flush-later')
        other = self.orphaned_flush('flush-next')
        left = orphan.read_bytes()
        later = self.lock_directory('b', days=9)
        report = self.update()
        self.assertEqual(report['status'], 'updated')
        entry = load(ROOT / 'scripts/beyin_entry.py', 'update_entry')
        message = entry.human_result(report, 'update')
        self.assertIn('2 V2 flush', message)
        self.assertIn('daily/ altına yazılmamış olabilir', message)
        self.assertIn('1 V2 kilit klasörü', message)
        self.assertEqual(report['orphaned_legacy_state'], [p.relative_to(self.vault).as_posix() for p in (orphan, other)])
        self.assertEqual(report['stale_legacy_locks'], [later.relative_to(self.vault).as_posix()])
        self.assertTrue(before.is_dir() and later.is_dir())
        self.assertEqual(orphan.read_bytes(), left)
        self.assertEqual((self.state / 'v2-migration.json').read_bytes(), receipt)
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        orphan.unlink()
        other.unlink()
        again = self.update()
        self.assertEqual(again['status'], 'updated')
        self.assertNotIn('orphaned_legacy_state', again)
        self.assertNotIn('flush', entry.human_result(again, 'update'))

    def lock_directory(self, key, days):
        """What a V2 prompt-counter hook killed between its mkdir and its rmdir leaves behind."""
        path = self.vault / '.claude/scripts/.state' / ('prompt_count.' + key * 64 + '.lock')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir()
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_update_lock_holds_no_empty_database(self):
        with self.module.locked(self.vault, self.state):
            pass
        self.assertFalse((self.state / 'memory.sqlite3').exists())

    def test_update_lock_holds_runtime_writer_lock_for_uri_special_state_paths(self):
        import sqlite3
        from contextlib import closing
        # '?' cannot appear in a Windows path; '#' and '%' still exercise the URI escaping there.
        names = ('state #1', '100%25 state') + (() if os.name == 'nt' else ('q?x state',))
        for name in names:
            state = self.base / name
            state.mkdir()
            database = state / 'memory.sqlite3'
            sqlite3.connect(database).close()
            with self.module.locked(self.vault, state), closing(sqlite3.connect(database, timeout=0)) as other:
                with self.assertRaises(sqlite3.OperationalError, msg=name):
                    other.execute('BEGIN IMMEDIATE')

    def test_rollback_does_not_write_a_codex_config_the_user_edited(self):
        config = self.vault / '.codex/config.toml'
        original = config.read_bytes().replace(b'\n', b'\r\n')
        for edit in (b'', b'\n[mcp_servers.demo]\ncommand = "x"\n'):
            with self.subTest(edited=bool(edit)):
                config.write_bytes(original)
                self.update()
                edited = config.read_bytes() + edit
                config.write_bytes(edited)
                config.chmod(0o600)
                before = config.stat()
                self.assertEqual(self.rollback()['status'], 'rolled_back')
                self.assertEqual(config.read_bytes(), edited if edit else original)
                if edit:
                    after = config.stat()
                    self.assertEqual((after.st_mode, after.st_mtime_ns), (before.st_mode, before.st_mtime_ns))

    def test_rollback_keeps_a_table_added_to_a_codex_config_the_update_changed(self):
        config = self.vault / '.codex/config.toml'
        # A switch in another table is not Codex's: the update adds [features], so there is something to undo.
        config.write_bytes(b'[demo]\nhooks = true\n')
        self.update()
        self.assertIn(b'[features]', config.read_bytes())
        config.write_bytes(config.read_bytes() + b'\n[mcp_servers.demo]\ncommand = "x"\n')
        self.assertEqual(self.rollback()['kept_user_text'], ['.codex/config.toml'])
        self.assertEqual(tomllib.loads(config.read_text(encoding='utf-8')),
                         {'demo': {'hooks': True}, 'mcp_servers': {'demo': {'command': 'x'}}})

    def test_rollback_preserves_settings_router_edits_and_file_times(self):
        config = self.vault / '.claude/settings.local.json'
        core = self.core
        agents, claude = self.vault / 'AGENTS.md', self.vault / 'CLAUDE.md'
        data = json.loads(config.read_bytes()) | {'custom_product_preference': 'Synthetic ölçüm preference'}
        config.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        for path in (config, core):
            os.utime(path, (1500000000, 1500000000))
        self.update()
        changed = json.loads(config.read_bytes())
        self.assertEqual(changed['custom_product_preference'], data['custom_product_preference'])
        changed['post_update_user_preference'] = 'kept'
        config.write_text(json.dumps(changed, ensure_ascii=False), encoding='utf-8')
        edited_mtime = config.stat().st_mtime
        self.assertGreater(edited_mtime, 1500000000)
        agents.write_bytes(b'# Kendi kural\xc4\xb1m\r\n\r\n' + agents.read_bytes().replace(b'\n', b'\r\n'))
        claude.write_bytes(claude.read_bytes() + b'\nKendi satirim.\n')
        expected = agents.read_bytes(), claude.read_bytes()
        edited = expected[0].replace(b'<!-- beyin-v3:end -->', b'Blok ici ek.\r\n<!-- beyin-v3:end -->')
        agents.write_bytes(edited)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, r'rollback conflict: changed managed file AGENTS\.md'):
            self.rollback()
        self.assertEqual(self.snapshot(), before)
        agents.write_bytes(expected[0])
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual((agents.read_bytes(), claude.read_bytes()), expected)
        self.assertEqual(json.loads(config.read_bytes()), data | {'post_update_user_preference': 'kept'})
        self.assertGreaterEqual(config.stat().st_mtime, edited_mtime)
        self.assertEqual(core.stat().st_mtime, 1500000000)

    def test_interrupted_apply_keeps_old_version_and_recovers_once(self):
        self.interrupt(self.update)
        self.assertEqual(self.version(), '3.0.0', 'Version stamp must be the last successful step')
        self.assertEqual(self.note.read_text(), 'Synthetic original user note.\n')
        for arguments in (['update', '--check'], ['update', '--check', '--metadata-only'], ['doctor']):
            status = self.cli(*arguments, runner=run_here)
            if arguments == ['doctor']:
                self.assertEqual(status['status'], 'needs_attention')
                status = status['updates']
            self.assertEqual(status, {'status': 'recovery_required', 'command': 'beyin.py recover'})
        lock = self.lock_directory('a', days=0)
        with self.assertRaisesRegex(RuntimeError, r'legacy writer lock directory in .*is less than 8 days old'):
            self.recover()
        self.assertEqual(self.version(), '3.0.0')
        self.assertTrue(self.journal_path.exists())
        lock.rmdir()
        # The cutover is complete. A new user edit must survive recovery.
        self.note.write_text('User edit after the interruption.\n')
        self.assertEqual(self.recover()['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(self.note.read_text(), 'User edit after the interruption.\n')
        self.assertFalse(self.journal_path.exists())
        before = snapshot(self.vault)
        self.recover()
        self.assertEqual(snapshot(self.vault), before)

    def test_a_new_module_lands_before_its_neighbours_and_leaves_after_them(self):
        # The installed release has no beyin_v3_files.py yet; the next one brings it and changes beyin_v3.py.
        scripts = self.vault / '.claude/scripts'
        (scripts / 'beyin_v3_files.py').unlink()
        record = self.state / 'v3-install.json'
        manifest = json.loads(record.read_text(encoding='utf-8'))
        del manifest['files']['.claude/scripts/beyin_v3_files.py']
        record.write_text(json.dumps(manifest), encoding='utf-8')
        old, steps = (scripts / 'beyin_v3.py').read_bytes(), []

        def look(phase, index=None):
            steps.append(((scripts / 'beyin_v3_files.py').exists(), (scripts / 'beyin_v3.py').read_bytes() != old))
        with patch.object(self.module, 'transaction_hook', side_effect=look):
            self.update()
            self.rollback()
        self.assertNotIn((False, True), set(steps))  # a kill there leaves the new neighbour without the module
        self.assertIn((True, True), set(steps))
        self.assertEqual(steps[-1], (False, False))

    def test_builder_manifest_contains_matching_allowlisted_file_hashes(self):
        with zipfile.ZipFile(self.package) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), len(set(names)))
            metadata = json.loads(archive.read('manifest.json'))
            self.assertEqual((metadata['schema'], metadata['version'], metadata['min_python']), (1, '3.0.1', '3.11'))
            self.assertEqual(metadata['migrations'], [])
            self.assertEqual(set(names), {'manifest.json'} | set(metadata['files']))
            for name, expected in metadata['files'].items():
                self.assertFalse(Path(name).is_absolute())
                self.assertNotIn('..', Path(name).parts)
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), expected)
            self.assertLessEqual({'scripts/install_v3.py', 'scripts/beyin_entry.py'}, set(names))

    def assert_rejected(self, change, reason=None, errors=ValueError):
        bad = rewrite_zip(self.package, self.base / 'bad.zip', change)
        before = snapshot(self.vault)
        with self.assertRaisesRegex(errors, reason) if reason else self.assertRaises(errors):
            self.module.update(self.vault, self.state, bad)
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(self.version(), '3.0.0')

    def test_bad_manifest_and_checksums_leave_vault_intact(self):
        for raw in (b'"justastring"', b'[]'):
            with self.subTest(manifest=raw):
                self.assert_rejected(lambda files: files.update({'manifest.json': raw}), 'unsupported package schema')

        def missing(files):
            metadata = json.loads(files['manifest.json'])
            metadata['files']['scripts/beyin_entry.py'] = None
            files['manifest.json'] = json.dumps(metadata).encode()

        def undeclared(files):
            files['template/.claude/scripts/beyin_v3.py'] += b'\n# Unlisted change to a working module.\n'
        for change in (missing, undeclared):
            self.assert_rejected(change, 'package checksum mismatch')

    def test_forbidden_paths_and_broken_runtime_with_valid_checksums(self):
        runtime = 'template/.claude/scripts/beyin_v3.py'
        for name, data in (('../escaped.txt', b'x'), ('/absolute.txt', b'x'), ('notes/user-note.md', b'x'),
                           (runtime, b'def broken(:\n    pass\n'), (runtime, b'raise RuntimeError("synthetic")\n')):
            with self.subTest(name=name, data=data):
                errors = (ValueError, SyntaxError, RuntimeError) if name == runtime else ValueError
                self.assert_rejected(release_file(name, data), errors=errors)
        self.assertFalse((self.base / 'escaped.txt').exists())

    def test_rollback_keeps_user_hook_edits(self):
        def group(command, **fields):
            return {'hooks': [dict(type='command', command=command, **fields)]}
        name = '.claude/settings.local.json'
        old = {'SessionStart': [group('old'), group('kept')]}
        new = {'SessionStart': old['SessionStart'] + [group('beyin-start')], 'Stop': [group('beyin-stop', timeout=5)]}
        # One operation is the whole update here, so only the merge of this file is under test.
        texts = [json.dumps({'hooks': hooks}).encode() for hooks in (old, new)]
        operation = dict(scope='vault', name=name, old=self.module.encode(texts[0]), new=self.module.encode(texts[1]))
        self.backup.write_text(json.dumps(
            dict(schema=1, vault=str(self.vault.resolve()), direction='update', operations=[operation])), encoding='utf-8')
        edited = {'SessionStart': [group('kept'), group('beyin-start'), group('new')],
                  'Stop': [group('beyin-stop', timeout=1), group('mine')]}
        (self.vault / name).write_text(json.dumps({'hooks': edited}), encoding='utf-8')
        self.rollback()
        self.assertEqual(json.loads((self.vault / name).read_bytes()),
                         {'hooks': {'SessionStart': [group('kept'), group('new')], 'Stop': [group('mine')]}})

    def test_rollback_reordered_user_hook_is_not_deleted_when_managed_hook_edited(self):
        def group(command, **fields):
            return {'hooks': [dict(type='command', command=command, **fields)]}
        name = '.claude/settings.local.json'
        old = {'SessionStart': [group('beyin-old'), group('my-tool')]}
        new = {'SessionStart': [group('my-tool'), group('beyin-new')]}
        texts = [json.dumps({'hooks': hooks}).encode() for hooks in (old, new)]
        operation = dict(scope='vault', name=name, old=self.module.encode(texts[0]), new=self.module.encode(texts[1]))
        self.backup.write_text(json.dumps(
            dict(schema=1, vault=str(self.vault.resolve()), direction='update', operations=[operation])), encoding='utf-8')
        # Case A: user removed beyin-new while keeping my-tool; rollback must keep my-tool and not resurrect beyin-old.
        (self.vault / name).write_text(json.dumps({'hooks': {'SessionStart': [group('my-tool')]}}), encoding='utf-8')
        self.rollback()
        self.assertEqual(json.loads((self.vault / name).read_bytes()),
                         {'hooks': {'SessionStart': [group('my-tool')]}})
        # Case B: user edited beyin-new -> beyin-custom while keeping my-tool; rollback must keep both.
        self.backup.write_text(json.dumps(
            dict(schema=1, vault=str(self.vault.resolve()), direction='update', operations=[operation])), encoding='utf-8')
        (self.vault / name).write_text(json.dumps(
            {'hooks': {'SessionStart': [group('my-tool'), group('beyin-custom')]}}), encoding='utf-8')
        self.rollback()
        self.assertEqual(json.loads((self.vault / name).read_bytes()),
                         {'hooks': {'SessionStart': [group('my-tool'), group('beyin-custom')]}})
        # Case C: user kept beyin-new and added extra-tool; rollback restores beyin-old and keeps both user hooks.
        self.backup.write_text(json.dumps(
            dict(schema=1, vault=str(self.vault.resolve()), direction='update', operations=[operation])), encoding='utf-8')
        (self.vault / name).write_text(json.dumps(
            {'hooks': {'SessionStart': [group('my-tool'), group('beyin-new'), group('extra-tool')]}}), encoding='utf-8')
        self.rollback()
        self.assertEqual(json.loads((self.vault / name).read_bytes()),
                         {'hooks': {'SessionStart': [group('beyin-old'), group('my-tool'), group('extra-tool')]}})

    def test_rollback_preserves_codex_user_hook_when_command_windows_was_rewritten(self):
        def group(command, windows=None):
            handler = {'type': 'command', 'command': command}
            if windows is not None:
                handler['commandWindows'] = windows
            return {'hooks': [handler]}
        name = '.codex/hooks.json'
        (self.vault / '.codex').mkdir(parents=True, exist_ok=True)
        old = {'SessionStart': [group('beyin-old', 'win-old'), group('my-tool')]}
        new = {'SessionStart': [group('my-tool'), group('beyin-new', 'win-new')]}
        texts = [json.dumps({'hooks': hooks}).encode() for hooks in (old, new)]
        operation = dict(scope='vault', name=name, old=self.module.encode(texts[0]), new=self.module.encode(texts[1]))
        # Case A: user removed beyin-new while keeping my-tool.
        self.backup.write_text(json.dumps(
            dict(schema=1, vault=str(self.vault.resolve()), direction='update', operations=[operation])), encoding='utf-8')
        (self.vault / name).write_text(json.dumps({'hooks': {'SessionStart': [group('my-tool')]}}), encoding='utf-8')
        self.rollback()
        self.assertEqual(json.loads((self.vault / name).read_bytes()),
                         {'hooks': {'SessionStart': [group('my-tool')]}})
        # Case B: user edited beyin-new/win-new -> beyin-custom/win-custom while keeping my-tool.
        self.backup.write_text(json.dumps(
            dict(schema=1, vault=str(self.vault.resolve()), direction='update', operations=[operation])), encoding='utf-8')
        (self.vault / name).write_text(json.dumps(
            {'hooks': {'SessionStart': [group('my-tool'), group('beyin-custom', 'win-custom')]}}), encoding='utf-8')
        self.rollback()
        self.assertEqual(json.loads((self.vault / name).read_bytes()),
                         {'hooks': {'SessionStart': [group('my-tool'), group('beyin-custom', 'win-custom')]}})

    def test_rollback_restores_the_old_block_around_the_users_router_text(self):
        start, end = b'<!-- beyin-v3:start -->', b'<!-- beyin-v3:end -->'
        before = b'ust\n\n' + start + b'\neski\n' + end + b'\n'
        after = before.replace(b'eski', b'yeni')
        def restore(before, after, now, name='AGENTS.md'):
            return self.module._keep_user_additions(name, after, now, before)
        self.assertEqual(restore(before, after, after + b'kendi\n'), before + b'kendi\n')
        self.assertEqual(restore(before, after, (after + b'kendi\n').replace(b'\n', b'\r\n')),
                         (before + b'kendi\n').replace(b'\n', b'\r\n'))
        # Mixed line endings: every line of the user stays as it was saved.
        self.assertEqual(restore(before, after, after + b'kendi\r\n'), before + b'kendi\r\n')
        self.assertEqual(restore(before + before, after + after, after + b'ara\n' + after), before + b'ara\n' + before)
        self.assertEqual(restore(None, after, after + b'kendi\n'), b'ust\n\nkendi\n')
        imported = b'@AGENTS.md\n'
        self.assertEqual(restore(imported, imported, imported + b'kendi\n\n', 'CLAUDE.md'), imported + b'kendi\n\n')
        self.assertEqual(restore(imported, imported, imported + b'\n\n', 'CLAUDE.md'), imported + b'\n\n')
        # The update changed text outside the block too, or the block is gone: not something to merge.
        for case in ((before, after + b'eklendi\n', after + b'eklendi\nkendi\n'), (before, after, b'\xff\n'),
                     (before, after, b'ust\n'), (before, before, b'ust\n\n@AGENTS.md\n', 'CLAUDE.md'),
                     (imported, imported, b'bambaska\n', 'CLAUDE.md')):
            with self.subTest(case), self.assertRaises(ValueError):
                restore(*case)

    def test_semver_uses_numeric_order_and_rejects_downgrade(self):
        def restamp(ver):
            return lambda files: files.update(
                {'manifest.json': json.dumps(json.loads(files['manifest.json']) | {'version': ver}).encode()})
        newer = rewrite_zip(self.package, self.base / 'newer.zip', restamp('3.0.10'))
        self.assertEqual(self.update(newer)['status'], 'updated')
        older = rewrite_zip(self.package, self.base / 'older.zip', restamp('3.0.2'))
        with self.assertRaises(ValueError):
            self.update(older)
        self.assertEqual(self.version(), '3.0.10')

    def test_unreadable_user_file_is_named_when_it_stops_an_update(self):
        cases = (('.claude/settings.local.json', b'[]', 'is not a JSON object'),
                 ('.claude/settings.local.json', b'{"model": "x",,}', 'is not valid JSON: .*line 1'),
                 ('.codex/hooks.json', b'{', 'is not valid JSON'),
                 ('.agents/hooks.json', b'{"a": "\xfc"}', 'is not UTF-8'),
                 ('AGENTS.md', b'T\xfcrk\xe7e kural\r\n', 'is not UTF-8'))
        for name, broken, reason in cases:
            with self.subTest(name=name):
                path = self.vault / name
                original = path.read_bytes()
                path.write_bytes(broken)
                with self.assertRaisesRegex(ValueError, name.replace('.', r'\.') + ' ' + reason):
                    self.update()
                self.assertEqual(path.read_bytes(), broken)
                self.assertEqual(self.version(), '3.0.0')
                path.write_bytes(original)
        self.assertEqual(self.update()['status'], 'updated')

    def test_agents_file_without_our_block_does_not_stop_the_update_when_the_block_is_excluded(self):
        excluded = run_here(ROOT / 'scripts/install_v3.py',
                            ['--vault', self.vault, '--state', self.state, '--version', '3.0.0',
                             '--exclude-component', 'agents_block'], ROOT, self.env)
        self.assertEqual(excluded.returncode, 0, excluded.stderr)
        agents = self.vault / 'AGENTS.md'
        agents.write_bytes(b'T\xfcrk\xe7e kural\r\n')
        self.assertEqual(self.update()['status'], 'updated')
        self.assertEqual(agents.read_bytes(), b'T\xfcrk\xe7e kural\r\n')

    def test_next_updater_can_wait_for_a_slow_update(self):
        waiting = threading.Event()

        def acquire():
            waiting.set()
            with self.module.locked(self.vault, self.state):
                return

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.module.locked(self.vault, self.state):
                next_writer = pool.submit(acquire)
                self.assertTrue(waiting.wait(5))
                time.sleep(6)  # Longer than the runtime database's five-second busy timeout.
            next_writer.result(timeout=10)

    def test_parallel_updates_are_serialized_and_idempotent(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            reports = list(pool.map(lambda _: self.update(), range(2)))
        self.assertEqual(sorted(r['status'] for r in reports), ['noop', 'updated'])
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(self.note.read_text(), 'Synthetic original user note.\n')

    def test_recovery_preserves_user_edit_to_partially_replaced_managed_file(self):
        self.interrupt(self.update)
        core = self.core
        core.write_bytes(core.read_bytes() + b'\n# User edit during recovery window\n')
        modified = core.read_bytes()
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual(core.read_bytes(), modified)
        self.assertEqual(self.version(), '3.0.0')

    def test_installed_entrypoint_check_apply_and_rollback(self):
        self.assertEqual(self.cli('update', '--check', '--package', self.package)['status'], 'available')
        self.assertEqual(self.cli('update', '--package', self.package)['status'], 'updated')
        self.assertEqual(self.cli('rollback')['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')

    def test_truncated_download_artifact_cannot_apply_or_stamp_version(self):
        truncated = self.base / 'truncated.zip'
        raw = self.package.read_bytes()
        truncated.write_bytes(raw[:len(raw) // 2])
        before = snapshot(self.vault)
        with self.assertRaises((ValueError, zipfile.BadZipFile)):
            self.module.update(self.vault, self.state, truncated)
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(self.version(), '3.0.0')

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits; native Windows mode semantics differ')
    def test_recovery_repairs_mode_after_replace_before_chmod_failure(self):
        original_chmod = Path.chmod
        failed_target = []
        def fail_first_target_mode(path, mode, *args, **kwargs):
            if path.resolve().is_relative_to(self.vault.resolve()) and not failed_target:
                failed_target.append((path, mode))
                raise OSError('Synthetic failure after replacement before chmod')
            return original_chmod(path, mode, *args, **kwargs)
        with patch.object(Path, 'chmod', fail_first_target_mode):
            with self.assertRaises(OSError):
                self.update()
        self.assertEqual(len(failed_target), 1)
        path, intended_mode = failed_target[0]
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(self.recover()['status'], 'recovered')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), intended_mode)
        self.assertEqual(self.version(), '3.0.1')

    def test_rollback_restores_bundled_skill_copies_after_mirror_state_advances(self):
        canonical = self.vault / '.agents/skills/beyin/SKILL.md'
        mirror = self.vault / '.claude/skills/beyin/SKILL.md'
        self.assertFalse(mirror.is_symlink(), 'Exercise Windows-style physical copy reconciliation')
        original = canonical.read_bytes()
        skills = load(MODULE.with_name('beyin_v3_skills.py'), 'product_copy_skills')
        self.assertEqual(skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        change = release_file('template/.agents/skills/beyin/SKILL.md', original + b'\nUpdated skill.\n')
        self.assertEqual(self.update(rewrite_zip(self.package, self.base / 'skill.zip', change))['status'], 'updated')
        self.assertNotEqual(canonical.read_bytes(), original)
        self.assertEqual(mirror.read_bytes(), canonical.read_bytes())
        self.assertEqual(skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        self.rollback()
        self.assertEqual(skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        self.assertEqual(canonical.read_bytes(), original)
        self.assertEqual(mirror.read_bytes(), original)

    @unittest.skipIf(os.name == 'nt', 'needs POSIX directory symlinks')
    def test_symlinked_bundled_skill_does_not_report_false_install_drift(self):
        canonical = self.vault / '.agents/skills/beyin/SKILL.md'
        original = canonical.read_bytes()
        mirrors = [self.vault / root / 'skills/beyin' for root in ('.claude', '.kiro')]
        for mirror in mirrors:
            shutil.rmtree(mirror)
            mirror.symlink_to(os.path.relpath(canonical.parent, mirror.parent), target_is_directory=True)
        change = release_file('template/.agents/skills/beyin/SKILL.md', original + b'\nUpdated skill.\n')
        self.assertEqual(self.update(rewrite_zip(self.package, self.base / 'skill.zip', change))['status'], 'updated')
        self.assertNotEqual(original, canonical.read_bytes())
        for mirror in mirrors:
            self.assertTrue(mirror.is_symlink())
            self.assertEqual((mirror / 'SKILL.md').read_bytes(), canonical.read_bytes())
        def drift():
            return [row['path'] for row in self.cli('doctor', runner=run_here)['katman']['degisen_yonetilen']]
        self.assertEqual(drift(), [])
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        self.assertEqual(canonical.read_bytes(), original)
        self.assertEqual(drift(), [])
        for mirror in mirrors:
            self.assertTrue(mirror.is_symlink())
        canonical.write_bytes(original + b'\nSynthetic local change.\n')
        self.assertIn('.agents/skills/beyin/SKILL.md', drift())
        self.assertIn('.kiro/skills/beyin/SKILL.md', drift())
        canonical.write_bytes(original)
        physical = mirrors[0]
        physical.unlink()
        physical.mkdir()
        (physical / 'SKILL.md').write_bytes(original + b'\nPhysical mirror edit.\n')
        self.assertEqual(drift(), ['.claude/skills/beyin/SKILL.md'])

    def release(self, version, number, stamp):
        repo = 'https://github.com/avenoxai/avenoxbeyin/releases'
        asset = f'beyin-v3-{version}.zip'
        return dict(release_id=number, version=version, published_at=stamp, release_url=f'{repo}/tag/v{version}',
                    asset_id=number, asset_name=asset, asset_url=f'{repo}/download/v{version}/{asset}',
                    asset_size=1000, asset_sha256=str(number - 1) * 64, checksum_url=None)

    def old_cache(self, checked):
        return dict(schema=1, checked_at=checked, attempted_at=checked, next_check_at=checked + 86400,
                    etag='"old"', release=self.release('3.0.0', 1, '2026-09-01T00:00:00Z'), failures=0)

    def test_update_refreshes_release_cache_and_avoids_stale_ahead_status(self):
        self.enterContext(clean_environ())
        releases = load(MODULE.with_name('beyin_v3_releases.py'), 'beyin_v3_releases_test_subject')
        cache_file = self.state / 'release-cache.json'
        old_cache = self.old_cache(1000)
        releases.atomic_json(cache_file, old_cache)
        self.update()
        self.assertFalse(cache_file.exists())
        self.assertEqual(releases.status(self.vault, self.state)['status'], 'unknown')
        releases.atomic_json(cache_file, old_cache)
        self.rollback()
        self.assertFalse(cache_file.exists())
        fake_meta = self.release('3.0.1', 2, '2026-09-10T00:00:00Z')
        with patch.object(self.module, '_download_release', return_value=(self.package, '3.0.1', fake_meta, '"etag-301"')):
            self.module.update(self.vault, self.state)
        self.assertTrue(cache_file.exists())
        st = releases.status(self.vault, self.state)
        self.assertEqual((st['status'], st['version'], st['current_version']), ('up_to_date', '3.0.1', '3.0.1'))

    def test_cache_left_by_an_older_updater_is_not_reported_as_ahead(self):
        self.update()
        # #188. A cache left by the previous updater must not mislead the installed doctor.
        # Keep both checks in the past even on fast machines and coarse file systems.
        stamped = time.time() - 120
        os.utime(self.vault / '.beyin-version', (stamped, stamped))
        cache = self.state / 'release-cache.json'
        cache.write_bytes(json.dumps(self.old_cache(stamped - 60)).encode())
        self.assertEqual(self.cli('doctor', runner=run_here)['updates'], {'status': 'unknown'})
        cache.write_bytes(json.dumps(self.old_cache(stamped + 60)).encode())
        self.assertEqual(self.cli('doctor', runner=run_here)['updates']['status'], 'ahead')

    def windows_replace(self):
        original_replace = os.replace
        def windows_replace(source, destination):
            if os.path.exists(destination) and not writable(destination):
                raise PermissionError(13, 'Access is denied', str(destination))
            return original_replace(source, destination)
        return patch.object(self.module.os, 'replace', side_effect=windows_replace)

    def test_windows_permission_error_restores_write_mode_during_apply(self):
        file_path = self.vault / 'readonly_file.txt'
        file_path.write_text('new content', encoding='utf-8')
        os.chmod(file_path, stat.S_IREAD)
        op = dict(scope='vault', name=file_path.name, old=self.module.encode(b'new content'),
                  new=self.module.encode(b'restored content'))
        journal = dict(schema=1, vault=str(self.vault), direction='rollback', operations=[op])
        # POSIX replaces a read-only file; Windows refuses (WinError 5). Emulate that refusal so
        # the test fails without proper handling on every platform, not only on the Windows runner.
        with self.windows_replace():
            self.module._apply(self.vault, self.state, journal)
        self.assertEqual(file_path.read_text(encoding='utf-8'), 'restored content')
        self.assertFalse(writable(file_path), 'the read-only flag is the user\'s lock')

    def test_an_update_run_as_root_keeps_read_only_managed_files_locked(self):
        # `.beyin-version` has no recorded mode, the runtime file has one; `beyin.py` keeps its bytes.
        locked = [self.vault / name for name in ('.beyin-version', '.claude/scripts/beyin_v3.py', 'beyin.py')]
        for path in locked:
            os.chmod(path, stat.S_IREAD)
        with self.windows_replace(), patch.object(self.module.os, 'access', return_value=True):
            plan = self.update(preview=True)
            self.assertEqual(plan['files']['beyin.py'], 'unchanged')  # the lock is no pending change
            self.assertEqual(self.update()['status'], 'updated')
            self.assertEqual(self.version(), '3.0.1')
            self.assertEqual([path.name for path in locked if writable(path)], [])
            self.rollback()
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual([path.name for path in locked if writable(path)], [])


class UpdateAfterStepsTest(InstalledUpdate):
    changed = False

    def test_shipped_update_preserves_doctor_guide_and_advises_hermes_restart(self):
        result = self.cli('update', '--package', self.package, runner=run_here)
        self.assertEqual(result['status'], 'updated')
        step, = [row for row in result['after_update_steps'] if row['id'] == 'restart-hermes-backend']
        self.assertNotIn('command', step)
        self.assertIn('etkinse', step['text'])
        self.assertIn('yeniden başlat', step['text'])
        self.assertFalse((self.vault / 'docs').exists())
        for store in ('.agents', '.claude'):
            skill = (self.vault / store / 'skills/beyin-doktor/SKILL.md').read_text(encoding='utf-8')
            self.assertIn(
                'https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/'
                'PREFERENCES.md#zamanlanmış-sağlık-denetimi-ve-bildirim', skill)
            for path in ('PI.md', 'OPENBOT.md', 'PREFERENCES.md'):
                self.assertNotIn(f'`docs/v3/{path}`', skill)

    def test_shipped_hermes_step_follows_the_hermes_exclusion(self):
        for number, excluded in enumerate((['adapters/hermes'], ['adapters'], ['adapters/kiro']), start=2):
            with self.subTest(excluded=excluded):
                (self.vault / '.beyin-exclusions.json').write_text(
                    json.dumps({'excluded_components': excluded}), encoding='utf-8')
                version = f'3.0.{number}'
                def restamp(files, version=version):
                    metadata = json.loads(files['manifest.json'])
                    metadata['version'] = version
                    files['manifest.json'] = json.dumps(metadata).encode()
                package = rewrite_zip(self.package, self.base / f'release-{version}.zip', restamp)
                with patch.dict(os.environ, self.env, clear=True), patch.dict(sys.modules), \
                        patch.object(sys, 'path', list(sys.path)):
                    result = self.update(package)
                self.assertEqual(result['status'], 'updated')
                ids = [row['id'] for row in result.get('after_update_steps', [])]
                self.assertIn('local-skill-additions', ids)
                self.assertEqual('restart-hermes-backend' in ids, excluded == ['adapters/kiro'])

    def conditions(self, *expected):
        (self.base / 'outside').touch()
        (self.vault / 'user-note.md').touch()
        (self.vault / 'foo').mkdir()
        (self.vault / 'foo/bar').touch()
        cases = ['always', 'yakala_installed', 'vault_in_git', 'trust_review_required',
                 'file_exists:user-note.md', 'file_exists:../outside', r'file_exists:foo\bar',
                 f'file_exists:{self.base / "outside"}']
        steps = [dict(id=f'step-{i}', text=cond, condition=cond) for i, cond in enumerate(cases)]
        change = release_file('after-update.json', json.dumps(steps).encode())
        res = self.update(rewrite_zip(self.package, self.base / 'steps.zip', change))
        self.assertEqual(res['status'], 'updated')
        self.assertEqual([s['text'] for s in res['after_update_steps']], ['always', *expected, 'file_exists:user-note.md'])

    def test_conditions_and_local_files_only(self):
        self.conditions()

    def test_after_update_steps_yakala_and_git_matching(self):
        (self.state / 'yakala.json').write_text('{}', encoding='utf-8')
        (self.vault / '.git').mkdir()
        self.conditions('yakala_installed', 'vault_in_git')

    def test_human_result_formatting_for_after_update_steps(self):
        beyin_entry = load(ROOT / 'scripts/beyin_entry.py', 'entry_steps')
        steps = [{'id': 'step-1', 'text': 'Run migration command', 'command': 'python3 migrate.py'},
                 {'id': 'step-2', 'text': 'Check docs'}]
        result = {'status': 'updated', 'from_version': '3.0.0', 'version': '3.0.1', 'after_update_steps': steps}
        output = beyin_entry.human_result(result, 'update')
        self.assertIn('Run migration command (python3 migrate.py)', output)
        self.assertIn('Check docs', output)

    def test_legacy_package_without_after_update_updates_cleanly(self):
        def remove_steps(files):
            metadata = json.loads(files['manifest.json'])
            metadata.pop('after_update_steps', None)
            files['manifest.json'] = json.dumps(metadata).encode()
        rewrite_zip(self.package, self.package, remove_steps)
        res = self.update()
        self.assertEqual(res['status'], 'updated')
        self.assertNotIn('after_update_steps', res)


class HomepageRollbackGuardTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.updater = load_updater()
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

    def test_quotations_and_unindexed_files_do_not_block(self):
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

    def test_homepages_block_and_name_only_the_affected_notes(self):
        self.write('notes/Diger.md', 'Ordinary note.\n')
        header = '---\ntitle: Ana\n---\n'
        cell = ('- **Tarih:** <!-- beyin-field:{"field": "facts.tarih", "record_id": "x", '
                '"source": "notes/Kaynak.md"} -->12 Nisan<!-- /beyin-field --> _(salt okunur)_\n')
        for text in ('---\ntitle: Ana\nworkspace_homepage: true\n---\n# Ana\n',
                     '\ufeff---\r\ntitle: Ana\r\nworkspace_homepage: true # baglandi\r\n---\r\nGovde\r\n',
                     '---\n{"title": "Ana", "workspace_homepage": true}\n---\nOld copied value\n',
                     '---\n{"workspace_homepage":\n  true}\n---\n',
                     '---\ntitle: Ana\nworkspace_homepage: true\n',
                     header + cell, '# Ana\n\n' + cell,
                     header + '<!-- beyin-homepage-create:' + '0' * 64 + ' -->\n',
                     header + 'x' * (1024 * 1024 + 65536 - 10) + cell):
            with self.subTest(text=text[:120]):
                self.write('notes/Ana Sayfa.md', text)
                self.assertNotIn('Diger', self.assert_blocked('notes/Ana Sayfa.md'))

    def test_block_lists_a_bounded_number_of_notes(self):
        notes = {'split.md': 'x' * (1024 * 1024 - 5) + '<!-- beyin-field:{} -->',
                 'damaged.md': '---\n{"workspace_homepage": true,}\n---\n',
                 'case.MD': '---\nworkspace_homepage: true\n---\n',
                 'one.md': '<!-- beyin-homepage-create:1 -->', 'two.md': '<!-- beyin-field:{} -->'}
        for name, text in notes.items():
            self.write(name, text)
        self.assertNotIn(' more)', self.assert_blocked(*notes))
        for name in ('six.md', 'seven.md'):
            self.write(name, notes['case.MD'])
        message = self.assert_blocked()
        self.assertEqual(sum(name in message for name in (*notes, 'six.md', 'seven.md')), 5)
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
            except BaseException as exc:
                outcome['error'] = exc
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(120)
        if worker.is_alive():
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            worker.join(30)
            self.fail('rollback blocked on a FIFO named *.md')
        self.assertNotIn('error', outcome, outcome.get('error'))
        self.assertEqual(outcome['result']['status'], 'uninstalled')
        self.assertTrue(fifo.exists())

    def test_symlinked_scripts_folder_with_policy_allows_rollback(self):
        self.write('notes/Ana.md', '---\nworkspace_homepage: true\n---\n# Ana\n')
        shared = self.vault / 'shared/scripts/beyin_v3_homepages.py'
        shared.parent.mkdir(parents=True)
        new_bytes = b'HOMEPAGE_ROLLBACK_POLICY = 1\n# new\n'
        old_bytes = b'HOMEPAGE_ROLLBACK_POLICY = 1\n# old\n'
        shared.write_bytes(new_bytes)
        backup = dict(schema=1, vault=str(self.vault), direction='update', operations=[
            dict(scope='vault', name='shared/scripts/beyin_v3_homepages.py',
                 old=self.updater.encode(old_bytes), new=self.updater.encode(new_bytes))])
        (self.state / 'last-update.json').write_text(json.dumps(backup))
        result = self.updater.rollback(self.vault, self.state)
        self.assertEqual(result['status'], 'uninstalled')
        self.assertEqual(shared.read_bytes(), old_bytes)
        shared.write_bytes(new_bytes)
        legacy_backup = dict(schema=1, vault=str(self.vault), direction='update', operations=[
            dict(scope='vault', name='shared/scripts/beyin_v3_homepages.py',
                 old=self.updater.encode(b'# legacy without policy\n'), new=self.updater.encode(new_bytes))])
        (self.state / 'last-update.json').write_text(json.dumps(legacy_backup))
        with self.assertRaisesRegex(ValueError, 'rollback blocked') as caught:
            self.updater.rollback(self.vault, self.state)
        self.assertIn('notes/Ana.md', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
