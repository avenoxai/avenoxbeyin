"""Learning across sessions, including explicit opt-out and fresh recall."""
import json
import unittest
from datetime import datetime, timezone
import functools
import hashlib
import os
import time
from unittest import mock
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch
from v3_package_helpers import ROOT, clean_environ, patient_hook, snapshot
from v3_in_process import run_here
from v3_learning_candidate_test import LearningCase, session_key
import beyin_v3_learning as learning
from beyin_v3_sync import SyncEngine

SCRIPTS = ROOT / 'template/.claude/scripts'


class LearningJourneyTest(LearningCase):
    installed = True

    def submit(self, ident, summary, *refs, session=None):
        options = [item for ref in refs for item in ('--ref', ref)]
        return self.cli('receipt', '--event-id', ident, '--session', session or ident, '--harness', 'claude',
                        '--summary', summary, *options)

    def hook(self, session, **kwargs):
        script = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        event = dict(hook_event_name='UserPromptSubmit', session_id=session,
                     event_id='turn-' + session, cwd=str(self.vault)) | kwargs
        call = run_here(script, ['--vault', self.vault, '--state', self.state, '--harness', 'codex'],
                        self.vault, self.env, event)
        self.assertEqual(call.returncode, 0, call.stderr)
        self.assertFalse((self.state / 'hook-error.json').exists())
        return json.loads(call.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def map_projects(self):
        mapping = dict(folders={'projects/liman': 'liman', 'projects/park': 'park'}, shared_unscoped=True)
        (self.vault / '.beyin-projects.json').write_text(json.dumps(mapping), encoding='utf-8')

    def test_repeat_correction_project_opt_out_and_fresh_recall(self):
        # Two wordings, deliberately recorded with the same declaration. Different
        # wording without that common label is not a machine-confirmed equivalence.
        evidence = 'notes/brief.md'
        self.note(evidence, 'Rapor biçimi için görüşme notu.')
        lesson = 'Öğrenilen: Haftalık rapor biçimi CSV.'
        self.submit('first', 'Tablo gönder.\n' + lesson, evidence)
        self.submit('again', 'Aynı biçimi kullan.\n' + lesson, evidence)
        before = snapshot(self.vault)
        report = self.cli('learn', '--review')
        self.assertEqual((report['pending'], report['items'][0]['session_count']), (1, 2))
        self.assertNotIn('CSV', json.dumps(report))
        self.assertEqual(snapshot(self.vault), before)

        # Explicit authoring: a concept closes this exact group. A change edits
        # that one concept, leaving the earlier evidence and its history intact.
        concept = 'knowledge/concepts/digest.md'
        prefix = '---\nid: digest-format\nkind: preference\n---\nHaftalık rapor biçimi '
        target = self.note(concept, prefix + 'CSV.')
        self.submit('distil', lesson, evidence, concept, session='again')
        self.assertEqual(self.cli('learn', '--review')['pending'], 0)
        self.note(concept, prefix + 'PDF.')
        self.submit('correction', 'Öğrenilen: Haftalık rapor biçimi PDF.', evidence, concept)
        self.assertEqual(self.cli('learn', '--review')['pending'], 0)
        self.assertEqual(list(target.parent.glob('digest*.md')), [target])

        # One shared evidence path must not let the receipt decide two scopes.
        rule = 'projects/liman/export.md'
        self.note(rule, 'Liman aktarım kodu PORTCONTROL.')
        self.map_projects()
        self.cli('sync')
        for scope in ('global', 'liman'):
            self.cli('learn', '--candidate', 'İşaret ' + scope, '--scope', scope,
                     '--source', rule, '--session', 'project')
        self.submit('project', 'Öğrenilen: Aktarım kodu projeye özgüdür.', rule)
        pending = self.cli('learn', '--list', '--session', 'project')['candidates']
        self.assertEqual({row['scope'] for row in pending}, {'global', 'liman'})
        self.assertEqual(self.cli('learn', '--resolve', 'distilled', '--scope', 'liman',
                                  '--session', 'project')['resolved_count'], 1)
        self.assertEqual([row['scope'] for row in self.cli('learn', '--list')['candidates']], ['global'])

        # Opting out delivers nothing and cannot add a candidate or a note.
        before = snapshot(self.vault)
        raw = self.ledger.read_bytes()
        self.assertFalse(self.hook('transient', prompt='Haftalık rapor biçimi UNUSED_CANARY', no_memory=True))
        self.assertEqual(raw, self.ledger.read_bytes())
        self.assertEqual(snapshot(self.vault), before)
        # Different client. Current knowledge and local scope must survive,
        # while historical claims are not automatic evidence.
        fresh = self.hook('fresh', prompt='Haftalık rapor biçimi nedir?')
        self.assertIn('PDF', fresh)
        self.assertNotIn('CSV', fresh)
        self.assertNotIn('UNUSED_CANARY', fresh)
        for scope in ('liman', 'park'):
            rows = self.cli('context', 'Liman aktarım kodu', '--project', scope)['records']
            self.assertEqual(any(row['source'] == rule for row in rows), scope == 'liman')
        self.assertEqual(snapshot(self.vault), before)

    def refused(self, reason, *args, request=None):
        call = self.run_cli(*args, request=request)
        self.assertEqual(call.returncode, 1, (args[0], call.stdout[:180]))
        self.assertIn(reason, json.loads(call.stderr)['message'])

    def delivered(self, context):
        self.assertIn('{"records"', context)
        value, _ = json.JSONDecoder().raw_decode(context, context.index('{"records"'))
        return {row['source']: row['text'] for row in value['records']}

    def authored(self):
        return [name for name in snapshot(self.vault) if name.endswith('.md')
                and name.startswith(('knowledge/', 'notes/', 'projects/')) and not name.startswith('knowledge/v3/')]

    def holding(self, token):
        return [path.relative_to(root.parent).as_posix() for root in (self.vault, self.state)
                for path in sorted(root.rglob('*')) if path.is_file() and token.encode() in path.read_bytes()]

    def test_same_note_replacement_project_rule_and_nosave_after_five_sessions(self):
        # The test above edits one concept in place and opts out with the client's no_memory flag.
        # Here the change is a second note, the opt-out is the tag a person types, and the two
        # optional features that keep words from a chat are on, so there is something to leak.
        self.cli('preferences', '--session-goal', 'on')
        self.cli('chat-trace', 'on')
        old, new = 'knowledge/concepts/rapor-bicimi.md', 'knowledge/concepts/rapor-bicimi-yeni.md'
        rule = 'projects/liman/Kurallar.md'
        self.assertEqual(self.authored(), ['notes/a.md', 'notes/b.md'])

        # 1: a preference becomes one note. The stored goal proves that the byte scan sees a prompt.
        self.hook('one', prompt='Haftalık rapor biçimi CSV olsun OPEN_CANARY')
        self.assertTrue(self.holding('OPEN_CANARY'))
        self.cli('note-create', request=dict(source=old, text='Haftalık rapor biçimi CSV.',
                                             metadata=dict(id='rapor-csv', kind='preference')))
        self.submit('one', 'Tercih kaydedildi.\nÖğrenilen: Haftalık rapor biçimi CSV.', old)

        # 2: the same preference again. The prompt already brings the note, a second one under its
        # path or id is refused, and the targeted edit leaves the count at one.
        self.assertIn(old, self.delivered(self.hook('two', prompt='Haftalık rapor biçimi yine CSV olsun')))
        again = dict(text='Haftalık rapor biçimi CSV.', metadata=dict(id='rapor-csv'))
        self.refused('source exists', 'note-create', request=dict(again, source=old))
        self.refused('record id already in use', 'note-create',
                     request=dict(again, source='knowledge/concepts/baska.md'))
        self.cli('note-edit', '--file', '-', request=dict(
            source=old, expected_sha256=self.cli('note-read', old)['sha256'],
            edits=[dict(old='CSV.', new='CSV. İkinci oturumda yinelendi.')]))
        self.assertEqual(self.authored(), [old, 'notes/a.md', 'notes/b.md'])

        # 3: the preference changes. A new note names the one it replaces; the old source stays.
        self.hook('three', prompt='Haftalık rapor biçimi artık PDF olsun')
        retired = (self.vault / old).read_bytes()
        self.cli('note-create', request=dict(source=new, text='Haftalık rapor biçimi PDF.', metadata=dict(
            id='rapor-pdf', kind='preference', supersedes=['rapor-csv'])))

        # 4: a rule for one of two projects.
        for name in ('liman', 'park'):
            (self.vault / 'projects' / name).mkdir(parents=True, exist_ok=True)
        self.map_projects()
        self.hook('four', prompt='Bu projede aktarım kodu PORTCONTROL olsun', cwd=str(self.vault / 'projects/liman'))
        self.cli('note-create', request=dict(source=rule, text='# Kurallar\n\n- Aktarım kodu PORTCONTROL olsun.',
                                             metadata={}))
        before = snapshot(self.vault)

        # 5: [NoSave] once, in mixed case, covers the later untagged turn and an explicit chat trace
        # of this session.
        self.hook('five', prompt='[NoSave] Haftalık rapor biçimi XLSX SECRET_CANARY')
        self.hook('five', event_id='five-later', prompt='Haftalık rapor alıcısı SECRET_CANARY')
        self.refused('[kaydetme]', 'chat-trace', 'write', '--harness', 'codex', '--session',
                     session_key('five'), '--text', 'SECRET_CANARY')

        # 6: new sessions. The replacement is the only current answer; the first receipt may
        # still say CSV, but only below its historical label.
        fresh = self.hook('six', prompt='Haftalık rapor biçimi nedir?')
        current = self.delivered(fresh)
        self.assertIn('PDF', current.get(new, ''))
        self.assertNotIn(old, current)
        self.assertNotIn('CSV', fresh.split('historical agent claim')[0])
        listed = [row['source'] for row in self.cli('context', 'Haftalık rapor biçimi')['records']]
        self.assertIn(new, listed)
        self.assertNotIn(old, listed)
        self.assertEqual((self.vault / old).read_bytes(), retired)
        # The working directory alone brings the project's rule, and only that project's.
        for folder, expected in (('projects/liman', True), ('projects/park', False), ('', False)):
            with self.subTest(folder=folder or 'vault root'):
                opening = self.hook('open-' + (folder or 'root'), hook_event_name='SessionStart',
                                    cwd=str(self.vault / folder))
                self.assertEqual('PORTCONTROL' in opening, expected)
        self.assertEqual(self.authored(), sorted([old, new, rule, 'notes/a.md', 'notes/b.md']))
        self.assertEqual(self.holding('SECRET_CANARY'), [])
        self.assertEqual(snapshot(self.vault), before)


class FiveSessionsTest(LearningCase):
    """Five sessions followed by independent recall (#368)."""

    WAL = 'SQLite WAL mode with synchronous=NORMAL is mandated for high concurrency'
    ARCH = 'knowledge/architecture.md'
    HEADER = '---\nkind: knowledge\ntitle: Architecture Decisions\n---\n# Architecture Decisions\n- ' + WAL
    CORRECTION = 'Lock acquisition timeout increased to 15 seconds on Windows network shares (supersedes 5s)'
    RULE = 'Public API fonksiyonlarında daima açık keyword arguments ve tip doğrulaması kullan'
    SESSIONS = (
        (ARCH, HEADER + '\n- Initial Timeout: 5 seconds timeout for lock acquisition.', WAL, 'global'),
        ('🔮 850-Companion/Kurallar.md', '# Kurallar\n- **kural:** ' + RULE, RULE, 'global'),
        (ARCH, HEADER + '\n- Corrected Timeout: ' + CORRECTION, CORRECTION, 'global'),
        ('projects/sentinel/Kurallar.md', '# Sentinel\n[scope: sentinel] Telemetri uyarıları 60 saniye içinde '
         'tekilleştirilmelidir.', 'Sentinel telemetri uyarıları 60 saniye içinde tekilleştirilmelidir', 'sentinel'),
        ('tasks/db-migration.md', '---\nid: task-db-migration\nstatus: done\nrevision: 2\n---\n'
         '# Database Connection Pool Migration\nStatus: done. Zero downtime verified.',
         'Database connection pool migration completed with zero downtime', 'global'))

    def test_a_fresh_sixth_session_recalls_five_sessions(self):
        for number, (source, text, lesson, scope) in enumerate(self.SESSIONS):
            session = session_key(f'session-{number}')
            self.note(source, text)
            self.stage(session, lesson, source, scope=scope)
            self.engine.sync()
            done = self.receipt(f'rcpt-{number}', 'Finished.\nÖğrenilen: ' + lesson, source, session=session)
            self.assertEqual((done['status'], done.get('candidates_resolved')), ('succeeded', 1))
        (self.vault / '.beyin-projects.json').write_text(json.dumps({
            'folders': {'projects/sentinel': 'sentinel'}, 'shared_unscoped': True}), encoding='utf-8')
        self.note('notes/private-canary.md',
                  '---\nvisibility: private\n---\n# PRIVATE_LIFECYCLE_CANARY SQLite WAL telemetri')
        self.engine.sync()

        def recall(query, source, *options):
            """What the source says in the answer; None when the answer leaves it out."""
            answer = self.cli('context', query, '--harness', 'codex', *options)
            self.assertNotIn('PRIVATE_LIFECYCLE_CANARY', json.dumps(answer))
            return next((row['text'] for row in answer['records'] if row['source'] == source), None)

        architecture, preference, _, rule, task = [source for source, *_ in self.SESSIONS]
        self.assertIn('SQLite WAL mode with synchronous=NORMAL', recall('SQLite WAL mode synchronous', architecture))
        self.assertIn('keyword arguments', recall('keyword arguments tip doğrulaması', preference))
        corrected = recall('timeout Windows network shares', architecture)
        self.assertIn('15 seconds on Windows network shares', corrected)
        self.assertNotIn('Initial Timeout: 5 seconds', corrected)
        query = 'telemetri uyarıları tekilleştirilmelidir'
        self.assertIn('60 saniye', recall(query, rule, '--project', 'sentinel'))
        self.assertIsNone(recall(query, rule, '--project', 'unrelated'))
        self.assertIn('done', recall('task-db-migration Connection Pool', task).lower())
        self.assertEqual((len(self.texts(status='distilled')), self.texts(status='candidate')), (5, []))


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

    def measured(self, read, *args):
        seen, parse = [], json.loads

        def track(raw, *args, **kwargs):
            row = parse(raw, *args, **kwargs)
            if isinstance(row, dict) and 'source_sha256' in row:
                seen.append(row['id'])
            return row
        with patch.object(json, 'loads', track):
            return read(*args), sorted(seen)

    def decoded(self, ref):
        return self.measured(self.check, ref)

    def payload(self, key):
        return json.loads(self.db.execute("SELECT payload FROM records WHERE id=?", (key,)).fetchone()[0])

    def continuation(self, *keys):
        import beyin_v3_continuity as continuity
        refs = [self.payload(key) for key in keys]
        saved = {'refs': refs, 'project': refs[0].get('project')}
        rows, seen = self.measured(continuity._current, self.engine.store, saved)
        return [row['id'] for row in rows], seen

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
            data = self.payload('sample')
            data.update(visibility='private')
            self.db.execute("UPDATE records SET payload=? WHERE id='sample'", (json.dumps(data),))
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')
        self.assertEqual(self.decoded('notes/main.md'), (set(), ['sample']))

    def test_restoring_old_metadata_cannot_hide_a_new_private_alias(self):
        saved = list(self.db.execute("SELECT key,value FROM metadata"))
        with self.db:
            payload = self.payload('hidden')
            payload.update(source='NOTES\\MAIN.MD', supersedes=['sample'])
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(payload),))
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?)", saved)
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        self.assertEqual(self.continuation('sample')[0], [])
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
            payload = self.payload('hidden')
            payload.update(source='notes/main.md', supersedes=['sample'])
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(payload),))
            self.db.execute(learning._MAP_TRIGGERS[name])
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        self.assertEqual(self.continuation('sample')[0], [])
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

        with patch.object(learning, '_current_map', side_effect=observe) as observed:
            self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
            self.path.write_text(self.original, encoding='utf-8')
            self.assertEqual(self.continuation('sample'), ([], ['sample']))
            self.assertEqual(observed.call_count, 2)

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
        previous = self.payload('sample')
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
        row = self.payload('hidden')
        with self.db:
            self.db.execute("UPDATE records SET payload=? WHERE id='hidden'", (json.dumps(dict(row, id='sample')),))
        self.assertEqual(self.engine._supersedes_issues(self.db), ([], False))
        self.assertIsNone(learning.topic_records(self.engine.store, {'sample'}))


