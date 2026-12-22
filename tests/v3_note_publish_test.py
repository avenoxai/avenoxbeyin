"""A new note appears complete and never replaces a file published in the meantime.

Yakala's agent and other programs publish into the vault without the note writer's lock, and a
client that may not open that lock reads without it (#1679). Both rely on the final name showing
either nothing or the whole file.
"""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_note_metadata as note_metadata
import beyin_v3_notes as notes
from beyin_v3_sync import SyncEngine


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


class _Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-note-publish-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def stages(self):
        return [path for path in self.vault.rglob('.beyin-note-*') if path.name != notes.LOCAL_DIRECTORY]


class CreateNeverReplacesTest(_Case):
    def racing(self, other):
        """Another program publishes `other` right after the writer's last look at the free name."""
        original, looks = note_metadata._snapshot, []

        def snapshot(path):
            info = original(path)
            looks.append(path)
            if len(looks) == 2:
                self.assertIsNone(info)
                path.write_bytes(other)
            return info

        return patch.object(note_metadata, '_snapshot', snapshot)

    def test_a_file_published_after_the_last_check_survives(self):
        for index, links in enumerate(VOLUMES):
            for command in ('note_edit', 'note_create'):
                source = f'notes/{command}-{index}.md'
                with self.subTest(source=source), links(), self.racing(b'published by Yakala\n'):
                    with self.assertRaises(note_metadata.NoteReplacementRefused):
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
                note_metadata.publish_new(staged, path)
                self.assertEqual((path.read_bytes(), path.stat().st_nlink, staged.exists()), (b'whole', 1, False))
                staged.write_bytes(b'late')
                with self.assertRaises(FileExistsError):
                    note_metadata.publish_new(staged, path)
                self.assertEqual((path.read_bytes(), staged.read_bytes()), (b'whole', b'late'))

    def test_a_failed_publication_leaves_no_empty_note(self):
        with without_hard_links(), patch.object(note_metadata.os, 'replace', side_effect=OSError(5, 'I/O error')), \
                patch.object(note_metadata.os, 'rename', side_effect=OSError(5, 'I/O error')):
            with self.assertRaises(OSError):
                self.engine.note_edit({'source': 'notes/x.md', 'expected_sha256': None, 'content': 'x\n'})
        self.assertFalse((self.vault / 'notes/x.md').exists())


if __name__ == '__main__':
    unittest.main()
