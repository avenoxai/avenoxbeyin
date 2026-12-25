"""Read the session write log (#771 item 4): which sources a session wrote, which sessions wrote a source.

`write_log` rows are written by the CLI writers (kind `cli`, `refresh`) and the editor hook
worker (kind `editor`). A row holds hashes only. This reader names a source only when
`history` shows every retained revision of its record to the audience (current source,
visibility, trust, receipt-view quarantine, homepage policy), the source is not sensitive and
not a rejected inference, and the file is a regular file inside the vault. A row it cannot
authorize is left out whole, so a hidden source looks like an unknown one. It never writes.

The log is its own database, `writes.sqlite3` in the state directory, apart from the memory
index: a damaged, locked or missing log can never fail, lock or corrupt the index whose writes it
observes, and releases that do not know it never open it. Like `context`, the readers serve the
`public` and `internal` audiences only.
"""
import base64
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import time
import unicodedata
try:
    from beyin_v3_files import remove_file, rename_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)
    rename_file = os.rename

AUDIENCES = ('public', 'internal')
LOG_DATABASE = 'writes.sqlite3'
LIMITS = ('Retained observations only: rows go after about 30 days, a failed or crashed log write leaves no row, '
          'and writes from plain shells, other clients and the human have none. `recorded_at` is when a CLI row was '
          'published after its write, or when the hook queued an editor row; it does not prove order. Editor rows '
          'hash the file after the tool ran and may hold the bytes of another writer. `current` compares bytes only. '
          'A note changed since the last sync, or with a revision the audience may not see, is left out until it qualifies.')
_SHA256 = re.compile(r'[0-9a-f]{64}')
# A selection of at most 100 entries is a few tens of KiB; a backup holds a note of at most 16 MiB in base64.
JOURNAL_LIMIT = 1024 * 1024
BACKUP_LIMIT = 24 * 1024 * 1024


# The log is optional: a locked log costs a row, never a wait of the command it observes.
LOG_BUSY_TIMEOUT = 0.5


def log_path(state, generation):
    """Resolve the log chosen when this index was created; only an index ID may enter the filename."""
    if generation is None:
        return Path(state) / LOG_DATABASE
    if not isinstance(generation, str) or not re.fullmatch(r'[0-9a-f]{32}', generation):
        raise ValueError('invalid write log generation')
    return Path(state) / ('writes-' + generation + '.sqlite3')


@contextmanager
def connect_log(store, *, write=False, timeout=LOG_BUSY_TIMEOUT):
    """A connection to the write log of `store`, or None when there is none yet and `write` is False.

    A writer creates the file (0600) on first use. A reader opens it read-only, so it never
    creates the file, its schema or a journal. The log belongs to the index identity and its
    current vault root. Reinstalling at the same path or forking the index elsewhere cannot
    adopt another vault’s observations."""
    path = log_path(store.state_dir, store.write_log_generation)
    with connect_bound_database(store, path, write, timeout) as db:
        yield db


@contextmanager
def connect_bound_database(store, path, write, timeout=LOG_BUSY_TIMEOUT):
    """Bind a dedicated local SQLite file to this index and vault."""
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('write log must be a regular file')
    if not path.exists():
        if not write:
            yield None
            return
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    uri = path.resolve().as_uri() + ('?mode=rw' if write else '?mode=ro')
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        if not write:
            db.execute('PRAGMA query_only=ON')
        with db:
            # First writers must not race the binding check.
            _first_lock(db, 'BEGIN IMMEDIATE' if write else 'SELECT 1 FROM sqlite_master LIMIT 1', timeout)
            # The index already proved its recorded spelling names this vault (one folder may
            # answer to several spellings); a log carries that same text, so it binds to it.
            root = str(store.vault_root)
            _bind(db, store.index_id, getattr(store, 'vault_binding', None) or root, write, root)
            yield db


def _first_lock(db, statement, timeout):
    """Run the statement that takes the first lock, waiting at most `timeout` seconds by the clock.

    SQLite's busy timeout adds up the sleeps it asked for, not the time that passed. Windows rounds
    each 1 ms sleep up to about 15 ms, so half a second took 1.1 s there, and longer on a busy machine."""
    until = time.monotonic() + timeout
    while True:
        try:
            db.execute(statement).fetchone()
            break
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc) or time.monotonic() >= until:
                raise
            time.sleep(0.02)
    db.execute('PRAGMA busy_timeout=' + str(int(timeout * 1000)))  # later statements and the commit


def _bind(db, index_id, root, write, spelling=None):
    if not isinstance(index_id, str) or not re.fullmatch(r'[0-9a-f]{32}', index_id):
        raise ValueError('index has no write log identity')
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    binding = dict(db.execute('SELECT key, value FROM log_binding')) if 'log_binding' in tables else {}
    if tables:
        if binding.get('index_id') != index_id or binding.get('vault_root') not in (root, spelling or root):
            raise ValueError('write log does not belong to this index and vault')
    elif write:
        db.execute('CREATE TABLE log_binding(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.executemany('INSERT INTO log_binding VALUES (?, ?)', [('index_id', index_id), ('vault_root', root)])


def _has_log(log):
    return log is not None and log.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='write_log'").fetchone() is not None


def _recorded_at(at):
    try:
        return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='seconds')
    except (TypeError, ValueError, OverflowError, OSError):
        return None  # a damaged time; Windows also refuses years past 3000


def source_key(source):
    return hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]


