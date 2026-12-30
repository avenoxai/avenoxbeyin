"""Bounded local state growth (#585): event snapshots, stale temp files and free pages.

Retention keeps the newest event of every current record, at most EVENTS_PER_RECORD newest events of
each record while they are younger than EVENT_RETENTION_DAYS, and the newest row of the table, so
MAX(sequence) never moves back. The table has no time column, and adding one would change the schema
an older release reads after a rollback. Age comes from sequence marks instead: at most once a day
MAX(sequence) is saved with the time in `metadata`.

Pruning runs in bounded batches from the background queue worker, never while a hook waits for it.
VACUUM rewrites the whole file under an exclusive lock, so only `beyin.py state-compact` runs it; that
command alone also removes the staging copies a killed write left in the vault, under the writer lock.
Never removed: `antigravity-sessions/key.json` (the prompt digest key) and a person's [kaydetme].
"""
from contextlib import ExitStack, closing, contextmanager, suppress
import json
from functools import cache
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
try:
    from beyin_v3_files import sqlite_uri
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode

EVENT_RETENTION_DAYS = 30
EVENTS_PER_RECORD = 10
PRUNE_BATCH = 500
COMPACT_BATCH = 5000
CHECK_INTERVAL_SECONDS = 86400
MARK_INTERVAL_SECONDS = 86400
WINDOW_SECONDS = EVENT_RETENTION_DAYS * 86400
CLOCK_JUMP_SECONDS = 2 * 86400
LOG_JUMP_SECONDS = 180 * 86400  # window_start: a gap in the write log itself, which has no daily marks
MARKS_KEPT = 2 * EVENT_RETENTION_DAYS
TEMP_MAX_AGE_SECONDS = 86400
JEV_CACHE_MAX_AGE_SECONDS = 86400  # the cache_ttl cap in beyin_v3_jev_client._validated
SESSION_MARKER_MAX_AGE_SECONDS = 24 * 3600  # as beyin_v3_dedupe/parallel/context_fill session files
INCREMENTAL_VACUUM_PAGES = 1024
COMPACT_HINT_BYTES = 64 * 1024 * 1024
MARKS_KEY = 'event_retention_marks'
CHECK_KEY = 'state_retention_last_check'
HOLD_KEY = 'event_retention_hold'
AUTO_VACUUM = {0: 'none', 1: 'full', 2: 'incremental'}

# Temp names in the state root. Every writer now goes through beyin_v3_files.write_file (`_WRITE_TEMP`);
# the other names are what older releases left.
_WRITE_TEMP = re.compile(r'\.beyin-[a-z0-9_]{8}')
_ROOT_TEMP = re.compile(
    r'(?:hook-(?:error|health)|passage-warm)\.json\.[0-9a-f]{32}\.tmp'
    r'|\.(?:beyin|beyin-update|index|inbox|hygiene|hermes-platforms|hermes-turns|hermes-local-context|parallel-sessions|scheduled|release|mqueue|context-share)-[a-z0-9_]{8}'
    r'|\.(?:token-counts|passages)-[a-z0-9_]{8}\.tmp'
    # Words of notes in the search files of releases before 3.40.0. The first complete index deletes them
    # (beyin_v3_search.OLD_FILES); this is for one that was in use then, or that an older release made again.
    r'|passages\.json|passages\.sqlite3(?:-journal|-wal|-shm)?|token-counts\.json|passage-warm\.json'
    # What a rollback says about an index it could not delete (beyin_v3_update); this release uses the index.
    r'|arama-dizini-silinemedi\.txt')
