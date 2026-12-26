"""Write log: which client session wrote which note revision, and what reads it: session-writes, session-undo,
receipt evidence and checkpoint (#771 item 4, #966-#968)."""
import base64
from contextlib import closing
from datetime import datetime, timezone
from functools import partial
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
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
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.append(str(ROOT / 'scripts'))  # last: its beyin_v3 is the command line, not the runtime
import beyin_entry
import beyin_v3_hook
import beyin_v3_notes
import beyin_v3_sync
from beyin_v3_sync import SyncEngine, parse, render
from beyin_v3_retention import compact, maintain, prune_write_log
import beyin_v3_writelog as write_log
from v3_in_process import as_text, run_here
from v3_package_helpers import clean_environ, inherited_env, run_python

# Applies a reviewed plan and dies like a killed process after the given number of restore writes.
CRASH = """
import os, sys
sys.path.insert(0, sys.argv[1])
from beyin_v3_sync import SyncEngine
import beyin_v3_writelog as log
engine = SyncEngine(sys.argv[2], sys.argv[3])
original, after, calls = log._rewrite, int(sys.argv[6]), []
def crash(*args):
    original(*args)
    calls.append(1)
    if len(calls) == after:
        os._exit(71)
log._rewrite = crash
log.apply_restore(engine, log.session_key(sys.argv[5]), 'claude', 'internal', None, sys.argv[4])
"""


def key(text):
    """What the log keeps of a session ID or a note path."""
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:24]


def source_cli():
    """scripts/beyin_v3.py in this process, under a name apart from the runtime's beyin_v3 module."""
    spec = spec_from_file_location('write_log_source_cli', ROOT / 'scripts/beyin_v3.py')
    cli = module_from_spec(spec)
    spec.loader.exec_module(cli)
    return cli


def damage_log_page(state):
    """Cut the log file halfway through the write_log table's root page, as a torn write would."""
    database = state / 'writes.sqlite3'
    with closing(sqlite3.connect(database)) as db:
        page, = db.execute("SELECT rootpage FROM sqlite_master WHERE name='write_log'").fetchone()
        size, = db.execute('PRAGMA page_size').fetchone()
    with database.open('r+b') as file:
        file.truncate((page - 1) * size + size // 2)


class WriteLogCase(unittest.TestCase):
    start = staticmethod(run_here)  # a test about the process itself takes run_python

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.temp.name) / 'state'
        SyncEngine(self.vault, self.state).store.close()

    def process(self, *args, request=None, session=None, extra_env=None, cwd=None, state=None):
        env = inherited_env(**(extra_env or {}))
        if session:
            env['CLAUDE_CODE_SESSION_ID'] = session
        args = ['--vault', self.vault, '--state', state or self.state, *args]
        if request is not None:
            args += ['--file', '-']
        return as_text(self.start(ROOT / 'scripts/beyin_v3.py', args, cwd or self.vault, env, payload=request))

    def cli(self, *args, **options):
        done = self.process(*args, **options)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def refused(self, *args, **options):
        done = self.process(*args, **options)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def create(self, source, text, session=None, metadata=None, **options):
        request = dict({'source': source, 'text': text}, **({'metadata': metadata} if metadata else {}))
        return self.cli('note-create', request=request, session=session, **options)

    def edit(self, source, old, new, session, **options):
        request = {'source': source, 'expected_sha256': self.digest(source), 'edits': [{'old': old, 'new': new}]}
        return self.cli('note-edit', request=request, session=session, **options)

    def sync(self):
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.store.close()

    def engine(self):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        return engine

    def manifest(self):
        return {path: (path.stat().st_size, path.stat().st_mtime_ns)
                for root in (self.vault, self.state) for path in (root, *root.rglob('*'))}

    def outside_project(self):
        project = Path(self.temp.name) / 'project'
        project.mkdir()
        return project

    def connect(self):
        return closing(sqlite3.connect(self.state / 'memory.sqlite3'))

    def log(self):
        """The write log has its own database, apart from the memory index."""
        return closing(sqlite3.connect(self.state / 'writes.sqlite3'))

    def rows(self):
        with self.log() as db:
            return db.execute('SELECT session, harness, kind, source, before_sha256, after_sha256 FROM write_log '
                              'ORDER BY rowid').fetchall()

    def digest(self, source):
        return hashlib.sha256((self.vault / source).read_bytes()).hexdigest()


