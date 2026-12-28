"""Deterministic receipt indexes; never rewrite existing human daily/knowledge."""
from collections import defaultdict, deque
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import functools
import hashlib
from itertools import chain, islice
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import unicodedata
import math

from beyin_v3 import (RECEIPT_CLIENTS, REJECTED_AT, RETIRED_STATUSES, _receipt_lf, _rejected_inference,
                      _status_word, _untrusted, _path_redirected, effective_visibility, inside_nested_checkout)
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


EXCLUDED_DIRS_ROW = 'index_excluded_dirs'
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
    """Record exclusions with the index they apply to, even if index.json later changes."""
    _record_names(db, EXCLUDED_DIRS_ROW, getattr(engine, 'excluded_dir_keys', None))
    _record_names(db, EXCLUDED_ROOT_DIRS_ROW, getattr(engine, 'excluded_root_dir_keys', None))


def _record_unreadable_sources(engine, db):
    """An unreadable private note must keep withholding its receipts after its record disappears."""
    _record_names(db, UNREADABLE_SOURCES_ROW, getattr(engine, 'unreadable_sources', None))


def _names_value(names):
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


def _excluded_keys(db):
    return _stored_names(db, EXCLUDED_DIRS_ROW), _stored_names(db, EXCLUDED_ROOT_DIRS_ROW)


def _ref_key(ref):
    from beyin_v3_index import dir_key
    return dir_key(ref.replace('\\', '/'))


def _indexed_rows(db, sources):
    sql = 'SELECT m.source, r.payload FROM markdown_sources m JOIN records r ON r.id=m.id WHERE m.source IN '
    return db.execute(sql + '(' + ','.join('?' * len(sources)) + ')', sources).fetchall()


def _hidden_ref_sources(db, refs, vault=None, *, unresolved=None, may_be_missing=(), private=None, indexed_hashes=None):
    """Withhold unsafe refs. Only external self-references may be missing from both index and disk."""
    refs = sorted(set(refs))
    from beyin_v3_hygiene import sensitive_source
    from beyin_v3_index import path_excluded
    hidden = {ref for ref in refs if sensitive_source(ref)}
    if vault is not None:
        root = Path(vault).resolve()
        def outside(target):
            return not target.is_relative_to(root) or inside_nested_checkout(root, target)
        folder_outside = functools.lru_cache(maxsize=None)(lambda name: outside((root / name).resolve() / 'a.md'))
        for ref in refs:
            try:
                # Many notes, few folders. A link, a missing file and an unusual name are resolved in full.
                folder, _, name = ref.rpartition('/')
                plain = ref[:1] != '/' and re.fullmatch(r'[^\\:]*[^\\:. ]', name) and not _path_redirected(f'{root}/{ref}')
                if folder_outside(folder) if plain else outside((root / ref).resolve()):
                    hidden.add(ref)
            except (OSError, RuntimeError, ValueError):
                hidden.add(ref)
    # Both unreadable sources and retired view aliases may have lost their index rows.
    unsafe = {_ref_key(name) for name in _stored_names(db, UNREADABLE_SOURCES_ROW)}
    with suppress(sqlite3.OperationalError):
        row = db.execute('SELECT value FROM metadata WHERE key=?', (RECEIPT_VIEW_SOURCES_ROW,)).fetchone()
        if row:
            unsafe.update(_ref_key(name) for name in json.loads(row[0]))
    excluded = _excluded_keys(db)
    if unsafe:
        hidden.update(ref for ref in refs if _ref_key(ref) in unsafe)
    if any(excluded):
        hidden.update(ref for ref in refs if path_excluded(ref, *excluded))
    indexed = set()
    for start in range(0, len(refs), 500):
        chunk = refs[start:start + 500]
        try:
            rows = _indexed_rows(db, chunk)
        except sqlite3.OperationalError:  # a bare receipts-only database has no source index
            break
        # Old receipts may spell the same file differently; only refs without an exact match pay for the fold.
        aliases = defaultdict(set)
        for ref in set(chunk) - {source for source, _ in rows} - hidden:
            aliases[_ref_key(ref)].add(ref)
        if aliases:
            # Folded in Python, not with a registered SQL function: SQLite refuses to create
            # one while a caller still has a statement open on this connection.
            matched = [source for (source,) in db.execute('SELECT source FROM markdown_sources')
                       if _ref_key(source) in aliases]
            for begin in range(0, len(matched), 500):
                for source, payload in _indexed_rows(db, matched[begin:begin + 500]):
                    rows.extend((ref, payload) for ref in aliases[_ref_key(source)])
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
        gone = {ref for ref in refs if ref not in hidden and ref not in indexed and ref not in may_be_missing
                and not _plain_vault_file(root, ref)}
        hidden.update(gone)
        if unresolved is not None:
            unresolved.update(gone)
    return hidden


def _plain_vault_file(root, relative):
    from beyin_v3 import _path_redirected
    relative = Path(relative)
    if not relative.parts or relative.anchor or '..' in relative.parts:
        return False
    try:
        for part in relative.parts:
            root = root / part
            if _path_redirected(root):
                return False
        return root.is_file()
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
    """Publication needs an explicit id and unchanged contents. A default id is derived from the path, so a
    replacement has the same one: never treat that as proof, even if both documents have an empty body."""
    ident = record.get('id')
    if (not isinstance(ident, str) or not ident or re.fullmatch(r'md-[0-9a-f]{24}', ident) or _untrusted(record)
            or effective_visibility(record) not in ('private', 'public')):
        return '-'
    stable = {k: v for k, v in record.items() if k not in ('visibility', 'revision', 'source_sha256')}
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def _past_private_refs(db, refs, *, bounded=False):
    """Retired snapshots can identify a private source moved before the upgrade."""
    aliases, private = defaultdict(set), {}
    for ref in refs:
        aliases[_ref_key(ref)].add(ref)
    if not aliases:
        return {}
    where = (" FROM events e WHERE e.event_type='delete' OR EXISTS "
             "(SELECT 1 FROM events n WHERE n.record_id=e.record_id AND n.sequence>e.sequence)")
    query = 'SELECT record' + where
    if bounded:
        query = 'SELECT CASE WHEN length(CAST(record AS BLOB))<=262144 THEN record END' + where + ' LIMIT 65'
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
        matches = aliases.get(_ref_key(row['source']))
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
        # A note under an excluded directory has no row or history; the exclusion is the evidence.
        from beyin_v3_index import dir_key, path_excluded
        excluded = _excluded_keys(db)
        unreadable = {dir_key(path) for path in _stored_names(db, UNREADABLE_SOURCES_ROW)}
        for ref in refs:
            if dir_key(ref) in unreadable or path_excluded(ref, *excluded):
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
        # Never let a replacement publish an earlier owner’s receipt.
        original = json.loads(origins[digest]) if origins.get(digest) not in (None, '{}') else {}
        for index, ref in enumerate(_event_refs(event)):
            # On a new machine the original marker outranks the current occupant of the path.
            if ref in private and not (digest in imported and (digest, index) in markers):
                rows.append((digest, index, original.get(str(index), private[ref])))
    db.executemany('INSERT OR IGNORE INTO receipt_private_refs VALUES (?,?,?)', rows)