_FOLDER_TEMP = {
    '.': _ROOT_TEMP,
    'hook-queue': re.compile(r'[0-9a-f]{64}\.json\.[0-9a-f]{32}\.tmp'),
    'receipt-reminders': re.compile(r'[0-9a-f]{64}\.edited\.[0-9a-f]{32}\.tmp'),
    'antigravity-sessions': re.compile(r'(?:[0-9a-f]{64}|key)\.json\.[0-9a-f]{32}\.tmp'),
    'antigravity-notices': re.compile(r'[0-9a-f]{64}\.json\.[0-9a-f]{32}\.tmp'),
    'correction-cues': re.compile(r'[a-z]+-[0-9a-f]{24}\.(?:json|optout)\.[0-9a-f]{32}\.tmp'),
    'bridged-sessions': re.compile(r'[0-9a-f]{64}\.json\.[0-9a-f]{32}\.tmp'),
    # beyin_v3_sync.atomic stages every journal entry here; the replay reads only *.json.
    'markdown-journal': _WRITE_TEMP,
}

# Temp names the engine's vault writers stage beside their target. A note replaced on POSIX is staged
# in a private folder (_VAULT_STAGE_DIR) that holds one file (_VAULT_STAGE_FILE).
_VAULT_TEMP = re.compile(
    r'\.beyin-[a-z0-9_]{8}'
    r'|\.beyin-(?:note|moc)-[a-z0-9_]{8}\.tmp'
    r'|\.beyin-(?:preferences|daily-layout|person-template|projects|workspaces)-[a-z0-9_]{8}'
    r'|\.yakala-[a-z0-9_]{8}')
_VAULT_STAGE_DIR = re.compile(r'\.beyin-note-[a-z0-9_]{8}')
_VAULT_STAGE_FILE = re.compile(r'\.?beyin-note-[a-z0-9_]{8}\.tmp')
# Folders the engine writes whatever the index holds; the vault root holds its settings files.
_VAULT_WRITTEN = ('', 'receipts', 'daily/v3', 'knowledge/v3', '.beyin-note-write', '.beyin-note-write/backups')
# A live write renames its stage within moments; only a dead process leaves one this old.
VAULT_TEMP_MAX_AGE_SECONDS = 15 * 60
VAULT_SWEEP_LOCK_SECONDS = 5
# Per-conversation markers and deferred notices the hook and bridge write (#903); never key.json.
# Each with its maximum age: correction cues stay for their 7-day window (beyin_v3_corrections),
# a bridged session's key as long as the write log rows it names (beyin_v3_writelog, #1738).
_SESSION_MARKERS = {
    'antigravity-sessions': (re.compile(r'[0-9a-f]{64}\.json'), SESSION_MARKER_MAX_AGE_SECONDS),
    'antigravity-notices': (re.compile(r'[0-9a-f]{64}\.json'), SESSION_MARKER_MAX_AGE_SECONDS),
    'correction-cues': (re.compile(r'[a-z]+-[0-9a-f]{24}\.(?:json|optout)'), 7 * 86400),
    'bridged-sessions': (re.compile(r'[0-9a-f]{64}\.json'), WINDOW_SECONDS),
    'receipt-reminders': (re.compile(r'[0-9a-f]{64}\.(?:k?done|edited|cli|prompt|pending-(?:receipt|knowledge|context-fill))'),
                          WINDOW_SECONDS),
}

_JEV_CACHE_ENTRY = re.compile(r'[0-9a-f]{64}\.json|\.beyin-[a-z0-9_]{8}')  # a score, or its temporary file

# An event may go when it is not the table's newest row, is old or beyond its
# record's newest EVENTS_PER_RECORD, and is not the newest event of a current record.
_PRUNABLE = '''
    FROM events e
    WHERE e.sequence < (SELECT MAX(sequence) FROM events)
      AND (e.sequence <= :cutoff
           OR e.sequence < COALESCE((SELECT n.sequence FROM events n WHERE n.record_id = e.record_id
                                     ORDER BY n.sequence DESC LIMIT 1 OFFSET :offset), 0))
      AND (NOT EXISTS (SELECT 1 FROM records r WHERE r.id = e.record_id)
           OR EXISTS (SELECT 1 FROM events n WHERE n.record_id = e.record_id AND n.sequence > e.sequence))
'''


