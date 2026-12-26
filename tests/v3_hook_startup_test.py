#!/usr/bin/env python3
"""What a hook process loads before it can work: it is new for every prompt, edit and stop."""
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest

from v3_package_helpers import ROOT, ScratchDirectory, inherited_env

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_files import sqlite_uri
from beyin_v3_sync import SyncEngine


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

    @unittest.skipIf(sys.version_info < (3, 13), 'pathlib itself loads urllib.parse here')
    def test_hooks_start_without_the_address_parser(self):
        vault, state = self.root / 'kasa', self.root / 'state'
        vault.mkdir()
        (vault / 'fener.md').write_text('# Turnusol feneri\nMora boyanacak.\n', encoding='utf-8')
        engine = SyncEngine(vault, state)
        engine.sync()
        env = inherited_env(HOME=str(self.root), USERPROFILE=str(self.root), BEYIN_V3_NO_SPAWN='1',
                            BEYIN_JEV_DISABLE='1', BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8')
        for event in ('UserPromptSubmit', 'PostToolUse', 'Stop'):
            with self.subTest(event):
                payload = dict(hook_event_name=event, session_id='s', cwd=str(vault), prompt='Turnusol feneri ne renk?',
                               tool_name='Edit', tool_input={'file_path': str(vault / 'fener.md')})
                done = subprocess.run([sys.executable, '-X', 'importtime', str(SCRIPTS / 'beyin_v3_hook.py'),
                                       '--vault', str(vault), '--state', str(state), '--harness', 'claude'],
                                      input=json.dumps(payload), capture_output=True, encoding='utf-8', env=env, cwd=vault)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertEqual('Mora boyanacak' in done.stdout, event == 'UserPromptSubmit', done.stdout)
                loaded = {line.rpartition('|')[2].strip() for line in done.stderr.splitlines()}
                self.assertIn('beyin_v3', loaded)
                self.assertFalse({'urllib.parse', 'urllib.request'} & loaded)
                if event == 'PostToolUse':
                    self.assertNotIn('tempfile', loaded)

    def test_a_hook_never_looks_through_its_objects_for_cycles(self):
        """The process ends a moment later. At exit alone Python looked through them four times."""
        vault, state = self.root / 'kasa', self.root / 'state'
        vault.mkdir()
        driver = ('import atexit, gc, runpy, sys\n'
                  'atexit.register(lambda: print("gc", gc.isenabled(), gc.get_freeze_count() > 0, file=sys.stderr))\n'
                  'sys.argv = sys.argv[1:]\nsys.path[0] = sys.argv.pop(0)\n'
                  'runpy.run_path(sys.argv[0], run_name="__main__")\n')
        env = inherited_env(HOME=str(self.root), USERPROFILE=str(self.root), BEYIN_V3_NO_SPAWN='1',
                            BEYIN_JEV_DISABLE='1', BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8')
        for more in ((), ('--worker',)):
            with self.subTest(more):
                done = subprocess.run([sys.executable, '-c', driver, str(SCRIPTS), str(SCRIPTS / 'beyin_v3_hook.py'),
                                       '--vault', str(vault), '--state', str(state), '--harness', 'claude', *more],
                                      input=json.dumps(dict(hook_event_name='Stop', session_id='s', cwd=str(vault))),
                                      capture_output=True, encoding='utf-8', env=env, cwd=vault)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertEqual(done.stderr.splitlines()[-1], 'gc False True')

    def test_hooks_work_beside_an_older_files_module(self):
        """An update or rollback that stopped halfway can leave the module without the new function."""
        scripts, vault, state = self.root / 'scripts', self.root / 'kasa', self.root / 'state'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('__pycache__'))
        with (scripts / 'beyin_v3_files.py').open('a', encoding='utf-8') as older:
            older.write('\n\ndel sqlite_uri\n')
        vault.mkdir()
        (vault / 'fener.md').write_text('# Turnusol feneri\nMora boyanacak.\n', encoding='utf-8')
        SyncEngine(vault, state).sync()
        env = inherited_env(HOME=str(self.root), USERPROFILE=str(self.root), BEYIN_V3_NO_SPAWN='1',
                            BEYIN_JEV_DISABLE='1', BEYIN_UPDATES_OFF='1', PYTHONIOENCODING='utf-8')
        for event in ('UserPromptSubmit', 'SessionStart', 'PostToolUse', 'Stop'):
            with self.subTest(event):
                payload = dict(hook_event_name=event, session_id='s', cwd=str(vault), prompt='Turnusol feneri ne renk?',
                               source='startup', tool_name='Edit', tool_input={'file_path': str(vault / 'fener.md')})
                done = subprocess.run([sys.executable, str(scripts / 'beyin_v3_hook.py'), '--vault', str(vault),
                                       '--state', str(state), '--harness', 'claude'], input=json.dumps(payload),
                                      capture_output=True, encoding='utf-8', env=env, cwd=vault)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                self.assertFalse((state / 'hook-error.json').exists())
                if event == 'UserPromptSubmit':
                    self.assertIn('Mora boyanacak', done.stdout)

    def test_patterns_wait_for_their_first_use(self):
        import beyin_v3, beyin_v3_companion, beyin_v3_managed, beyin_v3_passage, beyin_v3_sync
        for module, name in ((beyin_v3, '_LONG_NAME_CASE'), (beyin_v3_companion, 'OPENING_TAG'),
                             (beyin_v3_managed, 'TABLE_HEADER'), (beyin_v3_passage, '_FENCE'),
                             (beyin_v3_sync, '_NOTE_LINK_TARGET')):
            self.assertNotIsInstance(getattr(module, name), re.Pattern, name)


if __name__ == '__main__':
    unittest.main()
