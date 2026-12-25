"""Silme kapısı: python -c satır içi silme çağrıları denetimi."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_py_c', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


class SilmeKapisiPythonCTest(unittest.TestCase):
    def test_blocks_destructive_python_c(self):
        komutlar = [
            "python3 -c \"import shutil; shutil.rmtree('kasa-ornek')\"",
            "python -c \"import os; os.remove('not.md')\"",
            "python3 -c \"import os; os.unlink('not.md')\"",
            "python3 -u -c \"import os; os.rmdir('klasor')\"",
            "python3 -c \"import os; os.removedirs('a/b')\"",
            "python3 -c\"import shutil; shutil.rmtree('kasa-ornek')\"",
            "python3 -c \"from shutil import rmtree as rt; rt('kasa-ornek')\"",
            "python3 -c \"from pathlib import Path; Path('not.md').unlink()\"",
            "python3 -c \"import pathlib; pathlib.Path('klasor').rmdir()\"",
            "python3 -c \"import subprocess; subprocess.run(['rm', '-rf', 'kasa-ornek'])\"",
            "python3 -c \"import os; os.system('rm -rf kasa-ornek')\"",
            "python3 -W ignore -c \"import os; os.remove('not.md')\"",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, CWD))

    def test_allows_safe_and_tmp_python_c(self):
        serbest = [
            "python3 -c \"print('hello')\"",
            "python3 -c \"print('shutil.rmtree(kasa-ornek)')\"",
            "python3 -c \"import os; print(os.listdir('.'))\"",
            "python3 -c \"import os; os.remove('/tmp/ornek-test.txt')\"",
            "python3 -c \"import shutil; shutil.rmtree('/tmp/ornek-dizin')\"",
            "python3 -c \"from pathlib import Path; Path('/tmp/ornek.txt').unlink()\"",
        ]
        for komut in serbest:
            with self.subTest(komut=komut):
                self.assertIsNone(kapi.neden(komut, CWD))


if __name__ == '__main__':
    unittest.main()
