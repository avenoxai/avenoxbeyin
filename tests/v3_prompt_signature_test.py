#!/usr/bin/env python3
"""The per-turn search skips sources whose settled sync signature still holds (#1534).

A signature may only save a read: every delivered note is verified on disk. An undelivered
rewrite that keeps size and times can still affect ranking.
"""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_passage as passage
import beyin_v3_sync as sync
from v3_package_helpers import temp_has_change_time

_time_ns = time.time_ns
QUERY = 'nebula kalibrasyon planı'


def weak_signature(st):
    """A filesystem whose stat cannot see a rewrite that restores size and mtime."""
    return (st.st_size, st.st_mtime_ns, 0, '0')


class PromptSignatureTest(unittest.TestCase):
    signature = staticmethod(weak_signature)

    def setUp(self):
        sandbox = tempfile.TemporaryDirectory(prefix='v3-prompt-signature-')
        self.addCleanup(sandbox.cleanup)
        root = Path(sandbox.name).resolve()
        self.vault = root / 'vault'
        self.vault.mkdir()
        for module in (runtime, sync):
            patcher = patch.object(module, '_stat_signature', self.signature)
            patcher.start()
            self.addCleanup(patcher.stop)
        for number in range(12):
            self.write(f'other-{number}', f'Bahçe sulama notu {number}: domates ve biber sırası.')
        self.note = self.write('target', 'Nebula kalibrasyon planı: önce mercek, sonra ayna ölçülür.')
        self.second = self.write('second', 'Nebula kalibrasyon planı için yedek ayna listesi hazır.')
        self.engine = sync.SyncEngine(self.vault, root / 'state')
        self.store = self.engine.store
        self.minutes = 0
        self.sync()
        self.sync()

    def write(self, id, text, visibility='internal'):
        path = self.vault / f'{id}.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f'---\nid: {id}\nkind: note\nvisibility: {visibility}\n---\n{text}\n'.encode('utf-8'))
        return path

    def sync(self):
        """Each sync runs a minute after the previous one, past the racy window."""
        self.minutes += 1
        offset = self.minutes * 60_000_000_000
        with patch.object(sync.time, 'time_ns', side_effect=lambda: _time_ns() + offset):
            self.engine.sync()

    def rewrite(self, path, old, new):
        """Replace bytes in place, keeping size and mtime."""
        st, before = path.stat(), path.read_bytes()
        after = before.replace(old.encode('utf-8'), new.encode('utf-8'))
        self.assertNotEqual(after, before)
        self.assertEqual(len(after), len(before))
        path.write_bytes(after)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(weak_signature(path.stat()), weak_signature(st))

    def search(self):
        """The prompt context and the notes that were read for it."""
        read, original = [], Path.read_bytes

        def counted(path):
            if path.suffix == '.md':
                read.append(path.stem)
            return original(path)
        with patch.object(Path, 'read_bytes', counted):
            result = self.store.context_for('claude', QUERY, strict=True)
        return result, read

    def full(self):
        """The same search when no signature is trusted."""
        with patch.object(self.store, '_signed_records', lambda: (self.store._records(), None)):
            return self.store.context_for('claude', QUERY, strict=True)

    def assertSameAsFull(self, result):
        self.assertEqual(json.dumps(result, sort_keys=True), json.dumps(self.full(), sort_keys=True))

    def ids(self, result):
        return {record['id'] for record in result['records']}

    def test_unchanged_vault_reads_only_what_it_delivers(self):
        result, read = self.search()
        self.assertEqual(self.ids(result), {'target', 'second'})
        self.assertEqual(sorted(read), ['second', 'target'])
        self.assertSameAsFull(result)

    def opening(self, **options):
        """The notes an opening shows and the notes that were read for it."""
        read, original = [], Path.read_bytes

        def counted(path):
            if path.suffix == '.md':
                read.append(path.stem)
            return original(path)
        with patch.object(Path, 'read_bytes', counted):
            result = self.store.snapshot_context(limit=2, **options)
        return result, read

    def test_an_opening_reads_only_what_it_delivers(self):
        result, read = self.opening()
        self.assertEqual(len(result['records']), 2)
        self.assertEqual(sorted(read), sorted(self.ids(result)))
        with patch.object(self.store, '_signed_records', lambda: (self.store._records(), None)):
            full, everything = self.opening()
        self.assertEqual(len(everything), 14)
        self.assertEqual(json.dumps(result, sort_keys=True), json.dumps(full, sort_keys=True))

    def test_one_odd_row_does_not_cost_the_opening(self):
        shown = self.ids(self.opening()[0])
        for payload in (b'{"id":"odd","source":"gone.md","visibility":"internal"}', '{"source":"gone.md"}'):
            with self.subTest(payload):
                with self.store._connect() as db:
                    db.execute("INSERT OR REPLACE INTO records VALUES ('odd',?)", (payload,))
                self.assertEqual(self.ids(self.opening()[0]), shown)

    def test_an_opening_shows_no_note_that_changed_or_became_private(self):
        shown = sorted(self.ids(self.opening()[0]))
        first, second = (self.vault / f'{id}.md' for id in shown)
        self.rewrite(first, 'visibility: internal', 'visibility: private ')
        second.unlink()
        result, _read = self.opening()
        self.assertEqual(len(result['records']), 2)
        self.assertFalse(self.ids(result) & set(shown))
        self.assertEqual(result['stale_count'], 2)

    def test_rewrite_with_same_size_and_times_is_not_delivered(self):
        self.rewrite(self.note, 'mercek', 'filtre')
        result, _read = self.search()
        self.assertEqual(self.ids(result), {'second'})
        self.assertEqual(result['stale_count'], 1)
        self.assertSameAsFull(result)

    def test_note_made_private_is_not_delivered(self):
        # "internal" and "private " have the same length, so size and mtime stay as they were.
        self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
        result, _read = self.search()
        self.assertEqual(self.ids(result), {'second'})
        self.assertSameAsFull(result)
        self.write('target', 'Nebula kalibrasyon planı: önce mercek, sonra ayna ölçülür.', 'private')
        self.sync()
        self.assertEqual(self.ids(self.search()[0]), {'second'})

    def test_every_match_made_private_delivers_nothing(self):
        for path in (self.note, self.second):
            self.rewrite(path, 'visibility: internal', 'visibility: private ')
        result, _read = self.search()
        self.assertEqual(result['records'], [])
        self.assertSameAsFull(result)

    def test_the_context_command_and_the_opening_read_only_what_they_deliver(self):
        # The same rule for whole notes: an explicit search, the opening's search and its open notes.
        def whole(call):
            read, original = [], Path.read_bytes
            with patch.object(Path, 'read_bytes', lambda path: read.append(path.stem) or original(path)):
                result = call()
            with patch.object(self.store, '_signed_records', lambda: (self.store._records(), None)):
                self.assertEqual(json.dumps(result, sort_keys=True), json.dumps(call(), sort_keys=True))
            return self.ids(result), {stem for stem in read if (self.vault / f'{stem}.md').exists()}
        calls = {'command': lambda: self.store.retrieve(QUERY, explicit=True, limit=2),
                 'list': lambda: self.store.retrieve(QUERY, explicit=True, limit=2, list_mode=True),
                 'opening': lambda: self.store.context_for('claude', QUERY, limit=2),
                 'open notes': lambda: self.store.snapshot_context(limit=2)}
        for name, call in calls.items():
            with self.subTest(name):
                shown, read = whole(call)
                self.assertEqual(len(shown), 2)
                self.assertEqual(read, shown)
        self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
        for name, call in calls.items():
            with self.subTest(name + ' after a note became private'):
                shown, _read = whole(call)
                self.assertTrue(shown)
                self.assertNotIn('target', shown)

    def test_deleted_note_is_not_delivered(self):
        self.note.unlink()
        result, read = self.search()
        self.assertEqual(self.ids(result), {'second'})
        self.assertEqual(result['stale_count'], 1)
        self.assertEqual(read, ['second'])
        self.assertSameAsFull(result)

    def test_note_deleted_during_the_search_is_not_delivered(self):
        original, calls = self.store._eligible, []

        def eligible(*args, **kwargs):
            result = original(*args, **kwargs)
            if not calls:
                self.note.unlink()
            calls.append(1)
            return result
        with patch.object(self.store, '_eligible', eligible):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual(self.ids(result), {'second'})

    def test_a_note_made_private_during_the_second_search_is_not_delivered(self):
        # The first search loses 'target', so a second one reads everything; 'second' turns
        # private after that read, while its passages are ranked.
        original, passes = passage.build, []

        def build(*args, **kwargs):
            passes.append(1)
            if len(passes) == 1:
                self.note.unlink()
            else:
                self.rewrite(self.second, 'visibility: internal', 'visibility: private ')
            return original(*args, **kwargs)
        with patch.object(passage, 'build', build):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual(len(passes), 2)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['abstained'])

    def test_a_search_that_read_everything_is_checked_too(self):
        with self.store._connect() as db:
            db.execute("DELETE FROM metadata WHERE key='source_signature_epoch'")
        original = passage.build

        def build(*args, **kwargs):
            if self.note.exists():
                self.note.unlink()
            return original(*args, **kwargs)
        with patch.object(passage, 'build', build):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual(self.ids(result), {'second'})

    def test_a_link_into_a_folder_sync_never_indexes_is_not_delivered(self):
        for folder in ('private', 'node_modules'):
            with self.subTest(folder):
                moved = self.vault / folder / 'target.md'
                moved.parent.mkdir()
                os.replace(self.note, moved)
                self.link(self.note, moved)
                result, _read = self.search()
                self.assertEqual(self.ids(result), {'second'})
                self.assertEqual(result['stale_count'], 1)
                self.note.unlink()
                os.replace(moved, self.note)

    def test_a_linked_folder_is_followed_to_where_it_ends(self):
        for folder, delivered in (('private', {'second'}), ('arsiv', {'second', 'deep'})):
            with self.subTest(folder):
                note = self.write('konu/alt/deep', 'Nebula kalibrasyon planı derin ayna notu.')
                note.write_bytes(note.read_bytes().replace(b'konu/alt/deep', b'deep'))
                self.sync()
                self.sync()
                moved = self.vault / folder
                os.replace(self.vault / 'konu', moved)
                self.link(self.vault / 'konu', moved)
                self.assertEqual(self.ids(self.search()[0]) - {'target'}, delivered)
                (self.vault / 'konu').unlink()
                os.replace(moved, self.vault / 'konu')

    def test_a_link_to_an_ordinary_folder_is_still_delivered(self):
        moved = self.vault / 'arsiv' / 'target.md'
        moved.parent.mkdir()
        os.replace(self.note, moved)
        self.link(self.note, moved)
        self.assertEqual(self.ids(self.search()[0]), {'target', 'second'})

    def test_a_link_into_a_folder_the_user_excluded_is_not_delivered(self):
        moved = self.vault / 'Ortak Depo' / 'target.md'
        moved.parent.mkdir()
        os.replace(self.note, moved)
        self.link(self.note, moved)
        self.assertEqual(self.ids(self.search()[0]), {'target', 'second'})
        for name, content in (('index.json', {'excluded_dirs': ['ortak depo']}),
                              ('index-root.json', {'root_excluded_dirs': ['ortak depo']})):
            with self.subTest(name):
                config = self.store.state_dir / name
                config.write_text(json.dumps(content), encoding='utf-8')
                self.assertEqual(self.ids(self.search()[0]), {'second'})
                config.unlink()

    def test_a_companion_snapshot_follows_the_same_link_rule(self):
        probe = self.vault.parent / 'link-probe'
        try:
            probe.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:  # Skip the whole test: a skip inside subTest continues with moved files.
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        probe.unlink()
        for folder, delivered in (('private', []), ('arsiv', ['Last-Session.md'])):
            with self.subTest(folder):
                note = self.vault / 'Echo' / 'Last-Session.md'
                note.parent.mkdir()
                note.write_bytes('# Oturum\n\nNebula devir notu.\n'.encode('utf-8'))
                self.sync()
                self.assertEqual(len(self.store.source_snapshot(['Last-Session.md'])['records']), 1)
                moved = self.vault / folder
                os.replace(note.parent, moved)
                self.link(note.parent, moved)
                result = self.store.source_snapshot(['Last-Session.md'])
                self.assertEqual([Path(record['source']).name for record in result['records']], delivered)
                self.assertEqual(result['stale_excluded'], 0 if delivered else 1)
                note.parent.unlink()
                (moved / 'Last-Session.md').unlink()
                moved.rmdir()

    def link(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except OSError as exc:
            os.replace(target, path)
            self.skipTest(f'symlinks unavailable: {exc.errno}')

    def test_the_deadline_is_checked_while_the_index_is_read(self):
        # Windows has no alarm that could interrupt a read of all rows at once.
        seen, connect = [], runtime.sqlite3.connect

        class Rows(sqlite3.Cursor):
            def __next__(self):
                row = super().__next__()
                seen.append(1)
                return row

            def fetchall(self):
                return list(self)

        class Database(sqlite3.Connection):
            def execute(self, *args):
                return self.cursor(Rows).execute(*args)

        def check():
            if len(seen) >= 3:
                raise runtime.ContextDeadlineExceeded
        with patch.object(runtime.sqlite3, 'connect', lambda *args, **kwargs: connect(*args, factory=Database, **kwargs)), \
                patch.object(runtime, '_check_deadline', check):
            self.assertRaises(runtime.ContextDeadlineExceeded, self.store._signed_records)
        self.assertEqual(len(seen), 3)

    def test_the_deadline_ends_a_statement_before_its_first_row(self):
        # The join sorts out its signatures before the first row, where no check of ours runs.
        with self.store._connect() as db:
            payload, = db.execute("SELECT payload FROM records WHERE id='other-0'").fetchone()
            db.executemany('INSERT INTO records VALUES (?,?)',
                           [(f'z-{number}', payload.replace('other-0', f'z-{number}')) for number in range(2000)])
        handlers = []

        class Database(sqlite3.Connection):
            def set_progress_handler(self, handler, steps):
                handlers.append(handler)
                super().set_progress_handler(handler, steps)
        connect = runtime.sqlite3.connect
        for left, expected in ((-1, runtime.ContextDeadlineExceeded), (60, None)):
            with self.subTest(left), patch.object(runtime, '_check_deadline', lambda: None), \
                    patch.object(runtime.sqlite3, 'connect',
                                 lambda *args, **kwargs: connect(*args, factory=Database, **kwargs)):
                token = runtime._context_deadline.set(time.monotonic() + left)
                try:
                    if expected:
                        self.assertRaises(expected, self.store._signed_records)
                    else:
                        self.assertEqual(len(self.store._signed_records()[0]), 2014)
                finally:
                    runtime._context_deadline.reset(token)
                self.assertIsNone(handlers[-1])

    def test_a_locked_index_is_waited_for_once(self):
        self.store = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True, busy_timeout=0.05)
        lock = sqlite3.connect(self.store.database, isolation_level=None)
        self.addCleanup(lock.close)
        lock.execute('BEGIN EXCLUSIVE')
        with patch.object(self.store, '_records') as again, self.assertRaises(sqlite3.OperationalError):
            self.store._signed_records()
        again.assert_not_called()

    def test_ordinary_edit_is_read_and_left_out(self):
        self.write('target', 'Nebula kalibrasyon planı iptal edildi.')
        result, read = self.search()
        self.assertEqual(self.ids(result), {'second'})
        self.assertEqual(read.count('target'), 1)
        self.assertSameAsFull(result)

    def test_untrusted_signatures_read_every_source(self):
        def change(sql, *values):
            with self.store._connect() as db:
                db.execute(sql, values)
        cases = {
            'other code': ("UPDATE metadata SET value='other' WHERE key='source_signature_epoch'",),
            'unsettled': ("UPDATE source_signatures SET payload_sha256=''",),
            'payload from another writer': ("UPDATE source_signatures SET payload_sha256=?", '0' * 64),
            'no table': ('DROP TABLE source_signatures',),
        }
        for name, statement in cases.items():
            with self.subTest(name):
                change(*statement)
                result, read = self.search()
                self.assertEqual(self.ids(result), {'target', 'second'})
                self.assertEqual(len(set(read)), 14)
                self.assertTrue(result.evidence)  # still the passage search, not the whole-note fallback
                with self.store._connect() as db:
                    db.execute("DELETE FROM metadata WHERE key='source_signature_epoch'")
                self.sync()
                self.sync()

    def test_next_match_replaces_a_note_made_private(self):
        def first():
            return self.ids(self.store.context_for('claude', QUERY, strict=True, limit=1))
        (top,) = first()
        paths = {'target': self.note, 'second': self.second}
        self.rewrite(paths[top], 'visibility: internal', 'visibility: private ')
        self.assertEqual(first(), paths.keys() - {top})

    def test_read_only_store_and_pending_index_verify_too(self):
        self.store = runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True)
        self.rewrite(self.note, 'visibility: internal', 'visibility: private ')
        self.assertEqual(self.ids(self.search()[0]), {'second'})
        with patch.object(passage, 'build', side_effect=passage.IndexPending(0, 14)):
            result, _read = self.search()
        self.assertEqual(self.ids(result), {'second'})

    def test_id_claimed_by_two_sources_is_read(self):
        for copy in ('copy.md', 'zz-copy.md'):  # before and after other-0.md
            with self.subTest(copy):
                with self.store._connect() as db:
                    db.execute("INSERT INTO source_signatures SELECT ?, id, size, mtime_ns, ctime_ns, ino, "
                               "payload_sha256, seen_ns FROM source_signatures WHERE source='other-0.md'", (copy,))
                result, read = self.search()
                self.assertEqual(self.ids(result), {'target', 'second'})
                self.assertEqual(sorted(read), ['other-0', 'second', 'target'])
                with self.store._connect() as db:
                    db.execute('DELETE FROM source_signatures WHERE source=?', (copy,))

    def test_the_signature_of_another_source_does_not_count(self):
        with self.store._connect() as db:
            db.execute("UPDATE source_signatures SET source='moved.md' WHERE source='other-0.md'")
        self.assertEqual(sorted(self.search()[1]), ['other-0', 'second', 'target'])

    def test_undelivered_rewrite_never_reaches_the_prompt(self):
        for number in range(6):
            self.rewrite(self.vault / f'other-{number}.md', 'visibility: internal', 'visibility: private ')
        result = self.store.context_for('claude', 'bahçe sulama domates biber', strict=True)
        self.assertTrue(result['records'])
        self.assertFalse(self.ids(result) & {f'other-{number}' for number in range(6)})

    def test_other_callers_still_read_every_source(self):
        self.rewrite(self.note, 'mercek', 'filtre')
        eligible, stale = self.store._eligible()
        self.assertNotIn('target', {record['id'] for record in eligible})
        self.assertEqual(stale, 1)


