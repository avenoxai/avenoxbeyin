#!/usr/bin/env python3
"""One prompt looks at each folder once, and still leaves out every note it left out before (#1534)."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_passage as passage
import beyin_v3_sync as sync

QUERY = 'nebula kalibrasyon planı'
POSIX = unittest.skipUnless(os.name == 'posix', 'needs POSIX permissions')


def link_folder(link, target):
    """A folder link that needs no privilege: a junction on Windows, a symlink elsewhere."""
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def unlink_folder(link):
    os.rmdir(link) if os.name == 'nt' else link.unlink()


class FolderMemoryTest(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix='v3-folder-memory-')
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()

    def link_file(self, link, target):
        try:
            link.symlink_to(target)
        except OSError as error:
            if getattr(error, 'winerror', None) == 1314:
                self.skipTest('file symlinks need a privilege on this Windows machine')
            raise

    def index(self, *sources):
        for source in sources:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'---\nid: {path.stem}\nkind: note\n---\nNebula kalibrasyon planı: {path.stem} aynası.\n',
                            encoding='utf-8')
        engine = sync.SyncEngine(self.vault, self.root / 'state')
        now = time.time_ns
        for minute in (0, 1):  # the second sync reads the same signatures again and settles them
            with patch.object(sync.time, 'time_ns', side_effect=lambda: now() + minute * 60_000_000_000):
                self.assertEqual(engine.sync()['status'], 'succeeded')
        self.store = engine.store
        self.records, _ = self.store._signed_records()
        self.assertEqual({r['source'] for r in self.records}, set(sources))

    def eligible(self, records=None, unchanged=lambda record, path: True):
        """The gate with every signature trusted: only the look at the path can leave a note out."""
        found, stale = self.store._eligible(records=self.records if records is None else records, unchanged=unchanged)
        return {record['id'] for record in found}, stale

    def assertLeftOut(self, *ids):
        every = {record['id'] for record in self.records}
        for unchanged in (lambda record, path: True, None):
            with self.subTest(signatures=unchanged is not None):
                self.assertEqual(self.eligible(unchanged=unchanged), (every - set(ids), len(ids)))
        delivered = self.store.context_for('claude', QUERY, strict=True, limit=50, budget_chars=20000)
        self.assertEqual({record['id'] for record in delivered['records']}, every - set(ids))

    def test_each_folder_is_looked_at_once(self):
        folders = ['a', 'a/b', 'a/b/c', 'a/b/c/d']
        self.index(*(f'a/b/c/d/n{number}.md' for number in range(40)))
        records, unchanged = self.store._signed_records()
        self.assertIsNotNone(unchanged)
        looked = []

        def counted(read):
            def record(path, *args, **kwargs):
                looked.append(os.fspath(path).replace(os.sep, '/'))
                return read(path, *args, **kwargs)
            return record

        with patch.object(os, 'lstat', counted(os.lstat)), patch.object(os, 'stat', counted(os.stat)):
            found, stale = self.eligible(records, unchanged)
        self.assertEqual((len(found), stale), (40, 0))
        for folder in folders:
            self.assertEqual(looked.count((self.vault / folder).as_posix()), 1, folder)
            self.assertLessEqual(looked.count((self.vault / folder / '.git').as_posix()), 1, folder)
        # The note itself is never remembered: it can be replaced by a link at any moment.
        self.assertEqual({looked.count((self.vault / record['source']).as_posix()) for record in self.records}, {1})

    def test_links_out_of_the_vault(self):
        self.index('kalan/a.md', 'kalan/b.md', 'giden/alt/c.md', 'giden/alt/d.md')
        outside = self.root / 'dis'
        outside.mkdir()
        os.replace(self.vault / 'giden', outside / 'giden')
        link_folder(self.vault / 'giden', outside / 'giden')
        self.assertLeftOut('c', 'd')
        os.replace(self.vault / 'kalan/b.md', outside / 'b.md')
        self.link_file(self.vault / 'kalan/b.md', outside / 'b.md')
        self.assertLeftOut('b', 'c', 'd')

    def test_a_note_moved_into_a_private_folder_with_a_link_left_behind(self):
        self.index('konu/a.md', 'konu/b.md', 'dizin/alt/c.md', 'dizin/alt/d.md', 'arsiv/e.md')
        private = self.vault / 'private'
        private.mkdir()
        os.replace(self.vault / 'dizin', private / 'dizin')
        link_folder(self.vault / 'dizin', private / 'dizin')
        os.replace(self.vault / 'arsiv', self.vault / 'eski')
        link_folder(self.vault / 'arsiv', self.vault / 'eski')  # an ordinary folder stays readable
        self.assertLeftOut('c', 'd')
        os.replace(self.vault / 'konu/b.md', private / 'b.md')
        self.link_file(self.vault / 'konu/b.md', Path('../private/b.md'))
        self.assertLeftOut('b', 'c', 'd')

    def test_nested_repositories(self):
        self.index('kalan/a.md', 'depo/alt/b.md', 'depo/alt/c.md', 'modul/d.md', 'ust/depo/e.md', 'ust/f.md')
        (self.vault / '.git').mkdir()  # the vault's own repository hides nothing
        (self.vault / 'depo/.git').mkdir()
        (self.vault / 'modul/.git').write_text('gitdir: ../.git/modules/modul\n', encoding='utf-8')
        (self.vault / 'ust/depo/.git').mkdir()
        self.assertLeftOut('b', 'c', 'd', 'e')

    def test_a_repository_marked_by_a_dangling_link(self):
        self.index('kalan/a.md', 'depo/b.md')
        self.link_file(self.vault / 'depo/.git', 'yok')
        self.assertLeftOut('b')

    @POSIX
    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root reads every folder')
    def test_unreadable_missing_and_replaced_paths(self):
        self.index('kalan/a.md', 'kilit/b.md', 'yok/c.md', 'klasor/d.md')
        (self.vault / 'yok/c.md').unlink()
        (self.vault / 'yok').rmdir()
        (self.vault / 'klasor/d.md').unlink()
        (self.vault / 'klasor/d.md').mkdir()
        locked = self.vault / 'kilit'
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.assertLeftOut('b', 'c', 'd')

    def test_odd_paths_in_the_index_get_the_full_checks(self):
        self.index('dir/a.md', 'Şehir İ/ğ.md')
        (self.root / 'x.md').write_text('outside', encoding='utf-8')
        record = next(r for r in self.records if r['id'] == 'a')
        odd = ['../x.md', str(self.root / 'x.md'), str(self.vault / 'dir/a.md'), 'dir/../dir/a.md', 'dir', '.', '..',
               '', None, 5, 'dir/a.md\x00', 'yok/a.md']
        for source in odd:
            with self.subTest(source):
                self.assertEqual(self.eligible([dict(record, source=source)])[0], set())
        # Another spelling of an ordinary note was accepted before and still is.
        for source in ('dir//a.md', './dir/a.md', 'dir/./a.md', 'dir/a.md'):
            with self.subTest(source):
                self.assertEqual(self.eligible([dict(record, source=source)]), ({'a'}, 0))
        self.assertLeftOut()

    def test_the_shortcut_never_vouches_for_a_path_the_full_checks_refuse(self):
        self.index('dir/a.md', 'dir/b.c.md', 'Şehir İ/ğ.md')
        (self.root / 'x.md').write_text('outside', encoding='utf-8')
        plain, link = self.store._plain_sources(), self.store._link_check()
        for source in ('dir/a.md', 'dir/b.c.md', 'Şehir İ/ğ.md'):
            self.assertTrue(plain(source), source)
        odd = ['../x.md', '..\\x.md', 'dir\\..\\..\\x.md', 'dir/..\\../x.md', 'dir\\a.md', 'dir/a.md.', 'dir/a.md ',
               'dir /a.md', 'dir./a.md', '.. /x.md', '.../x.md', 'dir/a.md::$DATA', 'dir/a.md:x', 'C:x.md', 'C:/x.md',
               str(self.root / 'x.md'), '/x.md', 'dir', 'NUL', 'dir/NUL', 'dir/CON.md', 'dir/yok.md']
        for source in odd:
            with self.subTest(source):
                if plain(source):
                    self.assertEqual(self.store._source(source), source)
                    link(source)
                if os.name == 'nt':
                    self.assertFalse(plain(source))

    def test_a_vault_reached_through_a_link_gets_the_full_checks(self):
        self.index('dir/a.md')
        moved = self.root / 'moved'
        os.replace(self.vault, moved)
        link_folder(self.vault, moved)
        self.assertEqual(self.eligible(), (set(), 1))

    def assertCheckedAgain(self, change):
        """`change` runs while passages are ranked; the bytes at the old path stay the same."""
        self.index('kalan/a.md', 'konu/b.md')
        original, passes = passage.build, []

        def build(*args, **kwargs):
            passes.append(1)
            if len(passes) == 1:
                change()
            return original(*args, **kwargs)
        with patch.object(passage, 'build', build):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual({record['id'] for record in result['records']}, {'a'})
        self.assertEqual(len(passes), 2)  # the first answer was refused and the second search looked again

    def test_the_check_before_delivery_sees_a_folder_moved_away(self):
        self.assertCheckedAgain(self.move_to_private)

    def test_the_check_before_delivery_sees_a_new_repository(self):
        self.assertCheckedAgain(lambda: (self.vault / 'konu/.git').mkdir())

    def move_to_private(self):
        private = self.vault / 'private'
        private.mkdir()
        os.replace(self.vault / 'konu', private / 'konu')
        link_folder(self.vault / 'konu', private / 'konu')

    def test_a_folder_swapped_in_the_middle_of_a_pass(self):
        """The prompt search remembers the folder but checks again before delivery. A search without that
        second check looks at the folder for every note, so what comes after the swap is left out."""
        self.index(*(f'konu/n{number}.md' for number in range(6)))
        outside, folder = self.root / 'dis', self.vault / 'konu'
        judge = runtime.effective_visibility
        for strict, delivered in ((True, 0), (False, 3)):
            seen = []

            def swapping(record):
                seen.append(1)
                if len(seen) == 4:
                    os.replace(folder, outside)
                    link_folder(folder, outside)
                return judge(record)
            with self.subTest(strict=strict), patch.object(runtime, 'effective_visibility', swapping):
                result = self.store.context_for('claude', QUERY, strict=strict, limit=20, budget_chars=20000)
                self.assertEqual(len(result['records']), delivered)
            unlink_folder(folder)
            os.replace(outside, folder)

    def test_two_prompts_in_one_process_share_nothing(self):
        self.index('kalan/a.md', 'konu/b.md')
        self.assertLeftOut()
        self.move_to_private()
        self.assertLeftOut('b')


if __name__ == '__main__':
    unittest.main()
