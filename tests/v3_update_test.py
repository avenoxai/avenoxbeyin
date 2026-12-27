"""Tests-first offline semver package update and recovery contract."""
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

from v3_package_helpers import (ROOT, build_package, changed_runtime_release, clean_environ, isolated_env, rewrite_zip,
                                 run_installer, run_python, snapshot)

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'


def load_updater():
    if not MODULE.is_file():
        raise AssertionError('Versioned updater not implemented')
    spec = importlib.util.spec_from_file_location('beyin_v3_update_test_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def writable(path):
    """The owner's write bit; os.access answers True to root whatever the mode says."""
    return bool(os.stat(path).st_mode & stat.S_IWRITE)


_STAGES = None
_PROVEN = {}
_PROVING = threading.Lock()


def prove_releases_once(module):
    """Let this updater unpack and probe the same release files once per process, not once per update.

    Before every update the updater unpacks the release into a temporary folder and starts four processes
    from it. The first update with these exact files does all of that; a later one gets the folder that
    passed. Files with any other content, and a release that failed, are always probed for real.
    """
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
    """A folder that every test finds exactly as it was when this object was made.

    An installation is some 200 files. Copying it for a test and deleting it again costs seconds on
    Windows, while a test changes only a few of them. restore() compares every path with what was
    there (kind, mode, time and all bytes) and puts back only what differs.
    """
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


class OfflineUpdateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-update-test-')
        cls.addClassCleanup(tmp.cleanup)
        base = cls.base = Path(tmp.name)
        vault = base / 'Synthetic Vault Ölçüm'
        vault.mkdir()
        result = run_installer(vault, base / 'runtime', isolated_env(base / 'home'), '--version', '3.0.0')
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', errors='replace'))
        (vault / 'user-note.md').write_text('Synthetic original user note.\n')
        (base / 'release.zip').write_bytes(changed_runtime_release())
        cls.prepared, cls.with_index = PreparedFolder(base), {}

    def setUp(self):
        self.prepared.restore()
        self.module = load_updater()
        prove_releases_once(self.module)
        self.vault = self.base / 'Synthetic Vault Ölçüm'
        self.state = self.base / 'runtime'
        self.env = isolated_env(self.base / 'home')
        self.note = self.vault / 'user-note.md'
        self.package = self.base / 'release.zip'
        self.assertEqual(self.version(), '3.0.0')

    def install(self, vault, state):
        """A real installation of 3.0.0 for the tests that need another vault."""
        return run_installer(vault, state, self.env, '--version', '3.0.0', bytecode=False)

    def version(self):
        return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

    def test_extracted_reinstall_keeps_previous_release_rollback(self):
        core = self.vault / '.claude/scripts/beyin_v3.py'
        original = core.read_bytes()
        self.module.update(self.vault, self.state, self.package)
        self.assertNotEqual(core.read_bytes(), original)
        package = self.base / 'extracted'
        with zipfile.ZipFile(self.package) as archive:
            archive.extractall(package)

        def reinstall(*options):
            result = run_python(package / 'scripts/install_v3.py',
                                ['--vault', self.vault, '--state', self.state, *options], package, self.env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        backup = self.state / 'last-update.json'
        backup.write_bytes(b'\xef\xbb\xbf' + backup.read_bytes())  # saved again by a Windows editor
        before = snapshot(self.vault), snapshot(self.state)
        plan = reinstall('--plan')
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        reinstall()
        reinstall('--exclude-component', 'launchers')
        backup = json.loads((self.state / 'last-update.json').read_bytes())
        self.assertEqual((backup['from_version'], backup['to_version']), ('3.0.0', '3.0.1'))
        self.assertEqual(plan['preserved_rollback_version'], '3.0.0')
        self.module.rollback(self.vault, self.state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(core.read_bytes(), original)
        self.assertTrue(self.note.exists())

    def test_deleted_files_put_back_by_the_installer_keep_the_way_back(self):
        """A missing stamp was read as version 0.0.0 and replaced the backup of the previous release, a file
        recorded as absent was taken away again by rollback, and one written from nothing stopped it."""
        package = self.base / 'extracted'
        with zipfile.ZipFile(self.package) as archive:
            archive.extractall(package)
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
                    self.module.update(self.vault, self.state, self.package)
                for name in lost:
                    path = self.vault / name
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
                result = run_python(package / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state],
                                    package, self.env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('.beyin-version', json.loads(result.stdout)['restored_deleted'])
                self.assertEqual(self.version(), '3.0.1')
                backup = json.loads((self.state / 'last-update.json').read_bytes())
                self.assertEqual((backup['from_version'], backup['to_version']), ('3.0.0', '3.0.1'))
                self.assertEqual(self.module.rollback(self.vault, self.state),
                                 {'status': 'rolled_back', 'version': '3.0.0'})
                self.assertEqual(files(), before)

    def test_retry_interrupted_rollback_finishes_original_rollback(self):
        core = self.vault / '.claude/scripts/beyin_v3.py'
        original = core.read_bytes()
        self.module.update(self.vault, self.state, self.package)
        user_note = self.vault / 'after-update.md'
        user_note.write_text('Synthetic note survives rollback retry.')
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic rollback interruption')
        with patch.object(self.module, 'transaction_hook', crash):
            with self.assertRaises(OSError):
                self.module.rollback(self.vault, self.state)
        self.assertEqual(json.loads((self.state / 'update-journal.json').read_text())['direction'], 'rollback')
        result = self.module.rollback(self.vault, self.state)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(core.read_bytes(), original)
        self.assertEqual(user_note.read_text(), 'Synthetic note survives rollback retry.')
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertFalse((self.state / 'last-update.json').exists())

    def test_check_is_read_only_with_available_version(self):
        before_vault, before_state = snapshot(self.vault), snapshot(self.state)
        report = self.module.update(self.vault, self.state, self.package, check=True)
        self.assertEqual(report['status'], 'available')
        self.assertEqual(snapshot(self.vault), before_vault)
        self.assertEqual(snapshot(self.state), before_state)
        self.assertEqual(self.version(), '3.0.0')

    def test_preview_uses_the_installed_planner_without_writing(self):
        name = '.claude/scripts/beyin_v3.py'
        before = snapshot(self.vault), snapshot(self.state)
        result = run_python(self.vault / 'beyin.py', ['update', '--plan', '--package', self.package],
                            self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['status'], 'plan')
        self.assertEqual(report['files'][name], 'updated')
        self.assertEqual(report['trust_review_files'], [])
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        target = self.vault / name
        target.write_bytes(target.read_bytes() + b'# local edit\n')
        before = snapshot(self.vault), snapshot(self.state)
        with self.assertRaisesRegex(ValueError, 'Reinstall conflict'):
            self.module.update(self.vault, self.state, self.package, preview=True)
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))

    def test_plan_and_apply_refuse_all_conflicts_together(self):
        paths = [f'{root}/skills/{skill}/SKILL.md' for root in ('.agents', '.claude', '.kiro')
                 for skill in ('beyin-doktor', 'beyin-guncelle')]
        for name in paths:
            target = self.vault / name
            target.write_bytes(target.read_bytes() + b'local paragraph\n')
        deleted = '.claude/scripts/beyin_v3.py'
        (self.vault / deleted).unlink()
        manifest = self.state / 'v3-install.json'
        data = json.loads(manifest.read_bytes())
        unmanaged = '.claude/scripts/beyin_v3_triage.py'
        del data['files'][unmanaged]
        manifest.write_text(json.dumps(data), encoding='utf-8')
        (self.vault / unmanaged).write_bytes(b'# user-owned file\n')

        before = snapshot(self.vault), snapshot(self.state)
        for flags in (['--plan'], []):
            with self.subTest(flags=flags):
                result = run_python(self.vault / 'beyin.py', ['--json', 'update', *flags, '--package', self.package],
                                    self.vault, self.env)
                self.assertNotEqual(result.returncode, 0)
                error = json.loads(result.stderr)
                self.assertEqual(error['error'], 'ValueError')
                for name in paths:
                    self.assertIn(name + ' (content differs)', error['message'])
                self.assertIn(deleted + ' (deleted)', error['message'])
                self.assertIn('Unmanaged file conflict ' + unmanaged, error['message'])
                self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))

    def test_update_rejects_a_managed_file_change_after_planning(self):
        target = self.vault / 'AGENTS.md'
        appended = target.read_bytes() + b'\n# Synthetic instructions added after planning.\n'
        before_state = snapshot(self.state)
        plan_installation = self.module._installation_plan
        after_edit = {}

        def plan_then_edit(*args, **kwargs):
            plan = plan_installation(*args, **kwargs)
            target.write_bytes(appended)
            after_edit.update(snapshot(self.vault))
            return plan

        conflict = r'update conflict: managed target changed after planning AGENTS\.md'
        with patch.dict(os.environ, self.env, clear=True), patch.object(
                self.module, '_installation_plan', side_effect=plan_then_edit):
            with self.assertRaisesRegex(ValueError, conflict):
                self.module.update(self.vault, self.state, self.package)

        self.assertEqual(target.read_bytes(), appended)
        self.assertEqual(snapshot(self.vault), after_edit)
        self.assertEqual(snapshot(self.state), before_state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_a_hanging_release_is_stopped_before_anything_is_installed(self):
        def hang(files):
            name = 'scripts/beyin_v3.py'
            files[name] = b'import time\ntime.sleep(300)\n'
            metadata = json.loads(files['manifest.json'])
            metadata['files'][name] = hashlib.sha256(files[name]).hexdigest()
            files['manifest.json'] = json.dumps(metadata).encode()
        rewrite_zip(self.package, self.package, hang)
        before = snapshot(self.vault), snapshot(self.state)
        started = time.monotonic()
        with patch.object(self.module, 'PREFLIGHT_TIMEOUT', 0.5), \
                self.assertRaises(subprocess.TimeoutExpired) as stopped:
            self.module.update(self.vault, self.state, self.package)
        self.assertEqual(stopped.exception.timeout, 0.5)
        self.assertLess(time.monotonic() - started, 240)
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_update_keeps_edits_while_the_planner_merges_user_content(self):
        target = self.vault / 'AGENTS.md'
        appended = target.read_bytes() + b'\r\n# Synthetic instructions saved during planning.\r\n'
        before_state = snapshot(self.state)
        original_open = Path.open
        expected = snapshot(self.vault)
        expected['AGENTS.md'] = hashlib.sha256(appended).hexdigest()
        edited = False

        def edit_between_routers(path, *args, **kwargs):
            # AGENTS.md has been rendered, but the shared conflict check is still ahead.
            nonlocal edited
            if not edited and path == self.vault.resolve() / 'CLAUDE.md':
                edited = True
                target.write_bytes(appended)
            return original_open(path, *args, **kwargs)

        with patch.dict(os.environ, self.env, clear=True), patch.object(Path, 'open', edit_between_routers):
            with self.assertRaisesRegex(ValueError, r'changed during planning AGENTS\.md'):
                self.module.update(self.vault, self.state, self.package)
        self.assertEqual(target.read_bytes(), appended)
        self.assertTrue(edited)
        self.assertEqual(snapshot(self.vault), expected)
        self.assertEqual(snapshot(self.state), before_state)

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
        same = build_package(self.base / 'same.zip', self.version(), self.env)
        with patch.object(self.module, '_preflight', side_effect=AssertionError('tried out')):
            self.assertEqual(self.module.update(self.vault, self.state, same)['status'], 'noop')
            for options in ({'check': True}, {'restore_changed': True}):
                with self.assertRaisesRegex(AssertionError, 'tried out'):
                    self.module.update(self.vault, self.state, same, **options)

    def test_preview_noop_and_deleted_file(self):
        same = build_package(self.base / 'same.zip', self.version(), self.env)
        name = '.claude/scripts/beyin_v3.py'
        (self.vault / name).unlink()
        before = snapshot(self.vault), snapshot(self.state)
        self.assertEqual(self.module.update(self.vault, self.state, same, preview=True)['status'], 'noop')
        with self.assertRaisesRegex(ValueError, 'Reinstall conflict'):
            self.module.update(self.vault, self.state, self.package, preview=True)
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))

    def test_update_idempotent_and_rollback_preserves_new_user_note(self):
        core = self.vault / '.claude/scripts/beyin_v3.py'
        original = core.read_bytes()
        report = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(report['status'], 'updated')
        self.assertEqual(self.version(), '3.0.1')
        self.assertNotEqual(core.read_bytes(), original)
        before = snapshot(self.vault)
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'noop')
        self.assertEqual(snapshot(self.vault), before)
        self.note.write_text('User edit after system update.\n')
        rolled = self.module.rollback(self.vault, self.state)
        self.assertEqual(rolled['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(core.read_bytes(), original)
        self.assertEqual(self.note.read_text(), 'User edit after system update.\n')

    def update_that_brought_the_index(self, knows=False):
        """An installed update and its passage index; knows: the release before it had one too.
        The update runs for the first caller; the next ones get the whole folder as it left it."""
        state = self.state.resolve()  # as the updater names it: macOS and Windows hand out linked and short temp paths
        index = [state / ('search.sqlite3' + end) for end in ('', '-journal', '-wal', '-shm')]
        if knows in self.with_index:
            self.with_index[knows].restore()
            return index
        self.prepared.restore()
        self.module.update(self.vault, self.state, self.package)
        backup = self.state / 'last-update.json'
        journal = json.loads(backup.read_text(encoding='utf-8'))
        for operation in journal['operations']:
            if operation['name'].endswith('/beyin_v3_search.py') and not knows:
                operation['old'] = None
        backup.write_text(json.dumps(journal), encoding='utf-8')
        for path in index:
            path.write_bytes(b'words of notes')
        self.with_index[knows] = PreparedFolder(self.base)
        return index

    def test_rollback_takes_the_passage_index_along(self):
        # An older release never drops a deleted or private note's words from a file it does not know.
        index = self.update_that_brought_the_index()
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'noop')
        self.assertEqual([path.exists() for path in index], [True] * 4)
        self.assertEqual(self.module.rollback(self.vault, self.state), {'status': 'rolled_back', 'version': '3.0.0'})
        self.assertEqual([path.exists() for path in index], [False] * 4)

    @unittest.skipIf(os.name == 'nt', 'needs POSIX directory symlinks')
    def test_rollback_finds_the_index_when_the_scripts_folder_leads_elsewhere(self):
        """The installer records each file under the folder a Windows junction leads to; it refuses a symlink there."""
        index = self.update_that_brought_the_index()
        scripts, backup = self.vault / '.claude/scripts', self.state / 'last-update.json'
        scripts.rename(self.vault / '.runtime')
        scripts.symlink_to('../.runtime', target_is_directory=True)
        journal = json.loads(backup.read_text(encoding='utf-8'))
        for operation in journal['operations']:
            operation['name'] = operation['name'].replace('.claude/scripts/', '.runtime/')
        backup.write_text(json.dumps(journal), encoding='utf-8')
        there = []
        with patch.object(self.module, 'transaction_hook', lambda event, at: there.append(
                (self.vault / '.runtime/beyin_v3_search.py').exists())):
            self.assertEqual(self.module.rollback(self.vault, self.state), {'status': 'rolled_back', 'version': '3.0.0'})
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
                    self.module.rollback(self.vault, self.state)
                if store.exists():  # a prompt before the recovery builds an index: its updater must still be here
                    self.assertEqual(updater.read_bytes(), new)
                else:
                    self.assertEqual([path.exists() for path in index], [False] * 4)
                self.module.recover(self.vault, self.state)
                self.assertEqual((self.version(), [path.exists() for path in index]), ('3.0.0', [False] * 4))
            shutil.copyfile(ROOT / 'template/.claude/scripts/beyin_v3_search.py', store)

    def test_rollback_leaves_the_index_to_a_release_that_has_one(self):
        index = self.update_that_brought_the_index(knows=True)
        self.assertEqual(self.module.rollback(self.vault, self.state), {'status': 'rolled_back', 'version': '3.0.0'})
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
                    result = self.module.rollback(self.vault, self.state)
                self.assertEqual((result['status'], self.version()), ('rolled_back', '3.0.0'))
                self.assertEqual(result.get('search_index_left'), None if emptied else [str(path) for path in index])
                self.assertEqual([path.stat().st_size if path.exists() else 'gone' for path in index],
                                 ['gone' if refusals == 2 else 0 if emptied else 14] * 4)
                note = self.state / self.module.INDEX_LEFT  # stays when the message of the command is gone
                self.assertEqual(note.exists(), not emptied)
                if not emptied:
                    self.assertIn(str(index[0]), note.read_text(encoding='utf-8'))
                self.assertFalse((self.state / 'update-journal.json').exists())
                name = '.claude/scripts/beyin_v3_search.py'  # 3.0.0 has one after all: ready for the next update
                shutil.copyfile(ROOT / 'template' / name, self.vault / name)

    def test_a_rollback_names_the_index_it_could_not_take_along(self):
        spec = importlib.util.spec_from_file_location('beyin_entry_rollback_message', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        for status in ('rolled_back', 'recovered'):
            quiet = entry.human_result({'status': status, 'version': '3.33.0'}, 'rollback', '3.34.0')
            self.assertNotIn('Arama dizini', quiet)
            told = entry.human_result({'status': status, 'version': '3.33.0', 'search_index_left': ['/durum/search.sqlite3']},
                                      'rollback', '3.34.0')
            self.assertTrue(told.startswith(quiet + '\nArama dizini silinemedi'), told)
            self.assertTrue(told.endswith(' /durum/search.sqlite3'), told)

    def orphaned_flush(self, name, age=7200):
        """The record a stock V2 flush leaves when it dies mid-summary, beside its free lock."""
        legacy = self.vault / '.claude/scripts/.state'
        legacy.mkdir(parents=True, exist_ok=True)
        sentinel = legacy / (name + '.json')
        sentinel.write_bytes(json.dumps({'session_id': name, 'ts': int(time.time()) - age, 'status': 'inflight'}).encode('utf-8'))
        (legacy / (name + '.lock')).write_bytes(b'')
        return sentinel

    def test_update_reports_a_flush_sentinel_orphaned_after_the_cutover(self):
        # A kept V2 flush that dies mid-summary leaves "inflight" behind. update takes no flags,
        # so a guard that ignored the proof of its own lock stopped every later update here.
        sentinel = self.orphaned_flush('flush-example')
        left = sentinel.read_bytes()
        report = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(report['status'], 'updated')
        self.assertEqual(report['orphaned_legacy_state'], ['.claude/scripts/.state/flush-example.json'])
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(sentinel.read_bytes(), left)

    def test_update_waits_for_a_recent_flush_sentinel(self):
        sentinel = self.orphaned_flush('flush-example', age=30)
        left = sentinel.read_bytes()
        before = snapshot(self.vault)
        with self.assertRaisesRegex(RuntimeError, r'flush-example\.json; its lock is free here.*60 minutes old'):
            self.module.update(self.vault, self.state, self.package)
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(sentinel.read_bytes(), left)
        self.assertEqual(snapshot(self.vault), before)
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_update_does_not_repeat_sentinels_the_cutover_receipt_lists(self):
        # After a cutover that retired flush nothing ever rewrites its dead sentinels: a note
        # about them on every later update would never stop. Only a later one is news.
        self.vault = self.base / 'Synthetic Vault Devir'
        self.vault.mkdir()
        self.state = self.base / 'runtime-devir'
        self.orphaned_flush('flush-before')
        installed = self.install(self.vault, self.state)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        recorded = ['.claude/scripts/.state/flush-before.json']
        self.assertEqual(json.loads(installed.stdout)['orphaned_legacy_state'], recorded)
        receipt = (self.state / 'v2-migration.json').read_bytes()
        self.assertEqual(json.loads(receipt)['orphaned_legacy_state'], recorded)
        self.orphaned_flush('flush-later')
        report = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(report['status'], 'updated')
        self.assertEqual(report['orphaned_legacy_state'], ['.claude/scripts/.state/flush-later.json'])
        self.assertEqual((self.state / 'v2-migration.json').read_bytes(), receipt)
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        (self.vault / '.claude/scripts/.state/flush-later.json').unlink()
        again = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(again['status'], 'updated')
        self.assertNotIn('orphaned_legacy_state', again)

    def lock_directory(self, key, days):
        """What a V2 prompt-counter hook killed between its mkdir and its rmdir leaves behind."""
        path = self.vault / '.claude/scripts/.state' / ('prompt_count.' + key * 64 + '.lock')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir()
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_update_reports_a_stale_lock_directory_the_receipt_does_not_list(self):
        self.vault = self.base / 'Synthetic Vault Kilit'
        self.vault.mkdir()
        self.state = self.base / 'runtime-kilit'
        before = self.lock_directory('a', days=9)
        installed = self.install(self.vault, self.state)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(json.loads(installed.stdout)['stale_legacy_locks'], [before.relative_to(self.vault).as_posix()])
        later = self.lock_directory('b', days=9)
        report = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(report['status'], 'updated')
        self.assertEqual(report['stale_legacy_locks'], [later.relative_to(self.vault).as_posix()])
        self.assertTrue(before.is_dir() and later.is_dir())

    def test_update_stops_on_a_young_lock_directory_with_a_clear_error(self):
        lock = self.lock_directory('a', days=0)
        before = snapshot(self.vault)
        with self.assertRaisesRegex(RuntimeError, r'legacy writer lock directory in \.claude/scripts/\.state/prompt_count\.a{64}\.lock'
                                                  r' is less than 8 days old.*remove that empty directory and rerun'):
            self.module.update(self.vault, self.state, self.package)
        self.assertEqual(self.version(), '3.0.0')
        self.assertTrue(lock.is_dir())
        self.assertEqual(snapshot(self.vault), before)
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_recover_meets_the_same_lock_directory_rule(self):
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic interruption after first managed replacement')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, self.package)
        lock = self.lock_directory('a', days=0)
        with self.assertRaisesRegex(RuntimeError, r'legacy writer lock directory in .*is less than 8 days old'):
            self.module.recover(self.vault, self.state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertTrue((self.state / 'update-journal.json').exists())
        lock.rmdir()
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')

    def test_update_message_counts_orphaned_flush_sentinels(self):
        spec = importlib.util.spec_from_file_location('update_test_entry_cli', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        report = {'status': 'updated', 'from_version': '3.0.0', 'version': '3.0.1'}
        self.assertNotIn('flush', entry.human_result(report, 'update'))
        message = entry.human_result(dict(report, orphaned_legacy_state=['a.json', 'b.json']), 'update')
        self.assertIn('Yarıda kesilmiş 2 V2 flush kaydı var (durumu inflight', message)
        self.assertIn('daily/ altına yazılmamış olabilir', message)
        self.assertTrue(entry.turkish_to_ascii(message).isascii())
        self.assertNotIn('kilit klasörü', message)
        message = entry.human_result(dict(report, stale_legacy_locks=['a.lock']), 'update')
        self.assertIn('Sahipsiz kalmış 1 V2 kilit klasörü var (prompt_count.*.lock, sekiz günden eski)', message)
        self.assertNotIn('flush', message)
        self.assertTrue(entry.turkish_to_ascii(message).isascii())

    def test_update_lock_does_not_create_empty_sqlite_file(self):
        import sqlite3
        memory_db = self.state / 'memory.sqlite3'
        self.assertFalse(memory_db.exists())
        with self.module.locked(self.vault, self.state):
            pass
        self.assertFalse(memory_db.exists())

    def test_update_lock_holds_runtime_writer_lock_for_uri_special_state_paths(self):
        import sqlite3
        import os
        # '?' cannot appear in a Windows path; '#' and '%' still exercise the URI escaping there.
        names = ('state #1', '100%25 state') + (() if os.name == 'nt' else ('q?x state',))
        for name in names:
            state = self.base / name
            state.mkdir()
            database = state / 'memory.sqlite3'
            sqlite3.connect(database).close()
            with self.module.locked(self.vault, state):
                other = sqlite3.connect(database, timeout=0.1)
                try:
                    with self.assertRaises(sqlite3.OperationalError, msg=name):
                        other.execute('BEGIN IMMEDIATE')
                finally:
                    other.close()

    def test_rollback_preserves_original_file_mtime(self):
        import os
        core = self.vault / '.claude/scripts/beyin_v3.py'
        old_time = 1500000000.0
        os.utime(core, (old_time, old_time))
        self.module.update(self.vault, self.state, self.package)
        self.assertEqual(self.version(), '3.0.1')
        self.module.rollback(self.vault, self.state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(core.stat().st_mtime, old_time)

    def test_rollback_keeps_a_codex_config_the_update_left_alone(self):
        config = self.vault / '.codex/config.toml'
        # Saved by a Windows editor: the update writes it back with LF, which is no change of its own.
        config.write_bytes(config.read_bytes().replace(b'\n', b'\r\n'))
        self.module.update(self.vault, self.state, self.package)
        edited = config.read_bytes() + b'\n[mcp_servers.demo]\ncommand = "x"\n'
        config.write_bytes(edited)
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(config.read_bytes(), edited)
        self.assertEqual(self.version(), '3.0.0')

    def test_rollback_does_not_write_a_codex_config_the_user_edited(self):
        config = self.vault / '.codex/config.toml'
        original = config.read_bytes().replace(b'\n', b'\r\n')
        for edit in (b'', b'\n[mcp_servers.demo]\ncommand = "x"\n'):
            with self.subTest(edited=bool(edit)):
                config.write_bytes(original)
                self.module.update(self.vault, self.state, self.package)
                config.write_bytes(config.read_bytes() + edit)
                config.chmod(0o600)
                before = config.stat()
                self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
                if edit:
                    after = config.stat()
                    self.assertEqual((after.st_mode, after.st_mtime_ns), (before.st_mode, before.st_mtime_ns))
                else:
                    self.assertEqual(config.read_bytes(), original)

    def test_rollback_keeps_a_table_added_to_a_codex_config_the_update_changed(self):
        config = self.vault / '.codex/config.toml'
        # A switch in another table is not Codex's: the update adds [features], so there is something to undo.
        config.write_bytes(b'[demo]\nhooks = true\n')
        self.module.update(self.vault, self.state, self.package)
        self.assertIn(b'[features]', config.read_bytes())
        config.write_bytes(config.read_bytes() + b'\n[mcp_servers.demo]\ncommand = "x"\n')
        self.assertEqual(self.module.rollback(self.vault, self.state)['kept_user_text'], ['.codex/config.toml'])
        self.assertEqual(tomllib.loads(config.read_text(encoding='utf-8')),
                         {'demo': {'hooks': True}, 'mcp_servers': {'demo': {'command': 'x'}}})

    def test_rollback_keeps_new_mtime_of_merged_settings(self):
        import os, time
        config = self.vault / '.claude/settings.local.json'
        old_time = 1500000000.0
        os.utime(config, (old_time, old_time))
        self.module.update(self.vault, self.state, self.package)
        after = json.loads(config.read_text(encoding='utf-8'))
        after['post_update_user_preference'] = 'kept'
        config.write_text(json.dumps(after), encoding='utf-8')
        before_rollback = time.time() - 5
        self.module.rollback(self.vault, self.state)
        # The merged file holds an edit made after the update; an old mtime would hide it.
        self.assertEqual(json.loads(config.read_text(encoding='utf-8'))['post_update_user_preference'], 'kept')
        self.assertGreater(config.stat().st_mtime, before_rollback)

    def test_interrupted_apply_keeps_old_version_and_recovers_once(self):
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic interruption after first managed replacement')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, self.package)
        self.assertEqual(self.version(), '3.0.0', 'Version stamp must be the last successful step')
        self.assertEqual(self.note.read_text(), 'Synthetic original user note.\n')
        for arguments in (['update', '--check'], ['update', '--check', '--metadata-only'], ['doctor']):
            probe = run_python(self.vault / 'beyin.py', ['--json', *arguments], self.vault, self.env)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            status = json.loads(probe.stdout)
            if arguments == ['doctor']:
                self.assertEqual(status['status'], 'needs_attention')
                status = status['updates']
            self.assertEqual(status, {'status': 'recovery_required', 'command': 'beyin.py recover'})
        recovered = self.module.recover(self.vault, self.state)
        self.assertEqual(recovered['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')
        before = snapshot(self.vault)
        self.module.recover(self.vault, self.state)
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
            self.module.update(self.vault, self.state, self.package)
            self.module.rollback(self.vault, self.state)
        self.assertNotIn((False, True), set(steps))  # a kill there leaves the new neighbour without the module
        self.assertIn((True, True), set(steps))
        self.assertEqual(steps[-1], (False, False))

    def test_recover_completes_after_a_user_note_changes_following_the_interruption(self):
        # The cutover receipt from the first install is already on disk, so recovery has no
        # migration left to prove; an edited note must not make it impossible.
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic interruption after first managed replacement')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, self.package)
        self.assertTrue((self.state / 'update-journal.json').exists())
        self.note.write_text('User edit after the interruption.\n')
        recovered = self.module.recover(self.vault, self.state)
        self.assertEqual(recovered['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(self.note.read_text(), 'User edit after the interruption.\n')
        self.assertFalse((self.state / 'update-journal.json').exists())


    def test_builder_manifest_contains_matching_allowlisted_file_hashes(self):
        with zipfile.ZipFile(self.package) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), len(set(names)))
            metadata = json.loads(archive.read('manifest.json'))
            self.assertEqual(metadata['schema'], 1)
            self.assertEqual(metadata['version'], '3.0.1')
            self.assertEqual(metadata['min_python'], '3.11')
            self.assertEqual(metadata['migrations'], [])
            self.assertEqual(set(names), {'manifest.json'} | set(metadata['files']))
            for name, expected in metadata['files'].items():
                self.assertFalse(Path(name).is_absolute())
                self.assertNotIn('..', Path(name).parts)
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), expected)
            self.assertIn('scripts/install_v3.py', metadata['files'])
            self.assertIn('scripts/beyin_entry.py', metadata['files'])

    def test_manifest_invalid_json_type_rejected_without_crash(self):
        def string_manifest(files):
            files['manifest.json'] = b'"justastring"'
        string_package = rewrite_zip(self.package, self.base / 'string_manifest.zip', string_manifest)
        before = snapshot(self.vault)
        with self.assertRaisesRegex(ValueError, 'unsupported package schema'):
            self.module.update(self.vault, self.state, string_package)
        self.assertEqual(snapshot(self.vault), before)

        def list_manifest(files):
            files['manifest.json'] = b'[]'
        list_package = rewrite_zip(self.package, self.base / 'list_manifest.zip', list_manifest)
        with self.assertRaisesRegex(ValueError, 'unsupported package schema'):
            self.module.update(self.vault, self.state, list_package)
        self.assertEqual(snapshot(self.vault), before)

    def test_corrupt_checksum_rejected_without_any_vault_write(self):
        def corrupt(files):
            files['template/.claude/scripts/beyin_v3.py'] += b'\n# corrupt undeclared content\n'
        bad = rewrite_zip(self.package, self.base / 'corrupt.zip', corrupt)
        before = snapshot(self.vault)
        with self.assertRaises(ValueError):
            self.module.update(self.vault, self.state, bad)
        self.assertEqual(snapshot(self.vault), before)

        def corrupt_missing(files):
            metadata = json.loads(files['manifest.json'])
            metadata['files']['scripts/beyin_entry.py'] = None
            files['manifest.json'] = json.dumps(metadata).encode()
        bad2 = rewrite_zip(self.package, self.base / 'corrupt2.zip', corrupt_missing)
        with self.assertRaisesRegex(ValueError, 'package checksum mismatch'):
            self.module.update(self.vault, self.state, bad2)
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(self.version(), '3.0.0')

    def test_path_traversal_and_nonallowlisted_paths_rejected(self):
        for name in ('../escaped.txt', '/absolute.txt', 'notes/user-note.md'):
            def extra(files, name=name):
                files[name] = b'Synthetic forbidden payload'
                metadata = json.loads(files['manifest.json'])
                metadata['files'][name] = hashlib.sha256(files[name]).hexdigest()
                files['manifest.json'] = json.dumps(metadata).encode()
            bad = rewrite_zip(self.package, self.base / ('bad-' + str(abs(hash(name))) + '.zip'), extra)
            before = snapshot(self.vault)
            with self.subTest(entry=name):
                with self.assertRaises(ValueError):
                    self.module.update(self.vault, self.state, bad)
                self.assertEqual(snapshot(self.vault), before)
        self.assertFalse((self.base / 'escaped.txt').exists())

    def test_edited_managed_runtime_conflicts_without_overwrite_or_version_stamp(self):
        core = self.vault / '.claude/scripts/beyin_v3.py'
        modified = core.read_bytes() + b'\n# User managed-runtime customization\n'
        core.write_bytes(modified)
        with self.assertRaises(ValueError):
            self.module.update(self.vault, self.state, self.package)
        self.assertEqual(core.read_bytes(), modified)
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(self.note.read_text(), 'Synthetic original user note.\n')

    def test_unrelated_config_addition_survives_update_and_rollback(self):
        config = self.vault / '.claude/settings.local.json'
        value = json.loads(config.read_text(encoding='utf-8'))
        value['custom_product_preference'] = 'Synthetic ölçüm preference'
        config.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        self.module.update(self.vault, self.state, self.package)
        self.assertEqual(json.loads(config.read_text(encoding='utf-8'))['custom_product_preference'], value['custom_product_preference'])
        after = json.loads(config.read_text(encoding='utf-8'))
        after['post_update_user_preference'] = 'Do not roll back user preferences'
        config.write_text(json.dumps(after, ensure_ascii=False), encoding='utf-8')
        self.module.rollback(self.vault, self.state)
        restored = json.loads(config.read_text(encoding='utf-8'))
        self.assertEqual(restored['custom_product_preference'], value['custom_product_preference'])
        self.assertEqual(restored['post_update_user_preference'], after['post_update_user_preference'])

    def test_rollback_keeps_user_hook_edits(self):
        def group(command, **fields):
            return {'hooks': [dict(type='command', command=command, **fields)]}
        name = '.claude/settings.local.json'
        old = {'SessionStart': [group('old'), group('kept')]}
        new = {'SessionStart': old['SessionStart'] + [group('beyin-start')], 'Stop': [group('beyin-stop', timeout=5)]}
        # One operation is the whole update here, so only the merge of this file is under test.
        texts = [json.dumps({'hooks': hooks}).encode() for hooks in (old, new)]
        operation = dict(scope='vault', name=name, old=self.module.encode(texts[0]), new=self.module.encode(texts[1]))
        (self.state / 'last-update.json').write_text(json.dumps(
            dict(schema=1, vault=str(self.vault.resolve()), direction='update', operations=[operation])), encoding='utf-8')
        edited = {'SessionStart': [group('kept'), group('beyin-start'), group('new')],
                  'Stop': [group('beyin-stop', timeout=1), group('mine')]}
        (self.vault / name).write_text(json.dumps({'hooks': edited}), encoding='utf-8')
        self.module.rollback(self.vault, self.state)
        self.assertEqual(json.loads((self.vault / name).read_bytes()),
                         {'hooks': {'SessionStart': [group('kept'), group('new')], 'Stop': [group('mine')]}})

    def test_rollback_keeps_router_text_the_user_added_outside_the_block(self):
        agents, claude = self.vault / 'AGENTS.md', self.vault / 'CLAUDE.md'
        self.module.update(self.vault, self.state, self.package)
        agents.write_bytes(b'# Kendi kural\xc4\xb1m\r\n\r\n' + agents.read_bytes().replace(b'\n', b'\r\n'))
        claude.write_bytes(claude.read_bytes() + b'\nKendi satirim.\n')
        expected = agents.read_bytes(), claude.read_bytes()
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual((agents.read_bytes(), claude.read_bytes()), expected)
        self.assertEqual(self.version(), '3.0.0')

    def test_rollback_still_refuses_an_edit_inside_the_router_block(self):
        agents = self.vault / 'AGENTS.md'
        self.module.update(self.vault, self.state, self.package)
        edited = agents.read_bytes().replace(b'<!-- beyin-v3:end -->', b'Blok ici ek.\n<!-- beyin-v3:end -->')
        agents.write_bytes(edited)
        with self.assertRaisesRegex(ValueError, r'rollback conflict: changed managed file AGENTS\.md'):
            self.module.rollback(self.vault, self.state)
        self.assertEqual(agents.read_bytes(), edited)
        self.assertEqual(self.version(), '3.0.1')

    def test_rollback_restores_the_old_block_around_the_users_router_text(self):
        start, end = b'<!-- beyin-v3:start -->', b'<!-- beyin-v3:end -->'
        before = b'ust\n\n' + start + b'\neski\n' + end + b'\n'
        after = before.replace(b'eski', b'yeni')
        restore = self.module._router_restore
        self.assertEqual(restore(before, after, after + b'kendi\n'), before + b'kendi\n')
        self.assertEqual(restore(before, after, (after + b'kendi\n').replace(b'\n', b'\r\n')),
                         (before + b'kendi\n').replace(b'\n', b'\r\n'))
        # The update changed text outside the block too: not something to merge.
        self.assertIsNone(restore(before, after + b'eklendi\n', after + b'eklendi\nkendi\n'))
        self.assertIsNone(restore(before, after, b'\xff\n'))
        self.assertIsNone(restore(None, after, after + b'kendi\n'))
        imported = b'@AGENTS.md\n'
        self.assertEqual(restore(imported, imported, imported + b'kendi\n'), imported + b'kendi\n')
        self.assertIsNone(restore(imported, imported, b'bambaska\n'))

    def test_semver_uses_numeric_order_and_rejects_downgrade(self):
        newer = build_package(self.base / 'newer.zip', '3.0.10', self.env)
        self.assertEqual(self.module.update(self.vault, self.state, newer)['status'], 'updated')
        older = build_package(self.base / 'older.zip', '3.0.2', self.env)
        with self.assertRaises(ValueError):
            self.module.update(self.vault, self.state, older)
        self.assertEqual(self.version(), '3.0.10')

    def test_unreadable_user_file_is_named_when_it_stops_an_update(self):
        cases = (('.claude/settings.local.json', b'{"model": "x",,}', 'is not valid JSON: .*line 1'),
                 ('.codex/hooks.json', b'{', 'is not valid JSON'),
                 ('.agents/hooks.json', b'{"a": "\xfc"}', 'is not UTF-8'),
                 ('AGENTS.md', b'T\xfcrk\xe7e kural\r\n', 'is not UTF-8'))
        for name, broken, reason in cases:
            with self.subTest(name=name):
                path = self.vault / name
                original = path.read_bytes()
                path.write_bytes(broken)
                with self.assertRaisesRegex(ValueError, name.replace('.', r'\.') + ' ' + reason):
                    self.module.update(self.vault, self.state, self.package)
                self.assertEqual(path.read_bytes(), broken)
                self.assertEqual(self.version(), '3.0.0')
                path.write_bytes(original)
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')

    def test_settings_that_are_no_json_object_are_named(self):
        path = self.vault / '.claude/settings.local.json'
        original = path.read_bytes()
        path.write_bytes(b'[]')
        with self.assertRaisesRegex(ValueError, r'\.claude/settings\.local\.json is not a JSON object'):
            self.module.update(self.vault, self.state, self.package)
        self.assertEqual((path.read_bytes(), self.version()), (b'[]', '3.0.0'))
        path.write_bytes(original)

    def test_agents_file_without_our_block_does_not_stop_the_update_when_the_block_is_excluded(self):
        excluded = run_python(ROOT / 'scripts/install_v3.py',
                              ['--vault', self.vault, '--state', self.state, '--version', '3.0.0',
                               '--exclude-component', 'agents_block'], ROOT, self.env)
        self.assertEqual(excluded.returncode, 0, excluded.stderr)
        agents = self.vault / 'AGENTS.md'
        agents.write_bytes(b'T\xfcrk\xe7e kural\r\n')
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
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
            reports = list(pool.map(lambda _: self.module.update(self.vault, self.state, self.package), range(2)))
        self.assertEqual(sorted(r['status'] for r in reports), ['noop', 'updated'])
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(self.note.read_text(), 'Synthetic original user note.\n')

    def test_recovery_preserves_user_edit_to_partially_replaced_managed_file(self):
        replaced = []
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                replaced.append(True)
                raise OSError('Synthetic interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, self.package)
        self.assertTrue(replaced)
        core = self.vault / '.claude/scripts/beyin_v3.py'
        core.write_bytes(core.read_bytes() + b'\n# User edit during recovery window\n')
        modified = core.read_bytes()
        with self.assertRaises(ValueError):
            self.module.recover(self.vault, self.state)
        self.assertEqual(core.read_bytes(), modified)
        self.assertEqual(self.version(), '3.0.0')


    def test_installed_entrypoint_check_apply_and_rollback(self):
        entry = self.vault / 'beyin.py'
        self.assertTrue(entry.is_file())
        for arguments, status in [(['update', '--check', '--package', str(self.package)], 'available'),
                                  (['update', '--package', str(self.package)], 'updated'),
                                  (['rollback'], 'rolled_back')]:
            result = run_python(entry, arguments, self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
            self.assertEqual(json.loads(result.stdout)['status'], status)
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


    def test_checksum_valid_broken_runtime_fails_preflight_before_target_writes(self):
        for label, code in [('syntax', b'def broken(:\n    pass\n'),
                            ('import-crash', b'raise RuntimeError("SYNTHETIC_PACKAGE_PREFLIGHT_FAILURE")\n')]:
            def broken(files, code=code):
                name = 'template/.claude/scripts/beyin_v3.py'
                files[name] = code
                metadata = json.loads(files['manifest.json'])
                metadata['files'][name] = hashlib.sha256(code).hexdigest()
                files['manifest.json'] = json.dumps(metadata).encode()
            package = rewrite_zip(self.package, self.base / (label + '.zip'), broken)
            before = snapshot(self.vault)
            with self.subTest(failure=label):
                with self.assertRaises((ValueError, SyntaxError, RuntimeError)):
                    self.module.update(self.vault, self.state, package)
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
                self.module.update(self.vault, self.state, self.package)
        self.assertEqual(len(failed_target), 1)
        path, intended_mode = failed_target[0]
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'recovered')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), intended_mode)
        self.assertEqual(self.version(), '3.0.1')


    def test_rollback_restores_bundled_skill_copies_after_mirror_state_advances(self):
        canonical = self.vault / '.agents/skills/beyin/SKILL.md'
        mirror = self.vault / '.claude/skills/beyin/SKILL.md'
        self.assertFalse(mirror.is_symlink(), 'Exercise Windows-style physical copy reconciliation')
        original = canonical.read_bytes()
        spec = importlib.util.spec_from_file_location('product_copy_skills', ROOT / 'template/.claude/scripts/beyin_v3_skills.py')
        skills = importlib.util.module_from_spec(spec);spec.loader.exec_module(skills)
        self.assertEqual(skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        def changed_skill(files):
            name = 'template/.agents/skills/beyin/SKILL.md'
            files[name] += b'\nSynthetic new release skill marker.\n'
            metadata = json.loads(files['manifest.json'])
            metadata['files'][name] = hashlib.sha256(files[name]).hexdigest()
            files['manifest.json'] = json.dumps(metadata).encode()
        package = rewrite_zip(self.package, self.base / 'changed-skill.zip', changed_skill)
        self.module.update(self.vault, self.state, package)
        self.assertNotEqual(canonical.read_bytes(), original)
        self.assertEqual(mirror.read_bytes(), canonical.read_bytes())
        self.assertEqual(skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        self.module.rollback(self.vault, self.state)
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
        def change(files):
            name = 'template/.agents/skills/beyin/SKILL.md'
            files[name] += b'\nSynthetic next release content.\n'
            manifest = json.loads(files['manifest.json'])
            manifest['files'][name] = hashlib.sha256(files[name]).hexdigest()
            files['manifest.json'] = json.dumps(manifest).encode()
        package = rewrite_zip(self.package, self.base / 'skill.zip', change)
        self.assertEqual(self.module.update(self.vault, self.state, package)['status'], 'updated')
        self.assertNotEqual(original, canonical.read_bytes())
        for mirror in mirrors:
            self.assertTrue(mirror.is_symlink())
            self.assertEqual((mirror / 'SKILL.md').read_bytes(), canonical.read_bytes())
        def drift():
            res = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, self.env)
            self.assertEqual(res.returncode, 0, res.stderr)
            return [row['path'] for row in json.loads(res.stdout)['katman']['degisen_yonetilen']]
        self.assertEqual(drift(), [])
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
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


    def test_update_refreshes_release_cache_and_avoids_stale_ahead_status(self):
        # status() honours BEYIN_UPDATES_OFF; a suite run from a configured shell must not inherit it.
        with clean_environ():
            self._update_refreshes_release_cache()

    def _update_refreshes_release_cache(self):
        spec = importlib.util.spec_from_file_location('beyin_v3_releases', ROOT / 'template/.claude/scripts/beyin_v3_releases.py')
        releases = importlib.util.module_from_spec(spec); spec.loader.exec_module(releases)
        cache_file = self.state / 'release-cache.json'
        old_cache = {
            'schema': 1,
            'checked_at': 1000,
            'attempted_at': 1000,
            'next_check_at': 1000 + 86400,
            'etag': '"old-etag"',
            'release': {
                'release_id': 1,
                'version': '3.0.0',
                'published_at': '2026-09-01T00:00:00Z',
                'release_url': 'https://github.com/avenoxai/avenoxbeyin/releases/tag/v3.0.0',
                'asset_id': 1,
                'asset_name': 'beyin-v3-3.0.0.zip',
                'asset_url': 'https://github.com/avenoxai/avenoxbeyin/releases/download/v3.0.0/beyin-v3-3.0.0.zip',
                'asset_size': 1000,
                'asset_sha256': '00' * 32,
                'checksum_url': None,
            },
            'failures': 0,
        }
        releases.atomic_json(cache_file, old_cache)
        self.module.update(self.vault, self.state, self.package)
        self.assertFalse(cache_file.exists())
        self.assertEqual(releases.status(self.vault, self.state)['status'], 'unknown')
        releases.atomic_json(cache_file, old_cache)
        self.module.rollback(self.vault, self.state)
        self.assertFalse(cache_file.exists())
        fake_meta = {
            'release_id': 2,
            'version': '3.0.1',
            'published_at': '2026-09-10T00:00:00Z',
            'release_url': 'https://github.com/avenoxai/avenoxbeyin/releases/tag/v3.0.1',
            'asset_id': 2,
            'asset_name': 'beyin-v3-3.0.1.zip',
            'asset_url': 'https://github.com/avenoxai/avenoxbeyin/releases/download/v3.0.1/beyin-v3-3.0.1.zip',
            'asset_size': 1000,
            'asset_sha256': '11' * 32,
            'checksum_url': None,
        }
        with patch.object(self.module, '_download_release', return_value=(self.package, '3.0.1', fake_meta, '"etag-301"')):
            self.module.update(self.vault, self.state)
        self.assertTrue(cache_file.exists())
        st = releases.status(self.vault, self.state)
        self.assertEqual(st['status'], 'up_to_date')
        self.assertEqual(st['version'], '3.0.1')
        self.assertEqual(st['current_version'], '3.0.1')

    def test_cache_left_by_an_older_updater_is_not_reported_as_ahead(self):
        # 3.6.0 and 3.7.0 run their own updater, which never touches the cache (#188). The
        # first fixed release must still read the cache it inherits correctly: installed doctor.
        self.module.update(self.vault, self.state, self.package)
        stamped = (self.vault / '.beyin-version').stat().st_mtime
        release = {'release_id': 1, 'version': '3.0.0', 'published_at': '2026-09-01T00:00:00Z',
                   'release_url': 'https://github.com/avenoxai/avenoxbeyin/releases/tag/v3.0.0',
                   'asset_id': 1, 'asset_name': 'beyin-v3-3.0.0.zip',
                   'asset_url': 'https://github.com/avenoxai/avenoxbeyin/releases/download/v3.0.0/beyin-v3-3.0.0.zip',
                   'asset_size': 1000, 'asset_sha256': '00' * 32, 'checksum_url': None}
        cache = self.state / 'release-cache.json'
        def doctor():
            result = run_python(self.vault / 'beyin.py', ['doctor', '--json'], self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
            return json.loads(result.stdout)['updates']
        checked = stamped - 60
        cache.write_text(json.dumps({'schema': 1, 'checked_at': checked, 'attempted_at': checked,
                                     'next_check_at': checked + 86400, 'etag': '"old"', 'release': release, 'failures': 0}))
        self.assertEqual(doctor(), {'status': 'unknown'})
        # A check made after the install that still finds 3.0.0 is a genuine dev install ahead.
        checked = time.time()
        self.assertGreater(checked, stamped)
        cache.write_text(json.dumps({'schema': 1, 'checked_at': checked, 'attempted_at': checked,
                                     'next_check_at': checked + 86400, 'etag': '"old"', 'release': release, 'failures': 0}))
        self.assertEqual(doctor()['status'], 'ahead')

    def test_windows_permission_error_restores_write_mode_during_apply(self):
        file_path = self.vault / 'readonly_file.txt'
        file_path.write_text('new content', encoding='utf-8')
        os.chmod(file_path, stat.S_IREAD)
        journal = {
            'schema': 1,
            'vault': str(self.vault),
            'direction': 'rollback',
            'operations': [
                {
                    'scope': 'vault',
                    'name': 'readonly_file.txt',
                    'old': self.module.encode(b'new content'),
                    'new': self.module.encode(b'restored content')
                }
            ]
        }
        # POSIX replaces a read-only file; Windows refuses (WinError 5). Emulate that refusal so
        # the test fails without proper handling on every platform, not only on the Windows runner.
        original_replace = os.replace
        def windows_replace(source, destination):
            if os.path.exists(destination) and not writable(destination):
                raise PermissionError(13, 'Access is denied', str(destination))
            return original_replace(source, destination)
        with patch.object(self.module.os, 'replace', side_effect=windows_replace):
            self.module._apply(self.vault, self.state, journal)
        self.assertEqual(file_path.read_text(encoding='utf-8'), 'restored content')
        self.assertFalse(writable(file_path), 'the read-only flag is the user\'s lock')

    def test_an_update_run_as_root_keeps_read_only_managed_files_locked(self):
        # `.beyin-version` has no recorded mode, the runtime file has one; `beyin.py` keeps its bytes.
        locked = [self.vault / name for name in ('.beyin-version', '.claude/scripts/beyin_v3.py', 'beyin.py')]
        for path in locked:
            os.chmod(path, stat.S_IREAD)
        with patch.object(self.module.os, 'access', return_value=True), \
                patch.object(sys, 'path', [str(MODULE.parent), *sys.path]):  # root's answer for every file
            plan = self.module.update(self.vault, self.state, self.package, preview=True)
            self.assertEqual(plan['files']['beyin.py'], 'unchanged')  # the lock is no pending change
            self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
            self.assertEqual(self.version(), '3.0.1')
            self.assertEqual([path.name for path in locked if writable(path)], [])
            self.module.rollback(self.vault, self.state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual([path.name for path in locked if writable(path)], [])

    def test_update_and_rollback_keep_a_read_only_managed_file_locked(self):
        version = self.vault / '.beyin-version'
        os.chmod(version, stat.S_IREAD)
        original_replace = os.replace
        def windows_replace(source, destination):
            if os.path.exists(destination) and not writable(destination):
                raise PermissionError(13, 'Access is denied', str(destination))
            return original_replace(source, destination)
        with patch.object(self.module.os, 'replace', side_effect=windows_replace):
            self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
            self.assertEqual(self.version(), '3.0.1')
            self.assertFalse(writable(version))
            self.module.rollback(self.vault, self.state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertFalse(writable(version))


if __name__ == '__main__':
    unittest.main()
