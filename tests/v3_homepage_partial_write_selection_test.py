import unittest
from unittest.mock import patch

from v3_homepage_boundaries_test import BoundaryCase, SyncEngine, parse
import beyin_v3_homepages as homepages
import beyin_v3_notes as notes


class HomepagePartialWriteSelectionTests(BoundaryCase):
    def setUp(self):
        super().setUp()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.engine.sync()

    def test_partial_write_keeps_selection_so_homepage_stays_writable(self):
        real_apply = notes._apply

        def fail_after_replace(engine, request, committed, finalize=None):
            result = real_apply(engine, request, committed, finalize)
            committed.update({'source': result['source'], 'written_sha256': result['sha256']})
            raise RuntimeError('simulated post-replace fsync failure')

        with patch.object(notes, '_apply', side_effect=fail_after_replace):
            with self.assertRaises(notes.NotePartialWrite) as ctx:
                homepages.create(self.engine, self.request)
        self.assertTrue(getattr(ctx.exception, 'write_occurred', False))

        page = self.vault / self.page
        page.write_bytes(page.read_bytes().replace(b'-->First<!--', b'-->Second<!--'))
        outcome = self.engine.sync()
        self.assertFalse(outcome.get('workspace_homepages', {}).get('warnings'))
        metadata, _ = parse((self.vault / self.source).read_text(encoding='utf-8'))
        self.assertEqual(metadata['facts']['value'], 'Second')

    def test_pre_write_failure_still_rolls_back_selection(self):
        with patch.object(self.engine, 'note_edit', side_effect=notes.NoteConflict('pre-write conflict')):
            with self.assertRaises(notes.NoteConflict):
                homepages.create(self.engine, self.request)

        self.assertNotIn(self.page, homepages._selections(self.engine))


if __name__ == '__main__':
    unittest.main()