def _origin_table(db):
    db.execute('CREATE TABLE IF NOT EXISTS receipt_ref_origins(digest TEXT PRIMARY KEY, proofs TEXT NOT NULL)')


def prepare_receipt_privacy(db):
    # A rollback can add unprotected receipts even after the first upgrade.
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
        if (proof is not None and f'{digest}:{index}' not in retry and (digest, index) in markers and
                getattr(engine, '_receipts_unchanged', False)):
            continue
        try:
            saved = private_ref_marker(engine, digest, index, None if proof == '?' else proof, persist=persist)
        except (ValueError, OSError, UnicodeError):
            warnings.append({'source': f'receipts/{digest}.md.private-{index}.json',
                             'reason': 'private receipt provenance unavailable'})
            # Preserve known identities. Unknown ones stay blocked across retries.
            # Do not overwrite a valid identity on a temporary read failure.
            # Keep a new device fail-closed even if the marker later disappears.
            failed.add(f'{digest}:{index}')
            if proof is None:
                db.execute('INSERT INTO receipt_private_refs VALUES (?,?,?)', (digest, index, '?'))
            continue
        if proof != saved:
            # Conflicting identities never grant publication.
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
    if verified is None:
        path = Path(vault) / ref
        try:
            size = path.stat().st_size
            if size > 16 * 1024 * 1024:
                return None
            with path.open('rb') as stream:
                digest = hashlib.sha256(stream.read(size + 1)).hexdigest()
        except OSError:
            return None
    else:
        digest = verified.get(ref)
    # Only hashes survive the opening's bounded read, never whole source bodies.
    if not digest or digest != record.get('source_sha256'):
        return None
    return _publication_identity(record)


def _before_migration(db, batch, vault, blocked, history):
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
    # The last sync could not read this receipt as its row has it: its file may ask for privacy now.
    for name in _stored_names(db, UNREADABLE_SOURCES_ROW):
        if event := by_hash.get(name.removeprefix('receipts/').removesuffix('.md')):
            blocked[event['event_id']].update(_event_refs(event))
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


EXTERNAL_REASON_PREFIX = 'Kasa dışı iş gerekçesi: '


def external_work_reason(event):
    """Portable external declaration: the sole legacy ref is this receipt itself."""
    ident, summary = event.get('event_id'), event.get('summary')
    if (not isinstance(ident, str) or not isinstance(summary, str)
            or event.get('refs') != ['receipts/' + hashlib.sha256(ident.encode()).hexdigest() + '.md']):
        return None
    first, separator, _ = summary.replace('\r\n', '\n').partition('\n\n')
    if separator and first.startswith(EXTERNAL_REASON_PREFIX):
        return first[len(EXTERNAL_REASON_PREFIX):].strip() or None
    return None


def render_receipt(event):
    metadata = {'kind': 'receipt', 'event_id': event['event_id'], 'harness': event['harness']}
    # Stored as manual + client (#385): 3.12.0 and older reject an unknown `harness` in a receipt source but
    # ignore `client`, so their sync still works after a rollback.
    if event['harness'] in RECEIPT_CLIENTS:  # Older readers recognize these receipts as manual.
        metadata.update(harness='manual', client=event['harness'])
    elif isinstance(event.get('client'), str):
        metadata['client'] = event['client']
    metadata.update(refs=event['refs'], visibility='internal')
    for field in ('links', 'created_at', 'session'):
        if event.get(field):
            metadata[field] = event[field]
    return render(metadata, event['summary'] + '\n')


def private_sources(records):
    return {record.get('source') for record in records if effective_visibility(record) not in ('public', 'internal')}


def bounded_rows(records, **lists):
    """Doctor counts private notes but lists only the first 20 visible rows."""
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
    """Due and malformed review dates of active notes. Compare calendar dates, ignoring time and offset."""
    today = today or datetime.now().date()
    with store._connect() as db:
        # Match the partial index on records_dates.
        # _json() writes compact keys, so every record that sets the field contains this text.
        # Written as in sync's index records_dates; any other spelling reads the whole table.
        records = [json.loads(row[0]) for row in db.execute(
            """SELECT payload FROM records WHERE instr(payload, '"review_at":') > 0 ORDER BY id""")]
    # Triage reads without a sync first: never advertise stale or private indexed metadata.
    # Doctor keeps the view of the index, with private notes counted but not named.
    stale_count = 0
    if source_verified:
        records, stale_count = store._eligible(records=records)
    due, invalid = [], []
    superseded = None
    for record in records:
        value = record.get('review_at')
        if value is None or isinstance(value, str) and re.fullmatch(r'(?:\{\{[^{}\n]*\}\})?', value.strip()):
            continue
        if _rejected_inference(record) or _status_word(record) in RETIRED_STATUSES:
            continue
        if superseded is None:
            superseded = store._superseded_ids()
        if record.get('id') in superseded:
            continue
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
            with open(path, 'rb', buffering=8192) as handle:
                raw = handle.read(size + 1)
            remaining -= len(raw)
            return len(raw) == size and hashlib.sha256(raw).hexdigest() == expected
        except (OSError, ValueError):
            return False

    # An edited receipt header may further restrict the indexed claim.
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
            with open(path, 'rb', buffering=8192) as handle:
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
    """Newest first. A stamp over a day ahead came from a wrong clock and sorts last, or that receipt would
    stay the latest one until its date."""
    if (isinstance(event, dict) and isinstance(event.get('event_id'), str)
            and isinstance(event.get('summary'), str)):
        instant = _receipt_instant(event.get('created_at'))
        if instant is not None:
            return instant.timestamp() <= time.time() + 86400, instant, event['event_id']


