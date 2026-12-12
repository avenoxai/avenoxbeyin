"""Learning hot paths keep privacy and failure semantics on large local ledgers."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ, install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_learning as learning
from beyin_v3_sync import SyncEngine


class LearningStreamTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(clean_environ())
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.ledger = self.state / learning.LEARNING_STATE_FILE

    def test_cursor_checks_late_private_alias_and_malformed_rows_after_public_match(self):
        class StreamOnly(sqlite3.Connection):
            def execute(self, *args):
                # A cursor supports iteration without building a list of every indexed note.
                return (row for row in super().execute(*args))

        path = self.state / 'memory.sqlite3'
        connect = sqlite3.connect
        with closing(connect(path)) as db:
            db.execute('CREATE TABLE records (payload TEXT)')
            rows = [dict(id='target', source='notes/özel.md'), dict(id='unrelated', source='notes/other.md'),
                    dict(id='hidden', source='NOTES/O\u0308ZEL.MD', visibility='private')]
            db.executemany('INSERT INTO records VALUES (?)', [(json.dumps(row),) for row in rows])
            db.commit()
            with patch.object(sqlite3, 'connect', lambda *a, **kw: connect(*a, factory=StreamOnly, **kw)):
                learning._check_source_trust(self.state, 'notes/other.md')
                with self.assertRaisesRegex(ValueError, 'private or untrusted'):
                    learning._check_source_trust(self.state, 'notes/özel.md')
                db.execute("INSERT INTO records VALUES ('{')")
                db.commit()
                with self.assertRaises(ValueError):
                    learning._check_source_trust(self.state, 'notes/other.md')

    def test_first_match_skips_later_json_but_a_late_read_failure_cancels_the_match(self):
        learning.stage_candidate(self.state, 'old', 'Wrong scope', scope='other')
        learning.stage_candidate(self.state, 'cli', 'Correct scope', scope='wanted')
        raw = self.ledger.read_bytes() * 200
        self.ledger.write_bytes(raw)
        with patch.object(learning.json, 'loads', wraps=json.loads) as loads:
            self.assertTrue(learning.has_candidates(self.state, 'old', scope='wanted'))
            self.assertEqual(loads.call_count, 2)
        self.assertEqual(len(learning.list_candidates(self.state, 'old', scope='wanted')), 200)
        self.ledger.write_bytes(raw + b'\xff\n')
        self.assertFalse(learning.has_candidates(self.state, 'old', scope='wanted'))

    def test_automatic_miss_performs_no_replace_but_explicit_resolution_still_probes_writes(self):
        learning.stage_candidate(self.state, 'test', 'One lesson', source='notes/a.md')
        original = self.ledger.read_bytes()
        with patch.object(learning.os, 'replace', wraps=os.replace) as replace:
            self.assertEqual(learning.resolve_candidates(self.state, 'test', sources=['notes/b.md']), 0)
            replace.assert_not_called()
            self.assertEqual(learning.resolve_candidates(self.state, 'other', strict=True), 0)
            replace.assert_called_once()
        self.assertEqual(self.ledger.read_bytes(), original)

    def test_receipt_preserves_unmatched_rows_before_and_after_late_match(self):
        vault = self.root / 'vault'
        (vault / 'notes').mkdir(parents=True)
        for name in ('a', 'b'):
            (vault / 'notes' / (name + '.md')).write_text(name, encoding='utf-8')
        engine = SyncEngine(vault, self.state)
        self.addCleanup(engine.store.close)
        learning.stage_candidate(self.state, 'test', 'Other source', source='notes/b.md')
        first = self.ledger.read_bytes() + b'{broken\r\n[1, 2]\n'
        self.ledger.write_bytes(first)
        learning.stage_candidate(self.state, 'test', 'Match', source='notes/a.md')
        self.ledger.write_bytes(self.ledger.read_bytes() + first)
        done = engine.receipt('first', 'Synthetic', ['notes/a.md'], 'claude', session='test')
        self.assertEqual(done.get('candidates_resolved'), 1)
        content = self.ledger.read_bytes()
        self.assertTrue(content.startswith(first) and content.endswith(first))
        before = self.ledger.stat()
        engine.receipt('repeat', 'Synthetic', ['notes/a.md'], 'claude', session='test')
        after = self.ledger.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertEqual(self.ledger.read_bytes(), content)

    def test_receipt_does_not_decide_between_scopes_for_the_same_source(self):
        vault = self.root / 'vault'
        (vault / 'notes').mkdir(parents=True)
        for name in ('a', 'b'):
            (vault / 'notes' / (name + '.md')).write_text(name, encoding='utf-8')
        engine = SyncEngine(vault, self.state)
        self.addCleanup(engine.store.close)
        for scope, source in (('global', 'notes/a.md'), ('one', 'NOTES/A.md'), ('two', 'notes\\a.md')):
            learning.stage_candidate(self.state, 'here', 'Same lesson', scope=scope, source=source)
        before = self.ledger.read_bytes()
        with patch.object(learning.os, 'replace', wraps=os.replace) as replace:
            self.assertEqual(learning.resolve_candidates(self.state, 'here', sources=['notes/a.md']), 0)
            replace.assert_not_called()
        self.assertEqual(self.ledger.read_bytes(), before)
        learning.stage_candidate(self.state, 'here', 'Other lesson', source='notes/b.md', scope='one')
        learning.stage_candidate(self.state, 'there', 'Other session', source='notes/b.md', scope='two')
        done = engine.receipt('ambiguous', 'Öğrenilen: yok (rutin)', ['notes/a.md', 'notes/b.md'],
                              'claude', session='here')
        self.assertEqual(done.get('candidates_resolved'), 1)
        self.assertTrue(self.ledger.read_bytes().startswith(before))
        self.assertEqual(len(learning.list_candidates(self.state, session='here')), 3)
        self.assertEqual(len(learning.list_candidates(self.state, session='there')), 1)

    def test_installed_explicit_scope_resolves_only_that_scope(self):
        vault = self.root / 'vault'
        vault.mkdir()
        env = isolated_env(self.root / 'home')
        env['BEYIN_UPDATES_OFF'] = '1'
        installed = install(vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        for session in ('here', 'other'):
            for scope in ('one', 'two', 'global'):
                learning.stage_candidate(self.state, session, 'Candidate', scope=scope)
        def resolve(scope, *options):
            return run_python(vault / 'beyin.py', ['learn', '--resolve', 'discarded', '--scope', scope,
                                                    *options, '--json'], vault, env)

        self.assertNotEqual(resolve(' ', '--all').returncode, 0)
        self.assertEqual(len(learning.list_candidates(self.state)), 6)
        result = resolve('one', '--session', 'here')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['resolved_count'], 1)
        self.assertEqual({item['scope'] for item in learning.list_candidates(self.state, 'here')},
                         {'global', 'two'})
        self.assertEqual(json.loads(resolve('two', '--all').stdout)['resolved_count'], 2)
        self.assertEqual(sorted(item['scope'] for item in learning.list_candidates(self.state)),
                         ['global', 'global', 'one'])


if __name__ == '__main__':
    unittest.main()