def _busy(exc):
    text = str(exc).lower()
    return 'locked' in text or 'busy' in text


def _metadata(db, key, decode):
    row = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
    try:
        return decode(row[0]) if row else None
    except (TypeError, ValueError):
        return None


def _marks(db):
    value = _metadata(db, MARKS_KEY, json.loads)
    if not isinstance(value, list):
        return [], []
    marks = [tuple(pair) for pair in value if isinstance(pair, list) and len(pair) == 2
             and all(type(part) is int and part >= 0 for part in pair)]
    # Each part is in time order. A mark older than the one before it starts the second part: the clock went back.
    turn = next((index for index in range(1, len(marks)) if marks[index][0] < marks[index - 1][0]), len(marks))
    return marks[:turn], marks[turn:]


def _cutoff(marks, now):
    """Largest sequence that existed at least EVENT_RETENTION_DAYS ago, or 0."""
    return max((sequence for at, sequence in marks if at <= now - WINDOW_SECONDS), default=0)


def _record_mark(db, now, due):
    """Save today's MAX(sequence); keep only the marks that can still decide an age at `due`.

    While the clock stands before a date it has already shown, one of the two is wrong. The new marks then
    wait apart and age nothing. They are dropped when the clock passes that date again (it was right), and
    replace it when they have covered a whole window themselves (a clock that ran ahead for a day)."""
    top = db.execute('SELECT COALESCE(MAX(sequence), 0) FROM events').fetchone()[0]
    marks, apart = ([mark for mark in part if mark[1] <= top] for part in _marks(db))
    if not marks or now >= marks[-1][0]:
        apart, current = [], marks
    else:
        gap = now - apart[-1][0] if apart else 0
        # A longer gap may be the correction itself, so no more than CLOCK_JUMP_SECONDS of it count as age.
        late = max(0, int(gap - CLOCK_JUMP_SECONDS))
        current = apart = [(at + late, sequence) for at, sequence in apart] if gap >= 0 else []
    if not current or now - current[-1][0] >= MARK_INTERVAL_SECONDS:
        current.append((int(now), int(top)))
    if apart and now - apart[0][0] >= WINDOW_SECONDS:
        marks, apart = [mark for mark in marks if mark[0] <= apart[0][0]] + apart, []
    threshold = due - WINDOW_SECONDS
    old = [mark for mark in marks if mark[0] <= threshold][-1:]
    # Daily marks of one window are far fewer; a clock that jumps about can save more.
    kept = (old + [mark for mark in marks if mark[0] > threshold])[-MARKS_KEPT:] + apart
    db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
               (MARKS_KEY, json.dumps(kept, separators=(',', ':'))))
    return _cutoff(marks, due)


def _due(db, now):
    """(time of the last check or None, time up to which an age may count now, when that wait began or None).

    After a gap since the last check the clock may have jumped ahead, which would age the whole window at once.
    Only what was old at that check goes now; the gap counts once the new date has held for a day, whatever
    runs in between. A clock that went back says nothing about any age yet: for a day nothing goes for its age."""
    last = _metadata(db, CHECK_KEY, float)
    if last is None:
        return last, now, None
    if not 0 <= now - last <= CLOCK_JUMP_SECONDS:
        return last, last if last < now else min([now, *(mark[0] for mark in _marks(db)[0][:1])]), now
    try:
        due, since = map(float, _metadata(db, HOLD_KEY, json.loads))
    except (TypeError, ValueError):
        return last, now, None
    return (last, due, since) if 0 <= now - since < CHECK_INTERVAL_SECONDS else (last, now, None)


def _save_wait(db, due, since):
    """Kept apart from the time of the last check, which every run moves on: a second run must not end the wait."""
    if since is None:
        db.execute('DELETE FROM metadata WHERE key=?', (HOLD_KEY,))
    else:
        db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (HOLD_KEY, json.dumps([due, since])))