def _head_locator(rowid, payload, tail):
    # Another row after VACUUM, or a locator from before an append, must not match.
    digest = hashlib.sha256(f'{rowid}:{tail}:'.encode())
    digest.update(payload.encode())
    return f'{rowid}:{digest.hexdigest()}'


def _remember_receipt_head(db, events, *, rescan):
    """An ordering hint, never permission. Old clients also invalidate it on every mutation."""
    present = _head_triggers_present(db)
    if present and not rescan and db.execute('SELECT 1 FROM metadata WHERE key=?', (_HEAD_KEY,)).fetchone():
        return
    db.execute('DELETE FROM metadata WHERE key=?', (_HEAD_KEY,))
    for action in () if present else _HEAD_TRIGGERS:
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS invalidate_receipt_head_{action}
                          AFTER {action} ON receipts BEGIN
                          DELETE FROM metadata WHERE key='{_HEAD_KEY}'; END""")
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

    payload = _head_payload(db) if use_head else None
    first = candidate(payload) if payload is not None else None
    if first and first[0]:
        yield first
    else:
        first = None

    from heapq import nlargest

    remaining = (candidate(row[0]) for row in db.execute('SELECT payload FROM receipts'))
    items = (item for item in remaining if item and (not first or item[2] != first[2]))
    yield from nlargest(LATEST_RECEIPT_CANDIDATES - bool(first), items, key=lambda item: item[:3])


def latest_receipts(db, vault, sessions=None, *, current=None):
    """Yield newest first by the receipt's own stamp, never the file mtime that a git pull or a sync client
    rewrites (#112). Any hidden source withholds the entire claim, including the summary."""
    vault = Path(vault)
    withheld = _withheld_view_receipts(db)
    ordered = _ordered_receipts(db, sessions, withheld, use_head=current is not None)
    refs_left, batch_size = LATEST_RECEIPT_REFS, 1
    while refs_left > 0 and (batch := list(islice(ordered, batch_size))):
        readable = []
        for index, (*_, ident, event) in enumerate(batch):
            source = 'receipts/' + hashlib.sha256(ident.encode()).hexdigest() + '.md'
            refs = _event_refs(event)
            if len(refs) + 1 > refs_left:
                refs_left = 0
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
                # Discard decisions made for later candidates: privacy can change across a yield.
                if index + 1 < len(batch):
                    ordered = chain(batch[index + 1:], ordered)
                batch_size = 1
                yield source, event
                break
        else:
            batch_size = 64


def recent_receipts(db, days=7, limit=20, today=None, vault=None, since=None, until=None, *,
                    source_allowed=None, include_session=False, evidence_status=None):
    """Recap the last UTC days or an inclusive range of local dates and exact instants."""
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
            stamp = _receipt_instant(event.get('created_at')) if isinstance(event, dict) else None
            day = stamp.astimezone(zone).date() if ranged and stamp else None
        except (ValueError, TypeError, OverflowError, OSError):
            stamp = None
        if stamp is None:
            # No local day exists for this instant (Windows localtime rejects some); never invent one.
            undated += source_allowed is None or source_allowed(source)
            continue
        if ranged:
            if since is not None and since > (stamp if isinstance(since, datetime) else day):
                continue
            if until < (stamp if isinstance(until, datetime) else day):
                continue
        elif not start <= stamp.date() <= today:
            continue
        ident = event.get('event_id')
        if not isinstance(ident, str) or not ident or not isinstance(event.get('summary'), str):
            undated += source_allowed is None or source_allowed(source)
            continue
        if ident in withheld or ident != receipt_id or (source_allowed and not source_allowed(source)):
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
    shown = [(stamp, source, event, day, _event_refs(event)) for stamp, _, source, event, day in matches[:limit]]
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
        def local_day(bound):
            return (bound.astimezone(zone).date() if isinstance(bound, datetime) else bound).isoformat()
        window = {'from': None if since is None else local_day(since), 'through': local_day(until), 'timezone': 'local'}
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
    columns = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
    # edit_at: start of the latest turn that edited a file (#212); a later conversational turn keeps it.
    for column, kind in (('turn_at', 'REAL DEFAULT 0'), ('prompt_at', 'REAL DEFAULT 0'), ('edit_at', 'REAL DEFAULT 0'),
                         ('project', 'TEXT'), ('project_id', 'TEXT')):
        if column not in columns:
            db.execute(f'ALTER TABLE receipt_checkpoints ADD COLUMN {column} {kind}')
    if state is not None:
        backfill_edit_at(db, state)


def backfill_edit_at(db, state):
    """Fill missing edit_at values once from the hook-done events of older releases (#212)."""
    if db.execute("SELECT 1 FROM metadata WHERE key='edit_at_backfilled'").fetchone():
        return
    hook_done = Path(state) / 'hook-done'
    if not hook_done.is_dir():
        return
    unfilled = {(harness, session): turn_at for harness, session, turn_at in db.execute(
        'SELECT harness, session, turn_at FROM receipt_checkpoints WHERE edit_at IS NULL OR edit_at = 0')}
    edits, prompts = {}, defaultdict(list)
    try:
        for path in hook_done.glob('*.json') if unfilled else ():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError, UnicodeError):
                continue
            if not isinstance(data, dict) or data.get('no_memory') or data.get('receipt_gate_off'):
                continue
            harness, session = data.get('harness'), data.get('session')
            if not isinstance(harness, str) or not isinstance(session, str) or (harness, session) not in unfilled:
                continue
            at = data.get('at', 0)
            if type(at) not in (int, float) or not math.isfinite(at) or at <= 0:
                continue
            if data.get('event') in ('UserPromptSubmit', 'SessionStart'):
                prompts[harness, session].append(at)
            elif data.get('event') == 'PostToolUse':
                edits[harness, session] = max(at, edits.get((harness, session), 0))
    except OSError:
        return
    for key, at in edits.items():
        # Only the final edit matters. Earlier edits cannot be in a later turn.
        turn = unfilled[key]
        start = max((t for t in prompts[key] if t <= at), default=turn if turn and turn <= at else at)
        db.execute('UPDATE receipt_checkpoints SET edit_at = MAX(COALESCE(edit_at, 0), ?) WHERE harness = ? AND session = ?',
                   (start, *key))
    db.execute("INSERT OR REPLACE INTO metadata VALUES ('edit_at_backfilled', '1')")


