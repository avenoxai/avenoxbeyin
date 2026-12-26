"""Regression tests for day-first Turkish dates in recap and task_update."""
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_recap
from beyin_v3 import MemoryStore
from beyin_v3_sync import SyncEngine


class DayFirstDateContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.store = MemoryStore(self.state, self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def _insert_task(self, task_id, source, metadata, body='Gorev detayi.'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'# {metadata.get("title", "Gorev")}\n{body}\n', encoding='utf-8')
        rec = dict(
            metadata,
            id=task_id,
            source=source,
            kind='task',
            visibility='internal',
            trust='trusted',
            text=body,
            source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        with self.store._connect() as db:
            db.execute(
                'INSERT OR REPLACE INTO records (id, payload) VALUES (?, ?)',
                (task_id, json.dumps(rec, ensure_ascii=False)),
            )

    def test_recap_parses_day_first_due_alias_as_overdue(self):
        today = date(2026, 12, 26)
        self._insert_task(
            't-overdue',
            'tasks/gecikmis.md',
            {'title': 'Gecikmis Gorev', 'status': 'active', 'due': '20.12.2026'},
        )
        with self.store._connect() as db:
            open_tasks, overdue_tasks, incomplete = beyin_v3_recap._collect_tasks(
                self.store, db, today, lambda _s: True
            )
        self.assertFalse(incomplete)
        self.assertEqual([t['source'] for t in overdue_tasks], ['tasks/gecikmis.md'])
        self.assertEqual(overdue_tasks[0]['due_date'], '2026-12-20')
        self.assertEqual(overdue_tasks[0]['days_overdue'], 6)
        self.assertEqual(open_tasks, [])

    def test_recap_parses_day_first_due_alias_as_due_today(self):
        today = date(2026, 12, 26)
        self._insert_task(
            't-today',
            'tasks/bugun.md',
            {'title': 'Bugunku Gorev', 'status': 'active', 'due': '26/12/2026'},
        )
        with self.store._connect() as db:
            open_tasks, overdue_tasks, incomplete = beyin_v3_recap._collect_tasks(
                self.store, db, today, lambda _s: True
            )
        self.assertFalse(incomplete)
        self.assertEqual(overdue_tasks, [])
        self.assertEqual(len(open_tasks), 1)
        self.assertEqual(open_tasks[0]['due_date'], '2026-12-26')
        self.assertTrue(open_tasks[0]['due_today'])
        self.assertIsNone(open_tasks[0]['due_unreadable'])

    def test_recap_still_flags_invalid_month_first_due_as_unreadable(self):
        today = date(2026, 12, 26)
        self._insert_task(
            't-bad',
            'tasks/hatali.md',
            {'title': 'Hatali Tarih', 'status': 'active', 'due': '12/31/2026'},
        )
        with self.store._connect() as db:
            open_tasks, overdue_tasks, _ = beyin_v3_recap._collect_tasks(
                self.store, db, today, lambda _s: True
            )
        self.assertEqual(overdue_tasks, [])
        self.assertEqual(open_tasks[0]['due_date'], None)
        self.assertEqual(open_tasks[0]['due_unreadable'], '12/31/2026')

    def test_task_update_preserves_future_day_first_updated_at(self):
        engine = SyncEngine(self.vault, self.state)
        future = (datetime.now(timezone.utc).astimezone().date() + timedelta(days=3)).strftime('%d.%m.%Y')
        task_path = self.vault / 'tasks' / 'tarihli.md'
        task_path.parent.mkdir(parents=True, exist_ok=True)
        task_path.write_text(
            f'---\n'
            f'id: t-future\n'
            f'title: Tarihli Gorev\n'
            f'kind: task\n'
            f'status: active\n'
            f'owner: user\n'
            f'visibility: internal\n'
            f'revision: 1\n'
            f'updated_at: {future}\n'
            f'---\n'
            f'Detay.\n',
            encoding='utf-8',
        )
        engine.sync()
        engine.update_task('t-future', 1, {'title': 'Guncel Baslik'})
        text = task_path.read_text(encoding='utf-8')
        self.assertIn(f'updated_at: {future}', text)


if __name__ == '__main__':
    unittest.main()