def _parameters(cutoff, limit=None):
    values = {'cutoff': int(cutoff), 'offset': EVENTS_PER_RECORD - 1}
    if limit is not None:
        values['limit'] = int(limit)
    return values


def prune_events(db, now, limit, due=None):
    """Delete at most `limit` events prunable at `due`; the caller holds a write transaction."""
    cutoff = _record_mark(db, now, now if due is None else due)
    return db.execute('DELETE FROM events WHERE sequence IN (SELECT e.sequence ' + _PRUNABLE +
                      ' ORDER BY e.sequence LIMIT :limit)', _parameters(cutoff, limit)).rowcount


def window_start(db, table, column, now):
    """Rows dated before this are past the window; 0 keeps them all for one day.

    Every append prunes, so a clock a year ahead would empty the log with its first write. After
    a gap that long the rows wait until the new date has held for a day, as in maintain()."""
    start = now - WINDOW_SECONDS
    older = db.execute(f'SELECT MAX({column}) FROM {table} WHERE {column} < ?', (start,)).fetchone()[0]
    newer = db.execute(f'SELECT MIN({column}) FROM {table} WHERE {column} >= ?', (start,)).fetchone()[0]
    newer = now if newer is None else newer
    return 0 if older is not None and newer - older > LOG_JUMP_SECONDS and now - newer < 86400 else start


def prune_write_log(db, now, limit=None):
    """Delete at most `limit` write_log rows older than the event window (#771 item 4); return the count."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='write_log'").fetchone():
        return 0
    return db.execute('DELETE FROM write_log WHERE rowid IN (SELECT rowid FROM write_log WHERE at < ? LIMIT ?)',
                      (window_start(db, 'write_log', 'at', now), -1 if limit is None else int(limit))).rowcount


def _write_log_retention(store, now, limit=None, dry_run=False):
    """The separate write log has its own transaction. A busy log cannot block index maintenance."""
    from beyin_v3_writelog import connect_log, log_path
    try:
        if not log_path(store.state_dir, store.write_log_generation).exists():
            return 0  # nothing to prune, and maintenance never creates the log
        with connect_log(store, write=not dry_run) as log:
            if dry_run:
                return prunable_write_log(log, now)
            removed = prune_write_log(log, now, limit)
            # Receipt contexts age out with the rows they point to, also when no receipt arrives.
            if log.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_write_context'").fetchone():
                removed += log.execute('DELETE FROM receipt_write_context WHERE rowid IN (SELECT rowid FROM '
                                       'receipt_write_context WHERE cutoff < ? LIMIT ?)',
                                       (window_start(log, 'receipt_write_context', 'cutoff', now), -1 if limit is None else int(limit))).rowcount
            return removed
    except (sqlite3.Error, OSError, ValueError):
        return 0


def prunable_write_log(db, now):
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    rows = db.execute('SELECT COUNT(*) FROM write_log WHERE at < ?', (window_start(db, 'write_log', 'at', now),)).fetchone()[0] if 'write_log' in tables else 0
    if 'receipt_write_context' in tables:
        rows += db.execute('SELECT COUNT(*) FROM receipt_write_context WHERE cutoff < ?',
                           (window_start(db, 'receipt_write_context', 'cutoff', now),)).fetchone()[0]
    return rows


def prunable_events(db, now):
    """(count, payload bytes) of the events retention would remove now; reads only."""
    count, size = db.execute('SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(e.record AS BLOB))), 0) ' + _PRUNABLE,
                             _parameters(_cutoff(_marks(db)[0], now))).fetchone()
    return count, size


def _incremental_vacuum(db):
    if db.execute('PRAGMA auto_vacuum').fetchone()[0] != 2:
        return 0
    free = db.execute('PRAGMA freelist_count').fetchone()[0]
    count = min(int(free), INCREMENTAL_VACUUM_PAGES)
    # Python 3.11 steps a row-less PRAGMA once, so incremental_vacuum(N) would free a single page there.
    for _ in range(count):
        db.execute('PRAGMA incremental_vacuum(1)')
    return count


def _matching(folder, *patterns):
    """(path, lstat) of the entries here whose name matches a pattern."""
    with suppress(OSError):
        with os.scandir(folder) as listing:
            paths = [entry.path for entry in listing if any(p.fullmatch(entry.name) for p in patterns)]
        for path in paths:
            with suppress(OSError):
                yield Path(path), os.lstat(path)


def _regular_files(folder, *patterns):
    """(path, lstat) of the regular files here whose name matches a pattern; never follows a link."""
    from beyin_v3 import _path_redirected
    if _path_redirected(folder):  # also missing; a junction on Python 3.11
        return
    for path, info in _matching(folder, *patterns):
        if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_reparse_tag', 0):
            yield path, info


def stale_temp_files(state, now=None):
    """Our own leftover temp files older than TEMP_MAX_AGE_SECONDS; never follows a link."""
    now = time.time() if now is None else now
    state, folders = Path(state), set(_FOLDER_TEMP)
    with suppress(OSError), os.scandir(state) as listing:  # write_file stages beside its target, in any folder
        folders.update(entry.name for entry in listing if entry.is_dir(follow_symlinks=False))
    found = []
    for name in folders:
        found += [path for path, info in _regular_files(state / name, _FOLDER_TEMP.get(name, _WRITE_TEMP), _WRITE_TEMP)
                  if now - info.st_mtime > TEMP_MAX_AGE_SECONDS]
    return sorted(found)


def stale_session_markers(state, now=None):
    """Per-conversation markers older than their folder's maximum age; never follows a link."""
    now = time.time() if now is None else now
    found = []
    for name, (pattern, max_age) in _SESSION_MARKERS.items():
        # An empty pair is a [kaydetme] from before .optout (#754).
        found += [path for path, info in _regular_files(Path(state) / name, pattern)
                  if now - info.st_mtime > max_age and (info.st_size or not path.name.endswith('done'))]
    return sorted(found)


