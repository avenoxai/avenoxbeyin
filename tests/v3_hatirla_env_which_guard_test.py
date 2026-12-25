import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hatirla as hatirla  # noqa: E402


LEAKED_VARS = {
    'OPENAI_API_KEY': 'sk-test-openai',
    'ANTHROPIC_API_KEY': 'sk-ant-test',
    'GITHUB_TOKEN': 'ghp_testtoken',
    'AWS_SECRET_ACCESS_KEY': 'aws-secret-test',
    'LD_PRELOAD': '/tmp/evil.so',
    'DYLD_INSERT_LIBRARIES': '/tmp/evil.dylib',
    'PYTHONSTARTUP': '/tmp/evil_startup.py',
    'PYTHONPATH': '/tmp/evil_path',
    'NODE_OPTIONS': '--require=/tmp/evil.js',
    'NPM_CONFIG_SCRIPT_SHELL': '/tmp/evil_sh',
}


class HatirlaEnvWhichGuardTest(unittest.TestCase):
    def test_set_clipboard_filters_secret_and_loader_env(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured['argv'] = argv
            captured['env'] = kwargs.get('env')
            return subprocess.CompletedProcess(argv, 0)

        env = dict(os.environ)
        env.update(LEAKED_VARS)
        env['WAYLAND_DISPLAY'] = 'wayland-0'
        env['DISPLAY'] = ':0'
        with mock.patch.object(hatirla.os, 'name', 'posix'), \
             mock.patch.object(hatirla.sys, 'platform', 'linux'), \
             mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(hatirla, '_which', return_value='/usr/bin/wl-copy'), \
             mock.patch.object(hatirla.subprocess, 'run', side_effect=fake_run):
            result = hatirla.set_clipboard('ornek metin')

        self.assertEqual(result, 'wl-copy')
        child_env = captured.get('env')
        self.assertIsInstance(child_env, dict, 'set_clipboard passed env=None (inherited full os.environ)')
        leaked = [k for k in LEAKED_VARS if k in child_env]
        self.assertEqual(leaked, [], f'Secrets/loader vars leaked to clipboard helper: {leaked}')
        self.assertEqual(child_env.get('WAYLAND_DISPLAY'), 'wayland-0')
        self.assertEqual(child_env.get('DISPLAY'), ':0')

    def test_tell_filters_secret_and_loader_env(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured['argv'] = argv
            captured['env'] = kwargs.get('env')
            return subprocess.CompletedProcess(argv, 0)

        env = dict(os.environ)
        env.update(LEAKED_VARS)
        env['DISPLAY'] = ':0'
        with mock.patch.object(hatirla.os, 'name', 'posix'), \
             mock.patch.object(hatirla.sys, 'platform', 'linux'), \
             mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(hatirla, '_which', side_effect=lambda name: '/usr/bin/kdialog' if name == 'kdialog' else None), \
             mock.patch.object(hatirla.subprocess, 'run', side_effect=fake_run):
            hatirla.tell('bilgi')

        child_env = captured.get('env')
        self.assertIsInstance(child_env, dict, 'tell() passed env=None (inherited full os.environ)')
        leaked = [k for k in LEAKED_VARS if k in child_env]
        self.assertEqual(leaked, [], f'Secrets/loader vars leaked to tell helper: {leaked}')
        self.assertEqual(child_env.get('DISPLAY'), ':0')

    def test_which_skips_cwd_and_windows_drive_relative_path(self):
        with tempfile.TemporaryDirectory(prefix='avx-hatirla-which-') as tmp:
            root = Path(tmp).resolve()
            cwd_dir = root / 'vault'
            good_dir = root / 'bin'
            cwd_dir.mkdir()
            good_dir.mkdir()
            planted = cwd_dir / 'tool.exe'
            planted.write_text('fake', encoding='utf-8')
            legit = good_dir / 'tool.exe'
            legit.write_text('real', encoding='utf-8')
            old_cwd = os.getcwd()
            try:
                os.chdir(cwd_dir)
                drive_rel = '\\relative_bin'
                path_value = os.pathsep.join([drive_rel, '.', str(cwd_dir), str(good_dir)])
                with mock.patch.object(hatirla.sys, 'platform', 'win32'), \
                     mock.patch.object(hatirla.os, 'name', 'nt'), \
                     mock.patch.dict(os.environ, {'PATH': path_value, 'PATHEXT': '.EXE'}, clear=False):
                    found = hatirla._which('tool')
                self.assertEqual(Path(found).resolve(), legit.resolve())
            finally:
                os.chdir(old_cwd)


if __name__ == '__main__':
    unittest.main()
