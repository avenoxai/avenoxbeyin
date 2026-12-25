"""A BOM in .beyin-version (Notepad, PowerShell 5.1) must not stop the installer behind an update (#2209)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BOM = b'\xef\xbb\xbf'


class InstallVersionBomTest(unittest.TestCase):
    def test_bom_stamp_is_replaced_and_another_version_is_still_a_conflict(self):
        with tempfile.TemporaryDirectory(prefix='v3-install-stamp-') as tmp:
            root = Path(tmp).resolve()
            vault = root / 'kasa'
            vault.mkdir()
            env = dict(os.environ, HOME=str(root / 'ev'), USERPROFILE=str(root / 'ev'), PYTHONUTF8='1')

            def install(version):
                return subprocess.run([sys.executable, str(ROOT / 'scripts/install_v3.py'), '--vault', str(vault),
                                       '--state', str(root / 'durum'), '--version', version], cwd=root, env=env,
                                      capture_output=True, text=True, encoding='utf-8', timeout=300)

            first = install('3.90.0')
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            stamp = vault / '.beyin-version'
            for old, new, end in (('3.90.0', '3.91.0', b'\n'), ('3.91.0', '3.92.0', b'\r\n')):
                stamp.write_bytes(BOM + old.encode() + end)
                done = install(new)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(stamp.read_bytes(), new.encode() + b'\n')
            stamp.write_bytes(BOM + b'3.89.0\n')
            refused = install('3.93.0')
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn('managed file changed .beyin-version', refused.stdout + refused.stderr)


if __name__ == '__main__':
    unittest.main()
