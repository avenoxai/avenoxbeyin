"""Deterministic receipt indexes; never rewrite existing human daily/knowledge."""
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import tempfile
import unicodedata
import math

from beyin_v3 import (RECEIPT_CLIENTS, REJECTED_AT, RETIRED_STATUSES, _receipt_lf, _rejected_inference,
                      _status_word, _untrusted, effective_visibility, inside_nested_checkout)
try:
    from beyin_v3 import load_json
except ImportError:  # a 3.25.0 beyin_v3.py beside this file (interrupted update, rollback)
    def load_json(text, **kwargs):
        try:
            return json.loads(text, **kwargs)
        except RecursionError:
            raise json.JSONDecodeError('JSON nested too deeply', '', 0) from None
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

try:
    from beyin_v3_files import remove_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)


# metadata row: the folded directory names the last sync kept out of the index, as a JSON list.
EXCLUDED_DIRS_ROW = 'index_excluded_dirs'
# metadata row: the folded top-level directory names the last sync kept out of the index.
EXCLUDED_ROOT_DIRS_ROW = 'index_root_excluded_dirs'
# metadata row: the sources the last sync could not read or parse, as a JSON list.
UNREADABLE_SOURCES_ROW = 'index_unreadable_sources'
# metadata row: bounded summary of degraded sync warnings (with reasons) from the last sync (#964).
LAST_SYNC_WARNINGS_ROW = 'last_sync_warnings'
RECEIPT_VIEW_SOURCES_ROW = 'receipt_view_sources'
_PRIVACY_UNAVAILABLE = 'receipt_privacy_unavailable'
_UNREADABLE_PRIVATE_REFS = 'receipt_private_markers_unreadable'
# Shown in place of a summary whose receipt refers to a private or untrusted source: removing the
# ref alone does not anonymize the summary, which usually describes that source.
WITHHELD_SUMMARY = '[summary withheld: the receipt refers to a private or untrusted source]'
OUTCOMES_LIMIT = 50
RECEIPT_VIEW_RECEIPT_SUFFIX = '.md.view-provenance.json'


def _record_excluded_dirs(engine, db):
    """Store what this sync's scan excluded, inside the sync's own transaction.

    The receipt readers below have the database, not the state directory, and a hook reads it
    without syncing first. They must know which paths lost their record to the user's list,
    and index.json cannot tell them: it may have changed since the index was built. This row
    is committed together with the record deletions (or re-indexing) the list caused, so it
    always describes the records the same reader sees. A release without the row ignores it.
    """
    _record_names(db, EXCLUDED_DIRS_ROW, getattr(engine, 'excluded_dir_keys', None))
    _record_names(db, EXCLUDED_ROOT_DIRS_ROW, getattr(engine, 'excluded_root_dir_keys', None))


def _record_unreadable_sources(engine, db):
    """Store the sources this sync's scan could not read or parse, in the same transaction.

    Such a source has no record, so its last known visibility is gone with it: a private note
    whose frontmatter breaks loses its record on the next sync. The receipt readers withhold
    these paths like private ones until a sync indexes them again.
    """
    _record_names(db, UNREADABLE_SOURCES_ROW, getattr(engine, 'unreadable_sources', None))


def _names_value(names):
    """The metadata value that stores these names; None for no row."""
    return json.dumps(sorted(names), ensure_ascii=False) if names else None


def _record_names(db, key, names):
    if names is None:
        return  # no scan ran on this engine; the stored row still describes the index
    stored = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
    value = _names_value(names)
    if value is None:
        if stored:
            db.execute('DELETE FROM metadata WHERE key=?', (key,))
    elif not stored or stored[0] != value:
        db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (key, value))


def _stored_names(db, key):
    try:
        stored = db.execute('SELECT value FROM metadata WHERE key=?', (key,)).fetchone()
        value = json.loads(stored[0]) if stored else []
    except (sqlite3.OperationalError, ValueError):  # a bare receipts-only database has no metadata
        return frozenset()
    return frozenset(name for name in value if isinstance(name, str)) if isinstance(value, list) else frozenset()


def _excluded_dir_keys(db):
    return _stored_names(db, EXCLUDED_DIRS_ROW)


def _excluded_root_dir_keys(db):
    return _stored_names(db, EXCLUDED_ROOT_DIRS_ROW)


def _hidden_ref_sources(db, refs, vault=None, *, unresolved=None, may_be_missing=(), private=None, indexed_hashes=None):
    """Sources that default internal context never shows: indexed records behind the _eligible
    visibility/trust gate, every path under a directory the last sync kept out of the index, and
    every source the last sync could not read or parse.

    A path under an excluded directory has no record, so nothing says whether it is private.
    Excluding a directory must not turn a withheld ref into a shown one, so such a path is
    withheld like a private one, whatever the file says. An unreadable source is the same:
    breaking a private note's metadata must not open the receipts that describe it.

    With a vault, a ref that is neither a regular file inside it nor an indexed source is
    withheld too: renaming, moving or deleting a private note leaves its receipts pointing at
    a path with no record, and that must not open them either. A file reached only through a
    symlink or junction counts as unresolved: sync never indexes through one, so a folder moved
    with a link left at its old name has no record either. Refs in may_be_missing are exempt
    from this rule only (an external-work receipt's self-reference); a set passed as unresolved
    receives the refs withheld for this reason alone.
    """
    refs = sorted(set(refs))
    from beyin_v3_hygiene import sensitive_source
    from beyin_v3_index import dir_key

    def ref_key(ref):
        # Same fold as excluded directory names: NFC, Turkish i, not str.casefold() alone.
        return '/'.join(dir_key(part) for part in ref.replace('\\', '/').split('/'))

    hidden = {ref for ref in refs if sensitive_source(ref)}
    if vault is not None:
        root = Path(vault).resolve()
        for ref in refs:
            try:
                target = (root / ref).resolve()
                if not target.is_relative_to(root) or inside_nested_checkout(root, target):
                    hidden.add(ref)
            except (OSError, RuntimeError, ValueError):
                hidden.add(ref)
    # View provenance survives removal of its indexed privacy/trust metadata.
    # All claimed paths and proven aliases are withheld, including in fresh state.
    try:
        row = db.execute('SELECT value FROM metadata WHERE key=?', (RECEIPT_VIEW_SOURCES_ROW,)).fetchone()
        claimed = {ref_key(source) for source in (json.loads(row[0]) if row else [])}
        hidden.update(ref for ref in refs if ref_key(ref) in claimed)
    except sqlite3.OperationalError:  # receipts-only reader
        pass
    # Folded like the record lookup below: another spelling of an unreadable source is withheld too.
    unreadable = {ref_key(name) for name in _stored_names(db, UNREADABLE_SOURCES_ROW)}
    hidden.update(ref for ref in refs if ref_key(ref) in unreadable)
    excluded = _excluded_dir_keys(db)
    root_excluded = _excluded_root_dir_keys(db)
    if excluded or root_excluded:
        from beyin_v3_index import path_excluded
        hidden.update(ref for ref in refs if path_excluded(ref, excluded, root_excluded))
    indexed = set()
    for start in range(0, len(refs), 500):
        chunk = refs[start:start + 500]
        try:
            rows = db.execute('SELECT m.source, r.payload FROM markdown_sources m JOIN records r ON r.id = m.id WHERE m.source IN (' +
                              ','.join('?' * len(chunk)) + ')', chunk).fetchall()
        except sqlite3.OperationalError:  # a bare receipts-only database has no source index
            break
        # Old receipts may spell the same file differently. Keep exact matches on the
        # existing SQL path; only unresolved refs need the Unicode casefold lookup.
        aliases = defaultdict(set)
        for ref in set(chunk) - {source for source, _ in rows} - hidden:
            aliases[ref_key(ref)].add(ref)
        if aliases:
            # Folded in Python, not with a registered SQL function: SQLite refuses to create
            # one while a caller still has a statement open on this connection.
            matched = [source for (source,) in db.execute('SELECT source FROM markdown_sources')
                       if ref_key(source) in aliases]
            for begin in range(0, len(matched), 500):
                part = matched[begin:begin + 500]
                folded = db.execute('SELECT m.source, r.payload FROM markdown_sources m JOIN records r ON r.id = m.id '
                                    'WHERE m.source IN (' + ','.join('?' * len(part)) + ')', part).fetchall()
                rows.extend((ref, payload) for source, payload in folded for ref in aliases[ref_key(source)])
        for source, payload in rows:
            indexed.add(source)
            record = json.loads(payload)
            if effective_visibility(record) not in ('public', 'internal') or _untrusted(record):
                hidden.add(source)
                if private is not None:
                    proof = _publication_identity(record)
                    # Several private records matching one folded alias are not an identity.
                    private[source] = proof if private.get(source, proof) == proof else '-'
            elif indexed_hashes is not None:
                indexed_hashes[source] = record.get('source_sha256')
    if vault is not None:
        # Only refs the checks above let through; those already resolved inside the vault.
        gone = {ref for ref in refs if ref not in hidden and ref not in indexed and ref not in may_be_missing
                and not _plain_vault_file(root, ref)}
        hidden.update(gone)
        if unresolved is not None:
            unresolved.update(gone)
    return hidden

def _plain_vault_file(root, relative):
    """A regular file under the resolved vault root with no symlink or junction on the way: the
    only kind of path sync indexes. Lexical, one lstat per component, no resolve()."""
    from beyin_v3 import _path_redirected
    parts = Path(relative).parts
    if not parts or Path(relative).anchor or '..' in parts:
        return False
    path = root
    try:
        for part in parts:
            path = path / part
            if _path_redirected(path):
                return False
        return path.is_file()
    except (OSError, ValueError):
        return False


def _vault_file(vault, relative):
    try:
        root = Path(vault).resolve()
        target = (root / relative).resolve()
        return target.is_relative_to(root) and target.is_file()
    except (OSError, ValueError, TypeError):
        return False


