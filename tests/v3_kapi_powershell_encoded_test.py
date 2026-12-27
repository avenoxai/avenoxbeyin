"""The deletion guard only parses these strings. It never executes them."""
import base64
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

scripts = str(Path(__file__).resolve().parents[1] / 'extras/silme-kapisi')
# A HOME under /tmp would make the home-folder example disposable.
with patch.object(sys, 'path', [scripts, *sys.path]), patch.dict(os.environ, HOME='/home/user', USERPROFILE='/home/user'):
    reason = runpy.run_path(str(Path(scripts) / 'kapi.py'))['neden']


def _enc(text):
    return base64.b64encode(text.encode('utf-16le')).decode('ascii')


class DeletionGuardTest(unittest.TestCase):
    def test_blocked(self):
        for command in (
            'dd if=/dev/zero of=/dev/sda bs=1M', 'dd if=/dev/zero of=/dev/nvme0n1',
            'dd if=/dev/urandom of=/dev/disk0', 'dd of=/dev/sdb if=/tmp/image.iso status=progress',
            'sudo dd if=/dev/zero of=/dev/sda',
            "bash -c 'dd if=/dev/zero of=/dev/sda'",
            f'powershell -EncodedCommand {_enc("Remove-Item -Recurse -Force C:/important")}',
            f'powershell.exe -NoProfile -enc {_enc("rm -rf /important")}',
            f'pwsh -e {_enc("Remove-Item ./data -Force")}',
            f'pwsh.exe -NonInteractive -ec {_enc("ri -r -fo ./data")}',
            f'powershell -EncodedCommand {_enc("del /s /q C:/data")}',
            f'powershell -EncodedCommand {_enc("git reset --hard HEAD~1")}',
            'pwsh -Command "Remove-Item -Recurse -Force ./data"',
            'powershell -c "del /s /q C:\\\\data"', 'powershell -Command "rd /s /q C:\\\\data"',
            'powershell -Command "rmdir -Recurse ./data"', 'powershell -Command "ri -r ./data"',
            'pwsh -Command "Clear-Content ./important.txt"',
            'echo "git reset --hard" | pwsh -Command -', 'echo "rm -rf ~/x" | pwsh',
            'pwsh -Command - <<< "git clean -fd"',
            'echo "Remove-Item -Recurse ./data" | powershell -NoProfile -Command -',
            "pwsh -Command - <<'E'\nRemove-Item ./data\nE",
            'echo "git reset --hard" | pwsh -File -',
            "Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor",
            'powershell -NoProfile -Command "Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor"',
            "powershell.exe -Command \"remove-item 'C:/Users/ornek/not.md'\"",
            'pwsh -c "Get-ChildItem eski | Remove-Item"',
            'powershell -Command "Clear-Content gunluk.txt"',
            'pwsh -c "Remove-Item /tmp/a,C:/b"',
            'cd /tmp && pwsh -c "Remove-Item C:/Users/ornek/not.md"',
            r'cd /tmp && powershell -Command "del C:\Users\ornek\not.md"',
            'pwsh -c "Remove-Item -WhatIf eski; Remove-Item eski"',
            'pwsh -c "Remove-Item -ErrorAction Stop eski"',
            'Remove-Item /home/user/kasa-ornek/not.md -WhatIf:$false',
            'sqlite3 -init /tmp/init.sql prod.db "DROP TABLE users;"',
            'sqlite3 -cmd /tmp/x prod.db "DROP TABLE users;"',
            'sqlite3 -separator /tmp/sep prod.db "DROP TABLE users;"',
            'sqlite3 -header -init /tmp/init.sql prod.db "DELETE FROM users;"',
            'sqlite3 -init /tmp/init.sql /home/user/app.db "TRUNCATE TABLE logs;"',
            'sqlite3 -cmd ".mode csv" -init /tmp/x prod.db "DROP TABLE users;"',
            'sqlite3 -cmd "ATTACH \'prod.db\' AS p;" /tmp/a.db "DROP TABLE p.users;"',
        ):
            with self.subTest(command=command):
                self.assertIsNotNone(reason(command, '/home/user/kasa-ornek'))

    def test_allowed(self):
        for command in (
            'dd if=/dev/zero of=disk.img bs=1M count=10', 'dd if=/dev/zero of=/dev/shm/deneme bs=1M count=1',
            'dd if=/dev/zero of=/dev/null bs=1M count=1', 'dd if=/dev/urandom of=/dev/stdout bs=16 count=1',
            'dd if=/dev/zero of=/tmp/test.img bs=1M count=1', 'dd if=/tmp/in.bin bs=1024 count=2',
            'dd --help',
            'echo "Get-Date" | pwsh -Command -', 'echo "del x" | pwsh -File say.ps1',
            "pwsh -File say.ps1 <<'E'\nrd x\nE",
            f'powershell -EncodedCommand {_enc("Get-ChildItem C:/safe")}',
            f'pwsh -enc {_enc("Write-Host hello")}',
            'powershell -Command "Get-Date"',
            'pwsh -Command "Write-Host hello"',
            'powershell -EncodedCommand not-valid-base64!!!',
            'ri Array',
            'kaydet "Git push --force kullanma"', 'kaydet "RM 500 odendi"',
            'powershell -Command "Get-ChildItem | Select-Object Name"',
            'grep -rn Remove-Item .',
            'Remove-Item -Recurse -Force /home/user/kasa-ornek/klasor -WhatIf', 'Remove-Item /tmp/gecici.txt',
            'powershell -Command "Remove-Item -Recurse eski -WhatIf"',
            'pwsh -c "Remove-Item -Recurse -Force /tmp/deneme; Get-Date"',
            'pwsh -c "if (Test-Path /tmp/x) { ri /tmp/x }"', 'pwsh -c "Remove-Item Env:FOO"',
            'echo "ri is not a delete here"',
            'sqlite3 -header /tmp/a.db "DROP TABLE users;"',
            'sqlite3 -init /tmp/init.sql /tmp/a.db "DROP TABLE users;"',
            'sqlite3 -cmd "DROP TABLE users;" /tmp/a.db', 'sqlite3 /tmp/a.db -cmd "SELECT 1;"',
            'sqlite3 -init /tmp/init.sql prod.db "SELECT * FROM users;"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(reason(command, '/home/user/kasa-ornek'))


if __name__ == '__main__':
    unittest.main()
