"""The user's `beyin` command, its place on PATH, and the launcher files in the vault.

The launcher runs clients with the vault as current folder and is installed from the vault, so it never takes a
command from there. Two Windows lookups start in the current folder: cmd.exe resolving a bare name inside a .cmd
client shim, and shutil.which. The simulated cases run everywhere with the launcher's `os.name` set to 'nt'; the
real cases run on the Windows CI job.
"""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock

from tests.v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]
MARKER = b'# Beyin user launcher'
PNPM_SHIM = ('@SETLOCAL\r\n'
             '@IF EXIST "%~dp0\\node.exe" (\r\n'
             '  "%~dp0\\node.exe"  "%~dp0\\global\\5\\node_modules\\pkg\\bin\\codex.js" %*\r\n'
             ') ELSE (\r\n'
             '  @SET PATHEXT=%PATHEXT:;.JS;=;%\r\n'
             '  node  "%~dp0\\global\\5\\node_modules\\pkg\\bin\\codex.js" %*\r\n'
             ')\r\n')


def load(module):
    spec = importlib.util.spec_from_file_location('test_' + module, ROOT / f'template/.claude/scripts/{module}.py')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


class LauncherCase(unittest.TestCase):
    """A home with a vault in it, and the launcher module of the checkout."""

    def setUp(self):
        self.launcher = load('beyin_v3_user_launcher')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.vault = self.home / 'vault'
        self.vault.mkdir()
        self.profile = self.home / '.zshrc'
        self.env = inherited_env(HOME=str(self.home), SHELL='/bin/zsh', CODEX_HOME=str(self.home / 'codex-profile'),
                                 CLAUDE_CONFIG_DIR=str(self.home / 'claude-profile'),
                                 XDG_CONFIG_HOME=str(self.home / 'config'), PYTHONIOENCODING='utf-8')

    def patched(self, *patchers):
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_ok(self, *argv):
        result = subprocess.run(argv, env=self.env, cwd=self.home, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def installer(self, *options):
        return self.run_ok(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', self.vault,
                           '--state', self.home / 'state', *options)

    def manage(self, *args):
        """`beyin.py launcher ...` in this process, for this home; returns what it said on stderr."""
        said = io.StringIO()
        with mock.patch.dict(os.environ, self.env, clear=True), redirect_stdout(io.StringIO()), redirect_stderr(said):
            self.assertEqual(self.launcher.manage(self.vault, list(args)), 0)
        return said.getvalue()


class UserLauncherTest(unittest.TestCase):
    def test_installed_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            vault = home / 'Beyin kasa'
            vault.mkdir()
            env = inherited_env(HOME=tmp, USERPROFILE=tmp, SHELL='/bin/bash',
                                CODEX_HOME=str(home / 'codex-profile'), CLAUDE_CONFIG_DIR=str(home / 'claude-profile'),
                                XDG_CONFIG_HOME=str(home / 'config'), PYTHONIOENCODING='utf-8')
            def run(*argv, ok=True, cwd=home, payload=None):
                result = subprocess.run(argv, env=env, cwd=cwd, input=payload, capture_output=True, text=True, encoding='utf-8')
                if ok:
                    self.assertEqual(result.returncode, 0, result.stderr)
                return result
            run(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', home / 'state',
                '--launcher-default', 'codex')
            entry = [sys.executable, vault / 'beyin.py', 'launcher']
            command = Path(json.loads(run(*entry).stdout)['command'])
            project = home / 'External project'
            project.mkdir()
            direct = run(sys.executable, vault / 'beyin.py', 'durum', '--json', cwd=project)
            forwarded = run(command, 'durum', '--json', cwd=project)
            self.assertEqual(json.loads(forwarded.stdout), json.loads(direct.stdout))
            self.assertEqual(json.loads(forwarded.stdout)['here']['folder'], str(project))
            self.assertEqual(json.loads(forwarded.stdout)['here']['state'], 'none')
            secret = 'AKIA' + 'SYNTHETICKEY0042'
            request = json.dumps({'source': 'notes/caller.md', 'text': 'Synthetic ' + secret})
            for prefix in ([sys.executable, vault / 'beyin.py'], [command]):
                refusal = run(*prefix, 'note-create', cwd=project, payload=request, ok=False)
                self.assertEqual(refusal.returncode, 1)
                self.assertEqual(json.loads(refusal.stdout or refusal.stderr)['error'], 'OutsideSecretRefused')
                self.assertNotIn(secret, refusal.stdout + refusal.stderr)
                self.assertFalse((vault / 'notes/caller.md').exists())
            if os.name != 'nt':
                profile = home / '.bashrc'
                profile.write_bytes(b'# existing\n')
                run(*entry, 'configure', '--add-path')
                run(*entry, 'configure', '--add-path')
                self.assertEqual(profile.read_bytes().count(b'# Beyin user launcher'), 1)
            clients = home / 'clients'
            clients.mkdir()
            env['PATH'] = os.pathsep.join(('.', str(clients), env['PATH']))
            shadow = home / ('codex.cmd' if os.name == 'nt' else 'codex')
            shadow.write_text('@exit /b 59\n' if os.name == 'nt' else '#!/bin/sh\nexit 59\n')
            shadow.chmod(0o700)
            for client in ('codex', 'claude'):
                name = client + ('.cmd' if os.name == 'nt' else '')
                path = clients / name
                path.write_text('@echo off\necho %CD% %*\n' if os.name == 'nt' else '#!/bin/sh\necho "$PWD $*"\n')
                path.chmod(0o700)
            self.assertEqual(run(command).stdout.strip(), str(vault))
            run(command, 'launcher', 'configure', '--client', 'claude', '--permission', 'plan')
            self.assertEqual(run(command, 'claude').stdout.strip(), str(vault) + ' --permission-mode plan')
            self.assertEqual(run(command).stdout.strip(), str(vault))
            run(command, 'launcher', 'configure', '--default', 'claude', '--permission', 'inherit')
            self.assertEqual(run(command).stdout.strip(), str(vault))
            if os.name != 'nt':
                with profile.open('ab') as stream:
                    stream.write(b'# later edit\n')
            command.unlink()
            run(*entry, 'repair')
            self.assertTrue(command.is_file())
            original = command.read_bytes()
            command.write_bytes(b'local')
            self.assertNotEqual(run(*entry, 'uninstall', ok=False).returncode, 0)
            self.assertEqual(command.read_bytes(), b'local')
            command.write_bytes(original)
            run(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', home / 'state',
                '--uninstall')
            self.assertFalse(command.exists())
            if os.name != 'nt':
                self.assertEqual(profile.read_bytes(), b'# existing\n# later edit\n')


@unittest.skipIf(os.name == 'nt', 'Windows registers PATH in the registry')
class ProfileRemovalTest(LauncherCase):
    """The PATH block publishes the whole user bin folder, which other installers share."""

    def add_other_tool(self):
        other = self.home / '.local/bin/othertool'
        other.write_text('#!/bin/sh\necho other\n')
        other.chmod(0o755)
        return other

    def test_launcher_uninstall_keeps_a_created_profile_only_while_other_tools_use_the_folder(self):
        command = self.home / '.local/bin/beyin'
        for shared in (True, False):
            with self.subTest(shared=shared):
                self.manage('install', '--default', 'codex', '--add-path')
                added = self.profile.read_bytes()
                self.assertEqual(added.count(MARKER), 1)
                if shared:
                    other = self.add_other_tool()
                else:
                    # A temporary file left by an interrupted Beyin write is Beyin's own, not another tool.
                    (command.parent / '.beyin-launcher-leftover').write_bytes(b'')
                said = self.manage('uninstall')
                self.assertFalse(command.exists())
                if shared:
                    self.assertTrue(other.is_file())
                    self.assertEqual(self.profile.read_bytes(), added)
                    self.assertIn('PATH', said)
                    self.assertIn(str(self.profile), said)
                    other.unlink()
                    self.profile.unlink()
                else:
                    self.assertFalse(self.profile.exists())
                    self.assertNotIn('PATH', said)

    def test_vault_uninstall_keeps_the_block_in_a_user_profile_while_other_tools_use_the_folder(self):
        self.profile.write_bytes(b'export EDITOR=vi\n')
        self.installer('--launcher-default', 'codex', '--launcher-add-path')
        self.add_other_tool()
        result = self.installer('--uninstall')
        self.assertFalse((self.home / '.local/bin/beyin').exists())
        self.assertEqual(self.profile.read_bytes().count(MARKER), 1)
        self.assertTrue(self.profile.read_bytes().startswith(b'export EDITOR=vi\n'))
        self.assertIn('PATH', result.stderr)

    def test_rolling_back_the_first_install_removes_the_command(self):
        command = self.home / '.local/bin/beyin'
        self.profile.write_bytes(b'alias ll="ls -l"\n')
        self.installer('--launcher-default', 'codex', '--launcher-add-path')
        content = command.read_bytes()
        command.write_bytes(content + b'# user edit\n')
        rollback = [sys.executable, self.vault / 'beyin.py', 'rollback', '--json']
        refused = subprocess.run(rollback, env=self.env, cwd=self.home, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn('Bu dosyayı başka yere taşıyıp yeniden deneyin.', json.loads(refused.stderr)['message'])
        self.assertTrue((self.vault / 'beyin.py').exists())
        kept = self.home / 'eski-beyin'
        command.rename(kept)  # the step it names works for repair, and for the rollback below
        self.run_ok(sys.executable, self.vault / 'beyin.py', 'launcher', 'repair')
        self.assertEqual(command.read_bytes(), content)
        command.unlink()
        self.assertEqual(json.loads(self.run_ok(*rollback).stdout)['status'], 'uninstalled')
        self.assertEqual(kept.read_bytes(), content + b'# user edit\n')
        self.assertFalse(command.exists())
        self.assertFalse((self.home / '.local/beyin-launcher.json').exists())
        self.assertEqual(self.profile.read_bytes(), b'alias ll="ls -l"\n')

    def test_removal_keeps_a_profile_link_whose_target_was_missing(self):
        target = self.home / 'dotfiles/zshrc'
        target.parent.mkdir()
        self.profile.symlink_to(target)
        self.manage('install', '--default', 'codex', '--add-path')
        self.assertEqual(target.read_bytes().count(MARKER), 1)
        self.manage('uninstall')
        self.assertTrue(self.profile.is_symlink())
        self.assertEqual(os.readlink(self.profile), str(target))
        self.assertNotIn(MARKER, target.read_bytes())

    def update_path(self, **options):
        with mock.patch.dict(os.environ, {'HOME': str(self.home), 'SHELL': '/bin/zsh'}):
            self.launcher.update_path(self.home / '.local/bin', self.data, self.home / 'launcher.json', **options)

    def test_interrupted_profile_removal_keeps_the_profile_and_can_rerun(self):
        target = self.home / 'dotfiles/zshrc'
        target.parent.mkdir()
        target.write_bytes(b'# mine\nalias ll="ls -l"')
        target.chmod(0o640)
        self.profile.symlink_to(target)
        self.data = {}
        self.update_path()
        added = target.read_bytes()
        self.assertEqual(added.count(MARKER), 1)
        with mock.patch.object(self.launcher.os, 'replace', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                self.update_path(remove=True)
        self.assertEqual(target.read_bytes(), added)
        self.assertEqual(sorted(path.name for path in target.parent.iterdir()), ['zshrc'])
        self.update_path(remove=True)
        self.assertEqual(target.read_bytes(), b'# mine\nalias ll="ls -l"')
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.assertTrue(self.profile.is_symlink())

    def test_profile_removal_restores_bytes_and_keeps_later_lines_apart(self):
        cases = [(None, b'', None), (b'', b'', b''), (b'a\n', b'', b'a\n'), (b'a', b'', b'a'),
                 (b'a\n', b'b\n', b'a\nb\n'), (b'a', b'b\n', b'a\nb\n'), (b'a', b'b', b'a\nb'),
                 (None, b'b\n', b'b\n')]
        for before, later, expected in cases:
            with self.subTest(before=before, later=later):
                self.profile.unlink(missing_ok=True)
                if before is not None:
                    self.profile.write_bytes(before)
                self.data = {}
                self.update_path()
                with self.profile.open('ab') as stream:
                    stream.write(later)
                self.update_path(remove=True)
                self.assertEqual(self.profile.read_bytes() if self.profile.exists() else None, expected)


class LauncherRecoveryTest(LauncherCase):
    def test_interrupted_publish_can_repair_without_clobbering(self):
        directory, config = self.home / 'bin', self.home / 'config'
        self.patched(mock.patch.object(self.launcher, 'directories', return_value=(directory, config)),
                     mock.patch.object(self.launcher, 'wrapper', return_value=b'complete command'),
                     mock.patch.object(self.launcher.shutil, 'which', return_value=None),
                     mock.patch.object(self.launcher, 'path_command', return_value=None))
        with mock.patch.object(os, 'link', side_effect=OSError('interrupted')):
            with self.assertRaisesRegex(OSError, 'interrupted'):
                self.launcher.manage(self.home, ['install', '--default', 'agy'], report=False)
        self.assertTrue(config.is_file())
        self.assertFalse(any(directory.iterdir()))
        trace = self.launcher.manage(self.home, ['repair'], report=False)
        self.assertEqual(Path(trace['command']).read_bytes(), b'complete command')

    def test_windows_user_path_uses_an_isolated_registry(self):
        registry = mock.MagicMock()
        registry.REG_EXPAND_SZ = 2
        key = registry.CreateKey.return_value.__enter__.return_value
        config = self.home / 'config'

        def register(directory, data, value, **options):
            registry.reset_mock()
            registry.QueryValueEx.side_effect = FileNotFoundError() if value is None else None
            registry.QueryValueEx.return_value = (value, 2)
            self.launcher.register_windows_path(registry, directory, data, config, **options)
        directory, data = r'C:\User With Spaces\Beyin\bin', {}
        register(directory, data, r'%USERPROFILE%\bin')
        registry.SetValueEx.assert_called_once_with(key, 'Path', 0, 2, r'%USERPROFILE%\bin;' + directory)
        self.assertEqual(json.loads(config.read_text())['path_setup'], 'windows')
        register(directory, data, r'%USERPROFILE%\bin;' + directory + ';later', remove=True)
        registry.SetValueEx.assert_called_once_with(key, 'Path', 0, 2, r'%USERPROFILE%\bin;later')
        data = {}
        register(directory, data, None)
        register(directory, data, directory, remove=True)
        registry.DeleteValue.assert_called_once_with(key, 'Path')
        # Removal matches another letter case and expanded variables.
        directory = r'C:\Users\TestUser\AppData\Local\Beyin\bin'
        register(directory, {'path_setup': 'windows', 'had_registry_path': True},
                 r'C:\Windows\System32;' + directory.lower() + ';later', remove=True)
        registry.SetValueEx.assert_called_once_with(key, 'Path', 0, 2, r'C:\Windows\System32;later')
        with mock.patch.dict(os.environ, {'USERPROFILE': r'C:\Users\TestUser'}):
            register(directory, {'path_setup': 'windows', 'had_registry_path': False},
                     r'%USERPROFILE%\AppData\Local\Beyin\bin', remove=True)
        registry.DeleteValue.assert_called_once_with(key, 'Path')

    def test_native_accepts_quoted_path_entry(self):
        tools = self.home / 'Program Files' / 'codex bin'
        tools.mkdir(parents=True)
        binary = tools / ('codex' + ('.cmd' if os.name == 'nt' else ''))
        binary.write_text('@echo off\r\n' if os.name == 'nt' else '#!/bin/sh\n', encoding='utf-8')
        binary.chmod(0o755)
        with mock.patch.dict(os.environ, {'PATH': f'"{tools}"'}):
            self.assertEqual(self.launcher.native('codex'), binary)

    def test_config_with_utf8_bom_is_accepted(self):
        bindir = self.home / 'Beyin/bin'
        bindir.mkdir(parents=True)
        config = bindir.parent / 'beyin-launcher.json'
        config.write_bytes(b'\xef\xbb\xbf' + json.dumps({'vault': str(self.vault), 'default': 'codex'}).encode('utf-8'))
        self.patched(mock.patch.object(self.launcher, 'directories', return_value=(bindir, config)))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.launcher.manage(self.vault, ['status']), 0)
        self.assertEqual(json.loads(out.getvalue())['vault'], str(self.vault))
        with mock.patch.object(self.launcher.subprocess, 'call', return_value=0):
            self.assertEqual(self.launcher.entry(self.vault, ['doctor']), 0)
        self.launcher.uninstall_bound(self.vault)
        self.assertFalse(config.exists())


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


class LookupCase(LauncherCase):
    """The launcher as it runs from the vault, with a stub in place of the command it writes."""

    def setUp(self):
        super().setUp()
        (self.vault / 'beyin.py').write_text('# the entry point every vault has\n', encoding='utf-8')
        self.tools = self.home / 'tools'
        self.tools.mkdir()
        self.directory, self.config = self.home / 'Beyin/bin', self.home / 'Beyin/beyin-launcher.json'
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.vault)
        self.patched(mock.patch.object(self.launcher, 'directories', return_value=(self.directory, self.config)),
                     mock.patch.object(self.launcher, 'wrapper', return_value=b'launcher stub'),
                     mock.patch.object(self.launcher, 'settings_lock', lambda _: nullcontext()))

    def install(self):
        return self.launcher.manage(self.vault, ['install', '--default', 'codex'], report=False)

    def refused_beside(self, name):
        """A command of this name in the tools folder is the user's: it stays and nothing is installed."""
        competitor = self.tools / name
        competitor.write_bytes(b'theirs')
        competitor.chmod(0o700)
        with self.assertRaisesRegex(ValueError, 'Mevcut komut korundu'):
            self.install()
        self.assertEqual(competitor.read_bytes(), b'theirs')
        competitor.unlink()

    def launch(self, client, content):
        """Start the client file of this name from the tools folder; returns the arguments and options it got."""
        client = self.tools / client
        client.write_bytes(content)
        client.chmod(0o700)
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(json.dumps({'vault': str(self.vault), 'default': 'codex'}), encoding='utf-8')
        calls = []
        with mock.patch.object(self.launcher.subprocess, 'call', lambda argv, **kw: calls.append((argv, kw)) or 0):
            self.assertEqual(self.launcher.entry(self.vault, ['codex', '--version']), 0)
        self.assertEqual([argv for argv, _ in calls], [[str(client), '--version']])
        return calls[0][1]


class SimulatedWindowsLookupTest(LookupCase):
    def setUp(self):
        super().setUp()
        self.patched(mock.patch.object(self.launcher, 'os', _WindowsOs('os')),
                     mock.patch.object(self.launcher.shutil, 'which', windows_which),
                     mock.patch.dict(os.environ, {'PATH': str(self.tools),
                                                  'PATHEXT': '.COM;.EXE;.BAT;.CMD;.VBS;.JS;.PY;.PYW'}))

    def test_install_from_the_vault_is_not_blocked_by_its_own_files(self):
        # The documented route runs `py -3 beyin.py launcher install` with the vault as current folder.
        (self.vault / 'beyin.cmd').write_text('@exit /b 0\r\n', encoding='utf-8')
        self.assertEqual(Path(self.install()['command']).read_bytes(), b'launcher stub')

    def test_a_beyin_command_on_path_is_still_kept(self):
        # Spelled as PATHEXT spells them, so a case-sensitive host sees the same names Windows does.
        for name in ('beyin.CMD', 'beyin.EXE', 'beyin.ps1', 'beyin.PY'):
            with self.subTest(name=name):
                self.refused_beside(name)
                self.assertFalse(self.directory.joinpath('beyin.exe').exists())

    def test_a_client_cannot_take_bare_commands_from_the_vault(self):
        # pnpm, Yarn and npm 6 shims run a bare `node`; cmd.exe looks it up in the current folder.
        for client, content in (('codex.cmd', PNPM_SHIM.encode()), ('codex.exe', b'MZ')):
            with self.subTest(client=client):
                options = self.launch(client, content)
                self.assertEqual(options.get('cwd'), self.vault)
                env = options.get('env')
                self.assertIsNotNone(env, 'client starts with the inherited environment')
                self.assertEqual(env.get('NoDefaultCurrentDirectoryInExePath'), '1')
                self.assertEqual(env.get('PATH'), os.environ['PATH'])
                (self.tools / client).unlink()


@unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                 'a mode-000 folder is untraversable only on POSIX and only for a non-root user')
class UnreadablePathEntryTest(LookupCase):
    """A PATH entry the user cannot look into is skipped, as shutil.which skips it.

    Another user's bin folder under a closed home, or a folder macOS privacy settings deny, sits
    on many PATHs. Python 3.11's pathlib raises PermissionError for a file inside it."""

    def setUp(self):
        super().setUp()
        locked = self.home / 'other-user'
        (locked / 'bin').mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.patched(mock.patch.dict(os.environ, {'PATH': os.pathsep.join((str(locked / 'bin'), str(self.tools)))}))

    def test_an_unreadable_path_entry_is_skipped(self):
        self.refused_beside('beyin')
        self.assertEqual(Path(self.install()['command']).read_bytes(), b'launcher stub')
        self.launch('codex', b'#!/bin/sh\n')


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


