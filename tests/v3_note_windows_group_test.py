"""Windows notes keep their own access metadata when another session wrote them (#1518)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine

FOREIGN_GROUP = 'BUILTIN\\Users'
FOREIGN_GROUP_SID = 'S-1-5-32-545'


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

    def foreign_primary_group(self, path):
        """Set the primary group another session's writer would hand out."""
        literal = str(path).replace("'", "''")
        script = ("$acl = Get-Acl -LiteralPath '{path}'; "
                  "$acl.SetGroup([System.Security.Principal.NTAccount]'{group}'); "
                  "Set-Acl -LiteralPath '{path}' -AclObject $acl").format(path=literal, group=FOREIGN_GROUP)
        result = subprocess.run(['pwsh', '-NoProfile', '-Command', script],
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