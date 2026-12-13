"""A synced directory can narrow decoding but can never authorize an old learning source."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_learning as learning
from beyin_v3_sync import SyncEngine


class LearningSourceMapTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(clean_environ())
        self.vault = root / 'vault'
        self.state = root / 'state'
        notes = self.vault / 'notes'
        notes.mkdir(parents=True)
        self.path = notes / 'main.md'
        self.original = '---\nid: sample\n---\n# Example\n'
        self.path.write_text(self.original, encoding='utf-8')
        self.blocked = notes / 'hidden.md'
        self.blocked.write_text('---\nid: hidden\nvisibility: private\n---\n# Unavailable\n', encoding='utf-8')
        for i in range(19):
            (notes / f'item{i}.md').write_text(f'---\nid: item{i}\n---\nUnused {i}\n', encoding='utf-8')
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.db = self.enterContext(closing(sqlite3.connect(self.state / 'memory.sqlite3')))

    def check(self, *sources):
        return learning._hidden_sources(self.state, sources, vault=self.vault)

    def decoded(self, ref):
        seen = []
        parse = json.loads

        def track(raw, *args, **kwargs):
            data = parse(raw, *args, **kwargs)
            if isinstance(data, dict) and 'source_sha256' in data:
                seen.append(data['id'])
            return data
        with patch.object(learning.json, 'loads', track):
            hidden = self.check(ref)
        return hidden, seen

    def test_synced_store_decodes_only_the_requested_identity_and_still_checks_the_file(self):
        before = self.db.execute('PRAGMA data_version').fetchone()
        self.assertEqual(self.decoded('sample'), (set(), ['sample']))
        self.assertEqual(self.decoded('notes/main.md'), (set(), ['sample']))
        self.assertEqual(self.check('hidden', 'notes/hidden.md'), {'hidden', 'notes/hidden.md'})
        self.assertEqual(before, self.db.execute('PRAGMA data_version').fetchone())
        self.path.write_text('---\nid: sample\nvisibility: private\n---\nHidden.', encoding='utf-8')
        self.assertEqual(self.check('sample', 'notes/main.md'), {'sample', 'notes/main.md'})
        self.path.write_text(self.original.replace('sample', 'other'), encoding='utf-8')
        self.assertEqual(self.check('sample'), {'sample'})

    def test_unowned_alias_or_corrupt_row_after_synced_public_match_cannot_be_skipped(self):
        with self.db:
            self.db.execute('INSERT INTO records VALUES (?, ?)', ('unrelated', json.dumps(
                dict(id='hidden-alias', source='NOTES\\MAIN.MD', visibility='private'))))
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        self.engine.sync()
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        with self.db:
            self.db.execute("INSERT INTO records VALUES ('broken', '{')")
        with self.assertRaises(ValueError):
            self.check('sample')

    def test_old_writer_can_modify_both_mapping_and_record(self):
        with self.db:
            self.db.execute("UPDATE markdown_sources SET source='elsewhere.md' WHERE id='sample'")
            data = json.loads(self.db.execute("SELECT payload FROM records WHERE id='sample'").fetchone()[0])
            data.update(visibility='private')
            self.db.execute("UPDATE records SET payload=? WHERE id='sample'", (json.dumps(data),))
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')
        self.assertEqual(self.decoded('notes/main.md'), (set(), ['sample']))

    def test_restoring_old_metadata_cannot_hide_a_new_private_alias(self):
        saved = list(self.db.execute("SELECT key,value FROM metadata"))
        with self.db:
            payload = json.loads(self.db.execute("SELECT payload FROM records WHERE id='hidden'").fetchone()[0])
            payload['source'] = 'NOTES\\MAIN.MD'
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(payload),))
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?)", saved)
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        with self.assertRaises(ValueError):
            learning.stage_candidate(self.state, 'gate', 'no', 'notes/main.md', vault=self.vault)
        self.assertFalse((self.state / learning.LEARNING_STATE_FILE).exists())

    def test_different_trigger_spelling_uses_the_full_scan_without_breaking_sync(self):
        name, sql = next(iter(learning._MAP_TRIGGERS.items()))
        with self.db:
            self.db.execute('DROP TRIGGER ' + name)
            self.db.execute(sql.replace(name, name.upper()))
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')
        hidden, seen = self.decoded('sample')
        self.assertFalse(hidden)
        self.assertIn('hidden', seen)

    def test_no_unraisable_cursor_errors_when_a_broken_record_stops_the_scan(self):
        import gc
        with self.db:
            self.db.execute("UPDATE records SET payload='{' WHERE id='hidden'")
        caught = []
        with patch.object(sys, 'unraisablehook', lambda arg: caught.append(arg.exc_type)):
            with self.assertRaises(ValueError):
                self.check('sample')
            gc.collect()
        self.assertEqual(caught, [])

    def test_recreating_a_dropped_guard_does_not_restore_snapshot_validity(self):
        name = 'invalidate_learning_records_update'
        with self.db:
            self.db.execute('DROP TRIGGER ' + name)
            payload = json.loads(self.db.execute("SELECT payload FROM records WHERE id='hidden'").fetchone()[0])
            payload['source'] = 'notes/main.md'
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(payload),))
            self.db.execute(learning._MAP_TRIGGERS[name])
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        with self.assertRaises(ValueError):
            learning.stage_candidate(self.state, 'sample', 'stay hidden', 'notes/main.md', vault=self.vault)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.decoded('notes/main.md'), (set(), ['sample']))

    def test_private_id_with_same_normalized_spelling_is_still_examined(self):
        for alias, requested in (('SAMPLE', 'sample'), ('NOTES/MAIN.MD', 'notes/main.md')):
            with self.subTest(alias=alias):
                self.blocked.write_text(f'---\nid: {alias}\nvisibility: private\n---\n# Hidden\n', encoding='utf-8')
                self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')
                hidden, seen = self.decoded(requested)
                self.assertEqual(hidden, {requested})
                self.assertCountEqual(seen, ['sample', alias])

    def test_every_old_write_invalidates_both_proofs_and_rollback_restores_both(self):
        for table, insert, update in (
                ('records', "('external', '{}')", "payload=payload"),
                ('markdown_sources', "('external', 'example.md')", "source=source")):
            for statement in (f"INSERT INTO {table} VALUES {insert}",
                              f"UPDATE {table} SET {update} WHERE id='sample'",
                              f"DELETE FROM {table} WHERE id='sample'"):
                with self.subTest(statement=statement):
                    self.assertTrue(learning._current_map(self.db))
                    self.db.execute('BEGIN')
                    try:
                        self.db.execute(statement)
                        self.assertIsNone(self.db.execute("SELECT nonce FROM learning_map_epoch").fetchone())
                        self.assertIsNone(self.db.execute("SELECT value FROM metadata WHERE key=?",
                                                          (learning._MAP_KEY,)).fetchone())
                    finally:
                        self.db.rollback()
                    self.assertTrue(learning._current_map(self.db))

    def test_one_snapshot_covers_proof_and_directory_and_file_is_checked_after_it(self):
        check = learning._current_map

        def observe(db):
            self.assertTrue(db.in_transaction)
            ready = check(db)
            self.assertTrue(ready)
            self.path.write_text('---\nid: sample\nvisibility: private\n---\n# Changed\n', encoding='utf-8')
            return ready

        with patch.object(learning, '_current_map', observe):
            self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})

    def continuation(self, *keys):
        import beyin_v3_continuity as continuity
        refs = [json.loads(self.db.execute("SELECT payload FROM records WHERE id=?", (key,)).fetchone()[0])
                for key in keys]
        saved = {'refs': refs, 'project': refs[0].get('project')}
        seen = []
        parse = json.loads

        def track(raw, *args, **kwargs):
            row = parse(raw, *args, **kwargs)
            if isinstance(row, dict) and 'source_sha256' in row:
                seen.append(row['id'])
            return row

        with patch.object(json, 'loads', track):
            rows = continuity._current(self.engine.store, saved)
        return [row['id'] for row in rows], sorted(seen)

    def test_continuation_decodes_only_saved_ids_and_rechecks_live_policy(self):
        initial = self.db.execute('PRAGMA data_version').fetchone()
        self.assertEqual(self.continuation('sample', 'item2', 'item1'),
                         (['sample', 'item2', 'item1'], ['item1', 'item2', 'sample']))
        self.assertEqual(self.continuation('hidden', 'sample'), ([], ['hidden', 'sample']))
        self.path.write_text(self.original.replace('Example', 'Changed'), encoding='utf-8')
        self.assertEqual(self.continuation('sample'), ([], ['sample']))
        self.assertEqual(initial, self.db.execute('PRAGMA data_version').fetchone())

    def test_any_edge_uses_full_graph_until_next_edge_free_sync(self):
        for target, expected in (('item1', ['sample']), ('sample', [])):
            self.blocked.write_text('---\nid: hidden\nvisibility: private\n'
                                    f'supersedes: ["{target}"]\n---\n# Retired.\n', encoding='utf-8')
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
            ids, seen = self.continuation('sample')
            self.assertEqual((ids, len(seen)), (expected, 21))
        self.blocked.write_text('---\nid: hidden\nvisibility: private\n---\nChanged.\n', encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.continuation('sample'), (['sample'], ['sample']))

    def test_continuation_restoring_metadata_cannot_hide_an_old_writers_edge(self):
        rows = list(self.db.execute('SELECT key,value FROM metadata'))
        item = json.loads(self.db.execute("SELECT payload FROM records WHERE id='hidden'").fetchone()[0])
        item['supersedes'] = ['sample']
        with self.db:
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(item),))
            self.db.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?)", rows)
        self.assertEqual(self.continuation('sample')[0], [])

    def test_continuation_checks_schema_even_if_trigger_looks_unchanged(self):
        name = 'invalidate_learning_records_update'
        sql = learning._map_guards(self.db)[name]
        item = json.loads(self.db.execute("SELECT payload FROM records WHERE id='hidden'").fetchone()[0])
        item['supersedes'] = ['sample']
        with self.db:
            self.db.execute('DROP TRIGGER ' + name)
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(item),))
            self.db.execute(sql)
        self.assertEqual(self.continuation('sample')[0], [])

    def test_continuation_uses_one_snapshot_and_then_checks_the_file(self):
        current = learning._current_map
        observed = []

        def check(db):
            self.assertTrue(db.in_transaction)
            valid = current(db)
            self.assertTrue(valid)
            observed.append(True)
            self.path.write_text('---\nid: sample\nvisibility: private\n---\n# Changed\n', encoding='utf-8')
            return valid

        with patch.object(learning, '_current_map', check):
            self.assertEqual(self.continuation('sample'), ([], ['sample']))
        self.assertEqual(observed, [True])

    def test_old_topic_marker_does_not_cover_a_new_generation_with_an_edge(self):
        value = self.db.execute('SELECT value FROM metadata WHERE key=?', (learning._MAP_KEY,)).fetchone()[0]
        self.blocked.write_text('---\nid: hidden\nvisibility: private\nsupersedes: ["sample"]\n---\n# New\n',
                                encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(learning._current_map(self.db), 'directory')
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (learning._MAP_KEY, value))
        self.assertIsNone(learning._current_map(self.db))
        self.assertEqual(self.continuation('sample')[0], [])

    def test_replacing_a_row_between_proof_and_lookup_cannot_mix_snapshots(self):
        self.assertEqual(self.db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        previous = json.loads(self.db.execute("SELECT payload FROM records WHERE id='sample'").fetchone()[0])
        current = learning._current_map

        def update(db):
            result = current(db)
            with self.db:
                new = dict(previous, title='Changed in another transaction')
                self.db.execute("UPDATE records SET payload=? WHERE id='sample'", (json.dumps(new),))
            return result

        with patch.object(learning, '_current_map', update):
            self.assertEqual(learning.topic_records(self.engine.store, {'sample'}), [previous])
        self.assertIsNone(learning.topic_records(self.engine.store, {'sample'}))

    def test_continuation_legacy_directory_without_topic_marker_checks_every_payload(self):
        schema = self.db.execute('PRAGMA schema_version').fetchone()[0]
        with self.db:
            self.db.execute('UPDATE learning_map_epoch SET nonce=randomblob(16)')
            self.db.execute("UPDATE metadata SET value=(SELECT hex(nonce) FROM learning_map_epoch)||':'||? "
                            "WHERE key=?", (schema, learning._MAP_KEY))
        self.assertEqual(learning._current_map(self.db), 'directory')
        ids, seen = self.continuation('sample')
        self.assertEqual((ids, len(seen)), (['sample'], 21))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.continuation('sample'), (['sample'], ['sample']))

    def test_only_a_recognized_generation_certifies_an_independent_lookup(self):
        schema = self.db.execute('PRAGMA schema_version').fetchone()[0]
        for nonce in (b'flat-v1:' + b'.' * 8, b'wrong-v1:' + b'.' * 15, b'flat-v1:' + b'.' * 15):
            with self.subTest(nonce=nonce):
                with self.db:
                    self.db.execute('UPDATE learning_map_epoch SET nonce=?', (nonce,))
                    self.db.execute("UPDATE metadata SET value=hex(?)||':'||? WHERE key=?",
                                    (nonce, schema, learning._MAP_KEY))
                self.assertIsNone(learning.topic_records(self.engine.store, {'sample'}))

    def test_diagnostic_scan_cannot_certify_a_mismatched_json_id(self):
        self.assertEqual(self.engine._supersedes_issues(self.db), ([], True))
        row = json.loads(self.db.execute("SELECT payload FROM records WHERE id='hidden'").fetchone()[0])
        with self.db:
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(dict(row, id='sample')),))
        self.assertEqual(self.engine._supersedes_issues(self.db), ([], False))
        self.assertIsNone(learning.topic_records(self.engine.store, {'sample'}))
