"""A vault moved to another folder must stay usable: Claude Code and Kiro read exit code 2 as "block this prompt",
and Python exits 2 when the hook script named by the old path is gone."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
CLAUDE, KIRO, CODEX = '.claude/settings.local.json', '.kiro/hooks/beyin-v3.json', '.codex/hooks.json'


class MovedVaultHooksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-moved-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / "Defne'nin Beyni ş", self.root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_V3_NO_SPAWN='1')
        self.env.pop('BEYIN_V3_SKIP', None)
        install(self.vault, self.state, self.env).check_returncode()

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
        """The bridge asks Test-Path, the hooks of the vault ask .NET: doctor and rollback know both as Beyin's own."""
        import base64
        sys.path.insert(0, str(self.vault / '.claude/scripts'))
        self.addCleanup(sys.path.remove, str(self.vault / '.claude/scripts'))
        import beyin_v3_bridge as bridge
        path = "C:/Defne''nin Beyni/.claude/scripts/beyin_v3_hook.py"
        for guard in (f"if (-not (Test-Path -LiteralPath '{path}' -PathType Leaf)) {{ exit 0 }}; ",
                      f"if (-not [IO.File]::Exists('{path}')) {{ exit 0 }}; ", ''):
            script = guard + f"& 'python.exe' '{path}' '--harness' 'claude'; exit $LASTEXITCODE"
            command = 'powershell.exe -EncodedCommand ' + base64.b64encode(script.encode('utf-16le')).decode()
            with self.subTest(guard=guard[:24]):
                self.assertEqual(bridge.hook_arguments(command),
                                 ['python.exe', path.replace("''", "'"), '--harness', 'claude'])

    def test_repair_writes_the_same_commands_as_install(self):
        """hook-reconcile must not take the guard away; Codex keeps its command, a change there asks for a new review."""
        files = (CLAUDE, KIRO, CODEX)
        before = {name: json.loads((self.vault / name).read_text(encoding='utf-8')) for name in files}
        codex = before[CODEX]['hooks']['Stop'][0]['hooks'][0]['command']
        self.assertFalse(codex.startswith('test -f'), codex)
        repaired = run_python(self.vault / 'beyin.py', ['hook-reconcile', '--force'], self.vault, self.env)
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        for name in files:
            with self.subTest(file=name):
                self.assertEqual(json.loads((self.vault / name).read_text(encoding='utf-8')), before[name])


if __name__ == '__main__':
    unittest.main()
