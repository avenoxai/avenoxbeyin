"""Silme kapısı: git -o/-e değerinde -n ile dry-run taklidi, --prune ve update-ref -d."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_git_dryrun', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/proje'


class GitDryRunSpoofAndPruneTest(unittest.TestCase):
    def test_push_and_clean_option_value_cannot_spoof_dry_run(self):
        for cmd in (
            'git push -o -n --force origin main',
            'git push --push-option -n --force origin main',
            'git push -o -n --delete origin feature',
            'git push -o -n origin +main',
            'git clean -e -n -fd',
            'git clean --exclude -n -fd',
            'git clean -e -n --force',
            'git push -o ci.skip --force origin main',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'engellenmedi: {cmd}')

    def test_legitimate_dry_run_and_non_force_push_allowed(self):
        for cmd in (
            'git push --force --dry-run origin main',
            'git push -fn origin main',
            'git push -o -n origin main',
            'git clean -nd',
            'git clean -e "*.log" -nd',
            'git clean --exclude "*.log" --dry-run -f',
            'git push -o -f origin main',
            'git clean -e -f -d',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'yanlış engel: {cmd}')

    def test_push_prune_and_update_ref_delete_blocked(self):
        for cmd in (
            'git push --prune origin main',
            'git push --prune origin',
            'git update-ref -d refs/heads/main',
            'git update-ref -d refs/heads/feature old-sha',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNotNone(kapi.neden(cmd, CWD), f'engellenmedi: {cmd}')

        for cmd in (
            'git push --prune --dry-run origin main',
            'git update-ref refs/heads/feature new-sha',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(kapi.neden(cmd, CWD), f'yanlış engel: {cmd}')


if __name__ == '__main__':
    unittest.main()
