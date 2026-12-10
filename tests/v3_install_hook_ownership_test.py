"""The hook-file merge takes out only Beyin's own handlers.

A project hook file (.claude/settings.local.json, .claude/settings.json, .codex/hooks.json) can
hold the user's own handlers next to Beyin's. Install retires V2 runners of this vault and Beyin
hook handlers; a handler that only looks similar (a personal ~/.claude/hooks/session-start.sh, a
script whose name merely contains beyin_v3_hook.py) is the user's and stays wired.
"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, isolated_env

FILES = ('.claude/settings.local.json', '.claude/settings.json', '.codex/hooks.json')


def quoted(path):
    return '"' + str(path) + '"'


def encoded(script):
    return 'powershell.exe -NoProfile -EncodedCommand ' + base64.b64encode(script.encode('utf-16le')).decode()


def all_commands(path):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    return [handler.get('command') for groups in data.get('hooks', {}).values()
            for group in groups for handler in group.get('hooks', [])]


class HookOwnershipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hook-ownership-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / 'home'
        self.env = isolated_env(self.home)
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        (self.vault / '.claude').mkdir(parents=True)
        (self.vault / '.codex').mkdir()
        (self.vault / 'a.md').write_text('# a\n', encoding='utf-8')
        spec = importlib.util.spec_from_file_location('beyin_ownership_installer', ROOT / 'scripts/install_v3.py')
        self.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.installer)
        guard = self.home / '.claude/hooks/session-start.sh'
        guard.parent.mkdir(parents=True)
        guard.write_bytes(b'#!/bin/sh\n# kullanicinin kendi koruma kancasi\nexit 0\n')
        codex_guard = self.home / '.codex/hooks/session-end.sh'
        codex_guard.parent.mkdir(parents=True)
        codex_guard.write_bytes(b'#!/bin/sh\nexit 0\n')
        # The user's own handlers: each shares a file or folder name with a Beyin runner.
        self.user = {
            'SessionStart': quoted(guard),
            'Stop': 'python3 /opt/tools/log_beyin_v3_hook.py.sh --notify',
            'SessionEnd': quoted(codex_guard),
            'PreCompact': '"$HOME/.claude/hooks/pre-compact.sh"',
            'UserPromptSubmit': encoded("& 'C:/tools/log_beyin_v3_hook.py.ps1'; exit $LASTEXITCODE"),
        }
        old = self.base / 'gone' / 'Old Vault'
        # Beyin's handlers: V2 runners of this vault, and stale ones of a vault moved away from here.
        self.ours = {
            'SessionStart': '"$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"',
            'UserPromptSubmit': shlex.quote(str(self.vault / '.codex/hooks/prompt-counter.sh')),
            'SessionEnd': shlex.quote(str(old / '.codex/hooks/session-end.sh')),
            'Stop': self.installer.commands([sys.executable, old / '.claude/scripts/beyin_v3_hook.py', '--vault', old,
                                             '--state', self.base / 'gone' / 'state', '--harness', 'claude'])[0],
        }
        self.foreign = {str(old / '.codex/hooks/session-end.sh'), str(old / '.claude/scripts/beyin_v3_hook.py')}
        hooks = {}
        for event in sorted(set(self.user) | set(self.ours)):
            group = [{'type': 'command', 'command': command}
                     for command in (self.user.get(event), self.ours.get(event)) if command]
            hooks[event] = [{'hooks': group}]
        self.original = (json.dumps({'permissions': {'allow': ['Bash(ls)']}, 'hooks': hooks}, indent=2) + '\n').encode()
        for name in FILES:
            (self.vault / name).write_bytes(self.original)

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), *args],
                                cwd=ROOT, env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_install_keeps_user_handlers_and_retires_only_beyin_ones(self):
        result = self.cli()
        for name in FILES:
            commands = all_commands(self.vault / name)
            for event, command in self.user.items():
                with self.subTest(file=name, kept=event):
                    self.assertIn(command, commands)
            for event, command in self.ours.items():
                with self.subTest(file=name, retired=event):
                    self.assertNotIn(command, commands)
        reported = {(row['file'], row['path']) for row in result.get('retired_foreign_hooks', [])}
        for name in FILES:
            for path in self.foreign:
                self.assertIn((name, path.replace('\\', '/')), reported)
        self.assertFalse(any('log_beyin' in row['path'] or str(self.home) in row['path']
                             for row in result.get('retired_foreign_hooks', [])), result)

    def test_uninstall_restores_every_hook_file_byte_for_byte(self):
        self.cli()
        self.cli('--uninstall')
        for name in FILES:
            with self.subTest(file=name):
                self.assertEqual((self.vault / name).read_bytes(), self.original)

    def test_edit_to_a_kept_user_handler_is_no_reinstall_conflict(self):
        self.cli()
        path = self.vault / '.claude/settings.local.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        edited = self.user['SessionStart'] + ' --strict'
        for group in data['hooks']['SessionStart']:
            for handler in group['hooks']:
                if handler['command'] == self.user['SessionStart']:
                    handler['command'] = edited
        path.write_text(json.dumps(data, indent=2), encoding='utf-8')
        self.cli()
        commands = all_commands(path)
        self.assertIn(edited, commands)
        self.assertNotIn(self.user['SessionStart'], commands)


if __name__ == '__main__':
    unittest.main()