class WriteLogTest(WriteLogCase):
    def test_unattributed_engine_does_not_accumulate_write_history(self):
        engine = self.engine()
        engine.note_create('notes/standalone.md', 'example')
        self.assertFalse(engine.writes)

    def test_cli_writes_are_logged_per_session_with_the_written_revision(self):
        self.create('notes/a.md', 'first body', 'session-one')
        expected = self.digest('notes/a.md')
        self.edit('notes/a.md', 'first body', 'second body', 'session-two')
        # Each row is the writer's own fact: the bytes it found and the bytes it wrote.
        self.assertEqual(self.rows(), [
            (key('session-one'), 'claude', 'cli', key('notes/a.md'), None, expected),
            (key('session-two'), 'claude', 'cli', key('notes/a.md'), expected, self.digest('notes/a.md'))])

    def test_no_session_writes_no_row_and_the_table_holds_no_path_or_text(self):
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
        with self.log() as db:
            columns = [row[1] for row in db.execute('PRAGMA table_info(write_log)')]
        self.assertEqual(columns, ['operation', 'ordinal', 'session', 'harness', 'at', 'kind', 'source',
                                   'before_sha256', 'after_sha256'])

    def test_a_keyed_replay_from_another_session_claims_nothing(self):
        request = {'source': 'notes/d.md', 'text': 'keyed body', 'idempotency_key': 'one-key'}
        self.cli('note-create', request=request, session='session-first')
        replay = self.cli('note-create', request=request, session='session-replay')
        self.assertIs(replay.get('idempotent'), True)
        self.assertEqual([r[0] for r in self.rows()], [key('session-first')])

    def test_a_write_from_an_external_project_uses_the_bridge_session_namespace(self):
        project = self.outside_project()
        self.create('notes/x.md', 'project body', 'bridge-session', cwd=project)
        namespaced = json.dumps([str(project.resolve()), 'bridge-session'])
        self.assertEqual([r[0] for r in self.rows()], [key(namespaced)])

    def test_a_client_inside_another_clients_shell_writes_no_row(self):
        self.create('notes/n.md', 'nested body', 'outer-claude', extra_env={'PI_SESSION_ID': 'inner-pi'})
        for env_var in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID'):
            self.create('notes/' + env_var + '.md', 'nested',
                        extra_env={env_var: 'outer', 'ANTIGRAVITY_CONVERSATION_ID': 'inner'})
        self.create('notes/m.md', 'pi body', extra_env={'PI_SESSION_ID': 'only-pi'})
        self.assertEqual([(r[0], r[1]) for r in self.rows()], [(key('only-pi'), 'pi')])

    def test_antigravity_cli_writes_are_logged_and_verify_receipt(self):
        self.start = run_python
        own = dict(extra_env={'ANTIGRAVITY_CONVERSATION_ID': 'only-antigravity'})
        self.create('notes/ag.md', 'first ag body', **own)
        first_sha = self.digest('notes/ag.md')
        self.edit('notes/ag.md', 'first ag body', 'second ag body', None, **own)
        self.assertEqual(self.rows(), [
            (key('only-antigravity'), 'antigravity', 'cli', key('notes/ag.md'), None, first_sha),
            (key('only-antigravity'), 'antigravity', 'cli', key('notes/ag.md'), first_sha,
             self.digest('notes/ag.md')),
        ])
        writes = self.cli('session-writes', '--harness', 'antigravity', **own)['writes']
        self.assertEqual([(w['source'], w['harness'], w['kind']) for w in writes],
                         [('notes/ag.md', 'antigravity', 'cli'), ('notes/ag.md', 'antigravity', 'cli')])
        receipt = self.cli('receipt', '--harness', 'antigravity', **own, request={
            'event_id': 'ag-cli-ev', 'summary': 'synthetic ag cli write', 'refs': ['notes/ag.md']})
        self.assertEqual((receipt['status'], receipt['evidence']['status']), ('succeeded', 'verified'))

    def test_scoped_session_infers_the_client_when_harness_omitted(self):
        project = self.outside_project()
        for variable, harness in (('ANTIGRAVITY_CONVERSATION_ID', 'antigravity'), ('CODEX_THREAD_ID', 'codex'),
                                  ('OPENCODE_SESSION_ID', 'opencode')):
            with self.subTest(harness=harness), clean_environ(**{variable: 'raw'}), \
                    patch('beyin_v3_kapi.read_links', return_value=[]) as links:
                scoped = write_log.scoped_session('raw', self.vault, cwd=project, state=self.state)
                links.assert_called_once_with(self.state, self.vault, harness)
                self.assertEqual(scoped, json.dumps([str(project.resolve()), 'raw']))

    def test_a_keyed_replay_into_a_fresh_state_claims_nothing(self):
        create = {'source': 'notes/k1.md', 'text': 'keyed body', 'idempotency_key': 'create-key'}
        self.cli('note-create', request=create, session='session-first')
        self.create('notes/k2.md', 'keyed body')
        edit = {'source': 'notes/k2.md', 'expected_sha256': self.digest('notes/k2.md'),
                'edits': [{'old': 'keyed body', 'new': 'edited body'}], 'idempotency_key': 'edit-key'}
        self.cli('note-edit', request=edit, session='session-first')
        self.state = Path(self.temp.name) / 'fresh-state'  # a rebuilt state: the replays only index the notes
        SyncEngine(self.vault, self.state).store.close()
        replayed = [self.cli('note-create', request=create, session='session-replay'),
                    self.cli('note-edit', request=edit, session='session-replay')]
        self.assertEqual([r.get('idempotent') for r in replayed], [True, True])
        self.assertFalse((self.state / 'writes.sqlite3').exists())

    def test_task_fields_named_like_result_fields_do_not_change_the_row(self):
        self.start = run_python
        for name, extra in (('sha', {'sha256': 'user value'}), ('replay', {'idempotent': True})):
            self.cli('task-create', request={'source': 'tasks/' + name + '.md', 'text': '# T\n',
                                             'metadata': {'id': 't-' + name, 'status': 'active', 'owner': 'synthetic'}})
            task = self.vault / 'tasks' / (name + '.md')
            head, body = task.read_text(encoding='utf-8')[4:].split('\n---\n', 1)
            # The user adds a frontmatter field outside any client.
            task.write_text('---\n' + json.dumps(dict(json.loads(head), **extra)) + '\n---\n' + body, encoding='utf-8')
            self.sync()
            with self.connect() as db:
                indexed = json.loads(db.execute('SELECT payload FROM records WHERE id=?', ('t-' + name,)).fetchone()[0])
            revision, revision_sha = indexed['revision'], indexed['source_sha256']
            updated = self.cli('task-update', session='task-' + name, request={
                'id': 't-' + name, 'expected_revision': revision, 'changes': {'status': 'done'}})
            self.assertEqual(self.rows()[-1][4:], (revision_sha, updated['source_sha256']))
        self.assertEqual([r[0] for r in self.rows()], [key('task-sha'), key('task-replay')])

    def test_a_homepage_edit_logs_each_write_of_its_page(self):
        self.start = run_python
        (self.vault / 'notes').mkdir(exist_ok=True)
        for i in range(21):
            (self.vault / f'notes/n{i:02d}.md').write_text(render(dict(id=f'n{i:02d}', kind='note', project='p',
                                                                       facts=dict(tarih='12 Kasım')), 'body\n'), encoding='utf-8')
        selections = [dict(source=f'notes/n{i:02d}.md', fields=[dict(field='facts.tarih', label=f'T{i}', editable=True)])
                      for i in range(21)]
        self.cli('homepage-create', request=dict(source='notes/Home.md', expected_sha256=None, title='Home',
                                                 project='p', selections=selections))
        raw = (self.vault / 'notes/Home.md').read_bytes().decode('utf-8')
        result = self.edit('notes/Home.md', raw, raw.replace('12 Kasım', '13 Kasım'), 'home-session')
        rows = self.rows()
        self.assertEqual({(r[0], r[3]) for r in rows}, {(key('home-session'), key('notes/Home.md'))})
        # The edit and each refresh stage of the page: one unbroken chain from the edit to the bytes on disk.
        self.assertEqual(rows[-1][5], result['sha256'])  # the command reports the page after its refreshes
        self.assertEqual([r[4] for r in rows[1:]], [r[5] for r in rows[:-1]])
        self.assertEqual(rows[-1][5], self.digest('notes/Home.md'))
        self.assertGreater(len(rows), 21)
        # The edit the command asked for, then refresh writes that can carry someone else's pending edit.
        with self.log() as db:
            kinds = [k for (k,) in db.execute('SELECT kind FROM write_log ORDER BY rowid')]
        self.assertEqual(kinds, ['cli'] + ['refresh'] * (len(rows) - 1))

    def test_rows_age_out_with_the_event_window_within_the_batch_limit(self):
        self.create('notes/c.md', 'old body', 'session-three')
        self.create('notes/e.md', 'new body', 'session-five')
        with self.log() as db:
            db.execute("UPDATE write_log SET at = at - 31 * 86400 WHERE session = ?", (key('session-three'),))
            self.assertEqual(prune_write_log(db, time.time(), 0), 0)  # a zero budget deletes nothing
            self.assertEqual(prune_write_log(db, time.time(), 500), 1)
            db.commit()
        self.assertEqual([r[0] for r in self.rows()], [key('session-five')])

    def test_each_append_prunes_expired_rows_without_a_worker(self):
        self.create('notes/old.md', 'old', 'old-s')
        with self.log() as db, db:
            db.execute('UPDATE write_log SET at=at-31*86400')
        self.create('notes/new.md', 'new', 'new-s')
        self.assertEqual([row[0] for row in self.rows()], [key('new-s')])

    def test_a_day_with_a_future_date_keeps_the_log(self):
        # A clock one year ahead for a day; session-undo and receipt evidence read these rows.
        engine = self.engine()
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/a.md').write_text('A', encoding='utf-8')
        now = time.time()

        def write(name, at):
            with patch.object(time, 'time', lambda: at):
                engine.log_writes([(name, 0, key('s'), 'claude', at, 'cli', key('notes/a.md'), None, 'b' * 64)])
            write_log.remember_receipt(engine.store, {'event_id': name, 'refs': ['notes/a.md'], 'harness': 'claude',
                                                      'summary': name}, key('s'), at)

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


    def in_this_process(self, command, request, session):
        """The command where a test can make one step of it fail."""
        path = Path(self.temp.name) / 'request.json'
        path.write_text(json.dumps(request), encoding='utf-8')
        with clean_environ(CLAUDE_CODE_SESSION_ID=session):
            return source_cli().main(['--vault', str(self.vault), '--state', str(self.state), command,
                                      '--file', str(path)], return_result=True)

    def test_a_source_replaced_before_a_later_failure_is_still_logged(self):
        source = 'notes/partial.md'
        with patch.object(beyin_v3_notes, '_fsync_parent', side_effect=OSError('after replace')):
            result, code = self.in_this_process(
                'note-edit', {'source': source, 'expected_sha256': None, 'content': 'replacement'}, 'partial-s')
        self.assertEqual((code, result['error']), (2, 'NotePartialWrite'))
        self.assertEqual((self.vault / source).read_bytes(), b'replacement')
        # This process runs outside the vault: a namespaced key.
        self.assertEqual([row[:3] for row in self.rows()],
                         [(write_log.session_key('partial-s', self.vault), 'claude', 'cli')])

    def test_task_publication_is_logged_before_parent_directory_flush(self):
        source = 'tasks/partial.md'
        with patch.object(beyin_v3_sync, '_fsync_parent', side_effect=OSError('after publication')):
            _, code = self.in_this_process('task-create', {
                'source': source, 'text': 'synthetic task',
                'metadata': {'id': 'partial', 'owner': 'local', 'project': 'test', 'status': 'inbox'}}, 'task-writer')
        self.assertEqual(code, 1)
        row, = self.rows()
        self.assertEqual(row[1:], ('claude', 'cli', key(source), None, self.digest(source)))

    def test_a_damaged_or_blocked_log_costs_no_write_and_leaves_the_index_whole(self):
        self.create('notes/seed.md', 'seed', 'seed-s')
        damage_log_page(self.state)
        self.create('notes/after.md', 'survives', 'after-s')
        receipt = self.cli('receipt', session='after-s', request={
            'event_id': 'damaged-log', 'summary': 'synthetic', 'refs': ['notes/after.md']})
        self.assertEqual((receipt['status'], receipt['evidence']['status']), ('succeeded', 'unknown'))
        self.assertIn(b'survives', (self.vault / 'notes/after.md').read_bytes())
        before = self.manifest()
        result = self.cli('session-writes', '--session', 'after-s')
        self.assertEqual((result['log'], result['writes']), ('unavailable', []))
        self.process('session-undo', '--session', 'after-s')
        self.assertEqual(before, self.manifest())
        engine = self.engine()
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
        engine = self.engine()
        self.assertEqual(compact(engine.store, dry_run=True)['write_log_prunable'], 1)
        self.assertEqual(maintain(engine.store)['write_log_removed'], 1)
        self.assertEqual(self.rows(), [])

    def test_an_unknown_working_directory_costs_no_receipt(self):
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'gone-s'}), \
                patch.object(Path, 'cwd', side_effect=FileNotFoundError('removed')):
            self.assertIsNone(source_cli().write_log_session(self.vault, 'claude', None))