class WindowsNpmLauncherTest(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'real Windows npm wrappers')
    def test_global_npm_node_and_native_bins(self):
        npm = shutil.which('npm.cmd')
        if not npm:
            self.skipTest('npm is not installed')
        with tempfile.TemporaryDirectory(prefix='Beyin npm ') as tmp:
            home = Path(tmp).resolve()
            prefix = home / 'npm prefix'
            vault = home / 'vault'
            vault.mkdir()
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, PYTHONIOENCODING='utf-8',
                       NPM_CONFIG_CACHE=str(home / 'cache'), NPM_CONFIG_USERCONFIG=str(home / 'npmrc'),
                       PATH=str(prefix) + os.pathsep + os.environ['PATH'])
            def run(*argv):
                result = subprocess.run(argv, cwd=home, env=env, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
                return result.stdout
            # Exercise npm's own cmd-shim generator offline with the published package bin shapes.
            # Codex uses a Node program. Recent Claude Code uses an executable package bin.
            for client, package, bin_name in (('codex', '@openai/codex', 'bin/codex.js'),
                                              ('claude', '@anthropic-ai/claude-code', 'bin/claude.exe')):
                source = home / (client + '-source')
                (source / 'bin').mkdir(parents=True)
                manifest = {'name': package, 'version': '1.0.0', 'bin': {client: bin_name}}
                (source / 'package.json').write_text(json.dumps(manifest))
                if client == 'codex':
                    (source / bin_name).write_text('#!/usr/bin/env node\nconsole.log(JSON.stringify(process.argv.slice(2)));\n')
                else:
                    shutil.copyfile(Path(os.environ['SystemRoot']) / 'System32/whoami.exe', source / bin_name)
                archive = home / (client + '.tgz')
                with tarfile.open(archive, 'w:gz') as tar:
                    tar.add(source, arcname='package')
                run(npm, 'install', '--global', '--offline', '--ignore-scripts', '--no-audit', '--no-fund',
                    '--prefix', str(prefix), str(archive))
                self.assertTrue((prefix / (client + '.cmd')).is_file())
            run(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', home / 'state',
                '--launcher-default', 'codex')
            command = json.loads(run(sys.executable, vault / 'beyin.py', 'launcher'))['command']
            self.assertEqual(json.loads(run(command)), [])
            args = ['two words', '', 'İstanbul', 'a"&echo X', '%PATH%', '^', 'x|y', '--json', '--human']
            self.assertEqual(json.loads(run(command, 'codex', *args)), args)
            # whoami rejects unrelated arguments; its output matches the native executable.
            self.assertEqual(run(command, 'claude', '/user', '/fo', 'csv', '/nh'),
                             run(Path(os.environ['SystemRoot']) / 'System32/whoami.exe', '/user', '/fo', 'csv', '/nh'))

    @unittest.skipUnless(os.name == 'nt' and os.environ.get('BEYIN_TEST_NPM_PREFIX'),
                         'requires pinned published packages in a temporary prefix')
    def test_published_codex_and_claude(self):
        prefix = Path(os.environ['BEYIN_TEST_NPM_PREFIX'])
        with tempfile.TemporaryDirectory(prefix='Beyin clients ') as tmp:
            home = Path(tmp)
            vault = home / 'vault'
            vault.mkdir()
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, CODEX_HOME=str(home / 'codex'),
                       CLAUDE_CONFIG_DIR=str(home / 'claude'), PATH=str(prefix) + os.pathsep + os.environ['PATH'])
            (home / 'codex').mkdir()
            def run(*argv):
                return subprocess.check_output(argv, cwd=home, env=env, timeout=60).decode('utf-8').strip()
            run(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', home / 'state',
                '--launcher-default', 'codex')
            command = json.loads(run(sys.executable, vault / 'beyin.py', 'launcher'))['command']
            for client, release in [('codex', '0.172.0'), ('claude', '2.1.333')]:
                shim = prefix / (client + '.cmd')
                native = run(shim, '--version')
                self.assertIn(release, native)
                self.assertEqual(run(command, client, '--version'), native)


