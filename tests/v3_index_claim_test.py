"""Two vaults that open the same new state folder at the same moment: only one of them gets it."""
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine  # noqa: E402


class IndexClaim(unittest.TestCase):
    def test_a_vault_that_comes_second_is_refused_and_leaves_no_note_behind(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        first, second, state = base / 'ilk', base / 'ikinci', base / 'durum'
        for vault in (first, second):
            vault.mkdir()
            (vault / 'not.md').write_text(vault.name + ' kasanın gizi\n', encoding='utf-8')
        winners = []

        class Slow(sqlite3.Connection):
            def execute(self, sql, *args):
                row = super().execute(sql, *args)
                if not winners and "FROM metadata WHERE key='vault_root'" in sql:
                    winners.append(None)
                    winners[0] = SyncEngine(first, state)  # opens it between the look and the claim
                return row

        connect = sqlite3.connect
        with patch.object(sqlite3, 'connect', lambda *args, **options: connect(*args, **{**options, 'factory': Slow})):
            with self.assertRaisesRegex(ValueError, 'belongs to another vault'):
                SyncEngine(second, state)
        winner, = winners
        self.addCleanup(winner.store.close)
        winner.sync()
        self.assertEqual([record['text'].strip() for record in winner.store._records()], ['ilk kasanın gizi'])  # CRLF on Windows


if __name__ == '__main__':
    unittest.main()
