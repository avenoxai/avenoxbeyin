"""Incremental embedding index and ranking for the optional embedding candidate source.

Storage: `embedding-index.sqlite3` in the state directory (0600), derived data that can be
deleted at any time. It holds vectors, record ids, content hashes and passage offsets; no
note text, no titles, no paths, no prompts and no prompt vectors.

    meta(key, value)                       schema, fingerprint (provider + model + endpoint)
    notes(record_id, content_hash, blocks, dim, indexed_at)
    vectors(record_id, ordinal, start, end, data)
        ordinal 0 = the whole-note vector ("title\\ntext", at most NOTE_CHARS characters);
        ordinal 1.. = one vector per passage of beyin_v3_passage.split_blocks (the engine's own
        heading-aware blocks, so a best passage maps straight onto the evidence spans the
        Jev card and the delivery already use). A note with a single block has no separate
        passage vector: its passage score is its note score.
        data = float32 little-endian, unit length.

Incremental: a note whose content hash (title, text, source, block parameters) is unchanged
costs nothing. A changed note loses its rows at once (it stays reachable lexically) and is
embedded again; a note that is deleted, superseded or no longer eligible is purged. A change
of provider, model or endpoint empties the index. Requests per update and per day are bounded
(beyin_v3_embedding.DEFAULTS); a failing or slow API ends the update, never the caller.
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
SCHEMA = 1
CHUNKER_VERSION = 1
NOTE_CHARS = 6000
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
    blob = json.dumps([CHUNKER_VERSION, BLOCK_TARGET, BLOCK_OVERLAP, NOTE_CHARS, str(record.get('title') or ''),
                       record.get('text', ''), str(record.get('source', ''))], ensure_ascii=False)
    return hashlib.sha256(blob.encode('utf-8', 'surrogatepass')).hexdigest()


def remote_allowed(record):
    """beyin_v3_jev.remote_allowed, the Jev remote rule (tests pin the two together)."""
    from beyin_v3 import effective_visibility
    return (effective_visibility(record) in ('public', 'internal') and record.get('remote_allowed', True) is True
            and record.get('sensitivity', 'internal') in ('public', 'internal', 'normal'))


def texts_for(record):
    """[(ordinal, start, end, embedded text)]: the whole-note vector first, then passages."""
    from beyin_v3_passage import split_blocks
    title = str(record.get('title') or '')
    text = record['text']
    out = [(0, 0, len(text), (title + '\n' + text)[:NOTE_CHARS])]
    blocks = split_blocks(text)
    if len(blocks) > 1:
        for number, (head, start, end) in enumerate(blocks, 1):
            lead = title + ('\n' + head if head else '')
            out.append((number, start, end, ((lead + '\n\n') if lead else '') + text[start:end]))
    return out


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


def _connect(state, write):
    path = index_path(state)
    if write:
        if path.is_symlink():
            raise OSError('index_unsafe')
        fresh = not path.exists()
        db = sqlite3.connect(str(path), timeout=1.0)
        if fresh:
            os.chmod(path, 0o600)
        db.executescript("""
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS notes(record_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL,
                                             blocks INTEGER NOT NULL, dim INTEGER NOT NULL, indexed_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS vectors(record_id TEXT NOT NULL, ordinal INTEGER NOT NULL, start INTEGER NOT NULL,
                                               end INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY(record_id, ordinal));
        """)
        return db
    if not path.is_file() or path.is_symlink():
        return None
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.5)


@contextmanager
def _writer_lock(state):
    """Non-blocking: a second index update skips instead of paying for the same vectors."""
    lock = Path(state) / LOCK_NAME
    if lock.is_symlink():
        raise BlockingIOError('index_busy')
    with lock.open('a+b') as handle:
        os.chmod(lock, 0o600)
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def update_index(store, *, transport=None, reason='sync', max_calls=None, deadline=None):
    """Bring the index in line with the indexable records. Never raises; returns counters.

    Mode off (or the kill switch) touches nothing. One failing request ends this update; what
    was embedded before it is kept, the rest stays pending for the next update.
    """
    started = time.monotonic()
    state = store.state_dir
    stats = dict(reason=reason, status='ok', notes=0, unchanged=0, embedded=0, pending=0, purged=0,
                 texts=0, http_requests=0)
    try:
        config = settings.load_config(state)
    except (ValueError, OSError) as exc:
        return dict(stats, status='config_invalid', code=str(exc) if str(exc) == 'provider_unknown' else 'config_invalid')
    if config['mode'] == 'off':
        return dict(stats, status='off')
    if not settings.key_of(config):
        return dict(stats, status='skipped', code='credentials_missing')
    budget = config['max_calls_per_sync'] if max_calls is None else max_calls
    if deadline is None:
        deadline = started + config['index_seconds']
    try:
        with _writer_lock(state):
            db = _connect(state, True)
            try:
                _update(store, db, config, stats, budget, transport, deadline)
            finally:
                db.close()
    except BlockingIOError:
        stats.update(status='skipped', code='index_busy')
    except (OSError, sqlite3.Error):
        stats.update(status='degraded', code='index_unavailable')
    except Exception:  # an index update never fails its caller (sync, worker, context)
        stats.update(status='degraded', code='index_failed')
    stats['ms'] = round((time.monotonic() - started) * 1000, 1)
    if stats['http_requests'] or stats['purged'] or stats['status'] != 'ok':
        settings.log_call(state, dict(event='index_update', mode=config['mode'], outcome=stats['status'],
                                      notes=stats['embedded'], pending=stats['pending'], purged=stats['purged'],
                                      code=stats.get('code'), latency_ms=stats['ms']))
    return stats


def _update(store, db, config, stats, budget, transport, deadline):
    fingerprint = settings.fingerprint(config)
    meta = dict(db.execute('SELECT key, value FROM meta'))
    if meta.get('fingerprint') != fingerprint or meta.get('schema') != str(SCHEMA):
        with db:
            db.execute('DELETE FROM vectors')
            db.execute('DELETE FROM notes')
            db.execute('DELETE FROM meta')
            db.executemany('INSERT INTO meta VALUES (?,?)', [('schema', str(SCHEMA)), ('fingerprint', fingerprint),
                                                              ('model', config['model'])])
        stats['rebuilt'] = bool(meta)
    wanted = indexable(store)
    stats['notes'] = len(wanted)
    known = dict(db.execute('SELECT record_id, content_hash FROM notes'))
    hashes = {ident: content_hash(record) for ident, record in wanted.items()}
    stale = [ident for ident, digest in known.items() if hashes.get(ident) != digest]
    if stale:
        with db:
            db.executemany('DELETE FROM vectors WHERE record_id=?', [(i,) for i in stale])
            db.executemany('DELETE FROM notes WHERE record_id=?', [(i,) for i in stale])
        stats['purged'] = sum(1 for i in stale if i not in wanted)
    stats['unchanged'] = sum(1 for ident in wanted if known.get(ident) == hashes[ident])
    # Orphan vectors (a crash between two statements) never outlive their note row.
    with db:
        db.execute('DELETE FROM vectors WHERE record_id NOT IN (SELECT record_id FROM notes)')
    todo = sorted(ident for ident in wanted if known.get(ident) != hashes[ident])
    plans = {ident: texts_for(wanted[ident]) for ident in todo}
    queue_ = [(ident,) + item for ident in todo for item in plans[ident]]  # (ident, ordinal, start, end, text)
    done = {}
    vectors = {}
    batches = [queue_[i:i + settings.BATCH] for i in range(0, len(queue_), settings.BATCH)]
    position = 0
    while position < len(batches):
        if stats['http_requests'] >= budget:
            stats['code'] = 'sync_budget_reached'
            break
        if deadline is not None and time.monotonic() >= deadline:
            stats['code'] = 'deadline_reached'
            break
        # Up to INDEX_CONCURRENCY requests at once, within the request budget.
        round_ = batches[position:position + min(INDEX_CONCURRENCY, budget - stats['http_requests'])]
        stats['http_requests'] += len(round_)

        def send(batch):
            try:
                return settings.embed(store.state_dir, config, [item[4] for item in batch], purpose='index',
                                      timeout=config['index_timeout'], transport=transport, path='index')
            except settings.EmbeddingError as exc:
                return exc
        if len(round_) == 1:
            results = [send(round_[0])]
        else:
            with ThreadPoolExecutor(max_workers=len(round_)) as pool:
                results = list(pool.map(send, round_))
        failed = None
        for batch, result in zip(round_, results):
            if isinstance(result, settings.EmbeddingError):
                failed = failed or result
                if result.code in ('daily_budget_exhausted', 'credentials_missing'):
                    stats['http_requests'] -= 1
                continue
            stats['texts'] += len(batch)
            for item, vector in zip(batch, result):
                vectors[(item[0], item[1])] = (item[2], item[3], vector)
        position += len(round_)
        # Write every note whose vectors are all here; a failure keeps what was finished.
        complete = []
        for ident in todo:
            if ident in done:
                continue
            ordinals = [o for o, _s, _e, _t in plans[ident]]
            if all((ident, o) in vectors for o in ordinals):
                complete.append((ident, ordinals))
        if complete:
            with db:
                for ident, ordinals in complete:
                    rows = [(ident, o) + vectors[(ident, o)][:2] + (pack(vectors[(ident, o)][2]),) for o in ordinals]
                    db.executemany('INSERT OR REPLACE INTO vectors VALUES (?,?,?,?,?)', rows)
                    db.execute('INSERT OR REPLACE INTO notes VALUES (?,?,?,?,?)',
                               (ident, hashes[ident], len(ordinals) - 1, len(vectors[(ident, 0)][2]), time.time()))
                    done[ident] = True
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
        notes, blocks = db.execute('SELECT COUNT(*), COALESCE(SUM(blocks), 0) FROM notes').fetchone()
        vectors = db.execute('SELECT COUNT(*) FROM vectors').fetchone()[0]
        last = db.execute('SELECT MAX(indexed_at) FROM notes').fetchone()[0]
    except sqlite3.Error:
        return dict(present=True, error='index_unreadable')
    finally:
        db.close()
    size = index_path(state).stat().st_size
    return dict(present=True, notes=notes, passages=blocks, vectors=vectors, bytes=size,
                model=meta.get('model'), matches_config=meta.get('fingerprint') == settings.fingerprint(config),
                last_indexed_at=round(last, 3) if last else None)


# ------------------------------------------------------------------ ranking

def load(state, fingerprint, allowed=None, hashes=None):
    """{record_id: (note vector, [(start, end, vector)])} for the current fingerprint.

    `hashes`, when given, receives {record_id: content hash the vectors were made from}.
    """
    db = _connect(state, False)
    if db is None:
        return {}
    try:
        meta = dict(db.execute('SELECT key, value FROM meta'))
        if meta.get('fingerprint') != fingerprint:
            return {}
        out = {}
        if hashes is not None:
            hashes.update(db.execute('SELECT record_id, content_hash FROM notes'))
        for ident, ordinal, start, end, data in db.execute(
                'SELECT v.record_id, v.ordinal, v.start, v.end, v.data FROM vectors v JOIN notes n '
                'ON n.record_id = v.record_id ORDER BY v.record_id, v.ordinal'):
            if allowed is not None and ident not in allowed:
                continue
            entry = out.setdefault(ident, [None, []])
            if ordinal == 0:
                entry[0] = unpack(data)
            else:
                entry[1].append((start, end, unpack(data)))
        return {k: v for k, v in out.items() if v[0] is not None}
    except sqlite3.Error:
        return {}
    finally:
        db.close()


def rank(vectors, query_vector):
    """[(record_id, score, note_cos, passage_cos, (start, end) or None)] best first."""
    out = []
    for ident, (note, passages) in vectors.items():
        if len(note) != len(query_vector):
            continue
        note_cos = sum(map(mul, query_vector, note))
        best, span = note_cos, None
        for start, end, vector in passages:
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

    def ranked(self, allowed=None):
        """Ranked candidates among `allowed` ids, or [] after a failure or timeout."""
        if self.elapsed is None:
            self._thread.join(max(0.0, self.timeout - (time.monotonic() - self.started)) + 0.05)
            self.elapsed = time.monotonic() - self.started
            if self.vector is None:
                self.code = self.code or 'deadline_exceeded'
            else:
                self._all = rank(load(self.state, settings.fingerprint(self.config), hashes=self._hashes), self.vector)
        if self.vector is None:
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
    lookup = Lookup(state, config, query, timeout, transport, 'hook')
    lookup.mode = config['mode']
    return lookup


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
