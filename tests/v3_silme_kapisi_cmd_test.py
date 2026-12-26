import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extras' / 'silme-kapisi'))

import kapi  # noqa: E402


class TestSilmeKapisiCmd(unittest.TestCase):
    def test_cmd_c_destructive_commands_blocked(self):
        cases = (
            ('cmd /c git reset --hard', 'git reset --hard'),
            ('cmd.exe /c git reset --hard HEAD~1', 'git reset --hard'),
            ('cmd //c git clean -fd', 'git clean -f'),
            ('cmd /s/c git push --force origin main', 'git push --force'),
            ('cmd /c"git reset --hard"', 'git reset --hard'),
            ('cmd /c rmdir /s /q C:\\important', 'CMD ile silme'),
            ('cmd /c rd /s /q important', 'CMD ile silme'),
            ('cmd /c del /f /q C:\\important\\notes.txt', 'CMD ile silme'),
            ('cmd /c "del /f /q C:\\important\\notes.txt"', 'CMD ile silme'),
            ('cmd /c erase important.txt', 'CMD ile silme'),
            ('cmd.exe /c rmdir /s /q "C:\\my folder\\data"', 'CMD ile silme'),
            ('cmd //c del /q data.txt', 'CMD ile silme'),
            ('cmd /c "echo ok & del /f secret.txt"', 'CMD ile silme'),
            ('cmd /c "echo ok && rmdir /s /q data"', 'CMD ile silme'),
            ('cmd /c "echo ok || erase data.txt"', 'CMD ile silme'),
            ('cmd /c @del /f secret.txt', 'CMD ile silme'),
            ('cmd /k rmdir /s /q data', 'CMD ile silme'),
            ('cmd /c powershell -Command "Remove-Item -Recurse -Force data"', 'PowerShell ile silme'),
            ('cmd /c rm -rf important', 'rm (/tmp dışı)'),
        )
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertEqual(kapi.neden(command, '/work'), expected)

    def test_cmd_c_safe_and_tmp_commands_allowed(self):
        with mock.patch.object(kapi, 'GECICI', ('/tmp/',)):
            safe = (
                'cmd /c echo hello',
                'cmd /c echo del important.txt',
                'cmd /c echo rmdir /s /q important',
                'cmd /c rem del important.txt',
                'cmd /c rem git reset --hard',
                'cmd /c dir',
                'cmd /c git status',
                'cmd /c del /f /q /tmp/scratch.txt',
                'cmd /c rmdir /s /q /tmp/scratch-dir',
                'cmd /c "echo ok & echo del important.txt"',
            )
            for command in safe:
                with self.subTest(command=command):
                    self.assertIsNone(kapi.neden(command, '/work'))

    def test_cmd_c_piped_stdin_without_flag(self):
        self.assertEqual(kapi.neden('echo "del /f important.txt" | cmd', '/work'), 'CMD ile silme')
        self.assertEqual(kapi.neden('echo "rmdir /s /q data" | cmd.exe /q', '/work'), 'CMD ile silme')


if __name__ == '__main__':
    unittest.main()