def _withheld_view_receipts(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_view_receipts'").fetchone():
        return {row[0] for row in db.execute('SELECT id FROM receipt_view_receipts')}
    return set()


def _publication_identity(record):
    """Only an explicit id and the same trusted note can prove deliberate publication.

    A default Markdown id is derived from the path itself, so a replacement has the
    same one. Never treat that as proof, even if both documents have an empty body.
    """
    ident = record.get('id')
    if (not isinstance(ident, str) or not ident or re.fullmatch(r'md-[0-9a-f]{24}', ident) or _untrusted(record)
            or effective_visibility(record) not in ('private', 'public')):
        return '-'
    stable = {k: v for k, v in record.items() if k not in ('visibility', 'revision', 'source_sha256')}
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def _past_private_refs(db, refs, *, bounded=False):
    """Only retired snapshots can identify a private source already moved by an older engine."""
    from beyin_v3_index import dir_key
    aliases, private = defaultdict(set), {}
    for ref in refs:
        aliases[dir_key(ref.replace('\\', '/'))].add(ref)
    if not aliases:
        return {}
    # Moves with an explicit id are updates, not deletes. A path-derived id
    # alone cannot find either the old name of such a note or its last record.
    where = (" FROM events e WHERE e.event_type='delete' OR EXISTS "
             "(SELECT 1 FROM events n WHERE n.record_id=e.record_id AND n.sequence>e.sequence)")
    if bounded:
        # The first opening can precede migration. Never let it decode unbounded
        # history. In doubt withhold this batch until sync verifies the identities.
        size = 'length(CAST(record AS BLOB))'
        query = f'SELECT CASE WHEN {size}<=262144 THEN record END' + where + ' LIMIT 65'
    else:
        query = 'SELECT record' + where
    remaining = 512 * 1024
    for count, (payload,) in enumerate(db.execute(query)):
        if bounded:
            if count >= 64 or payload is None:
                return dict.fromkeys(refs, '-')
            remaining -= len(payload.encode())
            if remaining < 0:
                return dict.fromkeys(refs, '-')
        try:
            row = load_json(payload)
        except (ValueError, TypeError):
            continue
        if not isinstance(row, dict) or not isinstance(row.get('source'), str):
            continue
        matches = aliases.get(dir_key(row['source'].replace('\\', '/')))
        if matches and (effective_visibility(row) not in ('public', 'internal') or _untrusted(row)):
            proof = _publication_identity(row)
            for ref in matches:
                private[ref] = proof if private.get(ref, proof) == proof else '-'
    return private


def unindexed_receipt_note(ref):
    """A Markdown note outside the index cannot prove publication by path alone."""
    if not ref.casefold().endswith('.md'):
        return False
    from beyin_v3_source_paths import scan_skips_dir, scan_skips_file, stamped_copy
    from beyin_v3_hygiene import sensitive_excluded
    parts = Path(ref).parts
    return (scan_skips_file(parts[-1]) or stamped_copy(parts[-1]) or
            any(scan_skips_dir(part, sensitive_excluded) for part in parts[:-1]))


def _index_private_refs(db, events, origins, *, upgrade=False, imported=(), markers=()):
    """Bind a private ref to its receipt, never to all future owners of the path."""
    refs = {ref for event in events for ref in _event_refs(event)}
    private = _past_private_refs(db, refs) if upgrade else {}
    _hidden_ref_sources(db, refs, private=private)
    if upgrade:
        # A legacy submission under a pruned directory has no note row or
        # history. Its last committed exclusion is still evidence to retain.
        from beyin_v3_index import dir_key, path_excluded
        excluded = _excluded_dir_keys(db)
        root_excluded = _excluded_root_dir_keys(db)
        unreadable = {dir_key(path) for path in _stored_names(db, UNREADABLE_SOURCES_ROW)}
        for ref in refs:
            if dir_key(ref) in unreadable or path_excluded(ref, excluded, root_excluded):
                private.setdefault(ref, '-')
    # Imported legacy receipts may have bypassed the local submission guard.
    if upgrade or imported:
        for event in events:
            if not external_work_reason(event):
                private.update((ref, '-') for ref in _event_refs(event) if unindexed_receipt_note(ref))
    if not private:
        return
    rows = []
    for event in events:
        if external_work_reason(event):
            continue
        digest = hashlib.sha256(event['event_id'].encode()).hexdigest()
        # A different private owner must not be able to publish an earlier
        # public receipt. Only the original observed id and contents can.
        original = json.loads(origins[digest]) if origins.get(digest) not in (None, '{}') else {}
        for index, ref in enumerate(_event_refs(event)):
            # On a new machine the original marker outranks the current
            # occupant of the path. Never replace an existing local proof.
            if ref in private and not (digest in imported and (digest, index) in markers):
                rows.append((digest, index, original.get(str(index), private[ref])))
    db.executemany('INSERT OR IGNORE INTO receipt_private_refs VALUES (?,?,?)', rows)


def _origin_table(db):
    db.execute('CREATE TABLE IF NOT EXISTS receipt_ref_origins(digest TEXT PRIMARY KEY, proofs TEXT NOT NULL)')


def prepare_receipt_privacy(db):
    # Run before sync replaces the previous source index. Re-upgrades may have
    # new receipts even if a prior upgrade already created the protection table.
    first = not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_private_refs'").fetchone()
    if first:
        db.execute('CREATE TABLE receipt_private_refs(digest TEXT, position INTEGER, proof TEXT NOT NULL, '
                   'PRIMARY KEY(digest,position))')
        db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
    _origin_table(db)
    origins = dict(db.execute('SELECT digest,proofs FROM receipt_ref_origins'))
    legacy = [ident for ident, in db.execute('SELECT id FROM receipts')
              if first or hashlib.sha256(ident.encode()).hexdigest() not in origins]
    if legacy:
        events = []
        for start in range(0, len(legacy), 500):
            chunk = legacy[start:start + 500]
            events.extend(json.loads(row[0]) for row in db.execute(
                'SELECT payload FROM receipts WHERE id IN (' + ','.join('?' * len(chunk)) + ')', chunk))
        _index_private_refs(db, events, origins, upgrade=True)
    return origins


_PRIVATE_MARKER = _pattern(r'([0-9a-f]{64})\.md\.private-([0-9]{1,10})\.json')


def private_ref_marker(engine, digest, index, proof, *, persist=True):
    """Immutable, portable protection without the note, its path, the claim or its event id."""
    from beyin_v3_notes import _fsync_parent, _unlinked
    _, atomic, _ = engine.projection_helpers()
    path = engine._path(f'receipts/{digest}.md.private-{index}.json')
    _unlinked(path.parent)
    _unlinked(path)
    fields = {'schema': 1, 'event_id_sha256': digest, 'position': index}
    if path.exists():
        if not path.is_file():
            raise ValueError('invalid private receipt marker')
        with path.open('rb') as stream:
            raw = stream.read(1025)
        data = load_json(raw) if len(raw) <= 1024 else None
        saved = data.pop('proof', None) if isinstance(data, dict) else None
        if (data != fields or type(data['schema']) is not int or type(data['position']) is not int or
                not isinstance(saved, str) or not re.fullmatch(r'-|[0-9a-f]{64}', saved)):
            raise ValueError('invalid private receipt marker')
        return saved
    if proof is None:
        raise ValueError('missing private receipt marker')
    if persist:
        atomic(path, json.dumps(dict(fields, proof=proof), sort_keys=True) + '\n')
        _fsync_parent(path)
        _fsync_parent(path.parent)
    return proof


def _sync_private_refs(engine, db, events, names, warnings, persist):
    origins = getattr(engine, '_receipt_origins', None)
    engine._receipt_origins = None
    if origins is None:
        origins = prepare_receipt_privacy(db)
    if not events:
        _record_names(db, _UNREADABLE_PRIVATE_REFS, ())
        return
    present = {hashlib.sha256(event['event_id'].encode()).hexdigest() for event in events}
    unseen = present.difference(origins)
    markers = {(match[1], int(match[2])) for name in names if (match := _PRIVATE_MARKER.fullmatch(name))}
    _index_private_refs(db, events, origins, imported=unseen, markers=markers)
    if unseen:
        db.executemany('INSERT OR IGNORE INTO receipt_ref_origins VALUES (?,?)',
                       ((digest, '{}') for digest in unseen))
    indexed = {(digest, index): proof for digest, index, proof in db.execute(
        'SELECT digest,position,proof FROM receipt_private_refs')}
    retry = _stored_names(db, _UNREADABLE_PRIVATE_REFS)
    failed = set()
    if not indexed and not markers and not retry:
        return
    for digest, index in sorted(indexed.keys() | markers):
        if digest not in present:
            continue
        proof = indexed.get((digest, index))
        # The immutable marker and receipt share a directory signature. A
        # full sync always revalidates both, as does the first scan on a device.
        if (proof is not None and f'{digest}:{index}' not in retry and (digest, index) in markers and
                getattr(engine, '_receipts_unchanged', False)):
            continue
        try:
            saved = private_ref_marker(engine, digest, index, None if proof == '?' else proof, persist=persist)
        except (ValueError, OSError, UnicodeError):
            # Keep hiding this claim, including in the views written by *this* sync.
            warnings.append({'source': f'receipts/{digest}.md.private-{index}.json',
                             'reason': 'private receipt provenance unavailable'})
            # Do not overwrite a valid identity on a temporary read failure.
            # Keep a new device fail-closed even if the marker later disappears.
            failed.add(f'{digest}:{index}')
            if proof is None:
                db.execute('INSERT INTO receipt_private_refs VALUES (?,?,?)', (digest, index, '?'))
            continue
        if proof != saved:
            # A second device may have seen a different private version. Never
            # widen a local restriction using a conflicting synced marker.
            db.execute('INSERT OR REPLACE INTO receipt_private_refs VALUES (?,?,?)',
                       (digest, index, saved if proof in (None, '?') else '-'))
    _record_names(db, _UNREADABLE_PRIVATE_REFS, failed)


def _published_identity(db, vault, ref, *, verified=None):
    """Require live, exact public source bytes for the narrow publication exception."""
    if (vault is None or not _plain_vault_file(Path(vault), ref) or
            inside_nested_checkout(Path(vault), Path(vault) / ref)):
        return None
    row = db.execute('SELECT r.payload FROM markdown_sources m JOIN records r ON r.id=m.id WHERE m.source=?',
                     (ref,)).fetchone()
    if not row:
        return None
    record = json.loads(row[0])
    if effective_visibility(record) != 'public' or _untrusted(record):
        return None
    if verified is not None:
        # Only hashes survive the opening's bounded read, never whole source bodies.
        if not verified.get(ref) or verified[ref] != record.get('source_sha256'):
            return None
        return _publication_identity(record)
    try:
        path = Path(vault) / ref
        size = path.stat().st_size
        if size > 16 * 1024 * 1024:
            return None
        with path.open('rb') as stream:
            raw = stream.read(size + 1)
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != record.get('source_sha256'):
        return None
    return _publication_identity(record)


def _before_migration(db, batch, vault, blocked, history):
    # Before the first sync, and after any rollback that wrote new receipts,
    # consult the retained snapshots and look for markers without writing.
    folder = Path(vault) / 'receipts'
    prior = (_past_private_refs(db, {ref for event in batch.values() for ref in _event_refs(event)}, bounded=True)
             if history else {})
    for digest, event in batch.items():
        if external_work_reason(event):
            continue
        for index, ref in enumerate(_event_refs(event)):
            if ref not in prior and not unindexed_receipt_note(ref):
                try:
                    (folder / f'{digest}.md.private-{index}.json').lstat()
                except FileNotFoundError:
                    continue
                except OSError:
                    pass
            blocked[event['event_id']].add(ref)


def protected_receipt_refs(db, events, vault, hidden=(), *, source_allowed=None, verified=None):
    """Extra hidden refs by event id. Read-only and bounded to the caller's candidate batch."""
    blocked = defaultdict(set)
    by_hash = {hashlib.sha256(event['event_id'].encode()).hexdigest(): event for event in events}
    if not by_hash:
        return blocked
    if _stored_names(db, _PRIVACY_UNAVAILABLE):
        return {event['event_id']: set(_event_refs(event)) for event in by_hash.values()}
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND "
                                           "name IN ('receipt_private_refs','receipt_ref_origins','events')")}
    failed = _stored_names(db, _UNREADABLE_PRIVATE_REFS)
    digests, published = list(by_hash), {}
    for start in range(0, len(digests), 500):
        chunk = digests[start:start + 500]
        known = set()
        if 'receipt_ref_origins' in tables and 'receipt_private_refs' in tables:
            known = {digest for digest, in db.execute('SELECT digest FROM receipt_ref_origins WHERE digest IN (' +
                                                      ','.join('?' * len(chunk)) + ')', chunk)}
        if vault is not None and len(known) < len(chunk):
            _before_migration(db, {k: by_hash[k] for k in chunk if k not in known}, vault, blocked, 'events' in tables)
        if 'receipt_private_refs' not in tables:
            continue
        for digest, index, proof in db.execute('SELECT digest,position,proof FROM receipt_private_refs '
                                              'WHERE digest IN (' + ','.join('?' * len(chunk)) + ')', chunk):
            event = by_hash[digest]
            refs = _event_refs(event)
            if not 0 <= index < len(refs):
                blocked[event['event_id']].update(refs)
                continue
            ref = refs[index]
            if ref in hidden:
                continue  # Already withheld. Never read a private source to try to publish it.
            if f'{digest}:{index}' in failed or proof in ('-', '?'):
                blocked[event['event_id']].add(ref)
                continue
            if ref not in published and (source_allowed is None or source_allowed(ref, reference=True)):
                published[ref] = _published_identity(db, vault, ref, verified=verified)
            if published.get(ref) != proof:
                blocked[event['event_id']].add(ref)
    return blocked


def render(metadata, body):
    return '---\n' + json.dumps(metadata, ensure_ascii=False, indent=2) + '\n---\n' + body


def _receipt_harness(event):
    """Receipt source fields naming the client; RECEIPT_CLIENTS persist as manual + client (#385).

    Released 3.12.0 and older reject an unknown `harness` in a receipt source, so a receipt
    written here would degrade their sync after a rollback or on another device that shares the
    vault. They ignore `client`. The runtime index keeps the client name as the harness, so the
    receipt still closes that client's checkpoint and Stop reminder.
    """
    harness = event['harness']
    if harness in RECEIPT_CLIENTS:
        return {'harness': 'manual', 'client': harness}
    fields = {'harness': harness}
    if isinstance(event.get('client'), str):
        fields['client'] = event['client']
    return fields


EXTERNAL_REASON_PREFIX = 'Kasa dışı iş gerekçesi: '


def external_work_reason(event):
    """Portable external declaration: the sole legacy ref is this receipt itself."""
    ident, summary = event.get('event_id'), event.get('summary')
    if (not isinstance(ident, str) or not isinstance(summary, str)
            or event.get('refs') != ['receipts/' + hashlib.sha256(ident.encode()).hexdigest() + '.md']):
        return None
    first, separator, _ = summary.partition('\n\n')
    if separator and first.startswith(EXTERNAL_REASON_PREFIX):
        return first[len(EXTERNAL_REASON_PREFIX):].strip() or None
    return None


def render_receipt(event):
    """A receipt source as receipt() writes it; SessionStart compares an indexed event with it."""
    metadata = {'kind': 'receipt', 'event_id': event['event_id'], **_receipt_harness(event),
                'refs': event['refs'], 'visibility': 'internal'}
    for field in ('links', 'created_at', 'session'):
        if event.get(field):
            metadata[field] = event[field]
    return render(metadata, event['summary'] + '\n')


def private_sources(records):
    """Sources of the records a doctor report counts but never names."""
    return {record.get('source') for record in records if effective_visibility(record) not in ('public', 'internal')}


def bounded_rows(records, **lists):
    """Doctor's `<name>_count`, first 20 rows and truncation for each `name=(key, rows)`.

    Doctor output reaches agents, and in Obsidian a path is the note's title. A row about a private
    note stays in the count but leaves the list; `<name>_private_count`, present only then, says how
    many did. agent_sync_warnings follows the same rule for sync warnings.
    """
    hidden, report, truncated = private_sources(records), {}, False
    for name, (key, rows) in lists.items():
        named = [row for row in rows if row.get('source') not in hidden]
        report[name + '_count'], report[key] = len(rows), named[:20]
        if len(named) < len(rows):
            report[name + '_private_count'] = len(rows) - len(named)
        truncated = truncated or len(named) > 20
    return dict(report, truncated=truncated)