def _sweep(paths, *, dir_fd=None):
    removed = 0
    for path in paths:
        with suppress(OSError):  # gone already, or still held open on Windows; the next sweep retries
            os.unlink(path, dir_fd=dir_fd)
            removed += 1
    return removed


def sweep_session_markers(state, now=None):
    return _sweep(stale_session_markers(state, now))


def sweep_temp_files(state, now=None):
    return _sweep(stale_temp_files(state, now))


def _vault_folders(store):
    """Folders the engine writes into, each a real directory inside the vault; never walks the vault.

    The fixed engine folders, the folders of indexed markdown sources and receipt views, and the
    folders of sources a pending journal entry names."""
    relatives = set(_VAULT_WRITTEN)
    with suppress(sqlite3.Error), store._connect() as db:
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, column in (('markdown_sources', 'source'), ('receipt_views', 'path'),
                              ('receipt_flat_views', 'path')):
            if table in tables:
                relatives.update(value.rpartition('/')[0] for (value,) in
                                 db.execute(f'SELECT DISTINCT {column} FROM {table}') if isinstance(value, str))
    journal = Path(store.state_dir) / 'markdown-journal'
    for path, info in _regular_files(journal, re.compile(r'.*\.json', re.S)):
        if info.st_size > 64 * 1024 * 1024:
            continue
        with suppress(OSError, ValueError, AttributeError, RecursionError):
            with path.open(encoding='utf-8') as handle:
                source = json.load(handle).get('source')
            if isinstance(source, str):
                relatives.add(source.rpartition('/')[0])

    vault = Path(store.vault_root)

    @cache
    def plain(folder):
        with suppress(OSError):
            info = folder.lstat()
            return stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_reparse_tag', 0)
        return False

    folders = []
    for relative in sorted(relatives):
        parts = relative.split('/') if relative else []
        # A stored path is relative POSIX; anything else is not a folder this sweep may touch.
        if '\\' in relative or '\x00' in relative or any(part in ('', '.', '..') or ':' in part for part in parts):
            continue
        folder = vault
        for part in parts:
            folder = folder / part
            if not plain(folder):
                break
        else:
            folders.append(folder)
    return folders


