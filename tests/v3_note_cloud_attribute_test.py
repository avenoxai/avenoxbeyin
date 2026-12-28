"""A note a cloud service marks with its own Windows attributes can still be edited.

OneDrive, Dropbox and Google Drive set and clear these flags themselves, some seconds after a
write as well. The note writer ignores the ones it knows; a flag nobody owns is still refused.
"""
import os
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_bridge as bridge
import beyin_v3_note_metadata as metadata
from cloud_folder import Info
from v3_package_helpers import ScratchDirectory

# The FILE_ATTRIBUTE_* bits the stat module of Windows does not name.
SPARSE = 0x200
REPARSE = 0x400
OFFLINE = 0x1000
EA = 0x40000
PINNED = 0x80000
UNPINNED = 0x100000
RECALL_ON_OPEN = 0x200000
RECALL_ON_DATA_ACCESS = 0x400000

# What a cloud service sets and clears by itself: sparse, reparse, offline, recall on open,
# pinned ("Always keep on this device"), unpinned, recall on data access, and the extended
# attribute a stream of Dropbox leaves behind.
SERVICE = (SPARSE | REPARSE | OFFLINE | EA | PINNED | UNPINNED | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS)


class CloudAttributeTest(unittest.TestCase):
    """The attributes of a service-managed note are no reason to refuse the edit."""

    def replace(self, attributes):
        """Replace a note that has these Windows attributes by a new file, which has none of them yet."""
        with ScratchDirectory(prefix='v3-cloud-attr-') as folder:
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

    def test_the_attributes_the_service_sets_do_not_stop_a_replacement(self):
        for attributes in (RECALL_ON_OPEN, SERVICE):
            with self.subTest(attributes=hex(attributes)):
                self.assertEqual(self.replace(attributes), b'yeni')

    def test_an_attribute_nobody_owns_still_stops_the_replacement(self):
        with self.assertRaisesRegex(OSError, 'different Windows file attributes'):
            self.replace(stat.FILE_ATTRIBUTE_HIDDEN)


if __name__ == '__main__':
    unittest.main()
