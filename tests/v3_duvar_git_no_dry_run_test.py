"""duvar.py git_nedeni: --no-dry-run overrides earlier --dry-run / -n flags."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DUVAR = ROOT / 'extras/kesin-sinirlar/duvar.py'
spec = importlib.util.spec_from_file_location('duvar_git_no_dry_run', DUVAR)
duvar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(duvar)


class DuvarGitNoDryRunTest(unittest.TestCase):
    def bak(self, komut):
        olay = {'tool_name': 'Bash', 'tool_input': {'command': komut}, 'cwd': '/home/user/kasa-ornek'}
        sonuc = duvar.karar(olay, {'git-destructive'}, '/home/user/kasa-ornek')
        return sonuc and sonuc[0]

    def test_no_dry_run_re_enables_destructive_git(self):
        blocked = (
            'git push --dry-run --no-dry-run --force origin main',
            'git push -n --no-dry-run --force origin main',
            'git push --force --dry-run --no-dry-run',
            'git push -nf --no-dry-run',
            'git push --dry-run --no-dry-run origin +main',
            'git clean -nf --no-dry-run',
            'git clean -fd --dry-run --no-dry-run',
            'git clean -fn --no-dry-run',
            'git push --no-dry-run --dry-run --no-dry-run --force',
            'git reset --hard --dry-run',
            'git filter-branch --dry-run HEAD',
        )
        for komut in blocked:
            with self.subTest(komut=komut):
                self.assertEqual(self.bak(komut), 'git-destructive')

    def test_effective_dry_run_remains_allowed(self):
        allowed = (
            'git push --dry-run --force origin main',
            'git push -nf origin main',
            'git push --no-dry-run --dry-run --force origin main',
            'git push --no-dry-run -n --force origin main',
            'git clean -nf',
            'git clean --no-dry-run --dry-run -fd',
            'git clean --no-dry-run -nf',
            'git filter-repo --dry-run',
        )
        for komut in allowed:
            with self.subTest(komut=komut):
                self.assertIsNone(self.bak(komut))


if __name__ == '__main__':
    unittest.main()
