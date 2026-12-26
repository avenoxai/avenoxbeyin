"""Claude can pause for a background agent before the work is finished: no receipt reminder yet."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import isolated_env

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_hook as hook
from beyin_v3_sync import SyncEngine

BUSY = [{'type': 'subagent', 'status': 'running', 'description': 'TASK_TEXT_CANARY'}]


class BackgroundStopTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-stop-'))).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        (self.vault / 'not.md').write_text('Rapor hazır.\n', encoding='utf-8')
        self.enterContext(patch.dict(os.environ, isolated_env(root / 'home'), clear=True))
        self.addCleanup(os.umask, os.umask(0o077))

    def event(self, name, session='work', client='claude', **fields):
        args = [hook.__file__, '--vault', str(self.vault), '--state', str(self.state), '--harness', client]
        payload = dict(fields, hook_event_name=name, session_id=session, cwd=str(self.vault))
        output = io.StringIO()
        with patch.object(sys, 'argv', args), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(output):
            hook.main()
        self.assertFalse((self.state / 'hook-error.json').exists())
        return json.loads(output.getvalue())

    def receipt(self, summary):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.receipt('work-1', summary, ['not.md'], 'claude', session='work')

    def windows(self):
        return list((self.state / 'receipt-reminders').glob('*.edited'))

    def test_reminds_once_after_the_agent_is_done(self):
        self.event('PostToolUse')
        for tasks in (BUSY, [{'type': 'workflow', 'status': 'running'}]):
            self.assertEqual(self.event('Stop', background_tasks=tasks), {})
        events = [json.loads(p.read_bytes()) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertCountEqual([e['event'] for e in events], ['PostToolUse', 'Stop', 'Stop'])
        self.assertNotIn('TASK_TEXT_CANARY', json.dumps(events))
        self.assertEqual(self.event('Stop', background_tasks=[])['decision'], 'block')
        self.assertEqual(self.event('Stop'), {})

    def test_receipt_written_during_the_wait_is_enough(self):
        self.event('PostToolUse')
        self.assertEqual(self.event('Stop', background_tasks=BUSY), {})
        self.receipt('Rapor güncellendi.')
        self.assertEqual(self.event('Stop', background_tasks=[]), {})
        self.assertFalse(self.windows())

    def test_continued_stop_closes_its_window_while_an_agent_runs(self):
        self.event('PostToolUse')
        self.assertEqual(self.event('Stop')['decision'], 'block')
        self.receipt('Rapor güncellendi.')
        self.assertEqual(self.event('Stop', background_tasks=BUSY, stop_hook_active=True), {})
        self.assertFalse(self.windows())

    def test_learning_reminder_waits_too(self):
        self.event('PostToolUse')
        self.receipt('Rapor güncellendi.\nÖğrenilen: Özet önce yazılır.')
        self.assertEqual(self.event('Stop', background_tasks=BUSY), {})
        self.assertIn('Learnings were reported', self.event('Stop')['reason'])

    def test_shell_edit_seen_at_the_pause_is_not_lost(self):
        with patch.object(hook, '_shell_edit', return_value={'at': time.time(), 'knowledge': False}):
            self.assertEqual(self.event('Stop', background_tasks=BUSY), {})
        self.assertEqual(self.event('Stop')['decision'], 'block')

    def test_deferred_mode_leaves_no_notice_during_the_wait(self):
        os.environ['BEYIN_V3_RECEIPT_REMINDER'] = 'context'
        pending = lambda: list((self.state / 'receipt-reminders').glob('*.pending-receipt'))
        self.event('PostToolUse')
        self.event('Stop', background_tasks=BUSY)
        self.assertFalse(pending())
        self.event('Stop')
        self.assertTrue(pending())

    def test_everything_else_reminds_as_before(self):
        controls = [None, [], 'running', [None], [{'type': 'subagent', 'status': 'completed'}],
                    [{'type': 'shell', 'status': 'running'}], [{'type': 'monitor', 'status': 'running'}]]
        for i, (client, tasks) in enumerate([*(('claude', tasks) for tasks in controls), ('codex', BUSY)]):
            with self.subTest(client=client, tasks=tasks):
                self.event('PostToolUse', str(i), client)
                self.assertEqual(self.event('Stop', str(i), client, background_tasks=tasks)['decision'], 'block')


if __name__ == '__main__':
    unittest.main()
