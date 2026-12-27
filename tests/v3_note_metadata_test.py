"""How a note is replaced or created: its owner, mode and attributes stay, and nobody sees half a file."""
import contextlib
import csv
import ctypes  # before any test patches sys.platform: its own import reads the platform name
from ctypes import wintypes
import errno
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_bridge as bridge
import beyin_v3_companion as companion
import beyin_v3_lint as lint
import beyin_v3_mutation as mutation
import beyin_v3_note_metadata as metadata
from beyin_v3_note_metadata import (NoteReplacementRefused, _BionicAttributes, _DarwinAttributes, _LinuxAttributes,
                                    _attribute_refusal, _metadata_api, _prepare_posix, _snapshot, _staging_is_private,
                                    staged_note)
import beyin_v3_notes as notes
from beyin_v3_notes import LOCAL_DIRECTORY
from beyin_v3_sync import SyncEngine
import beyin_v3_workspaces as workspaces
from v3_in_process import as_text
from v3_package_helpers import inherited_env, run_python

FOREIGN_GROUP = 'BUILTIN\\Users'
FOREIGN_GROUP_SID = 'S-1-5-32-545'
SYSTEM_OWNER = 'NT AUTHORITY\\SYSTEM'
SYSTEM_OWNER_SID = 'S-1-5-18'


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


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-note-metadata-')
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, source='Threads.md', raw=b'alpha\nbeta\n'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return path

    def request(self, old='alpha', new='ALPHA', source='Threads.md'):
        return {'source': source, 'expected_sha256': self.engine.note_read(source)['sha256'],
                'edits': [{'old': old, 'new': new}]}

    def stages(self):
        return [path for path in self.vault.rglob('.beyin-note-*') if path.name != LOCAL_DIRECTORY]


class PosixReplacementTest(Base):
    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX note metadata')
    def test_note_edit_preserves_sharing_and_keeps_new_notes_private(self):
        path = self.write()
        path.chmod(0o654)
        original = path.stat()
        self.engine.note_edit(self.request())
        final = path.stat()
        self.assertNotEqual(final.st_ino, original.st_ino)
        self.assertEqual((final.st_uid, final.st_gid, stat.S_IMODE(final.st_mode)),
                         (original.st_uid, original.st_gid, 0o654))
        created = self.vault / 'new.md'
        self.engine.note_edit({'source': created.name, 'expected_sha256': None, 'content': 'new'})
        self.assertEqual(stat.S_IMODE(created.stat().st_mode), 0o600)

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'native user xattrs')
    def test_note_edit_preserves_binary_user_xattr(self):
        path = self.write()
        key, value = 'user.beyin_probe', bytes(range(32))
        if sys.platform == 'darwin':
            result = subprocess.run(['/usr/bin/xattr', '-wx', key, value.hex(), path], capture_output=True)
            if result.returncode:
                self.skipTest('fixture filesystem refused user xattr')
        else:
            try:
                os.setxattr(path, key, value)
            except OSError as exc:
                if exc.errno not in (errno.ENOTSUP, errno.EPERM):
                    raise
                self.skipTest('fixture filesystem refused user xattr')
        path.chmod(0o440)
        self.engine.note_edit(self.request())
        if sys.platform == 'darwin':
            output = subprocess.check_output(['/usr/bin/xattr', '-px', key, path])
            actual = bytes.fromhex(output.decode('ascii'))
        else:
            actual = os.getxattr(path, key)
        self.assertEqual(actual, value)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux host for modeled Darwin xattr names')
    def test_decmpfs_refusal_names_attribute_and_preserves_original(self):
        path = self.write()
        path.chmod(0o640)
        original = path.stat()
        def names(fd):
            if os.fstat(fd).st_ino == original.st_ino:
                return {b'com.apple.provenance', b'com.apple.decmpfs'}
            return set()
        with patch('beyin_v3_note_metadata._LinuxAttributes.names', side_effect=names):
            with self.assertRaisesRegex(OSError, r'com[.]apple[.]decmpfs'):
                self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual((path.stat().st_ino, stat.S_IMODE(path.stat().st_mode)), (original.st_ino, 0o640))
        self.assertEqual(set(self.vault.glob('.beyin-note-*')), {self.vault / LOCAL_DIRECTORY})

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX metadata')
    def test_failed_metadata_copy_preserves_source_and_cleans_stage(self):
        path = self.write()
        path.chmod(0o640)
        original = path.stat()
        with patch('beyin_v3_note_metadata._apply_permissions_and_attributes', side_effect=PermissionError('metadata denied')):
            with self.assertRaisesRegex(PermissionError, 'metadata denied'):
                self.engine.note_edit(self.request())
        self.assertEqual((path.stat().st_ino, stat.S_IMODE(path.stat().st_mode)), (original.st_ino, 0o640))
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(list(self.vault.glob('.beyin-note-*')), [self.vault / LOCAL_DIRECTORY])

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX metadata')
    def test_pending_stage_is_private_and_permission_change_cancels_publish(self):
        path = self.write()
        path.chmod(0o664)
        with staged_note(path, b'changed') as publish:
            stage, = self.vault.glob('.beyin-note-*/*.tmp')
            self.assertEqual(stat.S_IMODE(stage.parent.stat().st_mode), 0o700)
            path.chmod(0o600)
            with self.assertRaisesRegex(OSError, 'permissions changed'):
                publish()
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX metadata')
    def test_note_edit_refuses_multiple_links_and_special_bits(self):
        path = self.write()
        alias = self.vault / 'alias.md'
        os.link(path, alias)
        with self.assertRaisesRegex(OSError, 'single-link'):
            self.engine.note_edit(self.request())
        self.assertTrue(path.samefile(alias))
        alias.unlink()
        path.chmod(0o1640)
        with self.assertRaisesRegex(OSError, 'special permission bits'):
            self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')

    @unittest.skipUnless(sys.platform in ('linux', 'darwin'), 'POSIX ownership')
    def test_owner_and_group_must_match_before_publication(self):
        source = SimpleNamespace(st_uid=10, st_gid=20, st_mode=stat.S_IFREG | 0o640)
        target = SimpleNamespace(st_uid=11, st_gid=21, st_mode=stat.S_IFREG | 0o600)
        with patch.object(os, 'fstat', return_value=target), patch.object(os, 'fchmod') as chmod:
            with self.assertRaisesRegex(OSError, 'owner'):
                _prepare_posix(1, 2, source, None)
            chmod.assert_not_called()
        target.st_uid = source.st_uid
        with patch.object(os, 'fstat', return_value=target), patch.object(os, 'fchown') as chown, \
                patch.object(os, 'fchmod'), patch('beyin_v3_note_metadata._apply_permissions_and_attributes'):
            with self.assertRaisesRegex(OSError, 'verify'):
                _prepare_posix(1, 2, source, None)
            chown.assert_called_once_with(2, -1, source.st_gid)


