"""Incremental embedding index and ranking for the optional embedding candidate source.

Storage: `embedding-index.sqlite3` in the state directory (0600), derived data that can be
deleted at any time. It holds vectors, record ids, content hashes and passage offsets; no
note text, no titles, no paths, no prompts and no prompt vectors.

    meta(key, value)                       schema, fingerprint (provider + model + endpoint), dim
    notes(record_id, content_hash, blocks, dim, indexed_at, capped)
    vectors(record_id, ordinal, start, end, data)
        ordinal 0 = the whole-note vector ("title\\ntext", at most NOTE_CHARS characters);
        ordinal 1.. = one vector per passage of beyin_v3_passage.split_blocks (the engine's own
        heading-aware blocks, so a best passage maps straight onto the evidence spans the
        Jev card and the delivery already use), at most MAX_PASSAGES per note; `capped` counts
        the blocks past that bound. A note with a single block has no separate passage vector:
        its passage score is its note score.
        data = float32 little-endian, unit length; every vector of the index has meta `dim`.

Incremental: a note whose content hash (title, text, source, block parameters) is unchanged
costs nothing. A changed note loses its rows at once (it stays reachable lexically) and is
embedded again; a note that is deleted, superseded or no longer eligible is purged, also when
embedding is off or no key is set (purging is local). A note whose rows do not match the index
dimension is treated as changed. A change of provider, model or endpoint empties the index.
Requests per update and per day are bounded (beyin_v3_embedding.DEFAULTS); a failing or slow
API ends the update, never the caller.

Progress is guaranteed: a note never needs more than one request (1 + MAX_PASSAGES <= BATCH
texts), notes are packed whole into batches smallest first, and every finished batch is
written at once. One long note can therefore neither block the notes after it nor make every
update re-send the same texts.
"""
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import math
from operator import mul
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time

import beyin_v3_embedding as settings

INDEX_NAME = 'embedding-index.sqlite3'
LOCK_NAME = 'embedding-index.lock'
# 2: notes.capped, meta dim, at most MAX_PASSAGES passage vectors per note. A schema-1 file is
# dropped and rebuilt by the next update (derived data).
SCHEMA = 2
CHUNKER_VERSION = 1
NOTE_CHARS = 6000
# Passage vectors per note. With the whole-note vector a note is at most settings.BATCH texts,
# i.e. one request, so every update that can send one request finishes at least one note. A
# note with more blocks keeps vectors for its first MAX_PASSAGES blocks; the rest of it is
# reachable by words only (lexical search) and `embedding status` counts it as capped. 31
# passages cover ~28,000 characters of text (900-character blocks).
MAX_PASSAGES = settings.BATCH - 1
CAPPED_REASON = ('passage_cap: notes with more than %d passages get vectors for the whole note and their first %d '
                 'passages; later passages are found by words only' % (MAX_PASSAGES, MAX_PASSAGES))
# A round of index requests starts only with at least this many seconds left before the update's
# deadline (index_seconds); its requests time out at the deadline.
MIN_INDEX_REQUEST = 1.0
# Ranking: score(note) = NOTE_WEIGHT * cos(prompt, whole-note vector)
#                      + (1 - NOTE_WEIGHT) * max cos(prompt, passage vector).
# beyin-retrieval-eval docs/RETRIEVAL-SYSTEM.md "Tur 2" (R4-R7): on the 95-note Turkish dev
# corpus (tune half) + v1 + the v1-derived long-note set, alpha 0 / 0.25 / 0.5 / 0.75 / 1 gave
# 55+98+95 / 56+98+97 / 57+98+98 / 57+97+95 / 58+97+86 correct@1; validate confirmed 0.5
# (71 vs 68 for the whole-note vector alone). The whole-note half says "the note as a whole
# is about this", the passage half keeps an answer buried in one section of a long note
# findable (whole-note alone: 86/100 vs 98/100 on the long-note set). Lexical bonuses hurt
# there and are not used.
NOTE_WEIGHT = 0.5
# Notes found by meaning offered to Jev per hook turn (the loose pool still holds AUTO_POOL
# cards in all) and to `context --jev`. The benchmark's Jev gate used the embedding top 5.
HOOK_POOL = 5
MANUAL_POOL = 8
# Ungated results returned by `context --embedding` (the user's --limit, capped here).
EXPLICIT_LIMIT = 10
EXCERPT_CHARS = 600
# Index requests in flight at once (each carries settings.BATCH texts). A first build of ~100 notes
# (~360 texts) took 25 s one request at a time on 2026-12-02 (~3 s per request).
INDEX_CONCURRENCY = 4