def _dead(info, now):
    """An entry of this user that no live writer can still own."""
    return (not getattr(info, 'st_reparse_tag', 0)
            and (not hasattr(os, 'geteuid') or info.st_uid == os.geteuid())
            and now - info.st_mtime > VAULT_TEMP_MAX_AGE_SECONDS)


def _dead_stage(path, now):
    """Names inside a dead private staging folder, or None when anything there is not ours."""
    try:
        with os.scandir(path) as listing:
            children = [entry.name for entry in listing]
        for name in children:
            info = os.lstat(os.path.join(path, name))
            if not (_VAULT_STAGE_FILE.fullmatch(name) and stat.S_ISREG(info.st_mode) and _dead(info, now)):
                return None
    except OSError:
        return None
    return children


def _stale_vault_entries(store, now):
    found = []
    for folder in _vault_folders(store):
        for path, info in _matching(folder, _VAULT_TEMP, _VAULT_STAGE_DIR):
            name = path.name
            if not _dead(info, now):
                continue
            if stat.S_ISREG(info.st_mode) and _VAULT_TEMP.fullmatch(name):
                found.append((path, None))
            elif stat.S_ISDIR(info.st_mode) and _VAULT_STAGE_DIR.fullmatch(name):
                children = _dead_stage(path, now)
                if children is not None:
                    found.append((path, children))
    return sorted(found)


def stale_vault_temp_files(store, now=None):
    """Staging copies a killed vault write left beside its target; a staging folder counts once."""
    now = time.time() if now is None else now
    return [path for path, _ in _stale_vault_entries(store, now)]


def _remove_stage(path, children):
    if os.unlink in os.supports_dir_fd and hasattr(os, 'O_NOFOLLOW') and hasattr(os, 'O_DIRECTORY'):
        # Relative to the opened folder: a folder swapped for a link cannot redirect the unlink.
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in children:
                if not stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    raise OSError('staging entry is no longer a regular file')
                os.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)
    else:
        for name in children:
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
                raise OSError('staging folder is no longer a directory')
            os.unlink(os.path.join(path, name))
    os.rmdir(path)


def sweep_vault_temp_files(store, now=None, timeout=VAULT_SWEEP_LOCK_SECONDS):
    """Remove stale_vault_temp_files under the vault writer lock; a busy writer skips this run."""
    now = time.time() if now is None else now
    if not _stale_vault_entries(store, now):
        return 0  # nothing to do: never create the lock folder or wait for a writer
    from beyin_v3_notes import NoteConflict, vault_locked
    removed = 0
    with suppress(NoteConflict, OSError, ValueError), vault_locked(store.vault_root, timeout=timeout):
        for path, children in _stale_vault_entries(store, now):  # again, now that no writer runs
            with suppress(OSError):
                if children is None:
                    os.unlink(path)
                else:
                    _remove_stage(path, children)
                removed += 1
    return removed