class StagingDirectoryTest(Base):
    def test_staging_directory_may_not_be_more_open_than_the_note(self):
        for staging, note, private in ((0o40700, 0o100644, True),
                                       (0o40777, 0o100777, True),  # a filesystem that reports every entry as 0777
                                       (0o40755, 0o100644, False), (0o40777, 0o100600, False),
                                       (0o40777, 0o100644, False)):
            with self.subTest(staging=oct(staging), note=oct(note)):
                self.assertIs(_staging_is_private(staging, note), private)

    @unittest.skipUnless(os.name == 'posix', 'POSIX private staging directory')
    def test_an_open_staging_directory_is_accepted_only_beside_an_open_note_of_ours(self):
        """WSL drvfs without the metadata option reports every entry as 0777 (#1124)."""
        real_mkdtemp = tempfile.mkdtemp

        def open_directory(*args, **kwargs):
            directory = real_mkdtemp(*args, **kwargs)
            os.chmod(directory, 0o777)
            return directory

        path = self.write()
        for mode, patched in ((0o600, patch.object(metadata.tempfile, 'mkdtemp', side_effect=open_directory)),
                              (0o777, patch.object(metadata.os, 'geteuid', return_value=os.geteuid() + 1))):
            path.chmod(mode)
            with self.subTest(mode=oct(mode)), patched, self.assertRaisesRegex(OSError, 'private staging directory'):
                with staged_note(path, b'ALPHA\n', expected_exists=True):
                    pass
            self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        with patch.object(metadata.tempfile, 'mkdtemp', side_effect=open_directory):
            with staged_note(path, b'ALPHA\n', expected_exists=True) as publish:
                publish()
        self.assertEqual(path.read_bytes(), b'ALPHA\n')

    @unittest.skipUnless(os.name == 'posix', 'POSIX private staging directory')
    def test_darwin_exfat_style_stage_does_not_make_visible_note_hidden(self):
        path = self.write('notes/normal.md')
        real_fstat, real_mkstemp = os.fstat, tempfile.mkstemp
        hidden, staged = getattr(stat, 'UF_HIDDEN', 0x8000), {}
        attrs = SimpleNamespace(check_acl=lambda _fd: None, names=lambda _fd: set())

        def tempfile_with_hidden_dot_names(*args, **kwargs):
            fd, name = real_mkstemp(*args, **kwargs)
            stage = Path(name)
            self.assertTrue(stage.parent.name.startswith('.beyin-note-'))
            self.assertEqual(stage.parent.stat().st_mode & 0o077, 0)
            staged[fd] = hidden if stage.name.startswith('.') else 0
            return fd, name

        def fstat_with_flags(fd):
            info = real_fstat(fd)
            fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
            fields['st_flags'] = staged.get(fd, 0)
            return SimpleNamespace(**fields)

        # Model only exFAT's dot-name flag; use an actual staged write and rename.
        with patch.object(metadata.sys, 'platform', 'darwin'), \
                patch.object(metadata, '_DarwinAttributes', return_value=attrs), \
                patch.object(metadata.tempfile, 'mkstemp', side_effect=tempfile_with_hidden_dot_names), \
                patch.object(metadata.os, 'fstat', side_effect=fstat_with_flags):
            with metadata.staged_note(path, b'visible replacement', expected_exists=True) as publish:
                self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
                publish()
        self.assertEqual(path.read_bytes(), b'visible replacement')
        self.assertEqual(list(path.parent.iterdir()), [path])


