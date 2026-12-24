"""What doctor, sync, search, update and help say to a person who has just started.

Each case was reported by someone who tried 3.33.0 for the first time and got a message that was
wrong, silent or led nowhere. Synthetic notes, a private HOME and no network.
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
PY = 'py -3' if sys.platform == 'win32' else 'python3'
ROOTED = os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = load('ilk_kullanim_entry', ROOT / 'scripts/beyin_entry.py')
cli = load('ilk_kullanim_cli', ROOT / 'scripts/beyin_v3.py')


class HookGuardTest(unittest.TestCase):
    ARGV = ['/opt/py 3/bin/python3', "/tmp/Ali'nin Kasası/.claude/scripts/beyin_v3_hook.py", '--vault', "/tmp/Ali'nin Kasası",
            '--state', '/tmp/state', '--harness', 'claude']

    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import beyin_v3_bridge
        self.bridge = beyin_v3_bridge

    @unittest.skipIf(os.name == 'nt', 'the POSIX form')
    def test_the_posix_command_has_the_guard_of_the_installer_and_the_bridge(self):
        posix, _ = cli._hook_commands(self.ARGV)
        self.assertEqual(posix, 'test -f ' + shlex.quote(self.ARGV[1]) + ' && exec ' + shlex.join(self.ARGV) + ' ; exit 0')
        self.assertEqual(posix, self.bridge.shell_command(self.ARGV))
        self.assertEqual(self.bridge.hook_arguments(posix), self.ARGV)

    def test_the_windows_command_has_the_guard_of_the_bridge(self):
        import base64
        _, windows = cli._hook_commands(self.ARGV)
        script = base64.b64decode(windows.rsplit(' ', 1)[1]).decode('utf-16le')
        quoted = "'/tmp/Ali''nin Kasası/.claude/scripts/beyin_v3_hook.py'"
        self.assertTrue(script.startswith('if (-not (Test-Path -LiteralPath ' + quoted + ' -PathType Leaf)) { exit 0 }; & '), script)
        self.assertTrue(script.endswith('; exit $LASTEXITCODE'))
        self.assertEqual(self.bridge.hook_arguments(windows), self.ARGV)

    @unittest.skipIf(os.name == 'nt', 'runs /bin/sh')
    def test_the_command_ends_quietly_once_the_script_is_gone(self):
        with tempfile.TemporaryDirectory(prefix='v3-ilk-kanca-') as temp:
            script = Path(temp) / 'kanca.py'
            script.write_text('import sys; sys.exit(3)\n', encoding='utf-8')
            command = cli._hook_commands([sys.executable, script])[0]
            self.assertEqual(subprocess.run(['/bin/sh', '-c', command]).returncode, 3)
            script.rename(script.with_name('tasindi.py'))
            done = subprocess.run(['/bin/sh', '-c', command], capture_output=True)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'', b''))

    def test_hook_paths_reads_the_old_and_the_new_form(self):
        with tempfile.TemporaryDirectory(prefix='v3-ilk-yol-') as temp:
            vault, state = Path(temp).resolve() / 'kasa', Path(temp).resolve() / 'state'
            hook = vault / '.claude/scripts/beyin_v3_hook.py'
            hook.parent.mkdir(parents=True)
            hook.write_text('', encoding='utf-8')
            settings = vault / '.claude/settings.local.json'

            def report(owner):
                argv = [sys.executable, str(owner / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(owner), '--state', str(state)]
                found = []
                for command in (shlex.join(argv), cli._hook_commands(argv)[0], cli._hook_commands(argv)[1]):
                    settings.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': command}]}]}}),
                                        encoding='utf-8')
                    result = cli.hook_paths(vault, state)
                    found.append((result['status'], result['checked'], sorted(row['reason'] for row in result.get('stale', []))))
                return found

            self.assertEqual(report(vault), [('ok', 1, [])] * 3)
            self.assertEqual(report(vault.with_name('eski')), [('stale', 1, ['hook_script_missing', 'other_vault'])] * 3)


if __name__ == '__main__':
    unittest.main()
