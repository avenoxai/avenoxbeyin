"""Consolidated entry contracts: path precedence, stdlib shadowing, UTF-8/cp1252 output, stdout contract, package tilde, state owner BOM."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_entry_test import InstalledCase, load_entry
from v3_in_process import run_here
from v3_package_helpers import BUILDER, ROOT, ScratchDirectory, inherited_env, install, isolated_env, run_installer, run_python, snapshot

FOREIGN = ('beyin_v3', 'beyin_v3_sync', 'beyin_v3_hook', 'beyin_v3_import_guard')
FOREIGN_STUB = '''import os, sys
with open({marker!r}, 'a', encoding='utf-8') as _mark:
    _mark.write(__name__ + ' <- ' + os.path.basename(sys.argv[0] if sys.argv else '?') + '\\n')
'''
PLANTED = ('json', 'uuid') + tuple(
    name for name in (('fcntl', 'pwd', '_posixsubprocess') if os.name == 'nt' else ('msvcrt', 'nt', '_winapi'))
    if importlib.util.find_spec(name) is None)
PLANTED_STUB = FOREIGN_STUB + "raise ImportError('planted ' + __name__)\n"
STDLIB_PLANTED = ('json', 'uuid', 'hashlib', 'tempfile', 'argparse', '__future__')
STDLIB_PACKAGES = ('sqlite3',)
STDLIB_ABSENT = tuple(name for name in (('fcntl', 'pwd', '_posixsubprocess', 'grp') if os.name == 'nt' else
                                        ('msvcrt', 'nt', '_winapi')) if importlib.util.find_spec(name) is None)
SHADOW = FOREIGN_STUB + """
_own = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(__file__) == '__init__.py':
    _own = os.path.dirname(_own)
