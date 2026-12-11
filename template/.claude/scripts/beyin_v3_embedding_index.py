"""Manual embedding index, ranking and shadow measurement (#1195; settings: beyin_v3_embedding.py).

Index. Built and updated only by `beyin.py embedding index --folder F [--folder G] --apply ID`,
for notes under the folders the user names; never by sync, the hook or a worker. The command
first previews (sends nothing): eligible notes, characters, requests, the endpoint, and a plan
id over exactly that set; `--apply` with that id sends exactly that plan or refuses
(`embedding_plan_changed`). Re-running embeds new and changed notes and drops the vectors of
notes that are gone, moved out of the folders or no longer eligible.

Storage: `embedding-index.sqlite3` in the state directory (0600), derived data that may be
deleted at any time. No note text, titles, paths or prompts; per note its id, the hash of the
exact text that was embedded, and one float32 vector.

    meta(key, value)   schema, fingerprint, endpoint, model, dim, folders (JSON)
    notes(record_id, content_hash, dim, data, indexed_at)

The fingerprint covers the schema, the text recipe (NOTE_CHARS, TEXT_VERSION), the endpoint
URL and the model: any change makes the index unusable for queries until the next `--apply`
rebuilds it. The schema number continues the never-released draft of #1177 (2), so a draft
file is recognised as foreign and ignored. A file whose schema this version does not know is
never read for ranking (a later release's index sends nothing here).

Shadow. HookShadow observes beyin_v3_jev.auto_context and only copies what Jev did. After the
hook's context is final, and only on a turn where Jev itself sent a request carrying the prompt
(remote provider, not cached, not refused before sending), it hands the turn to a detached
process (measure_turn) that embeds the prompt, ranks and writes counters to
embedding-calls.jsonl. Nothing runs while Jev's request is in flight; the hook does not wait.
`context --embedding` measures the same way against the local results and returns counters only.
"""
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
from operator import mul
import os
from pathlib import Path
import signal
import sqlite3
import sys
import threading
import time

import beyin_v3_embedding as settings

INDEX_NAME = 'embedding-index.sqlite3'
LOCK_NAME = 'embedding-index.lock'
SCHEMA = 3
TEXT_VERSION = 1
# Embedding candidates measured per hook turn / per `context --embedding` (the benchmark's
# Jev gate used the embedding top 5).
HOOK_K = 5
CONTEXT_K = 5
# Ranked notes looked at for K candidates that pass the scope and privacy gates.
SCAN = 200
MANUAL_TIMEOUT = 5.0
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


def note_text(record):
    """Exactly what is sent for a note: "title\\ntext", at most settings.NOTE_CHARS characters."""
    title = str(record.get('title') or '')
    return ((title + '\n') if title else '') + str(record.get('text') or '')


def sent_text(record):
    return note_text(record)[:settings.NOTE_CHARS]


def content_hash(record):
    blob = json.dumps([TEXT_VERSION, settings.NOTE_CHARS, sent_text(record), str(record.get('source', ''))], ensure_ascii=False)
    return hashlib.sha256(blob.encode('utf-8', 'surrogatepass')).hexdigest()


def fingerprint(config):
    return hashlib.sha256(json.dumps([SCHEMA, TEXT_VERSION, settings.NOTE_CHARS, config['endpoint'], config['url'],
                                      config['model']]).encode()).hexdigest()


# ------------------------------------------------------------------ folders and eligibility

def _parts(path, windows=None):
    """Path components compared for what is sent: Unicode NFC, nothing else. No case folding and
    no ı/İ folding: `kitap` never matches `kıtap/` or `Kitap/`, on any filesystem. (NFC only:
    macOS may store a name decomposed; the same name typed composed is the same directory
    there, so it must match.) `/` separates everywhere; a backslash separates only on Windows.
    Elsewhere it is a literal character of a name, so a note under a folder named `a\\b` is never
    under `a/b`. The same rule as for the --folder argument (normalize_folders)."""
    import unicodedata
    text = str(path or '')
    if (os.name == 'nt' if windows is None else windows):
        text = text.replace('\\', '/')
    return [unicodedata.normalize('NFC', part) for part in text.split('/') if part]


def normalize_folders(vault, folders, windows=None):
    """The chosen folders as vault-relative paths, each naming a real directory exactly.

    Every component must exist in its parent under exactly this spelling (NFC), be a directory
    and not a link; `..`, `.`, absolute and drive paths are refused. A folder that exists only
    under another case (a case-insensitive filesystem would open `Notes` for `notes`) or another
    ı/i spelling is `embedding_folder_missing`, never a fuzzy match. A backslash is a separator
    only on Windows; elsewhere it is a legal file-name character, so `notes\\sub` is refused
    (`embedding_folder_invalid`) instead of being read as `notes/sub`. ValueError otherwise.
    """
    from beyin_v3 import _scope_path
    if not folders:
        raise ValueError('embedding_folder_required')
    windows = os.name == 'nt' if windows is None else windows
    out = []
    for folder in folders:
        if not windows and '\\' in str(folder):
            raise ValueError('embedding_folder_invalid')
        try:
            path = _scope_path(folder)
        except ValueError:
            raise ValueError('embedding_folder_invalid') from None
        current = Path(vault)
        for part in _parts(path, windows):
            try:
                with os.scandir(current) as entries:
                    match = [entry for entry in entries if _parts(entry.name, windows) == [part]]
            except OSError:
                raise ValueError('embedding_folder_missing') from None
            if len(match) != 1 or match[0].is_symlink() or not match[0].is_dir(follow_symlinks=False):
                raise ValueError('embedding_folder_missing')
            current = current / match[0].name
        normal = '/'.join(_parts(path, windows))
        if normal not in out:
            out.append(normal)
    return sorted(out)


