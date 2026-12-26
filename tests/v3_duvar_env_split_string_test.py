"""duvar.py must split env -S / --split-string commands instead of skipping them."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
DUVAR = ROOT / 'extras/kesin-sinirlar/duvar.py'
sys.path.insert(0, str(DUVAR.parent))
spec = importlib.util.spec_from_file_location('kesin_sinirlar_env_split_string', DUVAR)
duvar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(duvar)


class DuvarEnvSplitStringTest(unittest.TestCase):
    def test_env_split_string_blocks_destructive_and_vault_code_commands(self):
        cases = [
            ('env -S "git push --force"', {'git-destructive'}, ('git-destructive', 'zorla push')),
            ('env -S git reset --hard', {'git-destructive'}, ('git-destructive', 'git reset --hard')),
            ('env -S"git reset --hard"', {'git-destructive'}, ('git-destructive', 'git reset --hard')),
            ('env --split-string="touch /vault/app.py"', {'no-code-in-vault'}, ('no-code-in-vault', '/vault/app.py')),
            ('env -S "FOO=1 git push --force"', {'git-destructive'}, ('git-destructive', 'zorla push')),
        ]
        for cmd, guards, expected in cases:
            with self.subTest(cmd=cmd):
                self.assertEqual(duvar.kabuk_nedeni(cmd, '/tmp', guards, '/vault'), expected)

    def test_env_safe_commands_remain_allowed(self):
        for cmd in (
            'env -uSSH_AUTH_SOCK git status',
            'env -S "git status"',
            'env -S "echo ok"',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(duvar.kabuk_nedeni(cmd, '/tmp', {'git-destructive', 'no-code-in-vault'}, '/vault'))


if __name__ == '__main__':
    unittest.main()
