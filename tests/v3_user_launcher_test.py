import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class UserLauncherTest(unittest.TestCase):
    def test_installed_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            vault = home / 'Beyin kasa'
            vault.mkdir()
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, SHELL='/bin/bash',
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
                    patch.object(self.launcher.shutil, 'which', return_value=None):
                with patch.object(os, 'link', side_effect=OSError('interrupted')):
                    with self.assertRaisesRegex(OSError, 'interrupted'):
                        self.launcher.manage(home, ['install', '--default', 'agy'], report=False)
                self.assertTrue(config.is_file())
                self.assertFalse(any(directory.iterdir()))
                trace = self.launcher.manage(home, ['repair'], report=False)
                self.assertEqual(Path(trace['command']).read_bytes(), b'complete command')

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
