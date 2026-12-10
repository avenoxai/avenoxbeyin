#!/usr/bin/env python3
"""Skill mirroring stays cheap and bounded on every hook event.

The hook worker runs `sync_skills` after every drain. Vault content is not trusted: a shared or
synced vault, an imported skill or a user's own asset can put a very large file or a deep tree in
a skill folder. Mirroring must not read such a skill whole on every event, must not hold the
skills database lock while it reads, and must leave a skill over its bounds alone with a reason.
"""
from contextlib import closing, contextmanager
import builtins
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
import tracemalloc
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SIDES = ('.agents', '.claude', '.kiro')
OLD = time.time_ns() - 3600 * 10**9  # Written an hour ago: outside any timestamp-granularity window.


def module():
    spec = importlib.util.spec_from_file_location('v3_skills_tree_hash', ROOT / 'template/.claude/scripts/beyin_v3_skills.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class SkillTreeHashTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.m = module()

    def skill(self, name='sample', files=None):
        folder = self.vault / '.agents/skills' / name
        (folder / 'assets').mkdir(parents=True)
        files = files or {'SKILL.md': '---\nname: sample\ndescription: test\n---\n# sample\n',
                          'assets/notes.txt': 'reference text\n' * 50, 'run.py': 'print(1)\n'}
        for rel, text in files.items():
            path = folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8', newline='\n')
            os.utime(path, ns=(OLD, OLD))
        return folder

    @contextmanager
    def opened_vault_files(self, on_open=None):
        """Every file inside the vault that is opened, by any of the open entry points."""
        vault = os.path.realpath(self.vault) + os.sep
        seen = []
        real_os_open, real_io_open = os.open, io.open

        def note(path):
            try:
                full = os.path.realpath(os.fspath(path))
            except TypeError:
                return
            if full.startswith(vault):
                seen.append(full)
                if on_open:
                    on_open(full)

        def os_open(path, *args, **kwargs):
            note(path)
            return real_os_open(path, *args, **kwargs)

        def io_open(file, *args, **kwargs):
            if not isinstance(file, int):
                note(file)
            return real_io_open(file, *args, **kwargs)

        with mock.patch.object(os, 'open', os_open), mock.patch.object(io, 'open', io_open), \
                mock.patch.object(builtins, 'open', io_open):
            yield seen

    def test_unchanged_skill_is_not_read_again(self):
        for mode in ('copy', 'symlink'):
            with self.subTest(mode=mode):
                for folder in (*(self.vault / side for side in SIDES), self.state):
                    shutil.rmtree(folder, ignore_errors=True)
                self.state.mkdir()
                self.skill()
                first = self.m.sync_skills(self.vault, self.state, mode=mode)
                self.assertEqual((first['synced'], first['conflicts']), (['sample'], []))
                self.m.sync_skills(self.vault, self.state, mode=mode)  # Mirrors made by the first pass are seen once.
                with self.opened_vault_files() as seen:
                    steady = self.m.sync_skills(self.vault, self.state, mode=mode)
                self.assertEqual((steady['synced'], steady['conflicts']), (['sample'], []))
                self.assertEqual(seen, [], 'an unchanged skill was read again')

    def test_edits_after_caching_are_still_mirrored(self):
        self.skill()
        for _ in range(3):
            self.m.sync_skills(self.vault, self.state, mode='copy')
        edited = self.vault / '.claude/skills/sample/assets/notes.txt'
        edited.write_text('changed by the user\n', encoding='utf-8', newline='\n')
        result = self.m.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual((result['synced'], result['conflicts']), (['sample'], []))
        for side in SIDES:
            self.assertEqual((self.vault / side / 'skills/sample/assets/notes.txt').read_text(encoding='utf-8'),
                             'changed by the user\n')

    @unittest.skipIf(os.name == 'nt', 'Windows reports creation time as st_ctime, so a restored mtime is not visible')
    def test_same_size_edit_with_restored_mtime_is_still_mirrored(self):
        self.skill()
        for _ in range(3):
            self.m.sync_skills(self.vault, self.state, mode='copy')
        edited = self.vault / '.claude/skills/sample/run.py'
        before = edited.stat()
        edited.write_text('print(2)\n', encoding='utf-8', newline='\n')
        os.utime(edited, ns=(before.st_atime_ns, before.st_mtime_ns))
        result = self.m.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual((result['synced'], result['conflicts']), (['sample'], []))
        self.assertEqual((self.vault / '.agents/skills/sample/run.py').read_text(encoding='utf-8'), 'print(2)\n')

    def test_stored_hash_keeps_the_released_format(self):
        """Rollback and update read the same skills table: the digest must not change form."""
        folder = self.skill()
        self.m.sync_skills(self.vault, self.state, mode='copy')
        digest = hashlib.sha256()
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                digest.update(path.relative_to(folder).as_posix().encode())
                digest.update(b'\0')
                digest.update(path.read_bytes())
        with closing(sqlite3.connect(self.state / 'skills.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT name, hash FROM skills').fetchall(), [('sample', digest.hexdigest())])

    def test_large_asset_is_hashed_in_bounded_memory(self):
        folder = self.skill()
        size = 96 * 1024 * 1024
        with open(folder / 'assets/model.bin', 'wb') as handle:
            handle.truncate(size)
        tracemalloc.start()
        try:
            result = self.m.sync_skills(self.vault, self.state, mode='symlink')
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual((result['synced'], result['conflicts']), (['sample'], []))
        self.assertLess(peak, 32 * 1024 * 1024, 'the skill file was loaded whole')

    @unittest.skipIf(os.name == 'nt', 'a sparse file needs an explicit flag on Windows')
    def test_oversized_skill_is_never_read_and_left_unmanaged(self):
        folder = self.skill()
        limit = getattr(self.m, 'MAX_SKILL_BYTES', 512 * 1024 * 1024)
        with open(folder / 'model.bin', 'wb') as handle:
            handle.truncate(limit + 1)  # Sparse: no disk blocks, only an apparent size.
        tracemalloc.start()
        try:
            with self.opened_vault_files() as seen:
                result = self.m.sync_skills(self.vault, self.state, mode='symlink')
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 32 * 1024 * 1024)
        self.assertNotIn(os.path.realpath(folder / 'model.bin'), seen)
        self.assertEqual((result['unmanaged'], result.get('too_large'), result['conflicts']), (['sample'], ['sample'], []))
        self.assertFalse(os.path.lexists(self.vault / '.claude/skills/sample'))

    def test_skill_over_the_size_or_file_bounds_is_reported_not_mirrored(self):
        big = {'SKILL.md': 'skill\n', 'asset.txt': 'x' * 4096}
        many = {'SKILL.md': 'skill\n', **{f'node_modules/p{i}/index.js': '1' for i in range(40)}}
        for name, files, bound, value in (('big', big, 'MAX_SKILL_BYTES', 1024), ('many', many, 'MAX_SKILL_FILES', 20)):
            with self.subTest(bound=bound):
                self.skill(name, files)
                with mock.patch.object(self.m, bound, value):
                    result = self.m.sync_skills(self.vault, self.state, mode='copy')
                self.assertIn(name, result['unmanaged'])
                self.assertIn(name, result['too_large'])
                self.assertNotIn(name, result['conflicts'])
                self.assertFalse(os.path.lexists(self.vault / '.claude/skills' / name))
                with self.assertRaisesRegex(ValueError, 'too'):
                    with mock.patch.object(self.m, bound, value):
                        self.m.import_skill(self.vault, self.state, self.vault / '.agents/skills' / name, name=name + '-copy', mode='copy')
                # Within the bounds again, the same skill mirrors normally.
                result = self.m.sync_skills(self.vault, self.state, mode='copy')
                self.assertIn(name, result['synced'])

    def test_skill_contents_are_read_without_holding_the_database_lock(self):
        self.skill()
        db_path = self.state / 'skills.sqlite3'
        lock_free = []

        def try_lock(_path):
            other = sqlite3.connect(db_path, timeout=0, isolation_level=None)
            try:
                other.execute('BEGIN IMMEDIATE')
                other.execute('ROLLBACK')
                lock_free.append(True)
            except sqlite3.OperationalError:
                lock_free.append(False)
            finally:
                other.close()

        sqlite3.connect(db_path).close()
        with self.opened_vault_files(on_open=try_lock):
            result = self.m.sync_skills(self.vault, self.state, mode='symlink')
        self.assertEqual(result['conflicts'], [])
        self.assertTrue(lock_free)
        self.assertTrue(lock_free[0], 'skill files were read while the skills database was locked')


if __name__ == '__main__':
    unittest.main()
