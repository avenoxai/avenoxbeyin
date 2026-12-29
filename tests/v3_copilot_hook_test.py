"""Replay Copilot's PascalCase command hooks through an installed vault, offline.

https://docs.github.com/en/copilot/reference/hooks-reference (2026-12-26)
https://github.com/github/copilot-cli/releases/tag/v1.0.107 (COPILOT_HOOK_DEPTH)
"""
import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import HANG_GUARD, ROOT, ScratchDirectory, isolated_env


class CopilotHookTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / 'Deneme kasası'
        self.vault.mkdir()
        self.companion = self.vault / '🔮 850-Companion'
        self.env = isolated_env(root / 'home')
        install_here(self.vault, root / 'state', self.env).check_returncode()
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
        run_here(self.vault / 'beyin.py', ['sync'], self.vault, self.env).check_returncode()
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


CLAUDE, KIRO, CODEX = '.claude/settings.local.json', '.kiro/hooks/beyin-v3.json', '.codex/hooks.json'


class MovedVaultHooksTest(unittest.TestCase):
    def commands(self, vault):
        found = {}
        for event, groups in json.loads((vault / CLAUDE).read_text(encoding='utf-8'))['hooks'].items():
            found['claude ' + event] = groups[0]['hooks'][0]['command']
        for hook in json.loads((vault / KIRO).read_text(encoding='utf-8'))['hooks']:
            found['kiro ' + hook['trigger']] = hook['action']['command']
        return found

    def run_command(self, command, event, vault):
        payload = {'hook_event_name': event, 'session_id': 'moved', 'cwd': str(vault), 'prompt': 'Merhaba'}
        return subprocess.run(command, shell=True, input=json.dumps(payload).encode(), capture_output=True, cwd=vault,
                              env=self.env, timeout=120)

    def test_the_installed_commands_run_in_place_and_block_nothing_after_a_move(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / "Defne'nin Beyni ş", self.root / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        install_here(self.vault, self.state, self.env).check_returncode()
        self.assert_repair_preserves_commands()
        commands = self.commands(self.vault)
        self.assertEqual(len(commands), 10)
        opened = self.run_command(commands['claude SessionStart'], 'SessionStart', self.vault)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn('hookSpecificOutput', json.loads(opened.stdout))
        moved = self.root / 'taşındı'
        self.vault.rename(moved)
        for name, command in commands.items():
            with self.subTest(command=name):
                done = self.run_command(command, name.split()[1], moved)
                self.assertEqual((done.returncode, done.stdout), (0, b''), done.stderr)

    def test_both_powershell_guards_are_read_back(self):
        self.enterContext(patch.object(sys, 'path', [str(ROOT / 'template/.claude/scripts'), *sys.path]))
        import beyin_v3_bridge as bridge
        path = "C:/Defne''nin Beyni/.claude/scripts/beyin_v3_hook.py"
        for guard in (f"if (-not (Test-Path -LiteralPath '{path}' -PathType Leaf)) {{ exit 0 }}; ",
                      f"if (-not [IO.File]::Exists('{path}')) {{ exit 0 }}; ", ''):
            script = guard + f"& 'python.exe' '{path}' '--harness' 'claude'; exit $LASTEXITCODE"
            command = 'powershell.exe -EncodedCommand ' + base64.b64encode(script.encode('utf-16le')).decode()
            with self.subTest(guard=guard[:24]):
                self.assertEqual(bridge.hook_arguments(command),
                                 ['python.exe', path.replace("''", "'"), '--harness', 'claude'])

    def assert_repair_preserves_commands(self):
        files = (CLAUDE, KIRO, CODEX)
        before = {name: json.loads((self.vault / name).read_text(encoding='utf-8')) for name in files}
        codex = before[CODEX]['hooks']['Stop'][0]['hooks'][0]['command']
        self.assertFalse(codex.startswith('test -f'), codex)
        repaired = run_here(self.vault / 'beyin.py', ['hook-reconcile', '--force'], self.vault, self.env)
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        for name in files:
            with self.subTest(file=name):
                self.assertEqual(json.loads((self.vault / name).read_text(encoding='utf-8')), before[name])


if __name__ == '__main__':
    unittest.main()
