"""Per-client hook ownership through the real installer and update journal."""
import base64
import importlib.util
import itertools
import json
import os
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

from v3_package_helpers import (INSTALLER, ScratchDirectory, build_package, changed_runtime_release, inherited_env,
                                isolated_env, run_installer, run_python)
from v3_in_process import beyin_here, install_here
from v3_parts_file_test import all_files

CLAUDE = '.claude/settings.local.json'
CODEX = '.codex/hooks.json'
CONFIG = '.codex/config.toml'
SHARED = '.claude/settings.json'
EVENTS = ('SessionStart', 'UserPromptSubmit', 'Stop', 'PostToolUse', 'PreCompact', 'SessionEnd')
RUNNER = '.claude/scripts/beyin_v3_hook.py'


def encoded(script):
    return 'powershell.exe -NoProfile -EncodedCommand ' + base64.b64encode(script.encode('utf-16le')).decode()


def handlers(path):
    if not Path(path).exists():
        return []
    data = json.loads(Path(path).read_bytes())
    return [h for groups in data.get('hooks', {}).values() for group in groups for h in group['hooks']]


OWN_SCRIPT = 'own-stop.ps1'


def command_text(command):
    """The command as written; the payload of a PowerShell -EncodedCommand, which is how the
    installer registers the runner on Windows, is decoded with its path separators normalised."""
    marker = ' -EncodedCommand '
    if marker not in command:
        return command
    return base64.b64decode(command.split(marker, 1)[1].split()[0]).decode('utf-16le').replace('\\', '/')


def product(path):
    """Commands that are a Beyin registration: the runner in plain text, or alone inside an encoded
    command. The user's encoded dispatcher, which starts the runner next to their own script, is not one."""
    return [h['command'] for h in handlers(path)
            if RUNNER in command_text(h['command']) and OWN_SCRIPT not in command_text(h['command'])]


class OwnershipTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(self.base / 'home'))
        self.parts = self.vault / '.beyin-parts.json'

    def cli(self, *args, installed=False, process=False, repeated=True):
        """One command as the user runs it, in this process unless `process` asks for a real one.
        repeated=False: the only first installation over these files, so there is nothing to copy."""
        if installed:
            done = (run_python(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env) if process else
                    beyin_here(self.vault, self.env, '--json', *args))
        elif process:
            done = run_installer(self.vault, self.state, self.env, *args, cwd=self.vault)
        else:
            done = install_here(self.vault, self.state, self.env, *args, cwd=self.vault, repeated=repeated)
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))
        return json.loads(done.stdout)

    def switches(self, claude, codex):
        self.parts.write_bytes(json.dumps({'parts': {'hooks/claude': claude, 'hooks/codex': codex}}).encode())

    def seed(self, timeout):
        groups = [{'hooks': [{'type': 'command', 'command': command, 'timeout': timeout}]}
                  for command in ('mine', 'second')]
        data = json.dumps({'hooks': dict.fromkeys(EVENTS, groups)}, indent=4).encode() + b'\r\n'
        files = {CLAUDE: data, CODEX: data, SHARED: data, CONFIG: b'# mine\r\n[features]\r\nhooks = false\r\n'}
        for name, raw in files.items():
            path = self.vault / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(raw)
        return files

    def check_files(self, files):
        for name, expected in files.items():
            raw = (self.vault / name).read_bytes()
            self.assertTrue(raw == expected, name)
            if name != CONFIG:
                for groups in json.loads(raw)['hooks'].values():
                    self.assertEqual([h['command'] for group in groups for h in group['hooks']], ['mine', 'second'])

    def lifecycle(self, claude, codex):
        self.switches(claude, codex)
        files = self.seed(27)
        before = all_files(self.vault)
        plan = self.cli('--plan')
        self.assertEqual(before, all_files(self.vault))
        self.assertFalse(self.state.exists())
        self.assertFalse(set(files).intersection(plan['write']))
        self.assertEqual(plan['hook_ownership']['hooks/claude']['state'], claude)
        self.cli(repeated=False)
        self.check_files(files)
        self.assertIn('Beyin kancasını varsayma', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))
        status = self.cli('parts', installed=True)
        self.assertEqual({p['id']: p['state'] for p in status['parts'] if p['id'].startswith('hooks/')},
                         {'hooks/claude': claude, 'hooks/codex': codex})
        files = self.seed(42)
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        preview = self.cli('update', '--plan', '--package', package, installed=True)
        self.assertEqual(preview['hook_ownership'], plan['hook_ownership'])
        self.assertEqual(self.cli('update', '--package', package, installed=True)['status'], 'updated')
        self.check_files(files)
        files = self.seed(71)
        doctor = self.cli('doctor', installed=True)
        self.assertNotEqual(doctor['status'], 'needs_attention')
        self.assertEqual(doctor['hook_ownership']['hooks/codex'], codex)
        self.assertEqual(self.cli('rollback', installed=True)['status'], 'rolled_back')
        self.check_files(files)
        self.cli('--uninstall')
        self.check_files(files)

    def test_replaced_and_off(self):
        self.lifecycle('replaced', 'off')

    def test_off_and_replaced(self):
        self.lifecycle('off', 'replaced')

    def test_block_names_inactive_hooks_with_companion_off(self):
        # The companion-off paragraph has no hook sentence of its own; the note must still land.
        self.parts.write_bytes(json.dumps({'parts': {'hooks/claude': 'replaced', 'seed/companion': 'off'}}).encode())
        self.cli(repeated=False)
        block = (self.vault / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertIn('claude için Beyin kancasını varsayma veya kurma. Oturum kimliği verilmediyse uydurma.', block)
        self.assertNotIn('kart başlığında', block)

    def test_block_asks_for_no_product_receipt_when_gate_is_handed_over(self):
        # With the hooks replaced, no product SessionStart can say "skip receipt instructions":
        # the managed block itself must not ask for one.
        for companion in ('on', 'off'):
            with self.subTest(companion=companion):
                self.parts.write_bytes(json.dumps({'parts': {
                    'hooks/claude': 'replaced', 'jobs/receipt-gate': 'off', 'seed/companion': companion}}).encode())
                self.cli(repeated=False)  # every run writes the whole block again
                block = (self.vault / 'AGENTS.md').read_text(encoding='utf-8')
                self.assertNotIn('receipt gönder', block)
                self.assertNotIn('receipt last', block)
                self.assertIn("skill'lerdeki Beyin receipt adımlarını atla", block)
        self.parts.unlink()
        self.cli()
        self.assertIn('the source-linked receipt last', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))

    def test_held_and_independent(self):
        self.switches('future', 'on')
        self.cli(repeated=False)
        self.assertFalse((self.vault / CLAUDE).exists())
        self.assertTrue((self.vault / CODEX).exists())
        self.parts.write_bytes(b'{')
        files = self.seed(42)
        self.cli()
        self.check_files(files)
        self.cli('--uninstall')
        self.check_files(files)

    def test_transition_from_managed(self):
        # Real processes from the first command to the last: what a user's terminal starts.
        files = self.seed(31)
        self.cli(process=True)
        self.switches('off', 'replaced')
        for name in (CODEX, CONFIG):
            (self.vault / name).write_bytes(files[name])
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        self.cli('update', '--package', package, installed=True, process=True)
        self.check_files(files)
        files = self.seed(81)
        self.cli('rollback', installed=True, process=True)
        self.check_files(files)
        self.cli('--uninstall', process=True)
        self.check_files(files)

    def test_active_order_and_timeout(self):
        self.cli()
        expected = {}
        for name in (CLAUDE, CODEX):
            path = self.vault / name
            data = json.loads(path.read_bytes())
            for groups in data['hooks'].values():
                groups[0]['hooks'][0]['timeout'] = 47
                groups[0]['hooks'].append({'type': 'command', 'command': 'inner'})
                groups.append({'hooks': [{'type': 'command', 'command': 'outer'}]})
            path.write_bytes(json.dumps(data).encode())
            expected[name] = data
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        self.cli('update', '--package', package, installed=True)
        for name, data in expected.items():
            self.assertEqual(json.loads((self.vault / name).read_bytes()), data)

    def test_default_and_explicit_on_are_byte_identical(self):
        self.seed(12)
        self.cli(repeated=False)
        names = (CLAUDE, SHARED, CODEX, CONFIG, 'AGENTS.md', 'CLAUDE.md')
        expected = {name: (self.vault / name).read_bytes() for name in names}
        self.cli('--uninstall')
        self.switches('on', 'on')
        self.cli(repeated=False)
        for name, raw in expected.items():
            self.assertEqual((self.vault / name).read_bytes(), raw)

    def test_other_clients_keep_their_original_switches(self):
        names = ('harnesses/antigravity', 'adapters/kiro', 'adapters/omp', 'adapters/opencode')
        paths = {'.agents/hooks.json', '.kiro/hooks/beyin-v3.json', '.omp/hooks/pre/beyin-v3.ts',
                 '.opencode/plugins/beyin-v3.js'}
        pi = '.pi/extensions/beyin-v3.ts'
        self.switches('replaced', 'off')
        self.assertTrue(paths.union({pi}).issubset(self.cli('--plan')['write']))
        plan = self.cli('--plan', *[arg for name in names for arg in ('--exclude-component', name)])
        self.assertFalse(paths.intersection(plan['write']))
        self.assertIn(pi, plan['write'])
        self.assertNotIn(pi, self.cli('--plan', '--exclude-component', 'adapters')['write'])

    def test_off_after_timeout_edit_retires_only_recorded_handlers(self):
        files = self.seed(31)
        self.cli(repeated=False)
        self.switches('off', 'off')
        for name in (CLAUDE, CODEX):
            path = self.vault / name
            data = json.loads(path.read_bytes())
            for groups in data['hooks'].values():
                groups[-1]['hooks'][0]['timeout'] = 77
            path.write_bytes(json.dumps(data).encode())
        self.cli()
        self.check_files(files)

    def add_dispatcher(self, names=(CLAUDE, CODEX)):
        """The user's own PowerShell dispatcher on Stop: it starts Beyin's runner and their own script."""
        script = ("& 'python3' '" + str(self.vault / RUNNER) + "' --harness claude; "
                  "& 'C:/tools/" + OWN_SCRIPT + "'; exit $LASTEXITCODE")
        dispatcher = {'type': 'command', 'command': encoded(script)}
        for name in names:
            path = self.vault / name
            data = json.loads(path.read_bytes())
            data['hooks']['Stop'].append({'hooks': [dispatcher]})
            path.write_bytes(json.dumps(data).encode())
        return dispatcher

    def test_off_keeps_a_user_encoded_dispatcher_that_starts_the_runner(self):
        # Finding 1: the set verified as Beyin's must be the set removed. The dispatcher was never
        # recorded, so `off` takes out the recorded registration and leaves the dispatcher wired.
        self.cli()
        dispatcher = self.add_dispatcher()
        self.switches('off', 'off')
        result = self.cli()
        for name in (CLAUDE, CODEX):
            with self.subTest(file=name):
                self.assertIn(name, result['removed'])
                self.assertIn(dispatcher, handlers(self.vault / name))
                self.assertEqual(product(self.vault / name), [])

    def test_uninstall_keeps_a_user_encoded_dispatcher_that_starts_the_runner(self):
        # The same comparison serves uninstall: what it verified is all it may take out.
        self.cli()
        dispatcher = self.add_dispatcher()
        self.cli('--uninstall')
        for name in (CLAUDE, CODEX):
            with self.subTest(file=name):
                self.assertEqual(handlers(self.vault / name), [dispatcher])

    def synced_registration(self, origins):
        """A hook file synced from a machine whose install registered Beyin there; no record here."""
        mine = {'type': 'command', 'command': 'mine'}
        commands = [shlex.join([sys.executable, str(other / RUNNER), '--vault', str(other),
                                '--state', str(state), '--harness', 'claude']) for _, other, state in origins]
        raw = json.dumps({'hooks': {'Stop': [{'hooks': [mine, *({'type': 'command', 'command': command}
                                                               for command in commands)]}]}}, indent=4).encode()
        for name in (CLAUDE, CODEX):
            (self.vault / name).parent.mkdir(exist_ok=True)
            (self.vault / name).write_bytes(raw)
        return mine, commands

    def test_off_does_not_bring_back_a_registration_install_retired(self):
        # Finding 4: install recorded the synced file as the original. `off` must not restore
        # those bytes, or the other machine's (or a lost install's) runner is registered again.
        # The two foreign origins share one file; the command this install writes itself has its own.
        rounds = ((('other machine', self.base / 'other' / 'vault', self.base / 'other-state'),
                   ('lost state', self.vault, self.base / 'lost-state')),
                  (('same command', self.vault, self.state),))
        added = {'type': 'command', 'command': 'added-later'}
        for origins, edited in itertools.product(rounds, (False, True)):
            with self.subTest(origins=[label for label, _, _ in origins], edited=edited):
                if self.parts.exists():
                    self.parts.unlink()
                mine, commands = self.synced_registration(origins)
                self.cli(repeated=False)
                if edited:
                    # A user edit after install: uninstall's three-way merge with the original
                    # refuses this file, so `off` must not depend on that merge.
                    for name in (CLAUDE, CODEX):
                        data = json.loads((self.vault / name).read_bytes())
                        data['hooks']['Stop'][0]['hooks'].append(added)
                        (self.vault / name).write_bytes(json.dumps(data).encode())
                self.switches('off', 'off')
                self.cli()
                for (label, _, _), command in zip(origins, commands, strict=True):
                    for name in (CLAUDE, CODEX):
                        with self.subTest(origin=label, file=name):
                            left = handlers(self.vault / name)
                            self.assertNotIn(command, [h['command'] for h in left])
                            self.assertEqual(product(self.vault / name), [])
                            self.assertIn(mine, left)
                            if edited:
                                self.assertIn(added, left)
                self.cli('--uninstall')

    def test_replaced_keeps_the_evidence_a_later_off_needs(self):
        # Finding 5: `replaced` leaves an existing registration where it is (documented), but the
        # record must survive so that switching to `off` later still retires it.
        self.cli()
        installed = product(self.vault / CODEX)
        self.assertTrue(installed)
        self.switches('on', 'replaced')
        plan = self.cli('--plan')
        left = plan['hook_ownership']['hooks/codex'].get('registered', {})
        self.assertEqual(sorted(left), [CODEX])
        self.assertEqual(sorted(left[CODEX]), sorted(EVENTS))
        self.cli()
        self.assertEqual(product(self.vault / CODEX), installed)
        doctor = self.cli('doctor', installed=True, process=True)
        self.assertNotEqual(doctor['status'], 'needs_attention')
        self.assertEqual([row['file'] for row in doctor['hook_registrations_left']], [CODEX])
        self.switches('on', 'off')
        result = self.cli()
        self.assertIn(CODEX, result['removed'])
        self.assertEqual(product(self.vault / CODEX), [])
        self.assertNotIn('hook_registrations_left', self.cli('doctor', installed=True))

    def test_rollback_keeps_the_evidence_a_later_off_needs(self):
        # Rollback restores the older record without the files left to the user, so an older
        # release's uninstall cannot claim them; the evidence moves aside instead of being lost.
        self.cli()
        self.switches('on', 'replaced')
        package = build_package(self.base / 'next.zip', '9.9.9', self.env)
        self.cli('update', '--package', package, installed=True)
        self.assertEqual(self.cli('rollback', installed=True)['status'], 'rolled_back')
        record = json.loads((self.state / 'v3-install.json').read_bytes())
        self.assertNotIn(CODEX, record['files'])
        self.assertIn(CODEX, record['retained_hooks'])
        self.assertTrue(product(self.vault / CODEX))
        self.switches('on', 'off')
        self.assertIn(CODEX, self.cli()['removed'])
        self.assertEqual(product(self.vault / CODEX), [])

    def test_uninstall_from_replaced_names_the_registration_it_leaves(self):
        # Replaced files are the user's, so uninstall does not edit them, but the runner they start
        # is deleted: the result must say which files still name it.
        self.cli()
        self.switches('on', 'replaced')
        self.cli()
        result = self.cli('--uninstall')
        self.assertTrue(product(self.vault / CODEX))
        self.assertEqual([row['file'] for row in result['hook_registrations_left']], [CODEX])

    def test_replaced_wraps_recorded_commands_and_skips_path_repair(self):
        self.cli()
        self.switches('replaced', 'replaced')
        files = {}
        for name in (CLAUDE, CODEX):
            path = self.vault / name
            data = json.loads(path.read_bytes())
            for groups in data['hooks'].values():
                handler = groups[0]['hooks'][0]
                handler['command'] = 'dispatch ' + handler['command']
                handler['timeout'] = 91
            files[name] = json.dumps(data).encode()
            path.write_bytes(files[name])
        self.cli()
        self.cli('hook-reconcile', '--force', installed=True)
        self.cli('--uninstall')
        for name, raw in files.items():
            self.assertEqual((self.vault / name).read_bytes(), raw)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class InterruptedOwnershipTest(unittest.TestCase):
    """Finding 3: a stopped install, update or rollback resumes from its journal. The journal was
    planned under the ownership decision of that moment; when another machine has since synced a
    different decision into .beyin-parts.json, the resumed operation must not write the hook files
    the vault now keeps for itself, even though their bytes are still the ones it planned from."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-hook-ownership-resume-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        (self.vault / '.claude').mkdir(parents=True)
        (self.vault / '.codex').mkdir()
        self.env = inherited_env(**isolated_env(self.base / 'home'))
        environ = mock.patch.dict(os.environ, {key: self.env[key] for key in
                                               ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP')})
        environ.start()
        self.addCleanup(environ.stop)
        self.parts = self.vault / '.beyin-parts.json'
        self.original = b'{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}\n'
        for name in (CLAUDE, CODEX):
            (self.vault / name).write_bytes(self.original)

    def cli(self, *args, installed=False):
        done = (beyin_here(self.vault, self.env, '--json', *args) if installed else
                install_here(self.vault, self.state, self.env, *args, cwd=self.vault, repeated=False))
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors='replace'))
        return json.loads(done.stdout)

    def test_resumed_install_leaves_a_file_now_replaced(self):
        installer = load(INSTALLER, 'beyin_ownership_resume_installer')
        real = os.replace

        def replace(source, destination):
            if Path(destination).name == 'settings.local.json':
                raise OSError('Synthetic interruption before the first hook file')
            return real(source, destination)

        with mock.patch('os.replace', side_effect=replace), self.assertRaises(OSError):
            installer.install(self.vault, self.state, version='3.0.0')
        self.assertTrue((self.state / 'update-journal.json').exists())
        self.parts.write_bytes(json.dumps({'parts': {'hooks/claude': 'replaced'}}).encode())
        self.assertTrue(self.cli()['install_resumed'])
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual((self.vault / CLAUDE).read_bytes(), self.original)
        self.assertTrue(product(self.vault / CODEX), 'the part that kept its decision is still installed')
        self.assertNotIn(CLAUDE, json.loads((self.state / 'v3-install.json').read_bytes())['files'])
        self.cli('--uninstall')
        for name in (CLAUDE, CODEX):
            self.assertEqual((self.vault / name).read_bytes(), self.original, name)

    def test_resumed_rollback_leaves_a_file_now_replaced(self):
        self.cli('--version', '3.0.0')
        path = self.vault / CLAUDE
        data = json.loads(path.read_bytes())
        data['hooks']['Notification'] = [{'hooks': [{'type': 'command', 'command': 'notify'}]}]
        path.write_bytes(json.dumps(data).encode())  # compact: the update rewrites the file
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        updater = load(self.vault / '.claude/scripts/beyin_v3_update.py', 'beyin_ownership_resume_updater')
        updater.update(self.vault, self.state, package)
        updated = path.read_bytes()
        self.assertNotEqual(updated, json.dumps(data).encode())

        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic interruption after the first restored file')

        planned = {'hooks/codex': 'replaced'}
        self.parts.write_bytes(json.dumps({'parts': planned}).encode())
        with mock.patch.object(updater, 'transaction_hook', side_effect=crash), self.assertRaises(OSError):
            updater.rollback(self.vault, self.state)
        pending = self.state / 'update-journal.json'
        self.assertEqual(json.loads(pending.read_bytes())['hook_ownership'], planned)
        self.parts.write_bytes(json.dumps({'parts': {'hooks/claude': 'replaced'}}).encode())
        # Another interruption before the first write must leave no plan to replace this file.
        with mock.patch.object(updater, '_apply', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            updater.rollback(self.vault, self.state)
        self.assertNotIn(CLAUDE, [op['name'] for op in json.loads(pending.read_bytes())['operations']])
        self.assertEqual(updater.rollback(self.vault, self.state)['status'], 'rolled_back')
        self.assertEqual(path.read_bytes(), updated)

    def test_resumed_uninstall_leaves_a_file_now_replaced(self):
        self.cli('--version', '3.0.0')
        installed = (self.vault / CLAUDE).read_bytes()
        installer = load(INSTALLER, 'beyin_ownership_resume_uninstaller')
        real = os.replace

        def replace(source, destination):
            if Path(destination).name == 'settings.local.json':
                raise OSError('Synthetic interruption before the first hook file')
            return real(source, destination)

        with mock.patch('os.replace', side_effect=replace), self.assertRaises(OSError):
            installer.install(self.vault, self.state, uninstall=True)
        self.parts.write_bytes(json.dumps({'parts': {'hooks/claude': 'replaced'}}).encode())
        self.assertTrue(self.cli('--uninstall')['resumed'])
        self.assertEqual((self.vault / CLAUDE).read_bytes(), installed)
        self.assertEqual((self.vault / CODEX).read_bytes(), self.original)