class EditorWriteLogTest(WriteLogCase):
    hook = beyin_v3_hook

    def setUp(self):
        super().setUp()
        (self.vault / 'notes').mkdir()

    def write(self, rel, text, session):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))  # exact bytes on every platform
        self.hook.enqueue_event(self.vault, self.state, {
            'hook_event_name': 'PostToolUse', 'session_id': session, 'cwd': str(self.vault),
            'tool_name': 'Write', 'tool_input': {'file_path': str(path), 'content': text}}, 'claude')

    def facts(self):
        if not (self.state / 'writes.sqlite3').exists():
            return []
        with self.log() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='write_log'").fetchone():
                return []
            return db.execute("SELECT session, harness, source, after_sha256 FROM write_log WHERE kind='editor' "
                              'ORDER BY at').fetchall()

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_malformed_editor_facts_do_not_enter_the_log_or_cost_good_rows(self):
        self.write('notes/valid.md', 'good', 'editor-s')
        entry, = self.queued()
        entry['delivery'] = 'a' * 64
        broken = dict(entry, at='broken')
        entry['writes'].insert(0, {'source': 'private title', 'sha256': 'secret text'})
        self.hook.record_editor_writes(self.engine(), [broken, entry])
        self.assertEqual(self.facts(), [(key('editor-s'), 'claude', key('notes/valid.md'),
                                         hashlib.sha256(b'good').hexdigest())])

    def test_an_editor_observation_requires_a_session_identity(self):
        path = self.vault / 'notes/anonymous.md'
        path.write_bytes(b'example')
        for raw in (None, 'unknown', ''):
            self.hook.enqueue_event(self.vault, self.state, {
                'hook_event_name': 'PostToolUse', 'tool_name': 'Write', 'session_id': raw,
                'cwd': str(self.vault), 'tool_input': {'file_path': str(path)}}, 'claude')
        self.assertTrue(all('writes' not in item for item in self.queued()))

    def test_directory_symlink_cannot_bypass_the_scan_rules(self):
        self.write('notes/real.md', 'sample', 'editor-s')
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

    def test_queue_entry_holds_a_path_key_and_a_hash_but_no_path_or_text(self):
        self.write('notes/private-name.md', '# Secret words\n', 'editor-session')
        entry = next((self.state / 'hook-queue').glob('*.json')).read_text(encoding='utf-8')
        self.assertNotIn('private-name', entry)
        self.assertNotIn('Secret words', entry)
        self.assertEqual(json.loads(entry)['writes'], [{'source': key('notes/private-name.md'),
                                                       'sha256': hashlib.sha256(b'# Secret words\n').hexdigest()}])

    def test_the_drain_stores_what_was_written_and_links_no_event(self):
        self.write('notes/a.md', '# A\n\nfirst\n', 'editor-one')
        self.sync()  # another process indexes it first
        self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(self.facts(), [(key('editor-one'), 'claude', key('notes/a.md'),
                                         hashlib.sha256(b'# A\n\nfirst\n').hexdigest())])
        with self.log() as db:
            # An observation after the tool ran: the bytes before it are unknown.
            self.assertEqual(db.execute('SELECT kind, before_sha256 FROM write_log').fetchall(), [('editor', None)])

    def test_draining_the_same_entry_twice_stores_one_row(self):
        self.write('notes/twice.md', '# Twice\n', 'editor-twice')
        entry = next((self.state / 'hook-queue').glob('*.json'))
        saved = entry.read_bytes()
        self.hook.drain_queue(self.vault, self.state)
        entry.write_bytes(saved)  # a worker that crashed before its acknowledgement
        self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(len(self.facts()), 1)

    def test_files_the_sync_scan_skips_are_never_read_or_queued(self):
        (self.state / 'index.json').write_text(json.dumps({'excluded_dirs': ['archive']}), encoding='utf-8')
        for rel in ('private/a.md', 'archive/b.md', 'notes/AGENTS.md', '.hidden/c.md', 'notes/data.csv',
                    'notes/a.sync-conflict-20261129-120000-ABC.md'):
            self.write(rel, '# Skipped\n', 'editor-skip')
        self.assertEqual([entry.get('writes') for entry in self.queued()], [None] * 6)
        # The same producer does queue a note the scan reads, so the six Nones are not a silent hook.
        self.write('notes/included.md', '# Included\n', 'editor-skip')
        self.assertEqual([entry['writes'] for entry in self.queued() if 'writes' in entry],
                         [[{'source': key('notes/included.md'), 'sha256': hashlib.sha256(b'# Included\n').hexdigest()}]])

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
        self.assertEqual([w['source'] for w in self.queued()[0]['writes']], [key('notes/p.md'), key('notes/q.md')])
        self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(sorted(row[2] for row in self.facts()), sorted([key('notes/p.md'), key('notes/q.md')]))
        self.assertEqual({row[1] for row in self.facts()}, {'codex'})