def withhold_private_rows(sync, records):
    """The lists of a stored sync result under the rule of bounded_rows, before doctor prints them.

    A note the index no longer holds may have been private, so its rows are held back as well."""
    hidden = private_sources(records)
    shown = {record.get('source') for record in records} - hidden

    def held(row):
        return isinstance(row, dict) and any(row.get(key) not in shown for key in ('source', 'original') if key in row)

    for key in ('supersedes_issues', 'sync_copy_candidates'):
        rows = sync.get(key)
        if isinstance(rows, list) and any(map(held, rows)):
            sync[key] = [row for row in rows if not held(row)]
            sync[key + '_private_count'] = len(rows) - len(sync[key])
    if isinstance(sync.get('warnings'), list):
        # As a privacy_refused warning: it stays, without its path. A source sync could not index stays named.
        sync['warnings'] = [{key: value for key, value in row.items() if key != 'source'}
                            if isinstance(row, dict) and row.get('source') in hidden else row for row in sync['warnings']]
    homepages = sync.get('workspace_homepages')
    for key in ('conflicts', 'warnings') if isinstance(homepages, dict) else ():
        # The row stays, because doctor's status counts it, without the page, the field and its values.
        # A page and its sources share one visibility, so a source that moved away is named with its page.
        if isinstance(homepages.get(key), list):
            # Only a code such as choose_value; a sentence may carry the path of a system error.
            homepages[key] = [{'reason': row.get('reason') if re.fullmatch('[a-z_]+', str(row.get('reason'))) else 'see sync',
                               'private': True} if isinstance(row, dict) and 'homepage' in row and (
                row['homepage'] not in shown or row.get('source') in hidden) else row for row in homepages[key]]


def review_health(store, today=None, source_verified=False):
    """Notes whose own `review_at` date has come: an idea to revisit, not a task to do.

    Only notes that set `review_at` are decoded (the payload is prefiltered in SQLite, so a
    vault without the field pays no whole-index read); a retired note (by status or by another
    note's supersedes) or a rejected one is not listed. A date in the rejected_at/due_at grammar
    (time and offset ignored) on or before today (local) is due, oldest first; any other value
    is listed apart instead of being guessed. An empty property (`review_at:` left by Obsidian)
    or a Templater placeholder is not a date yet and is skipped. Information only.
    """
    today = today or datetime.now().date()
    with store._connect() as db:
        # _json() writes compact keys, so every record that sets the field contains this text.
        records = [json.loads(row[0]) for row in db.execute(
            'SELECT payload FROM records WHERE instr(payload, ?) > 0 ORDER BY id', ('"review_at":',))]
    # Triage is a source-facing read without sync: never advertise stale/private
    # indexed metadata. Doctor retains its existing diagnostic index view, private
    # notes counted without their names.
    stale_count = 0
    if source_verified:
        records, stale_count = store._eligible(records=records)
    candidates = []
    for record in records:
        value = record.get('review_at')
        if ('review_at' not in record or value is None or (isinstance(value, str) and (
                not value.strip() or re.fullmatch(r'\{\{[^{}\n]*\}\}', value.strip()))) or
                _rejected_inference(record) or _status_word(record) in RETIRED_STATUSES):
            continue
        candidates.append(record)
    superseded = store._superseded_ids() if candidates else set()
    due, invalid = [], []
    for record in candidates:
        if record.get('id') in superseded:
            continue
        value = record['review_at']
        try:
            when = (datetime.strptime(value[:10], '%Y-%m-%d').date()
                    if isinstance(value, str) and REJECTED_AT.fullmatch(value) else None)
        except ValueError:
            when = None
        if when is None:
            invalid.append({'id': record.get('id'), 'source': record.get('source'), 'review_at': value})
        elif when <= today:
            due.append({'id': record.get('id'), 'source': record.get('source'), 'review_at': when.isoformat(),
                        'days_overdue': (today - when).days})
    due.sort(key=lambda entry: (-entry['days_overdue'], entry['source'] or ''))
    invalid.sort(key=lambda entry: entry['source'] or '')
    result = bounded_rows(records, due=('due', due), invalid=('invalid', invalid))
    if source_verified:
        result['stale_count'] = stale_count
    return result

# Bounds of the latest_receipts walk past withheld receipts: candidates looked at and refs checked.
LATEST_RECEIPT_CANDIDATES, LATEST_RECEIPT_REFS = 512, 2048


def current_receipt(db, vault, state, sessions=None):
    """One opening receipt. A stale index cannot authorize changed source bytes."""
    from beyin_v3_index import exclusions, path_excluded, root_keys
    root = Path(vault).resolve()
    excluded, report = exclusions(state, root)
    root_excluded = root_keys(report)
    if report and report.get('error'):
        return None
    remaining, checks = 1024 * 1024, 128
    # Avoid a filesystem-sized read-ahead buffer on each bounded probe.
    buffer_size = 8192

    def current(ref, expected):
        nonlocal remaining, checks
        if checks <= 0:
            return False
        checks -= 1
        parts = Path(ref).parts
        if (any(part.startswith('.') for part in parts) or path_excluded(ref, excluded, root_excluded)
                or not _plain_vault_file(root, ref)):
            return False
        if not ref.casefold().endswith('.md'):
            return True  # A script or data file has no indexed Markdown record.
        if not expected:
            return False
        path = root / ref
        try:
            size = path.stat().st_size
            if size > remaining:
                return False
            with open(path, 'rb', buffering=buffer_size) as handle:
                raw = handle.read(size + 1)
            remaining -= len(raw)
            return len(raw) == size and hashlib.sha256(raw).hexdigest() == expected
        except (OSError, ValueError):
            return False

    # Only after the index, exclusions, markers and live references agree may
    # we read the receipt itself. Its edited header can further restrict the
    # original claim. A changed body never replaces the indexed summary.
    header_bytes = 64 * 1024
    for source, event in latest_receipts(db, root, sessions, current=current):
        if not header_bytes:
            break
        if not _plain_vault_file(root, source):
            continue
        path = root / source
        try:
            if path.stat().st_nlink > 1:
                continue
            limit = min(header_bytes, 16 * 1024)
            with open(path, 'rb', buffering=buffer_size) as handle:
                raw = handle.read(limit)
            header_bytes -= len(raw)
            if len(raw) == limit:
                # A clipped opening delimiter must never look like plain text.
                raw, newline, _ = raw.rpartition(b'\n')
                if not newline:
                    continue
            text = raw.decode('utf-8-sig', errors='replace').replace('\r\n', '\n')
            # Normal receipts need no import of the Markdown parser. An incomplete
            # or malformed header cannot authorize the claim.
            if (not event.get('harness') or 'refs' not in event or
                    not text.startswith(render_receipt(dict(event, summary=''))[:-1])):
                from beyin_v3_sync import parse
                meta, _ = parse(text)
                if effective_visibility(meta) not in ('public', 'internal') or _untrusted(meta):
                    continue
            return source, event
        except (OSError, ValueError, TypeError, RecursionError, KeyError):
            continue
    return None


_HEAD_KEY = 'receipt_head_v1'
_HEAD_TRIGGERS = ('insert', 'update', 'delete')


def _head_triggers_present(db):
    names = tuple('invalidate_receipt_head_' + action for action in _HEAD_TRIGGERS)
    return db.execute("SELECT count(*) FROM sqlite_master WHERE type='trigger' AND tbl_name='receipts' "
                      "AND name IN (?,?,?)", names).fetchone()[0] == len(names)


def _receipt_key(event):
    """Newest first. A stamp over a day ahead came from a wrong clock and sorts last, or that
    receipt would stay the latest one until its date."""
    if (isinstance(event, dict) and isinstance(event.get('event_id'), str)
            and isinstance(event.get('summary'), str)):
        instant = _receipt_instant(event.get('created_at'))
        if instant is not None:
            return instant.timestamp() <= time.time() + 86400, instant, event['event_id']


def _head_locator(rowid, payload, tail):
    # A different row after VACUUM or a locator restored from before an append
    # must not take precedence. The summary and ids remain in the source table.
    digest = hashlib.sha256(f'{rowid}:{tail}:'.encode())
    digest.update(payload.encode())
    return f'{rowid}:{digest.hexdigest()}'


