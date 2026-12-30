from contextlib import chdir, nullcontext, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import ROOT, inherited_env
from v3_in_process import as_text, run_here
from v3_update_test import load


MARKER = b'# Beyin user launcher'


@unittest.skipIf(os.name == 'nt', 'Windows registers its own Beyin folder in the registry')
class ProfileRemovalTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.home / 'vault'
        self.vault.mkdir()
        self.env = inherited_env(HOME=str(self.home), SHELL='/bin/zsh', CODEX_HOME=str(self.home / 'codex-profile'),
                                 CLAUDE_CONFIG_DIR=str(self.home / 'claude-profile'),
                                 XDG_CONFIG_HOME=str(self.home / 'config'), PYTHONIOENCODING='utf-8')
        self.profile = self.home / '.zshrc'
        self.bin = self.home / '.local/bin'
        self.install = [ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.home / 'state']
        self.entry = [self.vault / 'beyin.py', 'launcher']

    def run_ok(self, script, *args):
        result = as_text(run_here(script, args, self.home, self.env))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def publish(self):
        self.run_ok(*self.install, '--launcher-default', 'codex', '--launcher-add-path')
        self.assertEqual(self.profile.read_bytes().count(MARKER), 1)

    def check_shared_path(self, *command):
        self.publish()
        added = self.profile.read_bytes()
        other = self.bin / 'othertool'
        other.write_bytes(b'#!/bin/sh\necho other\n')
        other.chmod(0o755)
        result = self.run_ok(*command)
        self.assertFalse((self.bin / 'beyin').exists())
        self.assertTrue(other.is_file())
        self.assertEqual(self.profile.read_bytes(), added)
        self.assertIn('PATH', result.stderr)
        return result.stderr

    def test_launcher_uninstall_keeps_the_path_block_for_other_tools(self):
        self.assertIn(str(self.profile), self.check_shared_path(*self.entry, 'uninstall'))

    def test_vault_uninstall_keeps_the_profile_for_other_tools(self):
        self.profile.write_bytes(b'export EDITOR=vi\n')
        self.check_shared_path(*self.install, '--uninstall')
        self.assertTrue(self.profile.read_bytes().startswith(b'export EDITOR=vi\n'))

    def test_beyin_only_folder_still_loses_the_block_and_the_created_profile(self):
        self.publish()
        # A temporary file left by an interrupted Beyin write is Beyin's own, not another tool.
        (self.bin / '.beyin-launcher-leftover').write_bytes(b'')
        result = self.run_ok(*self.entry, 'uninstall')
        self.assertFalse(self.profile.exists())
        self.assertNotIn('PATH', result.stderr)

    def test_removal_keeps_a_line_appended_after_the_block(self):
        self.profile.write_bytes(b'alias ll="ls -l"')
        self.publish()
        with self.profile.open('ab') as stream:
            stream.write(b'export EDITOR=vim\n')
        self.run_ok(*self.install, '--uninstall')
        self.assertEqual(self.profile.read_bytes(), b'alias ll="ls -l"\nexport EDITOR=vim\n')

    def test_rolling_back_the_first_install_removes_the_command(self):
        command = self.bin / 'beyin'
        self.profile.write_bytes(b'alias ll="ls -l"\n')
        self.publish()
        content = command.read_bytes()
        command.write_bytes(content + b'# user edit\n')
        rollback = [sys.executable, self.vault / 'beyin.py', 'rollback', '--json']
        refused = subprocess.run(rollback, env=self.env, cwd=self.home, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn('taşı', json.loads(refused.stderr)['message'])
        self.assertTrue((self.vault / 'beyin.py').exists())
        kept = self.home / 'eski-beyin'
        command.rename(kept)  # the step it names works for repair, and for the rollback below
        self.run_ok(*self.entry, 'repair')
        self.assertEqual(command.read_bytes(), content)
        command.unlink()
        self.assertEqual(json.loads(self.run_ok(*rollback[1:]).stdout)['status'], 'uninstalled')
        self.assertEqual(kept.read_bytes(), content + b'# user edit\n')
        self.assertFalse(command.exists())
        self.assertFalse((self.home / '.local/beyin-launcher.json').exists())
        self.assertEqual(self.profile.read_bytes(), b'alias ll="ls -l"\n')

    def test_removal_keeps_a_profile_link_whose_target_was_missing(self):
        self.run_ok(*self.install)
        (self.home / 'dotfiles').mkdir()
        target = self.home / 'dotfiles/zshrc'
        self.profile.symlink_to(target)
        self.run_ok(*self.entry, 'install', '--default', 'codex', '--add-path')
        self.assertEqual(target.read_bytes().count(b'# Beyin user launcher'), 1)
        self.run_ok(*self.entry, 'uninstall')
        self.assertTrue(self.profile.is_symlink())
        self.assertEqual(os.readlink(self.profile), str(target))
        self.assertNotIn(b'# Beyin user launcher', target.read_bytes())


PNPM_SHIM = ('@SETLOCAL\r\n'
             '@IF EXIST "%~dp0\\node.exe" (\r\n'
             '  "%~dp0\\node.exe"  "%~dp0\\global\\5\\node_modules\\pkg\\bin\\codex.js" %*\r\n'
             ') ELSE (\r\n'
             '  @SET PATHEXT=%PATHEXT:;.JS;=;%\r\n'
             '  node  "%~dp0\\global\\5\\node_modules\\pkg\\bin\\codex.js" %*\r\n'
             ')\r\n')


class _WindowsOs(types.ModuleType):
    """The launcher's view of `os` on Windows; every other attribute is the host's."""
    name = 'nt'

    def __getattr__(self, attr):
        return getattr(os, attr)


class LookupCase(unittest.TestCase):
    def setUp(self):
        self.launcher = load(ROOT / 'template/.claude/scripts/beyin_v3_user_launcher.py', 'launcher_lookup')
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.tools = self.home / 'vault', self.home / 'tools'
        self.vault.mkdir()
        self.tools.mkdir()
        (self.vault / 'beyin.py').write_bytes(b'# entry point\n')
        self.directory, self.config = self.home / 'Beyin/bin', self.home / 'Beyin/beyin-launcher.json'
        self.enterContext(chdir(self.vault))
        self.enterContext(patch.multiple(self.launcher, directories=lambda: (self.directory, self.config),
                                             wrapper=lambda *a, **kw: b'launcher stub', settings_lock=lambda _: nullcontext()))

    def install(self):
        return self.launcher.manage(self.vault, ['install', '--default', 'codex'], report=False)

    def launch(self, client):
        client.chmod(0o700)
        self.config.parent.mkdir(exist_ok=True)
        self.config.write_text(json.dumps({'vault': str(self.vault), 'default': 'codex'}), encoding='utf-8')
        with patch.object(self.launcher.subprocess, 'call', return_value=0) as run:
            self.assertEqual(self.launcher.entry(self.vault, ['codex', '--version']), 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [str(client), '--version'])
        return run.call_args.kwargs


class SimulatedWindowsLookupTest(LookupCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(self.launcher, 'os', _WindowsOs('os')))
        self.enterContext(patch.dict(os.environ, PATH=str(self.tools), PATHEXT='.COM;.EXE;.BAT;.CMD;.VBS;.JS;.PY;.PYW'))

    def test_install_ignores_entry_point_and_commands_in_the_current_folder(self):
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

    def test_neither_native_nor_cmd_clients_resolve_commands_from_the_vault(self):
        # pnpm, Yarn and npm 6 shims run a bare node. Even an explicit cwd entry must be skipped.
        os.environ['PATH'] = os.pathsep.join(map(str, (self.vault, self.tools)))
        for name, content in (('codex.cmd', PNPM_SHIM.encode()), ('codex.exe', b'MZ')):
            with self.subTest(name=name):
                local, tool = self.vault / name, self.tools / name
                local.write_bytes(b'local')
                local.chmod(0o700)
                tool.write_bytes(content)
                options = self.launch(tool)
                self.assertEqual(options['cwd'], self.vault)
                self.assertEqual(options['env']['NoDefaultCurrentDirectoryInExePath'], '1')
                self.assertEqual(options['env']['PATH'], os.environ['PATH'])
                local.unlink()
                tool.unlink()


@unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                 'a mode-000 folder is untraversable only on POSIX and only for a non-root user')
class UnreadablePathEntryTest(LookupCase):
    def setUp(self):
        super().setUp()
        locked = self.home / 'other-user'
        (locked / 'bin').mkdir(parents=True)
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.enterContext(patch.dict(os.environ, PATH=os.pathsep.join(map(str, (locked / 'bin', self.tools)))))

    def test_clients_and_competitors_after_an_unreadable_entry(self):
        competitor = self.tools / 'beyin'
        competitor.write_bytes(b'theirs')
        competitor.chmod(0o700)
        with self.assertRaisesRegex(ValueError, 'Mevcut komut korundu'):
            self.install()
        self.assertEqual(competitor.read_bytes(), b'theirs')
        competitor.unlink()
        self.assertEqual(Path(self.install()['command']).read_bytes(), b'launcher stub')
        client = self.tools / 'codex'
        client.write_bytes(b'#!/bin/sh\n')
        self.launch(client)


