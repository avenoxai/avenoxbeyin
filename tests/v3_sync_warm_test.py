#!/usr/bin/env python3
"""A warm sync reads only what changed (#233): no lost edit, and every conflict stays visible.

Most cases are checked against LegacySyncEngine, the frozen engine that reads every source, on its own state
directory over the same vault. Fixtures are bytes: text mode would turn '\n' into '\r\n' on Windows.
"""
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
import threading
import time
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
resolve_supersedes = subject.resolve_supersedes
project_receipts = subject.project_receipts
_hash = subject._hash
parse = subject.parse
_has_conflict_markers = subject._has_conflict_markers
EXCLUDED_DIRS = subject.EXCLUDED_DIRS
EXCLUDED_FILES = subject.EXCLUDED_FILES


class LegacySyncEngine(subject.SyncEngine):
    # Frozen source from the original engine: deliberately keep per-note SQL and
    # independent path validation here so this oracle cannot follow the new loops.
    def _path(self, relative, existing=False):
        if not isinstance(relative, str) or Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('relative source required')
        path = self.root / relative
        if not path.resolve().is_relative_to(self.root):
            raise ValueError('source outside vault')
        cursor = path
        while cursor != self.root:
            if cursor.is_symlink():
                raise ValueError('symlink source rejected')
            cursor = cursor.parent
        if existing and not path.is_file():
            raise ValueError('source missing')
        return path

    def _scan(self):
        records, warnings, conflicts = {}, [], []
        copies = {}
        for directory, dirs, files in os.walk(self.root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d.casefold() not in EXCLUDED_DIRS and not (Path(directory) / d).is_symlink())
            for name in sorted(files):
                if name.startswith('.') or not name.lower().endswith('.md') or name.casefold() in EXCLUDED_FILES or name.casefold().startswith('setup-'):
                    continue
                path = Path(directory) / name
                relative = path.relative_to(self.root).as_posix()
                try:
                    self._path(relative, existing=True)
                    raw = path.read_bytes()
                    text = subject.decode_utf8(raw)  # #543: the engine's named UTF-8 reason.
                    if _has_conflict_markers(text):
                        raise ValueError('unresolved git conflict markers; resolve the merge before sync')
                    metadata, body = parse(text)
                    if metadata.get('kind') == 'task' and body.lstrip().startswith('---'):
                        raise ValueError('task has embedded frontmatter; reconcile metadata and body explicitly')
                    if metadata.get('kind') == 'receipt' or metadata.get('generated') is True:
                        continue
                    record = dict(metadata, source=relative, text=body)
                    record.setdefault('id', 'md-' + _hash(relative)[:24])
                    record.setdefault('kind', 'note')
                    record = self.store._validate(record)
                    if record['source_sha256'] != _hash(raw):
                        raise ValueError('source changed while scanning')
                    copies.setdefault(record['id'], []).append(relative)
                    records[record['id']] = record
                except (ValueError, OSError, UnicodeError) as exc:
                    warnings.append({'source': relative, 'reason': str(exc)})
                    if subject._PRIVACY_REFUSAL.match(str(exc)):
                        # The report's shape, not the scan: the engine types a refused privacy value.
                        warnings[-1]['kind'] = 'privacy_refused'
        for id, sources in sorted(copies.items()):
            if len(sources) > 1:
                # The report's shape, not the scan: a copied note is a warning for each copy, no conflict.
                records.pop(id, None)
                warnings += [{'source': source, 'kind': 'duplicate_id', 'id': id, 'sources': sources,
                              'reason': subject.DUPLICATE_ID_REASON} for source in sources]
        return records, warnings, conflicts

    def sync(self):
        # Serialize recovery, source scan and projection across local processes.
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            completed, recovery_conflicts = self._recover(db)
            receipt_warnings, receipt_conflicts = self._scan_receipts(db)
            records, warnings, conflicts = self._scan()
            warnings.extend(receipt_warnings)
            conflicts.extend(recovery_conflicts + receipt_conflicts)
            old_owned = {row[0] for row in db.execute('SELECT id FROM markdown_sources')}
            deleted = 0
            for id in old_owned - records.keys():
                row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
                if row:
                    old = json.loads(row[0])
                    db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('delete',?,?,?)", (id, old['revision'], row[0]))
                    db.execute('DELETE FROM records WHERE id=?', (id,))
                    deleted += 1
                db.execute('DELETE FROM markdown_sources WHERE id=?', (id,))
            for id, record in records.items():
                row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
                if row and id in old_owned:
                    previous = json.loads(row[0])
                    if previous['source_sha256'] != record['source_sha256']:
                        record['revision'] = max(record['revision'], previous['revision'] + 1)
                    else:
                        record['revision'] = max(record['revision'], previous['revision'])
                payload = _json(record)
                if row and id not in old_owned and row[0] != payload:
                    conflicts.append({'id': id, 'reason': 'id already owned by another record'})
                    continue
                if not row or row[0] != payload:
                    event_type = 'update' if row else 'ingest'
                    db.execute('INSERT OR REPLACE INTO records VALUES (?,?)', (id, payload))
                    db.execute('INSERT INTO events(event_type,record_id,revision,record) VALUES (?,?,?,?)', (event_type, id, record['revision'], payload))
                db.execute('INSERT OR REPLACE INTO markdown_sources VALUES (?,?)', (id, record['source']))
            conflicts.extend(project_receipts(self, db, warnings))
            # A supersedes value that retires nothing is reported, not a degraded scan: no
            # source was excluded and the hook must not warn on every turn about it.
            dead_supersedes = resolve_supersedes([json.loads(row[0]) for row in db.execute('SELECT payload FROM records ORDER BY id')])[1]
            if conflicts:
                # A receipt hidden by a directory mtime that did not move surfaces as a view
                # conflict; the next sync then rescans receipts/ in full.
                db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
        for entry in completed:
            entry.unlink(missing_ok=True)
        result = {'status': 'conflict' if conflicts else 'degraded' if warnings else 'succeeded', 'indexed': len(records), 'deleted': deleted, 'warnings': warnings, 'conflicts': conflicts}
        if dead_supersedes:
            result['supersedes_issues'] = dead_supersedes[:20]
            result['supersedes_issue_count'] = len(dead_supersedes)
        return result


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


