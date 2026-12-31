"""#233. Compare cached sync to a full scan on independent state and verify hashes against disk."""
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor
import time
import tracemalloc
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import inherited_env, temp_has_change_time
from v3_sync_test import load_module

subject = load_module()
CLI = Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py'
_real_time_ns = time.time_ns
NO_CHANGE_TIME = 'the temporary folder is on a filesystem without a change time'
HAS_CHANGE_TIME = temp_has_change_time()
_json = subject._json


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('utf-8'))
    return path


def get(path):
    return path.read_bytes().decode('utf-8')


def coarse_signature(st):
    """A filesystem whose stat cannot see an in-place rewrite: 2 s mtime ticks, no ctime or
    file id (FAT; on Windows st_ctime is the creation time)."""
    return (st.st_size, st.st_mtime_ns // 2_000_000_000 * 2_000_000_000, 0, '0')


def tunneled_signature(st):
    """NTFS hands the creation time of a replaced file to the file that takes its name
    (tunneling), so there an atomic save shows only in the file id."""
    return (st.st_size, st.st_mtime_ns, 0, str(st.st_ino))


def clock(seconds):
    offset = int(seconds * 10**9)
    return patch.object(subject.time, 'time_ns', side_effect=lambda: _real_time_ns() + offset)


def clock_at(time_ns):
    return patch.object(subject.time, 'time_ns', return_value=time_ns)


@contextmanager
def evicted(path):
    original = Path.read_bytes

    def read(file):
        if Path(file).name == path.name:
            raise OSError(errno.EDEADLK, 'Resource deadlock avoided')
        return original(file)

    with patch.object(Path, 'read_bytes', read):
        yield


class WarmCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-sync-warm-'))).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.engine = subject.SyncEngine(self.vault, self.state)
        self.oracle = subject.SyncEngine(self.vault, self.root / 'oracle-state')
        self.addCleanup(self.engine.store.close)
        self.addCleanup(self.oracle.store.close)
        self.minutes = 0
        self.last_reads = []

    def write(self, name='notes/note.md', id='note', text='Alpha calibration.\n', **fields):
        return put(self.vault / name, subject.render(dict(id=id, kind='note', revision=1, **fields), text))

    def link(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=target.is_dir())
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable on this platform')

    def snapshot(self, engine):
        with engine.store._connect() as db:
            return {table: db.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
                    for table in ('events', 'records', 'markdown_sources', 'receipts')}

    def later(self):
        self.minutes += 1
        return clock(60 * self.minutes)

    @contextmanager
    def reads(self):
        calls = []
        original = Path.read_bytes

        def counted(path):
            calls.append(Path(path).name)
            return original(path)

        with patch.object(Path, 'read_bytes', counted):
            yield calls

    def sync_both(self, when=None):
        """Compare reports, persisted data and source hashes. Count only the cached engine's reads."""
        with when or self.later():
            with self.reads() as calls:
                result = self.engine.sync()
            expected = self.oracle.sync(full=True)
        self.last_reads = calls
        self.assertEqual(result, expected)
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
        self.assert_index_is_fresh()
        return result

    def assert_index_is_fresh(self):
        with self.engine.store._connect() as db:
            rows = db.execute('SELECT s.source, r.payload FROM markdown_sources s JOIN records r ON r.id=s.id').fetchall()
        for source, payload in rows:
            with open(self.vault / source, 'rb') as handle:
                self.assertEqual(json.loads(payload)['source_sha256'], hashlib.sha256(handle.read()).hexdigest(), source)

    def signatures(self):
        """source -> (payload_sha256, seen_ns); an empty hash is a signature seen once, not trusted."""
        with self.engine.store._connect() as db:
            return {row[0]: row[1:] for row in db.execute('SELECT source, payload_sha256, seen_ns FROM source_signatures')}

    def settle(self):
        self.sync_both()
        self.sync_both()

    def record(self, id):
        with self.engine.store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
        return json.loads(row[0]) if row else None

    def put_back(self, path, before):
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual((path.stat().st_size, path.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))

    def edit(self, path, old=b'Alpha', new=b'Omega'):
        before = path.stat()
        self.assertEqual(len(old), len(new))
        path.write_bytes(path.read_bytes().replace(old, new))
        self.put_back(path, before)

    def replace(self, path):
        before = path.stat()
        replacement = path.with_name('note.md.tmp')
        replacement.write_bytes(path.read_bytes().replace(b'Alpha', b'Omega'))
        self.put_back(replacement, before)
        os.replace(replacement, path)
        self.assertNotEqual(path.stat().st_ino, before.st_ino)


class StatSignatureTest(WarmCase):
    def test_trust_starts_on_second_read(self):
        for i in range(5):
            self.write(f'notes/note-{i}.md', id=f'note-{i}')
        for reads in (10, 10, 0):
            self.assertEqual(self.sync_both()['indexed'], 5)
            self.assertEqual(len(self.last_reads), reads)

    def test_one_late_edit_checks_reads_and_hashes_each_note_once(self):
        # #1534: the sync a prompt waits for checked all parents of all notes once any note had changed.
        paths = [self.write(f'notes/a/{i // 10}/n-{i:02d}.md', id=f'n-{i}') for i in range(40)]
        self.settle()
        edited = paths[-1]
        parent = edited.parent.stat()
        self.replace(edited)
        os.utime(edited.parent, ns=(parent.st_atime_ns, parent.st_mtime_ns))
        with (patch.object(subject, 'source_stat', wraps=subject.source_stat) as stats,
              patch.object(subject, '_path_redirected', wraps=subject._path_redirected) as redirected,
              patch.object(self.engine, '_scan_path', wraps=self.engine._scan_path) as proven,
              patch.object(subject, '_parse_frontmatter', wraps=subject._parse_frontmatter) as parses,
              patch.object(subject.os, 'scandir', wraps=os.scandir) as listings,
              patch.object(subject, '_hash', wraps=subject._hash) as hashes, self.later()):
            result = self.engine.sync()
        self.assertEqual(self.record('n-39')['text'], 'Omega calibration.\n')
        self.assertEqual(self.record('n-39')['revision'], 2)
        self.assertEqual(sum(str(call.args[0]) == str(edited.parent) for call in listings.call_args_list), 1)
        self.assertLessEqual(stats.call_count, len(paths) + 1)
        self.assertLessEqual(hashes.call_count, len(paths) + 4)
        self.assertEqual(parses.call_count, 1)
        looked = [str(call.args[0]) for call in redirected.call_args_list]
        self.assertLess(looked.count(str(self.vault / 'notes/a')), 10)
        self.assertEqual({call.args[0] for call in proven.call_args_list}, {'notes/a/3/n-39.md'})
        with self.later():
            self.assertEqual(result, self.oracle.sync(full=True))
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))

    def test_edit_without_supersedes_does_not_decode_unrelated_records(self):
        self.write('notes/other.md', id='other')
        path = self.write()
        self.settle()
        self.edit(path)
        path.touch()
        decoded, parse = [], json.loads

        def observe(*args, **kwargs):
            value = parse(*args, **kwargs)
            if isinstance(value, dict) and 'source_sha256' in value:
                decoded.append(value['id'])
            return value

        with patch.object(json, 'loads', observe), self.later():
            self.assertEqual(self.engine.sync()['indexed'], 2)
        self.assertEqual(set(decoded), {'note'})
        self.write(supersedes=['missing'])
        result = self.engine.sync()
        self.assertEqual([issue['value'] for issue in result['supersedes_issues']], ['missing'])
        self.write('notes/third.md', id='third')
        self.assertEqual(self.engine.sync()['supersedes_issue_count'], 1)

    def test_missing_change_time_never_hides_a_private_edit_with_mtime_restored(self):
        path = self.write(visibility='public')
        before = path.stat()

        def weak_stat(file, follow_symlinks=True):
            st = os.stat(file, follow_symlinks=follow_symlinks)
            return SimpleNamespace(st_size=st.st_size, st_mtime_ns=st.st_mtime_ns,
                                   st_ctime_ns=before.st_ctime_ns, change_time=False,
                                   st_ino=st.st_ino, st_mode=st.st_mode)

        with patch.object(subject, 'source_stat', weak_stat):
            self.settle()
            path.write_bytes(path.read_bytes().replace(b'public', b'private').replace(b'Alpha', b'Beta'))
            self.put_back(path, before)
            self.assertEqual(path.stat().st_size, before.st_size)
            self.sync_both()
            self.assertEqual(self.record('note')['visibility'], 'private')

    @unittest.skipUnless(HAS_CHANGE_TIME, NO_CHANGE_TIME)
    def test_an_edit_that_only_the_change_time_shows_is_indexed(self):
        away, backup = self.root / 'away.md', self.root / 'backup.md'

        def edit_outside_the_vault(path):
            os.rename(path, away)
            self.edit(away)
            os.rename(away, path)

        def restore_a_backup(path):
            shutil.copy2(path, backup)
            backup.write_bytes(backup.read_bytes().replace(b'Alpha', b'Omega'))
            self.put_back(backup, path.stat())
            shutil.copy2(backup, path)

        for change in (self.edit, edit_outside_the_vault, restore_a_backup):
            with self.subTest(change=change.__name__):
                path = self.write()
                self.settle()
                before = path.stat()
                change(path)
                self.assertEqual((path.stat().st_size, path.stat().st_mtime_ns), (before.st_size, before.st_mtime_ns))
                self.sync_both()
                self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')

    def test_in_place_edits_with_coarse_timestamps(self):
        # On a slow file server even the first write may look old. Pin the sync times.
        for offset in (0, 10):
            with self.subTest(offset=offset), patch.object(subject, '_stat_signature', coarse_signature):
                ident = f'note-{offset}'
                path = self.write(f'notes/{ident}.md', id=ident)
                start = time.time_ns() + offset * 10**9
                self.sync_both(clock_at(start))
                for tick, old, new in ((0.5, b'Alpha', b'Omega'), (1.5, b'Omega', b'Gamma')):
                    self.edit(path, old, new)
                    self.sync_both(clock_at(start + int(tick * 10**9)))
                    self.assertIn(new.decode(), self.record(ident)['text'])
                self.sync_both(clock_at(start + 60 * 10**9))
                self.sync_both(clock_at(start + 120 * 10**9))
                self.assertEqual(self.last_reads, [])

    def test_a_replaced_file_is_indexed(self):
        for signature in (subject._stat_signature, tunneled_signature):
            with self.subTest(signature=signature.__name__), patch.object(subject, '_stat_signature', signature):
                path = self.write()
                self.settle()
                self.replace(path)
                self.sync_both()
                self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')

    def test_a_lost_ownership_row_is_restored(self):
        self.write()
        self.settle()
        for engine in (self.engine, self.oracle):
            with engine.store._connect() as db:
                db.execute("DELETE FROM markdown_sources WHERE id='note'")
        self.sync_both()
        self.assertEqual(self.last_reads, ['note.md', 'note.md'])
        with self.engine.store._connect() as db:
            self.assertEqual(db.execute('SELECT id, source FROM markdown_sources').fetchall(), [('note', 'notes/note.md')])

    def test_a_clock_set_back_is_indexed(self):
        path = self.write()
        self.settle()
        before = path.stat()
        put(path, get(path).replace('Alpha', 'Earlier clock'))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns - 3600 * 1_000_000_000))
        self.sync_both(clock(-3600))
        self.assertEqual(self.record('note')['text'], 'Earlier clock calibration.\n')
        self.sync_both()

    def test_an_unreadable_placeholder_keeps_its_record_without_a_read(self):
        path = self.write()
        self.settle()
        with evicted(path), self.later():
            result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.record('note')['text'], 'Alpha calibration.\n')
        with self.engine.store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE event_type='delete'").fetchone()[0], 0)

        before = path.stat()
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 5_000_000_000))
        with evicted(path):
            result = self.sync_both()
        reason = str(OSError(errno.EDEADLK, 'Resource deadlock avoided'))
        self.assertEqual(result['warnings'], [{'source': 'notes/note.md', 'reason': reason}])
        self.sync_both()
        self.assertEqual(self.record('note')['text'], 'Alpha calibration.\n')

    def test_multiple_deletions_preserve_event_sequence(self):
        paths = [self.write(f'notes/{name}.md', id=name) for name in ('z', 'a', 'm')]
        self.sync_both()
        for path in paths:
            path.unlink()
        self.sync_both()
        with self.engine.store._connect() as db:
            rows = db.execute('SELECT record_id FROM events ORDER BY sequence').fetchall()
        self.assertEqual(len(rows), 2 * len(paths))
        self.assertCountEqual(rows[:len(paths)], rows[len(paths):])

    def test_duplicate_ids_stay_quarantined(self):
        self.write()
        self.settle()
        self.write('notes/copy.md')
        for _ in range(3):
            result = self.sync_both()
            self.assertEqual((result['status'], result['conflicts']), ('degraded', []))
            self.assertEqual([(w['source'], w['kind'], w['id']) for w in result['warnings']],
                             [('notes/copy.md', 'duplicate_id', 'note'), ('notes/note.md', 'duplicate_id', 'note')])
            self.assertIsNone(self.record('note'))
        (self.vault / 'notes/copy.md').unlink()
        self.assertEqual(self.sync_both()['status'], 'succeeded')
        self.assertIsNotNone(self.record('note'))

    def test_conflict_markers_stay_visible(self):
        path = self.write()
        self.settle()
        put(path, get(path) + '<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n')
        reason = 'unresolved git conflict markers; resolve the merge before sync'
        for _ in range(2):
            self.assertEqual(self.sync_both()['warnings'], [{'source': 'notes/note.md', 'reason': reason}])

    def test_id_owned_by_another_writer_stays_a_conflict(self):
        payload = _json(dict(id='foreign', revision=7, source='notes/note.md', text='Other writer', kind='note'))
        for engine in (self.engine, self.oracle):
            with engine.store._connect() as db:
                db.execute('INSERT INTO records VALUES (?,?)', ('foreign', payload))
        self.write()
        self.write('notes/collision.md', id='foreign')
        for _ in range(3):
            result = self.sync_both()
            self.assertEqual(result['conflicts'], [{'id': 'foreign', 'reason': 'id already owned by another record'}])

    def test_a_manual_receipt_view_edit_stays_a_typed_warning(self):
        self.write()
        self.settle()
        self.engine.receipt('event-1', 'Calibrated alpha.', ['notes/note.md'], 'codex')
        view = next(path for path in self.vault.rglob('*.md') if 'v3' in path.parts)
        put(view, get(view) + '\nEdited by hand.\n')
        warning = {'source': view.relative_to(self.vault).as_posix(), 'kind': 'receipt_view',
                   'reason': 'manual receipt view edit preserved'}
        for _ in range(3):
            with self.later():
                result = self.engine.sync()
            self.assertIn(warning, result['warnings'])
            self.assertEqual(result['conflicts'], [])
            self.assertTrue(get(view).endswith('Edited by hand.\n'))

    def test_an_index_written_by_a_version_without_signatures_is_not_trusted(self):
        # A legacy writer's edit gets reverted with the old mtime before the update returns.
        path = self.write()
        with patch.object(subject, '_stat_signature', coarse_signature):
            self.settle()
            original = path.read_bytes()
            before = path.stat()
            self.edit(path)
            signatures = self.signatures()
            with self.later(), patch.object(subject._SignatureCache, 'save'):
                self.engine.sync(full=True)
            self.assertEqual(self.signatures(), signatures)
            self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')
            path.write_bytes(original)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.reads() as calls, self.later():
                self.engine.sync()
            self.assertIn('note.md', calls)
            self.assertEqual(self.record('note')['text'], 'Alpha calibration.\n')

    def test_a_payload_rewritten_by_another_writer_is_rebuilt(self):
        self.write()
        self.settle()
        for engine in (self.engine, self.oracle):
            engine.store.update_task('note', 1, {'status': 'rewritten elsewhere'})
        self.sync_both()
        self.assertNotIn('status', self.record('note'))

    def test_rollback_edits_are_indexed_after_update(self):
        path = self.write()
        self.settle()
        rolled_back = subject.SyncEngine(self.vault, self.state)
        put(path, get(path).replace('Alpha', 'Rolled back'))
        with self.later():
            rolled_back.sync()
        self.sync_both()
        self.assertEqual(self.record('note')['text'], 'Rolled back calibration.\n')
        self.sync_both()

    def test_new_code_trusts_no_stored_signature(self):
        self.write()
        self.settle()
        with self.reads() as calls, self.later(), patch.object(subject, '_signature_epoch', return_value='other code'):
            self.engine.sync()
        self.assertIn('note.md', calls)
        with self.engine.store._connect() as db:
            epoch, = db.execute("SELECT value FROM metadata WHERE key='source_signature_epoch'").fetchone()
        self.assertEqual(epoch, 'other code')

    def test_a_clock_set_back_after_a_sighting_starts_the_wait_over(self):
        self.write()
        with clock(3600):
            self.engine.sync()
        (payload, seen), = self.signatures().values()
        with clock(5):
            self.engine.sync()
        (payload, again), = self.signatures().values()
        self.assertEqual(payload, '')
        self.assertLess(again, seen)
        with clock(10):
            self.engine.sync()
        with self.reads() as calls, clock(20):
            self.engine.sync()
        self.assertEqual(calls, [])

    def test_a_backup_restored_over_an_edit_is_indexed(self):
        # cp -p: the old bytes and the old mtime come back in place.
        path = self.write()
        self.settle()
        backup = self.root / 'backup.md'
        shutil.copy2(path, backup)
        put(path, get(path).replace('Alpha', 'A much longer edit of the'))
        self.settle()
        shutil.copy2(backup, path)
        self.sync_both()
        self.assertEqual(self.record('note')['text'], 'Alpha calibration.\n')
        self.sync_both()

    def test_renames_are_followed(self):
        labelled = self.write('notes/labelled.md', id='labelled')
        plain = put(self.vault / 'notes/plain.md', 'A note without frontmatter.\n')
        self.settle()
        with self.engine.store._connect() as db:
            plain_id, = db.execute("SELECT id FROM markdown_sources WHERE source='notes/plain.md'").fetchone()
        os.rename(labelled, labelled.with_name('moved.md'))
        os.rename(plain, plain.with_name('plain-moved.md'))
        self.assertEqual(self.sync_both()['deleted'], 1)
        self.assertEqual(self.record('labelled')['source'], 'notes/moved.md')
        self.assertIsNone(self.record(plain_id))
        self.assertEqual(set(self.signatures()), {'notes/moved.md', 'notes/plain-moved.md'})
        self.settle()
        # A directory rename changes no stat field of the files below it.
        os.rename(self.vault / 'notes', self.vault / 'archive')
        self.sync_both()
        self.assertEqual(sorted(set(self.last_reads)), ['moved.md', 'plain-moved.md'])
        self.assertEqual(self.record('labelled')['source'], 'archive/moved.md')
        self.assertEqual(set(self.signatures()), {'archive/moved.md', 'archive/plain-moved.md'})
        self.settle()
        self.sync_both()
        self.assertEqual(self.last_reads, [])

    def test_a_case_only_rename_is_followed(self):
        path = self.write('notes/Note.md')
        self.settle()
        os.rename(path, path.with_name('note.md'))
        self.sync_both()
        self.assertEqual(self.record('note')['source'], 'notes/note.md')
        self.assertEqual(set(self.signatures()), {'notes/note.md'})
        self.settle()

    def test_a_note_moved_out_and_back_is_read_again(self):
        path = self.write()
        self.write('notes/other.md', id='other')
        with patch.object(subject, '_stat_signature', coarse_signature):
            self.settle()
            away = self.root / 'away.md'
            os.rename(path, away)
            self.assertEqual(self.sync_both()['deleted'], 1)
            self.assertEqual(set(self.signatures()), {'notes/other.md'})
            self.edit(away)
            os.rename(away, path)
            self.sync_both()
            self.assertEqual(sorted(set(self.last_reads)), ['note.md'])
            self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')

    @unittest.skipIf(os.name == 'nt', 'hard links on NTFS were never tried')
    def test_hard_links_are_two_sources_of_one_file(self):
        first = put(self.vault / 'notes/first.md', 'Alpha calibration.\n')
        second = self.vault / 'notes/second.md'
        try:
            os.link(first, second)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest('hard links unavailable on this filesystem')
        self.settle()
        self.sync_both()
        self.assertEqual(self.last_reads, [])
        first.write_bytes(first.read_bytes().replace(b'Alpha', b'Omega'))
        self.assertEqual(self.sync_both()['indexed'], 2)
        self.assertEqual(sorted(set(self.last_reads)), ['first.md', 'second.md'])
        with self.engine.store._connect() as db:
            texts = [json.loads(row[0])['text'] for row in db.execute('SELECT payload FROM records')]
        self.assertEqual(texts, ['Omega calibration.\n'] * 2)

    @unittest.skipIf(os.name == 'nt', 'hard links on NTFS were never tried')
    def test_a_receipt_view_that_became_a_hard_link_to_a_settled_note_is_noticed(self):
        note = self.write()
        self.engine.receipt('is', 'Kalibrasyon yapıldı.', ['notes/note.md'], 'codex')
        with patch.object(subject, '_stat_signature', tunneled_signature):  # the change time does not tell of the link
            for _ in range(3):
                with self.later():
                    self.engine.sync()
            view, = (self.vault / 'daily/v3').glob('*.md')
            linked = view.with_name('link')
            try:
                os.link(note, linked)
            except (OSError, NotImplementedError, AttributeError):
                self.skipTest('hard links unavailable on this filesystem')
            os.replace(linked, view)
            for full in (False, True):
                with self.subTest(full=full), self.later():
                    self.engine.sync(full=full)
                    self.assertIsNone(self.record('note'))

    def test_a_note_replaced_by_a_symlink_is_rejected_on_every_sync(self):
        path = self.write()
        target = self.write('notes/target.md', id='target')
        self.settle()
        path.unlink()
        self.link(path, target)
        for _ in range(3):
            result = self.sync_both()
            self.assertEqual(result['warnings'], [{'source': 'notes/note.md', 'reason': 'symlink source rejected'}])
            self.assertIsNone(self.record('note'))
            self.assertIsNotNone(self.record('target'))
        self.assertEqual(set(self.signatures()), {'notes/target.md'})

    def test_a_source_dated_in_the_future_is_read_every_time(self):
        path = self.write()
        self.write('notes/other.md', id='other')
        future = time.time_ns() + 86_400 * 1_000_000_000
        os.utime(path, ns=(future, future))
        self.settle()
        for old, new in ((b'Alpha', b'Omega'), (b'Omega', b'Gamma')):
            self.sync_both()
            self.assertEqual(sorted(set(self.last_reads)), ['note.md'])
            self.assertEqual(self.signatures()['notes/note.md'][0], '')
            self.edit(path, old, new)
        self.sync_both()
        self.assertEqual(self.record('note')['text'], 'Gamma calibration.\n')

    def test_a_directory_that_becomes_excluded_takes_its_signatures_with_it(self):
        self.write('notes/pkg/note.md')
        self.write('notes/pkg/deep/inner.md', id='inner')
        self.write('notes/keep.md', id='keep')
        with patch.object(subject, '_stat_signature', coarse_signature):
            self.settle()
            self.assertEqual(set(self.signatures()), {'notes/keep.md', 'notes/pkg/note.md', 'notes/pkg/deep/inner.md'})
            os.rename(self.vault / 'notes/pkg', self.vault / 'notes/node_modules')
            result = self.sync_both()
            self.assertEqual((result['indexed'], result['deleted']), (1, 2))
            self.assertEqual(set(self.signatures()), {'notes/keep.md'})
            self.assertEqual(self.last_reads, [])
            self.edit(self.vault / 'notes/node_modules/note.md')
            for _ in range(2):
                self.sync_both()
            os.rename(self.vault / 'notes/node_modules', self.vault / 'notes/pkg')
            self.assertEqual(self.sync_both()['indexed'], 3)
            self.assertEqual(sorted(set(self.last_reads)), ['inner.md', 'note.md'])
            self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')
            self.settle()
            self.sync_both()
            self.assertEqual(self.last_reads, [])

    def test_read_time_diagnostics_are_reported_on_every_warm_sync(self):
        self.write('notes/good.md', id='good')
        self.write('notes/dead.md', id='dead', supersedes=['no-such-record'])
        self.write('notes/generated.md', id='generated', generated=True)
        self.write('notes/visibility.md', id='visibility', visibility='secret')
        put(self.vault / 'notes/yaml.md', '---\nid: yaml\nnested: {a: 1}\n---\nBody.\n')
        put(self.vault / 'notes/task.md', '---\nid: task\nkind: task\n---\n---\nid: inner\n---\nBody.\n')
        put(self.vault / 'notes/open.md', '---\nid: open\nBody.\n')
        (self.vault / 'notes/binary.md').write_bytes(b'\xff\xfe\x00not utf-8')
        first = self.sync_both()
        self.assertEqual(first['status'], 'degraded')
        reasons = {w['source']: w['reason'] for w in first['warnings']}
        self.assertIn('UTF-8', reasons['notes/binary.md'])  # #543
        self.assertEqual(sorted(reasons),
                         ['notes/binary.md', 'notes/open.md', 'notes/task.md', 'notes/visibility.md', 'notes/yaml.md'])
        self.assertEqual((first['indexed'], first['supersedes_issue_count']), (2, 1))
        for _ in range(2):
            self.assertEqual(self.sync_both(), first)
        self.assertEqual(sorted(set(self.last_reads)),
                         ['binary.md', 'generated.md', 'open.md', 'task.md', 'visibility.md', 'yaml.md'])
        self.assertEqual(set(self.signatures()), {'notes/good.md', 'notes/dead.md'})

    def test_a_receipt_divergence_is_reported_on_every_warm_sync(self):
        # #205/#239: another device wrote the same event_id and the merge kept its file.
        self.write('notes/task.md', id='task')
        other = self.root / 'other-vault'
        put(other / 'notes/task.md', get(self.vault / 'notes/task.md'))
        there = subject.SyncEngine(other, self.root / 'other-state')
        mine = self.engine.receipt('shared-topic', 'Calibration done here.', ['notes/task.md'], 'codex')
        there.receipt('shared-topic', 'Calibration done there.', ['notes/task.md'], 'claude')
        source = self.vault / mine['source']
        source.unlink()
        source.write_bytes((other / mine['source']).read_bytes())
        for _ in range(4):
            with self.later(), self.reads() as calls:
                result = self.engine.sync()
            self.assertEqual(result['status'], 'conflict')
            self.assertEqual([conflict['source'] for conflict in result['conflicts']
                              if conflict.get('kind') == 'receipt_divergence'], [mine['source']])
        self.assertNotIn('task.md', calls)

    def test_a_task_written_through_the_engine_is_read_back(self):
        put(self.vault / 'notes/task.md',
            subject.render(dict(id='task', kind='task', revision=1, status='active'), 'Calibrate.\n'))
        self.settle()
        with self.later():
            updated = self.engine.update_task('task', 1, {'status': 'waiting'})
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(self.signatures()['notes/task.md'][0], '')
        with self.later():
            self.oracle.sync(full=True)
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
        self.settle()
        self.assertEqual(self.record('task')['status'], 'waiting')
        self.sync_both()
        self.assertEqual(self.last_reads, [])

    def test_a_missing_or_foreign_signature_table_is_rebuilt(self):
        self.write()
        for statements in (('DROP TABLE source_signatures',),
                           ('DROP TABLE source_signatures',
                            'CREATE TABLE source_signatures(source TEXT PRIMARY KEY, id TEXT NOT NULL)',
                            "INSERT INTO source_signatures VALUES ('notes/note.md','note')")):
            self.settle()
            with self.engine.store._connect() as db:
                for statement in statements:
                    db.execute(statement)
            self.sync_both()
            self.assertEqual(self.last_reads, ['note.md', 'note.md'])
            self.assertEqual(self.signatures()['notes/note.md'][0], '')

    def test_signatures_are_saved_without_sqlite_json_functions(self):
        cache = subject._SignatureCache

        def without_json(db, *args, **kwargs):
            def execute(sql, *params):
                if 'json_each' in sql:
                    raise sqlite3.OperationalError('no such table: json_each')
                return db.execute(sql, *params)
            return cache(SimpleNamespace(execute=execute, executemany=db.executemany), *args, **kwargs)

        self.write()
        gone = self.write('notes/gone.md', id='gone')
        with patch.object(subject, '_SignatureCache', without_json):
            self.settle()
            self.assertEqual({source: len(row[0]) for source, row in self.signatures().items()},
                             {'notes/note.md': 64, 'notes/gone.md': 64})
            gone.unlink()
            self.assertEqual(self.sync_both()['deleted'], 1)
            self.assertEqual(self.last_reads, [])
            self.assertEqual(set(self.signatures()), {'notes/note.md'})

    def test_a_sync_that_fails_before_commit_leaves_no_signature_behind(self):
        path = self.write()
        self.settle()
        settled = self.signatures()
        path.write_bytes(path.read_bytes().replace(b'Alpha', b'Omega'))
        before = self.snapshot(self.engine)
        crash = RuntimeError('crash after the signatures')
        with patch.object(subject, 'project_receipts', side_effect=crash), self.later(), self.assertRaises(RuntimeError):
            self.engine.sync()
        self.assertEqual(self.snapshot(self.engine), before)
        self.assertEqual(self.signatures(), settled)
        self.sync_both()
        self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')

    def test_two_writers_of_one_state_share_the_signatures(self):
        paths = [self.write(f'notes/note-{i}.md', id=f'note-{i}') for i in range(6)]
        second = subject.SyncEngine(self.vault, self.state)
        self.addCleanup(second.store.close)
        self.settle()
        paths[0].write_bytes(paths[0].read_bytes().replace(b'Alpha', b'Omega'))
        with ThreadPoolExecutor(2) as pool, self.later():
            for result in pool.map(lambda engine: engine.sync(), [self.engine, second]):
                self.assertEqual(result['indexed'], 6)
            self.oracle.sync(full=True)
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
        self.settle()
        with self.reads() as calls, self.later():
            self.assertEqual(second.sync()['indexed'], 6)
        self.assertEqual(calls, [])

    def test_a_vault_and_state_copied_from_another_machine_are_read_again(self):
        for index in range(3):
            self.write(f'notes/note-{index}.md', id=f'note-{index}')
        self.settle()
        elsewhere = self.root / 'first-machine'
        os.rename(self.vault, elsewhere)
        shutil.copytree(elsewhere, self.vault)
        self.edit(self.vault / 'notes/note-0.md')
        self.sync_both()
        self.assertEqual(sorted(set(self.last_reads)), ['note-0.md', 'note-1.md', 'note-2.md'])
        self.assertEqual(self.record('note-0')['text'], 'Omega calibration.\n')

    def test_a_full_sync_reads_what_no_stat_can_show(self):
        # Coarse stat misses this change. Retrieval must refuse the stale record until sync --full.
        path = self.write()
        self.write('notes/other.md', id='other')
        with patch.object(subject, '_stat_signature', coarse_signature):
            self.settle()
            self.edit(path)
            with self.reads() as calls, self.later():
                self.engine.sync()
            self.assertEqual(calls, [])
            self.assertEqual(self.record('note')['text'], 'Alpha calibration.\n')
            self.assertEqual(self.engine.store._eligible()[1], 1)
            with self.later():
                self.oracle.sync(full=True)
            with self.reads() as calls, self.later():
                result = self.engine.sync(full=True)
            self.assertEqual(sorted(set(calls)), ['note.md', 'other.md'])
            self.assertEqual(result['status'], 'succeeded')
            self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
            self.assert_index_is_fresh()
            self.assertEqual(self.engine.store._eligible()[1], 0)
            with self.reads() as calls, self.later():
                self.engine.sync()
            self.assertEqual(calls, [])

    def test_cli_sync_full(self):
        path = self.write()
        cli_state = self.root / 'cli-state'

        def run(*arguments):
            result = run_here(CLI, ['--vault', str(self.vault), '--state', str(cli_state), 'sync', *arguments],
                              cwd=self.root, env=inherited_env())
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        self.assertEqual(run()['indexed'], 1)
        path.write_bytes(path.read_bytes().replace(b'Alpha', b'Omega'))
        self.assertEqual(run('--full')['status'], 'succeeded')
        with subject.SyncEngine(self.vault, cli_state).store._connect() as db:
            payload, = db.execute("SELECT payload FROM records WHERE id='note'").fetchone()
        self.assertEqual(json.loads(payload)['text'], 'Omega calibration.\n')


