import base64
import importlib.util
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts' / 'beyin_v3_launchers.py'


def _load_module():
    spec = importlib.util.spec_from_file_location('beyin_v3_launchers_under_test', SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LaunchersVaultTildeTest(unittest.TestCase):
    def test_plan_launchers_expands_tilde_vault_path(self):
        launchers = _load_module()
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
                    planned = launchers.plan_launchers('~/kasa-Şule', str(fake_home / 'state'))
            finally:
                os.chdir(old_cwd)

            expected_entry = str(fake_vault.resolve() / 'beyin.py')
            if os.name == 'nt':
                body = planned['Beyni Guncelle.cmd'].decode('ascii')
                match = re.search(r'-EncodedCommand\s+([A-Za-z0-9+/=]+)', body)
                self.assertIsNotNone(match, body)
                decoded = base64.b64decode(match.group(1)).decode('utf-16le')
                self.assertIn(expected_entry, decoded)
                self.assertNotIn(str(other_cwd / '~'), decoded)
            else:
                shell_name = next(name for name in planned if name.endswith(('.command', '.sh')))
                shell_body = planned[shell_name].decode('utf-8')
                self.assertIn(expected_entry, shell_body)
                self.assertNotIn(str(other_cwd / '~'), shell_body)


if __name__ == '__main__':
    unittest.main()