def in_folders(source, folders, windows=None):
    """`source` lies under one of `folders`: an exact prefix of path components (see _parts)."""
    parts = _parts(source, windows)
    return any(parts[:len(f)] == f and len(parts) > len(f) for f in (_parts(folder, windows) for folder in folders))


def _gates(store):
    """record -> None or the reason it may not be embedded, shared by the index and queries.

    Jev's remote rules (private, remote_allowed: false, sensitivity: sensitive, .beyin-remote.json)
    apply to both endpoints, the local one included; daily/, receipts/ and the configured
    strict_exclude folders never; a secret match anywhere in the record keeps it out.
    Raises ValueError for an unusable .beyin-remote.json: then nothing is sent at all.
    """
    from beyin_v3_jev import _holds_secret, remote_allowed, remote_gate
    from beyin_v3_passage import DEFAULT_EXCLUDE, _path_key, settings as passage_settings
    allowed = remote_gate(store)
    prefixes = tuple(_path_key(p) for p in passage_settings(store.state_dir).get('exclude', DEFAULT_EXCLUDE))
    prefixes += tuple(_path_key(p) for p in store.STRICT_EXCLUDE + DEFAULT_EXCLUDE)

    def reason(record):
        key = _path_key(str(record.get('source', '')))
        if key.startswith('daily/'):
            return 'daily'
        if key.startswith('receipts/'):
            return 'receipts'
        if key.startswith(prefixes):
            return 'excluded_folder'
        if not str(record.get('text', '')).strip():
            return 'empty'
        if not remote_allowed(record):
            return 'local_only'
        if not allowed(record):
            return 'remote_policy'
        if _holds_secret(store, record):
            return 'secret'
        return None
    return reason


def classify(store, folders):
    """({id: record} that may be embedded, {reason: count} for the rest, notes under the folders).

    Under the folders: the runtime's own gates first (sensitive folder names, visibility,
    trust, rejected inferences, a source that changed since sync), then superseded records,
    then _gates. No project filter here: queries apply the caller's scope.
    """
    from beyin_v3 import effective_visibility
    records = store._records()
    under = [r for r in records if in_folders(r.get('source'), folders)]
    passed, _stale = store._eligible('internal', None, records=under)
    passed = {r['id'] for r in passed}
    superseded = store._superseded_ids(records)
    gate = _gates(store)
    eligible, excluded = {}, {}
    for record in under:
        if record['id'] not in passed:
            why = 'private' if effective_visibility(record) == 'private' else 'not_eligible'
        elif record['id'] in superseded:
            why = 'superseded'
        elif record.get('text_truncated'):
            why = 'not_eligible'
        else:
            why = gate(record)
        if why:
            excluded[why] = excluded.get(why, 0) + 1
        else:
            eligible[record['id']] = record
    return eligible, dict(sorted(excluded.items())), len(under)


# ------------------------------------------------------------------ storage

_TABLES = """
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS notes(record_id TEXT PRIMARY KEY, content_hash TEXT NOT NULL, dim INTEGER NOT NULL,
                                     data BLOB NOT NULL, indexed_at REAL NOT NULL);
"""


def _connect_read(state):
    path = index_path(state)
    if path.is_symlink() or not path.is_file():
        return None
    return sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.5)


def _connect_write(state):
    path = index_path(state)
    if path.is_symlink():
        raise OSError('index_unsafe')
    fresh = not path.exists()
    db = sqlite3.connect(str(path), timeout=1.0)
    if fresh:
        os.chmod(path, 0o600)
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    schema = dict(db.execute('SELECT key, value FROM meta')).get('schema') if 'meta' in tables else None
    if tables and schema != str(SCHEMA):
        # A draft layout or anything else: derived data, dropped and rebuilt by this apply.
        for name in tables:
            db.execute('DROP TABLE IF EXISTS "%s"' % name.replace('"', '""'))
        db.commit()
    db.executescript(_TABLES)
    return db


def _meta(db):
    try:
        return dict(db.execute('SELECT key, value FROM meta'))
    except sqlite3.Error:
        return {}


def read_meta(state):
    """The index meta, or {} when there is no readable index of this schema."""
    try:
        db = _connect_read(state)
    except sqlite3.Error:
        return {}
    if db is None:
        return {}
    try:
        meta = _meta(db)
        if meta.get('schema') != str(SCHEMA):
            return {}
        meta['notes'] = db.execute('SELECT COUNT(*) FROM notes').fetchone()[0]
        return meta
    except sqlite3.Error:
        return {}
    finally:
        db.close()


def usable(meta, config):
    """None when queries may use this index with these settings, else why not."""
    if not meta.get('notes'):
        return 'index_missing'
    if meta.get('fingerprint') != fingerprint(config):
        return 'index_stale'
    return None


def _folders(meta):
    try:
        folders = json.loads(meta.get('folders', '[]'))
    except ValueError:
        return []
    return [f for f in folders if isinstance(f, str)] if isinstance(folders, list) else []


