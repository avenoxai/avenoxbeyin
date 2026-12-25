"""Silme kapısı: find ile geç -f ve -files0-from bypass denetimi."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_find_f', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


class SilmeKapisiFindFBypassTest(unittest.TestCase):
    def test_blocks_late_find_f_and_files0_from(self):
        komutlar = [
            "find /tmp/safe -f /home/user/kasa-ornek -delete",
            "find /tmp/safe -f /home/user/kasa-ornek -exec rm -rf {} +",
            "find /tmp/safe -files0-from list.txt -delete",
            "find /tmp/safe -files0-from=list.txt -exec rm {} +",
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, CWD))

    def test_allows_safe_tmp_find_and_exec_flag(self):
        serbest = [
            "find /tmp/safe -delete",
            "find /tmp/safe -f /tmp/other -delete",
            "find /tmp/safe -exec grep -f /home/user/kasa-ornek/pat.txt {} ;",
            "find /tmp/safe -exec echo -f /home/user/kasa-ornek {} +",
        ]
        for komut in serbest:
            with self.subTest(komut=komut):
                self.assertIsNone(kapi.neden(komut, CWD))


if __name__ == '__main__':
    unittest.main()
