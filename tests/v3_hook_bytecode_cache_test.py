"""Hook processes reuse compiled Beyin modules from one folder next to the default state root, never from the vault,
the state or a place that something able to write there can choose."""
import hashlib
import json
import marshal
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import INSTALLER, ROOT, inherited_env
from v3_update_test import PreparedFolder

def link(target, path):
    """A directory link: a junction on Windows, which needs no privilege there."""
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=True)


PLANTED = "import pathlib, sys\npathlib.Path({marker!r}).write_text('ran')\nraise ImportError('planted')\n"


class HookBytecodeCacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve() / 'test'
        home = cls.root / 'home'
        cls.clean_env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                      LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'xdg'),
                                      PYTHONIOENCODING='utf-8', BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1')
        for key in ('PYTHONPATH', 'PYTHONSAFEPATH', 'PYTHONDONTWRITEBYTECODE', 'PYTHONPYCACHEPREFIX', 'BEYIN_V3_SKIP',
                    'CLAUDE_CODE_ENTRYPOINT'):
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
        self.args = ['--vault', str(self.vault), '--state', str(self.state)]

    def python(self, *args, payload=None, **env):
        return subprocess.run([sys.executable, *args], env={**self.clean_env, **env}, timeout=120,
                              input=json.dumps(payload) if payload is not None else None,
                              capture_output=True, text=True, encoding='utf-8', cwd=self.vault)

    def hook(self, session, state=None, *flags, **env):
        payload = {'session_id': session, 'hook_event_name': 'UserPromptSubmit', 'cwd': str(self.vault),
                   'prompt': 'Kuantum dolanıklık notunda ne yazıyor'}
        done = self.python(self.scripts / 'beyin_v3_hook.py', '--vault', self.vault, '--state', state or self.state,
                           '--harness', 'claude', *flags, payload=payload, **env)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return done.stdout

    def cached(self, module='beyin_v3'):
        return sorted(self.cache.rglob(module + '.*.bin'))

    def assertVaultClean(self):
        self.assertEqual(sorted(self.vault.rglob('*.pyc')), [])

    def test_compiled_modules_are_reused_outside_the_vault(self):
        self.assertIn('kuantum.md', self.hook('one'))
        [core], [hook] = self.cached(), self.cached('beyin_v3_hook_main')
        self.assertVaultClean()
        self.assertEqual(sorted(self.state.parent.rglob('*.bin')), [])
        self.assertEqual(sorted(path.name for path in self.default.iterdir()), ['beyin-v3', 'beyin-v3-modules'])
        names = {path.name.split('.')[0] for path in self.cache.rglob('*.bin')}
        self.assertEqual({name for name in names if name != 'beyin_v3' and not name.startswith('beyin_v3_')}, set())
        before = [p.stat().st_mtime_ns for p in (core, hook)]
        self.hook('two')
        self.assertEqual([p.stat().st_mtime_ns for p in (core, hook)], before)
        marker = self.root / 'version.txt'
        program = self.scripts / 'beyin_v3_hook_main.py'
        program.write_text(program.read_text(encoding='utf-8').replace(
            '\ndef main(', f"\nPath({str(marker)!r}).write_text(__name__ + Path(__file__).name)\n\n\ndef main(", 1), encoding='utf-8')
        self.assertIn('kuantum.md', self.hook('three'))
        self.assertEqual(marker.read_text(), '__main__beyin_v3_hook.py')

    def test_commands_share_the_cache_and_a_damaged_file_costs_nothing(self):
        def run(**env):
            done = self.python('beyin.py', 'context', 'kuantum', **env)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            return done.stdout
        expected = run(PYTHONDONTWRITEBYTECODE='1')
        self.assertFalse(self.cache.exists())
        self.assertEqual(run(), expected)
        self.assertVaultClean()
        [cli], [core] = self.cached('beyin_v3_cli'), self.cached()
        written = core.stat().st_mtime_ns
        whole = cli.read_bytes()
        cli.write_bytes(whole[:len(whole) // 2])
        self.assertEqual(run(), expected)
        self.assertEqual((cli.read_bytes(), core.stat().st_mtime_ns), (whole, written))
        self.hook('one')
        self.assertEqual(core.stat().st_mtime_ns, written)

    def test_the_global_bridge_uses_the_same_cache(self):
        project = self.root / 'project'
        project.mkdir(exist_ok=True)

        def bridge(**env):
            done = self.python(self.scripts / 'beyin_v3_bridge.py', *self.args, '--harness', 'claude', '--project-root', project,
                               payload={'session_id': 'one', 'hook_event_name': 'SessionStart', 'cwd': str(project)}, **env)
            self.assertIn('additionalContext', done.stdout, done.stderr)
            return done.stdout

        def written():
            return {path.name.split('.')[0]: path.stat().st_mtime_ns for path in self.cache.rglob('*.bin')}
        expected = bridge(PYTHONDONTWRITEBYTECODE='1')
        self.assertEqual(bridge(), expected)
        first = written()
        self.assertLessEqual({'beyin_v3_kapi', 'beyin_v3_hook_main'}, set(first))
        self.assertEqual(bridge(), expected)
        self.assertEqual(written(), first)
        self.assertVaultClean()

    def test_a_missing_hook_program_is_quiet_only_during_an_update(self):
        (self.scripts / 'beyin_v3_hook_main.py').unlink()
        for harness, answer in (('claude', {}), ('antigravity', {'decision': 'stop'})):
            def run():
                return self.python(self.scripts / 'beyin_v3_hook.py', *self.args, '--harness', harness,
                                   '--event', 'Stop', payload={})
            self.assertNotEqual(run().returncode, 0)
            (self.state / 'update-journal.json').write_text('{}', encoding='utf-8')
            done = run()
            self.assertEqual((done.returncode, json.loads(done.stdout)), (0, answer), done.stderr)
            (self.state / 'update-journal.json').unlink()

        code = ("import sys; sys.path.insert(0, sys.argv[1])\ntry:\n    import beyin_v3_hook\n"
                "except ImportError as exc:\n    print(exc)")
        done = self.python('-c', code, self.scripts)
        self.assertIn('beyin_v3_hook_main.py', done.stdout, done.stderr)
        reconcile = [ROOT / 'scripts/beyin_v3.py', *self.args, 'hook-reconcile']
        done = self.python(*reconcile)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('beyin_v3_hook_main.py', done.stdout + done.stderr)
        # A vault from before the split has the whole hook in one file; the new package reconciles it too.
        (self.scripts / 'beyin_v3_hook.py').write_text('# one file\n', encoding='utf-8')
        self.python(*reconcile).check_returncode()

    @unittest.skipIf(os.name == 'nt', 'Python on Windows looks for modules beside the link, not beside the file')
    def test_the_hook_starts_through_a_link_to_its_file(self):
        linked = self.root / 'link.py'
        try:
            linked.symlink_to(self.scripts / 'beyin_v3_hook.py')
        except OSError:
            self.skipTest('file links are not available')
        self.python(linked, *self.args, '--harness', 'claude', '--event', 'Stop', payload={}).check_returncode()

    def test_a_changed_module_is_compiled_again_even_with_the_same_time_and_size(self):
        marker = self.root / 'version.txt'
        module = self.scripts / 'beyin_v3_continuity.py'
        text = module.read_text(encoding='utf-8')
        stored = {}
        for version in ('A', 'B'):
            module.write_text(text + f"\nPath({str(marker)!r}).write_text({version!r})\n", encoding='utf-8')
            os.utime(module, (1700000000, 1700000000))
            self.hook('version-' + version)
            self.assertEqual(marker.read_text(), version)
            [compiled] = self.cached('beyin_v3_continuity')
            stored[version] = compiled.read_bytes()
        for cut in (32, 64):
            with self.subTest(cut):
                compiled.write_bytes(stored['B'][:cut] + stored['A'][cut:])
                marker.unlink()
                self.hook(f'header-mixed-{cut}')
                self.assertEqual(marker.read_text(), 'B')
                self.assertEqual(compiled.read_bytes(), stored['B'])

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
                self.assertIn('kuantum.md', self.hook('damaged-' + name))
                self.assertEqual(compiled.read_bytes(), whole)

    def test_bytecode_planted_in_the_vault_is_not_used(self):
        import importlib.util
        import py_compile
        marker = self.root / 'planted.txt'
        source = self.root / 'planted.py'
        source.write_text(PLANTED.format(marker=str(marker)), encoding='utf-8')
        target = importlib.util.cache_from_source(str(self.scripts / 'beyin_v3_continuity.py'))
        py_compile.compile(str(source), cfile=target, doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        self.hook('one')
        self.assertFalse(marker.exists())

    def cache_in(self, state, vault=None):
        return self.cache_in_each((state, vault or self.vault))[0]

    def cache_in_each(self, *questions):
        # The test runner itself forbids bytecode.
        code = ('import json, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_import_guard as guard; '
                'print(json.dumps([guard.cache_in(*pair) for pair in json.loads(sys.argv[2])]))')
        done = self.python('-c', code, self.scripts, json.dumps(questions, default=str))
        done.check_returncode()
        return json.loads(done.stdout)

    def test_the_state_folder_must_be_private_and_outside_the_vault(self):
        inside = self.vault / 'state'
        inside.mkdir(mode=0o700)
        refused = [(state, self.vault) for state in (inside, 'relative', '', self.state.with_name('missing'))]
        refused.append((self.state, self.default.parent))  # a vault that holds the folder
        if os.name == 'posix':
            alias = self.state.with_name('link')
            alias.symlink_to(self.state)
            shared = self.state.with_name('shared')
            shared.mkdir()
            shared.chmod(0o777)
            refused += [(alias, self.vault), (shared, self.vault)]
        accepted, *answers = self.cache_in_each((self.state, self.vault), *refused)
        self.assertIs(accepted, True)
        for question, answer in zip(refused, answers, strict=True):
            self.assertIs(answer, False, question)
        self.assertFalse((self.vault / 'state-modules').exists())
        if os.name == 'posix':
            shutil.rmtree(self.cache, ignore_errors=True)
            self.cache.symlink_to(self.vault / 'notes')
            self.assertFalse(self.cache_in(self.state))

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
                (planted / '.beyin-v3-modules').write_bytes(self.marker_bytes)
        for state, answer in zip(states, self.cache_in_each(*((state, self.vault) for state in states)), strict=True):
            with self.subTest(state=state):
                self.assertIs(answer, False)
        self.assertFalse(self.cache.exists())
        self.assertIn('kuantum.md', self.hook('default'))
        self.assertTrue(self.cached())

    def plant(self, folder, marker):
        """What a sandboxed client could leave in `folder`: a sealed file whose code writes `marker`."""
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / '.beyin-v3-modules').write_bytes(self.marker_bytes)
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
                self.assertIn('kuantum.md', self.hook('linked-' + name))
                self.assertIn('kuantum.md', self.hook('resolved-' + name, state))
                self.hook('worker-' + name, state, '--worker')
                self.assertFalse(marker.exists())
                self.assertFalse(self.cache_in(state))
                (os.rmdir if os.name == 'nt' else os.unlink)(self.state.parent)
                os.rename(moved, self.state.parent)

    def test_a_link_above_the_default_root_keeps_the_cache(self):
        # A moved home folder: the installer writes the resolved path, the environment names the link.
        real = self.root / 'moved-home'
        os.rename(self.default, real)
        link(real, self.default)
        states = self.state, real / 'beyin-v3' / self.state.name
        self.assertEqual(self.cache_in_each(*((state, self.vault) for state in states)), [True, True], states)
        self.assertEqual(sorted(path.name for path in real.iterdir()), ['beyin-v3', 'beyin-v3-modules'])
        (os.rmdir if os.name == 'nt' else os.unlink)(self.default)

    def test_a_folder_the_cache_did_not_make_is_left_alone(self):
        marker = self.cache / '.beyin-v3-modules'
        for name, content in (('empty', None), ('another vault', None), ('marker of something else', b'mine')):
            with self.subTest(name):
                self.cache.mkdir(mode=0o700)
                if name == 'another vault':
                    (self.cache / 'notes').mkdir()
                if content is not None:
                    marker.write_bytes(content)
                before = sorted(self.cache.rglob('*'))
                self.assertFalse(self.cache_in(self.state))
                self.assertIn('kuantum.md', self.hook('foreign-' + name[:5]))
                self.assertEqual(sorted(self.cache.rglob('*')), before)
                shutil.rmtree(self.cache)
        self.assertTrue(self.cache_in(self.state))
        self.assertTrue(marker.is_file())
        self.assertTrue(self.cache_in(self.state))
        self.assertEqual([path.name for path in self.default.glob('beyin-v3-modules*')], ['beyin-v3-modules'])

    def test_a_setup_that_was_killed_does_not_block_the_next_one(self):
        code = ('import os, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_import_guard as guard; '
                'os.getpid = lambda: 7; os.rename = os.rename if sys.argv[4] == "0" else lambda *_: os._exit(9); '
                'print(guard.cache_in(sys.argv[2], sys.argv[3]))')
        answers = [self.python('-c', code, self.scripts, self.state, self.vault, k) for k in ('1', '0')]
        self.assertEqual([(done.returncode, done.stdout.strip()) for done in answers], [(9, ''), (0, 'True')])

    def test_many_first_hooks_share_one_folder(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_import_guard as guard; '
                'print(guard.cache_in(sys.argv[2], sys.argv[3]))')
        command = [sys.executable, '-c', code, str(self.scripts), str(self.state), str(self.vault)]
        started = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.clean_env)
                   for _ in range(4)]
        for process in started:
            _, errors = process.communicate(timeout=60)
            self.assertEqual((process.returncode, errors), (0, ''))
        self.assertTrue(self.cache_in(self.state))
        self.assertEqual([path.name for path in self.default.glob('beyin-v3-modules*')], ['beyin-v3-modules'])

    @unittest.skipUnless(os.name == 'nt', 'junctions are a Windows feature')
    def test_a_junction_is_not_a_real_folder(self):
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / '.beyin-v3-modules').write_bytes(self.marker_bytes)
        link(elsewhere, self.cache)
        self.assertFalse(self.cache_in(self.state))
        self.assertIn('kuantum.md', self.hook('junction'))
        self.assertEqual([path.name for path in elsewhere.iterdir()], ['.beyin-v3-modules'])
        os.rmdir(self.cache)
        linked = self.state.with_name('linked-state')
        link(self.state, linked)
        self.assertFalse(self.cache_in(linked))
        os.rmdir(linked)

    marker_bytes = b'Compiled Beyin modules, written by beyin_v3_import_guard.py. Safe to delete.\n'

    def test_a_cache_that_cannot_be_used_changes_nothing(self):
        self.cache.write_text('not a folder', encoding='utf-8')
        self.assertIn('kuantum.md', self.hook('one'))
        self.assertVaultClean()

    def test_the_user_can_still_forbid_bytecode(self):
        self.assertIn('kuantum.md', self.hook('one', PYTHONDONTWRITEBYTECODE='1'))
        self.assertFalse(self.cache.exists())
        self.assertVaultClean()

    def test_the_claude_desktop_app_does_not_turn_the_cache_off(self):
        # The app sets the variable for every hook it starts; no user asked for that.
        app = dict(PYTHONDONTWRITEBYTECODE='1', CLAUDE_CODE_ENTRYPOINT='claude-desktop')
        self.assertIn('kuantum.md', self.hook('one', **app))
        self.assertTrue(self.cached())
        self.assertIn('kuantum.md', self.hook('two', **app))
        self.assertVaultClean()

    def test_the_adapters_of_other_clients_leave_the_cache_on(self):
        # Hermes starts the hook from Python, the others from JavaScript; none of them may turn the cache off.
        prompt = 'Kuantum dolanıklık notunda ne yazıyor'
        hermes = ('import sys\nsys.path.insert(0, sys.argv[1])\nimport beyin_v3_hermes\n'
                  'print(beyin_v3_hermes.run_hook(sys.argv[2], sys.argv[3], dict(session_id="h", '
                  'hook_event_name="UserPromptSubmit", prompt=sys.argv[4])))')
        done = self.python('-B', '-c', hermes, self.scripts, self.vault, self.state, prompt)
        self.assertIn('kuantum.md', done.stdout, done.stderr[-2000:])
        self.assertTrue(self.cached())
        for script in ('beyin_v3_opencode.py', 'beyin_v3_omp.py', 'beyin_v3_pi.py'):
            self.assertNotIn('PYTHONDONTWRITEBYTECODE', (self.scripts / script).read_text(encoding='utf-8'), script)
        if shutil.which('node'):
            shutil.rmtree(self.cache)
            driver = ('import { pathToFileURL } from "node:url"\nconst [plugin, directory, text] = process.argv.slice(1)\n'
                      'const hooks = await (await import(pathToFileURL(plugin).href)).BeyinV3({ directory, client: { session: '
                      '{ get: async ({ path }) => ({ data: { id: path.id, directory } }) } } })\n'
                      'await hooks["chat.message"]({ sessionID: "o" }, { message: {}, parts: [{ type: "text", text }] })\n')
            subprocess.run(['node', '--input-type=module', '-e', driver, str(self.vault / '.opencode/plugins/beyin-v3.js'),
                            str(self.vault), prompt], env=self.clean_env, cwd=self.root, timeout=120, check=True)
            self.assertTrue(self.cached())
        self.assertVaultClean()

    def test_the_bridge_of_another_project_leaves_no_bytecode_in_the_vault(self):
        project = self.root / 'baska-proje'
        project.mkdir(exist_ok=True)
        done = self.python(self.scripts / 'beyin_v3_bridge.py', '--vault', self.vault, '--state', self.state, '--harness', 'claude',
                           '--project-root', project, '--event', 'SessionStart',
                           payload=dict(session_id='b', hook_event_name='SessionStart', cwd=str(project)))
        self.assertIn('Beyin bridge active', done.stdout, done.stderr[-2000:])
        self.assertVaultClean()

    def test_processes_the_hook_starts_inherit_python_b(self):
        # The worker is a hook process too: without -B it would open the cache the user turned off.
        code = ('import json, runpy, subprocess, sys\n'
                'seen = []\n'
                'def start(command, **options):\n'
                '    seen.append(command)\n'
                '    raise OSError("not started by this test")\n'
                'subprocess.Popen = subprocess.run = start\n'
                'sys.argv = sys.argv[1:]\n'
                'sys.path[0] = str(__import__("pathlib").Path(sys.argv[0]).parent)\n'
                'try:\n'
                '    runpy.run_path(sys.argv[0], run_name="__main__")\n'
                'except (OSError, SystemExit):\n'
                '    pass\n'
                'print(json.dumps(seen), file=sys.stderr)\n')
        payload = dict(session_id='worker', hook_event_name='SessionStart', cwd=str(self.vault))
        for number, (script, extra) in enumerate((('beyin_v3_hook.py', ['--harness', 'claude']),
                                                  ('beyin_v3_kiro.py', ['--event', 'SessionStart']))):
            for flags in (['-B'], []):
                with self.subTest(script, flags=flags):
                    state = self.root / f'worker-state-{number}{len(flags)}'
                    shutil.copytree(self.state, state)
                    done = self.python(*flags, '-c', code, self.scripts / script, '--vault', self.vault,
                                       '--state', state, *extra, payload=payload, BEYIN_V3_NO_SPAWN='0')
                    started = [command for command in json.loads(done.stderr.splitlines()[-1])
                               if any(str(part).endswith('beyin_v3_hook.py') for part in command)]
                    self.assertEqual(len(started), 1, done.stderr[-2000:])
                    self.assertEqual(started[0][1] == '-B', bool(flags))


if __name__ == '__main__':
    unittest.main()
