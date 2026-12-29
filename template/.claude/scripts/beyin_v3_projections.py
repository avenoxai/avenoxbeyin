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


def _rows_in(db, sql, values):
    """The rows of `sql` for all values: its {} takes at most 500 placeholders at a time."""
    values = list(values)
    for start in range(0, len(values), 500):
        chunk = values[start:start + 500]
        yield from db.execute(sql.format(','.join('?' * len(chunk))), chunk).fetchall()


def _digest(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def _receipt_source(event_id):
    return f'receipts/{_digest(event_id)}.md'


def _small_json(path, limit):
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    return load_json(raw) if len(raw) <= limit else None


def _add_proof(private, ref, record):
    """Several private records behind one ref are not an identity."""
    proof = _publication_identity(record)
    private[ref] = proof if private.get(ref, proof) == proof else '-'


def _hidden_ref_sources(db, refs, vault=None, *, unresolved=None, may_be_missing=(), private=None, indexed_hashes=None,
                        redirected=None):
    """Withhold unsafe refs. Only external self-references may be missing from both index and disk."""
    refs = sorted(set(refs))
    from beyin_v3_hygiene import sensitive_source
    from beyin_v3_index import path_excluded
    hidden = {ref for ref in refs if sensitive_source(ref)}
    redirect_cache = {} if redirected is None else redirected

    def is_redirected(path):
        key = os.path.normcase(os.fspath(path))
        if key not in redirect_cache:
            redirect_cache[key] = _path_redirected(path)
        return redirect_cache[key]

    if vault is not None:
        root = Path(vault).resolve()
        def outside(target):
            return not target.is_relative_to(root) or inside_nested_checkout(root, target)
        folder_outside = functools.lru_cache(maxsize=None)(lambda name: outside((root / name).resolve() / 'a.md'))
        for ref in refs:
            try:
                # Many notes, few folders. A link, a missing file and an unusual name are resolved in full.
                folder, _, name = ref.rpartition('/')
                plain = ref[:1] != '/' and re.fullmatch(r'[^\\:]*[^\\:. ]', name) and not is_redirected(f'{root}/{ref}')
                if folder_outside(folder) if plain else outside((root / ref).resolve()):
                    hidden.add(ref)
            except (OSError, RuntimeError, ValueError):
                hidden.add(ref)
    # Both unreadable sources and retired view aliases may have lost their index rows.
    unsafe = set(map(_ref_key, _stored_names(db, UNREADABLE_SOURCES_ROW)))
    with suppress(sqlite3.OperationalError):
        # A damaged list of views stops the reader: without it a retired view could be shown.
        for names, in db.execute('SELECT value FROM metadata WHERE key=?', (RECEIPT_VIEW_SOURCES_ROW,)):
            unsafe.update(map(_ref_key, json.loads(names)))
    excluded = _excluded_keys(db)
    if unsafe:
        hidden.update(ref for ref in refs if _ref_key(ref) in unsafe)
    if any(excluded):
        hidden.update(ref for ref in refs if path_excluded(ref, *excluded))
    sql = 'SELECT m.source, r.payload FROM markdown_sources m JOIN records r ON r.id=m.id WHERE m.source IN ({})'
    rows, aliases = [], defaultdict(set)
    try:
        rows += _rows_in(db, sql, refs)
        # Old receipts may spell the same file differently; only refs without an exact match pay for the fold.
        for ref in set(refs) - {source for source, _ in rows} - hidden:
            aliases[_ref_key(ref)].add(ref)
    except sqlite3.OperationalError as exc:  # a lock or a disk error stops the reader: a private note could be shown
        if 'no such table' not in str(exc):  # a bare receipts-only database has no source index
            raise
    if aliases:
        # Folded in Python, not with a registered SQL function: SQLite refuses to create
        # one while a caller still has a statement open on this connection.
        matched = [source for source, in db.execute('SELECT source FROM markdown_sources') if _ref_key(source) in aliases]
        rows += [(ref, payload) for source, payload in _rows_in(db, sql, matched) for ref in aliases[_ref_key(source)]]
    for source, payload in rows:
        record = json.loads(payload)
        if effective_visibility(record) not in ('public', 'internal') or _untrusted(record):
            hidden.add(source)
            if private is not None:
                _add_proof(private, source, record)
        elif indexed_hashes is not None:
            indexed_hashes[source] = record.get('source_sha256')
    if vault is not None:
        gone = {ref for ref in set(refs).difference(hidden, (source for source, _ in rows), may_be_missing)
                if not _plain_vault_file(root, ref, redirected=is_redirected)}
        hidden.update(gone)
        if unresolved is not None:
            unresolved.update(gone)
    return hidden


def _plain_vault_file(root, relative, redirected=None):
    relative = Path(relative)
    if not relative.parts or relative.anchor or '..' in relative.parts:
        return False
    check = _path_redirected if redirected is None else redirected
    try:
        for part in relative.parts:
            root = root / part
            if check(root):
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
    return _digest(json.dumps(stable, sort_keys=True))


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
            remaining -= len((payload or '').encode())
            if count >= 64 or payload is None or remaining < 0:
                return dict.fromkeys(refs, '-')
        try:
            row = load_json(payload)
        except (ValueError, TypeError):
            continue
        if (isinstance(row, dict) and isinstance(row.get('source'), str) and
                (effective_visibility(row) not in ('public', 'internal') or _untrusted(row))):
            for ref in aliases.get(_ref_key(row['source']), ()):
                _add_proof(private, ref, row)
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
    events = [event for event in events if not external_work_reason(event)]
    # Imported legacy receipts may have bypassed the local submission guard.
    if upgrade or imported:
        private.update((ref, '-') for event in events for ref in _event_refs(event) if unindexed_receipt_note(ref))
    rows = []
    for event in events if private else ():
        digest = _digest(event['event_id'])
        # Never let a replacement publish an earlier owner’s receipt.
        original = json.loads(origins.get(digest) or '{}')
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
    legacy = [ident for ident, in db.execute('SELECT id FROM receipts') if first or _digest(ident) not in origins]
    if legacy:
        _index_private_refs(db, [json.loads(payload) for payload, in _rows_in(
            db, 'SELECT payload FROM receipts WHERE id IN ({})', legacy)], origins, upgrade=True)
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
        data = _small_json(path, 1024) if path.is_file() else None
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
    present = {_digest(event['event_id']) for event in events}
    unseen = present.difference(origins)
    markers = {(match[1], int(match[2])) for name in names if (match := _PRIVATE_MARKER.fullmatch(name))}
    _index_private_refs(db, events, origins, imported=unseen, markers=markers)
    db.executemany('INSERT OR IGNORE INTO receipt_ref_origins VALUES (?,?)', ((digest, '{}') for digest in unseen))
    indexed = {(digest, index): proof for digest, index, proof in db.execute(
        'SELECT digest,position,proof FROM receipt_private_refs')}
    retry = _stored_names(db, _UNREADABLE_PRIVATE_REFS)
    failed = set()
    if not indexed and not markers and not retry:
        return
    for key in sorted(indexed.keys() | markers):
        digest, index = key
        proof = indexed.get(key)
        if digest not in present or (proof is not None and f'{digest}:{index}' not in retry and key in markers and
                                     getattr(engine, '_receipts_unchanged', False)):
            continue
        try:
            saved = private_ref_marker(engine, digest, index, None if proof == '?' else proof, persist=persist)
        except (ValueError, OSError):
            warnings.append({'source': f'receipts/{digest}.md.private-{index}.json',
                             'reason': 'private receipt provenance unavailable'})
            # Preserve known identities. Unknown ones stay blocked across retries.
            # Do not overwrite a valid identity on a temporary read failure.
            # Keep a new device fail-closed even if the marker later disappears.
            failed.add(f'{digest}:{index}')
            saved = '?' if proof is None else proof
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
    record = json.loads(row[0]) if row else {'visibility': 'private'}
    if effective_visibility(record) != 'public' or _untrusted(record):
        return None
    digest = (verified or {}).get(ref)
    if verified is None:
        with suppress(OSError):
            size = (Path(vault) / ref).stat().st_size
            if size <= 16 * 1024 * 1024:
                with open(Path(vault) / ref, 'rb') as stream:
                    digest = _digest(stream.read(size + 1))
    # Only hashes survive the opening's bounded read, never whole source bodies.
    if digest and digest == record.get('source_sha256'):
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
    by_hash = {_digest(event['event_id']): event for event in events}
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
    known = set()
    if {'receipt_ref_origins', 'receipt_private_refs'} <= tables:
        known = {digest for digest, in _rows_in(db, 'SELECT digest FROM receipt_ref_origins WHERE digest IN ({})', by_hash)}
    if vault is not None and len(known) < len(by_hash):
        _before_migration(db, {k: by_hash[k] for k in by_hash if k not in known}, vault, blocked, 'events' in tables)
    if 'receipt_private_refs' not in tables:
        return blocked
    failed, published = _stored_names(db, _UNREADABLE_PRIVATE_REFS), {}
    for digest, index, proof in _rows_in(
            db, 'SELECT digest,position,proof FROM receipt_private_refs WHERE digest IN ({})', by_hash):
        ident, refs = by_hash[digest]['event_id'], _event_refs(by_hash[digest])
        if not 0 <= index < len(refs):
            blocked[ident].update(refs)
            continue
        ref = refs[index]
        if ref in hidden:
            continue  # Already withheld. Never read a private source to try to publish it.
        unproven = f'{digest}:{index}' in failed or proof in ('-', '?')
        if not unproven and ref not in published and (source_allowed is None or source_allowed(ref, reference=True)):
            published[ref] = _published_identity(db, vault, ref, verified=verified)
        if unproven or published.get(ref) != proof:
            blocked[ident].add(ref)
    return blocked


def render(metadata, body):
    return '---\n' + json.dumps(metadata, ensure_ascii=False, indent=2) + '\n---\n' + body


EXTERNAL_REASON_PREFIX = 'Kasa dışı iş gerekçesi: '


def external_work_reason(event):
    """Portable external declaration: the sole legacy ref is this receipt itself."""
    ident, summary = event.get('event_id'), event.get('summary')
    if not isinstance(ident, str) or not isinstance(summary, str) or event.get('refs') != [_receipt_source(ident)]:
        return None
    first, separator, _ = summary.replace('\r\n', '\n').partition('\n\n')
    if separator and first.startswith(EXTERNAL_REASON_PREFIX):
        return first[len(EXTERNAL_REASON_PREFIX):].strip() or None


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
        sync['warnings'] = [{key: [name for name in value if name not in hidden] if key == 'sources' else value
                             for key, value in row.items() if key != 'source' or value not in hidden}
                            if isinstance(row, dict) else row for row in sync['warnings']]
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
        if (value is None or isinstance(value, str) and re.fullmatch(r'(?:\{\{[^{}\n]*\}\})?', value.strip()) or
                _rejected_inference(record) or _status_word(record) in RETIRED_STATUSES):
            continue
        if superseded is None:
            superseded = store._superseded_ids()
        if record.get('id') in superseded:
            continue
        row = {'id': record.get('id'), 'source': record.get('source'), 'review_at': value}
        when = None
        with suppress(ValueError):
            if isinstance(value, str) and REJECTED_AT.fullmatch(value):
                when = datetime.strptime(value[:10], '%Y-%m-%d').date()
        if when is None:
            invalid.append(row)
        elif when <= today:
            due.append(dict(row, review_at=when.isoformat(), days_overdue=(today - when).days))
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
        if (any(part.startswith('.') for part in Path(ref).parts) or path_excluded(ref, excluded, root_excluded)
                or not _plain_vault_file(root, ref)):
            return False
        if not ref.casefold().endswith('.md'):
            return True  # A script or data file has no indexed Markdown record.
        with suppress(OSError, ValueError):
            size = (root / ref).stat().st_size
            if expected and size <= remaining:
                with open(root / ref, 'rb', buffering=8192) as handle:
                    raw = handle.read(size + 1)
                remaining -= len(raw)
                return len(raw) == size and _digest(raw) == expected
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

    first = candidate(_head_payload(db)) if use_head else None
    if first and first[0]:
        yield first
    else:
        first = None

    from heapq import nlargest

    items = (item for payload, in db.execute('SELECT payload FROM receipts')
             if (item := candidate(payload)) and (not first or item[2] != first[2]))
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
            source, refs = _receipt_source(ident), _event_refs(event)
            if len(refs) + 1 > refs_left:
                refs_left = 0
                break
            refs_left -= len(refs) + 1
            if not (vault / source).is_symlink() and _vault_file(vault, source):
                readable.append((index, source, event, [source, *refs]))
        hashes, verified = {}, {}
        hidden = _hidden_ref_sources(db, [ref for *_, refs in readable for ref in refs], vault, indexed_hashes=hashes)
        for _, _, event, refs in readable if current else ():
            if hidden.intersection(refs) or external_work_reason(event):
                continue
            for ref in refs[1:]:
                if ref not in verified:
                    if not current(ref, hashes.get(ref)):
                        hidden.add(ref)
                        break
                    verified[ref] = hashes.get(ref)
        protected = protected_receipt_refs(db, (event for _, _, event, _ in readable), vault, hidden,
                                           verified=verified if current else None)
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
    zone = _local_zone() if ranged else timezone.utc
    until = until or today or datetime.now(timezone.utc).astimezone(zone).date()
    if not ranged:
        since = until - timedelta(days=days - 1)
    allowed = source_allowed or (lambda source, reference=False: True)

    def within(bound, stamp, day):
        return stamp if isinstance(bound, datetime) else day

    matches = []
    undated = 0
    withheld = _withheld_view_receipts(db)
    for receipt_id, payload in db.execute('SELECT id, payload FROM receipts'):
        source = _receipt_source(receipt_id)
        try:
            event = json.loads(payload)
            stamp = _receipt_instant(event.get('created_at')) if isinstance(event, dict) else None
            day = stamp and stamp.astimezone(zone).date()
        except (ValueError, TypeError, OverflowError, OSError):
            stamp = None
        if stamp and ((since is not None and since > within(since, stamp, day)) or until < within(until, stamp, day)):
            continue
        # No local day exists for some instants (Windows localtime rejects them); never invent one.
        if not (stamp and isinstance(event.get('event_id'), str) and event['event_id'] and isinstance(event.get('summary'), str)):
            undated += allowed(source)
        elif event['event_id'] == receipt_id and receipt_id not in withheld and allowed(source):
            matches.append((stamp, receipt_id, source, event, day))
    found = len(matches)
    if vault is not None:
        # One directory listing instead of a stat per receipt; symlinked receipts are never adopted by sync.
        names = set()
        with suppress(OSError):
            names = {entry.name for entry in os.scandir(Path(vault) / 'receipts') if entry.is_file(follow_symlinks=False)}
        matches = [match for match in matches if match[2][len('receipts/'):] in names]
    matches.sort(key=lambda item: item[:2], reverse=True)
    shown = matches[:limit]
    unresolved = set()
    hidden = (_hidden_ref_sources(db, [ref for *_, event, _ in shown for ref in _event_refs(event)], vault, unresolved=unresolved)
              if vault is not None else set())
    protected = protected_receipt_refs(db, (event for *_, event, _ in shown), vault, hidden, source_allowed=source_allowed)
    items = []
    for stamp, ident, source, event, day in shown:
        kept, counts = [], {'private': 0, 'missing': 0}
        # The compatibility self-reference is never evidence of a changed note.
        refs = [] if external_work_reason(event) else _event_refs(event)
        for ref in refs:
            # An unresolved one is withheld like a private ref: the note may have been renamed or deleted. One that
            # was indexed at the last sync but is gone since becomes unresolved with the next.
            if ref not in unresolved and (ref in hidden or ref in protected.get(ident, ())):
                counts['private'] += 1
            elif ref in unresolved or vault is not None and not _vault_file(vault, ref):
                counts['missing'] += 1
            elif not allowed(ref, reference=True):
                counts['private'] += 1
            else:
                kept.append(ref)
        withhold = (counts['private'] or not unresolved.isdisjoint(refs) or ident in protected or
                    (source_allowed is not None and counts['missing']))
        item = {'created_at': stamp.isoformat(), 'summary': WITHHELD_SUMMARY if withhold else event['summary'],
                'source': source, 'refs': kept}
        if evidence_status is not None and not withhold:
            item['write_evidence'] = evidence_status(event)
        if include_session:
            item.update(session=event.get('session'), client=event.get('client') or event.get('harness'))
        if withhold:
            item['summary_withheld'] = True
        elif isinstance(event.get('links'), list) and event['links']:
            item['links'] = [link for link in event['links'] if isinstance(link, str)]
        if ranged:
            item['day'] = day.isoformat()  # the local day that placed it in the range; created_at stays UTC
        if any(counts.values()):
            item['refs_withheld'] = counts
        items.append(item)

    def local_day(bound):
        return (bound.astimezone(zone).date() if isinstance(bound, datetime) else bound).isoformat()
    result = {
        'status': 'ok', 'from': None if since is None else local_day(since), 'through': local_day(until),
        'timezone': 'local' if ranged else 'UTC', 'audience': 'internal', 'total': len(matches), 'shown': len(items),
        'truncated': len(matches) > limit, 'undated_omitted': undated,
        'items': items,
        'meaning': 'Agent-authored outcomes, not independently verified facts.',
    }
    if found > len(matches):
        result['missing_source_omitted'] = found - len(matches)
    return result


def _checkpoint_columns(db):
    return {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}


def _checkpoint_schema(db, state=None):
    db.execute('CREATE TABLE IF NOT EXISTS receipt_checkpoints(harness TEXT, session TEXT, at REAL, turn_at REAL DEFAULT 0, PRIMARY KEY(harness,session))')
    columns = _checkpoint_columns(db)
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
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get('no_memory') or data.get('receipt_gate_off'):
                continue
            key, at = (data.get('harness'), data.get('session')), data.get('at')
            if not all(isinstance(part, str) for part in key) or key not in unfilled:
                continue
            if type(at) not in (int, float) or not math.isfinite(at) or at <= 0:
                continue
            if data.get('event') in ('UserPromptSubmit', 'SessionStart'):
                prompts[key].append(at)
            elif data.get('event') == 'PostToolUse':
                edits[key] = max(at, edits.get(key, 0))
    except OSError:
        return
    for key, at in edits.items():
        # Only the final edit matters. Earlier edits cannot be in a later turn.
        turn = unfilled[key]
        start = max((t for t in prompts[key] if t <= at), default=turn if turn and turn <= at else at)
        db.execute('UPDATE receipt_checkpoints SET edit_at = MAX(COALESCE(edit_at, 0), ?) WHERE harness = ? AND session = ?',
                   (start, *key))
    db.execute("INSERT OR REPLACE INTO metadata VALUES ('edit_at_backfilled', '1')")


_EVENT_TIMES = {'SessionStart': ('turn_at',), 'Stop': ('at',), 'SessionEnd': ('at',), 'PostToolUse': ('edit_at',)}
# Installed matchers send only file-editing tools; edit_at remembers the turn that edited, not the edit.
_TIME_VALUES = {'edit_at': 'CASE WHEN turn_at>0 AND turn_at<=:at THEN turn_at ELSE :at END'}


def record_checkpoints(engine, events, gate=True):
    with engine.store._connect() as db:
        db.execute('BEGIN IMMEDIATE')  # two workers must not add the same column
        _checkpoint_schema(db)
        for event in sorted(events, key=lambda item: item.get('at', 0)):
            kind = event.get('event')
            if not event.get('session') or event.get('no_memory'):
                continue
            if event.get('synthetic') and kind in ('UserPromptSubmit', 'SessionStart'):
                # A turn no person typed opens no checkpoint and cannot reopen finished work (#373).
                continue
            asked = kind == 'UserPromptSubmit' or kind == 'SessionStart' and event.get('prompted')
            gated = gate and not event.get('receipt_gate_off')
            # Without the gate only prompt_at: compaction still sees a running session, and coverage counts no turn without its times.
            times = (('turn_at', 'prompt_at') if gated else ('prompt_at',)) if asked else _EVENT_TIMES.get(kind, ()) if gated else ()
            if times:
                db.execute('INSERT INTO receipt_checkpoints(harness,session,at) VALUES (:harness,:session,0) ON CONFLICT DO NOTHING', event)
            changes = [f"{column}=MAX({column},{_TIME_VALUES.get(column, ':at')})" for column in times]
            if gated and event.get('project') and event.get('project_id'):
                changes += ['project=:project', 'project_id=:project_id']
            if changes:
                db.execute(f"UPDATE receipt_checkpoints SET {','.join(changes)} WHERE harness=:harness AND session=:session", event)


def _stamped_receipts(db):
    for (payload,) in db.execute('SELECT payload FROM receipts'):
        try:
            receipt = json.loads(payload)
            created = _receipt_instant(receipt['created_at'])
        except (KeyError, TypeError, ValueError):
            continue
        if created is not None:
            yield receipt, created.timestamp()


def _latest_receipts(db):
    """Latest receipt time per (harness, session); a missing or unreadable created_at never covers a checkpoint.

    A checkpoint carries the session's 24-hex key. A receipt may store the client's own ID instead (#1415),
    so it counts under that ID and under its key."""
    latest = {}
    for receipt, created in _stamped_receipts(db):
        harness, session = receipt.get('harness'), receipt.get('session')
        names = {session}
        if isinstance(session, str) and not re.fullmatch('[0-9a-f]{24}', session):
            names.add(_digest(session)[:24])
        for name in names:
            latest[harness, name] = max(created, latest.get((harness, name), created))
    return latest


EDIT_OBSERVING_HARNESSES = frozenset({'antigravity', 'claude', 'codex', 'kiro', 'opencode', 'omp', 'pi'})


def hermes_without_terminal(db):
    if 'prompt_at' not in _checkpoint_columns(db):
        return 0
    return db.execute("SELECT COUNT(*) FROM receipt_checkpoints "
                      "WHERE harness = 'hermes' AND prompt_at <> 0 AND (at IS NULL OR at < turn_at)").fetchone()[0]


_COVERAGE_COUNTS = ('covered', 'total', 'missing', 'no_observed_edit', 'without_prompt',
                    'without_prompt_with_receipt', 'missing_no_observed_edit')


def receipt_coverage(db, now=None, state=None, *, read_only=False, gaps=None):
    now = time.time() if now is None else now
    fields = ('harness', 'session', 'at', 'turn_at', 'project', 'project_id', 'prompt_at', 'edit_at')
    if not read_only:
        _checkpoint_schema(db, state=state)
    # An older index may lack columns; a reader takes their defaults and leaves the migration to a writer.
    columns = _checkpoint_columns(db)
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
        'checkpoints': sorted(gaps, key=lambda gap: ('no_observed_edit' in gap, -gap['checkpoint_at'])),  # doctor shows ten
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


_DAY_VIEW = re.compile(r'daily/(v3/)?([0-9]{4}-[0-9]{2}-[0-9]{2}\.md)')


def is_receipt_view_source(source, *, proven=False):
    """Legacy reserved paths, or a flat path with independent ownership evidence.

    A flat filename alone is never evidence: ordinary human daily notes use it too.
    Callers may prove ownership with tracking rows, generated metadata or an archive.
    """
    day = isinstance(source, str) and _DAY_VIEW.fullmatch(source)
    return bool(day and (day[1] or proven)) or source == 'knowledge/v3/outcomes.md'


def _other_layout(relative):
    if day := _DAY_VIEW.fullmatch(relative):
        return f'daily/{day[2]}' if day[1] else f'daily/v3/{day[2]}'


def _receipt_view_table(relative):
    # Older engines reject flat paths in receipt_views during every sync.
    day = _DAY_VIEW.fullmatch(relative)
    return 'receipt_flat_views' if day and not day[1] else 'receipt_views'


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


def _relative(engine, path):
    return path.relative_to(engine.root).as_posix()


def _archive_receipt_view(engine, path, expected_hash):
    relative = _relative(engine, path)
    path = engine._path(relative, existing=True)
    raw = path.read_bytes()
    if _digest(raw) != expected_hash:
        raise ValueError('receipt view changed before archive')
    archive_dir = path.parent / '.archive'
    probe = _relative(engine, archive_dir / 'probe.md')
    # _path proves all parents, even when the prospective leaf does not exist.
    engine._path(probe)
    archive_dir.mkdir(parents=True, exist_ok=True)
    engine._path(probe)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    import tempfile

    def save(target, data):
        with open(target, 'wb' if isinstance(target, int) else 'xb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())

    fd, filename = tempfile.mkstemp(prefix=path.stem + '-' + stamp + '-', suffix=path.suffix, dir=archive_dir)
    save(fd, raw)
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
        provenance = json.dumps({'schema': 1, 'view': relative,
                                 'archive': Path(filename).name,
                                 'sha256': expected_hash, 'aliases': aliases},
                                ensure_ascii=False, sort_keys=True).encode('utf-8')
        if len(provenance) > 65536:
            raise ValueError('receipt view alias provenance exceeds size limit')
        save(filename + '.provenance.json', provenance)
    # The names must be on disk as well before the original is destroyed.
    from beyin_v3_notes import _fsync_parent
    _fsync_parent(Path(filename))
    _fsync_parent(path)
    # Preserve a concurrent user edit as a conflict; the first bytes remain archived.
    path = engine._path(relative, existing=True)
    if _digest(path.read_bytes()) != expected_hash:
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
            engine._path(_relative(engine, archive_dir / 'probe.md'))
        except (ValueError, OSError):
            warnings.append({'source': _relative(engine, archive_dir),
                             'reason': 'receipt view provenance directory unsafe'})
            continue
        for sidecar in sorted(archive_dir.glob('*.md.provenance.json')):
            relative = _relative(engine, sidecar)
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
                engine._path(_relative(engine, archive), existing=True)
                with archive.open('rb') as handle:
                    if hashlib.file_digest(handle, 'sha256').hexdigest() != data.get('sha256'):
                        raise ValueError('receipt view archive digest mismatch')
                sources = [isinstance(item, dict) and item.get('source') for item in data['aliases']]
                if not all(isinstance(source, str) for source in sources):
                    raise ValueError('invalid receipt view alias')
                for source in sources:
                    with suppress(ValueError, OSError):
                        _, resolved = engine._scan_path(source)
                        if _digest(resolved.read_bytes()) == data['sha256']:
                            aliases.add(source)
            except (ValueError, OSError, KeyError, TypeError) as exc:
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
    with suppress(OSError):
        return set() if receipts_dir.is_symlink() or not receipts_dir.is_dir() else set(os.listdir(receipts_dir))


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


def receipt_view_plan(engine, db, warnings, *, events=None):
    """Before the source scan, plan paths with every claim withheld. Never publish stale evidence."""
    return _receipt_view_contents(engine, db, warnings, plan_only=True, events=events)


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
                           released_format=False, plan_only=False, events=None, redirected=None):
    """Only ownership comparisons may include human daily paths or reproduce V3.10–12 bytes.
    Never write those comparisons: legacy views did not redact private claims."""
    from beyin_v3_preferences import read_daily_layout
    layout = read_daily_layout(engine.root)
    if layout == 'off' and not include_human_daily:
        return {}
    tracked = {row[0] for row in receipt_view_rows(db)}
    historical = historical_receipts(engine.state)
    zone = _local_zone()
    grouped = defaultdict(list)
    if events is None:
        events = [json.loads(payload) for event_id, payload in db.execute('SELECT id, payload FROM receipts ORDER BY id')
                  if receipt_sources is None or _receipt_source(event_id) in receipt_sources]
    elif receipt_sources is not None:
        events = [event for event in events if _receipt_source(event['event_id']) in receipt_sources]
    hidden, protected = set(), {}
    if not (released_format or plan_only):
        hidden = _hidden_ref_sources(
            db, [ref for event in events for ref in _event_refs(event)], engine.root,
            may_be_missing={_receipt_source(event['event_id']) for event in events if external_work_reason(event)},
            redirected=redirected)
        protected = protected_receipt_refs(db, events, engine.root, hidden)
    for event in events:
        source = _receipt_source(event['event_id'])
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


def _reads_as_view(text):
    from beyin_v3_sync import parse
    metadata = parse(text)[0]
    return metadata.get('generated') is True and metadata.get('kind') == 'receipt-index'


def _human_daily(engine, relative, tracked, warnings=None):
    """Unowned flat notes without receipt-index metadata win, including during recovery."""
    if not relative.startswith('daily/') or relative.startswith('daily/v3/'):
        return False
    try:
        # Prove the path even of a tracked view: a symlink or unreadable daily is skipped, not a failed sync.
        path = engine._path(relative)
        if relative in tracked or not path.exists():
            return False
        with suppress(ValueError):  # also an undecodable file
            return not _reads_as_view(path.read_text(encoding='utf-8'))
        return True
    except (ValueError, OSError) as exc:
        issue = {'source': relative, 'reason': str(exc)}
        if warnings is not None and issue not in warnings:
            warnings.append(issue)
        return True


def _durable_receipt_quarantine(engine, db, sources, warnings, persist=True):
    """Immutable per-receipt markers survive state loss. A marker hides only its event id, not every future
    receipt referring to a human daily that reuses the former view's path."""
    atomic = engine.projection_helpers()[1]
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
        digest = _digest(ident)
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
                data = _small_json(path, 4096)
                if data != expected or type(data.get('schema')) is not int:
                    raise ValueError('invalid receipt quarantine marker')
            elif persist:
                atomic(path, json.dumps(expected, ensure_ascii=True, sort_keys=True) + '\n')
            checked_marker = True
        except (ValueError, OSError) as exc:
            warnings.append({'source': relative, 'reason': 'receipt quarantine provenance unavailable: ' + str(exc)})
            durable = False
    # Flush both directory entries before allowing retirement.
    # atomic only tries to flush the directory. Before a view may be removed it must have worked,
    # also for receipts/ itself if created here.
    from beyin_v3_notes import _fsync_parent
    if persist and checked_marker:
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


def _adopt_stale_receipt_views(engine, db, desired, tracked):
    """Recover stale ownership without calling possibly edited bytes engine-authored."""
    discovered = dict(getattr(engine, 'discovered_receipt_views', {}))
    # _scan does not parse a path already known as an alias, so its header is proved here.
    for relative in getattr(engine, 'receipt_view_sources', ()):
        if (relative in desired or relative in tracked or relative in discovered or
                not is_receipt_view_source(relative, proven=True)):
            continue
        with suppress(ValueError, OSError):
            raw = engine._path(relative, existing=True).read_bytes()
            if _reads_as_view(raw.decode('utf-8')):
                discovered[relative] = _digest(raw)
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
            _digest(expected), _digest(_receipt_lf(expected))) else ''
        db.execute(f'INSERT INTO {_receipt_view_table(relative)} VALUES (?,?)', (relative, tracked[relative]))


