import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_scheduled as scheduled


class ScheduledEnvExecJunctionTests(unittest.TestCase):
    def _make_junction(self, link_path, target_path):
        proc = subprocess.run(
            ['cmd.exe', '/c', 'mklink', '/J', str(link_path), str(target_path)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def _remove_junction(self, link_path):
        if link_path.exists() or link_path.is_symlink():
            subprocess.run(
                ['cmd.exe', '/c', 'rmdir', str(link_path)],
                capture_output=True, text=True, check=False,
            )

    def test_show_strips_secret_env_vars_and_sets_no_default_cwd_exe_path(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured['argv'] = argv
            captured['env'] = kwargs.get('env')
            return mock.Mock(returncode=0)

        fake_env = {
            'PATH': os.environ.get('PATH', ''),
            'SYSTEMROOT': os.environ.get('SYSTEMROOT', r'C:\Windows'),
            'WINDIR': os.environ.get('WINDIR', r'C:\Windows'),
            'TEMP': os.environ.get('TEMP', ''),
            'ANTHROPIC_API_KEY': 'sk-ant-secret-do-not-leak',
            'OPENAI_API_KEY': 'sk-openai-secret-do-not-leak',
            'OPENROUTER_API_KEY': 'sk-or-secret-do-not-leak',
            'GITHUB_TOKEN': 'ghp_secret_do_not_leak',
            'CUSTOM_SERVICE_PASSWORD': 'super-secret-password',
            'DISPLAY': ':0',
        }
        with mock.patch.dict(os.environ, fake_env, clear=True):
            with mock.patch.object(scheduled.subprocess, 'run', side_effect=fake_run):
                status = scheduled.show('Beyin: test', platform='win32')

        self.assertEqual(status, 'shown')
        env = captured['env']
        self.assertIsInstance(env, dict)
        for key in (
            'ANTHROPIC_API_KEY',
            'OPENAI_API_KEY',
            'OPENROUTER_API_KEY',
            'GITHUB_TOKEN',
            'CUSTOM_SERVICE_PASSWORD',
        ):
            self.assertNotIn(key, env)
        if os.name == 'nt':
            self.assertEqual(env.get('NoDefaultCurrentDirectoryInExePath'), '1')
            self.assertIn('SYSTEMROOT', {k.upper() for k in env})

    def test_notify_command_skips_relative_and_cwd_notify_send(self):
        with tempfile.TemporaryDirectory(prefix='beyin-sched-which-') as tmp:
            base = Path(tmp)
            cwd_dir = base / 'vault'
            rel_dir = cwd_dir / 'bin'
            safe_dir = base / 'usr-bin'
            rel_dir.mkdir(parents=True)
            safe_dir.mkdir(parents=True)

            for folder in (cwd_dir, rel_dir, safe_dir):
                tool = folder / 'notify-send'
                tool.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
                os.chmod(tool, 0o755)

            old_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                path_value = os.pathsep.join(['', '.', 'bin', str(cwd_dir), str(safe_dir)])
                with mock.patch.dict(os.environ, {'PATH': path_value}, clear=False):
                    command = scheduled.notify_command('Beyin: test', platform='linux')
            finally:
                os.chdir(old_cwd)

            if command is None:
                self.fail('expected safe absolute notify-send command')
            exe = Path(command[0][0]).resolve()
            self.assertEqual(exe, (safe_dir / 'notify-send').resolve())

    def test_notify_command_returns_none_when_only_relative_or_cwd_notify_send_exists(self):
        with tempfile.TemporaryDirectory(prefix='beyin-sched-which-none-') as tmp:
            cwd_dir = Path(tmp) / 'vault'
            cwd_dir.mkdir(parents=True)
            tool = cwd_dir / 'notify-send'
            tool.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
            os.chmod(tool, 0o755)

            old_cwd = Path.cwd()
            try:
                os.chdir(cwd_dir)
                with mock.patch.dict(os.environ, {'PATH': os.pathsep.join(['.', str(cwd_dir)])}, clear=False):
                    command = scheduled.notify_command('Beyin: test', platform='linux')
            finally:
                os.chdir(old_cwd)

            self.assertIsNone(command)

    @unittest.skipUnless(os.name == 'nt', 'Windows NTFS junction test')
    def test_run_and_session_notice_refuse_ntfs_junction_state(self):
        with tempfile.TemporaryDirectory(prefix='beyin-sched-junc-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            victim = base / 'victim'
            state_link = base / 'state-junction'
            vault.mkdir()
            victim.mkdir()
            sentinel = victim / scheduled.NOTICE_FILE
            sentinel.write_text(
                '{"schema": 1, "at": "2026-01-01T00:00:00Z", "text": "Beyin: keep me"}\n',
                encoding='utf-8',
            )
            self._make_junction(state_link, victim)
            try:
                with self.assertRaises(OSError):
                    scheduled.run(vault, state_link, vault / 'beyin.py', now=1700000000)
                self.assertEqual(scheduled.session_notice(state_link), '')
                self.assertTrue(sentinel.exists(), 'session_notice deleted file through NTFS junction')
                self.assertFalse((victim / scheduled.LOCK_FILE).exists(), 'run created lock through NTFS junction')
                self.assertFalse((victim / scheduled.RECORD_FILE).exists(), 'run wrote record through NTFS junction')
            finally:
                self._remove_junction(state_link)


if __name__ == '__main__':
    unittest.main()
