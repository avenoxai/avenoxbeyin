#!/usr/bin/env python3
"""Hook registrations: what the installer writes, what doctor misses and what hook-reconcile repairs (#205)."""
import base64
import functools
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_hook_test import CLI, HookCase
from v3_in_process import beyin_here, install_here
from v3_package_helpers import HANG_GUARD, INSTALLER, ROOT, clean_environ, run_installer, run_python

CLAUDE = '.claude/settings.local.json'
CODEX = '.codex/hooks.json'
AGENTS = '.agents/hooks.json'
KIRO = '.kiro/hooks/beyin-v3.json'
RUNTIME = '.beyin-runtime.json'
ADAPTERS = ('.claude/hermes-plugin/__init__.py', '.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts')
LAUNCHER = ('Beyni Guncelle.cmd' if os.name == 'nt' else
            'Beyni Güncelle.command' if sys.platform == 'darwin' else 'Beyni Güncelle.sh')


def decoded_command(command):
    match = re.search(r'-EncodedCommand\s+([A-Za-z0-9+/=]+)', command, re.IGNORECASE)
    return base64.b64decode(match.group(1)).decode('utf-16le') if match else command


@functools.cache
def load(path):
    spec = importlib.util.spec_from_file_location('v3_hook_reconcile_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class InstalledCase(HookCase):
    def setUp(self):
        super().setUp()
        sys.path.append(str(ROOT / 'scripts'))  # after the runtime's own beyin_v3
        self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        self.installer = load(INSTALLER)

    def setup(self, *options, vault=None):
        """An installer run that must succeed; every run after the first one stays in this process."""
        result = install_here(vault or self.vault, self.state, self.env, *options, cwd=self.root, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def beyin(self, *arguments, vault=None):
        """The installed beyin.py, which finds the state through its pin."""
        result = beyin_here(vault or self.vault, self.env, *arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode('utf-8')

    def reconcile(self, *arguments):
        return json.loads(self.beyin(*arguments, 'hook-reconcile'))

    def hook_paths(self):
        return json.loads(self.beyin('doctor'))['hook_paths']

    def reconcile_main(self):
        with clean_environ(**self.env):
            return load(CLI).main([*self.place(), 'hook-reconcile'], return_result=True)

    def read(self, name=CLAUDE):
        return json.loads((self.vault / name).read_text(encoding='utf-8'))

    def save(self, data, name=CLAUDE):
        (self.vault / name).parent.mkdir(exist_ok=True)
        (self.vault / name).write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')

    def recorded(self, name):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))['files'][name]

    def assertRecordFollows(self, *names):
        for name in names:
            self.assertEqual(self.recorded(name)['installed_hash'],
                             hashlib.sha256((self.vault / name).read_bytes()).hexdigest(), name)

    def move_vault(self):
        moved = self.root / 'Moved Vault'
        shutil.move(str(self.vault), str(moved))
        self.vault = moved

    def copied_state(self):
        other = self.root / 'copied state'
        shutil.copytree(self.state, other)
        return str(other.resolve())

    def pin(self, state):
        self.save(dict(self.read(RUNTIME), state=state), RUNTIME)
        return (self.vault / RUNTIME).read_bytes()

    def stale_commands(self):
        """The POSIX and the encoded Windows command of a vault under another account."""
        old = self.root / 'other account/Old Vault'
        return self.installer.commands([
            str(old / 'python.exe'), str(old / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(old),
            '--state', str(self.root / 'other account/state'), '--harness', 'claude'])

    def stale_command(self):
        return self.stale_commands()[os.name == 'nt']

    def seen(self, harness):
        """A processed event of this client, as the worker leaves it."""
        (self.state / 'hook-done').mkdir(parents=True, exist_ok=True)
        (self.state / 'hook-done' / (harness + '.json')).write_text(
            json.dumps({'harness': harness, 'event': 'SessionStart'}), encoding='utf-8')

    def start_commands(self):
        return [hook['command'] for group in self.read()['hooks']['SessionStart'] for hook in group['hooks']]

    def hook_states(self, vault=None):
        """The state each hook file names: `command` and `commandWindows`, `--state X` and `--state=X`."""
        from beyin_v3_bridge import hook_arguments
        found = {}

        def walk(name, value):
            for key, item in value.items() if isinstance(value, dict) else enumerate(value):
                if key in ('command', 'commandWindows') and isinstance(item, str):
                    arguments = hook_arguments(item)
                    names = {a.replace('\\', '/').rpartition('/')[2] for a in arguments}
                    if names & {'beyin_v3_hook.py', 'beyin_v3_kiro.py'}:
                        states = [arguments[i + 1] for i, a in enumerate(arguments[:-1]) if a == '--state']
                        states += [a[len('--state='):] for a in arguments if a.startswith('--state=')]
                        found.setdefault(name, set()).add(str(Path(states[-1]).resolve()) if states else None)
                elif isinstance(item, (dict, list)):
                    walk(name, item)
        for name in (CLAUDE, CODEX, AGENTS, KIRO):
            path = (vault or self.vault) / name
            if path.is_file():
                walk(name, json.loads(path.read_text(encoding='utf-8-sig')))
        return found


class HookInstallTest(InstalledCase):
    def test_install_matches_direct_editor_tools_without_matching_shell_commands(self):
        self.setup()
        for name in (CLAUDE, CODEX):
            owned, = [group for group in self.read(name)['hooks']['PostToolUse']
                      if any('beyin_v3_hook.py' in decoded_command(h['command']) for h in group.get('hooks', []))]
            matcher = re.compile('^(?:' + owned['matcher'] + ')$')
            for tool in ('Edit', 'Write', 'apply_patch', 'MultiEdit', 'NotebookEdit'):
                self.assertIsNotNone(matcher.fullmatch(tool))
            for tool in ('Bash', 'exec_command', 'Read'):
                self.assertIsNone(matcher.fullmatch(tool))

    def test_install_antigravity_events_follow_its_hook_contract(self):
        # Antigravity CLI 1.5.18 hooks.json: SessionStart/PreInvocation/Stop are flat handler lists,
        # PostToolUse groups handlers under a tool-name regex (#903, #905).
        self.setup()
        managed = self.read(AGENTS)['beyin-v3']
        self.assertEqual(list(managed), ['SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'])
        for event in ('SessionStart', 'PreInvocation', 'Stop'):
            handler, = managed[event]
            self.assertIn('command', handler)
            self.assertNotIn('matcher', handler)
        group, = managed['PostToolUse']
        self.assertEqual(set(group), {'matcher', 'hooks'})
        self.assertEqual(group['matcher'], self.hook.ANTIGRAVITY_EDIT_MATCHER)
        import beyin_v3_bridge
        self.assertEqual(beyin_v3_bridge.ANTIGRAVITY_EDIT_MATCHER, group['matcher'])
        matcher = re.compile(group['matcher'])
        self.assertLessEqual({'write_to_file', 'replace_file_content', 'multi_replace_file_content'},
                             set(self.hook.ANTIGRAVITY_WRITE_TOOLS))  # the IDE agent's file tools
        for tool in self.hook.ANTIGRAVITY_WRITE_TOOLS:
            self.assertIsNotNone(matcher.search(tool))
        for tool in ('read_file', 'view_file', 'list_dir', 'grep_search', 'run_command', 'multi_edit_file_preview',
                     'write_file2', 'replace_file_content_preview'):
            self.assertIsNone(matcher.search(tool))
        self.assertIn('--event PostToolUse', re.sub('[\'"]', '', decoded_command(group['hooks'][0]['command'])))

    def test_install_repeat_preserves_unrelated_configuration_and_uninstall_restores_the_files(self):
        self.vault = self.root / r'Vault\hooks'  # literal backslashes in the paths of the instructions
        self.vault.mkdir(parents=True)
        other = {'matcher': 'synthetic-other', 'hooks': [{'type': 'command', 'command': 'synthetic-unrelated'}]}
        self.save({'hooks': {'SessionStart': [other]}, 'permissions': {'allow': ['Read']}})
        self.save({'hooks': {}, 'trust': {'synthetic-trust': 'unchanged'}}, CODEX)
        self.save({'synthetic-other-agent': {'PreInvocation': []}}, AGENTS)
        texts = {'AGENTS.md': b'# Synthetic instructions\nKeep this user content.\n',
                 'CLAUDE.md': b'# Claude original\n'}
        for name, data in texts.items():
            (self.vault / name).write_bytes(data)
        self.setup()
        names = [CLAUDE, CODEX, AGENTS, *texts]
        first = [(self.vault / name).read_bytes() for name in names]
        self.setup()
        self.assertEqual([(self.vault / name).read_bytes() for name in names], first)
        claude = self.read()
        self.assertEqual(claude['permissions'], {'allow': ['Read']})
        self.assertIn(other, claude['hooks']['SessionStart'])
        self.assertEqual(self.read(CODEX)['trust'], {'synthetic-trust': 'unchanged'})
        self.assertIn('synthetic-other-agent', self.read(AGENTS))
        self.assertEqual(self.hook_states()[AGENTS], {str(self.state.resolve())})
        self.assertIn(b'Keep this user content.', (self.vault / 'AGENTS.md').read_bytes())
        result = run_installer(self.vault, self.state, self.env, '--uninstall', cwd=self.root, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, data in texts.items():
            self.assertEqual((self.vault / name).read_bytes(), data)

    def test_install_replaces_synced_encoded_hooks_from_another_install(self):
        # #204: hook files synced from another account carry its Windows EncodedCommand entries, whose
        # text never names beyin_v3_hook.py. They arrive before this machine's install or after it.
        encoded = {'hooks': [{'type': 'command', 'command': self.stale_commands()[1], 'timeout': 20}]}
        user = {'hooks': [{'type': 'command', 'command': 'echo user-owned'}]}
        self.save({'hooks': {'SessionStart': [encoded, user]}})
        for when in ('before', 'after'):
            with self.subTest(when):
                self.setup()
                commands = self.start_commands()
                self.assertNotIn(encoded['hooks'][0]['command'], commands)
                self.assertIn('echo user-owned', commands)
                self.assertEqual(len([c for c in commands if 'beyin_v3_hook.py' in decoded_command(c)]), 1)
                data = self.read()
                data['hooks']['SessionStart'].append(encoded)
                self.save(data)

    def test_installed_command_runs_with_spaces_and_unicode(self):
        self.setup()
        self.seed()
        config = json.loads((self.vault / '.codex/hooks.json').read_text())
        registered = [hook for matcher in config['hooks']['SessionStart'] for hook in matcher.get('hooks', [])]
        candidates = [hook for hook in registered if 'beyin_v3_hook.py' in
                      decoded_command(hook.get('command', '')) + ' '.join(hook.get('args', []))]
        self.assertEqual(len(candidates), 1)
        hook = candidates[0]
        command = [hook['command']] + hook['args'] if hook.get('args') else hook['command']
        payload = json.dumps(dict(self.payload, hook_event_name='SessionStart', prompt='Nebula calibration'))
        if os.name == 'nt':
            # System32\bash.exe is the WSL launcher; Claude Code uses Git for Windows' bash (#204).
            git_bash = [p for p in (r'C:\Program Files\Git\bin\bash.exe', r'C:\Program Files\Git\usr\bin\bash.exe')
                        if os.path.exists(p)]
            bash = git_bash[0] if git_bash else shutil.which('bash', path=os.environ.get('PATH'))
            self.assertIsNotNone(bash, 'Native Claude Code on Windows requires Git Bash')
            # The whole encoded command, not only its launcher, must survive Git Bash (#204), as a plain
            # and as a login shell. Without PATHEXT Windows PowerShell does not run python.exe as a
            # console program: the command returns exit 0 with no output and leaves a process behind
            # (measured on the runners). cmd.exe supplies PATHEXT when it is missing, Git Bash passes the
            # environment on as it is, so this cleared environment has to carry it like a real session does.
            bash_env = dict(self.env, PATHEXT=os.environ.get('PATHEXT') or '.COM;.EXE;.BAT;.CMD')
            # A login shell can run Git for Windows post-install scripts and print their output
            # before the hook JSON. Use a noisy synthetic profile to verify startup is isolated.
            (Path(bash_env['HOME']) / '.bash_profile').write_text('echo synthetic profile output\n', encoding='utf-8')
            for flag in ('-c', '-lc'):
                through_bash = subprocess.run([bash, '--noprofile', flag, str(command)], input=payload,
                                              text=True, encoding='utf-8',
                                              capture_output=True, cwd=self.vault, env=bash_env, timeout=HANG_GUARD)
                self.assertEqual(through_bash.returncode, 0, (flag, through_bash.stderr))
                self.assertIn('Synthetic Reviewer',
                              json.loads(through_bash.stdout)['hookSpecificOutput']['additionalContext'], flag)
            result = subprocess.run(command, shell=True, input=payload, text=True, encoding='utf-8',
                                    capture_output=True, cwd=self.vault, env=self.env, timeout=HANG_GUARD)
        else:
            result = subprocess.run(command, shell=isinstance(command, str), input=payload,
                                    text=True, encoding='utf-8', capture_output=True, cwd=self.vault, env=self.env,
                                    timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Synthetic Reviewer', json.loads(result.stdout)['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('pwsh', str(command).lower())
        if os.name == 'nt':
            launcher = str(command).lower().split(' -noprofile ')[0].strip(chr(34))
            self.assertTrue(launcher.endswith('/windowspowershell/v1.0/powershell.exe'))
            self.assertNotIn('\\', launcher)
            self.assertIn('beyin_v3_hook.py', decoded_command(command))
            self.assertEqual(hook['commandWindows'], command)
        else:
            self.assertNotIn('powershell', str(command).lower())

    @unittest.skipUnless(os.name == 'posix', 'uses POSIX shell command quoting')
    def test_installed_entry_old_python_reports_working_retry(self):
        import shlex
        self.setup()
        entry = self.vault / 'beyin.py'
        directory = self.root / 'interpreters with spaces'
        directory.mkdir()
        (directory / 'python3.11').symlink_to(sys.executable)
        env = dict(self.env, PATH=str(directory) + os.pathsep + self.env['PATH'])
        # Exercise the early branch on CI runners that lack a real Python 3.9.
        probe = ('import runpy,sys;sys.argv=sys.argv[1:];sys.version_info=(3,9,6);'
                 'runpy.run_path(sys.argv[0],run_name="__main__")')
        old = subprocess.run([sys.executable, '-c', probe, str(entry), 'doctor', '--json'],
                             capture_output=True, text=True, encoding='utf-8', env=env)
        self.assertNotEqual(old.returncode, 0)
        self.assertIn('Python 3.11+', old.stderr)
        retry = shlex.split(old.stderr.splitlines()[-1])
        self.assertEqual(retry, [str(directory / 'python3.11'), str(entry), 'doctor', '--json'])
        result = subprocess.run(retry, capture_output=True, text=True, encoding='utf-8', env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('lifecycle', json.loads(result.stdout))

    def test_installer_preserves_unicode_json_under_non_utf8_default(self):
        expected = 'Synthetic ölçüm 🔭 setting'
        (self.vault / CODEX).parent.mkdir()
        (self.vault / CODEX).write_text(json.dumps({'hooks': {}, 'unrelated': expected}, ensure_ascii=False),
                                        encoding='utf-8')
        original_read = Path.read_text

        def legacy_default(file, encoding=None, errors=None, **kwargs):
            return original_read(file, encoding=encoding or 'cp1252', errors=errors, **kwargs)
        with patch.object(Path, 'read_text', legacy_default):
            self.installer.install(self.vault, self.state)
        self.assertEqual(self.read(CODEX)['unrelated'], expected)

    def test_runtime_pin_of_the_default_layout_is_unchanged_across_moves(self):
        base = 'C:\\Users\\Alice\\AppData\\Local\\beyin-v3\\0123456789abcdef'
        msix = ('C:\\Users\\Alice\\AppData\\Local\\Packages\\PythonSoftwareFoundation.Python.3.11_qbz5n2kfra8p0'
                '\\LocalCache\\Local\\beyin-v3\\0123456789abcdef')
        for name, schema, state, unchanged in (
                ('moved', 1, 'C:\\Users\\Bob\\AppData\\Local\\beyin-v3\\fedcba9876543210', True),
                ('msix', 1, msix, True),
                ('custom', 1, 'D:\\CustomStateLocation', False), ('schema', 2, base, False)):
            with self.subTest(name):
                current, recorded = (json.dumps(data).encode() for data in (
                    {'schema': schema, 'state': state}, {'schema': 1, 'state': base}))
                found = self.installer.semantic_unchanged(RUNTIME, current, recorded, (), (), ())
                self.assertEqual(bool(found), unchanged)


class MissingHooksTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.setup()
        self.seen('claude')

    def test_doctor_names_the_hook_entries_a_seen_client_lost_and_reconcile_puts_them_back(self):
        from beyin_entry import human_result
        (self.vault / CODEX).unlink()  # nobody opened Codex here: no nagging about it
        self.assertEqual(self.hook_paths()['status'], 'ok')
        own = {'hooks': [{'type': 'command', 'command': 'echo benim'}]}
        for lost in (['Stop'], list(self.read()['hooks'])):
            with self.subTest(lost=lost):
                before = self.read()
                # As another tool or the user leaves the settings.
                data = {'hooks': {event: groups for event, groups in before['hooks'].items() if event not in lost},
                        'permissions': {'allow': ['Bash(ls:*)']}}
                data['hooks'].setdefault('Stop', []).append(own)
                self.save(data)
                report = self.cli('doctor')
                self.assertEqual(report['status'], 'needs_attention')
                self.assertEqual(report['hook_paths']['missing'], [{'file': CLAUDE, 'events': lost}])
                text = human_result(report, 'doctor', '3.4.0')
                self.assertIn('claude: olay görüldü (kanca kaydı eksik)', text)
                for wrong in ('Her şey yolunda', 'Oturum olayları normal', 'başka bir kuruluma'):
                    self.assertNotIn(wrong, text)
                line = next(line for line in text.splitlines() if CLAUDE in line)
                for part in (*lost, 'beyin.py hook-reconcile', '.beyin-parts.json', 'hooks/claude'):
                    self.assertIn(part, line)

                result = self.cli('hook-reconcile')
                row = next(row for row in result['files'] if row['file'] == CLAUDE)
                self.assertEqual((result['status'], row['added'], row['reconciled']), ('reconciled', lost, len(lost)))
                self.assertIn(', '.join(lost), human_result(result, 'hook-reconcile'))
                after = self.read()
                self.assertEqual(after['permissions'], data['permissions'])
                self.assertIn(own, after['hooks']['Stop'])
                for hooks in (after['hooks'], before['hooks']):
                    hooks['Stop'] = [group for group in hooks['Stop'] if group != own]
                self.assertEqual(after['hooks'], before['hooks'])
                self.assertNotIn('permissions', self.read(row['backup'])['hooks'])
                self.assertEqual(self.hook_paths()['status'], 'ok')
                self.assertEqual(self.reconcile()['status'], 'ok')
        self.setup()  # the entries are the recorded ones again, so an update does not stop

    def test_reconcile_writes_a_deleted_hook_file_again_with_beyins_entries_only(self):
        hooks = self.read()['hooks']
        (self.vault / CODEX).unlink()  # Codex never ran here: left alone
        (self.vault / CLAUDE).unlink()  # to reset the permissions
        self.assertEqual(self.hook_paths()['missing'], [{'file': CLAUDE, 'events': list(hooks)}])
        self.assertEqual([row['file'] for row in self.reconcile()['files']], [CLAUDE])
        self.assertEqual(self.read(), {'hooks': hooks})
        self.assertFalse((self.vault / CODEX).exists())
        self.assertEqual(self.hook_paths()['status'], 'ok')
        self.setup()

    def test_reconcile_follows_doctor_when_hooks_has_another_shape(self):
        full = self.read()['hooks']
        for hooks in (None, [], dict(full, Stop=None)):
            with self.subTest(hooks=hooks):
                self.save({'hooks': hooks})
                self.assertIn('missing', self.hook_paths())
                self.reconcile()
                self.assertEqual(self.read(), {'hooks': full})
                self.assertEqual(self.hook_paths()['status'], 'ok')
        # The user's own text or broken JSON: say so, change nothing, and still repair the other file.
        self.seen('codex')
        for text in ('{"hooks": "kapalı"}', '{not valid json'):
            with self.subTest(text=text):
                (self.vault / CLAUDE).write_text(text, encoding='utf-8')
                (self.vault / CODEX).unlink()
                result = json.loads(self.setup('--reconcile-hooks'))
                self.assertEqual(result['unreadable_files'], [CLAUDE])
                self.assertEqual([row['file'] for row in result['files']], [CODEX])
                self.assertEqual((self.vault / CLAUDE).read_text(encoding='utf-8'), text)
                human = self.beyin('hook-reconcile', '--human')
                self.assertIn(CLAUDE, human)
                self.assertNotIn('zaten güncel', human)

    def test_entries_switched_off_or_kept_in_the_shared_settings_are_not_missing(self):
        data = self.read()
        path = self.vault / CLAUDE
        path.write_text('{}', encoding='utf-8')
        parts = self.vault / '.beyin-parts.json'
        self.assertIn('missing', self.hook_paths())
        for state in ('off', 'replaced', 'shared'):
            with self.subTest(state):
                if state == 'shared':  # Claude Code merges settings.json with settings.local.json
                    parts.unlink()
                    self.save({'hooks': data['hooks']}, '.claude/settings.json')
                else:
                    self.save({'version': 1, 'parts': {'hooks/claude': state}}, parts.name)
                self.assertNotIn('missing', self.hook_paths())
                self.reconcile()
                self.assertEqual(path.read_text(encoding='utf-8'), '{}')


class HookReconcileTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.setup()

    def test_reconcile_repairs_stale_hooks_through_each_command_and_keeps_a_backup(self):
        # Each command once in a process of its own.
        result = load(CLI).hook_reconcile(self.vault, self.state)
        self.assertEqual((result['status'], result['reconciled_count'], result['files']), ('ok', 0, []))
        doctor = run_python(self.vault / 'beyin.py', ['doctor'], self.vault, self.env)
        self.assertGreater(json.loads(doctor.stdout)['hook_paths']['checked'], 0)
        stale = self.stale_commands()
        old = self.root / 'other account/Old Vault'
        user = {'hooks': [{'type': 'command', 'command': 'echo user-owned-custom-hook'}]}
        entry = self.vault / 'beyin.py'
        for number, (script, arguments) in enumerate(((CLI, [*self.place(), 'hook-reconcile']),
                                                      (INSTALLER, [*self.place(), '--reconcile-hooks']),
                                                      (entry, ['hook-reconcile', '--human']))):
            with self.subTest(script=script.name):
                data = self.read()
                data['hooks']['SessionStart'] = [
                    *({'hooks': [{'type': 'command', 'command': command, 'timeout': 20}]} for command in stale), user]
                self.save(data)
                report = self.cli('doctor')
                self.assertEqual((report['status'], report['hook_paths']['status']), ('needs_attention', 'stale'))
                reasons = {(row['reason'], row['path']) for row in report['hook_paths']['stale']}
                self.assertIn(('other_vault', str(old)), reasons)
                self.assertIn(('hook_script_missing', str(old / '.claude/scripts/beyin_v3_hook.py')), reasons)
                self.assertIn('--state', report['hook_paths']['hint'])
                self.assertIn('hook-reconcile', self.beyin('doctor', '--human'))

                done = run_python(script, arguments, self.vault, self.env)
                self.assertEqual(done.returncode, 0, done.stderr)
                output = done.stdout.decode('utf-8')
                backup = CLAUDE + ('.bak' if not number else f'.{number}.bak')
                if '--human' in arguments:
                    for words in ('Hook mutabakatı tamamlandı', CLAUDE, '.bak'):
                        self.assertIn(words, output)
                else:
                    result = json.loads(output)
                    self.assertEqual(result['status'], 'reconciled')
                    self.assertGreaterEqual(result['reconciled_count'], 1)
                self.assertEqual(self.read(backup)['hooks'], data['hooks'])
                commands = self.start_commands()
                self.assertIn(user['hooks'][0]['command'], commands)
                self.assertFalse(set(stale) & set(commands))
                self.assertEqual(self.hook_paths()['status'], 'ok')

    def test_antigravity_session_start_and_grouped_post_tool_use_are_reconciled(self):
        # #903: SessionStart is flat, PostToolUse sits under a matcher group.
        def handlers(data):
            return {'SessionStart': data['beyin-v3']['SessionStart'][0],
                    'PostToolUse': data['beyin-v3']['PostToolUse'][0]['hooks'][0]}
        data = self.read(AGENTS)
        for handler in handlers(data).values():
            handler['command'] = self.stale_command()
        self.save(data, AGENTS)
        self.assertEqual(self.hook_paths()['status'], 'stale')
        self.reconcile()
        # The installer records the resolved vault; a Windows temp root may carry an 8.3 short name.
        hook = (self.vault / '.claude/scripts/beyin_v3_hook.py').resolve()
        data = self.read(AGENTS)
        for event, handler in handlers(data).items():
            with self.subTest(event=event):
                decoded = decoded_command(handler['command'])
                self.assertTrue(str(hook) in decoded or hook.as_posix() in decoded, decoded)
                self.assertIn('--event ' + event, re.sub('[\'"]', '', decoded))
        self.assertTrue(data['beyin-v3']['PostToolUse'][0]['matcher'])
        self.assertEqual(self.hook_paths()['status'], 'ok')

    def test_force_preserves_custom_managed_group_and_every_old_backup(self):
        path = self.vault / AGENTS
        data = self.read(AGENTS)
        custom = {'command': 'echo user-owned-agent-command', 'timeout': 77}
        data['beyin-v3']['PreInvocation'].append(custom)
        self.save(data, AGENTS)
        backup, first, second = (path.with_name(path.name + end) for end in ('.bak', '.1.bak', '.2.bak'))
        backup.write_bytes(b'Old backup is user data')
        self.beyin('hook-reconcile', '--force')
        self.assertEqual(backup.read_bytes(), b'Old backup is user data')
        archived = first.read_bytes()
        self.beyin('hook-reconcile', '--force')
        self.assertEqual(first.read_bytes(), archived)
        self.assertTrue(second.is_file())
        self.assertIn(custom, self.read(AGENTS)['beyin-v3']['PreInvocation'])

    def test_symlinked_hook_config_is_preserved(self):
        path = self.vault / CODEX
        outside = self.root / 'outside-hooks.json'
        path.rename(outside)
        try:
            path.symlink_to(outside)
        except OSError:
            outside.rename(path)
            self.skipTest('symlink unavailable')
        raw = outside.read_bytes()
        result = beyin_here(self.vault, self.env, 'hook-reconcile', '--force')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(path.is_symlink())
        self.assertEqual(outside.read_bytes(), raw)

    def test_installer_reconcile_without_state_uses_existing_custom_pin(self):
        data = self.read()
        data['hooks']['SessionStart'][0]['hooks'][0]['command'] = self.stale_command()
        self.save(data)
        result = run_python(INSTALLER, ['--vault', self.vault, '--reconcile-hooks'], self.root, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(self.state.resolve()), decoded_command(self.start_commands()[0]))

    def test_reconcile_keeps_the_hooks_and_the_pin_on_one_state(self):
        here, other = str(self.state.resolve()), self.copied_state()
        self.reconcile('--state', other)
        self.assertEqual(self.read(RUNTIME)['state'], other)
        self.assertEqual(self.hook_states()[CLAUDE], {other})
        # The split an earlier version left behind: the pin names one state, the hooks the other.
        self.pin(here)
        report = self.hook_paths()
        self.assertEqual(report['status'], 'stale', report)
        self.assertIn('other_state', {row['reason'] for row in report['stale']})
        self.assertEqual(self.reconcile()['status'], 'reconciled')
        self.assertEqual(self.hook_states()[CLAUDE], {here})

    def test_reconcile_of_a_copied_vault_moves_every_hook_file_to_the_new_state(self):
        # The original is still there: each handler names another vault and another state, which is more
        # than the 20 report rows hold.
        copy = self.root / 'Copied Beyin Space'
        shutil.copytree(self.vault, copy)
        other = self.copied_state()
        self.beyin('--state', other, 'hook-reconcile', vault=copy)
        self.assertEqual(self.hook_states(copy), dict.fromkeys((CLAUDE, CODEX, AGENTS, KIRO), {other}))

    def test_doctor_reads_every_form_of_the_hook_state(self):
        here, state, old = str(self.vault.resolve()), str(self.state.resolve()), str(self.root / 'old state')
        hook = str((self.vault / '.claude/scripts/beyin_v3_hook.py').resolve())
        saved = self.read(CODEX)
        for key, options in (('commandWindows', ['--state', old]), ('command', ['--state=' + old]),
                             ('command', ['--state', state, '--state', old])):
            with self.subTest(key=key, options=options):
                data = json.loads(json.dumps(saved))
                commands = self.installer.commands([sys.executable, hook, '--vault', here, *options,
                                                    '--harness', 'codex'])
                data['hooks']['SessionStart'][0]['hooks'][0][key] = commands[key == 'commandWindows' or os.name == 'nt']
                self.save(data, CODEX)
                report = self.hook_paths()
                self.assertEqual(report['status'], 'stale', report)
                self.assertIn('other_state', {row['reason'] for row in report['stale']})

    def test_hook_file_saved_with_a_byte_order_mark_is_read_and_reconciled(self):
        self.move_vault()
        path = self.vault / CLAUDE
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        report = self.cli('doctor')['hook_paths']
        self.assertEqual(report['status'], 'stale')
        self.assertNotIn((CLAUDE, 'unreadable'), {(row.get('file'), row.get('reason')) for row in report['stale']})
        result = self.reconcile()
        self.assertEqual(result['status'], 'reconciled')
        self.assertIn(CLAUDE, [row['file'] for row in result['files']])
        self.assertNotIn('unreadable_files', result)
        self.assertNotIn(CLAUDE, [row.get('file') for row in self.hook_paths().get('stale', [])])
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes().removeprefix(b'\xef\xbb\xbf'))
        other = self.copied_state()
        self.reconcile('--state', other)
        self.assertEqual(self.hook_states()[CLAUDE], {other})


class SharedVaultTest(InstalledCase):
    """Two systems open one vault folder (#1768)."""

    def setUp(self):
        super().setUp()
        self.setup()

    def test_custom_pin_of_the_other_system_stays_until_forced(self):
        theirs = '/mnt/veri/beyin-state' if os.name == 'nt' else 'E:\\Beyin-State'
        before = self.pin(theirs)
        runtime = self.vault / RUNTIME
        result = self.reconcile()
        self.assertEqual(result['status'], 'reconciled')
        self.assertEqual(runtime.read_bytes(), before)
        self.assertFalse(runtime.with_name(runtime.name + '.bak').exists())
        here, = self.hook_states()[CLAUDE]
        self.assertNotEqual(here, str(self.state.resolve()))
        self.assertEqual(result['kept_state_pin'], {'pinned': theirs, 'hooks_state': here})
        # The hooks are repaired, so the next run changes nothing; it does not answer a plain ok.
        again = self.reconcile()
        self.assertEqual((again['status'], again['kept_state_pin']), ('pin_kept', result['kept_state_pin']))
        self.assertIn('--force', again['message'])
        text = self.beyin('--state', here, 'hook-reconcile', '--human')
        for words in ('hala başka bir işletim sistemini gösteriyor', theirs, '--force'):
            self.assertIn(words, text)
        self.assertNotIn('zaten güncel', text)
        self.assertEqual(runtime.read_bytes(), before)
        # An adapter this system has no install record for stays stale: still nothing to call current.
        adapter = self.vault / '.pi/extensions/beyin-v3.ts'
        installed = adapter.read_bytes()
        ours, old = (json.dumps(str(path)).encode('utf-8') for path in (self.vault.resolve(), self.root / 'eski kasa'))
        self.assertIn(ours, installed)
        adapter.write_bytes(installed.replace(ours, old))
        self.assertEqual(self.reconcile()['status'], 'pin_kept')
        self.assertNotIn('guncel', self.beyin('hook-reconcile', '--human'))
        adapter.write_bytes(installed)
        # The vault moved here for good: one explicit flag takes the pin over too.
        self.assertNotIn('kept_state_pin', json.loads(self.beyin('hook-reconcile', '--force')))
        self.assertEqual(self.read(RUNTIME)['state'], here)
        self.assertEqual(self.hook_states()[CLAUDE], {here})

    def test_default_pin_of_the_other_system_is_replaced_as_before(self):
        self.pin('/home/ada/.local/state/beyin-v3/0123456789abcdef' if os.name == 'nt'
                 else 'C:\\Users\\Ada\\AppData\\Local\\beyin-v3\\0123456789abcdef')
        self.assertNotIn('kept_state_pin', self.reconcile())
        self.assertEqual(self.hook_states()[CLAUDE], {self.read(RUNTIME)['state']})

    @unittest.skipIf(os.name == 'nt', 'commandWindows belongs to this machine on Windows')
    def test_windows_command_of_a_shared_vault_stays_until_forced(self):
        here = str(self.state.resolve())
        theirs = self.installer.commands(['C:\\Python314\\python.exe', 'E:\\Kasa\\.claude\\scripts\\beyin_v3_hook.py',
                                          '--vault', 'E:\\Kasa', '--state', 'E:\\Beyin-State', '--harness', 'codex'])[1]

        def handlers(data):
            return [h for groups in data['hooks'].values() for group in groups for h in group['hooks']]
        data = self.read(CODEX)
        for row in handlers(data):
            row.update(command=theirs, commandWindows=theirs)
        # A second Beyin handler of one event without a Windows path is repaired, not given the first one's.
        stale = self.stale_commands()
        data['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': stale[0], 'commandWindows': stale[1]}]})
        self.save(data, CODEX)
        self.reconcile()
        data = self.read(CODEX)
        first, second = [h['commandWindows'] for group in data['hooks']['Stop'] for h in group['hooks']]
        self.assertEqual(first, theirs)
        self.assertIn(here, decoded_command(second))
        data['hooks']['Stop'].pop()
        for row in handlers(data):
            row.update(command=theirs)
        self.save(data, CODEX)
        self.assertEqual(self.hook_paths()['status'], 'stale')
        self.reconcile()
        rows = handlers(self.read(CODEX))
        self.assertEqual({row['commandWindows'] for row in rows}, {theirs})
        for row in rows:
            self.assertIn(here, row['command'])
        self.assertEqual(self.hook_paths()['status'], 'ok')
        # The install record follows, so an update or uninstall does not read the kept command as a user edit.
        self.setup('--plan')
        self.beyin('hook-reconcile', '--force')
        self.assertNotIn(theirs, {row['commandWindows'] for row in handlers(self.read(CODEX))})
        self.setup('--uninstall')

    def test_other_os_path_is_read_per_system(self):
        other = load(CLI)._other_os_path
        for raw, on_posix, on_windows in (
                ('E:\\Beyin-State', True, False), ('E:/Beyin-State', True, False),
                ('\\\\sunucu\\pay\\state', True, False),
                ('/mnt/veri/state', False, True), ('//sunucu/pay/state', False, False), ('goreli/state', False, False),
                ('E:goreli', False, False), ('', False, False), (None, False, False)):
            with self.subTest(raw=raw):
                self.assertEqual((other(raw, windows=False), other(raw, windows=True)), (on_posix, on_windows))


class MovedVaultTest(InstalledCase):
    def setUp(self):
        super().setUp()
        self.setup()

    def test_reconcile_after_a_move_repairs_every_file_and_the_install_record(self):
        old_name = self.vault.name
        launcher = (self.vault / LAUNCHER).read_bytes()
        self.move_vault()
        stale = self.pin(str(self.root / 'stale-state'))
        report = self.cli('doctor')['hook_paths']
        self.assertEqual(report['status'], 'stale')
        self.assertLessEqual(set(ADAPTERS), {row['file'] for row in report['stale']})
        result = self.reconcile('--state', str(self.state))
        self.assertEqual(result['status'], 'reconciled')
        names = {row['file'] for row in result['files']}
        self.assertLessEqual({RUNTIME, *ADAPTERS}, names)
        for name in names:
            self.assertTrue((self.vault / (name + '.bak')).is_file(), name)
        for name in ADAPTERS:
            self.assertNotIn(old_name, (self.vault / name).read_text(encoding='utf-8'))
        self.assertNotEqual((self.vault / RUNTIME).read_bytes(), stale)
        self.assertEqual(self.read(RUNTIME)['state'], str(self.state.resolve()))
        # On Windows the launcher is padded to the byte layout of its path; elsewhere it finds beyin.py
        # beside itself, so the move leaves nothing to repair.
        self.assertEqual(LAUNCHER in names, os.name == 'nt')
        self.assertEqual((self.vault / LAUNCHER).read_bytes() != launcher, os.name == 'nt')
        self.assertRecordFollows(CLAUDE, RUNTIME, LAUNCHER)
        report = self.hook_paths()
        self.assertEqual((report['status'], report.get('adapters_checked')), ('ok', 4), report)
        # Update and uninstall do not see a changed managed file (#353).
        self.setup()
        self.assertEqual(json.loads(self.setup('--uninstall'))['status'], 'uninstalled')

    def test_reconcile_does_not_adopt_user_settings(self):
        self.move_vault()
        own = {'user_setting': 'preserve me', 'permissions': {'allow': ['Bash(git status)']}}
        self.save(dict(self.read(), **own))
        self.assertEqual(self.reconcile()['status'], 'reconciled')
        # The record follows the reconciled hook commands but never takes the user's own keys (#353).
        baseline = json.loads(base64.b64decode(self.recorded(CLAUDE)['installed_content']))
        self.assertFalse(set(own) & set(baseline))
        self.assertEqual(json.loads(self.setup('--uninstall'))['status'], 'uninstalled')
        self.assertEqual(self.read(), own)

    def test_hash_only_hook_record_follows_the_reconcile(self):
        record = self.state / 'v3-install.json'
        manifest = json.loads(record.read_text(encoding='utf-8'))
        manifest['files'][CLAUDE].pop('installed_content')  # an older record keeps only the hash
        record.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        self.move_vault()
        self.reconcile()
        self.setup('--uninstall')

    def test_reconcile_preserves_an_edited_launcher_and_adapter_and_their_record(self):
        self.move_vault()
        edited = {}
        for name in (LAUNCHER, ADAPTERS[0]):
            path = self.vault / name
            path.write_bytes(path.read_bytes() + b'\n# USER_CUSTOMIZATION\n')
            edited[name] = path.read_bytes(), self.recorded(name)
        for extra in ([], ['--force']):
            self.beyin('hook-reconcile', *extra)
            for name, before in edited.items():
                with self.subTest(name=name, extra=extra):
                    self.assertEqual(((self.vault / name).read_bytes(), self.recorded(name)), before)

    def test_failed_record_write_is_reported_and_force_repairs_it(self):
        self.move_vault()

        def files():
            return {path: path.read_bytes() for path in self.vault.rglob('*')
                    if path.is_file() and not path.name.endswith('.bak')}
        record = self.state / 'v3-install.json'
        before, vault_before = record.read_bytes(), files()
        # A file-system fault cannot hold on POSIX: the CLI sets the state folder back to 0o700 first.
        write = load(CLI)._write_hook_json
        refused = []

        def refuse_record(path, data):
            if Path(path) == record.resolve():
                refused.append(path)
                raise PermissionError(13, 'Permission denied', str(path))
            return write(path, data)
        with patch.object(load(CLI), '_write_hook_json', refuse_record):
            error, code = self.reconcile_main()
        self.assertEqual(len(refused), 1, error)
        self.assertNotEqual(code, 0, error)
        self.assertIn('v3-install.json', error['message'])
        self.assertEqual(record.read_bytes(), before)
        self.assertEqual(files(), vault_before)
        self.beyin('hook-reconcile', '--force')
        self.assertEqual(self.hook_paths()['status'], 'ok')
        self.assertRecordFollows(CLAUDE)
        self.setup('--uninstall')

    def test_a_hook_file_saved_while_the_write_waits_is_kept(self):
        self.move_vault()
        settings = self.vault / CLAUDE
        real, saved = os.replace, []

        def busy(source, target):
            if Path(target) == settings.resolve() and not saved:
                saved.append(b'{"kullanici": true}')
                settings.write_bytes(saved[0])
                error = PermissionError(13, 'synthetic refusal', str(source))
                error.winerror = 32
                raise error
            return real(source, target)

        class Windows:
            name = 'nt'

            def __getattr__(self, name):
                return getattr(os, name)
        with patch.object(os, 'replace', busy), patch.object(load(CLI)._files(), 'os', Windows()):
            error, code = self.reconcile_main()
        self.assertEqual(settings.read_bytes(), saved[0])
        self.assertNotEqual(code, 0)
        self.assertIn('preserved', error['message'])


if __name__ == '__main__':
    unittest.main()
