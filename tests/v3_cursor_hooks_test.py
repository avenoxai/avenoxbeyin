"""Cursor desktop input through the Claude commands in a fresh install, without a live client."""
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import HANG_GUARD, ScratchDirectory, isolated_env


class CursorHooksTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = root / 'Ada Kasa', root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(root / 'home')
        install_here(self.vault, self.state, self.env, cwd=self.vault, repeated=False).check_returncode()
        self.hooks = json.loads((self.vault / '.claude/settings.local.json').read_bytes())['hooks']
        self.env.update(CURSOR_PROJECT_DIR=str(self.vault), CLAUDE_PROJECT_DIR=str(self.vault), CURSOR_VERSION='3.35.0')
        self.note = self.vault / 'Turnusol.md'

    def send(self, registration, event, chat='kule', **fields):
        # https://cursor.com/docs/agent/hooks (2026-12-09), common fields plus each event's input.
        payload = dict(hook_event_name=event, conversation_id=chat, generation_id='g1', model='default',
                       cursor_version=self.env['CURSOR_VERSION'], workspace_roots=[str(self.vault)],
                       user_email=None, transcript_path=None, **fields)
        group, = self.hooks[registration]
        if 'matcher' in group:
            self.assertRegex(payload['tool_name'], group['matcher'])
        handler, = group['hooks']
        result = subprocess.run(handler['command'], shell=True, cwd=self.vault, env=self.env, timeout=HANG_GUARD,
                                input=json.dumps(payload, ensure_ascii=False).encode(), capture_output=True, check=True)
        self.assertFalse((self.state / 'hook-error.json').exists())
        self.assertNotIn(b'PRIVATE_MARKER', result.stdout)
        return json.loads(result.stdout)

    def write(self, chat):
        self.note.write_text(f'# Turnusol\n{chat} feneri mora boyandı.\n', encoding='utf-8')
        self.send('PostToolUse', 'postToolUse', chat, tool_name='Write', tool_input={'file_path': str(self.note)},
                  tool_output='{}', tool_use_id='abc123', cwd=str(self.vault), duration=100)

    def test_one_session_from_opening_through_recall_and_receipt(self):
        self.note.write_text('# Turnusol\nTurnusol feneri mora boyanacak.\n', encoding='utf-8')
        (self.vault / 'Kapali.md').write_text(
            '---\nvisibility: private\n---\n# Turnusol\nTurnusol feneri PRIVATE_MARKER\n', encoding='utf-8')
        cli = self.vault / 'beyin.py'
        run_here(cli, ['sync'], self.vault, self.env).check_returncode()
        opening = self.send('SessionStart', 'sessionStart', session_id='kule', is_background_agent=False,
                            composer_mode='agent')
        answer = self.send('UserPromptSubmit', 'beforeSubmitPrompt', prompt='Turnusol feneri hangi renge boyanacak?',
                           attachments=[])
        self.write('kule')
        stop = self.send('Stop', 'stop', status='completed', loop_count=0)
        self.send('PreCompact', 'preCompact', trigger='manual', context_usage_percent=85, context_tokens=108800,
                  context_window_size=128000, message_count=45, messages_to_compact=30, is_first_compaction=True)
        self.send('SessionEnd', 'sessionEnd', session_id='kule', reason='completed', duration_ms=45000,
                  is_background_agent=False, final_status='completed')

        queue = [json.loads(p.read_bytes()) for p in (self.state / 'hook-queue').glob('*.json')]
        self.assertCountEqual([row['event'] for row in queue], self.hooks.keys())
        session, = re.findall(r'Receipt session=([0-9a-f]{24})', opening['hookSpecificOutput']['additionalContext'])
        self.assertEqual({row['session'] for row in queue}, {session})
        context = answer['hookSpecificOutput']['additionalContext']
        self.assertIn('mora boyanacak', context)
        self.assertIn('Receipt session=' + session, context)
        self.assertEqual(stop['decision'], 'block')
        self.assertIn('--session ' + session, stop['reason'])
        run_here(self.vault / '.claude/scripts/beyin_v3_hook.py',
                 ['--vault', self.vault, '--state', self.state, '--harness', 'claude', '--drain-queue'],
                 self.vault, self.env).check_returncode()
        receipt = as_text(run_here(cli, ['receipt', '--harness', 'claude', '--session', session, '--event-id', 'paint',
                                         '--summary', 'Fener boyandı.', '--ref', self.note.name], self.vault, self.env))
        receipt.check_returncode()
        self.assertEqual(json.loads(receipt.stdout)['evidence']['refs'], {self.note.name: 'observed'})

    def test_only_a_finished_edit_can_start_a_followup(self):
        for chat, status, count in [('cancel', 'aborted', 0), ('failed', 'error', 0), ('again', 'completed', 1),
                                    ('skip', 'completed', 0), ('done', 'completed', 0)]:
            with self.subTest(chat=chat):
                if chat == 'skip':
                    self.send('UserPromptSubmit', 'beforeSubmitPrompt', chat, prompt='[kaydetme] Düzenle', attachments=[])
                self.write(chat)
                result = self.send('Stop', 'stop', chat, status=status, loop_count=count)
                if chat == 'done':
                    self.assertEqual(result.get('decision'), 'block')
                else:
                    self.assertEqual(result, {})


if __name__ == '__main__':
    unittest.main()
