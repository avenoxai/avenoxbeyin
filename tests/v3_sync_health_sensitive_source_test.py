"""Regression tests ensuring sync health reporters never leak sensitive_source records."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_sync import SyncEngine  # noqa: E402


class SyncHealthSensitiveSourceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-sync-health-sens-')
        self.root = Path(self._tmp.name)
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.engine = SyncEngine(self.state, self.vault)
        self.store = self.engine.store

    def tearDown(self):
        self._tmp.cleanup()

    def _insert_record(self, record):
        with self.store._connect() as db:
            db.execute(
                'INSERT OR REPLACE INTO records(id, payload) VALUES (?, ?)',
                (record['id'], json.dumps(record, ensure_ascii=False)),
            )

    def test_completion_health_skips_sensitive_source(self):
        self._insert_record({
            'id': 'task-sens-1',
            'kind': 'task',
            'source': 'Kasa/secret-task.md',
            'status': 'done',
            'completion_contract': 'strict',
            'text': 'secret task',
        })
        self._insert_record({
            'id': 'task-sens-legacy',
            'kind': 'task',
            'source': 'Sifreler/old-task.md',
            'status': 'done',
            'text': 'legacy secret task',
        })
        self._insert_record({
            'id': 'task-pub-1',
            'kind': 'task',
            'source': 'tasks/public-task.md',
            'status': 'done',
            'text': 'public done task',
        })
        report = self.engine.completion_health()
        self.assertEqual(report['strict_issue_count'], 0)
        self.assertEqual(report['strict_issues'], [])
        self.assertEqual(report['legacy_done_count'], 1)
        self.assertEqual([item['id'] for item in report['legacy_done']], ['task-pub-1'])

    def test_validity_health_skips_sensitive_source(self):
        self._insert_record({
            'id': 'note-sens-rej',
            'kind': 'note',
            'source': 'Kasa/rejected-secret.md',
            'validity': 'rejected',
            'rejected_reason': 'wrong',
            'text': 'secret claim',
        })
        self._insert_record({
            'id': 'inf-sens-rej',
            'kind': 'inference',
            'source': 'Kasa/secret-inference.md',
            'validity': 'rejected',
            'rejected_reason': 'wrong',
            'text': 'secret inference',
        })
        self._insert_record({
            'id': 'note-pub-dep',
            'kind': 'note',
            'source': 'notes/public-dep.md',
            'text': 'See [[secret-inference]] for details.',
        })
        report = self.engine.validity_health()
        self.assertEqual(report['ignored_rejection_count'], 0)
        self.assertEqual(report['ignored_rejections'], [])
        self.assertEqual(report['rejected_dependent_count'], 0)
        self.assertEqual(report['rejected_dependents'], [])

    def test_supersedes_health_skips_sensitive_source(self):
        self._insert_record({
            'id': 'note-sens-sup',
            'kind': 'note',
            'source': 'Kasa/secret-note.md',
            'supersedes': ['missing-secret-target'],
            'text': 'secret body',
        })
        self._insert_record({
            'id': 'note-pub-sup',
            'kind': 'note',
            'source': 'notes/public-note.md',
            'supersedes': ['missing-public-target'],
            'text': 'public body',
        })
        report = self.engine.supersedes_health()
        self.assertEqual(report['dead_count'], 1)
        self.assertEqual([item['id'] for item in report['dead']], ['note-pub-sup'])


if __name__ == '__main__':
    unittest.main()
