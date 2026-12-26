"""Installing the global bridge: ownership, the user's own settings files, GEMINI.md, refused roots, command line."""
import contextlib
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import unicodedata
import unittest
from unittest.mock import patch

from v3_bridge_test import BRIDGE, CLI, ROOT, SCRIPTS, BridgeCase, bridge, hook, text_of
from v3_package_helpers import HANG_GUARD, ScratchDirectory, install, snapshot
import beyin_v3_kapi as kapi
import beyin_v3_writelog as writelog


def _supports_file_operation(operation):
    with ScratchDirectory() as directory:
        path = Path(directory) / 'settings.json'
        path.touch()
        try:
            operation(path)
        except (AttributeError, OSError, NotImplementedError):
            return False
        return True


HARDLINKS = unittest.skipUnless(_supports_file_operation(lambda path: os.link(path, path.with_suffix('.link'))),
                                'hardlinks unavailable')
POSIX_NAMES = unittest.skipIf(os.name == 'nt', 'Windows folder names cannot hold the < and > of the marker')


class InstallCase(BridgeCase):
    """Installs and removes the bridge of this vault for one client, in this process."""

    def install(self, harness='claude', roots=None, events=None, vault=None, state=None, **options):
        return bridge.install_bridge(vault or self.vault, state or self.state, harness, roots or [self.project], events,
                                     home=self.home, **options)

    def uninstall(self, harness='claude', **options):
        return bridge.uninstall_bridge(harness, home=self.home, **options)

    def owner(self, harness='claude', state=None):
        return bridge.bridge_owner(harness, state or self.state, home=self.home)

    def settings(self, harness='claude'):
        target = (bridge.global_opencode_settings_path(home=self.home) if harness == 'opencode'
                  else bridge.global_hook_path(harness, home=self.home))
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def gemini_md(self, text=None):
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        if text is not None:
            target.write_text(text, encoding='utf-8')
        return target

    def symlink(self, link, target):
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'symlinks unavailable: {exc}')


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


