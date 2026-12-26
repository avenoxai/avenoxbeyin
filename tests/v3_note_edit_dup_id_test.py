"""Regression tests: note-edit refuses id collisions before mutating existing or new notes."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_notes import NotePartialWrite
from beyin_v3_sync import SyncEngine, _hash


class NoteEditDuplicateIdTest(unittest.TestCase):
    def _make_engine(self, tmp):
        vault = Path(tmp) / 'vault'
        state = Path(tmp) / 'state'
        (vault / 'notes').mkdir(parents=True)
        return vault, state, SyncEngine(vault, state)

    def _indexed_ids(self, engine):
        with engine.store._connect() as db:
            return {row[0] for row in db.execute('SELECT id FROM records')}

    def test_existing_note_changing_id_to_live_id_refused_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            engine.note_create('notes/alpha.md', 'Alpha body', {'id': 'alpha-id'})
            beta = engine.note_create('notes/beta.md', 'Beta body', {'id': 'beta-id'})
            beta_path = vault / 'notes' / 'beta.md'
            before_bytes = beta_path.read_bytes()

            with self.assertRaises(ValueError) as ctx:
                engine.note_edit({
                    'source': 'notes/beta.md',
                    'expected_sha256': beta['sha256'],
                    'edits': [{'old': 'beta-id', 'new': 'alpha-id'}],
                })
            self.assertNotIsInstance(ctx.exception, NotePartialWrite)
            self.assertIn('id', str(ctx.exception).lower())
            self.assertEqual(beta_path.read_bytes(), before_bytes)
            self.assertEqual(self._indexed_ids(engine), {'alpha-id', 'beta-id'})

    def test_existing_note_removing_id_colliding_with_explicit_fallback_id_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            fallback_id = 'md-' + _hash('notes/beta.md')[:24]
            engine.note_create('notes/owner.md', 'Owner body', {'id': fallback_id})
            beta = engine.note_create('notes/beta.md', 'Beta body', {'id': 'beta-id'})
            beta_path = vault / 'notes' / 'beta.md'
            beta_path.write_text('---\nid: beta-id\ntitle: Beta\n---\nBeta body\n', encoding='utf-8')
            engine.sync()
            before_bytes = beta_path.read_bytes()

            with self.assertRaises(ValueError) as ctx:
                engine.note_edit({
                    'source': 'notes/beta.md',
                    'expected_sha256': _hash(before_bytes),
                    'edits': [{'old': 'id: beta-id\n', 'new': ''}],
                })
            self.assertNotIsInstance(ctx.exception, NotePartialWrite)
            self.assertEqual(beta_path.read_bytes(), before_bytes)
            self.assertEqual(self._indexed_ids(engine), {fallback_id, 'beta-id'})

    def test_new_note_without_explicit_id_colliding_with_existing_id_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            fallback_id = 'md-' + _hash('notes/fresh.md')[:24]
            engine.note_create('notes/owner.md', 'Owner body', {'id': fallback_id})
            fresh_path = vault / 'notes' / 'fresh.md'

            with self.assertRaises(ValueError) as ctx:
                engine.note_edit({
                    'source': 'notes/fresh.md',
                    'expected_sha256': None,
                    'content': 'Fresh body without explicit id\n',
                })
            self.assertNotIsInstance(ctx.exception, NotePartialWrite)
            self.assertFalse(fresh_path.exists())
            self.assertEqual(self._indexed_ids(engine), {fallback_id})

    def test_existing_note_body_edit_keeps_same_id_and_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            alpha = engine.note_create('notes/alpha.md', 'Alpha body', {'id': 'alpha-id'})
            result = engine.note_edit({
                'source': 'notes/alpha.md',
                'expected_sha256': alpha['sha256'],
                'edits': [{'old': 'Alpha body', 'new': 'Alpha updated'}],
            })
            self.assertEqual(result['status'], 'written')
            self.assertIn('Alpha updated', (vault / 'notes' / 'alpha.md').read_text(encoding='utf-8'))

    def test_existing_note_can_still_edit_body_when_already_duplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            (vault / 'notes' / 'one.md').write_text('---\nid: shared-id\n---\nOne body\n', encoding='utf-8')
            (vault / 'notes' / 'two.md').write_text('---\nid: shared-id\n---\nTwo body\n', encoding='utf-8')
            engine.sync()
            two_path = vault / 'notes' / 'two.md'
            sha = _hash(two_path.read_bytes())

            # Fixing the duplicate by choosing a fresh id is allowed.
            result = engine.note_edit({
                'source': 'notes/two.md',
                'expected_sha256': sha,
                'edits': [{'old': 'shared-id', 'new': 'two-fixed-id'}],
            })
            self.assertEqual(result['status'], 'written')
            self.assertEqual(self._indexed_ids(engine), {'shared-id', 'two-fixed-id'})

    def test_existing_note_changing_id_to_unused_id_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            beta = engine.note_create('notes/beta.md', 'Beta body', {'id': 'beta-id'})
            result = engine.note_edit({
                'source': 'notes/beta.md',
                'expected_sha256': beta['sha256'],
                'edits': [{'old': 'beta-id', 'new': 'beta-renamed'}],
            })
            self.assertEqual(result['status'], 'written')
            self.assertEqual(self._indexed_ids(engine), {'beta-renamed'})


if __name__ == '__main__':
    unittest.main()