def index_path(state):
    return Path(state) / INDEX_NAME


def pack(vector):
    data = array('f', vector)
    if sys.byteorder == 'big':
        data.byteswap()
    return data.tobytes()


def unpack(blob):
    data = array('f')
    data.frombytes(blob)
    if sys.byteorder == 'big':
        data.byteswap()
    return data


def content_hash(record):
    from beyin_v3_passage import BLOCK_TARGET, BLOCK_OVERLAP
    blob = json.dumps([CHUNKER_VERSION, BLOCK_TARGET, BLOCK_OVERLAP, NOTE_CHARS, MAX_PASSAGES, str(record.get('title') or ''),
                       record.get('text', ''), str(record.get('source', ''))], ensure_ascii=False)
    return hashlib.sha256(blob.encode('utf-8', 'surrogatepass')).hexdigest()


def remote_allowed(record):
    """beyin_v3_jev.remote_allowed, the Jev remote rule. Not imported from there: that module loads
    the Jev client, which a user of `context --embedding` alone never needs. PrivacyTest pins the
    two over every combination of the three fields."""
    from beyin_v3 import effective_visibility
    return (effective_visibility(record) in ('public', 'internal') and record.get('remote_allowed', True) is True
            and record.get('sensitivity', 'internal') in ('public', 'internal', 'normal'))


def _blocks(record):
    from beyin_v3_passage import split_blocks
    return split_blocks(record['text'])


def texts_for(record, blocks=None):
    """[(ordinal, start, end, embedded text)]: the whole-note vector first, then at most
    MAX_PASSAGES passages."""
    title = str(record.get('title') or '')
    text = record['text']
    out = [(0, 0, len(text), (title + '\n' + text)[:NOTE_CHARS])]
    blocks = _blocks(record) if blocks is None else blocks
    if len(blocks) > 1:
        for number, (head, start, end) in enumerate(blocks[:MAX_PASSAGES], 1):
            lead = title + ('\n' + head if head else '')
            out.append((number, start, end, ((lead + '\n\n') if lead else '') + text[start:end]))
    return out


def capped_blocks(blocks):
    return max(0, len(blocks) - MAX_PASSAGES) if len(blocks) > 1 else 0


def indexable(store):
    """Records whose text may be sent to the provider, by id. Jev's remote rules apply.

    The internal-audience eligibility (visibility, trust, rejected inferences, sensitive
    source paths, current source hash), minus superseded records, daily/ and receipts/ and the
    configured strict_exclude folders (the loose pool never admits them), minus anything
    private, local-only or sensitive (remote_allowed), minus text the secret scan matches.
    """
    from beyin_v3_passage import settings as passage_settings, _path_key
    from beyin_v3_secrets import redact
    records = store._records()
    eligible, _stale = store._eligible('internal', None, records=records)
    superseded = store._superseded_ids(records)
    prefixes = tuple(_path_key(p) for p in passage_settings(store.state_dir).get('exclude', ()))
    out = {}
    for record in eligible:
        source = str(record.get('source', ''))
        key = _path_key(source)
        if (record['id'] in superseded or source.startswith(store.STRICT_EXCLUDE) or key.startswith('receipts/')
                or (prefixes and key.startswith(prefixes)) or not str(record.get('text', '')).strip()
                or not remote_allowed(record)):
            continue
        if redact(str(record.get('title') or '') + '\n' + record['text'], store.state_dir)[1]:
            continue
        out[record['id']] = record
    return out


_TABLES = """
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS notes(record_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL,
                                     blocks INTEGER NOT NULL, dim INTEGER NOT NULL, indexed_at REAL NOT NULL,
                                     capped INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS vectors(record_id TEXT NOT NULL, ordinal INTEGER NOT NULL, start INTEGER NOT NULL,
                                       end INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY(record_id, ordinal));
"""


