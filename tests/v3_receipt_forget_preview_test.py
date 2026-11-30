"""#948: local scope inspection never reconciles content or echoes the selector."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from v3_package_helpers import ROOT, install, isolated_env, run_python, snapshot


EVENT = 'synthetic-sensitive-selector'
NOTE = 'notes/synthetic-sensitive-ref.md'
SUMMARY = 'synthetic-sensitive-summary'
DIGEST = hashlib.sha256(EVENT.encode()).hexdigest()


class ReceiptPreviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.cli = ROOT / 'scripts/beyin_v3.py'
        self.prefix = ['--vault', self.vault, '--state', self.state]
        self.file = self.vault / 'receipts' / (DIGEST + '.md')

    def preview(self, *args, success=True):
        before = snapshot(self.root)
        done = run_python(self.cli, [*self.prefix, 'receipt-forget-preview', *args], self.vault, self.env)
        self.assertEqual(snapshot(self.root), before)
        for secret in (EVENT, NOTE, SUMMARY, str(self.root)):
            self.assertNotIn(secret.encode(), done.stdout + done.stderr)
        self.assertEqual(done.returncode == 0, success, done.stdout + done.stderr)
        return json.loads(done.stdout if success else done.stderr)

    def old_index(self, payload):
        self.state.mkdir()
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.executescript('CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);'
                             'CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL);')
            db.execute("INSERT INTO metadata VALUES ('vault_root',?)", (str(self.vault),))
            db.execute('INSERT INTO receipts VALUES (?,?)', (EVENT, json.dumps(payload)))

    def test_installed_preview_before_and_after_source_loss(self):
        self.assertEqual(install(self.vault, self.state, self.env).returncode, 0)
        self.cli, self.prefix = self.vault / 'beyin.py', []
        note = self.vault / NOTE
        note.parent.mkdir(exist_ok=True)
        note.write_text('---\nvisibility: private\n---\nSynthetic note.\n', encoding='utf-8')
        done = run_python(self.cli, ['receipt', '--event-id', EVENT, '--ref', NOTE, '--summary', SUMMARY],
                          self.vault, self.env)
        self.assertEqual(done.returncode, 0)
        report = self.preview('--event-id', EVENT)
        self.assertEqual(report['source_file_count'], 1)
        self.assertEqual(report['indexed_rows'], 1)
        self.assertEqual(self.preview('--hash', DIGEST.upper()), report)
        views = report['candidate_views_from_index']
        self.assertIn('knowledge/v3/outcomes.md', views)
        self.assertTrue(any(path.startswith('daily/') and (self.vault / path).is_file() for path in views))
        self.file.unlink()
        self.assertEqual(self.preview('--hash', DIGEST), dict(report, source_file_count=0))

    def test_unindexed_file_and_hardlink_alias(self):
        self.file.parent.mkdir()
        self.file.write_bytes(b'unknown source contents')
        os.link(self.file, self.vault / EVENT)
        report = self.preview('--hash', DIGEST)
        self.assertIsNone(report['indexed_rows'])
        self.assertTrue(report['source_has_additional_hardlinks'])
        self.assertFalse(self.state.exists())

    def test_source_without_row_stays_unindexed(self):
        self.old_index({'event_id': EVENT, 'summary': SUMMARY, 'refs': [NOTE]})
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute('DELETE FROM receipts')
        self.file.parent.mkdir()
        self.file.write_text(SUMMARY, encoding='utf-8')
        report = self.preview('--event-id', EVENT)
        self.assertEqual((report['source_file_count'], report['indexed_rows']), (1, 0))

    def test_undated_legacy_row_and_exact_case_identity(self):
        self.old_index({'event_id': EVENT, 'summary': SUMMARY, 'refs': [NOTE], 'harness': 'manual'})
        self.assertEqual(self.preview('--hash', DIGEST)['candidate_views_from_index'], [])
        self.assertEqual(self.preview('--event-id', EVENT)['indexed_rows'], 1)
        self.assertEqual(self.preview('--event-id', EVENT.upper())['indexed_rows'], 0)

    def test_unsupported_row_schema_binding_or_active_database(self):
        self.old_index({'unknown': SUMMARY})
        self.assertIn('format', self.preview('--event-id', EVENT, success=False)['message'])
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute('UPDATE receipts SET payload=?', (json.dumps({'event_id': EVENT, 'summary': SUMMARY,
                       'refs': [NOTE], 'created_at': SUMMARY}),))
        self.assertIn('date format', self.preview('--hash', DIGEST, success=False)['message'])
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute("UPDATE metadata SET value='other-vault'")
        self.assertIn('binding', self.preview('--hash', DIGEST, success=False)['message'])
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute('ALTER TABLE receipts RENAME TO older_receipts')
        self.assertIn('schema', self.preview('--hash', DIGEST, success=False)['message'])
        (self.state / 'memory.sqlite3-wal').touch()
        self.assertIn('sidecars', self.preview('--hash', DIGEST, success=False)['message'])

    def test_private_usage_errors(self):
        for args in (('--hash', EVENT), ('--event-id', EVENT, '--apply', SUMMARY),
                     ('--event-id', EVENT, '--hash', DIGEST)):
            self.preview(*args, success=False)

    def test_symlinked_receipt_directory(self):
        try:
            (self.vault / 'receipts').symlink_to(self.root, target_is_directory=True)
        except OSError:
            self.skipTest('symlink creation unavailable')
        self.preview('--hash', DIGEST, success=False)


if __name__ == '__main__':
    unittest.main()