def index_stats(state, config):
    path = index_path(state)
    if not path.exists() and not path.is_symlink():
        return dict(present=False)
    try:
        db = _connect_read(state)
        if db is None:
            return dict(present=True, error='index_unreadable')
        try:
            meta = _meta(db)
            if meta.get('schema') != str(SCHEMA):
                return dict(present=True, schema_supported=False, notes=0, matches_config=False,
                            bytes=path.stat().st_size)
            notes, last = db.execute('SELECT COUNT(*), MAX(indexed_at) FROM notes').fetchone()
        finally:
            db.close()
    except (sqlite3.Error, OSError):
        return dict(present=True, error='index_unreadable')
    return dict(present=True, schema_supported=True, notes=notes, folders=_folders(meta), model=meta.get('model'),
                endpoint=meta.get('endpoint'), dim=int(meta['dim']) if str(meta.get('dim', '')).isdigit() else None,
                matches_config=meta.get('fingerprint') == fingerprint(config), bytes=path.stat().st_size,
                last_indexed_at=round(last, 3) if last else None)


def delete_index(state):
    """`embedding off --purge`: delete the derived index and its SQLite side files. True if one existed."""
    path = index_path(state)
    existed = path.exists() or path.is_symlink()
    try:
        with settings.file_lock(Path(state) / LOCK_NAME, 0.0):
            for name in (INDEX_NAME, INDEX_NAME + '-journal', INDEX_NAME + '-wal', INDEX_NAME + '-shm'):
                (Path(state) / name).unlink(missing_ok=True)
    except BlockingIOError:
        raise ValueError('index_busy') from None
    return existed


# ------------------------------------------------------------------ the manual index command

def _stored(state):
    """({record_id: content_hash}, meta) of the index as it is, or ({}, {})."""
    try:
        db = _connect_read(state)
    except sqlite3.Error:
        return {}, {}
    if db is None:
        return {}, {}
    try:
        meta = _meta(db)
        if meta.get('schema') != str(SCHEMA):
            return {}, meta
        return dict(db.execute('SELECT record_id, content_hash FROM notes')), meta
    except sqlite3.Error:
        return {}, {}
    finally:
        db.close()


