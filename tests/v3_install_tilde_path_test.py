"""The installer opens a quoted "~/..." as the home folder, so every client file it plans names the real vault."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InstallTildePathTest(unittest.TestCase):
    def test_quoted_tilde_vault_and_state_open_in_the_home_folder(self):
        with tempfile.TemporaryDirectory(prefix='v3-install-tilde-') as tmp:
            home = Path(tmp).resolve() / 'ev'
            vault, elsewhere = home / 'kasa-Şule', home / 'baska'
            vault.mkdir(parents=True)
            elsewhere.mkdir()
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), PYTHONUTF8='1')
            done = subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', '~/kasa-Şule',
                                   '--state', '~/durum'], cwd=elsewhere, env=env, capture_output=True,
                                  text=True, encoding='utf-8', timeout=300)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            pin = json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
            self.assertEqual(Path(pin['state']), home / 'durum')
            self.assertEqual(list(elsewhere.iterdir()), [])
            for name in ('.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts'):
                self.assertIn(json.dumps(str(vault)), (vault / name).read_text(encoding='utf-8'), name)


if __name__ == '__main__':
    unittest.main()
