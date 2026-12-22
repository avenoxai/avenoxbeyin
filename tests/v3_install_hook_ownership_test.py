"""The hook-file merge takes out only Beyin's own handlers.

A project hook file (.claude/settings.local.json, .claude/settings.json, .codex/hooks.json) can
hold the user's own handlers next to Beyin's. Install retires V2 runners of this vault and Beyin
hook handlers; a handler that only looks similar (a personal ~/.claude/hooks/session-start.sh, a
script whose name merely contains beyin_v3_hook.py) is the user's and stays wired.
"""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest

from v3_hook_previous_release_test import previous_release
from v3_package_helpers import ROOT, build_package, isolated_env, run_python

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

    def off(self):
        (self.vault / '.beyin-parts.json').write_bytes(json.dumps({'parts': {'hooks/claude': 'off'}}).encode())

    def link(self, name, target):
        path = self.base / name
        try:
            os.symlink(target, path, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        return path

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

    def record_of_3_29_0(self, cloud):
        """The record and file 3.29.0 left: it retired another state's runner too and kept no list."""
        self.cli()
        self.drop(cloud)
        self.edit(lambda data: data.update(hooks={event: [g for g in groups if g['hooks']]
                                                  for event, groups in data['hooks'].items()}))
        manifest = self.state / 'v3-install.json'
        record = json.loads(manifest.read_bytes())
        item, raw = record['files'][FILES[1]], self.shared.read_bytes()
        item.pop('retired', None)
        item.update(installed_hash=hashlib.sha256(raw).hexdigest(), installed_content=base64.b64encode(raw).decode())
        manifest.write_bytes(json.dumps(record).encode())

    def test_a_runner_3_29_0_retired_comes_back(self):
        # The same command on two events, as one client's registration reads. The user may put it back
        # by hand: `again` on a third event, where it stays next to the two retired ones, and
        # `again, deleted` on Stop, where taking it out later is their decision.
        for step in ('uninstall', 'update twice', 'edit', 'again', 'again, deleted', 'off', 'edit, off'):
            with self.subTest(step=step):
                self.fresh()
                cloud = self.runner(self.base / 'cloud')
                written = self.write({'SessionStart': [['mine', self.V2, cloud]], 'Stop': [[cloud]]})
                self.record_of_3_29_0(cloud)
                self.assertEqual(self.rows(), [('SessionStart', 'mine')])
                expected = [('SessionStart', 'mine'), ('SessionStart', cloud), ('Stop', cloud)]
                if step == 'again':
                    self.add('PreCompact', cloud)
                    expected.append(('PreCompact', cloud))
                if step == 'again, deleted':
                    self.add('Stop', cloud)
                    expected.remove(('Stop', cloud))
                if step not in ('uninstall', 'off'):
                    self.cli()
                if step == 'again, deleted':
                    self.drop(cloud)
                if step in ('update twice', 'again, deleted'):
                    self.cli()
                if step.startswith('edit'):
                    self.add('SessionStart', 'later')
                    expected.append(('SessionStart', 'later'))
                if step.endswith('off'):
                    self.off()
                    self.cli()
                    self.assertEqual(self.rows(), sorted(expected))  # V2 stays out under `off`
                    continue
                self.cli('--uninstall')
                self.assertEqual(self.rows(), sorted(expected + [('SessionStart', self.V2)]))
                if step.startswith('u'):
                    self.assertEqual(self.shared.read_bytes(), written)

    def test_the_previous_release_upgrades_and_rolls_back(self):
        old = previous_release(self.base / 'previous', 'v3.29.0')
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        cloud = self.runner(self.base / 'cloud')
        written = self.write({'SessionStart': [['mine', self.V2, cloud]], 'Stop': [[cloud]]})
        manifest = self.state / 'v3-install.json'

        def beyin(*args):
            done = run_python(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))

        self.cli('--version', '3.29.0', root=old)
        self.assertNotIn(('Stop', cloud), self.rows())
        before = manifest.read_bytes(), self.shared.read_bytes()
        beyin('update', '--package', str(package))
        self.assertEqual(len(json.loads(manifest.read_bytes())['files'][FILES[1]]['retired']), 3)
        later = self.runner(str(self.state) + ' cloud')
        self.add('Stop', later)
        beyin('rollback')
        self.assertEqual(manifest.read_bytes(), before[0])
        self.assertIn(('Stop', later), self.rows())
        self.shared.write_bytes(before[1])
        beyin('update', '--package', str(package))
        # The older installer reads the new record: the list is one more key it does not look at.
        self.cli('--uninstall', root=old)
        self.assertEqual(self.shared.read_bytes(), written)

    def test_another_states_runner_through_a_link_to_the_vault_stays(self):
        # `off` and uninstall read the path without following the link, took the runner for one of
        # another vault and removed it.
        for step in ('off', 'uninstall', 'link removed'):
            with self.subTest(step=step):
                self.fresh()
                alias = self.link('alias', self.vault)
                before, after = (self.runner(self.base / name, alias) for name in ('cloud', 'cloud-2'))
                self.write({'Stop': [['mine', before]]})
                self.cli()
                self.add('Stop', after)
                self.cli()
                if step == 'link removed':
                    alias.unlink()
                if step == 'off':
                    self.off()
                self.cli(*(() if step == 'off' else ('--uninstall',)))
                self.assertEqual(self.rows(), sorted([('Stop', 'mine'), ('Stop', before), ('Stop', after)]))

    def test_no_edit_of_the_shared_settings_stops_uninstall(self):
        # Beyin has no registration of its own in this file, so there is nothing an edit could break.
        # What install retired comes back next to the edit; a runner of this install goes with it.
        cloud, foreign = (self.runner(self.base / name, vault) for name, vault in
                          (('cloud', None), ('other-state', self.base / 'other vault')))
        own = self.runner(self.state)
        start = [('SessionStart', 'mine'), ('SessionStart', self.V2), ('SessionStart', cloud), ('SessionStart', foreign)]
        edits = {
            'another key': (lambda: self.edit(lambda data: data.update(model='opus')), [], []),
            'other state deleted': (lambda: self.drop(cloud), [('SessionStart', cloud)], []),
            'handler added to the event': (lambda: self.add('SessionStart', 'later'), [], [('SessionStart', 'later')]),
            'all hooks deleted': (lambda: self.edit(lambda data: data.pop('hooks')),
                                  [('SessionStart', 'mine'), ('SessionStart', cloud)], []),
            'own runner added': (lambda: self.add('Stop', own, self.RUNNER + '--harness claude'), [], []),
            'V2 and foreign runners added': (lambda: self.add('Stop', self.V2, foreign), [],
                                             [('Stop', self.V2), ('Stop', foreign)]),
        }
        for name, (change, gone, added) in edits.items():
            with self.subTest(edit=name):
                self.fresh_same()
                hooks = json.loads(self.write({'SessionStart': [['mine', self.V2, cloud, foreign]]}))['hooks']
                self.cli()
                self.assertEqual(self.rows(), sorted([('SessionStart', 'mine'), ('SessionStart', cloud)]))
                change()
                if name == 'other state deleted':  # an update records the edit
                    self.cli()
                result = self.cli('--uninstall')
                self.assertEqual(self.rows(), sorted([row for row in start if row not in gone] + added))
                self.assertNotIn('unrestored_settings', result)
                if name == 'another key':
                    self.assertEqual(json.loads(self.shared.read_bytes())['hooks'], hooks)

    def fresh_same(self):
        """A clean vault and state on the same paths, so the commands of the test stay valid."""
        for folder in (self.vault, self.state):
            if folder.exists():
                shutil.rmtree(folder)
        self.count -= 1
        self.fresh()

    def test_off_leaves_what_the_user_put_into_the_shared_settings(self):
        # `off` takes out this install's own runner and nothing else, also over an edited file.
        foreign, own = self.runner(self.base / 'other-state', self.base / 'other vault'), self.runner(self.state)
        for added in ((), (own,)):
            with self.subTest(own=bool(added)):
                self.fresh_same()
                self.write({'Stop': [['mine', self.V2, foreign]]})
                self.cli()
                self.edit(lambda data: data['hooks'].pop('Stop'))
                self.add('Stop', 'mine', self.V2, foreign, *added)
                edited = json.dumps(json.loads(self.shared.read_bytes()), indent=7).encode()
                self.shared.write_bytes(edited)
                self.off()
                result = self.cli()
                self.assertEqual(self.rows(), sorted([('Stop', 'mine'), ('Stop', self.V2), ('Stop', foreign)]))
                self.assertIn(FILES[1], result['removed' if added else 'preserved_excluded'])
                if not added:
                    self.assertEqual(self.shared.read_bytes(), edited)

    def test_uninstall_from_off_reports_no_handler_as_unrestored(self):
        # A client switched off gets no V2 registration back, by design: nothing went missing.
        self.write({'Stop': [['mine', self.V2]]})
        self.cli()
        self.off()
        self.assertNotIn('unrestored_settings', self.cli('--uninstall'))
        self.assertEqual(self.rows(), [('Stop', 'mine')])

    def test_off_takes_a_retired_encoded_runner_out_of_the_local_file_again(self):
        # settings.local.json is the machine's own: a stale registration synced back in is not the user's.
        stale = encoded("& 'python3' '" + str(self.base / 'old vault/.claude/scripts/beyin_v3_hook.py') +
                        "' '--harness' 'claude'; exit $LASTEXITCODE")
        self.write({'Stop': [['mine', stale]]}, self.local)
        self.cli()
        self.assertNotIn(('Stop', stale), self.rows(self.local))
        self.add('Stop', stale, path=self.local)
        self.off()
        self.cli()
        self.assertEqual(self.rows(self.local), [('Stop', 'mine')])

    def test_the_recorded_command_goes_with_uninstall_in_either_form(self):
        # The record names both forms of the registration; the encoded one shows no runner path.
        self.write({'Stop': [['mine']]})
        self.cli()
        recorded = json.loads((self.state / 'v3-install.json').read_bytes())['commands']
        self.assertTrue([command for command in recorded if 'EncodedCommand' in command])
        self.add('Stop', *recorded)
        self.cli('--uninstall')
        self.assertEqual(self.rows(), [('Stop', 'mine')])

    def test_a_runner_the_state_moved_to_is_this_installs(self):
        # Added after install, so no original holds it: retired for good, and nothing to report.
        moved = self.base / 'moved'
        self.write({'Stop': [['mine']]})
        self.cli()
        self.add('Stop', self.runner(moved))
        self.cli()
        self.state.rename(moved)
        self.state = moved
        self.cli()
        self.assertEqual(self.rows(), [('Stop', 'mine')])
        self.assertNotIn('unrestored_settings', self.cli('--uninstall'))
        self.assertEqual(self.rows(), [('Stop', 'mine')])

    def test_a_command_that_wraps_the_own_runner_stays_and_is_named(self):
        # Taking it out would take the user's part with it. Its runner is gone, so the result says so.
        wrapped = ['log.sh; ' + self.runner(self.state), 'log.sh ' + self.runner(self.state),
                   self.runner(self.state) + ' && log.sh']
        self.write({'Stop': [['mine']]})
        self.cli()
        self.add('Stop', *wrapped)
        result = self.cli('--uninstall')
        self.assertEqual(self.rows(), sorted([('Stop', command) for command in ['mine', *wrapped]]))
        self.assertEqual(result['hook_registrations_left'], [{'file': FILES[1], 'events': ['Stop']}])

    def test_another_spelling_of_the_state_folder_is_this_installs(self):
        # By file identity, as the installer reads the vault: letter case and Unicode form differ
        # only on a volume that tells them apart.
        self.fresh('Müşteri')
        spelled = [self.base / name for name in ('MÜŞTERİ'.replace('İ', 'I'), unicodedata.normalize('NFD', 'Müşteri'))]
        self.write({'Stop': [['mine']]})
        self.cli()
        others = [path for path in spelled if not path.exists()]
        self.add('Stop', *map(self.runner, spelled))
        self.cli('--uninstall')
        self.assertEqual(self.rows(), sorted([('Stop', 'mine')] + [('Stop', self.runner(path)) for path in others]))

    def test_own_runner_through_links_goes_with_uninstall(self):
        self.write({'Stop': [['mine']]})
        self.cli()
        self.add('Stop', self.runner(self.state, self.link('alias', self.vault)), self.runner(self.link('states', self.state)))
        self.cli('--uninstall')
        self.assertEqual(self.rows(), [('Stop', 'mine')])

    def test_an_edited_event_of_the_local_hook_files_gets_its_retired_handler_back(self):
        # The merge by whole events refused the uninstall when the user had touched the same event.
        for name in (FILES[0], FILES[2]):
            path = self.vault / name
            self.write({'SessionStart': [['mine', self.V2]]}, path)
        agents = self.vault / '.agents/hooks.json'
        agents.parent.mkdir()
        legacy = {'avenox-beyin': {'Stop': [{'type': 'command', 'command': 'old'}]}, 'mine': {'Stop': []}}
        agents.write_bytes(json.dumps(legacy).encode())
        self.cli()
        for name in (FILES[0], FILES[2]):
            self.add('SessionStart', 'later', path=self.vault / name)
        self.edit(lambda data: data.update(later={'Stop': []}), agents)
        self.cli('--uninstall')
        self.assertEqual(json.loads(agents.read_bytes()), dict(legacy, later={'Stop': []}))
        for name in (FILES[0], FILES[2]):
            with self.subTest(file=name):
                self.assertEqual(self.rows(self.vault / name),
                                 sorted([('SessionStart', 'mine'), ('SessionStart', self.V2), ('SessionStart', 'later')]))

    def test_an_encoded_runner_of_another_state_the_user_deleted_stays_deleted(self):
        # The Windows form shows no path, so install never retires it here; missing means deleted.
        kept, deleted = (encoded("& 'python3' '" + str(self.vault / '.claude/scripts/beyin_v3_hook.py') + "' '--state' '" +
                                 str(self.base / name) + "'; exit $LASTEXITCODE") for name in ('cloud', 'cloud-2'))
        self.write({'Stop': [['mine', kept]], 'PreCompact': [[deleted]]})
        self.cli()
        self.assertEqual(len(self.rows()), 3)
        self.drop(deleted)
        self.cli()
        self.cli('--uninstall')
        self.assertEqual(self.rows(), sorted([('Stop', 'mine'), ('Stop', kept)]))

    def test_shared_settings_that_cannot_be_read_stay_and_the_original_is_kept(self):
        broken = b'<<<<<<< HEAD\n{}\n'
        for name, change, off in (('merge conflict', broken, False), ('odd shape', b'{"hooks": {"Stop": [null]}}', False),
                                  ('deleted', None, False), ('off', broken, True)):
            with self.subTest(name=name):
                self.fresh()
                written = self.write({'Stop': [['mine', self.V2]]})
                self.cli()
                if change is None:
                    self.shared.unlink()
                else:
                    self.shared.write_bytes(change)
                if off:
                    self.off()
                    self.cli()  # the unreadable file does not stop the install either
                result = self.cli('--uninstall')
                self.assertEqual(self.shared.read_bytes() if self.shared.exists() else None, change)
                kept = self.state / 'settings.json.before-beyin'
                if off or change is None:
                    self.assertFalse(kept.exists())
                else:
                    self.assertEqual(result['unrestored_settings'], str(kept))
                    self.assertEqual(kept.read_bytes(), written)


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