def _connect(state, write):
    path = index_path(state)
    if write:
        if path.is_symlink():
            raise OSError('index_unsafe')
        fresh = not path.exists()
        db = sqlite3.connect(str(path), timeout=1.0)
        if fresh:
            os.chmod(path, 0o600)
        schema = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() and \
            dict(db.execute('SELECT key, value FROM meta')).get('schema')
        if schema is not None and schema != str(SCHEMA):
            # Another layout (an older build of this feature): derived data, dropped and rebuilt.
            db.executescript('DROP TABLE IF EXISTS vectors; DROP TABLE IF EXISTS notes; DROP TABLE IF EXISTS meta;')
        db.executescript(_TABLES)
        return db
    if not path.is_file() or path.is_symlink():
        return None
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.5)


@contextmanager
def _writer_lock(state):
    """Non-blocking: a second index update skips (index_busy) instead of paying for the same vectors.
    Contention reads the same on Windows (msvcrt raises OSError) as on POSIX (BlockingIOError)."""
    with settings.file_lock(Path(state) / LOCK_NAME, 0.0):
        yield


def _purge(store, db, stats):
    """Local, no network: drop the vectors of every note that is gone, changed, no longer
    eligible (private, local-only, sensitive, superseded, excluded path, secret) or whose rows
    do not match the index dimension. Returns (eligible records, their content hashes)."""
    wanted = indexable(store)
    stats['notes'] = len(wanted)
    hashes = {ident: content_hash(record) for ident, record in wanted.items()}
    known = dict(db.execute('SELECT record_id, content_hash FROM notes'))
    meta = dict(db.execute('SELECT key, value FROM meta'))
    index_dim = int(meta['dim']) if str(meta.get('dim', '')).isdigit() else None
    broken = {row[0] for row in db.execute(
        'SELECT n.record_id FROM notes n LEFT JOIN vectors v ON v.record_id = n.record_id GROUP BY n.record_id '
        'HAVING COUNT(v.record_id) != n.blocks + 1 OR SUM(length(v.data) != 4 * n.dim) > 0 OR (? IS NOT NULL AND n.dim != ?)',
        (index_dim, index_dim))}
    stale = [ident for ident, digest in known.items() if hashes.get(ident) != digest or ident in broken]
    if stale:
        with db:
            db.executemany('DELETE FROM vectors WHERE record_id=?', [(i,) for i in stale])
            db.executemany('DELETE FROM notes WHERE record_id=?', [(i,) for i in stale])
        stats['purged'] = sum(1 for i in stale if i not in wanted)
        if broken:
            stats['dimension_mismatch'] = len(broken & set(stale))
    # Orphan vectors (a crash between two statements) never outlive their note row.
    with db:
        db.execute('DELETE FROM vectors WHERE record_id NOT IN (SELECT record_id FROM notes)')
    return wanted, hashes


def update_index(store, *, transport=None, reason='sync', max_calls=None, deadline=None, network=True):
    """Bring the index in line with the indexable records. Never raises; returns counters.

    Purging is local and always runs on an existing index file, whatever the mode, key or
    `network`. Embedding new or changed notes needs mode shadow/on, a key and network=True.
    One failing request ends this update; what was embedded before it is kept, the rest stays
    pending for the next update.
    """
    started = time.monotonic()
    state = store.state_dir
    stats = dict(reason=reason, status='ok', notes=0, unchanged=0, embedded=0, pending=0, purged=0,
                 texts=0, http_requests=0, failed_requests=0, capped=0)
    config = None
    try:
        config = settings.load_config(state)
    except (ValueError, OSError) as exc:
        stats.update(status='config_invalid', code=str(exc) if str(exc) == 'provider_unknown' else 'config_invalid')
    if config is not None:
        if config['mode'] == 'off':
            stats['status'] = 'off'
        elif not network:
            stats.update(status='skipped', code='network_not_requested')
        elif not settings.key_of(config):
            stats.update(status='skipped', code='credentials_missing')
    local_only = stats['status'] != 'ok'
    if local_only and not index_path(state).exists():
        return stats
    budget = (config['max_calls_per_sync'] if max_calls is None else max_calls) if config else 0
    if deadline is None and config:
        deadline = started + config['index_seconds']
    try:
        with _writer_lock(state):
            db = _connect(state, True)
            try:
                if local_only:
                    _purge(store, db, stats)
                else:
                    _update(store, db, config, stats, budget, transport, deadline)
            finally:
                db.close()
    except BlockingIOError:
        if not local_only:
            stats.update(status='skipped', code='index_busy')
    except (OSError, sqlite3.Error):
        if not local_only:
            stats.update(status='degraded', code='index_unavailable')
    except Exception:  # an index update never fails its caller (sync, worker, context)
        if not local_only:
            stats.update(status='degraded', code='index_failed')
    stats['ms'] = round((time.monotonic() - started) * 1000, 1)
    if stats['http_requests'] or stats['purged'] or (stats['status'] != 'ok' and not local_only):
        settings.log_call(state, dict(event='index_update', mode=config['mode'] if config else 'off', outcome=stats['status'],
                                      notes=stats['embedded'], pending=stats['pending'], purged=stats['purged'],
                                      capped=stats['capped'], failed_requests=stats['failed_requests'],
                                      code=stats.get('code'), latency_ms=stats['ms']))
    return stats


