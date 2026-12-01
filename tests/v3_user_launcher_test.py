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
            home = Path(tmp)
            vault = home / 'Beyin kasa'
            vault.mkdir()
            env = dict(os.environ, HOME=tmp, USERPROFILE=tmp, SHELL='/bin/bash')
            def run(*argv, ok=True):
                result = subprocess.run(argv, env=env, cwd=home, capture_output=True, text=True, encoding='utf-8')
                if ok:
                    self.assertEqual(result.returncode, 0, result.stderr)
                return result
            run(sys.executable, ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', home / 'state')
            entry = [sys.executable, vault / 'beyin.py', 'launcher']
            run(*entry, 'install', '--default', 'codex')
            command = Path(json.loads(run(*entry).stdout)['command'])
            clients = home / 'clients'
            clients.mkdir()
            env['PATH'] = str(clients) + os.pathsep + env['PATH']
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
            command.unlink()
            run(*entry, 'repair')
            self.assertTrue(command.is_file())
            original = command.read_bytes()
            command.write_bytes(b'local')
            self.assertNotEqual(run(*entry, 'uninstall', ok=False).returncode, 0)
            self.assertEqual(command.read_bytes(), b'local')
            command.write_bytes(original)
            run(*entry, 'uninstall')
            self.assertFalse(command.exists())
