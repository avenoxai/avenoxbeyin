"""A vault inside OneDrive, Dropbox, iCloud or Google Drive on Windows works like any other one."""
import ctypes
import hashlib
import importlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_bridge as bridge
import beyin_v3_note_metadata as metadata
from cloud_folder import ATTRIBUTE, Info, JUNCTION_TAG, SYMLINK_TAG, cloud_python
from v3_package_helpers import INSTALLER, ScratchDirectory, isolated_env

SESSION = '1234567890abcdef12345678'


def details(mode, attributes=ATTRIBUTE, tag=0):
    return SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag, st_nlink=1, st_size=1)


class LinkTest(unittest.TestCase):
    """The one difference between a link and a file of such a service is the tag."""

    def test_only_a_link_counts_as_a_link(self):
        for module, name in (('beyin_v3_hook_main', '_is_link_or_reparse'), ('beyin_v3_recap', '_is_link_or_reparse'),
                             ('beyin_v3_yakala', '_is_link')):
            is_link = getattr(importlib.import_module(module), name)
            with self.subTest(module=module):
                self.assertFalse(is_link(details(stat.S_IFREG | 0o644)))
                self.assertFalse(is_link(details(stat.S_IFDIR | 0o755)))
                self.assertTrue(is_link(details(stat.S_IFDIR | 0o755, tag=JUNCTION_TAG)))
                self.assertTrue(is_link(details(stat.S_IFLNK | 0o777, tag=SYMLINK_TAG)))


class ReplacementTest(unittest.TestCase):
    """note-edit writes a new file and renames it: what the service itself adds to a note is no reason to refuse."""

    def replace(self, attributes):
        """Replace a note that has these Windows attributes by a new file, which has none of them yet."""
        with ScratchDirectory(prefix='v3-cloud-') as folder:
            note = Path(folder) / 'not.md'
            note.write_bytes(b'eski')
            real = os.stat

            def shown(path, **options):
                info = real(path, **options)
                extra = attributes if os.fspath(path) == str(note) else 0
                return Info(info, st_file_attributes=stat.FILE_ATTRIBUTE_ARCHIVE | extra, st_reparse_tag=0)

            with (patch.object(os, 'name', 'nt'), patch.object(os, 'stat', shown),
                  patch.object(Path, 'lstat', lambda path: shown(path, follow_symlinks=False)),
                  patch.object(bridge, '_copy_windows_security_metadata'),
                  patch.object(bridge, '_check_windows_replacement_metadata')):
                with metadata.staged_note(note, b'yeni') as publish:
                    publish()
            return note.read_bytes()

    @unittest.skipIf(os.name == 'nt', 'attributes are simulated; see the next test')
    def test_a_note_kept_on_this_device_is_replaced(self):
        for attributes in (0x80000, 0x100000, 0x400000 | 0x1000 | 0x200 | ATTRIBUTE):
            with self.subTest(attributes=hex(attributes)):
                self.assertEqual(self.replace(attributes), b'yeni')
        for attributes in (stat.FILE_ATTRIBUTE_HIDDEN, stat.FILE_ATTRIBUTE_ENCRYPTED, stat.FILE_ATTRIBUTE_READONLY):
            with self.subTest(attributes=hex(attributes)), self.assertRaises(OSError):
                self.replace(attributes)

    @unittest.skipUnless(os.name == 'nt', 'Windows attribute and stream')
    def test_a_note_with_the_marks_of_onedrive_and_dropbox_is_replaced_on_windows(self):
        with ScratchDirectory(prefix='v3-cloud-') as folder:
            note = Path(folder) / 'not.md'
            note.write_bytes(b'eski')
            subprocess.run(['attrib', '+P', str(note)], capture_output=True, timeout=60, check=True)
            self.assertTrue(os.stat(note).st_file_attributes & 0x80000)
            Path(str(note) + ':com.dropbox.attributes').write_bytes(b'x')
            metadata.atomic_note(note, 'yeni')
            self.assertEqual(note.read_bytes(), b'yeni')

    def test_an_undo_moves_a_note_on_a_disk_without_hard_links(self):
        import beyin_v3_writelog as writelog
        with ScratchDirectory(prefix='v3-cloud-') as folder:
            note, archive = Path(folder).resolve() / 'not.md', Path(folder).resolve() / 'arşiv.md'
            note.write_bytes(b'metin')
            digest = hashlib.sha256(b'metin').hexdigest()
            with patch.object(os, 'link', side_effect=OSError(22, 'Incorrect function'), create=True):
                if os.name != 'nt':
                    with self.assertRaises(OSError):
                        writelog._move_without_replace(note, archive, digest)
                with patch.object(os, 'name', 'nt'):
                    writelog._move_without_replace(note, archive, digest)
            self.assertFalse(note.exists())
            self.assertEqual(archive.read_bytes(), b'metin')

    def test_only_dropbox_own_stream_does_not_stop_a_replacement(self):
        def check(*names):
            left = list(names)

            def following(_, info):
                if left:
                    info._obj.name = left.pop(0)
                    return 1
                return 0

            def first(path, level, info, flags):
                following(None, info)
                return 1

            kernel = SimpleNamespace(FindFirstStreamW=first, FindNextStreamW=following, FindClose=lambda handle: 1)
            with (patch.object(bridge, '_windows_security_descriptor', return_value=b''),
                  patch.object(ctypes, 'WinDLL', create=True, return_value=kernel),
                  patch.object(ctypes, 'get_last_error', create=True, return_value=38)):  # ERROR_HANDLE_EOF
                bridge._check_windows_replacement_metadata('note', 'staged')

        check('::$DATA')
        check('::$DATA', ':com.dropbox.attributes:$DATA')
        check(':com.dropbox.attrs:$DATA', '::$DATA')
        for name in (':benim:$DATA', ':com.dropbox.ignored:$DATA'):
            with self.subTest(name=name), self.assertRaisesRegex(OSError, 'alternate data streams'):
                check('::$DATA', ':com.dropbox.attrs:$DATA', name)