def _reset(db, fingerprint, config):
    with db:
        db.execute('DELETE FROM vectors')
        db.execute('DELETE FROM notes')
        db.execute('DELETE FROM meta')
        db.executemany('INSERT INTO meta VALUES (?,?)', [('schema', str(SCHEMA)), ('fingerprint', fingerprint),
                                                          ('model', config['model'])])


def _batches(todo, plans):
    """Whole notes packed into requests of at most settings.BATCH texts, in `todo` order."""
    out, current = [], []
    for ident in todo:
        items = [(ident,) + item for item in plans[ident]]
        if current and len(current) + len(items) > settings.BATCH:
            out.append(current)
            current = []
        current.extend(items)
    if current:
        out.append(current)
    return out


def _update(store, db, config, stats, budget, transport, deadline):
    fingerprint = settings.fingerprint(config)
    meta = dict(db.execute('SELECT key, value FROM meta'))
    if meta.get('fingerprint') != fingerprint or meta.get('schema') != str(SCHEMA):
        _reset(db, fingerprint, config)
        stats['rebuilt'] = bool(meta)
    wanted, hashes = _purge(store, db, stats)
    known = dict(db.execute('SELECT record_id, content_hash FROM notes'))
    stats['unchanged'] = sum(1 for ident in wanted if known.get(ident) == hashes[ident])
    todo = [ident for ident in wanted if known.get(ident) != hashes[ident]]
    blocks = {ident: _blocks(wanted[ident]) for ident in todo}
    plans = {ident: texts_for(wanted[ident], blocks[ident]) for ident in todo}
    # Smallest notes first: a first build of a large vault makes most notes findable early,
    # and a long note waits behind the short ones instead of in front of them.
    todo.sort(key=lambda ident: (len(plans[ident]), ident))
    batches = _batches(todo, plans)
    meta = dict(db.execute('SELECT key, value FROM meta'))
    index_dim = int(meta['dim']) if str(meta.get('dim', '')).isdigit() else None
    done = set()
    position = 0
    while position < len(batches):
        if stats['http_requests'] >= budget:
            stats['code'] = 'sync_budget_reached'
            break
        remaining = (deadline - time.monotonic()) if deadline is not None else config['index_timeout']
        if remaining < MIN_INDEX_REQUEST:
            stats['code'] = 'deadline_reached'
            break
        # A round can always finish before the deadline: its requests time out at it.
        timeout = min(config['index_timeout'], remaining)
        round_ = batches[position:position + min(INDEX_CONCURRENCY, budget - stats['http_requests'])]

        def send(batch):
            try:
                return settings.embed(store.state_dir, config, [item[4] for item in batch], purpose='index',
                                      timeout=timeout, transport=transport, path='index')
            except settings.EmbeddingError as exc:
                return exc
        if len(round_) == 1:
            results = [send(round_[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(round_)) as pool:
                results = list(pool.map(send, round_))
        position += len(round_)
        failed = None
        for batch, result in zip(round_, results):
            if isinstance(result, settings.EmbeddingError):
                failed = failed or result
                if result.sent:  # sent and failed: counted, never as a success
                    stats['http_requests'] += 1
                    stats['failed_requests'] += 1
                continue
            stats['http_requests'] += 1
            dim = len(result[0])
            if index_dim is None or dim != index_dim:
                if index_dim is not None:
                    # The provider changed the model's dimension: what is stored cannot be compared
                    # with new prompts any more. Start over with this batch.
                    with db:
                        db.execute('DELETE FROM vectors')
                        db.execute('DELETE FROM notes')
                    done.clear()
                    stats['rebuilt'] = True
                    stats['code'] = 'dimension_changed'
                index_dim = dim
                with db:
                    db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('dim', str(dim)))
            stats['texts'] += len(batch)
            vectors = {}
            for item, vector in zip(batch, result):
                vectors.setdefault(item[0], []).append((item[1], item[2], item[3], vector))
            with db:
                for ident, rows in vectors.items():
                    db.executemany('INSERT OR REPLACE INTO vectors VALUES (?,?,?,?,?)',
                                   [(ident, o, s, e, pack(v)) for o, s, e, v in rows])
                    capped = capped_blocks(blocks[ident])
                    db.execute('INSERT OR REPLACE INTO notes VALUES (?,?,?,?,?,?)',
                               (ident, hashes[ident], len(rows) - 1, dim, time.time(), capped))
                    done.add(ident)
                    if capped:
                        stats['capped'] += 1
        if failed is not None:
            stats.update(status='degraded', code=failed.code)
            break
    stats['embedded'] = len(done)
    stats['pending'] = len(todo) - len(done)


def index_stats(state, config):
    db = _connect(state, False)
    if db is None:
        return dict(present=False)
    try:
        meta = dict(db.execute('SELECT key, value FROM meta'))
        if meta.get('schema') != str(SCHEMA):
            return dict(present=True, notes=0, passages=0, vectors=0, bytes=index_path(state).stat().st_size,
                        model=meta.get('model'), matches_config=False, last_indexed_at=None, capped_notes=0)
        notes, blocks, capped = db.execute('SELECT COUNT(*), COALESCE(SUM(blocks), 0), '
                                           'COALESCE(SUM(capped > 0), 0) FROM notes').fetchone()
        vectors = db.execute('SELECT COUNT(*) FROM vectors').fetchone()[0]
        last = db.execute('SELECT MAX(indexed_at) FROM notes').fetchone()[0]
    except sqlite3.Error:
        return dict(present=True, error='index_unreadable')
    finally:
        db.close()
    size = index_path(state).stat().st_size
    out = dict(present=True, notes=notes, passages=blocks, vectors=vectors, bytes=size,
               model=meta.get('model'), dim=int(meta['dim']) if str(meta.get('dim', '')).isdigit() else None,
               matches_config=meta.get('fingerprint') == settings.fingerprint(config),
               last_indexed_at=round(last, 3) if last else None, capped_notes=capped)
    if capped:
        out['capped_reason'] = CAPPED_REASON
    return out


def delete_index(state):
    """`embedding off --purge`: delete the derived index (and SQLite side files). True if one existed.
    Refused (index_busy) while an update holds the writer lock."""
    path = index_path(state)
    existed = path.exists() or path.is_symlink()
    try:
        with _writer_lock(state):
            for name in (INDEX_NAME, INDEX_NAME + '-journal', INDEX_NAME + '-wal', INDEX_NAME + '-shm'):
                (Path(state) / name).unlink(missing_ok=True)
    except BlockingIOError:
        raise ValueError('index_busy') from None
    return existed


# ------------------------------------------------------------------ ranking

def load(state, fingerprint, allowed=None, hashes=None):
    """{record_id: (note vector, [(start, end, vector)])} for the current fingerprint and schema.

    `hashes`, when given, receives {record_id: content hash the vectors were made from}. A note
    whose rows do not all have the index dimension (a damaged blob, a partial write) is left out
    here and re-embedded by the next update; it is never compared on a truncated dot product.
    Raises sqlite3.Error when the file cannot be read; Lookup turns that into a diagnostic.
    """
    db = _connect(state, False)
    if db is None:
        return {}
    try:
        meta = dict(db.execute('SELECT key, value FROM meta'))
        if meta.get('fingerprint') != fingerprint or meta.get('schema') != str(SCHEMA):
            return {}
        index_dim = int(meta['dim']) if str(meta.get('dim', '')).isdigit() else None
        notes = {ident: (digest, dim) for ident, digest, dim in db.execute('SELECT record_id, content_hash, dim FROM notes')}
        out, bad = {}, set()
        for ident, ordinal, start, end, data in db.execute(
                'SELECT v.record_id, v.ordinal, v.start, v.end, v.data FROM vectors v JOIN notes n '
                'ON n.record_id = v.record_id ORDER BY v.record_id, v.ordinal'):
            if (allowed is not None and ident not in allowed) or ident in bad:
                continue
            dim = notes[ident][1]
            if index_dim is None or dim != index_dim or not isinstance(data, bytes) or len(data) != 4 * dim:
                bad.add(ident)
                out.pop(ident, None)
                continue
            entry = out.setdefault(ident, [None, []])
            if ordinal == 0:
                entry[0] = unpack(data)
            else:
                entry[1].append((start, end, unpack(data)))
        found = {k: v for k, v in out.items() if v[0] is not None}
        if hashes is not None:
            hashes.update({k: notes[k][0] for k in found})
        return found
    finally:
        db.close()


def rank(vectors, query_vector):
    """[(record_id, score, note_cos, passage_cos, (start, end) or None)] best first.
    Only vectors of the prompt's dimension are compared."""
    out = []
    size = len(query_vector)
    for ident, (note, passages) in vectors.items():
        if len(note) != size:
            continue
        note_cos = sum(map(mul, query_vector, note))
        best, span = note_cos, None
        for start, end, vector in passages:
            if len(vector) != size:
                continue
            cosine = sum(map(mul, query_vector, vector))
            if span is None or cosine > best:
                best, span = cosine, (start, end)
        out.append((ident, NOTE_WEIGHT * note_cos + (1 - NOTE_WEIGHT) * best, note_cos, best, span))
    out.sort(key=lambda item: (-item[1], item[0]))
    return out


class Lookup:
    """One prompt embedding, started in a thread so it overlaps the lexical candidate work."""

    def __init__(self, state, config, query, timeout, transport=None, path='hook'):
        self.state, self.config, self.timeout = state, config, timeout
        self.mode = config['mode']
        self.query = settings.query_text(query)
        self.vector = None
        self.code = None
        self.started = time.monotonic()
        self.elapsed = None
        self._all = []
        self._hashes = {}
        self._logged = False
        self._thread = threading.Thread(target=self._run, args=(transport, path), daemon=True)
        self._thread.start()

    def _run(self, transport, path):
        try:
            self.vector = settings.embed(self.state, self.config, [self.query], purpose='query',
                                         timeout=self.timeout, transport=transport, path=path)[0]
        except settings.EmbeddingError as exc:
            self.code = exc.code
        except Exception:
            self.code = 'request_failed'

    def ranked(self, allowed=None, until=None):
        """Ranked candidates among `allowed` ids, or [] after a failure or timeout.

        Waits for the request at most until its own timeout, and never past `until` (a
        time.monotonic() value). Any error reading or ranking the index is a diagnostic
        (`index_unreadable`), never an exception: the caller's turn goes on without it.
        """
        if self.elapsed is None:
            wait = max(0.0, self.timeout - (time.monotonic() - self.started)) + 0.05
            if until is not None:
                wait = max(0.0, min(wait, until - time.monotonic()))
            self._thread.join(wait)
            self.elapsed = time.monotonic() - self.started
            vector = self.vector
            if vector is None:
                self.code = self.code or 'deadline_exceeded'
            else:
                try:
                    self._all = rank(load(self.state, settings.fingerprint(self.config), hashes=self._hashes), vector)
                except Exception:
                    self._all, self._hashes = [], {}
                    self.code = 'index_unreadable'
        if self.code:
            return []
        return [item for item in self._all if allowed is None or item[0] in allowed]

    def current(self, record):
        """The vectors were made from this record's current text (not an edit the index has not seen)."""
        return self._hashes.get(record['id']) == content_hash(record)


def start_hook_lookup(store, query, *, strict_slots, timeout_cap, deadline=None, transport=None):
    """A running Lookup for the per-turn hook, or None when its result could not be used.

    Only when Jev can apply loose candidates (mode on, auto_context, measured thresholds,
    key present), a loose slot is free, the prompt passes the gate, a key is set, the index
    has vectors for this model and the daily budget allows. Otherwise no call is made.
    The caller treats a `shadow` lookup as a side measurement: Jev neither waits for it nor
    loses any of its timeout (beyin_v3_jev.auto_context).
    """
    from beyin_v3_jev import AUTO_POOL
    state = store.state_dir
    info = settings.inspect(state)
    if not info['valid'] or info['mode'] == 'off' or strict_slots >= AUTO_POOL:
        return None
    ready, _reason = settings.jev_ready(state)
    if not ready or settings.query_gate(state, query):
        return None
    config = info['config']
    if not settings.key_of(config) or settings.calls_today(state) >= config['max_calls_per_day']:
        return None
    stats = index_stats(state, config)
    if not stats.get('present') or not stats.get('notes') or not stats.get('matches_config'):
        return None
    # Leave Jev at least one second of the turn. The hook passes its own deadline; without one
    # (a direct caller) the Jev cap is the whole turn.
    room = (deadline - time.monotonic()) if deadline is not None else timeout_cap
    timeout = min(config['query_timeout'], room - 1.0)
    if timeout < 0.3:
        return None
    return Lookup(state, config, query, timeout, transport, 'hook')


def manual_lookup(store, query, *, timeout=5.0, transport=None, path='jev_context'):
    """(mode, Lookup) for the explicit commands, or (mode, None) with nothing sent."""
    info = settings.inspect(store.state_dir)
    if not info['valid'] or info['mode'] == 'off':
        return info['mode'], None, (info['diagnostics'] or ['embedding_off'])[0]
    config = info['config']
    reason = settings.query_gate(store.state_dir, query)
    if reason:
        return info['mode'], None, reason
    if not settings.key_of(config):
        return info['mode'], None, 'credentials_missing'
    lookup = Lookup(store.state_dir, config, query, min(timeout, 10.0), transport, path)
    return info['mode'], lookup, None


def clean(state, record):
    """Query-time recheck of what the index admitted: a note made local-only or one that a newly
    configured secret literal matches is never offered, even before the next index update."""
    from beyin_v3_secrets import redact
    return (remote_allowed(record) and str(record.get('text', '')).strip()
            and not redact(str(record.get('title') or '') + '\n' + record['text'], state)[1])


def manual_candidates(store, lookup, *, project, audience='internal', statuses=None):
    """`context --jev`: up to MANUAL_POOL notes found by meaning, in this project and audience.

    Mode shadow logs the count and returns []: the manual pool stays lexical.
    """
    from beyin_v3 import _allowed_statuses, _status_allowed, effective_visibility
    from beyin_v3_passage import _path_key
    records = store._records()
    eligible, _stale = store._eligible(audience, project, records=records)
    superseded = store._superseded_ids(records)
    statuses_ = _allowed_statuses(statuses)
    allowed = {r['id']: r for r in eligible if r['id'] not in superseded and _status_allowed(r, statuses_)
               and not str(r.get('source', '')).startswith(store.STRICT_EXCLUDE)
               and not _path_key(str(r.get('source', ''))).startswith('receipts/')
               and (audience != 'public' or effective_visibility(r) == 'public')}
    found = []
    for ident, *_rest in lookup.ranked(set(allowed)):
        if lookup.current(allowed[ident]) and clean(store.state_dir, allowed[ident]):
            found.append(allowed[ident])
            if len(found) >= MANUAL_POOL:
                break
    applied = not lookup.code and lookup.config['mode'] == 'on'
    if not lookup._logged:  # the pool is read twice (before and after the advisor call)
        lookup._logged = True
        event = 'jev_context' if applied else 'jev_context_degraded' if lookup.code else 'jev_context_shadow'
        settings.log_call(store.state_dir, dict(event=event, path='jev_context', mode=lookup.config['mode'],
                                                candidates=len(found)))
    return found if applied else []


def best_spans(record, span):
    """[(head, start, end)] of the best passage, matched to split_blocks; whole note if single."""
    from beyin_v3_passage import split_blocks
    blocks = split_blocks(record['text'])
    if span is not None:
        for head, start, end in blocks:
            if (start, end) == tuple(span):
                return [(head, start, end)]
    # A single-block note (no passage vector) or a span the current blocks no longer contain:
    # its opening block. The content hash makes the second case a race, not a steady state.
    return [blocks[0]] if blocks else [('', 0, len(record['text']))]


def semantic_passages(record, span):
    """(narrow, None, ref) like beyin_v3_evidence.loose_passages, for a note found by meaning:
    the card and the delivery start from the passage the embedding ranked best."""
    from beyin_v3_evidence import render_spans, reference
    from beyin_v3_passage import _partial
    spans = best_spans(record, span)
    text, _ = render_spans(record, spans)
    narrow = dict(record, text=text, text_truncated=_partial(record, [(record, h, s, e, '') for h, s, e in spans]))
    return narrow, None, reference(record, spans, 'loose')


def explicit_search(store, query, *, project=None, audience='internal', statuses=None, limit=5, transport=None):
    """`context --embedding`: ungated semantic results for a user-initiated lookup."""
    out = dict(gated=False, results=[],
               notice='Ungated semantic results: ranked by embedding similarity alone, not judged by Jev or by '
                      'word matches; the closest notes are listed even when none answers the query.')
    try:
        config = settings.load_config(store.state_dir)
    except (ValueError, OSError) as exc:
        return dict(out, mode='off', diagnostics=[str(exc) if str(exc) == 'provider_unknown' else 'config_invalid'])
    out['mode'] = config['mode']
    if config['mode'] == 'off':
        return dict(out, diagnostics=['embedding_off'], hint='beyin.py embedding on')
    out['index'] = update_index(store, transport=transport, reason='context')
    mode, lookup, reason = manual_lookup(store, query, transport=transport, path='context')
    if lookup is None:
        return dict(out, diagnostics=[reason])
    from beyin_v3 import _allowed_statuses, _status_allowed, effective_visibility
    eligible = {r['id']: r for r in indexable(store).values()}
    scoped, _stale = store._eligible(audience, project)
    allowed_statuses = _allowed_statuses(statuses)
    allowed = {r['id'] for r in scoped if r['id'] in eligible and _status_allowed(r, allowed_statuses)
               and (audience != 'public' or effective_visibility(r) == 'public')}
    ranked = lookup.ranked(allowed)
    if lookup.code:
        return dict(out, diagnostics=[lookup.code])
    if mode == 'shadow':
        settings.log_call(store.state_dir, dict(event='explicit', path='context', mode='shadow', candidates=len(ranked)))
        return dict(out, diagnostics=['embedding_shadow'])
    from beyin_v3_evidence import render_spans
    ranked = [item for item in ranked if lookup.current(eligible[item[0]])]
    for ident, score, note_cos, passage_cos, span in ranked[:max(0, min(limit, EXPLICIT_LIMIT))]:
        record = eligible[ident]
        spans = best_spans(record, span)
        excerpt = render_spans(record, spans)[0]
        out['results'].append(dict(id=ident, title=record.get('title'), source=record.get('source'),
                                   source_sha256=record.get('source_sha256'), project=record.get('project'),
                                   score=round(score, 4), note_cosine=round(note_cos, 4),
                                   passage_cosine=round(passage_cos, 4), heading=spans[0][0],
                                   excerpt=excerpt[:EXCERPT_CHARS], excerpt_truncated=len(excerpt) > EXCERPT_CHARS))
    return out


# Order of the hook's loose pool when embedding is on (only then):
#   'lexical_first': words[0], passage[0], meaning[0], words[1], ... (phase-1 order plus a third list);
#   'meaning_first': meaning[0], words[0], passage[0], meaning[1], ...;
#   'meaning_block': the HOOK_POOL notes found by meaning first, then the phase-1 alternation.
# Chosen on the dev "tune" half only (70 deliverable questions, 17 controls; the three orders
# alternated per prompt in one installed-product run, 2026-12-02): correct@1 lexical_first 48,
# meaning_first 51, meaning_block 53; controls with a record 1 / 0 / 0. Among turns whose
# embedding call returned in time: 41/55, 47/58, 47/56 (docs/v3/EMBEDDING.md, "Parametreler").
HOOK_ORDER = 'meaning_block'


def merge_loose(by_words, by_passage, by_meaning, order=None):
    from beyin_v3_jev import _interleave
    order = HOOK_ORDER if order is None else order
    if order == 'meaning_block':
        return _interleave([list(by_meaning) + _interleave([by_words, by_passage])])
    groups = [by_words, by_passage, by_meaning] if order == 'lexical_first' else [by_meaning, by_words, by_passage]
    return _interleave(groups)
