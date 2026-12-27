"""A failed cleanup must preserve the original error or report the conflict."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_compact import _compact_files
from beyin_v3_hygiene import save_settings, save_inbox_settings

class CleanupRaceTest(unittest.TestCase):
    def test_failed_settings_save_preserves_the_replace_error(self):
        for save, settings in ((save_settings, {'max_words': 100}), (save_inbox_settings, {'enabled': True})):
            for error in (FileNotFoundError, PermissionError):
                with self.subTest(save=save.__name__, cleanup=error), TemporaryDirectory() as folder:
                    with patch('os.replace', side_effect=PermissionError('replace locked')), \
                            patch('os.unlink', side_effect=error('cleanup failed')) as unlink:
                        with self.assertRaisesRegex(PermissionError, 'replace locked'):
                            save(Path(folder), settings)
                        unlink.assert_called()

    def test_archive_cleanup_after_a_concurrent_edit(self):
        read, unlink = Path.read_bytes, os.unlink
        now = datetime(2023, 10, 1, tzinfo=timezone.utc)
        for error in (FileNotFoundError, PermissionError):
            with self.subTest(cleanup=error), TemporaryDirectory() as folder:
                vault = Path(folder).resolve()
                target = vault / 'companion'
                archive = target / 'Arşiv/Last-Session-2023-10.md'
                archive.parent.mkdir(parents=True)
                live = target / 'Last-Session.md'
                original = b'## Previous\n2023-10-01 12:00: Test entry\n'
                live.write_bytes(original)
                attempts = []

                def changed(path):
                    return b'edited' if path == live and archive.exists() else read(path)

                def cleanup(path, **kwargs):
                    if Path(path) == archive:
                        attempts.append(path)
                        raise error('cleanup failed')
                    unlink(path, **kwargs)

                limits = {live.name: 10, 'Threads.md': 1000}
                with patch.object(Path, 'read_bytes', changed), patch('os.unlink', cleanup):
                    result = _compact_files(vault, target, limits, dry_run=False, now=now)
                self.assertEqual(result['files'][live.name]['status'], 'conflict')
                self.assertEqual(len(attempts), 1)
                self.assertEqual(live.read_bytes(), original)

if __name__ == '__main__':
    unittest.main()