@unittest.skipUnless(sys.platform == 'linux', 'the simulation reads /proc and needs symlinks')
class CloudVaultTest(unittest.TestCase):
    def cloud(self, mode):
        tmp = ScratchDirectory(prefix='v3-cloud-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault = self.base / 'OneDrive - Örnek Şirketi/Belgeler/Beyin'
        self.vault.mkdir(parents=True)
        self.state = self.base / 'state'
        self.env = isolated_env(self.base / 'home')
        self.python = cloud_python(self.base / 'python', self.vault.parents[1], mode)
        self.write('knowledge/bahçe.md', '# Bahçe\n\nSardunya güneş ister.\n')
        self.run_script(INSTALLER, '--vault', self.vault, '--state', self.state)

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def run_script(self, script, *args, payload=None, code=0):
        done = subprocess.run([self.python, '-I', str(script), *map(str, args)], cwd=self.vault, env=self.env,
                              input=json.dumps(payload or {}).encode(), capture_output=True, timeout=300)
        self.assertEqual(done.returncode, code, (args, done.stdout.decode(), done.stderr.decode()))
        return done.stdout.decode() + done.stderr.decode()

    def beyin(self, *args, **options):
        return self.run_script(self.vault / 'beyin.py', *args, **options)

    def note_edit(self, name, old, new, sha256=None, **options):
        sha256 = sha256 or json.loads(self.beyin('note-read', name))['sha256']
        return self.beyin('note-edit', '--file', '-', **options,
                          payload={'source': name, 'expected_sha256': sha256, 'edits': [{'old': old, 'new': new}]})

    def checkpoint(self, body, step):
        return json.loads(self.beyin('checkpoint', '--session', SESSION, '--file', '-', payload={
            'card': {'label': 'oturum', 'body': body}, 'threads': [{'heading': 'Bahçe', 'next_step': step}]}))

    def in_vault_module(self, code):
        """What `code` prints with Beyin's modules on the path, under the simulated service."""
        start = f'import sys; sys.path.insert(0, {str(self.vault / ".claude/scripts")!r}); from pathlib import Path; '
        start += f'vault, state = Path({str(self.vault)!r}), Path({str(self.state)!r}); '
        done = subprocess.run([self.python, '-I', '-c', start + code], env=self.env, capture_output=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        return done.stdout.decode()

    def ordinary_day(self):
        self.note_edit('knowledge/bahçe.md', 'güneş', 'bol güneş')
        self.assertIn('bol güneş', (self.vault / 'knowledge/bahçe.md').read_text(encoding='utf-8'))
        for body, step in (('Sardunya konuşuldu.', 'saksı al'), ('Toprak seçildi.', 'toprak al')):
            self.assertEqual(self.checkpoint(body, step)['status'], 'succeeded')
        companion = next(self.vault.glob('*850-Companion'))
        self.assertIn('Toprak seçildi.', (companion / 'Last-Session.md').read_text(encoding='utf-8'))
        self.assertIn('toprak al', (companion / 'Threads.md').read_text(encoding='utf-8'))
        self.assertNotIn('kontrol edilemedi', self.beyin('recap', '--human'))
        self.assertIn('"active_threads": 1', self.beyin('triage'))
        shown = self.in_vault_module('import json, beyin_v3_web as w; print(json.dumps(w.Core(vault, state).inventory()))')
        self.assertIn('Core.md', shown)

    def test_an_ordinary_day_in_onedrive(self):
        self.cloud('onedrive')
        self.ordinary_day()

    def test_an_ordinary_day_on_the_google_drive_disk(self):
        self.cloud('drive')
        self.ordinary_day()

    def test_a_link_in_onedrive_stays_refused(self):
        self.cloud('onedrive')
        outside = self.base / 'dışarı'
        outside.mkdir()
        (outside / 'gizli.md').write_text('gizli\n', encoding='utf-8')
        os.symlink(outside, self.vault / 'junction-dış')
        os.symlink(self.vault / 'knowledge/bahçe.md', self.vault / 'knowledge/bağ.md')
        sha256 = json.loads(self.beyin('note-read', 'knowledge/bahçe.md'))['sha256']
        for name, old, reason in (('junction-dış/gizli.md', 'gizli', 'symlink or junction path rejected'),
                                  ('knowledge/bağ.md', 'güneş', 'symlink source rejected')):
            with self.subTest(name=name):
                self.assertIn(reason, self.note_edit(name, old, 'açık', sha256=sha256, code=1))
        self.assertEqual((outside / 'gizli.md').read_text(encoding='utf-8'), 'gizli\n')
        companion = next(self.vault.glob('*850-Companion'))
        companion.rename(outside / 'companion')
        os.symlink(outside / 'companion', self.vault / 'junction-850-Companion')
        checks = self.in_vault_module(
            'import beyin_v3_update as u, beyin_v3_recap as r, beyin_v3_yakala as y, beyin_v3_checkpoint as c\n'
            'linked = vault / "junction-850-Companion"\n'
            'plain = vault / "knowledge/bahçe.md"\n'
            'print(u._is_link(linked), y._agent_reparse(linked),'
            ' r._safe_regular_file(linked / "Core.md", vault))\n'
            'print(u._is_link(plain), y._agent_reparse(plain), r._safe_regular_file(plain, vault))\n'
            'try: c._read_plain_note(linked / "Core.md", vault)\n'
            'except ValueError as exc: print(exc)\n')
        self.assertEqual(checks.splitlines(), ['True True False', 'False False True',
                                               'reparse point in companion path'])


if __name__ == '__main__':
    unittest.main()
