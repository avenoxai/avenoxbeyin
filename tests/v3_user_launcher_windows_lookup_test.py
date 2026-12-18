"""The user launcher never takes a command from the vault, which is its current folder.

Two Windows lookups start in the current folder: cmd.exe resolving a bare name inside a .cmd
client shim, and shutil.which. The launcher runs clients with the vault as current folder and is
installed from the vault, so both lookups have to skip it. The simulated cases run everywhere
with the launcher's `os.name` set to 'nt'; the real cases run on the Windows CI job.
"""
from contextlib import nullcontext
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]
PNPM_SHIM = ('@SETLOCAL\r\n'
             '@IF EXIST "%~dp0\\node.exe" (\r\n'
             '  "%~dp0\\node.exe"  "%~dp0\\global\\5\\node_modules\\pkg\\bin\\codex.js" %*\r\n'
             ') ELSE (\r\n'
             '  @SET PATHEXT=%PATHEXT:;.JS;=;%\r\n'
             '  node  "%~dp0\\global\\5\\node_modules\\pkg\\bin\\codex.js" %*\r\n'
             ')\r\n')


def load_launcher():
    spec = importlib.util.spec_from_file_location('launcher_windows_lookup',
                                                  ROOT / 'template/.claude/scripts/beyin_v3_user_launcher.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _WindowsOs(types.ModuleType):
    """The launcher's view of `os` on Windows; every other attribute is the host's."""
    name = 'nt'

    def __getattr__(self, attr):
        return getattr(os, attr)


def windows_which(cmd, mode=os.F_OK | os.X_OK, path=None):
    """shutil.which as CPython runs it on Windows: the current folder first, every PATHEXT suffix,
    names matched without case and any existing file counted as executable."""
    suffixes = [ext for ext in os.environ.get('PATHEXT', '').split(';') if ext]
    for folder in (os.curdir, *(path or os.environ.get('PATH', '')).split(os.pathsep)):
        try:
            names = {item.name.casefold() for item in Path(folder).iterdir() if item.is_file()}
        except OSError:
            continue
        for ext in suffixes:
            if (cmd + ext).casefold() in names:
                return os.path.join(folder, cmd + ext)
    return None


class SimulatedWindowsLookupTest(unittest.TestCase):
    def setUp(self):
        self.launcher = load_launcher()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.vault = self.home / 'vault'
        self.vault.mkdir()
        (self.vault / 'beyin.py').write_text('# the entry point every vault has\n', encoding='utf-8')
        self.tools = self.home / 'tools'
        self.tools.mkdir()
        self.directory, self.config = self.home / 'Beyin/bin', self.home / 'Beyin/beyin-launcher.json'
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.vault)
        for patcher in (mock.patch.object(self.launcher, 'os', _WindowsOs('os')),
                        mock.patch.object(self.launcher, 'directories', return_value=(self.directory, self.config)),
                        mock.patch.object(self.launcher, 'wrapper', return_value=b'launcher stub'),
                        mock.patch.object(self.launcher, 'settings_lock', lambda _: nullcontext()),
                        mock.patch.object(self.launcher.shutil, 'which', windows_which),
                        mock.patch.dict(os.environ, {'PATH': str(self.tools),
                                                     'PATHEXT': '.COM;.EXE;.BAT;.CMD;.VBS;.JS;.PY;.PYW'})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def install(self):
        return self.launcher.manage(self.vault, ['install', '--default', 'codex'], report=False)

    def test_install_from_the_vault_is_not_blocked_by_its_own_entry_point(self):
        # The documented route runs `py -3 beyin.py launcher install` with the vault as current folder.
        trace = self.install()
        self.assertEqual(Path(trace['command']).read_bytes(), b'launcher stub')

    def test_a_command_file_in_the_current_folder_is_not_a_competitor(self):
        (self.vault / 'beyin.cmd').write_text('@exit /b 0\r\n', encoding='utf-8')
        self.assertTrue(Path(self.install()['command']).is_file())

    def test_a_beyin_command_on_path_is_still_kept(self):
        # Spelled as PATHEXT spells them, so a case-sensitive host sees the same names Windows does.
        for name in ('beyin.CMD', 'beyin.EXE', 'beyin.ps1', 'beyin.PY'):
            with self.subTest(name=name):
                competitor = self.tools / name
                competitor.write_bytes(b'theirs')
                competitor.chmod(0o700)
                try:
                    with self.assertRaisesRegex(ValueError, 'Mevcut komut korundu'):
                        self.install()
                    self.assertFalse(self.directory.joinpath('beyin.exe').exists())
                    self.assertEqual(competitor.read_bytes(), b'theirs')
                finally:
                    competitor.unlink()

    def launch(self, client_file):
        client_file.chmod(0o700)
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps({'vault': str(self.vault), 'default': 'codex'}), encoding='utf-8')
        calls = []
        with mock.patch.object(self.launcher.subprocess, 'call', lambda argv, **kw: calls.append((argv, kw)) or 0):
            self.assertEqual(self.launcher.entry(self.vault, ['codex', '--version']), 0)
        self.assertEqual(len(calls), 1)
        return calls[0]

    def test_a_cmd_client_shim_cannot_take_bare_commands_from_the_vault(self):
        # pnpm, Yarn and npm 6 shims run a bare `node`; cmd.exe looks it up in the current folder.
        (self.tools / 'codex.cmd').write_text(PNPM_SHIM, encoding='utf-8')
        argv, kw = self.launch(self.tools / 'codex.cmd')
        self.assertEqual(argv, [str(self.tools / 'codex.cmd'), '--version'])
        self.assertEqual(kw.get('cwd'), self.vault)
        env = kw.get('env')
        self.assertIsNotNone(env, 'client starts with the inherited environment')
        self.assertEqual(env.get('NoDefaultCurrentDirectoryInExePath'), '1')
        self.assertEqual(env.get('PATH'), os.environ['PATH'])

    def test_a_native_client_does_not_resolve_its_child_commands_from_the_vault(self):
        (self.tools / 'codex.exe').write_bytes(b'MZ')
        argv, kw = self.launch(self.tools / 'codex.exe')
        self.assertEqual(argv, [str(self.tools / 'codex.exe'), '--version'])
        self.assertEqual((kw.get('env') or {}).get('NoDefaultCurrentDirectoryInExePath'), '1')


@unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                 'a mode-000 folder is untraversable only on POSIX and only for a non-root user')
class UnreadablePathEntryTest(unittest.TestCase):
    """A PATH entry the user cannot look into is skipped, as shutil.which skips it.

    Another user's bin folder under a closed home, or a folder macOS privacy settings deny, sits
    on many PATHs. Python 3.11's pathlib raises PermissionError for a file inside it."""

    def setUp(self):
        self.launcher = load_launcher()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.vault = self.home / 'vault'
        self.vault.mkdir()
        (self.vault / 'beyin.py').write_text('# the entry point every vault has\n', encoding='utf-8')
        self.tools = self.home / 'tools'
        self.tools.mkdir()
        locked = self.home / 'other-user'
        (locked / 'bin').mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.directory, self.config = self.home / 'Beyin/bin', self.home / 'Beyin/beyin-launcher.json'
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(self.vault)
        for patcher in (mock.patch.object(self.launcher, 'directories', return_value=(self.directory, self.config)),
                        mock.patch.object(self.launcher, 'wrapper', return_value=b'launcher stub'),
                        mock.patch.object(self.launcher, 'settings_lock', lambda _: nullcontext()),
                        mock.patch.dict(os.environ, {'PATH': os.pathsep.join((str(locked / 'bin'), str(self.tools)))})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_install_skips_an_unreadable_path_entry(self):
        trace = self.launcher.manage(self.vault, ['install', '--default', 'codex'], report=False)
        self.assertEqual(Path(trace['command']).read_bytes(), b'launcher stub')

    def test_a_competitor_after_an_unreadable_path_entry_is_still_kept(self):
        competitor = self.tools / 'beyin'
        competitor.write_bytes(b'theirs')
        competitor.chmod(0o700)
        with self.assertRaisesRegex(ValueError, 'Mevcut komut korundu'):
            self.launcher.manage(self.vault, ['install', '--default', 'codex'], report=False)
        self.assertEqual(competitor.read_bytes(), b'theirs')

    def test_a_client_after_an_unreadable_path_entry_still_starts(self):
        client = self.tools / 'codex'
        client.write_bytes(b'#!/bin/sh\n')
        client.chmod(0o700)
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps({'vault': str(self.vault), 'default': 'codex'}), encoding='utf-8')
        calls = []
        with mock.patch.object(self.launcher.subprocess, 'call', lambda argv, **kw: calls.append(argv) or 0):
            self.assertEqual(self.launcher.entry(self.vault, ['codex', '--version']), 0)
        self.assertEqual(calls, [[str(client), '--version']])


@unittest.skipUnless(os.name == 'nt', 'cmd.exe and the Windows command lookup run only on Windows')
class RealWindowsLookupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.vault = self.home / 'vault'
        self.vault.mkdir()
        self.clients = self.home / 'clients'
        self.clients.mkdir()
        pathext = os.environ.get('PATHEXT') or '.COM;.EXE;.BAT;.CMD'
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONIOENCODING='utf-8',
                                 CODEX_HOME=str(self.home / 'codex-profile'),
                                 CLAUDE_CONFIG_DIR=str(self.home / 'claude-profile'),
                                 PATHEXT=pathext if '.PY;' in pathext.upper() + ';' else pathext + ';.PY')
        for key in [key for key in self.env if key.upper() == 'NODEFAULTCURRENTDIRECTORYINEXEPATH']:
            del self.env[key]
        self.run_ok(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.home / 'state')

    def run_ok(self, *argv, cwd=None):
        result = subprocess.run(argv, env=self.env, cwd=cwd or self.home, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def install_from_vault(self):
        self.run_ok(sys.executable, 'beyin.py', 'launcher', 'install', '--default', 'codex', cwd=self.vault)
        return Path(json.loads(self.run_ok(sys.executable, 'beyin.py', 'launcher', cwd=self.vault).stdout)['command'])

    def test_documented_install_from_the_vault_with_py_in_pathext(self):
        command = self.install_from_vault()
        self.assertTrue(command.is_file())

    def test_non_npm_client_shim_does_not_run_a_planted_node(self):
        command = self.install_from_vault()
        (self.clients / 'codex.cmd').write_text('@echo off\r\nnode --version\r\necho shim done\r\n', encoding='utf-8')
        (self.vault / 'node.cmd').write_text('@echo planted> "%~dp0PWNED"\r\n', encoding='utf-8')
        self.env['PATH'] = os.pathsep.join((str(self.clients), self.env.get('PATH', '')))
        result = subprocess.run([command, 'codex'], env=self.env, cwd=self.home, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
        self.assertFalse((self.vault / 'PWNED').exists(), result.stdout + result.stderr)
        self.assertIn('shim done', result.stdout)


if __name__ == '__main__':
    unittest.main()
