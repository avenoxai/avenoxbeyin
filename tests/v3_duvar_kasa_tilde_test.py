from pathlib import Path
import os, tempfile, unittest
from unittest.mock import patch
from v3_package_helpers import ROOT, isolated_env, run_python
from v3_duvar_inplace_download_write_test import duvar

class DuvarKasaTildeTest(unittest.TestCase):
    def test_kasa_and_rules_under_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = isolated_env(root / 'home')
            vault = root / 'home/kasa-Şule'
            vault.mkdir()
            target = str((vault / 'app.py').resolve())
            with patch.dict(os.environ, env, clear=True):
                self.assertTrue(duvar.kasada_kod(target, '~/kasa-Şule'))
            (vault.parent / 'Kurallar.md').write_text('- Kod yazma <!-- beyin-guard:no-code-in-vault -->', encoding='utf-8')
            event = dict(tool_name='Write', cwd=str(root), tool_input=dict(file_path=target))
            args = ['kanca', '--kurallar', '~/Kurallar.md', '--kasa', '~/kasa-Şule']
            done = run_python(ROOT / 'extras/kesin-sinirlar/duvar.py', args, root, env, event)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn(b'no-code-in-vault', done.stderr)
