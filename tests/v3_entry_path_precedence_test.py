"""The vault's own runtime wins over a Beyin copy elsewhere on sys.path, and the folder still serves
only Beyin's own modules.

An entry point keeps the installed scripts folder from acting as a general import location (see
v3_entry_stdlib_shadowing_test). Once that guard is in place the folder is safe at the front of
sys.path again, and it has to be there: a `PYTHONPATH` that points at a contributor checkout or at
another vault's scripts folder holds an older `beyin_v3.py`, and that copy must not replace the
runtime the hooks and `beyin.py` were installed with. The guard itself is loaded from the entry's own
folder, so a foreign `beyin_v3_import_guard.py` cannot stand in for it.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import INSTALLER, ROOT, inherited_env

# An older or unrelated copy of the runtime, as a source checkout or another vault would hold it.
FOREIGN = ('beyin_v3', 'beyin_v3_sync', 'beyin_v3_hook', 'beyin_v3_import_guard')
FOREIGN_STUB = '''import os, sys
with open({marker!r}, 'a', encoding='utf-8') as _mark:
    _mark.write(__name__ + ' <- ' + os.path.basename(sys.argv[0] if sys.argv else '?') + '\\n')
'''

# Names the folder must still never serve, now that it is first: a standard library module and the
# names this OS does not provide.
PLANTED = ('json', 'uuid') + tuple(
    name for name in (('fcntl', 'pwd', '_posixsubprocess') if os.name == 'nt' else ('msvcrt', 'nt', '_winapi'))
    if importlib.util.find_spec(name) is None)
PLANTED_STUB = '''import os, sys
with open({marker!r}, 'a', encoding='utf-8') as _mark:
    _mark.write(__name__ + ' <- ' + os.path.basename(sys.argv[0] if sys.argv else '?') + '\\n')
raise ImportError('planted ' + __name__)
'''


class EntryPathPrecedenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='v3-entry-precedence-')
        cls.root = Path(cls.tmp.name).resolve()
        cls.vault = cls.root / 'Oncelik Kasası'
        cls.state = cls.root / 'state'
        home = cls.root / 'home'
        cls.foreign = cls.root / 'eski checkout'
        for folder in (cls.vault / 'notes', home, cls.foreign):
            folder.mkdir(parents=True)
        (cls.vault / 'notes/kuantum.md').write_text('# Kuantum\n\nKuantum notu.\n', encoding='utf-8')
        env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                            LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'xdg'),
                            PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                            BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', BROWSER='true')
        for key in ('PYTHONPATH', 'PYTHONSTARTUP', 'PYTHONSAFEPATH', 'BEYIN_V3_SKIP'):
            env.pop(key, None)
        installed = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(cls.vault), '--state', str(cls.state)],
                                   capture_output=True, text=True, encoding='utf-8', cwd=ROOT, env=env, timeout=300)
        if installed.returncode:
            cls.tmp.cleanup()
            raise AssertionError('install failed: ' + installed.stderr[-2000:])
        cls.marker = cls.root / 'FOREIGN-RAN.txt'
        cls.scripts = cls.vault / '.claude/scripts'
        for name in FOREIGN:
            (cls.foreign / (name + '.py')).write_text(FOREIGN_STUB.format(marker=str(cls.marker)), encoding='utf-8')
        for name in PLANTED:
            (cls.scripts / (name + '.py')).write_text(PLANTED_STUB.format(marker=str(cls.marker)), encoding='utf-8')
        cls.env = dict(env, PYTHONPATH=str(cls.foreign))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_entry(self, argv, payload=None, env=None, timeout=180):
        if self.marker.exists():
            self.marker.unlink()
        result = subprocess.run([sys.executable, *map(str, argv)], input=payload, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', cwd=self.vault, env=env or self.env,
                                timeout=timeout)
        ran = self.marker.read_text(encoding='utf-8') if self.marker.exists() else ''
        self.assertEqual(ran, '', 'a foreign or planted module ran:\n' + ran + result.stderr[-1500:])
        return result

    def hook(self, event, **extra):
        payload = dict({'hook_event_name': event, 'session_id': 'oncelik', 'cwd': str(self.vault)}, **extra)
        return self.run_entry([self.scripts / 'beyin_v3_hook.py', '--vault', self.vault, '--state', self.state,
                               '--harness', 'claude'], json.dumps(payload))

    def test_hooks_use_the_vault_runtime_over_pythonpath(self):
        for event, extra in (('SessionStart', {'source': 'startup'}),
                             ('UserPromptSubmit', {'prompt': 'kuantum notu nerede'}),
                             ('Stop', {})):
            with self.subTest(event=event):
                result = self.hook(event, **extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                lines = [line for line in result.stdout.splitlines() if line.strip()]
                self.assertEqual(len(lines), 1, result.stdout + result.stderr)
                self.assertIsInstance(json.loads(lines[0]), dict)

    def test_vault_cli_uses_the_vault_runtime_over_pythonpath(self):
        entry = self.vault / 'beyin.py'
        for argv in (['--version'], ['sync'], ['context', 'kuantum']):
            with self.subTest(argv=argv):
                result = self.run_entry([entry, *argv])
                self.assertEqual(result.returncode, 0, result.stderr)
        doctor = self.run_entry([entry, 'doctor', '--json'])
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertIn('lifecycle', json.loads(doctor.stdout))

    def test_scripts_run_by_path_use_the_vault_runtime_over_pythonpath(self):
        env = dict(self.env, USER_PROMPT='kuantum notu nerede')
        kiro = self.run_entry([self.scripts / 'beyin_v3_kiro.py', '--vault', self.vault, '--state', self.state,
                               '--event', 'UserPromptSubmit'], '', env=env)
        self.assertEqual(kiro.returncode, 0, kiro.stderr)
        child = self.run_entry([self.scripts / 'beyin_v3_cli.py', '--vault', self.vault, '--state', self.state, 'sync'])
        self.assertEqual(child.returncode, 0, child.stderr)
        for name in ('beyin_v3_releases.py', 'beyin_v3_bridge.py', 'beyin_v3_yakala.py', 'beyin_v3_cli.py',
                     'beyin_v3_hermes_compat.py', 'beyin_v3_web.py'):
            with self.subTest(script=name):
                result = self.run_entry(['-B', self.scripts / name, '--help'])
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_entry_without_the_guard_keeps_the_folder_last(self):
        # A half-finished update or rollback can leave a folder without the guard module: the entry
        # still runs, with its folder after everything else as before.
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


if __name__ == '__main__':
    unittest.main()