def plan(store, config, folders):
    """What `embedding index` would do: counts, characters, requests, where. Sends nothing.

    Writes nothing either; the plan id covers the endpoint, the folders and every note (id and
    content hash) to embed or drop, so `--apply ID` sends exactly what this preview showed.
    """
    folders = normalize_folders(store.vault_root, folders)
    eligible, excluded, under = classify(store, folders)
    stored, meta = _stored(store.state_dir)
    rebuild = bool(stored) and meta.get('fingerprint') != fingerprint(config)
    current = {} if rebuild else stored
    hashes = {ident: content_hash(record) for ident, record in eligible.items()}
    todo = sorted(ident for ident in eligible if current.get(ident) != hashes[ident])
    drop = sorted(ident for ident in (stored if rebuild else current) if ident not in eligible or rebuild)
    chars = sum(len(sent_text(eligible[ident])) for ident in todo)
    requests = -(-len(todo) // settings.BATCH)
    plan_id = hashlib.sha256(json.dumps([fingerprint(config), folders, [(i, hashes[i]) for i in todo], drop]).encode()).hexdigest()[:16]
    endpoint = dict(kind=config['endpoint'], url=config['url'], model=config['model'])
    if config['endpoint'] == 'openrouter':
        endpoint['provider_pin'] = settings.openrouter_routing()
    result = dict(action='preview', sent=False, folders=folders, endpoint=endpoint, notes_in_folders=under,
                  eligible=len(eligible), excluded=excluded, unchanged=len(eligible) - len(todo), to_embed=len(todo),
                  to_drop=len(drop), rebuild=rebuild, chars=chars,
                  truncated_notes=sum(1 for ident in todo if len(note_text(eligible[ident])) > settings.NOTE_CHARS),
                  note_chars_limit=settings.NOTE_CHARS, requests=requests,
                  requests_this_run=min(requests, config['max_calls_per_run']),
                  pending_after_run=max(0, len(todo) - config['max_calls_per_run'] * settings.BATCH),
                  plan_id=plan_id,
                  # Exactly the notes whose text would be sent, by vault path (sent in this order).
                  send=[str(eligible[ident].get('source', '')) for ident in todo])
    blocked = []
    if config['mode'] != 'shadow':
        blocked.append('embedding_kill_switch' if config.get('saved_mode') == 'shadow' else 'embedding_off')
    if todo and config['endpoint'] == 'openrouter' and not settings.key_of(config):
        blocked.append('credentials_missing')
    used = settings._budget_calls(store.state_dir)
    if todo and used is None:
        blocked.append('budget_unavailable')
    elif todo and used >= config['max_calls_per_day']:
        blocked.append('daily_budget_exhausted')
    if blocked:
        result['blocked'] = blocked
    result['_work'] = dict(eligible=eligible, hashes=hashes, todo=todo, drop=drop, rebuild=rebuild)
    return result


def _batches(todo):
    out, current = [], []
    for ident in todo:
        if len(current) >= settings.BATCH:
            out.append(current)
            current = []
        current.append(ident)
    if current:
        out.append(current)
    return out


def apply(store, config, folders, plan_id, *, transport=None):
    """`embedding index --apply ID`: send exactly the previewed plan. Raises ValueError with a
    fixed code before anything is sent; afterwards it never raises and returns counters.

    One request carries at most BATCH whole notes (each at most NOTE_CHARS characters), so a long
    note can neither block the ones after it nor be sent in pieces. Every finished batch is
    written at once; a failing request ends the run and what remains stays pending.
    """
    preview = plan(store, config, folders)
    work = preview.pop('_work')
    if preview['plan_id'] != plan_id:
        raise ValueError('embedding_plan_changed')
    if preview.get('blocked'):
        raise ValueError(preview['blocked'][0])
    state = store.state_dir
    started = time.monotonic()
    result = dict(preview, action='apply', sent=False, embedded=0, dropped=0, pending=len(work['todo']),
                  http_requests=0, failed_requests=0, requests_not_sent=0, chars_sent=0, cost=0.0,
                  reported_providers=[], status='ok')
    result.pop('send', None)
    providers = set()
    try:
        with settings.file_lock(Path(state) / LOCK_NAME, 0.0):
            db = _connect_write(state)
            try:
                with db:
                    if work['rebuild'] or _meta(db).get('fingerprint') != fingerprint(config):
                        db.execute('DELETE FROM notes')
                        db.execute('DELETE FROM meta')
                    else:
                        db.executemany('DELETE FROM notes WHERE record_id=?', [(i,) for i in work['drop']])
                    db.executemany('INSERT OR REPLACE INTO meta VALUES (?,?)', [
                        ('schema', str(SCHEMA)), ('fingerprint', fingerprint(config)), ('endpoint', config['endpoint']),
                        ('model', config['model']), ('folders', json.dumps(preview['folders'], ensure_ascii=False))])
                result['dropped'] = len(work['drop'])
                dim = _meta(db).get('dim')
                batches = _batches(work['todo'])
                position = 0
                while position < len(batches):
                    room = config['max_calls_per_run'] - result['http_requests']
                    if room <= 0:
                        result['code'] = 'run_budget_reached'
                        break
                    round_ = batches[position:position + min(INDEX_CONCURRENCY, room)]

                    def send(batch):
                        try:
                            return settings.embed(state, config, [sent_text(work['eligible'][i]) for i in batch],
                                                  purpose='index', timeout=config['index_timeout'], transport=transport,
                                                  path='index')
                        except settings.EmbeddingError as exc:
                            return exc
                    if len(round_) == 1:
                        answers = [send(round_[0])]
                    else:
                        with ThreadPoolExecutor(max_workers=len(round_)) as pool:
                            answers = list(pool.map(send, round_))
                    position += len(round_)
                    failed = None
                    for batch, answer in zip(round_, answers):
                        if isinstance(answer, settings.EmbeddingError):
                            # A kill switch, `embedding off` or a changed setting seen right before
                            # sending wins over any other failure of the round.
                            if answer.code in settings.STOP_CODES and not answer.sent:
                                failed = answer if failed is None or failed.code not in settings.STOP_CODES else failed
                            else:
                                failed = failed or answer
                            if answer.sent:
                                result['http_requests'] += 1
                                result['failed_requests'] += 1
                                result['sent'] = True
                            continue
                        vectors, details = answer
                        result['http_requests'] += 1
                        result['sent'] = True
                        result['chars_sent'] += sum(len(sent_text(work['eligible'][i])) for i in batch)
                        result['cost'] += details.get('cost', 0.0)
                        if details.get('reported_provider'):
                            providers.add(details['reported_provider'])
                        size = len(vectors[0])
                        with db:
                            if dim is not None and str(size) != str(dim):
                                # The endpoint changed the model's dimension: what is stored cannot be
                                # compared with new prompts. Start over from this batch.
                                db.execute('DELETE FROM notes')
                                result['code'] = 'dimension_changed'
                            if str(size) != str(dim):
                                dim = str(size)
                                db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('dim', dim))
                            now = time.time()
                            db.executemany('INSERT OR REPLACE INTO notes VALUES (?,?,?,?,?)',
                                           [(i, work['hashes'][i], size, pack(v), now) for i, v in zip(batch, vectors)])
                    if failed is not None:
                        result.update(status='stopped' if failed.code in settings.STOP_CODES else 'degraded', code=failed.code)
                        break
                stored = dict(db.execute('SELECT record_id, content_hash FROM notes'))
                result['embedded'] = sum(1 for i in work['todo'] if stored.get(i) == work['hashes'][i])
                result['pending'] = len(work['todo']) - result['embedded']
                result['index_notes'] = len(stored)
                result['requests_not_sent'] = len(batches) - result['http_requests']
            finally:
                db.close()
    except BlockingIOError:
        result.update(status='skipped', code='index_busy')
    except (OSError, sqlite3.Error):
        result.update(status='degraded', code='index_unavailable')
    result['cost'] = round(result['cost'], 8)
    result['reported_providers'] = sorted(providers)
    result['ms'] = round((time.monotonic() - started) * 1000, 1)
    settings.log_call(state, dict(event='index_apply', mode=config['mode'], endpoint=config['endpoint'], outcome=result['status'],
                                  embedded=result['embedded'], pending=result['pending'], dropped=result['dropped'],
                                  failed_requests=result['failed_requests'], code=result.get('code'),
                                  chars=result['chars_sent'], cost=result['cost'], latency_ms=result['ms']))
    return result


# ------------------------------------------------------------------ ranking

