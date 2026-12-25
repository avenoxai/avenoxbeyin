import importlib.util
from pathlib import Path
import unittest


def _load_duvar():
    path = Path(__file__).resolve().parents[1] / 'extras' / 'kesin-sinirlar' / 'duvar.py'
    spec = importlib.util.spec_from_file_location('duvar_git_dryrun', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


duvar = _load_duvar()


class TestDuvarGitDryRunBypass(unittest.TestCase):
    def _check(self, cmd):
        return duvar.karar(
            {'tool_name': 'Bash', 'tool_input': {'command': cmd}, 'cwd': '/tmp/repo'},
            {'git-destructive'},
            None,
        )

    def test_clean_exclude_pattern_does_not_mask_force(self):
        for cmd in (
            'git clean -e -n -f',
            'git clean -e --dry-run -fd',
            'git clean -e foo -f -- -n',
        ):
            with self.subTest(cmd=cmd):
                res = self._check(cmd)
                self.assertEqual(res, ('git-destructive', 'git clean -f'))

    def test_push_option_value_does_not_mask_force(self):
        for cmd in (
            'git push -o -n --force',
            'git push -o --dry-run --force origin main',
            'git push --push-option -n --force',
            'git push --push-option --dry-run -f',
            'git push --force -- --dry-run',
            'git push --force -- -n',
        ):
            with self.subTest(cmd=cmd):
                res = self._check(cmd)
                self.assertEqual(res, ('git-destructive', 'zorla push'))

    def test_real_dry_run_remains_allowed(self):
        for cmd in (
            'git push --force --dry-run',
            'git push -fn origin main',
            'git clean -fdn',
            'git clean -f --dry-run',
            'git clean -e "*.log" -n -f',
            'git push -o ci.skip -n --force',
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self._check(cmd))


if __name__ == '__main__':
    unittest.main()