class FilesystemSignatureTest(PromptSignatureTest):
    """The same cases with the signature this filesystem really gives."""
    signature = staticmethod(runtime._stat_signature)

    def crowd(self):
        """A rare word that only 'rare' keeps once the notes that repeat it are private."""
        paths = [self.write(f'crowd-{number}', 'zorblax başka konu listesi mercek filtre.') for number in range(6)]
        self.write('rare', '# x\nzorblax kurulum adımı mercek.')
        self.sync()
        self.sync()
        for path in paths:
            self.rewrite(path, 'visibility: internal', 'visibility: private ')

    def rare(self):
        return self.store.context_for('claude', 'zorblax', strict=True)

    def test_a_filesystem_without_a_change_time_is_searched_as_before(self):
        def stats(st, **fields):
            return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size, st_ino=0, st_reparse_tag=0, **fields)

        def fat(path, follow_symlinks=True):
            st = os.stat(path, follow_symlinks=follow_symlinks)
            tick = st.st_mtime_ns - st.st_mtime_ns % 2_000_000_000
            return stats(st, st_mtime_ns=tick, st_ctime_ns=tick)

        def windows(path, follow_symlinks=True):
            st = os.stat(path, follow_symlinks=follow_symlinks)
            return stats(st, st_mtime_ns=st.st_mtime_ns, st_ctime_ns=1_700_000_000_000_000_001, change_time=False)
        for source_stat in (fat, windows):
            with self.subTest(source_stat.__name__), patch.object(runtime, 'source_stat', source_stat), \
                    patch.object(sync, 'source_stat', source_stat):
                self.crowd()
                with self.store._connect() as db:
                    settled, = db.execute("SELECT count(*) FROM source_signatures WHERE payload_sha256!=''").fetchone()
                self.assertEqual(settled, 21)  # sync still skips every note
                result = self.rare()
                self.assertEqual(self.ids(result), {'rare'})
                self.assertEqual(result['stale_count'], 6)

    @unittest.skipUnless(temp_has_change_time(), 'the temporary folder is on a filesystem without a change time')
    def test_undelivered_rewrite_no_longer_affects_ranking(self):
        self.crowd()
        result = self.rare()
        self.assertEqual(self.ids(result), {'rare'})
        self.assertEqual(result['stale_count'], 6)
        self.sync()
        with self.store._connect() as db:
            payload, = db.execute("SELECT payload FROM records WHERE id='crowd-0'").fetchone()
        self.assertEqual(json.loads(payload)['visibility'], 'private')

    @unittest.skipUnless(os.name == 'nt', 'Windows reads the change time itself')
    def test_without_a_change_time_the_creation_time_is_used(self):
        for reader in (lambda: lambda path, follow_symlinks: 0, Mock(side_effect=OSError)):
            with patch.object(runtime, '_windows_change_time', reader):
                self.assertEqual(runtime._stat_signature(runtime.source_stat(self.note)),
                                 runtime._stat_signature(os.stat(self.note)))

    @unittest.skipUnless(os.name == 'nt', 'Windows reads the change time itself')
    def test_an_unreadable_change_time_is_never_settled(self):
        read = runtime._windows_change_time()
        before = time.time_ns()
        self.assertGreaterEqual(read(self.vault / 'missing.md'), before)

    def test_a_link_is_not_followed_when_the_scan_asks_not_to(self):
        link = self.vault / 'link.md'
        try:
            link.symlink_to(self.note)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        before = runtime.source_stat(link, follow_symlinks=False).st_ctime_ns
        self.note.write_bytes(self.note.read_bytes() + b'more')
        self.assertEqual(runtime.source_stat(link, follow_symlinks=False).st_ctime_ns, before)


