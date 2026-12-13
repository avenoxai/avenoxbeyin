"""A module named like the standard library inside the vault must never run in a Beyin process.

Python puts a script's own folder first on sys.path. The installed entry points live in the vault
(`beyin.py` at its root, the hooks and helpers in `.claude/scripts/`), a folder other tools, synced
devices and shared vaults can write to. A stray `json.py` there would otherwise replace the
standard library inside every hook and every CLI call. Putting the folder last is not enough: a
name this OS does not provide (`msvcrt` on POSIX, `fcntl` on Windows) still falls through to it,
so the folder may serve only Beyin's own modules.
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

# Names imported at the top of the entry points, lazily by the runtime (a package for sqlite3),
# and the __future__ import the CLI starts with.
PLANTED = ('json', 'uuid', 'hashlib', 'tempfile', 'argparse', '__future__')
PLANTED_PACKAGES = ('sqlite3',)
# Names the standard library tries but this OS does not provide: subprocess, shutil, pathlib and
# mimetypes probe them. Moving the folder to the end of sys.path is not enough for these, as the
# search falls through to it. The last one is planted as a package.
ABSENT = tuple(name for name in (('fcntl', 'pwd', '_posixsubprocess', 'grp') if os.name == 'nt' else
                                 ('msvcrt', 'nt', '_winapi'))
               if importlib.util.find_spec(name) is None)

SHADOW = '''import os, sys
with open({marker!r}, 'a', encoding='utf-8') as _mark:
    _mark.write(__name__ + ' <- ' + os.path.basename(sys.argv[0] if sys.argv else '?') + '\\n')
# Hand over to the real module so the run continues and every entry point is exercised.
_own = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(__file__) == '__init__.py':
    _own = os.path.dirname(_own)
_saved = sys.path[:]
sys.path[:] = [p for p in sys.path if os.path.realpath(p or '.') != os.path.realpath(_own)]
_name = __name__
del sys.modules[_name]
__import__(_name)
sys.path[:] = _saved
'''

# Behaves like the missing module (the caller's try/except carries on) after leaving its mark.
ABSENT_SHADOW = '''import os, sys
with open({marker!r}, 'a', encoding='utf-8') as _mark:
    _mark.write(__name__ + ' <- ' + os.path.basename(sys.argv[0] if sys.argv else '?') + '\\n')
del sys.modules[__name__]
raise ModuleNotFoundError('No module named ' + repr(__name__), name=__name__)
'''


class EntryStdlibShadowingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='v3-entry-shadow-')
        cls.root = Path(cls.tmp.name).resolve()
        cls.vault = cls.root / 'Shadow Vault Ölçüm'
        cls.state = cls.root / 'state'
        home = cls.root / 'home'
        for folder in (cls.vault / 'notes', home):
            folder.mkdir(parents=True)
        (cls.vault / 'notes/kuantum.md').write_text('# Kuantum\n\nKuantum notu.\n', encoding='utf-8')
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'xdg'),
                                PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', BROWSER='true')
        for key in ('PYTHONPATH', 'PYTHONSTARTUP', 'PYTHONSAFEPATH', 'BEYIN_V3_SKIP'):
            cls.env.pop(key, None)
        installed = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(cls.vault), '--state', str(cls.state)],
                                   capture_output=True, text=True, encoding='utf-8', cwd=ROOT, env=cls.env, timeout=300)
        if installed.returncode:
            cls.tmp.cleanup()
            raise AssertionError('install failed: ' + installed.stderr[-2000:])
        cls.marker = cls.root / 'PLANTED-RAN.txt'
        cls.scripts = cls.vault / '.claude/scripts'
        for folder in (cls.scripts, cls.vault):
            for name in PLANTED:
                (folder / (name + '.py')).write_text(SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            for name in PLANTED_PACKAGES:
                (folder / name).mkdir()
                (folder / name / '__init__.py').write_text(SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            for name in ABSENT[:-1]:
                (folder / (name + '.py')).write_text(ABSENT_SHADOW.format(marker=str(cls.marker)), encoding='utf-8')
            (folder / ABSENT[-1]).mkdir()
            (folder / ABSENT[-1] / '__init__.py').write_text(ABSENT_SHADOW.format(marker=str(cls.marker)),
                                                              encoding='utf-8')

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
        self.assertEqual(ran, '', 'planted standard-library module ran:\n' + ran)
        return result

    def test_installed_hooks_ignore_planted_modules(self):
        hook = self.scripts / 'beyin_v3_hook.py'
        for harness in ('claude', 'codex'):
            for event, extra in (('SessionStart', {'source': 'startup'}),
                                 ('UserPromptSubmit', {'prompt': 'kuantum notu nerede'}),
                                 ('Stop', {})):
                with self.subTest(harness=harness, event=event):
                    payload = dict({'hook_event_name': event, 'session_id': 'shadow-' + harness,
                                    'cwd': str(self.vault)}, **extra)
                    result = self.run_entry([hook, '--vault', self.vault, '--state', self.state, '--harness', harness],
                                            json.dumps(payload))
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = [line for line in result.stdout.splitlines() if line.strip()]
                    self.assertEqual(len(lines), 1, result.stdout + result.stderr)
                    self.assertIsInstance(json.loads(lines[0]), dict)

    def test_kiro_adapter_ignores_planted_modules(self):
        env = dict(self.env, USER_PROMPT='kuantum notu nerede')
        result = self.run_entry([self.scripts / 'beyin_v3_kiro.py', '--vault', self.vault, '--state', self.state,
                                 '--event', 'UserPromptSubmit'], '', env=env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_vault_cli_ignores_planted_modules(self):
        entry = self.vault / 'beyin.py'
        for argv in (['--version'], ['doctor', '--json'], ['sync'], ['context', 'kuantum']):
            with self.subTest(argv=argv):
                result = self.run_entry([entry, *argv])
                self.assertEqual(result.returncode, 0, result.stderr)
        doctor = self.run_entry([entry, 'doctor', '--json'])
        self.assertIn('lifecycle', json.loads(doctor.stdout))

    def test_helper_scripts_run_by_path_ignore_planted_modules(self):
        # The release worker the session hook detaches, the bridge hook of linked projects, the
        # capture tool the hotkey runs, the CLI file a scheduled check spawns, and the Hermes
        # setup tool and web view the docs run by path.
        for argv in ([ '-B', self.scripts / 'beyin_v3_releases.py', '--help'],
                     [self.scripts / 'beyin_v3_bridge.py', '--help'],
                     [self.scripts / 'beyin_v3_yakala.py', '--help'],
                     [self.scripts / 'beyin_v3_cli.py', '--help'],
                     [self.scripts / 'beyin_v3_hermes_compat.py', '--help'],
                     [self.scripts / 'beyin_v3_web.py', '--help']):
            with self.subTest(script=Path(argv[-2]).name):
                result = self.run_entry(argv)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_scheduled_check_children_ignore_planted_modules(self):
        result = self.run_entry([self.scripts / 'beyin_v3_cli.py', '--vault', self.vault, '--state', self.state,
                                 'sync'])
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_guard_holds_when_the_folder_is_added_again(self):
        # The runtime puts its folder back at index 0 when it is loaded by path; under another
        # spelling and after invalidate_caches() the folder must still serve only Beyin modules.
        code = (
            'import importlib, importlib.util, sys\n'
            'scripts, alias, names = sys.argv[1], sys.argv[2], sys.argv[3:]\n'
            'sys.path.append(scripts)\n'
            'import beyin_v3_import_guard\n'
            'beyin_v3_import_guard.protect(scripts)\n'
            'sys.path.insert(0, alias)\n'
            'importlib.invalidate_caches()\n'
            'for name in names:\n'
            '    try:\n'
            '        __import__(name)\n'
            '    except ImportError:\n'
            '        pass\n'
            'spec = importlib.util.find_spec("beyin_v3_sync")\n'
            'sys.stdout.buffer.write((spec.origin if spec else "").encode("utf-8"))\n')
        # -I also ignores PYTHONIOENCODING, so print() would write the vault path ("Ölçüm") to the
        # pipe in the Windows ANSI code page; the child writes UTF-8 bytes itself, as run_entry reads.
        alias = str(self.scripts) + os.sep + '.'
        result = self.run_entry(['-I', '-c', code, self.scripts, alias, *PLANTED, *ABSENT])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()).resolve(), (self.scripts / 'beyin_v3_sync.py').resolve())


if __name__ == '__main__':
    unittest.main()
