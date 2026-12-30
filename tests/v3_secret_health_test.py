"""The secret filter's health counter keeps aggregate counts only, and its refusal names no value."""
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_secret_health import OutsideSecretRefused, health, record, refusal


class SecretHealthTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'state'
        self.database = self.state / 'secret-filter.sqlite3'

    def test_a_missing_database_reads_as_zero_and_creates_nothing(self):
        self.assertEqual(health(self.state), {'total': 0, 'last_count': 0, 'last_at': None})
        self.assertFalse(self.state.exists())

    def test_counts_add_up_and_the_last_one_is_kept(self):
        self.assertEqual(record(self.state, 3), {'total': 3, 'last_count': 3})
        self.assertEqual(record(self.state, 0), {'total': 3, 'last_count': 0})
        self.assertEqual(record(self.state, 2), {'total': 5, 'last_count': 2})
        result = health(self.state)
        self.assertEqual((result['total'], result['last_count']), (5, 2))
        self.assertRegex(result['last_at'], r'^\d{4}-\d\d-\d\dT.*\+00:00$')
        with sqlite3.connect(self.database) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM health').fetchone(), (1,))

    def test_only_a_nonnegative_integer_is_a_count(self):
        for count in (-1, True, False, 1.0, '2', None):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, 'nonnegative integer'):
                record(self.state, count)
        self.assertFalse(self.state.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits')
    def test_the_state_folder_and_database_are_private(self):
        record(self.state, 1)
        self.assertEqual(stat.S_IMODE(self.database.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode) & 0o077, 0)

    def test_a_linked_database_is_neither_written_nor_read(self):
        self.state.mkdir()
        target = self.state.parent / 'elsewhere.sqlite3'
        record(self.state.parent / 'other', 4)
        (self.state.parent / 'other' / 'secret-filter.sqlite3').rename(target)
        try:
            self.database.symlink_to(target)
        except OSError:
            self.skipTest('symbolic links are not available')
        with self.assertRaisesRegex(ValueError, 'symlink'):
            record(self.state, 1)
        with self.assertRaisesRegex(ValueError, 'regular file'):
            health(self.state)
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute('SELECT total FROM health').fetchone(), (4,))

    def test_a_folder_in_place_of_the_database_is_refused(self):
        self.database.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'regular file'):
            health(self.state)

    def test_an_empty_table_reads_as_zero(self):
        record(self.state, 2)
        with sqlite3.connect(self.database) as db:
            db.execute('DELETE FROM health')
        self.assertEqual(health(self.state), {'total': 0, 'last_count': 0, 'last_at': None})
        self.assertEqual(record(self.state, 1), {'total': 1, 'last_count': 1})

    def test_the_refusal_names_where_and_the_way_out(self):
        inside = refusal('--text')
        self.assertTrue(inside.startswith('refused: --text holds what looks like a secret'))
        self.assertIn('nothing with it was written', inside)
        self.assertTrue(inside.endswith('or run the same command from the vault folder.'))
        outside = refusal('body', inside_hint=False)
        self.assertNotIn('vault folder', outside)
        self.assertTrue(outside.endswith('without the full value.'))
        self.assertTrue(issubclass(OutsideSecretRefused, ValueError))


if __name__ == '__main__':
    unittest.main()