class BridgeCommandLineTest(InstallCase):
    def test_parser_returns_codes_to_embedders_and_preserves_real_cli_output(self):
        cases = [
            ([], 2),
            (['--harness', 'codex', '--unknown-option'], 2),
            (['--harness', 'invalid-client'], 2),
            (['--harness', 'codex', '--context-chars', 'not-an-int'], 2),
            (['--harness', 'codex', '--event', 'invalid-event'], 2),
            (['--harness', 'codex'], 2),  # --vault required inside runtime try
            (['--harness', 'codex', '--vault', str(self.vault), '--install'], 2),
            (['--harness', 'codex', '--print-config', '--install'], 2),
            (['--harness', 'codex', '--install', '--uninstall'], 2),
            (['--help'], 0),
        ]
        before = snapshot(self.root)
        for arguments, expected in cases:
            for already_read in (False, True):
                with self.subTest(arguments=arguments, already_read=already_read):
                    out, err = io.StringIO(), io.StringIO()
                    with io.TextIOWrapper(io.BytesIO(b'host input\n'), encoding='ascii') as stream:
                        stream.read(already_read)
                        position = stream.tell()
                        with patch.object(sys, 'argv', [str(BRIDGE)]), patch.object(sys, 'stdin', stream), \
                                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                                patch.object(bridge, 'install_bridge') as install_mock, \
                                patch.object(bridge, 'uninstall_bridge') as uninstall_mock, \
                                patch.object(hook, 'main') as hook_mock:
                            self.assertEqual(bridge.main(arguments), expected)
                        # The host's own input is left as it was.
                        self.assertEqual((stream.encoding, stream.tell()), ('ascii', position))
                        self.assertEqual(stream.read(), 'ost input\n' if already_read else 'host input\n')
                    for mocked in (install_mock, uninstall_mock, hook_mock):
                        mocked.assert_not_called()
                    self.assertIn('usage:', (err if expected else out).getvalue())
                    self.assertEqual((out if expected else err).getvalue(), '')
            if arguments in ([], ['--help'], ['--harness', 'codex', '--install', '--uninstall']):
                process = subprocess.run([sys.executable, str(BRIDGE), *arguments], env=self.env, capture_output=True,
                                         text=True, encoding='utf-8', timeout=HANG_GUARD)
                self.assertEqual((process.returncode, process.stdout, process.stderr),
                                 (expected, out.getvalue(), err.getvalue()))
        self.assertEqual(snapshot(self.root), before)
        with patch.object(sys, 'argv', [BRIDGE.name, '--help']), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bridge.main(), 0)

    def test_runtime_system_exit_is_not_swallowed_by_parser_boundary(self):
        with patch.object(sys, 'stdin', io.StringIO()), \
                patch.object(bridge, 'uninstall_bridge', side_effect=SystemExit(19)):
            with self.assertRaises(SystemExit) as caught:
                bridge.main(['--state', str(self.state), '--harness', 'codex', '--uninstall'])
        self.assertEqual(caught.exception.code, 19)

    def test_runtime_exception_keeps_existing_management_error_contract(self):
        err = io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO()), contextlib.redirect_stderr(err), \
                patch.object(bridge, 'uninstall_bridge', side_effect=ValueError('synthetic failure')):
            self.assertEqual(bridge.main(['--state', str(self.state), '--harness', 'codex', '--uninstall']), 1)
        self.assertIn('Bridge error: synthetic failure', err.getvalue())

    def run_bridge(self, *args, process=False, harness='claude', script=BRIDGE):
        """`bridge` without --state unless given; the project root is always there."""
        return self.script(script, *args, '--harness', harness, '--project-root', self.project, process=process)

    def test_cli_install_and_uninstall(self):
        done = self.run_bridge('--vault', self.vault, '--state', self.state, '--install', harness='antigravity',
                               process=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['status'], 'installed')
        unbound = self.run_bridge('--uninstall', harness='antigravity')
        self.assertNotEqual(unbound.returncode, 0)
        self.assertIn(b'Uninstall requires --state', unbound.stderr)
        done = self.run_bridge('--state', self.state, '--uninstall', harness='antigravity', process=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['status'], 'uninstalled')

    def test_state_from_the_runtime_pin_or_a_home_relative_path(self):
        tilde_vault = self.home / 'Tilde Brain'
        for folder in (self.state, tilde_vault, self.home / 'bridge-state'):
            folder.mkdir()
        printed = []
        for name, vault, state, encoding, args in (
                ('pin', self.vault, self.state, 'utf-8', ['--vault', self.vault]),
                ('pin with a BOM', self.vault, self.state, 'utf-8-sig', ['--vault', self.vault]),
                ('vault below ~', tilde_vault, self.state, 'utf-8', ['--vault', '~/Tilde Brain']),
                ('state below ~', self.vault, self.home / 'bridge-state', None,
                 ['--vault', self.vault, '--state', '~/bridge-state'])):
            with self.subTest(name):
                pin = vault / '.beyin-runtime.json'
                pin.unlink(missing_ok=True)
                if encoding:
                    pin.write_text(json.dumps({'state': str(state)}), encoding=encoding)
                shown = self.run_bridge(*args, '--print-config')
                self.assertEqual(shown.returncode, 0, shown.stderr)
                printed.append(json.loads(shown.stdout)['hooks'])
                self.install(vault=vault, state=state)
                self.assertEqual(printed[-1], read_json(self.settings())['hooks'])
                self.assertEqual(self.owner(state=state)['state'], 'mine')
                removed = self.run_bridge(*args, '--uninstall')
                self.assertEqual(removed.returncode, 0, removed.stderr)
                self.assertGreater(json.loads(removed.stdout)['removed_count'], 0)
                self.assertEqual(self.owner(state=state)['state'], 'absent')
        self.assertEqual(printed[0], printed[1])

    def test_direct_bridge_uses_installed_cli_state_for_foreign_pins(self):
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        settings, user_settings = self.settings(), {'env': {'USER_SETTING': 'keep'}}
        settings.write_text(json.dumps(user_settings), encoding='utf-8')
        direct = self.vault / '.claude/scripts/beyin_v3_bridge.py'

        def run(script, *args, **options):
            result = self.run_bridge(*args, script=script, **options)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        foreign_pins = ['/home/foreign/.local/state/beyin-v3/0123456789abcdef']
        if os.name != 'nt':
            foreign_pins.append(r'E:\Beyin-State')
        for foreign in foreign_pins:
            with self.subTest(pin=foreign):
                (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': foreign, 'schema': 1}),
                                                                encoding='utf-8')
                run(self.vault / 'beyin.py', 'bridge', '--install', process=foreign == foreign_pins[0])
                self.assertIn('SessionStart', self.installed_handlers('claude'))
                self.assertEqual(run(direct, '--vault', self.vault, '--print-config')['hooks'],
                                 read_json(settings)['hooks'])
                self.assertGreater(run(direct, '--vault', self.vault, '--uninstall')['removed_count'], 0)
                self.assertEqual(read_json(settings), user_settings)
        refused = self.script(self.vault / 'beyin.py', 'bridge', '--harness', 'claude', '--project-root', self.home,
                              '--print-config', process=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn(b'too broad', refused.stdout + refused.stderr)

    def test_print_config_works_for_a_person_and_beside_an_unfinished_update(self):
        # Of the runtime only the bridge is there yet.
        scripts = self.vault / '.claude/scripts'
        scripts.mkdir(parents=True)
        for source, target in ((ROOT / 'scripts/beyin_entry.py', self.vault / 'beyin.py'),
                               (CLI, scripts / 'beyin_v3_cli.py'), (BRIDGE, scripts / BRIDGE.name)):
            shutil.copy(source, target)
        (self.vault / '.beyin-version').write_text('3.9.1', encoding='utf-8')
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        for harness, human, key, event in (('claude', ['--human'], 'hooks', 'SessionStart'),
                                           ('antigravity', [], 'beyin-v3-bridge', 'PreInvocation')):
            with self.subTest(harness=harness):
                shown = self.run_bridge(*human, 'bridge', '--print-config', harness=harness,
                                        script=self.vault / 'beyin.py')
                self.assertEqual(shown.returncode, 0, shown.stderr)
                self.assertIn(event, json.loads(shown.stdout)[key])

    def test_cli_print_config_keeps_the_selected_events(self):
        for extra, expected in (([], {*bridge.EVENTS, 'PostToolUse'}),
                                (['--event', 'UserPromptSubmit'], {*bridge.EVENTS, 'PostToolUse', 'UserPromptSubmit'}),
                                (['--event', 'SessionStart'], {'SessionStart'}),
                                (['--event', 'Stop'], {'Stop', 'PostToolUse'})):
            with self.subTest(extra=extra):
                shown = self.run_bridge('--vault', self.vault, '--state', self.state, 'bridge', '--print-config',
                                        *extra, script=CLI)
                self.assertEqual(shown.returncode, 0, shown.stderr)
                self.assertEqual(set(json.loads(shown.stdout)['hooks']), expected)

    def test_standalone_bridge_serializes_and_reads_windows_hook_commands(self):
        script = self.root / 'standalone_bridge.py'
        shutil.copyfile(SCRIPTS / 'beyin_v3_bridge.py', script)
        program = """
import runpy
import sys
from types import SimpleNamespace

bridge = runpy.run_path(sys.argv[1])
serialize = bridge['shell_command']
serialize.__globals__['os'] = SimpleNamespace(name='nt', environ={})
paths = ["C:/Program Files/Python/python.exe", "C:/O'Brien ‘notlar’ ‚ek‛/beyin_v3_bridge.py"]
command = serialize(paths)
assert '-EncodedCommand ' in command
assert bridge['hook_arguments'](command) == paths
"""
        result = subprocess.run([sys.executable, '-I', '-c', program, str(script)],
                                capture_output=True, text=True, env=self.env, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_hook_arguments_read_the_guarded_command_as_its_bridge_argv(self):
        argv = [sys.executable, str(self.vault / ".claude/scripts/O'Brien ‘x’/beyin_v3_bridge.py"),
                '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude',
                '--project-root', str(self.project), '--event', 'Stop']
        self.assertEqual(bridge.hook_arguments(bridge.shell_command(argv)), argv)


class OwnershipTest(InstallCase):
    def test_multivault_bridge_ownership_and_replace(self):
        other = dict(vault=self.root / 'OtherVault', state=self.root / 'other_state')
        for folder in other.values():
            folder.mkdir()
        for harness in ('claude', 'opencode'):
            with self.subTest(harness=harness):
                self.install(harness)
                with self.assertRaisesRegex(ValueError, 'already owned by another vault'):
                    self.install(harness, **other)
                self.assertEqual(self.uninstall(harness, state=other['state'])['removed_count'], 0)
                self.assertEqual(self.owner(harness)['state'], 'mine')
                replaced = self.install(harness, replace=True, **other)
                self.assertEqual((replaced['status'], replaced['replaced_owner']), ('installed', str(self.state)))
                self.assertEqual(self.owner(harness, other['state'])['state'], 'mine')
                owner = self.owner(harness)
                self.assertEqual((owner['state'], owner['owner_state']), ('other', str(other['state'])))

    def test_copied_vault_with_the_same_state_pin_needs_replace(self):
        # #765 for a copy: same state, but the bridge calls the original vault, which is still installed.
        self.state.mkdir()
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        copy = self.root / 'Brain Space copy'
        shutil.copytree(self.vault, copy)

        def run(harness, *args, script=CLI, vault=copy):
            command = ['--state', self.state, 'bridge'] if script == CLI else []
            return self.script(script, '--vault', vault, *command, '--harness', harness, *args)

        for harness in ('claude', 'opencode'):
            with self.subTest(harness=harness):
                self.install(harness)
                target = self.settings(harness)
                before = target.read_bytes()
                taken = run(harness, '--install', '--project-root', self.project)
                self.assertNotEqual(taken.returncode, 0, taken.stdout)
                self.assertIn(b'--replace', taken.stderr)
                for script in (CLI, BRIDGE):
                    removal = run(harness, '--uninstall', script=script)
                    self.assertEqual(removal.returncode, 0, removal.stderr)
                    self.assertEqual(json.loads(removal.stdout)['removed_count'], 0)
                self.assertEqual(target.read_bytes(), before)
                owner = self.owner(harness)
                self.assertEqual((owner['state'], owner['vault']), ('mine', str(self.vault)))
                replaced = run(harness, '--install', '--replace', '--project-root', self.project)
                self.assertEqual(replaced.returncode, 0, replaced.stderr)
                self.assertEqual(self.owner(harness)['vault'], str(copy))
        # A moved vault (the old folder is no longer installed) keeps its own bridge without --replace.
        (copy / '.beyin-runtime.json').unlink()
        moved = run('claude', '--install', '--project-root', self.project, vault=self.vault)
        self.assertEqual(moved.returncode, 0, moved.stderr)
        self.assertEqual(self.owner()['vault'], str(self.vault))

    def test_owner_and_mutation_use_the_same_global_settings_snapshot(self):
        replacement, ownership = b'{"changed_externally":true}\n', bridge._bridge_owner
        plugin = bridge.global_opencode_plugin_path(home=self.home)
        for harness in ('claude', 'opencode'):
            target = self.settings(harness)

            def edit_after_snapshot(*args):
                result = ownership(*args)
                target.write_bytes(replacement)
                return result

            for change in (lambda: self.uninstall(harness, state=self.state),
                           lambda: self.install(harness, events=['SessionStart'])):
                with self.subTest(harness=harness):
                    if harness == 'opencode':
                        target.unlink(missing_ok=True)
                    self.install(harness, replace=True)
                    before = plugin.read_bytes() if harness == 'opencode' else None
                    with patch.object(bridge, '_bridge_owner', side_effect=edit_after_snapshot):
                        with self.assertRaisesRegex(OSError, 'changed before write'):
                            change()
                    self.assertEqual(target.read_bytes(), replacement)
                    if harness == 'opencode':
                        self.assertEqual(plugin.read_bytes(), before)

    def test_a_handler_with_a_second_or_unknown_owner_is_left_alone(self):
        target = self.settings('codex')

        def command(*args):
            return bridge.shell_command([sys.executable, str(BRIDGE), *map(str, args)])
        own = command('--vault', self.vault, '--state', self.state)
        for windows, kind in (('echo custom', 'unidentified'), (command(), 'unidentified'),
                              (command('--vault', self.root / 'peer', '--state', self.root / 'peer-state'), 'mixed')):
            with self.subTest(windows=windows):
                raw = json.dumps({'hooks': {'SessionStart': [{'hooks': [
                    {'type': 'command', 'command': own, 'commandWindows': windows}]}]}}).encode()
                target.write_bytes(raw)
                self.assertEqual(self.owner('codex')['state'], kind)
                for replace in (False, True):
                    with self.assertRaisesRegex(ValueError, kind):
                        self.install('codex', replace=replace)
                self.assertEqual(self.uninstall('codex', state=self.state)['removed_count'], 0)
                self.assertEqual(target.read_bytes(), raw)

    def test_hooks_of_a_removed_vault_exit_zero_and_quietly(self):
        scripts, elsewhere = self.vault / '.claude/scripts', self.root / 'elsewhere'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        elsewhere.mkdir()
        stop = {'session_id': 's1', 'cwd': str(elsewhere), 'hook_event_name': 'Stop'}
        commands = []
        for harness, payload in (('claude', dict(stop, stop_hook_active=False)), ('codex', stop),
                                 ('antigravity', {'conversationId': 'c1', 'hookEventName': 'Stop', 'fullyIdle': True,
                                                  'workspacePaths': [str(elsewhere)]})):
            self.answer(scripts / BRIDGE.name, '--vault', self.vault, '--state', self.state, '--harness', harness,
                        '--project-root', self.project, '--install')
            # The installed command is still read back as this state's bridge with its root.
            self.assertEqual(self.owner(harness)['state'], 'mine')
            if harness != 'antigravity':
                self.assertEqual(bridge.bridge_roots(harness, self.state, self.vault, home=self.home), [self.project])
            events = read_json(self.settings(harness))['beyin-v3-bridge' if harness == 'antigravity' else 'hooks']
            for event, groups in events.items():
                command = groups[0].get('hooks', groups)[0]['command']
                commands.append((harness, event, command, payload))
                # While the vault is installed the hook runs the bridge, which stays quiet outside its root.
                self.assertIsInstance(self.run_command(command, payload, cwd=elsewhere), dict)
        # The vault is uninstalled, rolled back, moved or deleted; the handlers stay in the client settings.
        shutil.rmtree(scripts)
        for harness, event, command, payload in commands:
            with self.subTest(harness=harness, event=event):
                result = subprocess.run(command, shell=True, input=json.dumps(payload).encode('utf-8'),
                                        capture_output=True, env=self.env, cwd=elsewhere, timeout=HANG_GUARD)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, b''), result.stderr)
                self.assertNotIn(str(self.vault).encode('utf-8'), result.stderr)


