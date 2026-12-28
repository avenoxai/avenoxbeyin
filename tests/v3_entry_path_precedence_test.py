import importlib.util, json, os
from pathlib import Path
import subprocess, sys, unittest
from v3_package_helpers import ScratchDirectory, inherited_env, run_installer
FOREIGN = ('beyin_v3', 'beyin_v3_sync', 'beyin_v3_hook', 'beyin_v3_import_guard')
FOREIGN_STUB = '''import os, sys
with open({marker!r}, 'a', encoding='utf-8') as _mark:
    _mark.write(__name__ + ' <- ' + os.path.basename(sys.argv[0] if sys.argv else '?') + '\\n')
'''
PLANTED = ('json', 'uuid') + tuple(
    name for name in (('fcntl', 'pwd', '_posixsubprocess') if os.name == 'nt' else ('msvcrt', 'nt', '_winapi'))
    if importlib.util.find_spec(name) is None)
PLANTED_STUB = FOREIGN_STUB + "raise ImportError('planted ' + __name__)\n"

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
