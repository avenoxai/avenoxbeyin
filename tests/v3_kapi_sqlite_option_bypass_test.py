"""kapi.py sqlite: value-taking options must not be stripped before detecting the DB path."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('kapi_sqlite_option_bypass', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


class KapiSqliteOptionBypassTest(unittest.TestCase):
    def test_temp_option_value_does_not_bypass_sql_delete_guard(self):
        blocked = (
            'sqlite3 -init /tmp/init.sql prod.db "DROP TABLE users;"',
            'sqlite3 -cmd /tmp/x prod.db "DROP TABLE users;"',
            'sqlite3 -separator /tmp/sep prod.db "DROP TABLE users;"',
            'sqlite3 -header -init /tmp/init.sql prod.db "DELETE FROM users;"',
            'sqlite3 -init /tmp/init.sql /home/user/app.db "TRUNCATE TABLE logs;"',
            'sqlite3 -cmd ".mode csv" -init /tmp/x prod.db "DROP TABLE users;"',
            'sqlite3 -cmd "ATTACH \'prod.db\' AS p;" /tmp/a.db "DROP TABLE p.users;"',
            'sqlite3 -nullvalue /tmp/x prod.db "DROP TABLE users;"',
            'sqlite3 -newline /tmp/x prod.db "DELETE FROM users;"',
            'sqlite3 -vfs /tmp/x prod.db "DROP TABLE users;"',
            'sqlite3 -lookaside 100 /tmp/x prod.db "DROP TABLE users;"',
            'sqlite3 --init /tmp/init.sql prod.db "DROP TABLE users;"',
            'sqlite3 --cmd "DROP TABLE users;" prod.db',
        )
        for komut in blocked:
            with self.subTest(komut=komut):
                self.assertEqual(kapi.neden(komut, CWD), 'veritabanı silme')

    def test_temp_database_and_readonly_queries_remain_allowed(self):
        allowed = (
            'sqlite3 -header /tmp/a.db "DROP TABLE users;"',
            'sqlite3 -init /tmp/init.sql /tmp/a.db "DROP TABLE users;"',
            'sqlite3 -cmd "DROP TABLE users;" /tmp/a.db',
            'sqlite3 /tmp/a.db -cmd "SELECT 1;"',
            'sqlite3 -init /tmp/init.sql prod.db "SELECT * FROM users;"',
            'sqlite3 -nullvalue /tmp/x /tmp/temp.db "DROP TABLE t;"',
        )
        for komut in allowed:
            with self.subTest(komut=komut):
                self.assertIsNone(kapi.neden(komut, CWD))


if __name__ == '__main__':
    unittest.main()
