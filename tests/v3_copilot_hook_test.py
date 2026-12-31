"""Replay Copilot's PascalCase command hooks through an installed vault, offline.

https://docs.github.com/en/copilot/reference/hooks-reference (2026-12-26)
https://github.com/github/copilot-cli/releases/tag/v1.0.107 (COPILOT_HOOK_DEPTH)
"""
import json
from pathlib import Path
import subprocess
import unittest

from v3_in_process import beyin_here
from v3_package_helpers import HANG_GUARD, ScratchDirectory, isolated_env, run_installer


class CopilotHookTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / 'Deneme kasası'
        self.vault.mkdir()
        self.companion = self.vault / '🔮 850-Companion'
        self.env = isolated_env(root / 'home')
        run_installer(self.vault, root / 'state', self.env).check_returncode()
        settings = self.vault / '.claude/settings.local.json'
        self.hooks = json.loads(settings.read_text(encoding='utf-8'))['hooks']
        self.env['COPILOT_HOOK_DEPTH'] = '1'

    def hook(self, event, **fields):
        group, = self.hooks[event]
        handler, = group['hooks']
        payload = dict(hook_event_name=event, session_id='copilot-fixture',
                       timestamp='2026-12-26T10:15:00.000Z', cwd=str(self.vault), **fields)
        result = subprocess.run(handler['command'], shell=True, cwd=self.vault, env=self.env,
                                input=json.dumps(payload).encode(), capture_output=True, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_opening_uses_the_first_question_and_keeps_private_notes_out(self):
        (self.companion / 'Core.md').write_text('# Kullanıcı\nBana Irmak diye seslen.\n', encoding='utf-8')
        (self.vault / 'Ulaşım.md').write_text(
            '# Çınar vapuru\nÇınar vapuru salı günü Akasya iskelesinden kalkıyor.\n', encoding='utf-8')
        (self.vault / 'Çizelge.md').write_text(
            '---\nvisibility: private\n---\n# Çınar vapuru\nÇınar vapuru için saklı bilgi.\n', encoding='utf-8')
        beyin_here(self.vault, self.env, 'sync').check_returncode()
        question = 'Çınar vapuru hangi iskeleden kalkıyor?'
        start = self.hook('SessionStart', source='startup', initial_prompt=question)
        self.assertEqual(set(start), {'additionalContext'})
        text = start['additionalContext']
        self.assertEqual(text.count('Irmak'), 1)
        self.assertEqual(text.count('Akasya'), 1)
        self.assertNotIn('saklı bilgi', text)
        self.hook('UserPromptSubmit', prompt=question)
        queue = self.vault.parent / 'state/hook-queue'
        events = [json.loads(path.read_bytes()) for path in queue.glob('*.json')]
        self.assertEqual([e['event'] for e in events if e.get('prompted')], ['UserPromptSubmit'])
        for source in ('new', 'resume'):
            self.assertIn('Irmak', self.hook('SessionStart', source=source)['additionalContext'])
        # VS Code Local can send the same timestamp and event name, but needs the nested response.
        del self.env['COPILOT_HOOK_DEPTH']
        local = self.hook('SessionStart', source='new')
        self.assertNotIn('additionalContext', local)
        self.assertIn('Irmak', local['hookSpecificOutput']['additionalContext'])

    def test_edit_warning_and_one_receipt_reminder(self):
        self.hook('UserPromptSubmit', prompt='Son oturum kaydını güncelle.')
        path = self.companion / 'Last-Session.md'
        path.write_text('# Son oturum\n' + 'Önceki gezi kayıtları. ' * 150, encoding='utf-8')
        edited = self.hook('PostToolUse', tool_name='Edit', tool_input={'path': str(path)},
                           tool_result={'result_type': 'success', 'text_result_for_llm': 'OK'})
        self.assertEqual(set(edited), {'additionalContext'})
        self.assertIn('Last-Session.md', edited['additionalContext'])
        transcript = str(self.vault.parent / 'events.jsonl')
        stop = dict(transcript_path=transcript, stop_reason='end_turn')
        self.assertEqual(self.hook('Stop', **stop, stop_hook_active=False)['decision'], 'block')
        self.assertEqual(self.hook('Stop', **stop, stop_hook_active=True), {})
        self.assertEqual(self.hook('PreCompact', transcript_path=transcript, trigger='manual', custom_instructions=''), {})
        self.assertEqual(self.hook('SessionEnd', reason='complete'), {})


if __name__ == '__main__':
    unittest.main()
