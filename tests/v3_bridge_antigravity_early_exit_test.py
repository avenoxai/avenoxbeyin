"""Antigravity bridge exits for ineligible workspaces before loading beyin_v3_hook or reading transcripts."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

from v3_package_helpers import ScratchDirectory, inherited_env, install

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'


def _run_probe(args, payload, transcript):
    code = f'''
import io, json, sys, pathlib
sys.path.insert(0, {str(SCRIPTS)!r})
opened = []
real_open = open
target = pathlib.Path({str(transcript)!r}).resolve()
def tracking_open(file, *a, **kw):
    try:
        if pathlib.Path(file).resolve() == target:
            opened.append(str(file))
    except Exception:
        pass
    return real_open(file, *a, **kw)
import builtins
builtins.open = tracking_open
import os
real_os_open = os.open
def tracking_os_open(path, *a, **kw):
    try:
        if pathlib.Path(path).resolve() == target:
            opened.append(str(path))
    except Exception:
        pass
    return real_os_open(path, *a, **kw)
os.open = tracking_os_open

import beyin_v3_bridge as bridge
buf = io.StringIO()
sys.stdin = io.StringIO({json.dumps(json.dumps(payload))})
import contextlib
with contextlib.redirect_stdout(buf):
    rc = bridge.main({args!r})
print(json.dumps({{"rc": rc, "out": buf.getvalue().strip(), "hook_imported": "beyin_v3_hook" in sys.modules, "transcript_opened": bool(opened)}}))
'''
    result = subprocess.run(
        [sys.executable, '-B', '-c', code],
        capture_output=True,
        text=True,
        env=inherited_env(),
        timeout=30,
    )
    if result.returncode != 0:
        raise AssertionError(f'Probe failed (rc={result.returncode}): {result.stderr}')
    return json.loads(result.stdout.strip().splitlines()[-1])


class AntigravityBridgeEarlyExitTest(unittest.TestCase):
    def _fixture(self):
        scratch = ScratchDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        vault = base / 'vault'
        state = base / 'state'
        allowed = base / 'allowed'
        outside = base / 'outside'
        for folder in (vault, state, allowed, outside):
            folder.mkdir(parents=True)
        install(vault, state, inherited_env())
        transcript = outside / 'transcript.jsonl'
        transcript.write_text(
            json.dumps({'step_index': 0, 'type': 'USER_INPUT'}) + '\n'
            + json.dumps({'step_index': 1, 'type': 'PLANNER_RESPONSE'}) + '\n',
            encoding='utf-8',
        )
        return vault, state, allowed, outside, transcript

    def test_ineligible_workspace_skips_hook_import_and_transcript_read(self):
        vault, state, allowed, outside, transcript = self._fixture()
        cases = (
            (
                'PreInvocation',
                {
                    'conversationId': 'conv-outside-1',
                    'invocationNum': 0,
                    'initialNumSteps': 2,
                    'lastUserInput': 'hello',
                    'workspacePaths': [str(outside)],
                    'transcriptPath': str(transcript),
                },
                '{}',
            ),
            (
                'Stop',
                {
                    'conversationId': 'conv-outside-1',
                    'fullyIdle': True,
                    'initialNumSteps': 2,
                    'lastUserInput': '',
                    'workspacePaths': [str(outside)],
                    'transcriptPath': str(transcript),
                },
                '{"decision":"stop"}',
            ),
            (
                'SessionStart',
                {
                    'hookEventName': 'SessionStart',
                    'conversationId': 'conv-outside-1',
                    'lastUserInput': 'hello',
                    'workspacePaths': [str(outside)],
                    'transcriptPath': str(transcript),
                },
                '{}',
            ),
            (
                'PostToolUse',
                {
                    'hookEventName': 'PostToolUse',
                    'conversationId': 'conv-outside-1',
                    'toolCall': {'name': 'write_file', 'args': {'Path': str(outside / 'a.txt')}},
                    'workspacePaths': [str(outside)],
                    'transcriptPath': str(transcript),
                },
                '{}',
            ),
        )
        for native, payload, expected in cases:
            with self.subTest(native=native):
                args = [
                    '--vault', str(vault), '--state', str(state),
                    '--harness', 'antigravity',
                    '--project-root', str(allowed),
                    '--context-chars', '1500',
                    '--event', 'SessionStart', '--event', 'Stop',
                ]
                if native in ('PreInvocation', 'Stop'):
                    args.extend(['--native-event', native])
                result = _run_probe(args, payload, transcript)
                self.assertEqual(result['rc'], 0)
                self.assertEqual(result['out'], expected)
                self.assertFalse(result['hook_imported'], f'{native} imported beyin_v3_hook for ineligible workspace')
                self.assertFalse(result['transcript_opened'], f'{native} read transcript for ineligible workspace')

    def test_eligible_workspace_still_loads_bridge_and_injects_context(self):
        vault, state, allowed, _outside, transcript = self._fixture()
        args = [
            '--vault', str(vault), '--state', str(state),
            '--harness', 'antigravity',
            '--project-root', str(allowed),
            '--context-chars', '1500',
            '--event', 'SessionStart', '--event', 'Stop',
            '--native-event', 'PreInvocation',
        ]
        payload = {
            'conversationId': 'conv-allowed-1',
            'invocationNum': 0,
            'initialNumSteps': 0,
            'lastUserInput': 'hello',
            'workspacePaths': [str(allowed)],
            'transcriptPath': str(transcript),
        }
        result = _run_probe(args, payload, transcript)
        self.assertEqual(result['rc'], 0)
        self.assertTrue(result['hook_imported'])
        self.assertIn('Beyin bridge active', json.loads(result['out'])['injectSteps'][0]['ephemeralMessage'])

    def test_the_running_bridge_is_not_compiled_a_second_time(self):
        vault, state, allowed, _outside, transcript = self._fixture()
        payload = {'conversationId': 'conv-allowed-2', 'invocationNum': 0, 'initialNumSteps': 0, 'lastUserInput': 'hello',
                   'workspacePaths': [str(allowed)], 'transcriptPath': str(transcript)}
        result = subprocess.run(
            [sys.executable, '-X', 'importtime', str(vault / '.claude/scripts/beyin_v3_bridge.py'), '--vault', str(vault),
             '--state', str(state), '--harness', 'antigravity', '--project-root', str(allowed), '--native-event', 'PreInvocation'],
            input=json.dumps(payload), capture_output=True, text=True, env=inherited_env(BEYIN_V3_NO_SPAWN='1'), timeout=30)
        self.assertIn('Beyin bridge active', result.stdout)
        imported = {line.rpartition('|')[2].strip() for line in result.stderr.splitlines()}
        self.assertIn('beyin_v3_hook', imported)
        self.assertNotIn('beyin_v3_bridge', imported)


if __name__ == '__main__':
    unittest.main()