@unittest.skipUnless(os.name == 'nt', 'cmd.exe and the Windows command lookup run only on Windows')
class RealWindowsLookupTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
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

    def test_install_from_vault_with_py_in_pathext_and_launch_without_a_planted_node(self):
        self.run_ok(sys.executable, 'beyin.py', 'launcher', 'install', '--default', 'codex', cwd=self.vault)
        command = Path(json.loads(self.run_ok(sys.executable, 'beyin.py', 'launcher', cwd=self.vault).stdout)['command'])
        self.assertTrue(command.is_file())
        (self.clients / 'codex.cmd').write_text('@echo off\r\nnode --version\r\necho shim done\r\n', encoding='utf-8')
        (self.vault / 'node.cmd').write_text('@echo planted> "%~dp0PWNED"\r\n', encoding='utf-8')
        self.env['PATH'] = os.pathsep.join((str(self.clients), self.env.get('PATH', '')))
        result = subprocess.run([command, 'codex'], env=self.env, cwd=self.home, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=300)
        self.assertFalse((self.vault / 'PWNED').exists(), result.stdout + result.stderr)
        self.assertIn('shim done', result.stdout)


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


class LauncherRecoveryTest(LookupCase):
    def test_interrupted_publish_can_repair_without_clobbering(self):
        with patch.object(self.launcher, 'path_command', return_value=None):
            with patch.object(os, 'link', side_effect=OSError('interrupted')), self.assertRaises(OSError):
                self.launcher.manage(self.vault, ['install', '--default', 'agy'], report=False)
            self.assertTrue(self.config.is_file())
            self.assertFalse(any(self.directory.iterdir()))
            trace = self.launcher.manage(self.vault, ['repair'], report=False)
            self.assertEqual(Path(trace['command']).read_bytes(), b'launcher stub')

    def test_repair_and_install_renew_a_command_written_for_another_python(self):
        def manage(*argv, python=b'new python'):
            with patch.object(self.launcher, 'wrapper', return_value=python), \
                    patch.object(self.launcher, 'path_command', return_value=None):
                return self.launcher.manage(self.vault, list(argv), report=False)

        command = Path(manage('install', '--default', 'agy', python=b'old python')['command'])
        manage('configure', '--default', 'codex')  # can run from inside beyin.exe: leaves the file alone
        self.assertEqual(command.read_bytes(), b'old python')
        settings = self.config.read_bytes()
        for action in ('repair', 'install'):
            with self.subTest(action=action):
                command.write_bytes(b'old python')
                for _ in range(2):  # the second time as if it had stopped before saving the settings
                    self.config.write_bytes(settings)
                    manage(action)
                    self.assertEqual(command.read_bytes(), b'new python')
                manage('configure', '--default', 'claude')
        command.write_bytes(b'mine')
        for action in ('repair', 'install', 'uninstall'):
            with self.assertRaisesRegex(ValueError, 'Mevcut komut korundu'):
                manage(action)
        self.assertEqual(command.read_bytes(), b'mine')

    @unittest.skipIf(os.name == 'nt', 'Windows registers PATH in the registry')
    def test_interrupted_profile_removal_keeps_the_profile_and_can_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            dotfiles = home / 'dotfiles'
            dotfiles.mkdir()
            target = dotfiles / 'zshrc'
            target.write_bytes(b'# mine\nalias ll="ls -l"')
            target.chmod(0o640)
            (home / '.zshrc').symlink_to(target)
            directory, config, data = home / '.local/bin', home / 'launcher.json', {}
            with patch.dict(os.environ, {'HOME': str(home), 'SHELL': '/bin/zsh'}):
                self.launcher.update_path(directory, data, config)
                added = target.read_bytes()
                self.assertEqual(added.count(b'# Beyin user launcher'), 1)
                with patch.object(self.launcher.os, 'replace', side_effect=OSError('interrupted')):
                    with self.assertRaisesRegex(OSError, 'interrupted'):
                        self.launcher.update_path(directory, data, config, remove=True)
                self.assertEqual(target.read_bytes(), added)
                self.assertEqual(sorted(path.name for path in dotfiles.iterdir()), ['zshrc'])
                self.launcher.update_path(directory, data, config, remove=True)
            self.assertEqual(target.read_bytes(), b'# mine\nalias ll="ls -l"')
            self.assertEqual(target.stat().st_mode & 0o777, 0o640)
            self.assertTrue((home / '.zshrc').is_symlink())

    @unittest.skipIf(os.name == 'nt', 'Windows registers PATH in the registry')
    def test_profile_removal_restores_bytes_and_keeps_later_lines_apart(self):
        cases = [(None, b'', None), (b'', b'', b''), (b'a\n', b'', b'a\n'), (b'a', b'', b'a'),
                 (b'a\n', b'b\n', b'a\nb\n'), (b'a', b'b\n', b'a\nb\n'), (b'a', b'b', b'a\nb'),
                 (None, b'b\n', b'b\n')]
        for before, later, expected in cases:
            with self.subTest(before=before, later=later), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp).resolve()
                profile = home / '.zshrc'
                if before is not None:
                    profile.write_bytes(before)
                directory, config, data = home / '.local/bin', home / 'launcher.json', {}
                with patch.dict(os.environ, {'HOME': str(home), 'SHELL': '/bin/zsh'}):
                    self.launcher.update_path(directory, data, config)
                    with profile.open('ab') as stream:
                        stream.write(later)
                    self.launcher.update_path(directory, data, config, remove=True)
                self.assertEqual(profile.read_bytes() if profile.exists() else None, expected)

    def test_windows_user_path_uses_an_isolated_registry(self):
        self.config.parent.mkdir()
        registry = MagicMock(REG_EXPAND_SZ=2)
        key = registry.CreateKey.return_value.__enter__.return_value
        directory = r'C:\User With Spaces\Beyin\bin'
        self.enterContext(patch.dict(os.environ, USERPROFILE=r'C:\User With Spaces'))
        data = {}

        def change(current, remove=False):
            registry.QueryValueEx.side_effect = FileNotFoundError() if current is None else None
            registry.QueryValueEx.return_value = (current, 2)
            self.launcher.register_windows_path(registry, directory, data, self.config, remove=remove)

        before = r'%USERPROFILE%\bin'
        change(before)
        registry.SetValueEx.assert_called_once_with(key, 'Path', 0, 2, before + ';' + directory)
        self.assertEqual(json.loads(self.config.read_bytes())['path_setup'], 'windows')
        change(before + ';' + directory.lower() + ';later', remove=True)
        registry.SetValueEx.assert_called_with(key, 'Path', 0, 2, before + ';later')
        data.clear()
        change(None)
        change(r'%USERPROFILE%\Beyin\bin', remove=True)
        registry.DeleteValue.assert_called_once_with(key, 'Path')

    def test_native_accepts_quoted_path_entry(self):
        tools = self.home / 'Program Files'
        tools.mkdir()
        binary = tools / ('codex.cmd' if os.name == 'nt' else 'codex')
        binary.write_bytes(b'command')
        binary.chmod(0o755)
        with patch.dict(os.environ, PATH=f'"{tools}"'):
            self.assertEqual(self.launcher.native('codex'), binary)

    def test_config_with_utf8_bom_is_accepted(self):
        self.directory.mkdir(parents=True)
        data = {'vault': str(self.vault), 'default': 'codex'}
        self.config.write_text(json.dumps(data), encoding='utf-8-sig')
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.launcher.manage(self.vault, ['status']), 0)
        self.assertEqual(json.loads(out.getvalue())['vault'], str(self.vault))
        with patch.object(self.launcher.subprocess, 'call', return_value=0):
            self.assertEqual(self.launcher.entry(self.vault, ['doctor']), 0)
        self.launcher.uninstall_bound(self.vault)
        self.assertFalse(self.config.exists())