def ranked(state, config, vector, until=None):
    """([(record_id, score, content_hash)] best first, vectors compared), or raise LookupError
    (index unusable) / TimeoutError (past `until`)."""
    db = _connect_read(state)
    if db is None:
        raise LookupError('index_missing')
    try:
        meta = _meta(db)
        if meta.get('schema') != str(SCHEMA):
            raise LookupError('index_missing')
        if meta.get('fingerprint') != fingerprint(config):
            raise LookupError('index_stale')
        size = len(vector)
        query = array('f', vector)
        out, compared = [], 0
        for number, (ident, digest, dim, data) in enumerate(db.execute('SELECT record_id, content_hash, dim, data FROM notes')):
            if until is not None and number % 64 == 0 and time.monotonic() > until:
                raise TimeoutError
            if dim != size or not isinstance(data, bytes) or len(data) != 4 * size:
                continue
            out.append((ident, sum(map(mul, query, unpack(data))), digest))
            compared += 1
    except sqlite3.Error:
        raise LookupError('index_unreadable') from None
    finally:
        db.close()
    out.sort(key=lambda item: (-item[1], item[0]))
    return out, compared


def pick(store, order, folders, scoped, *, limit, until=None):
    """The first `limit` ranked ids whose record passes the caller's scope (`scoped`: ids ->
    {id: record}), is still under the indexed folders, passes the embedding gates now and has
    the text the vector was made from."""
    head = order[:SCAN]
    allowed = scoped({ident for ident, _score, _digest in head})
    gate = _gates(store)
    found = []
    for ident, _score, digest in head:
        if until is not None and time.monotonic() > until:
            raise TimeoutError
        record = allowed.get(ident)
        if (record is None or not in_folders(record.get('source'), folders) or content_hash(record) != digest
                or gate(record)):
            continue
        found.append(ident)
        if len(found) >= limit:
            break
    return found


# ------------------------------------------------------------------ shadow: the hook

QUIET = ('embedding_off', 'config_invalid', 'embedding_not_configured')
# Soft limit: past it the measurement logs `late` (checked between steps).
MEASURE_DEADLINE = 10.0
# Hard limit: the measurement process is terminated (SIGALRM on POSIX, a watchdog thread on
# Windows) this many seconds after it started, whatever it is waiting for.
HARD_LIMIT = 12.0
# The prompt is never sent later than this many seconds after the hook handed the turn off; a
# turn whose process started late or waited on a lock is skipped (`send_window_passed`).
SEND_WINDOW = 3.0
# At most this many measurement processes at once (one lock file each); a turn that finds all
# of them busy is not measured and is logged as skipped (`measure_busy`).
MEASURE_SLOTS = 2
SLOT_NAME = 'embedding-measure-{}.lock'
# The longest the hook waits to hand one turn to the measurement process (a pipe write; it only
# waits where the pipe buffer is smaller than the payload, i.e. on Windows).
HANDOFF_WAIT = 0.25
PAYLOAD_LIMIT = 256 * 1024
PAYLOAD_VERSION = 2
JEV_PROVIDERS = ('typesafe', 'vercel', 'openrouter', 'laya')
# What the measurement process inherits from the hook, by exact name only (no prefixes): the
# interpreter's own settings, the locale, the platform basics, proxy and CA settings (the remote
# endpoint goes through them as Jev does), the two kill switches, and the embedding key only for
# the openrouter endpoint. Never TYPESAFE_API_KEY, LAYA_API_KEY or anything else of the hook's
# environment.
CHILD_ENV = ('PYTHONHOME', 'PYTHONPATH', 'PYTHONSAFEPATH', 'PYTHONNOUSERSITE', 'PYTHONUSERBASE',
             'PYTHONDONTWRITEBYTECODE', 'PYTHONPYCACHEPREFIX', 'PYTHONUTF8', 'PYTHONIOENCODING',
             'LANG', 'LANGUAGE', 'LC_ALL', 'LC_CTYPE', 'TZ',
             'PATH', 'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA', 'SYSTEMROOT',
             'SystemRoot', 'WINDIR', 'COMSPEC', 'PATHEXT', 'TMPDIR', 'TEMP', 'TMP', 'XDG_STATE_HOME',
             'SSL_CERT_FILE', 'SSL_CERT_DIR', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
             'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', settings.DISABLE_ENV, 'BEYIN_JEV_DISABLE')


def jev_turn(advice, provider):
    """What Jev did on this turn, copied from its result: (summary, provider) or (summary, None).

    The provider is the one in the settings auto_context gated this turn with, kept only when
    Jev's result agrees with it: an OpenRouter result always carries `reported_provider` and no
    other does; a Laya answer's provenance is `laya_max_probability`, a remote one's
    `provider_response_unverified`. Anything else (an unknown provider, a mismatch) is None and
    the turn is not embedded.
    """
    summary = dict(cache_hit=bool(advice.get('cache_hit')), http_requests=int(advice.get('http_requests') or 0),
                   degraded=bool(advice.get('degraded')),
                   diagnostics=[str(code) for code in (advice.get('diagnostics') or [])][:20],
                   mode=str(advice.get('mode')))
    origin = str((advice.get('confidence_provenance') or {}).get('origin') or '')
    agrees = (provider in JEV_PROVIDERS and (provider == 'openrouter') == ('reported_provider' in advice)
              and not (origin.endswith('laya_max_probability') and provider != 'laya')
              and not (origin.endswith('provider_response_unverified') and provider == 'laya'))
    return summary, provider if agrees else None


