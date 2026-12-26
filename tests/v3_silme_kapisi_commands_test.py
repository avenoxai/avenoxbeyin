"""Silme kapısı (extras/silme-kapisi): PowerShell, dd and sqlite3 command lines it stops or lets through.

No command here is ever run; only the decision of the hook is tested."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_commands', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


def encoded(text):
    return base64.b64encode(text.encode('utf-16le')).decode('ascii')


STOPPED = {
    'dd to a block device': (
        'dd if=/dev/zero of=/dev/sda bs=1M',
        'dd if=/dev/zero of=/dev/nvme0n1',
        'dd if=/dev/urandom of=/dev/disk0',
        'dd of=/dev/sdb if=/tmp/image.iso status=progress',
        'sudo dd if=/dev/zero of=/dev/sda',
        "bash -c 'dd if=/dev/zero of=/dev/sda'",
    ),
    'encoded PowerShell': (
        f'powershell -EncodedCommand {encoded("Remove-Item -Recurse -Force C:/important")}',
        f'powershell.exe -NoProfile -enc {encoded("rm -rf /important")}',
        f'pwsh -e {encoded("Remove-Item ./data -Force")}',
        f'pwsh.exe -NonInteractive -ec {encoded("ri -r -fo ./data")}',
        f'powershell -EncodedCommand {encoded("del /s /q C:/data")}',
        f'powershell -EncodedCommand {encoded("git reset --hard HEAD~1")}',
    ),
    'plain PowerShell': (
        'pwsh -Command "Remove-Item -Recurse -Force ./data"',
        'powershell -c "del /s /q C:\\\\data"',
        'powershell -Command "rd /s /q C:\\\\data"',
        'powershell -Command "rmdir -Recurse ./data"',
        'powershell -Command "ri -r ./data"',
        'pwsh -Command "Clear-Content ./important.txt"',
        'Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor',
        'powershell -NoProfile -Command "Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor"',
        'powershell.exe -Command "remove-item \'C:/Users/ornek/not.md\'"',
        'pwsh -c "Get-ChildItem eski | Remove-Item"',
        'powershell -Command "Clear-Content gunluk.txt"',
        'pwsh -c "Remove-Item /tmp/a,C:/b"',
        'cd /tmp && pwsh -c "Remove-Item C:/Users/ornek/not.md"',
        r'cd /tmp && powershell -Command "del C:\Users\ornek\not.md"',
        'pwsh -c "Remove-Item -WhatIf eski; Remove-Item eski"',
        'pwsh -c "Remove-Item -ErrorAction Stop eski"',
        'Remove-Item /home/user/kasa-ornek/not.md -WhatIf:$false',
    ),
    'PowerShell code from a pipe or here-string': (
        'echo "git reset --hard" | pwsh -Command -',
        'echo "rm -rf ~/x" | pwsh',
        'pwsh -Command - <<< "git clean -fd"',
        'echo "Remove-Item -Recurse ./data" | powershell -NoProfile -Command -',
        "pwsh -Command - <<'E'\nRemove-Item ./data\nE",
        'echo "git reset --hard" | pwsh -File -',
    ),
}
# The value of an option is not the database: a file under /tmp there does not make prod.db a temporary one.
STOPPED_SQL = (
    'sqlite3 -init /tmp/init.sql prod.db "DROP TABLE users;"',
    'sqlite3 -cmd /tmp/x prod.db "DROP TABLE users;"',
    'sqlite3 -separator /tmp/sep prod.db "DROP TABLE users;"',
    'sqlite3 -header -init /tmp/init.sql prod.db "DELETE FROM users;"',
    'sqlite3 -init /tmp/init.sql /home/user/app.db "TRUNCATE TABLE logs;"',
    'sqlite3 -cmd ".mode csv" -init /tmp/x prod.db "DROP TABLE users;"',
    'sqlite3 -cmd "ATTACH \'prod.db\' AS p;" /tmp/a.db "DROP TABLE p.users;"',
)
FREE = {
    'dd to a file or a harmless device': (
        'dd if=/dev/zero of=disk.img bs=1M count=10',
        'dd if=/dev/zero of=/dev/shm/deneme bs=1M count=1',
        'dd if=/dev/zero of=/dev/null bs=1M count=1',
        'dd if=/dev/urandom of=/dev/stdout bs=16 count=1',
        'dd if=/dev/zero of=/tmp/test.img bs=1M count=1',
        'dd if=/tmp/in.bin bs=1024 count=2',
        'dd --help',
    ),
    'PowerShell': (
        f'powershell -EncodedCommand {encoded("Get-ChildItem C:/safe")}',
        f'pwsh -enc {encoded("Write-Host hello")}',
        'powershell -Command "Get-Date"',
        'pwsh -Command "Write-Host hello"',
        'powershell -EncodedCommand not-valid-base64!!!',
        'echo "Get-Date" | pwsh -Command -',
        'echo "del x" | pwsh -File say.ps1',
        "pwsh -File say.ps1 <<'E'\nrd x\nE",
        'powershell -Command "Get-ChildItem | Select-Object Name"',
        'Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor -WhatIf',
        'Remove-Item /tmp/gecici.txt',
        'powershell -Command "Remove-Item -Recurse eski -WhatIf"',
        'pwsh -c "Remove-Item -Recurse -Force /tmp/deneme; Get-Date"',
        'pwsh -c "if (Test-Path /tmp/x) { ri /tmp/x }"',
        'pwsh -c "Remove-Item Env:FOO"',
    ),
    'words that only look like one': (
        'ri Array',
        'kaydet "Git push --force kullanma"',
        'kaydet "RM 500 odendi"',
        'grep -rn Remove-Item .',
        'echo "ri is not a delete here"',
    ),
    'sqlite3 on a temporary database or only reading': (
        'sqlite3 -header /tmp/a.db "DROP TABLE users;"',
        'sqlite3 -init /tmp/init.sql /tmp/a.db "DROP TABLE users;"',
        'sqlite3 -cmd "DROP TABLE users;" /tmp/a.db',
        'sqlite3 /tmp/a.db -cmd "SELECT 1;"',
        'sqlite3 -init /tmp/init.sql prod.db "SELECT * FROM users;"',
    ),
}


class SilmeKapisiCommandsTest(unittest.TestCase):
    def test_destructive_commands_are_stopped(self):
        for kind, commands in STOPPED.items():
            for command in commands:
                with self.subTest(kind=kind, command=command):
                    self.assertIsNotNone(kapi.neden(command, CWD))

    def test_an_option_value_does_not_hide_the_database(self):
        for command in STOPPED_SQL:
            with self.subTest(command=command):
                self.assertEqual(kapi.neden(command, CWD), 'veritabanı silme')

    def test_harmless_commands_pass(self):
        for kind, commands in FREE.items():
            for command in commands:
                with self.subTest(kind=kind, command=command):
                    self.assertIsNone(kapi.neden(command, CWD))

    def test_hook_reads_stdin_with_a_utf8_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = {'tool_name': 'Bash', 'cwd': tmp,
                       'tool_input': {'command': 'rm "/srv/kasa-Şule/not.md"'}}  # never run; rm under /tmp is free
            proc = subprocess.run([sys.executable, str(KAPI)], capture_output=True, timeout=15,
                                  input=b'\xef\xbb\xbf' + json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                  env=dict(os.environ, HOME=tmp, USERPROFILE=tmp, APPDATA=tmp))
            stderr = proc.stderr.decode('utf-8', 'replace')
            self.assertEqual(proc.returncode, 2, stderr)
            self.assertIn('DURDU', stderr)


if __name__ == '__main__':
    unittest.main()