class GlobalSettingsTest(InstallCase):
    """The client's settings file belongs to the user: only the bridge's own entries change in it."""

    def test_prompt_hook_is_installed_only_when_asked_for(self):
        optional = [*bridge.EVENTS, 'UserPromptSubmit']
        self.assertEqual(bridge.selected_events('claude', ['UserPromptSubmit']), optional)
        for events, installed in ((None, bridge.EVENTS), (optional, optional), (None, bridge.EVENTS)):
            self.install(events=events)
            handlers = self.installed_handlers('claude')
            self.assertEqual(set(handlers), {*installed, 'PostToolUse'})
            for groups in handlers.values():  # a bridge from before the option still parses this command line
                self.assertNotIn('UserPromptSubmit', groups[0]['hooks'][0]['command'])
        for harness, events in (('codex', ['UserPromptSubmit']), ('claude', ['SessionStart', 'UserPromptSubmit'])):
            with self.subTest(harness=harness), self.assertRaises(ValueError):
                bridge.selected_events(harness, events)

    def test_reinstall_replaces_every_earlier_bridge_handler(self):
        target = self.settings()
        custom = {'matcher': 'Edit', 'hooks': [{'type': 'command', 'command': 'echo custom'}]}
        target.write_text(json.dumps({'hooks': {'PostToolUse': [custom]}}), encoding='utf-8')
        self.install()
        self.assertEqual(set(self.installed_handlers('claude')), {*bridge.EVENTS, 'PostToolUse'})
        self.install(events=['SessionStart'])
        hooks = read_json(target)['hooks']
        self.assertEqual(set(hooks), {'PostToolUse', 'SessionStart'})
        self.assertEqual(hooks['PostToolUse'], [custom])
        self.uninstall()
        self.assertEqual(read_json(target), {'hooks': {'PostToolUse': [custom]}})

    def test_global_json_updates_preserve_symlink_and_custom_hooks(self):
        target = self.settings()
        real = self.home / 'dotfiles' / 'settings.json'
        real.parent.mkdir()
        custom = {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'echo user'}]}
        original = {'hooks': {'PostToolUse': [custom]}}
        for link in (os.path.relpath(real, target.parent), str(real)):
            with self.subTest(link=link):
                real.write_text(json.dumps(original), encoding='utf-8')
                target.unlink(missing_ok=True)
                self.symlink(target, link)
                text = os.readlink(target)
                self.install()
                self.assertEqual(os.readlink(target), text)
                self.assertNotEqual(read_json(real), original)
                self.uninstall()
                self.assertEqual(os.readlink(target), text)
                self.assertEqual(read_json(real), original)

    def test_global_json_update_refuses_a_symlink_retargeted_after_read(self):
        target = self.settings()
        original, other = self.home / 'original.json', self.home / 'other.json'
        original.write_bytes(b'{"original": true}')
        other.write_bytes(b'{"other": true}')
        self.symlink(target, original)
        read_settings = bridge._read_global_settings

        def read_then_retarget(path):
            data = read_settings(path)
            target.unlink()
            target.symlink_to(other)
            return data

        with patch.object(bridge, '_read_global_settings', side_effect=read_then_retarget):
            with self.assertRaisesRegex(OSError, 'Global settings changed before write'):
                self.install()
        self.assertEqual(original.read_bytes(), b'{"original": true}')
        self.assertEqual(other.read_bytes(), b'{"other": true}')
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_uninstall_gives_the_users_own_bytes_back(self):
        mine = '{"type": "command", "command": "echo benim"}'
        texts = {
            'four spaces': '{\n    "z": 1,\n    "hooks": {"Stop": [{"hooks": [%s]}]},\n    "a": "\\u015fifre"\n}' % mine,
            'CRLF and BOM': '\ufeff{\r\n\t"n": 1e3,\r\n\t"hooks": {"Stop": []}\r\n}\r\n',
        }
        for harness in ('claude', 'codex', 'antigravity'):
            target = self.settings(harness)
            for label, text in texts.items():
                with self.subTest(harness=harness, text=label):
                    target.write_bytes(text.encode('utf-8'))
                    for _ in range(2):
                        self.install(harness)
                    self.assertNotEqual(target.read_bytes(), text.encode('utf-8'))
                    self.uninstall(harness)
                    self.assertEqual(target.read_bytes(), text.encode('utf-8'))
                    # An edit made since wins over the backup.
                    self.install(harness)
                    target.write_text(json.dumps(dict(read_json(target), n=True)), encoding='utf-8')
                    self.uninstall(harness)
                    self.assertIs(read_json(target)['n'], True)
            with self.subTest(harness=harness, text='no file before'):
                for path in target.parent.iterdir():
                    if path.is_file():
                        path.unlink()
                self.install(harness)
                self.uninstall(harness)
                self.assertFalse(target.exists())

    def test_uninstall_keeps_a_group_the_user_switched_off(self):
        target = self.settings('antigravity')
        target.write_text(json.dumps({'hooks': {'Stop': [{'type': 'command', 'command': 'echo benim'}]}}), encoding='utf-8')
        self.install('antigravity')
        data = read_json(target)
        data['hooks']['enabled'] = False
        target.write_text(json.dumps(data), encoding='utf-8')
        self.uninstall('antigravity')
        self.assertIs(read_json(target)['hooks']['enabled'], False)

    def test_uninstall_skips_a_backup_it_cannot_read(self):
        self.install()
        target = self.settings()
        target.with_name('settings.json.zz.bak').write_text('[' * 200000, encoding='utf-8')
        self.uninstall()
        self.assertFalse(target.exists())

    @HARDLINKS
    def test_global_json_updates_preserve_hardlinks(self):
        target = self.settings()
        alias = target.with_suffix('.link')
        original = {'keep': 'Şifre'}
        target.write_text(json.dumps(original), encoding='utf-8')
        os.link(target, alias)
        self.install()
        self.assertTrue(target.samefile(alias))
        self.assertIn('SessionStart', read_json(alias)['hooks'])
        self.uninstall()
        self.assertTrue(target.samefile(alias))
        self.assertEqual(read_json(alias), original)
        # A file the bridge made goes, and every other name of it is emptied.
        for path in (alias, target, *target.parent.glob('*.bak')):
            path.unlink()
        self.install()
        os.link(target, alias)
        self.uninstall()
        self.assertEqual(read_json(alias), {})

    def test_global_json_replacement_preserves_mode(self):
        target = self.settings()
        target.write_text('{}', encoding='utf-8')
        target.chmod(0o640)
        mode = stat.S_IMODE(target.stat().st_mode)
        self.install()
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)
        self.uninstall()
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)

    @unittest.skipUnless(_supports_file_operation(lambda path: os.chown(path, path.stat().st_uid, path.stat().st_gid)),
                         'chown unavailable')
    def test_global_json_replacement_attempts_to_preserve_owner_and_group(self):
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        original = target.stat()
        with patch.object(os, 'chown', wraps=os.chown) as chown:
            bridge._write_global_json(target, {'updated': True})
        self.assertEqual(chown.call_count, 1)
        self.assertEqual(chown.call_args.args[1:], (original.st_uid, original.st_gid))
        self.assertNotEqual(Path(chown.call_args.args[0]), target)
        self.assertEqual((target.stat().st_uid, target.stat().st_gid), (original.st_uid, original.st_gid))

    def test_global_json_replacement_tolerates_unavailable_chown(self):
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        for error in (AttributeError, PermissionError, OSError):
            with self.subTest(error=error), patch.object(os, 'chown', create=True, side_effect=error):
                bridge._write_global_json(target, {'updated': True})
                self.assertEqual(json.loads(target.read_text(encoding='utf-8')), {'updated': True})

    def test_failed_global_json_temp_write_preserves_original_and_cleans_up(self):
        target = self.home / 'settings.json'
        original = b'{"keep": true}\n'
        target.write_bytes(original)
        real_fdopen = os.fdopen

        @contextlib.contextmanager
        def failing_fdopen(*args, **kwargs):
            with real_fdopen(*args, **kwargs) as handle:
                write = handle.write

                def fail_after_partial_write(text):
                    write(text[:1])
                    raise OSError('injected temp write failure')

                with patch.object(handle, 'write', side_effect=fail_after_partial_write):
                    yield handle

        with patch('beyin_v3_sync.os.fdopen', side_effect=failing_fdopen):
            with self.assertRaisesRegex(OSError, 'injected temp write failure'):
                bridge._write_global_json(target, {'updated': True})
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(target.parent.iterdir()), [target])

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACL and xattr tools required')
    def test_global_json_replacement_preserves_acl_and_xattr(self):
        import pwd
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        user = pwd.getpwuid(os.getuid()).pw_name
        subprocess.run(['/bin/chmod', '+a', f'{user} allow read', str(target)], env=self.env, check=True)
        subprocess.run(['/usr/bin/xattr', '-w', 'user.beyin_probe', 'marker', str(target)],
                       env=self.env, check=True)

        bridge._write_global_json(target, {'updated': True})

        attr = subprocess.run(['/usr/bin/xattr', '-p', 'user.beyin_probe', str(target)],
                              env=self.env, capture_output=True, check=True)
        acl = subprocess.run(['/bin/ls', '-le', str(target)], env=self.env, capture_output=True, check=True)
        self.assertEqual(attr.stdout.strip(), b'marker')
        self.assertIn(b'allow read', acl.stdout)

    @unittest.skipUnless(_supports_file_operation(lambda path: os.setxattr(path, 'user.beyin_probe', b'marker')),
                         'extended attributes unavailable through os.setxattr')
    def test_global_json_replacement_preserves_posix_xattr(self):
        target = self.home / 'settings.json'
        target.write_text('{}', encoding='utf-8')
        os.setxattr(target, 'user.beyin_probe', b'marker')
        bridge._write_global_json(target, {'updated': True})
        self.assertEqual(os.getxattr(target, 'user.beyin_probe'), b'marker')

    @HARDLINKS
    def test_global_json_replacement_refuses_a_link_added_while_staging(self):
        target = self.home / 'settings.json'
        target.write_bytes(b'{}')
        alias = target.with_suffix('.link')
        fsync = os.fsync

        def fsync_then_link(fd):
            fsync(fd)
            os.link(target, alias)

        with patch('beyin_v3_sync.os.fsync', side_effect=fsync_then_link):
            with self.assertRaisesRegex(OSError, 'Global settings changed before write'):
                bridge._write_global_json(target, {'updated': True})
        self.assertTrue(target.samefile(alias))
        self.assertEqual(target.read_bytes(), b'{}')
        self.assertEqual(set(target.parent.iterdir()), {target, alias})

    @HARDLINKS
    def test_failed_hardlinked_global_json_update_restores_original(self):
        target = self.home / 'settings.json'
        original = b'{"keep": true}\n'
        target.write_bytes(original)
        alias = target.with_suffix('.link')
        os.link(target, alias)
        fsync = os.fsync
        attempts = []

        def fail_once(fd):
            attempts.append(fd)
            if len(attempts) == 1:
                raise OSError('injected fsync failure')
            fsync(fd)

        with patch.object(os, 'fsync', side_effect=fail_once):
            with self.assertRaisesRegex(OSError, 'injected fsync failure'):
                bridge._write_global_json(target, {'updated': True})
        self.assertEqual(len(attempts), 2)
        self.assertTrue(target.samefile(alias))
        self.assertEqual(alias.read_bytes(), original)
        self.assertEqual(set(target.parent.iterdir()), {target, alias})

    @unittest.skipUnless(os.name == 'nt' and _supports_file_operation(
        lambda path: Path(str(path) + ':beyin_probe').write_bytes(b'marker')), 'NTFS streams unavailable')
    def test_global_json_replacement_refuses_windows_named_streams(self):
        target = self.home / 'settings.json'
        target.write_bytes(b'{}')
        stream = Path(str(target) + ':beyin_probe')
        stream.write_bytes(b'marker')
        with self.assertRaisesRegex(OSError, 'alternate data streams'):
            bridge._write_global_json(target, {'updated': True})
        self.assertEqual(target.read_bytes(), b'{}')
        self.assertEqual(stream.read_bytes(), b'marker')
        self.assertEqual(list(target.parent.iterdir()), [target])

    def test_install_rejects_invalid_global_settings_without_replacing_them(self):
        for harness in ('claude', 'codex', 'antigravity'):
            target = self.settings(harness)
            for raw in (b'{invalid', b'[]', b'{"hooks": []}', b'{"hooks": {"SessionStart": {}}}'):
                if harness == 'antigravity' and b'hooks' in raw:
                    continue
                with self.subTest(harness=harness, raw=raw):
                    target.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        self.install(harness)
                    self.assertEqual(target.read_bytes(), raw)
                    self.assertFalse(target.with_name(target.name + '.bak').exists())

    def test_install_preserves_unknown_handlers_and_replaces_windows_only_bridge(self):
        target = self.settings('codex')
        foreign = {'matcher': 'custom', 'hooks': ['opaque-handler', {'type': 'future', 'command': None}]}
        command = bridge.shell_command([sys.executable, str(BRIDGE), '--vault', str(self.vault),
                                        '--state', str(self.state)])
        windows = {'hooks': [{'type': 'command', 'commandWindows': command}]}
        target.write_text(json.dumps({'hooks': {'SessionStart': [foreign, windows], 'Stop': []}}), encoding='utf-8')
        self.install('codex', events=['SessionStart'])
        self.assertTrue(target.with_name('hooks.json.bak').is_file())
        groups = read_json(target)['hooks']['SessionStart']
        self.assertEqual(groups[0], foreign)
        self.assertEqual(len(groups), 2)
        self.uninstall('codex')
        self.assertEqual(read_json(target), {'hooks': {'SessionStart': [foreign], 'Stop': []}})

    def test_uninstall_without_bridge_preserves_empty_hook_groups_byte_for_byte(self):
        target, raw = self.settings(), b'{ "hooks": {"SessionStart": [], "Stop": [{"hooks": []}]} }\n'
        target.write_bytes(raw)
        self.assertEqual(self.uninstall()['removed_count'], 0)
        self.assertEqual(target.read_bytes(), raw)

    def test_bridge_install_and_uninstall_opencode_global_plugin(self):
        target = bridge.global_opencode_plugin_path(home=self.home)
        settings = bridge.global_opencode_settings_path(home=self.home)
        self.assertEqual(target, self.home / '.config/opencode/plugins/beyin-v3-bridge.js')
        self.assertEqual(settings, self.home / '.config/opencode/beyin-v3-bridge.json')
        done = self.install('opencode')
        self.assertEqual((done['status'], done['hook_file']), ('installed', str(target)))
        text = target.read_text(encoding='utf-8')
        # The module is the same for every install; paths and roots live in the settings file.
        self.assertIn(bridge.OPENCODE_MARKER, text)
        self.assertEqual(text, bridge.opencode_plugin_content())
        self.assertNotIn(str(self.vault), text)
        data = read_json(settings)
        self.assertEqual((data['managed_by'], data['python']), ('beyin-v3-bridge', sys.executable))
        script, *args = data['command']
        self.assertEqual(Path(script).name, 'beyin_v3_bridge.py')
        for option, value in (('--vault', self.vault), ('--state', self.state), ('--harness', 'opencode'),
                              ('--project-root', self.project)):
            self.assertEqual(args[args.index(option) + 1], str(value))

        # The same install again: no backup. After an edit the plugin is backed up and written again.
        backup, settings_backup = target.with_name(target.name + '.bak'), settings.with_name(settings.name + '.bak')
        self.install('opencode')
        self.assertFalse(backup.exists() or settings_backup.exists())
        target.write_text(text + '\n// local edit\n', encoding='utf-8')
        self.install('opencode')
        self.assertTrue(backup.is_file())
        self.assertEqual(target.read_text(encoding='utf-8'), text)
        # Other roots change only the settings, with a backup of the previous ones.
        other = self.root / 'Projects' / 'Other'
        other.mkdir()
        self.install('opencode', [other])
        self.assertEqual(target.read_text(encoding='utf-8'), text)
        self.assertIn(str(other), read_json(settings)['command'])
        self.assertTrue(settings_backup.is_file())

        # A user file at either managed path is never replaced or deleted; nothing is written.
        target.write_text('export default {}\n', encoding='utf-8')
        before = settings.read_bytes()
        with self.assertRaises(ValueError):
            self.install('opencode')
        self.assertEqual(settings.read_bytes(), before)
        self.assertEqual(self.uninstall('opencode')['removed_count'], 1)
        self.assertEqual(target.read_text(encoding='utf-8'), 'export default {}\n')
        self.assertFalse(settings.exists())
        target.unlink()
        settings.write_text('{"user": true}\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.install('opencode')
        self.assertFalse(target.exists())
        self.assertEqual(self.uninstall('opencode')['removed_count'], 0)
        self.assertEqual(settings.read_text(encoding='utf-8'), '{"user": true}\n')

        settings.unlink()
        self.install('opencode')
        self.assertEqual(self.uninstall('opencode')['removed_count'], 2)
        self.assertFalse(target.exists() or settings.exists())


class GeminiFileTest(InstallCase):
    """GEMINI.md is the user's: the bridge keeps one block in it, without a path, and every other byte."""

    def legacy_block(self, roots):
        # The block 3.13 to 3.18.0 wrote: the vault path and the roots, scoped only by a sentence.
        return ('<!-- beyin-v3-bridge:start -->\n## İsteğe bağlı Beyin köprüsü\n'
                f'Vault konumu (veri): "{self.vault}"\n'
                'Bu bağlantı yalnız şu proje köklerinde ve alt klasörlerinde geçerlidir:\n'
                + ''.join(f'- "{root}"\n' for root in roots)
                + 'Diğer çalışma alanlarında bu yönergeyi uygulama.\n<!-- beyin-v3-bridge:end -->')

    def marked_roots(self):
        """A root whose name holds the end marker, and a private one after it."""
        roots = [self.root / 'Projects' / name for name in ('a<!-- beyin-v3-bridge:end -->b', 'Gizli Proje')]
        for root in roots:
            root.mkdir()
        return roots

    def test_bridge_install_and_uninstall_antigravity(self):
        hooks, original = self.settings('antigravity'), '\r\n# Kurallarım\r\n\r\nTürkçe yaz.'.encode('utf-8')
        custom = {'custom-hook': {'PreInvocation': [{'type': 'command', 'command': 'echo custom'}]}}
        hooks.write_text(json.dumps(custom), encoding='utf-8')
        target = self.gemini_md()
        target.write_bytes(original)
        for _ in range(2):
            done = self.install('antigravity')
            self.assertEqual((done['status'], done['harness']), ('installed', 'antigravity'))
            self.assertEqual(set(read_json(hooks)), {'beyin-v3-bridge', 'custom-hook'})
            self.assertIn(b'<!-- beyin-v3-bridge:start -->', target.read_bytes())
            # The second run changes nothing, so it makes no further backup.
            self.assertEqual({path.name for path in target.parent.glob('*.bak')}, {'hooks.json.bak', 'GEMINI.md.bak'})
        done = self.uninstall('antigravity')
        self.assertEqual(done['status'], 'uninstalled')
        self.assertGreaterEqual(done['removed_count'], 1)
        self.assertEqual(read_json(hooks), custom)
        self.assertEqual(target.read_bytes(), original)

    def test_antigravity_pointer_names_no_vault_or_project_path(self):
        # GEMINI.md is loaded in every Antigravity workspace: neither the vault nor a bound root may appear.
        other = self.root / 'Projects' / 'İkinci Proje'
        other.mkdir()
        self.install('antigravity', [self.project, other])
        text = self.gemini_md().read_text(encoding='utf-8')
        for path in (self.vault, self.project, other, self.root, self.home):
            self.assertNotIn(str(path), text)
            self.assertNotIn(path.name, text)
        self.assertNotIn('beyin.py', text)
        self.assertEqual(text, bridge.gemini_md_content() + '\n')

    @POSIX_NAMES
    def test_a_root_named_like_the_end_marker_leaves_no_root_behind(self):
        # The earlier writer kept such a name on its root line; matching the marker anywhere cut the
        # old block there and left the next (private) root in the file.
        block = self.legacy_block(self.marked_roots())
        for change, expected in ((self.install, '# Mine\n\n' + bridge.gemini_md_content() + '\n'),
                                 (self.uninstall, '# Mine\n')):
            with self.subTest(change.__name__):
                target = self.gemini_md('# Mine\n\n' + block + '\n')
                change('antigravity')
                self.assertEqual(target.read_text(encoding='utf-8'), expected)
                self.assertFalse(bridge.gemini_md_has_paths(home=self.home))

    def test_only_an_earlier_writers_vault_line_counts_as_a_path_block(self):
        edited = bridge.gemini_md_content().replace('köprüsü\n', 'köprüsü \n', 1)
        first = ('<!-- beyin-v3-bridge:start -->\n## İkinci Beyin & Global Hafıza Bağlantısı\n'
                 f'Vault konumu: `{self.vault}`\n<!-- beyin-v3-bridge:end -->')
        for text, expected in ((edited, False), (bridge.gemini_md_content(), False),
                               ('Vault konumu (veri): "x"\n', False), (first, True),
                               (self.legacy_block([self.project]), True)):
            with self.subTest(text=text[:70]):
                self.gemini_md('# Mine\n\n' + text + '\n')
                self.assertIs(bridge.gemini_md_has_paths(home=self.home), expected)

    def test_an_earlier_block_is_replaced_in_place_and_every_other_byte_kept(self):
        # Notepad saves UTF-8 with a BOM, so the old marker on line 1 must still count.
        target, current = self.gemini_md(), bridge.gemini_md_content()
        for bom in ('', '\ufeff'):
            for eol in ('\n', '\r\n'):
                for before in ('', '# Mine\nBefore.\n\n'):
                    with self.subTest(bom=bool(bom), eol=repr(eol), before=before):
                        def raw(text):
                            return (bom + text.replace('\n', eol)).encode('utf-8')
                        old = raw(before + self.legacy_block([self.project]) + '\n\n# Mine\nKeep.\n')
                        target.write_bytes(old)
                        self.assertTrue(bridge.gemini_md_has_paths(home=self.home))
                        self.assertEqual(bridge.antigravity_pointer(self.state, home=self.home)['status'], 'legacy_paths')
                        for _ in range(2):
                            self.install('antigravity')
                            self.assertEqual(target.read_bytes(), raw(before + current + '\n\n# Mine\nKeep.\n'))
                        self.assertIn(old, [path.read_bytes() for path in target.parent.glob('GEMINI.md*.bak')])
                        self.assertFalse(bridge.gemini_md_has_paths(home=self.home))
                        self.uninstall('antigravity', state=self.state)
                        self.assertEqual(target.read_bytes(), raw(before + '# Mine\nKeep.\n'))
                        target.write_bytes(raw('# Mine\nKeep.\n'))  # no block yet: appended, user bytes kept
                        self.install('antigravity')
                        self.assertEqual(target.read_bytes(), raw('# Mine\nKeep.\n\n' + current + '\n'))

    @POSIX_NAMES
    def test_an_old_install_run_twice_with_a_marker_root_is_left_for_manual_cleanup(self):
        # The earlier writer, run twice: its marker-anywhere match duplicated the block's tail, so a
        # private root sits above a second standalone end marker. Which lines are ours is unclear.
        target, block = self.gemini_md('# Mine\n'), self.legacy_block(self.marked_roots())
        old = r"(?:\r?\n)*<!-- beyin-v3-bridge:start -->.*?<!-- beyin-v3-bridge:end -->(?:\r?\n)*"
        for _ in range(2):  # update_gemini_md as 3.13 to 3.18.0 shipped it
            text = target.read_text(encoding='utf-8')
            text = (re.sub(old, lambda m: '\n\n' + block + '\n\n', text, flags=re.S).strip() + '\n'
                    if re.search(old, text, flags=re.S) else text.rstrip() + '\n\n' + block + '\n')
            target.write_text(text, encoding='utf-8')
        before = target.read_bytes()
        self.assertTrue(bridge.gemini_md_unclear(home=self.home))
        self.assertEqual(bridge.antigravity_pointer(self.state, home=self.home)['status'], 'manual_cleanup')
        for change in (self.install, self.uninstall):
            self.assertEqual(change('antigravity')['gemini_md_manual_cleanup'], str(target))
            self.assertEqual(target.read_bytes(), before)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO required')
    def test_doctor_never_opens_a_special_file_but_follows_a_symlink_to_markdown(self):
        target, seen = self.gemini_md(), []
        os.mkfifo(target)
        reader = threading.Thread(target=lambda: seen.append(bridge.antigravity_pointer(self.state, home=self.home)),
                                  daemon=True)
        reader.start()
        reader.join(10)
        self.assertFalse(reader.is_alive(), 'doctor blocked on a FIFO')
        self.assertEqual(seen[0]['status'], 'manual_cleanup')
        target.unlink()
        real = self.root / 'GEMINI real.md'
        real.write_text(self.legacy_block([self.project]) + '\n', encoding='utf-8')
        target.symlink_to(real)
        self.assertEqual(bridge.antigravity_pointer(self.state, home=self.home)['status'], 'legacy_paths')

    def test_uninstall_removes_an_orphaned_pointer_but_not_another_vaults(self):
        hooks = self.settings('antigravity')
        for settings in ({'custom-hook': {}}, None):
            with self.subTest(settings=settings):
                if settings is None:
                    hooks.unlink(missing_ok=True)
                else:
                    hooks.write_text(json.dumps(settings), encoding='utf-8')
                target = self.gemini_md('# Mine\n\n' + self.legacy_block([self.project]) + '\n')
                self.uninstall('antigravity', state=self.state)
                self.assertEqual(target.read_text(encoding='utf-8'), '# Mine\n')
        self.install('antigravity', state=self.root / 'other state')
        before = target.read_bytes()
        self.assertEqual(self.uninstall('antigravity', state=self.state)['removed_count'], 0)
        self.assertEqual(target.read_bytes(), before)

    @unittest.skipIf(os.name == 'nt', 'RLIMIT_FSIZE is POSIX only; the staged write is shared with Windows')
    def test_a_failed_gemini_md_write_leaves_the_users_file_whole(self):
        import resource
        target = self.gemini_md('# My global Gemini rules\n\n'
                                + ''.join(f'- personal rule {i}: keep this\n' for i in range(4000)))
        original = target.read_bytes()
        limit = len(original) + 16  # the .bak copy fits, the file with the pointer block does not

        def limit_file_size():
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, resource.RLIM_INFINITY))

        result = subprocess.run([sys.executable, str(BRIDGE), '--vault', str(self.vault), '--state', str(self.state),
                                 '--harness', 'antigravity', '--project-root', str(self.project), '--install'],
                                capture_output=True, text=True, env=self.env, timeout=120, preexec_fn=limit_file_size)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        # Either the old text or the complete new one, never a cut-off file.
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(target.parent.glob('.beyin-*')), [])

    @unittest.skipIf(os.name == 'nt', 'POSIX modes and symlinks')
    def test_gemini_md_keeps_its_mode_symlink_and_hard_links(self):
        target, real, alias = self.gemini_md(), self.root / 'dotfiles/GEMINI.md', self.root / 'GEMINI-link.md'
        real.parent.mkdir()
        real.write_text('# Linked rules\n', encoding='utf-8')
        real.chmod(0o640)
        target.symlink_to(real)
        bridge.update_gemini_md(home=self.home)
        self.assertTrue(target.is_symlink())
        text = real.read_text(encoding='utf-8')
        self.assertTrue(text.startswith('# Linked rules\n'))
        self.assertIn('beyin-v3-bridge:start', text)
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o640)
        self.assertEqual(list(real.parent.iterdir()), [real])

        target.unlink()
        target.write_text('# Shared rules\n', encoding='utf-8')
        os.link(target, alias)
        bridge.update_gemini_md(home=self.home)
        self.assertTrue(target.samefile(alias))
        self.assertIn('beyin-v3-bridge:start', alias.read_text(encoding='utf-8'))
        bridge.remove_gemini_md(home=self.home)
        self.assertTrue(target.samefile(alias))
        self.assertEqual(alias.read_text(encoding='utf-8'), '# Shared rules\n')