def record_checkpoints(engine, events, gate=True):
    with engine.store._connect() as db:
        db.execute('BEGIN IMMEDIATE')  # two workers must not add the same column
        _checkpoint_schema(db)
        for event in sorted(events, key=lambda item: item.get('at', 0)):
            if not event.get('session') or event.get('no_memory'):
                continue
            if event.get('synthetic') and event.get('event') in ('UserPromptSubmit', 'SessionStart'):
                # A turn no person typed opens no checkpoint and cannot reopen finished work (#373).
                continue
            values = (event['harness'], event['session'], event['at'])
            asked = event.get('event') == 'UserPromptSubmit' or (event.get('event') == 'SessionStart' and event.get('prompted'))
            if not gate or event.get('receipt_gate_off'):
                # Only prompt_at: compaction still sees a running session, and coverage counts no turn without its times.
                if asked:
                    db.execute('INSERT INTO receipt_checkpoints(harness,session,at,prompt_at) VALUES (?,?,0,?) ON CONFLICT(harness,session) DO UPDATE SET prompt_at=MAX(prompt_at,excluded.prompt_at)', values)
                continue
            if asked:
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


def _stamped_receipts(db):
    for (payload,) in db.execute('SELECT payload FROM receipts'):
        try:
            receipt = json.loads(payload)
            created = datetime.fromisoformat(receipt['created_at']).timestamp()
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        yield receipt, created


def _latest_receipts(db):
    """Latest receipt time per (harness, session); a missing or unreadable created_at never covers a checkpoint.

    A checkpoint carries the session's 24-hex key. A receipt may store the client's own ID instead (#1415),
    so it counts under that ID and under its key."""
    latest = {}
    for receipt, created in _stamped_receipts(db):
        harness, session = receipt.get('harness'), receipt.get('session')
        names = {session}
        if isinstance(session, str) and not re.fullmatch('[0-9a-f]{24}', session):
            names.add(hashlib.sha256(session.encode()).hexdigest()[:24])
        for name in names:
            latest[harness, name] = max(created, latest.get((harness, name), created))
    return latest


EDIT_OBSERVING_HARNESSES = frozenset({'antigravity', 'claude', 'codex', 'kiro', 'opencode', 'omp', 'pi'})


def hermes_without_terminal(db):
    columns = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
    if 'prompt_at' not in columns:
        return 0
    return db.execute("SELECT COUNT(*) FROM receipt_checkpoints "
                      "WHERE harness = 'hermes' AND prompt_at <> 0 AND (at IS NULL OR at < turn_at)").fetchone()[0]


_COVERAGE_COUNTS = ('covered', 'total', 'missing', 'no_observed_edit', 'without_prompt',
                    'without_prompt_with_receipt', 'missing_no_observed_edit')


def receipt_coverage(db, now=None, state=None, *, read_only=False, gaps=None):
    now = time.time() if now is None else now
    fields = ('harness', 'session', 'at', 'turn_at', 'project', 'project_id', 'prompt_at', 'edit_at')
    if read_only:
        # An older index may lack columns; a reader takes their defaults and leaves the migration to a writer.
        columns = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
    else:
        _checkpoint_schema(db, state=state)
        columns = set(fields)
    select_fields = ','.join(field if field in columns else '0' for field in fields)
    checkpoints = db.execute(f'SELECT {select_fields} FROM receipt_checkpoints') if columns else ()
    latest = _latest_receipts(db)
    all_time, last_7d, last_30d = (dict.fromkeys(_COVERAGE_COUNTS, 0) for _ in range(3))
    for harness, session, at, turn, project, project_id, prompt, edit in checkpoints:
        if not at or at < turn:
            continue
        windows = [all_time]
        for days, counts in ((30, last_30d), (7, last_7d)):
            if now - days * 86400 <= at <= now + 86400:
                windows.append(counts)
        # Only sessions that saw a user prompt count in the ratio (#78). The others are still counted: an
        # unexplained small total reads as missing data.
        if not prompt:
            for counts in windows:
                counts['without_prompt'] += 1
                counts['without_prompt_with_receipt'] += (harness, session) in latest
            continue
        # The latest edit turn wins over later conversation. Receipt precision is one microsecond.
        matched = latest.get((harness, session), float('-inf')) >= (edit or turn or at) - 1e-6
        is_no_edit = harness in EDIT_OBSERVING_HARNESSES and not edit
        if gaps is not None and not matched:
            gaps.append({'harness': harness, 'session': session, 'checkpoint_at': at, 'turn_at': turn,
                         'scope': 'turn' if turn else 'terminal_only', **({'no_observed_edit': True} if is_no_edit else {}),
                         **({'project': project, 'project_id': project_id} if project and project_id else {})})
        for counts in windows:
            counts['total'] += 1
            counts['covered' if matched else 'missing'] += 1
            counts['no_observed_edit'] += is_no_edit
            counts['missing_no_observed_edit'] += is_no_edit and not matched

    def report(counts):
        return {'ratio': round(counts['covered'] / counts['total'], 3) if counts['total'] else None, **counts}

    return {**report(all_time), 'last_7d': report(last_7d), 'last_30d': report(last_30d)}


