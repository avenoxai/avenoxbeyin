"""Ignored inserts under a Turkish locale: Python 3.12's sqlite3 reports rowcount -1 for "INSERT" there.

The statement check folds "I" with the C locale, so under tr_TR "INSERT" is not taken as DML and
rowcount stays -1, which reads as true. These tests run the affected paths under that locale.
"""
import locale
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_releases as releases
import beyin_v3_usage
from beyin_v3_sync import SyncEngine
from v3_package_helpers import clean_environ
from v3_releases_test import fixture


class TurkishLocaleTest(unittest.TestCase):
    def setUp(self):
        previous = locale.setlocale(locale.LC_CTYPE)
        try:
            locale.setlocale(locale.LC_CTYPE, 'tr_TR.UTF-8')
        except locale.Error:
            self.skipTest('tr_TR.UTF-8 locale is not installed')
        self.addCleanup(locale.setlocale, locale.LC_CTYPE, previous)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'

    def test_reopening_the_index_keeps_the_write_log_in_place(self):
        SyncEngine(self.vault, self.state).store.close()
        (self.state / 'writes.sqlite3').touch()  # the log exists once a CLI write ran
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertIsNone(engine.store.write_log_generation)

    def test_a_repeated_turn_counts_one_injection(self):
        self.state.mkdir()
        records = [{'id': 'note1', 'source': 'knowledge/note1.md', 'visibility': 'public'}]
        for _ in range(2):
            beyin_v3_usage.record_injected(self.state, records, session='session', turn='one')
        with closing(sqlite3.connect(self.state / beyin_v3_usage.DATABASE)) as db:
            self.assertEqual(db.execute("SELECT injected FROM notes WHERE id='note1'").fetchone(), (1,))

    def test_a_release_is_announced_once(self):
        (self.vault / '.beyin-version').write_text('3.0.2')
        env = clean_environ(BEYIN_V3_NO_SPAWN='1')
        env.start(); self.addCleanup(env.stop)
        with patch.object(releases, 'fetch_metadata',
                          return_value=(releases.release_metadata(fixture('3.1.0')), '"synthetic-etag"')):
            releases.refresh(self.state, now=1000)
        self.assertIn('3.1.0', releases.notification(self.vault, self.state, now=1001))
        self.assertEqual(releases.notification(self.vault, self.state, now=1001), '')


if __name__ == '__main__':
    unittest.main()