class SessionWritesTest(WriteLogCase):
    """`session-writes`: the read-only reader of the write log (part 3)."""

    def read(self, *args, extra_env=None):
        return self.cli('session-writes', *args, extra_env=extra_env)

    def test_pruning_during_a_read_cannot_substitute_an_equal_number_of_revisions(self):
        source = 'notes/snapshot.md'
        self.create(source, 'oldest', 'expired')
        self.edit(source, 'oldest', 'current', 'other')
        store = self.engine().store
        original_history = store.history

        def read_before_retention(record_id, audience):
            visible = original_history(record_id, audience)
            self.assertEqual(len(visible), 2)
            self.edit(source, 'current', 'middle', 'other')
            self.edit(source, 'middle', 'current', 'other')
            with self.connect() as db, db:
                db.executemany('DELETE FROM events WHERE sequence=?', [(event['sequence'],) for event in visible])
                retained = db.execute('SELECT COUNT(*) FROM events WHERE record_id=?', (record_id,)).fetchone()[0]
            self.assertEqual(retained, len(visible))
            return visible

        with patch.object(store, 'history', side_effect=read_before_retention):
            result = write_log.report(store, self.vault, key=key('expired'))
        self.assertEqual((result['log'], result['writes']), ('present', []))

    def test_unindexed_before_bytes_are_withheld(self):
        source = 'notes/before.md'
        self.create(source, 'baseline', 'seed')
        path = self.vault / source
        path.write_bytes(path.read_bytes().replace(b'baseline', b'unindexed'))
        self.edit(source, 'unindexed', 'visible', 'reader-s')
        row, = self.read('--session', 'reader-s')['writes']
        self.assertIsNone(row['before_sha256'])

    def test_a_row_with_an_unreadable_time_is_left_out_alone(self):
        for name in ('bad', 'good'):
            self.create(f'notes/{name}.md', name, 'reader-s')
        with self.log() as db, db:
            db.execute('UPDATE write_log SET at=1e99 WHERE rowid=(SELECT min(rowid) FROM write_log)')
        self.assertEqual([row['source'] for row in self.read('--session', 'reader-s')['writes']], ['notes/good.md'])

    def test_an_empty_session_and_a_second_client_are_refused_alike_with_or_without_state(self):
        for state in (self.state, self.state / 'absent'):
            for command in ('session-writes', 'session-undo'):
                self.assertIn('--session cannot be empty', self.refused(command, '--session', '', state=state))
        message = self.refused('session-writes', '--harness', 'claude', '--client', 'pi', session='reader-s')
        self.assertIn('--client needs --session or --session-key', message)

    def test_a_session_and_a_source_read_back_with_their_current_state(self):
        self.create('notes/a.md', 'one', 'reader-s')
        self.edit('notes/a.md', 'one', 'two', 'reader-s')
        self.create('notes/b.md', 'bee', 'reader-s')
        self.edit('notes/a.md', 'two', 'three', 'reader-t')
        mine = self.read('--session', 'reader-s')
        self.assertEqual(mine, self.read('--session-key', key('reader-s')))
        self.assertEqual([(w['source'], w['kind'], w['current']) for w in mine['writes']],
                         [('notes/a.md', 'cli', 'changed'), ('notes/a.md', 'cli', 'changed'), ('notes/b.md', 'cli', 'same')])
        self.assertIsNone(mine['writes'][0]['before_sha256'])
        (self.vault / 'notes/b.md').unlink()  # the human deletes a note outside any client
        self.assertEqual([w['source'] for w in self.read('--session', 'reader-s')['writes']], ['notes/a.md'] * 2)
        by_source = self.read('--source', 'notes/a.md')
        self.assertEqual([(w['session'], w['current']) for w in by_source['writes']],
                         [(key('reader-s'), 'changed'), (key('reader-s'), 'changed'),
                          (key('reader-t'), 'same')])
        self.assertEqual(by_source['source'], 'notes/a.md')  # named once a visible row names it
        self.assertEqual(self.read('--harness', 'claude', extra_env={'CLAUDE_CODE_SESSION_ID': 'reader-t'})['writes'][0]['source'],
                         'notes/a.md')

    def test_the_reader_leaves_out_hidden_rows_whole_and_writes_nothing(self):
        self.assertEqual(self.read('--session', 'nobody')['writes'], [])
        self.create('notes/secret.md', 'hidden body', 'reader-p', {'visibility': 'private'})
        before = self.manifest()
        # A hidden source looks like an unknown one: no row, no key, no hash, and its path is not echoed.
        self.assertEqual(self.read('--session', 'reader-p')['writes'], [])
        self.assertEqual(self.read('--source', 'notes/secret.md')['writes'], [])
        self.assertEqual(self.read('--source', 'notes/secret.md'), self.read('--source', 'notes/none.md'))
        self.assertIsNone(self.read('--source', 'notes/secret.md')['source'])
        absent = self.cli('session-writes', '--source', 'notes/secret.md', state=self.state / 'absent')
        self.assertIsNone(absent['source'])
        # Like context, the CLI never serves the private audience (#1007).
        for command in ('session-writes', 'session-undo'):
            done = self.process(command, '--session', 'reader-p', '--audience', 'private')
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            self.assertNotIn('secret', done.stdout + done.stderr)
        self.assertEqual(before, self.manifest())
        # A note that became private on disk before the next sync is not named either.
        self.create('notes/open.md', 'open body', 'reader-p')
        note = self.vault / 'notes/open.md'
        note.write_bytes(render({'visibility': 'private'}, 'open body\n').encode('utf-8'))
        self.assertEqual(self.read('--session', 'reader-p')['writes'], [])

    def test_a_note_that_was_private_earlier_stays_hidden_and_clients_stay_apart(self):
        self.create('notes/was.md', 'early body', 'reader-h', {'visibility': 'private'})
        raw = (self.vault / 'notes/was.md').read_text(encoding='utf-8')
        self.edit('notes/was.md', '"visibility": "private"', '"visibility": "internal"', 'reader-h')
        self.assertNotIn('"private"', (self.vault / 'notes/was.md').read_text(encoding='utf-8'), raw)
        # Its retained history still holds a private revision: no row at the internal audience.
        self.assertEqual(self.read('--session', 'reader-h')['writes'], [])
        self.assertEqual(len(self.read('--session', 'reader-h', '--audience', 'public')['writes']), 0)
        # One raw ID used by two clients: each client sees only its own rows.
        self.create('notes/pi.md', 'pi body', extra_env={'PI_SESSION_ID': 'reader-h'})
        self.assertEqual({w['harness'] for w in self.read('--session', 'reader-h', '--client', 'pi')['writes']}, {'pi'})
        self.assertEqual(self.read('--harness', 'pi', extra_env={'PI_SESSION_ID': 'reader-h'})['writes'][0]['source'],
                         'notes/pi.md')

    def test_rows_of_another_note_at_the_same_path_are_not_shown(self):
        self.create('notes/x.md', 'first body', 'reader-x', {'id': 'first-x'})
        self.assertEqual(len(self.read('--session', 'reader-x')['writes']), 1)
        (self.vault / 'notes/x.md').write_text(render(dict(id='second-x', kind='note'), 'other body\n'), encoding='utf-8')
        self.sync()
        self.assertEqual(self.read('--session', 'reader-x')['writes'], [])

    def test_a_source_must_be_spelled_as_stored(self):
        for spelling in ('./notes/a.md', 'notes//a.md', '../a.md', 'C:/notes/a.md', 'notes\\a.md'):
            message = self.refused('session-writes', '--source', spelling, state=self.state / 'none')
            self.assertIn('source must be a vault-relative path', message, spelling)


