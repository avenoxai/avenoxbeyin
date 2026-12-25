"""Silme kapısı: cmd /c, redis-cli, mongosh/mongo, sqlcmd ve sunucu SQL bypass denetimi."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_cmd_db', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


class SilmeKapisiCmdDbCliTest(unittest.TestCase):
    def test_blocks_cmd_destructive(self):
        komutlar = [
            r"cmd /c del /f /q kasa-ornek\not.md",
            "cmd /c rmdir /s /q kasa-ornek",
            'cmd.exe /c "rd /s /q kasa-ornek"',
            'cmd /k "erase not.md"',
            "cmd /c rm -rf kasa-ornek",
            'cmd /c "echo ok & del /f /q not.md"',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, CWD))

    def test_blocks_db_cli_destructive(self):
        komutlar = [
            "redis-cli FLUSHALL",
            "redis-cli -n 0 FLUSHDB",
            "redis-cli -h 127.0.0.1 -p 6379 DEL oturum:1",
            "redis-cli UNLINK oturum:1",
            'mongosh --eval "db.dropDatabase()"',
            'mongosh --eval "db.users.drop()"',
            'mongo --eval "db.users.deleteMany({})"',
            'mongosh mongodb://localhost/app --eval "db.orders.deleteOne({id: 1})"',
            'sqlcmd -Q "DROP SCHEMA dbo"',
            'sqlcmd -Q "TRUNCATE users"',
            'psql -c "TRUNCATE users"',
            'psql -c "TRUNCATE ONLY users CASCADE"',
            'mysql -e "TRUNCATE app.users"',
            'psql -c "DROP SCHEMA public CASCADE"',
        ]
        for komut in komutlar:
            with self.subTest(komut=komut):
                self.assertIsNotNone(kapi.neden(komut, CWD))

    def test_allows_safe_cmd_and_db_cli(self):
        serbest = [
            'cmd /c "echo merhaba"',
            "cmd /c dir",
            "redis-cli PING",
            "redis-cli -n 1 GET anahtar",
            'mongosh --eval "db.users.find()"',
            'sqlcmd -Q "SELECT 1"',
            'psql -c "SELECT count(*) FROM users"',
            'mysql -e "SHOW TABLES"',
        ]
        for komut in serbest:
            with self.subTest(komut=komut):
                self.assertIsNone(kapi.neden(komut, CWD))


if __name__ == '__main__':
    unittest.main()
