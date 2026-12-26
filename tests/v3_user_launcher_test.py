import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.v3_package_helpers import inherited_env


ROOT = Path(__file__).resolve().parents[1]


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
class ProfileRemovalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.vault = self.home / 'vault'
        self.vault.mkdir()
        self.env = inherited_env(HOME=str(self.home), SHELL='/bin/zsh', CODEX_HOME=str(self.home / 'codex-profile'),
                                 CLAUDE_CONFIG_DIR=str(self.home / 'claude-profile'),
                                 XDG_CONFIG_HOME=str(self.home / 'config'), PYTHONIOENCODING='utf-8')

    def run_ok(self, *argv):
        result = subprocess.run(argv, env=self.env, cwd=self.home, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def test_removal_keeps_a_line_appended_after_the_block(self):
        profile = self.home / '.zshrc'
        profile.write_bytes(b'alias ll="ls -l"')
        install = [sys.executable, ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.home / 'state']
        self.run_ok(*install, '--launcher-default', 'codex', '--launcher-add-path')
        self.assertEqual(profile.read_bytes().count(b'# Beyin user launcher'), 1)
        with profile.open('ab') as stream:
            stream.write(b'export EDITOR=vim\n')
        self.run_ok(*install, '--uninstall')
        self.assertEqual(profile.read_bytes(), b'alias ll="ls -l"\nexport EDITOR=vim\n')

    def test_rolling_back_the_first_install_removes_the_command(self):
        profile, command = self.home / '.zshrc', self.home / '.local/bin/beyin'
        profile.write_bytes(b'alias ll="ls -l"\n')
        self.run_ok(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.home / 'state',
                    '--launcher-default', 'codex', '--launcher-add-path')
        content = command.read_bytes()
        command.write_bytes(content + b'# user edit\n')
        rollback = [sys.executable, self.vault / 'beyin.py', 'rollback', '--json']
        refused = subprocess.run(rollback, env=self.env, cwd=self.home, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn('Bu dosyayı başka yere taşıyıp yeniden deneyin.', json.loads(refused.stderr)['message'])
        self.assertTrue((self.vault / 'beyin.py').exists())
        launcher = [sys.executable, self.vault / 'beyin.py', 'launcher']
        kept = self.home / 'eski-beyin'
        command.rename(kept)  # the step it names works for repair, and for the rollback below
        self.run_ok(*launcher, 'repair')
        self.assertEqual(command.read_bytes(), content)
        command.unlink()
        self.assertEqual(json.loads(self.run_ok(*rollback).stdout)['status'], 'uninstalled')
        self.assertEqual(kept.read_bytes(), content + b'# user edit\n')
        self.assertFalse(command.exists())
        self.assertFalse((self.home / '.local/beyin-launcher.json').exists())
        self.assertEqual(profile.read_bytes(), b'alias ll="ls -l"\n')

    def test_removal_keeps_a_profile_link_whose_target_was_missing(self):
        self.run_ok(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.home / 'state')
        (self.home / 'dotfiles').mkdir()
        target = self.home / 'dotfiles/zshrc'
        profile = self.home / '.zshrc'
        profile.symlink_to(target)
        entry = [sys.executable, self.vault / 'beyin.py', 'launcher']
        self.run_ok(*entry, 'install', '--default', 'codex', '--add-path')
        self.assertEqual(target.read_bytes().count(b'# Beyin user launcher'), 1)
        self.run_ok(*entry, 'uninstall')
        self.assertTrue(profile.is_symlink())
        self.assertEqual(os.readlink(profile), str(target))
        self.assertNotIn(b'# Beyin user launcher', target.read_bytes())


class LauncherRecoveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location('test_launcher',
                      ROOT / 'template/.claude/scripts/beyin_v3_user_launcher.py')
        cls.launcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.launcher)

    def test_interrupted_publish_can_repair_without_clobbering(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            directory = home / 'bin'
            config = home / 'config'
            with patch.object(self.launcher, 'directories', return_value=(directory, config)), \
                    patch.object(self.launcher, 'wrapper', return_value=b'complete command'), \
                    patch.object(self.launcher.shutil, 'which', return_value=None), \
                    patch.object(self.launcher, 'path_command', return_value=None):
                with patch.object(os, 'link', side_effect=OSError('interrupted')):
                    with self.assertRaisesRegex(OSError, 'interrupted'):
                        self.launcher.manage(home, ['install', '--default', 'agy'], report=False)
                self.assertTrue(config.is_file())
                self.assertFalse(any(directory.iterdir()))
                trace = self.launcher.manage(home, ['repair'], report=False)
                self.assertEqual(Path(trace['command']).read_bytes(), b'complete command')

    @unittest.skipIf(os.name == 'nt', 'Windows registers PATH in the registry')
    def test_interrupted_profile_removal_keeps_the_profile_and_can_rerun(self):
        from unittest.mock import patch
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
        from unittest.mock import patch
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
        from unittest.mock import MagicMock
        registry = MagicMock()
        registry.REG_EXPAND_SZ = 2
        key = registry.CreateKey.return_value.__enter__.return_value
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'config'
            directory = r'C:\User With Spaces\Beyin\bin'
            data = {}
            registry.QueryValueEx.return_value = (r'%USERPROFILE%\bin', 2)
            self.launcher.register_windows_path(registry, directory, data, config)
            registry.SetValueEx.assert_called_once_with(key, 'Path', 0, 2, r'%USERPROFILE%\bin;' + directory)
            self.assertEqual(json.loads(config.read_text())['path_setup'], 'windows')
            registry.QueryValueEx.return_value = (r'%USERPROFILE%\bin;' + directory + ';later', 2)
            self.launcher.register_windows_path(registry, directory, data, config, remove=True)
            registry.SetValueEx.assert_called_with(key, 'Path', 0, 2, r'%USERPROFILE%\bin;later')
            registry.QueryValueEx.side_effect = FileNotFoundError()
            data = {}
            self.launcher.register_windows_path(registry, directory, data, config)
            registry.QueryValueEx.side_effect = None
            registry.QueryValueEx.return_value = (directory, 2)
            self.launcher.register_windows_path(registry, directory, data, config, remove=True)
            registry.DeleteValue.assert_called_once_with(key, 'Path')

    def test_native_accepts_quoted_path_entry(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp) / 'Program Files' / 'codex bin'
            tools.mkdir(parents=True)
            suffix = '.cmd' if os.name == 'nt' else ''
            binary = tools / ('codex' + suffix)
            binary.write_text('@echo off\r\n' if os.name == 'nt' else '#!/bin/sh\n', encoding='utf-8')
            binary.chmod(0o755)
            with mock.patch.dict(os.environ, {'PATH': f'"{tools}"'}):
                self.assertEqual(self.launcher.native('codex'), binary)

    def test_windows_user_path_removal_matches_case_and_expanded_vars(self):
        from unittest import mock
        from unittest.mock import MagicMock
        registry = MagicMock()
        registry.REG_EXPAND_SZ = 2
        key = registry.CreateKey.return_value.__enter__.return_value
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'config'
            directory = r'C:\Users\TestUser\AppData\Local\Beyin\bin'
            data = {'path_setup': 'windows', 'had_registry_path': True}
            registry.QueryValueEx.return_value = (r'C:\Windows\System32;' + directory.lower() + ';later', 2)
            self.launcher.register_windows_path(registry, directory, data, config, remove=True)
            registry.SetValueEx.assert_called_with(key, 'Path', 0, 2, r'C:\Windows\System32;later')
            with mock.patch.dict(os.environ, {'USERPROFILE': r'C:\Users\TestUser'}):
                registry.QueryValueEx.return_value = (r'%USERPROFILE%\AppData\Local\Beyin\bin', 2)
                data = {'path_setup': 'windows', 'had_registry_path': False}
                self.launcher.register_windows_path(registry, directory, data, config, remove=True)
            registry.DeleteValue.assert_called_once_with(key, 'Path')

    def test_config_with_utf8_bom_is_accepted(self):
        from contextlib import redirect_stdout
        import io
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            vault = root / 'vault'
            vault.mkdir()
            bindir = root / 'Beyin' / 'bin'
            bindir.mkdir(parents=True)
            config = bindir.parent / 'beyin-launcher.json'
            config.write_bytes(b'\xef\xbb\xbf' + json.dumps({'vault': str(vault), 'default': 'codex'}).encode('utf-8'))
            with mock.patch.object(self.launcher, 'directories', return_value=(bindir, config)):
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(self.launcher.manage(vault, ['status']), 0)
                self.assertEqual(json.loads(out.getvalue())['vault'], str(vault))
                with mock.patch.object(self.launcher.subprocess, 'call', return_value=0):
                    self.assertEqual(self.launcher.entry(vault, ['doctor']), 0)
                self.launcher.uninstall_bound(vault)
                self.assertFalse(config.exists())


class WindowsNpmLauncherTest(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'real Windows npm wrappers')
    def test_global_npm_node_and_native_bins(self):
        import shutil
        import tarfile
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

            # Empty segments must not match '.' or break removal
            reg_empty = FakeRegistry(r'C:\Windows\System32;;"C:\Users\Test\AppData\Local\Beyin\bin\"')
            ul.register_windows_path(reg_empty, target, {'had_registry_path': True}, cfg, remove=True)
            self.assertEqual(reg_empty.value, r'C:\Windows\System32;')