@contextmanager
def jev_cache_directory(state):
    """Lock an anchored POSIX cache directory; unsupported platforms fail closed.

    The lock is shared with the Jev publisher. Opening each child relative to its parent
    keeps a swapped directory from redirecting deletes.
    """
    if os.name != 'posix' or not hasattr(os, 'O_NOFOLLOW'):
        yield None
        return
    import fcntl
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = None
        try:
            for name in (state, '.cache', 'jev'):
                fd = os.open(name, flags, dir_fd=fd)
                stack.callback(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            stack.close()
            fd = None
        yield fd


def _expired_jev_names(fd, now):
    found = []
    for name in os.listdir(fd):
        if not _JEV_CACHE_ENTRY.fullmatch(name):
            continue
        with suppress(OSError):
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or now - info.st_mtime <= JEV_CACHE_MAX_AGE_SECONDS:
                continue
            # The client goes by created_at; a copy or restore may keep an old mtime.
            item = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(item, 'rb') as stream:
                current = os.fstat(stream.fileno())
                if not stat.S_ISREG(current.st_mode) or current.st_size > 1024 * 1024:
                    continue
                raw = stream.read(1024 * 1024 + 1)
            created = None
            with suppress(ValueError, RecursionError, AttributeError):
                created = json.loads(raw).get('created_at')
            if type(created) is int or (type(created) is float and math.isfinite(created)):
                if created >= now - JEV_CACHE_MAX_AGE_SECONDS:
                    continue
            found.append(name)
    return sorted(found)


def expired_jev_cache(state, now=None):
    """Only entries that this platform can safely sweep; never writes."""
    now = time.time() if now is None else now
    with suppress(OSError), jev_cache_directory(state) as fd:
        if fd is not None:
            return [Path(state) / '.cache' / 'jev' / name for name in _expired_jev_names(fd, now)]
    return []


def sweep_jev_cache(state, now=None):
    now = time.time() if now is None else now
    with suppress(OSError), jev_cache_directory(state) as fd:
        if fd is not None:
            return _sweep(_expired_jev_names(fd, now), dir_fd=fd)
    return 0


def maintain(store, now=None, batch=PRUNE_BATCH):
    """Bounded background maintenance for the queue worker; throttled to once a day."""
    now = time.time() if now is None else now
    result = {'status': 'done', 'events_removed': 0, 'write_log_removed': 0, 'pages_freed': 0, 'temp_files_removed': 0,
              'jev_cache_removed': 0, 'session_markers_removed': 0}
    try:
        with store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            last, due, since = _due(db, now)
            if last is not None and 0 <= now - last < CHECK_INTERVAL_SECONDS:
                return dict(result, status='throttled')
            _save_wait(db, due, since)
            if due == last:
                result['status'] = 'waiting'
            result['events_removed'] = prune_events(db, now, batch, due)
            if result['events_removed'] < batch:
                # Backlog gone: wait a day. A full batch lets the next drain continue.
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (CHECK_KEY, repr(float(now))))
            result['pages_freed'] = _incremental_vacuum(db)
    except sqlite3.OperationalError as exc:
        if not _busy(exc):
            raise
        return dict(result, status='busy')
    # Every append also prunes a batch, so a log backlog does not hold back the daily throttle.
    result['write_log_removed'] = _write_log_retention(store, due, batch)
    result['temp_files_removed'] = sweep_temp_files(store.state_dir, due)
    result['jev_cache_removed'] = sweep_jev_cache(store.state_dir, due)
    result['session_markers_removed'] = sweep_session_markers(store.state_dir, due)
    return result


def _sizes(database, *, events=False):
    with closing(sqlite3.connect(sqlite_uri(Path(database).resolve()), uri=True, timeout=1)) as db:
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        pages = db.execute('PRAGMA page_count').fetchone()[0]
        free = db.execute('PRAGMA freelist_count').fetchone()[0]
        mode = db.execute('PRAGMA auto_vacuum').fetchone()[0]
        sizes = {'database_bytes': pages * page_size, 'free_bytes': free * page_size,
                 'auto_vacuum': AUTO_VACUUM.get(mode, 'unknown')}
        if events:
            sizes['events'] = db.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        return sizes