import beyin_v3_dedupe as dedupe
import beyin_v3_hook as hook
import beyin_v3_learning as learning
import beyin_v3_projections as projections
from beyin_v3_projections import latest_receipts, recent_receipts
from beyin_v3_recap import source_filter


class DeclarationTest(unittest.TestCase):
    def test_only_a_real_label_with_content_declares_a_lesson(self):
        for summary in ('~~~md\nÖğrenilen: örnek\n~~~', '    Learned: indented example',
                        '> Learned: quoted example', '<!--\nDers: gizli\n-->', 'Öğrenilen:\n- Başlık',
                        'Örnek `a\nÖğrenilen: gizli\nb`', '<details>\nÖğrenilen: gizli\n</details>',
                        '---\nders: gizli\n---\nİş bitti.', '[a](x.md "\nÖğrenilen: `gizli`") burada',
                        '~~~\nDers: gizli\n~~~\nÖğrenilen: yok (rutin)',
                        'Öğrenilen: HİÇBİRİ', 'Öğrenilen: yok (rutin)', 'Machine learning: examples',
                        'Learned: <one sentence>', 'Öğrenilen: <tek cümle>'):
            with self.subTest(summary=summary):
                self.assertNotEqual(learning.receipt_learning(summary)[0], 'declared')
        for summary in ('Öğrenilen:', 'Öğrenilen: yok (rutin kontrol)', '~~~\nÖĞRENİLEN: yok\n~~~'):
            self.assertNotEqual(learning.receipt_learning(summary)[0], 'bare_none')
        for text, kind in (
                ('Öğrenilen: <!-- açıklama -->', 'empty_label'), ('Öğrenilen: \u200b\u200d\ufeff', 'empty_label'),
                ('Öğrenilen: yok (rutin) <!-- açıklama -->', 'none'), ('Öğrenilen: **yok** (rutin)', 'none'),
                ('Öğrenilen: _yok_ <!-- açıklama -->', 'bare_none'), ('İş bitti.\nÖğrenilen: yok', 'bare_none'),
                ('İş bitti.\nÖĞRENİLEN: YOK', 'bare_none'), ('İş bitti.\nOgrenilen: hiçbiri', 'bare_none'),
                ('İş bitti.\nLearned: none', 'bare_none'),
                ('Öğrenilen: <tek cümle> veya yok (gerekçe)', 'empty_label'),
                ('Öğrenilen: <one sentence> or none (reason)', 'empty_label'), ('Öğrenilen: `ayar.ini`', 'declared'),
                ('Öğrenilen: yok (rutin) ama `ayar` değişti.', 'declared'),
                ('Öğrenilen: Önce **kilit** al.', 'declared'),
                ('## ÖĞRENİLEN: Kayıt denetlendi', 'declared'), ('- **Ders:** Sıralama değişti', 'declared'),
                ('KALICI ÖĞRENİM: yoklama tamamlanır', 'declared'), ('Learned: retry once', 'declared'),
                ('Ders: Önce ölç', 'declared')):
            with self.subTest(text=text):
                self.assertEqual(learning.receipt_learning(text)[0], kind)

    def test_a_label_after_a_finished_sentence_is_read_like_one_on_its_own_line(self):
        for summary, kind, *lessons in (
                ('Yedek alındı. Öğrenilen: Kilidi önce al.', 'declared', 'Kilidi önce al.'),
                ('Yedek alındı (iki kez). **Öğrenilen:** Önce ölç', 'declared', 'Önce ölç'),
                ('Done! Lessons learned: lock first', 'declared', 'lock first'),
                ('İş bitti. ÖĞRENİLEN: Kilidi önce al.', 'declared', 'Kilidi önce al.'),
                ('İş bitti. **ÖĞRENİLEN:** Önce ölç.', 'declared', 'Önce ölç.'),
                ('İş bitti. KALICI ÖĞRENİM: ayarı değiştir.', 'declared', 'ayarı değiştir.'),
                ('Done. LEARNED: lock first', 'declared', 'lock first'),
                ('Done! LESSONS LEARNED: lock first', 'declared', 'lock first'),
                ('İş bitti. ÖĞRENİLEN: YOK', 'bare_none'),
                ('İş bitti. Kalıcı Öğrenim: ayarı değiştir.', 'declared', 'ayarı değiştir.'),
                ('Yedek alındı. Öğrenilen: yok (rutin)', 'none'),
                ('Yedek alındı. Öğrenilen: yok', 'bare_none'),
                # A label on its own line still decides alone.
                ('Eski kart. Ders: eski\nÖğrenilen: yok (rutin)', 'none'),
                # Prose, code and a lower-case word are no declaration.
                ('Model kuruldu, machine learning: iyi', 'missing_label'),
                ('Program çıktı; ders: matematik', 'missing_label'),
                ('Kursu bitirdim; öğrenilen: temel kavramlar', 'missing_label'),
                ('Örnek: `Bitti. Öğrenilen: x`', 'missing_label'),
                ('```\nBitti. Öğrenilen: x\n```', 'missing_label'),
                # "No lesson" before another sentence of the same line stays no lesson.
                ('Yedek alındı. Öğrenilen: yok. Testler geçti.', 'bare_none'),
                ('Yedek alındı. Öğrenilen: yok (rutin). Sonraki iş: fatura.', 'none'),
                ('Done. Learned: none. Next: docs.', 'bare_none'),
                ('Yedek alındı. Öğrenilen: yok. 12 test geçti.', 'bare_none'),
                ('Yedek alındı. Öğrenilen: yok, rutin iş.', 'none'),
                ('Yedek alındı. Öğrenilen: yok - rutin iş.', 'none'),
                ('Yedek alındı. Öğrenilen: Yok sayılan dosya da kilitli. Ölç.', 'declared',
                 'Yok sayılan dosya da kilitli. Ölç.'),
                ('Priz takıldı. Öğrenilen: No. 5 kablo ısınıyor.', 'declared', 'No. 5 kablo ısınıyor.'),
                # School words in the line are no lesson.
                ('Haftalık plan hazır. Dersler: matematik, fizik. Öğrenilen: yok (rutin)', 'none'),
                ('Program hazır. Ders: Matematik, saat 10:00.', 'missing_label'),
                ('Page is ready. Lesson: Unit 3 past tense.', 'missing_label')):
            with self.subTest(summary=summary):
                self.assertEqual(learning.receipt_learning(summary), (kind, tuple(lessons)))

    def test_lesson_keeps_leading_filename_and_glob_characters(self):
        for lesson in ('_cache klasörünü atla.', 'cache klasörünü atla.',
                       '*.log desenini hariç tut.', '.log desenini hariç tut.',
                       '__init__.py dosyasını koru.'):
            for prefix in ('Öğrenilen: ', '**Öğrenilen:** ', 'Done. Learned: '):
                with self.subTest(lesson=lesson, prefix=prefix):
                    self.assertEqual(learning.receipt_learning(prefix + lesson), ('declared', (lesson,)))

    def test_label_emphasis_ends_before_the_lesson_starts(self):
        for summary, expected in (
                ('**Öğrenilen:** **Kilidi** önce al.', ('declared', ('**Kilidi** önce al.',))),
                ('__Learned:__ _cache is temporary.', ('declared', ('_cache is temporary.',))),
                ('**Öğrenilen:** **yok** (rutin)', ('none', ())),
                ('Öğrenilen: _yok_', ('bare_none', ()))):
            with self.subTest(summary=summary):
                self.assertEqual(learning.receipt_learning(summary), expected)

    def test_numbered_lessons_keep_original_spacing_after_no(self):
        for space in (' ', '  ', '\t', '\u00a0', '\u202f'):
            lesson = 'No.' + space + '5 kablo ısınıyor.'
            for prefix in ('Learned: ', 'Priz takıldı. Öğrenilen: '):
                with self.subTest(space=space, prefix=prefix):
                    self.assertEqual(learning.receipt_learning(prefix + lesson), ('declared', (lesson,)))

    def test_no_lesson_with_a_reason_on_its_own_line_is_no_lesson(self):
        for answer, kind in (
                ('yok, rutin iş.', 'none'), ('Yok - rutin iş', 'none'), ('yok; rutin iş', 'none'),
                ('**yok** — rutin iş.', 'none'), ('none, routine work', 'none'), ('yok. Rutin iş.', 'bare_none'),
                ('yok (rutin iş).', 'none'), ('yok, sadece rutin iş', 'none'),
                ('yok, ama kilidi önce almak gerekiyormuş', 'declared'), ('yok,  ama önce yedek al', 'declared'),
                ('yok, lakin önce yedek al', 'declared'), ('yok, yine de önce yedek al', 'declared'),
                ('Yok sayılan dosya da kilitli.', 'declared'), ('Yok-sayma listesi büyük harfe duyarlı', 'declared'),
                ('No. 5 kablo ısınıyor.', 'declared')):
            with self.subTest(answer=answer):
                self.assertEqual(learning.receipt_learning('Yedek alındı.\nÖğrenilen: ' + answer),
                                 (kind, (answer,) if kind == 'declared' else ()))