_VIEW_LINK = re.compile(rb'\[\[(receipts/[0-9a-f]{64}\.md)(?:\||\]\])')


def _receipt_view_matches(engine, db, relative, raw, tracked):
    """Require exact tracked bytes or a complete reconstruction proving only line endings changed."""
    if not tracked:
        return False
    normalized = _receipt_lf(raw)
    if _digest(normalized) == tracked:
        return True  # The previous writer used LF throughout.
    sources = {item.decode('ascii') for item in _VIEW_LINK.findall(raw)}
    for released_format in (False, True) if sources else ():
        candidates = _receipt_view_contents(engine, db, include_human_daily=True, receipt_sources=sources,
                                            released_format=released_format)
        candidate = candidates.get(relative) or candidates.get(_other_layout(relative))
        if (candidate is not None and _digest(candidate) == tracked and
                normalized == _receipt_lf(candidate.encode('utf-8'))):
            return True
    return False


def follow_relinked_views(engine, db, relinked):
    """Accept link updates only when undoing them reproduces the exact tracked view."""
    for relative, tracked in receipt_view_rows(db):
        try:
            raw = engine._path(relative, existing=True).read_bytes()
        except (ValueError, OSError):
            continue  # the projection reports it
        written = raw
        for source in _VIEW_LINK.findall(raw):
            if source.decode('ascii') in relinked:
                # A summary read from a CRLF receipt keeps its final CR (_receipt_event); no text follows from it.
                old, new = (_receipt_lf(_literal_unclosed_tags(summary.removesuffix('\r'))).encode('utf-8')
                            for summary in relinked[source.decode('ascii')])
                written = written.replace(new, old)
        if written != raw and _digest(written) == tracked:
            db.execute(f'UPDATE {_receipt_view_table(relative)} SET hash=? WHERE path=?', (_digest(raw), relative))


