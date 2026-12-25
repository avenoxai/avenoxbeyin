"""Regression tests for live excluded_dirs enforcement across web Core endpoints."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_index import save as save_index_exclusions
import beyin_v3_sync as sync
import beyin_v3_web as web


class WebExcludedDirsContractTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / 'vault'
        self.state = root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'archive_proj').mkdir(parents=True)
        (self.vault / 'tasks').mkdir(parents=True)
        (self.vault / 'archive_proj' / 'tasks').mkdir(parents=True)
        self.state.mkdir()

        (self.vault / 'notes' / 'open.md').write_text(
            '---\nkind: note\ntitle: OpenDraft\nstatus: draft\n---\nsharedword open body\n',
            encoding='utf-8', newline='\n',
        )
        (self.vault / 'archive_proj' / 'plan.md').write_text(
            '---\nkind: note\ntitle: ExcludedDraft\nstatus: draft\n---\nsharedword excluded body\n',
            encoding='utf-8', newline='\n',
        )
        (self.vault / 'tasks' / 'open-task.md').write_text(
            '---\nid: open-task\nkind: task\ntitle: OpenTask\nstatus: active\nowner: owner\n---\nsharedword task\n',
            encoding='utf-8', newline='\n',
        )
        (self.vault / 'archive_proj' / 'tasks' / 'hidden-task.md').write_text(
            '---\nid: hidden-task\nkind: task\ntitle: HiddenTask\nstatus: active\nowner: owner\n---\nsharedword hidden task\n',
            encoding='utf-8', newline='\n',
        )

        sync.SyncEngine(self.vault, self.state).sync()
        self.cli = web.load_cli()
        self.core = web.Core(self.vault, self.state, self.cli)

        store = self.core.store()
        with store._connect() as db:
            rows = [json.loads(payload) for (payload,) in db.execute('SELECT payload FROM records').fetchall()]
        self.ids = {row['source']: row['id'] for row in rows}
        self.excluded_note_id = self.ids['archive_proj/plan.md']
        self.excluded_task_id = self.ids['archive_proj/tasks/hidden-task.md']

    def test_search_record_tasks_review_and_visible_task_hide_newly_excluded_dir(self):
        # Before exclusion, both folders are visible.
        self.assertIn('archive_proj/plan.md', [r['kaynak'] for r in self.core.search('sharedword')['sonuclar']])

        save_index_exclusions(self.state, self.vault, add=('archive_proj',))

        search_sources = [r['kaynak'] for r in self.core.search('sharedword')['sonuclar']]
        self.assertEqual(sorted(search_sources), ['notes/open.md', 'tasks/open-task.md'])

        task_sources = [t['kaynak'] for t in self.core.tasks()['gorevler']]
        self.assertEqual(task_sources, ['tasks/open-task.md'])
        self.assertEqual(self.core.tasks()['acik_sayilari']['toplam'], 1)

        self.assertIsNone(self.core.visible_task(self.excluded_task_id))

        with self.assertRaises(web.WebError) as raised:
            self.core.record(self.excluded_note_id)
        self.assertEqual(raised.exception.status, 404)

        review = self.core.review()
        draft_sources = [d['kaynak'] for d in review['taslaklar']]
        self.assertEqual(draft_sources, ['notes/open.md'])

    def test_set_status_refuses_newly_excluded_task(self):
        save_index_exclusions(self.state, self.vault, add=('archive_proj',))
        with self.assertRaises(web.WebError) as raised:
            self.core.set_status({'id': self.excluded_task_id, 'revizyon': 1, 'durum': 'done'})
        self.assertEqual(raised.exception.status, 404)

    def test_corrupt_index_settings_fail_closed_with_503_on_read_endpoints(self):
        (self.state / 'index.json').write_text('{broken', encoding='utf-8')
        for call in (
            lambda: self.core.search('sharedword'),
            self.core.tasks,
            lambda: self.core.record(self.ids['notes/open.md']),
            self.core.review,
            lambda: self.core.visible_task(self.ids['tasks/open-task.md']),
            self.core.receipts,
        ):
            with self.subTest(call=call), self.assertRaises(web.WebError) as raised:
                call()
            self.assertEqual(raised.exception.status, 503)

    def test_builtin_walk_skip_exclusion_remains_noop_for_non_matching_dir(self):
        # Matching receipts test semantics: excluding 'RECEIPTS' does not hide a Turkish-folded
        # directory that differs from the built-in casefold skip only when not present.
        save_index_exclusions(self.state, self.vault, add=('RECEIPTS',))
        sources = [r['kaynak'] for r in self.core.search('sharedword')['sonuclar']]
        self.assertIn('notes/open.md', sources)
        self.assertIn('archive_proj/plan.md', sources)


if __name__ == '__main__':
    unittest.main()
