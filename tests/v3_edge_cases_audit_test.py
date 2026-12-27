"""Edges of the runtime: tiny budgets, damaged rows and input, two writers at once, a lost database."""
import contextlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'tests'))

import beyin_v3 as runtime
from beyin_v3_sync import SyncEngine, parse as parse_frontmatter
from beyin_v3 import pack_context, MemoryStore, RevisionConflict, ReceiptConflict
from beyin_v3_projections import recent_receipts, _receipt_instant
from beyin_v3_compact import compact
from v3_package_helpers import inherited_env, run_python
import v3_passage_test as passage


class TestV3EdgeCasesAndResilience(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()

    def note(self, source, text):
        path = self.vault / source
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_pack_context_extreme_budgets(self):
        records = [
            {'id': 'a1', 'source': 'notes/a.md', 'text': 'This is a normal sized sentence for testing.'},
            {'id': 'b1', 'source': 'notes/b.md', 'text': 'Short.'},
        ]
        with self.assertRaises(ValueError):
            pack_context(records, limit=2, budget_chars=-1)
        for budget in (0, 1):
            with self.subTest(budget=budget):
                result = pack_context(records, limit=2, budget_chars=budget)
                self.assertEqual((result['records'], result['truncated']), ([], True))
        self.assertIsInstance(pack_context(records, limit=2, budget_chars=50), dict)

    def test_odd_names_and_letters_are_packed_and_found(self):
        for records in ([{'id': 'turk1', 'source': 'notes/İstanbul.md', 'text': 'İstanbul ı İ ğ ş'}],
                        [{'id': 'emoji', 'source': 'notes/a.md', 'text': 'Emoji: \U0001F600'}],
                        [{'id': 'a1', 'source': 'notes\\a.md', 'text': 'Mixed path separators.'},
                         {'id': 'b1', 'source': 'notes/b\\c.md', 'text': 'Short.'}]):
            with self.subTest(records=records):
                self.assertEqual(len(pack_context(records, limit=2, budget_chars=8000)['records']), len(records))
        self.assertEqual(parse_frontmatter('---\ntitle: İstanbul\n---')[0]['title'], 'İstanbul')
        self.note('İstanbul_projesi.md', '---\ntitle: İstanbul NFC\n---\nÖzel Türkçe içerik ve projesi.\n')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        found = engine.store.retrieve(unicodedata.normalize('NFD', 'İstanbul'), limit=5)
        self.assertGreaterEqual(len(found['records']), 1)

    def test_calendar_edges_of_a_receipt(self):
        self.assertIsNotNone(_receipt_instant('2024-02-29T23:59:59Z'))
        for stamp in ('2024-02-30T10:00:00Z', '2024-12-32T10:00:00Z'):
            with self.subTest(stamp):
                self.assertIsNone(_receipt_instant(stamp))

    def test_damaged_receipts_do_not_break_the_list(self):
        with contextlib.closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            db.executemany('INSERT INTO receipts VALUES (?,?)', [
                ('r1', '{invalid}'), ('r2', '{"event_id": "r2", "summary": "test"'),
                ('r3', '{"event_id": "r3", "summary": "no date"}')])
            result = recent_receipts(db, days=7, limit=20)
        self.assertEqual((result['undated_omitted'], result['items']), (3, []))

    def test_a_task_from_the_command_syncs_with_lines_added_by_hand(self):
        request = self.root / 'task.json'
        request.write_text(json.dumps({'source': 'tasks/t1.md', 'text': 'This is a task body.', 'metadata': {
            'id': 't1', 'status': 'inbox', 'owner': 'jules', 'project': 'test'}}), encoding='utf-8')
        done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'task-create',
                                                         '--file', request], self.root, inherited_env())
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(self.vault / 'tasks/t1.md', 'a', encoding='utf-8') as task:
            task.write('\n- [ ] Missing date task with trailing whitespace   \n\n- [x] Done missing date task\n')
        self.assertGreaterEqual(SyncEngine(self.vault, self.state).sync()['indexed'], 1)

    def test_ten_compactions_at_once_lose_nothing_and_raise_nothing(self):
        (self.state / 'companion-limits.json').write_text(
            json.dumps({'schema': 1, 'Last-Session.md': 2000, 'Threads.md': 8000}), encoding='utf-8')
        summaries = [f'- Long summary description for session {i}.' for i in range(40)]
        last_session = self.note('🔮 850-Companion/Last-Session.md', '# Son oturum\n\n' + '\n\n'.join(
            f'## 2026-10-01 10:{i:02d} · session-{i} · {i:08x}\n{summary}' for i, summary in enumerate(summaries)))
        errors = []

        def worker():
            try:
                compact(self.vault, self.state, dry_run=False)
            except Exception as error:
                errors.append(repr(error))

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        left = last_session.read_text(encoding='utf-8')
        self.assertLessEqual(len(left), 2500)
        archived = [path.read_text(encoding='utf-8') for path in (last_session.parent / 'Arşiv').glob('*.md')]
        self.assertGreaterEqual(len(archived), 1)
        self.assertEqual([summary for summary in summaries if summary not in left + ''.join(archived)], [])

    def test_a_lost_database_is_rebuilt_from_the_notes(self):
        for i in range(15):
            self.note(f'notes/note_{i}.md',
                      f'---\ntitle: Note {i}\ntags: [research, test]\n---\nBody content for note {i}\n')
        for i in range(5):
            self.note(f'tasks/task_{i}.md',
                      f'---\nkind: task\nid: task-{i}\ntitle: Task {i}\nstatus: active\n---\nTask text {i}\n')
        database = self.state / 'memory.sqlite3'
        for run in ('first', 'after the loss'):
            with self.subTest(run):
                SyncEngine(self.vault, self.state).sync()
                with contextlib.closing(sqlite3.connect(database)) as db:
                    self.assertEqual(db.execute('SELECT count(*) FROM records').fetchone()[0], 20)
                database.unlink()

    def test_a_stale_revision_and_a_changed_receipt_are_conflicts(self):
        store = MemoryStore(self.state, self.vault)
        self.note('tasks/shared_task.md', 'Task body content')
        task = store.ingest({'id': 'shared-task', 'source': 'tasks/shared_task.md', 'kind': 'task',
                             'text': 'Task body content', 'title': 'Shared Task', 'status': 'active', 'revision': 1})
        self.assertEqual(task['revision'], 1)
        self.assertEqual(store.update_task('shared-task', 1, {'status': 'done'})['revision'], 2)
        with self.assertRaises(RevisionConflict):
            store.update_task('shared-task', 1, {'status': 'inbox'})

        note = 'notes/reference_note.md'
        self.note(note, 'Common reference note content')
        store.ingest({'id': 'ref-note', 'source': note, 'kind': 'note', 'text': 'Common reference note content'})
        for harness in runtime.HARNESSES:
            receipt = store.submit_receipt(f'evt-{harness}', f'Summary by {harness}', [note], harness)
            self.assertEqual(receipt.get('status'), 'succeeded')
        with self.assertRaises(ReceiptConflict):
            store.submit_receipt('evt-claude', 'TAMPERED DIFFERENT SUMMARY', [note], 'claude')

    def test_a_project_query_never_returns_another_projects_note(self):
        self.note('alpha/plan.md', 'Alpha secret roadmap and strategy.')
        self.note('beta/plan.md', 'Beta unrelated documentation.')
        self.note(runtime.PROJECT_SCOPES_FILE, json.dumps(
            {'folders': {'alpha': 'project-alpha', 'beta': 'project-beta'}, 'shared_unscoped': False}))
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        found = engine.store.retrieve('roadmap documentation', project='project-alpha', limit=5)['records']
        self.assertEqual([record['source'] for record in found], ['alpha/plan.md'])

    def test_hook_malformed_inputs_never_crash(self):
        for payload in (b'', b'{', b'\xef\xbb\xbf{}', b'{"foo": "' + b'a' * 1100000 + b'"}'):
            with self.subTest(size=len(payload)):
                # Without inherited_env() an agent session's BEYIN_V3_SKIP answers {} before any parsing.
                done = subprocess.run([sys.executable, str(ROOT / 'template/.claude/scripts/beyin_v3_hook.py'),
                                       '--vault', str(self.vault), '--state', str(self.state), '--harness', 'codex'],
                                      input=payload, capture_output=True, env=inherited_env(), timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
                self.assertIsInstance(json.loads(done.stdout), dict)

    def test_the_codex_renderer_prints_a_turkish_path_to_a_cp1252_pipe(self):
        vault = self.root / 'kasa-Şule'
        vault.mkdir()
        home = str(self.root / 'home')
        env = inherited_env(PYTHONIOENCODING='cp1252', PYTHONUTF8='0', HOME=home, USERPROFILE=home, APPDATA=home)
        done = run_python(ROOT / 'template/.claude/scripts/render_codex_hooks.py',
                          ['--vault', vault, '--platform', 'windows'], self.root, env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        self.assertIn('kasa-Şule', done.stdout.decode('utf-8'))
        self.assertTrue((vault / '.codex/hooks.json').is_file())


class SupersedeTest(passage.Vault):
    """#201: five versions of one rule; every read route serves only the current one."""

    def test_only_the_current_version_is_served(self):
        # Older versions repeat the query words, so they are the stronger lexical match. If retired
        # notes were filtered after ranking, limit=1 would pick an old version.
        old = 'Hesap yönlendirme kuralı: hesap yönlendirme kuralı gereği {} hesap önce kullanılır.'
        query = 'hesap yönlendirme kuralı'
        self.ingest('rule-v1', old.format('birinci'), 'knowledge/rule-v1.md', status='superseded')
        self.ingest('rule-v2', old.format('ikinci'), 'knowledge/rule-v2.md')
        self.ingest('rule-v3', old.format('üçüncü'), 'knowledge/rule-v3.md', supersedes=['rule-v2'])
        self.ingest('rule-v4', old.format('dördüncü'), 'knowledge/rule-v4.md', supersedes=['knowledge/rule-v3'])
        self.ingest('rule-v5', 'Hesap yönlendirme kuralı: beşinci hesap önce.', 'knowledge/rule-v5.md',
                    supersedes=['[[rule-v4]]'])
        for route in (self.store.retrieve, self.strict):
            for limit in (1, 5):
                with self.subTest(route=route.__name__, limit=limit):
                    found = route(query, statuses=('active',), limit=limit)['records']
                    self.assertEqual([record['id'] for record in found], ['rule-v5'])

    def test_a_note_naming_itself_by_link_is_not_retired(self):
        # _validate rejects a record naming its own id; a link or path to itself slips past it.
        for name, value in (('a', '[[a]]'), ('b', 'knowledge/b')):
            with self.subTest(value=value):
                self.ingest('md-' + name, f'Zirkon {name} kovası tek karar.', f'knowledge/{name}.md', supersedes=[value])
                ids = [r['id'] for r in self.store.retrieve(f'zirkon {name} kovası karar')['records']]
                self.assertIn('md-' + name, ids)


if __name__ == '__main__':
    unittest.main()
