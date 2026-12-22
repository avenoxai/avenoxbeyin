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
        # Match the canonical vault/state paths written by the installer.
        self.base = Path(self.tmp.name).resolve()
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

    def test_settings_json_keeps_this_vaults_runner_registered_for_another_state(self):
        # A checked-in registration the user wrote for another environment of the same vault
        # (a cloud copy with its own state folder) is not this install's to retire.
        gate = '[ "$CLAUDE_CODE_REMOTE" = "true" ] || exit 0; cd "$CLAUDE_PROJECT_DIR" || exit 0; '
        cloud = gate + 'python3 .claude/scripts/beyin_v3_hook.py --vault "$CLAUDE_PROJECT_DIR" ' \
                       '--state "$HOME/.local/state/beyin-v3/cloud" --harness claude'
        other = self.installer.commands([sys.executable, self.vault / '.claude/scripts/beyin_v3_hook.py', '--vault',
                                         self.vault, '--state', self.base / 'other-state', '--harness', 'claude'])[0]
        same = self.installer.commands([sys.executable, self.vault / '.claude/scripts/beyin_v3_hook.py', '--vault',
                                        self.vault, '--state', self.state, '--harness', 'claude'])[0]
        hooks = {'SessionStart': [{'hooks': [{'type': 'command', 'command': cloud}]}],
                 'UserPromptSubmit': [{'hooks': [{'type': 'command', 'command': other},
                                                 {'type': 'command', 'command': same}]}]}
        path = self.vault / '.claude/settings.json'
        path.write_text(json.dumps({'hooks': hooks}, indent=2) + '\n', encoding='utf-8')
        for run in ('install', 'reinstall'):
            result = self.cli()
            with self.subTest(run=run):
                commands = all_commands(path)
                self.assertIn(cloud, commands)
                self.assertIn(other, commands)
                self.assertNotIn(same, commands)
                self.assertEqual(sorted((row['file'], row['event']) for row in result.get('kept_other_state_hooks', [])),
                                 [('.claude/settings.json', 'SessionStart'), ('.claude/settings.json', 'UserPromptSubmit')])

    def test_settings_json_still_retires_this_installs_runners_and_ones_without_state(self):
        # The exemption is only for a registration this install never wrote. After the state
        # folder moved, the recorded commands name the old folder and still go; a runner of this
        # vault with no --state goes too; --state=PATH names another state like --state PATH.
        path = self.vault / '.claude/settings.json'
        path.unlink()  # written after install below, as a user checks one in
        self.cli()
        local = json.loads((self.vault / '.claude/settings.local.json').read_text(encoding='utf-8-sig'))['hooks']
        own = [handler['command'] for groups in local.values() for group in groups for handler in group['hooks']
               if handler['command'] not in self.user.values()]
        moved = self.base / 'moved-state'
        self.state.rename(moved)
        self.state = moved
        runner = 'python3 .claude/scripts/beyin_v3_hook.py --vault "$CLAUDE_PROJECT_DIR" '
        unstated = runner + '--harness claude'
        equals = runner + '--state=' + shlex.quote(str(self.base / 'other-state')) + ' --harness claude'
        hooks = dict(local, PreCompact=[{'hooks': [{'type': 'command', 'command': unstated},
                                                   {'type': 'command', 'command': equals}]}])
        path.write_text(json.dumps({'hooks': hooks}, indent=2) + '\n', encoding='utf-8')
        result = self.cli()
        commands = all_commands(path)
        self.assertTrue(own)
        self.assertFalse(set(own) & set(commands), commands)
        self.assertNotIn(unstated, commands)
        self.assertIn(equals, commands)
        self.assertEqual(result.get('kept_other_state_hooks'), [{'file': '.claude/settings.json', 'event': 'PreCompact'}])

    def test_relative_state_is_read_from_the_vault_and_the_last_one_wins(self):
        # The hook runs in the project folder and its argparse keeps the last --state. A relative
        # --state naming this install's folder is this install's, whatever folder the installer
        # runs from (cli() runs it from the repository), and uninstall reads it the same way.
        runner = 'python3 .claude/scripts/beyin_v3_hook.py --vault "$CLAUDE_PROJECT_DIR" '
        other = shlex.quote(str(self.base / 'other-state'))
        mine = [runner + '--state ../state --harness claude',
                runner + '--state ' + other + ' --state ../state --harness claude']
        theirs = [runner + '--state ../other-state --harness claude',
                  runner + '--state ../state --state=../other-state --harness claude']
        hooks = {'Stop': [{'hooks': [{'type': 'command', 'command': command} for command in mine]}],
                 'PreCompact': [{'hooks': [{'type': 'command', 'command': command} for command in theirs]}]}
        path = self.vault / '.claude/settings.json'
        written = (json.dumps({'hooks': hooks}, indent=2) + '\n').encode()
        path.write_bytes(written)
        result = self.cli()
        commands = all_commands(path)
        self.assertFalse(set(mine) & set(commands), commands)
        self.assertTrue(set(theirs) <= set(commands), commands)
        self.assertEqual(result.get('kept_other_state_hooks'), [{'file': '.claude/settings.json', 'event': 'PreCompact'}])
        from unittest import mock
        with mock.patch.object(self.installer.os.path, 'realpath', side_effect=os.path.realpath) as spy:
            for command in theirs:
                handler = {'type': 'command', 'command': command}
                self.assertTrue(self.installer.other_state_runner(handler, self.vault, self.state, resolve=False))
            self.assertEqual(spy.call_count, 0)
        self.cli('--uninstall')
        self.assertEqual(path.read_bytes(), written)

    def other_state_after_install(self):
        # settings.json is managed from the first install; the user adds a registration for another
        # state (a cloud copy of this vault) afterwards, and an update runs over it.
        self.cli()
        path = self.vault / '.claude/settings.json'
        cloud = self.installer.commands([sys.executable, self.vault / '.claude/scripts/beyin_v3_hook.py', '--vault',
                                         self.vault, '--state', self.base / 'cloud-state', '--harness', 'claude'])[0]
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        data.setdefault('hooks', {}).setdefault('PreCompact', []).append({'hooks': [{'type': 'command', 'command': cloud}]})
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        result = self.cli()
        self.assertIn(cloud, all_commands(path))
        self.assertEqual(result.get('kept_other_state_hooks'), [{'file': '.claude/settings.json', 'event': 'PreCompact'}])
        return path, cloud

    def test_other_state_hook_added_after_install_survives_update_then_uninstall(self):
        path, cloud = self.other_state_after_install()
        self.cli('--uninstall')
        self.assertIn(cloud, all_commands(path))

    def test_other_state_hook_added_after_install_survives_update_then_client_off(self):
        path, cloud = self.other_state_after_install()
        (self.vault / '.beyin-parts.json').write_text(json.dumps({'parts': {'hooks/claude': 'off'}}), encoding='utf-8')
        self.cli()
        self.assertIn(cloud, all_commands(path))

    def test_other_state_hook_in_an_editors_formatting_is_no_conflict(self):
        # The conflict checks of update and uninstall read settings.json as the merge does: another
        # state's registration added after install, saved in an editor's own formatting so the file
        # differs from the planned bytes, is no change to Beyin's part, and stays.
        path = self.vault / '.claude/settings.json'
        for args in ((), ('--uninstall',)):
            with self.subTest(args=args):
                self.cli()
                cloud = self.installer.commands([sys.executable, self.vault / '.claude/scripts/beyin_v3_hook.py', '--vault',
                                                 self.vault, '--state', self.base / ('cloud-' + str(len(args))),
                                                 '--harness', 'claude'])[0]
                data = json.loads(path.read_text(encoding='utf-8-sig'))
                data['hooks'].setdefault('PreCompact', []).append({'hooks': [{'type': 'command', 'command': cloud}]})
                path.write_text(json.dumps(data, indent=4), encoding='utf-8')
                self.cli(*args)
                self.assertIn(cloud, all_commands(path))

    def test_other_state_hook_deleted_after_install_is_not_brought_back_by_uninstall(self):
        # Install kept the original's registration for another state, so its absence from a later
        # installed file is the user's deletion, not a retirement for uninstall to undo.
        path = self.vault / '.claude/settings.json'
        cloud = self.installer.commands([sys.executable, self.vault / '.claude/scripts/beyin_v3_hook.py', '--vault',
                                         self.vault, '--state', self.base / 'cloud-state', '--harness', 'claude'])[0]
        data = json.loads(path.read_text(encoding='utf-8'))
        data['hooks']['Notification'] = [{'hooks': [{'type': 'command', 'command': cloud}]}]
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.cli()
        self.assertIn(cloud, all_commands(path))
        data = json.loads(path.read_text(encoding='utf-8'))
        del data['hooks']['Notification']
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        self.cli()
        self.cli('--uninstall')
        commands = all_commands(path)
        self.assertNotIn(cloud, commands)
        for command in list(self.user.values()) + list(self.ours.values()):
            self.assertIn(command, commands)

    def test_other_state_exemption_is_only_for_shared_settings_json(self):
        # The exemption is ee3e2880's: .claude/settings.json only. The same registration added to
        # the machine's own settings.local.json or .codex/hooks.json after install changes a
        # managed file as before: update refuses and the file keeps what the user added.
        for name, harness in (('.claude/settings.local.json', 'claude'), ('.codex/hooks.json', 'codex')):
            with self.subTest(file=name):
                self.cli()
                path = self.vault / name
                cloud = self.installer.commands([sys.executable, self.vault / '.claude/scripts/beyin_v3_hook.py', '--vault',
                                                 self.vault, '--state', self.base / 'cloud-state', '--harness', harness])[0]
                installed = path.read_bytes()
                data = json.loads(path.read_text(encoding='utf-8-sig'))
                data.setdefault('hooks', {}).setdefault('PreCompact', []).append({'hooks': [{'type': 'command', 'command': cloud}]})
                path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
                before = path.read_bytes()
                for args in ((), ('--uninstall',)):
                    result = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault),
                                             '--state', str(self.state), *args],
                                            cwd=ROOT, env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=300)
                    self.assertNotEqual(result.returncode, 0, (args, result.stdout))
                    self.assertEqual(path.read_bytes(), before)
                    self.assertIn(cloud, all_commands(path))
                path.write_bytes(installed)  # the next file starts from the installed state

    def test_resolve_false_reads_no_disk_for_other_state_check(self):
        # Uninstall and client off ask with resolve=False: no link is followed, no path is resolved.
        from unittest import mock
        link = self.base / 'vault-link'
        link.symlink_to(self.vault, target_is_directory=True)  # a spelling only a resolve would match
        other = self.installer.commands([sys.executable, link / '.claude/scripts/beyin_v3_hook.py', '--vault', link,
                                         '--state', self.base / 'cloud-state', '--harness', 'claude'])[0]
        handler = {'type': 'command', 'command': other}
        real = os.path.realpath
        with mock.patch.object(self.installer.os.path, 'realpath', side_effect=real) as spy:
            self.assertFalse(self.installer.other_state_runner(handler, self.vault, self.state, resolve=False))
            self.assertTrue(self.installer.managed_handler(handler, [], (), self.vault, resolve=False, state=self.state))
            self.assertEqual(spy.call_count, 0)
            self.assertTrue(self.installer.other_state_runner(handler, self.vault, self.state, resolve=True))
            self.assertGreater(spy.call_count, 0)

    def test_uninstall_restores_every_hook_file_byte_for_byte(self):
        self.cli()
        self.cli('--uninstall')
        for name in FILES:
            with self.subTest(file=name):
                self.assertEqual((self.vault / name).read_bytes(), self.original)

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


