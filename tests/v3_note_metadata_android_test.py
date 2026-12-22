# Android (Termux) note writes: the platform gate and the bionic backend.

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# ctypes is imported before any test patches sys.platform: its own import reads the
# platform name through sysconfig, and a patched 'android' would send it looking for
# Android's build data on a host that does not carry it.
import ctypes  # noqa: F401 - imported for that side effect, see above

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_note_metadata as metadata
from beyin_v3_note_metadata import _metadata_api


def _bionic_calls_available():
    """True when this host can serve the descriptor-based xattr calls bionic provides.

    glibc exports the same three calls, so a Linux host runs the Android backend
    through the fallback: the running process's own libc. macOS libc also exports
    flistxattr/fgetxattr/fsetxattr, but with an extra options argument, so the
    bionic signatures only hold on Linux.
    """
    if not sys.platform.startswith('linux'):
        return False
    for candidate in ('libc.so', None):
        try:
            lib = ctypes.CDLL(candidate, use_errno=True)
        except (OSError, TypeError):
            continue
        if all(hasattr(lib, name) for name in ('flistxattr', 'fgetxattr', 'fsetxattr')):
            return True
    return False


BIONIC_CALLS = _bionic_calls_available()


class _OsWithoutListxattr:
    """The os module as Termux ships it: no descriptor-based xattr bindings."""

    def __getattr__(self, name):
        if name in ('listxattr', 'getxattr', 'setxattr'):
            raise AttributeError(name)
        return getattr(os, name)


class _OsWithListxattr:
    """The os module of a Linux host, which binds the descriptor-based xattr calls."""

    listxattr = os.listxattr if hasattr(os, 'listxattr') else (lambda fd: [])
    getxattr = os.getxattr if hasattr(os, 'getxattr') else (lambda fd, name: b'')
    setxattr = os.setxattr if hasattr(os, 'setxattr') else (lambda fd, name, value: None)

    def __getattr__(self, name):
        return getattr(os, name)


