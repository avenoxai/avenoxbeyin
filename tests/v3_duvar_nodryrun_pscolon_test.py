import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extras' / 'kesin-sinirlar'))

import duvar  # noqa: E402


class TestDuvarNoDryRunAndPsColon(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.vault = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _check(self, tool, command, *, powershell=False):
        return duvar.karar(
            {'tool_name': tool, 'tool_input': {'command': command}, 'cwd': self.vault},
            {'git-destructive', 'no-code-in-vault'},
            self.vault,
            powershell=powershell,
        )

    def test_git_no_dry_run_overrides_dry_run_flag(self):
        blocked = (
            'git push -n --force --no-dry-run origin main',
            'git push --dry-run --force --no-dry-run origin main',
            'git push -nf --no-dry-run origin main',
            'git push origin +main -n --no-dry-run',
            'git clean -n -f --no-dry-run',
            'git clean --dry-run -fdx --no-dry-run',
            'git clean -nfd --no-dry-run',
        )
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                result = self._check('Bash', cmd)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], 'git-destructive')

    def test_git_dry_run_without_no_dry_run_still_allowed(self):
        allowed = (
            'git push -n --force origin main',
            'git push --dry-run --force origin main',
            'git clean -n -f',
            'git clean --dry-run -fd',
        )
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self._check('Bash', cmd))

    def test_powershell_colon_bound_path_parameters_blocked(self):
        blocked = (
            "Set-Content -Path:app.py -Value 'x'",
            "Set-Content -LiteralPath:scripts/run.ps1 -Value 'x'",
            "Out-File -FilePath:tool.py",
            "Add-Content -Path:helper.js 'x'",
            "Tee-Object -FilePath:out.py",
            "Set-Content -Path:'sub/mod.py' -Value 'x'",
        )
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                result = self._check('PowerShell', cmd, powershell=True)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], 'no-code-in-vault')

    def test_powershell_whatif_false_does_not_bypass(self):
        blocked = (
            "Set-Content -Path:app.py -Value 'x' -WhatIf:$false",
            "Out-File -FilePath app.py -WhatIf:$false",
        )
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                result = self._check('PowerShell', cmd, powershell=True)
                self.assertIsNotNone(result)
                self.assertEqual(result[0], 'no-code-in-vault')

    def test_powershell_whatif_true_and_markdown_allowed(self):
        allowed = (
            "Set-Content -Path:app.py -Value 'x' -WhatIf",
            "Set-Content -Path:app.py -Value 'x' -WhatIf:$true",
            "Set-Content -Path:notes.md -Value 'x'",
        )
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertIsNone(self._check('PowerShell', cmd, powershell=True))


if __name__ == '__main__':
    unittest.main()