def scoped_session(raw, vault=None, cwd=None, *, state=None, harness=None):
    """Use the bridge grant for linked projects, the cwd for legacy roots, and the raw ID in the vault."""
    if vault is None:
        return raw
    cwd = Path(cwd or Path.cwd()).resolve()
    if cwd.is_relative_to(Path(vault).resolve()):
        return raw
    scope = str(cwd)
    if state is not None:
        from beyin_v3_kapi import HARNESSES, linked_root, read_links
        if harness is None:
            harness = ('pi' if os.environ.get('PI_SESSION_ID') == raw
                       else 'antigravity' if os.environ.get('ANTIGRAVITY_CONVERSATION_ID') == raw
                       else 'codex' if os.environ.get('CODEX_THREAD_ID') == raw
                       else 'opencode' if os.environ.get('OPENCODE_SESSION_ID') == raw
                       else 'claude')
        if harness in HARNESSES:
            link = linked_root([cwd], vault, read_links(state, vault, harness))
            if link:
                scope = link['id']
            elif harness != 'antigravity':
                # A subfolder of one verified git --project-root is that project (Claude Code carries `cd`).
                from beyin_v3_bridge import bridge_roots, repo_root
                owner = repo_root(cwd, bridge_roots(harness, state, vault))
                if owner is not None:
                    scope = str(owner)
    return json.dumps([scope, raw])


def _bridged_path(state, raw):
    return Path(state) / 'bridged-sessions' / (hashlib.sha256(raw.encode('utf-8')).hexdigest() + '.json')


def remember_bridged(state, harness, raw, session):
    """The bridge's SessionStart: this client's raw ID is the namespaced `session` of an outside project (#1738).

    Hashes only, like the hook queue: no path and no raw ID. `session` None forgets it, because a
    session that starts inside the vault has the vault's own key."""
    try:
        path = _bridged_path(state, raw)
        if session is None:
            path.unlink(missing_ok=True)
        else:
            from beyin_v3_hook import atomic
            atomic(path, {'harness': harness, 'session': hashlib.sha256(session.encode('utf-8')).hexdigest()})
    except (OSError, ValueError):
        pass  # without it a command run in the vault root keeps the vault's own key, as before


def session_digest(raw, vault=None, cwd=None, *, state=None, harness=None):
    """The hash that names a session's reminder markers; its first 24 characters are the write-log key.

    An agent may run a command in the vault root although its session was opened in a bridged outside
    project. It is still that session, so the key the bridge gave it applies, not the vault's (#1738)."""
    session = scoped_session(raw, vault, cwd, state=state, harness=harness)
    if session == raw and state is not None:
        try:
            known = json.loads(_bridged_path(state, raw).read_text(encoding='utf-8'))
            if harness in (None, known['harness']) and _SHA256.fullmatch(known['session']):
                return known['session']
        except (OSError, ValueError, TypeError, KeyError):
            pass
    return hashlib.sha256(session.encode('utf-8')).hexdigest()


def session_key(raw, vault=None, cwd=None, *, state=None, harness=None):
    return session_digest(raw, vault, cwd, state=state, harness=harness)[:24]


def log_clients(harness):
    """The two `harness` labels (often the same) under which this client's rows are found.

    OMP's shell exports PI_SESSION_ID, so the CLI logs its writes as `pi` while its receipts say
    `omp` (#1736). The session key must still match, so no other session's row counts."""
    return harness, 'pi' if harness == 'omp' else harness


def check_source(source):
    """A source selector must be spelled as the writer stores it: relative, forward slashes, no `.` or `..`."""
    parts = PurePosixPath(source).parts if isinstance(source, str) else ()
    if (not parts or '\\' in source or ':' in source or PurePosixPath(source).is_absolute()
            or PurePosixPath(source).as_posix() != source or any(part in ('.', '..') for part in parts)):
        raise ValueError('source must be a vault-relative path with forward slashes, as stored')
    return source


def inside(vault, source):
    """The regular file at `source` with no symlink on its way down from the vault, or None."""
    root = Path(vault).resolve()
    path = root
    for part in PurePosixPath(source).parts:
        path = path / part
        if path.is_symlink():
            return None
    return path if path.is_file() and path.resolve().is_relative_to(root) else None