def refresh_gaps(engine, db):
    atomic = engine.projection_helpers()[1]
    gaps = []
    coverage = receipt_coverage(db, state=engine.state, gaps=gaps)
    content = json.dumps({
        'potential_missing_receipts': len(gaps),
        'no_observed_edit': coverage['missing_no_observed_edit'],
        'receipt_coverage': coverage,
        'checkpoints': gaps,
        'scope_limits': {'missing_prompt_event': 'terminal_only; receipt attribution may be incomplete'},
        'meaning': 'Checkpoint without a matching structured receipt; may be trivial or deliberately omitted. No summary inferred.'
    })
    path = engine.state/'receipt-gaps.json'
    with suppress(OSError, ValueError):
        mode = path.lstat().st_mode
        if (stat.S_ISREG(mode) and (os.name == 'nt' or stat.S_IMODE(mode) == 0o600)
                and path.read_text(encoding='utf-8') == content):
            return
    atomic(path, content)


def _local_zone():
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


def _other_layout(relative):
    if relative.startswith('daily/v3/'):
        return 'daily/' + relative[len('daily/v3/'):]
    return 'daily/v3/' + relative[len('daily/'):] if relative.startswith('daily/') else None


def _receipt_view_table(relative):
    # Older engines reject flat paths in receipt_views during every sync.
    return ('receipt_flat_views' if re.fullmatch(r'daily/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md', relative)
            else 'receipt_views')


def receipt_view_rows(db):
    rows = {}
    for table in ('receipt_views', 'receipt_flat_views'):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            rows.update(db.execute(f'SELECT path, hash FROM {table}'))
    return sorted(rows.items())


def _prepare_receipt_views(db):
    for table in ('receipt_views', 'receipt_flat_views'):
        db.execute(f'CREATE TABLE IF NOT EXISTS {table}(path TEXT PRIMARY KEY, hash TEXT NOT NULL)')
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
    """True for sync warnings that excluded or flagged a note/source. A privacy_frontmatter warning (#963) is
    not one: its note is indexed as private, and its path must not reach doctor's sync_warnings or the
    SessionStart count."""
    return (isinstance(item, dict) and not is_informational_sync_warning(item)
            and item.get('kind') != 'receipt_view' and not is_receipt_view_conflict(item))


def _archive_receipt_view(engine, path, expected_hash, _hash):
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
    import tempfile
    fd, filename = tempfile.mkstemp(prefix=path.stem + '-' + stamp + '-', suffix=path.suffix, dir=archive_dir)
    with os.fdopen(fd, 'wb') as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    # Record hard links to the old inode for recovery after a rebuild.
    # A hard link keeps the old inode after the canonical path is replaced. Record its proven
    # path beside the archive, so a rebuilt SQLite state still recognizes it as a view.
    identity = engine._source_identity(path)
    aliases = []
    for source in sorted(getattr(engine, 'receipt_view_sources', ())):
        if source == relative:
            continue
        with suppress(ValueError, OSError):
            _, resolved = engine._scan_path(source)
            if engine._source_identity(resolved) == identity:
                aliases.append({'source': source, 'identity': identity})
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
    # The names must be on disk as well before the original is destroyed.
    from beyin_v3_notes import _fsync_parent
    _fsync_parent(Path(filename))
    _fsync_parent(path)
    # Preserve a concurrent user edit as a conflict; the first bytes remain archived.
    path = engine._path(relative, existing=True)
    if _hash(path.read_bytes()) != expected_hash:
        raise ValueError('receipt view changed after archive')
    return Path(filename)


def archived_receipt_view_aliases(engine, warnings):
    """Revalidate archive and live alias bytes after state loss. Inode numbers alone can be reused."""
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
                with archive.open('rb') as handle:
                    digest = hashlib.file_digest(handle, 'sha256').hexdigest()
                if digest != data.get('sha256'):
                    raise ValueError('receipt view archive digest mismatch')
                if any(not isinstance(item, dict) or not isinstance(item.get('source'), str)
                       for item in data['aliases']):
                    raise ValueError('invalid receipt view alias')
                for item in data['aliases']:
                    source = item['source']
                    with suppress(ValueError, OSError):
                        _, resolved = engine._scan_path(source)
                        if hashlib.sha256(resolved.read_bytes()).hexdigest() == data['sha256']:
                            aliases.add(source)
            except (ValueError, OSError, UnicodeError, KeyError, TypeError) as exc:
                warnings.append({'source': relative, 'reason': 'receipt view provenance unreadable: ' + str(exc)})
    return aliases


def receipt_day(created_at, zone=None):
    """Local calendar day (YYYY-MM-DD) that names daily/v3 for this stamp, the day beyin_v3_bridge calls
    "today" (#149, #1546); None for an unreadable stamp."""
    return _local_day(_receipt_instant(created_at), zone)


def _local_day(instant, zone):
    try:
        return instant.astimezone(zone).date().isoformat() if instant else None
    except (ValueError, OverflowError, OSError):
        return None


def _receipt_link(source, event_id, *, missing=False):
    """Wikilink to a receipt, shown by its event_id instead of the hash file name (#514). A withheld receipt
    keeps the bare link; a missing source is plain text, so lint sees no broken link (#899)."""
    alias = ' '.join(re.sub(r'[\[\]|#^]', ' ', event_id).split())[:80].strip()
    if missing:
        return f'`{source}` ({alias}, file missing on disk)' if alias else f'`{source}` (file missing on disk)'
    return f'[[{source}|{alias}]]' if alias else f'[[{source}]]'


def _missing_receipt_reason(digest):
    """This warning comes back on every sync, so it names both ways to end it. Restoring comes first: a missing
    file is more often a lost one. The command as printed only previews."""
    from beyin_v3_hook import _local_cli
    return ('receipt source file missing on disk; rendered without wikilink. Restore it from a backup, Git or another '
            'device. Only if it was deleted on purpose: `' + _local_cli('python3 beyin.py receipt-forget --hash ') +
            digest + '` previews the removal; adding --apply ends this warning')