class RootRefusalTest(InstallCase):
    """A root that holds the home folder or the vault would hand every folder below it to the bridge."""

    def setUp(self):
        super().setUp()
        self.home, self.vault = self.root / 'u' / 'home', self.root / 'v' / 'Brain Space'
        for folder in (self.home, self.vault):
            folder.mkdir(parents=True)

    def test_broad_roots_are_refused_with_their_reason(self):
        self.assertIsNone(bridge.refused_root(self.project, self.vault, home=self.home))
        for root, reason in ((self.home, 'home directory or one of its parents'),
                             (self.home.parent, 'home directory or one of its parents'),
                             (self.vault, 'contains the vault'), (self.vault.parent, 'contains the vault'),
                             (Path(self.root.anchor), 'filesystem root or mount point')):
            with self.subTest(root=root):
                self.assertEqual(bridge.refused_root(root, self.vault, home=self.home), reason)
                for roots in ([root], [self.project, root]):
                    with self.assertRaisesRegex(ValueError, 'too broad'):
                        self.install(roots=roots)
        self.assertEqual(list(self.settings().parent.iterdir()), [])
        with patch.object(bridge.os.path, 'ismount', return_value=True):
            self.assertEqual(bridge.refused_root(self.project, self.vault, home=self.home),
                             'filesystem root or mount point')

    def test_spelling_variant_of_vault_parent_is_refused(self):
        if not (self.root / 'V').exists():
            self.skipTest('case-sensitive filesystem')
        self.assertEqual(bridge.refused_root(self.root / 'V', self.vault, home=self.home), 'contains the vault')
        self.assertEqual(bridge.refused_root(self.root / 'U', self.vault, home=self.home),
                         'home directory or one of its parents')


