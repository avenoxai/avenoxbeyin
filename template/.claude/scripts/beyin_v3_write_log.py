"""Read the session write log (#771 item 4): which sources a session wrote, which sessions wrote a source.

`write_log` rows are written by the CLI writers (kind `cli`, `refresh`) and the editor hook
worker (kind `editor`). A row holds hashes only. This reader names a source only when
`history` shows every retained revision of its record to the audience (current source,
visibility, trust, receipt-view quarantine, homepage policy), the source is not sensitive and
not a rejected inference, and the file is a regular file inside the vault. A row it cannot
authorize is left out whole, so a hidden source looks like an unknown one. It never writes.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

AUDIENCES = ('public', 'internal', 'private')
LIMITS = ('Retained observations only: rows go after about 30 days, a failed or crashed log write leaves no row, '
          'and writes from plain shells, other clients and the human have none. `recorded_at` is when a CLI row was '
          'published after its write, or when the hook queued an editor row; it does not prove order. Editor rows '
          'hash the file after the tool ran and may hold the bytes of another writer. `current` compares bytes only. '
          'A note changed since the last sync, or with a revision the audience may not see, is left out until it qualifies.')
_SHA256 = re.compile(r'[0-9a-f]{64}')


def source_key(source):
    return hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]


def session_key(raw, vault=None, cwd=None):
    """The key a CLI write and the hook queue give a client session ID (with the bridge cwd namespace outside the vault)."""
    if vault is not None:
        cwd = Path(cwd or Path.cwd()).resolve()
        if not cwd.is_relative_to(Path(vault).resolve()):
            raw = json.dumps([str(cwd), raw])
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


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


def authorized(store, db, vault, keys, audience):
    """{source key: (path, record, current sha256, revisions)} for the keys whose source the audience may see.

    `revisions` holds the byte hashes of the note's own retained revisions. A row is about this
    note only when its written bytes are one of them: a path that another note used before, or
    bytes the index never held for this note, are not this note's history.
    """
    from beyin_v3 import _rejected_inference, sensitive_source
    index = {source_key(source): (source, rid) for source, rid in db.execute('SELECT source, id FROM markdown_sources')}
    found = {}
    for key in keys:
        if key not in index:
            continue
        source, rid = index[key]
        if sensitive_source(source):
            continue
        retained = db.execute('SELECT COUNT(*) FROM events WHERE record_id=?', (rid,)).fetchone()[0]
        visible = store.history(rid, audience)
        if not visible or len(visible) != retained:
            continue  # a retained revision the audience may not see, or no verified current source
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
    result = {'session': key, 'client': client, 'source': source, 'log': 'absent', 'limits': LIMITS, 'writes': []}
    with store._connect() as db:
        db.execute('BEGIN')  # one snapshot for the table check, the rows and the index
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='write_log'").fetchone():
            return result
        result['log'] = 'present'
        if key:
            found = _rows(db, 'session=?' + (' AND harness=?' if client else ''), (key, client) if client else (key,))
        else:
            found = _rows(db, 'source=?', (source_key(source),))
        allowed = authorized(store, db, vault, {row[4] for row in found}, audience)
    for session, harness, at, kind, hashed, before, after in found:
        if hashed not in allowed or after not in allowed[hashed][3]:
            continue  # not authorized, or not a revision of this note: left out whole
        path, _, current, _ = allowed[hashed]
        result['writes'].append({'source': path, 'session': session, 'harness': harness, 'kind': kind,
                                 'recorded_at': datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='seconds'),
                                 'before_sha256': before, 'after_sha256': after,
                                 'current': 'same' if current == after else 'changed'})
    return result