_saved = sys.path[:]
sys.path[:] = [p for p in sys.path if os.path.realpath(p or '.') != os.path.realpath(_own)]
_name = __name__
del sys.modules[_name]
__import__(_name)
sys.path[:] = _saved
"""
ABSENT_SHADOW = FOREIGN_STUB + """
del sys.modules[__name__]
raise ModuleNotFoundError('No module named ' + repr(__name__), name=__name__)
"""


class PathChecks:
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(ScratchDirectory())).resolve()
        cls.vault, cls.state = cls.root / 'Kasa Ölçüm', cls.root / 'state'
        home = cls.root / 'home'
        (cls.vault / 'notes').mkdir(parents=True)
        home.mkdir()
        (cls.vault / 'notes/kuantum.md').write_text('# Kuantum\n\nKuantum notu.\n', encoding='utf-8')
        env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                            LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'xdg'),
                            PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                            BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', BROWSER='true')
        for key in ('PYTHONPATH', 'PYTHONSTARTUP', 'PYTHONSAFEPATH', 'BEYIN_V3_SKIP'):
            env.pop(key, None)
        installed = run_installer(cls.vault, cls.state, env, timeout=300, text=True)
        if installed.returncode:
            raise AssertionError('install failed: ' + installed.stderr[-2000:])
        cls.marker, cls.scripts = cls.root / 'FOREIGN-RAN.txt', cls.vault / '.claude/scripts'
        cls.env = env
        cls.plant()

    def run_entry(self, argv, payload=None, env=None):
        self.marker.unlink(missing_ok=True)
        result = subprocess.run([sys.executable, *map(str, argv)], input=payload, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', cwd=self.vault, env=env or self.env, timeout=180)
        if self.marker.exists():
            self.fail(self.marker.read_text(encoding='utf-8'))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_hook_imports(self):
        for harness in self.clients:
            for event, extra in [('SessionStart', {'source': 'startup'}),
                                 ('UserPromptSubmit', {'prompt': 'kuantum notu nerede'}), ('Stop', {})]:
                with self.subTest(harness=harness, event=event):
                    data = dict(hook_event_name=event, session_id=harness, cwd=str(self.vault), **extra)
                    args = [self.scripts / 'beyin_v3_hook.py', '--vault', self.vault, '--state', self.state]
                    result = self.run_entry([*args, '--harness', harness], json.dumps(data))
                    self.assertEqual(len(result.stdout.strip().splitlines()), 1)
                    self.assertIsInstance(json.loads(result.stdout), dict)

    def test_cli_imports(self):
        entry = self.vault / 'beyin.py'
        for argv in (['--version'], ['sync'], ['context', 'kuantum']):
            self.run_entry([entry, *argv])
        self.assertIn('lifecycle', json.loads(self.run_entry([entry, 'doctor', '--json']).stdout))

    def test_scripts_run_by_path(self):
        flags = ['--vault', self.vault, '--state', self.state]
        self.run_entry([self.scripts / 'beyin_v3_kiro.py', *flags, '--event', 'UserPromptSubmit'], '',
                       env=dict(self.env, USER_PROMPT='kuantum notu nerede'))
        self.run_entry([self.scripts / 'beyin_v3_cli.py', *flags, 'sync'])
        for name in ('releases', 'bridge', 'yakala', 'cli', 'hermes_compat', 'web'):
            self.run_entry(['-B', self.scripts / f'beyin_v3_{name}.py', '--help'])


class EntryPathPrecedenceTest(PathChecks, unittest.TestCase):
    clients = ('claude',)

    @classmethod
    def plant(cls):
        cls.foreign = cls.root / 'eski checkout'
        cls.foreign.mkdir()
        for name in FOREIGN:
            (cls.foreign / (name + '.py')).write_text(FOREIGN_STUB.format(marker=str(cls.marker)), encoding='utf-8')
        for name in PLANTED:
            (cls.scripts / (name + '.py')).write_text(PLANTED_STUB.format(marker=str(cls.marker)), encoding='utf-8')
        cls.env['PYTHONPATH'] = str(cls.foreign)

    def test_entry_without_the_guard_keeps_the_folder_last(self):
        guard = self.scripts / 'beyin_v3_import_guard.py'
        aside = self.root / 'guard-aside.py'
        os.replace(guard, aside)
        try:
            for planted in PLANTED:
                (self.scripts / (planted + '.py')).unlink()
            env = dict(self.env)
            env.pop('PYTHONPATH')
            result = self.run_entry([self.scripts / 'beyin_v3_hook.py', '--vault', self.vault, '--state', self.state,
                                     '--harness', 'claude'],
                                    json.dumps({'hook_event_name': 'SessionStart', 'source': 'startup',
                                                'session_id': 'oncelik', 'cwd': str(self.vault)}), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            version = self.run_entry([self.vault / 'beyin.py', '--version'], env=env)
            self.assertEqual(version.returncode, 0, version.stderr)
        finally:
            os.replace(aside, guard)
            for name in PLANTED:
                (self.scripts / (name + '.py')).write_text(PLANTED_STUB.format(marker=str(self.marker)), encoding='utf-8')


class EntryStdlibShadowingTest(PathChecks, unittest.TestCase):
    clients = ('claude', 'codex')

    @classmethod
    def plant(cls):
        for folder in (cls.scripts, cls.vault):
            for name in STDLIB_PLANTED:
                (folder / (name + '.py')).write_text(SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            for name in STDLIB_PACKAGES:
                (folder / name).mkdir()
                (folder / name / '__init__.py').write_text(SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            for name in STDLIB_ABSENT[:-1]:
                (folder / (name + '.py')).write_text(ABSENT_SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            (folder / STDLIB_ABSENT[-1]).mkdir()
            (folder / STDLIB_ABSENT[-1] / '__init__.py').write_text(ABSENT_SHADOW.format(marker=str(cls.marker)),
                                                                     encoding='utf-8')

    def test_guard_holds_when_the_folder_is_added_again(self):
        code = ('import importlib, importlib.util, sys\n'
                'scripts, alias, names = sys.argv[1], sys.argv[2], sys.argv[3:]\n' 'sys.path.append(scripts)\n'
                'import beyin_v3_import_guard\n' 'beyin_v3_import_guard.protect(scripts)\n' 'sys.path.insert(0, alias)\n'
                'importlib.invalidate_caches()\n' 'for name in names:\n' '    try:\n' '        __import__(name)\n'
                '    except ImportError:\n' '        pass\n' 'spec = importlib.util.find_spec("beyin_v3_sync")\n'
                'sys.stdout.buffer.write((spec.origin if spec else "").encode())\n')
        alias = str(self.scripts) + os.sep + '.'
        result = self.run_entry(['-I', '-c', code, self.scripts, alias, *STDLIB_PLANTED, *STDLIB_ABSENT])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()).resolve(), (self.scripts / 'beyin_v3_sync.py').resolve())


class InstalledHumanUtf8Test(InstalledCase):
    def test_recap_preserves_turkish_emoji_and_source_in_cp1252_redirects(self):
        root, vault, env = self.root, self.vault, self.env
        source, summary = 'notes/Çığ 😀.md', 'İş tamamlandı; çığ ve şüphe 😀'
        path = vault / source
        path.parent.mkdir()
        path.write_text('# Kaynak\n', encoding='utf-8')
        receipt = run_here(vault / 'beyin.py', ['receipt', '--event-id', 'utf8-recap', '--summary', summary,
                           '--ref', source], vault, env)
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        env = dict(env, PYTHONIOENCODING='cp1252:replace')
        command = [sys.executable, str(vault / 'beyin.py'), 'recap', '--human']
        for mode in ('pipe', 'file'):
            with self.subTest(mode=mode):
                if mode == 'pipe':
                    done = subprocess.run(command, cwd=vault, env=env, capture_output=True, timeout=60)
                    output = done.stdout
                else:
                    target_path = root / 'recap.txt'
                    with target_path.open('wb') as target:
                        done = subprocess.run(command, cwd=vault, env=env, stdout=target,
                                              stderr=subprocess.PIPE, timeout=60)
                    output = target_path.read_bytes()
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(summary.encode(), output)
                self.assertIn(source.encode(), output)

    def test_redirected_errors_are_utf8_without_human(self):
        folder = self.root / 'klasör'
        folder.mkdir()
        env = dict(self.env, PYTHONIOENCODING='cp1254')
        env.pop('PYTHONUTF8', None)
        for args, expected in ((['serach'], 'çalıştırın'), (['ingest-server', '--token-file', folder], 'token dosyası')):
            done = run_python(self.vault / 'beyin.py', args, self.vault, env)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn(expected, done.stderr.decode('utf-8'))

    def test_bridge_management_reports_turkish_project_roots_in_cp1252_redirects(self):
        vault, project, env = self.vault, self.root / 'Projelerim İş', self.env
        project.mkdir()
        env = dict(env, PYTHONIOENCODING='cp1252')
        for harness, action in (('claude', '--install'), ('opencode', '--print-config'),
                                ('openbot', '--install'), ('openbot', '--uninstall')):
            with self.subTest(harness=harness, action=action):
                done = run_python(vault / 'beyin.py', ['bridge', '--harness', harness,
                                  '--project-root', project, action], vault, env)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('Projelerim İş', done.stdout.decode())

    @unittest.skipUnless(sys.platform == 'linux', 'only Linux keeps a folder name that is not UTF-8')
    def test_bridge_reports_a_folder_name_that_is_not_utf8(self):
        vault, project, env = self.vault, self.root / os.fsdecode(b'proje\xfe'), self.env
        project.mkdir()
        env = dict(env, LC_ALL='C')
        env.pop('PYTHONIOENCODING', None)
        for action in ('--print-config', '--install', '--uninstall'):
            with self.subTest(action=action):
                done = run_python(vault / 'beyin.py', ['bridge', '--harness', 'openbot',
                                  '--project-root', project, action], vault, env)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('proje\\udcfe', done.stdout.decode())
                json.loads(done.stdout)

    def test_an_embedded_bridge_call_leaves_the_callers_stream_alone(self):
        root, vault, state, env = self.root, self.vault, self.state, self.env
        project = root / 'proje'
        project.mkdir()
        script = root / 'embed.py'
        script.write_text('import sys\n' 'sys.path.insert(0, sys.argv[1])\n' 'import beyin_v3_cli\n'
            'beyin_v3_cli.main(["--vault", sys.argv[2], "--state", sys.argv[3], "bridge", "--harness", "claude",\n'
            '                   "--project-root", sys.argv[4], "--print-config"], return_result=True)\n'
            'sys.stderr.write(sys.stdout.encoding + "/" + sys.stdout.errors)\n', encoding='utf-8')
        done = run_python(script, [vault / '.claude/scripts', vault, state, project], vault,
                          dict(env, PYTHONIOENCODING='cp1254:replace'))
        self.assertEqual(done.stderr.decode(), 'cp1254/replace', done.stdout)


class EntryStdoutContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-entry-contract-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.vault, cls.state = cls.root / 'vault', cls.root / 'state'
        cls.vault.mkdir()
        cls.env = isolated_env(cls.root / 'home')
        installed = install(cls.vault, cls.state, cls.env)
        if installed.returncode:
            raise AssertionError(installed.stderr.decode('utf-8', errors='replace'))

    def run_entry(self, entry, *args):
        done = run_here(entry, args, entry.parent, self.env)
        return done.returncode, done.stdout, done.stderr.decode('utf-8', errors='replace')

    def test_usage_error_exits_2_with_the_message_on_stderr_and_an_empty_stdout(self):
        cases = ((('recap', '--days', 'abc'), "argument --days: invalid int value: 'abc'"),
                 (('update', '--no-such-flag'), 'unrecognized arguments: --no-such-flag'),)
        before = snapshot(self.vault), snapshot(self.state)
        for args, message in cases:
            for mode in ('--json', '--human'):
                with self.subTest(args=args, mode=mode):
                    code, stdout, stderr = self.run_entry(self.vault / 'beyin.py', *args, mode)
                    self.assertEqual(code, 2, stderr)
                    self.assertEqual(stdout, b'')
                    self.assertIn(message, stderr)
                    if mode == '--json':
                        error = json.loads(stderr)
                        self.assertEqual((error['error'], error['message']), ('SystemExit', message))
        self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_failed_command_exits_1_with_the_error_on_stderr_and_an_empty_stdout(self):
        stray = self.root / 'not-installed'
        stray.mkdir()
        shutil.copyfile(self.vault / 'beyin.py', stray / 'beyin.py')
        cases = ((self.vault / 'beyin.py', ('recap', '--days', '0'), 'recap days must be 1..366 and limit must be 1..100'),
                 (stray / 'beyin.py', ('doctor',), 'Kurulum ayarı eksik'),)
        for entry, args, message in cases:
            for mode in ('--json', '--human'):
                with self.subTest(entry=entry.parent.name, args=args, mode=mode):
                    code, stdout, stderr = self.run_entry(entry, *args, mode)
                    self.assertEqual(code, 1, stderr)
                    self.assertEqual(stdout, b'')
                    self.assertIn(message, stderr)
                    if mode == '--json':
                        error = json.loads(stderr.strip().splitlines()[-1])
                        self.assertEqual(error['error'], 'ValueError')
                        self.assertTrue(error['message'].startswith(message), error)


class EntryPackageTildeTest(InstalledCase):
    def test_update_check_expands_tilde_in_package_path(self):
        package = self.home / 'release-check.zip'
        built = run_here(BUILDER, ['--output', package, '--version', '9.9.9'], ROOT, self.env)
        self.assertEqual(built.returncode, 0, built.stderr)
        self.assertTrue(package.is_file())
        args = ['--vault', self.vault, '--state', self.state, '--json', 'update', '--check', '--package', '~/release-check.zip']
        checked = run_here(self.vault / 'beyin.py', args, self.root, self.env)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        payload = json.loads(checked.stdout)
        self.assertEqual((payload['status'], payload['version']), ('available', '9.9.9'))


class _BrokenCli:
    def load_engine(self):
        raise RuntimeError('engine unavailable')


class _UnreadableStoreCli:
    def load_engine(self):
        class _Engine:
            @staticmethod
            def MemoryStore(state, vault, read_only=True):
                raise ValueError('corrupt store')
        return _Engine


class EntryStateOwnerBomTest(unittest.TestCase):
    def test_bom_keeps_the_owner_even_when_the_engine_cannot_help(self):
        entry = load_entry()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, other = root / 'new', root / 'old'
            vault.mkdir()
            other.mkdir()
            for name, cli in [('update-journal', _BrokenCli()), ('last-update', _UnreadableStoreCli())]:
                with self.subTest(name):
                    state = root / name
                    state.mkdir()
                    (state / (name + '.json')).write_text(json.dumps({'vault': str(other)}), encoding='utf-8-sig')
                    with self.assertRaisesRegex(ValueError, 'başka bir kasaya ait'):
                        entry._refuse_other_vaults_state(cli, vault, state)


if __name__ == '__main__':
    unittest.main()
