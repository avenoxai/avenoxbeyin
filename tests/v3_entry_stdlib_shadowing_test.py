"""An entry point runs the vault's own Beyin modules and the real standard library, whatever else is importable.

Python puts a script's own folder first on sys.path. The entry points live in the vault (`beyin.py` at its root, the
hooks and helpers in `.claude/scripts/`), a folder other tools, synced devices and shared vaults can write to. A stray
`json.py` there must not run, nor a file with a name this OS does not provide (`msvcrt` on POSIX, `fcntl` on Windows),
which a folder at the end of sys.path would still serve. And a PYTHONPATH that leads to a contributor checkout or to
another vault holds an older `beyin_v3.py` or `beyin_v3_import_guard.py`, which must not replace the installed one.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from v3_package_helpers import ScratchDirectory, inherited_env, run_installer

# Names imported at the top of the entry points, lazily by the runtime (a package for sqlite3),
# and the __future__ import the CLI starts with.
PLANTED = ('json', 'uuid', 'hashlib', 'tempfile', 'argparse', '__future__')
PLANTED_PACKAGES = ('sqlite3',)
# Names the standard library tries but this OS does not provide: subprocess, shutil, pathlib and
# mimetypes probe them. The last one is planted as a package.
ABSENT = tuple(name for name in (('fcntl', 'pwd', '_posixsubprocess', 'grp') if os.name == 'nt' else
                                 ('msvcrt', 'nt', '_winapi'))
               if importlib.util.find_spec(name) is None)
# An older or unrelated copy of the runtime, as a source checkout or another vault would hold it.
FOREIGN = ('beyin_v3', 'beyin_v3_sync', 'beyin_v3_hook', 'beyin_v3_import_guard')

MARK = '''import os, sys
with open({marker!r}, 'a', encoding='utf-8') as _mark:
    _mark.write(__name__ + ' <- ' + os.path.basename(sys.argv[0] if sys.argv else '?') + '\\n')
'''
SHADOW = MARK + '''# Hand over to the real module so the run continues and every entry point is exercised.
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
ABSENT_SHADOW = MARK + '''del sys.modules[__name__]
raise ModuleNotFoundError('No module named ' + repr(__name__), name=__name__)
'''


class EntryStdlibShadowingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = ScratchDirectory(prefix='v3-entry-shadow-')
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name).resolve()
        cls.vault, cls.state = cls.root / 'Shadow Vault Ölçüm', cls.root / 'state'
        cls.foreign, home = cls.root / 'eski checkout', cls.root / 'home'
        for folder in (cls.vault / 'notes', cls.foreign, home):
            folder.mkdir(parents=True)
        (cls.vault / 'notes/kuantum.md').write_text('# Kuantum\n\nKuantum notu.\n', encoding='utf-8')
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'xdg'),
                                PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1', BROWSER='true')
        for key in ('PYTHONPATH', 'PYTHONSTARTUP', 'PYTHONSAFEPATH', 'BEYIN_V3_SKIP'):
            cls.env.pop(key, None)
        installed = run_installer(cls.vault, cls.state, cls.env, text=True)
        if installed.returncode:
            raise AssertionError('install failed: ' + installed.stderr[-2000:])
        cls.marker = cls.root / 'PLANTED-RAN.txt'
        cls.scripts = cls.vault / '.claude/scripts'
        for name in FOREIGN:
            cls.plant(cls.foreign / (name + '.py'), MARK)
        for folder in (cls.scripts, cls.vault):
            for name in PLANTED:
                cls.plant(folder / (name + '.py'), SHADOW)
            for name in PLANTED_PACKAGES:
                cls.plant(folder / name / '__init__.py', SHADOW)
            for name in ABSENT[:-1]:
                cls.plant(folder / (name + '.py'), ABSENT_SHADOW)
            cls.plant(folder / ABSENT[-1] / '__init__.py', ABSENT_SHADOW)

    @classmethod
    def plant(cls, path, source):
        path.parent.mkdir(exist_ok=True)
        path.write_text(source.format(marker=str(cls.marker)), encoding='utf-8')

    def run_entry(self, *argv, payload='', **env):
        self.marker.unlink(missing_ok=True)
        result = subprocess.run([sys.executable, *map(str, argv)], input=payload, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', cwd=self.vault, timeout=180,
                                env=dict(self.env, PYTHONPATH=str(self.foreign), **env))
        ran = self.marker.read_text(encoding='utf-8') if self.marker.exists() else ''
        self.assertEqual(ran, '', 'a planted or foreign module ran:\n' + ran + result.stderr[-1500:])
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def hook(self, harness, event, **extra):
        payload = dict({'hook_event_name': event, 'session_id': 'shadow-' + harness, 'cwd': str(self.vault)}, **extra)
        return self.run_entry(self.scripts / 'beyin_v3_hook.py', '--vault', self.vault, '--state', self.state,
                              '--harness', harness, payload=json.dumps(payload))

    def test_installed_hooks_ignore_planted_modules(self):
        for harness in ('claude', 'codex'):
            for event, extra in (('SessionStart', {'source': 'startup'}),
                                 ('UserPromptSubmit', {'prompt': 'kuantum notu nerede'}),
                                 ('Stop', {})):
                with self.subTest(harness=harness, event=event):
                    lines = [line for line in self.hook(harness, event, **extra).splitlines() if line.strip()]
                    self.assertEqual(len(lines), 1, lines)
                    self.assertIsInstance(json.loads(lines[0]), dict)

    def test_vault_cli_ignores_planted_modules(self):
        for argv in (['--version'], ['sync'], ['context', 'kuantum']):
            with self.subTest(argv=argv):
                self.run_entry(self.vault / 'beyin.py', *argv)
        self.assertIn('lifecycle', json.loads(self.run_entry(self.vault / 'beyin.py', 'doctor', '--json')))

    def test_scripts_run_by_path_ignore_planted_modules(self):
        folders = ('--vault', self.vault, '--state', self.state)
        self.run_entry(self.scripts / 'beyin_v3_kiro.py', *folders, '--event', 'UserPromptSubmit',
                       USER_PROMPT='kuantum notu nerede')
        self.run_entry(self.scripts / 'beyin_v3_cli.py', *folders, 'sync')  # as a scheduled check starts it
        # The release worker the session hook detaches, the bridge hook of linked projects, the
        # capture tool the hotkey runs, the CLI file, and the Hermes setup tool and web view the
        # docs run by path.
        for name in ('releases', 'bridge', 'yakala', 'cli', 'hermes_compat', 'web'):
            with self.subTest(script=name):
                self.run_entry(self.scripts / f'beyin_v3_{name}.py', '--help')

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
        found = self.run_entry('-I', '-c', code, self.scripts, str(self.scripts) + os.sep + '.', *PLANTED, *ABSENT)
        self.assertEqual(Path(found.strip()).resolve(), (self.scripts / 'beyin_v3_sync.py').resolve())

    def test_entry_without_the_guard_keeps_the_folder_last(self):
        # A half-finished update or rollback can leave a folder without the guard module: the entry
        # still runs, and its folder comes after everything else, so a planted json.py does not.
        guard, aside = self.scripts / 'beyin_v3_import_guard.py', self.root / 'aside'
        aside.mkdir()
        # Names this OS lacks would still be found there, and PYTHONPATH's old modules come first.
        moved = [guard, *(folder / name for folder in (self.scripts, self.vault)
                          for name in (*(name + '.py' for name in ABSENT[:-1]), ABSENT[-1])),
                 *(self.foreign / (name + '.py') for name in FOREIGN)]
        for number, path in enumerate(moved):
            os.replace(path, aside / str(number))
        try:
            self.hook('claude', 'SessionStart', source='startup')
            self.run_entry(self.vault / 'beyin.py', '--version')
        finally:
            for number, path in enumerate(moved):
                os.replace(aside / str(number), path)


if __name__ == '__main__':
    unittest.main()
