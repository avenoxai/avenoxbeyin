#!/usr/bin/env python3
"""The Antigravity fast path parses stdin before the hook's fail-open handler. A payload the JSON
decoder cannot finish for any reason must still get the quiet answer and a doctor record, as on
every other client, never a traceback and an empty answer. The same holds for the sibling
adapters that parse the same client stdin themselves: the Kiro V3 adapter and the legacy
Antigravity adapter."""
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

from v3_package_helpers import inherited_env, patient_hook

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'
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
            [sys.executable, str(patient_hook(self.vault.parent, HOOK)), '--vault', str(self.vault), '--state', str(self.state),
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
                raw = json.dumps(dict(base, hook_event_name=event, **fields)).encode('utf-8')
                result = self.run_hook('antigravity', event, raw)
                stderr = result.stderr.decode('utf-8', 'replace')
                self.assertEqual(result.returncode, 0, stderr[-500:])
                self.assertNotIn('Traceback', stderr)
                self.assertFalse(error_path.exists(), error_path.read_text(encoding='utf-8')
                                 if error_path.exists() else '')
                self.assertNotIn('sync failed', result.stdout.decode('utf-8', 'replace'))
                json.loads(result.stdout)

    def test_deeply_nested_stdin_fails_open_on_kiro(self):
        # Kiro inserts the adapter's stdout as context; a payload it cannot decode is treated like
        # any other invalid payload, never a traceback with exit code 1.
        for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop'):
            with self.subTest(event=event):
                result = subprocess.run(
                    [sys.executable, str(KIRO), '--vault', str(self.vault), '--state', str(self.state),
                     '--event', event],
                    input=nested_payload(event, prompt='synthetic'), capture_output=True, cwd=self.vault,
                    env=self.env, timeout=120)
                stderr = result.stderr.decode('utf-8', 'replace')
                self.assertEqual(result.returncode, 0, stderr[-500:])
                self.assertNotIn('Traceback', stderr)
                result.stdout.decode('utf-8')

    def test_kiro_payload_at_any_depth_never_raises(self):
        # A payload just under the decoder's limit decodes, and re-encoding it for the shared hook
        # one call deeper must not be the step that crashes. Sweep every depth around the limit.
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_kiro as kiro
        answer = types.SimpleNamespace(returncode=0, stdout='{}')
        argv = ['beyin_v3_kiro.py', '--vault', str(self.vault), '--state', str(self.state),
                '--event', 'UserPromptSubmit']
        crashed = []
        with mock.patch.object(kiro.subprocess, 'run', return_value=answer), \
                mock.patch.object(sys, 'argv', argv), mock.patch('builtins.print'):
            for depth in range(1, sys.getrecursionlimit() + 200):
                raw = '{"prompt": "synthetic", "x": ' + '[' * depth + ']' * depth + '}'
                with mock.patch.object(sys, 'stdin', io.StringIO(raw)):
                    try:
                        kiro.main()
                    except RecursionError:
                        crashed.append(depth)
        self.assertEqual(crashed, [])

    def test_deeply_nested_stdin_fails_open_on_legacy_antigravity_adapter(self):
        # The v2-era adapter that render_antigravity_hooks.py registers keeps its own quiet answers.
        scripts = self.vault / '.claude/scripts'
        scripts.mkdir(parents=True)
        for name in LEGACY_ANTIGRAVITY:
            shutil.copy2(SCRIPTS / name, scripts / name)
        for action, event, expected in (('pre-invocation', 'PreInvocation', {}),
                                        ('stop', 'Stop', {'decision': 'stop'})):
            with self.subTest(action=action):
                result = subprocess.run(
                    [sys.executable, str(scripts / 'antigravity_hooks.py'), action],
                    input=nested_payload(event, conversationId='synthetic'), capture_output=True,
                    cwd=self.vault, env=self.env, timeout=120)
                stderr = result.stderr.decode('utf-8', 'replace')
                self.assertEqual(result.returncode, 0, stderr[-500:])
                self.assertNotIn('Traceback', stderr)
                self.assertEqual(json.loads(result.stdout), expected)


if __name__ == '__main__':
    unittest.main()