class LinkCountTest(Base):
    def without_links(self, info):
        """The stat a virtual filesystem reports for a file it serves: no link count."""
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
        fields['st_nlink'] = 0
        return SimpleNamespace(**fields)

    def test_zero_link_count_counts_as_a_single_link_only_on_windows(self):
        """Google Drive for desktop serves every file without a link count (#1163)."""

        path = self.write()
        without_links = self.without_links(path.lstat())
        with patch.object(os, 'name', 'nt'), patch.object(Path, 'lstat', return_value=without_links):
            self.assertIsNotNone(_snapshot(path))
        with patch.object(os, 'name', 'posix'), patch.object(Path, 'lstat', return_value=without_links):
            with self.assertRaisesRegex(OSError, 'single-link'):
                _snapshot(path)

    def test_a_second_link_is_refused_on_windows_too(self):
        path = self.write()
        alias = self.vault / 'alias.md'
        os.link(path, alias)
        with patch.object(os, 'name', 'nt'):
            with self.assertRaisesRegex(OSError, 'single-link'):
                _snapshot(path)
        alias.unlink()

    @unittest.skipUnless(os.name == 'nt', 'Windows virtual filesystem without a link count')
    def test_note_edit_writes_a_note_the_filesystem_reports_without_links(self):
        path = self.write()
        real_lstat = Path.lstat

        def lstat_without_links(self_path, *args, **kwargs):
            info = real_lstat(self_path, *args, **kwargs)
            return self.without_links(info) if self_path == path else info

        with patch.object(Path, 'lstat', lstat_without_links):
            self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')


class AttributeCopyTest(Base):
    """Which extended attributes may differ between a note and its staged copy, on a modelled backend."""

    def apply(self, kind, source, staged):
        """What the staged copy holds after the note's attributes were applied to it."""
        files = {1: dict(source), 2: dict(staged)}
        backend = SimpleNamespace(
            system_managed=getattr(kind, 'system_managed', frozenset()),
            system_restamped=getattr(kind, 'system_restamped', frozenset()),
            provider_identity=getattr(kind, 'provider_identity', frozenset()),
            names=lambda fd: set(files[fd]), get=lambda fd, name: files[fd][name],
            set=lambda fd, name, value: files[fd].__setitem__(name, value))
        with patch.object(os, 'fchmod', create=True):
            metadata._apply_permissions_and_attributes(backend, 1, 2, 0o600)
        return files[2]

    def test_only_attributes_of_the_system_may_differ_on_the_staged_note(self):
        darwin, linux, android = _DarwinAttributes, _LinuxAttributes, _BionicAttributes
        stamp, other, tag = b'com.apple.provenance', b'com.apple.quarantine', b'user.tag'
        macl, drive, used = b'com.apple.macl', b'com.google.drivefs.item-id#S', b'com.apple.lastuseddate#PS'
        drive_other, label, label_other = b'com.google.drivefs.other', b'security.selinux', b'security.other'
        ntfs = {b'$LXUID': b'\xe8\x03\x00\x00', b'$LXGID': b'\xe8\x03\x00\x00', b'$LXMOD': b'\x80\x81\x00\x00'}
        for kind, source, staged, after in (
                # Another application created the note: only the system's own stamp differs, or is absent.
                (darwin, {stamp: b'A', tag: b'x'}, {stamp: b'B'}, {stamp: b'B', tag: b'x'}),
                (darwin, {stamp: b'A'}, {}, {}),
                (darwin, {tag: b'x'}, {stamp: b'B'}, {stamp: b'B', tag: b'x'}),
                # A macOS access label may be absent or differ on the staged copy.
                (darwin, {stamp: b'A', macl: b'L'}, {stamp: b'B'}, {stamp: b'B'}),
                (darwin, {stamp: b'A', macl: b'L'}, {stamp: b'B', macl: b'M'}, {stamp: b'B', macl: b'M'}),
                # Never copied: a staged file with the note's Drive id is a second claimant to it (#1411).
                (darwin, {stamp: b'A', drive: b'I', used: b'D'}, {stamp: b'B'}, {stamp: b'B'}),
                # ntfs3 stamps $LX* on files Linux creates, not on notes Windows wrote (#1601).
                (linux, {}, ntfs, ntfs),
                (linux, {tag: b'x', b'$LXDEV': b'0'}, ntfs, {**ntfs, tag: b'x'}),
                (android, {label: b'u:c1', tag: b'x'}, {label: b'u:c2'}, {label: b'u:c2', tag: b'x'})):
            with self.subTest(kind=kind.__name__, source=source, staged=staged):
                self.assertEqual(self.apply(kind, source, staged), after)

        absent, gained = 'non-user', 'inherited different'
        for kind, source, staged, message in (
                (darwin, {stamp: b'A', other: b'1'}, {stamp: b'B', other: b'2'},
                 r'permissions: com\.apple\.quarantine$'),
                (darwin, {other: b'1'}, {stamp: b'B'}, absent),
                (darwin, {stamp: b'A'}, {other: b'1'}, gained),
                (darwin, {stamp: b'A'}, {stamp: b'B', macl: b'M'}, gained),
                (darwin, {macl: b'L', other: b'1'}, {}, absent),
                (darwin, {drive: b'I'}, {drive: b'J'}, 'own Google Drive item id'),
                (darwin, {drive: b'I', drive_other: b'X'}, {}, absent),
                *[(darwin, {}, {name: b'X'}, gained) for name in (drive, used, drive_other)],
                # The exceptions are Darwin's alone.
                *[(linux, {name: b'X'}, {}, absent) for name in (stamp, macl, drive, used, drive_other)],
                (linux, {}, {stamp: b'B'}, gained),
                (linux, {stamp: b'A'}, {stamp: b'B'}, r'permissions: com\.apple\.provenance$'),
                (linux, {}, {**ntfs, b'$LXOTHER': b'1'}, gained),
                (linux, {b'trusted.x': b'1'}, ntfs, absent),
                (linux, {}, {**ntfs, b'system.posix_acl_access': b'A'}, 'extended ACL'),
                (android, {label: b'1', label_other: b'1'}, {label: b'2', label_other: b'2'},
                 r'permissions: security\.other$')):
            with self.subTest(kind=kind.__name__, source=source, staged=staged):
                with self.assertRaisesRegex(OSError, message):
                    self.apply(kind, source, staged)

    def test_an_attribute_added_while_applying_permissions_is_refused(self):
        staged = {}
        backend = SimpleNamespace(
            system_managed=_DarwinAttributes.system_managed, system_restamped=_DarwinAttributes.system_restamped,
            provider_identity=_DarwinAttributes.provider_identity,
            names=lambda fd: set(staged) if fd == 2 else set(), get=lambda fd, name: staged[name], set=None)
        with patch.object(os, 'fchmod', create=True, side_effect=lambda *_: staged.update({b'com.apple.macl': b'M'})):
            with self.assertRaises(OSError) as refused:
                metadata._apply_permissions_and_attributes(backend, 1, 2, 0o600)
        self.assertEqual(str(refused.exception),
                         'could not verify note extended attributes after applying permissions')

    def test_the_platform_chooses_the_backend(self):
        class OsWithoutXattr:
            """The os module as older Termux ships it: no descriptor-based xattr bindings."""

            def __getattr__(self, name):
                if name in ('listxattr', 'getxattr', 'setxattr'):
                    raise AttributeError(name)
                return getattr(os, name)

        class OsWithXattr:
            """The os module of a Linux host, also when this test runs elsewhere."""
            listxattr = getxattr = setxattr = staticmethod(lambda *args: b'')

            def __getattr__(self, name):
                return getattr(os, name)

        with patch.object(metadata, '_DarwinAttributes', return_value='darwin'), \
                patch.object(metadata, '_LinuxAttributes', return_value='linux'), \
                patch.object(metadata, '_BionicAttributes', return_value='bionic'):
            for platform, module, expected in (('android', os, 'bionic'), ('linux', OsWithoutXattr(), 'bionic'),
                                               ('linux', OsWithXattr(), 'linux'), ('darwin', os, 'darwin'),
                                               ('freebsd', os, None)):
                with self.subTest(platform=platform, expected=expected), \
                        patch.object(metadata.sys, 'platform', platform), patch.object(metadata, 'os', module):
                    self.assertEqual(_metadata_api(), expected)


