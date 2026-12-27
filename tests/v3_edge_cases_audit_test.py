#!/usr/bin/env python3
import json
from pathlib import Path
import sqlite3, subprocess, sys, tempfile, unicodedata
import unittest
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
import beyin_v3 as runtime
from beyin_v3_sync import SyncEngine, parse as parse_frontmatter
from beyin_v3 import pack_context, MemoryStore, RevisionConflict, ReceiptConflict
from beyin_v3_projections import recent_receipts
from beyin_v3_compact import compact
from v3_package_helpers import inherited_env

class TestV3EdgeCasesAndResilience(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_frontmatter(self):
        for header in ('title:\n\t- value', 'metadata:\n\tkey: value', 'title:\n\tvalue',
                       'nested:\n  deep:\n    level: 3', 'title: "unclosed', 'key' + ' ' * 50000 + ': value'):
            with self.assertRaises(ValueError):
                parse_frontmatter(f"---\n{header}\n---")
        parsed, _ = parse_frontmatter('---\ntitle: "A\\tB"\n---')
        self.assertEqual(parsed['title'], "A\tB")
    def test_context_budget_and_mixed_paths(self):
        records = [dict(id='a', source=r'notes\İstanbul.md', text='İstanbul ı İ ğ ş'),
                   dict(id='b', source=r'notes/b\c.md', text='Emoji: 😀')]
        with self.assertRaises(ValueError):
            pack_context(records, limit=2, budget_chars=-1)
        for budget in (0, 1):
            result = pack_context(records, limit=2, budget_chars=budget)
            self.assertEqual(result['records'], [])
            self.assertTrue(result['truncated'])
        self.assertEqual(len(pack_context(records, limit=2, budget_chars=8000)['records']), 2)
    def test_decomposed_query(self):
        note_path = self.vault / 'İstanbul_projesi.md'
        note_path.write_text("---\ntitle: İstanbul NFC\n---\nÖzel Türkçe içerik ve projesi.\n", encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        nfd_query = unicodedata.normalize('NFD', 'İstanbul')
        self.assertGreaterEqual(len(engine.store.retrieve(nfd_query, limit=5)['records']), 1)
    def test_05_recent_receipts_corrupted_payload_tolerance(self):
        self.db.execute('INSERT INTO receipts VALUES (?,?)', ('r1', '{invalid}'))
        self.db.execute('INSERT INTO receipts VALUES (?,?)', ('r2', '{"event_id": "r2", "summary": "test"'))
        self.db.execute('INSERT INTO receipts VALUES (?,?)', ('r3', '{"event_id": "r3", "summary": "no date"}'))
        result = recent_receipts(self.db, days=7, limit=20)
        self.assertEqual((result['undated_omitted'], len(result['items'])), (3, 0))
    def test_06_malformed_tasks_and_trailing_whitespace(self):
        (self.vault / 'tasks').mkdir(exist_ok=True)
        task_data = {"source": "tasks/t1.md", "text": "This is a task body.", "metadata": {"id": "t1",
                "status": "inbox", "owner": "jules", "project": "test"}}
        task_file = self.root / 'task.json'
        task_file.write_text(json.dumps(task_data), encoding='utf-8')
        res = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
             '--state', str(self.state), 'task-create', '--file', str(task_file)],
            capture_output=True, text=True, env=inherited_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        task_path = self.vault / 'tasks/t1.md'
        self.assertTrue(task_path.exists())
        content = task_path.read_text(encoding='utf-8')
        content += "\n- [ ] Missing date task with trailing whitespace   \n"
        content += "\n- [x] Done missing date task\n"
        task_path.write_text(content, encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        self.assertGreaterEqual(engine.sync()['indexed'], 1)
    def test_08_concurrency_torture_on_compaction(self):
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir(exist_ok=True)
        last_session, limits_file = companion / 'Last-Session.md', self.state / 'companion-limits.json'
        limits_file.write_text(json.dumps({'schema': 1, 'Last-Session.md': 2000, 'Threads.md': 8000}), encoding='utf-8')
        initial_content = "# Son oturum\n\n" + "\n\n".join(
            f"## 2026-10-01 10:{i:02d} · session-{i} · {i:08x}\n- Long summary description for session {i}."
            for i in range(40))
        last_session.write_text(initial_content, encoding='utf-8')
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda _: compact(self.vault, self.state, dry_run=False), range(10)))
        self.assertLessEqual(len(last_session.read_text(encoding='utf-8')), 2500)
        self.assertTrue(list((companion / 'Arşiv').glob('*.md')))

    def test_09_disaster_recovery_rebuild_from_markdown(self):
        engine = SyncEngine(self.vault, self.state)
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'tasks').mkdir(exist_ok=True)
        for i in range(15):
            note = self.vault / f'notes/note_{i}.md'
            note.write_text(f"---\ntitle: Note {i}\ntags: [research, test]\n---\nBody content for note {i}\n", encoding='utf-8')
        for i in range(5):
            task = self.vault / f'tasks/task_{i}.md'
            task.write_text(f"---\nkind: task\nid: task-{i}\ntitle: Task {i}\nstatus: active\n---\nTask text {i}\n", encoding='utf-8')
        engine.sync()
        db_path = self.state / 'memory.sqlite3'
        self.assertTrue(db_path.exists())
        db = sqlite3.connect(db_path)
        count_before = db.execute("SELECT count(*) FROM records").fetchone()[0]
        db.close()
        self.assertEqual(count_before, 20)
        db_path.unlink()
        fresh_engine = SyncEngine(self.vault, self.state)
        fresh_engine.sync()
        db2 = sqlite3.connect(db_path)
        count_after = db2.execute("SELECT count(*) FROM records").fetchone()[0]
        db2.close()
        self.assertEqual(count_after, 20, "SyncEngine must fully restore all records from Markdown")

    def test_10_multi_agent_concurrency_revision_and_receipt_conflicts(self):
        store = MemoryStore(self.state, self.vault)
        (self.vault / 'tasks').mkdir(exist_ok=True)
        (self.vault / 'notes').mkdir(exist_ok=True)
        task_path = self.vault / 'tasks/shared_task.md'
        task_path.write_text("Task body content", encoding='utf-8')
        task = store.ingest({"id": "shared-task", "source": "tasks/shared_task.md", "kind": "task",
            "text": "Task body content", "title": "Shared Task", "status": "active", "revision": 1})
        self.assertEqual(task['revision'], 1)
        # Agent A successfully updates task to revision 2
        self.assertEqual(store.update_task("shared-task", 1, {"status": "done"})['revision'], 2)
        # Agent B attempts update with stale revision 1 -> must raise RevisionConflict
        with self.assertRaises(RevisionConflict):
            store.update_task("shared-task", 1, {"status": "inbox"})
        note_path = self.vault / 'notes/reference_note.md'
        note_path.write_text("Common reference note content", encoding='utf-8')
        store.ingest({"id": "ref-note", "source": "notes/reference_note.md", "kind": "note", "text": "Common reference note content"})
        for harness in runtime.HARNESSES:
            rc = store.submit_receipt(f"evt-{harness}", f"Summary by {harness}", ["notes/reference_note.md"], harness)
            self.assertEqual(rc.get('status'), 'succeeded')
        with self.assertRaises(ReceiptConflict):
            store.submit_receipt("evt-claude", "TAMPERED DIFFERENT SUMMARY", ["notes/reference_note.md"], "claude")

    def test_11_project_scopes_strict_cross_project_isolation(self):
        (self.vault / 'alpha').mkdir(exist_ok=True)
        (self.vault / 'beta').mkdir(exist_ok=True)
        (self.vault / 'alpha/plan.md').write_text("Alpha secret roadmap and strategy.", encoding='utf-8')
        (self.vault / 'beta/plan.md').write_text("Beta unrelated documentation.", encoding='utf-8')
        scopes_config = {"folders": {"alpha": "project-alpha", "beta": "project-beta"}, "shared_unscoped": False}
        (self.vault / runtime.PROJECT_SCOPES_FILE).write_text(json.dumps(scopes_config), encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        alpha_res = engine.store.retrieve("roadmap documentation", project="project-alpha", limit=5)
        sources_found = [r['source'] for r in alpha_res['records']]
        self.assertIn("alpha/plan.md", sources_found)
        self.assertNotIn("beta/plan.md", sources_found, "Cross-project leakage! Beta records must not appear in project-alpha query")
