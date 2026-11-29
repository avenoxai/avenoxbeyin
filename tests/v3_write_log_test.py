"""Write log: which client session wrote which note revision (#771 item 4, base for #966-#968)."""
import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine
from beyin_v3_retention import prune_events
from v3_package_helpers import inherited_env


def session_key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


class WriteLogTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.temp.name) / 'state'
        engine = SyncEngine(self.vault, self.state)
        engine.store.close()

    def run_cli(self, command, request, session=None):
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'BEYIN_V3_NO_RECEIPT_REMINDER'):
            env.pop(name, None)
        if session:
            env['CLAUDE_CODE_SESSION_ID'] = session
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), command, '--file', '-'],
                              input=json.dumps(request), text=True, encoding='utf-8',
                              capture_output=True, timeout=60, env=env, cwd=str(self.vault))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def connect(self):
        return closing(sqlite3.connect(self.state / 'memory.sqlite3'))

    def rows(self):
        with self.connect() as db:
            return db.execute('SELECT w.session, w.harness, w.kind, e.record_id, e.record FROM write_log w '
                              'JOIN events e ON e.sequence = w.event_sequence ORDER BY w.event_sequence').fetchall()

    def test_cli_writes_are_logged_per_session_with_the_written_revision(self):
        self.run_cli('note-create', {'source': 'notes/a.md', 'text': 'first body'}, session='session-one')
        source = (self.vault / 'notes/a.md').read_bytes()
        expected = hashlib.sha256(source).hexdigest()
        self.run_cli('note-edit', {'source': 'notes/a.md', 'expected_sha256': expected,
                                   'edits': [{'old': 'first body', 'new': 'second body'}]}, session='session-two')
        rows = self.rows()
        self.assertEqual([(r[0], r[1], r[2]) for r in rows],
                         [(session_key('session-one'), 'claude', 'cli'), (session_key('session-two'), 'claude', 'cli')])
        # Each row points at the event whose snapshot has the bytes that session wrote.
        self.assertEqual(json.loads(rows[0][4])['source_sha256'], expected)
        self.assertEqual(json.loads(rows[1][4])['source_sha256'],
                         hashlib.sha256((self.vault / 'notes/a.md').read_bytes()).hexdigest())
        self.assertEqual(rows[0][3], rows[1][3])

    def test_no_session_writes_no_row_and_the_table_holds_no_path_or_text(self):
        self.run_cli('note-create', {'source': 'notes/b.md', 'text': 'plain body'})
        with self.connect() as db:
            # No session write yet: the schema stays as before (no new table).
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE name='write_log'").fetchall(), [])
        self.run_cli('note-create', {'source': 'notes/b2.md', 'text': 'session body'}, session='session-four')
        self.assertEqual(len(self.rows()), 1)
        with self.connect() as db:
            columns = [row[1] for row in db.execute('PRAGMA table_info(write_log)')]
        self.assertEqual(columns, ['event_sequence', 'session', 'harness', 'at', 'kind'])

    def test_a_keyed_replay_from_another_session_claims_nothing(self):
        request = {'source': 'notes/d.md', 'text': 'keyed body', 'idempotency_key': 'one-key'}
        self.run_cli('note-create', request, session='session-first')
        replay = self.run_cli('note-create', request, session='session-replay')
        self.assertIs(replay.get('idempotent'), True)
        self.assertEqual([r[0] for r in self.rows()], [session_key('session-first')])

    def test_rows_go_with_their_pruned_event_and_only_those(self):
        self.run_cli('note-create', {'source': 'notes/c.md', 'text': 'gone body'}, session='session-three')
        self.run_cli('note-create', {'source': 'notes/e.md', 'text': 'kept body'}, session='session-five')
        with self.connect() as db:
            gone, kept = [row[0] for row in db.execute('SELECT event_sequence FROM write_log ORDER BY event_sequence')]
            db.execute('DELETE FROM events WHERE sequence=?', (gone,))
            prune_events(db, time.time(), 0)
            db.commit()
            self.assertEqual([row[0] for row in db.execute('SELECT event_sequence FROM write_log')], [kept])


if __name__ == '__main__':
    unittest.main()
