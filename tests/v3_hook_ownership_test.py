"""Per-client hook ownership through the real installer and update journal."""
import base64
import importlib.util
import itertools
import json
import os
import shlex
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

from v3_package_helpers import (INSTALLER, ScratchDirectory, build_package, changed_runtime_release,
                                isolated_env, run_installer, run_python)
from v3_in_process import beyin_here, install_here
from v3_hook_reconcile_test import decoded_command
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
    return decoded_command(command).replace('\\', '/')


def product(path):
    """Commands that are a Beyin registration: the runner in plain text, or alone inside an encoded
    command. The user's encoded dispatcher, which starts the runner next to their own script, is not one."""
    return [h['command'] for h in handlers(path)
            if RUNNER in command_text(h['command']) and OWN_SCRIPT not in command_text(h['command'])]


class OwnershipCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.base / 'vault', self.base / 'state'
        self.vault.mkdir()
        self.env = isolated_env(self.base / 'home')
        self.parts = self.vault / '.beyin-parts.json'

    def cli(self, *args, installed=False, process=False, repeated=False):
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


class OwnershipTest(OwnershipCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._pkg_dir = cls.enterClassContext(ScratchDirectory())
        cls._pkg_path = build_package(Path(cls._pkg_dir) / 'next.zip', '9.9.9',
                                      isolated_env(Path(cls._pkg_dir) / 'home'))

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
            self.assertTrue((self.vault / name).read_bytes() == expected, name)

    def package(self):
        return self._pkg_path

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
        package = self.package()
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

    def test_replaced_and_off_lifecycles(self):
        for claude, codex in (('replaced', 'off'), ('off', 'replaced')):
            with self.subTest(claude=claude, codex=codex):
                self.lifecycle(claude, codex)
                self.parts.unlink(missing_ok=True)
                shutil.rmtree(self.state, ignore_errors=True)

    def test_block_when_hooks_or_receipts_are_handed_over(self):
        for companion in ('off', 'on'):
            with self.subTest(companion=companion):
                self.parts.write_bytes(json.dumps({'parts': {
                    'hooks/claude': 'replaced', 'jobs/receipt-gate': 'off', 'seed/companion': companion}}).encode())
                self.cli(repeated=False)  # every run writes the whole block again
                block = (self.vault / 'AGENTS.md').read_text(encoding='utf-8')
                self.assertIn('claude için Beyin kancasını varsayma', block)
                if companion == 'off':
                    self.assertNotIn('kart başlığında', block)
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
        package = self.package()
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
        package = self.package()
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
        self.check_files(expected)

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
        self.cli()
        dispatcher = self.add_dispatcher()
        self.cli('--uninstall')
        for name in (CLAUDE, CODEX):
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
        return mine

    def test_off_does_not_bring_back_a_registration_install_retired(self):
        rounds = ((('other machine', self.base / 'other' / 'vault', self.base / 'other-state'),
                   ('lost state', self.vault, self.base / 'lost-state')),
                  (('same command', self.vault, self.state),))
        added = {'type': 'command', 'command': 'added-later'}
        for origins, edited in itertools.product(rounds, (False, True)):
            with self.subTest(origins=[label for label, _, _ in origins], edited=edited):
                self.parts.unlink(missing_ok=True)
                mine = self.synced_registration(origins)
                self.cli(repeated=False)
                if edited:
                    for name in (CLAUDE, CODEX):
                        data = json.loads((self.vault / name).read_bytes())
                        data['hooks']['Stop'][0]['hooks'].append(added)
                        (self.vault / name).write_bytes(json.dumps(data).encode())
                self.switches('off', 'off')
                self.cli()
                for name in (CLAUDE, CODEX):
                    self.assertEqual(handlers(self.vault / name), [mine, added] if edited else [mine])
                self.cli('--uninstall')

    def retire_replacement(self):
        self.switches('on', 'off')
        self.assertIn(CODEX, self.cli()['removed'])
        self.assertEqual(product(self.vault / CODEX), [])

    def test_replaced_keeps_the_evidence_a_later_off_needs(self):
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
        doctor = self.cli('doctor', installed=True)
        self.assertNotEqual(doctor['status'], 'needs_attention')
        self.assertEqual([row['file'] for row in doctor['hook_registrations_left']], [CODEX])
        self.retire_replacement()
        self.assertNotIn('hook_registrations_left', self.cli('doctor', installed=True))

    def test_rollback_keeps_the_evidence_a_later_off_needs(self):
        self.cli()
        self.switches('on', 'replaced')
        package = self.package()
        self.cli('update', '--package', package, installed=True)
        self.assertEqual(self.cli('rollback', installed=True)['status'], 'rolled_back')
        record = json.loads((self.state / 'v3-install.json').read_bytes())
        self.assertNotIn(CODEX, record['files'])
        self.assertIn(CODEX, record['retained_hooks'])
        self.assertTrue(product(self.vault / CODEX))
        self.retire_replacement()

    def test_uninstall_from_replaced_names_the_registration_it_leaves(self):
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
        self.check_files(files)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class InterruptedOwnershipTest(OwnershipCase):
    """After interruption, resume must respect a new ownership decision from a synced vault."""
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env, clear=True))
        (self.vault / '.claude').mkdir()
        (self.vault / '.codex').mkdir()
        self.original = b'{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}\n'
        for name in (CLAUDE, CODEX):
            (self.vault / name).write_bytes(self.original)

    def interrupt(self, **options):
        installer = load(INSTALLER, 'beyin_ownership_resume_installer')
        real = os.replace

        def replace(source, destination):
            if Path(destination).name == 'settings.local.json':
                raise OSError('Synthetic interruption before the first hook file')
            return real(source, destination)

        with mock.patch('os.replace', side_effect=replace), self.assertRaises(OSError):
            installer.install(self.vault, self.state, **options)
        self.assertTrue((self.state / 'update-journal.json').exists())
        self.parts.write_bytes(json.dumps({'parts': {'hooks/claude': 'replaced'}}).encode())

    def test_resumed_install_leaves_a_file_now_replaced(self):
        self.interrupt(version='3.0.0')
        self.assertTrue(self.cli(repeated=False)['install_resumed'])
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual((self.vault / CLAUDE).read_bytes(), self.original)
        self.assertTrue(product(self.vault / CODEX), 'the part that kept its decision is still installed')
        self.assertNotIn(CLAUDE, json.loads((self.state / 'v3-install.json').read_bytes())['files'])
        self.cli('--uninstall')
        for name in (CLAUDE, CODEX):
            self.assertEqual((self.vault / name).read_bytes(), self.original, name)

    def test_resumed_rollback_leaves_a_file_now_replaced(self):
        self.cli('--version', '3.0.0', repeated=False)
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
        self.cli('--version', '3.0.0', repeated=False)
        installed = (self.vault / CLAUDE).read_bytes()
        self.interrupt(uninstall=True)
        self.assertTrue(self.cli('--uninstall')['resumed'])
        self.assertEqual((self.vault / CLAUDE).read_bytes(), installed)
        self.assertEqual((self.vault / CODEX).read_bytes(), self.original)
