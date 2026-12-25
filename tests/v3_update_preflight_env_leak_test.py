import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_update as update_mod  # noqa: E402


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


class UpdatePreflightEnvLeakTest(unittest.TestCase):
    def test_preflight_filters_secret_and_loader_env(self):
        with tempfile.TemporaryDirectory(prefix='avx-upd-preflight-') as tmp:
            root = Path(tmp)
            stage = root / 'stage'
            stage.mkdir()
            dump = root / 'child_env.json'
            fake_cli = (
                'import json, os, sys\n'
                f'open({str(dump)!r}, "w", encoding="utf-8").write(json.dumps(dict(os.environ)))\n'
                'cmd = sys.argv[5] if len(sys.argv) > 5 else ""\n'
                'if cmd == "context":\n'
                '    print(json.dumps({"records": [{"id": "release-probe"}]}))\n'
                'elif cmd in ("sync", "receipt"):\n'
                '    print(json.dumps({"status": "succeeded"}))\n'
                'else:\n'
                '    print(json.dumps({"status": "ok"}))\n'
            ).encode('utf-8')
            env_patch = dict(LEAKED_VARS)
            with mock.patch.dict(os.environ, env_patch, clear=False):
                update_mod._preflight(stage, {'scripts/beyin_v3.py': fake_cli})
            child_env = {k.upper(): v for k, v in json.loads(dump.read_text(encoding='utf-8')).items()}
            leaked = [k for k in LEAKED_VARS if k.upper() in child_env]
            self.assertEqual(leaked, [], f'Secrets/loader vars leaked to preflight child: {leaked}')
            self.assertEqual(child_env.get('PYTHONDONTWRITEBYTECODE'), '1')
            self.assertEqual(child_env.get('PYTHONNOUSERSITE'), '1')
            self.assertEqual(child_env.get('BEYIN_UPDATES_OFF'), '1')
            self.assertEqual(child_env.get('BEYIN_V3_NO_SPAWN'), '1')
            if os.name == 'nt':
                self.assertEqual(child_env.get('NODEFAULTCURRENTDIRECTORYINEXEPATH'), '1')


if __name__ == '__main__':
    unittest.main()
