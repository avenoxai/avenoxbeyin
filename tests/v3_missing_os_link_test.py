# Python builds without os.link (Termux on Android): the paths that prefer a hard link
# must treat its absence like a volume without hard links, never as an AttributeError.

import contextlib
import errno
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))


@contextlib.contextmanager
def without_os_link():
    saved = os.__dict__.pop('link', None)
    try:
        yield
    finally:
        if saved is not None:
            os.link = saved


class MissingOsLinkTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_note_edit_on_a_fresh_state_finishes_and_adopts_homepages(self):
        from beyin_v3_homepages import SELECTIONS
        from beyin_v3_sync import SyncEngine

        vault, state = self.root / 'vault', self.root / 'state'
        vault.mkdir()
        engine = SyncEngine(vault, state)
        self.addCleanup(engine.store.close)
        note = vault / 'Threads.md'
        note.write_bytes(b'alpha\nbeta\n')
        request = {'source': 'Threads.md', 'expected_sha256': engine.note_read('Threads.md')['sha256'],
                   'edits': [{'old': 'alpha', 'new': 'ALPHA'}]}
        with without_os_link():
            engine.note_edit(request)
        self.assertEqual(note.read_bytes(), b'ALPHA\nbeta\n')
        json.loads((state / SELECTIONS).read_text(encoding='utf-8'))
        self.assertEqual([p.name for p in state.iterdir() if p.name.startswith('.beyin-')], [])

    def test_preferences_keep_an_exclusive_copy_beside_the_file(self):
        from beyin_v3_preferences import _keep_beside

        path = self.root / 'preferences.json'
        path.write_bytes(b'{"bad": ')
        with without_os_link():
            kept = _keep_beside(path)
        self.assertEqual((kept.read_bytes(), path.read_bytes()), (b'{"bad": ', b'{"bad": '))

    def test_write_log_move_refuses_and_keeps_the_source(self):
        from beyin_v3_writelog import _move_without_replace

        source, destination = self.root / 'source.md', self.root / 'archive.md'
        source.write_bytes(b'kept\n')
        with without_os_link(), self.assertRaises(OSError) as raised:
            _move_without_replace(source, destination, hashlib.sha256(b'kept\n').hexdigest())
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertEqual(source.read_bytes(), b'kept\n')
        self.assertFalse(destination.exists())

    def test_user_launcher_create_refuses_and_leaves_no_file(self):
        from beyin_v3_user_launcher import write_file

        path = self.root / 'beyin'
        with without_os_link(), self.assertRaises(OSError) as raised:
            write_file(path, b'#!/bin/sh\n', create=True)
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
