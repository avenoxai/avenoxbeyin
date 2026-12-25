"""Silme kapısı: chmod 000 / a-rwx ile sahip erişimini kilitleme koruması."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_chmod_lockout', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/proje'


class ChmodLockoutTest(unittest.TestCase):
    def test_chmod_lockout_blocked_outside_tmp(self):
        for cmd in (
            'chmod 000 notes.md',
            'chmod 0000 notes.md',
            'chmod -R 000 kasa-ornek',
            'chmod a-rwx notes.md',
            'chmod ugo-rwx notes.md',
            'chmod -rwx notes.md',
            'chmod u-rwx notes.md',
            'chmod a= notes.md',
            'chmod u= notes.md',
            'chmod --recursive 000 src/',
            'bash -c "chmod 000 notes.md"',
            'sudo chmod 000 /etc/shadow',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'engellenmedi: {cmd}')

    def test_chmod_normal_modes_and_tmp_allowed(self):
        for cmd in (
            'chmod +x script.sh',
            'chmod u+x script.sh',
            'chmod 600 secret.key',
            'chmod 644 notes.md',
            'chmod 755 bin/',
            'chmod -R u+rw docs/',
            'chmod go-rwx secret.key',
            'chmod 000 /tmp/locktest',
            'touch /tmp/a && chmod 000 /tmp/a',
            'touch local.tmp && chmod 000 local.tmp',
            'chmod --help',
            'chmod --version',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'yanlış engel: {cmd}')


if __name__ == '__main__':
    unittest.main()
