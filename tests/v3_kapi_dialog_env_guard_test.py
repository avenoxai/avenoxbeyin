import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_kapi as kapi  # noqa: E402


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


class KapiDialogEnvGuardTest(unittest.TestCase):
    def test_run_filters_secret_and_loader_env(self):
        env = dict(os.environ)
        env.update(LEAKED_VARS)
        env['DISPLAY'] = ':0'
        env['WAYLAND_DISPLAY'] = 'wayland-0'
        probe = 'import json, os; print(json.dumps(dict(os.environ)))'
        with mock.patch.dict(os.environ, env, clear=True):
            result = kapi._run([sys.executable, '-I', '-c', probe])
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
        child_env = {k.upper(): v for k, v in json.loads(result.stdout.decode('utf-8')).items()}
        leaked = [k for k in LEAKED_VARS if k.upper() in child_env]
        self.assertEqual(leaked, [], f'Secrets/loader vars leaked to dialog helper: {leaked}')
        self.assertEqual(child_env.get('DISPLAY'), ':0')
        self.assertEqual(child_env.get('WAYLAND_DISPLAY'), 'wayland-0')
        if os.name == 'nt':
            self.assertEqual(child_env.get('NODEFAULTCURRENTDIRECTORYINEXEPATH'), '1')


if __name__ == '__main__':
    unittest.main()
