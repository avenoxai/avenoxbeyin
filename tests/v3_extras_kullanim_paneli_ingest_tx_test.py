"""extras/kullanim-paneli: batched ingest transaction and per-file savepoint rollback tests."""
import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import usage  # noqa: E402

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp()


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + '\n')


def _build_synthetic_projects(root, count=120, seed=42):
    rng = random.Random(seed)
    models = ('claude-sonnet-4-5', 'claude-opus-4-1', 'claude-haiku-4-5')
    for idx in range(count):
        proj = root / f'-tmp-proj-{idx % 6}'
        session = f'sess-{idx:04d}'
        day = 1 + (idx % 14)
        rows = []
        if idx % 3 == 0:
            rows.append({
                'type': 'attachment',
                'timestamp': f'2026-12-{day:02d}T09:00:00Z',
                'uuid': f'hook-{idx}',
                'attachment': {
                    'type': 'hook_additional_context',
                    'hookName': 'session-start',
                    'content': ['x' * rng.randint(10, 80)],
                },
            })
        rows.append({
            'type': 'user',
            'timestamp': f'2026-12-{day:02d}T09:01:00Z',
            'message': {'role': 'user', 'content': f'prompt {idx}'},
        })
        n_reqs = rng.randint(2, 6)
        for r_idx in range(n_reqs):
            ts = f'2026-12-{day:02d}T09:{r_idx + 2:02d}:00Z'
            tool_id = f'tool-{idx}-{r_idx}'
            rows.append({
                'type': 'assistant',
                'timestamp': ts,
                'requestId': f'req-{idx}-{r_idx}',
                'message': {
                    'id': f'msg-{idx}-{r_idx}',
                    'model': rng.choice(models),
                    'content': [{'type': 'tool_use', 'id': tool_id, 'name': 'Read'}] if r_idx == 0 else [],
                    'usage': {
                        'input_tokens': rng.randint(50, 500),
                        'output_tokens': rng.randint(10, 200),
                        'cache_creation_input_tokens': rng.randint(0, 300),
                        'cache_read_input_tokens': rng.randint(0, 1000),
                    },
                },
            })
            if r_idx == 0:
                rows.append({
                    'type': 'user',
                    'timestamp': ts,
                    'message': {
                        'role': 'user',
                        'content': [{'type': 'tool_result', 'tool_use_id': tool_id, 'content': 'r' * rng.randint(5, 40)}],
                    },
                })
        path = proj / f'{session}.jsonl'
        _write_jsonl(path, rows)
        if idx % 5 == 0:
            sub = proj / session / 'subagents' / f'agent-sub{idx}.jsonl'
            _write_jsonl(sub, rows[-2:])
    return root


def _dump_db(state):
    with contextlib.closing(sqlite3.connect(usage.db_path(state))) as con:
        out = {}
        for table in ('requests', 'hooks', 'tools', 'sessions', 'startup'):
            out[table] = sorted(con.execute(f'SELECT * FROM {table}').fetchall())
        out['files'] = sorted(
            (r[0], r[1], r[2], r[3], r[4], r[5], r[6])
            for r in con.execute('SELECT path, mtime, size, session, project, agent_id, agent_type FROM files')
        )
        return out


class _FailingWriteConnection:
    """Wraps sqlite3.Connection to raise a configured error on a target file."""

    def __init__(self, real, target_file, exc):
        self._real = real
        self._target_file = target_file
        self._exc = exc
        self.raised = False

    def __getattr__(self, name):
        return getattr(self._real, name)

    def __enter__(self):
        self._real.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._real.__exit__(exc_type, exc, tb)

    def execute(self, sql, parameters=()):
        if not self.raised and 'INSERT OR REPLACE INTO files' in sql and parameters and parameters[0] == self._target_file:
            self.raised = True
            raise self._exc
        return self._real.execute(sql, parameters)


class IngestTransactionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.projects = _build_synthetic_projects(self.root / 'projects', count=120)
        self.all_files = sorted(self.projects.rglob('*.jsonl'))
        self.target = str(self.all_files[len(self.all_files) // 2])

    def test_mid_batch_write_error_rolls_back_only_failing_file(self):
        state = self.root / 'state-write-err'
        real_connect = usage.connect

        def wrapped_connect(st):
            return _FailingWriteConnection(real_connect(st), self.target, sqlite3.IntegrityError('boom'))

        with mock.patch.object(usage, 'connect', wrapped_connect):
            res = usage.ingest(state, projects_dir=self.projects)

        self.assertEqual(res['durum'], 'tamam')
        self.assertEqual(res['taranan'], len(self.all_files))
        self.assertEqual(res['guncellenen'], len(self.all_files) - 1)
        self.assertEqual(res.get('hatali'), 1)

        db = _dump_db(state)
        file_paths = {row[0] for row in db['files']}
        self.assertNotIn(self.target, file_paths)
        self.assertEqual(len(file_paths), len(self.all_files) - 1)
        for table in ('requests', 'hooks', 'tools'):
            self.assertFalse(any(row[0] == self.target for row in db[table]), f'leaked row in {table}')

        # Subsequent clean ingest recovers the previously failed file.
        res2 = usage.ingest(state, projects_dir=self.projects)
        self.assertEqual(res2['guncellenen'], 1)
        self.assertNotIn('hatali', res2)
        db2 = _dump_db(state)
        self.assertEqual(len(db2['files']), len(self.all_files))
        self.assertIn(self.target, {row[0] for row in db2['files']})

    def test_reingest_write_error_preserves_previous_rows(self):
        state = self.root / 'state-reingest'
        usage.ingest(state, projects_dir=self.projects)
        before = _dump_db(state)

        target_path = Path(self.target)
        target_path.write_text(target_path.read_text(encoding='utf-8') + '\n', encoding='utf-8')

        real_connect = usage.connect

        def wrapped_connect(st):
            return _FailingWriteConnection(real_connect(st), self.target, sqlite3.IntegrityError('boom'))

        with mock.patch.object(usage, 'connect', wrapped_connect):
            res = usage.ingest(state, projects_dir=self.projects)

        self.assertEqual(res['guncellenen'], 0)
        self.assertEqual(res.get('hatali'), 1)
        self.assertEqual(_dump_db(state), before)

    def test_unexpected_error_rolls_back_entire_batch(self):
        state = self.root / 'state-unexpected'
        real_connect = usage.connect

        def wrapped_connect(st):
            return _FailingWriteConnection(real_connect(st), self.target, sqlite3.OperationalError('disk full'))

        with mock.patch.object(usage, 'connect', wrapped_connect):
            with self.assertRaises(sqlite3.OperationalError):
                usage.ingest(state, projects_dir=self.projects)

        db = _dump_db(state)
        self.assertEqual(db['files'], [])
        self.assertEqual(db['requests'], [])
        self.assertEqual(db['sessions'], [])
        self.assertEqual(db['startup'], [])
        self.assertEqual(db['hooks'], [])
        self.assertEqual(db['tools'], [])

    def test_noop_reingest_succeeds(self):
        state = self.root / 'state-noop'
        first = usage.ingest(state, projects_dir=self.projects)
        self.assertEqual(first['guncellenen'], len(self.all_files))
        second = usage.ingest(state, projects_dir=self.projects)
        self.assertEqual(second['durum'], 'tamam')
        self.assertEqual(second['taranan'], len(self.all_files))
        self.assertEqual(second['guncellenen'], 0)
        summary = usage.summary(state, days=0, projects_dir=self.projects, now=NOW)
        self.assertGreater(summary['toplam']['istek'], 0)


if __name__ == '__main__':
    unittest.main()