NPM_SHIM_HEAD = '@ECHO off\nGOTO start\n:find_dp0\nSET dp0=%~dp0\nEXIT /b\n:start\nSETLOCAL\nCALL :find_dp0\n'
NPM_NODE_BLOCK = ('\nIF EXIST "%dp0%\\node.exe" (\n  SET "_prog=%dp0%\\node.exe"\n) ELSE (\n  SET "_prog=node"\n{pathext})\n\n'
                  'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & {last}"%_prog%"  '
                  '"%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*\n')
NPM_PATHEXT = 'PATHEXT=%PATHEXT:;.JS;=;%'
# Where cmd-shim removes .JS from PATHEXT: inside the node block, or on the last line (npm 12).
NPM_BLOCK_FORM = NPM_NODE_BLOCK.format(pathext='  SET ' + NPM_PATHEXT + '\n', last='')
NPM_LAST_LINE_FORM = NPM_NODE_BLOCK.format(pathext='', last='set ' + NPM_PATHEXT + ' & ')


class NpmShimFormTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location('test_npm_shim_launcher',
                      ROOT / 'template/.claude/scripts/beyin_v3_user_launcher.py')
        cls.launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.launcher)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='Beyin shim ')
        self.addCleanup(temporary.cleanup)
        self.prefix = Path(temporary.name).resolve()
        package = self.prefix / 'node_modules/@openai/codex'
        (package / 'bin').mkdir(parents=True)
        (package / 'package.json').write_text(json.dumps({'name': '@openai/codex', 'bin': {'codex': 'bin/codex.js'}}))
        self.script = package / 'bin/codex.js'
        self.script.write_text('// synthetic\n')
        self.node = self.prefix / 'node.exe'
        self.node.write_bytes(b'')

    def program(self, body):
        shim = self.prefix / 'codex.cmd'
        shim.write_bytes(body.replace('\n', '\r\n').encode('utf-8'))
        return self.launcher.npm_program(shim)

    def test_both_node_shim_forms_run_the_package_script(self):
        for name, form in (('block', NPM_BLOCK_FORM), ('last line', NPM_LAST_LINE_FORM)):
            with self.subTest(name):
                self.assertEqual(self.program(NPM_SHIM_HEAD + form), [str(self.node), str(self.script)])

    def test_a_shim_npm_does_not_write_keeps_its_own_behavior(self):
        for name, form in (
                ('both places', NPM_NODE_BLOCK.format(pathext='  SET ' + NPM_PATHEXT + '\n', last='set ' + NPM_PATHEXT + ' & ')),
                ('neither place', NPM_NODE_BLOCK.format(pathext='', last='')),
                ('another command', NPM_NODE_BLOCK.format(pathext='', last='set EK=1 & ')),
                ('added line', 'SET EK=1\n' + NPM_LAST_LINE_FORM),
                ('added argument', NPM_LAST_LINE_FORM.replace(' %*', ' --ek %*'))):
            with self.subTest(name):
                self.assertIsNone(self.program(NPM_SHIM_HEAD + form))