class SessionUndoTest(WriteLogCase):
    """`session-undo` (part 4): the plan changes nothing; --apply restores the notes of one session or none."""

    def plan(self, *args, **options):
        return self.cli('session-undo', *args, **options)

    def changed_notes(self, session, *names):
        """Notes of another session that this one changed, with their bytes after it."""
        for name in names:
            self.create(f'notes/{name}.md', 'original', 'seed')
            self.edit(f'notes/{name}.md', 'original', 'changed', session)
        return self.notes()

    def notes(self):
        return {path: path.read_bytes() for path in sorted((self.vault / 'notes').glob('*.md'))}

    def apply(self, engine, session, token):
        return write_log.apply_restore(engine, key(session), 'claude', 'internal', None, token)

    def interrupt(self, engine, session, token):
        """Stop after the first restored note like a killed process: no rollback in this process."""
        rewrite = write_log._rewrite

        def first_only(*args):
            rewrite(*args)
            raise KeyboardInterrupt

        with patch.object(write_log, '_rewrite', side_effect=first_only), self.assertRaises(KeyboardInterrupt):
            self.apply(engine, session, token)

    def crash(self, token, session, after):
        command = [sys.executable, '-c', CRASH, str(SCRIPTS), str(self.vault), str(self.state), token, session,
                   str(after)]
        done = subprocess.run(command, cwd=self.vault, env=inherited_env(), capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 71, done.stderr)

    def test_only_the_sessions_own_last_run_of_writes_is_offered_with_its_backup(self):
        for name in ('a', 'b', 'c'):
            self.create(f'notes/{name}.md', 'base', 'undo-t')
        original = (self.vault / 'notes/a.md').read_bytes()
        self.edit('notes/a.md', 'base', 'one', 'undo-s')
        self.edit('notes/a.md', 'one', 'two', 'undo-s')       # a.md: two own writes in a row
        self.edit('notes/b.md', 'base', 'mine', 'undo-s')
        self.edit('notes/b.md', 'mine', 'theirs', 'undo-t')   # b.md: another session wrote after
        self.edit('notes/c.md', 'base', 'mine', 'undo-s')
        note = self.vault / 'notes/c.md'
        note.write_bytes(note.read_bytes().replace(b'mine', b'human'))  # c.md: the human changed it, then sync
        self.sync()
        self.create('notes/d.md', 'new', 'undo-s')  # d.md: created
        self.create('notes/f.md', 'base', 'undo-t')
        self.edit('notes/f.md', 'base', 'first', 'undo-s')
        f = self.vault / 'notes/f.md'
        f.write_bytes(f.read_bytes().replace(b'first', b'between'))  # f.md: an unlogged save between two own writes
        self.sync()
        self.edit('notes/f.md', 'between', 'second', 'undo-s')
        database = self.state / 'memory.sqlite3'
        before = (database.read_bytes(), (self.vault / 'notes/a.md').read_bytes())
        plan = self.plan('--session', 'undo-s')
        self.assertIs(plan['applied'], False)
        notes = {n['source']: n for n in plan['notes']}
        self.assertEqual({source: note['action'] for source, note in notes.items()},
                         {'notes/a.md': 'candidate', 'notes/b.md': 'skip', 'notes/c.md': 'skip', 'notes/d.md': 'skip',
                          'notes/f.md': 'candidate'})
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

    def test_stale_plan_and_second_write_failure_preserve_current_notes(self):
        before = self.changed_notes('undo', 'a', 'b')
        engine = self.engine()
        token = self.plan('--session', 'undo')['plan_id']
        rewrite, calls = write_log._rewrite, []

        def fail_second(*args):
            calls.append(1)
            if len(calls) == 2:
                raise OSError('simulated disk error')
            return rewrite(*args)

        with patch.object(write_log, '_rewrite', side_effect=fail_second), self.assertRaisesRegex(OSError, 'simulated'):
            self.apply(engine, 'undo', token)
        self.assertEqual(self.notes(), before)
        note = self.vault / 'notes/a.md'
        note.write_bytes(note.read_bytes() + b'hand edit')
        with self.assertRaisesRegex(ValueError, 'expired'):
            self.apply(engine, 'undo', token)
        self.assertTrue(note.read_bytes().endswith(b'hand edit'))

    def test_a_stuck_rollback_never_reverts_a_note_a_newer_plan_restored(self):
        before = self.changed_notes('stuck', 'a', 'b', 'c')
        engine = self.engine()
        token = self.plan('--session', 'stuck')['plan_id']
        self.interrupt(engine, 'stuck', token)
        untouched = [path for path, raw in self.notes().items() if before[path] == raw]
        self.assertEqual(len(untouched), 2)
        edited = untouched[0]
        edited.write_bytes(edited.read_bytes() + b'hand edit\n')
        hand = edited.read_bytes()
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            self.apply(engine, 'stuck', token)
        newer = self.plan('--session', 'stuck')['plan_id']
        self.assertEqual(self.plan('--session', 'stuck', '--apply', newer)['status'], 'committed')
        restored = self.notes()
        self.assertTrue(all(raw != before[path] for path, raw in restored.items()))
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            self.apply(engine, 'stuck', token)
        self.assertEqual(edited.read_bytes(), hand)
        self.assertEqual(self.notes(), restored)

    def test_an_interrupted_plan_blocks_a_newer_plan_over_the_same_notes(self):
        before = self.changed_notes('cut', 'a', 'b', 'c')
        engine = self.engine()
        token = self.plan('--session', 'cut')['plan_id']
        self.interrupt(engine, 'cut', token)
        middle = self.notes()
        self.assertEqual(sum(middle[path] != data for path, data in before.items()), 1)
        newer = self.plan('--session', 'cut')
        self.assertEqual(newer['pending_transactions'], [token])
        with self.assertRaisesRegex(ValueError, 'interrupted plan'):
            self.apply(engine, 'cut', newer['plan_id'])
        self.assertEqual(self.notes(), middle)
        self.assertEqual(self.plan('--session', 'cut', '--apply', token)['status'], 'rolled_back')
        self.assertEqual(self.notes(), before)
        fresh = self.plan('--session', 'cut')
        self.assertNotIn('pending_transactions', fresh)
        self.assertEqual(self.plan('--session', 'cut', '--apply', fresh['plan_id'])['status'], 'committed')
        self.assertTrue(all(raw != before[path] for path, raw in self.notes().items()))

    def test_an_unreadable_restore_journal_blocks_apply(self):
        before = self.changed_notes('junk', 'a')
        folder = self.vault / '.beyin-note-write/session-undo' / ('0' * 64)
        folder.mkdir(parents=True)
        (folder / 'transaction.json').write_bytes(b'{not json')
        plan = self.plan('--session', 'junk')
        self.assertEqual(plan['pending_transactions'], ['0' * 64])
        with self.assertRaisesRegex(ValueError, 'interrupted plan'):
            self.apply(self.engine(), 'junk', plan['plan_id'])
        self.assertEqual(self.notes(), before)

    def test_a_note_conflict_during_rollback_keeps_the_note_pending(self):
        self.changed_notes('conflict', 'a', 'b')
        token = self.plan('--session', 'conflict')['plan_id']
        rewrite, calls = write_log._rewrite, []

        def fail(*args):
            calls.append(args[1])
            if len(calls) == 2:
                raise OSError('simulated disk error')
            if len(calls) == 3:
                raise beyin_v3_notes.NotePartialWrite({}, OSError('verify'))
            return rewrite(*args)

        with patch.object(write_log, '_rewrite', side_effect=fail), \
                self.assertRaisesRegex(ValueError, 'rollback preserved'):
            self.apply(self.engine(), 'conflict', token)
        journal = json.loads((self.vault / '.beyin-note-write/session-undo' / token / 'transaction.json').read_bytes())
        self.assertEqual((journal['status'], journal['remaining']), ('pending', [calls[0]]))

    def test_reviewed_plan_restores_two_notes_and_archives_created_note(self):
        before = {}
        for name in ('a', 'b'):
            source = f'notes/{name}.md'
            self.create(source, 'original', 'seed')
            before[source] = (self.vault / source).read_bytes()
            self.edit(source, 'original', 'modified', 'apply-session')
        self.create('notes/new.md', 'session creation', 'apply-session')
        created_bytes = (self.vault / 'notes/new.md').read_bytes()
        plan = self.plan('--session', 'apply-session', '--plan')
        self.start = run_python
        result = self.plan('--session', 'apply-session', '--apply', plan['plan_id'])
        self.assertTrue(result['applied'])
        self.assertFalse((self.vault / 'notes/new.md').exists())
        self.assertEqual((self.vault / result['archived'][0]['archive']).read_bytes(), created_bytes)
        engine = self.engine()
        with engine.store._connect() as db:
            for source, raw in before.items():
                self.assertEqual((self.vault / source).read_bytes(), raw)
                rid, = db.execute('SELECT id FROM markdown_sources WHERE source=?', (source,)).fetchone()
                versions = engine.store.history(rid, 'internal')
                self.assertGreaterEqual(len(versions), 3)
                self.assertEqual(versions[-1]['record']['source_sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.plan('--session', 'apply-session', '--apply', plan['plan_id'])['status'], 'already_applied')

    def test_a_reused_path_does_not_reveal_a_former_private_session(self):
        source = 'notes/reused.md'
        self.create(source, 'private body', 'former-session', {'id': 'former', 'visibility': 'private'})
        (self.vault / source).write_text(render({'id': 'replacement'}, 'replacement body\n'),
                                        encoding='utf-8')
        self.sync()
        plan = self.plan('--session', 'former-session')
        self.assertIsNone(plan['client'])
        self.assertEqual(plan['notes'], [])

    def test_undo_chain_stops_at_a_previous_private_record_with_the_same_writer(self):
        source = 'notes/replaced.md'
        self.create(source, 'former', 'same-writer', {'id': 'former', 'visibility': 'private'})
        raw = (self.vault / source).read_bytes().decode('utf-8')
        self.edit(source, raw, render({'id': 'current', 'visibility': 'internal'}, 'current body\n'), 'same-writer')
        note, = self.plan('--session', 'same-writer')['notes']
        self.assertEqual((note['writes'], note['action']), (1, 'skip'))
        self.assertNotIn('target_sha256', note)
        self.assertNotIn('chain_break', note)

    def test_an_edit_during_a_later_backup_lookup_invalidates_an_earlier_candidate(self):
        first, second = sorted(('notes/a.md', 'notes/b.md'), key=write_log.source_key)
        for source in (first, second):
            self.create(source, 'baseline', 'other')
            self.edit(source, 'baseline', 'session change', 'undo-s')
        backup = write_log._backup

        def change_first_note(vault, source, sha256, allowed):
            if source == second:
                path = vault / first
                path.write_bytes(path.read_bytes().replace(b'session change', b'hand edit'))
            return backup(vault, source, sha256, allowed)

        with patch.object(write_log, '_backup', side_effect=change_first_note):
            plan = write_log.undo_plan(self.engine().store, self.vault, key('undo-s'))
        self.assertEqual(plan['notes'][0],
                         {'action': 'skip', 'reason': 'a note changed while the plan was made'})
        self.assertEqual(plan['notes'][1]['action'], 'candidate')

    def test_a_foreign_row_between_own_writes_marks_the_partial_chain(self):
        source = 'notes/intervening.md'
        self.create(source, 'zero', 'other')
        self.edit(source, 'zero', 'one', 'undo-s')
        self.edit(source, 'one', 'two', 'other')
        foreign_version = (self.vault / source).read_bytes()
        self.edit(source, 'two', 'three', 'undo-s')
        note, = self.plan('--session', 'undo-s')['notes']
        self.assertEqual((note['action'], note['writes'], note['chain_break']), ('candidate', 1, True))
        self.assertEqual(note['target_sha256'], hashlib.sha256(foreign_version).hexdigest())

    def test_bytes_before_that_the_index_never_held_are_not_offered(self):
        self.create('notes/u.md', 'base', 'undo-t')
        note = self.vault / 'notes/u.md'
        note.write_bytes(note.read_bytes().replace(b'base', b'unindexed'))  # a save no sync has seen
        self.edit('notes/u.md', 'unindexed', 'mine', 'undo-s')
        plan, = self.plan('--session', 'undo-s')['notes']
        self.assertEqual((plan['action'], plan['reason']),
                         ('skip', 'the bytes before the session are not a retained revision of this note'))
        self.assertNotIn('target_sha256', plan)
        self.assertNotIn('backup', plan)

    def test_a_write_back_to_the_old_bytes_and_a_task_write_are_not_offered(self):
        self.create('notes/e.md', 'same', 'undo-t')
        self.edit('notes/e.md', 'same', 'other', 'undo-s')
        self.edit('notes/e.md', 'other', 'same', 'undo-s')
        self.cli('task-create', session='undo-t', request={
            'source': 'tasks/t.md', 'text': '# T\n',
            'metadata': {'id': 't-undo', 'status': 'active', 'owner': 'synthetic'}})
        self.cli('task-update', session='undo-s', request={
            'id': 't-undo', 'expected_revision': 1, 'changes': {'status': 'done'}})
        notes = {n['source']: n for n in self.plan('--session-key', key('undo-s'))['notes']}
        self.assertEqual(notes['notes/e.md']['action'], 'already_at_target')
        self.assertEqual((notes['tasks/t.md']['action'], notes['tasks/t.md']['reason']),
                         ('skip', 'no byte-exact backup of the bytes before the session that the audience may see'))

    def test_session_flag_accepts_24hex_hook_key_and_keeps_matching_env_id_raw(self):
        self.create('notes/h.md', 'before', 'seed')
        self.edit('notes/h.md', 'before', 'after', 'raw-hook-session')
        hook_key = key('raw-hook-session')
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
        self.edit('notes/rawhex.md', 'initial', 'edited', raw_hex)
        for client in ((), ('--client', 'claude')):
            with self.subTest(client=client):
                raw_plan = self.plan('--session', raw_hex, *client, '--plan', session=raw_hex)
                self.assertEqual([n['source'] for n in raw_plan['notes']], ['notes/rawhex.md'])
                self.assertEqual(raw_plan['session'], key(raw_hex))

    def interrupted_archive(self, *, linked=False):
        """Stop after the undo journal is durable. Each test leaves the move at a different step."""
        self.create('notes/new.md', 'günlük', 'cut')
        token = self.plan('--session', 'cut')['plan_id']
        engine = self.engine()
        retry = partial(self.apply, engine, 'cut', token)
        with patch.object(write_log, '_move_without_replace', side_effect=KeyboardInterrupt) as move:
            with self.assertRaises(KeyboardInterrupt):
                retry()
        path, archive, _ = move.call_args.args
        if linked:
            try:
                os.link(path, archive)
            except (AttributeError, OSError) as exc:
                self.skipTest(f'hard links unavailable on this volume: {exc}')
        return path, archive, engine, retry

    def test_archive_recovery_before_move_keeps_a_later_edit_pending(self):
        path, archive, _, retry = self.interrupted_archive()
        path.write_bytes(b'later edit')
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            retry()
        self.assertEqual(path.read_bytes(), b'later edit')
        self.assertFalse(archive.exists())

    def test_archive_recovery_between_link_and_unlink_checks_both_names(self):
        path, archive, _, retry = self.interrupted_archive(linked=True)
        original = path.read_bytes()
        path.write_bytes(b'later edit')
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            retry()
        self.assertEqual(path.read_bytes(), b'later edit')
        self.assertTrue(path.samefile(archive))
        path.write_bytes(original)
        self.assertEqual(retry()['status'], 'rolled_back')
        self.assertFalse(archive.exists())
        self.assertEqual(path.read_bytes(), original)

    def test_archive_recovery_after_move_publishes_only_verified_bytes_and_reindexes(self):
        path, archive, engine, retry = self.interrupted_archive(linked=True)
        original = path.read_bytes()
        path.unlink()
        engine.sync()
        archive.write_bytes(b'changed archive')
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            retry()
        self.assertFalse(path.exists())
        self.assertEqual(archive.read_bytes(), b'changed archive')
        archive.write_bytes(original)
        self.assertEqual(retry()['status'], 'rolled_back')
        self.assertFalse(archive.exists())
        self.assertEqual(path.read_bytes(), original)
        with engine.store._connect() as db:
            self.assertEqual(db.execute('SELECT source FROM markdown_sources').fetchall(), [('notes/new.md',)])

    def test_the_documented_rerun_after_an_interrupted_apply_commits_the_reviewed_plan(self):
        sources = [f'notes/n{index}.md' for index in range(4)]
        before = self.changed_notes('cut', *(f'n{index}' for index in range(4)))
        token = self.plan('--session', 'cut')['plan_id']
        self.crash(token, 'cut', after=len(before))
        self.assertTrue(all(raw != before[path] for path, raw in self.notes().items()))
        # First rerun: the pending transaction is rolled back. Its compensating writes leave new backups
        # of the same bytes; give them names that sort first, as a random name often does.
        names = iter(range(1, 1000))
        with patch.object(beyin_v3_notes.uuid, 'uuid4', side_effect=lambda: uuid.UUID(int=next(names))):
            first = self.apply(self.engine(), 'cut', token)
        self.assertEqual(first['status'], 'rolled_back')
        self.assertEqual(self.notes(), before)
        # Second rerun with the same reviewed code applies the plan, as the documentation says.
        second = self.plan('--session', 'cut', '--apply', token)
        self.assertEqual((second['status'], sorted(second['restored'])), ('committed', sources))
        self.assertTrue(all(raw.rstrip().endswith(b'original') for raw in self.notes().values()))

    def test_an_empty_plan_id_is_refused_instead_of_previewing(self):
        before = self.changed_notes('blank', 'a')
        self.start = run_python
        self.assertIn('--apply cannot be empty', self.refused('session-undo', '--session', 'blank', '--apply', ''))
        self.assertEqual(self.notes(), before)
        self.assertFalse(self.plan('--session', 'blank')['applied'])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes need POSIX')
    def test_a_named_pipe_journal_blocks_without_hanging_plan_or_apply(self):
        self.changed_notes('pipe', 'a')
        token = self.plan('--session', 'pipe')['plan_id']
        self.start = partial(run_python, timeout=60)
        planted = self.vault / '.beyin-note-write/session-undo' / ('f' * 64)
        planted.mkdir(parents=True)
        os.mkfifo(planted / 'transaction.json')
        plan = self.plan('--session', 'pipe')
        self.assertEqual(plan['pending_transactions'], ['f' * 64])
        self.assertIn('interrupted plan', self.refused('session-undo', '--session', 'pipe', '--apply', token))
        # A pipe in place of the plan's own journal is refused too, and the writer lock is free again.
        own = self.vault / '.beyin-note-write/session-undo' / token
        own.mkdir()
        os.mkfifo(own / 'transaction.json')
        self.refused('session-undo', '--session', 'pipe', '--apply', token)
        self.edit('notes/a.md', 'changed', 'later', 'other')

    def test_a_journal_of_another_index_does_not_block_and_is_reported(self):
        self.create('notes/a.md', 'original\n', 'seed')
        self.edit('notes/a.md', 'original', 'device A session', 'SA')
        token_a = self.plan('--session', 'SA')['plan_id']
        self.crash(token_a, 'SA', after=1)
        # Device B shares the vault, hidden folders included, with its own state and index.
        other = self.state.parent / 'state-b'
        device_b = SyncEngine(self.vault, other)
        device_b.sync()
        device_b.store.close()
        self.edit('notes/a.md', 'original', 'device B session', 'SB', state=other)
        plan = self.plan('--session', 'SB', state=other)
        self.assertNotIn('pending_transactions', plan)
        self.assertEqual(plan['foreign_pending_transactions'], [token_a])
        applied = self.plan('--session', 'SB', '--apply', plan['plan_id'], state=other)
        self.assertEqual(applied['status'], 'committed')
        self.assertEqual((self.vault / 'notes/a.md').read_text(encoding='utf-8').strip().splitlines()[-1], 'original')
        # On device A the journal is its own: it still blocks, and the message names how to rerun it.
        self.edit('notes/a.md', 'original', 'device A again', 'SA2')
        again = self.plan('--session', 'SA2')
        self.assertEqual(again['pending_transactions'], [token_a])
        message = self.refused('session-undo', '--session', 'SA2', '--apply', again['plan_id'])
        for part in (token_a, '--session-key ' + key('SA'), '--client claude'):
            self.assertIn(part, message)


class ReceiptEvidenceTest(WriteLogCase):
    """Receipt evidence from the write log (#967, part 5): derived at read time, never stored."""

    def receipt(self, event_id, refs, session, *, cwd=None):
        return self.cli('receipt', '--harness', 'claude', session=session, cwd=cwd,
                        request={'event_id': event_id, 'summary': 'synthetic work', 'refs': refs})

    def test_explicit_outside_work_is_its_own_category_without_vault_edits(self):
        from beyin_v3_projections import recent_receipts
        from beyin_v3_recap import source_filter
        engine = self.engine()
        args = ('external-case', 'Reviewed a remote report', [], 'claude')
        result = engine.receipt(*args, evidence='none', reason='Remote report')
        self.assertEqual(write_log.receipt_evidence_for(engine, self.vault, result['source'])['status'], 'external')
        with engine.store._connect() as db:
            found = recent_receipts(db, vault=self.vault, source_allowed=source_filter(self.vault, self.state),
                                    evidence_status=lambda event: write_log.snapshot_status(engine.store, event))
        shown, = found['items']
        self.assertEqual((shown['refs'], shown['write_evidence']), ([], 'external'))
        self.assertIn('Remote report', shown['summary'])
        with self.assertRaises(ValueError):
            engine.receipt(*args, evidence='none', reason='')

    def test_external_receipt_evidence_stays_in_the_original_project_on_replay(self):
        project = self.outside_project()
        self.create('notes/local.md', 'inside', 'shared')
        self.create('notes/external.md', 'outside', 'shared', cwd=project)
        refs = ['notes/local.md', 'notes/external.md']
        for cwd in (project, self.vault):
            result = self.receipt('cross-project', refs, 'shared', cwd=cwd)
            self.assertEqual(result['evidence']['refs'], {refs[0]: 'no_row', refs[1]: 'written'})

    def test_the_issue_acceptance_cases(self):
        for name in ('a', 'b', 'c'):
            self.create(f'notes/{name}.md', 'base', 'ev-other')
        self.edit('notes/a.md', 'base', 'changed', 'ev-s')
        verified = self.receipt('ev-1', ['notes/a.md'], 'ev-s')
        self.assertEqual((verified['status'], verified['evidence']['status']), ('succeeded', 'verified'))
        self.assertEqual(self.receipt('ev-2', ['notes/b.md'], 'ev-s')['evidence']['status'], 'claim_only')
        partial = self.receipt('ev-3', ['notes/a.md', 'notes/c.md'], 'ev-s')['evidence']
        self.assertEqual(partial['status'], 'partial')
        self.assertEqual(partial['refs'], {'notes/a.md': 'written', 'notes/c.md': 'no_row'})
        repeated = self.receipt('ev-4', ['notes/a.md', 'notes/a.md'], 'ev-s')['evidence']
        self.assertEqual((repeated['status'], repeated['refs']), ('verified', {'notes/a.md': 'written'}))
        # The receipt file holds no evidence: it stays immutable.
        self.assertNotIn('evidence', (self.vault / verified['source']).read_text(encoding='utf-8'))

    def test_a_replay_keeps_the_first_owner_and_its_time(self):
        self.create('notes/r.md', 'base', 'ev-other')
        first = self.receipt('ev-r', ['notes/r.md'], 'ev-a')
        self.assertEqual(first['evidence']['status'], 'claim_only')
        self.edit('notes/r.md', 'base', 'later', 'ev-a')   # a write after the receipt
        self.edit('notes/r.md', 'later', 'other', 'ev-b')  # another session writes and replays it
        self.assertEqual(self.receipt('ev-r', ['notes/r.md'], 'ev-b')['evidence']['status'], 'claim_only')

    def test_a_name_in_two_unicode_forms_is_never_guessed(self):
        composed, split = (unicodedata.normalize(form, 'Bahçe Düzeni.md') for form in ('NFC', 'NFD'))
        half = 'Bahc\u0327e Düzeni.md'  # a third spelling of the same letters

        def stored(typed, *names):
            listing = patch.object(beyin_v3_hook.os, 'scandir')
            with listing as scandir:
                scandir.return_value.__enter__.return_value = [SimpleNamespace(name=name) for name in names]
                found = beyin_v3_hook._stored_editor_path(self.vault, (typed,))
            return found and found.as_posix()

        self.assertEqual(stored(composed, split, 'duz.md'), split)
        self.assertEqual(stored(composed, split, composed), composed)  # two files on Linux: the exact one
        self.assertIsNone(stored(composed, split, half))
        self.assertIsNone(stored(composed.upper(), composed))  # letter case is not folded
        # A receipt's name counts for the indexed spelling only when both open one file.
        (self.vault / split).write_bytes(b'# Not\n')
        same = (self.vault / composed).exists()
        self.assertEqual(write_log._stored_form({split, 'duz.md'}, self.vault, composed), split if same else None)
        self.assertIsNone(write_log._stored_form({split}, self.vault, composed.upper()))
        self.assertIsNone(write_log._stored_form({split}, self.vault / 'yok', composed))

    def test_a_receipt_file_edited_after_acceptance_borrows_no_evidence(self):
        self.create('notes/e.md', 'base', 'ev-other')
        self.create('notes/f.md', 'base', 'ev-other')
        self.edit('notes/f.md', 'base', 'mine', 'ev-s')
        accepted = self.receipt('ev-e', ['notes/e.md'], 'ev-s')
        self.assertEqual(accepted['evidence']['status'], 'claim_only')
        engine = self.engine()
        event = dict(engine._receipt_event(accepted['source']), refs=['notes/f.md'])  # the file now names f.md
        self.assertEqual(write_log.receipt_evidence(engine.store, self.vault, event)['status'], 'unknown')

    def test_only_the_accepted_receipt_supplies_its_cutoff_and_owner(self):
        self.create('notes/after.md', 'initial', 'seed')
        first = self.receipt('accepted-first', ['notes/after.md'], 'initial-session')
        self.edit('notes/after.md', 'initial', 'later', 'initial-session')
        sync = self.engine()
        event = sync._receipt_event(first['source'])
        self.assertEqual(write_log.receipt_evidence(sync.store, self.vault, event)['status'], 'claim_only')
        self.assertIn('Referenced writes at submission: claim_only',
                      beyin_v3_hook.receipt_context(self.vault, self.state))
        for field, value in [('created_at', datetime.now(timezone.utc).isoformat()),
                             ('session', key('another-session')), ('harness', 'pi'),
                             ('summary', 'different claim')]:
            with self.subTest(field=field):
                altered = dict(event, **{field: value})
                self.assertEqual(write_log.receipt_evidence(sync.store, self.vault, altered)['status'],
                                 'unknown')

    def test_a_restored_receipt_cannot_certify_its_own_clock(self):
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

    def test_terminal_labels_inconclusive_evidence_as_a_warning(self):
        for status in ('claim_only', 'partial', 'unknown', 'verified'):
            result = beyin_entry.human_result({'status': 'succeeded', 'evidence': {'status': status}}, 'receipt')
            self.assertIn('Kayıt kanıtı: ' + status, result)
            self.assertEqual('Uyarı: Kayıt kanıtı' in result, status != 'verified')

    def test_a_private_ref_gives_unknown_with_no_detail(self):
        self.create('notes/p.md', 'base', 'ev-s', {'visibility': 'private'})
        evidence = self.receipt('ev-p', ['notes/p.md'], 'ev-s')['evidence']
        self.assertEqual(evidence['status'], 'unknown')
        self.assertNotIn('refs', evidence)


class CheckpointTouchedTest(WriteLogCase):
    """`checkpoint` lists the notes this session changed, from the write log (#968 item 4, part 6)."""

    def checkpoint(self, session, *flags, cwd=None, request=None):
        done = self.process('checkpoint', '--harness', 'claude', *flags, request=request or {}, session=session,
                            cwd=cwd)
        self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_the_issue_acceptance_case_and_what_stays_out(self):
        for name in ('a', 'b', 'c'):
            self.create(f'notes/{name}.md', 'base', 'tc-other')
        self.edit('notes/a.md', 'base', 'fixed', 'tc-s')       # the goal: fix A
        self.edit('notes/b.md', 'base', 'also', 'tc-s')        # B changed too
        self.create('notes/hidden.md', 'x', 'tc-s', {'visibility': 'private'})
        result = self.checkpoint('tc-s')
        self.assertEqual(result['touched']['status'], 'logged_so_far')
        self.assertEqual([(n['source'], n['kinds']) for n in result['touched']['notes']],
                         [('notes/a.md', ['cli']), ('notes/b.md', ['cli'])])
        self.assertNotIn('notes/c.md', json.dumps(result))
        self.assertNotIn('touched', self.checkpoint('tc-s', '--dry-run'))
        # The terminal output names them too, and a receipt shows its evidence status.
        human = beyin_entry.human_result(dict(result, evidence={'status': 'partial'}), 'checkpoint', None)
        self.assertIn('notes/a.md, notes/b.md', human)
        self.assertIn('Uyarı: Kayıt kanıtı: partial', human)
        self.assertIn('Bu oturumda değişen notlar (yazım kaydı):', human)

    def test_checkpoint_uses_the_write_log_key_for_raw_and_external_sessions(self):
        self.create('notes/inside.md', 'sample', 'raw-session')
        inside = self.checkpoint('raw-session', '--session', 'raw-session')
        self.assertEqual([item['source'] for item in inside['touched']['notes']], ['notes/inside.md'])

        project = self.outside_project()
        self.create('notes/outside.md', 'sample', 'raw-session', cwd=project)
        for flags in ((), ('--session', 'raw-session')):
            with self.subTest(flags=flags):
                outside = self.checkpoint('raw-session', *flags, cwd=project)
                self.assertEqual([item['source'] for item in outside['touched']['notes']], ['notes/outside.md'])

    def test_checkpoint_receipt_and_touched_use_the_same_external_session(self):
        self.start = run_python
        project = self.outside_project()
        source = 'notes/update.md'
        self.create(source, 'example', 'raw-id', cwd=project)
        request = {'receipt': {'event_id': 'checkpoint-evidence', 'summary': 'updated', 'refs': [source]}}
        result = self.checkpoint('raw-id', '--session', 'raw-id', cwd=project, request=request)
        self.assertEqual(result['evidence']['status'], 'verified')
        self.assertEqual(result['touched']['notes'], [{'source': source, 'kinds': ['cli']}])

    def test_explicit_hex_session_id_matching_the_environment_is_raw(self):
        raw = '1a' * 12
        self.create('notes/hex.md', 'sample', raw)
        result = self.checkpoint(raw, '--session', raw)
        self.assertEqual([note['source'] for note in result['touched']['notes']], ['notes/hex.md'])

    def test_dry_run_with_a_store_does_not_read_touched(self):
        from beyin_v3_checkpoint import run_checkpoint
        preview = run_checkpoint(self.engine(), self.vault, self.state, {}, harness='claude', session='raw',
                                 dry_run=True)
        self.assertNotIn('touched', preview)


if __name__ == '__main__':
    unittest.main()