class HookShadow:
    """Observer of beyin_v3_jev.auto_context for one hook turn. Sends nothing, reads no index
    and computes nothing while the hook runs.

    called(advice, pool, strict, provider): Jev's evaluate has returned; copies of what Jev did
    on this turn (jev_turn) and of the ids it judged. scored(...): copies of Jev's scores and
    thresholds. finish(context): after the hook's context is final, and only when Jev itself
    sent the prompt (settings.prompt_left_with_jev), hands the turn to a detached process
    (launch -> measure_turn) bound to the endpoint and model decided here, and returns at once.
    No embedding work runs while Jev's request is in flight; the hook never waits for the
    embedding endpoint. Every method swallows its own failures.
    """

    def __init__(self, store, query, project):
        self.store, self.query, self.project = store, query, project
        self.advice, self.provider, self.pool, self.strict, self.jev = None, None, [], [], None

    def called(self, advice, pool_ids, strict_ids, provider=None):
        try:
            self.advice, self.provider = jev_turn(advice, provider)
            self.pool, self.strict = sorted(pool_ids), sorted(strict_ids)
        except Exception:
            self.advice = self.provider = None

    def scored(self, scores, passed, bar, mode):
        try:
            self.jev = dict(scores={k: float(v) for k, v in scores.items()}, passed=bool(passed), keep=float(bar['keep']),
                            rescue=float(bar['rescue']), verified=bool(bar['verified']), mode=str(mode))
        except Exception:
            self.jev = None

    def payload(self, context):
        """What the measurement process needs, or None when this turn may not embed its prompt."""
        state = self.store.state_dir
        if self.provider is None:
            return None
        info = settings.inspect(state)
        if not info['valid'] or info['config'] is None or info['config']['mode'] != 'shadow':
            return None
        config = info['config']
        if not settings.prompt_left_with_jev(self.advice, self.provider, config['endpoint']):
            return None
        # A Jev provider changed during the turn: what Jev used is not certain, nothing is sent.
        import beyin_v3_jev_client as client
        if client.inspect_config(state).get('provider') != self.provider:
            return None
        return dict(version=PAYLOAD_VERSION, vault=str(self.store.vault_root), state=str(state),
                    query=self.query[:settings.QUERY_CHARS], project=self.project, pool=self.pool, strict=self.strict,
                    delivered=[r.get('id') for r in (context or {}).get('records') or [] if isinstance(r.get('id'), str)],
                    jev=self.jev, advice=self.advice, jev_provider=self.provider,
                    endpoint=config['endpoint'], model=config['model'], url=config['url'], handed_at=time.time())

    def finish(self, context):
        try:
            data = self.payload(context)
            if data is None:
                return
            if not slot_free(self.store.state_dir):
                settings.log_call(self.store.state_dir, dict(event='hook_shadow', mode='shadow', path='hook',
                                                             endpoint=data['endpoint'], outcome='skipped',
                                                             code='measure_busy'))
                return
            launch(data)
        except Exception:
            pass


def hook_shadow(store, query, project):
    """The observer for one hook turn. Cheap: reads nothing, sends nothing by itself."""
    return HookShadow(store, query, project)


def _slot_paths(state):
    return [Path(state) / SLOT_NAME.format(n) for n in range(MEASURE_SLOTS)]


def slot_free(state):
    """Whether a measurement process could start now (a probe; the process takes its slot)."""
    for path in _slot_paths(state):
        try:
            with settings.file_lock(path, 0.0):
                return True
        except OSError:
            continue
    return False


@contextmanager
def measure_slot(state):
    """Holds one of MEASURE_SLOTS lock files for the measurement, yielding its index, or None
    when all are held by other measurement processes."""
    from contextlib import ExitStack
    with ExitStack() as stack:
        for n, path in enumerate(_slot_paths(state)):
            try:
                stack.enter_context(settings.file_lock(path, 0.0))
            except OSError:
                continue
            yield n
            return
        yield None


def child_environment(endpoint, environ=None):
    environ = os.environ if environ is None else environ
    names = CHILD_ENV + ((settings.KEY_VARIABLE,) if endpoint == 'openrouter' else ())
    return {k: v for k, v in environ.items() if k in names}