class WindowsChangeTimeCallTest(unittest.TestCase):
    """The Windows call against a stand-in kernel32, and its handles against the real one."""

    def read(self, handle=7, ok=1, change=133_700_000_000_000_001, **kwargs):
        def information(_handle, _kind, info, _size):
            info[3] = change
            return ok
        kernel = SimpleNamespace(CreateFileW=Mock(return_value=handle), CloseHandle=Mock(return_value=1),
                                 GetFileInformationByHandleEx=Mock(side_effect=information))
        with patch.object(ctypes, 'WinDLL', Mock(return_value=kernel), create=True):
            value = runtime._windows_change_time.__wrapped__()('note.md', **kwargs)
        return value, kernel

    def test_every_opened_handle_is_closed(self):
        for case in ({}, {'ok': 0}, {'change': 0}):
            with self.subTest(case):
                value, kernel = self.read(**case)
                self.assertEqual(value, 0 if case else (133_700_000_000_000_001 - 116_444_736_000_000_000) * 100)
                kernel.CloseHandle.assert_called_once_with(7)

    def test_a_note_that_cannot_be_opened_never_matches(self):
        for handle in (None, wintypes.HANDLE(-1).value):
            before = time.time_ns()
            value, kernel = self.read(handle=handle)
            self.assertGreaterEqual(value, before)
            kernel.CloseHandle.assert_not_called()

    def test_it_asks_for_attributes_only_and_can_stop_at_a_link(self):
        for follow, flags in ((True, 0x02000000), (False, 0x02200000)):
            _value, kernel = self.read(follow_symlinks=follow)
            _path, access, share, _security, creation, attributes, _template = kernel.CreateFileW.call_args.args
            self.assertEqual((access, share, creation, attributes), (0x80, 7, 3, flags))

    @unittest.skipUnless(os.name == 'nt', 'Windows handles')
    def test_reading_many_notes_leaves_no_handle_open(self):
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]

        def handles():
            count = wintypes.DWORD()
            self.assertTrue(kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count)))
            return count.value
        runtime.source_stat(__file__)
        before = handles()
        for _ in range(500):
            runtime.source_stat(__file__)
        self.assertLess(handles() - before, 100)


if __name__ == '__main__':
    unittest.main()
