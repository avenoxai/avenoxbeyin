#!/usr/bin/env python3
"""The Antigravity fast path parses stdin before the hook's fail-open handler. A payload the JSON
decoder cannot finish for any reason must still get the quiet answer and a doctor record, as on
every other client, never a traceback and an empty answer."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'

# Deep enough for the recursion guard of every supported interpreter (3.11's counter and the
# stack-based check of 3.14), and still far below the hook's 1,000,000 character read limit.
DEPTH = 100_000


def nested_payload(event, **fields):
    head = json.dumps(dict({'hook_event_name': event}, **fields))[:-1]
    return (head + ', "x": ' + '[' * DEPTH + ']' * DEPTH + '}').encode('utf-8')


class AntigravityNestedJsonTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-hook-nested-json-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / 'vault'
        self.state = root / 'state'
        home = root / 'home'
        for folder in (self.vault, self.state, home):
            folder.mkdir()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                 LOCALAPPDATA=str(home / 'localappdata'), PYTHONIOENCODING='utf-8',
                                 PYTHONDONTWRITEBYTECODE='1', BEYIN_V3_NO_SPAWN='1')

    def run_hook(self, harness, event, raw):
        return subprocess.run(
            [sys.executable, str(HOOK), '--vault', str(self.vault), '--state', str(self.state),
             '--harness', harness, '--event', event],
            input=raw, capture_output=True, cwd=self.vault, env=self.env, timeout=120)

    def test_deeply_nested_stdin_fails_open_on_antigravity_like_other_clients(self):
        cases = (
            ('antigravity', 'PreInvocation', {'invocationNum': 0}, b'{}'),
            ('antigravity', 'PreInvocation', {'invocationNum': 2}, b'{}'),
            ('antigravity', 'Stop', {'fullyIdle': False}, b'{"decision":"stop"}'),
            ('antigravity', 'Stop', {'fullyIdle': True}, b'{"decision":"stop"}'),
            ('claude', 'UserPromptSubmit', {'prompt': 'synthetic'}, b'{}'),
        )
        for harness, event, fields, expected in cases:
            with self.subTest(harness=harness, event=event, fields=fields):
                error_path = self.state / 'hook-error.json'
                if error_path.exists():
                    error_path.unlink()
                result = self.run_hook(harness, event, nested_payload(event, **fields))
                stderr = result.stderr.decode('utf-8', 'replace')
                self.assertEqual(result.returncode, 0, stderr[-500:])
                self.assertNotIn('Traceback', stderr)
                self.assertEqual(result.stdout.strip(), expected)
                self.assertTrue(error_path.exists(), 'the failure must be recorded for doctor')
                self.assertEqual(json.loads(error_path.read_text(encoding='utf-8'))['error'], 'RecursionError')

    def test_deeply_nested_transcript_line_is_skipped_not_fatal(self):
        # The transcript belongs to the client; one CHECKPOINT line the decoder cannot finish is
        # skipped like any other malformed line, instead of failing every turn of the conversation.
        transcript = (self.vault.parent / 'agy-nested.jsonl').resolve()
        nested = (b'{"step_index": 1, "source": "SYSTEM", "type": "CHECKPOINT", "x": '
                  + b'[' * DEPTH + b']' * DEPTH + b'}\n')
        transcript.write_bytes(
            b'{"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hello"}\n' + nested)
        base = {'conversationId': 'synthetic-nested-conversation', 'cwd': str(self.vault),
                'workspacePaths': [str(self.vault)], 'transcriptPath': str(transcript), 'lastUserInput': 'hello'}
        error_path = self.state / 'hook-error.json'
        for event, fields in (('SessionStart', {}), ('PreInvocation', {'invocationNum': 0, 'initialNumSteps': 2})):
            with self.subTest(event=event):
                if error_path.exists():
                    error_path.unlink()
                raw = json.dumps(dict(base, hookEventName=event, **fields)).encode('utf-8')
                result = self.run_hook('antigravity', event, raw)
                stderr = result.stderr.decode('utf-8', 'replace')
                self.assertEqual(result.returncode, 0, stderr[-500:])
                self.assertNotIn('Traceback', stderr)
                self.assertFalse(error_path.exists(), error_path.read_text(encoding='utf-8')
                                 if error_path.exists() else '')
                self.assertNotIn('sync failed', result.stdout.decode('utf-8', 'replace'))
                json.loads(result.stdout)


if __name__ == '__main__':
    unittest.main()