def launch(payload):
    """Start measure_turn for one hook turn in a detached process and return without waiting
    for it (at most HANDOFF_WAIT for the pipe write). BEYIN_V3_NO_SPAWN=1 starts nothing, as
    for the hook's sync worker. The prompt travels on the child's stdin, never through a file;
    the child gets only child_environment()."""
    if os.environ.get('BEYIN_V3_NO_SPAWN') == '1':
        return None
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    if len(data) > PAYLOAD_LIMIT:
        return None
    import subprocess
    options = dict(stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                   env=child_environment(payload.get('endpoint')))
    if os.name == 'nt':
        options['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        options['start_new_session'] = True
    process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--measure-turn'], **options)

    def feed():
        try:
            process.stdin.write(data)
            process.stdin.close()
        except OSError:
            pass
    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    writer.join(HANDOFF_WAIT)
    return process


def turn_candidates(store, config, vector, project, until):
    """Ranked candidate ids after the hook's own scope filter and the embedding gates, all of it
    bounded by `until` (TimeoutError past it)."""
    from beyin_v3_jev import _eligible
    order, compared = ranked(store.state_dir, config, vector, until)
    if time.monotonic() > until:
        raise TimeoutError
    indexed = store._records()
    folders = _folders(read_meta(store.state_dir))
    if time.monotonic() > until:
        raise TimeoutError

    def scoped(ids):
        # The filter the hook's lexical pool gets: scope/project, visibility, trust,
        # freshness, supersession, status (beyin_v3_jev._eligible).
        return _eligible(store, project, ids=ids, records=indexed)
    return pick(store, order, folders, scoped, limit=HOOK_K, until=until), compared


def measure(payload, found):
    delivered = payload.get('delivered') or []
    strict, pool = set(payload.get('strict') or []), set(payload.get('pool') or [])
    chosen = set(found)
    out = dict(candidates=len(found), in_strict=len(chosen & strict), in_jev_pool=len(chosen & pool),
               in_delivered=len(chosen & set(delivered)), new=len(chosen - strict - pool),
               delivered=len(delivered), top1_delivered=bool(found) and found[0] in delivered)
    jev = payload.get('jev')
    if isinstance(jev, dict):
        scores = jev.get('scores') or {}
        judged = [i for i in found if i in scores]
        accepted = [i for i in judged if jev.get('passed') and
                    scores[i] >= (jev['keep'] if i in strict else jev['rescue'])]
        out.update(jev_mode=jev.get('mode'), jev_verified=bool(jev.get('verified')), jev_judged=len(judged),
                   jev_accepted=len(accepted))
    return out


def handoff_refusal(payload, config, state, now=None):
    """None when the measurement process may send this turn's prompt to `config`'s endpoint,
    else the reason. Every send rule of the hook, applied again here against the endpoint about
    to be used: the handoff is bound to the endpoint, model and URL the hook decided for; the
    prompt must have left with Jev on that turn to a provider that allows this endpoint (a
    prompt Jev kept on this machine never goes to a remote endpoint); Jev must still be on,
    with auto_context and the same provider; and the send window must not have passed."""
    now = time.time() if now is None else now
    if (config['endpoint'], config['model'], config['url']) != (payload.get('endpoint'), payload.get('model'),
                                                                payload.get('url')):
        return 'configuration_changed'
    provider = payload.get('jev_provider')
    advice = payload.get('advice')
    if provider not in JEV_PROVIDERS or not isinstance(advice, dict):
        return 'jev_provider_unknown'
    if not settings.prompt_left_with_jev(advice, provider, config['endpoint']):
        # `jev_provider_local` only for a turn Laya did answer that would go to a remote endpoint;
        # a cached or unsent turn is `jev_did_not_send` whatever the provider.
        dispatched = settings.prompt_left_with_jev(advice, provider, 'local')
        return 'jev_provider_local' if dispatched and provider == 'laya' else 'jev_did_not_send'
    import beyin_v3_jev_client as client
    mode = client.inspect_config(state)
    if not mode.get('valid') or mode.get('mode') == 'off' or 'auto_context' not in mode.get('features', []):
        return 'jev_off'
    if mode.get('provider') != provider:
        return 'configuration_changed'
    handed = payload.get('handed_at')
    if type(handed) not in (int, float) or not 0 <= now - handed <= SEND_WINDOW:
        return 'send_window_passed'
    return None


def measure_turn(payload, *, transport=None, deadline=MEASURE_DEADLINE):
    """One hook turn, in the detached process: embed the prompt, rank, log counters. Never raises."""
    started = time.monotonic()
    until = started + deadline
    try:
        state = Path(payload['state'])
        info = settings.inspect(state)
        config = info.get('config') if info['valid'] else None
        if config is None:
            # No settings file, or an invalid one: nothing is measured and nothing is logged.
            return None
        row = dict(event='hook_shadow', mode='shadow', endpoint=config['endpoint'], path='hook',
                   jev_scored=isinstance(payload.get('jev'), dict))
        if config['mode'] != 'shadow':
            # A kill switch or `embedding off` already there when this process started: one
            # counters-only skipped row, no slot taken, nothing sent.
            row.update(mode=config['mode'], outcome='skipped',
                       code='embedding_kill_switch' if settings.killed(state) else 'embedding_off')
            settings.log_call(state, row)
            return row
        with measure_slot(state) as slot:
            if slot is None:
                row.update(outcome='skipped', code='measure_busy')
            else:
                _measure(payload, config, state, row, transport, until)
        settings.log_call(state, row)
        return row
    except Exception:
        return None


def _measure(payload, config, state, row, transport, until):
    reason = handoff_refusal(payload, config, state)
    if reason:
        row.update(outcome='skipped', code=reason)
        return
    import beyin_v3 as runtime
    # Read-only, and a short wait for a writer's lock: the send window would pass anyway.
    try:
        store = runtime.MemoryStore(state, Path(payload['vault']), read_only=True, busy_timeout=1.0)
    except (sqlite3.Error, OSError, ValueError):
        row.update(outcome='skipped', code='store_unavailable')
        return
    try:
        _gates(store)
        reason = None
    except ValueError:
        reason = 'remote_policy_invalid'
    query = payload.get('query') if isinstance(payload.get('query'), str) else ''
    reason = (reason or settings.ready_to_send(config) or usable(read_meta(state), config)
              or settings.query_gate(state, query) or handoff_refusal(payload, config, state))
    if reason:
        row.update(outcome='skipped', code=reason)
        return
    try:
        vectors, details = settings.embed(state, config, [settings.query_text(query)], purpose='query',
                                          timeout=config['query_timeout'], transport=transport, path='hook',
                                          send_by=payload['handed_at'] + SEND_WINDOW)
    except settings.EmbeddingError as exc:
        vectors, details = None, {}
        row.update(outcome='skipped' if exc.code in settings.STOP_CODES or not exc.sent else 'degraded',
                   code=exc.code)
    for name in ('latency_ms', 'cost', 'input_tokens', 'reported_provider'):
        if name in details:
            row[name] = details[name]
    if vectors is not None:
        ranking = time.monotonic()
        try:
            found, compared = turn_candidates(store, config, vectors[0], payload.get('project'), until)
            row.update(outcome='measured', compared=compared, **measure(payload, found))
        except TimeoutError:
            row.update(outcome='late', code='rank_deadline_exceeded')
        except LookupError as exc:
            row.update(outcome='degraded', code=str(exc))
        row['rank_ms'] = round((time.monotonic() - ranking) * 1000, 3)


def watchdog(seconds):
    """Terminate this process `seconds` from now. POSIX: a kernel timer whose default action
    ends the process, even while a C call holds the GIL; SIGALRM is first set back to its
    default action and unblocked, since a parent's ignored disposition and blocked mask are
    inherited across exec. Windows: a daemon thread calling os._exit (it needs the GIL, so a
    long C call delays it; not verified on Windows)."""
    if hasattr(signal, 'setitimer'):
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        if hasattr(signal, 'pthread_sigmask'):
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGALRM})
        signal.setitimer(signal.ITIMER_REAL, seconds)
    else:
        timer = threading.Timer(seconds, os._exit, (3,))
        timer.daemon = True
        timer.start()


