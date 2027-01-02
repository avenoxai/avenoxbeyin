"""Encrypted backup inventory and restore use the same portable path policy."""
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yedek_files as files


class BackupFilesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.vault = Path(directory.name) / 'vault'
        self.state = self.vault / 'local'
        self.vault.mkdir()

    def put(self, name, data=b'example'):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def scan(self):
        return files.scan(self.vault, self.state)

    def test_data_only_with_private_notes_and_receipt_markers(self):
        receipt = 'receipts/' + 'a' * 64 + '.md'
        names = ['Private/note.md', 'daily/2026-01-01.md', 'companion/Rules.md', 'attachments/img.PNG',
                 receipt, receipt + '.private-0.json', receipt + '.view-provenance.json']
        for name in names:
            self.put(name)
        self.put(names[0], b'---\r\nvisibility: private\r\n---\r\n')
        for name in ('local/index.md', 'other/.git/config', 'other/README.md', '.git/notes.md',
                     '.claude/settings.local.json', '.beyin-note-write/data.txt', 'scripts/notes.md',
                     'token.txt', 'ŞİFRELER.txt', 'credentials.txt', 'receipts/other.json',
                     '.beyin-runtime.json', 'key.age', 'AGENTS.md', 'other.bak', 'note.sqlite'):
            self.put(name)
        found = self.scan()
        self.assertEqual(set(found), set(names))
        for name in names:
            self.assertEqual(files.read(self.vault, name, found[name]), (self.vault / name).read_bytes())

    def test_local_preview_names_whole_skipped_directories_without_listing_children(self):
        for path in ('auth docs.md', 'Şifre değiştirme.md', 'Arşiv/Önceki.md',
                     'local/state.md', '.git/name.md', 'code/a/.git', 'code/a/foo.md', 'run.sh'):
            self.put(path)
        skipped = []
        names = files.scan(self.vault, self.state, skipped=skipped)
        self.assertEqual(set(skipped), {'.git', 'local', 'code/a', 'run.sh'})
        self.assertEqual(len(names), 3)
        self.assertEqual(self.scan(), names)

    def test_invalid_names_and_aliases(self):
        for name in (None, 1, '', 'a/../b.md', 'a//b.md', 'a/./b.md', '/b.md', 'C:/b.md',
                     r'..\b.md', 'a.md:stream.md', 'a./b.md', 'a /b.md', 'a.md ', 'a\x00.md',
                     'con.md', 'COM¹.txt', 'LPT1 .txt', 'conin$.txt', 'SHORT~1/x.md', 'x\ud800.md',
                     'x/CLAUDE.md', 'sKiLL.md', 'GEMINI.md', '.git/config.md', 'x/agents.override.md',
                     'secret.txt', 'id_rsa.txt', 'hooks.py', 'run.sh', 'run.cmd', 'settings.json'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                files.validate(name)
        for names in (['x.md', 'x.md'], ['F/a.md', 'f/b.md'], ['ş.md', 's\u0327.MD'],
                      ['a.md', 'a.md/f.md'], ['A.MD/f.md', 'a.md']):
            with self.subTest(names=names), self.assertRaises(ValueError):
                files.validate_names(names)
        files.validate_names(['Özel/not.md', 'Özel/resim.JPG'])

    def test_changes_and_size_limit_stop_backup(self):
        note = self.put('example.md')
        old = self.scan()['example.md']
        note.write_bytes(b'changed size')
        with self.assertRaises(ValueError):
            files.read(self.vault, 'example.md', old)
        with patch.object(files, 'MAX_BYTES', 3), self.assertRaises(ValueError):
            self.scan()
        note.unlink()
        with self.assertRaises(ValueError):
            files.read(self.vault, 'example.md', old)

    @unittest.skipIf(os.name == 'nt', 'Windows cannot hold these names')
    def test_preview_finds_what_stops_the_backup(self):
        blocked = ['Bütçe ~2500 TL.md', 'Evi alalım mı?.md', 'büyük.mp4']
        for name in (*blocked, 'not.md', 'Özet/a.md'):
            self.put(name)
        self.put('büyük.mp4', b'x' * 9)
        with patch.object(files, 'MAX_BYTES', 8):
            with self.assertRaisesRegex(ValueError, 'kapsam --liste') as failed:
                self.scan()
            self.assertFalse(any(name in str(failed.exception) for name in blocked))
            found = []
            selected = files.scan(self.vault, self.state, blocking=found)
        self.assertEqual((sorted(found), set(selected)), (sorted(blocked), {'not.md', 'Özet/a.md'}))
        for name in blocked:
            (self.vault / name).unlink()
        self.put('Sınır/b.md')
        self.put('Sinir/c.md')
        with self.assertRaisesRegex(ValueError, 'kapsam --liste'):
            self.scan()
        found = []
        files.scan(self.vault, self.state, blocking=found)
        self.assertEqual(set(found), {'Sınır', 'Sinir'})

    def test_windows_open_and_path_have_distinct_clocks_but_detect_changes_within_each(self):
        name = 'örnek.md'
        self.put(name)
        expected = self.scan()[name]
        dev, ino, size, modified, created = expected
        opened = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0, st_nlink=1,
                                 st_dev=dev, st_ino=ino, st_size=size,
                                 st_mtime_ns=modified, st_ctime_ns=created + 1)
        with patch.object(files, '_WINDOWS', True, create=True):
            with patch.object(os, 'fstat', return_value=opened):
                self.assertEqual(files.read(self.vault, name, expected), b'example')
            for field in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns'):
                changed = SimpleNamespace(**vars(opened))
                setattr(changed, field, getattr(changed, field) + 1)
                with self.subTest(field=field), patch.object(os, 'fstat', side_effect=[opened, changed]):
                    with self.assertRaises(ValueError):
                        files.read(self.vault, name, expected)
                if field != 'st_ctime_ns':
                    with self.subTest(field=field), patch.object(os, 'fstat', return_value=changed):
                        with self.assertRaises(ValueError):
                            files.read(self.vault, name, expected)

    def test_reparse_points_are_never_files(self):
        info = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with self.assertRaises(ValueError):
            files._fingerprint(info)

    @unittest.skipUnless(os.name == 'posix', 'needs symlink privileges')
    def test_receipt_is_not_backed_up_without_its_privacy_marker(self):
        name = 'receipts/' + 'b' * 64 + '.md'
        item = self.put(name)
        (self.vault / (name + '.private-2.json')).symlink_to(item)
        with self.assertRaises(ValueError):
            self.scan()

    @unittest.skipUnless(os.name == 'posix', 'needs symlink privileges')
    def test_links_are_skipped_and_an_exchanged_parent_is_refused(self):
        self.put('inside/a.md')
        other = self.put('other.md')
        (self.vault / 'copy.md').hardlink_to(other)
        (self.vault / 'linked').symlink_to(self.vault / 'inside', target_is_directory=True)
        (self.vault / 'link.md').symlink_to(other)
        found = self.scan()
        self.assertEqual(set(found), {'inside/a.md'})
        (self.vault / 'inside').rename(self.vault / 'renamed')
        (self.vault / 'inside').symlink_to(self.vault / 'renamed', target_is_directory=True)
        with self.assertRaises(ValueError):
            files.read(self.vault, 'inside/a.md', found['inside/a.md'])


if __name__ == '__main__':
    unittest.main()