class WindowsNpmLauncherTest(unittest.TestCase):
    def runner(self, home, prefix):
        self.vault = home / 'vault'
        self.vault.mkdir()
        (home / 'codex').mkdir()
        env = inherited_env(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / 'codex'),
                            CLAUDE_CONFIG_DIR=str(home / 'claude'), PYTHONIOENCODING='utf-8',
                            NPM_CONFIG_CACHE=str(home / 'cache'), NPM_CONFIG_USERCONFIG=str(home / 'npmrc'),
                            PATH=str(prefix) + os.pathsep + os.environ['PATH'])

        def run(*argv):
            return subprocess.check_output(argv, cwd=home, env=env, timeout=120)

        return run

    def install(self, run):
        vault = self.vault
        home = vault.parent
        run(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', home / 'state',
            '--launcher-default', 'codex')
        return json.loads(run(sys.executable, vault / 'beyin.py', 'launcher'))['command']

    @unittest.skipUnless(os.name == 'nt', 'real Windows npm wrappers')
    def test_global_npm_node_and_native_bins(self):
        import tarfile
        npm = shutil.which('npm.cmd')
        if not npm:
            self.skipTest('npm is not installed')
        with tempfile.TemporaryDirectory(prefix='Beyin npm ') as tmp:
            home = Path(tmp).resolve()
            prefix = home / 'npm prefix'
            run = self.runner(home, prefix)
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
            command = self.install(run)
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
            run = self.runner(Path(tmp).resolve(), prefix)
            command = self.install(run)
            for client, release in [('codex', '0.172.0'), ('claude', '2.1.333')]:
                shim = prefix / (client + '.cmd')
                native = run(shim, '--version')
                self.assertIn(release.encode(), native)
                self.assertEqual(run(command, client, '--version'), native)

    def test_windows_path_normalizes_trailing_slash_quotes_and_case(self):
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        import beyin_v3_user_launcher as ul

        class FakeKey:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class FakeRegistry:
            HKEY_CURRENT_USER = 1
            REG_EXPAND_SZ = 2
            def __init__(self, initial):
                self.value = initial
                self.writes = 0
                self.deleted = False
            def CreateKey(self, *_):
                return FakeKey()
            def QueryValueEx(self, _, name):
                if self.value is None:
                    raise FileNotFoundError()
                return self.value, self.REG_EXPAND_SZ
            def SetValueEx(self, _, name, __, kind, val):
                self.value = val
                self.writes += 1
            def DeleteValue(self, _, name):
                self.value = None
                self.deleted = True

        target = Path(r'C:\Users\Test\AppData\Local\Beyin\bin')
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'beyin-launcher.json'
            for existing in (
                r'C:\Windows\System32;C:\Users\Test\AppData\Local\Beyin\bin' + '\\',
                r'C:\Windows\System32;"C:\Users\Test\AppData\Local\Beyin\bin"',
                r'C:\Windows\System32; "c:\users\test\appdata\local\beyin\bin\" ',
            ):
                with self.subTest(existing=existing):
                    reg = FakeRegistry(existing)
                    ul.register_windows_path(reg, target, {}, cfg, remove=False)
                    self.assertEqual(reg.writes, 0, f'duplicate entry added: {reg.value}')

                    reg_rm = FakeRegistry(existing)
                    ul.register_windows_path(reg_rm, target, {'had_registry_path': True}, cfg, remove=True)
                    self.assertEqual(reg_rm.value, r'C:\Windows\System32')

            # Whatever else the user has in PATH keeps its bytes and its order, on the way in and out.
            own = r'C:\b\;"C:\Program Files\a;b";%USERPROFILE%\bin;;C:\B; C:\Beyin\bin ;.;C:\Users\Test\AppData\Local\Beyin\bin2'
            reg_own = FakeRegistry(own)
            ul.register_windows_path(reg_own, target, {}, cfg)
            self.assertEqual(reg_own.value, own + ';' + str(target))
            ul.register_windows_path(reg_own, target, {'had_registry_path': True}, cfg, remove=True)
            self.assertEqual(reg_own.value, own)

            # Empty segments must not match '.' or break removal
            reg_empty = FakeRegistry(r'C:\Windows\System32;;"C:\Users\Test\AppData\Local\Beyin\bin\"')
            ul.register_windows_path(reg_empty, target, {'had_registry_path': True}, cfg, remove=True)
            self.assertEqual(reg_empty.value, r'C:\Windows\System32;')

    def test_entry_rejects_damaged_config_and_symlink_without_traceback(self):
        import io
        from contextlib import redirect_stderr
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        import beyin_v3_user_launcher as ul

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            vault = root / 'vault'
            bin_dir = root / 'bin'
            vault.mkdir()
            bin_dir.mkdir()
            config = root / 'beyin-launcher.json'

            with patch.object(ul, 'directories', return_value=(bin_dir, config)), \
                    patch.object(ul.subprocess, 'call', side_effect=AssertionError('subprocess called')):
                for raw in (
                    '["GIZLIMETIN"]',
                    json.dumps({'vault': str(vault), 'default': 'claude', 'permissions': None}),
                    json.dumps({'vault': str(vault), 'default': 'claude', 'permissions': {'claude': ['bad']}}),
                ):
                    with self.subTest(raw=raw):
                        config.write_text(raw, encoding='utf-8')
                        err = io.StringIO()
                        with redirect_stderr(err):
                            rc = ul.entry(vault, [])
                        self.assertEqual(rc, 1)
                        self.assertIn('Beyin launcher:', err.getvalue())
                        self.assertNotIn('GIZLIMETIN', err.getvalue())

                target = root / 'other-config.json'
                target.write_text(json.dumps({'vault': str(vault), 'default': 'claude'}), encoding='utf-8')
                config.unlink()
                try:
                    config.symlink_to(target)
                except OSError:
                    return
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = ul.entry(vault, ['doctor'])
                self.assertEqual(rc, 1)
                self.assertIn('Mevcut ayar dosyası korundu', err.getvalue())


if __name__ == '__main__':
    unittest.main()