def _present_receipt_names(engine):
    """Receipt file names on disk for live views; None when the directory cannot be listed.

    None renders links unchecked, so a transient error does not rewrite every view as missing.
    An absent or symlinked receipts/ (sync never reads one) has no sources.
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
    """Exclude V2 migration sources except hash-named V3 receipts synced from another device."""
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
    return {name for name in historical if not re.fullmatch(r'receipts/[0-9a-f]{64}\.md', name)}


def receipt_view_plan(engine, db, warnings):
    """Before the source scan, plan paths with every claim withheld. Never publish stale evidence."""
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


def _close_fence(entry):
    """A summary that leaves a code block open would show every entry below it as code."""
    if '```' not in entry and '~~~' not in entry:
        return entry
    from beyin_v3_checkpoint import _left_open
    fence = _left_open(entry)
    return entry + '\n' + fence if fence else entry


def _receipt_view_contents(engine, db, warnings=None, *, include_human_daily=False, receipt_sources=None,
                           released_format=False, plan_only=False):
    """Only ownership comparisons may include human daily paths or reproduce V3.10–12 bytes.
    Never write those comparisons: legacy views did not redact private claims."""
    _hash, _, render = engine.projection_helpers()
    from beyin_v3_preferences import read_daily_layout
    layout = read_daily_layout(engine.root)
    if layout == 'off' and not include_human_daily:
        return {}
    tracked = {row[0] for row in receipt_view_rows(db)}
    historical = historical_receipts(engine.state)
    zone = _local_zone()
    grouped = defaultdict(list)
    rows = db.execute('SELECT id, payload FROM receipts ORDER BY id')
    events = [json.loads(payload) for event_id, payload in rows
              if receipt_sources is None or 'receipts/' + _hash(event_id) + '.md' in receipt_sources]
    hidden = set() if released_format or plan_only else _hidden_ref_sources(
        db, [ref for event in events for ref in _event_refs(event)], engine.root,
        may_be_missing={'receipts/' + _hash(event['event_id']) + '.md' for event in events if external_work_reason(event)})
    protected = {} if released_format or plan_only else protected_receipt_refs(db, events, engine.root, hidden)
    for event in events:
        source = 'receipts/' + _hash(event['event_id']) + '.md'
        if source in historical or not event.get('created_at'):
            continue
        instant = _receipt_instant(event['created_at'])
        day = _local_day(instant, zone)
        if day is None:
            # Never invent a day from the raw text (2026-13-45); the receipt stays in recap's undated count.
            if warnings is not None:
                warnings.append({'source': source, 'reason': 'unreadable receipt created_at; omitted from daily/v3'})
            continue
        withheld = plan_only or event['event_id'] in protected or bool(hidden.intersection(_event_refs(event)))
        summary = WITHHELD_SUMMARY if withheld else event['summary']
        if not released_format and '<' in summary:
            summary = _literal_unclosed_tags(summary)
        # Event ids can disclose the same information as summaries.
        grouped[day].append((instant, event['created_at'], source, summary,
                             '' if withheld else event['event_id']))
    desired = {}
    live = receipt_sources is None and not released_format
    outcomes = deque(maxlen=OUTCOMES_LIMIT if live else None)
    existing_receipts = _present_receipt_names(engine) if live else None
    missing_warned = set()
    for day, items in sorted(grouped.items()):
        entries = []
        for _, at, source, summary, event_id in sorted(items):
            missing = existing_receipts is not None and source[len('receipts/'):] not in existing_receipts
            link = _receipt_link(source, '' if released_format else event_id, missing=missing)
            if missing and warnings is not None and source not in missing_warned:
                missing_warned.add(source)
                warnings.append({'source': source, 'kind': 'missing_receipt_source',
                                 'reason': _missing_receipt_reason(source[len('receipts/'):-len('.md')])
                                 if len(missing_warned) == 1 else  # the advice once, however many are gone
                                 'receipt source file missing on disk; rendered without wikilink'})
            # The stamp exactly as the receipt holds it: every release renders the same bytes, so a synced
            # vault or a rollback never takes this view for a manual edit (#1546).
            close = (lambda entry: entry) if released_format else _close_fence
            entries.append(close(f'## {at}\n\n{summary}') + f'\n\nSource: {link}\n')
            outcomes.append(close(f'- {day}: {summary}') + f'\n  Source: {link}\n')
        relative = f'daily/{day}.md' if layout == 'flat' else f'daily/v3/{day}.md'
        # A person's own daily note is never claimed as a view; its receipts stay in the outcomes index.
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
        # Prove the path even of a tracked view: a symlink or unreadable daily is skipped, not a failed sync.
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
    """Immutable per-receipt markers survive state loss. A marker hides only its event id, not every future
    receipt referring to a human daily that reuses the former view's path."""
    _hash, atomic, _ = engine.projection_helpers()
    try:
        directory = engine._path('receipts')
        names = set(os.listdir(directory)) if directory.exists() else set()
    except (ValueError, OSError) as exc:
        # The claims may already be indexed; without the list of markers none may be shown.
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
        ident = event['event_id']
        proven = any(ref in sources or is_receipt_view_source(ref) for ref in _event_refs(event))
        digest = _hash(ident)
        name = digest + RECEIPT_VIEW_RECEIPT_SUFFIX
        if not proven and ident not in withheld and name not in names:
            continue
        # Also withheld when its marker is unreadable; `durable` then keeps the live view as evidence.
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
    # Flush both directory entries before allowing retirement.
    # atomic only tries to flush the directory. Before a view may be removed it must have worked,
    # also for receipts/ itself if created here.
    if persist and checked_marker:
        from beyin_v3_notes import _fsync_parent
        try:
            _fsync_parent(directory / name)
            _fsync_parent(directory)
        except OSError as exc:
            warnings.append({'source': 'receipts', 'reason': 'receipt quarantine provenance not durable: ' + str(exc)})
            durable = False
    return durable


def quarantine_receipt_view_history(engine, db, sources, warnings, *, persist=True):
    """Hide view history through this sync, leaving future ordinary notes at the same path alone."""
    # A summary that referred to a view must not become public because the view is retired or a note
    # reuses its path. After a database reset the refs still show canonical view paths; a flat path
    # needs evidence in `sources`, because its name also fits a person's daily note.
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


