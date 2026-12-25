"""Tests for dd destructive write blocking in extras/silme-kapisi/kapi.py."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_dd_test', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


class DdDeviceWipeTest(unittest.TestCase):
    def test_blocks_dd_to_block_devices(self):
        for cmd in (
            'dd if=/dev/zero of=/dev/sda bs=1M',
            'dd if=/dev/zero of=/dev/nvme0n1',
            'dd if=/dev/urandom of=/dev/disk0',
            'dd of=/dev/sdb if=/tmp/image.iso status=progress',
            'sudo dd if=/dev/zero of=/dev/sda',
            "bash -c 'dd if=/dev/zero of=/dev/sda'",
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'expected block for: {cmd}')

    def test_blocks_dd_overwriting_regular_file_outside_tmp(self):
        for cmd in (
            'dd if=/dev/zero of=important.db bs=1 count=1',
            'dd if=/dev/zero of=/home/user/kasa-ornek/disk.img bs=1M',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'expected block for: {cmd}')

    def test_allows_dd_to_safe_dev_targets_and_tmp(self):
        for cmd in (
            'dd if=/dev/zero of=/dev/null bs=1M count=1',
            'dd if=/dev/urandom of=/dev/stdout bs=16 count=1',
            'dd if=/dev/zero of=/tmp/test.img bs=1M count=1',
            'dd if=/tmp/in.bin bs=1024 count=2',
            'dd --help',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'unexpected block for: {cmd}')


if __name__ == '__main__':
    unittest.main()