class ReminderTest(LearningCase):
    def event(self, session, name, **options):
        return hook.receipt_reminder({'session_id': session, 'hook_event_name': name}, self.state, 'claude', name,
                                     vault=self.vault, **options)

    def edit(self, session, **options):
        with mock.patch.object(time, 'time', return_value=time.time() - 2):
            self.event(session, 'PostToolUse', **options)

    def stop(self, session, **options):
        return self.event(session, 'Stop', **options)

    def edited(self, session, summary):
        self.edit(session)
        self.receipt(session, summary, session=session_key(session))

    def test_stop_challenges_an_explicit_no_learning_once_with_a_command_that_works(self):
        self.edited('told', 'Refactored auth module.\nÖğrenilen: yok')
        first = self.stop('told')
        self.assertEqual(first['decision'], 'block')
        self.assertIn('Öğrenilen: yok', first['reason'])
        # The command names this session, so a harness without a session variable (Codex) stages into the right window.
        key = session_key('told')
        self.assertIn(hook._local_cli('python3 beyin.py') + ' learn --session ' + key
                      + ' --candidate "Lesson" --source PATH', first['reason'])
        self.assertIsNone(self.stop('told'))
        # #757. The command as told, with the two placeholders filled in; the next receipt that cites the source closes it.
        staged = self.cli('learn', '--session', key, '--candidate', 'Sentetik ders', '--source', 'notes/a.md')
        self.assertEqual(staged['source'], 'notes/a.md')
        self.assertEqual(self.texts(session=key), ['Sentetik ders'])
        later = self.receipt('told-2', 'Notu damıttım.\nÖğrenilen: yok (rutin)', session=key)
        self.assertEqual(later.get('candidates_resolved'), 1)
        self.assertEqual(self.texts(session=key), [])

    def test_every_vault_reminder_names_the_windows_launcher_and_the_bridge_keeps_its_own(self):
        windows = functools.partial(hook._local_cli, platform='nt', which=str)
        reasons = {}
        with mock.patch.object(hook, '_local_cli', windows):
            for name, bridge in (('vault', None), ('bridge', 'BRIDGE_CLI')):
                self.edit(name, bridge_cli=bridge)
                reasons[name] = [self.stop(name, bridge_cli=bridge)['reason']]
                self.receipt(name, 'Refactored auth module.\nÖğrenilen: yok', session=session_key(name))
                reasons[name].append(self.stop(name, bridge_cli=bridge)['reason'])
            advice = learning.receipt_advice(self.engine, self.receipt('launcher', 'Öğrenilen: Tek satır'))
        self.assertIn('py -3 beyin.py learn --review', advice['hint'])
        for command, reason in zip(('receipt', 'learn'), reasons['vault']):
            self.assertIn('py -3 beyin.py ' + command, reason)
            self.assertNotIn('python3', reason)
        for reason in reasons['bridge']:
            self.assertIn('BRIDGE_CLI', reason)
            self.assertNotIn('beyin.py', reason)

        # The opening line of a session, through the hook's own entry point.
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.stage('earlier', 'Sentetik ders', 'notes/a.md')

        def on_windows():
            sys.path.insert(0, str(SCRIPTS))
            import beyin_v3_hook as started
            started._local_cli = functools.partial(started._local_cli, platform='nt', which=str)
        opened = run_here(patient_hook(self.root, SCRIPTS / 'beyin_v3_hook.py'),
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, self.env,
                          {'hook_event_name': 'SessionStart', 'session_id': 'launcher-opening'}, prepare=on_windows)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn(b'learning candidates with py -3 beyin.py learn --list --all', opened.stdout)

    def test_a_list_under_the_label_or_a_candidate_of_this_window_answers_the_reminder(self):
        self.edited('list', 'İş bitti.\nÖğrenilen:\n- WAL zaman aşımı en az 5 sn')
        self.assertIsNone(self.stop('list'))
        # Staged for this session, then declared.
        self.edit('staged')
        self.stage(session_key('staged'), 'Staged learning before receipt', 'auth.py')
        self.receipt('staged', 'Refactored auth module.\nÖğrenilen: Staged learning before receipt',
                     session=session_key('staged'))
        self.assertIsNone(self.stop('staged'))
        # Staged by the command in a shell without a session variable, then a bare "none".
        self.edit('shell')
        self.assertEqual(self.cli('learn', '--candidate', 'Connection pooling must handle timeouts')['session'], 'cli')
        self.receipt('shell', 'Fixed edge case.\nÖğrenilen: yok', session=session_key('shell'))
        self.assertIsNone(self.stop('shell'))

    def test_candidate_from_before_the_edit_window_does_not_answer_for_a_new_session(self):
        old = self.stage('cli', 'Eski bir Codex oturumunda kaydedilen aday')
        old['created_at'] = '2001-10-01T09:00:00+00:00'
        self.ledger.write_text(json.dumps(old) + '\n', encoding='utf-8')
        for name, line, expected in (('declared', 'Öğrenilen: WAL en az 5 sn', 'knowledge'),
                                     ('bare-yok', 'Öğrenilen: yok', 'learn --session'), ('no-receipt', '', 'receipt')):
            with self.subTest(name):
                self.edit(name)
                if line:
                    self.receipt(name, 'İş bitti.\n' + line, session=session_key(name))
                result = self.stop(name)
                self.assertEqual(result['decision'], 'block')
                for words in (expected, 'create or change a note'):
                    self.assertIn(words, result['reason'])

    def test_only_a_one_shot_run_is_asked_for_its_full_answer_again(self):
        # In a chat the first answer is still on the screen, and the agent repeated it word for word (#3503).
        remote = self.state / 'remote.jsonl'
        remote.write_text('{"type":"user","entrypoint":"remote-control"}\n', encoding='utf-8')
        codex = {'harness': 'codex', 'originator': 'codex_exec'}
        for name, env, payload, one_shot in (
                ('terminal', {'CLAUDE_CODE_ENTRYPOINT': 'cli'}, {}, False),
                ('masaustu', {'CLAUDE_CODE_ENTRYPOINT': 'claude-desktop'}, {}, False),
                ('isaretsiz', {}, {}, False),
                ('tek-is', {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}, {}, True),
                ('telefon', {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}, {'transcript_path': str(remote)}, False),
                ('codex-exec', {}, codex, True), ('codex', {}, {'harness': 'codex'}, False),
                ('pi-p', {}, {'harness': 'pi', 'one_shot': True}, True),
                ('pi', {}, {'harness': 'pi', 'one_shot': False}, False)):
            with self.subTest(name), mock.patch.dict(os.environ, env):
                for key in {'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SESSION_ATTENDED'} - set(env):
                    os.environ.pop(key, None)
                payload = {'session_id': name, **payload}
                harness = payload.pop('harness', 'claude')
                with mock.patch.object(time, 'time', return_value=time.time() - 2):
                    hook.receipt_reminder(dict(payload, hook_event_name='PostToolUse'), self.state, harness, 'PostToolUse',
                                          vault=self.vault)
                reason = hook.receipt_reminder(dict(payload, hook_event_name='Stop'), self.state, harness, 'Stop',
                                               vault=self.vault)['reason']
                self.assertEqual('end with your full answer' in reason, one_shot)
                self.assertEqual('do not write that answer again: end with only "Tamam."' in reason, not one_shot)

    def test_a_client_window_that_folds_the_first_answer_is_asked_for_it_again(self):
        # The Codex app and the VS Code extension keep only the last message of a turn in sight (#3938).
        for harness, client, full in (
                ('codex', 'Codex Desktop', True), ('codex', 'codex_work_desktop', True), ('codex', 'codex_vscode', True),
                ('codex', 'codex_exec', True), ('codex', 'codex-tui', False), ('codex', 'codex_cli_rs', False),
                ('codex', 'baska-istemci', False), ('codex', None, False), ('claude', 'Codex Desktop', False),
                ('pi', 'Codex Desktop', False), ('antigravity', 'Codex Desktop', False)):
            for kind, words in (('makbuz', 'no receipt was written'), ('bilgi', 'Learnings were reported')):
                name = f'{harness}-{client}-{kind}'
                with self.subTest(name):
                    log = self.state / (name + '.jsonl')
                    if client:
                        log.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': name, 'originator': client}}) + '\n',
                                       encoding='utf-8')

                    def event(event, **fields):
                        payload = dict(session_id=name, hook_event_name=event, transcript_path=str(log), **fields)
                        return hook.receipt_reminder(payload, self.state, harness, event, vault=self.vault)
                    with mock.patch.object(time, 'time', return_value=time.time() - 2):
                        event('PostToolUse')
                    if kind == 'bilgi':
                        self.engine.receipt(name, 'Bitti.\nÖğrenilen: WAL', ['notes/a.md'], harness, session=session_key(name))
                    reason = event('Stop')['reason']
                    self.assertIn(words, reason)
                    self.assertEqual('end with your full answer' in reason, full)
                    self.assertEqual('end with only "Tamam."' in reason, not full)
                    self.assertIsNone(event('Stop', stop_hook_active=True))
                    self.assertIsNone(event('Stop'))

    def test_stop_walks_the_knowledge_tree_only_when_a_reminder_is_due(self):
        for name, summary in (('plain', 'Refactored auth module.'),
                              ('explained-yok', 'Refactored auth module.\nÖğrenilen: yok (rutin)')):
            with self.subTest(name):
                self.edited(name, summary)
                with mock.patch.object(hook, '_has_knowledge_update', return_value=False) as walk, \
                        mock.patch.object(hook, '_has_staged_candidates', return_value=False) as ledger:
                    self.assertIsNone(self.stop(name))
                self.assertEqual((walk.call_count, ledger.call_count), (0, 0))


