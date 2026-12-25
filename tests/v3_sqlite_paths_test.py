"""The opening and the sync find their few records without reading every note, and miss none."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3 as core
import beyin_v3_homepages as homepages
import beyin_v3_projections as projections
from beyin_v3_sync import SyncEngine


@contextmanager
def observe(store):
    """The statements a store runs and the rows it gets back."""
    statements, fetched = [], []
    connect = store._connect

    @contextmanager
    def traced():
        with connect() as db:
            db.set_trace_callback(statements.append)
            db.row_factory = lambda cursor, row: fetched.append(row) or row
            yield db

    with patch.object(store, '_connect', traced):
        yield statements, fetched


def notes_in(rows):
    return sum('"source_sha256"' in str(row) for row in rows)


class SqlitePathsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.folder = "İşler'in"
        self.note('Core.md', 'root')
        self.note(self.folder + '/Core.md', 'core')
        self.note('other/Core.md', 'other')
        self.note(self.folder + '/Özet.md', 'hidden', visibility='private')
        self.note('tasks/kira.md', 'due', kind='task', due_at='2020-01-01')
        self.note('notes/idea.md', 'review', review_at='2020-01-01')
        self.engine = SyncEngine(self.vault, self.state)
        self.sync()
        self.reader = core.MemoryStore(self.state, self.vault, read_only=True)

    def note(self, source, key, **fields):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(('---\n' + json.dumps(dict(id=key, status='active', **fields)) + '\n---\n' + key + '\n').encode())

    def sync(self):
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def plan(self, statements, needle):
        sql, = [s for s in statements if needle in s]
        with self.reader._connect() as db:
            return ' '.join(row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + sql))

    def names(self, *names, folder=None):
        return [r['id'] for r in self.reader.source_snapshot(list(names), source_directory=folder or self.folder)['records']]

    def test_a_named_folder_is_looked_up_and_its_file_still_checked(self):
        with observe(self.reader) as (sql, rows):
            self.assertEqual(self.names('Özet.md', 'Core.md', 'Core.md'), ['core', 'core'])
        self.assertIn('markdown_source_lookup', self.plan(sql, 'FROM markdown_sources WHERE source IN'))
        self.assertEqual(notes_in(rows), 2)
        self.assertEqual(self.names('Core.md', folder='.'), ['root'])
        self.assertEqual(self.names('Core.md', folder=self.folder + '/'), [])
        self.note(self.folder + '/Core.md', 'core', visibility='private')  # not synced yet
        self.assertEqual(self.names('Core.md'), [])

    def test_due_tasks_and_reviews_read_only_their_own_notes(self):
        with observe(self.reader) as (sql, rows):
            due = self.reader.due_tasks_context()
            review = projections.review_health(self.reader, source_verified=True)
        self.assertEqual([r['id'] for r in due['records']], ['due'])
        self.assertEqual([r['id'] for r in review['due']], ['review'])
        for field in ('due_at', 'review_at'):
            self.assertIn('records_dates', self.plan(sql, field))
        self.assertEqual(notes_in(rows), 2)

    def test_a_write_by_an_older_release_ends_the_shortcuts(self):
        (self.vault / self.folder / 'extra.md').write_bytes(b'local')
        self.engine.store.ingest(dict(id='extra', text='local', source=self.folder + '/extra.md'))
        self.assertEqual(self.names('extra.md'), ['extra'])
        with self.engine.store._connect() as db:
            db.execute("INSERT INTO records VALUES ('replacement',?)", (core._json(dict(
                id='replacement', source='gone.md', visibility='private', supersedes=['due', 'review'])),))
        self.assertEqual(self.reader.due_tasks_context()['records'], [])
        self.assertEqual(projections.review_health(self.reader)['due_count'], 0)

    def test_a_private_note_that_replaces_another_still_retires_it(self):
        self.note('notes/yeni.md', 'yeni', visibility='private', supersedes=['due'])
        self.sync()
        self.assertEqual(self.reader._superseded_ids(), {'due'})
        self.assertEqual(self.reader.due_tasks_context()['records'], [])

    def test_an_index_of_an_older_release_answers_before_and_after_its_first_sync(self):
        with self.engine.store._connect() as db:
            for name in ('records_dates', 'records_homepages'):
                db.execute('DROP INDEX ' + name)
        for _ in range(2):
            self.assertEqual([r['id'] for r in self.reader.due_tasks_context()['records']], ['due'])
            self.assertEqual(self.names('Core.md'), ['core'])
            self.sync()

    def test_homepages_keep_table_order_escaped_keys_and_old_blobs(self):
        with self.engine.store._connect() as db:
            db.executemany('INSERT INTO records VALUES (?,?)', [
                ('z', r'{"workspace_ho\u006depage":true,"source":"first.md"}'),
                ('y', b'{"workspace_homepage":true,"source":"second.md"}'),
                ('a', '{"workspace_homepage":true,"source":"third.md"}')])
        with observe(self.engine.store) as (sql, rows), patch.object(
                self.engine, 'note_read', return_value={'content': None}) as read:
            homepages.reconcile(self.engine)
        self.assertEqual([call.args[0] for call in read.call_args_list], ['first.md', 'second.md', 'third.md'])
        self.assertIn('records_homepages', self.plan(sql, 'workspace_homepage'))


if __name__ == '__main__':
    unittest.main()