def project_receipts(engine, db, warnings=None, recover_views=False, recovered=None, desired=None,
                     allow_view_writes=True):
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
    _adopt_stale_receipt_views(engine, db, desired, tracked)
    conflicts = []
    # Then the proven views that are no longer projected, e.g. a UTC-named daily/v3 file after #149.
    for relative in (*desired, *sorted(tracked.keys() - desired.keys())):
        if relative in desired and _human_daily(engine, relative, tracked, warnings):
            continue
        reason = _settle_receipt_view(engine, db, relative, desired.get(relative), tracked.get(relative),
                                      recover_views, recovered)
        if reason:
            conflicts.append({'source': relative, 'reason': reason})
    refresh_gaps(engine, db)
    return conflicts


def _settle_receipt_view(engine, db, relative, content, tracked, recover_views, recovered):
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
    old, new = (None if data is None else _digest(data) for data in (raw, content))
    if raw is None:
        edited = retire and path.exists()  # a folder took the name
    else:
        edited = (old not in (tracked, new) and (retire or _receipt_lf(raw) != content.encode('utf-8'))
                  and not _receipt_view_matches(engine, db, relative, raw, tracked))
    if edited and not recover_views:
        if tracked is None:
            return 'untracked receipt view preserved'
        return 'manual receipt view edit preserved' + ('; view no longer generated' if retire else '')

    def unchanged():
        current = None if not retire and not path.exists() else _digest(path.read_bytes())
        if current != old:
            raise ValueError('receipt view changed during projection')

    try:
        if edited:
            archive = _archive_receipt_view(engine, path, old)
        if not retire and old != new:
            engine.projection_helpers()[1](path, content, before_replace=unchanged)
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
        recovered.append({'source': relative, 'archive': _relative(engine, archive),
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


def _note_frontmatter(path):
    with path.open('rb') as handle:  # frontmatter only; a whole (possibly evicted) note is never read
        raw = handle.read(4096)
        while (raw.removeprefix(b'\xef\xbb\xbf').startswith(b'---') and raw.find(b'\n---', 3) == -1
               and len(raw) < 1024 * 1024 and (more := handle.read(len(raw)))):
            raw += more
    from beyin_v3_hygiene import note_text
    head = note_text(raw)
    end_idx = head.find('\n---', 3) if head.startswith('---') else -1
    return head[3:end_idx] if end_idx != -1 else ''


def is_distillation(vault, relative):
    if not is_distilled_note(relative):
        return False
    try:
        return not _FRONTMATTER_GENERATED.search(_note_frontmatter(Path(vault) / relative))
    except OSError:
        return False


def knowledge_freshness(vault, db, now=None):
    now = time.time() if now is None else now
    from beyin_v3_hygiene import _archive, note_text, private_note, sensitive_source
    from beyin_v3_index import path_excluded
    vault = Path(vault)
    excluded = _excluded_keys(db) if db is not None else (frozenset(), frozenset())
    latest_mtime = latest_source = None
    for root in DISTILLATION_ROOTS:
        for path in sorted((vault / root).rglob('*')):
            relative = path.relative_to(vault).as_posix()
            if (path.is_symlink() or not path.is_file() or not is_distilled_note(relative) or
                    path_excluded(relative, *excluded) or '/.' in relative or any(map(_archive, relative.split('/')[1:-1]))):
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
                latest_mtime, latest_source = mtime, relative

    if latest_source:
        hidden = True  # the date is enough; doctor does not name a private note
        with suppress(OSError), (vault / latest_source).open('rb') as handle:
            # Not the header cut above: one that never closes is private too.
            hidden = private_note(note_text(handle.read(1024 * 1024)))
        # doctor says these folders are skipped, so it dates such a note without naming it.
        if hidden or sensitive_source(latest_source):
            latest_source = None
    total = since = 0
    # A store error propagates: doctor reports "unavailable" instead of a silent zero.
    for _, created in _stamped_receipts(db) if db is not None else ():
        total += 1
        since += latest_mtime is None or created >= latest_mtime
    days = max(0, int((now - latest_mtime) / 86400)) if latest_mtime is not None else None
    return {'last_distilled_at': latest_mtime, 'days_ago': days, 'receipts_since': since,
            'total_receipts': total, 'latest_source': latest_source}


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
    except (OSError, ValueError) as exc:
        return isinstance(exc, (FileNotFoundError, NotADirectoryError))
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