def _remember_receipt_head(db, events, *, rescan):
    """An ordering hint, never permission. Old clients also invalidate it on every mutation."""
    if not _head_triggers_present(db):
        db.execute('DELETE FROM metadata WHERE key=?', (_HEAD_KEY,))
        for action in _HEAD_TRIGGERS:
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS invalidate_receipt_head_{action}
                          AFTER {action} ON receipts BEGIN
                          DELETE FROM metadata WHERE key='{_HEAD_KEY}'; END""")
    elif not rescan and db.execute('SELECT 1 FROM metadata WHERE key=?', (_HEAD_KEY,)).fetchone():
        return
    else:
        db.execute('DELETE FROM metadata WHERE key=?', (_HEAD_KEY,))
    newest = max((key for event in events if (key := _receipt_key(event))), default=None)
    if newest:
        row = db.execute('SELECT rowid,payload,(SELECT max(rowid) FROM receipts) '
                         'FROM receipts WHERE id=?', (newest[-1],)).fetchone()
        if row and isinstance(row[1], str):
            db.execute('INSERT INTO metadata VALUES (?,?)', (_HEAD_KEY, _head_locator(*row)))


def _head_payload(db):
    if not _head_triggers_present(db):
        return None
    # Fetch the locator and row in one read snapshot. No repair or writes on opening.
    row = db.execute('SELECT m.value,r.rowid,r.payload,(SELECT max(rowid) FROM receipts) '
                     'FROM metadata m JOIN receipts r ON r.rowid=CAST(m.value AS INTEGER) '
                     'WHERE m.key=?', (_HEAD_KEY,)).fetchone()
    if row and isinstance(row[2], str) and row[0] == _head_locator(*row[1:]):
        return row[2]


def _ordered_receipts(db, sessions, withheld, *, use_head):
    def candidate(payload):
        try:
            event = json.loads(payload)
        except (ValueError, TypeError, RecursionError):
            return None
        key = _receipt_key(event)
        if key and key[-1] not in withheld and (sessions is None or event.get('session') in sessions):
            return (*key, event)

    first = None
    if use_head:
        payload = _head_payload(db)
        if payload is not None:
            first = candidate(payload)
            if first and not first[0]:
                first = None  # saved while the clock was ahead
            if first:
                yield first
    # Missing, filtered, or withheld at a later live check. Preserve the same
    # order and budget without retaining the entire decoded history in memory.
    from heapq import nlargest

    def remainder():
        for payload, in db.execute('SELECT payload FROM receipts'):
            item = candidate(payload)
            if item and (not first or item[2] != first[2]):
                yield item

    limit = LATEST_RECEIPT_CANDIDATES - (1 if first else 0)
    yield from nlargest(limit, remainder(), key=lambda item: item[:3])


def latest_receipts(db, vault, sessions=None, *, current=None):
    """Receipts an automatic context may show, newest first by created_at, then event_id, as (source, event).

    The order is the receipt's own stamp, never the file mtime that a git pull or a sync
    client rewrites (#112). Only receipts with a readable stamp, a summary and a regular
    source file inside the vault are yielded; with sessions, only those sessions. A receipt
    whose source or any ref is a private or untrusted record is skipped whole: its summary
    describes that record. The SessionStart hook and the global bridge share this gate.
    """
    vault = Path(vault)
    withheld = _withheld_view_receipts(db)
    ordered = _ordered_receipts(db, sessions, withheld, use_head=current is not None)
    # Defer the fallback until the first candidate actually fails a live check.
    candidates = []
    refs_left = LATEST_RECEIPT_REFS
    position, batch_size = 0, 1
    while position < LATEST_RECEIPT_CANDIDATES and refs_left > 0:
        count = min(position + batch_size, LATEST_RECEIPT_CANDIDATES) - len(candidates)
        if count > 0:
            candidates.extend(islice(ordered, count))
        if position >= len(candidates):
            break
        end = min(position + batch_size, len(candidates))
        readable = []
        for index in range(position, end):
            *_, ident, event = candidates[index]
            source = 'receipts/' + hashlib.sha256(ident.encode()).hexdigest() + '.md'
            refs = [ref for ref in event.get('refs') or [] if isinstance(ref, str)] if isinstance(event.get('refs'), list) else []
            if len(refs) + 1 > refs_left:
                refs_left, end = 0, index
                break
            refs_left -= len(refs) + 1
            if not (vault / source).is_symlink() and _vault_file(vault, source):
                readable.append((index, source, event, [source, *refs]))
        hashes = {} if current else None
        hidden = _hidden_ref_sources(db, [ref for *_, refs in readable for ref in refs], vault, indexed_hashes=hashes)
        verified = {} if current else None
        if current:
            for _, _, event, refs in readable:
                if hidden.intersection(refs) or external_work_reason(event):
                    continue
                for ref in refs[1:]:
                    if ref not in verified:
                        if not current(ref, hashes.get(ref)):
                            hidden.add(ref)
                            break
                        verified[ref] = hashes.get(ref)
        protected = protected_receipt_refs(db, (event for _, _, event, _ in readable), vault, hidden,
                                           verified=verified)
        for index, source, event, refs in readable:
            if event['event_id'] not in protected and not hidden.intersection(refs):
                position, batch_size = index + 1, 1
                yield source, event
                # A caller may change privacy/index/source state while the generator
                # is suspended. Never reuse this batch's decisions after a yield.
                break
        else:
            # Keep the newest-public fast path small; amortize alias scans only
            # after a withheld/missing candidate. No cache survives this invocation.
            position, batch_size = end, 64


def _bound_day(bound, zone):
    """Local calendar day of a recap bound; a date bound already is that day."""
    return bound.astimezone(zone).date() if isinstance(bound, datetime) else bound


def _within(bound, stamp, day, lower):
    """One recap bound: an instant is compared with the receipt's instant, a date with its local day."""
    if bound is None:
        return True
    value = stamp if isinstance(bound, datetime) else day
    return bound <= value if lower else value <= bound


def recent_receipts(db, days=7, limit=20, today=None, vault=None, since=None, until=None, *,
                    source_allowed=None, include_session=False, evidence_status=None):
    """A bounded, source-linked activity view; summaries remain agent claims.

    With a vault, receipts whose own source file is gone are omitted, and refs that no longer
    exist or that point at private/untrusted records are withheld and only counted.

    Without since/until the window is the last `days` UTC calendar days ending today. Either
    bound replaces that window with an explicit range (#229). A date bound is a local calendar
    day, the day receipt_day gives and daily/v3 is named by: since keeps receipts whose local
    day is that day or later, until keeps them through the end of that day, so the same date in
    both returns that one day. A datetime bound is an exact instant, inclusive. Days are compared
    as dates and no midnight instant is computed, so a day with a clock change needs no special
    case. Without since there is no lower bound and 'from' is None; without until the range ends
    with today's local day. 'from' and 'through' stay dates: the local day of each bound.
    """
    if not 1 <= days <= 366 or not 1 <= limit <= 100:
        raise ValueError('recap days must be 1..366 and limit must be 1..100')
    ranged = since is not None or until is not None
    if ranged:
        zone = _local_zone()
        if until is None:
            until = today or datetime.now(timezone.utc).astimezone(zone).date()
    else:
        today = today or datetime.now(timezone.utc).date()
        start = today - timedelta(days=days - 1)
    matches = []
    undated = 0
    withheld = _withheld_view_receipts(db)
    for receipt_id, payload in db.execute('SELECT id, payload FROM receipts'):
        source = 'receipts/' + hashlib.sha256(receipt_id.encode()).hexdigest() + '.md'
        try:
            event = json.loads(payload)
            stamp = datetime.fromisoformat(event['created_at'].replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stamp = stamp.astimezone(timezone.utc)
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError):
            undated += source_allowed is None or source_allowed(source)
            continue
        day = None
        if ranged:
            try:
                day = stamp.astimezone(zone).date()
            except (ValueError, OverflowError, OSError):
                # No local day exists for this instant (Windows localtime rejects some); never invent one.
                undated += source_allowed is None or source_allowed(source)
                continue
            if not (_within(since, stamp, day, True) and _within(until, stamp, day, False)):
                continue
        elif not start <= stamp.date() <= today:
            continue
        ident = event.get('event_id')
        if not isinstance(ident, str) or not ident or not isinstance(event.get('summary'), str):
            undated += source_allowed is None or source_allowed(source)
            continue
        if ident in withheld:
            continue
        if ident != receipt_id or (source_allowed and not source_allowed(source)):
            continue
        matches.append((stamp, ident, source, event, day))
    missing_sources = 0
    if vault is not None:
        # One directory listing instead of a stat per receipt; symlinked receipts are never adopted by sync.
        receipts_dir = Path(vault) / 'receipts'
        try:
            names = {entry.name for entry in os.scandir(receipts_dir) if entry.is_file(follow_symlinks=False)}
        except OSError:
            names = set()
        present = [match for match in matches if match[2][len('receipts/'):] in names]
        missing_sources = len(matches) - len(present)
        matches = present
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    shown = [(stamp, source, event, day, [ref for ref in event.get('refs') or [] if isinstance(ref, str)]
              if isinstance(event.get('refs'), list) else []) for stamp, _, source, event, day in matches[:limit]]
    unresolved = set()
    hidden = (_hidden_ref_sources(db, [ref for *_, refs in shown for ref in refs], vault, unresolved=unresolved)
              if vault is not None else set())
    protected = protected_receipt_refs(db, (event for _, _, event, _, _ in shown), vault, hidden,
                                       source_allowed=source_allowed)
    items = []
    for stamp, source, event, day, refs in shown:
        if external_work_reason(event):
            refs = []  # The compatibility self-reference is never evidence of a changed note.
        kept, private, missing, gone = [], 0, 0, 0
        for ref in refs:
            if ref in unresolved:
                missing += 1
                gone += 1  # Withheld like a private ref: the note may have been renamed or deleted.
            elif ref in hidden or ref in protected.get(event['event_id'], ()):
                private += 1
            elif vault is not None and not _vault_file(vault, ref):
                # Indexed at the last sync but gone since; the next sync makes it unresolved.
                missing += 1
            elif source_allowed and not source_allowed(ref, reference=True):
                private += 1
            else:
                kept.append(ref)
        withhold = private or gone or event['event_id'] in protected or (source_allowed is not None and missing)
        item = {'created_at': stamp.isoformat(), 'summary': WITHHELD_SUMMARY if withhold else event['summary'],
                'source': source, 'refs': kept}
        if evidence_status is not None and not withhold:
            item['write_evidence'] = evidence_status(event)
        if include_session:
            item.update(session=event.get('session'), client=event.get('client') or event.get('harness'))
        if withhold:
            item['summary_withheld'] = True
        if not withhold and isinstance(event.get('links'), list) and event['links']:
            item['links'] = [link for link in event['links'] if isinstance(link, str)]
        if day is not None:
            item['day'] = day.isoformat()  # the local day that placed it in the range; created_at stays UTC
        if private or missing:
            item['refs_withheld'] = {'private': private, 'missing': missing}
        items.append(item)
    if ranged:
        window = {'from': None if since is None else _bound_day(since, zone).isoformat(),
                  'through': _bound_day(until, zone).isoformat(), 'timezone': 'local'}
    else:
        window = {'from': start.isoformat(), 'through': today.isoformat(), 'timezone': 'UTC'}
    result = {
        'status': 'ok', **window, 'audience': 'internal', 'total': len(matches), 'shown': len(items),
        'truncated': len(matches) > limit, 'undated_omitted': undated,
        'items': items,
        'meaning': 'Agent-authored outcomes, not independently verified facts.',
    }
    if missing_sources:
        result['missing_source_omitted'] = missing_sources
    return result


def _checkpoint_schema(db, state=None):
    db.execute('CREATE TABLE IF NOT EXISTS receipt_checkpoints(harness TEXT, session TEXT, at REAL, turn_at REAL DEFAULT 0, PRIMARY KEY(harness,session))')
    if 'turn_at' not in {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}:
        db.execute('ALTER TABLE receipt_checkpoints ADD COLUMN turn_at REAL DEFAULT 0')
    if 'prompt_at' not in {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}:
        db.execute('ALTER TABLE receipt_checkpoints ADD COLUMN prompt_at REAL DEFAULT 0')
    # Start of the latest turn that edited a file (#212); a later conversational turn keeps it.
    if 'edit_at' not in {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}:
        db.execute('ALTER TABLE receipt_checkpoints ADD COLUMN edit_at REAL DEFAULT 0')
    for column in ('project', 'project_id'):
        if column not in {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}:
            db.execute(f'ALTER TABLE receipt_checkpoints ADD COLUMN {column} TEXT')
    if state is not None:
        backfill_edit_at(db, state)


def backfill_edit_at(db, state):
    """Backfill missing edit_at timestamps for receipt checkpoints from historical hook-done events (#212)."""
    if not state:
        return 0
    state_dir = Path(state)
    if db.execute("SELECT 1 FROM metadata WHERE key='edit_at_backfilled'").fetchone():
        return 0
    hook_done = state_dir / "hook-done"
    if not hook_done.is_dir():
        return 0

    unfilled = {
        (row[1], row[0]): {'harness': row[1], 'turn_at': row[2], 'at': row[3]}
        for row in db.execute("SELECT session, harness, turn_at, at FROM receipt_checkpoints WHERE edit_at IS NULL OR edit_at = 0")
    }
    if not unfilled:
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('edit_at_backfilled', '1')")
        return 0

    edits = {}
    prompt_turns = {}
    try:
        for path in hook_done.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError, UnicodeError):
                continue
            if not isinstance(data, dict) or data.get('no_memory') or data.get('receipt_gate_off'):
                continue
            harness, session = data.get('harness'), data.get('session')
            if not isinstance(harness, str) or not isinstance(session, str):
                continue
            sess = (harness, session)
            if sess not in unfilled:
                continue
            ev = data.get('event')
            ev_at = data.get('at', 0)
            if type(ev_at) not in (int, float) or not math.isfinite(ev_at) or ev_at <= 0:
                continue
            if ev in ('UserPromptSubmit', 'SessionStart') and ev_at:
                prompt_turns.setdefault(sess, []).append(ev_at)
            elif ev == 'PostToolUse' and ev_at:
                edits.setdefault(sess, []).append(ev_at)
    except OSError:
        return 0

    count = 0
    for sess, edit_times in edits.items():
        sess_info = unfilled[sess]
        turns = sorted(prompt_turns.get(sess, []))
        turn_edit_starts = []
        for e_at in edit_times:
            t_candidates = [t for t in turns if t <= e_at]
            if t_candidates:
                turn_edit_starts.append(max(t_candidates))
            elif sess_info['turn_at'] and sess_info['turn_at'] <= e_at:
                turn_edit_starts.append(sess_info['turn_at'])
            else:
                turn_edit_starts.append(e_at)
        if turn_edit_starts:
            target_edit_at = max(turn_edit_starts)
            db.execute("UPDATE receipt_checkpoints SET edit_at = MAX(COALESCE(edit_at, 0), ?) WHERE harness = ? AND session = ?", (target_edit_at, sess[0], sess[1]))
            count += 1

    db.execute("INSERT OR REPLACE INTO metadata VALUES ('edit_at_backfilled', '1')")
    return count


def record_checkpoints(engine, events):
    with engine.store._connect() as db:
        db.execute('BEGIN IMMEDIATE')  # two workers must not add the same column
        _checkpoint_schema(db)
        for event in sorted(events, key=lambda item: item.get('at', 0)):
            if not event.get('session') or event.get('no_memory') or event.get('receipt_gate_off'):
                continue
            if event.get('synthetic') and event.get('event') in ('UserPromptSubmit', 'SessionStart'):
                # A harness or app turn no person typed (task notification, Codex Desktop suggestion fork)
                # opens no checkpoint and moves no turn boundary, so it cannot reopen finished work (#373).
                continue
            values = (event['harness'], event['session'], event['at'])
            if event.get('event') == 'UserPromptSubmit' or (event.get('event') == 'SessionStart' and event.get('prompted')):
                db.execute('INSERT INTO receipt_checkpoints(harness,session,at,turn_at,prompt_at) VALUES (?,?,0,?,?) ON CONFLICT(harness,session) DO UPDATE SET turn_at=MAX(turn_at,excluded.turn_at), prompt_at=MAX(prompt_at,excluded.prompt_at)',
                           (event['harness'], event['session'], event['at'], event['at']))
            elif event.get('event') == 'SessionStart':
                db.execute('INSERT INTO receipt_checkpoints(harness,session,at,turn_at) VALUES (?,?,0,?) ON CONFLICT(harness,session) DO UPDATE SET turn_at=MAX(turn_at,excluded.turn_at)', values)
            elif event.get('event') in ('Stop', 'SessionEnd'):
                db.execute('INSERT INTO receipt_checkpoints(harness,session,at) VALUES (?,?,?) ON CONFLICT(harness,session) DO UPDATE SET at=MAX(at,excluded.at)', values)
            elif event.get('event') == 'PostToolUse':
                # Installed matchers send only file-editing tools; remember the turn that edited, not the edit.
                db.execute('INSERT INTO receipt_checkpoints(harness,session,at,edit_at) VALUES (?,?,0,?) ON CONFLICT(harness,session) DO UPDATE SET edit_at=MAX(edit_at,CASE WHEN turn_at>0 AND turn_at<=excluded.edit_at THEN turn_at ELSE excluded.edit_at END)', values)
            if event.get('project') and event.get('project_id'):
                db.execute('UPDATE receipt_checkpoints SET project=?,project_id=? WHERE harness=? AND session=?',
                           (event['project'], event['project_id'], event['harness'], event['session']))


def _latest_receipts(db):
    """Latest receipt time per (harness, session); a missing or unreadable created_at never covers a checkpoint.

    A checkpoint carries the session's 24-hex key. A receipt may store the client's own ID instead (#1415),
    so it counts under that ID and under its key."""
    latest = {}
    for (payload,) in db.execute('SELECT payload FROM receipts'):
        try:
            receipt = json.loads(payload)
            created = datetime.fromisoformat(receipt['created_at']).timestamp()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        harness, session = receipt.get('harness'), receipt.get('session')
        names = {session}
        if isinstance(session, str) and not re.fullmatch('[0-9a-f]{24}', session):
            names.add(hashlib.sha256(session.encode()).hexdigest()[:24])
        for name in names:
            latest[harness, name] = max(created, latest.get((harness, name), created))
    return latest


