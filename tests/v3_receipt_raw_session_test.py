"""A receipt sent with the client's own session ID closes that session's reminder and gap (#1415).

The hook prints a 24-hex key and an agent normally sends it back. One that sends the ID it finds in its
environment (a UUID) had its receipt accepted and stored, yet was reminded again as if it had sent none."""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_chat_trace as chat_trace
import beyin_v3_hook as hook
from beyin_v3_sync import SyncEngine

OWN = '3f2a9c1e-8b7d-4e2f-9a1b-0c5d6e7f8a9b'
OTHER = '7c1d2e3f-0a9b-4c8d-8e7f-6a5b4c3d2e1f'


def key(session):
    return hashlib.sha256(session.encode()).hexdigest()[:24]


class RawSessionReceiptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-raw-session-')
        self.addCleanup(tmp.cleanup)
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/is.md').write_text('# \u0130\u015f\n', encoding='utf-8')
        self.engine = SyncEngine(self.vault, self.state)
        self.engine.sync()

    def remind(self, event, session, harness='claude'):
        payload = {'session_id': session, 'hook_event_name': event, 'cwd': str(self.vault)}
        if event == 'PostToolUse':
            payload.update(tool_name='Edit', tool_input={'file_path': str(self.vault / 'notes/is.md')})
        return hook.receipt_reminder(payload, self.state, harness, event, vault=self.vault)

    def receipt(self, ident, session, harness='claude'):
        self.engine.receipt(ident, 'Bitti.\nKavram: [[is]]', ['notes/is.md'], harness, session=session)

    def test_stop_accepts_the_clients_own_id_and_no_other(self):
        for harness, session in (('claude', OWN), ('codex', '019b4a7e-5c21-7d30-9f42-1b8e6c0a5d73')):
            with self.subTest(harness=harness):
                self.remind('PostToolUse', session, harness)
                self.receipt('other-' + harness, OTHER, harness)
                self.receipt('client-' + harness, session, 'pi')
                self.assertIn('--session ' + key(session), json.dumps(self.remind('Stop', session, harness)),
                              'another session or client proves nothing')
                self.remind('PostToolUse', session + 'b', harness)
                self.receipt('own-' + harness, session + 'b', harness)
                self.assertNotIn('--session ' + key(session + 'b'), json.dumps(self.remind('Stop', session + 'b', harness)))
        with self.engine.store._connect() as db:
            stored = json.loads(db.execute("SELECT payload FROM receipts WHERE id='own-claude'").fetchone()[0])
        self.assertEqual(stored['session'], OWN + 'b', 'the receipt keeps the ID it was given')

    def test_stop_checks_both_ends_of_the_edit_window_in_one_scan(self):
        self.remind('PostToolUse', OWN)
        self.receipt('own', OWN)
        statements, connect = [], sqlite3.connect

        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        with patch.object(sqlite3, 'connect', traced):
            self.assertIsNone(self.remind('Stop', OWN))
        self.assertEqual(sum('from receipts' in sql.lower() for sql in statements), 1)

    def test_a_receipt_of_the_same_clock_tick_follows_the_edit(self):
        # Python before 3.13 reads a clock on Windows that moves in steps of up to 16 ms.
        self.receipt('own', OWN)
        database = self.state / 'memory.sqlite3'
        with self.engine.store._connect() as db:
            stored = json.loads(db.execute("SELECT payload FROM receipts WHERE id='own'").fetchone()[0])
        written = datetime.fromisoformat(stored['created_at']).timestamp()
        for edited, count in ((written, 1), (written + 7e-7, 1), (written + 0.001, 0)):
            with self.subTest(edited=edited - written):
                self.assertEqual(len(hook._get_session_receipts(database, 'claude', key(OWN), edited, OWN)), count)

    def test_the_gap_report_counts_it_for_its_own_session_only(self):
        now = time.time()
        queue = self.state / 'hook-queue'
        queue.mkdir(exist_ok=True)
        for session in (OWN, OTHER):
            for step, event in enumerate(('UserPromptSubmit', 'PostToolUse', 'Stop')):
                (queue / f'{session[:4]}-{step}.json').write_text(json.dumps(
                    {'harness': 'claude', 'event': event, 'session': key(session), 'at': now - 60 + step}), encoding='utf-8')
        self.receipt('own', OWN)
        hook.drain_queue(self.vault, self.state)
        report = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        self.assertEqual([row['session'] for row in report['checkpoints']], [key(OTHER)])
        self.assertEqual((report['receipt_coverage']['covered'], report['receipt_coverage']['total']), (1, 2))

    def test_chat_trace_counts_the_turns_as_covered(self):
        # Only a turn a human typed is counted; the client says so in its environment.
        os.environ['CLAUDE_CODE_ENTRYPOINT'] = 'claude-desktop'
        os.environ.pop('CLAUDE_CODE_SESSION_ATTENDED', None)
        chat_trace.configure(self.state, enabled=True)
        ask = lambda turn: chat_trace.hint(self.state, 'claude', {'session_id': OWN, 'turn_id': str(turn), 'prompt': f'Soru {turn}'})
        ask(1)
        self.receipt('own', OWN)
        ask(2)
        marker = self.state / chat_trace.SESSIONS / ('claude-' + key(OWN) + '.json')
        self.assertEqual(json.loads(marker.read_text(encoding='utf-8'))['covered'], 1)


if __name__ == '__main__':
    unittest.main()
