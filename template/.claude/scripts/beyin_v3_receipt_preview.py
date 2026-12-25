"""Identity-only local receipt footprint for #948 (reported by EmreTekir)."""
from contextlib import closing
import hashlib
import json
import os
import re
import sqlite3
import stat
import unicodedata

from beyin_v3_projections import receipt_day


class PreviewError(ValueError):
    """Only fixed, content-free diagnostics may reach either CLI stream."""


def _digest(event_id):
    return hashlib.sha256(event_id.encode('utf-8')).hexdigest()


def _stat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _file(info):
    return stat.S_ISREG(info.st_mode) and not getattr(info, 'st_reparse_tag', 0)


def _bound_here(row, vault):
    # The runtime's same_vault_spelling rule: the recorded text, or this same folder under
    # another letter case or Unicode form on a volume that does not tell them apart.
    if row is None or not isinstance(row[0], str) or '\0' in row[0]:
        return False
    if row[0] == str(vault):
        return True
    def key(text):
        return unicodedata.normalize('NFD', unicodedata.normalize('NFD', text).casefold())
    try:
        return key(row[0]) == key(str(vault)) and os.path.samefile(row[0], vault)
    except (OSError, ValueError):
        return False


def _database_signature(path):
    # Immutable reads never create SQLite sidecars. They cannot see a pending WAL
    # or recover a rollback journal, so only inspect a quiescent standalone file.
    if any(_stat(path.with_name(path.name + suffix)) is not None for suffix in ('-wal', '-shm', '-journal')):
        raise PreviewError('Local index has SQLite sidecars; retry with a quiescent index')
    info = _stat(path)
    if info is None:
        return None
    if not _file(info) or info.st_nlink != 1:
        raise PreviewError('Local index must be a regular unaliased database file')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _indexed(vault, state, event_id, digest):
    path = state / 'memory.sqlite3'
    signature = _database_signature(path)
    if signature is None:
        return None, None
    from beyin_v3_file_uri import file_uri
    with closing(sqlite3.connect(file_uri(path) + '?mode=ro&immutable=1', uri=True)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        # Require the V3 primary keys before interpreting a missing row as zero.
        for table, key, value in (('metadata', 'key', 'value'), ('receipts', 'id', 'payload')):
            kind = db.execute('SELECT type FROM sqlite_master WHERE name=?', (table,)).fetchone()
            columns = {row[1]: (row[2].upper(), row[5]) for row in db.execute(f'PRAGMA table_info({table})')}
            if kind != ('table',) or columns != {key: ('TEXT', 1), value: ('TEXT', 0)}:
                raise PreviewError('Unsupported local receipt index schema')
        if not _bound_here(db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone(), vault):
            raise PreviewError('Cannot verify local index binding to this vault')
        if event_id is None:
            # Old indexes store exact IDs, without an indexed filename hash.
            event_id = next((ident for ident, in db.execute('SELECT id FROM receipts')
                             if _digest(ident) == digest), None)
        row = db.execute('SELECT payload FROM receipts WHERE id=? COLLATE BINARY', (event_id,)).fetchone()
        day = None
        if row is not None:
            try:
                event = json.loads(row[0])
            except (TypeError, ValueError):
                raise PreviewError('Unsupported indexed receipt format') from None
            if (not isinstance(event, dict) or event.get('event_id') != event_id or
                    not isinstance(event.get('summary'), str) or not isinstance(event.get('refs'), list) or
                    not event['refs'] or not all(isinstance(ref, str) for ref in event['refs'])):
                raise PreviewError('Unsupported indexed receipt format')
            if 'created_at' in event:
                day = receipt_day(event['created_at'])
                if day is None:
                    raise PreviewError('Unknown indexed receipt date format')
    if _database_signature(path) != signature:
        raise PreviewError('Local index changed during preview; retry')
    return int(row is not None), day


def preview(vault, state, event_id, digest):
    if event_id is not None:
        if not event_id.strip():
            raise PreviewError('A nonempty exact event ID is required')
        digest = _digest(event_id)
    elif not re.fullmatch('[0-9a-fA-F]{64}', digest or ''):
        raise PreviewError('Receipt hash must be a 64-digit SHA-256 filename stem')
    digest = digest.lower()
    folder = vault / 'receipts'
    parent = _stat(folder)
    if parent and (not stat.S_ISDIR(parent.st_mode) or getattr(parent, 'st_reparse_tag', 0)):
        raise PreviewError('Cannot inspect redirected or non-directory receipts path')
    source = 'receipts/' + digest + '.md'
    info = _stat(vault / source)
    if info and not _file(info):
        raise PreviewError('Cannot inspect redirected or nonregular receipt path')
    count, day = _indexed(vault, state, event_id, digest)
    candidates = []
    if day:
        candidates = [f'daily/v3/{day}.md', f'daily/{day}.md', 'knowledge/v3/outcomes.md']
    return {
        'source_path': source,
        'source_file_count': int(info is not None),
        'source_has_additional_hardlinks': bool(info and info.st_nlink > 1),
        'indexed_rows': count,
        'candidate_views_from_index': candidates,
        'uninspected': ['source_contents', 'view_contents', 'aliases_and_sync_copies', 'note_history',
                        'conflict_archives', 'backups', 'git_history', 'other_devices'],
    }