EDIT_OBSERVING_HARNESSES = frozenset({'antigravity', 'claude', 'codex', 'kiro', 'opencode', 'omp', 'pi'})


def _coverage_threshold(at, turn_at, edit_at):
    """Earliest receipt time that closes a checkpoint.

    A receipt must follow the start of the latest turn that edited a file, so a later
    "thanks" or status question does not reopen finished work (#212), while a later turn
    that edits again still needs its own receipt. Without an observed edit (other harnesses,
    rows from before edit_at existed) the latest prompt boundary applies as before.
    """
    return edit_at or turn_at or at


def hermes_without_terminal(db):
    """Count prompted Hermes rows without a terminal observation for the latest turn."""
    columns = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
    if 'prompt_at' not in columns:
        return 0
    older_terminal = ' OR at < turn_at' if 'turn_at' in columns else ''
    return db.execute("SELECT COUNT(*) FROM receipt_checkpoints "
                      "WHERE harness = 'hermes' AND prompt_at <> 0 "
                      f"AND (at IS NULL OR at = 0{older_terminal})").fetchone()[0]


def receipt_coverage(db, now=None, state=None, *, read_only=False):
    if now is None:
        now = time.time()
    seven_days = now - 7 * 86400
    thirty_days = now - 30 * 86400
    ahead = now + 86400  # a session recorded by a clock that ran ahead is not recent until its date
    fields = ('harness', 'session', 'at', 'turn_at', 'project', 'project_id', 'prompt_at', 'edit_at')
    if read_only:
        # An old index may still need a migration. Use the schema defaults for
        # absent observations until a writer performs it.
        columns = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
    else:
        _checkpoint_schema(db, state=state)
        columns = set(fields)
    select_fields = ','.join(field if field in columns else '0' for field in fields)
    checkpoints = db.execute(f'SELECT {select_fields} FROM receipt_checkpoints') if columns else ()
    latest = _latest_receipts(db)
    windows = {
        'all_time': {'total': 0, 'covered': 0, 'missing': 0, 'no_observed_edit': 0, 'missing_no_observed_edit': 0, 'without_prompt': 0, 'without_prompt_with_receipt': 0},
        'last_7d': {'total': 0, 'covered': 0, 'missing': 0, 'no_observed_edit': 0, 'missing_no_observed_edit': 0, 'without_prompt': 0, 'without_prompt_with_receipt': 0},
        'last_30d': {'total': 0, 'covered': 0, 'missing': 0, 'no_observed_edit': 0, 'missing_no_observed_edit': 0, 'without_prompt': 0, 'without_prompt_with_receipt': 0},
    }
    for row in checkpoints:
        if not row[2] or row[2] < row[3]:
            continue
        # Only count sessions that saw a user prompt: UserPromptSubmit, or a SessionStart carrying the first prompt (#78)
        chk_at = row[2]
        active = (('all_time', True), ('last_30d', thirty_days <= chk_at <= ahead), ('last_7d', seven_days <= chk_at <= ahead))
        if not row[6]:
            # Still kept out of the ratio, but counted, receipts included: an unexplained
            # small total reads as missing data. Any session without a prompt marker lands
            # here: every session outside the vault (the global bridge installs no
            # UserPromptSubmit), and vault sessions recorded before the marker existed or
            # closed before a prompt was observed.
            has_receipt = (row[0], row[1]) in latest
            for w_name, w_active in active:
                if w_active:
                    windows[w_name]['without_prompt'] += 1
                    windows[w_name]['without_prompt_with_receipt'] += has_receipt
            continue
        threshold = _coverage_threshold(row[2], row[3], row[7])
        matched = latest.get((row[0], row[1]), float('-inf')) >= threshold
        is_no_edit = row[0] in EDIT_OBSERVING_HARNESSES and not bool(row[7])
        for w_name, w_active in active:
            if w_active:
                windows[w_name]['total'] += 1
                if is_no_edit:
                    windows[w_name]['no_observed_edit'] += 1
                if matched:
                    windows[w_name]['covered'] += 1
                else:
                    windows[w_name]['missing'] += 1
                    if is_no_edit:
                        windows[w_name]['missing_no_observed_edit'] += 1

    return {
        'ratio': round(windows['all_time']['covered'] / windows['all_time']['total'], 3) if windows['all_time']['total'] else None,
        'covered': windows['all_time']['covered'],
        'total': windows['all_time']['total'],
        'missing': windows['all_time']['missing'],
        'no_observed_edit': windows['all_time']['no_observed_edit'],
        'without_prompt': windows['all_time']['without_prompt'],
        'without_prompt_with_receipt': windows['all_time']['without_prompt_with_receipt'],
        'missing_no_observed_edit': windows['all_time']['missing_no_observed_edit'],
        'last_7d': {
            'ratio': round(windows['last_7d']['covered'] / windows['last_7d']['total'], 3) if windows['last_7d']['total'] else None,
            'covered': windows['last_7d']['covered'],
            'total': windows['last_7d']['total'],
            'missing': windows['last_7d']['missing'],
            'no_observed_edit': windows['last_7d']['no_observed_edit'],
            'without_prompt': windows['last_7d']['without_prompt'],
            'without_prompt_with_receipt': windows['last_7d']['without_prompt_with_receipt'],
            'missing_no_observed_edit': windows['last_7d']['missing_no_observed_edit'],
        },
        'last_30d': {
            'ratio': round(windows['last_30d']['covered'] / windows['last_30d']['total'], 3) if windows['last_30d']['total'] else None,
            'covered': windows['last_30d']['covered'],
            'total': windows['last_30d']['total'],
            'missing': windows['last_30d']['missing'],
            'no_observed_edit': windows['last_30d']['no_observed_edit'],
            'without_prompt': windows['last_30d']['without_prompt'],
            'without_prompt_with_receipt': windows['last_30d']['without_prompt_with_receipt'],
            'missing_no_observed_edit': windows['last_30d']['missing_no_observed_edit'],
        }
    }


def _holds_privately(path, text):
    """Whether a regular file only its owner can open already holds this text."""
    try:
        mode = path.lstat().st_mode
        # atomic() leaves 0600 behind; a file opened up since then has to be written again.
        return (stat.S_ISREG(mode) and (os.name == 'nt' or stat.S_IMODE(mode) == 0o600)
                and path.read_text(encoding='utf-8') == text)
    except (OSError, ValueError):  # ValueError: damaged bytes are written over, as before
        return False


def refresh_gaps(engine, db):
    atomic = engine.projection_helpers()[1]
    _checkpoint_schema(db, state=engine.state)
    latest = _latest_receipts(db)
    gaps = []
    for row in db.execute('SELECT harness,session,at,turn_at,project,project_id,edit_at,prompt_at FROM receipt_checkpoints'):
        if not row[2] or row[2] < row[3] or not row[7]:
            continue
        threshold = _coverage_threshold(row[2], row[3], row[6])
        matched = latest.get((row[0], row[1]), float('-inf')) >= threshold
        if not matched:
            gap_item = {
                'harness': row[0],
                'session': row[1],
                'checkpoint_at': row[2],
                'turn_at': row[3],
                'scope': 'turn' if row[3] else 'terminal_only'
            }
            if row[0] in EDIT_OBSERVING_HARNESSES and not row[6]:
                gap_item['no_observed_edit'] = True
            if row[4] and row[5]:
                gap_item.update(project=row[4], project_id=row[5])
            gaps.append(gap_item)
    coverage = receipt_coverage(db, now=time.time(), state=engine.state)
    content = json.dumps({
        'potential_missing_receipts': len(gaps),
        'no_observed_edit': sum(1 for item in gaps if item.get('no_observed_edit')),
        'receipt_coverage': coverage,
        'checkpoints': gaps,
        'scope_limits': {'missing_prompt_event': 'terminal_only; receipt attribution may be incomplete'},
        'meaning': 'Checkpoint without a matching structured receipt; may be trivial or deliberately omitted. No summary inferred.'
    })
    # Every sync ends here, mostly with the same content; a rewrite costs a disk flush.
    path = engine.state/'receipt-gaps.json'
    if not _holds_privately(path, content):
        atomic(path, content)


def _local_zone():
    """Zone for the day a person reads in a view name; None is this machine's local zone. Tests patch this."""
    return None


def _receipt_instant(created_at):
    """Aware UTC instant of a receipt stamp, or None when it cannot be read. A naive stamp is UTC, as in recap."""
    try:
        stamp = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return None


RECEIPT_VIEW_REASONS = frozenset((
    'manual receipt view edit preserved',
    'untracked receipt view preserved',
    'receipt view changed during projection',
    'stale receipt view unreadable; preserved',
    'manual receipt view edit preserved; view no longer generated',
    'stale receipt view could not be removed',
    'receipt view recovery failed; preserved',
))


def is_receipt_view_source(source, *, proven=False):
    """Legacy reserved paths, or a flat path with independent ownership evidence.

    A flat filename alone is never evidence: ordinary human daily notes use it too.
    Callers may prove ownership with tracking rows, generated metadata or an archive.
    """
    return isinstance(source, str) and (source == 'knowledge/v3/outcomes.md' or
        re.fullmatch(r'daily/v3/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md', source) is not None or
        (proven and re.fullmatch(r'daily/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md', source) is not None))


def _receipt_view_table(relative):
    # Older engines reject flat paths in receipt_views during every sync.
    return ('receipt_flat_views' if re.fullmatch(r'daily/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md', relative)
            else 'receipt_views')


def receipt_view_rows(db):
    """Read both ownership tables, including before the first projection."""
    rows = {}
    for table in ('receipt_views', 'receipt_flat_views'):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            rows.update(db.execute(f'SELECT path, hash FROM {table}'))
    return sorted(rows.items())


def _prepare_receipt_views(db):
    for table in ('receipt_views', 'receipt_flat_views'):
        db.execute(f'CREATE TABLE IF NOT EXISTS {table}(path TEXT PRIMARY KEY, hash TEXT NOT NULL)')
    # Preserve ownership from the initial flat-layout implementation, including
    # edited views whose original hash is required for safe recovery.
    for relative, digest in db.execute('SELECT path, hash FROM receipt_views').fetchall():
        if _receipt_view_table(relative) == 'receipt_flat_views':
            db.execute('INSERT OR IGNORE INTO receipt_flat_views VALUES (?,?)', (relative, digest))
            db.execute('DELETE FROM receipt_views WHERE path=?', (relative,))


def is_receipt_view_conflict(item):
    # Both provenance and diagnosis are required. A source conflict must never
    # become writable merely because its name falls under a generated directory.
    return (isinstance(item, dict) and is_receipt_view_source(item.get('source'), proven=True) and
            item.get('reason') in RECEIPT_VIEW_REASONS)


def is_informational_sync_warning(item):
    """True for a warning whose source is indexed: it keeps the sync succeeded and blocks no write.

    Numbered copy, missing-receipt-source, privacy-frontmatter (#963) and unread due date warnings are these."""
    return isinstance(item, dict) and (str(item.get('reason', '')).startswith('possible file sync copy') or
                                       item.get('kind') in ('missing_receipt_source', 'privacy_frontmatter', 'task_date'))


def is_actionable_sync_warning(item):
    """True for sync warnings that excluded or flagged a note/source, excluding info-only and receipt views.

    A privacy_frontmatter warning (#963) is not one: its note is indexed as private and the sync
    stays succeeded, and its path must not reach doctor's sync_warnings or the SessionStart count
    (agent_sync_warnings withholds it everywhere but `sync`)."""
    if not isinstance(item, dict) or is_informational_sync_warning(item):
        return False
    if item.get('kind') == 'receipt_view' or is_receipt_view_conflict(item):
        return False
    return True


