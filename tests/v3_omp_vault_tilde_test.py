import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts' / 'beyin_v3_omp.py'


def _load_module():
    spec = importlib.util.spec_from_file_location('beyin_v3_omp_under_test', SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OmpVaultTildeTest(unittest.TestCase):
    def test_plan_plugin_expands_tilde_vault_path(self):
        omp = _load_module()
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / 'user'
            fake_vault = fake_home / 'kasa-Şule'
            fake_vault.mkdir(parents=True)
            other_cwd = Path(tmp) / 'other-cwd'
            other_cwd.mkdir(parents=True)

            env = {
                'HOME': str(fake_home),
                'USERPROFILE': str(fake_home),
                'APPDATA': str(fake_home / 'AppData' / 'Roaming'),
            }
            old_cwd = os.getcwd()
            try:
                os.chdir(other_cwd)
                with patch.dict(os.environ, env, clear=False):
                    planned = omp.plan_plugin('~/kasa-Şule', str(fake_home / 'state'))
            finally:
                os.chdir(old_cwd)

            source = planned['.omp/hooks/pre/beyin-v3.ts'].decode('utf-8')
            expected_vault = str(fake_vault.resolve())
            expected_line = f'const VAULT = process.env.BEYIN_VAULT || {json.dumps(expected_vault)}'
            self.assertIn(expected_line, source)
            self.assertNotIn(str(other_cwd / '~'), source)


if __name__ == '__main__':
    unittest.main()