class AndroidTest(Base):
    @unittest.skipUnless(BIONIC_CALLS, 'the descriptor-based xattr calls bionic provides')
    def test_note_edit_writes_a_note_on_the_android_platform(self):
        note = self.write()
        note.chmod(0o640)
        original = note.stat()
        request = self.request()
        with patch.object(metadata.sys, 'platform', 'android'):
            self.engine.note_edit(request)
        final = note.stat()
        self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertNotEqual(final.st_ino, original.st_ino)
        self.assertEqual((final.st_uid, final.st_gid, stat.S_IMODE(final.st_mode)),
                         (original.st_uid, original.st_gid, 0o640))

    @unittest.skipUnless(BIONIC_CALLS and hasattr(os, 'setxattr'), 'descriptor xattr calls and a way to set them')
    def test_bionic_backend_copies_user_attributes_and_refuses_an_acl(self):
        """The ctypes backend must really read and write attributes, or every check passes vacuously."""
        note = self.write()
        try:
            os.setxattr(note, 'user.beyin-test', b'kept')
        except OSError as exc:
            self.skipTest(f'user extended attributes unavailable: {exc}')

        def edit(old, new):
            request = self.request(old, new)
            with patch.object(metadata.sys, 'platform', 'android'):
                return self.engine.note_edit(request)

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

    def test_bionic_backend_refuses_an_attribute_list_over_one_mebibyte(self):
        backend, sizes = object.__new__(_BionicAttributes), []
        backend.lib = SimpleNamespace(flistxattr=lambda fd, buffer, size: sizes.append(size) or 1024 * 1024 + 1)
        with self.assertRaisesRegex(OSError, 'exceeds the supported copy size'):
            backend.names(3)
        self.assertEqual(sizes, [0])  # refused before any buffer is allocated


