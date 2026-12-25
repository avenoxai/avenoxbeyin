"""Red-team tests for PowerShell / pwsh -EncodedCommand and destructive cmdlet bypasses in silme-kapisi."""
import base64
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_ps', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


def _enc(text):
    return base64.b64encode(text.encode('utf-16le')).decode('ascii')


class PowerShellEncodedBypassTest(unittest.TestCase):
    def test_encoded_destructive_commands_are_blocked(self):
        cases = [
            f'powershell -EncodedCommand {_enc("Remove-Item -Recurse -Force C:/important")}',
            f'powershell.exe -NoProfile -enc {_enc("rm -rf /important")}',
            f'pwsh -e {_enc("Remove-Item ./data -Force")}',
            f'pwsh.exe -NonInteractive -ec {_enc("ri -r -fo ./data")}',
            f'powershell -EncodedCommand {_enc("del /s /q C:/data")}',
            f'powershell -EncodedCommand {_enc("git reset --hard HEAD~1")}',
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertIsNotNone(kapi.neden(command, CWD), f'bypassed: {command}')

    def test_plain_destructive_powershell_commands_are_blocked(self):
        cases = [
            'pwsh -Command "Remove-Item -Recurse -Force ./data"',
            'powershell -c "del /s /q C:\\\\data"',
            'powershell -Command "rd /s /q C:\\\\data"',
            'powershell -Command "rmdir -Recurse ./data"',
            'powershell -Command "ri -r ./data"',
            'pwsh -Command "Clear-Content ./important.txt"',
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertIsNotNone(kapi.neden(command, CWD), f'bypassed: {command}')

    def test_code_from_a_pipe_or_here_string_is_read(self):
        stopped = [
            'echo "git reset --hard" | pwsh -Command -', 'echo "rm -rf ~/x" | pwsh', 'pwsh -Command - <<< "git clean -fd"',
            'echo "Remove-Item -Recurse ./data" | powershell -NoProfile -Command -', "pwsh -Command - <<'E'\nRemove-Item ./data\nE",
            'echo "git reset --hard" | pwsh -File -',
        ]
        free = ['echo "Get-Date" | pwsh -Command -', 'echo "del x" | pwsh -File say.ps1', "pwsh -File say.ps1 <<'E'\nrd x\nE"]
        for command in stopped + free:
            with self.subTest(command=command):
                self.assertEqual(kapi.neden(command, CWD) is not None, command in stopped)

    def test_benign_powershell_commands_stay_allowed(self):
        cases = [
            f'powershell -EncodedCommand {_enc("Get-ChildItem C:/safe")}',
            f'pwsh -enc {_enc("Write-Host hello")}',
            'powershell -Command "Get-Date"',
            'pwsh -Command "Write-Host hello"',
            'powershell -EncodedCommand not-valid-base64!!!',
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertIsNone(kapi.neden(command, CWD), f'blocked benign: {command}')


if __name__ == '__main__':
    unittest.main()
