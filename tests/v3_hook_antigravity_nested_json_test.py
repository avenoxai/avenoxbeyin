#!/usr/bin/env python3
"""Deep JSON must not crash client adapters or block subsequent turns."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock
from v3_hook_test import HOOK, SCRIPTS
from v3_package_helpers import isolated_env, patient_hook

KIRO = SCRIPTS / 'beyin_v3_kiro.py'
LEGACY_ANTIGRAVITY = ('antigravity_hooks.py', 'flush.py', '_portalock.py')

# Deep enough for the recursion guard of every supported interpreter (3.11's counter and the
# stack-based check of 3.14+, which on macOS lets about 130,000 levels through), and still below
# the hook's 1,000,000 character read limit.
DEPTH = 400_000


def nested_payload(event, **fields):
    head = json.dumps(dict({'hook_event_name': event}, **fields))[:-1]
    return (head + ', "x": ' + '[' * DEPTH + ']' * DEPTH + '}').encode('utf-8')


class AntigravityNestedJsonTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.env = isolated_env(root / 'home')
        self.error = self.state / 'hook-error.json'
        self.launcher = patient_hook(root, HOOK)
        self.args = ['--vault', str(self.vault), '--state', str(self.state)]

    def invoke(self, raw, *args):
        self.error.unlink(missing_ok=True)
        result = subprocess.run([sys.executable, *args], input=raw, capture_output=True, cwd=self.vault,
                                env=self.env, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertNotIn(b'Traceback', result.stderr)
        return result.stdout

    def run_hook(self, harness, event, raw):
        return self.invoke(raw, self.launcher, *self.args, '--harness', harness, '--event', event)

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
                raw = self.run_hook(harness, event, nested_payload(event, **fields))
                self.assertEqual(raw.strip(), expected)
                self.assertEqual(json.loads(self.error.read_bytes())['error'], 'RecursionError')

    def test_deeply_nested_transcript_line_is_skipped_not_fatal(self):
        transcript = (self.vault.parent / 'agy-nested.jsonl').resolve()
        nested = (b'{"step_index": 1, "source": "SYSTEM", "type": "CHECKPOINT", "x": '
                  + b'[' * DEPTH + b']' * DEPTH + b'}\n')
        transcript.write_bytes(
            b'{"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hello"}\n' + nested)
        base = {'conversationId': 'synthetic-nested-conversation', 'cwd': str(self.vault),
                'workspacePaths': [str(self.vault)], 'transcriptPath': str(transcript), 'lastUserInput': 'hello'}
        for event, fields in (('SessionStart', {}), ('PreInvocation', {'invocationNum': 0, 'initialNumSteps': 2})):
            with self.subTest(event=event):
                raw = json.dumps(dict(base, hook_event_name=event, **fields)).encode('utf-8')
                output = self.run_hook('antigravity', event, raw)
                self.assertFalse(self.error.exists())
                self.assertNotIn(b'sync failed', output)
                json.loads(output)

    def test_deeply_nested_stdin_fails_open_on_kiro(self):
        for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop'):
            with self.subTest(event=event):
                self.invoke(nested_payload(event, prompt='synthetic'), KIRO, *self.args, '--event', event).decode()

    def test_kiro_payload_at_any_depth_never_raises(self):
        # A payload just under the decoder's limit decodes, and re-encoding it for the shared hook
        # one call deeper must not be the step that crashes. Sweep every depth around the limit.
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_kiro as kiro
        answer = types.SimpleNamespace(returncode=0, stdout='{}')
        argv = ['beyin_v3_kiro.py', *self.args, '--event', 'UserPromptSubmit']
        with mock.patch.object(kiro.subprocess, 'run', return_value=answer), \
                mock.patch.object(sys, 'argv', argv), mock.patch('builtins.print'):
            for depth in range(1, sys.getrecursionlimit() + 200):
                raw = '{"prompt": "synthetic", "x": ' + '[' * depth + ']' * depth + '}'
                with mock.patch.object(sys, 'stdin', io.StringIO(raw)):
                    kiro.main()

    def test_deeply_nested_stdin_fails_open_on_legacy_antigravity_adapter(self):
        # The v2-era adapter that render_antigravity_hooks.py registers keeps its own quiet answers.
        scripts = self.vault / '.claude/scripts'
        scripts.mkdir(parents=True)
        for name in LEGACY_ANTIGRAVITY:
            shutil.copy2(SCRIPTS / name, scripts / name)
        for action, event, expected in (('pre-invocation', 'PreInvocation', {}),
                                        ('stop', 'Stop', {'decision': 'stop'})):
            with self.subTest(action=action):
                out = self.invoke(nested_payload(event, conversationId='synthetic'), scripts / 'antigravity_hooks.py', action)
                self.assertEqual(json.loads(out), expected)


if __name__ == '__main__':
    unittest.main()