def ident(path):
    return hashlib.sha256(str(path).encode()).hexdigest()[:24]


class RepoSubfolderTest(BridgeCase):
    """A subfolder of one verified git --project-root is that project (#1191); other folders keep their own identity."""

    def setUp(self):
        super().setUp()
        self.repo = self.root / 'work' / 'repo'
        self.inner = self.repo / 'vendor' / 'inner'
        self.plain = self.root / 'work' / 'plain'
        for folder in (self.repo / '.git', self.repo / 'src', self.inner / '.git', self.plain / 'sub'):
            folder.mkdir(parents=True)

    def keys(self, cwd, roots):
        """(project id, session) of the event a Stop in this folder queues."""
        queue = self.state / 'hook-queue'
        before = set(queue.glob('*.json'))
        self.invoke(dict(self.payload, hook_event_name='Stop', event_id=f'{len(before)} {cwd}', cwd=str(cwd)),
                    harness='claude', roots=roots, cwd=self.root)
        added, = set(queue.glob('*.json')) - before
        event = json.loads(added.read_text(encoding='utf-8'))
        return event['project_id'], event['session']

    def start_context(self, cwd, roots):
        return text_of(self.invoke(dict(self.payload, cwd=str(cwd)), harness='claude', roots=roots, cwd=self.root))

    def test_a_folder_belongs_to_its_nearest_repository_or_to_itself(self):
        self.assertEqual(self.keys(self.repo / 'src', [self.repo]), self.keys(self.repo, [self.repo]))
        deep = self.repo / 'lib' / 'deep'
        for folder in (deep, self.repo / 'lib' / '.git'):
            folder.mkdir(parents=True)
        for cwd, roots, owner in ((self.repo, [self.repo], self.repo),
                                  (self.plain / 'sub', [self.plain], self.plain / 'sub'),  # no repository
                                  (self.inner, [self.repo], self.inner),  # a repository inside another
                                  (self.repo / 'src', [self.root / 'work'], self.repo / 'src'),  # root of repositories
                                  (deep, [self.repo, self.repo / 'lib'], self.repo / 'lib')):  # the longest root wins
            with self.subTest(cwd=cwd.name, roots=roots):
                self.assertEqual(self.keys(cwd, roots)[0], ident(owner))

    def test_cli_write_scope_follows_the_installed_bridge_root(self):
        bridge.install_bridge(self.vault, self.state, 'claude', [self.repo], home=self.home)
        with patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)}):
            os.environ.pop('CLAUDE_CONFIG_DIR', None)
            from_sub, from_root, inner, elsewhere = (
                writelog.session_key('raw', self.vault, folder, state=self.state, harness='claude')
                for folder in (self.repo / 'src', self.repo, self.inner, self.plain))
        self.assertEqual(from_sub, from_root)
        self.assertEqual(from_root, hashlib.sha256(json.dumps([str(self.repo), 'raw']).encode()).hexdigest()[:24])
        self.assertNotEqual(inner, from_root)
        self.assertNotEqual(elsewhere, from_root)

    def test_a_root_typed_in_another_spelling_serves_the_same_folder(self):
        # The client reports the folder as the disk spells it, the installed command keeps the typed root.
        turkish = [unicodedata.normalize(form, 'Çalışmalarım') for form in ('NFD', 'NFC')]
        tried = 0
        for name, typed_name in (('Projeler', 'projeler'), turkish):
            disk, typed = self.root / name, self.root / typed_name
            (disk / 'app' / 'src').mkdir(parents=True)
            (disk / 'app' / '.git').mkdir()
            if not bridge._same_directory(disk, typed):
                continue  # this volume keeps the two spellings apart
            tried += 1
            with self.subTest(disk=ascii(name), typed=ascii(typed_name)):
                self.assertTrue(bridge.eligible(disk, self.vault, [typed]))
                self.assertEqual(self.keys(disk / 'app', [typed]), self.keys(disk / 'app', [disk]))
                # One repo keeps one identity, whichever of its folders the session stands in.
                self.assertEqual(bridge.repo_root(disk / 'app' / 'src', [typed / 'app']), disk / 'app')
                self.assertEqual(self.keys(disk / 'app' / 'src', [typed / 'app'])[0], ident(disk / 'app'))
                self.assertIsNone(bridge.repo_root(disk / 'app' / 'src', [typed]))
                self.assertFalse(bridge.eligible(self.plain, self.vault, [typed]))
        if not tried:
            self.skipTest('this volume tells letter case and Unicode forms apart')

    @unittest.skipIf(os.name == 'nt', 'Windows paths compare without letter case already')
    def test_the_home_folder_in_another_spelling_is_not_served(self):
        # An install from before the home folder was refused may hold it in a spelling that matched nothing.
        home, typed = self.root / 'Ev', self.root / 'ev'
        (home / 'gizli').mkdir(parents=True)
        real = kapi.fs_id
        with patch.object(kapi, 'fs_id', lambda path: real(home if Path(path) == typed else path)):
            self.assertTrue(bridge.eligible(home / 'gizli', self.vault, [typed]))
            for where in (home, home / 'alt'):  # the root is the home folder, or holds it
                with patch.object(bridge.Path, 'home', return_value=where):
                    self.assertFalse(bridge.eligible(home / 'gizli', self.vault, [typed]))

    def test_a_volume_without_file_identity_never_widens_a_root(self):
        # Two folders whose names differ are not even compared, whatever numbers the volume reports.
        with patch.object(kapi, 'fs_id', return_value=[1, 1]):
            self.assertFalse(bridge.eligible(self.plain, self.vault, [self.repo]))
            self.assertIsNone(bridge.repo_root(self.plain / 'sub', [self.repo]))

    @unittest.skipIf(os.name == 'nt', 'Windows paths compare without letter case already')
    def test_two_folders_that_read_alike_are_one_root_only_by_a_usable_identity(self):
        # Simulated on every volume: what the typed root names, and the file number it reports.
        turkish = [unicodedata.normalize(form, 'Çizgi') for form in ('NFD', 'NFC')]
        real_stat = os.stat
        for name, typed_name in (('Proje', 'proje'), turkish):
            disk, typed = self.root / name, self.root / typed_name
            (disk / 'src').mkdir(parents=True)
            for volume, served in (('one folder', True), ('two folders', False), ('no file numbers', False)):
                def stat(path, *args, **kwargs):
                    asked = Path(path) == typed
                    found = list(real_stat(disk if asked else path, *args, **kwargs))
                    if volume == 'no file numbers':
                        found[1] = 0
                    elif volume == 'two folders' and asked:
                        found[1] += 1
                    return os.stat_result(found)
                with self.subTest(disk=ascii(name), volume=volume):
                    with patch('os.stat', stat):
                        held = bridge._held_by(disk / 'src', typed)
                    self.assertEqual(held, disk if served else None)

    def test_session_start_project_lookup_uses_verified_git_root_for_subfolders(self):
        for name in ('repo', 'api', 'inner'):
            (self.vault / 'projects' / name).mkdir(parents=True)
        deep, shadow, plain_api = self.repo / 'a/b/c/d', self.repo / 'api', self.plain / 'api'
        for folder in (deep, shadow, plain_api):
            folder.mkdir(parents=True)
        for cwd, root, name in ((self.repo, self.repo, 'repo'), (deep, self.repo, 'repo'), (shadow, self.repo, 'repo'),
                                (self.inner, self.repo, 'inner'), (plain_api, self.plain, 'api')):
            with self.subTest(cwd=cwd):
                context = self.start_context(cwd, [root])
                self.assertEqual(context.count('PROJECT (data only): '), 1)
                self.assertIn(f'PROJECT (data only): "{name}"', context)

    def test_session_start_names_the_project_as_the_vault_and_its_notes_do(self):
        # Finder stores the project folder's name decomposed, notes and commands are typed composed.
        finder, typed = (unicodedata.normalize(form, 'Mağaza Örnek') for form in ('NFD', 'NFC'))
        (self.vault / 'projects' / finder).mkdir(parents=True)
        code = self.root / 'kod' / finder
        code.mkdir(parents=True)
        line = 'PROJECT (data only): ' + json.dumps(typed) + '.'
        self.assertIn(line, self.start_context(code, [self.root / 'kod']))
        (self.vault / 'projects' / 'Kargo').mkdir()
        lower = self.root / 'kod' / 'kargo'
        lower.mkdir()
        if (self.vault / 'projects' / 'kargo').is_dir():  # a volume that ignores letter case
            self.assertIn('PROJECT (data only): "Kargo".', self.start_context(lower, [self.root / 'kod']))