class SharedSettingsTest(unittest.TestCase):
    """.claude/settings.json is checked in and shared: Beyin only takes runners out of it, never adds one.

    A registration there that names another --state or was written by the user after install is the
    user's through install, update, `off` and uninstall; only a runner of this vault and this state
    is this install's. What install took out is listed in the record (`retired`)."""

    RUNNER = 'python3 .claude/scripts/beyin_v3_hook.py --vault . '
    V2 = '"$CLAUDE_PROJECT_DIR/.claude/hooks/session-start.sh"'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hook-shared-')
        self.addCleanup(self.tmp.cleanup)
        self.count = 0
        self.fresh()

    def fresh(self, state='state'):
        self.count += 1
        self.base = Path(self.tmp.name).resolve() / str(self.count)
        self.env = isolated_env(self.base / 'home')
        self.vault, self.state = self.base / 'vault', self.base / state
        for folder in ('.claude', '.codex'):
            (self.vault / folder).mkdir(parents=True)
        (self.vault / 'a.md').write_bytes(b'# a\n')
        self.shared, self.local = self.vault / FILES[1], self.vault / FILES[0]

    def run_installer(self, *args, root=ROOT):
        return subprocess.run([sys.executable, str(root / 'scripts/install_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), *args],
                              cwd=self.base, env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=300)

    def cli(self, *args, root=ROOT):
        result = self.run_installer(*args, root=root)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def write(self, events, path=None):
        """events: {event: [[command, ...] for each group]}"""
        hooks = {event: [{'hooks': [{'type': 'command', 'command': command} for command in group]} for group in groups]
                 for event, groups in events.items()}
        raw = (json.dumps({'permissions': {'allow': ['Bash(ls)']}, 'hooks': hooks}, indent=2) + '\n').encode()
        (path or self.shared).write_bytes(raw)
        return raw

    def edit(self, change, path=None):
        path = path or self.shared
        data = json.loads(path.read_bytes())
        change(data)
        path.write_bytes((json.dumps(data, indent=2) + '\n').encode())

    def add(self, event, *commands, path=None):
        self.edit(lambda data: data.setdefault('hooks', {}).setdefault(event, []).append(
            {'hooks': [{'type': 'command', 'command': command} for command in commands]}), path)

    def drop(self, command):
        def change(data):
            for groups in data['hooks'].values():
                for group in groups:
                    group['hooks'] = [h for h in group['hooks'] if h['command'] != command]
        self.edit(change)

    def runner(self, state, vault=None):
        vault = vault or self.vault
        return shlex.join(['python3', str(vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(vault),
                           '--state', str(state), '--harness', 'claude'])

    def rows(self, path=None):
        data = json.loads((path or self.shared).read_bytes())
        return sorted((event, handler['command']) for event, groups in data.get('hooks', {}).items()
                      for group in groups for handler in group['hooks'])

    def test_a_state_path_is_read_as_the_shell_and_the_hook_read_it(self):
        # `--state="/tmp/state cloud"` was split again into `--state=/tmp/state` and `cloud`, so a cloud
        # registration next to this install's folder read as this install's and was deleted.
        for state in ('state', 'Müşteri Arşivi'):
            with self.subTest(state=state):
                self.fresh(state)
                own, cloud = str(self.state), str(self.state) + ' cloud'
                escaped = lambda path: path.replace(' ', '\\ ')
                forms = {'equals': lambda path: '--state="' + path + '"', 'words': lambda path: '--state "' + path + '"',
                         'escaped': lambda path: '--state ' + escaped(path),
                         'escaped equals': lambda path: '--state=' + escaped(path),
                         'semicolon': lambda path: '--state "' + path + '"; exit 0'}
                commands = {(name, whose): self.RUNNER + form(path) for name, form in forms.items()
                            for whose, path in (('own', own), ('cloud', cloud))}
                commands.update({('snippet ' + name, whose): 'sh -c ' + shlex.quote(command)
                                 for (name, whose), command in commands.items()})
                commands['value of another option', 'cloud'] = (
                    self.RUNNER + '--state "' + cloud + '" --label "x --state ' + own + '"')
                commands['either state', 'cloud'] = (
                    'if [ -n "$REMOTE" ]; then ' + self.runner(cloud) + '; else ' + self.runner(own) + '; fi')
                written = self.write({'Stop': [[command] for command in commands.values()]})
                self.cli()
                left = {command for _, command in self.rows()}
                for (name, whose), command in commands.items():
                    with self.subTest(form=name, whose=whose):
                        self.assertEqual(command in left, whose == 'cloud', command)
                self.cli('--uninstall')
                self.assertEqual(self.shared.read_bytes(), written)

    def test_a_path_that_ends_in_a_backslash_does_not_swallow_the_next_option(self):
        lines = self.installer().hook_lines('python C:\\kasa\\.claude\\scripts\\beyin_v3_hook.py --vault C:\\kasa\\ --state C:\\bulut')
        self.assertEqual(lines[0][2:], ['--vault', 'C:/kasa/', '--state', 'C:/bulut'])

    def installer(self):
        spec = importlib.util.spec_from_file_location('beyin_shared_installer', ROOT / 'scripts/install_v3.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class UninstallReadsTheRecordTest(unittest.TestCase):
    """Uninstall puts back what install retired, whatever the file system says by then.

    Install decides some handlers with the disk (does the runner file still exist, does a path
    resolve to this vault through a link). A volume mounted later, a restored file or a removed
    alias must not make uninstall read a retired handler as one the user deleted."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hook-record-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / 'home'
        self.env = isolated_env(self.home)
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        (self.vault / '.claude').mkdir(parents=True)
        (self.vault / '.codex').mkdir()
        (self.vault / 'a.md').write_text('# a\n', encoding='utf-8')

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), *args],
                                cwd=ROOT, env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=300)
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
