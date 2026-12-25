"""Ensure repeated_rules reads Kurallar.md safely and fails closed on missing/symlink/non-regular files."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_notes as notes  # noqa: E402
import beyin_v3_recap as recap  # noqa: E402
import beyin_v3_writelog as writelog  # noqa: E402


class RepeatedRulesReadGuardTest(unittest.TestCase):
    def _setup_db(self, source_hash, rule_hash):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE repeated_rules (source TEXT, rule TEXT, count INTEGER, last_at REAL)')
        db.execute('INSERT INTO repeated_rules VALUES (?, ?, ?, ?)', (source_hash, rule_hash, 3, 1700000000.0))
        self.addCleanup(db.close)

        @contextmanager
        def fake_connect(_store):
            yield db

        return fake_connect

    def test_missing_kurallar_after_authorization_returns_empty_without_crashing(self):
        with tempfile.TemporaryDirectory(prefix='v3-notes-rules-') as tmp:
            vault = Path(tmp) / 'kasa-Şule'
            vault.mkdir()
            state = Path(tmp) / 'state'
            state.mkdir()
            source = 'Kurallar.md'
            source_hash = writelog.source_key(source)
            rule_line = '- Kisa ve net yanit ver.'
            rule_hash = hashlib.sha256(rule_line.encode()).hexdigest()
            raw_hash = hashlib.sha256((rule_line + '\n').encode()).hexdigest()
            fake_connect = self._setup_db(source_hash, rule_hash)
            with mock.patch.object(writelog, 'connect_log', fake_connect), \
                 mock.patch.object(recap, 'source_filter', return_value=lambda _s: True), \
                 mock.patch.object(writelog, 'authorized', return_value={source_hash: (source, {}, raw_hash, {raw_hash})}):
                self.assertEqual(notes.repeated_rules(object(), vault, state), [])

    def test_non_regular_or_symlink_kurallar_is_ignored_without_raising(self):
        with tempfile.TemporaryDirectory(prefix='v3-notes-rules-') as tmp:
            vault = Path(tmp) / 'kasa-Şule'
            vault.mkdir()
            state = Path(tmp) / 'state'
            state.mkdir()
            source = 'Kurallar.md'
            source_hash = writelog.source_key(source)
            rule_line = '- Kisa ve net yanit ver.'
            rule_hash = hashlib.sha256(rule_line.encode()).hexdigest()
            raw_hash = hashlib.sha256((rule_line + '\n').encode()).hexdigest()
            fake_connect = self._setup_db(source_hash, rule_hash)
            # Simulate _bytes rejecting a symlink/non-regular file.
            with mock.patch.object(writelog, 'connect_log', fake_connect), \
                 mock.patch.object(recap, 'source_filter', return_value=lambda _s: True), \
                 mock.patch.object(writelog, 'authorized', return_value={source_hash: (source, {}, raw_hash, {raw_hash})}), \
                 mock.patch.object(notes, '_bytes', side_effect=ValueError('source is not a regular file')):
                self.assertEqual(notes.repeated_rules(object(), vault, state), [])

    def test_regular_kurallar_still_reports_repeated_rule(self):
        with tempfile.TemporaryDirectory(prefix='v3-notes-rules-') as tmp:
            vault = Path(tmp) / 'kasa-Şule'
            vault.mkdir()
            state = Path(tmp) / 'state'
            state.mkdir()
            source = 'Kurallar.md'
            rule_line = '- Kisa ve net yanit ver.'
            raw = (rule_line + '\n').encode('utf-8')
            (vault / source).write_bytes(raw)
            source_hash = writelog.source_key(source)
            rule_hash = hashlib.sha256(rule_line.encode()).hexdigest()
            raw_hash = hashlib.sha256(raw).hexdigest()
            fake_connect = self._setup_db(source_hash, rule_hash)
            with mock.patch.object(writelog, 'connect_log', fake_connect), \
                 mock.patch.object(recap, 'source_filter', return_value=lambda _s: True), \
                 mock.patch.object(writelog, 'authorized', return_value={source_hash: (source, {}, raw_hash, {raw_hash})}):
                found = notes.repeated_rules(object(), vault, state)
            self.assertEqual(found, [{'line': rule_line, 'count': 3}])


if __name__ == '__main__':
    unittest.main()