@contextmanager
def clock(seconds):
    """Run a sync as if it happened `seconds` from now (no real sleeping)."""
    offset = int(seconds * 1_000_000_000)
    with patch.object(subject.time, 'time_ns', side_effect=lambda: _real_time_ns() + offset):
        yield


@contextmanager
def clock_at(time_ns):
    """Run a sync at exactly this time, however long the test itself takes."""
    with patch.object(subject.time, 'time_ns', return_value=time_ns):
        yield


@contextmanager
def evicted(path):
    """The file is a cloud placeholder: its name is there, its bytes are not."""
    original = Path.read_bytes

    def read(file):
        if Path(file).name == path.name:
            raise OSError(errno.EDEADLK, 'Resource deadlock avoided')
        return original(file)

    with patch.object(Path, 'read_bytes', read):
        yield


class WarmCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-warm-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.engine = subject.SyncEngine(self.vault, self.state)
        self.oracle = LegacySyncEngine(self.vault, self.root / 'oracle-state')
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
        """Each settled sync happens a minute after the previous one, past the racy window."""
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

    def sync_both(self):
        """One sync of each engine over the same vault; reports and tables must be equal.

        self.last_reads names the sources the cached engine read (twice each: scan and validation).
        """
        with self.later():
            with self.reads() as calls:
                result = self.engine.sync()
            expected = self.oracle.sync()
        self.last_reads = calls
        self.assertEqual(result, expected)
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
        self.assert_index_is_fresh()
        return result

    def assert_index_is_fresh(self):
        """Retrieval's own gate: a record is used only while its hash is that of its source."""
        with self.engine.store._connect() as db:
            rows = db.execute('SELECT s.source, r.payload FROM markdown_sources s JOIN records r ON r.id=s.id').fetchall()
        for source, payload in rows:
            # open(), not Path.read_bytes: the tests patch and count that one.
            with open(self.vault / source, 'rb') as handle:
                self.assertEqual(json.loads(payload)['source_sha256'], hashlib.sha256(handle.read()).hexdigest(), source)

    def signatures(self):
        """source -> (payload_sha256, seen_ns); an empty hash is a signature seen once, not trusted."""
        with self.engine.store._connect() as db:
            return {row[0]: row[1:] for row in db.execute('SELECT source, payload_sha256, seen_ns FROM source_signatures')}

    def settle(self):
        """Index the vault and make every signature trusted (read after the racy window)."""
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
        """Other text of the same size in the same file, with the old modification time."""
        before = path.stat()
        self.assertEqual(len(old), len(new))
        path.write_bytes(path.read_bytes().replace(old, new))
        self.put_back(path, before)

    def replace(self, path):
        """An atomic save: a new file of the same size and time takes the name."""
        before = path.stat()
        replacement = path.with_name('note.md.tmp')
        replacement.write_bytes(path.read_bytes().replace(b'Alpha', b'Omega'))
        self.put_back(replacement, before)
        os.replace(replacement, path)
        self.assertNotEqual(path.stat().st_ino, before.st_ino)


