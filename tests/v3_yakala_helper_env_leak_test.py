"""Regression tests ensuring beyin_v3_yakala helper subprocesses do not inherit secrets or loader hooks."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402


class HelperEnvLeakTest(unittest.TestCase):
    def test_launch_strips_secrets_and_loader_hooks(self):
        fake_env = {
            'PATH': os.environ.get('PATH', '/usr/bin'),
            'LANG': 'en_US.UTF-8',
            'TMP': tempfile.gettempdir(),
            'BEYIN_WHISPER_MODEL': 'large-v3',
            'OPENAI_API_KEY': 'sk-test-openai-secret',
            'ANTHROPIC_API_KEY': 'sk-ant-test-secret',
            'OPENROUTER_API_KEY': 'or-test-secret',
            'GITHUB_TOKEN': 'ghp_testsecret',
            'GH_TOKEN': 'ghp_testsecret2',
            'AWS_SECRET_ACCESS_KEY': 'aws-secret-value',
            'AWS_ACCESS_KEY_ID': 'AKIAEXAMPLE',
            'NPM_TOKEN': 'npm_testsecret',
            'NODE_AUTH_TOKEN': 'node_testsecret',
            'AUDD_API_TOKEN': 'audd-secret',
            'BEYIN_JEV_ENDPOINT': 'https://example.invalid',
            'LD_PRELOAD': '/tmp/evil.so',
            'DYLD_INSERT_LIBRARIES': '/tmp/evil.dylib',
            'PYTHONSTARTUP': '/tmp/evil.py',
            'PYTHONPATH': '/tmp/evil_pkg',
            'NODE_OPTIONS': '--require /tmp/evil.js',
            'NPM_CONFIG_SCRIPT_SHELL': '/tmp/evil.sh',
            'SSH_AUTH_SOCK': '/tmp/ssh.sock',
            'CUSTOM_PASSWORD': 'hunter2',
        }
        captured = {}

        class FakeResult:
            returncode = 0
            stdout = b'ok'
            stderr = b''

        def fake_run(command, **kwargs):
            captured['env'] = dict(kwargs.get('env', {}))
            return FakeResult()

        with mock.patch.dict(os.environ, fake_env, clear=True):
            with mock.patch.object(yakala, '_windows_run', side_effect=lambda cmd, timeout, cwd, env, **kw: (captured.setdefault('env', dict(env)) and 0, 'ok', '')), \
                 mock.patch.object(yakala.subprocess, 'run', side_effect=fake_run):
                code, out, _ = yakala._run([sys.executable, '--version'], timeout=10)

        self.assertEqual(code, 0)
        self.assertEqual(out, 'ok')
        env = captured['env']
        self.assertEqual(env.get('PYTHONIOENCODING'), 'utf-8')
        self.assertEqual(env.get('NO_COLOR'), '1')
        self.assertEqual(env.get('YTDLP_NO_PLUGINS'), '1')
        self.assertEqual(env.get('BEYIN_WHISPER_MODEL'), 'large-v3')
        self.assertEqual(env.get('LANG'), 'en_US.UTF-8')
        for blocked in (
            'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'OPENROUTER_API_KEY',
            'GITHUB_TOKEN', 'GH_TOKEN', 'AWS_SECRET_ACCESS_KEY', 'AWS_ACCESS_KEY_ID',
            'NPM_TOKEN', 'NODE_AUTH_TOKEN', 'AUDD_API_TOKEN', 'BEYIN_JEV_ENDPOINT',
            'LD_PRELOAD', 'DYLD_INSERT_LIBRARIES', 'PYTHONSTARTUP', 'PYTHONPATH',
            'NODE_OPTIONS', 'NPM_CONFIG_SCRIPT_SHELL', 'SSH_AUTH_SOCK', 'CUSTOM_PASSWORD',
        ):
            self.assertNotIn(blocked, env, f'{blocked} leaked to helper subprocess')

    def test_launch_preserves_guard_proxy_while_stripping_secrets(self):
        fake_env = {
            'PATH': os.environ.get('PATH', '/usr/bin'),
            'HTTP_PROXY': 'http://proxy.example:8080',
            'HTTPS_PROXY': 'http://proxy.example:8443',
            'NO_PROXY': 'localhost,127.0.0.1',
            'OPENAI_API_KEY': 'sk-test-secret',
            'node_options': '--inspect',
        }

        class FakeGuard:
            url = 'http://user:pass@127.0.0.1:12345'

        captured = {}
        with mock.patch.dict(os.environ, fake_env, clear=True):
            yakala._HELPER_NETWORK.guard = FakeGuard()
            try:
                with mock.patch.object(yakala, '_windows_run', side_effect=lambda cmd, timeout, cwd, env, **kw: (captured.setdefault('env', dict(env)) and 0, 'ok', '')), \
                     mock.patch.object(yakala.subprocess, 'run', side_effect=lambda cmd, **kw: (captured.setdefault('env', dict(kw.get('env', {}))) and mock.Mock(returncode=0, stdout=b'ok', stderr=b''))):
                    yakala._run([sys.executable, '--version'], timeout=10)
            finally:
                yakala._HELPER_NETWORK.guard = None

        env = captured['env']
        self.assertEqual(env.get('ALL_PROXY'), FakeGuard.url)
        self.assertEqual(env.get('npm_config_proxy'), 'http://proxy.example:8080')
        self.assertNotIn('NO_PROXY', env)
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('node_options', env)


if __name__ == '__main__':
    unittest.main()