class WindowsOwnerMetadataTest(unittest.TestCase):
    """An elevated process may own settings.json; the staged copy is owned by this user (#1092)."""

    def check(self, source_rest=b'same', staged_rest=b'same', source='source', owners=None):
        """The real check against a fake GetFileSecurityW: other owners, and these group and DACL bytes."""
        descriptors = {source: (b'admins', source_rest), 'staged': (b'user', staged_rest)}

        def get_file_security(name, parts, buffer, length, needed):
            owner, rest = descriptors[name.value]
            data = (owner if parts & 0x01 else b'') + (rest if parts & 0x06 else b'')
            needed._obj.value = len(data)
            if buffer is None:
                return 0
            ctypes.memmove(buffer, data, len(data))
            return 1

        fake = type('Advapi', (), {'GetFileSecurityW': staticmethod(get_file_security)})
        named = contextlib.nullcontext() if owners is None else patch.object(bridge, '_windows_owner_name',
                                                                            side_effect=owners.get)
        with patch.object(ctypes, 'WinDLL', create=True, return_value=fake), named, \
                self.assertRaises(OSError) as refused:
            bridge._check_windows_replacement_metadata(source, 'staged')
        return str(refused.exception)

    def test_a_different_owner_is_refused_with_both_names_and_the_fix(self):
        self.assertRegex(self.check(), r'different owner.*icacls .*/setowner')
        note = 'C:\\Vault\\Last-Session.md'
        message = self.check(source=note, owners={note: 'BUILTIN\\Administrators', 'staged': 'PC\\alice'})
        self.assertIn('BUILTIN\\Administrators', message)
        self.assertIn(f'icacls "{note}" /setowner "PC\\alice"', message)
        # An owner without a name is written as its SID.
        message = self.check(owners={'source': 'S-1-5-21-1-2-3-1001', 'staged': 'S-1-5-21-1-2-3-1002'})
        self.assertIn('/setowner "*S-1-5-21-1-2-3-1002"', message)
        for owners in ({}, {'source': 'BUILTIN\\Administrators'}):
            with self.subTest(owners=owners):
                message = self.check(owners=owners)
                self.assertIn('icacls "source" /setowner "<user>"', message)
                self.assertNotIn('None', message)

    def test_dacl_or_group_difference_keeps_the_access_metadata_refusal(self):
        self.assertIn('different access metadata', self.check(b'a', b'b'))

    def test_combined_descriptor_is_the_authoritative_replacement_gate(self):
        # Partial reads are for labelling a refusal, not authorizing replacement.
        def descriptor(path, parts):
            if parts in (0x07, 0x05):
                return path.encode()
            return b'equal-for-diagnostic-read'

        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(ctypes, 'WinDLL', create=True,
                           side_effect=AssertionError('stream inspection must not follow a descriptor refusal'))):
            with self.assertRaisesRegex(OSError, 'different access metadata'):
                bridge._check_windows_replacement_metadata('source', 'staged')

    def test_group_only_difference_is_refused_with_the_fix_named(self):
        # #1174: only the primary group differs (owner+DACL equal); still refused, now explained.
        def descriptor(path, parts):
            if parts == 0x07:
                return path.encode()
            return b'same'

        with patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor):
            with self.assertRaisesRegex(OSError, r'different primary group.*SetGroup'):
                bridge._check_windows_replacement_metadata('source', 'staged')

    def test_copy_windows_security_metadata_attempts_owner_copy_and_tolerates_refusal(self):
        calls = []

        def set_file_security(path, parts, descriptor):
            calls.append((path, parts, descriptor))
            # Refuse owner assignment (0x01) as Windows does in a non-elevated session.
            return 0 if parts == 0x01 else 1

        def descriptor(path, parts):
            if parts == 0x06:
                return b'same-group-dacl'
            return b'admins-owner' if path == 'source' else b'user-owner'

        fake = type('Advapi', (), {'SetFileSecurityW': staticmethod(set_file_security)})
        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(ctypes, 'WinDLL', create=True, return_value=fake)):
            # Must not raise on owner refusal; _check_windows_replacement_metadata enforces the gate.
            bridge._copy_windows_security_metadata('source', 'staged')

        self.assertEqual(calls, [('staged', 0x01, b'admins-owner')])

    def test_copy_windows_security_metadata_skips_write_when_all_match(self):
        with (patch.object(bridge, '_windows_security_descriptor', return_value=b'same'),
              patch.object(ctypes, 'WinDLL', create=True,
                           side_effect=AssertionError('SetFileSecurityW must not run when metadata matches'))):
            bridge._copy_windows_security_metadata('source', 'staged')

    def test_a_refused_group_and_dacl_copy_is_raised_before_the_owner_is_tried(self):
        calls = []
        fake = type('Advapi', (), {'SetFileSecurityW': staticmethod(lambda *args: calls.append(args[1]) or 0)})
        with (patch.object(bridge, '_windows_security_descriptor', side_effect=lambda path, parts: path.encode()),
              patch.object(ctypes, 'WinDLL', create=True, return_value=fake),
              patch.object(ctypes, 'get_last_error', create=True, return_value=5),
              patch.object(ctypes, 'WinError', create=True, side_effect=lambda code: PermissionError(code, 'denied'))):
            with self.assertRaises(PermissionError):
                bridge._copy_windows_security_metadata('source', 'staged')
        self.assertEqual(calls, [0x06])

    def test_an_owner_copy_that_cannot_start_is_left_to_the_gate(self):
        def descriptor(path, parts):
            return b'same' if parts == 0x06 else path.encode()

        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(ctypes, 'WinDLL', create=True, side_effect=OSError('advapi32 unavailable'))):
            bridge._copy_windows_security_metadata('source', 'staged')

    def copy_then_check(self, *, owner_assignable, labels=(b'', b'')):
        """Copy, then run the real gate, against one stateful fake advapi32 and kernel32 (#1600)."""
        components = (0x01, 0x02, 0x04)  # owner, group, DACL
        state = {'source': {0x01: b'O:note', 0x02: b'G:note', 0x04: b'D:note'},
                 'staged': {0x01: b'O:session', 0x02: b'G:session', 0x04: b'D:session'}}

        def descriptor(path, parts):
            if parts == 0x10:
                entries = dict(zip(('source', 'staged'), labels))[str(path)]
                if isinstance(entries, OSError):
                    raise entries
                # Self-relative: a 20 byte header whose SACL offset leads to an 8 byte ACL header.
                acl = b'\x02\0' + (8 + len(entries)).to_bytes(2, 'little') + b'\x01\0\0\0' + entries
                return b'\x01\0' + b'\x10\x80' + bytes(8) + (20).to_bytes(4, 'little') + bytes(4) + acl
            return b'|'.join(state[str(path)][part] for part in components if parts & part)

        def set_file_security(path, parts, value):
            if parts & 0x01 and not owner_assignable:
                return 0  # ERROR_INVALID_OWNER: this token cannot assign the note's owner.
            self.assertEqual(value, descriptor('source', parts))
            state[path].update({part: state['source'][part] for part in components if parts & part})
            return 1

        no_streams = ctypes.c_void_p(-1).value
        fake = type('Win32', (), {'SetFileSecurityW': staticmethod(set_file_security),
                                  'FindFirstStreamW': staticmethod(lambda *args: no_streams)})
        with (patch.object(bridge, '_windows_security_descriptor', side_effect=descriptor),
              patch.object(bridge, '_windows_owner_name', return_value=None),
              patch.object(ctypes, 'WinDLL', create=True, return_value=fake),
              patch.object(ctypes, 'get_last_error', create=True, return_value=38)):  # ERROR_HANDLE_EOF
            bridge._copy_windows_security_metadata('source', 'staged')
            bridge._check_windows_replacement_metadata('source', 'staged')
        return state

    def test_a_refused_owner_copy_still_fails_closed(self):
        # Another account or a deny-only group: Windows refuses the owner, the group and DACL are
        # still copied, and the gate refuses the replacement because only the owner differs.
        with self.assertRaisesRegex(OSError, 'different owner'):
            self.copy_then_check(owner_assignable=False)

    def test_an_integrity_label_the_replacement_would_drop_keeps_the_refusal(self):
        # The gate compares owner, group and DACL only; before the owner copy the owner refused this.
        unreadable = OSError('label not available')
        for labels in ((b'low label', b''), (b'', b'low label'), (b'low label', b'high label'), (unreadable, b'')):
            with self.subTest(labels=labels), self.assertRaisesRegex(OSError, 'different owner'):
                self.copy_then_check(owner_assignable=True, labels=labels)
        state = self.copy_then_check(owner_assignable=True, labels=(b'same label', b'same label'))
        self.assertEqual(state['staged'], state['source'])

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_windows_label_on_a_real_file(self):
        with ScratchDirectory() as tmp:
            plain, low = Path(tmp) / 'plain.md', Path(tmp) / 'low.md'
            plain.write_text('a', encoding='utf-8')
            low.write_text('b', encoding='utf-8')
            self.assertEqual(bridge._windows_label(plain), b'')
            done = subprocess.run(['icacls', str(low), '/setintegritylevel', 'Low'], capture_output=True, timeout=60)
            if done.returncode:
                self.skipTest('icacls could not set an integrity level here')
            self.assertNotEqual(bridge._windows_label(low), b'')

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_windows_owner_name_and_copy_on_real_files(self):
        with ScratchDirectory() as tmp:
            src = Path(tmp) / 'source.md'
            dst = Path(tmp) / 'staged.tmp'
            src.write_text('hello', encoding='utf-8')
            dst.write_text('world', encoding='utf-8')
            owner = bridge._windows_owner_name(src)
            self.assertTrue(owner)
            bridge._copy_windows_security_metadata(src, dst)
            bridge._check_windows_replacement_metadata(src, dst)


if __name__ == '__main__':
    unittest.main()