@unittest.skipUnless(sys.platform == 'darwin', 'real Darwin extended attributes, ACLs and file flags')
class DarwinTest(Base):
    def set_attribute(self, path, key, value='beyin-synthetic'):
        if subprocess.run(['/usr/bin/xattr', '-w', key, value, path], capture_output=True).returncode:
            self.skipTest('fixture filesystem refused the synthetic attribute ' + key)

    def assert_refused(self, path, message):
        original = path.stat()
        with self.assertRaisesRegex(OSError, message):
            self.engine.note_edit(self.request())
        self.assertEqual((path.stat().st_ino, path.read_bytes()), (original.st_ino, b'alpha\nbeta\n'))

    def test_note_edit_names_darwin_compression_attribute_on_refusal(self):
        path = self.write()
        key, value = 'com.apple.decmpfs', 'beyin-synthetic-only'
        self.set_attribute(path, key, value)
        original = path.stat()
        if original.st_flags:
            self.skipTest('fixture has file flags; this test requires an attribute-only note')
        completed = as_text(run_python(ROOT / 'scripts/beyin_v3.py', [
            '--vault', self.vault, '--state', self.state, 'note-edit', '--file', '-'], ROOT, inherited_env(),
            self.request()))
        self.assertEqual(completed.returncode, 1, completed.stdout + completed.stderr)
        self.assertIn(key, completed.stdout + completed.stderr)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(path.stat().st_ino, original.st_ino)
        self.assertEqual(subprocess.check_output(['/usr/bin/xattr', '-p', key, path]).strip(), value.encode())
        self.assertEqual(self.stages(), [])

    def test_note_edit_accepts_google_drive_attributes_without_copying_them(self):
        path = self.write()
        drive = 'com.google.drivefs.item-id#S'
        for key in (drive, 'com.apple.lastuseddate#PS'):
            self.set_attribute(path, key)
        self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        self.assertNotIn(drive, subprocess.check_output(['/usr/bin/xattr', path], text=True).splitlines())

    def test_staged_note_with_its_own_drive_id_is_not_published(self):
        path = self.write()
        original = path.stat().st_ino
        with staged_note(path, b'ALPHA\n', expected_exists=True) as publish:
            staged, = self.vault.glob('.beyin-note-*/beyin-note-*.tmp')
            self.set_attribute(staged, 'com.google.drivefs.item-id#S')
            with self.assertRaisesRegex(NoteReplacementRefused, 'own Google Drive item id'):
                publish()
        self.assertEqual((path.stat().st_ino, path.read_bytes()), (original, b'alpha\nbeta\n'))
        self.assertEqual(list(self.vault.glob('.beyin-note-*/*.tmp')), [])

    def test_note_edit_refuses_oversized_darwin_access_label(self):
        path = self.write()
        with path.open('r+b') as handle:
            try:
                _DarwinAttributes().set(handle.fileno(), b'com.apple.macl', bytes(1024 * 1024 + 1))
            except OSError as exc:
                self.skipTest(f'fixture filesystem refused oversized Darwin access label: {exc}')
        self.assert_refused(path, 'extended attribute exceeds the supported copy size')

    def test_note_edit_refuses_extended_acl(self):
        path = self.write()
        acl = subprocess.run(['/bin/chmod', '+a', 'everyone allow read', path], capture_output=True)
        if acl.returncode:
            self.skipTest('fixture filesystem refused extended ACL')
        self.assert_refused(path, 'ACL')

    def test_note_edit_ignores_only_the_icloud_tracked_flag(self):
        path = self.write()
        os.chflags(path, 0x40)  # UF_TRACKED: iCloud Drive sets it on every synced file (#1068)
        self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')
        os.chflags(path, 0x40 | stat.UF_NODUMP)
        with self.assertRaisesRegex(OSError, 'file flags'):
            self.engine.note_edit(self.request(old='ALPHA', new='alpha'))
        self.assertEqual(path.read_bytes(), b'ALPHA\nbeta\n')