def compact(store, dry_run=False, now=None):
    """Explicit `state-compact`: prune everything due now, sweep temp files (also the staging copies a
    killed vault write left in the vault), then VACUUM."""
    now = time.time() if now is None else now
    try:
        before = _sizes(store.database)
    except sqlite3.OperationalError as exc:
        if not _busy(exc):
            raise
        return {'status': 'busy', 'vacuum': 'skipped'}
    if dry_run:
        try:
            with store._connect() as db:
                due = _due(db, now)[1]
                count, size = prunable_events(db, due)
        except sqlite3.OperationalError as exc:
            if not _busy(exc):
                raise
            return {'status': 'busy', 'vacuum': 'skipped'}
        write_log_prunable = _write_log_retention(store, due, dry_run=True)
        return dict(before, status='planned', events_prunable=count, event_bytes_prunable=size,
                    write_log_prunable=write_log_prunable,
                    stale_temp_files=len(stale_temp_files(store.state_dir, due)),
                    stale_vault_temp_files=len(stale_vault_temp_files(store, due)),
                    expired_jev_cache=len(expired_jev_cache(store.state_dir, due)),
                    stale_session_markers=len(stale_session_markers(store.state_dir, due)))
    result = {'status': 'compacted', 'events_removed': 0, 'write_log_removed': 0,
              'database_bytes_before': before['database_bytes']}
    due = None
    try:
        while True:
            # One transaction per batch keeps hooks and the sync worker waiting briefly at most.
            with store._connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if due is None:
                    _, due, since = _due(db, now)
                    _save_wait(db, due, since)
                batch = prune_events(db, now, COMPACT_BATCH, due)
                if batch < COMPACT_BATCH:
                    db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (CHECK_KEY, repr(float(now))))
            result['events_removed'] += batch
            if batch < COMPACT_BATCH:
                break
        while True:
            rows = _write_log_retention(store, due, COMPACT_BATCH)
            result['write_log_removed'] += rows
            if rows < COMPACT_BATCH:
                break
    except sqlite3.OperationalError as exc:
        if not _busy(exc):
            raise
        result.update(status='busy', vacuum='skipped')  # the uncommitted batch rolled back whole
    if due is None:
        result.update(temp_files_removed=0, vault_temp_files_removed=0,
                      jev_cache_removed=0, session_markers_removed=0)
    else:
        result['temp_files_removed'] = sweep_temp_files(store.state_dir, due)
        # After the batches: the vault lock is taken before, never inside, a database transaction.
        result['vault_temp_files_removed'] = sweep_vault_temp_files(store, due)
        result['jev_cache_removed'] = sweep_jev_cache(store.state_dir, due)
        result['session_markers_removed'] = sweep_session_markers(store.state_dir, due)
    if result['status'] == 'compacted':
        try:
            with closing(sqlite3.connect(store.database, timeout=store.busy_timeout, isolation_level=None)) as db:
                # Takes effect in this VACUUM; later frees return pages without another full rewrite.
                db.execute('PRAGMA auto_vacuum=INCREMENTAL')
                db.execute('VACUUM')
            result['vacuum'] = 'done'
        except sqlite3.OperationalError as exc:
            result['status'] = 'busy' if _busy(exc) else 'needs_attention'
            result['vacuum'] = 'busy' if _busy(exc) else 'failed: ' + str(exc)
    try:
        after = _sizes(store.database)
    except sqlite3.OperationalError as exc:
        if not _busy(exc):
            raise
        if result['status'] == 'compacted':
            result['status'] = 'busy'
    else:
        result.update(database_bytes_after=after['database_bytes'], free_bytes=after['free_bytes'],
                      auto_vacuum=after['auto_vacuum'])
    return result


def storage_report(state, now=None):
    """Doctor's read-only view: sizes, event count and leftover temp files."""
    state = Path(state)
    database = state / 'memory.sqlite3'
    report = {'stale_temp_files': len(stale_temp_files(state, now)),
              'expired_jev_cache': len(expired_jev_cache(state, now)),
              'event_retention': {'days': EVENT_RETENTION_DAYS, 'per_record': EVENTS_PER_RECORD}}
    if database.is_symlink() or not database.is_file():
        return dict(report, status='absent')
    report.update(_sizes(database, events=True))
    free = report['free_bytes']
    report['compact_suggested'] = free >= COMPACT_HINT_BYTES and free * 4 >= report['database_bytes']
    return dict(report, status='ok')
