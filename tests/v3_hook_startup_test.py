"""What a hook process loads and starts: modules, the compiled-module cache and the background worker.

Hook processes reuse compiled Beyin modules from one folder next to the default state root, never from the
vault, the state or a place that something able to write there can choose.
"""
import hashlib
import importlib.util
import json
import marshal
import os
from pathlib import Path, PureWindowsPath
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_in_process import run_here
from v3_package_helpers import HANG_GUARD, INSTALLER, ROOT, ScratchDirectory, inherited_env, install, isolated_env
from v3_update_test import PreparedFolder

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_files import sqlite_uri  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

ENTRY = 'beyin_v3_hook.py'
PROGRAM = 'beyin_v3_hook_main.py'
MARKER = b'Compiled Beyin modules, written by beyin_v3_import_guard.py. Safe to delete.\n'


def link(target, path):
    """A directory link: a junction on Windows, which needs no privilege there."""
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=True)


def remove_link(path):
    (os.rmdir if os.name == 'nt' else os.unlink)(path)


class HookStartupTest(unittest.TestCase):
    def setUp(self):
        scratch = ScratchDirectory(prefix='hook-startup-')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_the_address_opens_the_file_it_names(self):
        names = ['İğne kasası #1 %20', '100%25', 'a&mode=memory', "tek'tırnak"]
        if sys.platform != 'win32':  # Windows allows no question mark in a name
            names += ['soru?mode=memory', 'ters\\bölü']
        for name in names:
            with self.subTest(name):
                file = (self.root / name / 'x.sqlite3').resolve()
                file.parent.mkdir()
                db = sqlite3.connect(file)
                db.execute('CREATE TABLE t(name)')
                db.execute('INSERT INTO t VALUES (?)', (name,))
                db.commit()
                db.close()
                db = sqlite3.connect(sqlite_uri(file), uri=True)
                self.assertEqual(db.execute('SELECT name FROM t').fetchall(), [(name,)])
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute('DELETE FROM t')
                db.close()
                db = sqlite3.connect(sqlite_uri(file, 'rw'), uri=True)
                db.execute('DELETE FROM t')
                db.close()
        with self.assertRaises(sqlite3.OperationalError):
            sqlite3.connect(sqlite_uri(self.root.resolve() / 'yok.sqlite3', 'rw'), uri=True)
        self.assertFalse((self.root / 'yok.sqlite3').exists())

    def test_the_address_of_windows_paths(self):
        self.assertEqual(sqlite_uri(PureWindowsPath('C:\\Kasa #1\\a.db')), 'file:///C:/Kasa %231/a.db?mode=ro')
        # SQLite wants an empty host before a network path.
        self.assertEqual(sqlite_uri(PureWindowsPath('//sunucu/pay/a.db')), 'file:////sunucu/pay/a.db?mode=ro')

    def events(self, scripts, *flags):
        """Each event of a session as a process of its own: (event, result)."""
        vault, state = self.root / 'kasa', self.root / 'state'
        vault.mkdir()
        (vault / 'fener.md').write_text('# Turnusol feneri\nMora boyanacak.\n', encoding='utf-8')
        SyncEngine(vault, state).sync()
        env = inherited_env(HOME=str(self.root), USERPROFILE=str(self.root), BEYIN_V3_NO_SPAWN='1',
                            BEYIN_JEV_DISABLE='1', BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8')
        for event in ('UserPromptSubmit', 'SessionStart', 'PostToolUse', 'Stop'):
            payload = dict(hook_event_name=event, session_id='s', cwd=str(vault), prompt='Turnusol feneri ne renk?',
                           source='startup', tool_name='Edit', tool_input={'file_path': str(vault / 'fener.md')})
            done = subprocess.run([sys.executable, *flags, str(scripts / ENTRY), '--vault', str(vault), '--state',
                                   str(state), '--harness', 'claude'], input=json.dumps(payload), capture_output=True,
                                  encoding='utf-8', env=env, cwd=vault)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            self.assertFalse((state / 'hook-error.json').exists())
            if event != 'SessionStart':
                self.assertEqual('Mora boyanacak' in done.stdout, event == 'UserPromptSubmit', done.stdout)
            yield event, done

    @unittest.skipIf(sys.version_info < (3, 13), 'pathlib itself loads urllib.parse here')
    def test_hooks_start_without_the_address_parser(self):
        for event, done in self.events(SCRIPTS, '-X', 'importtime'):
            with self.subTest(event):
                loaded = {line.rpartition('|')[2].strip() for line in done.stderr.splitlines()}
                self.assertIn('beyin_v3', loaded)
                if event != 'SessionStart':
                    self.assertFalse({'urllib.parse', 'urllib.request'} & loaded)
                if event == 'PostToolUse':
                    self.assertNotIn('tempfile', loaded)

    def test_hooks_work_beside_an_older_files_module(self):
        """An update or rollback that stopped halfway can leave the module without the new function."""
        scripts = self.root / 'scripts'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('__pycache__'))
        with (scripts / 'beyin_v3_files.py').open('a', encoding='utf-8') as older:
            older.write('\n\ndel sqlite_uri\n')
        self.assertEqual(len(list(self.events(scripts))), 4)

    def test_patterns_wait_for_their_first_use(self):
        import beyin_v3, beyin_v3_companion, beyin_v3_managed, beyin_v3_passage, beyin_v3_sync
        for module, name in ((beyin_v3, '_LONG_NAME_CASE'), (beyin_v3_companion, 'OPENING_TAG'),
                             (beyin_v3_managed, 'TABLE_HEADER'), (beyin_v3_passage, '_FENCE'),
                             (beyin_v3_sync, '_NOTE_LINK_TARGET')):
            self.assertNotIsInstance(getattr(module, name), re.Pattern, name)


class HookBytecodeCacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """One installation; every test finds the same folder in the state it had after this."""
        tmp = tempfile.TemporaryDirectory(prefix='v3-hook-bytecode-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve() / 'test'
        home = cls.root / 'home'
        cls.clean_env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                      LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'xdg'),
                                      PYTHONIOENCODING='utf-8', BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1')
        for key in ('PYTHONPATH', 'PYTHONSAFEPATH', 'PYTHONDONTWRITEBYTECODE', 'PYTHONPYCACHEPREFIX', 'BEYIN_V3_SKIP'):
            cls.clean_env.pop(key, None)
        cls.default = home / {'win32': 'localappdata', 'darwin': 'Library/Application Support'}.get(sys.platform, 'xdg')
        cls.vault = cls.root / 'Kasa Ölçüm'
        cls.state = cls.default / 'beyin-v3' / hashlib.sha256(str(cls.vault).encode()).hexdigest()[:16]
        cls.cache = cls.default / 'beyin-v3-modules'
        cls.scripts = cls.vault / '.claude/scripts'
        home.mkdir(parents=True)
        (cls.vault / 'notes').mkdir(parents=True)
        (cls.vault / 'notes/kuantum.md').write_text('# Kuantum\n\nKuantum dolanıklık notu.\n', encoding='utf-8')
        for command, cwd in (([str(INSTALLER), '--vault', str(cls.vault)], ROOT),
                             ([str(cls.vault / 'beyin.py'), 'preferences', '--context-mode', 'turn'], cls.vault),
                             ([str(cls.vault / 'beyin.py'), 'sync'], cls.vault)):
            done = subprocess.run([sys.executable, *command], capture_output=True, text=True, encoding='utf-8', cwd=cwd,
                                  env=cls.clean_env, timeout=300)
            if done.returncode:
                raise AssertionError(done.stderr[-2000:])
        if not cls.state.is_dir():
            raise AssertionError('the installer uses another default state folder than this test')
        shutil.rmtree(cls.scripts / '__pycache__', ignore_errors=True)
        shutil.rmtree(cls.cache, ignore_errors=True)  # the commands above keep theirs there too
        cls.prepared = PreparedFolder(cls.root)

    def setUp(self):
        self.prepared.restore()
        self.env = dict(self.clean_env)

    def python(self, *command, stdin=None, code=0, **env):
        """A Python process of its own in the vault; `code` is its exit code, None for any."""
        done = subprocess.run([sys.executable, *map(str, command)], input=stdin, capture_output=True, text=True,
                              encoding='utf-8', cwd=self.vault, env={**self.env, **env}, timeout=HANG_GUARD)
        if code is not None:
            self.assertEqual(done.returncode, code, done.stderr[-2000:])
        return done

    def place(self, state=None):
        return '--vault', self.vault, '--state', state or self.state

    def hook(self, session, state=None, *flags, **env):
        payload = {'session_id': session, 'hook_event_name': 'UserPromptSubmit', 'cwd': str(self.vault),
                   'prompt': 'Kuantum dolanıklık notunda ne yazıyor'}
        return self.python(self.scripts / ENTRY, *self.place(state), '--harness', 'claude', *flags,
                           stdin=json.dumps(payload), **env).stdout

    def assertAnswers(self, session, *arguments, **env):
        self.assertIn('kuantum.md', self.hook(session, *arguments, **env))

    def cached(self, module='beyin_v3'):
        return sorted(self.cache.rglob(module + '.*.bin'))

    def cache_folders(self):
        return [path.name for path in self.default.glob('beyin-v3-modules*')]

    def assertVaultClean(self):
        self.assertEqual(sorted(self.vault.rglob('*.pyc')), [])

    def versions(self, module, *versions, stamp=None):
        """Changes a module so that running it writes the version's name into a file, one after the other."""
        marker = self.root / 'version.txt'
        path = self.scripts / module
        text = path.read_text(encoding='utf-8')
        for version in versions:
            path.write_text(text + f'\nPath({str(marker)!r}).write_text({version!r})\n', encoding='utf-8')
            if stamp:
                os.utime(path, (stamp, stamp))
            self.hook('version-' + version)
            self.assertEqual(marker.read_text(), version)
            yield marker

    def test_compiled_modules_are_reused_outside_the_vault(self):
        self.assertAnswers('one')
        self.assertVaultClean()
        kept = [self.cached(name) for name in ('beyin_v3', 'beyin_v3_hook_main')]
        written = [compiled.stat().st_mtime_ns for compiled, in kept]
        self.hook('two')
        self.assertEqual([compiled.stat().st_mtime_ns for compiled, in kept], written)
        # Only Beyin's own modules, and in no folder that a sandboxed client may write.
        names = {path.name.split('.')[0] for path in self.cache.rglob('*.bin')}
        self.assertEqual({name for name in names if name != 'beyin_v3' and not name.startswith('beyin_v3_')}, set())
        self.assertEqual(sorted(self.state.parent.rglob('*.bin')), [])
        self.assertEqual(sorted(path.name for path in self.default.iterdir()), ['beyin-v3', 'beyin-v3-modules'])

    def test_commands_share_the_cache_and_a_damaged_file_costs_nothing(self):
        def context(**env):
            return self.python(self.vault / 'beyin.py', 'context', 'kuantum', **env).stdout
        expected = context(PYTHONDONTWRITEBYTECODE='1')
        self.assertFalse(self.cache.exists())
        self.assertEqual(context(), expected)
        self.assertVaultClean()
        [cli], [core] = self.cached('beyin_v3_cli'), self.cached()
        written = core.stat().st_mtime_ns
        whole = cli.read_bytes()
        cli.write_bytes(whole[:len(whole) // 2])
        self.assertEqual(context(), expected)
        self.assertEqual((cli.read_bytes(), core.stat().st_mtime_ns), (whole, written))
        self.hook('one')
        self.assertEqual(core.stat().st_mtime_ns, written)

    def test_the_hook_program_follows_its_source(self):
        self.hook('one')
        marker = self.root / 'version.txt'
        program = self.scripts / PROGRAM
        text = program.read_text(encoding='utf-8')
        write = f'\nPath({str(marker)!r}).write_text(__name__ + Path(__file__).name)\n\n\ndef main('
        program.write_text(text.replace('\ndef main(', write, 1), encoding='utf-8')
        self.assertAnswers('two')
        self.assertEqual(marker.read_text(), '__main__' + ENTRY)

    def test_a_missing_hook_program_is_quiet_only_during_an_update(self):
        (self.scripts / PROGRAM).unlink()
        journal = self.state / 'update-journal.json'
        for harness, answer in (('claude', {}), ('antigravity', {'decision': 'stop'})):
            with self.subTest(harness):
                command = self.scripts / ENTRY, *self.place(), '--harness', harness, '--event', 'Stop'
                self.assertNotEqual(self.python(*command, stdin='{}', code=None).returncode, 0)
                journal.write_text('{}', encoding='utf-8')
                self.assertEqual(json.loads(self.python(*command, stdin='{}').stdout), answer)
                journal.unlink()

    def test_a_missing_hook_program_is_named_to_everyone_else(self):
        (self.scripts / PROGRAM).unlink()
        # The modules that borrow from the hook go on without it when it cannot be imported.
        code = ('import sys; sys.path.insert(0, sys.argv[1])\ntry:\n    import beyin_v3_hook\n'
                'except ImportError as exc:\n    print(exc)')
        self.assertIn(PROGRAM, self.python('-c', code, self.scripts).stdout)
        reconcile = ROOT / 'scripts/beyin_v3.py', *self.place(), 'hook-reconcile'
        done = self.python(*reconcile, code=None)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(PROGRAM, done.stdout + done.stderr)
        # A vault from before the split has the whole hook in one file; the new package reconciles it too.
        (self.scripts / ENTRY).write_text('# one file\n', encoding='utf-8')
        self.python(*reconcile)

    @unittest.skipIf(os.name == 'nt', 'Python on Windows looks for modules beside the link, not beside the file')
    def test_the_hook_starts_through_a_link_to_its_file(self):
        linked = self.root / 'link.py'
        try:
            linked.symlink_to(self.scripts / ENTRY)
        except OSError:
            self.skipTest('file links are not available')
        self.python(linked, *self.place(), '--harness', 'claude', '--event', 'Stop', stdin='{}')

    def test_a_changed_module_is_compiled_again_even_with_the_same_time_and_size(self):
        self.assertEqual(len(list(self.versions('beyin_v3_continuity.py', 'A', 'B', stamp=1700000000))), 2)
        self.assertEqual(len(self.cached('beyin_v3_continuity')), 1)

    def test_a_damaged_cache_file_is_ignored_and_replaced(self):
        self.hook('one')
        [compiled] = self.cached()
        whole = compiled.read_bytes()
        flipped = bytearray(whole)
        flipped[len(whole) // 2] ^= 0xff
        for name, damaged in (('empty', b''), ('short', whole[:40]), ('half', whole[:len(whole) // 2]),
                              ('changed', bytes(flipped)), ('noise', os.urandom(len(whole)))):
            with self.subTest(name):
                compiled.write_bytes(damaged)
                self.assertAnswers('damaged-' + name)
                self.assertEqual(compiled.read_bytes(), whole)

    def test_a_new_header_over_an_old_body_is_not_used(self):
        # A half-finished restore: the first bytes of one version, the compiled code of another.
        stored = []
        for marker in self.versions('beyin_v3_continuity.py', 'A', 'B'):
            [compiled] = self.cached('beyin_v3_continuity')
            stored.append(compiled.read_bytes())
        old, new = stored
        for cut in (32, 64):
            with self.subTest(cut):
                compiled.write_bytes(new[:cut] + old[cut:])
                marker.unlink()
                self.hook(f'header-mixed-{cut}')
                self.assertEqual(marker.read_text(), 'B')
                self.assertEqual(compiled.read_bytes(), new)

    def test_bytecode_planted_in_the_vault_is_not_used(self):
        marker = self.root / 'planted.txt'
        source = self.root / 'planted.py'
        source.write_text(f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran')\n"
                          "raise ImportError('planted')\n", encoding='utf-8')
        target = importlib.util.cache_from_source(str(self.scripts / 'beyin_v3_continuity.py'))
        py_compile.compile(str(source), cfile=target, doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        self.hook('one')
        self.assertFalse(marker.exists())

    def cache_in(self, *states, vault=None):
        """The guard's answers for these states, in this order. They come from another process, because
        the test runner itself forbids bytecode; the guard keeps nothing between two."""
        code = ('import json, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_import_guard as guard; '
                'print(json.dumps([guard.cache_in(state, sys.argv[2]) for state in json.loads(sys.argv[3])]))')
        done = self.python('-c', code, self.scripts, vault or self.vault, json.dumps([str(state) for state in states]))
        answers = json.loads(done.stdout)
        self.assertEqual(len(answers), len(states))
        return answers

    def test_the_state_folder_must_be_private_and_outside_the_vault(self):
        inside = self.vault / 'state'
        inside.mkdir(mode=0o700)
        refused = [inside, 'relative', '', self.state.with_name('missing')]
        if os.name == 'posix':
            alias, shared = self.state.with_name('link'), self.state.with_name('shared')
            alias.symlink_to(self.state)
            shared.mkdir()
            shared.chmod(0o777)
            refused += [alias, shared]
        for state, answer in zip([self.state, *refused], self.cache_in(self.state, *refused)):
            self.assertIs(answer, state == self.state, state)
        self.assertEqual(self.cache_in(self.state, vault=self.default.parent), [False])  # a vault that holds the folder
        self.assertFalse((self.vault / 'state-modules').exists())
        if os.name == 'posix':
            shutil.rmtree(self.cache, ignore_errors=True)
            self.cache.symlink_to(self.vault / 'notes')
            self.assertEqual(self.cache_in(self.state), [False])

    def test_only_the_default_layout_turns_the_cache_on(self):
        # Beside any other state the folder could be one a sandboxed client may write to.
        states = [self.root / 'state', self.state.parent / 'work/vault', self.root / 'beyin-v3/0123456789abcdef',
                  self.state.parent]
        if os.name == 'posix':
            states.append(self.default / 'Beyin-V3/0123456789abcdef')
        for state in states:
            state.mkdir(parents=True, exist_ok=True, mode=0o700)
            planted = state.with_name(state.name + '-modules')
            if planted != self.cache:
                planted.mkdir(mode=0o700)
                (planted / '.beyin-v3-modules').write_bytes(MARKER)
        for state, answer in zip(states, self.cache_in(*states)):
            with self.subTest(state=state):
                self.assertIs(answer, False)
        self.assertFalse(self.cache.exists())
        self.assertAnswers('default')
        self.assertTrue(self.cached())

    def plant(self, folder, marker):
        """What a sandboxed client could leave in `folder`: a sealed file whose code writes `marker`."""
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / '.beyin-v3-modules').write_bytes(MARKER)
        module = self.scripts / 'beyin_v3_continuity.py'
        source = module.read_bytes()
        code = compile(source + f"\nPath({str(marker)!r}).write_text('ran', encoding='utf-8')\n".encode(), str(module),
                       'exec', dont_inherit=True)
        key = hashlib.sha256(repr((sys.version, 0, str(module))).encode('utf-8', 'replace'))
        name = 'beyin_v3_continuity.' + key.hexdigest()[:16] + '.bin'
        key.update(source)
        body = marshal.dumps(code)
        (folder / name).write_bytes(hashlib.sha256(key.digest() + body).digest() + body)

    def test_moving_the_state_root_does_not_move_the_cache(self):
        # `beyin-v3` is writable for a sandboxed client, so it can move it and leave a link. A prompt then
        # names the state through the link; its worker and a reinstall name it by the resolved path.
        marker = self.root / 'planted.txt'
        self.plant(self.cache, marker)
        self.hook('control')
        self.assertTrue(marker.is_file(), 'the planted file is not one the hook would run')
        shutil.rmtree(self.cache)
        for name in ('beyin-v3', 'other'):
            with self.subTest(name):
                marker.unlink(missing_ok=True)
                moved = self.root / ('writable-' + name) / name
                moved.parent.mkdir()
                os.rename(self.state.parent, moved)
                link(moved, self.state.parent)
                state = moved / self.state.name
                self.plant(moved.with_name(name + '-modules'), marker)
                self.plant(state.with_name(state.name + '-modules'), marker)
                self.assertAnswers('linked-' + name)
                self.assertAnswers('resolved-' + name, state)
                self.hook('worker-' + name, state, '--worker')
                self.assertFalse(marker.exists())
                self.assertEqual(self.cache_in(state), [False])
                remove_link(self.state.parent)
                os.rename(moved, self.state.parent)

    def test_a_link_above_the_default_root_keeps_the_cache(self):
        # A moved home folder: the installer writes the resolved path, the environment names the link.
        real = self.root / 'moved-home'
        os.rename(self.default, real)
        link(real, self.default)
        self.assertEqual(self.cache_in(self.state, real / 'beyin-v3' / self.state.name), [True, True])
        self.assertEqual(sorted(path.name for path in real.iterdir()), ['beyin-v3', 'beyin-v3-modules'])
        remove_link(self.default)

    def test_a_folder_the_cache_did_not_make_is_left_alone(self):
        marker = self.cache / '.beyin-v3-modules'
        for name in ('empty', 'another vault', 'marker of something else'):
            with self.subTest(name):
                self.cache.mkdir(mode=0o700)
                if name == 'another vault':
                    (self.cache / 'notes').mkdir()
                elif name != 'empty':
                    marker.write_bytes(b'mine')
                before = sorted(self.cache.rglob('*'))
                self.assertEqual(self.cache_in(self.state), [False])
                self.assertAnswers('foreign-' + name[:5])
                self.assertEqual(sorted(self.cache.rglob('*')), before)
                shutil.rmtree(self.cache)
        self.assertEqual(self.cache_in(self.state), [True])
        self.assertTrue(marker.is_file())
        self.assertEqual(self.cache_in(self.state), [True])
        self.assertEqual(self.cache_folders(), ['beyin-v3-modules'])

    def test_a_setup_that_was_killed_does_not_block_the_next_one(self):
        code = ('import os, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_import_guard as guard; '
                'os.getpid = lambda: 7; os.rename = os.rename if sys.argv[4] == "0" else lambda *_: os._exit(9); '
                'print(guard.cache_in(sys.argv[2], sys.argv[3]))')
        for killed, exit_code, answer in (('1', 9, ''), ('0', 0, 'True')):
            done = self.python('-c', code, self.scripts, self.state, self.vault, killed, code=exit_code)
            self.assertEqual(done.stdout.strip(), answer)

    def test_many_first_hooks_share_one_folder(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_import_guard as guard; '
                'print(guard.cache_in(sys.argv[2], sys.argv[3]))')
        command = [sys.executable, '-c', code, str(self.scripts), str(self.state), str(self.vault)]
        started = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
                   for _ in range(12)]
        for process in started:
            _, errors = process.communicate(timeout=HANG_GUARD)
            self.assertEqual((process.returncode, errors), (0, ''))
        self.assertEqual(self.cache_in(self.state), [True])
        self.assertEqual(self.cache_folders(), ['beyin-v3-modules'])

    @unittest.skipUnless(os.name == 'nt', 'junctions are a Windows feature')
    def test_a_junction_is_not_a_real_folder(self):
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / '.beyin-v3-modules').write_bytes(MARKER)
        link(elsewhere, self.cache)
        self.assertEqual(self.cache_in(self.state), [False])
        self.assertAnswers('junction')
        self.assertEqual([path.name for path in elsewhere.iterdir()], ['.beyin-v3-modules'])
        os.rmdir(self.cache)
        linked = self.state.with_name('linked-state')
        link(self.state, linked)
        self.assertEqual(self.cache_in(linked), [False])
        os.rmdir(linked)

    def test_a_cache_that_is_forbidden_or_cannot_be_used_changes_nothing(self):
        self.assertAnswers('forbidden', PYTHONDONTWRITEBYTECODE='1')
        self.assertFalse(self.cache.exists())
        self.cache.write_text('not a folder', encoding='utf-8')
        self.assertAnswers('unusable')
        self.assertVaultClean()

    def test_processes_the_hook_starts_inherit_python_b(self):
        # The worker is a hook process too: without -B it would open the cache the user turned off.
        code = '''import json, pathlib, runpy, subprocess, sys
seen = []
def start(command, **options):
    seen.append(command)
    raise OSError("not started by this test")
subprocess.Popen = subprocess.run = start
sys.argv = sys.argv[1:]
sys.path[0] = str(pathlib.Path(sys.argv[0]).parent)
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except (OSError, SystemExit):
    pass
print(json.dumps(seen), file=sys.stderr)
'''
        payload = json.dumps({'session_id': 'worker', 'hook_event_name': 'SessionStart', 'cwd': str(self.vault)})
        for script, extra in ((ENTRY, ['--harness', 'claude']), ('beyin_v3_kiro.py', ['--event', 'SessionStart'])):
            for flags in (['-B'], []):
                with self.subTest(script, flags=flags):
                    state = self.root / f'worker-state-{script}{len(flags)}'
                    shutil.copytree(self.state, state)
                    done = self.python(*flags, '-c', code, self.scripts / script, *self.place(state), *extra,
                                       stdin=payload, code=None, BEYIN_V3_NO_SPAWN='0')
                    started, = [command for command in json.loads(done.stderr.splitlines()[-1])
                                if any(str(part).endswith(ENTRY) for part in command)]
                    self.assertEqual(started[1] == '-B', bool(flags))


# The real entry points: only the process boundary is intercepted.
CAPTURE = r'''
import io, json, os, sys, subprocess
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
scripts, vault, state, kind, platform = sys.argv[1:]
sys.path.insert(0, scripts)
import beyin_v3_hook as hook
import beyin_v3_releases as releases
module = hook if kind == 'hook' else releases
fake_os = SimpleNamespace(**dict(vars(os), name=platform))
calls = []
def capture(command, **options):
    calls.append({'command': command, 'options': options})
    return SimpleNamespace(returncode=0)
with patch.object(module, 'os', fake_os), \
     patch.object(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200, create=True), \
     patch.object(subprocess, 'DETACHED_PROCESS', 0x8, create=True), \
     patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True), \
     patch.object(subprocess, 'Popen', capture), patch('sys.stdout', new_callable=io.StringIO):
    if kind == 'hook':
        sys.argv = ['hook', '--vault', vault, '--state', state, '--harness', 'claude', '--metadata-only']
        with patch('sys.stdin', io.StringIO(json.dumps({'hook_event_name':'SessionEnd','session_id':'window-test'}))):
            hook.main()
    else:
        releases.session_start(Path(vault), Path(state))
print(json.dumps(calls))
'''


class BackgroundWindowTest(unittest.TestCase):
    def setUp(self):
        self.temp = ScratchDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.env = isolated_env(self.root / 'home')
        self.env['BEYIN_V3_NO_SPAWN'] = '0'
        self.wrapper = self.root / 'capture.py'
        self.wrapper.write_text(CAPTURE, encoding='utf-8')

    def capture(self, installed, kind, platform):
        name = f'{installed}{kind}{platform}'
        vault, state = self.root / ('vault-' + name), self.root / ('state-' + name)
        vault.mkdir()
        scripts = SCRIPTS
        if installed:
            install(vault, state, self.env)
            scripts = vault / '.claude/scripts'
        else:
            (vault / '.beyin-version').write_text('3.0.0', encoding='utf-8')
        result = run_here(self.wrapper, [scripts, vault, state, kind, platform], self.root, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        call, = json.loads(result.stdout)
        return call

    def test_workers_request_no_window_on_windows_and_a_new_session_elsewhere(self):
        for installed, kind, platform in (
                (False, 'hook', 'nt'), (False, 'release', 'nt'), (True, 'hook', 'nt'), (True, 'release', 'nt'),
                (False, 'hook', 'posix'), (False, 'release', 'posix')):
            with self.subTest(installed=installed, kind=kind, platform=platform):
                call = self.capture(installed, kind, platform)
                options = call['options']
                if platform == 'nt':
                    self.assertEqual(options['creationflags'], 0x08000200)
                    self.assertNotIn('start_new_session', options)
                    self.assertTrue(options['close_fds'])
                    for stream in ('stdin', 'stdout', 'stderr'):
                        self.assertEqual(options[stream], subprocess.DEVNULL)
                    self.assertIn('--worker', call['command'])
                else:
                    self.assertTrue(options['start_new_session'])
                    self.assertNotIn('creationflags', options)

    @unittest.skipUnless(os.name == 'nt', 'native Windows console API required')
    def test_windows_worker_and_descendant_have_no_visible_console(self):
        # The production options start a synthetic worker, which starts an ordinary child.
        probe = '''import ctypes, json, sys
from ctypes import wintypes
ctypes.windll.kernel32.GetConsoleWindow.restype = wintypes.HWND
ctypes.windll.user32.IsWindowVisible.argtypes = [wintypes.HWND]
ctypes.windll.user32.IsWindowVisible.restype = wintypes.BOOL
hwnd = ctypes.windll.kernel32.GetConsoleWindow()
with open(sys.argv[1], "w") as output:
    output.write(json.dumps(bool(hwnd and ctypes.windll.user32.IsWindowVisible(hwnd))))
'''
        child, worker = self.root / 'probe.py', self.root / 'worker.py'
        child.write_text(probe, encoding='utf-8')
        worker.write_text(probe + 'import subprocess\n'
                          'subprocess.run([sys.executable, sys.argv[2], sys.argv[3]], check=True)\n', encoding='utf-8')
        for kind in ('hook', 'release'):
            with self.subTest(kind=kind):
                options = self.capture(True, kind, 'nt')['options']
                outputs = [self.root / f'{kind}-{name}.json' for name in ('worker', 'child')]
                process = subprocess.Popen([sys.executable, str(worker), str(outputs[0]), str(child), str(outputs[1])],
                                           env=self.env, **options)
                self.assertEqual(process.wait(timeout=20), 0)
                for output in outputs:
                    self.assertFalse(json.loads(output.read_text()))


if __name__ == '__main__':
    unittest.main()