class WindowsRefusalTest(Base):
    @unittest.skipUnless(os.name == 'nt', 'Windows file attributes')
    def test_a_read_only_note_is_refused_by_name(self):
        path = self.write()
        request = self.request()
        path.chmod(stat.S_IREAD)
        self.addCleanup(path.chmod, stat.S_IREAD | stat.S_IWRITE)
        with self.assertRaisesRegex(OSError, 'note is read-only and was not changed: .*Threads[.]md'):
            self.engine.note_edit(request)
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual([p.name for p in self.vault.glob('.beyin-note-*.tmp')], [])

    def test_the_read_only_refusal_leaves_the_lock_to_the_user(self):
        locked = str(_attribute_refusal('Threads.md', stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_ARCHIVE))
        # journey can have written its first page before it meets a locked second one: speak of this note only.
        self.assertIn('note is read-only and was not changed: Threads.md; ask the user', locked)
        self.assertNotIn('read-only', str(_attribute_refusal('Threads.md', stat.FILE_ATTRIBUTE_HIDDEN)))

    @unittest.skipUnless(os.name == 'nt', 'Windows named stream')
    def test_note_edit_refuses_windows_named_stream(self):
        path = self.write()
        stream = Path(str(path) + ':synthetic')
        try:
            stream.write_bytes(b'marker')
        except OSError:
            self.skipTest('fixture filesystem lacks named streams')
        with self.assertRaisesRegex(OSError, 'alternate data streams'):
            self.engine.note_edit(self.request())
        self.assertEqual(path.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(stream.read_bytes(), b'marker')


@unittest.skipUnless(os.name == 'nt', 'Windows access metadata')
class WindowsNoteAccessMetadataTest(Base):
    """A note that another session wrote keeps that session's primary group (#1518).

    Remote Control (S4U) and Remote-SSH hand out different groups on the same machine, so a
    note written by one path cannot be edited from the other: the staged file carries this
    session's group and the descriptors differ. The primary group does not take part in
    Windows access control, but the note must keep the group it has.
    """

    def setUp(self):
        super().setUp()
        self.note = self.write('note.md')

    def primary_group(self, path):
        """The primary group SID of a file."""

        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        size = wintypes.DWORD()
        advapi.GetFileSecurityW(ctypes.c_wchar_p(str(path)), 0x02, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        advapi.GetFileSecurityW(ctypes.c_wchar_p(str(path)), 0x02, buffer, len(buffer), ctypes.byref(size))
        sid = ctypes.c_void_p()
        default = wintypes.BOOL()
        advapi.GetSecurityDescriptorGroup.restype = ctypes.c_void_p
        advapi.GetSecurityDescriptorGroup(ctypes.byref(buffer), ctypes.byref(sid), ctypes.byref(default))
        text = ctypes.c_wchar_p()
        advapi.ConvertSidToStringSidW(sid, ctypes.byref(text))
        return text.value

    def owner_sid(self, path):
        """The owner SID of a file."""

        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        get_security = advapi.GetFileSecurityW
        get_security.argtypes = [
            ctypes.c_wchar_p, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        get_security.restype = wintypes.BOOL
        get_owner = advapi.GetSecurityDescriptorOwner
        get_owner.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
        get_owner.restype = wintypes.BOOL
        convert_sid = advapi.ConvertSidToStringSidW
        convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        convert_sid.restype = wintypes.BOOL
        local_free = kernel.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p

        size = wintypes.DWORD()
        get_security(str(path), 0x01, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not get_security(str(path), 0x01, buffer, len(buffer), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.c_void_p()
        default = wintypes.BOOL()
        if not get_owner(ctypes.byref(buffer), ctypes.byref(sid), ctypes.byref(default)):
            raise ctypes.WinError(ctypes.get_last_error())
        ptr = ctypes.c_void_p()
        if not convert_sid(sid, ctypes.byref(ptr)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(ptr.value)
        finally:
            local_free(ptr)

    def set_owner(self, path, account):
        return subprocess.run(['icacls', str(path), '/setowner', account],
                              capture_output=True, text=True, timeout=60)

    def restore_privilege(self, enabled, undo=True):
        """Turn SeRestorePrivilege on or off in this process and put it back after the test.

        With it on, Windows lets the staged file take any owner. An elevated console holds it
        switched off; a session opened over OpenSSH starts with it switched on.
        Returns whether this session holds the privilege at all.
        """

        class Privileges(ctypes.Structure):
            _pack_ = 4
            _fields_ = [('count', wintypes.DWORD), ('luid', ctypes.c_int64), ('attributes', wintypes.DWORD)]

        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        advapi.LookupPrivilegeValueW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p]
        advapi.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD,
                                                 ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
        token = wintypes.HANDLE()
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token)):  # ADJUST | QUERY
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            wanted, before = Privileges(1, 0, 0x2 if enabled else 0), Privileges()
            if not advapi.LookupPrivilegeValueW(None, 'SeRestorePrivilege',
                                                ctypes.byref(wanted, Privileges.luid.offset)):
                raise ctypes.WinError(ctypes.get_last_error())
            size = wintypes.DWORD()
            done = advapi.AdjustTokenPrivileges(token, False, ctypes.byref(wanted), ctypes.sizeof(before),
                                                ctypes.byref(before), ctypes.byref(size))
            error = ctypes.get_last_error()
            if not done:
                raise ctypes.WinError(error)
            if before.count and undo:  # Windows lists only a privilege whose state changed
                self.addCleanup(self.restore_privilege, not enabled, undo=False)
            return error != 1300  # ERROR_NOT_ALL_ASSIGNED: the token does not hold it
        finally:
            kernel.CloseHandle(token)

    def current_user(self):
        result = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'],
                                capture_output=True, text=True, timeout=60)
        if result.returncode:
            self.skipTest(f'could not query current user: {(result.stderr or result.stdout).strip()}')
        rows = list(csv.reader(result.stdout.strip().splitlines()))
        if not rows or len(rows[0]) < 2:
            self.skipTest(f'unexpected whoami output: {result.stdout.strip()!r}')
        return rows[0][0], rows[0][1]

    def foreign_primary_group(self, path):
        """Set the primary group another session's writer would hand out."""
        literal = str(path).replace("'", "''")
        script = ("$acl = Get-Acl -LiteralPath '{path}'; "
                  "$acl.SetGroup([System.Security.Principal.NTAccount]'{group}'); "
                  "Set-Acl -LiteralPath '{path}' -AclObject $acl").format(path=literal, group=FOREIGN_GROUP)
        shell = shutil.which('pwsh') or shutil.which('powershell')
        result = subprocess.run([shell, '-NoProfile', '-Command', script],
                                capture_output=True, text=True, timeout=120)
        if result.returncode:
            self.skipTest(f'could not set a foreign primary group: {result.stderr.strip()}')
        if self.primary_group(path) != FOREIGN_GROUP_SID:
            self.skipTest('this host does not keep the primary group that was set')

    def edit_note(self):
        self.engine.note_edit(self.request(source='note.md'))

    def give_to_system(self):
        original_owner = self.owner_sid(self.note)
        result = self.set_owner(self.note, SYSTEM_OWNER)
        if result.returncode:
            self.skipTest(f'could not set note owner to {SYSTEM_OWNER}: {(result.stderr or result.stdout).strip()}')
        self.addCleanup(self.set_owner, self.note, '*' + original_owner)
        if self.owner_sid(self.note) != SYSTEM_OWNER_SID:
            self.skipTest('this host does not keep the SYSTEM owner that was set')

    def test_a_note_with_another_sessions_primary_group_is_edited(self):
        self.foreign_primary_group(self.note)
        self.edit_note()
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.primary_group(self.note), FOREIGN_GROUP_SID)

    def test_the_staged_file_adopts_the_notes_primary_group_and_access_rules(self):
        self.foreign_primary_group(self.note)
        staged = self.vault / '.beyin-note-test.tmp'
        staged.write_bytes(b'alpha\n')
        bridge._copy_windows_security_metadata(self.note, staged)
        self.assertEqual(self.primary_group(staged), self.primary_group(self.note))
        # Same owner, group and DACL: the replacement keeps the note's own access metadata.
        self.assertEqual(bridge._windows_security_descriptor(self.note, 0x07),
                         bridge._windows_security_descriptor(staged, 0x07))

    def test_a_note_owned_by_system_is_refused(self):
        self.give_to_system()
        self.restore_privilege(False)
        with self.assertRaisesRegex(OSError, 'different owner') as caught:
            self.edit_note()
        self.assertIn(str(self.note.resolve()), str(caught.exception))
        self.assertEqual(self.note.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), SYSTEM_OWNER_SID)

    def test_a_note_owned_by_system_keeps_its_owner_when_the_session_may_set_it(self):
        self.give_to_system()
        if not self.restore_privilege(True):
            self.skipTest('this session does not hold SeRestorePrivilege')
        self.edit_note()
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), SYSTEM_OWNER_SID)

    def test_a_note_owned_by_the_user_is_edited_from_an_elevated_session(self):
        user_account, user_sid = self.current_user()
        default_owner = self.owner_sid(self.note)
        if default_owner == user_sid:
            self.skipTest('session default owner already matches the current user')
        result = self.set_owner(self.note, user_account)
        if result.returncode:
            self.skipTest(f'could not set note owner to {user_account}: {(result.stderr or result.stdout).strip()}')
        self.addCleanup(self.set_owner, self.note, '*' + default_owner)
        self.assertEqual(self.owner_sid(self.note), user_sid)
        self.edit_note()
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), user_sid)