class StatSignatureTest(WarmCase):
    def test_settled_unchanged_sources_are_not_read(self):
        for index in range(5):
            self.write(f'notes/note-{index}.md', id=f'note-{index}')
        self.settle()
        with self.reads() as calls:
            result = self.sync_both()
        self.assertEqual(result['status'], 'succeeded')
        # Only the oracle read the five notes (twice each: scan and validation).
        self.assertEqual(len(calls), 10)
        self.assertEqual(self.last_reads, [])
        with self.reads() as calls, self.later():
            self.assertEqual(self.engine.sync()['indexed'], 5)
        self.assertEqual(calls, [])

    def test_one_late_edit_checks_reads_and_hashes_each_note_once(self):
        # #1534: the sync a prompt waits for checked all parents of all notes once any note had changed.
        paths = [self.write(f'notes/a/{i // 10}/n-{i:02d}.md', id=f'n-{i}') for i in range(40)]
        self.settle()
        edited = paths[-1]
        # Neither the size of the file nor the time of its folder changes.
        parent = edited.parent.stat()
        self.replace(edited)
        os.utime(edited.parent, ns=(parent.st_atime_ns, parent.st_mtime_ns))
        # The largest directory has ten names. A global sort of forty signatures
        # would be extra work even if the walk only visited each name once.
        sizes = []

        def ordered(rows, *args, **kwargs):
            result = sorted(rows, *args, **kwargs)
            sizes.append(len(result))
            return result

        with (patch.object(subject, 'source_stat', wraps=subject.source_stat) as stats,
              patch.object(subject, '_path_redirected', wraps=subject._path_redirected) as redirected,
              patch.object(self.engine, '_scan_path', wraps=self.engine._scan_path) as proven,
              patch.object(subject, '_parse_frontmatter', wraps=subject._parse_frontmatter) as parses,
              patch.object(subject.os, 'scandir', wraps=os.scandir) as listings,
              patch.object(subject, 'sorted', ordered, create=True),
              patch.object(subject, '_hash', wraps=subject._hash) as hashes, self.later()):
            result = self.engine.sync()
        self.assertEqual(self.record('n-39')['text'], 'Omega calibration.\n')
        self.assertEqual(sum(str(call.args[0]) == str(edited.parent) for call in listings.call_args_list), 1)
        self.assertLessEqual(max(sizes, default=0), 10)
        self.assertLessEqual(stats.call_count, len(paths) + 1)
        self.assertLessEqual(hashes.call_count, len(paths) + 4)
        self.assertEqual(parses.call_count, 1)
        looked = [str(call.args[0]) for call in redirected.call_args_list]
        self.assertLess(looked.count(str(self.vault / 'notes/a')), 10)
        self.assertEqual({call.args[0] for call in proven.call_args_list}, {'notes/a/3/n-39.md'})
        with self.later():
            self.assertEqual(result, self.oracle.sync())
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))

    def test_edit_without_supersedes_does_not_decode_unrelated_records(self):
        for i in range(20):
            self.write(f'notes/n-{i}.md', id=f'n-{i}')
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

        with patch.object(subject, 'resolve_supersedes', wraps=subject.resolve_supersedes) as graph:
            with patch.object(json, 'loads', observe), self.later():
                self.assertEqual(self.engine.sync()['indexed'], 21)
            self.assertEqual(set(decoded), {'note'})
            graph.assert_not_called()
            self.write(supersedes=['missing'])
            result = self.engine.sync()
            self.assertEqual([issue['value'] for issue in result['supersedes_issues']], ['missing'])
            graph.assert_called_once()
        self.write('notes/other.md', id='other')
        self.assertEqual(self.engine.sync()['supersedes_issue_count'], 1)

    def test_a_signature_is_trusted_from_its_second_read(self):
        # Seen once: remembered, not trusted. Read again two seconds later: trusted.
        self.write()
        self.sync_both()
        (payload, seen), = self.signatures().values()
        self.assertEqual(payload, '')
        self.sync_both()
        self.assertEqual(self.last_reads, ['note.md', 'note.md'])
        (payload, again), = self.signatures().values()
        self.assertEqual((len(payload), again), (64, seen))
        self.sync_both()
        self.assertEqual(self.last_reads, [])

    def test_a_same_size_edit_is_indexed(self):
        path = self.write()
        self.write('notes/other.md', id='other')
        self.settle()
        path.write_bytes(path.read_bytes().replace(b'Alpha', b'Omega'))
        self.assertEqual(self.sync_both()['status'], 'succeeded')
        self.assertEqual(set(self.last_reads), {'note.md'})
        self.assertEqual((self.record('note')['text'], self.record('note')['revision']), ('Omega calibration.\n', 2))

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

    def test_a_second_write_in_the_same_timestamp_tick_is_indexed(self):
        # Coarse timestamps: both writes carry one mtime. The first was read within the
        # racy window, so its signature is not trusted and the second write is read.
        path = self.write()
        with patch.object(subject, '_stat_signature', coarse_signature):
            with clock(0.5):
                self.engine.sync()
                self.oracle.sync()
            self.edit(path)
            with clock(1):
                result = self.engine.sync()
                self.assertEqual(result, self.oracle.sync())
            self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
            self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')
            # Read after the window, the signature is trusted from then on.
            with clock(10):
                self.engine.sync()
            with self.reads() as calls, clock(20):
                self.engine.sync()
            self.assertEqual(calls, [])

    def test_a_replaced_file_is_indexed(self):
        for signature in (subject._stat_signature, tunneled_signature):
            with self.subTest(signature=signature.__name__), patch.object(subject, '_stat_signature', signature):
                path = self.write()
                self.settle()
                self.replace(path)
                self.sync_both()
                self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')

    def test_a_lost_ownership_row_is_restored(self):
        # A hit needs markdown_sources to give the id to this source; without the row a full
        # read adopts the record again, so the cached sync must read too.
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
        with clock(-3600):
            result = self.engine.sync()
            self.assertEqual(result, self.oracle.sync())
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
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

    def test_a_changed_unreadable_placeholder_matches_a_full_read(self):
        # Same as reading every source: the warning, and what happens to the record.
        path = self.write()
        self.settle()
        before = path.stat()
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 5_000_000_000))
        with evicted(path):
            result = self.sync_both()
        reason = str(OSError(errno.EDEADLK, 'Resource deadlock avoided'))
        self.assertEqual(result['warnings'], [{'source': 'notes/note.md', 'reason': reason}])
        # Readable again: indexed again, as in a full read.
        self.sync_both()
        self.assertEqual(self.record('note')['text'], 'Alpha calibration.\n')

    def test_multiple_deletions_preserve_event_sequence(self):
        paths = [self.write(f'notes/note-{index}.md', id=f'note-{index}') for index in range(40)]
        self.sync_both()
        for path in paths:
            path.unlink()
        self.sync_both()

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
        for _ in range(3):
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
        # Rollback to a version without the table: it re-indexes an edit, the edit is then
        # reverted with its old mtime, and the update comes back. Stat cannot see the revert
        # here; the indexed payload is no longer the one the signature was recorded for.
        path = self.write()
        with patch.object(subject, '_stat_signature', coarse_signature):
            self.settle()
            original = path.read_bytes()
            before = path.stat()
            rolled_back = LegacySyncEngine(self.vault, self.state)
            self.edit(path)
            with self.later():
                rolled_back.sync()
            self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')
            path.write_bytes(original)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            with self.reads() as calls, self.later():
                self.engine.sync()
            self.assertIn('note.md', calls)
            self.assertEqual(self.record('note')['text'], 'Alpha calibration.\n')

    def test_a_payload_rewritten_by_another_writer_is_rebuilt(self):
        # The store API can rewrite an indexed row without touching its source; a full read
        # rebuilds the row from the source, so a hit must not keep the rewritten payload.
        self.write()
        self.settle()
        for engine in (self.engine, self.oracle):
            engine.store.update_task('note', 1, {'status': 'rewritten elsewhere'})
        self.sync_both()
        self.assertNotIn('status', self.record('note'))

    def test_rollback_edits_are_indexed_after_update(self):
        path = self.write()
        self.settle()
        rolled_back = LegacySyncEngine(self.vault, self.state)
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

    def test_signature_includes_ctime_and_file_id(self):
        st = os.stat(self.write())
        self.assertEqual(subject._stat_signature(st), (st.st_size, st.st_mtime_ns, st.st_ctime_ns, str(st.st_ino)))

    def test_a_file_server_clock_behind_this_one_does_not_hide_an_edit(self):
        # Timestamps stamped by a clock 10 s behind this machine's, in 2 s ticks: the first write
        # already looks old enough, and the edit lands in its tick. A signature seen once is not
        # trusted; it settles on a read two seconds of this machine's own clock later.
        start, second = time.time_ns(), 1_000_000_000
        path = self.write()
        with patch.object(subject, '_stat_signature', coarse_signature):
            for seconds, old, new in ((10, None, None), (10.5, b'Alpha', b'Omega'), (11.5, b'Omega', b'Gamma')):
                if old:
                    self.edit(path, old, new)
                # The sync times are pinned: a slow test run must not let the two seconds pass.
                with clock_at(start + int(seconds * second)):
                    result = self.engine.sync()
                    self.assertEqual(result, self.oracle.sync())
                self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
                self.assert_index_is_fresh()
            self.assertEqual(self.record('note')['text'], 'Gamma calibration.\n')
            with clock_at(start + 3600 * second):
                self.engine.sync()
            with self.reads() as calls, clock_at(start + 7200 * second):
                self.engine.sync()
            self.assertEqual(calls, [])

    def test_a_clock_set_back_after_a_sighting_starts_the_wait_over(self):
        # A first sighting dated ahead of the clock cannot prove that two seconds went by.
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
        # One file under a new spelling on a case-insensitive volume, a plain rename elsewhere.
        path = self.write('notes/Note.md')
        self.settle()
        os.rename(path, path.with_name('note.md'))
        self.sync_both()
        self.assertEqual(self.record('note')['source'], 'notes/note.md')
        self.assertEqual(set(self.signatures()), {'notes/note.md'})
        self.settle()

    def test_a_note_moved_out_and_back_is_read_again(self):
        # While it was away the walk did not reach it: its record and its signature left with it,
        # so an edit that no stat field shows is still read when it returns.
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
        # A note stamped ahead of the clock (another device, a wrong date) never settles.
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
        # node_modules is the exclusion the walk has today; a configured name prunes the same
        # walk. Excluded: the records and signature rows below it leave. Included again: the
        # files are read, even when no stat field of theirs moved.
        path = self.write('notes/pkg/note.md')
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
        # A source that only warns is never indexed, so it has no signature and is read each time.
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
        self.assertEqual(sorted(warning['source'] for warning in first['warnings']),
                         ['notes/binary.md', 'notes/open.md', 'notes/task.md', 'notes/visibility.md', 'notes/yaml.md'])
        self.assertEqual((first['indexed'], first['supersedes_issue_count']), (2, 1))
        for _ in range(4):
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
        # The write path replaces the source and syncs in one call, inside the racy window.
        put(self.vault / 'notes/task.md',
            subject.render(dict(id='task', kind='task', revision=1, status='active'), 'Calibrate.\n'))
        self.settle()
        with self.later():
            updated = self.engine.update_task('task', 1, {'status': 'waiting'})
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(self.signatures()['notes/task.md'][0], '')
        with self.later():
            self.oracle.sync()
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
        self.settle()
        self.assertEqual(self.record('task')['status'], 'waiting')
        self.sync_both()
        self.assertEqual(self.last_reads, [])

    def test_a_missing_or_foreign_signature_table_is_rebuilt(self):
        # Under an unchanged code version: a tool dropped the table, or left one of another shape.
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
        # The row-by-row fallback of save(), for an SQLite built without json_each.
        class WithoutJson:
            def __init__(self, db):
                self.db = db

            def execute(self, sql, *parameters):
                if 'json_each' in sql:
                    raise sqlite3.OperationalError('no such table: json_each')
                return self.db.execute(sql, *parameters)

            def executemany(self, sql, rows):
                return self.db.executemany(sql, rows)

        cache = subject._SignatureCache
        without_json = lambda db, *args, **kwargs: cache(WithoutJson(db), *args, **kwargs)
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
        # Records and signatures are one transaction: neither survives without the other.
        path = self.write()
        self.settle()
        settled = self.signatures()
        path.write_bytes(path.read_bytes().replace(b'Alpha', b'Omega'))
        before = self.snapshot(self.engine)
        crash = RuntimeError('crash after the signatures')
        with patch.object(subject, 'project_receipts', side_effect=crash), self.later():
            with self.assertRaises(RuntimeError):
                self.engine.sync()
        self.assertEqual(self.snapshot(self.engine), before)
        self.assertEqual(self.signatures(), settled)
        self.sync_both()
        self.assertEqual(self.record('note')['text'], 'Omega calibration.\n')

    def test_two_writers_of_one_state_share_the_signatures(self):
        # SQLite's write lock serializes whole syncs, so each one sees the other's finished rows.
        paths = [self.write(f'notes/note-{index}.md', id=f'note-{index}') for index in range(6)]
        second = subject.SyncEngine(self.vault, self.state)
        self.settle()
        paths[0].write_bytes(paths[0].read_bytes().replace(b'Alpha', b'Omega'))
        errors = []

        def run(engine):
            try:
                for _ in range(4):
                    engine.sync()
            except Exception as exc:  # reported below, in the test's thread
                errors.append(exc)

        with self.later():
            threads = [threading.Thread(target=run, args=(engine,)) for engine in (self.engine, second)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.oracle.sync()
        self.assertEqual(errors, [])
        self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
        self.settle()
        with self.reads() as calls, self.later():
            self.assertEqual(second.sync()['indexed'], 6)
        self.assertEqual(calls, [])

    def test_a_vault_and_state_copied_from_another_machine_are_read_again(self):
        # Same paths, bytes and mtimes, other files: no signature of the first machine matches.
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
        # The limit of any stat cache: an in-place edit of the same size with its mtime put back,
        # on a filesystem without a change time (FAT, exFAT; os.stat on Windows). A normal sync
        # cannot see it; retrieval still refuses the record (its hash is not the source's), and
        # `sync --full` reads everything.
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
                self.oracle.sync()
            with self.reads() as calls, self.later():
                result = self.engine.sync(full=True)
            self.assertEqual(sorted(set(calls)), ['note.md', 'other.md'])
            self.assertEqual(result['status'], 'succeeded')
            self.assertEqual(self.snapshot(self.engine), self.snapshot(self.oracle))
            self.assert_index_is_fresh()
            self.assertEqual(self.engine.store._eligible()[1], 0)
            # A full sync settles what it read like any other read.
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
    def test_unchanged_warm_sync_has_constant_record_sql(self):
        for count in (4, 12):
            with self.subTest(count=count):
                for index in range(count):
                    self.write(f'notes/note-{index}.md', id=f'note-{index}')
                self.engine.sync()
                statements = []
                connect = self.engine.store._connect

                @contextmanager
                def traced():
                    with connect() as db:
                        db.set_trace_callback(statements.append)
                        yield db

                with patch.object(self.engine.store, '_connect', traced):
                    self.engine.sync()
                sql = [' '.join(s.upper().split()) for s in statements]
                self.assertFalse(any(s.startswith('SELECT PAYLOAD FROM RECORDS WHERE') for s in sql), sql)
                self.assertFalse(any(s.startswith('INSERT OR REPLACE INTO MARKDOWN_SOURCES') for s in sql), sql)
                self.assertEqual(sql.count('SELECT ID, PAYLOAD FROM RECORDS'), 1)
                self.assertEqual(sql.count('SELECT ID, SOURCE FROM MARKDOWN_SOURCES ORDER BY ID'), 1)
                self.assertLess(sql.index('BEGIN IMMEDIATE'), sql.index('SELECT ID, PAYLOAD FROM RECORDS'))

    def test_scan_shares_resolution_but_reads_each_source_twice(self):
        for index in range(6):
            self.write(f'notes/note-{index}.md', id=f'note-{index}')
        counts = []
        original_resolve, original_read, original_lstat = Path.resolve, Path.read_bytes, os.lstat
        for engine in (self.oracle, self.engine):
            calls = dict(resolve=0, read=0, lstat=0)

            def resolve(path, *args, **kwargs):
                calls['resolve'] += 1
                return original_resolve(path, *args, **kwargs)

            def read(path):
                calls['read'] += 1
                return original_read(path)

            def lstat(path, *args, **kwargs):
                calls['lstat'] += 1
                return original_lstat(path, *args, **kwargs)

            with patch.object(Path, 'resolve', resolve), patch.object(Path, 'read_bytes', read), \
                    patch.object(os, 'lstat', lstat):
                result = engine._scan()
            self.assertEqual(result[1:], ([], []))
            counts.append(calls)
        self.assertEqual(counts[0]['read'], 12)
        self.assertEqual(counts[1]['read'], 12)
        self.assertEqual(counts[1]['resolve'], 0)
        self.assertEqual(counts[0]['resolve'], 12)
        if os.name != 'nt':
            # Windows resolves through GetFinalPathNameByHandle, not lstat; there the
            # comparison is the resolve count above.
            self.assertLess(counts[1]['lstat'], counts[0]['lstat'])

    def test_windows_reparse_points_require_fresh_resolution(self):
        # Junctions can leave the vault without being reported as Unix symlinks.
        with patch.object(os, 'lstat', return_value=SimpleNamespace(st_mode=stat.S_IFDIR,
                                                                  st_reparse_tag=0xA0000003)):
            self.assertTrue(subject._path_redirected('synthetic-junction'))
        path = self.write()
        resolve = Path.resolve
        resolutions = []

        def counted(file, *args, **kwargs):
            resolutions.append(file)
            return resolve(file, *args, **kwargs)

        # Force the conservative path in both checks; the original source stays valid.
        with patch.object(subject, '_path_redirected', return_value=True), \
                patch('beyin_v3._path_redirected', return_value=True), \
                patch.object(Path, 'resolve', counted):
            records, warnings, conflicts = self.engine._scan()
        self.assertEqual(list(records), ['note'])
        self.assertEqual((warnings, conflicts), ([], []))
        self.assertGreaterEqual(resolutions.count(path), 2)

    def test_second_read_detects_source_change(self):
        path = self.write()
        original_read = Path.read_bytes
        calls = []

        def read(file):
            raw = original_read(file)
            if file == path:
                calls.append(file)
                if len(calls) == 1:
                    path.write_bytes(raw + b'Changed during scan.\n')
            return raw

        with patch.object(Path, 'read_bytes', read):
            records, warnings, conflicts = self.engine._scan()
        self.assertEqual(len(calls), 2)
        self.assertEqual(records, {})
        self.assertEqual(warnings, [{'source': 'notes/note.md', 'reason': 'source changed while scanning'}])
        self.assertEqual(conflicts, [])

    def test_second_validation_rejects_removed_source(self):
        path = self.write()
        original_read = Path.read_bytes

        def read(file):
            raw = original_read(file)
            if file == path:
                path.unlink()
            return raw

        with patch.object(Path, 'read_bytes', read):
            records, warnings, _ = self.engine._scan()
        self.assertEqual(records, {})
        self.assertEqual(warnings, [{'source': 'notes/note.md', 'reason': 'source missing or outside vault'}])

    def test_symlink_swap_between_reads_matches_original(self):
        original_read = Path.read_bytes
        outside = self.root / 'outside'
        outside.mkdir()
        for directory_swap, inside in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(directory_swap=directory_swap, inside=inside):
                target = self.vault / '.inside' if inside else outside
                target.mkdir(exist_ok=True)
                results = []
                for engine in (self.oracle, self.engine):
                    path = self.write()
                    (target / 'note.md').write_bytes(original_read(path))
                    swapped = []

                    def read(file):
                        raw = original_read(file)
                        if file == path and not swapped:
                            if directory_swap:
                                path.parent.rename(self.vault / 'saved-notes')
                                self.link(path.parent, target)
                            else:
                                path.unlink()
                                self.link(path, target / 'note.md')
                            swapped.append(True)
                        return raw

                    try:
                        with patch.object(Path, 'read_bytes', read):
                            results.append(engine._scan())
                    finally:
                        if swapped:
                            if directory_swap:
                                path.parent.unlink()
                                (self.vault / 'saved-notes').rename(path.parent)
                            else:
                                path.unlink()
                self.assertEqual(results[0], results[1])
                if inside:
                    self.assertEqual(list(results[1][0]), ['note'])
                    self.assertEqual(results[1][1:], ([], []))
                else:
                    self.assertEqual(results[1][0], {})
                    self.assertEqual(results[1][1], [{'source': 'notes/note.md',
                                                   'reason': 'source missing or outside vault'}])

    def test_path_safety_matches_original(self):
        path = self.write()
        outside = self.root / 'outside'
        put(outside / 'outside.md', 'Outside source.\n')
        for name, target in (('inside-link.md', path), ('outside-link.md', outside / 'outside.md'),
                             ('broken-link.md', outside / 'missing.md'), ('directory-link', outside)):
            self.link(self.vault / name, target)
        expected = [{'source': 'broken-link.md', 'reason': 'source outside vault'},
                    {'source': 'inside-link.md', 'reason': 'symlink source rejected'},
                    {'source': 'outside-link.md', 'reason': 'source outside vault'}]
        for _ in range(3):
            self.assertEqual(self.sync_both()['warnings'], expected)
        for relative in ('../outside/outside.md', str(path.resolve()), 'notes', 'missing.md',
                         'inside-link.md', 'outside-link.md', 'broken-link.md',
                         'directory-link/outside.md'):
            errors = []
            for engine in (self.oracle, self.engine):
                with self.assertRaises(ValueError) as caught:
                    engine._path(relative, existing=True)
                errors.append(str(caught.exception))
            self.assertEqual(errors[0], errors[1])


class FastWalkTest(WarmCase):
    """The walk that serves a settled vault without judging each note says what the full scan says."""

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

    def test_fast_walk_requires_both_tables_and_original_schema(self):
        self.settle()
        with patch.object(self.engine, '_settled_id', wraps=self.engine._settled_id) as checked:
            self.assertEqual(self.engine.sync()['indexed'], 1)
            checked.assert_not_called()
            for statement in ('UPDATE markdown_sources SET source=source',
                              'UPDATE records SET payload=payload',
                              'CREATE TABLE other_writer(x)'):
                with self.subTest(statement=statement):
                    with self.engine.store._connect() as db:
                        snapshot = db.execute('SELECT * FROM metadata').fetchall()
                        db.execute(statement)
                        db.executemany('INSERT OR REPLACE INTO metadata VALUES (?,?)', snapshot)
                    checked.reset_mock()
                    self.engine.sync()
                    self.assertIn('notes/note.md', [call.args[1] for call in checked.call_args_list])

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

    def test_fast_walk_reads_generated_notes_like_the_full_scan(self):
        # Generated notes are read and left out on every scan, so they have no signature row;
        # a numbered name without its original is an ordinary note.
        generated = self.vault / 'catalog/list.md'
        generated.parent.mkdir()
        generated.write_text(subject.render({'generated': True, 'kind': 'catalog'}, 'Generated list.\n'),
                             encoding='utf-8')
        self.write('notes/Sezon 2.md', id='season')
        self.settle()
        with patch.object(self.engine, '_settled_id', wraps=self.engine._settled_id) as checked:
            result = self.engine.sync()
            self.assertEqual((result['status'], result['indexed']), ('succeeded', 2))
            checked.assert_not_called()
            # When the file becomes a note, prove its path and parse it once in place.
            generated.write_text(subject.render({'id': 'list', 'kind': 'note'}, 'Now a note.\n'), encoding='utf-8')
            with patch.object(self.engine, '_scan_path', wraps=self.engine._scan_path) as proven, \
                    patch.object(self.engine, '_read_source', wraps=self.engine._read_source) as read:
                self.assertEqual(self.engine.sync()['indexed'], 3)
                proven.assert_any_call('catalog/list.md')
                self.assertEqual([call.args[0] for call in read.call_args_list], [generated])
            # A numbered copy beside its original is listed by the full scan.
            self.write('notes/Sezon.md', id='season-original')
            checked.reset_mock()
            result = self.engine.sync()
            self.assertIn('notes/Sezon 2.md', [call.args[1] for call in checked.call_args_list])
            self.assertIn('notes/Sezon 2.md', [warning['source'] for warning in result['warnings']])

    def fast_and_full(self, require_fast=True):
        """(engine, sync result) twice for the same unchanged vault and state: as sync runs it, then full."""
        make_engine = lambda: subject.SyncEngine(self.vault, self.root / 'state')
        fast_engine = make_engine()
        with patch.object(fast_engine, '_settled_id', wraps=fast_engine._settled_id) as checked:
            fast = fast_engine.sync()
            if require_fast:
                checked.assert_not_called()
        full_engine = make_engine()
        with patch.object(full_engine, '_fast_unchanged_scan', return_value=None):
            full = full_engine.sync()
        return fast_engine, fast, full_engine, full

    def test_fast_walk_keeps_the_copy_warnings(self):
        # A numbered copy beside its original is indexed and named; a stamped one is never read, even a generated one.
        self.write('notes/Sezon.md', id='season-original')
        self.write('notes/Sezon 2.md', id='season')
        stamped = 'notes/Müşteri (çakışan kopya).md'
        put(self.vault / stamped, subject.render({'generated': True, 'kind': 'catalog'}, 'Kopya.\n'))
        self.settle()
        fast_engine, fast, full_engine, full = self.fast_and_full(require_fast=False)
        self.assertLessEqual({'notes/Sezon 2.md', stamped}, {warning['source'] for warning in fast['warnings']})
        self.assertEqual(fast['warnings'], full['warnings'])
        self.assertEqual(fast_engine.copy_candidates, full_engine.copy_candidates)

    def test_fast_walk_reports_exclusions_and_source_ids_like_the_full_scan(self):
        (self.root / 'state').mkdir(exist_ok=True)
        (self.root / 'state/index.json').write_text(json.dumps({'excluded_dirs': ['arşiv']}), encoding='utf-8')
        (self.vault / 'Arşiv').mkdir()
        (self.vault / 'Arşiv/eski.md').write_text('Eski not.\n', encoding='utf-8')
        self.settle()
        fast_engine, fast, full_engine, full = self.fast_and_full()
        self.assertEqual(fast['index_exclusions']['pruned_dirs'], ['Arşiv'])
        self.assertEqual(fast['index_exclusions'], full['index_exclusions'])
        # A new engine (one CLI run) must know which source owns which id after a fast scan.
        self.assertEqual(fast_engine.source_ids, {'notes/note.md': 'note'})
        self.assertEqual(fast_engine.source_ids, full_engine.source_ids)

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
                with patch.object(engine, '_settled_id', wraps=engine._settled_id) as checked:
                    engine.sync()
                    checked.assert_not_called()  # the fast walk served the unchanged vault
                swapped = vault if level == 'vault' else outer
                moved = swapped.with_name(swapped.name + '-taşındı')
                swapped.rename(moved)
                swapped.symlink_to(moved, target_is_directory=True)
                with patch.object(engine, '_scan_path', wraps=engine._scan_path) as checked:
                    engine.sync()
                    checked.assert_any_call('notes/note.md')

    def test_fast_walk_skips_nothing_the_full_scan_reports(self):
        self.settle()
        broken = self.vault / 'notes/broken.md'
        broken.write_text('---\nkind: task\n---\n---\nid: x\n---\nbody\n', encoding='utf-8')
        result = self.engine.sync()
        self.assertIn('notes/broken.md', [warning['source'] for warning in result['warnings']])
        with clock(5):
            self.assertIn('notes/broken.md', [warning['source'] for warning in self.engine.sync()['warnings']])

    def test_fast_walk_leaves_a_folder_that_became_a_nested_checkout(self):
        # The full scan never enters a folder holding .git; its indexed notes leave the index.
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
            fast_engine, fast, full_engine, full = self.fast_and_full()
            said = [warning for warning in fast['warnings'] if warning['source'] == 'notes/dokum.md']
            self.assertEqual([warning['kind'] for warning in said], ['privacy_frontmatter'])
            self.assertEqual(fast['warnings'], full['warnings'])
        path.write_text('---\ntitle: Depo\n---\nDepo dökümü.\n', encoding='utf-8')
        self.settle()
        self.assertNotIn('notes/dokum.md', [warning['source'] for warning in self.fast_and_full()[1]['warnings']])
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
