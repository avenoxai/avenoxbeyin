"""An offline package update from start to end: checks, writing, interruption, recovery and rollback."""
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from unittest.mock import patch
import zipfile
from concurrent.futures import ThreadPoolExecutor

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import (ROOT, changed_runtime_release, clean_environ, isolated_env,
                                rewrite_zip, run_installer, run_python, snapshot)

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'
CORE = '.claude/scripts/beyin_v3.py'
sys.path.insert(0, str(MODULE.parent))  # the updater imports its neighbours when it needs them


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_updater():
    return load(MODULE, 'beyin_v3_update_test_subject')


def writable(path):
    """The owner's write bit; os.access answers True to root whatever the mode says."""
    return bool(os.stat(path).st_mode & stat.S_IWRITE)


def windows_replace(source, destination, replace=os.replace):
    """POSIX replaces a read-only file; Windows refuses (WinError 5)."""
    if os.path.exists(destination) and not writable(destination):
        raise PermissionError(13, 'Access is denied', str(destination))
    return replace(source, destination)


def with_file(name, content, version=None):
    """For rewrite_zip: a release with this file and its checksum.

    content: the bytes, or a function that makes them from the old ones."""
    def change(files):
        files[name] = content(files[name]) if callable(content) else content
        manifest = json.loads(files['manifest.json'])
        manifest['files'][name] = hashlib.sha256(files[name]).hexdigest()
        manifest['version'] = version or manifest['version']
        files['manifest.json'] = json.dumps(manifest).encode()
    return change


def with_manifest(**fields):
    """For rewrite_zip: the same files under a manifest with other fields."""
    def change(files):
        files['manifest.json'] = json.dumps(dict(json.loads(files['manifest.json']), **fields)).encode()
    return change


_TEMP = tempfile.gettempdir()  # a run in this process may point it at its own home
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
                    _STAGES = tempfile.TemporaryDirectory(prefix='v3-update-stages-', dir=_TEMP)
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