class CopyWindowsSecurityMetadataTest(unittest.TestCase):
    def test_only_a_different_group_or_dacl_is_written(self):
        """Runs on every platform. A volume without Windows ACLs can refuse SetFileSecurityW; a match needs no write."""
        for staged, written in ((b'note', []), (b'staged', [('staged.tmp', 0x06, b'note')])):
            with self.subTest(staged=staged):
                calls, descriptors = [], {'note.md': b'note', 'staged.tmp': staged}

                def descriptor(path, parts):
                    # Both files have the same owner: this test is about the group and DACL.
                    return b'owner' if parts == 0x01 else descriptors[path]

                fake = SimpleNamespace(SetFileSecurityW=lambda *args: calls.append(args) or 1)
                with patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor), \
                        patch.object(ctypes, 'WinDLL', create=True, return_value=fake):
                    bridge._copy_windows_security_metadata('note.md', 'staged.tmp')
                self.assertEqual(calls, written)


@contextlib.contextmanager
def without_hard_links():
    """exFAT and some network folders refuse a hard link."""
    with patch.object(os, 'link', side_effect=OSError(95, 'not supported'), create=True):
        yield


@contextlib.contextmanager
def without_os_link():
    """Termux: this Python has no os.link at all."""
    saved = os.__dict__.pop('link', None)
    try:
        yield
    finally:
        if saved is not None:
            os.link = saved


VOLUMES = (contextlib.nullcontext, without_hard_links, without_os_link)


