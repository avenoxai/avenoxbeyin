#!/usr/bin/env python3
"""What a hook process loads before it can work: it is new for every prompt, edit and stop."""
from contextlib import closing
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest

from v3_package_helpers import ROOT, ScratchDirectory, isolated_env

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_files import sqlite_uri
from beyin_v3_sync import SyncEngine


class HookStartupTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_JEV_DISABLE='1', BEYIN_UPDATES_OFF='1')

    def test_the_address_opens_the_file_it_names(self):
        names = ['İğne kasası #1 %20', '100%25', 'a&mode=memory', "tek'tırnak"]
        if sys.platform != 'win32':  # Windows allows no question mark in a name
            names += ['soru?mode=memory', 'ters\\bölü']
        for name in names:
            with self.subTest(name):
                file = (self.root / name / 'x.sqlite3').resolve()
                file.parent.mkdir()
                with closing(sqlite3.connect(file)) as db, db:
                    db.execute('CREATE TABLE t(name)')
                    db.execute('INSERT INTO t VALUES (?)', (name,))
                with closing(sqlite3.connect(sqlite_uri(file), uri=True)) as db:
                    self.assertEqual(db.execute('SELECT name FROM t').fetchall(), [(name,)])
                    with self.assertRaises(sqlite3.OperationalError):
                        db.execute('DELETE FROM t')
                with closing(sqlite3.connect(sqlite_uri(file, 'rw'), uri=True)) as db:
                    db.execute('DELETE FROM t')
        with self.assertRaises(sqlite3.OperationalError):
            sqlite3.connect(sqlite_uri(self.root.resolve() / 'yok.sqlite3', 'rw'), uri=True)
        self.assertFalse((self.root / 'yok.sqlite3').exists())

    def test_the_address_of_windows_paths(self):
        self.assertEqual(sqlite_uri(PureWindowsPath('C:\\Kasa #1\\a.db')), 'file:///C:/Kasa %231/a.db?mode=ro')
        # SQLite wants an empty host before a network path.
        self.assertEqual(sqlite_uri(PureWindowsPath('//sunucu/pay/a.db')), 'file:////sunucu/pay/a.db?mode=ro')

    def test_every_connection_uses_the_shared_address(self):
        # Path.as_uri names the server as the host, and SQLite opens no address with a host. Only the fallback for
        # a package without beyin_v3_files.py may still build one.
        own = [f'{path.relative_to(ROOT).as_posix()}:{number}'
               for path in (*SCRIPTS.glob('*.py'), ROOT / 'scripts/beyin_v3.py', ROOT / 'scripts/install_v3.py')
               for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1)
               if re.search(r"""as_uri\(\)\s*\+\s*["']\?mode=""", line) and 'sqlite_uri = lambda' not in line
               and 'sqlite_uri = os.unlink, lambda' not in line]
        self.assertEqual(own, [])

    @unittest.skipUnless(sys.platform == 'win32', 'a network path of Windows')
    def test_state_on_a_network_share(self):
        vault, state = self.root / 'kasa', self.root / 'state'
        vault.mkdir()
        (vault / 'fener.md').write_text('# Turnusol feneri\nMora boyanacak.\n', encoding='utf-8')
        share = Path(f'//localhost/{state.drive[0]}$', *state.parts[1:])
        try:
            share.parent.stat()
        except OSError:
            self.skipTest('this account cannot open the administrative share of the drive')

        def run(*args, cwd=vault):
            result = subprocess.run([sys.executable, '-B', *map(str, args)], cwd=cwd, env=self.env, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, encoding='utf-8', timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            return result.stdout

        install = (ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', share)
        run(*install, cwd=self.root)
        run('beyin.py', 'sync')
        run('beyin.py', 'receipt', '--harness', 'claude', '--event-id', 'fener', '--summary', 'Fener yazıldı', '--ref', 'fener.md')
        run('beyin.py', 'learn', '--candidate', 'Fener mora boyanır', '--source', 'fener.md', '--scope', 'global')
        self.assertIn('Fener mora', run('beyin.py', 'learn', '--list'))
        run('beyin.py', 'receipt-forget', '--event-id', 'fener')
        self.assertNotIn('OperationalError', run('beyin.py', 'doctor'))
        run(*install, cwd=self.root)

    def exercise(self, scripts, imports=False):
        vault, state = self.root / 'kasa', self.root / 'state'
        vault.mkdir()
        (vault / 'fener.md').write_text('# Turnusol feneri\nMora boyanacak.\n', encoding='utf-8')
        engine = SyncEngine(vault, state)
        engine.sync()
        self.addCleanup(engine.store.close)
        for event in ('UserPromptSubmit', 'SessionStart', 'PostToolUse', 'Stop'):
            with self.subTest(event):
                payload = dict(hook_event_name=event, session_id='s', cwd=str(vault), prompt='Turnusol feneri ne renk?',
                               source='startup', tool_name='Edit', tool_input={'file_path': str(vault / 'fener.md')})
                flags = ['-X', 'importtime'] if imports else []
                done = subprocess.run([sys.executable, *flags, str(scripts / 'beyin_v3_hook.py'),
                                       '--vault', str(vault), '--state', str(state), '--harness', 'claude'],
                                      input=json.dumps(payload), capture_output=True, encoding='utf-8', env=self.env, cwd=vault)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertFalse((state / 'hook-error.json').exists())
                if event == 'UserPromptSubmit':
                    self.assertIn('Mora boyanacak', done.stdout)
                if not imports or event == 'SessionStart':
                    continue
                if event != 'UserPromptSubmit':
                    self.assertNotIn('Mora boyanacak', done.stdout)
                loaded = {line.rpartition('|')[2].strip() for line in done.stderr.splitlines()}
                self.assertIn('beyin_v3', loaded)
                self.assertFalse({'urllib.parse', 'urllib.request'} & loaded)
                if event == 'PostToolUse':
                    self.assertNotIn('tempfile', loaded)

    @unittest.skipIf(sys.version_info < (3, 13), 'pathlib itself loads urllib.parse here')
    def test_hooks_start_without_the_address_parser(self):
        self.exercise(SCRIPTS, imports=True)

    def test_hooks_work_beside_an_older_files_module(self):
        """An update or rollback that stopped halfway can leave the module without the new function."""
        scripts = self.root / 'scripts'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('__pycache__'))
        with (scripts / 'beyin_v3_files.py').open('a', encoding='utf-8') as older:
            older.write('\n\ndel sqlite_uri\n')
        self.exercise(scripts)


if __name__ == '__main__':
    unittest.main()