class ScanTest(WarmCase):
    @unittest.skipUnless(HAS_CHANGE_TIME, NO_CHANGE_TIME)
    @unittest.skipIf(tracemalloc.is_tracing(), 'do not reset tracing started by the caller')
    def test_warm_edit_does_not_keep_all_unchanged_bodies_in_memory(self):
        body = 'A synthetic paragraph.\n' * 3000
        for i in range(24):
            self.write(f'notes/{i}.md', id=f'n-{i}', text=body)
        path = self.write()
        self.settle()
        self.edit(path)
        with self.later():
            tracemalloc.start()
            try:
                result = self.engine.sync()
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        self.assertEqual(result['indexed'], 25)
        self.assertEqual(self.record('note')['revision'], 2)
        self.assertLess(peak, 24 * len(body))
        with self.later():
            self.assertEqual(result, self.oracle.sync(full=True))
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))

    @unittest.skipUnless(HAS_CHANGE_TIME, NO_CHANGE_TIME)
    def test_deleted_source_with_json_stored_as_a_blob_is_retired(self):
        path = self.write()
        self.settle()
        for engine in (self.engine, self.oracle):
            with engine.store._connect() as db:
                db.execute("UPDATE records SET payload=CAST(payload AS BLOB) WHERE id='note'")
        path.unlink()
        self.assertEqual(self.sync_both()['deleted'], 1)
        self.assertIsNone(self.record('note'))

    def test_warm_sync_record_queries_do_not_grow_with_the_vault(self):
        from v3_source_snapshot_test import observe
        counts = []
        for count in (4, 12):
            for i in range(count):
                self.write(f'notes/note-{i}.md', id=f'note-{i}')
            self.engine.sync()
            with observe(self.engine.store) as (statements, _):
                self.engine.sync()
            reads = [s for s in statements if 'FROM RECORDS' in s.upper() or 'FROM MARKDOWN_SOURCES' in s.upper()]
            counts.append(len(reads))
            self.assertLess(statements.index('BEGIN IMMEDIATE'), statements.index(reads[0]))
            self.assertFalse(any('INSERT OR REPLACE INTO MARKDOWN_SOURCES' in s.upper() for s in statements))
        self.assertEqual(counts[0], counts[1])

    def test_windows_reparse_points_require_fresh_resolution(self):
        with patch.object(os, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFDIR,
                                                                  st_reparse_tag=0xA0000003)):
            self.assertTrue(subject._path_redirected('synthetic-junction'))
        path = self.write()
        resolve = Path.resolve
        resolutions = []

        def counted(file, *args, **kwargs):
            resolutions.append(file)
            return resolve(file, *args, **kwargs)

        with patch.object(subject, '_path_redirected', return_value=True), \
                patch('beyin_v3._path_redirected', return_value=True), \
                patch.object(Path, 'resolve', counted):
            records, warnings, conflicts = self.engine._scan()
        self.assertEqual(list(records), ['note'])
        self.assertEqual((warnings, conflicts), ([], []))
        self.assertGreaterEqual(resolutions.count(path), 2)

    def test_revalidation_after_the_first_read(self):
        original = Path.read_bytes
        missing = 'source missing or outside vault'
        for action, reason in [('edit', 'source changed while scanning'), ('remove', missing),
                               ('external file', missing), ('external dir', missing),
                               ('internal file', None), ('internal dir', None)]:
            with self.subTest(action=action):
                path = self.write()
                target = self.vault / '.inside' if action.startswith('internal') else self.root / 'outside'
                target.mkdir(exist_ok=True)
                (target / 'note.md').write_bytes(original(path))
                calls = []

                def read(file):
                    raw = original(file)
                    if file == path and not calls:
                        calls.append(file)
                        if action == 'edit':
                            path.write_bytes(raw + b'Changed during scan.\n')
                        elif action.endswith('dir'):
                            path.parent.rename(self.vault / 'saved')
                            self.link(path.parent, target)
                        else:
                            path.unlink()
                            if action.endswith('file'):
                                self.link(path, target / 'note.md')
                    return raw

                try:
                    with patch.object(Path, 'read_bytes', read):
                        records, warnings, conflicts = self.engine._scan()
                    self.assertTrue(calls)
                    self.assertEqual(list(records), [] if reason else ['note'])
                    self.assertEqual(conflicts, [])
                    self.assertEqual(warnings, [{'source': 'notes/note.md', 'reason': reason}] if reason else [])
                finally:
                    if path.parent.is_symlink():
                        path.parent.unlink()
                        (self.vault / 'saved').rename(path.parent)
                    elif path.is_symlink():
                        path.unlink()

    def test_path_safety(self):
        path = self.write()
        outside = self.root / 'outside'
        put(outside / 'outside.md', 'Outside source.\n')
        for name, target in (('inside-link.md', path), ('outside-link.md', outside / 'outside.md'),
                             ('broken-link.md', outside / 'missing.md'), ('directory-link', outside)):
            self.link(self.vault / name, target)
        expected = [{'source': 'broken-link.md', 'reason': 'source outside vault'},
                    {'source': 'inside-link.md', 'reason': 'symlink source rejected'},
                    {'source': 'outside-link.md', 'reason': 'source outside vault'}]
        for _ in range(2):
            self.assertEqual(self.sync_both()['warnings'], expected)
        for relative in ('../outside/outside.md', str(path.resolve()), 'notes', 'missing.md',
                         'inside-link.md', 'outside-link.md', 'broken-link.md',
                         'directory-link/outside.md'):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                self.engine._path(relative, existing=True)