def _sha(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path else None
    except OSError:
        return None


def authorized(store, vault, keys, audience):
    """{source key: (path, record, current sha256, revisions)} for the keys whose source the audience may see.

    `revisions` holds the byte hashes of the note's own retained revisions. A row is about this
    note only when its written bytes are one of them: a path that another note used before, or
    bytes the index never held for this note, are not this note's history.

    No index transaction stays open while history() verifies sources or files are hashed, so a
    slow disk under this reader never blocks a note write. After hashing the current file,
    compare the immutable event sequences. New, hidden or expired events leave the note out.
    """
    from beyin_v3 import _rejected_inference, sensitive_source
    with store._connect() as db:
        index = {source_key(source): (source, rid) for source, rid in db.execute('SELECT source, id FROM markdown_sources')}
    found = {}
    for key in keys:
        if key not in index:
            continue
        source, rid = index[key]
        if sensitive_source(source):
            continue
        visible = store.history(rid, audience)
        if not visible:
            continue
        if not all(isinstance(event, dict) and isinstance(event.get('record'), dict) for event in visible):
            continue
        revisions = {event['record'].get('source_sha256') for event in visible}
        record = visible[-1]['record']
        digest = record.get('source_sha256') if isinstance(record, dict) else None
        if not isinstance(digest, str) or not _SHA256.fullmatch(digest) or _rejected_inference(record):
            continue
        current = _sha(inside(vault, source))
        if current != digest:
            continue
        with store._connect() as db:
            retained = db.execute('SELECT sequence FROM events WHERE record_id=? ORDER BY sequence', (rid,)).fetchall()
        if [event.get('sequence') for event in visible] != [seq for (seq,) in retained]:
            continue
        found[key] = (source, record, current, revisions)
    return found


def _rows(db, where, values):
    return db.execute('SELECT session, harness, at, kind, source, before_sha256, after_sha256 FROM write_log '
                      'WHERE ' + where + ' ORDER BY at, rowid', values).fetchall()


def report(store, vault, key=None, source=None, client=None, audience='internal'):
    """Rows of one session (`key`, optionally one `client`) or one source path that the audience may see."""
    if audience not in AUDIENCES or bool(key) == bool(source):
        raise ValueError('give one of a session or a source, and a valid audience')
    if source is not None:
        check_source(source)
    # `source` names the note only once a visible row does: a hidden note's path is never echoed.
    result = {'session': key, 'client': client, 'source': None, 'log': 'absent', 'limits': LIMITS, 'writes': []}
    try:
        with connect_log(store) as log:
            if not _has_log(log):
                return result
            result['log'] = 'present'
            if key:
                found = _rows(log, 'session=?' + (' AND harness IN (?,?)' if client else ''),
                              (key, *log_clients(client)) if client else (key,))
            else:
                found = _rows(log, 'source=?', (source_key(source),))
        allowed = authorized(store, vault, {row[4] for row in found}, audience)
    except (sqlite3.DatabaseError, ValueError, OSError):
        return dict(result, log='unavailable')
    for session, harness, at, kind, hashed, before, after in found:
        if hashed not in allowed or after not in allowed[hashed][3]:
            continue  # not authorized, or not a revision of this note: left out whole
        path, _, current, revisions = allowed[hashed]
        recorded_at = _recorded_at(at)
        if recorded_at is None:
            continue
        result['writes'].append({'source': path, 'session': session, 'harness': harness, 'kind': kind,
                                 'recorded_at': recorded_at,
                                 'before_sha256': before if before in revisions else None, 'after_sha256': after,
                                 'current': 'same' if current == after else 'changed'})
    if source is not None and result['writes']:
        result['source'] = source
    return result


def _regular_bytes(path, limit):
    """The bytes of the regular file at `path`, at most `limit` of them; FileNotFoundError when it is missing.

    Restore journals and backups live in the vault, where a synced or unpacked folder can put a named pipe,
    socket or device under their names. Opening one must not wait (often under the vault-wide writer lock),
    so the entry is opened without blocking or following a final link and checked before anything is read."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError('expected a regular file')
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) |
             getattr(os, 'O_NONBLOCK', 0))
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError('symlink or junction path rejected') from None
        raise
    with os.fdopen(fd, 'rb') as handle:
        info = os.fstat(handle.fileno())  # the entry can be swapped after lstat
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('expected a regular file')
        if info.st_size > limit:
            raise ValueError('file too large')
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('file too large')
    return raw


UNDO_LIMITS = ('Plan only: nothing was changed. The log cannot prove who wrote a note last: a writer whose row is '
               'missing, or the human saving the same bytes, leaves the same rows and hashes. So a `candidate` is '
               'never a verdict: check the note and the backup yourself before you restore anything.')


def _backup(vault, source, sha256, allowed):
    """('found', path) for a readable note-edit backup of `source` whose bytes hash to `sha256` and whose
    frontmatter the audience may see; ('unreadable', None) when a matching backup cannot be verified; else ('none', None)."""
    from beyin_v3 import _rejected_inference, _untrusted
    from beyin_v3_sync import parse
    root = Path(vault).resolve()
    folder = root / '.beyin-note-write' / 'backups'
    # A symlink or a Windows junction resolves elsewhere: the backup folder must be where it is named.
    if not folder.is_dir() or folder.resolve() != folder or any(p.is_symlink() for p in (folder, folder.parent)):
        return 'none', None
    unreadable = False
    for path in sorted(folder.glob('*.json')):
        try:
            if path.is_symlink() or not path.is_file() or path.resolve().parent != folder:
                continue
            data = json.loads(_regular_bytes(path, BACKUP_LIMIT).decode('utf-8'))
        except (OSError, ValueError, UnicodeError):
            continue  # an unrelated unreadable file says nothing about this note
        if not isinstance(data, dict) or data.get('source') != source or data.get('sha256') != sha256:
            continue
        try:
            raw = base64.b64decode(data['bytes_base64'], validate=True)
            metadata, _ = parse(raw.decode('utf-8'))
        except (KeyError, TypeError, ValueError, UnicodeError):
            unreadable = True
            continue
        if hashlib.sha256(raw).hexdigest() != sha256 or not isinstance(metadata, dict):
            unreadable = True
            continue
        if (metadata.get('visibility', 'internal') not in allowed or _untrusted(metadata)
                or _rejected_inference(metadata)):
            continue  # the bytes before were above the audience: never named
        return 'found', path.relative_to(root).as_posix()
    return ('unreadable' if unreadable else 'none'), None


def undo_plan(store, vault, key, client=None, audience='internal'):
    """For each note the session wrote that the audience may see: `candidate` (with its backup), `already_at_target`
    or `skip` with a reason. Ownership is never proven by the log, so a candidate is not a verdict."""
    if audience not in AUDIENCES:
        raise ValueError('invalid audience')
    allowed = {'public': {'public'}, 'internal': {'public', 'internal'}}[audience]
    result = {'session': key, 'client': client, 'applied': False, 'log': 'absent', 'limits': UNDO_LIMITS, 'notes': []}
    with connect_log(store) as log:
        if not _has_log(log):
            return result
        result['log'] = 'present'
        log.execute('BEGIN')  # one snapshot of the log for the selection and every history
        where = 'session=?' + (' AND harness=?' if client else '')
        mine = log.execute('SELECT DISTINCT source, harness, after_sha256 FROM write_log WHERE ' + where,
                           (key, client) if client else (key,)).fetchall()
        everything = _rows(log, 'source IN (SELECT source FROM write_log WHERE ' + where + ')',
                           (key, client) if client else (key,))
    visible = authorized(store, vault, {source for source, _, _ in mine}, audience)
    eligible = {(source, harness) for source, harness, after in mine
                if source in visible and after in visible[source][3]}
    clients = {harness for _, harness in eligible}
    if client is None and len(clients) > 1:
        raise ValueError('this session key has rows from several clients; give --client')
    client = client or next(iter(clients), None)
    result['client'] = client
    histories = {source: [row for row in everything if row[4] == source] for source in sorted(visible)
                 if (source, client) in eligible}
    for hashed, history in histories.items():
        path, _, current, revisions = visible[hashed]
        own = lambda row: row[0] == key and row[1] == client
        note = {'source': path, 'current_sha256': current}
        result['notes'].append(note)
        if not history:
            note.update(action='skip', reason='no retained rows')
            continue
        last = history[-1]
        if not own(last):
            note.update(action='skip', reason='a later row belongs to another writer')
            continue
        if last[3] != 'cli':
            note.update(action='skip', reason='the last write is a homepage refresh' if last[3] == 'refresh'
                        else 'the last write is an editor observation, not a known transition')
            continue
        if current != last[6]:
            note.update(action='skip', reason='the note changed after the session wrote it')
            continue
        writes, target = 1, last[5]
        for index in range(len(history) - 2, -1, -1):
            row = history[index]
            if not own(row) or row[3] != 'cli' or row[6] != target or target not in revisions:
                if any(own(earlier) and earlier[3] == 'cli' and earlier[6] in revisions
                       for earlier in history[:index + 1]):
                    note['chain_break'] = True
                break
            writes += 1
            target = row[5]
        note.update(writes=writes, target_sha256=target, ownership='unverified')
        if target is None:
            note.update(action='skip', reason='the session created this note')
        elif target == current:
            note.update(action='already_at_target')
        elif target not in revisions:
            # Only bytes the audience may see in this note's own retained history are offered.
            note.update(action='skip', reason='the bytes before the session are not a retained revision of this note')
            note.pop('target_sha256')
        else:
            found, backup = _backup(vault, path, target, allowed)
            if found == 'found':
                note.update(action='candidate', backup=backup)
            else:
                note.update(action='skip', reason='a matching backup cannot be verified' if found == 'unreadable'
                            else 'no byte-exact backup of the bytes before the session that the audience may see')
    # Check after all backup lookups. Changed bytes no longer certify visibility.
    for index, note in enumerate(result['notes']):
        if _sha(inside(vault, note['source'])) != note['current_sha256']:
            result['notes'][index] = {'action': 'skip', 'reason': 'a note changed while the plan was made'}
    return result


EVIDENCE_LIMITS = ('Evidence from the write log up to the receipt time, for the session and client that first wrote the '
                   'receipt. `written`: a CLI write of that session; `observed`: only editor or homepage refresh rows; '
                   '`no_row`: the log has no row, which is not proof that nothing changed (pruning, failed log writes, '
                   'clients without rows). It never shows that the work is correct.')


def remember_receipt(store, event, session, cutoff):
    """Keep local evidence separate from the immutable receipt and its rollback-compatible payload."""
    from beyin_v3 import _json
    from beyin_v3_retention import PRUNE_BATCH, window_start
    fingerprint = hashlib.sha256(_json(event).encode('utf-8')).hexdigest()
    if not re.fullmatch(r'[0-9a-f]{24}', session):
        return
    try:
        with connect_log(store, write=True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_write_context '
                       '(fingerprint TEXT PRIMARY KEY, session TEXT NOT NULL, cutoff REAL NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS receipt_write_cutoff ON receipt_write_context(cutoff)')
            db.execute('DELETE FROM receipt_write_context WHERE rowid IN '
                       '(SELECT rowid FROM receipt_write_context WHERE cutoff < ? LIMIT ?)',
                       (window_start(db, 'receipt_write_context', 'cutoff', cutoff), PRUNE_BATCH))
            db.execute('INSERT OR IGNORE INTO receipt_write_context VALUES (?,?,?)', (fingerprint, session, cutoff))
        # Save only the aggregate at submission. Opening context must never rescan
        # the history of every ref, and older readers insert three context columns.
        status = receipt_evidence(store, store.vault_root, event)['status']
        # Missing snapshots already read as unknown. External receipts carry
        # their own declaration, so neither verdict needs local snapshot data.
        if status not in ('verified', 'partial', 'claim_only'):
            return
        with connect_log(store, write=True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS receipt_evidence_snapshot '
                       '(fingerprint TEXT PRIMARY KEY, status TEXT NOT NULL, cutoff REAL NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS snapshot_cutoff ON receipt_evidence_snapshot(cutoff)')
            db.execute('DELETE FROM receipt_evidence_snapshot WHERE rowid IN '
                       '(SELECT rowid FROM receipt_evidence_snapshot WHERE cutoff < ? LIMIT ?)',
                       (window_start(db, 'receipt_evidence_snapshot', 'cutoff', cutoff), PRUNE_BATCH))
            db.execute('INSERT OR IGNORE INTO receipt_evidence_snapshot VALUES (?,?,?)', (fingerprint, status, cutoff))
    except Exception:
        pass  # Evidence is optional: the receipt itself already succeeded.


def forget_receipt_context(store, payloads):
    """Remove paired write-context and evidence-snapshot rows for forgotten receipts.

    Best effort and never creates the log file: forgetting has already committed in the
    index, and callers invoke this only after releasing vault and index write locks.
    """
    from beyin_v3 import _json
    fingerprints = []
    for item in payloads:
        if isinstance(item, dict):
            raw = _json(item)
        elif isinstance(item, str):
            raw = item
        else:
            continue
        fingerprints.append(hashlib.sha256(raw.encode('utf-8')).hexdigest())
    if not fingerprints:
        return 0
    try:
        if not log_path(store.state_dir, store.write_log_generation).exists():
            return 0
        with connect_log(store, write=True) as db:
            db.execute('PRAGMA secure_delete=ON')
            tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            removed = 0
            for table in ('receipt_write_context', 'receipt_evidence_snapshot'):
                if table in tables:
                    removed += db.executemany(
                        f'DELETE FROM {table} WHERE fingerprint=?',
                        [(fp,) for fp in set(fingerprints)],
                    ).rowcount
            return removed
    except Exception:
        return 0


def snapshot_status(store, event):
    """Read the local submission verdict only for the exact, already audience-filtered event."""
    from beyin_v3 import _json
    from beyin_v3_projections import external_work_reason
    if external_work_reason(event):
        return 'external'
    fingerprint = hashlib.sha256(_json(event).encode('utf-8')).hexdigest()
    try:
        with connect_log(store) as db:
            if db is not None:
                row = db.execute('SELECT status FROM receipt_evidence_snapshot JOIN receipt_write_context '
                                 'USING (fingerprint) WHERE fingerprint=?', (fingerprint,)).fetchone()
                if row and row[0] in ('verified', 'partial', 'claim_only'):
                    return row[0]
    except (ValueError, OSError, sqlite3.Error):
        pass
    return 'unknown'


def _stored_form(indexed, vault, ref):
    """The indexed source that `ref` names in another Unicode form, or None.

    macOS opens a typed `ç` for a name Finder stored as c + cedilla. Letter case is not folded, and
    where the two forms are two files the typed one is not this note."""
    form = unicodedata.normalize('NFC', ref)
    for source in () if ref.isascii() else indexed:
        try:
            if unicodedata.normalize('NFC', source) == form and os.path.samefile(Path(vault) / source, Path(vault) / ref):
                return source
        except OSError:
            continue
    return None


def receipt_evidence(store, vault, event, audience='internal'):
    """`verified`, `partial`, `claim_only` or `unknown` for an accepted receipt event, with a state per ref."""
    result = {'status': 'unknown', 'limits': EVIDENCE_LIMITS}
    session, harness, refs = event.get('session'), event.get('harness'), event.get('refs')
    if audience not in AUDIENCES or audience == 'public':
        return dict(result, reason='receipts are internal')
    from beyin_v3 import _receipt_same_summary
    with store._connect() as db:  # two statements: no index lock outlives them
        stored = db.execute('SELECT payload FROM receipts WHERE id=?', (event.get('event_id'),)).fetchone()
        indexed = {source for (source,) in db.execute('SELECT source FROM markdown_sources')}
    try:
        accepted = json.loads(stored[0]) if stored else None
    except ValueError:
        accepted = None
    # One answer for every refusal, so it gives no hint of what is hidden. The receipt file must
    # still say what the engine accepted: a later edit of the file cannot borrow evidence.
    if (not isinstance(accepted, dict)
            or any(accepted.get(field) != event.get(field)
                   for field in ('refs', 'links', 'session', 'harness', 'client', 'created_at'))
            or not isinstance(accepted.get('summary'), str) or not isinstance(event.get('summary'), str)
            or not (_receipt_same_summary(accepted['summary'], event['summary'])
                    or _receipt_same_summary(event['summary'], accepted['summary']))):
        return dict(result, reason='not available')
    from beyin_v3_projections import external_work_reason
    reason = external_work_reason(event)
    if reason:
        return {'status': 'external', 'reason': reason, 'limits': 'Agent-declared outside-vault work.'}
    if not isinstance(session, str) or harness in (None, 'manual') or not isinstance(refs, list) or not refs:
        return dict(result, reason='the receipt names no session or client')
    # Rows are kept under the stored spelling, so an exact name comes first.
    stored_as = {ref: ref if ref in indexed else _stored_form(indexed, vault, ref) for ref in refs}
    keys = {ref: source_key(source) for ref, source in stored_as.items() if source is not None}
    if len(keys) != len(stored_as):
        return dict(result, reason='not available')
    with connect_log(store) as log:
        if not _has_log(log):
            return dict(result, reason='no write log')
        log.execute('BEGIN')  # one snapshot of the log for the context and the rows
        if not log.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_write_context'").fetchone():
            return dict(result, reason='not available')
        fingerprint = hashlib.sha256(stored[0].encode('utf-8')).hexdigest()
        context = log.execute('SELECT session, cutoff FROM receipt_write_context WHERE fingerprint=?',
                              (fingerprint,)).fetchone()
        if context is None:
            return dict(result, reason='not available')
        session, cutoff = context
        rows = {ref: log.execute('SELECT kind, after_sha256 FROM write_log WHERE session=? AND harness IN (?,?) AND source=? '
                                 'AND at<=?', (session, *log_clients(harness), key, cutoff)).fetchall() for ref, key in keys.items()}
    allowed = authorized(store, vault, set(keys.values()), audience)
    if any(key not in allowed for key in keys.values()):
        return dict(result, reason='not available')
    states = {}
    for ref, key in keys.items():
        kinds = {kind for kind, after in rows[ref] if after in allowed[key][3]}  # this note's own revisions only
        states[ref] = 'written' if 'cli' in kinds else 'observed' if kinds else 'no_row'
    values = set(states.values())
    status = ('verified' if values == {'written'} else 'claim_only' if values == {'no_row'} else 'partial')
    return {'status': status, 'refs': states, 'limits': EVIDENCE_LIMITS}


def receipt_evidence_for(sync, vault, source, audience='internal'):
    """Evidence for the receipt at `source` as the engine accepted it; `unknown` when it cannot be read."""
    try:
        return receipt_evidence(sync.store, vault, sync._receipt_event(source), audience)
    except Exception:
        return {'status': 'unknown', 'reason': 'evidence unavailable', 'limits': EVIDENCE_LIMITS}


TOUCHED_LIMITS = ('Notes with write log rows of this session and client so far, in first-row order: CLI writes, homepage '
                  'refresh writes and editor observations. Editor rows still in the hook queue are not counted yet, and '
                  'a note the audience may not see is left out.')


def touched(store, vault, key, client, audience='internal', limit=20):
    """The visible notes this session's client has rows for, at most `limit` plus a count of the rest (#968 item 4)."""
    if not isinstance(key, str) or not key or client in (None, 'manual'):
        return {'status': 'unknown', 'reason': 'no session or client', 'limits': TOUCHED_LIMITS}
    with connect_log(store) as log:
        if not _has_log(log):
            return {'status': 'unknown', 'reason': 'no write log', 'limits': TOUCHED_LIMITS}
        rows = log.execute('SELECT source, kind, after_sha256 FROM write_log WHERE session=? AND harness IN (?,?) '
                           'ORDER BY at, rowid', (key, *log_clients(client))).fetchall()
    allowed = authorized(store, vault, {row[0] for row in rows}, audience)
    kinds = {}
    for source, kind, after in rows:  # first-row order; ties keep the order the rows were written
        if source in allowed and after in allowed[source][3]:  # this note's own revisions only
            kinds.setdefault(source, set()).add(kind)
    notes = [{'source': allowed[source][0], 'kinds': sorted(found)} for source, found in kinds.items()]
    return {'status': 'logged_so_far', 'notes': notes[:limit], 'more': max(0, len(notes) - limit), 'limits': TOUCHED_LIMITS}

def turn_write_count(vault, state, client, event, payload, delivery, editor_keys):
    """Read-and-consume one native turn's union of observed path hashes. Persist no paths or prompt text."""
    import time
    from beyin_v3 import MemoryStore
    from beyin_v3_hook import has_opt_out, prompt_text
    raw = payload.get('session_id')
    if not isinstance(raw, str) or raw in ('', 'unknown') or payload.get('stop_hook_active') is True:
        return 0
    digest = hashlib.sha256(raw.encode()).hexdigest()
    if (Path(state) / 'receipt-reminders' / (digest + '.optout')).exists():
        return 0
    if event == 'UserPromptSubmit' and has_opt_out(prompt_text(payload)):
        return 0
    key = session_key(raw, vault, payload.get('cwd') or vault, state=state, harness=client)
    shell_keys = set()
    if event == 'Stop' and client == 'claude' and payload.get('transcript_path'):
        from beyin_v3_shell_edits import shell_edit
        paths = set()
        shell_edit(payload, vault, state, harness=client, observed_paths=paths)
        shell_keys = {source_key(path) for path in paths}
    now = time.time()
    store = MemoryStore(state, vault, read_only=True, busy_timeout=0.1)
    with connect_log(store, write=True, timeout=0.1) as db:
        db.execute('CREATE TABLE IF NOT EXISTS notice_turn '
                   '(client TEXT, session TEXT, delivery TEXT, opened REAL, done INTEGER, PRIMARY KEY(client,session))')
        db.execute('CREATE TABLE IF NOT EXISTS notice_paths '
                   '(client TEXT, session TEXT, source TEXT, PRIMARY KEY(client,session,source))')
        where = ' WHERE client=? AND session=?'
        identity = (client, key)
        previous = db.execute('SELECT delivery, opened, done FROM notice_turn' + where, identity).fetchone()
        if event == 'UserPromptSubmit':
            # A retry of the same prompt cannot erase a PostToolUse delivered in between.
            if previous and previous[0] == delivery:
                return 0
            db.execute('DELETE FROM notice_paths' + where, identity)
            db.execute('INSERT OR REPLACE INTO notice_turn VALUES (?,?,?,?,0)', (*identity, delivery, now))
            db.execute('DELETE FROM notice_paths WHERE (client,session) IN '
                       '(SELECT client,session FROM notice_turn WHERE opened < ?)', (now - 86400,))
            db.execute('DELETE FROM notice_turn WHERE opened < ?', (now - 86400,))
            return 0
        if not previous:
            if event == 'Stop' and not shell_keys:
                return 0
            db.execute('INSERT INTO notice_turn VALUES (?,?,?,?,0)', (*identity, delivery, now))
        elif previous[2]:
            return 0
        if event == 'PostToolUse':
            db.executemany('INSERT OR IGNORE INTO notice_paths VALUES (?,?,?)',
                           [(*identity, source) for source in editor_keys])
            return 0
        sources = {source for (source,) in db.execute('SELECT source FROM notice_paths' + where, identity)}
        sources.update(shell_keys)
        if previous and _has_log(db):
            sources.update(source for (source,) in db.execute(
                "SELECT DISTINCT source FROM write_log WHERE harness=? AND session=? AND at BETWEEN ? AND ? "
                "AND kind IN ('cli','refresh')", (*identity, previous[1], now)))
        db.execute('UPDATE notice_turn SET done=1' + where, identity)
        db.execute('DELETE FROM notice_paths' + where, identity)
        return len(sources)


def restore_selection(store, plan, audience, note=None):
    """The digest pins the reviewed source hashes, archive choices, audience, session and index.

    It pins the bytes to restore, not the backup file that holds them: any later write of the same bytes,
    such as the compensating write of a rolled back plan, adds another byte-identical backup. Apply picks
    a backup again and verifies its source and hash before it writes."""
    entries = []
    for row in plan['notes']:
        source = row.get('source')
        if not source or note and source != note or row.get('chain_break'):
            continue
        if row['action'] == 'candidate':
            action = 'restore'
        elif (row.get('reason') == 'the session created this note'
              and source.startswith(('notes/', 'knowledge/'))):
            action = 'archive'
        else:
            continue
        entries.append({'source': source, 'action': action, 'before': row['current_sha256'],
                        'target': row.get('target_sha256')})
    return {'entries': entries, 'vault': str(store.vault_root), 'index': store.index_id, 'audience': audience,
            'session': plan['session'], 'client': plan['client'], 'selected_note': note}


def restore_token(selection):
    return hashlib.sha256(json.dumps(selection, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _checked_bytes(path, digest):
    from beyin_v3_notes import _unlinked
    _unlinked(path)
    try:
        raw = _regular_bytes(path, 16 * 1024 * 1024)
    except (FileNotFoundError, ValueError):
        raise ValueError('expected a regular file of at most 16 MiB') from None
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('a reviewed version changed; preserve it and make a fresh plan')
    return raw


def _restore_inputs(engine, row):
    from beyin_v3_notes import _human, _refuse_tracked_view, source_path
    source = row['source']
    path = source_path(engine, source)
    _refuse_tracked_view(engine, source)
    current = _checked_bytes(path, row['before'])
    _human(current.decode())
    if path.stat().st_nlink > 1:
        raise ValueError('cannot safely restore a note with multiple hard links')
    if row['action'] == 'archive':
        return current, None
    backup = inside(engine.root, row['backup']) if row.get('backup') else None
    try:
        raw = _regular_bytes(backup, BACKUP_LIMIT) if backup else None
    except (FileNotFoundError, ValueError):
        raw = None
    if raw is None:
        raise ValueError('backup unavailable')
    data = json.loads(raw)
    target = base64.b64decode(data['bytes_base64'], validate=True)
    if data['source'] != source or hashlib.sha256(target).hexdigest() != row['target']:
        raise ValueError('the selected backup changed')
    _human(target.decode())
    return current, target


def _rewrite(engine, source, current, target):
    from beyin_v3_notes import apply
    return apply(engine, {'source': source, 'expected_sha256': hashlib.sha256(current).hexdigest(),
                          'edits': [{'old': current.decode(), 'new': target.decode()}]})


def _move_without_replace(source, destination, digest):
    """Link first so an existing destination is never overwritten, including during crash recovery."""
    from beyin_v3_notes import _fsync_parent, _unlinked
    _checked_bytes(source, digest)
    _unlinked(destination)
    if not destination.exists():
        if not hasattr(os, 'link'):  # Termux CPython has no os.link; same as a volume without hard links
            raise OSError(errno.ENOSYS, 'hard links are not available on this platform')
        try:
            os.link(source, destination, follow_symlinks=False)
        except OSError:
            if os.name != 'nt':
                raise
            rename_file(source, destination)  # Google Drive's disk has no hard links; Windows refuses a taken name
            _checked_bytes(destination, digest)
            return
        _fsync_parent(destination)
    if not source.samefile(destination):
        raise ValueError('archive destination occupied; existing files preserved')
    _checked_bytes(source, digest)
    remove_file(source, recheck=lambda: _checked_bytes(source, digest))
    _fsync_parent(source)


def _undo_paths(engine, folder, row):
    from beyin_v3_notes import source_path, _unlinked
    path = source_path(engine, row['source'])
    stem = hashlib.sha256(row['source'].encode()).hexdigest()
    before, archive = folder / (stem + '.before'), folder / (stem + '.md')
    for item in (folder.parent, folder, before, archive):
        _unlinked(item)
    return path, before, archive


def _rollback_restore(engine, folder, saved):
    """Compensate only from known postimages. A foreign edit stops recovery with the backup intact.

    The pending journal then names only the notes still to compensate: a retry must not revert a note
    that this rollback already restored and a newer reviewed plan has changed since."""
    from beyin_v3_notes import NoteConflict
    from beyin_v3_sync import atomic
    remaining = saved.get('remaining')
    failures, kept = [], []
    for row in reversed(saved['selection']['entries']):
        if remaining is not None and row['source'] not in remaining:
            continue
        try:
            path, original, archive = _undo_paths(engine, folder, row)
            if row['action'] == 'archive':
                if archive.exists():
                    if path.exists() and path.samefile(archive):
                        _checked_bytes(path, row['before'])
                        remove_file(archive)
                    else:
                        _move_without_replace(archive, path, row['before'])
                else:
                    _checked_bytes(path, row['before'])
            elif not path.is_file() or _sha(path) != row['before']:
                current = _checked_bytes(path, row['target'])
                _rewrite(engine, row['source'], current, _checked_bytes(original, row['before']))
        except (OSError, RuntimeError, ValueError, NoteConflict) as exc:  # NotePartialWrite included
            failures.append(exc)
            kept.append(row['source'])
    if failures:
        atomic(folder / 'transaction.json', json.dumps(dict(saved, remaining=sorted(kept))))
    engine.sync()
    if failures:
        raise ValueError('rollback preserved a changed source; backups and pending journal remain in '
                         + str(folder)) from failures[0]


def _owned(selection, store):
    """Whether this index may rerun a saved selection: apply_restore accepts no other, so no other may block."""
    import beyin_v3
    same = getattr(beyin_v3, 'same_vault_spelling', None)
    vault, root = selection['vault'], str(store.vault_root)
    return selection['index'] == store.index_id and (vault == root or bool(same and same(vault, root)))


def restore_journals(vault, sources, own=None, store=None):
    """(blocking, foreign): other interrupted restores that would still compensate one of these notes.

    Their retry rewrites notes back to session bytes, so a newer plan over the same notes must wait for
    one this index can rerun. A journal of another index or vault (another device that syncs hidden
    folders, an earlier state directory) can never be rerun here; it is reported as foreign and does not
    block. Without a store every journal counts as this index's own. Each item is (plan_id, selection);
    an unreadable journal, or one that is not a regular file, is not read further, has no selection and
    counts as blocking every note."""
    from beyin_v3_notes import LOCAL_DIRECTORY, _unlinked
    if not sources:
        return [], []
    root = Path(vault).resolve() / LOCAL_DIRECTORY / 'session-undo'
    try:
        _unlinked(root)
        journals = sorted(root.glob('*/transaction.json')) if root.is_dir() else []
    except (OSError, ValueError):
        return [('session-undo', None)], []
    blocking, foreign = [], []
    for journal in journals:
        if journal.parent.name == own:
            continue
        try:
            _unlinked(journal.parent)
            _unlinked(journal)
            saved = json.loads(_regular_bytes(journal, JOURNAL_LIMIT))
            if saved['status'] != 'pending':
                continue
            selection = saved['selection']
            touched = saved.get('remaining')
            if touched is None:
                touched = [row['source'] for row in selection['entries']]
            if not set(touched) & set(sources):
                continue
            ours = store is None or _owned(selection, store)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            blocking.append((journal.parent.name, None))
            continue
        (blocking if ours else foreign).append((journal.parent.name, selection))
    return blocking, foreign


def pending_restores(vault, sources, own=None, store=None):
    """Plan ids of other interrupted restores that block a plan over these notes (see restore_journals)."""
    return [name for name, _ in restore_journals(vault, sources, own=own, store=store)[0]]


def _rerun_hint(name, selection):
    """How to rerun a pending plan: its own session, client, audience and note, not the current ones."""
    try:
        session, client = selection['session'], selection['client']
        audience, note = selection['audience'], selection['selected_note']
        if not re.fullmatch(r'[0-9a-f]{24}', session) or audience not in AUDIENCES:
            return name
        options = ['--session-key', session]
        if isinstance(client, str) and re.fullmatch(r'[a-z]{1,32}', client):
            options += ['--client', client]
        if audience != 'internal':
            options += ['--audience', audience]
        if note is not None:
            options += ['--note', check_source(note)]
    except (KeyError, TypeError, ValueError):
        return name
    return name + ' (' + ' '.join(options) + ')'


def apply_restore(engine, key, client, audience, note, token):
    from beyin_v3_notes import _fsync_parent, _unlinked, locked
    from beyin_v3_sync import atomic
    if not isinstance(token, str) or not _SHA256.fullmatch(token):
        raise ValueError('--apply requires the plan_id from a reviewed plan')
    with locked(engine) as local:
        root = local / 'session-undo'
        folder = root / token
        journal = folder / 'transaction.json'
        for path in (root, folder, journal):
            _unlinked(path)
        if journal.exists():
            saved = json.loads(_regular_bytes(journal, JOURNAL_LIMIT))
            selected = saved['selection']
            if (restore_token(selected) != token or not _owned(selected, engine.store) or selected['session'] != key
                    or selected['audience'] != audience or selected['selected_note'] != note
                    or client is not None and selected['client'] != client):
                raise ValueError('the saved transaction does not match this request')
            if saved['status'] == 'committed':
                return {'applied': True, 'status': 'already_applied', 'plan_id': token}
            if saved['status'] == 'pending':
                _rollback_restore(engine, folder, saved)
                atomic(journal, json.dumps(dict(saved, status='rolled_back')))
                return {'applied': False, 'status': 'rolled_back', 'plan_id': token}
            if saved['status'] != 'rolled_back':
                raise ValueError('unrecognized restore journal')

        plan = undo_plan(engine.store, engine.root, key, client=client, audience=audience)
        selected = restore_selection(engine.store, plan, audience, note)
        entries = selected['entries']
        if restore_token(selected) != token or not entries:
            raise ValueError('reviewed plan expired or contains no applicable notes')
        if len(entries) > 100:
            raise ValueError('select one note for a session with over 100 candidates')
        blocking, _ = restore_journals(engine.root, {row['source'] for row in entries}, own=token,
                                       store=engine.store)
        if blocking:
            raise ValueError('an interrupted plan still covers these notes; first rerun --apply with plan_id '
                             + ', '.join(_rerun_hint(name, selection) for name, selection in blocking))
        backups = {row['source']: row.get('backup') for row in plan['notes'] if row.get('action') == 'candidate'}
        root.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        payloads = []
        total = 0
        for row in entries:
            path, original, archive = _undo_paths(engine, folder, row)
            current, target = _restore_inputs(engine, dict(row, backup=backups.get(row['source'])))
            total += len(current) + len(target or b'')
            if total > 64 * 1024 * 1024:
                raise ValueError('select individual notes for a plan larger than 64 MiB')
            if archive.exists():
                raise ValueError('archive already occupied')
            atomic(original, current.decode())
            _checked_bytes(original, row['before'])
            payloads.append((current, target))
        saved = {'selection': selected, 'status': 'pending'}
        atomic(journal, json.dumps(saved))
        _fsync_parent(journal)
        try:
            for row, (current, target) in zip(entries, payloads):
                path, _, archive = _undo_paths(engine, folder, row)
                if target is None:
                    _move_without_replace(path, archive, row['before'])
                else:
                    _rewrite(engine, row['source'], current, target)
            report = engine.sync()
            for row in entries:
                path, _, archive = _undo_paths(engine, folder, row)
                if row['action'] == 'restore':
                    _checked_bytes(path, row['target'])
                else:
                    _checked_bytes(archive, row['before'])
                    if path.exists():
                        raise ValueError('a new file appeared at the archived path')
                if engine._source_issues(report, row['source']):
                    raise ValueError('restore could not be verified in the index')
            atomic(journal, json.dumps(dict(saved, status='committed')))
        except Exception:
            _rollback_restore(engine, folder, saved)
            atomic(journal, json.dumps(dict(saved, status='rolled_back')))
            raise
        return {'applied': True, 'status': 'committed', 'plan_id': token,
                'restored': [r['source'] for r in entries if r['action'] == 'restore'],
                'archived': [{'source': r['source'], 'archive': _undo_paths(engine, folder, r)[2].relative_to(engine.root).as_posix()}
                             for r in entries if r['action'] == 'archive']}
