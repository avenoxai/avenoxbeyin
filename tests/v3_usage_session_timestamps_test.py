"""extras/kullanim-paneli/usage.py: oturum zaman damgasi siralamasi ve sema gocu temizligi."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import usage  # noqa: E402


def _write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n', encoding='utf-8')


def _assistant(ts, msg_id, inp=10, out=5):
    return {
        'type': 'assistant',
        'timestamp': ts,
        'requestId': f'req-{msg_id}',
        'message': {
            'id': msg_id,
            'model': 'claude-sonnet-4-5',
            'usage': {'input_tokens': inp, 'output_tokens': out},
        },
    }


class UsageSessionTimestampsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='usage-ts-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / 'state'
        self.projects = self.root / 'projects'
        self.proj = self.projects / '-tmp-ornek'

    def test_parse_file_uses_instant_order_across_offsets_and_unsorted_lines(self):
        path = self.proj / 'sess-offset.jsonl'
        # 10:00+03:00 is 07:00Z (earlier than 08:00Z even though string '10:...' > '08:...')
        # 11:30+03:00 is 08:30Z (latest instant, placed before 08:00Z)
        _write_jsonl(path, [
            _assistant('2026-11-30T08:00:00Z', 'm-mid'),
            _assistant('2026-11-30T11:30:00+03:00', 'm-last'),
            _assistant('2026-11-30T10:00:00+03:00', 'm-first'),
        ])
        parsed = usage.parse_file(path, None)
        self.assertEqual(parsed['first_ts'], '2026-11-30T10:00:00+03:00')
        self.assertEqual(parsed['last_ts'], '2026-11-30T11:30:00+03:00')

    def test_ingest_never_regresses_session_last_ts_or_misorders_first_ts(self):
        path = self.proj / 'sess-1.jsonl'
        _write_jsonl(path, [
            _assistant('2026-11-30T08:00:00Z', 'm1'),
            _assistant('2026-11-30T09:00:00Z', 'm2'),
        ])
        usage.ingest(self.state, projects_dir=self.projects)

        # Rewrite file with an earlier offset instant (10:00+03:00 == 07:00Z) and no newer last_ts.
        _write_jsonl(path, [
            _assistant('2026-11-30T10:00:00+03:00', 'm0'),
            _assistant('2026-11-30T08:30:00Z', 'm1'),
        ])
        stat = path.stat()
        import os
        os.utime(path, (stat.st_atime + 2, stat.st_mtime + 2))
        usage.ingest(self.state, projects_dir=self.projects)

        con = usage.connect(self.state)
        try:
            row = con.execute('SELECT first_ts, last_ts FROM sessions WHERE session=?', ('sess-1',)).fetchone()
            self.assertEqual(row['first_ts'], '2026-11-30T10:00:00+03:00')
            self.assertEqual(row['last_ts'], '2026-11-30T09:00:00Z')
        finally:
            con.close()

    def test_ingest_does_not_overwrite_last_ts_with_none(self):
        path = self.proj / 'sess-none.jsonl'
        _write_jsonl(path, [_assistant('2026-11-30T09:00:00Z', 'm1')])
        usage.ingest(self.state, projects_dir=self.projects)

        _write_jsonl(path, [_assistant('not-a-timestamp', 'm2')])
        stat = path.stat()
        import os
        os.utime(path, (stat.st_atime + 2, stat.st_mtime + 2))
        usage.ingest(self.state, projects_dir=self.projects)

        con = usage.connect(self.state)
        try:
            row = con.execute('SELECT first_ts, last_ts FROM sessions WHERE session=?', ('sess-none',)).fetchone()
            self.assertEqual(row['first_ts'], '2026-11-30T09:00:00Z')
            self.assertEqual(row['last_ts'], '2026-11-30T09:00:00Z')
        finally:
            con.close()

    def test_unknown_schema_version_drops_orphaned_requests_and_startup(self):
        self.state.mkdir(parents=True, exist_ok=True)
        db = usage.db_path(self.state)
        con = sqlite3.connect(str(db))
        con.executescript(usage.SCHEMA + usage.EVENT_VIEWS)
        con.execute("INSERT INTO meta VALUES('schema', '99')")
        con.execute(
            "INSERT INTO requests VALUES('old.jsonl','k1','2026-11-30T08:00:00Z','2026-11-30','old-sess',"
            "'proj','claude-sonnet-4-5',NULL,0,1,10,5,0,0,0)"
        )
        con.execute(
            "INSERT INTO startup VALUES('old-sess','2026-11-30T08:00:00Z','proj',100,'{}')"
        )
        con.commit()
        con.close()

        con = usage.connect(self.state)
        try:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM requests').fetchone()[0], 0)
            self.assertEqual(con.execute('SELECT COUNT(*) FROM startup').fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0],
                             str(usage.SCHEMA_VERSION))
        finally:
            con.close()


if __name__ == '__main__':
    unittest.main()