class UpdateCase(unittest.TestCase):
    """One installation of 3.0.0 for all tests of a class; every test finds it as it was made."""
    @classmethod
    def before_install(cls, vault):
        """What the vault holds when Beyin comes."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-update-test-')
        cls.addClassCleanup(tmp.cleanup)
        base = cls.base = Path(tmp.name)
        cls.vault, cls.state, cls.package = base / 'Synthetic Vault Ölçüm', base / 'runtime', base / 'release.zip'
        cls.vault.mkdir()
        cls.before_install(cls.vault)
        cls.env = isolated_env(base / 'home')
        result = run_installer(cls.vault, cls.state, cls.env, '--version', '3.0.0')
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', errors='replace'))
        cls.note = cls.vault / 'user-note.md'
        cls.note.write_text('Synthetic original user note.\n')
        cls.package.write_bytes(changed_runtime_release())
        cls.prepared, cls.reached = PreparedFolder(base), {}

    def setUp(self):
        self.prepared.restore()
        self.module = load_updater()
        prove_releases_once(self.module)
        self.assertEqual(self.version(), '3.0.0')

    def at(self, name, reach):
        """The whole folder as reach() leaves it: run for the first caller, put back for the next ones."""
        if name in self.reached:
            self.reached[name].restore()
        else:
            self.prepared.restore()
            reach()
            self.reached[name] = PreparedFolder(self.base)

    def updated(self):
        self.at('updated', lambda: self.module.update(self.vault, self.state, self.package))

    def install(self, vault, state, *options):
        """A run of the source installer for the tests that need another one than setUpClass made."""
        result = install_here(vault, state, self.env, '--version', '3.0.0', *options, repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        return result

    def extracted(self):
        folder = self.base / 'extracted'
        with zipfile.ZipFile(self.package) as archive:
            archive.extractall(folder)
        return folder

    def without_probes(self):
        """For a run of the installed beyin.py: an update there does not start its four synthetic commands."""
        sys.path.insert(0, str(self.vault / '.claude/scripts'))
        import beyin_v3_update
        del sys.path[0]
        prove_releases_once(beyin_v3_update)

    def version(self):
        return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

    def files(self):
        return snapshot(self.vault), snapshot(self.state)


class OfflineUpdateTest(UpdateCase):
    def reinstall(self, package, *options, start=run_here):
        result = start(package / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state, *options],
                       package, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_extracted_reinstall_keeps_previous_release_rollback(self):
        core = self.vault / CORE
        original = core.read_bytes()
        self.updated()
        self.assertNotEqual(core.read_bytes(), original)
        package = self.extracted()
        backup = self.state / 'last-update.json'
        backup.write_bytes(b'\xef\xbb\xbf' + backup.read_bytes())  # saved again by a Windows editor
        before = self.files()
        plan = self.reinstall(package, '--plan')
        self.assertEqual(before, self.files())
        self.reinstall(package, start=run_python)
        self.reinstall(package, '--exclude-component', 'launchers')
        backup = json.loads((self.state / 'last-update.json').read_bytes())
        self.assertEqual((backup['from_version'], backup['to_version']), ('3.0.0', '3.0.1'))
        self.assertEqual(plan['preserved_rollback_version'], '3.0.0')
        self.module.rollback(self.vault, self.state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(core.read_bytes(), original)
        self.assertTrue(self.note.exists())

    def test_deleted_files_put_back_by_the_installer_keep_the_way_back(self):
        """A missing stamp is not version 0.0.0: the backup of the previous release stays, and rollback works."""
        package = self.extracted()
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
                self.assertIn('.beyin-version', self.reinstall(package)['restored_deleted'])
                self.assertEqual(self.version(), '3.0.1')
                backup = json.loads((self.state / 'last-update.json').read_bytes())
                self.assertEqual((backup['from_version'], backup['to_version']), ('3.0.0', '3.0.1'))
                self.assertEqual(self.module.rollback(self.vault, self.state),
                                 {'status': 'rolled_back', 'version': '3.0.0'})
                self.assertEqual(files(), before)

    def test_check_and_preview_answer_without_writing(self):
        before = self.files()
        self.assertEqual(self.module.update(self.vault, self.state, self.package, check=True)['status'], 'available')
        result = beyin_here(self.vault, self.env, 'update', '--plan', '--package', str(self.package))
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['status'], 'plan')
        self.assertEqual(report['files'][CORE], 'updated')
        self.assertEqual(report['trust_review_files'], [])
        self.assertEqual(before, self.files())
        same = rewrite_zip(self.package, self.base / 'same.zip', with_manifest(version=self.version()))
        target = self.vault / CORE
        for case in ('edited', 'deleted'):
            with self.subTest(case=case):
                target.write_bytes(target.read_bytes() + b'# local edit\n') if case == 'edited' else target.unlink()
                before = self.files()
                self.assertEqual(self.module.update(self.vault, self.state, same, preview=True)['status'], 'noop')
                for preview in (True, False):
                    with self.assertRaisesRegex(ValueError, 'Reinstall conflict'):
                        self.module.update(self.vault, self.state, self.package, preview=preview)
                self.assertEqual(before, self.files())

    def test_plan_and_apply_refuse_all_conflicts_together(self):
        paths = [f'{root}/skills/{skill}/SKILL.md' for root in ('.agents', '.claude', '.kiro')
                 for skill in ('beyin-doktor', 'beyin-guncelle')]
        for name in paths:
            target = self.vault / name
            target.write_bytes(target.read_bytes() + b'local paragraph\n')
        (self.vault / CORE).unlink()
        manifest = self.state / 'v3-install.json'
        data = json.loads(manifest.read_bytes())
        unmanaged = '.claude/scripts/beyin_v3_triage.py'
        del data['files'][unmanaged]
        manifest.write_text(json.dumps(data), encoding='utf-8')
        (self.vault / unmanaged).write_bytes(b'# user-owned file\n')
        before = self.files()
        for flags in (['--plan'], []):
            with self.subTest(flags=flags):
                result = run_here(self.vault / 'beyin.py', ['--json', 'update', *flags, '--package', self.package],
                                  self.vault, self.env, prepare=self.without_probes)
                self.assertNotEqual(result.returncode, 0)
                error = json.loads(result.stderr)
                self.assertEqual(error['error'], 'ValueError')
                for name in paths:
                    self.assertIn(name + ' (content differs)', error['message'])
                self.assertIn(CORE + ' (deleted)', error['message'])
                self.assertIn('Unmanaged file conflict ' + unmanaged, error['message'])
                self.assertEqual(before, self.files())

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
        rewrite_zip(self.package, self.package, with_file('scripts/beyin_v3.py', b'import time\ntime.sleep(300)\n'))
        before = self.files()
        started = time.monotonic()
        with patch.object(self.module, 'PREFLIGHT_TIMEOUT', 0.5), \
                self.assertRaises(subprocess.TimeoutExpired) as stopped:
            self.module.update(self.vault, self.state, self.package)
        self.assertEqual(stopped.exception.timeout, 0.5)
        self.assertLess(time.monotonic() - started, 240)
        self.assertEqual(self.files(), before)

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

    def test_an_update_is_idempotent_and_rollback_keeps_what_the_user_wrote_around_it(self):
        core, settings, codex, agents, claude = (self.vault / name for name in (
            CORE, '.claude/settings.local.json', '.codex/config.toml', 'AGENTS.md', 'CLAUDE.md'))
        original, old_time = core.read_bytes(), 1500000000.0
        data = json.loads(settings.read_text(encoding='utf-8'))
        data['before_the_update'] = 'Synthetic ölçüm preference'
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        # Saved by a Windows editor: the update writes it back with LF, which is no change of its own.
        codex.write_bytes(codex.read_bytes().replace(b'\n', b'\r\n'))
        for path in (core, settings):
            os.utime(path, (old_time, old_time))

        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
        self.assertEqual(self.version(), '3.0.1')
        self.assertNotEqual(core.read_bytes(), original)
        self.assertEqual(json.loads(settings.read_bytes())['before_the_update'], 'Synthetic ölçüm preference')
        before = snapshot(self.vault)
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'noop')
        self.assertEqual(snapshot(self.vault), before)

        self.note.write_text('User edit after system update.\n')
        data = json.loads(settings.read_text(encoding='utf-8'))
        data['after_the_update'] = 'kept'
        settings.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        codex.write_bytes(codex.read_bytes() + b'\n[mcp_servers.demo]\ncommand = "x"\n')
        codex.chmod(0o600)
        agents.write_bytes(b'# Kendi kural\xc4\xb1m\r\n\r\n' + agents.read_bytes().replace(b'\n', b'\r\n'))
        claude.write_bytes(claude.read_bytes() + b'\nKendi satirim.\n')
        kept = {path: path.read_bytes() for path in (self.note, codex, agents, claude)}
        codex_before, rollback_starts = codex.stat(), time.time() - 5

        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual((core.read_bytes(), core.stat().st_mtime), (original, old_time))
        self.assertEqual({path: path.read_bytes() for path in kept}, kept)
        self.assertEqual((codex.stat().st_mode, codex.stat().st_mtime_ns),
                         (codex_before.st_mode, codex_before.st_mtime_ns))
        data = json.loads(settings.read_text(encoding='utf-8'))
        self.assertEqual(data['before_the_update'], 'Synthetic ölçüm preference')
        self.assertEqual(data['after_the_update'], 'kept')
        # The merged file holds an edit made after the update; an old mtime would hide it.
        self.assertGreater(settings.stat().st_mtime, rollback_starts)

    def update_that_brought_the_index(self, knows=False):
        """An installed update and its passage index; knows: the release before it had one too."""
        state = self.state.resolve()  # as the updater names it: macOS and Windows hand out linked and short temp paths
        index = [state / ('passages.sqlite3' + end) for end in ('', '-journal', '-wal', '-shm')]

        def bring():
            self.updated()
            backup = self.state / 'last-update.json'
            journal = json.loads(backup.read_text(encoding='utf-8'))
            for operation in journal['operations']:
                if operation['name'].endswith('/beyin_v3_passage_store.py') and not knows:
                    operation['old'] = None
            backup.write_text(json.dumps(journal), encoding='utf-8')
            for path in index:
                path.write_bytes(b'words of notes')
        self.at(f'update with an index, known before: {knows}', bring)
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
                (self.vault / '.runtime/beyin_v3_passage_store.py').exists())):
            self.assertEqual(self.module.rollback(self.vault, self.state), {'status': 'rolled_back', 'version': '3.0.0'})
        self.assertEqual([path.exists() for path in index], [False] * 4)
        self.assertFalse(there[0])  # the module that writes it went first

    def test_a_rollback_that_stops_anywhere_leaves_no_index_behind(self):
        """The updater that comes back knows nothing of the index, and it is the one that finishes the rollback."""
        store, updater = (self.vault / f'.claude/scripts/beyin_v3_{name}.py' for name in ('passage_store', 'update'))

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
            shutil.copyfile(ROOT / 'template/.claude/scripts/beyin_v3_passage_store.py', store)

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
                name = '.claude/scripts/beyin_v3_passage_store.py'  # 3.0.0 has one after all: ready for the next update
                shutil.copyfile(ROOT / 'template' / name, self.vault / name)

    def test_a_rollback_names_the_index_it_could_not_take_along(self):
        entry = load(ROOT / 'scripts/beyin_entry.py', 'beyin_entry_rollback_message')
        for status in ('rolled_back', 'recovered'):
            quiet = entry.human_result({'status': status, 'version': '3.33.0'}, 'rollback', '3.34.0')
            self.assertNotIn('Arama dizini', quiet)
            told = entry.human_result({'status': status, 'version': '3.33.0', 'search_index_left': ['/durum/passages.sqlite3']},
                                      'rollback', '3.34.0')
            self.assertTrue(told.startswith(quiet + '\nArama dizini silinemedi'), told)
            self.assertTrue(told.endswith(' /durum/passages.sqlite3'), told)

    def orphaned_flush(self, name, age=7200):
        """The record a stock V2 flush leaves when it dies mid-summary, beside its free lock."""
        legacy = self.vault / '.claude/scripts/.state'
        legacy.mkdir(parents=True, exist_ok=True)
        sentinel = legacy / (name + '.json')
        sentinel.write_bytes(json.dumps({'session_id': name, 'ts': int(time.time()) - age, 'status': 'inflight'}).encode('utf-8'))
        (legacy / (name + '.lock')).write_bytes(b'')
        return sentinel

    def test_update_waits_for_a_recent_flush_sentinel_and_reports_a_dead_one(self):
        # A kept V2 flush that dies mid-summary leaves "inflight" behind; its lock is free all the same.
        left = self.orphaned_flush('flush-example', age=30).read_bytes()
        before = snapshot(self.vault)
        with self.assertRaisesRegex(RuntimeError, r'flush-example\.json; its lock is free here.*60 minutes old'):
            self.module.update(self.vault, self.state, self.package)
        self.assertEqual(self.version(), '3.0.0')
        self.assertEqual(snapshot(self.vault), before)
        self.assertFalse((self.state / 'update-journal.json').exists())
        sentinel = self.orphaned_flush('flush-example')
        self.assertNotEqual(sentinel.read_bytes(), left)
        left = sentinel.read_bytes()
        report = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(report['status'], 'updated')
        self.assertEqual(report['orphaned_legacy_state'], ['.claude/scripts/.state/flush-example.json'])
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(sentinel.read_bytes(), left)

    def test_update_reports_only_what_the_cutover_receipt_does_not_list(self):
        # Nothing ever rewrites a dead sentinel or a stale lock directory: only a later one is news.
        self.vault = self.base / 'Synthetic Vault Devir'
        self.vault.mkdir()
        self.state = self.base / 'runtime-devir'
        self.orphaned_flush('flush-before')
        lock = self.lock_directory('a', days=9)
        installed = json.loads(self.install(self.vault, self.state).stdout)
        recorded = ['.claude/scripts/.state/flush-before.json']
        self.assertEqual(installed['orphaned_legacy_state'], recorded)
        self.assertEqual(installed['stale_legacy_locks'], [lock.relative_to(self.vault).as_posix()])
        receipt = (self.state / 'v2-migration.json').read_bytes()
        self.assertEqual(json.loads(receipt)['orphaned_legacy_state'], recorded)
        self.orphaned_flush('flush-later')
        later = self.lock_directory('b', days=9)
        report = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(report['status'], 'updated')
        self.assertEqual(report['orphaned_legacy_state'], ['.claude/scripts/.state/flush-later.json'])
        self.assertEqual(report['stale_legacy_locks'], [later.relative_to(self.vault).as_posix()])
        self.assertTrue(lock.is_dir() and later.is_dir())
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

    def test_update_message_counts_orphaned_flush_sentinels(self):
        entry = load(ROOT / 'scripts/beyin_entry.py', 'update_test_entry_cli')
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
        memory_db = self.state / 'memory.sqlite3'
        self.assertFalse(memory_db.exists())
        with self.module.locked(self.vault, self.state):
            pass
        self.assertFalse(memory_db.exists())

    def test_update_lock_holds_runtime_writer_lock_for_uri_special_state_paths(self):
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

    def test_interrupted_apply_keeps_old_version_and_recovers_once(self):
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic interruption after first managed replacement')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.module.update(self.vault, self.state, self.package)
        journal = self.state / 'update-journal.json'
        self.assertEqual(self.version(), '3.0.0', 'Version stamp must be the last successful step')
        self.assertEqual(self.note.read_text(), 'Synthetic original user note.\n')
        for arguments in (['update', '--check'], ['update', '--check', '--metadata-only'], ['doctor']):
            probe = beyin_here(self.vault, self.env, '--json', *arguments)
            self.assertEqual(probe.returncode, 0, probe.stderr)
            status = json.loads(probe.stdout)
            if arguments == ['doctor']:
                self.assertEqual(status['status'], 'needs_attention')
                status = status['updates']
            self.assertEqual(status, {'status': 'recovery_required', 'command': 'beyin.py recover'})

        # recover meets the same lock directory rule as update.
        lock = self.lock_directory('a', days=0)
        with self.assertRaisesRegex(RuntimeError, r'legacy writer lock directory in .*is less than 8 days old'):
            self.module.recover(self.vault, self.state)
        lock.rmdir()
        # A managed file that the user edited meanwhile stops it, and stays as the user left it.
        core = self.vault / CORE
        written = core.read_bytes()
        modified = written + b'\n# User edit during recovery window\n'
        core.write_bytes(modified)
        with self.assertRaises(ValueError):
            self.module.recover(self.vault, self.state)
        self.assertEqual(core.read_bytes(), modified)
        self.assertEqual(self.version(), '3.0.0')
        self.assertTrue(journal.exists())
        core.write_bytes(written)
        # The cutover receipt is already on disk, so an edited note must not make recovery impossible.
        self.note.write_text('User edit after the interruption.\n')
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'recovered')
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(self.note.read_text(), 'User edit after the interruption.\n')
        self.assertFalse(journal.exists())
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

    def test_a_damaged_or_foreign_package_is_refused_before_any_write(self):
        core = 'template/.claude/scripts/beyin_v3.py'
        crash = b'raise RuntimeError("SYNTHETIC_PACKAGE_PREFLIGHT_FAILURE")\n'

        def without_checksum(files):
            manifest = json.loads(files['manifest.json'])
            manifest['files']['scripts/beyin_entry.py'] = None
            files['manifest.json'] = json.dumps(manifest).encode()
        cases = (
            ('manifest is a string', lambda files: files.update({'manifest.json': b'"justastring"'}),
             ValueError, 'unsupported package schema'),
            ('manifest is a list', lambda files: files.update({'manifest.json': b'[]'}),
             ValueError, 'unsupported package schema'),
            ('content of another checksum', lambda files: files.update({core: files[core] + b'\n# corrupt\n'}),
             ValueError, 'package checksum mismatch'),
            ('checksum is null', without_checksum, ValueError, 'package checksum mismatch'),
            ('path leads out', with_file('../escaped.txt', b'Synthetic forbidden payload'), ValueError, 'allowlist'),
            ('absolute path', with_file('/absolute.txt', b'Synthetic forbidden payload'), ValueError, 'allowlist'),
            ('a note', with_file('notes/user-note.md', b'Synthetic forbidden payload'), ValueError, 'allowlist'),
            ('syntax error', with_file(core, b'def broken(:\n    pass\n'), SyntaxError, ''),
            ('crash at import', with_file(core, crash), ValueError, 'preflight failed'),
        )
        before = self.files()
        for case, change, error, reason in cases:
            with self.subTest(case=case):
                bad = rewrite_zip(self.package, self.base / 'bad.zip', change)
                with self.assertRaisesRegex(error, reason):
                    self.module.update(self.vault, self.state, bad)
                self.assertEqual(self.files(), before)
        with self.subTest(case='half a download'):
            raw = self.package.read_bytes()
            bad.write_bytes(raw[:len(raw) // 2])
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                self.module.update(self.vault, self.state, bad)
            self.assertEqual(self.files(), before)
        self.assertFalse((self.base / 'escaped.txt').exists())

    def test_rollback_still_refuses_an_edit_inside_the_router_block(self):
        agents = self.vault / 'AGENTS.md'
        self.updated()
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
        # Also a release from before after_update_steps.
        newest = with_manifest(version='3.0.10', after_update_steps=None)
        newer = rewrite_zip(self.package, self.base / 'newer.zip', newest)
        report = self.module.update(self.vault, self.state, newer)
        self.assertEqual(report['status'], 'updated')
        self.assertNotIn('after_update_steps', report)
        older = rewrite_zip(self.package, self.base / 'older.zip', with_manifest(version='3.0.2'))
        with self.assertRaisesRegex(ValueError, 'downgrade'):
            self.module.update(self.vault, self.state, older)
        self.assertEqual(self.version(), '3.0.10')

    def test_the_version_stamp_may_start_with_one_utf8_bom(self):
        stamp = self.vault / '.beyin-version'
        for end in (b'\n', b'\r\n'):
            stamp.write_bytes(b'\xef\xbb\xbf3.34.0' + end)
            self.assertEqual(self.module.current_version(self.vault), '3.34.0')
        stamp.write_bytes(b'\xef\xbb\xbfnot-a-version\n')
        with self.assertRaisesRegex(ValueError, r'\.beyin-version is damaged'):
            self.module.current_version(self.vault)

    def test_unreadable_user_file_is_named_when_it_stops_an_update(self):
        cases = (('.claude/settings.local.json', b'{"model": "x",,}', 'is not valid JSON: .*line 1'),
                 ('.claude/settings.local.json', b'[]', 'is not a JSON object'),
                 ('.codex/hooks.json', b'{', 'is not valid JSON'),
                 ('.agents/hooks.json', b'{"a": "\xfc"}', 'is not UTF-8'),
                 ('AGENTS.md', b'T\xfcrk\xe7e kural\r\n', 'is not UTF-8'))
        for name, broken, reason in cases:
            with self.subTest(name=name, reason=reason):
                path = self.vault / name
                original = path.read_bytes()
                path.write_bytes(broken)
                with self.assertRaisesRegex(ValueError, name.replace('.', r'\.') + ' ' + reason):
                    self.module.update(self.vault, self.state, self.package)
                self.assertEqual((path.read_bytes(), self.version()), (broken, '3.0.0'))
                path.write_bytes(original)
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')

    def test_agents_file_without_our_block_does_not_stop_the_update_when_the_block_is_excluded(self):
        self.install(self.vault, self.state, '--exclude-component', 'agents_block')
        agents = self.vault / 'AGENTS.md'
        agents.write_bytes(b'T\xfcrk\xe7e kural\r\n')
        self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
        self.assertEqual(agents.read_bytes(), b'T\xfcrk\xe7e kural\r\n')

    def test_next_updater_can_wait_for_a_slow_update(self):
        waiting, connect, limits = threading.Event(), sqlite3.connect, []

        def connect_and_tell(path, *args, **options):
            if Path(path).name == 'update-lock.sqlite3':
                limits.append(options.get('timeout', 5))
            return connect(path, *args, **options)

        def acquire():
            waiting.set()
            with self.module.locked(self.vault, self.state):
                return

        with patch.object(self.module.sqlite3, 'connect', connect_and_tell), ThreadPoolExecutor(max_workers=1) as pool:
            with self.module.locked(self.vault, self.state):
                next_writer = pool.submit(acquire)
                self.assertTrue(waiting.wait(5))
                time.sleep(0.5)
                self.assertFalse(next_writer.done())
            next_writer.result(timeout=10)
        self.assertEqual(len(limits), 2)
        self.assertGreater(min(limits), 6)  # longer than the runtime database's five-second busy timeout

    def test_parallel_updates_are_serialized_and_idempotent(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            reports = list(pool.map(lambda _: self.module.update(self.vault, self.state, self.package), range(2)))
        self.assertEqual(sorted(r['status'] for r in reports), ['noop', 'updated'])
        self.assertEqual(self.version(), '3.0.1')
        self.assertEqual(self.note.read_text(), 'Synthetic original user note.\n')

    def test_installed_entrypoint_check_apply_and_rollback(self):
        entry = self.vault / 'beyin.py'
        self.assertTrue(entry.is_file())
        reports = {}
        for arguments, status in [(['update', '--check', '--package', str(self.package)], 'available'),
                                  (['update', '--package', str(self.package)], 'updated'),
                                  (['rollback'], 'rolled_back')]:
            result = run_python(entry, arguments, self.vault, self.env)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
            reports[status] = json.loads(result.stdout)
            self.assertEqual(reports[status]['status'], status)
        self.assertEqual(self.version(), '3.0.0')
        step, = [row for row in reports['updated']['after_update_steps'] if row['id'] == 'restart-hermes-backend']
        self.assertNotIn('command', step)
        self.assertIn('yeniden başlat', step['text'])

    def test_installed_skills_name_no_document_the_vault_does_not_have(self):
        self.assertFalse((self.vault / 'docs').exists())
        for store in ('.agents', '.claude'):
            skill = (self.vault / store / 'skills/beyin-doktor/SKILL.md').read_text(encoding='utf-8')
            for path in ('PI.md', 'OPENBOT.md', 'PREFERENCES.md'):
                self.assertNotIn(f'`docs/v3/{path}`', skill)

    def test_after_update_steps_follow_their_conditions(self):
        steps = [{'id': name, 'text': 'Step ' + name, 'condition': condition} for name, condition in (
            ('always', 'always'), ('yakala', 'yakala_installed'), ('git', 'vault_in_git'),
            ('trust', 'trust_review_required'), ('up', 'file_exists:../release.zip'),
            ('absolute', 'file_exists:/etc/passwd'),
            ('backslash', 'file_exists:foo\\bar'), ('file', 'file_exists:user-note.md'))]
        change = with_file('after-update.json', json.dumps(steps).encode())
        package = rewrite_zip(self.package, self.base / 'steps.zip', change)
        report = self.module.update(self.vault, self.state, package)
        self.assertEqual(report['status'], 'updated')
        self.assertEqual([step['id'] for step in report['after_update_steps']], ['always', 'file'])
        self.module.rollback(self.vault, self.state)
        (self.state / 'yakala.json').write_text('{}', encoding='utf-8')
        (self.vault / '.git').mkdir()
        report = self.module.update(self.vault, self.state, package)
        self.assertEqual([step['id'] for step in report['after_update_steps']], ['always', 'yakala', 'git', 'file'])

    def test_shipped_hermes_step_follows_the_hermes_exclusion(self):
        # The group excludes Hermes too; another adapter's exclusion does not.
        for number, excluded in enumerate((['adapters/hermes'], ['adapters'], ['adapters/kiro']), start=2):
            with self.subTest(excluded=excluded):
                (self.vault / '.beyin-exclusions.json').write_text(
                    json.dumps({'excluded_components': excluded}), encoding='utf-8')
                package = rewrite_zip(self.package, self.base / 'next.zip', with_manifest(version=f'3.0.{number}'))
                with patch.dict(os.environ, self.env, clear=True), patch.dict(sys.modules), \
                        patch.object(sys, 'path', list(sys.path)):  # a step's condition may import from the vault
                    result = self.module.update(self.vault, self.state, package)
                self.assertEqual(result['status'], 'updated')
                ids = [row['id'] for row in result.get('after_update_steps', [])]
                self.assertIn('local-skill-additions', ids)
                self.assertEqual('restart-hermes-backend' in ids, excluded == ['adapters/kiro'])

    def test_human_result_formatting_for_after_update_steps(self):
        entry = load(ROOT / 'scripts/beyin_entry.py', 'update_steps_entry_cli')
        steps = [{'id': 'step-1', 'text': 'Run migration command', 'command': 'python3 migrate.py'},
                 {'id': 'step-2', 'text': 'Check docs'}]
        output = entry.human_result({'status': 'updated', 'from_version': '3.0.0', 'version': '3.0.1',
                                     'after_update_steps': steps}, 'update')
        self.assertIn('Güncelleme sonrası adımlar:', output)
        self.assertIn('Run migration command (python3 migrate.py)', output)
        self.assertIn('Check docs', output)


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


    def release_with_a_changed_skill(self):
        name = 'template/.agents/skills/beyin/SKILL.md'
        return rewrite_zip(self.package, self.base / 'changed-skill.zip',
                           with_file(name, lambda old: old + b'\nSynthetic next release content.\n'))

    def test_rollback_restores_bundled_skill_copies_after_mirror_state_advances(self):
        canonical = self.vault / '.agents/skills/beyin/SKILL.md'
        mirror = self.vault / '.claude/skills/beyin/SKILL.md'
        self.assertFalse(mirror.is_symlink(), 'Exercise Windows-style physical copy reconciliation')
        original = canonical.read_bytes()
        skills = load(ROOT / 'template/.claude/scripts/beyin_v3_skills.py', 'product_copy_skills')
        self.assertEqual(skills.sync_skills(self.vault, self.state, mode='copy')['conflicts'], [])
        self.module.update(self.vault, self.state, self.release_with_a_changed_skill())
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
        package = self.release_with_a_changed_skill()
        self.assertEqual(self.module.update(self.vault, self.state, package)['status'], 'updated')
        self.assertNotEqual(original, canonical.read_bytes())
        for mirror in mirrors:
            self.assertTrue(mirror.is_symlink())
            self.assertEqual((mirror / 'SKILL.md').read_bytes(), canonical.read_bytes())

        def drift():
            return [row['path'] for row in self.doctor()['katman']['degisen_yonetilen']]
        self.assertEqual(drift(), [])
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(canonical.read_bytes(), original)
        self.assertEqual(drift(), [])
        for mirror in mirrors:
            self.assertTrue(mirror.is_symlink())
        canonical.write_bytes(original + b'\nSynthetic local change.\n')
        self.assertLessEqual({'.agents/skills/beyin/SKILL.md', '.kiro/skills/beyin/SKILL.md'}, set(drift()))
        canonical.write_bytes(original)
        physical = mirrors[0]
        physical.unlink()
        physical.mkdir()
        (physical / 'SKILL.md').write_bytes(original + b'\nPhysical mirror edit.\n')
        self.assertEqual(drift(), ['.claude/skills/beyin/SKILL.md'])

    def doctor(self):
        result = beyin_here(self.vault, self.env, 'doctor', '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def release_cache(self, version, checked):
        """What a check at this time saved about the newest release."""
        page = 'https://github.com/avenoxai/avenoxbeyin/releases'
        name = f'beyin-v3-{version}.zip'
        return {'schema': 1, 'checked_at': checked, 'attempted_at': checked, 'next_check_at': checked + 86400,
                'etag': '"etag"', 'failures': 0, 'release': {
                    'release_id': 1, 'version': version, 'published_at': '2026-09-01T00:00:00Z',
                    'release_url': f'{page}/tag/v{version}', 'asset_id': 1, 'asset_name': name,
                    'asset_url': f'{page}/download/v{version}/{name}', 'asset_size': 1000,
                    'asset_sha256': '00' * 32, 'checksum_url': None}}


    def test_update_refreshes_release_cache_and_avoids_stale_ahead_status(self):
        releases = load(ROOT / 'template/.claude/scripts/beyin_v3_releases.py', 'beyin_v3_releases')
        cache_file, old_cache = self.state / 'release-cache.json', self.release_cache('3.0.0', 1000)
        with clean_environ():  # status() honours BEYIN_UPDATES_OFF
            releases.atomic_json(cache_file, old_cache)
            self.module.update(self.vault, self.state, self.package)
            self.assertFalse(cache_file.exists())
            self.assertEqual(releases.status(self.vault, self.state)['status'], 'unknown')
            releases.atomic_json(cache_file, old_cache)
            self.module.rollback(self.vault, self.state)
            self.assertFalse(cache_file.exists())
            downloaded = self.package, '3.0.1', self.release_cache('3.0.1', 0)['release'], '"etag-301"'
            with patch.object(self.module, '_download_release', return_value=downloaded):
                self.module.update(self.vault, self.state)
            self.assertTrue(cache_file.exists())
            status = releases.status(self.vault, self.state)
        self.assertEqual(status['status'], 'up_to_date')
        self.assertEqual((status['version'], status['current_version']), ('3.0.1', '3.0.1'))

    def test_cache_left_by_an_older_updater_is_not_reported_as_ahead(self):
        # 3.6.0 and 3.7.0 never touch the cache: the release they install inherits what they saved.
        self.updated()
        stamped = (self.vault / '.beyin-version').stat().st_mtime
        cache = self.state / 'release-cache.json'
        cache.write_text(json.dumps(self.release_cache('3.0.0', stamped - 60)))
        self.assertEqual(self.doctor()['updates'], {'status': 'unknown'})
        # A check made after the install that still finds 3.0.0 is a genuine dev install ahead.
        checked = time.time()
        self.assertGreater(checked, stamped)
        cache.write_text(json.dumps(self.release_cache('3.0.0', checked)))
        self.assertEqual(self.doctor()['updates']['status'], 'ahead')

    def test_windows_permission_error_restores_write_mode_during_apply(self):
        file_path = self.vault / 'readonly_file.txt'
        file_path.write_text('new content', encoding='utf-8')
        os.chmod(file_path, stat.S_IREAD)
        operation = {'scope': 'vault', 'name': 'readonly_file.txt', 'old': self.module.encode(b'new content'),
                     'new': self.module.encode(b'restored content')}
        journal = {'schema': 1, 'vault': str(self.vault), 'direction': 'rollback', 'operations': [operation]}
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

    def test_rollback_leaves_files_nobody_edited_as_they_were_before_the_update(self):
        stamp, config = self.vault / '.beyin-version', self.vault / '.codex/config.toml'
        os.chmod(stamp, stat.S_IREAD)
        original = config.read_bytes().replace(b'\n', b'\r\n')
        config.write_bytes(original)
        with patch.object(self.module.os, 'replace', side_effect=windows_replace):
            self.assertEqual(self.module.update(self.vault, self.state, self.package)['status'], 'updated')
            self.assertEqual(self.version(), '3.0.1')
            self.assertFalse(writable(stamp))
            self.module.rollback(self.vault, self.state)
        self.assertEqual(self.version(), '3.0.0')
        self.assertFalse(writable(stamp))
        self.assertEqual(config.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
