#!/usr/bin/env python3
"""A directory the scan cannot list must not pass for deleted notes (#1367); synthetic fixtures only.

os.walk passes over a directory it cannot open. Sync then removed every record under it with
status "succeeded" and no warning, and a private note there stopped withholding the receipts
that describe it: the stored unreadable list held only files the walk had listed. Real install,
real database rows. The directory is closed with its mode bits where the process honours them,
and through os.walk's own onerror call everywhere else (Windows, root).
"""
from contextlib import ExitStack, contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from v3_package_helpers import inherited_env, install
from v3_receipt_unreadable_source_test import PRIVATE_NOTE, RECEIPT_READER
from v3_sync_test import load_module

WITHHELD = '[summary withheld: the receipt refers to a private or untrusted source]'


class UnreadableDirectoryTest(unittest.TestCase):
    GENERAL, PRIVATE = 'Zirkongenel karar kaydi.', 'Zirkongizli ayrinti kaydi.'
    FOLDER, SOURCE = 'notlar', 'notlar/gizli.md'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-unreadable-dir-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state, home = root / 'vault', root / 'state', root / 'home'
        self.vault.mkdir()
        home.mkdir()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                 LOCALAPPDATA=str(home / 'localappdata'), BEYIN_V3_NO_SPAWN='1',
                                 PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        for relative, text in (('genel/genel.md', 'Genel not.\n'), (self.SOURCE, PRIVATE_NOTE)):
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode('utf-8'))
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def beyin(self, *arguments):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments, '--json'], cwd=self.vault,
                              env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout.decode('utf-8'))

    def rows(self, query):
        db = sqlite3.connect(str(self.state / 'memory.sqlite3'))
        try:
            return [row[0] for row in db.execute(query)]
        finally:
            db.close()

    def assert_withheld(self, reason):
        # Read-only and without a sync first, the way the SessionStart hook reads receipts.
        done = subprocess.run([sys.executable, '-c', RECEIPT_READER, str(self.vault), str(self.state)],
                              cwd=self.vault, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        reader = json.loads(done.stdout.decode('utf-8'))
        self.assertEqual(reader['latest'], self.GENERAL, reason)
        source = 'receipts/' + hashlib.sha256(b'synthetic-private').hexdigest() + '.md'
        self.assertEqual(reader['recap'][source], [WITHHELD, [], {'private': 1, 'missing': 0}], reason)
        self.assertNotIn(self.PRIVATE, json.dumps(reader), reason)

    def walk_refusing(self, folder):
        """os.walk as it behaves when `folder` cannot be listed: onerror is told, nothing under it is yielded."""
        real_walk, closed = os.walk, self.vault / folder

        def walk(top, **kwargs):
            for directory, dirs, files in real_walk(top, **kwargs):
                yield directory, dirs, files
                if Path(directory) == closed.parent and closed.name in dirs:
                    dirs.remove(closed.name)
                    if kwargs.get('onerror') is not None:
                        kwargs['onerror'](PermissionError(errno.EACCES, 'Permission denied', str(closed)))
        return walk

    def sync_in_process(self, folder):
        module = load_module()
        engine = module.SyncEngine(self.vault, self.state)
        try:
            with mock.patch.object(module.os, 'walk', self.walk_refusing(folder)):
                return engine.sync()
        finally:
            getattr(engine.store, 'close', lambda: None)()

    def check_closed_directory(self, sync_closed):
        self.beyin('sync')
        # The private receipt is the newest one, so only the gate keeps it out of a session.
        self.beyin('receipt', '--event-id', 'synthetic-general', '--summary', self.GENERAL, '--ref', 'genel/genel.md')
        self.beyin('receipt', '--event-id', 'synthetic-private', '--summary', self.PRIVATE, '--ref', self.SOURCE)
        self.assert_withheld('the indexed private record withholds its receipt')

        for attempt in ('first', 'second'):
            # The second sync finds no record left to remember the path by: the list is carried over.
            sync = sync_closed()
            self.assertEqual(sync['status'], 'degraded', attempt)
            warning, = [item for item in sync['warnings'] if item.get('source') == self.FOLDER]
            self.assertIn('directory could not be read (PermissionError)', warning['reason'], attempt)
            self.assertNotIn(str(self.vault), json.dumps(sync['warnings']), attempt)
            self.assertEqual(self.rows(f"SELECT source FROM markdown_sources WHERE source='{self.SOURCE}'"), [], attempt)
            self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_unreadable_sources'"),
                             [json.dumps([self.SOURCE])], attempt)
            self.assert_withheld(f'{attempt} sync of a closed directory: visibility unknown, withheld')

    def check_reopened(self):
        self.assertEqual(self.beyin('sync')['status'], 'succeeded')
        self.assertEqual(self.rows(f"SELECT source FROM markdown_sources WHERE source='{self.SOURCE}'"), [self.SOURCE])
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_unreadable_sources'"), [])
        self.assert_withheld('the private record is back and withholds its receipt itself')

    def sync_stat_failure(self, relative, *, walk=False):
        target = self.vault / relative
        real_scandir, real_lstat = os.scandir, os.lstat
        failures = []

        def refuse(*args, **kwargs):
            failures.append(target)
            raise PermissionError(errno.EACCES, 'Permission denied')

        def lstat(path, **kwargs):
            if Path(path) == target:
                return refuse()
            return real_lstat(path, **kwargs)

        @contextmanager
        def scandir(path):
            with real_scandir(path) as entries:
                def checked(entry):
                    if Path(entry.path) != target:
                        return entry
                    return SimpleNamespace(name=entry.name, path=entry.path, stat=refuse)
                yield map(checked, entries)

        module = load_module()
        engine = module.SyncEngine(self.vault, self.state)
        try:
            with ExitStack() as patches:
                if walk:
                    patches.enter_context(mock.patch.object(os, 'walk', wraps=os.walk))
                    patches.enter_context(mock.patch.object(os, 'lstat', lstat))
                else:
                    patches.enter_context(mock.patch.object(os, 'scandir', scandir))
                result = engine.sync()
            self.assertTrue(failures)
            return result
        finally:
            getattr(engine.store, 'close', lambda: None)()

    def test_queued_directory_is_not_listed_after_lstat_failure(self):
        module = load_module()
        engine = module.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        target = self.vault / self.FOLDER
        real_lstat = os.lstat
        real_scandir = os.scandir
        listed = []

        def lstat(path, **kwargs):
            if Path(path) == target:
                raise PermissionError(errno.EACCES, 'Permission denied')
            return real_lstat(path, **kwargs)

        def scandir(path):
            listed.append(Path(path))
            return real_scandir(path)

        with mock.patch.object(os, 'lstat', lstat), mock.patch.object(os, 'scandir', scandir):
            result = engine.sync(full=True)
        self.assertNotIn(target, listed)
        self.assertEqual(result['status'], 'degraded')
        self.assertIn(self.FOLDER, [item['source'] for item in result['warnings']])

    @unittest.skipIf(os.name == 'nt', 'POSIX directory symlink test')
    def test_queued_directory_replaced_by_symlink_is_not_listed(self):
        module = load_module()
        engine = module.SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        target = self.vault / self.FOLDER
        outside = self.vault.parent / 'outside'
        outside.mkdir()
        (outside / 'external.md').write_text('external', encoding='utf-8')
        errors = []
        walk = engine._walk_vault(lambda name: False, set(), lambda exc, path: errors.append(path))
        next(walk)  # root has queued the original directory
        target.rename(self.vault.parent / 'original')
        target.symlink_to(outside, target_is_directory=True)
        with mock.patch.object(os, 'scandir', wraps=os.scandir) as listing:
            list(walk)
        self.assertNotIn(mock.call(str(target)), listing.call_args_list)
        self.assertEqual(errors, [str(target)])

    def test_unknown_entry_type_keeps_private_descendants_withheld(self):
        self.check_closed_directory(lambda: self.sync_stat_failure(self.FOLDER))
        self.check_reopened()

    def test_walk_does_not_descend_after_lstat_failure(self):
        self.check_closed_directory(lambda: self.sync_stat_failure(self.FOLDER, walk=True))
        self.check_reopened()

    def test_unclassified_new_entry_and_indexed_file_warn_without_absolute_paths(self):
        self.beyin('sync')
        (self.vault / 'new').mkdir()
        for relative in ('new', self.SOURCE):
            with self.subTest(relative=relative):
                result = self.sync_stat_failure(relative)
                self.assertEqual(result['status'], 'degraded')
                warning, = [w for w in result['warnings'] if w['source'] == relative]
                self.assertIn('PermissionError', warning['reason'])
                self.assertNotIn(str(self.vault), str(warning))
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_unreadable_sources'"),
                         [json.dumps([self.SOURCE])])

    def test_a_directory_the_walk_cannot_list_is_reported_and_keeps_its_receipts_withheld(self):
        self.check_closed_directory(lambda: self.sync_in_process(self.FOLDER))
        self.check_reopened()

    def test_a_directory_closed_by_its_mode_bits(self):
        folder = self.vault / self.FOLDER
        folder.chmod(0)
        self.addCleanup(folder.chmod, 0o700)
        try:
            os.listdir(folder)
        except PermissionError:
            pass
        else:
            self.skipTest('mode bits do not close a directory to this process (Windows, root)')
        finally:
            folder.chmod(0o700)

        def sync_closed():
            folder.chmod(0)
            try:
                return self.beyin('sync')
            finally:
                folder.chmod(0o700)

        self.check_closed_directory(sync_closed)
        self.check_reopened()

    def test_a_closed_directory_that_never_held_an_indexed_note_stays_quiet(self):
        # A volume's own lost+found or "System Volume Information" must not degrade every sync.
        (self.vault / 'bos').mkdir()
        self.beyin('sync')
        sync = self.sync_in_process('bos')
        self.assertEqual([sync['status'], sync['warnings'], sync['deleted']], ['succeeded', [], 0])
        self.assertEqual(self.rows("SELECT value FROM metadata WHERE key='index_unreadable_sources'"), [])


if __name__ == '__main__':
    unittest.main()
