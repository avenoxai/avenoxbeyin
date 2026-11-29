"""Read the session write log (#771 item 4): which sources a session wrote, which sessions wrote a source.

`write_log` rows are written by the CLI writers (kind `cli`, `refresh`) and the editor hook
worker (kind `editor`). A row holds hashes only. This reader names a source only when its
indexed record is current on disk and visible to the audience, as `history` does; a row it
cannot authorize is left out whole, so a hidden source looks like an unknown one. It never writes.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

AUDIENCES = {'public': {'public'}, 'internal': {'public', 'internal'}, 'private': {'public', 'internal', 'private'}}
LIMITS = ('Retained observations only: rows go after about 30 days, a failed or crashed log write leaves no row, '
          'and writes from plain shells, other clients and the human have none. `logged_at` is when the row was '
          'stored, not proof of order. Editor rows hash the file after the tool ran and may hold the bytes of '
          'another writer. `current` compares bytes only. A note changed since the last sync is left out until sync runs.')


def source_key(source):
    return hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]


def session_key(raw, vault=None, cwd=None):
    """The key a CLI write and the hook queue give a client session ID (with the bridge cwd namespace outside the vault)."""
    if vault is not None:
        cwd = Path(cwd or Path.cwd()).resolve()
        if not cwd.is_relative_to(Path(vault).resolve()):
            raw = json.dumps([str(cwd), raw])
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _sha(path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else None
    except OSError:
        return None


def _visible(record, allowed):
    return (record.get('visibility') in allowed and record.get('trust') != 'untrusted' and record.get('trusted') is not False
            and record.get('status') != 'untrusted' and record.get('kind') != 'untrusted')


def _paths(db, vault, audience):
    """{source key: (path, current sha256)} for indexed sources the audience may see and whose record is current."""
    allowed, paths = AUDIENCES[audience], {}
    for source, payload in db.execute('SELECT m.source, r.payload FROM markdown_sources m JOIN records r ON r.id=m.id'):
        try:
            record = json.loads(payload)
        except ValueError:
            continue
        current = _sha(Path(vault) / source)
        if _visible(record, allowed) and current == record.get('source_sha256'):
            paths[source_key(source)] = (source, current)
    return paths


def report(store, vault, key=None, source=None, audience='internal'):
    """Rows of one session (`key`) or one source path that the audience may see, with each source's current bytes."""
    if audience not in AUDIENCES or bool(key) == bool(source):
        raise ValueError('give one of a session or a source, and a valid audience')
    if source is not None and (Path(source).is_absolute() or '..' in Path(source).parts or '\\' in source):
        raise ValueError('source must be a vault-relative path with forward slashes')
    result = {'session': key, 'source': source, 'limits': LIMITS, 'writes': []}
    with store._connect() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='write_log'").fetchone():
            return result
        paths = _paths(db, vault, audience)
        where, values = ('session=?', (key,)) if key else ('source=?', (source_key(source),))
        found = db.execute('SELECT session, harness, at, kind, source, before_sha256, after_sha256 FROM write_log '
                           'WHERE ' + where + ' ORDER BY at, rowid', values).fetchall()
    for session, harness, at, kind, hashed, before, after in found:
        if hashed not in paths:
            continue  # not authorized: left out whole
        path, current = paths[hashed]
        result['writes'].append({'source': path, 'session': session, 'harness': harness, 'kind': kind,
                                 'logged_at': datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='seconds'),
                                 'before_sha256': before, 'after_sha256': after,
                                 'current': 'same' if current == after else 'changed'})
    return result
