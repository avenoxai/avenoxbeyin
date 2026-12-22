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
from unittest.mock import patch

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

    @unittest.skipUnless(hasattr(os, 'link'), 'this Python has no os.link')
    def test_a_platform_with_hard_links_still_creates_the_file_through_one(self):
        # The fallback writes under the final name; only the link shows a complete file at once.
        from beyin_v3_homepages import SELECTIONS, adopt_existing
        from beyin_v3_preferences import _keep_beside
        from beyin_v3_sync import SyncEngine

        (self.root / 'vault').mkdir()
        engine = SyncEngine(self.root / 'vault', self.root / 'state')
        self.addCleanup(engine.store.close)
        path = self.root / 'preferences.json'
        path.write_bytes(b'{"bad": ')
        with patch.object(os, 'link', wraps=os.link) as link:
            self.assertIsNone(adopt_existing(engine))
            kept = _keep_beside(path)
        self.assertEqual([Path(call.args[1]) for call in link.call_args_list], [engine.state / SELECTIONS, kept])

    def test_write_log_move_refuses_and_keeps_the_source(self):
        from beyin_v3_writelog import _move_without_replace

        source, destination = self.root / 'source.md', self.root / 'archive.md'
        source.write_bytes(b'kept\n')
        with without_os_link(), self.assertRaises(OSError) as raised:
            _move_without_replace(source, destination, hashlib.sha256(b'kept\n').hexdigest())
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertEqual(source.read_bytes(), b'kept\n')
        self.assertFalse(destination.exists())

    def test_receipt_forget_leaves_a_changed_receipt_for_the_owner(self):
        from beyin_v3_receipt_forget import PreviewError, _remove_checked

        path, pending = self.root / 'receipt.md', self.root / 'pending'
        path.write_bytes(b'changed since the preview\n')
        with without_os_link(), self.assertRaisesRegex(PreviewError, 'inspect the pending receipt'):
            _remove_checked(path, hashlib.sha256(b'previewed\n').digest(), pending)
        self.assertEqual((pending / 'source').read_bytes(), b'changed since the preview\n')

    @unittest.skipUnless(hasattr(os, 'link'), 'this Python has no os.link')
    def test_receipt_forget_puts_a_changed_receipt_back_where_links_exist(self):
        from beyin_v3_receipt_forget import PreviewError, _remove_checked

        path, pending = self.root / 'receipt.md', self.root / 'pending'
        path.write_bytes(b'changed since the preview\n')
        with self.assertRaisesRegex(PreviewError, 'inspect the pending receipt'):
            _remove_checked(path, hashlib.sha256(b'previewed\n').digest(), pending)
        self.assertEqual([p.name for p in self.root.iterdir()], ['receipt.md'])
        self.assertEqual(path.read_bytes(), b'changed since the preview\n')

    def test_yakala_publishes_with_the_exclusive_rename_and_never_replaces(self):
        import beyin_v3_yakala as yakala

        root = self.root.resolve()
        target, taken = root / 'result.json', root / 'taken.json'
        taken.write_bytes(b'owner')
        with without_os_link():
            yakala._agent_create_bytes(target, b'complete')
            with self.assertRaises(FileExistsError):
                yakala._agent_create_bytes(taken, b'complete')
        self.assertEqual((target.read_bytes(), taken.read_bytes()), (b'complete', b'owner'))
        self.assertEqual(sorted(p.name for p in root.iterdir()), ['result.json', 'taken.json'])

    def test_user_launcher_create_refuses_and_leaves_no_file(self):
        from beyin_v3_user_launcher import write_file

        path = self.root / 'beyin'
        with without_os_link(), self.assertRaises(OSError) as raised:
            write_file(path, b'#!/bin/sh\n', create=True)
        self.assertEqual(raised.exception.errno, errno.ENOSYS)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