class CreateNeverReplacesTest(Base):
    """Yakala's agent and other programs publish into the vault without the note writer's lock (#1679)."""

    def racing(self, other):
        """Another program publishes `other` right after the writer's last look at the free name."""
        original, looks = metadata._snapshot, []

        def snapshot(path):
            info = original(path)
            looks.append(path)
            if len(looks) == 2:
                self.assertIsNone(info)
                path.write_bytes(other)
            return info

        return patch.object(metadata, '_snapshot', snapshot)

    def test_a_file_published_after_the_last_check_survives(self):
        for index, links in enumerate(VOLUMES):
            for command in ('note_edit', 'note_create'):
                source = f'notes/{command}-{index}.md'
                with self.subTest(source=source), links(), self.racing(b'published by Yakala\n'):
                    with self.assertRaises(metadata.NoteReplacementRefused):
                        if command == 'note_edit':
                            self.engine.note_edit({'source': source, 'expected_sha256': None, 'content': 'mine\n'})
                        else:
                            self.engine.note_create(source, 'mine')
                self.assertEqual((self.vault / source).read_bytes(), b'published by Yakala\n')
                self.assertEqual(self.stages(), [])
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])

    def test_a_new_note_is_one_complete_ordinary_file(self):
        for index, links in enumerate(VOLUMES):
            with self.subTest(index=index), links():
                source = f'notes/yeni-{index}.md'
                self.assertEqual(self.engine.note_edit(
                    {'source': source, 'expected_sha256': None, 'content': 'içerik\n'})['status'], 'written')
                note = self.vault / source
                self.assertEqual(note.read_bytes(), 'içerik\n'.encode())
                self.assertEqual(note.stat().st_nlink, 1)
                self.assertEqual(self.stages(), [])

    def test_publishing_takes_the_staged_name_away_at_once(self):
        for index, links in enumerate(VOLUMES):
            with self.subTest(index=index), links():
                staged, path = self.vault / 'staged.tmp', self.vault / f'{index}.md'
                staged.write_bytes(b'whole')
                metadata.publish_new(staged, path)
                self.assertEqual((path.read_bytes(), path.stat().st_nlink, staged.exists()), (b'whole', 1, False))
                staged.write_bytes(b'late')
                with self.assertRaises(FileExistsError):
                    metadata.publish_new(staged, path)
                self.assertEqual((path.read_bytes(), staged.read_bytes()), (b'whole', b'late'))

    def test_failed_fsync_never_publishes_a_new_note(self):
        text = 'Karar değişti.\r\n'
        path = self.vault / 'karar.md'

        def full(fd):
            self.assertEqual(os.fstat(fd).st_size, len(text.encode()))
            raise OSError('disk full')

        with patch.object(os, 'fsync', side_effect=full), self.assertRaisesRegex(OSError, 'disk full'):
            metadata.create_note(path, text)
        self.assertFalse(path.exists())
        self.assertEqual(self.stages(), [])

    def test_a_failed_publication_leaves_no_empty_note(self):
        with without_hard_links(), patch.object(metadata.os, 'replace', side_effect=OSError(5, 'I/O error')), \
                patch.object(metadata.os, 'rename', side_effect=OSError(5, 'I/O error')):
            with self.assertRaises(OSError):
                self.engine.note_edit({'source': 'notes/x.md', 'expected_sha256': None, 'content': 'x\n'})
        self.assertFalse((self.vault / 'notes/x.md').exists())


class CreatedCompleteTest(Base):
    """Writers that hold the lock must not show a reader without it a half written note."""

    @contextlib.contextmanager
    def visible_while_empty(self):
        original, seen = Path.open, []

        def opened(path, mode='r', *args, **kwargs):
            handle = original(path, mode, *args, **kwargs)
            if 'x' in mode and path.suffix == '.md':
                seen.append(path.name)
            return handle

        with patch.object(Path, 'open', opened):
            yield seen

    def test_companion_starters_and_an_existing_note(self):
        folder = companion.directory(self.vault)
        folder.mkdir(parents=True)
        (folder / 'Threads.md').write_bytes(b'mine\n')
        with self.visible_while_empty() as seen:
            created = companion.initialize(self.vault, self.state)['created']
        self.assertEqual(seen, [])
        self.assertEqual(sorted([*created, 'Threads.md']), sorted(companion.STARTERS))
        for name, text in {**companion.STARTERS, 'Threads.md': 'mine\n'}.items():
            self.assertEqual((folder / name).read_text(encoding='utf-8'), text)
        self.assertEqual(self.stages(), [])

    def test_mutation_conflict_copy(self):
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/plan.md').write_bytes(b'live\n')
        record = {'action': 'note_create', 'source': 'notes/plan.md', 'payload': {'text': 'satır\r\nson'}}
        with self.visible_while_empty() as seen:
            relative = mutation.isolate_conflict(self.vault, record, self.engine)
        self.assertEqual(seen, [])
        self.assertIn('satır\r\nson'.encode(), (self.vault / relative).read_bytes())

    def test_moc_and_workspace_templates(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge/a.md').write_text('# A\n', encoding='utf-8')
        with self.visible_while_empty() as seen:
            moc = lint.generate_moc(self.vault, target_folder='knowledge')
            done = workspaces.provision_workspace(self.vault, 'deneme', kind='general')
        self.assertEqual((seen, moc['status'], done['status']), ([], 'created', 'provisioned'))
        self.assertIn(lint.MOC_END_MARKER, (self.vault / moc['file']).read_text(encoding='utf-8'))
        for item in done['files']:
            self.assertEqual(item['status'], 'created')
            self.assertTrue((self.vault / item['path']).read_bytes())
        self.assertEqual(self.stages(), [])


class ReadWithoutLockTest(Base):
    def read_alone(self, source):
        with patch.object(notes, 'locked', side_effect=PermissionError(13, 'refused')):
            return self.engine.note_read(source)

    def test_a_reserved_name_is_read_again(self):
        # Without hard links the name is reserved empty for a moment before the note takes it.
        note = self.vault / 'yeni.md'
        note.write_bytes(b'')
        with patch.object(notes.time, 'sleep', side_effect=lambda _: note.write_bytes(b'tamam\n')) as sleep:
            self.assertEqual(self.read_alone('yeni.md')['content'], 'tamam\n')
        sleep.assert_called_once()
        note.write_bytes(b'')
        self.assertEqual(self.read_alone('yeni.md')['content'], '')
        with patch.object(notes.time, 'sleep') as sleep:  # a reader that holds the lock needs no second look
            self.assertEqual(self.engine.note_read('yeni.md')['content'], '')
        sleep.assert_not_called()


if __name__ == '__main__':
    unittest.main()
