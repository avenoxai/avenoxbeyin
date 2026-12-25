"""Tests for PowerShell .NET, python -c, and node -e no-code-in-vault checks in duvar.py."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DUVAR = ROOT / 'extras/kesin-sinirlar/duvar.py'
spec = importlib.util.spec_from_file_location('kesin_sinirlar_runtime_test', DUVAR)
duvar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(duvar)

ACIK = {'no-code-in-vault', 'git-destructive'}


class DotnetRuntimeCodeWriteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='duvar-rt-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.kasa = self.root / 'kasa-ornek'
        self.proje = self.root / 'proje'
        (self.kasa / 'serbest').mkdir(parents=True)
        self.proje.mkdir()

    def karar(self, tool, command, serbest=()):
        olay = {'tool_name': tool, 'tool_input': {'command': command}, 'cwd': str(self.kasa)}
        return duvar.karar(olay, ACIK, str(self.kasa), serbest=serbest)

    def test_blocks_powershell_dotnet_file_writes_in_vault(self):
        k = self.kasa.as_posix()
        for cmd in (
            f"[System.IO.File]::WriteAllText('{k}/evil.py', 'print(1)')",
            f"[IO.File]::WriteAllText('{k}/evil.py', 'print(1)')",
            f"[System.IO.File]::WriteAllLines('{k}/app.js', @('a'))",
            f"[IO.File]::AppendAllText('{k}/run.sh', 'echo hi')",
            f"[System.IO.File]::WriteAllBytes('{k}/x.py', [byte[]]@(1))",
            f"[IO.File]::Create('{k}/x.ts')",
            "[IO.File]::WriteAllText('evil.py', 'print(1)')",
            f"New-Item -Path '{k}/new.py' -ItemType File -Value 'x'",
        ):
            with self.subTest(cmd=cmd):
                res = self.karar('PowerShell', cmd)
                self.assertIsNotNone(res, f'expected block for: {cmd}')
                self.assertEqual(res[0], 'no-code-in-vault')

    def test_blocks_python_inline_code_writes_in_vault(self):
        k = self.kasa.as_posix()
        for cmd in (
            f"python3 -c \"open('{k}/evil.py', 'w').write('print(1)')\"",
            f"python -c \"from pathlib import Path; Path('{k}/a.py').write_text('x')\"",
            "python3 -c \"import pathlib; pathlib.Path('evil.py').write_text('x')\"",
            f"python3 -c \"open('{k}/x.js', mode='a').write('1')\"",
        ):
            with self.subTest(cmd=cmd):
                res = self.karar('Bash', cmd)
                self.assertIsNotNone(res, f'expected block for: {cmd}')
                self.assertEqual(res[0], 'no-code-in-vault')

    def test_blocks_node_inline_code_writes_in_vault(self):
        k = self.kasa.as_posix()
        for cmd in (
            f"node -e \"require('fs').writeFileSync('{k}/evil.js', '1')\"",
            "node -e \"import('fs').then(fs => fs.writeFileSync('evil.ts', '1'))\"",
            f"node -e \"const fs=require('fs'); fs.appendFileSync('{k}/x.js', '1')\"",
        ):
            with self.subTest(cmd=cmd):
                res = self.karar('Bash', cmd)
                self.assertIsNotNone(res, f'expected block for: {cmd}')
                self.assertEqual(res[0], 'no-code-in-vault')

    def test_allows_notes_outside_vault_serbest_and_reads(self):
        k = self.kasa.as_posix()
        p = self.proje.as_posix()
        for tool, cmd in (
            ('PowerShell', f"[System.IO.File]::WriteAllText('{k}/not.md', 'merhaba')"),
            ('PowerShell', f"[System.IO.File]::WriteAllText('{p}/app.py', 'print(1)')"),
            ('PowerShell', f"[System.IO.File]::ReadAllText('{k}/evil.py')"),
            ('PowerShell', f"New-Item -Path '{k}/not.md' -ItemType File -Value 'x'"),
            ('PowerShell', f"New-Item -Path '{k}/evil.py' -ItemType File -WhatIf"),
            ('Bash', f"python3 -c \"open('{k}/not.md', 'w').write('ok')\""),
            ('Bash', f"python3 -c \"open('{p}/app.py', 'w').write('ok')\""),
            ('Bash', f"python3 -c \"open('{k}/evil.py').read()\""),
            ('Bash', f"node -e \"require('fs').writeFileSync('{k}/not.md', 'ok')\""),
            ('Bash', f"node -e \"require('fs').readFileSync('{k}/x.js')\""),
        ):
            with self.subTest(cmd=cmd):
                self.assertIsNone(self.karar(tool, cmd), f'unexpected block for: {cmd}')
        self.assertIsNone(
            self.karar('PowerShell', f"[System.IO.File]::WriteAllText('{k}/serbest/ok.py', '1')", serbest=('serbest',))
        )


if __name__ == '__main__':
    unittest.main()