class ReviewCase(LearningCase):
    def setUp(self):
        super().setUp()
        for name, text in (('real.md', '# Kavram'), ('auto.md', '---\ngenerated: true\n---\n# Otomatik')):
            self.note('knowledge/concepts/' + name, text)
        self.note('knowledge/index.md', '# Dizin')

    def submit(self, *args, **options):
        return self.receipt(*args, **options)['source']

    def review(self):
        with self.engine.store._connect() as db:
            recent = recent_receipts(db, days=7, limit=100, vault=self.vault,
                                     source_allowed=source_filter(self.vault, self.state), include_session=True)
        return learning.learning_review(self.vault, recent)


class ReviewTest(ReviewCase):
    def test_concept_checks_use_the_complete_header_and_only_the_generated_field(self):
        ref = 'knowledge/concepts/scope.md'
        padding = 'a' * 4200
        for index, header in enumerate(('generated: true\npad: ' + padding, 'pad: ' + padding + '\ngenerated: true',
                                        'caption: "is a generated: true phrase"')):
            self.note(ref, '---\n' + header + '\n---\n# Kavram')
            ident = 'header' + str(index)
            source = self.submit(ident, 'Öğrenilen: Tek satır', 'notes/a.md', ref)
            generated = index < 2
            self.assertEqual(self.review()['pending'], int(generated))
            self.assertEqual(bool(learning.receipt_advice(self.engine, {'id': ident, 'source': source})), generated)
            with self.engine.store._connect() as db:
                event = json.loads(db.execute('SELECT payload FROM receipts WHERE id=?', (ident,)).fetchone()[0])
            self.assertEqual(learning.opening_review(self.vault, self.state, source, event), generated)
            # Explicit review can inspect generated files live. Automatic opening
            # also requires an indexed hash, which generated Markdown never has.
            hint = {}
            shown = hook.receipt_context(self.vault, self.state, learning_review=hint)
            self.assertEqual(source in shown, not generated)
            self.assertFalse(hint)
        latest = self.submit('authored', 'Öğrenilen: Başka bir ders', 'notes/a.md')
        hint = {}
        self.assertIn(latest, hook.receipt_context(self.vault, self.state, learning_review=hint))
        self.assertEqual(hint, {'session': 'authored'})

    def test_review_groups_exact_claims_and_retains_scope_and_unrelated_lessons(self):
        lesson = 'Öğrenilen: Dosya kilidini önce al.'
        self.submit('old', lesson)
        self.submit('other', lesson, 'notes/b.md')
        self.submit('scope', lesson, 'notes/b.md', 'knowledge/concepts/real.md')
        self.submit('same', 'Rutin\n' + lesson, session='old')
        self.submit('diff', 'Learned: Dosya kilidini sonra al.')
        newest = self.submit('again', lesson)
        self.submit('index', 'Ders: Dizin yeterli değil.', 'knowledge/index.md')
        self.submit('generated', 'Ders: Görünüm yeterli değil.', 'knowledge/concepts/auto.md')
        self.submit('empty', 'Öğrenilen:\n- Başlık')
        missing = self.submit('missing', 'İş bitti.')
        self.submit('none', 'Learned: none (routine)')
        self.submit('rutin', 'Yedek alındı.\nÖğrenilen: yok, rutin iş.')
        report = self.review()
        self.assertEqual(report['reviewed'], 12)
        self.assertEqual((report['missing_label'], report['empty_label']), (1, 1))
        self.assertEqual((report['declared'], report['with_concept_ref'], report['pending']), (8, 1, 4))
        self.assertEqual((report['missing_sources'], report['items'][0]['source']), ([missing], newest))
        self.assertEqual((report['items'][0]['occurrences'], report['items'][0]['session_count']), (3, 2))
        self.assertNotIn('kilidini', json.dumps(report))
        self.assertNotIn('notes/', json.dumps(report))
        self.submit('closed', lesson, 'knowledge/concepts/real.md', 'notes/a.md')
        self.assertEqual(self.review()['pending'], 3)
        # A later unlinked claim needs its own review even if an older one cited a concept.
        self.submit('new', lesson)
        report = self.review()
        self.assertEqual((report['pending'], report['items'][0]['occurrences']), (4, 1))

    def test_live_gates_and_source_comparison_remove_stale_or_hidden_pointers(self):
        text = 'Öğrenilen: CANARY'
        a = self.submit('old', text)
        b = self.submit('new', text, 'notes/b.md')
        self.assertEqual(self.review()['pending'], 2)
        self.note('notes/a.md', '---\nvisibility: private\n---\n# İlk')
        self.assertEqual(self.review()['pending'], 1)
        self.assertNotIn(a, json.dumps(self.review()))
        self.note('notes/b.md', '---\ntrust: untrusted\n---\n# İkinci')
        self.assertEqual(self.review()['reviewed'], 0)
        self.note('notes/b.md', '# İkinci')
        self.assertEqual(self.review()['pending'], 1)
        path = self.vault / b
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        self.assertEqual(self.review()['pending'], 1)
        canonical = path.read_bytes()
        path.write_bytes(canonical.replace(b'"kind":', b'"extra": 1, "kind":'))
        self.assertEqual(self.review()['reviewed'], 0)
        path.write_bytes(canonical + b'changed\n')
        self.assertNotIn(b, json.dumps(self.review()))
        self.assertEqual(self.review()['reviewed'], 0)

    def test_opening_uses_only_the_latest_visible_receipt_and_bounded_refs(self):
        def opening():
            hint = {}
            with mock.patch('beyin_v3_projections.latest_receipts', wraps=latest_receipts) as latest, \
                    mock.patch('beyin_v3_projections.recent_receipts', side_effect=AssertionError('no recap at startup')):
                hook.receipt_context(self.vault, self.state, learning_review=hint)
                latest.assert_called_once()
            return bool(hint)
        self.submit('small', 'Öğrenilen: Oturum önerisi')
        self.assertTrue(opening())
        with mock.patch.object(learning, '_current_receipt', side_effect=AssertionError('withheld')):
            self.assertFalse(learning.opening_review(self.vault, self.state, 'ignored', {
                'summary_withheld': True, 'summary': 'Öğrenilen: CANARY', 'refs': ['notes/a.md']}))
        self.submit('large', 'Öğrenilen: ' + 'örnek ' * 2800)
        self.assertFalse(opening())
        refs = ['notes/c%d.md' % index for index in range(9)]
        for ref in refs:
            self.note(ref, '# Örnek')
        self.submit('many', 'Öğrenilen: Çok kaynak', *refs)
        self.assertFalse(opening())
        self.submit('negative', 'Öğrenilen: yok (mekanik)')
        self.assertFalse(opening())
        self.submit('done', 'Öğrenilen: Düzelttik', 'knowledge/concepts/real.md')
        self.assertFalse(opening())

    def test_coverage_and_learning_notice_survive_each_other_and_store_no_claims(self):

        args = self.state, 'claude', 'session-one'
        dedupe.record_delivered(*args, [], learning=True)
        dedupe.record_delivered(*args, [], notice='coverage')
        self.assertTrue(dedupe.learning_delivered(*args))
        self.assertTrue(dedupe.notice_delivered(*args, 'coverage'))
        self.assertFalse(dedupe.learning_delivered(self.state, 'codex', 'session-one'))
        saved = json.loads(dedupe._session_file(*args).read_text(encoding='utf-8'))
        self.assertIs(saved['learning'], True)
        self.assertNotIn('session-one', json.dumps(saved))
        dedupe.reset_session(*args)
        self.assertFalse(dedupe.learning_delivered(*args))

    def test_weekly_review_drops_withheld_events_without_source_access(self):
        recent = {'items': [{'summary_withheld': True, 'summary': 'Öğrenilen: CANARY'},
                            {'refs_withheld': {'missing': 1}, 'summary': 'Öğrenilen: CANARY'},
                            {'refs': [], 'summary': 'Öğrenilen: CANARY'},
                            {'client': 'manual', 'refs': ['notes/a.md'], 'summary': 'Öğrenilen: CANARY'}],
                  'truncated': False}
        with mock.patch.object(learning, '_current_receipt', side_effect=AssertionError('withheld')):
            result = learning.learning_review(self.vault, recent)
        self.assertEqual(result['reviewed'], 0)
        self.assertNotIn('CANARY', json.dumps(result))

    def test_learning_review_accepts_naive_timestamps_and_custom_manual_clients(self):
        self.note('notes/a.md', '# Not\nMetin.\n')
        receipts_dir = self.vault / 'receipts'
        receipts_dir.mkdir(exist_ok=True)
        naive_now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()
        aware_now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        ev_naive = {
            'event_id': 'ev-naive-stamp', 'harness': 'claude', 'refs': ['notes/a.md'],
            'created_at': naive_now, 'summary': 'İş bitti.\n\nÖğrenilen: Naive zaman damgası okunmalı.',
        }
        ev_custom = {
            'event_id': 'ev-custom-client', 'harness': 'manual', 'client': 'cursor', 'refs': ['notes/a.md'],
            'created_at': aware_now, 'summary': 'İş bitti.\n\nÖğrenilen: Özel istemci makbuzu okunmalı.',
        }
        sources = {}
        for ev in (ev_naive, ev_custom):
            name = hashlib.sha256(ev['event_id'].encode()).hexdigest() + '.md'
            (receipts_dir / name).write_text(projections.render_receipt(ev), encoding='utf-8')
            sources[ev['event_id']] = 'receipts/' + name
        sync_res = self.engine.sync()
        self.assertEqual(sync_res['status'], 'succeeded', sync_res)
        report = self.review()
        self.assertEqual((report['reviewed'], report['declared'], report['pending']), (2, 2, 2))
        self.assertFalse(report['truncated'])
        self.assertTrue(learning.opening_review(self.vault, self.state, sources['ev-naive-stamp'], ev_naive))
        self.assertTrue(learning._current_receipt(
            self.vault, dict(ev_custom, source=sources['ev-custom-client'])))
        tampered = self.vault / sources['ev-custom-client']
        tampered.write_text(tampered.read_text(encoding='utf-8') + '\nextra\n', encoding='utf-8')
        self.assertFalse(learning._current_receipt(
            self.vault, dict(ev_custom, source=sources['ev-custom-client'])))

    def test_receipt_advice_obeys_committed_attribution_live_gates_and_ref_bounds(self):

        receipt = self.engine.receipt('accepted', 'Öğrenilen: Tek satır', ['notes/a.md'], 'claude')
        self.assertEqual(learning.receipt_advice(self.engine, receipt)['reason'], 'no_concept_ref')
        with mock.patch.object(projections, 'protected_receipt_refs', create=True, return_value={'accepted'}):
            self.assertIsNone(learning.receipt_advice(self.engine, receipt))
        with mock.patch.object(projections, '_hidden_ref_sources', return_value={'notes/a.md'}):
            self.assertIsNone(learning.receipt_advice(self.engine, receipt))
        manual = self.engine.receipt('manual', 'Yapıldı.', ['notes/a.md'], 'manual')
        self.assertIsNone(learning.receipt_advice(self.engine, manual))
        refs = ['notes/f%d.md' % i for i in range(9)]
        for ref in refs:
            self.note(ref, '# Örnek')
        many = self.engine.receipt('many', 'Öğrenilen: Tek satır', refs, 'claude')
        self.assertIsNone(learning.receipt_advice(self.engine, many))
        self.note('notes/a.md', '---\nvisibility: private\n---\n# Örnek')
        self.assertIsNone(learning.receipt_advice(self.engine, receipt))


