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

    def test_failed_fsync_never_publishes_a_new_note(self):
        text = 'Karar değişti.\r\n'
        path = self.vault / 'karar.md'

        def full(fd):
            self.assertEqual(os.fstat(fd).st_size, len(text.encode()))
            raise OSError('disk full')

        with patch.object(os, 'fsync', side_effect=full), self.assertRaisesRegex(OSError, 'disk full'):
            note_metadata.create_note(path, text)
        self.assertFalse(path.exists())
        self.assertEqual(self.stages(), [])

    def test_a_failed_publication_leaves_no_empty_note(self):
        with without_hard_links(), patch.object(note_metadata.os, 'replace', side_effect=OSError(5, 'I/O error')), \
                patch.object(note_metadata.os, 'rename', side_effect=OSError(5, 'I/O error')):
            with self.assertRaises(OSError):
                self.engine.note_edit({'source': 'notes/x.md', 'expected_sha256': None, 'content': 'x\n'})
        self.assertFalse((self.vault / 'notes/x.md').exists())


class CreatedCompleteTest(_Case):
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

    def test_companion_starters(self):
        import beyin_v3_companion as companion

        with self.visible_while_empty() as seen:
            created = companion.initialize(self.vault, self.state)['created']
        self.assertEqual(seen, [])
        folder = companion.directory(self.vault)
        self.assertEqual(sorted(created), sorted(companion.STARTERS))
        for name, text in companion.STARTERS.items():
            self.assertEqual((folder / name).read_text(encoding='utf-8'), text)
        self.assertEqual(self.stages(), [])

    def test_companion_keeps_an_existing_note(self):
        import beyin_v3_companion as companion

        folder = companion.directory(self.vault)
        folder.mkdir(parents=True)
        (folder / 'Threads.md').write_bytes(b'mine\n')
        self.assertNotIn('Threads.md', companion.initialize(self.vault, self.state)['created'])
        self.assertEqual((folder / 'Threads.md').read_bytes(), b'mine\n')
        self.assertEqual(self.stages(), [])

    def test_mutation_conflict_copy(self):
        import beyin_v3_mutation as mutation

        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/plan.md').write_bytes(b'live\n')
        record = {'action': 'note_create', 'source': 'notes/plan.md', 'payload': {'text': 'satır\r\nson'}}
        with self.visible_while_empty() as seen:
            relative = mutation.isolate_conflict(self.vault, record, self.engine)
        self.assertEqual(seen, [])
        self.assertIn('satır\r\nson'.encode(), (self.vault / relative).read_bytes())

    def test_moc_and_workspace_templates(self):
        import beyin_v3_lint as lint
        import beyin_v3_workspaces as workspaces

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


class ReadWithoutLockTest(_Case):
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
