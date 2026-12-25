"""Claude Code compact_boundary resets stale context-fill reminder state."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_context_fill as cf


def _write_jsonl(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')


class ClaudeCompactBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='cf-claude-compact-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state = root / 'state'
        self.state.mkdir()
        self.transcript = root / 'session.jsonl'
        cf.save_config(self.state, {
            'enabled': True,
            'first_threshold': 100000,
            'repeat_threshold': 50000,
        })

    def _assistant(self, tokens, session='claude-sess'):
        return {
            'type': 'assistant',
            'sessionId': session,
            'message': {'usage': {'input_tokens': tokens}},
        }

    def _user(self, text, session='claude-sess'):
        return {
            'type': 'user',
            'sessionId': session,
            'message': {'role': 'user', 'content': text},
        }

    def _compact(self, uuid, session='claude-sess'):
        return {
            'type': 'system',
            'subtype': 'compact_boundary',
            'uuid': uuid,
            'timestamp': '2026-12-25T10:00:00Z',
            'sessionId': session,
        }

    def test_compact_boundary_resets_reminder_when_precompact_was_missed(self):
        payload = {
            'session_id': 'claude-sess',
            'transcript_path': str(self.transcript),
        }
        # Turn 1: crosses first_threshold (100k) -> reminder fires, next threshold becomes 170k.
        _write_jsonl(self.transcript, [
            self._user('start work'),
            self._assistant(120000),
        ])
        first = cf.context_fill_reminder(payload, self.state, 'claude', 'Stop')
        self.assertIsNotNone(first)
        self.assertEqual(first['decision'], 'block')

        # Compaction occurred (PreCompact never called reset_session_state).
        # Post-compaction turns grow back to 110k (above first_threshold 100k, below old repeat 170k).
        _write_jsonl(self.transcript, [
            self._user('start work'),
            self._assistant(120000),
            self._compact('cb-1'),
            self._user('continue after compact'),
            self._assistant(110000),
        ])
        after = cf.context_fill_reminder(payload, self.state, 'claude', 'Stop')
        self.assertIsNotNone(after, 'compact_boundary must reset stale pre-compaction last_reminded_tokens')
        self.assertEqual(after['decision'], 'block')
        self.assertIn('100.000', after['reason'])

        # Same compact_boundary on next turn does NOT reset again: must wait for 110k + 50k = 160k.
        _write_jsonl(self.transcript, [
            self._user('start work'),
            self._assistant(120000),
            self._compact('cb-1'),
            self._user('continue after compact'),
            self._assistant(110000),
            self._user('next turn'),
            self._assistant(130000),
        ])
        same_window = cf.context_fill_reminder(payload, self.state, 'claude', 'Stop')
        self.assertIsNone(same_window)

    def test_compact_boundary_detected_after_earlier_turn_and_does_not_retrigger(self):
        payload = {
            'session_id': 'claude-sess',
            'transcript_path': str(self.transcript),
        }
        # Pre-compaction reminder fired at 120k.
        _write_jsonl(self.transcript, [
            self._user('before'),
            self._assistant(120000),
        ])
        self.assertIsNotNone(cf.context_fill_reminder(payload, self.state, 'claude', 'Stop'))

        # Compaction + turn 1 (40k, below threshold -> resets state and saves boundary id).
        _write_jsonl(self.transcript, [
            self._compact('cb-2'),
            self._user('turn 1 after compact'),
            self._assistant(40000),
        ])
        self.assertIsNone(cf.context_fill_reminder(payload, self.state, 'claude', 'Stop'))

        # Turn 2 after compact reaches 105k -> crosses first_threshold (100k), NOT old 170k.
        _write_jsonl(self.transcript, [
            self._compact('cb-2'),
            self._user('turn 1 after compact'),
            self._assistant(40000),
            self._user('turn 2 after compact'),
            self._assistant(105000),
        ])
        reminded = cf.context_fill_reminder(payload, self.state, 'claude', 'Stop')
        self.assertIsNotNone(reminded)
        self.assertIn('100.000', reminded['reason'])


if __name__ == '__main__':
    unittest.main()