def _adopt_stale_receipt_views(engine, db, desired, tracked, _hash):
    """Recover stale ownership without calling possibly edited bytes engine-authored."""
    discovered = dict(getattr(engine, 'discovered_receipt_views', {}))
    # _scan does not parse a path already known as an alias, so its header is proved here.
    for relative in getattr(engine, 'receipt_view_sources', ()):
        if (relative in desired or relative in tracked or relative in discovered or
                not is_receipt_view_source(relative, proven=True)):
            continue
        with suppress(ValueError, OSError):
            from beyin_v3_sync import parse
            raw = engine._path(relative, existing=True).read_bytes()
            metadata = parse(raw.decode('utf-8'))[0]
            if metadata.get('generated') is True and metadata.get('kind') == 'receipt-index':
                discovered[relative] = _hash(raw)
    from beyin_v3_preferences import read_daily_layout
    layout_off = read_daily_layout(engine.root) == 'off' if discovered else False
    comparison_views = None
    for relative, observed_hash in discovered.items():
        if relative in desired or relative in tracked:
            continue
        # A header alone cannot prove that nobody edited a generated view.
        alternate = _other_layout(relative)
        expected = desired.get(alternate)
        if expected is None and alternate is not None and not layout_off:
            # A person's note at the target keeps it out of the plan; its receipts can still prove the old view.
            if comparison_views is None:
                comparison_views = _receipt_view_contents(engine, db, include_human_daily=True)
            expected = comparison_views.get(alternate)
        # Older releases wrote the render without LF normalization. The observed bytes are never normalized.
        tracked[relative] = observed_hash if expected is not None and observed_hash in (
            _hash(expected), _hash(_receipt_lf(expected))) else ''
        db.execute(f'INSERT INTO {_receipt_view_table(relative)} VALUES (?,?)', (relative, tracked[relative]))


def _receipt_view_matches(engine, db, relative, raw, tracked, _hash):
    """Require exact tracked bytes or a complete reconstruction proving only line endings changed."""
    if not tracked:
        return False
    normalized = _receipt_lf(raw)
    if _hash(normalized) == tracked:
        return True  # The previous writer used LF throughout.
    sources = {item.decode('ascii') for item in re.findall(
        rb'\[\[(receipts/[0-9a-f]{64}\.md)(?:\||\]\])', raw)}
    if not sources:
        return False
    for released_format in (False, True):
        candidates = _receipt_view_contents(engine, db, include_human_daily=True, receipt_sources=sources,
                                            released_format=released_format)
        candidate = candidates.get(relative) or candidates.get(_other_layout(relative))
        if (candidate is not None and _hash(candidate) == tracked and
                normalized == _receipt_lf(candidate.encode('utf-8'))):
            return True
    return False


def follow_relinked_views(engine, db, relinked):
    """Accept link updates only when undoing them reproduces the exact tracked view."""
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
        # The live view is the last provenance until the marker can be saved; the next sync retries.
        refresh_gaps(engine, db)
        return []
    if desired is None:
        desired = _receipt_view_contents(engine, db, warnings)
    tracked = dict(receipt_view_rows(db))
    _adopt_stale_receipt_views(engine, db, desired, tracked, _hash)
    conflicts = []
    # Then the proven views that are no longer projected, e.g. a UTC-named daily/v3 file after #149.
    for relative in (*desired, *sorted(tracked.keys() - desired.keys())):
        if relative in desired and _human_daily(engine, relative, tracked, warnings):
            continue
        reason = _settle_receipt_view(engine, db, relative, desired.get(relative), tracked.get(relative),
                                      _hash, atomic, recover_views, recovered)
        if reason:
            conflicts.append({'source': relative, 'reason': reason})
    refresh_gaps(engine, db)
    return conflicts


def _settle_receipt_view(engine, db, relative, content, tracked, _hash, atomic, recover_views, recovered):
    """Write one view, or remove it when `content` is None. An edited file is archived first on explicit
    recovery, otherwise never touched. Returns the reason why the file was left alone."""
    retire = content is None
    if retire and not is_receipt_view_source(relative, proven=True):
        return 'unexpected receipt view path; preserved'
    try:
        path = engine._path(relative)
        raw = path.read_bytes() if (path.is_file() if retire else path.exists()) else None
    except (ValueError, OSError):
        if not retire:
            raise
        return 'stale receipt view unreadable; preserved'
    content = None if retire else _receipt_lf(content)
    old, new = (None if data is None else _hash(data) for data in (raw, content))
    if raw is None:
        edited = retire and path.exists()  # a folder took the name
    else:
        edited = (old not in (tracked, new) and (retire or _receipt_lf(raw) != content.encode('utf-8'))
                  and not _receipt_view_matches(engine, db, relative, raw, tracked, _hash))
    if edited and not recover_views:
        if tracked is None:
            return 'untracked receipt view preserved'
        return 'manual receipt view edit preserved' + ('; view no longer generated' if retire else '')

    def unchanged():
        current = None if not retire and not path.exists() else _hash(path.read_bytes())
        if current != old:
            raise ValueError('receipt view changed during projection')

    try:
        if edited:
            archive = _archive_receipt_view(engine, path, old, _hash)
        if not retire and old != new:
            atomic(path, content, before_replace=unchanged)
        elif retire and raw is not None:
            unchanged()
            remove_file(path, recheck=unchanged)
    except (OSError, ValueError) as exc:
        if edited:
            return 'receipt view recovery failed; preserved'
        if isinstance(exc, ValueError):
            return str(exc)
        if not retire:
            raise
        if not isinstance(exc, FileNotFoundError):  # gone meanwhile is what retiring wants
            return 'stale receipt view could not be removed'
    if retire:
        db.execute(f'DELETE FROM {_receipt_view_table(relative)} WHERE path=?', (relative,))
    elif tracked != new:
        db.execute(f'INSERT OR REPLACE INTO {_receipt_view_table(relative)} VALUES (?,?)', (relative, new))
    if edited and recovered is not None:
        recovered.append({'source': relative, 'archive': archive.relative_to(engine.root).as_posix(),
                          'status': 'archived_and_retired' if retire else 'recovered'})


