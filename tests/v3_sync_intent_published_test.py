#!/usr/bin/env python3
"""A published source intent never replays over the person's later undo.

The writer journals an intent, renames the new bytes into place and leaves the entry until
the following sync commits. When the process dies in between (agent shell timeout, Ctrl-C,
power loss) and the person then deletes the new note or restores the old bytes, the next
sync must not write the abandoned content back. A crash before the rename still finishes
on the next sync, as documented.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_note_metadata as note_metadata  # noqa: E402
import beyin_v3_sync as sync  # noqa: E402

# The writer is killed in the sync that follows its journaled rename, where a timeout lands.
CHILD = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from beyin_v3_sync import SyncEngine
engine = SyncEngine(sys.argv[2], sys.argv[3])
real_sync = engine.sync
def dying_sync(*args, **kwargs):
    if any(engine.journal.glob('*.json')):
        os._exit(137)
    return real_sync(*args, **kwargs)
engine.sync = dying_sync
op = json.loads(sys.argv[4])
if op['kind'] == 'note':
    engine.note_create(op['source'], 'Draft the agent wrote; the person removes it.\n', {})
elif op['kind'] == 'task-create':
    engine.task_create(op['source'], 'Ship the synthetic build.',
                       {'id': 'synthetic-task', 'title': 'Ship', 'owner': 'Synthetic Owner', 'status': 'active'})
elif op['kind'] == 'task-update':
    engine.update_task('synthetic-task', op['revision'], {'status': 'done'})
else:
    engine.receipt('synthetic-event', 'Synthetic work reviewed.', ['notes/ref.md'], 'codex')
'''

# A recovery sync replays a journaled write and is killed before it commits.
RECOVERING_CHILD = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
from beyin_v3_sync import SyncEngine
engine = SyncEngine(sys.argv[2], sys.argv[3])
real_recover = engine._recover
def dying_recover(*args, **kwargs):
    real_recover(*args, **kwargs)
    os._exit(137)
engine._recover = dying_recover
engine.sync()
'''


class PublishedIntentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-intent-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.state = root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/ref.md').write_text('Synthetic reference note.\n', encoding='utf-8')
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def killed(self, **op):
        child = subprocess.run([sys.executable, '-c', CHILD, str(SCRIPTS), str(self.vault), str(self.state),
                                json.dumps(op)], capture_output=True, text=True, timeout=300,
                               env=inherited_env(PYTHONDONTWRITEBYTECODE='1', BEYIN_V3_NO_SPAWN='1'))
        self.assertEqual(child.returncode, 137, child.stdout + child.stderr)
        entries = list(self.engine.journal.glob('*.json'))
        self.assertEqual(len(entries), 1)
        return entries[0]

    def refused_update(self):
        """A task-update whose final rename fails; its journal entry waits for the next sync."""
        path, revision = self.task()
        before = path.read_bytes()
        original = os.replace

        def refused(src, dst):
            if Path(dst).resolve() == path.resolve():
                raise PermissionError(13, 'synthetic sharing violation', str(dst))
            return original(src, dst)

        with patch.object(os, 'replace', side_effect=refused):
            with self.assertRaises(PermissionError):
                self.engine.update_task('synthetic-task', revision, {'status': 'done'})
        self.assertEqual(path.read_bytes(), before)
        entries = list(self.engine.journal.glob('*.json'))
        self.assertEqual(len(entries), 1)
        return path, before, entries[0]

    def killed_recovery(self):
        child = subprocess.run([sys.executable, '-c', RECOVERING_CHILD, str(SCRIPTS), str(self.vault),
                                str(self.state)], capture_output=True, text=True, timeout=300,
                               env=inherited_env(PYTHONDONTWRITEBYTECODE='1', BEYIN_V3_NO_SPAWN='1'))
        self.assertEqual(child.returncode, 137, child.stdout + child.stderr)

    def task(self):
        self.engine.task_create('tasks/t1.md', 'Ship the synthetic build.',
                                {'id': 'synthetic-task', 'title': 'Ship', 'owner': 'Synthetic Owner',
                                 'status': 'active'})
        path = self.vault / 'tasks/t1.md'
        with self.engine.store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', ('synthetic-task',)).fetchone()
        return path, json.loads(row[0])['revision']

    def assert_undo_kept(self, path, undone, entry):
        result = self.engine.sync()
        if undone is None:
            self.assertFalse(path.exists(), 'a deleted note came back')
        else:
            self.assertEqual(path.read_bytes(), undone, 'a restored note was rewritten')
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        self.assertFalse(entry.exists())
        # The abandoned intent is reported once and kept for inspection, outside the replay glob.
        source = path.relative_to(self.vault).as_posix()
        self.assertTrue(any(item.get('source') == source for item in result['conflicts']), result)
        self.assertEqual(len(list(self.engine.journal.glob('*.diverged'))), 1)
        again = self.engine.sync()
        self.assertEqual(again['status'], 'succeeded', again)
        if undone is None:
            self.assertFalse(path.exists())
        else:
            self.assertEqual(path.read_bytes(), undone)

    def test_deleted_note_from_a_killed_note_create_stays_deleted(self):
        path = self.vault / 'notes/agent-draft.md'
        entry = self.killed(kind='note', source='notes/agent-draft.md')
        self.assertTrue(path.exists())
        path.unlink()
        self.assert_undo_kept(path, None, entry)

    def test_deleted_task_from_a_killed_task_create_stays_deleted(self):
        path = self.vault / 'tasks/t2.md'
        entry = self.killed(kind='task-create', source='tasks/t2.md')
        self.assertTrue(path.exists())
        path.unlink()
        self.assert_undo_kept(path, None, entry)

    def test_restored_task_from_a_killed_task_update_is_not_rewritten(self):
        path, revision = self.task()
        before = path.read_bytes()
        entry = self.killed(kind='task-update', revision=revision)
        self.assertNotEqual(path.read_bytes(), before)
        path.write_bytes(before)
        self.assert_undo_kept(path, before, entry)

    def test_deleted_receipt_from_a_killed_receipt_stays_deleted(self):
        entry = self.killed(kind='receipt')
        path = self.vault / json.loads(entry.read_text(encoding='utf-8'))['source']
        self.assertTrue(path.exists())
        path.unlink()
        self.assert_undo_kept(path, None, entry)

    def test_published_intent_without_undo_completes_quietly(self):
        path = self.vault / 'notes/agent-draft.md'
        entry = self.killed(kind='note', source='notes/agent-draft.md')
        written = path.read_bytes()
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(result['conflicts'], [])
        self.assertFalse(entry.exists())
        self.assertEqual(path.read_bytes(), written)
        self.assertEqual(list(self.engine.journal.iterdir()), [])

    def test_published_intent_cannot_be_revived_by_the_previous_replay_rule(self):
        # After a rollback the previous engine replays an entry whose source equals old_hash.
        # A published entry must name the published bytes there, never the bytes it replaced.
        path = self.vault / 'notes/agent-draft.md'
        entry = self.killed(kind='note', source='notes/agent-draft.md')
        intent = json.loads(entry.read_text(encoding='utf-8'))
        self.assertEqual(intent['old_hash'], sync._hash(path.read_bytes()))
        self.assertEqual(intent['old_hash'], sync._hash(intent['content']))

    def test_rename_that_never_happened_still_finishes_on_next_sync(self):
        # Documented recovery: a failed replace is retried while the source keeps its old bytes.
        path, revision = self.task()
        before = path.read_bytes()
        original = os.replace

        def interrupted(src, dst):
            if Path(dst).resolve() == path.resolve():
                raise OSError('synthetic interrupted replace')
            return original(src, dst)

        with patch.object(os, 'replace', side_effect=interrupted):
            with self.assertRaisesRegex(OSError, 'synthetic interrupted replace'):
                self.engine.update_task('synthetic-task', revision, {'status': 'done'})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(list(self.engine.journal.glob('*.json'))), 1)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertIn('"status": "done"', path.read_text(encoding='utf-8'))
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])

    def test_undo_after_a_killed_recovery_replay_is_not_rewritten(self):
        # The replay inside a recovery sync is a publication too. If that sync dies before it
        # commits and the person then reverts the change, the next sync keeps the revert.
        path, before, entry = self.refused_update()
        self.killed_recovery()
        self.assertIn('"status": "done"', path.read_text(encoding='utf-8'))
        self.assertTrue(entry.exists())
        path.write_bytes(before)
        self.assert_undo_kept(path, before, entry)

    def test_a_save_between_the_replays_read_and_its_rename_is_kept(self):
        # The editor saves right after the replay compared the note with the journal.
        path, before, entry = self.refused_update()
        saved, snapshot = before + b'\nA sentence the person just wrote.\n', note_metadata._snapshot

        def save_first(target):
            if path.read_bytes() == before:
                path.write_bytes(saved)
            return snapshot(target)

        with patch.object(note_metadata, '_snapshot', save_first):
            result = self.engine.sync()
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(result['status'], 'conflict', result)
        self.assertTrue(entry.exists(), 'the unfinished change is kept for review')
        self.assert_undo_kept(path, saved, entry)

    def test_killed_recovery_replay_without_undo_completes_quietly(self):
        path, _, entry = self.refused_update()
        self.killed_recovery()
        written = path.read_bytes()
        self.assertIn('"status": "done"', written.decode('utf-8'))
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(result['conflicts'], [])
        self.assertFalse(entry.exists())
        self.assertEqual(path.read_bytes(), written)
        self.assertEqual(list(self.engine.journal.iterdir()), [])

    def test_renamed_ref_does_not_strand_a_published_receipt(self):
        entry = self.killed(kind='receipt')
        intent = json.loads(entry.read_text(encoding='utf-8'))
        path = self.vault / intent['source']
        original = path.read_bytes()
        (self.vault / 'notes/ref.md').rename(self.vault / 'notes/moved.md')

        reports = [self.engine.sync(), self.engine.sync()]
        self.assertEqual([report['status'] for report in reports], ['succeeded', 'succeeded'],
                         [report['conflicts'] for report in reports])
        self.assertFalse(entry.exists())
        self.assertEqual(path.read_bytes(), original)
        from beyin_v3_projections import latest_receipts
        with self.engine.store._connect() as db:
            rows = db.execute('SELECT payload FROM receipts').fetchall()
            self.assertEqual([json.loads(row[0]) for row in rows], [intent['event']])
            self.assertEqual(list(latest_receipts(db, self.vault)), [])  # missing refs stay withheld
        with self.assertRaises(ValueError):
            self.engine.receipt('new-event', 'Not a historical ref.', ['notes/ref.md'], 'codex')

    def test_recovery_keeps_a_receipt_journal_whose_refs_disagree_with_the_source(self):
        entry = self.killed(kind='receipt')
        intent = json.loads(entry.read_text(encoding='utf-8'))
        source = self.vault / intent['source']
        original = source.read_bytes()
        expected = intent['event'].copy()
        intent['event']['refs'] = ['notes/never.md']
        entry.write_text(json.dumps(intent), encoding='utf-8')

        for full in (False, True):
            result = self.engine.sync(full=full)
            self.assertEqual(result['status'], 'conflict')
            self.assertTrue(entry.exists())
            self.assertTrue(any(item.get('journal') == entry.name for item in result['conflicts']))
            self.assertEqual(source.read_bytes(), original)
            with self.engine.store._connect() as db:
                rows = db.execute('SELECT payload FROM receipts').fetchall()
                self.assertEqual([json.loads(row[0]) for row in rows], [expected])

    def test_recovery_does_not_publish_a_receipt_with_inconsistent_journal_refs(self):
        original = note_metadata.publish_new

        def interrupted(src, dst):
            if Path(dst).parent.resolve() == (self.vault / 'receipts').resolve():
                raise OSError('synthetic interrupted receipt')
            return original(src, dst)

        with patch.object(note_metadata, 'publish_new', side_effect=interrupted):
            with self.assertRaisesRegex(OSError, 'synthetic interrupted receipt'):
                self.engine.receipt('synthetic-event', 'Reviewed.', ['notes/ref.md'], 'codex')
        entry, = self.engine.journal.glob('*.json')
        intent = json.loads(entry.read_text(encoding='utf-8'))
        intent['event']['refs'] = ['notes/never.md']
        entry.write_text(json.dumps(intent), encoding='utf-8')
        source = self.vault / intent['source']
        self.assertFalse(source.exists())

        self.assertEqual(self.engine.sync()['status'], 'conflict')
        self.assertFalse(source.exists())
        self.assertTrue(entry.exists())
        with self.engine.store._connect() as db:
            self.assertIsNone(db.execute('SELECT id FROM receipts').fetchone())

    def test_recovery_still_rejects_a_parent_path_in_journal_refs(self):
        entry = self.killed(kind='receipt')
        intent = json.loads(entry.read_text(encoding='utf-8'))
        intent['event']['refs'] = ['../outside.md']
        entry.write_text(json.dumps(intent), encoding='utf-8')

        result = self.engine.sync()
        self.assertEqual(result['status'], 'conflict')
        self.assertTrue(any(item.get('journal') == entry.name for item in result['conflicts']))
        self.assertTrue(entry.exists())

    def test_published_receipt_without_undo_completes_quietly(self):
        entry = self.killed(kind='receipt')
        event_id = json.loads(entry.read_text(encoding='utf-8'))['event']['event_id']
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertEqual(result['conflicts'], [])
        self.assertFalse(entry.exists())
        with self.engine.store._connect() as db:
            row = db.execute('SELECT id FROM receipts WHERE id=?', (event_id,)).fetchone()
        self.assertIsNotNone(row)


if __name__ == '__main__':
    unittest.main()
