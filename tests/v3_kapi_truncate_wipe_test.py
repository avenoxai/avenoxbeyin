"""Silme kapısı: truncate, unlink, srm, wipe ve scrub koruması."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_truncate_wipe', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/proje'


class TruncateWipeTest(unittest.TestCase):
    def test_truncate_zero_and_shrink_blocked_outside_tmp(self):
        for cmd in (
            'truncate -s 0 data.db',
            'truncate -s0 data.db',
            'truncate --size=0 notes.md',
            'truncate --size 0 notes.md',
            'truncate -c -s 0 data.db',
            'truncate -s 100 data.db',
            'truncate -r empty.txt data.db',
            'bash -c "truncate -s 0 data.db"',
            'sudo truncate -s 0 /var/log/app.log',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'engellenmedi: {cmd}')

    def test_truncate_allows_tmp_created_grow_and_help(self):
        for cmd in (
            'truncate -s 0 /tmp/scratch.log',
            'truncate --size=0 /tmp/test.db',
            'touch local.tmp && truncate -s 0 local.tmp',
            'truncate -s +1024 data.db',
            'truncate --size=+10M disk.img',
            'truncate --help',
            'truncate --version',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'yanlış engel: {cmd}')

    def test_truncate_does_not_allow_tmp_with_non_tmp(self):
        self.assertIsNotNone(kapi.neden('truncate -s 0 /tmp/a data.db', CWD))

    def test_unlink_blocked_outside_tmp_and_allowed_in_tmp(self):
        for cmd in (
            'unlink notes.md',
            'unlink -- -weird.txt',
            'sudo unlink /home/user/proje/notes.md',
            'bash -c "unlink notes.md"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'engellenmedi: {cmd}')

        for cmd in (
            'unlink /tmp/scratch.txt',
            'touch temp.txt && unlink temp.txt',
            'unlink --help',
            'unlink --version',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'yanlış engel: {cmd}')

    def test_srm_wipe_scrub_blocked_everywhere(self):
        for cmd in (
            'srm -rf proje/',
            'srm /tmp/secret.key',
            'wipe -r proje/',
            'wipe -f /tmp/secret.key',
            'scrub /dev/sda',
            'bash -c "srm -f notes.md"',
            'eval "wipe -r kasa-ornek"',
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(kapi.neden(cmd, CWD), 'kalıcı silme', f'engellenmedi: {cmd}')


if __name__ == '__main__':
    unittest.main()
