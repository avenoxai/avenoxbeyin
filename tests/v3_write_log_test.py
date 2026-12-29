"""Write log: which client session wrote which note revision (#771 item 4, base for #966-#968)."""
import base64
import hashlib
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, render
from beyin_v3_retention import compact, maintain, prune_write_log
from v3_in_process import as_text, run_here
from v3_package_helpers import clean_environ, inherited_env
import beyin_v3_writelog as log


def session_key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


def source_cli():
    from v3_update_test import load
    return load(ROOT / 'scripts/beyin_v3.py', 'write_log_source_cli')


def damage_log_page(state):
    """Cut the log file halfway through the write_log table's root page, as a torn write would."""
    database = state / 'writes.sqlite3'
    with closing(sqlite3.connect(database)) as db:
        page, = db.execute("SELECT rootpage FROM sqlite_master WHERE name='write_log'").fetchone()
        size, = db.execute('PRAGMA page_size').fetchone()
    with database.open('r+b') as file:
        file.truncate((page - 1) * size + size // 2)


class LogCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def process(self, *args, request=None, session=None, extra_env=None, state=None, cwd=None):
        env = inherited_env(**(extra_env or {}))
        if session:
            env['CLAUDE_CODE_SESSION_ID'] = session
        cmd = ['--vault', self.vault, '--state', state or self.state, *args]
        if request is not None:
            cmd += ['--file', '-']
        return as_text(run_here(ROOT / 'scripts/beyin_v3.py', cmd, cwd or self.vault, env, request))

    def run_cli(self, command, request=None, *args, **options):
        result = self.process(command, *args, request=request, **options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def create(self, source, text, session=None, metadata=None, **options):
        data = dict(source=source, text=text)
        if metadata:
            data['metadata'] = metadata
        return self.run_cli('note-create', data, session=session, **options)

    def edit_as(self, source, old, new, session=None, **options):
        data = dict(source=source, expected_sha256=self.digest(source), edits=[dict(old=old, new=new)])
        return self.run_cli('note-edit', data, session=session, **options)

    def connect(self):
        return closing(sqlite3.connect(self.state / 'memory.sqlite3'))

    def log(self):
        """The write log has its own database, apart from the memory index."""
        return closing(sqlite3.connect(self.state / 'writes.sqlite3'))

    def rows(self):
        with self.log() as db:
            return db.execute('SELECT session, harness, kind, source, before_sha256, after_sha256 FROM write_log '
                              'ORDER BY rowid').fetchall()

    def manifest(self):
        return {path: (path.stat().st_size, path.stat().st_mtime_ns)
                for root in (self.vault, self.state) for path in (root, *root.rglob('*'))}

    def digest(self, source):
        return hashlib.sha256((self.vault / source).read_bytes()).hexdigest()


class WriteLogTest(LogCase):
    def test_cli_writes_are_logged_per_session_with_the_written_revision(self):
        self.create('notes/a.md', 'first body', 'session-one')
        expected = self.digest('notes/a.md')
        self.edit_as('notes/a.md', 'first body', 'second body', 'session-two')
        self.assertEqual(self.rows(), [
            (session_key('session-one'), 'claude', 'cli', session_key('notes/a.md'), None, expected),
            (session_key('session-two'), 'claude', 'cli', session_key('notes/a.md'), expected, self.digest('notes/a.md'))])

    def test_no_session_writes_no_row_and_the_table_holds_no_path_or_text(self):
        self.engine.note_create('notes/standalone.md', 'example')
        self.assertFalse(self.engine.writes)
        self.create('notes/b.md', 'plain body')
        # No session write yet: no log file at all.
        self.assertFalse((self.state / 'writes.sqlite3').exists())
        self.create('notes/b2.md', 'session body', 'session-four')
        self.assertEqual(len(self.rows()), 1)
        with self.connect() as db:
            # The memory index keeps the schema older releases know: the log is a separate file.
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE name LIKE '%write%'").fetchall(), [])
        if os.name != 'nt':
            self.assertEqual((self.state / 'writes.sqlite3').stat().st_mode & 0o777, 0o600)
        raw = (self.state / 'writes.sqlite3').read_bytes()
        for value in (b'notes/b2.md', b'session body', b'session-four'):
            self.assertNotIn(value, raw)

    def test_nested_client_does_not_claim_the_outer_write(self):
        self.create('notes/nested.md', 'nested', 'outer', extra_env={'PI_SESSION_ID': 'inner'})
        self.create('notes/m.md', 'pi body', extra_env={'PI_SESSION_ID': 'only-pi'})
        self.assertEqual([(r[0], r[1]) for r in self.rows()], [(session_key('only-pi'), 'pi')])

    def test_only_the_originating_clients_links_scope_an_external_write(self):
        project = self.root / 'project'
        project.mkdir()
        for client, key in [('antigravity', 'ANTIGRAVITY_CONVERSATION_ID'), ('codex', 'CODEX_THREAD_ID'),
                            ('opencode', 'OPENCODE_SESSION_ID')]:
            with self.subTest(client=client), clean_environ(**{key: 'ses_example'}), \
                    patch('beyin_v3_kapi.read_links', return_value=[]) as grants:
                scoped = log.scoped_session('ses_example', self.vault, cwd=project, state=self.state)
                grants.assert_called_once_with(self.state, self.vault, client)
                self.assertEqual(json.loads(scoped), [str(project), 'ses_example'])

    def test_a_removed_working_directory_cannot_claim_a_vault_write(self):
        cli = source_cli()
        with clean_environ(CLAUDE_CODE_SESSION_ID='gone'), patch.object(Path, 'cwd', side_effect=FileNotFoundError):
            self.assertIsNone(cli.write_log_session(self.vault, 'claude', None))

    def test_antigravity_cli_writes_are_logged_and_verify_receipt(self):
        ag_env = {'ANTIGRAVITY_CONVERSATION_ID': 'only-antigravity'}
        self.create('notes/ag.md', 'first ag body', extra_env=ag_env)
        first_sha = self.digest('notes/ag.md')
        self.edit_as('notes/ag.md', 'first ag body', 'second ag body', extra_env=ag_env)
        self.assertEqual(self.rows(), [
            (session_key('only-antigravity'), 'antigravity', 'cli', session_key('notes/ag.md'), None, first_sha),
            (session_key('only-antigravity'), 'antigravity', 'cli', session_key('notes/ag.md'), first_sha,
             self.digest('notes/ag.md')),
        ])
        writes = self.run_cli('session-writes', None, '--harness', 'antigravity', extra_env=ag_env)['writes']
        self.assertEqual([(w['source'], w['harness'], w['kind']) for w in writes],
                         [('notes/ag.md', 'antigravity', 'cli')] * 2)
        receipt = self.run_cli('receipt', dict(event_id='ag-cli-ev', summary='work', refs=['notes/ag.md']),
                               '--harness', 'antigravity', extra_env=ag_env)
        self.assertEqual((receipt['status'], receipt['evidence']['status']), ('succeeded', 'verified'))

    def test_a_keyed_replay_into_a_fresh_state_claims_nothing(self):
        create = {'source': 'notes/k1.md', 'text': 'keyed body', 'idempotency_key': 'create-key'}
        self.run_cli('note-create', create, session='session-first')
        self.create('notes/k2.md', 'keyed body')
        edit = {'source': 'notes/k2.md', 'expected_sha256': self.digest('notes/k2.md'),
                'edits': [{'old': 'keyed body', 'new': 'edited body'}], 'idempotency_key': 'edit-key'}
        self.run_cli('note-edit', edit, session='session-first')
        replay = self.run_cli('note-create', create, session='session-replay')
        self.assertTrue(replay['idempotent'])
        self.assertEqual([r[0] for r in self.rows()], [session_key('session-first')] * 2)
        self.state = self.root / 'fresh-state'  # a rebuilt state: the replays only index the notes
        SyncEngine(self.vault, self.state).store.close()
        replayed = [self.run_cli('note-create', create, session='session-replay'),
                    self.run_cli('note-edit', edit, session='session-replay')]
        self.assertEqual([r.get('idempotent') for r in replayed], [True, True])
        self.assertFalse((self.state / 'writes.sqlite3').exists())

    def test_task_fields_named_like_result_fields_do_not_change_the_row(self):
        for name, extra in (('sha', {'sha256': 'user value'}), ('replay', {'idempotent': True})):
            self.run_cli('task-create', {'source': 'tasks/' + name + '.md', 'text': '# T\n',
                                         'metadata': {'id': 't-' + name, 'status': 'active', 'owner': 'synthetic'}})
            task = self.vault / 'tasks' / (name + '.md')
            head, body = task.read_text(encoding='utf-8')[4:].split('\n---\n', 1)
            # The user adds a frontmatter field outside any client.
            task.write_text('---\n' + json.dumps(dict(json.loads(head), **extra)) + '\n---\n' + body, encoding='utf-8')
            self.engine.sync()
            with self.connect() as db:
                indexed = json.loads(db.execute('SELECT payload FROM records WHERE id=?', ('t-' + name,)).fetchone()[0])
            revision, revision_sha = indexed['revision'], indexed['source_sha256']
            updated = self.run_cli('task-update', {'id': 't-' + name, 'expected_revision': revision,
                                                   'changes': {'status': 'done'}}, session='task-' + name)
            self.assertEqual(self.rows()[-1][4:], (revision_sha, updated['source_sha256']))
        self.assertEqual([r[0] for r in self.rows()], [session_key('task-sha'), session_key('task-replay')])

    def test_a_homepage_edit_logs_each_write_of_its_page(self):
        (self.vault / 'notes').mkdir(exist_ok=True)
        for i in range(21):
            (self.vault / f'notes/n{i:02d}.md').write_text(render(dict(id=f'n{i:02d}', kind='note', project='p',
                                                                       facts=dict(tarih='12 Kasım')), 'body\n'), encoding='utf-8')
        selections = [dict(source=f'notes/n{i:02d}.md', fields=[dict(field='facts.tarih', label=f'T{i}', editable=True)])
                      for i in range(21)]
        self.run_cli('homepage-create', dict(source='notes/Home.md', expected_sha256=None, title='Home', project='p',
                                             selections=selections))
        raw = (self.vault / 'notes/Home.md').read_bytes().decode('utf-8')
        result = self.edit_as('notes/Home.md', raw, raw.replace('12 Kasım', '13 Kasım'), 'home-session')
        rows = self.rows()
        self.assertEqual({(r[0], r[3]) for r in rows}, {(session_key('home-session'), session_key('notes/Home.md'))})
        # The edit and each refresh stage of the page: one unbroken chain from the edit to the bytes on disk.
        self.assertEqual(rows[-1][5], result['sha256'])  # the command reports the page after its refreshes
        self.assertEqual([r[4] for r in rows[1:]], [r[5] for r in rows[:-1]])
        self.assertEqual(rows[-1][5], self.digest('notes/Home.md'))
        self.assertGreater(len(rows), 21)
        # The edit the command asked for, then refresh writes that can carry someone else's pending edit.
        self.assertEqual([r[2] for r in rows], ['cli'] + ['refresh'] * (len(rows) - 1))

    def test_each_append_prunes_expired_rows_without_a_worker(self):
        self.create('notes/old.md', 'old', 'old-s')
        with self.log() as db, db:
            db.execute('UPDATE write_log SET at=at-31*86400')
            self.assertEqual(prune_write_log(db, time.time(), 0), 0)
            self.assertEqual(db.execute('SELECT count(*) FROM write_log').fetchone()[0], 1)
        self.create('notes/new.md', 'new', 'new-s')
        self.assertEqual([row[0] for row in self.rows()], [session_key('new-s')])

    def test_a_day_with_a_future_date_keeps_the_log(self):
        # A clock one year ahead for a day; session-undo and receipt evidence read these rows.
        import time as clock
        engine = self.engine
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/a.md').write_text('A', encoding='utf-8')
        now = clock.time()

        def write(name, at):
            with patch.object(clock, 'time', lambda: at):
                engine.log_writes([(name, 0, session_key('s'), 'claude', at, 'cli', session_key('notes/a.md'), None, 'b' * 64)])
            log.remember_receipt(engine.store, {'event_id': name, 'refs': ['notes/a.md'], 'harness': 'claude',
                                            'summary': name}, session_key('s'), at)

        def counts():
            with self.log() as db:
                return [db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                        for table in ('write_log', 'receipt_write_context')]

        write('before', now)
        write('ahead', now + 365 * 86400)
        write('ahead-2', now + 365 * 86400 + 3600)
        self.assertEqual(counts(), [3, 3])
        write('corrected', now + 86400)
        self.assertEqual(counts(), [4, 4])
        # After a real break the old rows go once the new date has held for a day.
        write('later', now + 367 * 86400)
        self.assertEqual(counts(), [3, 3])

    def test_publication_is_logged_even_when_flushing_the_directory_fails(self):
        import beyin_v3_notes, beyin_v3_sync
        path = self.vault.parent / 'request.json'
        for module, action, code, data in [
            (beyin_v3_notes, 'note-edit', 2, dict(source='notes/partial.md', expected_sha256=None, content='replacement')),
            (beyin_v3_sync, 'task-create', 1, dict(source='tasks/partial.md', text='synthetic task',
                                                  metadata=dict(id='partial', owner='local', project='test', status='inbox'))),
        ]:
            path.write_text(json.dumps(data), encoding='utf-8')
            with clean_environ(CLAUDE_CODE_SESSION_ID='writer'), patch.object(module, '_fsync_parent', side_effect=OSError()):
                result, actual = source_cli().main(['--vault', str(self.vault), '--state', str(self.state),
                                                    action, '--file', str(path)], return_result=True)
            self.assertEqual(actual, code)
            source = data['source']
            if action == 'note-edit':
                self.assertEqual(result['error'], 'NotePartialWrite')
                self.assertEqual((self.vault / source).read_bytes(), b'replacement')
            self.assertEqual(self.rows()[-1], (log.session_key('writer', self.vault), 'claude', 'cli',
                                               session_key(source), None, self.digest(source)))

    def test_a_brief_lock_lets_readers_and_writers_retry(self):
        self.create('notes/seed.md', 'seed', 'seed-s')
        with self.log() as holder, patch.object(log.time, 'sleep', lambda _: holder.rollback()):
            for write in (True, False):
                holder.execute('BEGIN EXCLUSIVE')
                with log.connect_log(self.engine.store, write=write) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM write_log').fetchone(), (1,))

    def test_a_damaged_or_blocked_log_costs_no_write_and_leaves_the_index_whole(self):
        self.create('notes/seed.md', 'seed', 'seed-s')
        damage_log_page(self.state)
        self.create('notes/after.md', 'survives', 'after-s')
        self.assertIn(b'survives', (self.vault / 'notes/after.md').read_bytes())
        before = self.manifest()
        result = self.run_cli('session-writes', None, '--session', 'after-s')
        self.assertEqual((result['log'], result['writes']), ('unavailable', []))
        self.process('session-undo', '--session', 'after-s')
        self.assertEqual(before, self.manifest())
        receipt = self.run_cli('receipt', {'event_id': 'damaged-log', 'summary': 'synthetic',
                                           'refs': ['notes/after.md']}, session='after-s')
        self.assertEqual((receipt['status'], receipt['evidence']['status']), ('succeeded', 'unknown'))
        engine = self.engine
        self.assertEqual(maintain(engine.store)['status'], 'done')
        self.assertEqual(compact(engine.store, dry_run=True)['write_log_prunable'], 0)
        self.assertEqual(compact(engine.store)['status'], 'compacted')
        with self.connect() as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        # A log path the CLI cannot open at all (here a folder) costs nothing either.
        (self.state / 'writes.sqlite3').unlink()
        (self.state / 'writes.sqlite3').mkdir()
        self.create('notes/blocked.md', 'kept', 'after-s')
        self.assertIn(b'kept', (self.vault / 'notes/blocked.md').read_bytes())

    def test_maintenance_prunes_the_log_in_its_own_file(self):
        self.create('notes/aged.md', 'aged', 'aged-s')
        with self.log() as db, db:
            db.execute('UPDATE write_log SET at=at-31*86400')
        engine = self.engine
        self.assertEqual(compact(engine.store, dry_run=True)['write_log_prunable'], 1)
        self.assertEqual(maintain(engine.store)['write_log_removed'], 1)
        self.assertEqual(self.rows(), [])


class EditorWriteLogTest(LogCase):
    def setUp(self):
        super().setUp()
        import beyin_v3_hook
        self.hook = beyin_v3_hook
        (self.vault / 'notes').mkdir(exist_ok=True)

    def edit(self, rel, text, session):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))  # exact bytes on every platform
        self.hook.enqueue_event(self.vault, self.state, {
            'hook_event_name': 'PostToolUse', 'session_id': session, 'cwd': str(self.vault),
            'tool_name': 'Write', 'tool_input': {'file_path': str(path), 'content': text}}, 'claude')

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_malformed_editor_facts_do_not_enter_the_log_or_cost_good_rows(self):
        self.edit('notes/valid.md', 'good', 'editor-s')
        entry, = self.queued()
        entry['delivery'] = 'a' * 64
        broken = dict(entry, at='broken')
        entry['writes'].insert(0, {'source': 'private title', 'sha256': 'secret text'})
        self.hook.record_editor_writes(self.engine, [broken, entry])
        self.assertEqual(self.rows(), [(session_key('editor-s'), 'claude', 'editor', session_key('notes/valid.md'),
                                        None, self.digest('notes/valid.md'))])

    def test_an_editor_observation_requires_a_session_identity(self):
        for raw in (None, 'unknown', ''):
            self.edit('notes/anonymous.md', 'example', raw)
        self.assertTrue(all('writes' not in item for item in self.queued()))

    def test_directory_symlink_cannot_bypass_the_scan_rules(self):
        self.edit('notes/real.md', 'sample', 'editor-s')
        alias = self.vault / 'alias'
        try:
            alias.symlink_to(self.vault / 'notes', target_is_directory=True)
        except OSError:
            self.skipTest('directory symlinks unavailable')
        root_alias = self.vault / 'alias-root'
        root_alias.symlink_to(self.vault, target_is_directory=True)
        for path in (alias / 'real.md', root_alias / 'notes/real.md'):
            result = self.hook._editor_writes(self.vault, self.state, {
                'tool_input': {'file_path': str(path)}})
            self.assertEqual(result, [])

    def test_queue_and_replay_store_only_path_key_and_hash(self):
        source = 'notes/private-name.md'
        self.edit(source, '# Secret words\n', 'editor-session')
        entry, = (self.state / 'hook-queue').glob('*.json')
        saved = entry.read_bytes()
        self.assertNotIn(b'private-name', saved)
        self.assertNotIn(b'Secret words', saved)
        digest = self.digest(source)
        self.assertEqual(json.loads(saved)['writes'], [dict(source=session_key(source), sha256=digest)])
        self.engine.sync()  # another process indexes it first
        for _ in range(2):
            self.hook.drain_queue(self.vault, self.state)
            self.assertEqual(self.rows(), [(session_key('editor-session'), 'claude', 'editor', session_key(source), None, digest)])
            entry.write_bytes(saved)  # worker died before acknowledgement

    def test_files_the_sync_scan_skips_are_never_read_or_queued(self):
        (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': ['archive']}), encoding='utf-8')
        for rel in ('private/a.md', 'archive/b.md', 'notes/AGENTS.md', '.hidden/c.md', 'notes/data.csv',
                    'notes/a.sync-conflict-20261129-120000-ABC.md'):
            self.edit(rel, '# Skipped\n', 'editor-skip')
        self.assertEqual([entry.get('writes') for entry in self.queued()], [None] * 6)
        # The same producer does queue a note the scan reads, so the six Nones are not a silent hook.
        self.edit('notes/included.md', '# Included\n', 'editor-skip')
        self.assertEqual([entry['writes'] for entry in self.queued() if 'writes' in entry],
                         [[{'source': session_key('notes/included.md'), 'sha256': hashlib.sha256(b'# Included\n').hexdigest()}]])

    def test_a_file_growing_past_the_ceiling_after_stat_is_not_hashed(self):
        path = self.vault / 'notes/growing.md'
        path.write_bytes(b'12345')
        real_stat = Path.stat

        def stale_stat(candidate, *args, **kwargs):
            result = real_stat(candidate, *args, **kwargs)
            if candidate == path:
                fields = list(result)
                fields[6] = 1  # st_size as it was before the file grew
                return os.stat_result(fields)
            return result

        with patch.object(self.hook, 'EDITOR_WRITE_MAX_BYTES', 4), patch.object(Path, 'stat', stale_stat):
            self.assertEqual(self.hook._editor_writes(self.vault, self.state, {'tool_input': {'file_path': str(path)}}), [])

    def test_a_codex_patch_keeps_its_vault_notes_when_one_path_fails(self):
        for rel in ('notes/p.md', 'notes/q.md'):
            (self.vault / rel).write_bytes(b'# ' + rel.encode() + b'\n')
        (self.vault.parent / 'outside.md').write_bytes(b'# Outside\n')
        patch = '\n'.join(['*** Begin Patch', '*** Add File: notes/p.md', '*** Add File: ../outside.md',
                           '*** Update File: notes/q.md', '*** End Patch'])
        self.hook.enqueue_event(self.vault, self.state, {
            'hook_event_name': 'PostToolUse', 'session_id': 'codex-session', 'cwd': str(self.vault),
            'tool_name': 'apply_patch', 'tool_input': {'command': patch}}, 'codex')
        self.assertEqual([w['source'] for w in self.queued()[0]['writes']], [session_key('notes/p.md'), session_key('notes/q.md')])
        self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(sorted(row[3] for row in self.rows()), sorted([session_key('notes/p.md'), session_key('notes/q.md')]))
        self.assertEqual({row[1] for row in self.rows()}, {'codex'})

    def test_prune_drops_facts_older_than_the_event_window_only(self):
        self.edit('notes/old.md', '# Old\n', 'editor-old')
        self.edit('notes/new.md', '# New\n', 'editor-new')
        self.hook.drain_queue(self.vault, self.state)
        with self.log() as db:
            db.execute('UPDATE write_log SET at=at-31*86400 WHERE session=?', (session_key('editor-old'),))
            prune_write_log(db, time.time(), 500)
            db.commit()
        self.assertEqual([row[0] for row in self.rows()], [session_key('editor-new')])


class SessionWritesTest(LogCase):
    """`session-writes`: the read-only reader of the write log (part 3)."""
    def reader(self, *args, command='session-writes', **options):
        return self.process(command, *args, **options)

    def read(self, *args, extra_env=None):
        return self.run_cli('session-writes', None, *args, extra_env=extra_env)

    def assert_hidden_during_report(self, session, change):
        store = self.engine.store
        history = store.history

        def concurrent_edit(record_id, audience):
            visible = history(record_id, audience)
            self.assertTrue(visible)
            change(record_id, visible)
            return visible

        with patch.object(store, 'history', side_effect=concurrent_edit) as read:
            result = log.report(store, self.vault, key=session_key(session))
        read.assert_called_once()
        self.assertEqual((result['log'], result['writes']), ('present', []))

    def test_pruning_during_a_read_cannot_substitute_an_equal_number_of_revisions(self):
        source = 'notes/snapshot.md'
        self.create(source, 'oldest', 'expired')
        self.edit_as(source, 'oldest', 'current', 'other')

        def prune(record_id, visible):
            self.assertEqual(len(visible), 2)
            self.edit_as(source, 'current', 'middle', 'other')
            self.edit_as(source, 'middle', 'current', 'other')
            with self.connect() as db, db:
                db.executemany('DELETE FROM events WHERE sequence=?', [(event['sequence'],) for event in visible])
                retained = db.execute('SELECT COUNT(*) FROM events WHERE record_id=?', (record_id,)).fetchone()[0]
            self.assertEqual(retained, len(visible))

        self.assert_hidden_during_report('expired', prune)

    def test_a_row_with_an_unreadable_time_is_left_out_alone(self):
        for name in ('bad', 'good'):
            self.create(f'notes/{name}.md', name, 'reader-s')
        with self.log() as db, db:
            db.execute('UPDATE write_log SET at=1e99 WHERE rowid=(SELECT min(rowid) FROM write_log)')
        self.assertEqual([row['source'] for row in self.read('--session', 'reader-s')['writes']], ['notes/good.md'])

    def test_an_empty_session_and_a_second_client_are_refused_alike_with_or_without_state(self):
        for state in (self.state, self.state / 'absent'):
            for command in ('session-writes', 'session-undo'):
                done = self.reader('--session', '', state=state, command=command)
                self.assertEqual(done.returncode, 1, (state, command, done.stdout + done.stderr))
                self.assertIn('--session cannot be empty', done.stderr)
        done = self.reader('--harness', 'claude', '--client', 'pi', extra_env={'CLAUDE_CODE_SESSION_ID': 'reader-s'})
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('--client needs --session or --session-key', done.stderr)

    def test_a_session_and_a_source_read_back_with_their_current_state(self):
        self.create('notes/a.md', 'one', 'reader-s')
        self.edit_as('notes/a.md', 'one', 'two', 'reader-s')
        self.create('notes/b.md', 'bee', 'reader-s')
        self.edit_as('notes/a.md', 'two', 'three', 'reader-t')
        mine = self.read('--session', 'reader-s')
        self.assertEqual(mine, self.read('--session-key', session_key('reader-s')))
        self.assertEqual([(w['source'], w['kind'], w['current']) for w in mine['writes']],
                         [('notes/a.md', 'cli', 'changed'), ('notes/a.md', 'cli', 'changed'), ('notes/b.md', 'cli', 'same')])
        self.assertIsNone(mine['writes'][0]['before_sha256'])
        (self.vault / 'notes/b.md').unlink()  # the human deletes a note outside any client
        self.assertEqual([w['source'] for w in self.read('--session', 'reader-s')['writes']], ['notes/a.md'] * 2)
        by_source = self.read('--source', 'notes/a.md')
        self.assertEqual([(w['session'], w['current']) for w in by_source['writes']],
                         [(session_key('reader-s'), 'changed'), (session_key('reader-s'), 'changed'),
                          (session_key('reader-t'), 'same')])
        self.assertEqual(by_source['source'], 'notes/a.md')  # named once a visible row names it
        self.assertEqual(self.read('--harness', 'claude', extra_env={'CLAUDE_CODE_SESSION_ID': 'reader-t'})['writes'][0]['source'],
                         'notes/a.md')

    def test_the_reader_leaves_out_hidden_rows_whole_and_writes_nothing(self):
        self.assertEqual(self.read('--session', 'nobody')['writes'], [])
        self.create('notes/secret.md', 'hidden body', 'reader-p', metadata=dict(visibility='private'))
        before = self.manifest()
        # A hidden source looks like an unknown one: no row, no key, no hash, and its path is not echoed.
        self.assertEqual(self.read('--session', 'reader-p')['writes'], [])
        hidden = self.read('--source', 'notes/secret.md')
        self.assertEqual(hidden, self.read('--source', 'notes/none.md'))
        self.assertEqual((hidden['source'], hidden['writes']), (None, []))
        missing = self.run_cli('session-writes', None, '--source', 'notes/secret.md', state=self.state / 'absent')
        self.assertIsNone(missing['source'])
        # Like context, the CLI never serves the private audience (#1007).
        for command in ('session-writes', 'session-undo'):
            done = self.reader('--session', 'reader-p', '--audience', 'private', command=command)
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            self.assertNotIn('secret', done.stdout + done.stderr)
        self.assertEqual(before, self.manifest())

    def test_an_editor_makes_the_note_private_while_the_report_is_open(self):
        self.create('notes/open.md', 'open body', 'reader-p')

        def hide(record_id, visible):
            note = self.vault / 'notes/open.md'
            note.write_bytes(render({'visibility': 'private'}, 'open body\n').encode('utf-8'))

        self.assert_hidden_during_report('reader-p', hide)
        self.assertEqual(self.read('--session', 'reader-p')['writes'], [])

    def test_a_note_that_was_private_earlier_stays_hidden_and_clients_stay_apart(self):
        self.create('notes/was.md', 'early body', 'reader-h', metadata=dict(visibility='private'))
        self.edit_as('notes/was.md', '"visibility": "private"', '"visibility": "internal"', 'reader-h')
        self.assertNotIn('"private"', (self.vault / 'notes/was.md').read_text(encoding='utf-8'))
        # Its retained history still holds a private revision: no row at the internal audience.
        self.assertEqual(self.read('--session', 'reader-h')['writes'], [])
        self.assertEqual(len(self.read('--session', 'reader-h', '--audience', 'public')['writes']), 0)
        # One raw ID used by two clients: each client sees only its own rows.
        self.create('notes/pi.md', 'pi body', extra_env={'PI_SESSION_ID': 'reader-h'})
        self.assertEqual({w['harness'] for w in self.read('--session', 'reader-h', '--client', 'pi')['writes']}, {'pi'})
        self.assertEqual(self.read('--harness', 'pi', extra_env={'PI_SESSION_ID': 'reader-h'})['writes'][0]['source'],
                         'notes/pi.md')

    def test_reused_paths_hide_the_previous_owners_history(self):
        for name, visibility in [('x', 'internal'), ('former', 'private')]:
            source = f'notes/{name}.md'
            self.create(source, 'first body', name, metadata=dict(id=name, visibility=visibility))
            self.assertEqual(len(self.read('--session', name)['writes']), int(visibility == 'internal'))
            (self.vault / source).write_text(render(dict(id='new-' + name, kind='note'), 'other body\n'), encoding='utf-8')
            self.engine.sync()
            self.assertEqual(self.read('--session', name)['writes'], [])
            plan = self.run_cli('session-undo', None, '--session', name)
            self.assertEqual((plan['client'], plan['notes']), (None, []))

    def test_a_source_must_be_spelled_as_stored(self):
        for spelling in ('./notes/a.md', 'notes//a.md', '../a.md', 'C:/notes/a.md', 'notes\\a.md'):
            done = self.reader('--source', spelling, state=self.state / 'none')
            self.assertEqual(done.returncode, 1, spelling)
            self.assertIn('source must be a vault-relative path', done.stderr)


class SessionUndoPlanTest(LogCase):
    """`session-undo`: a plan of which notes of one session could be restored (part 4); it changes nothing."""

    def plan(self, *args, **options):
        return self.run_cli('session-undo', None, *args, **options)

    def test_only_the_sessions_own_last_run_of_writes_is_offered_with_its_backup(self):
        for name in ('a', 'b', 'c'):
            self.create(f'notes/{name}.md', 'base', 'undo-t')
        original = (self.vault / 'notes/a.md').read_bytes()
        self.edit_as('notes/a.md', 'base', 'one', 'undo-s')
        self.edit_as('notes/a.md', 'one', 'two', 'undo-s')       # a.md: two own writes in a row
        self.edit_as('notes/b.md', 'base', 'mine', 'undo-s')
        self.edit_as('notes/b.md', 'mine', 'theirs', 'undo-t')   # b.md: another session wrote after
        self.edit_as('notes/c.md', 'base', 'mine', 'undo-s')
        note = self.vault / 'notes/c.md'
        note.write_bytes(note.read_bytes().replace(b'mine', b'human'))  # c.md: the human changed it, then sync
        self.engine.sync()
        self.create('notes/d.md', 'new', 'undo-s')  # d.md: created
        self.create('notes/f.md', 'base', 'undo-t')
        self.edit_as('notes/f.md', 'base', 'first', 'undo-s')
        f = self.vault / 'notes/f.md'
        f.write_bytes(f.read_bytes().replace(b'first', b'between'))  # f.md: an unlogged save between two own writes
        self.engine.sync()
        self.edit_as('notes/f.md', 'between', 'second', 'undo-s')
        database = self.state / 'memory.sqlite3'
        before = (database.read_bytes(), (self.vault / 'notes/a.md').read_bytes())
        plan = self.plan('--session', 'undo-s')
        self.assertIs(plan['applied'], False)
        notes = {n['source']: n for n in plan['notes']}
        self.assertEqual({s: n['action'] for s, n in notes.items()},
                         {'notes/a.md': 'candidate', 'notes/b.md': 'skip', 'notes/c.md': 'skip', 'notes/d.md': 'skip', 'notes/f.md': 'candidate'})
        self.assertEqual((notes['notes/a.md']['writes'], notes['notes/a.md']['target_sha256'], notes['notes/a.md']['ownership']),
                         (2, hashlib.sha256(original).hexdigest(), 'unverified'))
        self.assertNotIn('chain_break', notes['notes/a.md'])
        self.assertEqual((notes['notes/f.md']['writes'], notes['notes/f.md']['chain_break']), (1, True))
        backup = json.loads((self.vault / notes['notes/a.md']['backup']).read_text(encoding='utf-8'))
        self.assertEqual(base64.b64decode(backup['bytes_base64']), original)
        self.assertEqual([notes[s]['reason'] for s in ('notes/b.md', 'notes/c.md', 'notes/d.md')],
                         ['a later row belongs to another writer', 'the note changed after the session wrote it',
                          'the session created this note'])
        self.assertEqual((database.read_bytes(), (self.vault / 'notes/a.md').read_bytes()), before)

    def modified(self, session, names='ab'):
        original = {}
        for name in names:
            source = f'notes/{name}.md'
            self.create(source, 'original', 'seed')
            original[source] = (self.vault / source).read_bytes()
            self.edit_as(source, 'original', 'changed', session)
        return original

    def current(self):
        return {p: p.read_bytes() for p in (self.vault / 'notes').glob('*.md')}

    def apply(self, session, token):
        return log.apply_restore(self.engine, session_key(session), 'claude', 'internal', None, token)

    def test_stale_plan_and_second_write_failure_preserve_current_notes(self):
        self.modified('undo')
        token = self.plan('--session', 'undo')['plan_id']
        originals = self.current()
        rewrite = log._rewrite
        def fail_second(*args):
            if failing.call_count == 2:
                raise OSError('simulated disk error')
            return rewrite(*args)

        with patch.object(log, '_rewrite', side_effect=fail_second) as failing, self.assertRaisesRegex(OSError, 'simulated'):
            self.apply('undo', token)
        self.assertEqual(self.current(), originals)
        src = self.vault / 'notes/a.md'
        src.write_bytes(src.read_bytes() + b'hand edit')
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.apply('undo', token)
        self.assertTrue(src.read_bytes().endswith(b'hand edit'))

    def cut_restore(self, session):
        self.modified(session, 'abc')
        before = self.current()
        token = self.plan('--session', session)['plan_id']
        script = """
import os, sys
sys.path.insert(0, sys.argv[1])
from beyin_v3_sync import SyncEngine
import beyin_v3_writelog as log
engine = SyncEngine(sys.argv[2], sys.argv[3])
original = log._rewrite
def crash(*args):
    original(*args)
    os._exit(71)
log._rewrite = crash
log.apply_restore(engine, sys.argv[5], 'claude', 'internal', None, sys.argv[4])
"""
        result = subprocess.run([sys.executable, '-c', script, str(ROOT / 'template/.claude/scripts'),
                                 self.vault, self.state, token, session_key(session)], cwd=self.vault, timeout=30)
        self.assertEqual(result.returncode, 71)
        self.assertEqual(sum(path.read_bytes() != data for path, data in before.items()), 1)
        return token, before

    def test_a_stuck_rollback_never_reverts_a_note_a_newer_plan_restored(self):
        token, session = self.cut_restore('stuck')
        untouched = sorted(path for path, raw in session.items() if path.read_bytes() == raw)
        self.assertEqual(len(untouched), 2)
        with untouched[0].open('ab') as out:
            out.write(b'hand edit\n')
        hand = untouched[0].read_bytes()
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            self.apply('stuck', token)
        newer = self.plan('--session', 'stuck')['plan_id']
        self.assertEqual(self.plan('--session', 'stuck', '--apply', newer)['status'], 'committed')
        restored = {path: path.read_bytes() for path in session if path != untouched[0]}
        self.assertTrue(all(raw != session[path] for path, raw in restored.items()))
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            self.apply('stuck', token)
        self.assertEqual(untouched[0].read_bytes(), hand)
        self.assertTrue(all(path.read_bytes() == raw for path, raw in restored.items()))

    def test_an_interrupted_plan_blocks_a_newer_plan_over_the_same_notes(self):
        token, session = self.cut_restore('cut')
        mid = self.current()
        newer = self.plan('--session', 'cut')
        self.assertEqual(newer['pending_transactions'], [token])
        with self.assertRaisesRegex(ValueError, 'interrupted plan'):
            self.apply('cut', newer['plan_id'])
        self.assertEqual(self.current(), mid)
        self.assertEqual(self.plan('--session', 'cut', '--apply', token)['status'], 'rolled_back')
        self.assertEqual(self.current(), session)
        fresh = self.plan('--session', 'cut')
        self.assertNotIn('pending_transactions', fresh)
        self.assertEqual(self.plan('--session', 'cut', '--apply', fresh['plan_id'])['status'], 'committed')
        self.assertTrue(all(path.read_bytes() != raw for path, raw in session.items()))

    def test_an_unreadable_restore_journal_blocks_apply(self):
        self.modified('junk', 'a')
        changed = (self.vault / 'notes/a.md').read_bytes()
        folder = self.vault / '.beyin-note-write/session-undo' / ('0' * 64)
        folder.mkdir(parents=True)
        (folder / 'transaction.json').write_bytes(b'{not json')
        plan = self.plan('--session', 'junk')
        self.assertEqual(plan['pending_transactions'], ['0' * 64])
        with self.assertRaisesRegex(ValueError, 'interrupted plan'):
            self.apply('junk', plan['plan_id'])
        self.assertEqual((self.vault / 'notes/a.md').read_bytes(), changed)

    def test_a_note_conflict_during_rollback_keeps_the_note_pending(self):
        from beyin_v3_notes import NotePartialWrite
        self.modified('conflict')
        token = self.plan('--session', 'conflict')['plan_id']
        rewrite = log._rewrite
        calls = []
        def fail(*args):
            calls.append(args[1])
            if len(calls) == 2:
                raise OSError('simulated disk error')
            if len(calls) == 3:
                raise NotePartialWrite({}, OSError('verify'))
            return rewrite(*args)
        with patch.object(log, '_rewrite', side_effect=fail), self.assertRaisesRegex(ValueError, 'rollback preserved'):
            self.apply('conflict', token)
        journal = json.loads((self.vault / '.beyin-note-write/session-undo' / token / 'transaction.json').read_bytes())
        self.assertEqual((journal['status'], journal['remaining']), ('pending', [calls[0]]))

    def test_reviewed_plan_restores_two_notes_and_archives_created_note(self):
        before = self.modified('apply-session')
        self.create('notes/new.md', 'session creation', 'apply-session')
        created_bytes = (self.vault / 'notes/new.md').read_bytes()
        plan = self.plan('--session', 'apply-session', '--plan')
        result = self.plan('--session', 'apply-session', '--apply', plan['plan_id'])
        self.assertTrue(result['applied'])
        self.assertFalse((self.vault / 'notes/new.md').exists())
        self.assertEqual((self.vault / result['archived'][0]['archive']).read_bytes(), created_bytes)
        engine = self.engine
        with engine.store._connect() as db:
            for source, raw in before.items():
                self.assertEqual((self.vault / source).read_bytes(), raw)
                rid, = db.execute('SELECT id FROM markdown_sources WHERE source=?', (source,)).fetchone()
                versions = engine.store.history(rid, 'internal')
                self.assertGreaterEqual(len(versions), 3)
                self.assertEqual(versions[-1]['record']['source_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.plan('--session', 'apply-session', '--apply', plan['plan_id'])['status'], 'already_applied')

    def test_a_session_can_undo_again_after_its_own_undo(self):
        before, session = self.modified('again', 'a'), ('--session', 'again')
        self.create('notes/new.md', 'created', 'again')
        for attempt in ('changed', 'changed', 'something else'):  # the same edit twice is still a new one
            with self.subTest(attempt=attempt):
                if not (self.vault / 'notes/new.md').exists():
                    self.assertEqual([n['action'] for n in self.plan(*session)['notes']], ['already_at_target'])
                    self.edit_as('notes/a.md', 'original', attempt, 'again')
                    self.create('notes/new.md', 'created', 'again')
                plan = self.plan(*session)
                self.assertEqual({row['source']: row['action'] for row in plan['apply_actions']},
                                 {'notes/a.md': 'restore', 'notes/new.md': 'archive'})
                self.assertEqual(self.plan(*session, '--apply', plan['plan_id'])['status'], 'committed')
                self.assertEqual({path.relative_to(self.vault).as_posix(): raw for path, raw in self.current().items()}, before)

    def test_undo_chain_stops_at_a_previous_private_record_with_the_same_writer(self):
        source = 'notes/replaced.md'
        self.create(source, 'former', 'same-writer', metadata=dict(id='former', visibility='private'))
        raw = (self.vault / source).read_bytes().decode('utf-8')
        self.edit_as(source, raw, render({'id': 'current', 'visibility': 'internal'}, 'current body\n'),
                     'same-writer')
        note, = self.plan('--session', 'same-writer')['notes']
        self.assertEqual((note['writes'], note['action']), (1, 'skip'))
        self.assertNotIn('target_sha256', note)
        self.assertNotIn('chain_break', note)

    def test_an_edit_during_a_later_backup_lookup_invalidates_an_earlier_candidate(self):
        first, second = sorted(self.modified('undo-s'), key=log.source_key)
        backup = log._backup

        def change_first_note(vault, source, sha256, allowed):
            if source == second:
                path = vault / first
                path.write_bytes(path.read_bytes().replace(b'changed', b'hand edit'))
            return backup(vault, source, sha256, allowed)

        with patch.object(log, '_backup', side_effect=change_first_note):
            plan = log.undo_plan(self.engine.store, self.vault, session_key('undo-s'))
        self.assertEqual(plan['notes'][0],
                         {'action': 'skip', 'reason': 'a note changed while the plan was made'})
        self.assertEqual(plan['notes'][1]['action'], 'candidate')

    def test_a_foreign_row_between_own_writes_marks_the_partial_chain(self):
        source = 'notes/intervening.md'
        self.create(source, 'zero', 'other')
        self.edit_as(source, 'zero', 'one', 'undo-s')
        self.edit_as(source, 'one', 'two', 'other')
        foreign_version = (self.vault / source).read_bytes()
        self.edit_as(source, 'two', 'three', 'undo-s')
        note, = self.plan('--session', 'undo-s')['notes']
        self.assertEqual((note['action'], note['writes'], note['chain_break']), ('candidate', 1, True))
        self.assertEqual(note['target_sha256'], hashlib.sha256(foreign_version).hexdigest())

    def test_bytes_before_that_the_index_never_held_are_not_offered(self):
        self.create('notes/u.md', 'base', 'undo-t')
        note = self.vault / 'notes/u.md'
        note.write_bytes(note.read_bytes().replace(b'base', b'unindexed'))  # a save no sync has seen
        self.edit_as('notes/u.md', 'unindexed', 'mine', 'undo-s')
        row, = self.run_cli('session-writes', None, '--session', 'undo-s')['writes']
        self.assertIsNone(row['before_sha256'])
        plan = {n['source']: n for n in self.plan('--session', 'undo-s')['notes']}['notes/u.md']
        self.assertEqual((plan['action'], plan['reason']),
                         ('skip', 'the bytes before the session are not a retained revision of this note'))
        self.assertNotIn('target_sha256', plan)
        self.assertNotIn('backup', plan)

    def test_a_write_back_to_the_old_bytes_and_a_task_write_are_not_offered(self):
        self.create('notes/e.md', 'same', 'undo-t')
        self.edit_as('notes/e.md', 'same', 'other', 'undo-s')
        self.edit_as('notes/e.md', 'other', 'same', 'undo-s')
        self.run_cli('task-create', {'source': 'tasks/t.md', 'text': '# T\n',
                                     'metadata': {'id': 't-undo', 'status': 'active', 'owner': 'synthetic'}}, session='undo-t')
        self.run_cli('task-update', {'id': 't-undo', 'expected_revision': 1, 'changes': {'status': 'done'}}, session='undo-s')
        notes = {n['source']: n for n in self.plan('--session-key', session_key('undo-s'))['notes']}
        self.assertEqual(notes['notes/e.md']['action'], 'already_at_target')
        self.assertEqual((notes['tasks/t.md']['action'], notes['tasks/t.md']['reason']),
                         ('skip', 'no byte-exact backup of the bytes before the session that the audience may see'))

    def test_session_flag_accepts_24hex_hook_key_and_keeps_matching_env_id_raw(self):
        self.create('notes/h.md', 'before', 'seed')
        self.edit_as('notes/h.md', 'before', 'after', 'raw-hook-session')
        hook_key = session_key('raw-hook-session')
        by_key = self.plan('--session-key', hook_key)
        by_session = self.plan('--session', hook_key)
        self.assertEqual(by_session, by_key)
        self.assertEqual([n['source'] for n in by_session['notes']], ['notes/h.md'])
        self.assertIn('plan_id', by_session)
        applied = self.plan('--session', hook_key, '--apply', by_session['plan_id'])
        self.assertEqual((applied['status'], applied['restored']), ('committed', ['notes/h.md']))
        self.assertTrue((self.vault / 'notes/h.md').read_bytes().rstrip().endswith(b'before'))

        # A raw 24-hex client session matching the active environment variable is still hashed as raw.
        raw_hex = '2b' * 12
        self.create('notes/rawhex.md', 'initial', 'seed')
        self.edit_as('notes/rawhex.md', 'initial', 'edited', raw_hex)
        for client in ((), ('--client', 'claude')):
            raw_plan = self.plan('--session', raw_hex, *client, '--plan', session=raw_hex)
            self.assertEqual([n['source'] for n in raw_plan['notes']], ['notes/rawhex.md'])
            self.assertEqual(raw_plan['session'], session_key(raw_hex))

    def test_undo_plan_matches_omp_and_pi_rows_via_log_clients(self):
        # Case 1: OMP CLI write logged under harness='pi' (PI_SESSION_ID exported in OMP shell).
        self.create('notes/omp-note.md', 'v1', 'seed')
        self.edit_as('notes/omp-note.md', 'v1', 'v2', 'omp-one')
        key = session_key('omp-one')
        with self.log() as db, db:
            db.execute("UPDATE write_log SET harness='pi' WHERE session=? AND source=?",
                       (key, log.source_key('notes/omp-note.md')))
        omp_plan = log.undo_plan(self.engine.store, self.vault, key, client='omp')
        self.assertEqual([(n['source'], n['action']) for n in omp_plan['notes']],
                         [('notes/omp-note.md', 'candidate')])
        self.assertEqual(log.undo_plan(self.engine.store, self.vault, key, client='claude')['notes'], [])

        # Case 2: Same OMP session wrote both an 'omp' row and a later 'pi' row on the same note.
        self.edit_as('notes/omp-note.md', 'v2', 'v3', 'omp-one')
        with self.log() as db, db:
            last_id = db.execute('SELECT MAX(rowid) FROM write_log WHERE session=?', (key,)).fetchone()[0]
            first_id = db.execute('SELECT MIN(rowid) FROM write_log WHERE session=?', (key,)).fetchone()[0]
            db.execute("UPDATE write_log SET harness='omp' WHERE rowid=?", (first_id,))
            db.execute("UPDATE write_log SET harness='pi' WHERE rowid=?", (last_id,))
        both_omp = log.undo_plan(self.engine.store, self.vault, key, client='omp')
        self.assertEqual([(n['source'], n['action'], n['writes']) for n in both_omp['notes']],
                         [('notes/omp-note.md', 'candidate', 2)])
        both_auto = log.undo_plan(self.engine.store, self.vault, key, client=None)
        self.assertEqual(both_auto['client'], 'omp')
        self.assertEqual([(n['source'], n['action'], n['writes']) for n in both_auto['notes']],
                         [('notes/omp-note.md', 'candidate', 2)])

        # Case 3: 'pi' does not claim 'omp' rows; mixed 'claude' + 'pi' still requires --client.
        pi_plan = log.undo_plan(self.engine.store, self.vault, key, client='pi')
        self.assertEqual([(n['source'], n['action'], n['writes']) for n in pi_plan['notes']],
                         [('notes/omp-note.md', 'candidate', 1)])
        with self.log() as db, db:
            db.execute("UPDATE write_log SET harness='claude' WHERE rowid=?", (first_id,))
        with self.assertRaisesRegex(ValueError, 'several clients'):
            log.undo_plan(self.engine.store, self.vault, key, client=None)


class ReceiptEvidenceTest(LogCase):
    """Receipt evidence from the write log (#967, part 5): derived at read time, never stored."""

    def receipt(self, event_id, refs, session, *, cwd=None):
        request = dict(event_id=event_id, summary='synthetic work', refs=refs)
        return self.run_cli('receipt', request, '--harness', 'claude', session=session, cwd=cwd)

    def test_explicit_outside_work_is_its_own_category_without_vault_edits(self):
        from beyin_v3_writelog import receipt_evidence_for, snapshot_status
        from beyin_v3_projections import recent_receipts
        from beyin_v3_recap import source_filter
        engine = self.engine
        args = ('external-case', 'Reviewed a remote report', [], 'claude')
        result = engine.receipt(*args, evidence='none', reason='Remote report')
        self.assertEqual(receipt_evidence_for(engine, self.vault, result['source'])['status'], 'external')
        with engine.store._connect() as db:
            shown = recent_receipts(db, vault=self.vault, source_allowed=source_filter(self.vault, self.state),
                                    evidence_status=lambda event: snapshot_status(engine.store, event))
        self.assertEqual(shown['items'][0]['refs'], [])
        self.assertEqual(shown['items'][0]['write_evidence'], 'external')
        self.assertIn('Remote report', shown['items'][0]['summary'])
        with self.assertRaises(ValueError):
            engine.receipt(*args, evidence='none', reason='')

    def test_external_receipt_evidence_stays_in_the_original_project_on_replay(self):
        project = self.root / 'project'
        project.mkdir()
        self.create('notes/local.md', 'inside', 'shared')
        self.create('notes/external.md', 'outside', 'shared', cwd=project)
        refs = ['notes/local.md', 'notes/external.md']
        for cwd in (project, self.vault):
            result = self.receipt('cross-project', refs, 'shared', cwd=cwd)
            self.assertEqual(result['evidence']['refs'], {refs[0]: 'no_row', refs[1]: 'written'})

    def test_the_issue_acceptance_cases(self):
        for name in ('a', 'b', 'c'):
            self.create(f'notes/{name}.md', 'base', 'ev-other')
        self.edit_as('notes/a.md', 'base', 'changed', 'ev-s')
        from v3_update_test import load
        entry = load(ROOT / 'scripts/beyin_entry.py', 'log_entry')
        for event, names, expected in [('one', 'a', 'verified'), ('two', 'b', 'claim_only'),
                                       ('three', 'ac', 'partial'), ('repeat', 'aa', 'verified')]:
            refs = [f'notes/{name}.md' for name in names]
            result = self.receipt(event, refs, 'ev-s')
            self.assertEqual((result['status'], result['evidence']['status']), ('succeeded', expected))
            message = entry.human_result(result, 'receipt')
            self.assertIn('Kayıt kanıtı: ' + expected, message)
            self.assertEqual('Uyarı' in message, expected != 'verified')
            statuses = {ref: ('written' if ref == 'notes/a.md' else 'no_row') for ref in refs}
            self.assertEqual(result['evidence']['refs'], statuses)
            self.assertNotIn('evidence', (self.vault / result['source']).read_text(encoding='utf-8'))

    def test_a_name_in_two_unicode_forms_is_never_guessed(self):
        import beyin_v3_hook as hook
        composed, split = (unicodedata.normalize(form, 'Bahçe Düzeni.md') for form in ('NFC', 'NFD'))
        half = 'Bahc\u0327e Düzeni.md'  # a third spelling of the same letters

        def stored(typed, *names):
            listing = patch.object(hook.os, 'scandir')
            with listing as scandir:
                scandir.return_value.__enter__.return_value = [SimpleNamespace(name=name) for name in names]
                found = hook._stored_editor_path(self.vault, (typed,))
            return found and found.as_posix()
        self.assertEqual(stored(composed, split, 'duz.md'), split)
        self.assertEqual(stored(composed, split, composed), composed)  # two files on Linux: the exact one
        self.assertIsNone(stored(composed, split, half))
        self.assertIsNone(stored(composed.upper(), composed))  # letter case is not folded
        # A receipt's name counts for the indexed spelling only when both open one file.
        (self.vault / split).write_bytes(b'# Not\n')
        same = (self.vault / composed).exists()
        self.assertEqual(log._stored_form({split, 'duz.md'}, self.vault, composed), split if same else None)
        self.assertIsNone(log._stored_form({split}, self.vault, composed.upper()))
        self.assertIsNone(log._stored_form({split}, self.vault / 'yok', composed))

    def test_edits_and_replay_cannot_move_the_accepted_cutoff_or_owner(self):
        from datetime import datetime, timezone
        from beyin_v3_hook import receipt_context
        refs = ['notes/after.md']
        self.create(refs[0], 'initial', 'seed')
        self.create('notes/f.md', 'mine', 'writer')
        first = self.receipt('accepted-first', refs, 'writer')
        self.assertEqual(first['evidence']['status'], 'claim_only')
        self.edit_as(refs[0], 'initial', 'later', 'writer')
        event = self.engine._receipt_event(first['source'])
        self.assertEqual(log.receipt_evidence(self.engine.store, self.vault, event)['status'], 'claim_only')
        self.assertIn('claim_only', receipt_context(self.vault, self.state))
        for field, value in [('created_at', datetime.now(timezone.utc).isoformat()), ('refs', ['notes/f.md']),
                             ('session', session_key('another-session')), ('harness', 'pi'), ('summary', 'different claim')]:
            with self.subTest(field=field):
                altered = dict(event, **{field: value})
                self.assertEqual(log.receipt_evidence(self.engine.store, self.vault, altered)['status'], 'unknown')
        self.edit_as(refs[0], 'later', 'other', 'ev-b')
        self.assertEqual(self.receipt('accepted-first', refs, 'ev-b')['evidence']['status'], 'claim_only')

    def test_receipt_evidence_queries_write_log_in_batches_of_500_sources(self):
        from contextlib import contextmanager
        refs = [f'notes/b{i}.md' for i in range(505)]
        for ref in refs[:2]:
            self.create(ref, f'body {ref}', 'writer')
        notes_dir = self.vault / 'notes'
        for ref in refs[2:]:
            (self.vault / ref).write_text(f'body {ref}\n', encoding='utf-8')
        self.engine.sync()
        receipt = self.receipt('batch-505', refs, 'writer')
        event = self.engine._receipt_event(receipt['source'])
        queries = []
        real_connect = log.connect_log

        @contextmanager
        def counting_connect(*args, **kwargs):
            with real_connect(*args, **kwargs) as db:
                class Proxy:
                    def execute(self, sql, params=()):
                        if 'FROM write_log' in sql:
                            queries.append((sql, len(params)))
                        return db.execute(sql, params)
                yield Proxy() if db is not None else None

        with patch.object(log, 'connect_log', counting_connect):
            evidence = log.receipt_evidence(self.engine.store, self.vault, event)
        self.assertEqual(evidence['status'], 'partial')
        self.assertEqual((evidence['refs'][refs[0]], evidence['refs'][refs[-1]]), ('written', 'no_row'))
        self.assertEqual(len(queries), 2)

    def test_a_restored_receipt_cannot_certify_its_own_clock(self):
        from beyin_v3_sync import parse
        self.create('notes/restored.md', 'sample', 'writer')
        first = self.receipt('restored', ['notes/restored.md'], 'writer')
        self.assertEqual(first['evidence']['status'], 'verified')
        path = self.vault / first['source']
        metadata, body = parse(path.read_text(encoding='utf-8'))
        self.assertEqual(set(metadata), {'kind', 'event_id', 'harness', 'refs', 'visibility', 'created_at', 'session'})
        metadata.update(created_at='2099-01-01T00:00:00+00:00')
        path.write_bytes(render(metadata, body).encode('utf-8'))
        with self.connect() as db:
            db.execute("DELETE FROM receipts WHERE id='restored'")
            db.commit()
        # Adoption on replay reproduces a receipt arriving from another device.
        replay = self.receipt('restored', ['notes/restored.md'], 'writer')
        self.assertEqual(replay['status'], 'succeeded')
        self.assertEqual(replay['evidence']['status'], 'unknown')
        self.assertNotIn('refs', replay['evidence'])

    def test_a_private_ref_gives_unknown_with_no_detail(self):
        self.create('notes/p.md', 'base', 'ev-s', metadata=dict(visibility='private'))
        result = self.receipt('ev-p', ['notes/p.md'], 'ev-s')
        evidence = result['evidence']
        from v3_update_test import load
        entry = load(ROOT / 'scripts/beyin_entry.py', 'log_entry')
        self.assertIn('Uyarı: Kayıt kanıtı: unknown', entry.human_result(result, 'receipt'))
        self.assertEqual(evidence['status'], 'unknown')
        self.assertNotIn('refs', evidence)


class CheckpointTouchedTest(LogCase):
    """`checkpoint` lists the notes this session changed, from the write log (#968 item 4, part 6)."""

    def checkpoint(self, session, *flags, cwd=None, request=None):
        done = self.process('checkpoint', '--harness', 'claude', *flags, request=request or {}, session=session, cwd=cwd)
        self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_the_issue_acceptance_case_and_what_stays_out(self):
        for name in ('a', 'b', 'c'):
            self.create(f'notes/{name}.md', 'base', 'tc-other')
        self.edit_as('notes/a.md', 'base', 'fixed', 'tc-s')       # the goal: fix A
        self.edit_as('notes/b.md', 'base', 'also', 'tc-s')        # B changed too
        self.create('notes/hidden.md', 'x', 'tc-s', metadata=dict(visibility='private'))
        result = self.checkpoint('tc-s')
        self.assertEqual(result['touched']['status'], 'logged_so_far')
        self.assertEqual([(n['source'], n['kinds']) for n in result['touched']['notes']],
                         [('notes/a.md', ['cli']), ('notes/b.md', ['cli'])])
        self.assertNotIn('notes/c.md', json.dumps(result))
        self.assertNotIn('touched', self.checkpoint('tc-s', '--dry-run'))
        from v3_update_test import load
        entry = load(ROOT / 'scripts/beyin_entry.py', 'checkpoint_entry')
        human = entry.human_result(dict(result, evidence={'status': 'partial'}), 'checkpoint', None)
        for word in ('Bu oturumda değişen notlar', 'notes/a.md', 'notes/b.md', 'partial'):
            self.assertIn(word, human)

    def test_checkpoint_uses_the_write_log_key_for_raw_and_external_sessions(self):
        for raw in ('raw-session', '1a' * 12):
            source = f'notes/{raw}.md'
            self.create(source, 'sample', raw)
            result = self.checkpoint(raw, '--session', raw)
            self.assertEqual([item['source'] for item in result['touched']['notes']], [source])

        project = self.root / 'project'
        project.mkdir()
        source = 'notes/outside.md'
        self.create(source, 'sample', 'raw-session', cwd=project)
        namespaced = json.dumps([str(project.resolve()), 'raw-session'])
        self.assertEqual(self.rows()[-1][0], session_key(namespaced))
        for flags in ((), ('--session', 'raw-session')):
            with self.subTest(flags=flags):
                request = dict(receipt=dict(event_id='checkpoint' + str(len(flags)), summary='updated', refs=[source]))
                result = self.checkpoint('raw-session', *flags, cwd=project, request=request)
                self.assertEqual(result['evidence']['status'], 'verified')
                self.assertEqual(result['touched']['notes'], [{'source': source, 'kinds': ['cli']}])

    def test_scoped_session_treats_different_spellings_of_same_vault_as_in_vault(self):
        from beyin_v3_writelog import scoped_session, session_key
        sub = self.vault / 'notes'
        sub.mkdir(parents=True, exist_ok=True)
        outside = self.root / 'outside-project'
        outside.mkdir(parents=True, exist_ok=True)
        expected_key = session_key('sess-1', vault=self.vault, cwd=sub)
        self.assertEqual(scoped_session('sess-1', vault=self.vault, cwd=sub), 'sess-1')
        self.assertNotEqual(scoped_session('sess-1', vault=self.vault, cwd=outside), 'sess-1')
        if os.name == 'nt':
            unc_vault = '\\\\?\\' + str(self.vault.resolve())
            self.assertEqual(scoped_session('sess-1', vault=unc_vault, cwd=sub), 'sess-1')
            self.assertEqual(session_key('sess-1', vault=unc_vault, cwd=sub), expected_key)
        # Cross-platform identity check when resolve() returns distinct spellings for the same directory.
        real_resolve = Path.resolve
        alias_vault = self.root / 'vault-alias'
        alias_vault.mkdir(exist_ok=True)
        vault_stat = os.stat(self.vault)

        def fake_resolve(path, *args, **kwargs):
            return Path('/fake-other-spelling') if path == alias_vault else real_resolve(path, *args, **kwargs)

        real_stat = os.stat

        def fake_stat(path, *args, **kwargs):
            return vault_stat if str(path) in ('/fake-other-spelling', '\\fake-other-spelling') else real_stat(path, *args, **kwargs)

        with patch.object(Path, 'resolve', fake_resolve), patch.object(os, 'stat', fake_stat):
            self.assertEqual(scoped_session('sess-1', vault=alias_vault, cwd=sub), 'sess-1')
            self.assertEqual(session_key('sess-1', vault=alias_vault, cwd=sub), expected_key)
            self.assertNotEqual(scoped_session('sess-1', vault=alias_vault, cwd=outside), 'sess-1')


if __name__ == '__main__':
    unittest.main()