def _archive_receipt_view(engine, path, expected_hash, _hash):
    """Durably preserve one proven view in a unique, vault-local archive."""
    relative = path.relative_to(engine.root).as_posix()
    path = engine._path(relative, existing=True)
    raw = path.read_bytes()
    if _hash(raw) != expected_hash:
        raise ValueError('receipt view changed before archive')
    archive_dir = path.parent / '.archive'
    # _path proves all parents, even when the prospective leaf does not exist.
    engine._path((archive_dir / 'probe.md').relative_to(engine.root).as_posix())
    archive_dir.mkdir(parents=True, exist_ok=True)
    engine._path((archive_dir / 'probe.md').relative_to(engine.root).as_posix())
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    fd, filename = tempfile.mkstemp(prefix=path.stem + '-' + stamp + '-', suffix=path.suffix, dir=archive_dir)
    with os.fdopen(fd, 'wb') as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    # A recovered hard link retains the old view inode after the canonical
    # path is replaced. Keep its proven path beside the archive so a rebuilt
    # SQLite state can still recognize it. The archive bytes stay exact.
    identity = engine._source_identity(path)
    aliases = []
    for source in sorted(getattr(engine, 'receipt_view_sources', ())):
        if source == relative:
            continue
        try:
            _, resolved = engine._scan_path(source)
            if engine._source_identity(resolved) == identity:
                aliases.append({'source': source, 'identity': identity})
        except (ValueError, OSError):
            continue
    if aliases:
        sidecar = Path(str(filename) + '.provenance.json')
        provenance = json.dumps({'schema': 1, 'view': relative,
                                 'archive': Path(filename).name,
                                 'sha256': expected_hash, 'aliases': aliases},
                                ensure_ascii=False, sort_keys=True).encode('utf-8')
        if len(provenance) > 65536:
            raise ValueError('receipt view alias provenance exceeds size limit')
        with sidecar.open('xb') as out:
            out.write(provenance)
            out.flush()
            os.fsync(out.fileno())
    # The file fsync does not persist its name, or the newly created .archive
    # entry. Required POSIX directory barriers must succeed before destroying
    # the original. Windows does not expose directory fsync through this API.
    if os.name != 'nt':
        for directory in (archive_dir, path.parent):
            descriptor = os.open(directory, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    # Preserve a concurrent user edit as a conflict; the first bytes remain archived.
    path = engine._path(relative, existing=True)
    if _hash(path.read_bytes()) != expected_hash:
        raise ValueError('receipt view changed after archive')
    return Path(filename)


def archived_receipt_view_aliases(engine, warnings):
    """Recover proven live alias paths from adjacent archive metadata after state loss.

    The sidecar's archive digest is checked before use. A copied vault may
    change inode numbers, so unchanged alias bytes at the recorded path are
    also accepted; unrelated equal-content files at other paths are not.
    """
    aliases = set()
    for root in (engine.root / 'knowledge/v3', engine.root / 'daily/v3', engine.root / 'daily'):
        archive_dir = root / '.archive'
        if archive_dir.is_symlink() or not archive_dir.is_dir():
            continue
        try:
            engine._path((archive_dir / 'probe.md').relative_to(engine.root).as_posix())
        except (ValueError, OSError):
            warnings.append({'source': archive_dir.relative_to(engine.root).as_posix(),
                             'reason': 'receipt view provenance directory unsafe'})
            continue
        for sidecar in sorted(archive_dir.glob('*.md.provenance.json')):
            relative = sidecar.relative_to(engine.root).as_posix()
            try:
                if sidecar.is_symlink() or sidecar.stat().st_size > 65536:
                    raise ValueError('unsafe receipt view provenance')
                engine._path(relative, existing=True)
                data = load_json(sidecar.read_text(encoding='utf-8'))
                archive = sidecar.with_name(sidecar.name[:-len('.provenance.json')])
                if (not isinstance(data, dict) or data.get('schema') != 1 or
                        data.get('archive') != archive.name or
                        not is_receipt_view_source(data.get('view'), proven=True) or
                        Path(data['view']).parent != root.relative_to(engine.root) or
                        not isinstance(data.get('aliases'), list) or archive.is_symlink()):
                    raise ValueError('invalid receipt view provenance')
                engine._path(archive.relative_to(engine.root).as_posix(), existing=True)
                digest = hashlib.sha256()
                with archive.open('rb') as handle:
                    for block in iter(lambda: handle.read(65536), b''):
                        digest.update(block)
                if digest.hexdigest() != data.get('sha256'):
                    raise ValueError('receipt view archive digest mismatch')
                if any(not isinstance(item, dict) or not isinstance(item.get('source'), str)
                       for item in data['aliases']):
                    raise ValueError('invalid receipt view alias')
                for item in data['aliases']:
                    source = item['source']
                    try:
                        _, resolved = engine._scan_path(source)
                        # Inode numbers can be recycled after unlink. Even an
                        # identical recorded identity needs unchanged view bytes.
                        if hashlib.sha256(resolved.read_bytes()).hexdigest() == data['sha256']:
                            aliases.add(source)
                    except (ValueError, OSError):
                        # One missing or unreadable alias must not discard other
                        # live aliases recorded beside the same archived view.
                        continue
            except (ValueError, OSError, UnicodeError, KeyError, TypeError) as exc:
                warnings.append({'source': relative, 'reason': 'receipt view provenance unreadable: ' + str(exc)})
    return aliases


def receipt_day(created_at, zone=None):
    """Local calendar day (YYYY-MM-DD) that names daily/v3 for this stamp; None for an unreadable stamp.

    A stamp keeps the offset it was written with (UTC in receipts up to 3.29.0, #1546); the human-read file
    name follows this machine's local day, the same day beyin_v3_bridge calls "today" (#149).
    """
    instant = _receipt_instant(created_at)
    if instant is None:
        return None
    try:
        return instant.astimezone(zone).date().isoformat()
    except (ValueError, OverflowError, OSError):  # Windows localtime rejects some extreme instants
        return None


def _receipt_alias(event_id):
    return ' '.join(re.sub(r'[\[\]|#^]', ' ', event_id).split())[:80].strip()


def _receipt_link(source, event_id):
    """Wikilink to a receipt, shown by its event_id instead of the hash file name (#514).

    Characters that would end or split an Obsidian link become spaces; an id with nothing
    readable left, or none given for a withheld receipt, keeps the bare link. Obsidian's
    graph still labels the node by the hash file name, which is the receipt's identity.
    """
    alias = _receipt_alias(event_id)
    return f'[[{source}|{alias}]]' if alias else f'[[{source}]]'


def _missing_receipt_link(source, event_id):
    """Plain text for an indexed receipt whose source file is gone, so lint sees no broken link (#899).

    A withheld receipt passes an empty event_id and shows only the hash path, as its wikilink did.
    """
    alias = _receipt_alias(event_id)
    return f'`{source}` ({alias}, file missing on disk)' if alias else f'`{source}` (file missing on disk)'


def _present_receipt_names(engine):
    """Receipt file names on disk for live views; None when the directory cannot be listed.

    An absent or symlinked receipts/ (sync never reads one) has no sources. A transient
    listing error renders links unchecked instead of rewriting every view as missing;
    the receipt scan already reports that directory.
    """
    receipts_dir = engine.root / 'receipts'
    try:
        if receipts_dir.is_symlink() or not receipts_dir.is_dir():
            return set()
        return set(os.listdir(receipts_dir))
    except OSError:
        return None


def _event_refs(event):
    refs = event.get('refs')
    return [ref for ref in refs if isinstance(ref, str)] if isinstance(refs, list) else []


def historical_receipts(state):
    """Receipt sources the V2 migration kept out of the V3 daily views (state/v2-migration.json).

    The marker is written once and only this list is read again. A damaged one raises a
    ValueError that names the file; sync checks it first and leaves the views as they are.
    """
    migration = Path(state) / 'v2-migration.json'
    if not os.path.lexists(migration):
        return set()
    try:
        previous = json.loads(migration.read_bytes().decode('utf-8-sig'))
        historical = previous.get('historical_receipts', []) if isinstance(previous, dict) else None
        if not isinstance(historical, list) or not all(isinstance(item, str) for item in historical):
            raise ValueError('historical_receipts is not a list of paths')
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError('damaged v2-migration.json in the runtime state (' + type(exc).__name__ + ': ' +
                         str(exc)[:160] + '); receipt views left unchanged. Restore it from a backup of the '
                         'state folder; beyin.py doctor names it.') from None
    return set(historical)


def receipt_view_plan(engine, db, warnings):
    """Only paths and warnings are needed before the source scan. Never publish stale evidence."""
    return _receipt_view_contents(engine, db, warnings, plan_only=True)


_VOID_HTML_TAGS = frozenset({'br', 'hr'})
# Markdown shows an escaped '<' as text already (C:\Users\<name>\); '\&lt;' would show as "&lt;".
_BARE_OPEN_TAG = _pattern(r'(?<!\\)((?:\\\\)*)<([a-zA-Z][\w-]*)>')
_CLOSE_TAG = _pattern(r'</([a-zA-Z][\w-]*)\s*>')


def _literal_unclosed_tags(summary):
    """Obsidian treats an unclosed bare <tag> like /<project>/ or <time> as an open HTML tag."""
    parts = re.split(r'(`+)', summary)
    # An unmatched run is literal text, not a code span extending to the end.
    last = {parts[i]: i for i in range(1, len(parts), 2)}
    delimiter = None
    plain_indices = []
    for i, part in enumerate(parts):
        if i % 2:
            if delimiter is None and last[part] > i:
                delimiter = part
            elif delimiter == part:
                delimiter = None
        elif delimiter is None:
            plain_indices.append(i)
    closed = {match.group(1).lower() for i in plain_indices for match in _CLOSE_TAG.finditer(parts[i])}

    def replace(match):
        slashes, tag = match.groups()
        if tag.lower() in _VOID_HTML_TAGS or tag.lower() in closed:
            return match.group(0)
        return f'{slashes}&lt;{tag}&gt;'

    for i in plain_indices:
        parts[i] = _BARE_OPEN_TAG.sub(replace, parts[i])
    return ''.join(parts)


def _receipt_view_contents(engine, db, warnings=None, *, include_human_daily=False, receipt_sources=None,
                           released_format=False, plan_only=False):
    """Render receipts without side effects; include_human_daily is for comparison only.

    released_format reproduces the bytes V3.10-V3.12 wrote (hash-named links, no
    withheld summaries). It only proves ownership of an older view; never write it.
    """
    _hash, _, render = engine.projection_helpers()
    from beyin_v3_preferences import read_daily_layout
    layout = read_daily_layout(engine.root)
    if layout == 'off' and not include_human_daily:
        return {}
    # Comparison can still reproduce a prior view; it never grants write authority.
    tracked = {row[0] for row in receipt_view_rows(db)}
    historical = historical_receipts(engine.state)
    zone = _local_zone()
    grouped = defaultdict(list)
    rows = db.execute('SELECT id, payload FROM receipts ORDER BY id')
    # An ownership proof selects a few linked receipts; skip parsing the rest.
    events = [json.loads(payload) for event_id, payload in rows
              if receipt_sources is None or 'receipts/' + _hash(event_id) + '.md' in receipt_sources]
    # An external-work receipt refers only to itself; its own file going away is no privacy signal.
    hidden = set() if released_format or plan_only else _hidden_ref_sources(
        db, [ref for event in events for ref in _event_refs(event)], engine.root,
        may_be_missing={'receipts/' + _hash(event['event_id']) + '.md' for event in events if external_work_reason(event)})
    protected = {} if released_format or plan_only else protected_receipt_refs(db, events, engine.root, hidden)
    for event in events:
        source = 'receipts/' + _hash(event['event_id']) + '.md'
        if source in historical or not event.get('created_at'):
            continue
        day = receipt_day(event['created_at'], zone)
        if day is None:
            # Never invent a day from the raw text (2026-13-45); the receipt stays in recap's undated count.
            if warnings is not None:
                warnings.append({'source': source, 'reason': 'unreadable receipt created_at; omitted from daily/v3'})
            continue
        withheld = plan_only or event['event_id'] in protected or bool(hidden.intersection(_event_refs(event)))
        summary = WITHHELD_SUMMARY if withheld else event['summary']
        if not released_format and '<' in summary:
            summary = _literal_unclosed_tags(summary)
        # The agent-chosen event id usually names the same work as the summary, so a
        # withheld receipt keeps the bare hash link, as recap shows no event id either.
        grouped[day].append((_receipt_instant(event['created_at']), event['created_at'], source, summary,
                             '' if withheld else event['event_id']))
    desired = {}
    # Ownership checks must reproduce the complete pre-limit view.
    outcomes = deque(maxlen=None if receipt_sources is not None or released_format else OUTCOMES_LIMIT)
    # Only live views check the disk; ownership proofs (receipt_sources) and the released format do not.
    existing_receipts = None
    if not released_format and receipt_sources is None:
        existing_receipts = _present_receipt_names(engine)
    missing_warned = set()
    for day, items in sorted(grouped.items()):
        entries = []
        for _, at, source, summary, event_id in sorted(items):
            filename = source[len('receipts/'):]
            if existing_receipts is not None and filename not in existing_receipts:
                link = _missing_receipt_link(source, event_id)
                if warnings is not None and source not in missing_warned:
                    missing_warned.add(source)
                    warnings.append({
                        'source': source,
                        'kind': 'missing_receipt_source',
                        'reason': 'receipt source file missing on disk; rendered without wikilink',
                    })
            else:
                link = f'[[{source}]]' if released_format else _receipt_link(source, event_id)
            # The stamp exactly as the receipt holds it: every release renders the same bytes, so a synced
            # vault or a rollback never takes this view for a manual edit (#1546).
            entries.append(f'## {at}\n\n{summary}\n\nSource: {link}\n')
            outcomes.append(f'- {day}: {summary}\n  Source: {link}\n')
        relative = f'daily/{day}.md' if layout == 'flat' else f'daily/v3/{day}.md'
        # Omit human notes before sync claims desired paths as view provenance.
        # A human daily must not affect which receipts qualify for the shared index.
        if include_human_daily or layout != 'flat' or not _human_daily(engine, relative, tracked, warnings):
            desired[relative] = render({'generated': True, 'kind': 'receipt-index'}, '# Recorded outcomes\n\nAgent-authored claims, not independently verified facts.\n\n'+'\n'.join(entries))
    if outcomes:
        guide = ''
        if sum(map(len, grouped.values())) > len(outcomes):
            guide = (f'Only the {OUTCOMES_LIMIT} newest receipts are listed. Older receipts remain in `receipts/`; '
                     '`python3 beyin.py recap --since YYYY-MM-DD --until YYYY-MM-DD` lists them by date.\n\n')
        header = '# Outcome source index\n\nThis index links semantic receipts. It is not an automatic knowledge compiler.\n\n'
        desired['knowledge/v3/outcomes.md'] = render(
            {'generated': True, 'kind': 'receipt-index'}, header + guide + ''.join(outcomes))
    return desired


def _human_daily(engine, relative, tracked, warnings=None):
    """Unowned flat notes without receipt-index metadata win, including during recovery."""
    if not relative.startswith('daily/') or relative.startswith('daily/v3/'):
        return False
    try:
        # Path proof must happen even for tracked paths. A symlink or an
        # unreadable human daily is a skipped source, never a failed vault sync.
        path = engine._path(relative)
        if relative in tracked or not path.exists():
            return False
        from beyin_v3_sync import parse
        try:
            metadata = parse(path.read_text(encoding='utf-8'))[0]
            return metadata.get('generated') is not True or metadata.get('kind') != 'receipt-index'
        except (ValueError, UnicodeError):
            return True
    except (ValueError, OSError) as exc:
        issue = {'source': relative, 'reason': str(exc)}
        if warnings is not None and issue not in warnings:
            warnings.append(issue)
        return True


def _durable_receipt_quarantine(engine, db, sources, warnings, persist=True):
    """Keep per-event exclusion evidence beside immutable receipts, across state loss.

    An event id is immutable. A marker hides only that id, not every future
    receipt referring to a human daily that reuses the former view's path.
    Independent, deterministic markers merge across machines without a shared
    read/modify/write manifest. They never authorize writes to a view or note.
    """
    _hash, atomic, _ = engine.projection_helpers()
    try:
        directory = engine._path('receipts')
        names = set(os.listdir(directory)) if directory.exists() else set()
    except (ValueError, OSError) as exc:
        # The first scan might have read all claims before the directory became
        # inaccessible. It is unsafe to expose them without the marker inventory.
        _record_names(db, _PRIVACY_UNAVAILABLE, {'receipts'})
        warnings.append({'source': 'receipts', 'reason': 'receipt quarantine provenance unavailable: ' + str(exc)})
        return False
    _record_names(db, _PRIVACY_UNAVAILABLE, ())
    withheld = _withheld_view_receipts(db)
    durable = True
    checked_marker = False
    events = [json.loads(payload) for payload, in db.execute('SELECT payload FROM receipts')]
    _remember_receipt_head(db, events, rescan=not getattr(engine, '_receipts_unchanged', False))
    _sync_private_refs(engine, db, events, names, warnings, persist)
    for event in events:
        ident, refs = event['event_id'], event.get('refs', [])
        proven = isinstance(refs, list) and any(isinstance(ref, str) and
                     (ref in sources or is_receipt_view_source(ref)) for ref in refs)
        digest = _hash(ident)
        name = digest + RECEIPT_VIEW_RECEIPT_SUFFIX
        if not proven and ident not in withheld and name not in names:
            continue
        # An unreadable marker remains fail-closed for this id alone. Its
        # warning also prevents destroying the remaining live view evidence.
        db.execute('INSERT OR IGNORE INTO receipt_view_receipts VALUES (?)', (ident,))
        relative = 'receipts/' + name
        expected = {'schema': 1, 'kind': 'receipt-view-quarantine', 'event_id_sha256': digest}
        try:
            path = engine._path(relative)
            if name in names or path.exists():
                with path.open('rb') as handle:
                    raw = handle.read(4097)
                data = load_json(raw) if len(raw) <= 4096 else None
                if data != expected or type(data.get('schema')) is not int:
                    raise ValueError('invalid receipt quarantine marker')
            elif persist:
                atomic(path, json.dumps(expected, ensure_ascii=True, sort_keys=True) + '\n')
            checked_marker = True
        except (ValueError, OSError, UnicodeError) as exc:
            warnings.append({'source': relative, 'reason': 'receipt quarantine provenance unavailable: ' + str(exc)})
            durable = False
    # atomic's best-effort directory barrier is insufficient before a view
    # can be unlinked. Batch the required barriers after all markers, including
    # receipts/ itself if created here. Windows has no directory fsync API.
    if persist and checked_marker and os.name != 'nt':
        try:
            for parent in (directory, engine.root):
                descriptor = os.open(parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        except OSError as exc:
            warnings.append({'source': 'receipts', 'reason': 'receipt quarantine provenance not durable: ' + str(exc)})
            durable = False
    return durable


def quarantine_receipt_view_history(engine, db, sources, warnings, *, persist=True):
    """Withhold snapshots through this sync for proven views, without rewriting audit bytes.

    A per-source event cutoff survives view retirement, but does not ban a future
    ordinary note reusing that source or id after projection provenance is gone.
    """
    # Receipt summaries that referred to a claimed view must not become public
    # merely because that view is retired or an ordinary note reuses its path.
    # Canonical view paths are also recognizable from immutable receipt refs
    # after a database reset, when prior tracking rows no longer exist. Flat
    # paths require sources evidence; their names alone also fit human notes.
    db.execute('CREATE TABLE IF NOT EXISTS receipt_view_receipts(id TEXT PRIMARY KEY)')
    durable = _durable_receipt_quarantine(engine, db, sources, warnings, persist)
    if not sources:
        return durable
    db.execute('CREATE TABLE IF NOT EXISTS receipt_view_history('
               'source TEXT PRIMARY KEY, through_sequence INTEGER NOT NULL)')
    sequence = db.execute('SELECT COALESCE(MAX(sequence), 0) FROM events').fetchone()[0]
    db.executemany('INSERT INTO receipt_view_history VALUES (?,?) '
                   'ON CONFLICT(source) DO UPDATE SET through_sequence=excluded.through_sequence '
                   'WHERE receipt_view_history.through_sequence < excluded.through_sequence',
                   [(source, sequence) for source in sorted(sources)])
    return durable


def _adopt_stale_receipt_views(engine, db, desired, _hash):
    """Recover stale ownership without calling possibly edited bytes engine-authored."""
    discovered = dict(getattr(engine, 'discovered_receipt_views', {}))
    tracked = {row[0] for row in receipt_view_rows(db)}
    # A state built by the original flat-layout code may already have saved
    # its orphan as an alias. Such paths bypass _scan's metadata parsing; prove
    # the header here as well, without treating all alias paths as owned views.
    for relative in getattr(engine, 'receipt_view_sources', ()):
        if (relative in desired or relative in tracked or relative in discovered or
                not is_receipt_view_source(relative, proven=True)):
            continue
        try:
            from beyin_v3_sync import parse
            raw = engine._path(relative, existing=True).read_bytes()
            metadata = parse(raw.decode('utf-8'))[0]
            if metadata.get('generated') is True and metadata.get('kind') == 'receipt-index':
                discovered[relative] = _hash(raw)
        except (ValueError, OSError, UnicodeError):
            continue  # the scan already reported unsafe paths; no new ownership
    from beyin_v3_preferences import read_daily_layout
    layout_off = read_daily_layout(engine.root) == 'off' if discovered else False
    comparison_views = None
    for relative, observed_hash in discovered.items():
        if relative in desired:
            continue
        # Metadata proves an orphan belongs to receipt projections; it does
        # not prove its present bytes were never edited. Only an exact match
        # to the opposite layout's deterministic output permits clean removal.
        alternate = ('daily/' + relative[len('daily/v3/'):] if relative.startswith('daily/v3/')
                     else 'daily/v3/' + relative[len('daily/'):] if relative.startswith('daily/') else None)
        expected = desired.get(alternate)
        if expected is None and alternate is not None and not layout_off:
            # A human-owned target is absent from the write plan, but its
            # deterministic receipt bytes can still prove the old view unchanged.
            if comparison_views is None:
                comparison_views = _receipt_view_contents(engine, db, include_human_daily=True)
            expected = comparison_views.get(alternate)
        # Both the legacy raw render and the LF projection are deterministic.
        # Compare the observed raw hash; normalizing unknown bytes grants no ownership.
        owned_hash = observed_hash if expected is not None and observed_hash in (
            _hash(expected), _hash(_receipt_lf(expected))) else ''
        db.execute(f'INSERT OR IGNORE INTO {_receipt_view_table(relative)} VALUES (?,?)', (relative, owned_hash))


def _receipt_view_matches(engine, db, relative, raw, tracked, _hash):
    """Prove newline-only drift against the last raw hash, including legacy mixed EOLs.

    Links only select a candidate. Neither links nor generated metadata grant
    ownership: its complete deterministic bytes must still match the saved hash.
    A view saved by a released engine (V3.10-V3.12) is rebuilt in that format,
    then replaced with the current one. Missing receipts, changed timezone or
    another rendering, and unknown history fail closed.
    """
    if not tracked:
        return False
    normalized = _receipt_lf(raw)
    if _hash(normalized) == tracked:
        return True  # The previous writer used LF throughout.
    sources = {item.decode('ascii') for item in re.findall(
        rb'\[\[(receipts/[0-9a-f]{64}\.md)(?:\||\]\])', raw)}
    if not sources:
        return False
    alternate = None
    if relative.startswith('daily/'):
        alternate = ('daily/' + relative[len('daily/v3/'):] if relative.startswith('daily/v3/')
                     else 'daily/v3/' + relative[len('daily/'):])
    for released_format in (False, True):
        candidates = _receipt_view_contents(engine, db, include_human_daily=True, receipt_sources=sources,
                                            released_format=released_format)
        candidate = candidates.get(relative)
        if candidate is None and alternate is not None:
            candidate = candidates.get(alternate)
        if (candidate is not None and _hash(candidate) == tracked and
                normalized == _receipt_lf(candidate.encode('utf-8'))):
            return True
    return False


def follow_relinked_views(engine, db, relinked):
    """Keep owning a view in which an editor updated the same note links as in its receipts.

    relinked maps a receipt source to its (old, new) summary. Undoing those updates must give
    exactly the bytes this engine wrote; a view with any other edit stays a conflict.
    """
    _hash, _, _ = engine.projection_helpers()
    for relative, tracked in receipt_view_rows(db):
        try:
            raw = engine._path(relative, existing=True).read_bytes()
        except (ValueError, OSError):
            continue  # the projection reports it
        written = raw
        for source in re.findall(rb'\[\[(receipts/[0-9a-f]{64}\.md)(?:\||\]\])', raw):
            if source.decode('ascii') in relinked:
                # A summary read from a CRLF receipt keeps its final CR (_receipt_event); no text follows from it.
                old, new = (_receipt_lf(_literal_unclosed_tags(summary.removesuffix('\r'))).encode('utf-8')
                            for summary in relinked[source.decode('ascii')])
                written = written.replace(new, old)
        if written != raw and _hash(written) == tracked:
            db.execute(f'UPDATE {_receipt_view_table(relative)} SET hash=? WHERE path=?', (_hash(raw), relative))


def project_receipts(engine, db, warnings=None, recover_views=False, recovered=None, desired=None,
                     allow_view_writes=True):
    _hash, atomic, _ = engine.projection_helpers()
    _record_excluded_dirs(engine, db)
    _record_unreadable_sources(engine, db)
    _prepare_receipt_views(db)
    if not allow_view_writes:
        # Indexing and context gates can still commit. Keep the last live
        # provenance until the marker can be saved, then retry on the next sync.
        refresh_gaps(engine, db)
        return []
    if desired is None:
        desired = _receipt_view_contents(engine, db, warnings)
    _adopt_stale_receipt_views(engine, db, desired, _hash)
    conflicts = []
    tracked_views = dict(receipt_view_rows(db))
    for relative, content in desired.items():
        # A note may have appeared since the desired view plan was built.
        if _human_daily(engine, relative, tracked_views, warnings):
            continue
        # Keep the renderer's legacy bytes for exact provenance reconstruction;
        # only the generated output is canonicalized, never receipt sources or rows.
        content = _receipt_lf(content)
        path = engine._path(relative)
        raw = path.read_bytes() if path.exists() else None
        old = _hash(raw) if raw is not None else None
        desired_hash = _hash(content)
        tracked = tracked_views.get(relative)
        if (old != desired_hash and old is not None and old != tracked and
                _receipt_lf(raw) != _receipt_lf(content.encode('utf-8')) and
                not _receipt_view_matches(engine, db, relative, raw, tracked, _hash)):
            if recover_views:
                try:
                    archive_path = _archive_receipt_view(engine, path, old, _hash)
                    atomic(path, content, before_replace=lambda: _still(path, old, _hash))  # the archive holds only `old`
                except (OSError, ValueError):
                    conflicts.append({'source': relative, 'reason': 'receipt view recovery failed; preserved'})
                    continue
                db.execute(f'INSERT OR REPLACE INTO {_receipt_view_table(relative)} VALUES (?,?)', (relative, desired_hash))
                if recovered is not None:
                    recovered.append({'source': relative, 'archive': archive_path.relative_to(engine.root).as_posix(),
                                      'status': 'recovered'})
                continue
            reason = 'manual receipt view edit preserved' if tracked is not None else 'untracked receipt view preserved'
            conflicts.append({'source': relative, 'reason': reason})
            continue
        if old != desired_hash:
            # Recheck immediately before atomic replacement; remote writers still require reconciliation.
            def unchanged():
                if (_hash(path.read_bytes()) if path.exists() else None) != old:
                    raise ValueError('receipt view changed during projection')
            try:
                atomic(path, content, before_replace=unchanged)
            except ValueError as exc:
                conflicts.append({'source': relative, 'reason': str(exc)})
                continue
        if tracked != desired_hash:
            db.execute(f'INSERT OR REPLACE INTO {_receipt_view_table(relative)} VALUES (?,?)', (relative, desired_hash))
    conflicts.extend(_retire_stale_views(engine, db, desired, _hash, recover_views=recover_views, recovered=recovered))
    refresh_gaps(engine, db)
    return conflicts


def _still(path, digest, _hash):
    if _hash(path.read_bytes()) != digest:
        raise ValueError('receipt view changed during projection')


def _retire_stale_views(engine, db, desired, _hash, recover_views=False, recovered=None):
    """Remove views this state wrote that are no longer projected, e.g. a UTC-named daily/v3 file after #149.

    Only a file whose bytes still match the hash recorded when it was written is removed; an edited
    file is never touched and stays a visible conflict until the person moves or deletes it.
    """
    conflicts = []
    for relative, tracked in receipt_view_rows(db):
        if relative in desired:
            continue
        if not is_receipt_view_source(relative, proven=True):
            conflicts.append({'source': relative, 'reason': 'unexpected receipt view path; preserved'})
            continue
        try:
            path = engine._path(relative)
            raw = path.read_bytes() if path.is_file() else None
            current = _hash(raw) if raw is not None else None
        except (ValueError, OSError):
            conflicts.append({'source': relative, 'reason': 'stale receipt view unreadable; preserved'})
            continue
        if current is None and not path.exists():
            db.execute(f'DELETE FROM {_receipt_view_table(relative)} WHERE path=?', (relative,))
            continue
        if current != tracked and (raw is None or not _receipt_view_matches(engine, db, relative, raw, tracked, _hash)):
            if recover_views:
                try:
                    archive_path = _archive_receipt_view(engine, path, current, _hash)
                    remove_file(path, recheck=lambda: _still(path, current, _hash))
                except (OSError, ValueError):
                    conflicts.append({'source': relative, 'reason': 'receipt view recovery failed; preserved'})
                    continue
                db.execute(f'DELETE FROM {_receipt_view_table(relative)} WHERE path=?', (relative,))
                if recovered is not None:
                    recovered.append({'source': relative, 'archive': archive_path.relative_to(engine.root).as_posix(),
                                      'status': 'archived_and_retired'})
                continue
            conflicts.append({'source': relative, 'reason': 'manual receipt view edit preserved; view no longer generated'})
            continue
        try:
            _still(path, current, _hash)
            remove_file(path, recheck=lambda: _still(path, current, _hash))
        except FileNotFoundError:
            pass
        except ValueError as exc:
            conflicts.append({'source': relative, 'reason': str(exc)})
            continue
        except OSError:
            conflicts.append({'source': relative, 'reason': 'stale receipt view could not be removed'})
            continue
        db.execute(f'DELETE FROM {_receipt_view_table(relative)} WHERE path=?', (relative,))
    return conflicts


# Timestamp grammar accepted in distillation `updated` / `modified` metadata.
_FRONTMATTER_UPDATED_VALUE = _pattern(
    r'([0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?'
    r'(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?)?)'
    # Don't salvage a shorter date/time prefix from an invalid timestamp.
    r'(?![0-9T:.+\-]| [0-9])'
)
_FRONTMATTER_CLOSE_BYTES = re.compile(rb'\r?\n---[ \t]*(?:\r?\n|\Z)')
_FRONTMATTER_DISTILL_LINE = re.compile(r'(generated|updated|modified):[ \t]*(.*)')


# Agent concepts live in knowledge/; the official template keeps human-curated notes in 500-Knowledge/.
# The Stop hook imports these, so its reminder and doctor count the same notes.
DISTILLATION_ROOTS = ('knowledge/', '🧠 500-Knowledge/', '500-Knowledge/')
# Generated views and the V2 compiler seeds change without any agent distilling.
NOT_DISTILLATION = ('knowledge/v3/', 'knowledge/index.md', 'knowledge/log.md')


def is_distillation_path_excluded(relative):
    """Exclude receipt views, legacy index seeds and `beyin.py moc` maps from knowledge counts."""
    folded = relative.casefold()
    return folded.endswith('/moc.md') or any(folded.startswith(item) if item.endswith('/') else folded == item
                                             for item in NOT_DISTILLATION)


def is_distilled_note(relative):
    relative = relative.replace('\\', '/')
    # A .MD note is read by sync (scan_skips_file folds the case), so it is distilled knowledge too;
    # an old INDEX.MD or LOG.MD seed stays a seed.
    folded = relative.casefold()
    return (relative.startswith(DISTILLATION_ROOTS) and folded.endswith('.md') and
            not is_distillation_path_excluded(relative))


def _note_frontmatter(path):
    """Frontmatter text of a note ('' without a closed one); raises OSError."""
    with path.open('rb') as handle:  # frontmatter only; a whole (possibly evicted) note is never read
        raw = handle.read(4096)
        stripped = raw.removeprefix(b'\xef\xbb\xbf')
        # A header longer than that is read until a full closing `---` line, doubling up to 2 MiB.
        while (re.match(rb'---[ \t]*\r?\n', stripped)
               and _FRONTMATTER_CLOSE_BYTES.search(stripped, 3) is None
               and len(raw) < 1024 * 1024 and (more := handle.read(len(raw)))):
            raw += more
            stripped = raw.removeprefix(b'\xef\xbb\xbf')
    from beyin_v3_hygiene import note_text
    head = note_text(raw)
    lines = head.splitlines(keepends=True)
    if not lines or lines[0].strip() != '---':
        return ''
    end = next((idx for idx in range(1, len(lines)) if lines[idx].strip() == '---'), None)
    if end is None:
        return ''
    return '\n' + ''.join(lines[1:end]).rstrip('\r\n')


def _parse_distillation_frontmatter(frontmatter):
    """Parse (is_generated, updated_iso) from extracted frontmatter using sync's parser.

    Falls back to top-level YAML `generated`/`updated`/`modified` lines when an unrelated
    property uses syntax sync rejects, without matching comments, nested keys, quoted values,
    or `=` syntax.
    """
    if not frontmatter or not frontmatter.strip():
        return False, None
    from beyin_v3_sync import _parse_frontmatter, _parse_yaml_value
    meta = None
    try:
        meta, _, _, _ = _parse_frontmatter('---\n' + frontmatter.strip('\r\n') + '\n---\n')
    except (ValueError, RecursionError):
        if not frontmatter.lstrip().startswith('{'):
            fallback = {}
            for line in frontmatter.splitlines():
                match = _FRONTMATTER_DISTILL_LINE.fullmatch(line)
                if not match or match[1] in fallback:
                    continue
                try:
                    fallback[match[1]] = _parse_yaml_value(match[2])
                except (ValueError, RecursionError):
                    continue
            meta = fallback
    if not isinstance(meta, dict):
        return False, None
    generated = meta.get('generated') is True
    updated = None
    for key in ('updated', 'modified'):
        value = meta.get(key)
        if isinstance(value, str):
            match = _FRONTMATTER_UPDATED_VALUE.fullmatch(value.strip())
            if match:
                updated = match.group(1)
                break
    return generated, updated


def is_distillation(vault, relative):
    """A distilled note whose frontmatter does not mark it generated: doctor and the Stop hook agree."""
    if not is_distilled_note(relative):
        return False
    try:
        generated, _ = _parse_distillation_frontmatter(_note_frontmatter(Path(vault) / relative))
        return not generated
    except OSError:
        return False


def knowledge_freshness(vault, db, now=None):
    """Diagnose knowledge distillation recency, with no receipts when no index exists."""
    if now is None:
        now = time.time()
    from beyin_v3_hygiene import sensitive_source
    vault = Path(vault)
    latest_mtime = None
    latest_source = latest_header = None

    for root in DISTILLATION_ROOTS:
        knowledge_dir = vault / root
        if not knowledge_dir.is_dir():
            continue
        for path in sorted(knowledge_dir.rglob('*')):  # '*.md' is case-sensitive on Linux; is_distilled_note filters
            if path.is_symlink() or not path.is_file():
                continue
            try:
                relative = path.relative_to(vault).as_posix()
            except ValueError:
                continue
            if not is_distilled_note(relative):
                continue
            try:
                mtime = path.stat().st_mtime
                frontmatter = _note_frontmatter(path)
            except OSError:
                continue
            generated, updated = _parse_distillation_frontmatter(frontmatter)
            if generated:
                continue
            # git checkout, clone and iCloud restore reset mtime; a recorded updated/modified date wins.
            # A bare date keeps the same-day mtime, so receipts earlier that day do not count as later.
            if updated and not (len(updated) == 10 and datetime.fromtimestamp(mtime).date().isoformat() == updated):
                try:
                    # Z or an offset fixes the instant; a bare time stays local wall time, as before.
                    mtime = datetime.fromisoformat(updated.replace(' ', 'T').replace('Z', '+00:00')).timestamp()
                except (ValueError, OverflowError, OSError):
                    pass
            if latest_mtime is None or mtime > latest_mtime:
                latest_mtime = mtime
                latest_source, latest_header = relative, frontmatter

    if latest_header:
        from beyin_v3_hygiene import private_note
        if private_note('---' + latest_header + '\n---\n'):
            latest_source = None  # the date is enough; doctor does not name a private note

    total_receipts = 0
    receipts_since = 0
    # A store error propagates: doctor reports "unavailable" instead of a silent zero.
    receipts = db.execute('SELECT payload FROM receipts') if db is not None else ()
    for (payload,) in receipts:
        try:
            receipt = json.loads(payload)
            created = datetime.fromisoformat(receipt['created_at']).timestamp()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        total_receipts += 1
        if latest_mtime is None or created >= latest_mtime:
            receipts_since += 1

    days_ago = max(0, int((now - latest_mtime) / 86400)) if latest_mtime is not None else None

    return {
        'last_distilled_at': latest_mtime,
        'days_ago': days_ago,
        'receipts_since': receipts_since,
        'total_receipts': total_receipts,
        # doctor says these folders are skipped, so it dates such a note without naming it.
        'latest_source': None if sensitive_source(latest_source) else latest_source,
    }


def missing_receipt_refs(vault, db):
    """How many receipt refs name a file that is no longer there (#1740). Counts only, for doctor.

    A receipt never changes, so a note that was renamed, moved or deleted leaves its old path in it.
    With the note its visibility is gone too: the path may be a private one, so none is reported.
    A source the last sync indexed is not looked up again; every other path costs one stat."""
    indexed = {source for source, in db.execute('SELECT source FROM markdown_sources')}
    looked_up = {}
    total = missing = affected = 0
    for payload, in db.execute('SELECT payload FROM receipts'):
        try:
            event = json.loads(payload)
            refs = [] if external_work_reason(event) else _event_refs(event)
        except (ValueError, AttributeError):
            continue
        for ref in refs:
            if ref not in indexed and ref not in looked_up:
                looked_up[ref] = _vault_path_missing(vault, ref)
        gone = sum(looked_up.get(ref, False) for ref in refs)
        total, missing, affected = total + len(refs), missing + gone, affected + bool(gone)
    return {'refs': total, 'missing': missing, 'receipts': affected}


def _vault_path_missing(vault, relative):
    """Only a path the system says is absent; one that cannot be checked is not called missing."""
    relative = relative.replace('\\', '/')
    if relative.startswith('/') or os.path.splitdrive(relative)[0] or '..' in relative.split('/'):
        return False
    try:
        os.stat(os.path.join(vault, relative))
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        pass
    return False


def _fold_tr(text):
    return (unicodedata.normalize('NFC', text).replace('\u0130', 'i').replace('I', 'i').lower()
            .replace('\u0307', '').translate(str.maketrans('ıüşğöç', 'iusgoc')))


# Only the V2 wording that hands knowledge/ to the compiler. Bare "compiler",
# "derleyici" or "dokunma" also matched V3 rules such as "notlara dokunmadan önce".
_V2_COMPILER_RULE = _pattern(r'derleyici\s+(?:yonetir|yazar|gunceller)|elle\s+duzenlemeyin|'
                               r'managed\s+by\s+the\s+compiler|compiler[- ]managed')


def check_instruction_conflicts(vault):
    """Detect contradictory V2 compiler instructions outside the managed V3 block."""
    vault = Path(vault)
    conflicts = []
    START = "<!-- beyin-v3:start -->"
    END = "<!-- beyin-v3:end -->"
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = vault / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
            outside = re.sub(r"\n*" + re.escape(START) + r".*?" + re.escape(END), "", text, flags=re.S)
            for line in outside.splitlines():
                line_str = line.strip()
                folded = _fold_tr(line_str)
                if 'knowledge' in folded and _V2_COMPILER_RULE.search(folded):
                    conflicts.append({
                        'file': name,
                        'snippet': line_str[:120],
                        'reason': 'legacy_v2_compiler_instruction'
                    })
                    break
        except Exception:
            pass
    return conflicts
