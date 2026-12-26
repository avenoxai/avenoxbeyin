#!/usr/bin/env python3
"""The opening, the learning files and a continued session find their few records without reading every
note. They miss none, and a source that is no longer public is never taken from an old directory."""
from contextlib import closing, contextmanager
import gc
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3 as core
import beyin_v3_continuity as continuity
import beyin_v3_homepages as homepages
import beyin_v3_learning as learning
import beyin_v3_projections as projections
from beyin_v3_sync import SyncEngine

_json = core._json
_rejected_inference = core._rejected_inference


@contextmanager
def decoding():
    """The ids of the records that are decoded meanwhile."""
    seen, parse = [], json.loads

    def track(raw, *args, **kwargs):
        data = parse(raw, *args, **kwargs)
        if isinstance(data, dict) and 'source_sha256' in data:
            seen.append(data['id'])
        return data

    with patch.object(json, 'loads', track):
        yield seen


# Frozen pre-optimization implementation: deliberately scans and decodes every row.
def original_snapshot(self, source_names, audience="internal", budget_chars=3000, source_directory=None, text_transform=None):
    """Return a bounded, source-verified continuity set in requested order."""
    if (not isinstance(source_names, (list, tuple)) or
            not all(isinstance(name, str) and name and "/" not in name and "\\" not in name
                    for name in source_names) or
            type(budget_chars) is not int or budget_chars < 0):
        raise ValueError("invalid source snapshot request")
    if audience not in ("public", "internal", "private"):
        raise ValueError("invalid audience")
    allowed = {"public"} if audience == "public" else {"public", "internal"} if audience == "internal" else {"public", "internal", "private"}
    with self._connect() as db:
        records = [json.loads(row[0]) for row in db.execute("SELECT payload FROM records ORDER BY id")]
    candidates = {name: [] for name in source_names}
    stale_count = 0
    for record in records:
        if (record.get("visibility") not in allowed or record.get("trust") == "untrusted" or
                record.get("trusted") is False or record.get("status") == "untrusted" or
                record.get("kind") == "untrusted" or _rejected_inference(record)):
            continue
        source = record.get("source", "")
        if source_directory is not None and Path(source).parent.as_posix() != source_directory:
            continue
        name = Path(source).name
        if name not in candidates:
            continue
        try:
            self._source(source)
            actual = hashlib.sha256((self.vault_root / source).read_bytes()).hexdigest()
            if actual != record.get("source_sha256"):
                stale_count += 1
                continue
        except (ValueError, OSError):
            stale_count += 1
            continue
        preferred = 0 if any(part.casefold().endswith(("companion", "echo")) for part in Path(source).parts[:-1]) else 1
        candidates[name].append((preferred, len(source), source, record))
    chosen = []
    missing = []
    for name in source_names:
        if not candidates[name]:
            missing.append(name)
            continue
        record = min(candidates[name], key=lambda item: item[:3])[3]
        chosen.append({key: record[key] for key in ("id", "source", "title", "kind", "status", "updated_at") if key in record})
        text = record.get("text", "")
        chosen[-1]["text"] = text_transform(name, text) if text_transform else text
    result = {"records": chosen, "citations": [{"id": record["id"], "source": record["source"]} for record in chosen],
              "requested_sources": list(source_names), "missing_sources": missing,
              "stale_excluded": stale_count, "truncated": False}
    empty = json.loads(json.dumps(result))
    for record in empty["records"]:
        record["text"] = ""
    available = budget_chars - len(_json(empty))
    if available < 0:
        return {"records": [], "citations": [], "requested_sources": list(source_names),
                "missing_sources": list(source_names), "stale_excluded": stale_count,
                "truncated": bool(chosen)}
    # Budget fitting below mirrors the production code (#374 changed it there and here alike);
    # this oracle pins the candidate scan and selection, not the fitting rules.
    share = available // max(1, len(chosen))
    lengths, left = sorted(len(record["text"]) for record in chosen), available
    for index, length in enumerate(lengths[:-1]):
        if length > share:
            break
        left -= length
        share = left // (len(lengths) - index - 1)
    marker = "[truncated]"
    for record in chosen:
        text = record["text"]
        if len(text) > share:
            keep = max(0, share - len(marker) - 1)
            name = Path(record["source"]).name
            if not keep:
                record["text"] = marker
            elif name == "Journal.md":
                record["text"] = marker + "\n" + text[-keep:]
            elif name == "Kurallar.md" and keep > 1:
                keep -= 1
                record["text"] = text[:keep - keep // 2] + "\n" + marker + "\n" + text[len(text) - keep // 2:]
            else:
                record["text"] = text[:keep] + "\n" + marker
            result["truncated"] = True
    prefix, suffix, middle = marker + "\n", "\n" + marker, "\n" + marker + "\n"
    while any(record["text"] for record in chosen):
        over = len(_json(result)) - budget_chars
        if over <= 0:
            break
        record = max(chosen, key=lambda item: len(item["text"]))
        text = record["text"]
        if text.startswith(prefix) and len(text) > len(prefix):
            record["text"] = prefix + text[len(prefix) + over:]
        elif text.endswith(suffix) and len(text) > len(suffix):
            record["text"] = text[:max(0, len(text) - len(suffix) - over)] + suffix
        elif Path(record["source"]).name == "Kurallar.md" and text.find(middle) > 0:
            head, tail = text.split(middle, 1)
            record["text"] = head[:max(0, len(head) - over)] + middle + tail
        else:
            record["text"] = text[:max(0, len(text) - over)]
        result["truncated"] = True
    return result


class SourceSnapshotTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-snapshot-test-'))).resolve()
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = core.MemoryStore(root / 'state', self.vault)
        self.addCleanup(self.store.close)
        self.virtual = {}
        # Synced vaults carry the ownership table; ingest-only stores do not (see below).
        with self.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS markdown_sources(id TEXT PRIMARY KEY, source TEXT NOT NULL)')

    def test_source_without_cached_target_checks_only_resolved_boundary(self):
        (self.vault / 'note.md').write_text('synthetic note', encoding='utf-8')
        original = Path.is_relative_to
        calls = []
        def counted(path, *other):
            calls.append(path)
            return original(path, *other)
        with patch.object(Path, 'is_relative_to', counted):
            self.assertEqual('note.md', self.store._source('note.md'))
        self.assertEqual([self.vault / 'note.md'], calls)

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
                db.execute('INSERT INTO records VALUES (?,?)', (id, _json(record)))
        else:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_bytes(data)
            self.store.ingest(record)
        if owned:
            self.own(id, source)

    def assert_equivalent(self, names, **kwargs):
        old = original_snapshot(self.store, names, **kwargs)
        new = self.store.source_snapshot(names, **kwargs)
        self.assertEqual(_json(new).encode('utf-8'), _json(old).encode('utf-8'))
        return new

    def test_equivalence_all_gates_names_order_and_budgets(self):
        self.add('ordinary', 'notes/Other.md')
        self.add('false-positive', 'notes/Unrelated.md', title='Core.md Güncel.md')
        self.add('long', 'other-companion/long/Core.md')
        self.add('plain', 'Core.md', owned=False)
        # Equal candidate keys must retain ORDER BY id, not insertion order.
        self.add('z-tie', 'echo/Core.md')
        self.add('a-tie', 'echo/Core.md')
        self.add('private', 'private/Threads.md', visibility='private')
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

        def verify(source):
            return source if self.vault / source in self.virtual else source_check(source)

        with patch.object(Path, 'read_bytes', read), patch.object(self.store, '_source', verify):
            for audience in ('public', 'internal', 'private'):
                for directory in (None, 'echo', 'Arşiv', 'knowledge', 'missing'):
                    for budget in (0, 100, 900, 4000, 20000):
                        with self.subTest(audience=audience, directory=directory, budget=budget):
                            self.assert_equivalent(names, audience=audience, source_directory=directory,
                                                   budget_chars=budget,
                                                   text_transform=lambda name, text: name + '\n' + text)
            result = self.assert_equivalent(names, budget_chars=20000)
            self.assertEqual(result['records'][0]['id'], 'a-tie')
            self.assertEqual(result['stale_excluded'], 2)
            self.assertEqual(result['missing_sources'], ['Missing.md'])
            self.assert_equivalent(['index.md'], source_directory='knowledge', budget_chars=4000)
            self.assert_equivalent([])
            # Oversized requests preserve the original scan without exceeding SQL limits.
            self.assert_equivalent(names + [f'absent-{i}.md' for i in range(1100)], budget_chars=100000)

    def test_json_decodes_do_not_scale_with_unrelated_records(self):
        self.add('companion', 'echo/Core.md')
        with self.store._connect() as db:
            for i in range(200):
                source = f'notes/{i}.md'
                record = dict(id=f'note-{i}', source=source, text='Synthetic unrelated note', visibility='internal')
                db.execute('INSERT INTO records VALUES (?,?)', (f'note-{i}', _json(record)))
                db.execute('INSERT INTO markdown_sources VALUES (?,?)', (f'note-{i}', source))
        with patch.object(json, 'loads', wraps=json.loads) as decode:
            self.store.source_snapshot(['Core.md'], budget_chars=3000)
        self.assertEqual(decode.call_count, 2)  # One candidate plus the existing budget copy.
        self.assert_equivalent(['Core.md'], budget_chars=3000)

    def test_store_without_ownership_table_keeps_full_scan(self):
        self.add('companion', 'echo/Core.md')
        self.add('ingested', 'notes/Threads.md', owned=False)
        with self.store._connect() as db:
            db.execute('DROP TABLE markdown_sources')
        for names in (['Core.md'], ['Threads.md', 'Core.md'], []):
            self.assert_equivalent(names, budget_chars=3000)

    def test_invalid_requests_still_rejected(self):
        for names in ('Core.md', [''], ['dir/Core.md'], ['quote\\name.md'], [None]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                self.store.source_snapshot(names)
        for kwargs in ({'audience': 'unknown'}, {'budget_chars': -1}, {'budget_chars': True}):
            with self.subTest(**kwargs), self.assertRaises(ValueError):
                self.store.source_snapshot(['Core.md'], **kwargs)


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
        header = json.dumps(dict(id=key, status='active', **fields))
        path.write_bytes(f'---\n{header}\n---\n{key}\n'.encode())

    def sync(self):
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def plan(self, statements, needle):
        sql, = [s for s in statements if needle in s]
        with self.reader._connect() as db:
            return ' '.join(row[3] for row in db.execute('EXPLAIN QUERY PLAN ' + sql))

    def names(self, *names, folder=None):
        found = self.reader.source_snapshot(list(names), source_directory=folder or self.folder)
        return [record['id'] for record in found['records']]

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

    def decoded(self, ref):
        with decoding() as seen:
            hidden = self.check(ref)
        return hidden, seen

    def continuation(self, *keys):
        refs = [self.payload(key) for key in keys]
        with decoding() as seen:
            rows = continuity._current(self.engine.store, {'refs': refs, 'project': refs[0].get('project')})
        return [row['id'] for row in rows], sorted(seen)

    def payload(self, id):
        return json.loads(self.db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()[0])

    def older_writer(self, row, **changes):
        """An older release writes a record and leaves the directory as it is."""
        with self.db:
            payload = json.dumps(dict(self.payload(row), **changes))
            self.db.execute('UPDATE records SET payload=? WHERE id=?', (payload, row))

    def hide(self, fields=''):
        self.blocked.write_text(f'---\nid: hidden\nvisibility: private\n{fields}---\n# Changed\n', encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    @contextmanager
    def at_the_proof(self, change):
        """Something changes right after a reader has proved that the directory is current."""
        current, proved = learning._current_map, []

        def check(db):
            self.assertTrue(db.in_transaction)
            proved.append(current(db))
            change()
            return proved[-1]

        with patch.object(learning, '_current_map', check):
            yield
        self.assertEqual(len(proved), 1)
        self.assertTrue(proved[0])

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
        self.older_writer('sample', visibility='private')
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        self.assertEqual(self.engine.sync(full=True)['status'], 'succeeded')
        self.assertEqual(self.decoded('notes/main.md'), (set(), ['sample']))

    def test_restoring_old_metadata_cannot_hide_what_an_old_writer_changed(self):
        saved = list(self.db.execute('SELECT key,value FROM metadata'))
        self.older_writer('hidden', source='NOTES\\MAIN.MD', supersedes=['sample'])
        self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO metadata VALUES (?,?)', saved)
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
        self.older_writer('hidden', source='notes/main.md', supersedes=['sample'])
        with self.db:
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

    def test_one_snapshot_covers_proof_and_directory_and_the_file_is_checked_after_it(self):
        def turns_private():
            self.path.write_text('---\nid: sample\nvisibility: private\n---\n# Changed\n', encoding='utf-8')

        with self.at_the_proof(turns_private):
            self.assertEqual(self.check('notes/main.md'), {'notes/main.md'})
        self.path.write_text(self.original, encoding='utf-8')
        with self.at_the_proof(turns_private):
            self.assertEqual(self.continuation('sample'), ([], ['sample']))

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
            self.hide(f'supersedes: ["{target}"]\n')
            ids, seen = self.continuation('sample')
            self.assertEqual((ids, len(seen)), (expected, 21))
        self.hide()
        self.assertEqual(self.continuation('sample'), (['sample'], ['sample']))

    def test_old_topic_marker_does_not_cover_a_new_generation_with_an_edge(self):
        value = self.db.execute('SELECT value FROM metadata WHERE key=?', (learning._MAP_KEY,)).fetchone()[0]
        self.hide('supersedes: ["sample"]\n')
        self.assertEqual(learning._current_map(self.db), 'directory')
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (learning._MAP_KEY, value))
        self.assertIsNone(learning._current_map(self.db))
        self.assertEqual(self.continuation('sample')[0], [])

    def test_replacing_a_row_between_proof_and_lookup_cannot_mix_snapshots(self):
        self.assertEqual(self.db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        previous = self.payload('sample')
        with self.at_the_proof(lambda: self.older_writer('sample', title='Changed in another transaction')):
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
        self.older_writer('hidden', id='sample')
        self.assertEqual(self.engine._supersedes_issues(self.db), ([], False))
        self.assertIsNone(learning.topic_records(self.engine.store, {'sample'}))


if __name__ == '__main__':
    unittest.main()
