"""Source snapshots check the file and visibility, even on a fast lookup."""
from contextlib import contextmanager
import hashlib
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


class SourceSnapshotTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = core.MemoryStore(root / 'state', self.vault)
        self.addCleanup(self.store.close)
        self.virtual = {}
        with self.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS markdown_sources(id TEXT PRIMARY KEY, source TEXT NOT NULL)')

    def own(self, id, source):
        with self.store._connect() as db:
            db.execute('INSERT OR REPLACE INTO markdown_sources VALUES (?,?)', (id, source))

    def add(self, id, source, virtual=False, owned=True, **changes):
        data = ('Synthetic source ' + id).encode('utf-8')
        record = dict(id=id, source=source, text=id + ' 🧠 ' + 'body ' * 200,
                      visibility='internal', source_sha256=hashlib.sha256(data).hexdigest())
        record.update(changes)
        if virtual:
            # Quotes/backslashes cannot be filenames on Windows. Keep them as
            # synthetic DB sources with the same source/hash proof in both paths.
            self.virtual[self.vault / source] = data
            with self.store._connect() as db:
                db.execute('INSERT INTO records VALUES (?,?)', (id, core._json(record)))
        else:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_bytes(data)
            self.store.ingest(record)
        if owned:
            self.own(id, source)

    def ids(self, names, **options):
        result = self.store.source_snapshot(names, budget_chars=100000, **options)
        self.assertEqual(result['citations'], [dict(id=r['id'], source=r['source']) for r in result['records']])
        return [r['id'] for r in result['records']]

    def test_visibility_directory_preference_and_stale_sources(self):
        self.add('ordinary', 'notes/Other.md')
        self.add('false-positive', 'notes/Unrelated.md', title='Core.md Güncel.md')
        self.add('long', 'other-companion/long/Core.md')
        self.add('plain', 'Core.md', owned=False)
        # Equal candidate keys must retain ORDER BY id, not insertion order.
        self.add('z-tie', 'echo/Core.md')
        self.add('a-tie', 'echo/Core.md')
        self.add('private', 'diary/Threads.md', visibility='private')
        self.add('sensitive', 'private/Threads.md')
        self.add('public', 'public/Threads.md', visibility='public', owned=False)
        for key, value in [('trust', 'untrusted'), ('trusted', False),
                           ('status', 'untrusted'), ('kind', 'untrusted')]:
            self.add('hidden-' + key, key + '/Core.md', **{key: value})
        self.add('rejected', 'rejected/Core.md', kind='inference', validity='rejected',
                 rejected_reason='Synthetic correction', rejected_at='2026-10-09')
        self.add('legacy-rejected', 'legacy/Core.md', kind='preference', status='rejected')
        self.add('stale', 'stale/Core.md')
        (self.vault / 'stale/Core.md').write_text('Changed source', encoding='utf-8')
        self.add('deleted', 'deleted/Threads.md')
        (self.vault / 'deleted/Threads.md').unlink()
        for name in ('Güncel.md', 'Arşiv', 'Arşiv.md', 'Journal.md', 'Kurallar.md'):
            self.add(name, 'Arşiv/' + name)
        self.add('quote', 'Arşiv/"Güncel".md', virtual=True, owned=False)
        self.add('backslash-directory', 'Arşiv\\folder/Last-Session.md', virtual=True)
        self.add('knowledge', 'knowledge/index.md')
        self.add('wrong-index', 'index.md')
        names = ['Core.md', 'Threads.md', 'Güncel.md', 'Arşiv', 'Arşiv.md', '"Güncel".md',
                 'Last-Session.md', 'Journal.md', 'Kurallar.md', 'Missing.md', 'Core.md']
        read_bytes = Path.read_bytes
        source_check = self.store._source

        def read(path):
            return self.virtual[path] if path in self.virtual else read_bytes(path)

        def verify(source, **options):
            return source if self.vault / source in self.virtual else source_check(source, **options)

        with patch.object(Path, 'read_bytes', read), patch.object(self.store, '_source', verify):
            expected = ['a-tie', 'public', 'Güncel.md', 'Arşiv', 'Arşiv.md', 'quote',
                        'backslash-directory', 'Journal.md', 'Kurallar.md', 'a-tie']
            self.assertEqual(self.ids(names), expected)
            self.assertEqual(self.ids(names, audience='public'), ['public'])
            self.assertEqual(self.ids(names, source_directory='Arşiv'), expected[2:6] + expected[7:9])
            self.assertEqual(self.ids(names, source_directory='echo'), ['a-tie', 'a-tie'])
            self.assertEqual(self.ids(['index.md'], source_directory='knowledge'), ['knowledge'])
            self.assertEqual(self.ids(names + [f'absent-{i}.md' for i in range(1100)]), expected)
            result = self.store.source_snapshot(names, budget_chars=20000)
            self.assertEqual(result['stale_excluded'], 2)
            # The companion checks for changed rules even when it requests no text.
            self.assertEqual(self.store.source_snapshot(names, budget_chars=0)['stale_excluded'], 2)
            self.assertEqual(result['missing_sources'], ['Missing.md'])
        # Check each gate without a better ranked namesake hiding a leak.
        for folder in ('trust', 'trusted', 'status', 'kind', 'rejected', 'legacy', 'diary', 'private'):
            with self.subTest(folder=folder):
                self.assertEqual(self.ids(['Core.md', 'Threads.md'], source_directory=folder), [])
        self.assertEqual(self.ids(['Threads.md'], source_directory='diary', audience='private'), ['private'])

    def test_an_archived_or_replaced_file_is_not_shown_as_current(self):
        self.add('core', 'echo/Core.md', durum='Arşiv')
        self.add('rule', 'echo/Kurallar.md')
        self.add('new', 'notes/Yeni.md', visibility='private', supersedes=['rule'])
        self.add('today', 'echo/Last-Session.md')
        found = self.store.source_snapshot(['Core.md', 'Kurallar.md', 'Last-Session.md'], source_directory='echo')
        self.assertEqual([row['id'] for row in found['records']], ['today'])

    def test_clipping_keeps_journal_tail_and_both_ends_of_rules(self):
        # #374. Check what a user can read, including the space reclaimed from a short note.
        names = ['Core.md', 'Journal.md', 'Kurallar.md', 'Short.md']
        for name in names:
            self.add(name, 'echo/' + name, text='tiny' if name == 'Short.md' else 'start' + 'ş' * 3000 + 'end')
        for budget in (0, 100, 2000, 20000):
            with self.subTest(budget=budget):
                result = self.store.source_snapshot(names, budget_chars=budget, text_transform=lambda n, t: n + ':' + t)
                self.assertEqual(result['truncated'], budget < 20000)
                if budget < 2000:
                    self.assertEqual((result['records'], result['citations'], result['missing_sources']), ([], [], names))
                    continue
                self.assertLessEqual(len(core._json(result)), budget)
                core_text, journal, rules, short = [r['text'] for r in result['records']]
                self.assertTrue(core_text.startswith('Core.md:start'))
                self.assertTrue(journal.endswith('end'))
                self.assertTrue(rules.startswith('Kurallar.md:start') and rules.endswith('end'))
                self.assertEqual(short, 'Short.md:tiny')
                if budget == 2000:
                    for text in (core_text, journal, rules):
                        self.assertIn('[truncated]', text)
                        self.assertGreater(len(text), 300)
                else:
                    self.assertEqual(journal, 'Journal.md:start' + 'ş' * 3000 + 'end')

    def test_unrelated_records_are_not_decoded(self):
        self.add('companion', 'echo/Core.md')
        with self.store._connect() as db:
            for i in range(100):
                source = f'notes/{i}.md'
                db.execute('INSERT INTO records VALUES (?,?)', (str(i), json.dumps(dict(id=str(i), source=source))))
                db.execute('INSERT INTO markdown_sources VALUES (?,?)', (str(i), source))
        with patch.object(json, 'loads', wraps=json.loads) as decode:
            self.assertEqual(self.ids(['Core.md']), ['companion'])
        self.assertLess(decode.call_count, 10)

    def test_older_store_without_ownership_table(self):
        self.add('companion', 'echo/Core.md')
        self.add('ingested', 'notes/Threads.md', owned=False)
        with self.store._connect() as db:
            db.execute('DROP TABLE markdown_sources')
        self.assertEqual(self.ids(['Threads.md', 'Core.md']), ['ingested', 'companion'])
        self.assertEqual(self.ids([]), [])

    def test_invalid_requests(self):
        for names in ('Core.md', [''], ['dir/Core.md'], ['quote\\name.md'], [None]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                self.store.source_snapshot(names)
        for kwargs in ({'audience': 'unknown'}, {'budget_chars': -1}, {'budget_chars': True}):
            with self.assertRaises(ValueError):
                self.store.source_snapshot(['Core.md'], **kwargs)


@contextmanager
def observe(store):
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
        self.vault, self.state = root / 'vault', root / 'State #1'
        self.folder = "İşler'in"
        self.note('Core.md', 'root')
        self.note(self.folder + '/Core.md', 'core')
        self.note('other/Core.md', 'other')
        self.note(self.folder + '/Özet.md', 'hidden', visibility='private')
        self.note('tasks/kira.md', 'due', kind='task', due_at='2020-01-01')
        self.note('notes/idea.md', 'review', review_at='2020-01-01')
        self.engine = SyncEngine(self.vault, self.state)
        self.sync()
        self.addCleanup(self.engine.store.close)
        self.reader = core.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(self.reader.close)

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


if __name__ == "__main__":
    unittest.main()