_FRONTMATTER_KEY = r'(?:^|[\s{,])["\']?%s["\']?\s*[:=]\s*'
_FRONTMATTER_GENERATED = _pattern(_FRONTMATTER_KEY % 'generated' + r'true\b', re.M)
_FRONTMATTER_UPDATED = _pattern(_FRONTMATTER_KEY % '(?:updated_at|updated|modified|last_modified|date_modified)' +
                                  r'["\']?([0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?'
                                  r'(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?)?)'
                                  # Don't salvage a shorter date/time prefix from an invalid timestamp.
                                  r'(?![0-9T:.+\-]| [0-9])', re.M)


# Agent concepts live in knowledge/; the official template keeps human-curated notes in 500-Knowledge/.
# The Stop hook imports these, so its reminder and doctor count the same notes.
DISTILLATION_ROOTS = ('knowledge/', '🧠 500-Knowledge/', '500-Knowledge/')
NOT_DISTILLATION = ('knowledge/v3/', 'knowledge/index.md', 'knowledge/log.md')


def is_distillation_path_excluded(relative):
    folded = relative.casefold()
    return folded.endswith('/moc.md') or any(folded.startswith(item) if item.endswith('/') else folded == item
                                             for item in NOT_DISTILLATION)


def is_distilled_note(relative):
    relative = relative.replace('\\', '/')
    folded = relative.casefold()
    return (relative.startswith(DISTILLATION_ROOTS) and folded.endswith('.md') and
            not is_distillation_path_excluded(relative))


_FRONTMATTER_CLOSE = re.compile(r'(?m)^---[ \t]*$')
_FRONTMATTER_CLOSE_BYTES = re.compile(rb'(?m)^---[ \t]*\r?$')


def _note_head(path):
    with path.open('rb') as handle:  # frontmatter only; a whole (possibly evicted) note is never read
        raw = handle.read(4096)
        while (raw.removeprefix(b'\xef\xbb\xbf').startswith(b'---')
               and not _FRONTMATTER_CLOSE_BYTES.search(raw, 3)
               and len(raw) < 1024 * 1024 and (more := handle.read(len(raw)))):
            raw += more
    from beyin_v3_hygiene import note_text
    return note_text(raw)


def _note_frontmatter(path):
    head = _note_head(path)
    if not head.startswith('---'):
        return ''
    first_end = head.find('\n')
    if first_end == -1 or head[:first_end].strip() != '---':
        return ''
    close = _FRONTMATTER_CLOSE.search(head, first_end + 1)
    return head[first_end:close.start()] if close else ''


def is_distillation(vault, relative):
    if not is_distilled_note(relative):
        return False
    try:
        return not _FRONTMATTER_GENERATED.search(_note_frontmatter(Path(vault) / relative))
    except OSError:
        return False


def knowledge_freshness(vault, db, now=None):
    now = time.time() if now is None else now
    from beyin_v3_hygiene import private_note, sensitive_source
    from beyin_v3_index import path_excluded
    vault = Path(vault)
    excluded = _excluded_keys(db) if db is not None else (frozenset(), frozenset())
    latest_mtime = latest_source = latest_path = None
    for root in DISTILLATION_ROOTS:
        knowledge_dir = vault / root
        if not knowledge_dir.is_dir():
            continue
        for path in sorted(knowledge_dir.rglob('*')):
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(vault).as_posix()
            if not is_distilled_note(relative) or path_excluded(relative, *excluded):
                continue
            try:
                mtime = path.stat().st_mtime
                frontmatter = _note_frontmatter(path)
            except OSError:
                continue
            if _FRONTMATTER_GENERATED.search(frontmatter):
                continue
            # git checkout, clone and iCloud restore reset mtime; a recorded updated/modified date wins.
            m = _FRONTMATTER_UPDATED.search(frontmatter)
            # A bare date keeps the same-day mtime, so receipts earlier that day do not count as later.
            if m and not (len(m.group(1)) == 10 and datetime.fromtimestamp(mtime).date().isoformat() == m.group(1)):
                with suppress(ValueError, OverflowError, OSError):
                    mtime = datetime.fromisoformat(m[1].replace(' ', 'T').replace('Z', '+00:00')).timestamp()
            if latest_mtime is None or mtime > latest_mtime:
                latest_mtime = mtime
                latest_source, latest_path = relative, path

    if latest_path is not None:
        try:
            if private_note(_note_head(latest_path)):
                latest_source = None  # the date is enough; doctor does not name a private note
        except OSError:
            latest_source = None
    total = since = 0
    # A store error propagates: doctor reports "unavailable" instead of a silent zero.
    for _, created in _stamped_receipts(db) if db is not None else ():
        total += 1
        since += latest_mtime is None or created >= latest_mtime
    days = max(0, int((now - latest_mtime) / 86400)) if latest_mtime is not None else None
    return {'last_distilled_at': latest_mtime, 'days_ago': days, 'receipts_since': since,
            # doctor says these folders are skipped, so it dates such a note without naming it.
            'total_receipts': total, 'latest_source': None if sensitive_source(latest_source) else latest_source}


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


_V2_COMPILER_RULE = _pattern(r'derleyici\s+(?:yonetir|yazar|gunceller)|elle\s+duzenlemeyin|'
                               r'managed\s+by\s+the\s+compiler|compiler[- ]managed')


def check_instruction_conflicts(vault):
    vault = Path(vault)
    conflicts = []
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = vault / name
        if not path.is_file() or path.is_symlink():
            continue
        with suppress(Exception):
            text = path.read_text(encoding="utf-8", errors="ignore")
            outside = re.sub(r"\n*<!-- beyin-v3:start -->.*?<!-- beyin-v3:end -->", "", text, flags=re.S)
            for line in outside.splitlines():
                folded = _fold_tr(line.strip())
                if 'knowledge' in folded and _V2_COMPILER_RULE.search(folded):
                    conflicts.append({'file': name, 'snippet': line.strip()[:120],
                                      'reason': 'legacy_v2_compiler_instruction'})
                    break
    return conflicts
