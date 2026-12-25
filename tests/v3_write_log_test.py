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
from beyin_v3_sync import SyncEngine
from beyin_v3_retention import compact, maintain, prune_write_log
from v3_package_helpers import inherited_env


def session_key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


def source_cli():
    """scripts/beyin_v3.py in this process, under a name apart from the runtime's beyin_v3 module."""
    from importlib.util import module_from_spec, spec_from_file_location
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


class WriteLogTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.temp.name) / 'state'
        engine = SyncEngine(self.vault, self.state)
        engine.store.close()

    def run_cli(self, command, request, session=None, extra_env=None, cwd=None):
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'BEYIN_V3_NO_RECEIPT_REMINDER'):
            env.pop(name, None)
        if session:
            env['CLAUDE_CODE_SESSION_ID'] = session
        env.update(extra_env or {})
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), command, '--file', '-'],
                              input=json.dumps(request), text=True, encoding='utf-8',
                              capture_output=True, timeout=60, env=env, cwd=str(cwd or self.vault))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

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

    def test_unattributed_engine_does_not_accumulate_write_history(self):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.note_create('notes/standalone.md', 'example')
        self.assertFalse(engine.writes)

    def test_cli_writes_are_logged_per_session_with_the_written_revision(self):
        self.run_cli('note-create', {'source': 'notes/a.md', 'text': 'first body'}, session='session-one')
        source = (self.vault / 'notes/a.md').read_bytes()
        expected = hashlib.sha256(source).hexdigest()
        self.run_cli('note-edit', {'source': 'notes/a.md', 'expected_sha256': expected,
                                   'edits': [{'old': 'first body', 'new': 'second body'}]}, session='session-two')
        # Each row is the writer's own fact: the bytes it found and the bytes it wrote.
        self.assertEqual(self.rows(), [
            (session_key('session-one'), 'claude', 'cli', session_key('notes/a.md'), None, expected),
            (session_key('session-two'), 'claude', 'cli', session_key('notes/a.md'), expected, self.digest('notes/a.md'))])

    def test_no_session_writes_no_row_and_the_table_holds_no_path_or_text(self):
        self.run_cli('note-create', {'source': 'notes/b.md', 'text': 'plain body'})
        # No session write yet: no log file at all.
        self.assertFalse((self.state / 'writes.sqlite3').exists())
        self.run_cli('note-create', {'source': 'notes/b2.md', 'text': 'session body'}, session='session-four')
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
        self.run_cli('note-create', request, session='session-first')
        replay = self.run_cli('note-create', request, session='session-replay')
        self.assertIs(replay.get('idempotent'), True)
        self.assertEqual([r[0] for r in self.rows()], [session_key('session-first')])

    def test_a_write_from_an_external_project_uses_the_bridge_session_namespace(self):
        project = Path(self.temp.name) / 'project'
        project.mkdir()
        self.run_cli('note-create', {'source': 'notes/x.md', 'text': 'project body'}, session='bridge-session', cwd=project)
        namespaced = json.dumps([str(project.resolve()), 'bridge-session'])
        self.assertEqual([r[0] for r in self.rows()], [session_key(namespaced)])

    def test_a_client_inside_another_clients_shell_writes_no_row(self):
        self.run_cli('note-create', {'source': 'notes/n.md', 'text': 'nested body'}, session='outer-claude',
                     extra_env={'PI_SESSION_ID': 'inner-pi'})
        for env_var in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID'):
            self.run_cli('note-create', {'source': 'notes/' + env_var + '.md', 'text': 'nested'},
                         extra_env={env_var: 'outer', 'ANTIGRAVITY_CONVERSATION_ID': 'inner'})
        self.run_cli('note-create', {'source': 'notes/m.md', 'text': 'pi body'}, extra_env={'PI_SESSION_ID': 'only-pi'})
        self.assertEqual([(r[0], r[1]) for r in self.rows()], [(session_key('only-pi'), 'pi')])

    def test_antigravity_cli_writes_are_logged_and_verify_receipt(self):
        ag_env = {'ANTIGRAVITY_CONVERSATION_ID': 'only-antigravity'}
        self.run_cli('note-create', {'source': 'notes/ag.md', 'text': 'first ag body'}, extra_env=ag_env)
        first_sha = self.digest('notes/ag.md')
        self.run_cli('note-edit', {'source': 'notes/ag.md', 'expected_sha256': first_sha,
                                   'edits': [{'old': 'first ag body', 'new': 'second ag body'}]}, extra_env=ag_env)
        self.assertEqual(self.rows(), [
            (session_key('only-antigravity'), 'antigravity', 'cli', session_key('notes/ag.md'), None, first_sha),
            (session_key('only-antigravity'), 'antigravity', 'cli', session_key('notes/ag.md'), first_sha,
             self.digest('notes/ag.md')),
        ])
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID',
                     'BEYIN_V3_NO_RECEIPT_REMINDER'):
            env.pop(name, None)
        env.update(ag_env)
        listed = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), 'session-writes', '--harness', 'antigravity'],
                                text=True, encoding='utf-8', capture_output=True, timeout=60, env=env,
                                cwd=str(self.vault))
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        writes = json.loads(listed.stdout)['writes']
        self.assertEqual([(w['source'], w['harness'], w['kind']) for w in writes],
                         [('notes/ag.md', 'antigravity', 'cli'), ('notes/ag.md', 'antigravity', 'cli')])
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), 'receipt', '--harness', 'antigravity', '--file', '-'],
                              input=json.dumps({'event_id': 'ag-cli-ev', 'summary': 'synthetic ag cli write',
                                                'refs': ['notes/ag.md']}),
                              text=True, encoding='utf-8', capture_output=True, timeout=60, env=env,
                              cwd=str(self.vault))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        receipt = json.loads(done.stdout)
        self.assertEqual((receipt['status'], receipt['evidence']['status']), ('succeeded', 'verified'))

    def test_scoped_session_infers_antigravity_when_harness_omitted(self):
        from unittest.mock import patch
        import beyin_v3_writelog as write_log
        project = Path(self.temp.name) / 'ext-proj'
        project.mkdir()
        captured = []
        with patch.dict(os.environ, {'ANTIGRAVITY_CONVERSATION_ID': 'ag-raw', 'CLAUDE_CODE_SESSION_ID': '',
                                     'PI_SESSION_ID': ''}), \
                patch('beyin_v3_kapi.read_links', side_effect=lambda s, v, h: (captured.append(h), [])[1]):
            scoped = write_log.scoped_session('ag-raw', self.vault, cwd=project, state=self.state)
        self.assertEqual(captured, ['antigravity'])
        self.assertEqual(scoped, json.dumps([str(project.resolve()), 'ag-raw']))

    def test_scoped_session_infers_codex_when_harness_omitted(self):
        from unittest.mock import patch
        import beyin_v3_writelog as write_log
        project = Path(self.temp.name) / 'codex-project'
        project.mkdir()
        with patch.dict(os.environ, {'CODEX_THREAD_ID': 'thread'}), \
                patch('beyin_v3_kapi.read_links', return_value=[]) as links:
            scoped = write_log.scoped_session('thread', self.vault, cwd=project, state=self.state)
        links.assert_called_once_with(self.state, self.vault, 'codex')
        self.assertEqual(scoped, json.dumps([str(project.resolve()), 'thread']))

    def test_scoped_session_infers_opencode_when_harness_omitted(self):
        from unittest.mock import patch
        from v3_package_helpers import clean_environ
        import beyin_v3_writelog as write_log
        project = Path(self.temp.name) / 'opencode-project'
        project.mkdir()
        with clean_environ(OPENCODE_SESSION_ID='ses_synthetic'), \
                patch('beyin_v3_kapi.read_links', return_value=[]) as links:
            scoped = write_log.scoped_session('ses_synthetic', self.vault, cwd=project, state=self.state)
        links.assert_called_once_with(self.state, self.vault, 'opencode')
        self.assertEqual(scoped, json.dumps([str(project.resolve()), 'ses_synthetic']))

    def test_a_keyed_replay_into_a_fresh_state_claims_nothing(self):
        create = {'source': 'notes/k1.md', 'text': 'keyed body', 'idempotency_key': 'create-key'}
        self.run_cli('note-create', create, session='session-first')
        self.run_cli('note-create', {'source': 'notes/k2.md', 'text': 'keyed body'})
        raw = (self.vault / 'notes/k2.md').read_bytes()
        edit = {'source': 'notes/k2.md', 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                'edits': [{'old': 'keyed body', 'new': 'edited body'}], 'idempotency_key': 'edit-key'}
        self.run_cli('note-edit', edit, session='session-first')
        self.state = Path(self.temp.name) / 'fresh-state'  # a rebuilt state: the replays only index the notes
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
            engine = SyncEngine(self.vault, self.state)
            engine.sync()
            engine.store.close()
            with self.connect() as db:
                indexed = json.loads(db.execute('SELECT payload FROM records WHERE id=?', ('t-' + name,)).fetchone()[0])
            revision, revision_sha = indexed['revision'], indexed['source_sha256']
            updated = self.run_cli('task-update', {'id': 't-' + name, 'expected_revision': revision,
                                                   'changes': {'status': 'done'}}, session='task-' + name)
            self.assertEqual(self.rows()[-1][4:], (revision_sha, updated['source_sha256']))
        self.assertEqual([r[0] for r in self.rows()], [session_key('task-sha'), session_key('task-replay')])

    def test_a_homepage_edit_logs_each_write_of_its_page(self):
        from beyin_v3_sync import render
        (self.vault / 'notes').mkdir(exist_ok=True)
        for i in range(21):
            (self.vault / f'notes/n{i:02d}.md').write_text(render(dict(id=f'n{i:02d}', kind='note', project='p',
                                                                       facts=dict(tarih='12 Kasım')), 'body\n'), encoding='utf-8')
        selections = [dict(source=f'notes/n{i:02d}.md', fields=[dict(field='facts.tarih', label=f'T{i}', editable=True)])
                      for i in range(21)]
        self.run_cli('homepage-create', dict(source='notes/Home.md', expected_sha256=None, title='Home', project='p',
                                             selections=selections))
        raw = (self.vault / 'notes/Home.md').read_bytes().decode('utf-8')
        result = self.run_cli('note-edit', dict(source='notes/Home.md',
                                                expected_sha256=hashlib.sha256(raw.encode('utf-8')).hexdigest(),
                                                edits=[dict(old=raw, new=raw.replace('12 Kasım', '13 Kasım'))]),
                              session='home-session')
        rows = self.rows()
        self.assertEqual({(r[0], r[3]) for r in rows}, {(session_key('home-session'), session_key('notes/Home.md'))})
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
        self.run_cli('note-create', {'source': 'notes/c.md', 'text': 'old body'}, session='session-three')
        self.run_cli('note-create', {'source': 'notes/e.md', 'text': 'new body'}, session='session-five')
        with self.log() as db:
            db.execute("UPDATE write_log SET at = at - 31 * 86400 WHERE session = ?", (session_key('session-three'),))
            self.assertEqual(prune_write_log(db, time.time(), 0), 0)  # a zero budget deletes nothing
            self.assertEqual(prune_write_log(db, time.time(), 500), 1)
            db.commit()
        self.assertEqual([r[0] for r in self.rows()], [session_key('session-five')])

    def test_each_append_prunes_expired_rows_without_a_worker(self):
        self.run_cli('note-create', {'source': 'notes/old.md', 'text': 'old'}, session='old-s')
        with self.log() as db, db:
            db.execute('UPDATE write_log SET at=at-31*86400')
        self.run_cli('note-create', {'source': 'notes/new.md', 'text': 'new'}, session='new-s')
        self.assertEqual([row[0] for row in self.rows()], [session_key('new-s')])

    def test_a_day_with_a_future_date_keeps_the_log(self):
        # A clock one year ahead for a day; session-undo and receipt evidence read these rows.
        import time as clock
        from unittest.mock import patch
        from beyin_v3_writelog import remember_receipt
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/a.md').write_text('A', encoding='utf-8')
        now = clock.time()

        def write(name, at):
            with patch.object(clock, 'time', lambda: at):
                engine.log_writes([(name, 0, session_key('s'), 'claude', at, 'cli', key('notes/a.md'), None, 'b' * 64)])
            remember_receipt(engine.store, {'event_id': name, 'refs': ['notes/a.md'], 'harness': 'claude',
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

    def test_a_source_replaced_before_a_later_failure_is_still_logged(self):
        from unittest.mock import patch
        import beyin_v3_notes
        cli = source_cli()
        source = 'notes/partial.md'
        request = Path(self.temp.name) / 'request.json'
        request.write_text(json.dumps({'source': source, 'expected_sha256': None, 'content': 'replacement'}),
                           encoding='utf-8')
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'partial-s', 'PI_SESSION_ID': '',
                                     'ANTIGRAVITY_CONVERSATION_ID': '', 'CODEX_THREAD_ID': ''}), \
                patch.object(beyin_v3_notes, '_fsync_parent', side_effect=OSError('after replace')):
            result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state),
                                     'note-edit', '--file', str(request)], return_result=True)
        self.assertEqual((code, result['error']), (2, 'NotePartialWrite'))
        self.assertEqual((self.vault / source).read_bytes(), b'replacement')
        import beyin_v3_writelog as write_log  # this process runs outside the vault: a namespaced key
        self.assertEqual([row[:3] for row in self.rows()], [(write_log.session_key('partial-s', self.vault), 'claude', 'cli')])

    def test_task_publication_is_logged_before_parent_directory_flush(self):
        from unittest.mock import patch
        import beyin_v3_sync
        from v3_package_helpers import clean_environ

        source = 'tasks/partial.md'
        request = Path(self.temp.name) / 'task.json'
        request.write_text(json.dumps({'source': source, 'text': 'synthetic task',
                                       'metadata': {'id': 'partial', 'owner': 'local', 'project': 'test',
                                                    'status': 'inbox'}}), encoding='utf-8')
        with clean_environ(CLAUDE_CODE_SESSION_ID='task-writer'), \
                patch.object(beyin_v3_sync, '_fsync_parent', side_effect=OSError('after publication')):
            _, code = source_cli().main(['--vault', str(self.vault), '--state', str(self.state),
                                         'task-create', '--file', str(request)], return_result=True)
        self.assertEqual(code, 1)
        row, = self.rows()
        self.assertEqual(row[1:], ('claude', 'cli', session_key(source), None, self.digest(source)))

    def test_a_damaged_or_blocked_log_costs_no_write_and_leaves_the_index_whole(self):
        self.run_cli('note-create', {'source': 'notes/seed.md', 'text': 'seed'}, session='seed-s')
        damage_log_page(self.state)
        self.run_cli('note-create', {'source': 'notes/after.md', 'text': 'survives'}, session='after-s')
        receipt = self.run_cli('receipt', {'event_id': 'damaged-log', 'summary': 'synthetic',
                                           'refs': ['notes/after.md']}, session='after-s')
        self.assertEqual((receipt['status'], receipt['evidence']['status']), ('succeeded', 'unknown'))
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertEqual(maintain(engine.store)['status'], 'done')
        self.assertEqual(compact(engine.store, dry_run=True)['write_log_prunable'], 0)
        self.assertEqual(compact(engine.store)['status'], 'compacted')
        with self.connect() as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        # A log path the CLI cannot open at all (here a folder) costs nothing either.
        (self.state / 'writes.sqlite3').unlink()
        (self.state / 'writes.sqlite3').mkdir()
        self.run_cli('note-create', {'source': 'notes/blocked.md', 'text': 'kept'}, session='after-s')
        self.assertIn(b'kept', (self.vault / 'notes/blocked.md').read_bytes())

    def test_maintenance_prunes_the_log_in_its_own_file(self):
        self.run_cli('note-create', {'source': 'notes/aged.md', 'text': 'aged'}, session='aged-s')
        with self.log() as db, db:
            db.execute('UPDATE write_log SET at=at-31*86400')
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.assertEqual(compact(engine.store, dry_run=True)['write_log_prunable'], 1)
        self.assertEqual(maintain(engine.store)['write_log_removed'], 1)
        self.assertEqual(self.rows(), [])

    def test_an_unknown_working_directory_costs_no_receipt(self):
        from unittest.mock import patch
        cli = source_cli()
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'gone-s'}), \
                patch.object(Path, 'cwd', side_effect=FileNotFoundError('removed')):
            self.assertIsNone(cli.write_log_session(self.vault, 'claude', None))


class EditorWriteLogTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.vault = Path(self.temp.name) / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        self.state = Path(self.temp.name) / 'state'
        import beyin_v3_hook
        self.hook = beyin_v3_hook
        engine = SyncEngine(self.vault, self.state)
        engine.store.close()

    def edit(self, rel, text, session):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))  # exact bytes on every platform
        self.hook.enqueue_event(self.vault, self.state, {
            'hook_event_name': 'PostToolUse', 'session_id': session, 'cwd': str(self.vault),
            'tool_name': 'Write', 'tool_input': {'file_path': str(path), 'content': text}}, 'claude')

    def facts(self):
        if not (self.state / 'writes.sqlite3').exists():
            return []
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='write_log'").fetchone():
                return []
            return db.execute("SELECT session, harness, source, after_sha256 FROM write_log WHERE kind='editor' "
                              'ORDER BY at').fetchall()

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_malformed_editor_facts_do_not_enter_the_log_or_cost_good_rows(self):
        self.edit('notes/valid.md', 'good', 'editor-s')
        entry, = self.queued()
        entry['delivery'] = 'a' * 64
        broken = dict(entry, at='broken')
        entry['writes'].insert(0, {'source': 'private title', 'sha256': 'secret text'})
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        self.hook.record_editor_writes(engine, [broken, entry])
        self.assertEqual(self.facts(), [(session_key('editor-s'), 'claude', key('notes/valid.md'),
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

    def test_queue_entry_holds_a_path_key_and_a_hash_but_no_path_or_text(self):
        self.edit('notes/private-name.md', '# Secret words\n', 'editor-session')
        entry = next((self.state / 'hook-queue').glob('*.json')).read_text(encoding='utf-8')
        self.assertNotIn('private-name', entry)
        self.assertNotIn('Secret words', entry)
        self.assertEqual(json.loads(entry)['writes'], [{'source': key('notes/private-name.md'),
                                                       'sha256': hashlib.sha256(b'# Secret words\n').hexdigest()}])

    def test_the_drain_stores_what_was_written_and_links_no_event(self):
        self.edit('notes/a.md', '# A\n\nfirst\n', 'editor-one')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()  # another process indexes it first
        engine.store.close()
        self.hook.drain_queue(self.vault, self.state)
        self.assertEqual(self.facts(), [(session_key('editor-one'), 'claude', key('notes/a.md'),
                                         hashlib.sha256(b'# A\n\nfirst\n').hexdigest())])
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db:
            # An observation after the tool ran: the bytes before it are unknown.
            self.assertEqual(db.execute('SELECT kind, before_sha256 FROM write_log').fetchall(), [('editor', None)])

    def test_draining_the_same_entry_twice_stores_one_row(self):
        self.edit('notes/twice.md', '# Twice\n', 'editor-twice')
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
            self.edit(rel, '# Skipped\n', 'editor-skip')
        self.assertEqual([entry.get('writes') for entry in self.queued()], [None] * 6)
        # The same producer does queue a note the scan reads, so the six Nones are not a silent hook.
        self.edit('notes/included.md', '# Included\n', 'editor-skip')
        self.assertEqual([entry['writes'] for entry in self.queued() if 'writes' in entry],
                         [[{'source': key('notes/included.md'), 'sha256': hashlib.sha256(b'# Included\n').hexdigest()}]])

    def test_a_file_growing_past_the_ceiling_after_stat_is_not_hashed(self):
        from unittest.mock import patch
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

    def test_prune_drops_facts_older_than_the_event_window_only(self):
        self.edit('notes/old.md', '# Old\n', 'editor-old')
        self.edit('notes/new.md', '# New\n', 'editor-new')
        self.hook.drain_queue(self.vault, self.state)
        with closing(sqlite3.connect(self.state / 'writes.sqlite3')) as db:
            db.execute('UPDATE write_log SET at=at-31*86400 WHERE session=?', (session_key('editor-old'),))
            prune_write_log(db, time.time(), 500)
            db.commit()
        self.assertEqual([row[0] for row in self.facts()], [session_key('editor-new')])



class SessionWritesTest(unittest.TestCase):
    """`session-writes`: the read-only reader of the write log (part 3)."""
    setUp, run_cli, connect, log = WriteLogTest.setUp, WriteLogTest.run_cli, WriteLogTest.connect, WriteLogTest.log

    def reader(self, *args, extra_env=None, state=None, command='session-writes'):
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID'):
            env.pop(name, None)
        env.update(extra_env or {})
        return subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(state or self.state), command, *args],
                              text=True, encoding='utf-8', capture_output=True, timeout=60, env=env, cwd=str(self.vault))

    def manifest(self):
        return {path: (path.stat().st_size, path.stat().st_mtime_ns)
                for root in (self.vault, self.state) for path in (root, *root.rglob('*'))}

    def read(self, *args, extra_env=None):
        done = self.reader(*args, extra_env=extra_env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def edit_as(self, source, old, new, session):
        raw = (self.vault / source).read_bytes()
        return self.run_cli('note-edit', {'source': source, 'expected_sha256': hashlib.sha256(raw).hexdigest(),
                                          'edits': [{'old': old, 'new': new}]}, session=session)

    def test_pruning_during_a_read_cannot_substitute_an_equal_number_of_revisions(self):
        from unittest.mock import patch
        from beyin_v3_writelog import report

        source = 'notes/snapshot.md'
        self.run_cli('note-create', {'source': source, 'text': 'oldest'}, session='expired')
        self.edit_as(source, 'oldest', 'current', 'other')
        store = SyncEngine(self.vault, self.state).store
        original_history = store.history

        def read_before_retention(record_id, audience):
            visible = original_history(record_id, audience)
            self.assertEqual(len(visible), 2)
            self.edit_as(source, 'current', 'middle', 'other')
            self.edit_as(source, 'middle', 'current', 'other')
            with self.connect() as db, db:
                db.executemany('DELETE FROM events WHERE sequence=?', [(event['sequence'],) for event in visible])
                retained = db.execute('SELECT COUNT(*) FROM events WHERE record_id=?', (record_id,)).fetchone()[0]
            self.assertEqual(retained, len(visible))
            return visible

        with patch.object(store, 'history', side_effect=read_before_retention):
            result = report(store, self.vault, key=session_key('expired'))
        self.assertEqual((result['log'], result['writes']), ('present', []))

    def test_unindexed_before_bytes_are_withheld(self):
        source = 'notes/before.md'
        self.run_cli('note-create', {'source': source, 'text': 'baseline'}, session='seed')
        path = self.vault / source
        path.write_bytes(path.read_bytes().replace(b'baseline', b'unindexed'))
        self.edit_as(source, 'unindexed', 'visible', 'reader-s')
        row, = self.read('--session', 'reader-s')['writes']
        self.assertIsNone(row['before_sha256'])

    def test_a_truncated_log_costs_no_note_and_reads_as_unavailable_without_writing(self):
        self.run_cli('note-create', {'source': 'notes/before.md', 'text': 'old'}, session='seed')
        damage_log_page(self.state)
        self.run_cli('note-create', {'source': 'notes/after.md', 'text': 'survives'}, session='reader-s')
        self.assertIn(b'survives', (self.vault / 'notes/after.md').read_bytes())
        before = self.manifest()
        for command in ('session-writes', 'session-undo'):
            done = self.reader('--session', 'reader-s', command=command)
            if command == 'session-writes':
                result = json.loads(done.stdout)
                self.assertEqual((result['log'], result['writes']), ('unavailable', []))
        self.assertEqual(before, self.manifest())

    def test_a_row_with_an_unreadable_time_is_left_out_alone(self):
        for name in ('bad', 'good'):
            self.run_cli('note-create', {'source': f'notes/{name}.md', 'text': name}, session='reader-s')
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
        self.run_cli('note-create', {'source': 'notes/a.md', 'text': 'one'}, session='reader-s')
        self.edit_as('notes/a.md', 'one', 'two', 'reader-s')
        self.run_cli('note-create', {'source': 'notes/b.md', 'text': 'bee'}, session='reader-s')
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
        self.run_cli('note-create', {'source': 'notes/secret.md', 'text': 'hidden body',
                                     'metadata': {'visibility': 'private'}}, session='reader-p')
        before = self.manifest()
        # A hidden source looks like an unknown one: no row, no key, no hash, and its path is not echoed.
        self.assertEqual(self.read('--session', 'reader-p')['writes'], [])
        self.assertEqual(self.read('--source', 'notes/secret.md')['writes'], [])
        self.assertEqual(self.read('--source', 'notes/secret.md'), self.read('--source', 'notes/none.md'))
        self.assertIsNone(self.read('--source', 'notes/secret.md')['source'])
        self.assertIsNone(json.loads(self.reader('--source', 'notes/secret.md', state=self.state / 'absent').stdout)['source'])
        # Like context, the CLI never serves the private audience (#1007).
        for command in ('session-writes', 'session-undo'):
            done = self.reader('--session', 'reader-p', '--audience', 'private', command=command)
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            self.assertNotIn('secret', done.stdout + done.stderr)
        self.assertEqual(before, self.manifest())
        # A note that became private on disk before the next sync is not named either.
        self.run_cli('note-create', {'source': 'notes/open.md', 'text': 'open body'}, session='reader-p')
        from beyin_v3_sync import render
        note = self.vault / 'notes/open.md'
        note.write_bytes(render({'visibility': 'private'}, 'open body\n').encode('utf-8'))
        self.assertEqual(self.read('--session', 'reader-p')['writes'], [])

    def test_a_note_that_was_private_earlier_stays_hidden_and_clients_stay_apart(self):
        self.run_cli('note-create', {'source': 'notes/was.md', 'text': 'early body',
                                     'metadata': {'visibility': 'private'}}, session='reader-h')
        raw = (self.vault / 'notes/was.md').read_text(encoding='utf-8')
        self.edit_as('notes/was.md', '"visibility": "private"', '"visibility": "internal"', 'reader-h')
        self.assertNotIn('"private"', (self.vault / 'notes/was.md').read_text(encoding='utf-8'), raw)
        # Its retained history still holds a private revision: no row at the internal audience.
        self.assertEqual(self.read('--session', 'reader-h')['writes'], [])
        self.assertEqual(len(self.read('--session', 'reader-h', '--audience', 'public')['writes']), 0)
        # One raw ID used by two clients: each client sees only its own rows.
        self.run_cli('note-create', {'source': 'notes/pi.md', 'text': 'pi body'}, extra_env={'PI_SESSION_ID': 'reader-h'})
        self.assertEqual({w['harness'] for w in self.read('--session', 'reader-h', '--client', 'pi')['writes']}, {'pi'})
        self.assertEqual(self.read('--harness', 'pi', extra_env={'PI_SESSION_ID': 'reader-h'})['writes'][0]['source'],
                         'notes/pi.md')

    def test_rows_of_another_note_at_the_same_path_are_not_shown(self):
        self.run_cli('note-create', {'source': 'notes/x.md', 'text': 'first body', 'metadata': {'id': 'first-x'}},
                     session='reader-x')
        self.assertEqual(len(self.read('--session', 'reader-x')['writes']), 1)
        from beyin_v3_sync import render
        (self.vault / 'notes/x.md').write_text(render(dict(id='second-x', kind='note'), 'other body\n'), encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.store.close()
        self.assertEqual(self.read('--session', 'reader-x')['writes'], [])

    def test_a_source_must_be_spelled_as_stored(self):
        for spelling in ('./notes/a.md', 'notes//a.md', '../a.md', 'C:/notes/a.md', 'notes\\a.md'):
            done = self.reader('--source', spelling, state=self.state / 'none')
            self.assertEqual(done.returncode, 1, spelling)
            self.assertIn('source must be a vault-relative path', done.stderr)


class SessionUndoPlanTest(unittest.TestCase):
    """`session-undo`: a plan of which notes of one session could be restored (part 4); it changes nothing."""
    setUp, run_cli, connect = WriteLogTest.setUp, WriteLogTest.run_cli, WriteLogTest.connect
    edit_as = SessionWritesTest.edit_as

    def plan(self, *args):
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID'):
            env.pop(name, None)
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), 'session-undo', *args],
                              text=True, encoding='utf-8', capture_output=True, timeout=60, env=env, cwd=str(self.vault))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_only_the_sessions_own_last_run_of_writes_is_offered_with_its_backup(self):
        for name in ('a', 'b', 'c'):
            self.run_cli('note-create', {'source': f'notes/{name}.md', 'text': 'base'}, session='undo-t')
        original = (self.vault / 'notes/a.md').read_bytes()
        self.edit_as('notes/a.md', 'base', 'one', 'undo-s')
        self.edit_as('notes/a.md', 'one', 'two', 'undo-s')       # a.md: two own writes in a row
        self.edit_as('notes/b.md', 'base', 'mine', 'undo-s')
        self.edit_as('notes/b.md', 'mine', 'theirs', 'undo-t')   # b.md: another session wrote after
        self.edit_as('notes/c.md', 'base', 'mine', 'undo-s')
        note = self.vault / 'notes/c.md'
        note.write_bytes(note.read_bytes().replace(b'mine', b'human'))  # c.md: the human changed it, then sync
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.store.close()
        self.run_cli('note-create', {'source': 'notes/d.md', 'text': 'new'}, session='undo-s')  # d.md: created
        self.run_cli('note-create', {'source': 'notes/f.md', 'text': 'base'}, session='undo-t')
        self.edit_as('notes/f.md', 'base', 'first', 'undo-s')
        f = self.vault / 'notes/f.md'
        f.write_bytes(f.read_bytes().replace(b'first', b'between'))  # f.md: an unlogged save between two own writes
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.store.close()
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

    def test_stale_plan_and_second_write_failure_preserve_current_notes(self):
        from unittest.mock import patch
        import beyin_v3_writelog as log
        for name in ('a', 'b'):
            src = f'notes/{name}.md'
            self.run_cli('note-create', {'source': src, 'text': 'original'}, session='seed')
            self.edit_as(src, 'original', 'changed', 'undo')
        engine = SyncEngine(self.vault, self.state)
        key = session_key('undo')
        token = self.plan('--session', 'undo')['plan_id']
        originals = {src: src.read_bytes() for src in (self.vault / 'notes').glob('*.md')}
        rewrite = log._rewrite
        count = 0
        def fail_second(*args):
            nonlocal count
            count += 1
            if count == 2:
                raise OSError('simulated disk error')
            return rewrite(*args)
        with patch.object(log, '_rewrite', side_effect=fail_second), self.assertRaisesRegex(OSError, 'simulated'):
            log.apply_restore(engine, key, 'claude', 'internal', None, token)
        self.assertTrue(all(src.read_bytes() == data for src, data in originals.items()))
        src = self.vault / 'notes/a.md'
        src.write_bytes(src.read_bytes() + b'hand edit')
        with self.assertRaisesRegex(ValueError, 'expired'):
            log.apply_restore(engine, key, 'claude', 'internal', None, token)
        self.assertTrue(src.read_bytes().endswith(b'hand edit'))

    def test_interrupted_restore_recovers_on_retry_from_durable_backup(self):
        for name in ('a', 'b'):
            source = f'notes/{name}.md'
            self.run_cli('note-create', {'source': source, 'text': 'original'}, session='seed')
            self.edit_as(source, 'original', 'modified', 'crash-session')
        before = {path: path.read_bytes() for path in (self.vault / 'notes').glob('*.md')}
        token = self.plan('--session', 'crash-session')['plan_id']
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
log.apply_restore(engine, log.session_key('crash-session'), 'claude', 'internal', None, sys.argv[4])
"""
        result = subprocess.run([sys.executable, '-c', script, str(ROOT / 'template/.claude/scripts'),
                                 self.vault, self.state, token], cwd=self.vault, timeout=30)
        self.assertEqual(result.returncode, 71)
        self.assertEqual(sum(path.read_bytes() != data for path, data in before.items()), 1)
        result = self.plan('--session', 'crash-session', '--apply', token)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertTrue(all(path.read_bytes() == data for path, data in before.items()))

    def test_a_stuck_rollback_never_reverts_a_note_a_newer_plan_restored(self):
        from unittest.mock import patch
        import beyin_v3_writelog as log
        for name in ('a', 'b', 'c'):
            source = f'notes/{name}.md'
            self.run_cli('note-create', {'source': source, 'text': 'original'}, session='seed')
            self.edit_as(source, 'original', 'changed', 'stuck')
        session = {path: path.read_bytes() for path in (self.vault / 'notes').glob('*.md')}
        engine = SyncEngine(self.vault, self.state)
        key = session_key('stuck')
        token = self.plan('--session', 'stuck')['plan_id']
        rewrite = log._rewrite
        def interrupt(*args):
            rewrite(*args)
            raise KeyboardInterrupt  # like a killed process: no in-process rollback
        with patch.object(log, '_rewrite', side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            log.apply_restore(engine, key, 'claude', 'internal', None, token)
        untouched = sorted(path for path, raw in session.items() if path.read_bytes() == raw)
        self.assertEqual(len(untouched), 2)
        with untouched[0].open('ab') as out:
            out.write(b'hand edit\n')
        hand = untouched[0].read_bytes()
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            log.apply_restore(engine, key, 'claude', 'internal', None, token)
        newer = self.plan('--session', 'stuck')['plan_id']
        self.assertEqual(self.plan('--session', 'stuck', '--apply', newer)['status'], 'committed')
        restored = {path: path.read_bytes() for path in session if path != untouched[0]}
        self.assertTrue(all(raw != session[path] for path, raw in restored.items()))
        with self.assertRaisesRegex(ValueError, 'rollback preserved'):
            log.apply_restore(engine, key, 'claude', 'internal', None, token)
        self.assertEqual(untouched[0].read_bytes(), hand)
        self.assertTrue(all(path.read_bytes() == raw for path, raw in restored.items()))

    def test_an_interrupted_plan_blocks_a_newer_plan_over_the_same_notes(self):
        from unittest.mock import patch
        import beyin_v3_writelog as log
        for name in ('a', 'b', 'c'):
            source = f'notes/{name}.md'
            self.run_cli('note-create', {'source': source, 'text': 'original'}, session='seed')
            self.edit_as(source, 'original', 'changed', 'cut')
        session = {path: path.read_bytes() for path in (self.vault / 'notes').glob('*.md')}
        engine = SyncEngine(self.vault, self.state)
        key = session_key('cut')
        token = self.plan('--session', 'cut')['plan_id']
        rewrite = log._rewrite
        def interrupt(*args):
            rewrite(*args)
            raise KeyboardInterrupt  # no remaining list: the retry compensates every selected note
        with patch.object(log, '_rewrite', side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            log.apply_restore(engine, key, 'claude', 'internal', None, token)
        mid = {path: path.read_bytes() for path in session}
        newer = self.plan('--session', 'cut')
        self.assertEqual(newer['pending_transactions'], [token])
        with self.assertRaisesRegex(ValueError, 'interrupted plan'):
            log.apply_restore(engine, key, 'claude', 'internal', None, newer['plan_id'])
        self.assertEqual({path: path.read_bytes() for path in session}, mid)
        self.assertEqual(self.plan('--session', 'cut', '--apply', token)['status'], 'rolled_back')
        self.assertEqual({path: path.read_bytes() for path in session}, session)
        fresh = self.plan('--session', 'cut')
        self.assertNotIn('pending_transactions', fresh)
        self.assertEqual(self.plan('--session', 'cut', '--apply', fresh['plan_id'])['status'], 'committed')
        self.assertTrue(all(path.read_bytes() != raw for path, raw in session.items()))

    def test_an_unreadable_restore_journal_blocks_apply(self):
        import beyin_v3_writelog as log
        self.run_cli('note-create', {'source': 'notes/a.md', 'text': 'original'}, session='seed')
        self.edit_as('notes/a.md', 'original', 'changed', 'junk')
        changed = (self.vault / 'notes/a.md').read_bytes()
        folder = self.vault / '.beyin-note-write/session-undo' / ('0' * 64)
        folder.mkdir(parents=True)
        (folder / 'transaction.json').write_bytes(b'{not json')
        plan = self.plan('--session', 'junk')
        self.assertEqual(plan['pending_transactions'], ['0' * 64])
        engine = SyncEngine(self.vault, self.state)
        with self.assertRaisesRegex(ValueError, 'interrupted plan'):
            log.apply_restore(engine, session_key('junk'), 'claude', 'internal', None, plan['plan_id'])
        self.assertEqual((self.vault / 'notes/a.md').read_bytes(), changed)

    def test_a_note_conflict_during_rollback_keeps_the_note_pending(self):
        from unittest.mock import patch
        import beyin_v3_writelog as log
        from beyin_v3_notes import NotePartialWrite
        for name in ('a', 'b'):
            source = f'notes/{name}.md'
            self.run_cli('note-create', {'source': source, 'text': 'original'}, session='seed')
            self.edit_as(source, 'original', 'changed', 'conflict')
        engine = SyncEngine(self.vault, self.state)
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
            log.apply_restore(engine, session_key('conflict'), 'claude', 'internal', None, token)
        journal = json.loads((self.vault / '.beyin-note-write/session-undo' / token / 'transaction.json').read_bytes())
        self.assertEqual((journal['status'], journal['remaining']), ('pending', [calls[0]]))

    def test_reviewed_plan_restores_two_notes_and_archives_created_note(self):
        before = {}
        for name in ('a', 'b'):
            source = f'notes/{name}.md'
            self.run_cli('note-create', {'source': source, 'text': 'original'}, session='seed')
            before[source] = (self.vault / source).read_bytes()
            self.edit_as(source, 'original', 'modified', 'apply-session')
        self.run_cli('note-create', {'source': 'notes/new.md', 'text': 'session creation'}, session='apply-session')
        created_bytes = (self.vault / 'notes/new.md').read_bytes()
        plan = self.plan('--session', 'apply-session', '--plan')
        result = self.plan('--session', 'apply-session', '--apply', plan['plan_id'])
        self.assertTrue(result['applied'])
        self.assertFalse((self.vault / 'notes/new.md').exists())
        self.assertEqual((self.vault / result['archived'][0]['archive']).read_bytes(), created_bytes)
        engine = SyncEngine(self.vault, self.state)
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
        self.run_cli('note-create', {'source': source, 'text': 'private body',
                                     'metadata': {'id': 'former', 'visibility': 'private'}},
                     session='former-session')
        from beyin_v3_sync import render
        (self.vault / source).write_text(render({'id': 'replacement'}, 'replacement body\n'),
                                        encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        engine.store.close()
        plan = self.plan('--session', 'former-session')
        self.assertIsNone(plan['client'])
        self.assertEqual(plan['notes'], [])

    def test_undo_chain_stops_at_a_previous_private_record_with_the_same_writer(self):
        from beyin_v3_sync import render
        source = 'notes/replaced.md'
        self.run_cli('note-create', {'source': source, 'text': 'former',
                                     'metadata': {'id': 'former', 'visibility': 'private'}}, session='same-writer')
        raw = (self.vault / source).read_bytes().decode('utf-8')
        self.edit_as(source, raw, render({'id': 'current', 'visibility': 'internal'}, 'current body\n'),
                     'same-writer')
        note, = self.plan('--session', 'same-writer')['notes']
        self.assertEqual((note['writes'], note['action']), (1, 'skip'))
        self.assertNotIn('target_sha256', note)
        self.assertNotIn('chain_break', note)

    def test_an_edit_during_a_later_backup_lookup_invalidates_an_earlier_candidate(self):
        from unittest.mock import patch
        import beyin_v3_writelog as write_log

        first, second = sorted(('notes/a.md', 'notes/b.md'), key=write_log.source_key)
        for source in (first, second):
            self.run_cli('note-create', {'source': source, 'text': 'baseline'}, session='other')
            self.edit_as(source, 'baseline', 'session change', 'undo-s')
        engine = SyncEngine(self.vault, self.state)
        backup = write_log._backup

        def change_first_note(vault, source, sha256, allowed):
            if source == second:
                path = vault / first
                path.write_bytes(path.read_bytes().replace(b'session change', b'hand edit'))
            return backup(vault, source, sha256, allowed)

        with patch.object(write_log, '_backup', side_effect=change_first_note):
            plan = write_log.undo_plan(engine.store, self.vault, session_key('undo-s'))
        self.assertEqual(plan['notes'][0],
                         {'action': 'skip', 'reason': 'a note changed while the plan was made'})
        self.assertEqual(plan['notes'][1]['action'], 'candidate')

    def test_a_foreign_row_between_own_writes_marks_the_partial_chain(self):
        source = 'notes/intervening.md'
        self.run_cli('note-create', {'source': source, 'text': 'zero'}, session='other')
        self.edit_as(source, 'zero', 'one', 'undo-s')
        self.edit_as(source, 'one', 'two', 'other')
        foreign_version = (self.vault / source).read_bytes()
        self.edit_as(source, 'two', 'three', 'undo-s')
        note, = self.plan('--session', 'undo-s')['notes']
        self.assertEqual((note['action'], note['writes'], note['chain_break']), ('candidate', 1, True))
        self.assertEqual(note['target_sha256'], hashlib.sha256(foreign_version).hexdigest())

    def test_bytes_before_that_the_index_never_held_are_not_offered(self):
        self.run_cli('note-create', {'source': 'notes/u.md', 'text': 'base'}, session='undo-t')
        note = self.vault / 'notes/u.md'
        note.write_bytes(note.read_bytes().replace(b'base', b'unindexed'))  # a save no sync has seen
        self.edit_as('notes/u.md', 'unindexed', 'mine', 'undo-s')
        plan = {n['source']: n for n in self.plan('--session', 'undo-s')['notes']}['notes/u.md']
        self.assertEqual((plan['action'], plan['reason']),
                         ('skip', 'the bytes before the session are not a retained revision of this note'))
        self.assertNotIn('target_sha256', plan)
        self.assertNotIn('backup', plan)

    def test_a_write_back_to_the_old_bytes_and_a_task_write_are_not_offered(self):
        self.run_cli('note-create', {'source': 'notes/e.md', 'text': 'same'}, session='undo-t')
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
        self.run_cli('note-create', {'source': 'notes/h.md', 'text': 'before'}, session='seed')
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
        self.run_cli('note-create', {'source': 'notes/rawhex.md', 'text': 'initial'}, session='seed')
        self.edit_as('notes/rawhex.md', 'initial', 'edited', raw_hex)
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'CODEX_THREAD_ID'):
            env.pop(name, None)
        env['CLAUDE_CODE_SESSION_ID'] = raw_hex
        for client in ((), ('--client', 'claude')):
            with self.subTest(client=client):
                done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                       '--state', str(self.state), 'session-undo', '--session', raw_hex, *client,
                                       '--plan'], text=True, encoding='utf-8', capture_output=True, timeout=60,
                                      env=env, cwd=str(self.vault))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                raw_plan = json.loads(done.stdout)
                self.assertEqual([n['source'] for n in raw_plan['notes']], ['notes/rawhex.md'])
                self.assertEqual(raw_plan['session'], session_key(raw_hex))


class ReceiptEvidenceTest(unittest.TestCase):
    """Receipt evidence from the write log (#967, part 5): derived at read time, never stored."""
    setUp, run_cli, connect = WriteLogTest.setUp, WriteLogTest.run_cli, WriteLogTest.connect
    edit_as = SessionWritesTest.edit_as

    def receipt(self, event_id, refs, session, *, cwd=None):
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'BEYIN_V3_SESSION_ID'):
            env.pop(name, None)
        env['CLAUDE_CODE_SESSION_ID'] = session
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), 'receipt', '--harness', 'claude', '--file', '-'],
                              input=json.dumps({'event_id': event_id, 'summary': 'synthetic work', 'refs': refs}),
                              text=True, encoding='utf-8', capture_output=True, timeout=60, env=env, cwd=str(cwd or self.vault))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_explicit_outside_work_is_its_own_category_without_vault_edits(self):
        from beyin_v3_writelog import receipt_evidence_for, snapshot_status
        from beyin_v3_projections import recent_receipts
        from beyin_v3_recap import source_filter
        engine = SyncEngine(self.vault, self.state)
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
        project = Path(self.temp.name) / 'project'
        project.mkdir()
        self.run_cli('note-create', {'source': 'notes/local.md', 'text': 'inside'}, session='shared')
        self.run_cli('note-create', {'source': 'notes/external.md', 'text': 'outside'}, session='shared', cwd=project)
        refs = ['notes/local.md', 'notes/external.md']
        for cwd in (project, self.vault):
            result = self.receipt('cross-project', refs, 'shared', cwd=cwd)
            self.assertEqual(result['evidence']['refs'], {refs[0]: 'no_row', refs[1]: 'written'})

    def test_the_issue_acceptance_cases(self):
        for name in ('a', 'b', 'c'):
            self.run_cli('note-create', {'source': f'notes/{name}.md', 'text': 'base'}, session='ev-other')
        self.edit_as('notes/a.md', 'base', 'changed', 'ev-s')
        verified = self.receipt('ev-1', ['notes/a.md'], 'ev-s')
        self.assertEqual((verified['status'], verified['evidence']['status']), ('succeeded', 'verified'))
        self.assertEqual(self.receipt('ev-2', ['notes/b.md'], 'ev-s')['evidence']['status'], 'claim_only')
        partial = self.receipt('ev-3', ['notes/a.md', 'notes/c.md'], 'ev-s')['evidence']
        self.assertEqual((partial['status'], partial['refs']), ('partial', {'notes/a.md': 'written', 'notes/c.md': 'no_row'}))
        # The receipt file holds no evidence: it stays immutable.
        self.assertNotIn('evidence', (self.vault / verified['source']).read_text(encoding='utf-8'))

    def test_a_replay_keeps_the_first_owner_and_its_time(self):
        self.run_cli('note-create', {'source': 'notes/r.md', 'text': 'base'}, session='ev-other')
        first = self.receipt('ev-r', ['notes/r.md'], 'ev-a')
        self.assertEqual(first['evidence']['status'], 'claim_only')
        self.edit_as('notes/r.md', 'base', 'later', 'ev-a')   # a write after the receipt
        self.edit_as('notes/r.md', 'later', 'other', 'ev-b')  # another session writes and replays it
        self.assertEqual(self.receipt('ev-r', ['notes/r.md'], 'ev-b')['evidence']['status'], 'claim_only')

    def test_a_name_in_two_unicode_forms_is_never_guessed(self):
        import beyin_v3_hook as hook
        import beyin_v3_writelog as write_log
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
        self.assertEqual(write_log._stored_form({split, 'duz.md'}, self.vault, composed), split if same else None)
        self.assertIsNone(write_log._stored_form({split}, self.vault, composed.upper()))
        self.assertIsNone(write_log._stored_form({split}, self.vault / 'yok', composed))

    def test_a_receipt_file_edited_after_acceptance_borrows_no_evidence(self):
        self.run_cli('note-create', {'source': 'notes/e.md', 'text': 'base'}, session='ev-other')
        self.run_cli('note-create', {'source': 'notes/f.md', 'text': 'base'}, session='ev-other')
        self.edit_as('notes/f.md', 'base', 'mine', 'ev-s')
        accepted = self.receipt('ev-e', ['notes/e.md'], 'ev-s')
        self.assertEqual(accepted['evidence']['status'], 'claim_only')
        import beyin_v3_writelog as write_log
        engine = SyncEngine(self.vault, self.state)
        try:
            event = dict(engine._receipt_event(accepted['source']), refs=['notes/f.md'])  # the file now names f.md
            self.assertEqual(write_log.receipt_evidence(engine.store, self.vault, event)['status'], 'unknown')
        finally:
            engine.store.close()

    def test_only_the_accepted_receipt_supplies_its_cutoff_and_owner(self):
        from datetime import datetime, timezone
        import beyin_v3_writelog as write_log
        self.run_cli('note-create', {'source': 'notes/after.md', 'text': 'initial'}, session='seed')
        first = self.receipt('accepted-first', ['notes/after.md'], 'initial-session')
        self.edit_as('notes/after.md', 'initial', 'later', 'initial-session')
        sync = SyncEngine(self.vault, self.state)
        event = sync._receipt_event(first['source'])
        self.assertEqual(write_log.receipt_evidence(sync.store, self.vault, event)['status'], 'claim_only')
        from beyin_v3_hook import receipt_context
        self.assertIn('Referenced writes at submission: claim_only', receipt_context(self.vault, self.state))
        for field, value in [('created_at', datetime.now(timezone.utc).isoformat()),
                             ('session', session_key('another-session')), ('harness', 'pi'),
                             ('summary', 'different claim')]:
            with self.subTest(field=field):
                altered = dict(event, **{field: value})
                self.assertEqual(write_log.receipt_evidence(sync.store, self.vault, altered)['status'],
                                 'unknown')

    def test_a_restored_receipt_cannot_certify_its_own_clock(self):
        from beyin_v3_sync import parse, render
        self.run_cli('note-create', {'source': 'notes/restored.md', 'text': 'sample'}, session='writer')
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

    def test_duplicate_refs_do_not_invalidate_available_evidence(self):
        self.run_cli('note-create', {'source': 'notes/repeated.md', 'text': 'sample'}, session='ev-s')
        item = self.receipt('repeat-ref', ['notes/repeated.md', 'notes/repeated.md'], 'ev-s')
        self.assertEqual(item['evidence']['status'], 'verified')
        self.assertEqual(item['evidence']['refs'], {'notes/repeated.md': 'written'})

    def test_terminal_labels_inconclusive_evidence_as_a_warning(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        import beyin_entry
        for status in ('claim_only', 'partial', 'unknown'):
            result = beyin_entry.human_result({'status': 'succeeded', 'evidence': {'status': status}}, 'receipt')
            self.assertIn('Uyarı: Kayıt kanıtı: ' + status, result)
        result = beyin_entry.human_result({'status': 'succeeded', 'evidence': {'status': 'verified'}}, 'receipt')
        self.assertIn('Kayıt kanıtı: verified', result)
        self.assertNotIn('Uyarı:', result)

    def test_a_private_ref_gives_unknown_with_no_detail(self):
        self.run_cli('note-create', {'source': 'notes/p.md', 'text': 'base', 'metadata': {'visibility': 'private'}},
                     session='ev-s')
        evidence = self.receipt('ev-p', ['notes/p.md'], 'ev-s')['evidence']
        self.assertEqual(evidence['status'], 'unknown')
        self.assertNotIn('refs', evidence)


class CheckpointTouchedTest(unittest.TestCase):
    """`checkpoint` lists the notes this session changed, from the write log (#968 item 4, part 6)."""
    setUp, run_cli, connect = WriteLogTest.setUp, WriteLogTest.run_cli, WriteLogTest.connect
    edit_as = SessionWritesTest.edit_as

    def checkpoint(self, session, *flags, cwd=None, request=None):
        env = inherited_env()
        for name in ('CLAUDE_CODE_SESSION_ID', 'PI_SESSION_ID', 'BEYIN_V3_SESSION_ID'):
            env.pop(name, None)
        env['CLAUDE_CODE_SESSION_ID'] = session
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), 'checkpoint', '--harness', 'claude', *flags, '--file', '-'],
                              input=json.dumps(request or {}), text=True, encoding='utf-8', capture_output=True, timeout=60, env=env,
                              cwd=str(cwd or self.vault))
        self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
        return json.loads(done.stdout)

    def test_the_issue_acceptance_case_and_what_stays_out(self):
        for name in ('a', 'b', 'c'):
            self.run_cli('note-create', {'source': f'notes/{name}.md', 'text': 'base'}, session='tc-other')
        self.edit_as('notes/a.md', 'base', 'fixed', 'tc-s')       # the goal: fix A
        self.edit_as('notes/b.md', 'base', 'also', 'tc-s')        # B changed too
        self.run_cli('note-create', {'source': 'notes/hidden.md', 'text': 'x', 'metadata': {'visibility': 'private'}},
                     session='tc-s')
        result = self.checkpoint('tc-s')
        self.assertEqual(result['touched']['status'], 'logged_so_far')
        self.assertEqual([(n['source'], n['kinds']) for n in result['touched']['notes']],
                         [('notes/a.md', ['cli']), ('notes/b.md', ['cli'])])
        self.assertNotIn('notes/c.md', json.dumps(result))
        self.assertNotIn('touched', self.checkpoint('tc-s', '--dry-run'))
        # The terminal output names them too, and a receipt shows its evidence status.
        sys.path.insert(0, str(ROOT / 'scripts'))
        import beyin_entry
        self.assertIn('notes/a.md, notes/b.md', beyin_entry.human_result(result, 'checkpoint', None))
        human = beyin_entry.human_result(
            dict(result, evidence={'status': 'partial'}), 'checkpoint', None)
        self.assertIn('Kayıt kanıtı: partial', human)
        self.assertIn('Bu oturumda değişen notlar (yazım kaydı):', human)

    def test_checkpoint_uses_the_write_log_key_for_raw_and_external_sessions(self):
        self.run_cli('note-create', {'source': 'notes/inside.md', 'text': 'sample'}, session='raw-session')
        inside = self.checkpoint('raw-session', '--session', 'raw-session')
        self.assertEqual([item['source'] for item in inside['touched']['notes']], ['notes/inside.md'])

        project = Path(self.temp.name) / 'project'
        project.mkdir()
        self.run_cli('note-create', {'source': 'notes/outside.md', 'text': 'sample'},
                     session='raw-session', cwd=project)
        for flags in ((), ('--session', 'raw-session')):
            with self.subTest(flags=flags):
                outside = self.checkpoint('raw-session', *flags, cwd=project)
                self.assertEqual([item['source'] for item in outside['touched']['notes']], ['notes/outside.md'])

    def test_checkpoint_receipt_and_touched_use_the_same_external_session(self):
        project = Path(self.temp.name) / 'project'
        project.mkdir()
        source = 'notes/update.md'
        self.run_cli('note-create', {'source': source, 'text': 'example'}, session='raw-id', cwd=project)
        request = {'receipt': {'event_id': 'checkpoint-evidence', 'summary': 'updated', 'refs': [source]}}
        result = self.checkpoint('raw-id', '--session', 'raw-id', cwd=project, request=request)
        self.assertEqual(result['evidence']['status'], 'verified')
        self.assertEqual(result['touched']['notes'], [{'source': source, 'kinds': ['cli']}])

    def test_explicit_hex_session_id_matching_the_environment_is_raw(self):
        raw = '1a' * 12
        self.run_cli('note-create', {'source': 'notes/hex.md', 'text': 'sample'}, session=raw)
        result = self.checkpoint(raw, '--session', raw)
        self.assertEqual([note['source'] for note in result['touched']['notes']], ['notes/hex.md'])

    def test_dry_run_with_a_store_does_not_read_touched(self):
        from beyin_v3_checkpoint import run_checkpoint
        sync = SyncEngine(self.vault, self.state)
        preview = run_checkpoint(sync, self.vault, self.state, {}, harness='claude', session='raw', dry_run=True)
        self.assertNotIn('touched', preview)

def key(rel):
    return hashlib.sha256(rel.encode('utf-8')).hexdigest()[:24]


if __name__ == '__main__':
    unittest.main()
