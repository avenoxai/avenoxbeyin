"""Pi external bridge must observe PostToolUse edit windows when Stop is enabled."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge


class PiBridgeEditWindowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='beyin-pi-bridge-edit-'))
        self.vault = self.tmp / 'Vault'
        self.state = self.tmp / 'state'
        self.project = self.tmp / 'Projects' / 'ExternalApp'
        self.vault.mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.project.mkdir(parents=True)
        (self.vault / 'beyin.py').write_text('# stub\n', encoding='utf-8')
        self.bridge_script = SCRIPTS / 'beyin_v3_bridge.py'
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_bridge(self, harness, payload, events=None):
        cmd = [
            sys.executable, str(self.bridge_script),
            '--vault', str(self.vault),
            '--state', str(self.state),
            '--harness', harness,
            '--project-root', str(self.project.parent),
        ]
        for event in (events or ()):
            cmd.extend(['--event', event])
        return subprocess.run(
            cmd,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            encoding='utf-8',
            env=self.env,
            timeout=30,
        )

    def test_handled_events_includes_post_tool_use_for_pi_with_stop(self):
        self.assertIn('PostToolUse', bridge.handled_events('pi', bridge.EVENTS))
        self.assertNotIn('PostToolUse', bridge.handled_events('pi', ('SessionStart', 'SessionEnd')))
        self.assertIn('PostToolUse', bridge.handled_events('claude', bridge.EVENTS))
        self.assertIn('PostToolUse', bridge.handled_events('codex', bridge.EVENTS))
        self.assertIn('PostToolUse', bridge.handled_events('antigravity', ('SessionStart', 'Stop')))

    def test_pi_external_bridge_post_tool_use_triggers_stop_receipt_reminder(self):
        edited_file = str(self.project / 'app.py')
        session_id = 'pi-ext-edit-1'
        base = {'session_id': session_id, 'cwd': str(self.project)}

        start = self._run_bridge('pi', dict(base, hook_event_name='SessionStart'))
        self.assertEqual(start.returncode, 0, start.stderr)

        edit = self._run_bridge(
            'pi',
            dict(base, hook_event_name='PostToolUse', tool_name='edit', tool_input={'path': edited_file}),
        )
        self.assertEqual(edit.returncode, 0, edit.stderr)
        self.assertEqual(json.loads(edit.stdout), {})

        stop = self._run_bridge('pi', dict(base, hook_event_name='Stop'))
        self.assertEqual(stop.returncode, 0, stop.stderr)
        body = json.loads(stop.stdout)
        self.assertEqual(body.get('decision'), 'block', f'expected Stop receipt reminder, got: {body!r}')
        self.assertIn('receipt', body.get('reason', '').lower())

    def test_kaydetme_in_an_external_project_asks_for_no_receipt(self):
        base = {'session_id': 'pi-ext-optout-1', 'cwd': str(self.project)}
        for payload in ({'hook_event_name': 'SessionStart'},
                        {'hook_event_name': 'UserPromptSubmit', 'prompt': '[kaydetme] fix app.py'},
                        {'hook_event_name': 'PostToolUse', 'tool_name': 'edit',
                         'tool_input': {'path': str(self.project / 'app.py')}},
                        {'hook_event_name': 'Stop'}):
            result = self._run_bridge('pi', dict(base, **payload))
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {})

    def test_pi_external_bridge_ignores_post_tool_use_without_stop_event(self):
        edited_file = str(self.project / 'app.py')
        session_id = 'pi-ext-no-stop-1'
        base = {'session_id': session_id, 'cwd': str(self.project)}
        events = ('SessionStart', 'SessionEnd')

        start = self._run_bridge('pi', dict(base, hook_event_name='SessionStart'), events=events)
        self.assertEqual(start.returncode, 0, start.stderr)

        edit = self._run_bridge(
            'pi',
            dict(base, hook_event_name='PostToolUse', tool_name='write', tool_input={'path': edited_file}),
            events=events,
        )
        self.assertEqual(edit.returncode, 0, edit.stderr)
        self.assertEqual(json.loads(edit.stdout), {})

        reminders_dir = self.state / 'receipt-reminders'
        edited_markers = list(reminders_dir.glob('*.edited')) if reminders_dir.is_dir() else []
        self.assertEqual(edited_markers, [])


if __name__ == '__main__':
    unittest.main()
