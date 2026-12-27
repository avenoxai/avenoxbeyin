from pathlib import Path
import tempfile, unittest
from v3_package_helpers import ROOT, isolated_env, run_python

class DuvarWriteTildeTest(unittest.TestCase):
    def test_write_and_patch_to_vault_under_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env, vault = isolated_env(root), root / 'kasa-Şule'
            vault.mkdir()
            rules = vault / 'Kurallar.md'
            rules.write_text('- Kod yazma <!-- beyin-guard: no-code-in-vault -->', encoding='utf-8')
            cwd = root / 'work'
            cwd.mkdir()
            command = "*** Begin Patch\n*** Add File: ~/kasa-Şule/betik.py\n+print(1)\n*** End Patch\n"
            for tool, data in [('Write', dict(file_path='~/kasa-Şule/arac.py')), ('apply_patch', dict(command=command))]:
                with self.subTest(tool):
                    event = dict(tool_name=tool, tool_input=data, cwd=str(cwd))
                    args = ['kanca', '--kurallar', rules, '--kasa', vault]
                    done = run_python(ROOT / 'extras/kesin-sinirlar/duvar.py', args, cwd, env, event)
                    self.assertEqual(done.returncode, 2, done.stderr)
                    self.assertIn(b'no-code-in-vault', done.stderr)