class InstalledReviewTest(ReviewCase):
    installed = True

    def test_receipt_advice_agrees_with_review_on_generated_and_private_refs(self):
        self.note('knowledge/concepts/hidden.md', '---\nvisibility: private\n---\n# Özel')

        def submit(name):
            return self.cli('receipt', '--event-id', name, '--summary', 'Öğrenilen: Ortak ders',
                            '--ref', 'notes/a.md', '--ref', 'knowledge/concepts/' + name + '.md')

        self.assertEqual(submit('auto')['learning']['reason'], 'no_concept_ref')
        self.assertNotIn('learning', submit('real'))
        self.assertNotIn('learning', submit('hidden'))
        report = self.review()
        self.assertEqual((report['reviewed'], report['with_concept_ref'], report['pending']), (2, 1, 1))

    def test_a_new_session_can_act_once_without_saving_claims(self):
        def start(session, harness='claude', env=(), **payload):
            done = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py',
                            ['--vault', self.vault, '--state', self.state, '--harness', harness],
                            self.vault, {**self.env, **dict(env)},
                            dict(hook_event_name='SessionStart', session_id=session, **payload))
            self.assertEqual(done.returncode, 0, done.stderr)
            shown = json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')
            return shown.count('learn --review')

        def human(*args):
            return self.run_cli(*args, '--human').stdout.decode('utf-8')

        missing = self.cli('receipt', '--event-id', 'omitted', '--summary', 'İş tamamlandı.', '--ref', 'notes/a.md')
        self.assertEqual(missing['learning']['reason'], 'missing_label')
        submitted = self.cli('receipt', '--event-id', 'positive', '--harness', 'claude', '--session',
                             session_key('submitter'), '--summary', 'Yazım\nÖğrenilen: öğrenim işareti',
                             '--ref', 'notes/a.md')
        self.assertEqual(submitted['learning']['reason'], 'no_concept_ref')
        before = snapshot(self.vault), snapshot(self.state)
        review = self.cli('learn', '--review')
        self.assertEqual((review['pending'], review['items'][0]['source']), (1, submitted['source']))
        self.assertIn(submitted['source'], human('learn', '--review'))
        doctor = self.cli('doctor')['learning_review']
        self.assertEqual((doctor['missing_label'], doctor['pending']), (1, 1))
        self.assertNotIn('items', doctor)
        self.assertNotIn('missing_sources', doctor)
        self.assertIn('learn --review', human('doctor'))
        self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))
        for session, options in [('submitter', {}), ('held', {'no_memory': True}), ('compact', {'source': 'compact'}),
                                 ('opt-out', {'prompt': '[NoSave] kontrol'}),
                                 ('muted', {'env': {'BEYIN_V3_NO_RECEIPT_REMINDER': '1'}})]:
            self.assertEqual(start(session, **options), 0, session)
        for harness in ('claude', 'codex'):
            self.assertEqual([start('fresh', harness), start('fresh', harness)], [1, 0])
        self.assertEqual(snapshot(self.vault), before[0])
        # Combining a read with a write must neither stage a candidate nor create a ledger.
        self.assertEqual(self.run_cli('learn', '--review', '--candidate', 'wrong').returncode, 2)
        self.assertFalse(self.ledger.exists())


if __name__ == '__main__':
    unittest.main()
