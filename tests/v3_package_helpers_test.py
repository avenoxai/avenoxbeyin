"""The test helpers that save time must not change what a test finds."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import v3_package_helpers as helpers


class InstallationTakenBackTest(unittest.TestCase):
    """What a test did to an installation never reaches the next test that gets the same files."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-helpers-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.saved, self.outside = self.base / 'saved', self.base / 'outside'
        for name in ('vault/.claude/scripts/a.py', 'vault/.claude/scripts/b.py', 'vault/.claude/settings.json',
                     'vault/beyin.py', 'state/v3-install.json'):
            path = self.saved / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding='utf-8')
            os.utime(path, (1_700_000_000, 1_700_000_000))
        # Someone else's folder that looks just like the vault.
        shutil.copytree(self.saved / 'vault', self.outside)
        self.others = self.state(self.outside)
        # The test itself makes the vault folder, so this one is not a part of the installation.
        self.names = sorted(os.path.relpath(path, self.saved) for path in helpers._tree(self.saved)
                            if path != str(self.saved / 'vault'))

    def next_test(self, change):
        used, root = self.base / 'used', self.base / 'next'
        shutil.copytree(self.saved, used)
        change(used)
        (root / 'vault').mkdir(parents=True)
        missing = helpers._take_back(self.names, str(self.saved), str(used), str(root))
        helpers._copy_paths(missing, self.saved, root)
        self.assertFalse(used.exists())
        self.assertEqual(self.state(root), self.state(self.saved))
        self.assertEqual(self.state(self.outside), self.others)
        return missing

    @staticmethod
    def state(root):
        return {os.path.relpath(path, root): (entry, Path(path).read_bytes() if entry[0] == 'file' else b'')
                for path, entry in helpers._tree(root).items() if os.path.basename(path) != 'vault'}

    def test_an_untouched_installation_is_moved_not_copied(self):
        self.assertEqual(self.next_test(lambda used: None), [])

    def test_every_change_is_undone(self):
        def change(used):
            scripts = used / 'vault/.claude/scripts'
            (scripts / 'a.py').write_text('VAULT/.claude/scripts/a.py', encoding='utf-8')
            os.utime(scripts / 'a.py', (1_700_000_000, 1_700_000_000))  # the same size and time
            (scripts / 'b.py').unlink()
            (scripts / 'new').mkdir()
            (scripts / 'new/note.md').write_text('note', encoding='utf-8')
            (used / 'vault/note.md').write_text('note', encoding='utf-8')
            os.utime(used / 'vault/beyin.py', (1, 1))
            shutil.rmtree(used / 'state')
            (used / 'state').write_text('a file now', encoding='utf-8')
        self.next_test(change)

    def test_a_link_to_another_folder_is_never_followed(self):
        for name, target in (('vault/.claude', self.outside / '.claude'), ('vault', self.outside)):
            with self.subTest(link=name):
                def change(used):
                    os.rename(used / name, used / 'moved')
                    try:
                        os.symlink(target, used / name, target_is_directory=True)
                    except OSError:
                        pass  # no right to make links: the folder is only gone
                self.next_test(change)
                os.rename(self.base / 'next', self.base / ('done-' + name.replace('/', '-')))


class ScratchCleanupTest(unittest.TestCase):
    def test_windows_waits_for_a_file_that_an_ended_process_still_holds(self):
        folder = helpers.ScratchDirectory(prefix='v3-helpers-held-')
        self.addCleanup(folder.cleanup)
        held = PermissionError(13, 'The process cannot access the file')
        pending = OSError('Directory not empty')
        pending.winerror = 145
        other = OSError('Unrelated error')
        for name, answers, waits in (('nt', [held, held, None], 2), ('nt', [held] * 4, 3), ('posix', [held], 0),
                                     ('nt', [pending, None], 1), ('nt', [pending] * 4, 3), ('posix', [pending], 0),
                                     ('nt', [other], 0)):
            with self.subTest(system=name, answers=len(answers)), \
                    mock.patch.object(tempfile.TemporaryDirectory, 'cleanup', side_effect=answers) as cleanup, \
                    mock.patch.object(helpers.os, 'name', name), mock.patch.object(helpers.time, 'sleep') as sleep:
                if answers[-1] is None:
                    folder.cleanup()
                else:
                    with self.assertRaises(type(answers[-1])) as raised:
                        folder.cleanup()
                    self.assertIs(raised.exception, answers[-1])
                self.assertEqual((cleanup.call_count, sleep.call_count), (len(answers), waits))


if __name__ == '__main__':
    unittest.main()