class AndroidNoteMetadataTest(unittest.TestCase):
    def test_android_selects_the_bionic_backend(self):
        with patch.object(metadata, '_DarwinAttributes', return_value='darwin'), \
             patch.object(metadata, '_LinuxAttributes', return_value='linux'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'):
            with patch.object(metadata.sys, 'platform', 'android'):
                self.assertEqual(_metadata_api(), 'bionic')

    def test_older_termux_without_listxattr_selects_the_bionic_backend(self):
        with patch.object(metadata, '_LinuxAttributes', return_value='linux'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'), \
             patch.object(metadata, 'os', _OsWithoutListxattr()):
            with patch.object(metadata.sys, 'platform', 'linux'):
                self.assertEqual(_metadata_api(), 'bionic')

    def test_linux_with_os_xattr_keeps_the_linux_backend(self):
        with patch.object(metadata, '_LinuxAttributes', return_value='linux'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'), \
             patch.object(metadata, 'os', _OsWithListxattr()):
            with patch.object(metadata.sys, 'platform', 'linux'):
                self.assertEqual(_metadata_api(), 'linux')

    def test_darwin_keeps_the_darwin_backend(self):
        with patch.object(metadata, '_DarwinAttributes', return_value='darwin'), \
             patch.object(metadata, '_BionicAttributes', return_value='bionic'):
            with patch.object(metadata.sys, 'platform', 'darwin'):
                self.assertEqual(_metadata_api(), 'darwin')

    def test_unknown_platform_has_no_backend(self):
        with patch.object(metadata.sys, 'platform', 'freebsd'):
            self.assertIsNone(_metadata_api())

    @unittest.skipUnless(BIONIC_CALLS, 'the descriptor-based xattr calls bionic provides')
    def test_note_edit_writes_a_note_on_the_android_platform(self):
        from beyin_v3_sync import SyncEngine

        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / 'vault'
            vault.mkdir()
            state = Path(folder) / 'state'
            engine = SyncEngine(vault, state)
            self.addCleanup(engine.store.close)
            note = vault / 'Threads.md'
            note.write_bytes(b'alpha\nbeta\n')
            note.chmod(0o640)
            original = note.stat()
            request = {'source': 'Threads.md',
                       'expected_sha256': engine.note_read('Threads.md')['sha256'],
                       'edits': [{'old': 'alpha', 'new': 'ALPHA'}]}
            with patch.object(metadata.sys, 'platform', 'android'):
                engine.note_edit(request)
            final = note.stat()
            self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
            self.assertNotEqual(final.st_ino, original.st_ino)
            self.assertEqual((final.st_uid, final.st_gid, stat.S_IMODE(final.st_mode)),
                             (original.st_uid, original.st_gid, 0o640))

    @unittest.skipUnless(BIONIC_CALLS and hasattr(os, 'setxattr'), 'descriptor xattr calls and a way to set them')
    def test_bionic_backend_copies_user_attributes_and_refuses_an_acl(self):
        """The ctypes backend must really read and write attributes, or every check passes vacuously."""
        import struct
        from beyin_v3_sync import SyncEngine

        with tempfile.TemporaryDirectory() as folder:
            vault = Path(folder) / 'vault'
            vault.mkdir()
            engine = SyncEngine(vault, Path(folder) / 'state')
            self.addCleanup(engine.store.close)
            note = vault / 'Threads.md'
            note.write_bytes(b'alpha\nbeta\n')
            try:
                os.setxattr(note, 'user.beyin-test', b'kept')
            except OSError as exc:
                self.skipTest(f'user extended attributes unavailable: {exc}')

            def edit(old, new):
                request = {'source': 'Threads.md', 'expected_sha256': engine.note_read('Threads.md')['sha256'],
                           'edits': [{'old': old, 'new': new}]}
                with patch.object(metadata.sys, 'platform', 'android'):
                    return engine.note_edit(request)

            edit('alpha', 'ALPHA')
            self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
            self.assertEqual(os.getxattr(note, 'user.beyin-test'), b'kept')

            # An extended POSIX ACL (an extra named user entry) is still refused on Android.
            entries = [(0x01, 6, 0xFFFFFFFF), (0x02, 4, os.getuid() + 1), (0x04, 4, 0xFFFFFFFF),
                       (0x10, 4, 0xFFFFFFFF), (0x20, 4, 0xFFFFFFFF)]
            acl = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *entry) for entry in entries)
            try:
                os.setxattr(note, 'system.posix_acl_access', acl)
            except OSError as exc:
                self.skipTest(f'POSIX ACLs unavailable: {exc}')
            with self.assertRaisesRegex(Exception, 'extended ACL'):
                edit('ALPHA', 'alpha')
            self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')

    def test_only_the_selinux_label_may_differ_on_android(self):
        files = {1: {b'security.selinux': b'u:object_r:app_data_file:s0:c1', b'user.tag': b'x'},
                 2: {b'security.selinux': b'u:object_r:app_data_file:s0:c2'}}

        class Fake:
            system_managed = metadata._BionicAttributes.system_managed
            names = staticmethod(lambda fd: set(files[fd]))
            get = staticmethod(lambda fd, name: files[fd][name])
            set = staticmethod(lambda fd, name, value: files[fd].__setitem__(name, value))

        with patch.object(os, 'fchmod', create=True):
            metadata._apply_permissions_and_attributes(Fake(), 1, 2, 0o600)
            self.assertEqual(files[2][b'user.tag'], b'x')
            files[1][b'security.other'], files[2][b'security.other'] = b'1', b'2'
            with self.assertRaisesRegex(OSError, r'permissions: security\.other$'):
                metadata._apply_permissions_and_attributes(Fake(), 1, 2, 0o600)

    def test_bionic_backend_refuses_an_attribute_list_over_one_mebibyte(self):
        backend = object.__new__(metadata._BionicAttributes)
        sizes = []

        def flistxattr(fd, buffer, size):
            sizes.append(size)
            return 1024 * 1024 + 1

        backend.lib = type('Lib', (), {'flistxattr': staticmethod(flistxattr)})
        with self.assertRaisesRegex(OSError, 'exceeds the supported copy size'):
            backend.names(3)
        self.assertEqual(sizes, [0])  # refused before any buffer is allocated


if __name__ == '__main__':
    unittest.main()