def _measure_main():
    watchdog(HARD_LIMIT)
    try:
        payload = json.loads(sys.stdin.buffer.read(PAYLOAD_LIMIT + 1)[:PAYLOAD_LIMIT].decode('utf-8'))
    except Exception:
        return 0
    if isinstance(payload, dict) and payload.get('version') == PAYLOAD_VERSION:
        measure_turn(payload)
    return 0


# ------------------------------------------------------------------ shadow: context --embedding

NOTICE = ('Shadow measurement only: the records above are exactly what context returns without --embedding. '
          'Embedding candidates are counted here, never listed or delivered (#1195).')


def context_measure(store, query, result, *, project=None, audience='internal', statuses=None, transport=None):
    """`context --embedding`: embed the query, rank the index, count how the embedding
    candidates compare with the records this command returned. Returns counters only."""
    out = dict(shadow=True, delivers=False, notice=NOTICE, sent=False)
    info = settings.inspect(store.state_dir)
    if not settings.configured(store.state_dir):
        return dict(out, mode='off', configured=False, diagnostics=['embedding_not_configured'])
    if not info['valid'] or info['config'] is None:
        return dict(out, mode='off', diagnostics=info['diagnostics'] or ['embedding_not_configured'])
    config = info['config']
    out.update(mode=config['mode'], endpoint=config['endpoint'])
    if config['mode'] != 'shadow':
        return dict(out, diagnostics=['embedding_kill_switch' if settings.killed(store.state_dir) else 'embedding_off'])
    try:
        _gates(store)
    except ValueError:
        return dict(out, diagnostics=['remote_policy_invalid'])
    reason = settings.ready_to_send(config) or usable(read_meta(store.state_dir), config) or settings.query_gate(store.state_dir, query)
    if reason:
        return dict(out, diagnostics=[reason])
    row = dict(event='context_shadow', mode='shadow', endpoint=config['endpoint'], path='context')
    try:
        vectors, details = settings.embed(store.state_dir, config, [settings.query_text(query)], purpose='query',
                                          timeout=min(MANUAL_TIMEOUT, 10.0), transport=transport, path='context')
    except settings.EmbeddingError as exc:
        out.update(sent=exc.sent, diagnostics=[exc.code])
        settings.log_call(store.state_dir, dict(row, outcome='degraded', code=exc.code))
        return out
    out['sent'] = True
    out.update({k: details[k] for k in ('latency_ms', 'cost', 'input_tokens', 'reported_provider') if k in details})
    from beyin_v3 import _allowed_statuses, _status_allowed, effective_visibility
    indexed = store._records()
    superseded = store._superseded_ids(indexed)
    wanted = _allowed_statuses(statuses)

    def scoped(ids):
        # The filter `context` applies to its own records: audience, scope/project, trust,
        # freshness, supersession, status.
        subset = [r for r in indexed if r.get('id') in ids]
        passed, _stale = store._eligible(audience, project, records=subset)
        return {r['id']: r for r in passed if r['id'] not in superseded and _status_allowed(r, wanted)
                and not r.get('text_truncated') and (audience != 'public' or effective_visibility(r) == 'public')}
    try:
        order, compared = ranked(store.state_dir, config, vectors[0])
        found = pick(store, order, _folders(read_meta(store.state_dir)), scoped, limit=CONTEXT_K)
    except LookupError as exc:
        out['diagnostics'] = [str(exc)]
        settings.log_call(store.state_dir, dict(row, outcome='degraded', code=str(exc)))
        return out
    returned = [r.get('id') for r in result.get('records') or []]
    chosen = set(found)
    measured = dict(candidates=len(found), compared=compared, results=len(returned),
                    in_results=len(chosen & set(returned)), new=len(chosen - set(returned)),
                    top1_in_results=bool(found) and found[0] in returned)
    out.update(measured, outcome='measured')
    settings.log_call(store.state_dir, dict(row, outcome='measured', **measured,
                                            **{k: out[k] for k in ('latency_ms', 'cost', 'input_tokens', 'reported_provider') if k in out}))
    return out


if __name__ == '__main__' and sys.argv[1:] == ['--measure-turn']:
    sys.exit(_measure_main())
