"""The hook-file merge takes out only Beyin's own handlers.

A project hook file (.claude/settings.local.json, .claude/settings.json, .codex/hooks.json) can
hold the user's own handlers next to Beyin's. Install retires V2 runners of this vault and Beyin
hook handlers; a handler that only looks similar (a personal ~/.claude/hooks/session-start.sh, a
script whose name merely contains beyin_v3_hook.py) is the user's and stays wired.
"""
import base64
from functools import partial
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sys
import unittest

from v3_in_process import install_here
from v3_package_helpers import INSTALLER, ScratchDirectory, isolated_env, run_installer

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
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('beyin_ownership_installer', INSTALLER)
        cls.installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.installer)

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-hook-ownership-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / 'home'
        self.env = isolated_env(self.home)
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        (self.vault / '.claude').mkdir(parents=True)
        (self.vault / '.codex').mkdir()
        (self.vault / 'a.md').write_text('# a\n', encoding='utf-8')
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

    def cli(self, *args, process=False):
        # An installation that edits files of the vault is never copied, so all but one run here.
        run = run_installer if process else partial(install_here, repeated=False)
        result = run(self.vault, self.state, self.env, *args, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_install_keeps_user_handlers_and_retires_only_beyin_ones(self):
        result = self.cli(process=True)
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

    def test_a_hook_whose_state_another_shell_resolves_stays(self):
        # #1588: a cloud copy of the vault keeps its own registration in the shared, checked-in file.
        path = self.vault / '.claude/settings.json'
        clouds = {}
        for value in ('"$HOME/.local/state/beyin-v3/cloud"', '~/beyin-cloud', '%LOCALAPPDATA%/beyin-cloud'):
            for flag in ('--state ', '--state='):
                clouds[flag + value] = (
                    '[ "$CLAUDE_CODE_REMOTE" = "true" ] || exit 0; python3 .claude/scripts/beyin_v3_hook.py '
                    '--vault "$CLAUDE_PROJECT_DIR" ' + flag + value + ' --harness claude')
        # The spellings are registered side by side: the installer judges each handler by itself.
        for added in ('before install', 'after install'):
            path.write_bytes(self.original)
            if added == 'after install':
                self.cli()
            data = json.loads(path.read_text(encoding='utf-8'))
            data['hooks']['PreCompact'][0]['hooks'].extend({'type': 'command', 'command': cloud} for cloud in clouds.values())
            path.write_text(json.dumps(data), encoding='utf-8')
            for step in ((), (), ('--uninstall',)):
                self.cli(*step)
                commands = all_commands(path)
                for state, cloud in clouds.items():
                    with self.subTest(state=state, added=added, step=step):
                        self.assertIn(cloud, commands)
                if not step:
                    self.assertNotIn(self.ours['Stop'], commands, added)

    def test_uninstall_restores_every_hook_file_byte_for_byte(self):
        self.cli()
        self.cli('--uninstall', process=True)
        for name in FILES:
            with self.subTest(file=name):
                self.assertEqual((self.vault / name).read_bytes(), self.original)

    def test_a_hook_pasted_without_its_inner_list_survives_an_update(self):
        self.cli()
        mine = [{'type': 'command', 'command': 'echo benim'}, {'matcher': 'Write', 'hooks': []}]
        for name in FILES:
            path = self.vault / name
            data = json.loads(path.read_text(encoding='utf-8'))
            data['hooks']['PreToolUse'] = mine
            path.write_text(json.dumps(data), encoding='utf-8')
        self.cli()
        for name in FILES:
            with self.subTest(file=name):
                self.assertEqual(json.loads((self.vault / name).read_text(encoding='utf-8'))['hooks']['PreToolUse'], mine)

    def test_shared_claude_settings_with_no_hook_to_retire_keep_their_bytes(self):
        path = self.vault / '.claude/settings.json'
        mine = (b'{ "permissions": {"allow": ["Bash(ls)"]},\r\n'
                b'  "hooks": {"Stop": [{"hooks": [{"type":"command","command":"echo bitti"}]}]}}\r\n')
        path.write_bytes(mine)
        for step in ((), (), ('--uninstall',)):
            self.cli(*step)
            self.assertEqual(path.read_bytes(), mine, step)

    def test_codex_opening_limit_survives_reinstall_only_on_session_start(self):
        self.cli()
        path = self.vault / '.codex/hooks.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        handler = data['hooks']['SessionStart'][-1]['hooks'][0]
        self.assertNotIn('additionalContextLimit', handler)
        handler['additionalContextLimit'] = 4500
        path.write_text(json.dumps(data), encoding='utf-8')
        self.cli()
        hooks = json.loads(path.read_text(encoding='utf-8'))['hooks']
        self.assertEqual([(event, h['additionalContextLimit']) for event, groups in hooks.items()
                          for group in groups for h in group['hooks'] if 'additionalContextLimit' in h],
                         [('SessionStart', 4500)])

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


class UninstallReadsTheRecordTest(unittest.TestCase):
    """Uninstall puts back what install retired, whatever the file system says by then.

    Install decides some handlers with the disk (does the runner file still exist, does a path
    resolve to this vault through a link). A volume mounted later, a restored file or a removed
    alias must not make uninstall read a retired handler as one the user deleted."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-hook-record-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / 'home'
        self.env = isolated_env(self.home)
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        (self.vault / '.claude').mkdir(parents=True)
        (self.vault / '.codex').mkdir()
        (self.vault / 'a.md').write_text('# a\n', encoding='utf-8')

    def cli(self, *args):
        result = install_here(self.vault, self.state, self.env, *args, text=True, repeated=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def write(self, name, events):
        hooks = {event: [{'hooks': [{'type': 'command', 'command': command} for command in commands]}]
                 for event, commands in events.items()}
        raw = (json.dumps({'hooks': hooks}, indent=2) + '\n').encode()
        (self.vault / name).write_bytes(raw)
        return raw

    def test_runner_file_that_comes_back_before_uninstall_is_restored(self):
        target = self.base / 'Volumes' / 'Disk' / 'tools' / '.codex' / 'hooks' / 'session-start.sh'
        command = shlex.quote(str(target))
        original = self.write('.codex/hooks.json', {'SessionStart': [command]})
        self.cli()
        self.assertNotIn(command, all_commands(self.vault / '.codex/hooks.json'))
        target.parent.mkdir(parents=True)
        target.write_bytes(b'#!/bin/sh\nexit 0\n')
        self.cli('--uninstall')
        self.assertEqual((self.vault / '.codex/hooks.json').read_bytes(), original)

    def test_vault_alias_removed_before_uninstall_is_restored(self):
        alias = self.base / 'alias'
        try:
            os.symlink(self.vault, alias, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        command = shlex.quote(str(alias / '.claude/hooks/session-start.sh'))
        original = self.write('.claude/settings.local.json', {'SessionStart': [command]})
        self.cli()
        self.assertNotIn(command, all_commands(self.vault / '.claude/settings.local.json'))
        alias.unlink()
        self.cli('--uninstall')
        self.assertEqual((self.vault / '.claude/settings.local.json').read_bytes(), original)

    def test_kept_runner_whose_file_disappears_is_still_restored(self):
        target = self.base / 'tools' / '.codex' / 'hooks' / 'session-end.sh'
        target.parent.mkdir(parents=True)
        target.write_bytes(b'#!/bin/sh\nexit 0\n')
        command = shlex.quote(str(target))
        original = self.write('.codex/hooks.json', {'SessionEnd': [command]})
        self.cli()
        self.assertIn(command, all_commands(self.vault / '.codex/hooks.json'))
        target.unlink()
        self.cli('--uninstall')
        self.assertEqual((self.vault / '.codex/hooks.json').read_bytes(), original)

    def test_user_handler_added_after_install_stays_next_to_the_restored_one(self):
        target = self.base / 'Volumes' / 'Disk' / '.codex' / 'hooks' / 'session-start.sh'
        retired = shlex.quote(str(target))
        own = shlex.quote(str(self.base / 'bin' / 'own-start.sh'))
        self.write('.codex/hooks.json', {'SessionStart': [own, retired]})
        self.cli()
        path = self.vault / '.codex/hooks.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['hooks']['Notification'] = [{'hooks': [{'type': 'command', 'command': '/opt/user-added.sh'}]}]
        path.write_text(json.dumps(data, indent=2), encoding='utf-8')
        target.parent.mkdir(parents=True)
        target.write_bytes(b'#!/bin/sh\nexit 0\n')
        self.cli('--uninstall')
        commands = all_commands(path)
        for command in (own, retired, '/opt/user-added.sh'):
            self.assertIn(command, commands)


if __name__ == '__main__':
    unittest.main()
