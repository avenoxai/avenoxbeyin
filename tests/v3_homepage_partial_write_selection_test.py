from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_homepages as homepages
import beyin_v3_notes as notes
import beyin_v3_sync as sync


class HomepagePartialWriteSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.engine.note_create(
            'notes/project.md',
            'Project details.',
            {'id': 'note-proj', 'title': 'Project', 'visibility': 'internal', 'facts': {'status': 'open'}},
        )
        self.request = {
            'source': 'notes/home.md',
            'expected_sha256': None,
            'title': 'Home',
            'project': None,
            'selections': [{
                'source': 'notes/project.md',
                'fields': [{'field': 'facts.status', 'label': 'Status', 'editable': True}],
            }],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_partial_write_keeps_selection_so_homepage_stays_writable(self):
        real_apply = notes._apply

        def fail_after_replace(engine, request, committed, finalize=None):
            result = real_apply(engine, request, committed, finalize)
            committed.update({'source': result['source'], 'written_sha256': result['sha256']})
            raise RuntimeError('simulated post-replace fsync failure')

        with mock.patch.object(notes, '_apply', side_effect=fail_after_replace):
            with self.assertRaises(notes.NotePartialWrite) as ctx:
                homepages.create(self.engine, self.request)
        self.assertTrue(getattr(ctx.exception, 'write_occurred', False))

        # The homepage file is already on disk with the cell; its selection must stay recorded.
        selections = homepages._selections(self.engine)
        self.assertIn('notes/home.md', selections)
        self.assertEqual(
            selections['notes/home.md'].get(('notes/project.md', 'note-proj', 'facts.status')),
            True,
        )

        # Editing the homepage cell and syncing must write back instead of warning UNSELECTED.
        hp = self.vault / 'notes' / 'home.md'
        hp.write_text(hp.read_text(encoding='utf-8').replace('-->open<!--', '-->closed<!--'), encoding='utf-8')
        outcome = self.engine.sync()
        hp_outcome = outcome.get('workspace_homepages', {})
        self.assertEqual(hp_outcome.get('warnings', []), [])
        self.assertIn('closed', (self.vault / 'notes' / 'project.md').read_text(encoding='utf-8'))

    def test_pre_write_failure_still_rolls_back_selection(self):
        with mock.patch.object(self.engine, 'note_edit', side_effect=notes.NoteConflict('pre-write conflict')):
            with self.assertRaises(notes.NoteConflict):
                homepages.create(self.engine, self.request)

        self.assertNotIn('notes/home.md', homepages._selections(self.engine))


if __name__ == '__main__':
    unittest.main()
