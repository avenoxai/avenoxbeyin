"""Learning across sessions, including explicit opt-out and fresh recall."""
import json
import unittest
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


if __name__ == '__main__':
    unittest.main()
