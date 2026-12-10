"""A vault installed on another machine or at another path reaches a machine that has no install
record (#1148). The installer keeps refusing it; --adopt-foreign-machine-files replaces only this
release's own generated files whose single difference is a pinned path, and nothing else."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import traceback
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_package_helpers import INSTALLER, ROOT, isolated_env, run_python, snapshot

VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8-sig').strip()
FLAG = '--adopt-foreign-machine-files'
HERMES = '.claude/hermes-plugin/__init__.py'
OMP = '.omp/hooks/pre/beyin-v3.ts'
# Files every platform pins a vault or state path into; the launcher name differs per platform.
PINNED = {'.beyin-runtime.json', HERMES, '.kiro/hooks/beyin-v3.json', OMP, '.pi/extensions/beyin-v3.ts'}


def load_installer():
    spec = importlib.util.spec_from_file_location('beyin_adopt_test_installer', INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AdoptForeignMachineFilesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='v3-adopt-')
        self.addCleanup(self.temp.cleanup)
        # Windows TEMP may use an 8.3 alias; the installer persists resolved paths.
        root = Path(self.temp.name).resolve()
        self.env = isolated_env(root / 'home')
        other = root / 'other machine/Synthetic Vault'
        other.mkdir(parents=True)
        (other / 'proof.md').write_text('Synthetic user note.\n', encoding='utf-8', newline='\n')
        first = self.installer(other, root / 'other state')
        self.assertEqual(first.returncode, 0, first.stderr)
        # The same vault as this machine sees it: another path, and no record in its own state.
        self.vault = root / 'here/Synthetic Vault'
        shutil.copytree(other, self.vault, symlinks=True)
        self.state = root / 'state here'
        self.before = snapshot(self.vault)

    def installer(self, vault, state, *arguments):
        return run_python(INSTALLER, ['--vault', vault, '--state', state, '--version', VERSION, *arguments],
                          ROOT, self.env)

    def refused(self, result):
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(snapshot(self.vault), self.before, 'A refused install must change nothing')
        self.assertFalse((self.state / 'v3-install.json').exists())
        return json.loads(result.stderr)['message']

    def test_default_install_still_refuses_and_names_the_way_out(self):
        message = self.refused(self.installer(self.vault, self.state))
        for name in PINNED:
            self.assertIn('Unmanaged file conflict ' + name, message)
        self.assertIn(FLAG, message)

    def test_plan_lists_the_files_and_changes_nothing(self):
        result = self.installer(self.vault, self.state, '--plan', FLAG)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertLessEqual(PINNED, set(report['adopt']))
        self.assertEqual(snapshot(self.vault), self.before)
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_clean_stock_copy_is_adopted_and_uninstall_restores_the_previous_bytes(self):
        foreign = {name: (self.vault / name).read_bytes() for name in PINNED}
        result = self.installer(self.vault, self.state, FLAG)
        self.assertEqual(result.returncode, 0, result.stderr)
        adopted = set(json.loads(result.stdout)['adopted_machine_files'])
        self.assertLessEqual(PINNED, adopted)
        self.assertEqual(json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'],
                         str(self.state))
        self.assertIn(repr(str(self.vault)), (self.vault / HERMES).read_text(encoding='utf-8'))
        self.assertEqual((self.vault / 'proof.md').read_text(encoding='utf-8'), 'Synthetic user note.\n')
        # The record now exists, so the ordinary install path needs no flag again.
        again = self.installer(self.vault, self.state)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertNotIn('adopted_machine_files', json.loads(again.stdout))
        removed = self.installer(self.vault, self.state, '--uninstall')
        self.assertEqual(removed.returncode, 0, removed.stderr)
        for name, content in foreign.items():
            self.assertEqual((self.vault / name).read_bytes(), content, name)

    def test_rollback_after_a_finished_adoption_returns_the_previous_bytes(self):
        result = self.installer(self.vault, self.state, FLAG)
        self.assertEqual(result.returncode, 0, result.stderr)
        # The pin now names this machine's state, so the installed entry point finds the backup.
        undone = run_python(self.vault / 'beyin.py', ['rollback'], self.vault, self.env)
        self.assertEqual(undone.returncode, 0, undone.stderr)
        self.assertEqual(snapshot(self.vault), self.before)

    def test_one_user_line_in_a_generated_file_is_refused(self):
        path = self.vault / OMP
        path.write_bytes(path.read_bytes() + b'// kullanicinin kendi satiri\n')
        self.before = snapshot(self.vault)
        message = self.refused(self.installer(self.vault, self.state, FLAG))
        self.assertIn('Unmanaged file conflict ' + OMP, message)
        report = self.installer(self.vault, self.state, '--plan', FLAG)
        self.assertEqual(report.returncode, 1, 'The plan must refuse as the install does')

    def test_another_releases_layout_is_refused(self):
        path = self.vault / HERMES
        older = path.read_text(encoding='utf-8').replace(
            'Hermes plugin shim for Beyin V3; the implementation lives in the vault.',
            'Hermes plugin shim for Beyin V3 (older synthetic release layout).')
        self.assertNotEqual(older, path.read_text(encoding='utf-8'))
        path.write_text(older, encoding='utf-8', newline='\n')
        self.before = snapshot(self.vault)
        self.assertIn('Unmanaged file conflict ' + HERMES, self.refused(self.installer(self.vault, self.state, FLAG)))

    def test_unrecorded_file_outside_the_supported_generators_is_refused(self):
        path = self.vault / '.claude/scripts/beyin_v3_hook.py'
        path.write_bytes(path.read_bytes() + b'# synthetic local change\n')
        self.before = snapshot(self.vault)
        message = self.refused(self.installer(self.vault, self.state, FLAG))
        self.assertIn('Unmanaged file conflict .claude/scripts/beyin_v3_hook.py', message)

    def test_symlink_at_the_target_or_on_the_way_is_refused(self):
        for case in ('file', 'folder'):
            with self.subTest(case=case):
                vault = self.vault.parent / ('Linked ' + case)
                shutil.copytree(self.vault, vault, symlinks=True)
                target = vault / OMP
                try:
                    if case == 'file':
                        stock = vault / 'stock-copy.ts'
                        target.replace(stock)
                        target.symlink_to(stock)
                    else:
                        moved = vault / 'moved-hooks'
                        target.parent.replace(moved)
                        target.parent.symlink_to(moved, target_is_directory=True)
                except OSError as exc:
                    self.skipTest('symlinks unavailable: ' + str(exc))
                before = snapshot(vault)
                for arguments in (('--plan', FLAG), (FLAG,)):
                    self.assert_link_refused(self.installer(vault, self.state, *arguments))
                    self.assertEqual(snapshot(vault), before)

    def test_symlink_to_current_stock_is_refused(self):
        # Install once at the destination so the OMP bytes already match the plan.
        first = self.installer(self.vault, self.state, FLAG)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.state = self.state.parent / 'empty state'
        target = self.vault / OMP
        stock = target.with_name('stock-copy.ts')
        target.replace(stock)
        try:
            target.symlink_to(stock)
        except OSError as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.assert_link_refused(self.installer(self.vault, self.state, '--plan', FLAG))

    def assert_link_refused(self, result):
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('Unmanaged file conflict ' + OMP + ' (symlink or junction path rejected)',
                      json.loads(result.stderr)['message'])
        self.assertFalse((self.state / 'v3-install.json').exists())
        self.assertFalse((self.state / 'update-journal.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows junction test')
    def test_windows_junction_on_the_way_is_refused_while_the_stock_copy_is_listed(self):
        # The same stock bytes, once in a plain folder and once behind a real junction (Python 3.11
        # has no os.path.isjunction; the lstat reparse tag still sees it).
        plain = self.installer(self.vault, self.state, '--plan', FLAG)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertIn(OMP, json.loads(plain.stdout)['adopt'])
        vault = self.vault.parent / 'Junction vault'
        shutil.copytree(self.vault, vault, symlinks=True)
        folder = (vault / OMP).parent
        moved = vault.parent / 'junction target'
        folder.replace(moved)
        done = subprocess.run(['cmd', '/c', 'mklink', '/J', str(folder), str(moved)], env=self.env,
                              capture_output=True, timeout=10)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.addCleanup(lambda: os.rmdir(folder))
        before, target = snapshot(vault), snapshot(moved)
        for arguments in (('--plan', FLAG), (FLAG,)):
            with self.subTest(arguments=arguments):
                self.assert_link_refused(self.installer(vault, self.state, *arguments))
                self.assertEqual(snapshot(vault), before)
                self.assertEqual(snapshot(moved), target)

    def test_a_reparse_point_on_the_way_is_refused_before_the_file_is_read(self):
        # What a junction looks like to lstat on Windows, on any platform and Python version.
        installer, folder = load_installer(), (self.vault / OMP).parent
        lstat, read_bytes, read = Path.lstat, Path.read_bytes, []

        def fake_lstat(path):
            if path == folder:
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0xA0000003)
            return lstat(path)

        def recorded(path):
            read.append(path)
            return read_bytes(path)

        with patch.dict(os.environ, self.env, clear=True), patch.object(Path, 'lstat', fake_lstat), \
                patch.object(Path, 'read_bytes', recorded):
            for plan_only in (True, False):
                with self.subTest(plan_only=plan_only):
                    with self.assertRaisesRegex(ValueError, re.escape(OMP + ' (symlink or junction path rejected)')):
                        installer.install(self.vault, self.state, version=VERSION, plan_only=plan_only,
                                          adopt_foreign=True)
        self.assertNotIn(self.vault / OMP, read)
        self.assertEqual(snapshot(self.vault), self.before)
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_a_link_that_appears_after_the_plan_is_refused_at_apply_time(self):
        installer = load_installer()
        check = installer.linked_machine_file

        def appears_later(vault, name):
            # The plan saw a plain folder; the apply-time check sees a link.
            callers = {frame.name for frame in traceback.extract_stack(limit=4)}
            return 'verify_adoption' in callers or check(vault, name)

        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(installer, 'linked_machine_file', appears_later):
            with self.assertRaisesRegex(ValueError, 'symlink or junction path rejected'):
                installer.install(self.vault, self.state, version=VERSION, adopt_foreign=True)
        self.assertEqual(snapshot(self.vault), self.before)
        self.assertFalse((self.state / 'v3-install.json').exists())
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_user_edit_after_classification_is_refused(self):
        installer = load_installer()
        classify = installer.foreign_machine_file
        path = self.vault / OMP
        edited = path.read_bytes() + b'// User edit from another editor.\n'

        def classify_then_edit(name, planned, current):
            result = classify(name, planned, current)
            if name == OMP and result:
                path.write_bytes(edited)
            return result

        with patch.dict(os.environ, self.env, clear=True), \
                patch.object(installer, 'foreign_machine_file', classify_then_edit):
            with self.assertRaisesRegex(ValueError, 'changed during adoption'):
                installer.install(self.vault, self.state, version=VERSION, adopt_foreign=True)
        self.assertEqual(path.read_bytes(), edited)
        self.assertFalse((self.state / 'v3-install.json').exists())
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_interrupted_adoption_rolls_back_to_the_previous_bytes_or_resumes(self):
        installer = load_installer()
        replace, calls = os.replace, []

        def crash(source, destination):
            calls.append(destination)
            if len(calls) == 6:
                raise OSError('Synthetic interruption during adoption')
            return replace(source, destination)

        with patch.dict(os.environ, self.env, clear=True), patch('os.replace', side_effect=crash):
            with self.assertRaises(OSError):
                installer.install(self.vault, self.state, version=VERSION, adopt_foreign=True)
        self.assertTrue((self.state / 'update-journal.json').exists())
        self.assertNotEqual(snapshot(self.vault), self.before, 'The interruption must land mid-transaction')
        spec = importlib.util.spec_from_file_location('beyin_adopt_test_updater',
                                                      ROOT / 'template/.claude/scripts/beyin_v3_update.py')
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        with patch.dict(os.environ, self.env, clear=True):
            updater.rollback(self.vault, self.state)
        self.assertEqual(snapshot(self.vault), self.before)
        self.assertFalse((self.state / 'v3-install.json').exists())
        # The same interruption, finished instead of undone: the installer resumes its own journal.
        calls.clear()
        with patch.dict(os.environ, self.env, clear=True), patch('os.replace', side_effect=crash):
            with self.assertRaises(OSError):
                installer.install(self.vault, self.state, version=VERSION, adopt_foreign=True)
        resumed = self.installer(self.vault, self.state)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertTrue(json.loads(resumed.stdout).get('install_resumed'))
        self.assertIn(repr(str(self.vault)), (self.vault / HERMES).read_text(encoding='utf-8'))
        self.assertFalse((self.state / 'update-journal.json').exists())


class MachineFileShapeTest(unittest.TestCase):
    """The shapes the subprocess tests cannot reach on one platform: the PowerShell command form,
    the pinned interpreter, and paths that need quoting."""

    @classmethod
    def setUpClass(cls):
        cls.installer = load_installer()

    def stock(self, name, here, there):
        temp = tempfile.TemporaryDirectory(prefix='v3-adopt-shape-')
        self.addCleanup(temp.cleanup)
        vault = Path(temp.name).resolve()
        (vault / name).parent.mkdir(parents=True, exist_ok=True)
        (vault / name).write_bytes(there)
        return self.installer.foreign_machine_file(name, here, there)

    def test_command_argv_round_trips_both_forms(self):
        for argv in (['/usr/bin/python3', '/vault/.claude/scripts/beyin_v3_kiro.py', '--event', 'Stop'],
                     ["C:/Users/it's me/py thon.exe", 'D:/Kasa ‘özel’/beyin.py', 'update'],
                     ['/opt/a b/python', "/v/it's; $(x) `y`/beyin.py", 'update']):
            posix, windows = self.installer.commands(argv)
            self.assertEqual(self.installer.command_argv(posix), argv)
            self.assertEqual(self.installer.command_argv(windows), argv)
        _, windows = self.installer.commands(['python', 'beyin.py', 'update'])
        self.assertIsNone(self.installer.command_argv(windows.replace('powershell.exe', 'pwsh-other.exe')))
        self.assertIsNone(self.installer.command_argv(windows + ' -NoLogo'))
        self.assertIsNone(self.installer.command_argv('python  beyin.py update'))
        self.assertIsNone(self.installer.command_argv('python beyin.py update; rm -rf x'.replace('; ', "';' ")))

    def kiro(self, python, vault, state, form, timeout=10, extra=None):
        hooks = []
        for event in ('SessionStart', 'Stop'):
            command = self.installer.commands([python, vault + '/.claude/scripts/beyin_v3_kiro.py', '--vault', vault,
                                               '--state', state, '--event', event])[form]
            hooks.append({'name': 'Beyin ' + event, 'trigger': event,
                          'action': {'type': 'command', 'command': command}, 'timeout': timeout})
        if extra:
            hooks.append(extra)
        return self.installer.jbytes({'version': 'v1', 'hooks': hooks})

    def test_kiro_hooks_match_across_machines_in_either_command_form(self):
        name = '.kiro/hooks/beyin-v3.json'
        here = self.kiro('/usr/bin/python3', '/home/a/Kasa', '/home/a/state', 0)
        self.assertTrue(self.stock(name, here, self.kiro('/opt/py/bin/python3', '/Users/b/My Vault', '/Users/b/st', 0)))
        self.assertTrue(self.stock(name, here, self.kiro('C:/Py/python.exe', 'C:/Users/b/Kasa', 'C:/st', 1)))
        self.assertFalse(self.stock(name, here, self.kiro('/p', '/v', '/s', 0, timeout=25)))
        self.assertFalse(self.stock(name, here, self.kiro('/p', '/v', '/s', 0, extra={'name': 'user-owned'})))
        reformatted = json.dumps(json.loads(self.kiro('/p', '/v', '/s', 0))).encode()
        self.assertFalse(self.stock(name, here, reformatted))
        # An adapter that is not this vault's own is someone else's command.
        other = self.kiro('/p', '/v', '/s', 0).replace(b'/v/.claude/scripts/beyin_v3_kiro.py', b'/tmp/evil.py', 1)
        self.assertFalse(self.stock(name, here, other))

    def test_pinned_interpreter_and_vault_lines(self):
        template = ('const PYTHON = process.env.BEYIN_PYTHON || {python}\n'
                    'const VAULT = process.env.BEYIN_VAULT || {vault}\nconst TIMEOUT = 6000\n')
        name = OMP
        here = template.format(python=json.dumps('/usr/bin/python3'), vault=json.dumps('/home/a/Kasa')).encode()
        there = template.format(python=json.dumps('C:\\Py "3"\\python.exe'), vault=json.dumps('/Users/b/Kasa')).encode()
        self.assertTrue(self.stock(name, here, there))
        self.assertTrue(self.stock(name, here, there.replace(b'\n', b'\r\n')))
        self.assertFalse(self.stock(name, here, there.replace(b'6000', b'20000')))
        self.assertFalse(self.stock(name, here, there + b'const VAULT = process.env.BEYIN_VAULT || "/x"\n'))
        code = template.format(python='process.env.HOME + "/python"', vault=json.dumps('/Users/b/Kasa')).encode()
        self.assertFalse(self.stock(name, here, code))
        self.assertFalse(self.stock('notes/beyin-v3.ts', here, there))

    def test_launchers(self):
        tail = '\nbeyin_update_exit=$?\nexit "$beyin_update_exit"\n'
        def shell(python, vault):
            return ('#!/bin/sh\n' + self.installer.commands([python, vault + '/beyin.py', 'update'])[0] + tail).encode()
        name = 'Beyni Güncelle.command'
        here = shell('/usr/bin/python3', '/home/a/Kasa')
        self.assertTrue(self.stock(name, here, shell('/opt/py thon/python3', "/Users/b/it's a vault")))
        self.assertFalse(self.stock(name, here, shell('/p', '/v').replace(b'update', b'rollback')))
        self.assertFalse(self.stock(name, here, shell('/p', '/v').replace(b'/v/beyin.py', b'/v/other.py')))
        self.assertFalse(self.stock(name, here, shell('/p', '/v') + b'echo extra\n'))
        def cmd(python, vault):
            line = self.installer.commands([python, vault + '\\beyin.py', 'update'])[1]
            line = line.replace('powershell.exe', '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"', 1)
            return ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n' + line +
                    '\r\nset "BEYIN_UPDATE_EXIT=%errorlevel%"\r\npause\r\nexit /b %BEYIN_UPDATE_EXIT%\r\n').encode('ascii')
        here = cmd('C:\\Py\\python.exe', 'C:\\Users\\a\\Kasa')
        self.assertTrue(self.stock('Beyni Guncelle.cmd', here, cmd('D:\\P y\\python.exe', 'D:\\Kasa')))
        self.assertFalse(self.stock('Beyni Guncelle.cmd', here, cmd('D:\\p.exe', 'D:\\Kasa').replace(b'pause', b'del x')))

    def test_runtime_pin(self):
        name = '.beyin-runtime.json'
        here = self.installer.jbytes({'state': '/home/a/state', 'schema': 1})
        self.assertTrue(self.stock(name, here, self.installer.jbytes({'state': 'C:\\Users\\b\\state', 'schema': 1})))
        self.assertFalse(self.stock(name, here, self.installer.jbytes({'state': '/s', 'schema': 2})))
        self.assertFalse(self.stock(name, here, self.installer.jbytes({'state': '/s', 'schema': 1, 'extra': True})))
        self.assertFalse(self.stock(name, here, self.installer.jbytes({'state': ['/s'], 'schema': 1})))
        self.assertFalse(self.stock(name, here, b'{"state":"\\ud800","schema":1}'))
        self.assertFalse(self.stock(name, here, b'[' * 2000 + b']' * 2000))


if __name__ == '__main__':
    unittest.main()
