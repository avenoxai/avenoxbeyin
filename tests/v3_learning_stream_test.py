"""Learning hot paths keep privacy and failure semantics on large local ledgers."""
from contextlib import closing
from datetime import timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, clean_environ, install, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_learning as learning
import beyin_v3_projections as projections
from beyin_v3_sync import SyncEngine


class LearningStreamTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(clean_environ())
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.ledger = self.state / learning.LEARNING_STATE_FILE

    def test_a_session_list_decodes_only_rows_that_can_match_also_an_escaped_id(self):
        other = '{"session":"earlier","status":"candidate"}\n'
        self.ledger.write_text(other * 100 + r'{"session":"\u0074oday","status":"candidate"}', encoding='utf-8')
        with patch.object(json, 'loads', wraps=json.loads) as loads:
            rows = learning.list_candidates(self.state, 'today', include_cli_fallback=False)
        self.assertEqual(rows, [{'session': 'today', 'status': 'candidate'}])
        self.assertEqual(loads.call_count, 1)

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

    def test_resolver_skips_clear_session_misses_but_decodes_json_escapes_and_false_hits(self):
        row = learning.stage_candidate(self.state, 'elsewhere', 'Lesson', source='notes/a.md')
        unrelated = self.ledger.read_bytes() * 200
        # The exact session spelling occurs only in the text of an unrelated row.
        false_hit = json.dumps(dict(row, candidate='target')) + '\r\n'
        escaped = json.dumps(dict(row, session='target')).replace('"target"', r'"\u0074arget"') + '\n'
        preserved = unrelated + false_hit.encode()
        self.ledger.write_bytes(preserved + escaped.encode())
        with patch.object(learning.json, 'loads', wraps=json.loads) as loads:
            self.assertEqual(learning.resolve_candidates(self.state, 'target', sources=['notes/a.md']), 1)
            self.assertLessEqual(loads.call_count, 3)
        content = self.ledger.read_bytes()
        self.assertTrue(content.startswith(preserved))
        self.assertEqual(json.loads(content[len(preserved):])['status'], 'distilled')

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

    def test_live_source_rechecks_paths_ids_and_private_aliases_before_cli_writes_and_reads(self):
        vault = self.root / 'vault'
        (vault / 'notes').mkdir(parents=True)
        path = vault / 'notes' / 'örnek.md'
        original = '---\nid: sample-id\n---\n# Örnek\n'
        path.write_text(original, encoding='utf-8')
        env = isolated_env(self.root / 'home')
        env['BEYIN_UPDATES_OFF'] = '1'
        installed = install(vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def cli(*args):
            return run_python(vault / 'beyin.py', [*args, '--json'], vault, env)

        def stage(ref):
            return cli('learn', '--candidate', 'PRIVATE_SENTINEL', '--source', ref, '--session', 'check')

        self.assertEqual(cli('sync').returncode, 0)
        self.assertEqual(stage('notes/örnek.md').returncode, 0)
        self.assertEqual(stage('sample-id').returncode, 0)
        self.assertEqual(cli('learn', '--candidate', 'Unsourced', '--session', 'check').returncode, 0)
        before = self.ledger.read_bytes()
        for header in ('visibility: private', 'trusted: false', 'visibility: unknown'):
            path.write_text('---\nid: sample-id\n' + header + '\n---\n# Örnek\n', encoding='utf-8')
            for ref in ('notes/örnek.md', 'sample-id', 'NOTES/ÖRNEK.MD', 'notes\\örnek.md'):
                with self.subTest(header=header, ref=ref):
                    blocked = stage(ref)
                    self.assertNotEqual(blocked.returncode, 0)
                    self.assertNotIn(b'PRIVATE_SENTINEL', blocked.stdout + blocked.stderr)
                    self.assertNotIn(ref.encode('utf-8'), blocked.stdout + blocked.stderr)
            shown = cli('learn', '--list', '--session', 'check')
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertNotIn(b'PRIVATE_SENTINEL', shown.stdout)
            self.assertEqual([r['candidate'] for r in json.loads(shown.stdout)['candidates']], ['Unsourced'])
        self.assertEqual(self.ledger.read_bytes(), before)
        path.write_text(original, encoding='utf-8')
        self.assertEqual(len(json.loads(cli('learn', '--list').stdout)['candidates']), 3)
        path.write_text(original.replace('sample-id', 'replacement'), encoding='utf-8')
        self.assertNotEqual(stage('sample-id').returncode, 0)
        after = json.loads(cli('learn', '--list').stdout)['candidates']
        self.assertNotIn('sample-id', [row['source'] for row in after])
        path.unlink()
        self.assertNotIn(b'PRIVATE_SENTINEL', cli('learn', '--list').stdout)
        self.assertNotEqual(stage('sample-id').returncode, 0)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_unindexed_and_excluded_notes_require_live_visibility_and_one_index_walk(self):
        vault = self.root / 'vault'
        folder = vault / 'Arşiv'
        folder.mkdir(parents=True)
        path = folder / 'seed.md'
        path.write_text('---\nvisibility: private\n---\n# Seed', encoding='utf-8')
        engine = SyncEngine(vault, self.state)
        self.addCleanup(engine.store.close)
        source = 'Arşiv/seed.md'
        with self.assertRaises(ValueError):
            learning.stage_candidate(self.state, 'a', 'Private', source, vault=vault)
        self.assertFalse(self.ledger.exists())
        path.write_text('# Seed', encoding='utf-8')
        for i in range(4):
            learning.stage_candidate(self.state, 'a', 'Visible ' + str(i), source, vault=vault)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        with patch.object(sqlite3, 'connect', wraps=sqlite3.connect) as opened:
            self.assertEqual(len(learning.list_candidates(self.state, vault=vault)), 4)
            self.assertEqual(opened.call_count, 1)
        (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': ['Arşiv']}), encoding='utf-8')
        with self.assertRaises(ValueError):
            learning.stage_candidate(self.state, 'a', 'Excluded', source, vault=vault)
        self.assertEqual(learning.list_candidates(self.state, vault=vault), [])

    def test_live_candidate_rejects_nested_checkout_and_invalid_header_without_leaking(self):
        vault = self.root / 'vault'
        folder = vault / 'notes'
        folder.mkdir(parents=True)
        path = folder / 'article.md'
        path.write_text('# Normal', encoding='utf-8')
        engine = SyncEngine(vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        marker = folder / '.git'
        marker.write_text('gitdir: ../other', encoding='utf-8')
        with self.assertRaises(ValueError):
            learning.stage_candidate(self.state, 's', 'Hidden', 'notes/article.md', vault=vault)
        marker.unlink()
        path.write_text('---\nvisibility: private\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            learning.stage_candidate(self.state, 's', 'Hidden', 'notes/article.md', vault=vault)
        self.assertFalse(self.ledger.exists())

    def test_installed_resolution_leaves_invisible_candidates_untouched_per_source(self):
        vault = self.root / 'vault'
        (vault / 'notes').mkdir(parents=True)
        for name in ('a', 'b'):
            (vault / 'notes' / (name + '.md')).write_text(name, encoding='utf-8')
        env = isolated_env(self.root / 'home')
        env['BEYIN_UPDATES_OFF'] = '1'
        installed = install(vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

        def cli(*args):
            result = run_python(vault / 'beyin.py', [*args, '--json'], vault, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        cli('sync')
        for session in ('automatic', 'explicit'):
            for source in ('notes/a.md', 'notes/b.md'):
                learning.stage_candidate(self.state, session, 'Test', source, scope='one', vault=vault)
        hidden = self.ledger.read_bytes().splitlines(keepends=True)[::2]
        source = vault / 'notes/a.md'
        source.write_text('---\nvisibility: private\n---\n# A', encoding='utf-8')
        self.assertEqual(len(cli('learn', '--list', '--session', 'explicit')['candidates']), 1)
        explicit = cli('learn', '--resolve', 'distilled', '--session', 'explicit', '--scope', 'one')
        self.assertEqual(explicit['resolved_count'], 1)
        automatic = cli('receipt', '--event-id', 'mixed', '--summary', 'Terminé', '--ref', 'notes/a.md',
                        '--ref', 'notes/b.md', '--session', 'automatic')
        self.assertEqual(automatic.get('candidates_resolved'), 1)
        self.assertEqual(self.ledger.read_bytes().splitlines(keepends=True)[::2], hidden)
        self.assertEqual(cli('learn', '--list', '--all')['candidates'], [])
        source.write_text('a', encoding='utf-8')
        cli('sync')
        self.assertEqual([r['session'] for r in cli('learn', '--list')['candidates']], ['automatic', 'explicit'])

    def test_resolution_reads_repeated_sources_once_and_skips_removed_directories(self):
        vault = self.root / 'vault'
        folder = vault / 'notes'
        folder.mkdir(parents=True)
        path = folder / 'source.md'
        path.write_text('# A', encoding='utf-8')
        engine = SyncEngine(vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        source = 'notes/source.md'
        learning.stage_candidate(self.state, 'here', 'Test', source)
        self.ledger.write_bytes(self.ledger.read_bytes() * 128)
        original = self.ledger.read_bytes()
        folder.rename(vault / 'moved')
        self.assertEqual(learning.resolve_candidates(self.state, 'here', sources=[source], vault=vault), 0)
        self.assertEqual(self.ledger.read_bytes(), original)
        try:
            folder.symlink_to(vault / 'moved', target_is_directory=True)
        except (NotImplementedError, OSError):
            pass  # Some Windows accounts cannot create symlinks.
        else:
            self.assertEqual(learning.resolve_candidates(self.state, 'here', strict=True, vault=vault), 0)
            self.assertEqual(self.ledger.read_bytes(), original)
            folder.unlink()
        (vault / 'moved').rename(folder)
        from beyin_v3_triage import _scan_front_values
        with patch('beyin_v3_triage._scan_front_values', wraps=_scan_front_values) as reads:
            self.assertEqual(learning.resolve_candidates(self.state, 'here', sources=[source], vault=vault), 128)
            reads.assert_called_once()

    def test_installed_opening_suppresses_counts_for_sourced_rows_and_hides_private_only(self):
        vault = self.root / 'vault'
        vault.mkdir()
        note = vault / 'topic.md'
        note.write_text('---\nid: topic-id\n---\n# Test\n', encoding='utf-8')
        env = isolated_env(self.root / 'home')
        env.update(BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        installed = install(vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(run_python(vault / 'beyin.py', ['sync'], vault, env).returncode, 0)

        def start(session):
            hook = vault / '.claude/scripts/beyin_v3_hook.py'
            response = run_python(hook, ['--vault', vault, '--state', self.state, '--harness', 'claude'],
                                  vault, env, dict(hook_event_name='SessionStart', session_id=session))
            self.assertEqual(response.returncode, 0, response.stderr)
            return json.loads(response.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

        learning.stage_candidate(self.state, 'previous', 'ID_SENTINEL', 'topic-id')
        initial = start('id-only')
        self.assertIn('learn --list --all', initial)
        self.assertNotIn('Open learning candidates:', initial)
        self.assertNotIn('ID_SENTINEL', initial)
        learning.stage_candidate(self.state, 'previous', 'PATH_SENTINEL', 'topic.md')
        saved = self.ledger.read_bytes()
        note.write_text('---\nid: topic-id\nvisibility: private\n---\n# Test\n', encoding='utf-8')
        hidden = start('hidden')
        self.assertNotIn('Open learning candidates:', hidden)
        self.assertNotIn('learn --list', hidden)
        self.assertNotIn('SENTINEL', hidden)
        self.assertEqual(self.ledger.read_bytes(), saved)
        learning.stage_candidate(self.state, 'earlier', 'No source')
        mixed = start('mixed')
        self.assertIn('learn --list --all', mixed)
        self.assertNotIn('Open learning candidates:', mixed)

    def test_opening_ignores_malformed_sources_and_counts_legacy_rows_like_list(self):
        vault = self.root / 'vault'
        vault.mkdir()
        row = learning.stage_candidate(self.state, 'old', 'Test')
        row.pop('source')
        rows = [dict(row, source=bad, created_at='2010-10-10T08:30:00Z') for bad in (None, [], {}, 0, False, 1)]
        rows.append(dict(row, created_at='2026-12-01T00:00:00Z'))
        self.ledger.write_text(''.join(json.dumps(item) + '\n' for item in rows), encoding='utf-8')
        self.assertEqual(learning.list_candidates(self.state, vault=vault), [rows[-1]])
        self.assertEqual(learning.open_candidates_summary(self.state, vault=vault), (1, '2026-12-01'))

    def test_opening_oldest_candidate_date_is_the_local_day(self):
        row = learning.stage_candidate(self.state, 'old', 'Test')
        self.ledger.write_text(json.dumps(dict(row, created_at='2026-12-31T22:00:00+00:00')) + '\n', encoding='utf-8')
        with patch.object(projections, '_local_zone', return_value=timezone(timedelta(hours=3))):
            self.assertEqual(learning.open_candidates_summary(self.state), (1, '2027-01-01'))

    def test_opening_never_walks_the_index_for_candidate_sources(self):
        vault = self.root / 'vault'
        vault.mkdir()
        (vault / 'topic.md').write_text('---\nid: topic-id\n---\n# Test\n', encoding='utf-8')
        engine = SyncEngine(vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertEqual(engine.sync()['status'], 'succeeded')
        learning.stage_candidate(self.state, 's', 'ID', 'topic-id')
        learning.stage_candidate(self.state, 's', 'Path', 'topic.md')
        sql = []
        connect = sqlite3.connect

        class Traced(sqlite3.Connection):
            def execute(self, statement, *args):
                sql.append(statement)
                return super().execute(statement, *args)

        with patch.object(sqlite3, 'connect', lambda *a, **kw: connect(*a, factory=Traced, **kw)):
            self.assertEqual(learning.open_candidates_summary(self.state, vault=vault), (None, None))
        self.assertTrue(sql)
        self.assertFalse([q for q in sql if 'FROM records' in q and 'WHERE id' not in q])
        self.assertIsNone(learning.open_candidates_summary(self.state, vault=vault, max_bytes=1))
        (vault / 'topic.md').write_text('# Oversized\n' + 'x' * (64 * 1024), encoding='utf-8')
        self.assertIsNone(learning.open_candidates_summary(self.state, vault=vault))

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