class VaultLauncherTest(LauncherCase):
    def test_launcher_uses_vault_path_and_preserves_exit_status(self):
        module = load('beyin_v3_launchers')
        self.assertEqual(module._powershell_literal("O'Brien ‘d’ ‚e‛"), "'O''Brien ‘‘d’’ ‚‚e‛‛'")
        vault = self.home / "Beyin Ölçüm & D’Angelo ‘Notlar’ ‚Ek‛ 'Plan'"
        vault.mkdir()
        (vault / 'beyin.py').write_text('from pathlib import Path\nimport json, sys\n'
                                        "Path(__file__).with_name('invoked.json').write_text(json.dumps(sys.argv[1:]))\n"
                                        'sys.exit(23)\n', encoding='utf-8')
        plans = module.plan_launchers(vault, self.home / 'runtime')
        for name, body in plans.items():
            (vault / name).write_bytes(body)
        suffix = '.cmd' if os.name == 'nt' else ('.command' if sys.platform == 'darwin' else '.sh')
        launcher = next(vault / name for name in plans if name.endswith(suffix))
        cmd = subprocess.list2cmdline([str(launcher)]) if os.name == 'nt' else ['/bin/sh', str(launcher)]
        result = subprocess.run(cmd, shell=os.name == 'nt', cwd=self.home, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 23, 'Launcher must not mask updater failures')
        self.assertEqual(json.loads((vault / 'invoked.json').read_text()), ['update'])
        if sys.platform.startswith('linux'):
            desktop = next(body.decode('utf-8') for name, body in plans.items() if name.endswith('.desktop'))
            self.assertIn('Terminal=true', desktop)
            self.assertIn(str(vault), desktop)


if __name__ == '__main__':
    unittest.main()
