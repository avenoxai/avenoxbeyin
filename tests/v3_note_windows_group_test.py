"""Windows notes keep their own access metadata when another session wrote them (#1518)."""
import csv
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine

FOREIGN_GROUP = 'BUILTIN\\Users'
FOREIGN_GROUP_SID = 'S-1-5-32-545'
SYSTEM_OWNER = 'NT AUTHORITY\\SYSTEM'
SYSTEM_OWNER_SID = 'S-1-5-18'


@unittest.skipUnless(os.name == 'nt', 'Windows access metadata')
class WindowsNoteAccessMetadataTest(unittest.TestCase):
    """A note that another session wrote keeps that session's primary group (#1518).

    Remote Control (S4U) and Remote-SSH hand out different groups on the same machine, so a
    note written by one path cannot be edited from the other: the staged file carries this
    session's group and the descriptors differ. The primary group does not take part in
    Windows access control, but the note must keep the group it has.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.temp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.note = self.vault / 'note.md'
        self.note.write_bytes(b'alpha\nbeta\n')

    def primary_group(self, path):
        """The primary group SID of a file."""
        import ctypes
        from ctypes import wintypes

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
        import ctypes
        from ctypes import wintypes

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
        import ctypes
        from ctypes import wintypes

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

    def request(self):
        return {'source': 'note.md', 'expected_sha256': self.engine.note_read('note.md')['sha256'],
                'edits': [{'old': 'alpha', 'new': 'ALPHA'}]}

    def test_a_note_with_another_sessions_primary_group_is_edited(self):
        self.foreign_primary_group(self.note)
        self.engine.note_edit(self.request())
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.primary_group(self.note), FOREIGN_GROUP_SID)

    def test_the_staged_file_adopts_the_notes_primary_group(self):
        from beyin_v3_bridge import _copy_windows_security_metadata

        self.foreign_primary_group(self.note)
        staged = self.vault / '.beyin-note-test.tmp'
        staged.write_bytes(b'alpha\n')
        _copy_windows_security_metadata(self.note, staged)
        self.assertEqual(self.primary_group(staged), self.primary_group(self.note))

    def test_the_staged_file_keeps_the_notes_access_rules(self):
        from beyin_v3_bridge import _copy_windows_security_metadata, _windows_security_descriptor

        self.foreign_primary_group(self.note)
        staged = self.vault / '.beyin-note-test.tmp'
        staged.write_bytes(b'alpha\n')
        _copy_windows_security_metadata(self.note, staged)
        # Same owner, group and DACL: the replacement keeps the note's own access metadata.
        self.assertEqual(_windows_security_descriptor(self.note, 0x07),
                         _windows_security_descriptor(staged, 0x07))

    def test_a_note_owned_by_system_is_refused(self):
        original_owner = self.owner_sid(self.note)
        result = self.set_owner(self.note, SYSTEM_OWNER)
        if result.returncode:
            self.skipTest(f'could not set note owner to {SYSTEM_OWNER}: {(result.stderr or result.stdout).strip()}')
        self.addCleanup(self.set_owner, self.note, '*' + original_owner)
        if self.owner_sid(self.note) != SYSTEM_OWNER_SID:
            self.skipTest('this host does not keep the SYSTEM owner that was set')
        self.restore_privilege(False)

        with self.assertRaisesRegex(OSError, 'different owner') as caught:
            self.engine.note_edit(self.request())
        self.assertIn(str(self.note.resolve()), str(caught.exception))
        self.assertEqual(self.note.read_bytes(), b'alpha\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), SYSTEM_OWNER_SID)

    def test_a_note_owned_by_system_keeps_its_owner_when_the_session_may_set_it(self):
        original_owner = self.owner_sid(self.note)
        result = self.set_owner(self.note, SYSTEM_OWNER)
        if result.returncode:
            self.skipTest(f'could not set note owner to {SYSTEM_OWNER}: {(result.stderr or result.stdout).strip()}')
        self.addCleanup(self.set_owner, self.note, '*' + original_owner)
        if self.owner_sid(self.note) != SYSTEM_OWNER_SID:
            self.skipTest('this host does not keep the SYSTEM owner that was set')
        if not self.restore_privilege(True):
            self.skipTest('this session does not hold SeRestorePrivilege')

        self.engine.note_edit(self.request())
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

        self.engine.note_edit(self.request())
        self.assertEqual(self.note.read_bytes(), b'ALPHA\nbeta\n')
        self.assertEqual(self.owner_sid(self.note), user_sid)


class CopyWindowsSecurityMetadataTest(unittest.TestCase):
    """Runs on every platform against a fake advapi32."""

    def copy(self, source, staged):
        import ctypes
        from unittest.mock import patch
        import beyin_v3_bridge as bridge

        calls = []
        descriptors = {'note.md': source, 'staged.tmp': staged}

        def descriptor(path, parts):
            # Both files have the same owner: these tests are about the group and DACL.
            return b'owner' if parts == 0x01 else descriptors[path]

        fake = type('Advapi', (), {'SetFileSecurityW': staticmethod(lambda *args: calls.append(args) or 1)})
        with patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor), \
             patch.object(ctypes, 'WinDLL', create=True, return_value=fake):
            bridge._copy_windows_security_metadata('note.md', 'staged.tmp')
        return calls

    def test_matching_descriptors_are_not_written(self):
        # A volume without Windows ACLs can refuse SetFileSecurityW; a match needs no write.
        self.assertEqual(self.copy(b'same', b'same'), [])

    def test_a_different_group_or_dacl_is_copied(self):
        self.assertEqual(self.copy(b'note', b'staged'), [('staged.tmp', 0x06, b'note')])


if __name__ == '__main__':
    unittest.main()