class FastWalkTest(WarmCase):
    def settle(self):
        self.write(visibility='internal')
        self.engine.sync()
        with clock(5):
            self.engine.sync()

    def test_private_old_writer_then_restored_metadata_stays_hidden(self):
        from beyin_v3_projections import _hidden_ref_sources
        self.settle()
        with self.engine.store._connect() as db:
            refs = ['notes/note.md']
            self.assertFalse(_hidden_ref_sources(db, refs, self.vault))
            snapshot = db.execute('SELECT * FROM metadata').fetchall()
            self.assertIsNotNone(db.execute('SELECT nonce FROM learning_map_epoch').fetchone())
            payload = json.loads(db.execute('SELECT payload FROM records').fetchone()[0])
            payload['visibility'] = 'private'
            db.execute('UPDATE records SET payload=?', (_json(payload),))
            db.execute('DELETE FROM metadata')
            db.executemany('INSERT INTO metadata VALUES (?,?)', snapshot)
            self.assertIsNone(db.execute('SELECT nonce FROM learning_map_epoch').fetchone())
            self.assertEqual(_hidden_ref_sources(db, refs, self.vault), set(refs))

    def test_partial_walk_discards_hits_on_change_and_deletion(self):
        self.settle()
        other = self.write('notes/z.md', id='z')
        self.assertEqual(self.engine.sync()['indexed'], 2)
        with clock(5):
            self.engine.sync()
        other.unlink()
        self.assertEqual(self.engine.sync()['deleted'], 1)
        self.write(visibility='private')
        self.engine.sync()
        self.assertEqual(self.record('note')['visibility'], 'private')

    def test_generated_notes_and_copy_warnings(self):
        generated = put(self.vault / 'catalog/list.md', subject.render({'generated': True, 'kind': 'catalog'}, 'Generated list.'))
        self.write('notes/Sezon 2.md', id='season')
        self.settle()
        self.assertEqual(self.engine.sync()['indexed'], 2)
        self.write('catalog/list.md', id='list')
        with self.reads() as calls:
            self.assertEqual(self.engine.sync()['indexed'], 3)
        self.assertEqual(set(calls), {generated.name})
        self.write('notes/Sezon.md', id='season-original')
        self.assertIn('notes/Sezon 2.md', [w['source'] for w in self.engine.sync()['warnings']])
        stamped = 'notes/Müşteri (çakışan kopya).md'
        put(self.vault / stamped, subject.render({'generated': True, 'kind': 'catalog'}, 'Copy.'))
        fast = self.engine.sync()
        self.assertLessEqual({'notes/Sezon 2.md', stamped}, {w['source'] for w in fast['warnings']})
        full = subject.SyncEngine(self.vault, self.state)
        self.addCleanup(full.store.close)
        self.assertEqual(fast['warnings'], full.sync(full=True)['warnings'])
        self.assertEqual(self.engine.copy_candidates, full.copy_candidates)

    def test_fast_walk_reports_exclusions_and_source_ids(self):
        put(self.state / 'index.json', json.dumps({'excluded_dirs': ['arşiv']}))
        put(self.vault / 'Arşiv/eski.md', 'Eski not.')
        self.settle()
        fresh = subject.SyncEngine(self.vault, self.state)
        self.addCleanup(fresh.store.close)
        with self.reads() as calls:
            fast = fresh.sync()
        self.assertEqual(calls, [])
        self.assertEqual(fast['index_exclusions']['pruned_dirs'], ['Arşiv'])
        self.assertEqual(fresh.source_ids, {'notes/note.md': 'note'})

    @unittest.skipIf(os.name != 'posix', 'directory symlinks need privileges on Windows')
    def test_fast_walk_refuses_a_vault_or_parent_swapped_for_a_symlink(self):
        # The engine resolved its root before the swap; only a full scan may judge the new path.
        for level in ('vault', 'parent'):
            with self.subTest(level=level):
                outer = self.root / ('dış-' + level)
                vault = outer / 'Kasa Notları'
                note = vault / 'notes/note.md'
                note.parent.mkdir(parents=True)
                note.write_text(subject.render({'id': 'note', 'kind': 'note'}, 'Gövde.\n'), encoding='utf-8')
                engine = subject.SyncEngine(vault, self.root / ('state-' + level))
                engine.sync()
                with clock(5):
                    engine.sync()
                engine.sync()
                swapped = vault if level == 'vault' else outer
                moved = swapped.with_name(swapped.name + '-taşındı')
                swapped.rename(moved)
                swapped.symlink_to(moved, target_is_directory=True)
                with patch.object(engine, '_scan_path', wraps=engine._scan_path) as checked:
                    engine.sync()
                    checked.assert_any_call('notes/note.md')

    def test_fast_walk_leaves_a_folder_that_became_a_nested_checkout(self):
        self.settle()
        (self.vault / 'notes/.git').mkdir()
        result = self.engine.sync()
        self.assertEqual((result['status'], result['deleted']), ('succeeded', 1))
        with self.engine.store._connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM markdown_sources').fetchone()[0], 0)

    def test_a_private_looking_field_keeps_its_warning_and_the_fast_walk(self):
        # `isPrivate: true` hides nothing and is only reported: one such note must not slow every sync down.
        path = self.vault / 'notes/dokum.md'
        path.parent.mkdir()
        path.write_text('---\nisPrivate: true\n---\nDepo dökümü.\n', encoding='utf-8')
        self.write('notes/gizli.md', id='gizli', private=True)
        self.settle()
        for _ in range(2):
            with self.reads() as calls, self.later():
                fast = self.engine.sync()
            self.assertEqual(calls, [])
            with self.later():
                full = self.engine.sync(full=True)
            said = [warning for warning in fast['warnings'] if warning['source'] == 'notes/dokum.md']
            self.assertEqual([warning['kind'] for warning in said], ['privacy_frontmatter'])
            self.assertEqual(fast['warnings'], full['warnings'])
        path.write_text('---\ntitle: Depo\n---\nDepo dökümü.\n', encoding='utf-8')
        self.settle()
        self.assertNotIn('notes/dokum.md', [warning['source'] for warning in self.engine.sync()['warnings']])
        path.unlink()
        self.assertNotIn('notes/dokum.md', [warning['source'] for warning in self.engine.sync()['warnings']])

    def test_fast_walk_registers_a_receipt_view_found_for_the_first_time(self):
        self.settle()
        view = self.vault / 'daily/2026-01-01.md'
        view.parent.mkdir()
        view.write_text(subject.render({'generated': True, 'kind': 'receipt-index'}, 'Makbuzlar.\n'),
                        encoding='utf-8')
        result = self.engine.sync()
        self.assertIn('daily/2026-01-01.md', self.engine.discovered_receipt_views, result['warnings'])


if __name__ == '__main__':
    unittest.main()
