"""Write log: which client session wrote which note revision (#771 item 4, base for #966-#968)."""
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
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine
from beyin_v3_retention import prune_events
from v3_package_helpers import inherited_env


def session_key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()[:24]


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

    def rows(self):
        with self.connect() as db:
            return db.execute('SELECT w.session, w.harness, w.kind, e.record_id, e.record FROM write_log w '
                              'JOIN events e ON e.sequence = w.event_sequence ORDER BY w.event_sequence').fetchall()

    def test_cli_writes_are_logged_per_session_with_the_written_revision(self):
        self.run_cli('note-create', {'source': 'notes/a.md', 'text': 'first body'}, session='session-one')
        source = (self.vault / 'notes/a.md').read_bytes()
        expected = hashlib.sha256(source).hexdigest()
        self.run_cli('note-edit', {'source': 'notes/a.md', 'expected_sha256': expected,
                                   'edits': [{'old': 'first body', 'new': 'second body'}]}, session='session-two')
        rows = self.rows()
        self.assertEqual([(r[0], r[1], r[2]) for r in rows],
                         [(session_key('session-one'), 'claude', 'cli'), (session_key('session-two'), 'claude', 'cli')])
        # Each row points at the event whose snapshot has the bytes that session wrote.
        self.assertEqual(json.loads(rows[0][4])['source_sha256'], expected)
        self.assertEqual(json.loads(rows[1][4])['source_sha256'],
                         hashlib.sha256((self.vault / 'notes/a.md').read_bytes()).hexdigest())
        self.assertEqual(rows[0][3], rows[1][3])

    def test_no_session_writes_no_row_and_the_table_holds_no_path_or_text(self):
        self.run_cli('note-create', {'source': 'notes/b.md', 'text': 'plain body'})
        with self.connect() as db:
            # No session write yet: the schema stays as before (no new table).
            self.assertEqual(db.execute("SELECT name FROM sqlite_master WHERE name='write_log'").fetchall(), [])
        self.run_cli('note-create', {'source': 'notes/b2.md', 'text': 'session body'}, session='session-four')
        self.assertEqual(len(self.rows()), 1)
        with self.connect() as db:
            columns = [row[1] for row in db.execute('PRAGMA table_info(write_log)')]
        self.assertEqual(columns, ['event_sequence', 'session', 'harness', 'at', 'kind'])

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
        self.run_cli('note-create', {'source': 'notes/m.md', 'text': 'pi body'}, extra_env={'PI_SESSION_ID': 'only-pi'})
        self.assertEqual([(r[0], r[1]) for r in self.rows()], [(session_key('only-pi'), 'pi')])

    def test_a_later_restore_of_the_same_bytes_is_not_claimed(self):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location('beyin_v3_cli_under_test', ROOT / 'scripts/beyin_v3.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        note = self.vault / 'notes/r.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        mine, other = b'# R\n\nfirst\n', b'# R\n\nother\n'
        writer = SyncEngine(self.vault, self.state)
        try:
            note.write_bytes(mine)  # this writer's revision, indexed by its own sync
            writer.sync()
            others = SyncEngine(self.vault, self.state)  # another client changes it, then restores the bytes
            note.write_bytes(other)
            others.sync()
            note.write_bytes(mine)
            others.sync()
            others.store.close()
            with mock.patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': 'restore-session'}):
                os.environ.pop('PI_SESSION_ID', None)
                cli.log_session_write(writer, {'source': 'notes/r.md', 'sha256': hashlib.sha256(mine).hexdigest()},
                                      self.vault)
        finally:
            writer.store.close()
        with self.connect() as db:
            claimed = db.execute('SELECT event_sequence FROM write_log').fetchall()
            first = db.execute('SELECT min(sequence) FROM events').fetchone()[0]
        self.assertEqual(claimed, [(first,)])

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
                revision = json.loads(db.execute('SELECT payload FROM records WHERE id=?', ('t-' + name,)).fetchone()[0])['revision']
            updated = self.run_cli('task-update', {'id': 't-' + name, 'expected_revision': revision,
                                                   'changes': {'status': 'done'}}, session='task-' + name)
            self.assertEqual(json.loads(self.rows()[-1][4])['source_sha256'], updated['source_sha256'])
        self.assertEqual([r[0] for r in self.rows()], [session_key('task-sha'), session_key('task-replay')])

    def test_a_homepage_edit_with_many_cells_names_its_final_revision(self):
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
        self.assertEqual([r[0] for r in rows], [session_key('home-session')])
        self.assertEqual(json.loads(rows[0][4])['source_sha256'], result['sha256'])

    def test_rows_go_with_their_pruned_event_and_only_those(self):
        self.run_cli('note-create', {'source': 'notes/c.md', 'text': 'gone body'}, session='session-three')
        self.run_cli('note-create', {'source': 'notes/e.md', 'text': 'kept body'}, session='session-five')
        with self.connect() as db:
            gone, kept = [row[0] for row in db.execute('SELECT event_sequence FROM write_log ORDER BY event_sequence')]
            db.execute('DELETE FROM events WHERE sequence=?', (gone,))
            prune_events(db, time.time(), 0)
            db.commit()
            self.assertEqual([row[0] for row in db.execute('SELECT event_sequence FROM write_log')], [kept])


if __name__ == '__main__':
    unittest.main()
