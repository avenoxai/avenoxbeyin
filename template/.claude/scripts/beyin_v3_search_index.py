"""Persistent disposable SQLite FTS5 + inverted BM25 search index for Beyin V3.

Pure Python standard library (sqlite3 + FTS5). Stores only default-eligible pool tokens
in state_dir/search-index.sqlite3 (chmod 0600, WAL mode, secure_delete=ON, BEGIN IMMEDIATE
serialization, bound to (index_id, random records_gen)). Private, untrusted, rejected,
retired, and sensitive notes are excluded from the indexed pool, and removals purge freed
pages/FTS segments and truncate WAL best-effort. Every delivered record is individually
verified for freshness (SHA-256) and privacy/trust gates before packing.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
import zlib

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

from beyin_v3_record_meta import (
    ensure_record_meta,
    get_index_gen,
    has_homepage_projections,
    record_meta_ready,
    resolve_supersedes_cached,
    verify_records_freshness,
)

SEARCH_INDEX_SCHEMA = "search-index/1"
SEARCH_INDEX_NAME = "search-index.sqlite3"
# Max single-sync mutations handled via O(delta) direct update before falling back to
# full delta reconciliation; covers bulk 500-note imports without hitting a rebuild cliff.
INCREMENTAL_DIRECT_LIMIT = 1000
# Vault record count at which the persistent SQLite index activates automatically; below
# 200 notes passages.json is sub-millisecond and existing small-vault tests stay untouched.
SEARCH_INDEX_MIN_RECORDS = 200
_SQL_IN_CHUNK = 500


def verify_delivered_record(store, record, *, audience="internal", rejected_only=False):
    """Per-record SHA-256 + privacy/trust gate applied to every record delivered by the fast path."""
    from beyin_v3 import _rejected_inference, _untrusted, effective_visibility, sensitive_source

    allowed = (
        {"public"}
        if audience == "public"
        else {"public", "internal"}
        if audience == "internal"
        else {"public", "internal", "private"}
    )
    try:
        src = record["source"]
        if sensitive_source(src):
            return False
        if effective_visibility(record) not in allowed or _untrusted(record):
            return False
        if _rejected_inference(record) != rejected_only:
            return False
        store._source(src)
        actual = hashlib.sha256((store.vault_root / src).read_bytes()).hexdigest()
        return actual == record.get("source_sha256")
    except (ValueError, OSError, KeyError, TypeError):
        return False


def _fts5_available():
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute('CREATE VIRTUAL TABLE _t USING fts5(x, tokenize="ascii tokenchars \'-\'")')
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False


FTS5_AVAILABLE = _fts5_available()


def _enabled():
    return FTS5_AVAILABLE and os.environ.get("BEYIN_SEARCH_INDEX") != "0"


def _should_use_search_index(store, mem_db):
    """Engage SQLite search index for vaults >= SEARCH_INDEX_MIN_RECORDS (or when already present / forced)."""
    if not _enabled():
        return False
    if os.environ.get("BEYIN_SEARCH_INDEX") == "1":
        return True
    if _search_db_path(store.state_dir).is_file():
        return True
    try:
        cnt = mem_db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    except sqlite3.Error:
        return False
    return cnt >= SEARCH_INDEX_MIN_RECORDS


def _search_db_path(state_dir):
    return Path(state_dir) / SEARCH_INDEX_NAME


def _busy_ms(timeout):
    return max(50, int(float(timeout) * 1000))


def _connect_search_db(state_dir, read_only=False, timeout=5.0):
    path = _search_db_path(state_dir)
    if path.is_symlink():
        raise ValueError("search index must not be a symlink")
    bms = _busy_ms(timeout)
    if read_only:
        if not path.is_file():
            return None
        db = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout, isolation_level=None
        )
        db.execute(f"PRAGMA busy_timeout={bms}")
        db.execute("PRAGMA query_only=ON")
        return db
    existed = path.exists()
    db = sqlite3.connect(path, timeout=timeout, isolation_level=None)
    db.execute(f"PRAGMA busy_timeout={bms}")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA secure_delete=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    if not existed and os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass
    return db


def _index_version_stamp():
    from beyin_v3 import _counts_version
    from beyin_v3_passage import _PARAMS

    return f"{SEARCH_INDEX_SCHEMA}|{_PARAMS}|{_counts_version()}"


_SCHEMA_STATEMENTS = (
    "DROP TABLE IF EXISTS p_fts",
    "DROP TABLE IF EXISTS p_blocks",
    "DROP TABLE IF EXISTS p_records",
    "DROP TABLE IF EXISTS p_df",
    "DROP TABLE IF EXISTS d_fts",
    "DROP TABLE IF EXISTS d_tf",
    "DROP TABLE IF EXISTS d_records",
    "DROP TABLE IF EXISTS d_df",
    "DROP TABLE IF EXISTS d_name_idx",
    "DROP TABLE IF EXISTS idx_meta",
    "CREATE TABLE idx_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE p_records(
        record_id TEXT PRIMARY KEY,
        content_key TEXT NOT NULL,
        in_default_pool INTEGER NOT NULL,
        passage_count INTEGER NOT NULL
    )""",
    """CREATE TABLE p_blocks(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        record_id TEXT NOT NULL,
        ord INTEGER NOT NULL,
        head TEXT NOT NULL,
        start_off INTEGER NOT NULL,
        end_off INTEGER NOT NULL,
        token_count INTEGER NOT NULL,
        tokens TEXT NOT NULL,
        head_only TEXT NOT NULL
    )""",
    "CREATE INDEX p_blocks_record ON p_blocks(record_id)",
    """CREATE VIRTUAL TABLE p_fts USING fts5(
        tokens,
        content='p_blocks',
        content_rowid='id',
        tokenize="ascii tokenchars '-'"
    )""",
    """CREATE TABLE p_df(
        token TEXT PRIMARY KEY,
        block_df INTEGER NOT NULL,
        source_df INTEGER NOT NULL
    )""",
    """CREATE TABLE d_records(
        rowid INTEGER PRIMARY KEY AUTOINCREMENT,
        record_id TEXT UNIQUE NOT NULL,
        content_key TEXT NOT NULL,
        in_default_pool INTEGER NOT NULL,
        doc_len INTEGER NOT NULL,
        name_tokens_json TEXT NOT NULL,
        tokens_z BLOB NOT NULL
    )""",
    """CREATE TABLE d_tf(
        token TEXT NOT NULL,
        doc_id INTEGER NOT NULL,
        tf INTEGER NOT NULL,
        PRIMARY KEY(token, doc_id)
    ) WITHOUT ROWID""",
    """CREATE TABLE d_df(
        token TEXT PRIMARY KEY,
        df INTEGER NOT NULL
    )""",
    """CREATE TABLE d_name_idx(
        token TEXT NOT NULL,
        record_id TEXT NOT NULL,
        PRIMARY KEY(token, record_id)
    ) WITHOUT ROWID""",
)


def _ensure_search_schema_in_tx(sdb, version):
    """Ensure schema inside an active BEGIN IMMEDIATE transaction (zero executescript)."""
    stored = None
    try:
        row = sdb.execute("SELECT value FROM idx_meta WHERE key='version'").fetchone()
        stored = row[0] if row else None
    except sqlite3.OperationalError:
        stored = None
    if stored == version:
        return False
    for stmt in _SCHEMA_STATEMENTS:
        sdb.execute(stmt)
    try:
        sdb.execute("INSERT INTO p_fts(p_fts, rank) VALUES ('secure-delete', 1)")
    except sqlite3.Error:
        pass
    sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('version', ?)", (version,))
    return True


def _purge_after_pool_removal(sdb, *, optimize_fts=False):
    """Best-effort FTS segment merge when pool entries were removed (inside active tx)."""
    if optimize_fts:
        try:
            sdb.execute("INSERT INTO p_fts(p_fts) VALUES ('optimize')")
        except sqlite3.Error:
            pass


def _checkpoint_wal_truncate(sdb):
    """Best-effort WAL truncation after COMMIT so removed tokens do not linger in -wal."""
    try:
        sdb.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass


def _default_pool_flags(store, mem_db, exclude, strict_keep, superseded):
    """Return {record_id: (content_key, in_passage_pool, in_doc_pool)} from record_meta."""
    from beyin_v3 import RETIRED_STATUSES, sensitive_source
    from beyin_v3_passage import _matches_keep, _path_key

    strict_exclude = store.STRICT_EXCLUDE
    prefixes = tuple(_path_key(p) for p in exclude)
    out = {}
    for rid, source, sha, payload_sha, rev, vis, untrusted, rejected, status_word in mem_db.execute(
        "SELECT id, source, source_sha256, payload_sha256, revision, visibility, untrusted, rejected, status_word "
        "FROM record_meta"
    ):
        ckey = f"{sha}|{rev}|{source}|{payload_sha}"
        if (
            sensitive_source(source)
            or vis not in ("public", "internal")
            or untrusted
            or rejected
            or rid in superseded
            or status_word in RETIRED_STATUSES
        ):
            out[rid] = (ckey, 0, 0)
            continue
        key = _path_key(source)
        excluded = source.startswith(strict_exclude) or key.startswith(prefixes)
        in_passage = 0 if (key.startswith("receipts/") or (excluded and not _matches_keep(key, strict_keep))) else 1
        out[rid] = (ckey, in_passage, 1)
    return out


def _flags_for_record(store, rec, prefixes, strict_keep, superseded):
    from beyin_v3 import (
        RETIRED_STATUSES,
        _json,
        _rejected_inference,
        _status_word,
        _untrusted,
        effective_visibility,
        sensitive_source,
    )
    from beyin_v3_passage import _matches_keep, _path_key

    rid = rec["id"]
    src = str(rec.get("source", ""))
    sha = str(rec.get("source_sha256", ""))
    rev = int(rec.get("revision", 1)) if isinstance(rec.get("revision"), int) else 1
    payload_sha = hashlib.sha256(_json(rec).encode("utf-8")).hexdigest()
    ckey = f"{sha}|{rev}|{src}|{payload_sha}"
    if (
        sensitive_source(src)
        or effective_visibility(rec) not in ("public", "internal")
        or _untrusted(rec)
        or _rejected_inference(rec)
        or rid in superseded
        or _status_word(rec) in RETIRED_STATUSES
    ):
        return ckey, 0, 0
    key = _path_key(src)
    excl = src.startswith(store.STRICT_EXCLUDE) or key.startswith(prefixes)
    in_p = 0 if (key.startswith("receipts/") or (excl and not _matches_keep(key, strict_keep))) else 1
    return ckey, in_p, 1


def _pool_sig(exclude, strict_keep, superseded):
    raw = json.dumps(
        {"e": list(exclude), "k": list(strict_keep), "s": sorted(superseded)},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _record_doc_features(record):
    """Compute (doc_len, counts_dict, name_sets_list, tokens_text) for one default-pool record."""
    from beyin_v3 import (
        NAME_GENERIC_TERMS,
        STOPWORDS,
        _NAME_SEPARATORS,
        _STOCK_RULE_HEADING,
        _STOCK_RULE_TITLE_TERMS,
        _fold,
        _json,
        _name_candidates,
        _token_counts,
        _tokens,
    )

    aliases = record.get("aliases", [])
    aliases = aliases if isinstance(aliases, list) else []
    alias_text = " ".join(a[:160] for a in aliases[:32] if isinstance(a, str))

    title_text = str(record.get("title", ""))
    title_terms = _tokens(title_text)
    if title_terms and title_terms <= _STOCK_RULE_TITLE_TERMS:
        title_text = ""

    search_body = record["text"]
    source = str(record.get("source", ""))
    if _fold(Path(source).stem) in ("kural", "kurallar"):
        search_body = _STOCK_RULE_HEADING.sub("", search_body)

    full_text = search_body + " " + _json(record.get("facts", {})) + " " + title_text + " " + alias_text + " "
    counts = _token_counts(full_text)
    for sw in STOPWORDS & counts.keys():
        del counts[sw]
    doc_len = sum(counts.values())

    name_sets = []
    for cand in _name_candidates(record):
        cand_tokens = _tokens(cand.translate(_NAME_SEPARATORS)) - STOPWORDS
        meaningful = sorted(t for t in cand_tokens if len(t) >= 2)
        if meaningful and (set(meaningful) - NAME_GENERIC_TERMS):
            name_sets.append(meaningful)

    tokens_text = " ".join(counts.keys())
    return doc_len, dict(counts), name_sets, tokens_text


def _apply_df_deltas(sdb, table, deltas, has_block_df=False):
    if not deltas:
        return
    tokens = list(deltas.keys())
    existing = {}
    for i in range(0, len(tokens), 500):
        chunk = tokens[i : i + 500]
        ph = ",".join("?" * len(chunk))
        if has_block_df:
            for tok, bdf, sdf in sdb.execute(
                f"SELECT token, block_df, source_df FROM {table} WHERE token IN ({ph})", chunk
            ):
                existing[tok] = (bdf, sdf)
        else:
            for tok, df in sdb.execute(
                f"SELECT token, df FROM {table} WHERE token IN ({ph})", chunk
            ):
                existing[tok] = df

    to_delete = []
    to_upsert = []
    if has_block_df:
        for tok, (dbdf, dsdf) in deltas.items():
            ob, os_ = existing.get(tok, (0, 0))
            nb, ns = ob + dbdf, os_ + dsdf
            if nb <= 0 and ns <= 0:
                to_delete.append((tok,))
            else:
                to_upsert.append((tok, max(0, nb), max(0, ns)))
        if to_delete:
            sdb.executemany(f"DELETE FROM {table} WHERE token=?", to_delete)
        if to_upsert:
            sdb.executemany(f"INSERT OR REPLACE INTO {table}(token, block_df, source_df) VALUES (?,?,?)", to_upsert)
    else:
        for tok, ddf in deltas.items():
            nd = existing.get(tok, 0) + ddf
            if nd <= 0:
                to_delete.append((tok,))
            else:
                to_upsert.append((tok, nd))
        if to_delete:
            sdb.executemany(f"DELETE FROM {table} WHERE token=?", to_delete)
        if to_upsert:
            sdb.executemany(f"INSERT OR REPLACE INTO {table}(token, df) VALUES (?,?)", to_upsert)


def _delete_passage_record(sdb, rid, old_in_p, p_deltas):
    """Remove passage blocks & FTS entries for rid; return (removed_passages, removed_sources)."""
    old_blocks = sdb.execute("SELECT id, tokens FROM p_blocks WHERE record_id=?", (rid,)).fetchall()
    rem_p, rem_s = 0, 0
    if old_in_p and old_blocks:
        seen = set()
        for _bid, toks in old_blocks:
            split = toks.split()
            seen.update(split)
            for t in split:
                c = p_deltas.get(t)
                if c is None:
                    p_deltas[t] = [-1, 0]
                else:
                    c[0] -= 1
        for t in seen:
            c = p_deltas.get(t)
            if c is None:
                p_deltas[t] = [0, -1]
            else:
                c[1] -= 1
        rem_p = len(old_blocks)
        rem_s = 1
    for bid, toks in old_blocks:
        sdb.execute("INSERT INTO p_fts(p_fts, rowid, tokens) VALUES ('delete', ?, ?)", (bid, toks))
    if old_blocks:
        sdb.execute("DELETE FROM p_blocks WHERE record_id=?", (rid,))
    sdb.execute("DELETE FROM p_records WHERE record_id=?", (rid,))
    return rem_p, rem_s


def _insert_passage_record(sdb, rid, ckey, in_p, record, _passages_fn, p_deltas):
    """Insert passage blocks ONLY when in_p == 1 (private/excluded notes store zero tokens)."""
    if not in_p:
        sdb.execute(
            "INSERT OR REPLACE INTO p_records(record_id, content_key, in_default_pool, passage_count) VALUES (?,?,0,0)",
            (rid, ckey),
        )
        return 0, 0
    blocks = _passages_fn(record)
    seen = set()
    for ord_i, (head, s_off, e_off, toks, h_only) in enumerate(blocks):
        split = toks.split()
        cur = sdb.execute(
            "INSERT INTO p_blocks(record_id, ord, head, start_off, end_off, token_count, tokens, head_only) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (rid, ord_i, head, s_off, e_off, len(split), toks, h_only),
        )
        sdb.execute("INSERT INTO p_fts(rowid, tokens) VALUES (?, ?)", (cur.lastrowid, toks))
        seen.update(split)
        for t in split:
            c = p_deltas.get(t)
            if c is None:
                p_deltas[t] = [1, 0]
            else:
                c[0] += 1
    for t in seen:
        c = p_deltas.get(t)
        if c is None:
            p_deltas[t] = [0, 1]
        else:
            c[1] += 1
    sdb.execute(
        "INSERT OR REPLACE INTO p_records(record_id, content_key, in_default_pool, passage_count) VALUES (?,?,1,?)",
        (rid, ckey, len(blocks)),
    )
    return len(blocks), 1


def _delete_doc_record(sdb, rid, d_deltas):
    """Remove doc BM25 rows for rid; return (removed_docs, removed_len)."""
    old_r = sdb.execute(
        "SELECT rowid, in_default_pool, doc_len, tokens_z FROM d_records WHERE record_id=?", (rid,)
    ).fetchone()
    if old_r is None:
        return 0, 0
    old_rowid, old_in_d, old_len, old_tz = old_r
    old_toks = zlib.decompress(old_tz).decode("ascii").split() if old_tz else []
    rem_d, rem_l = 0, 0
    if old_in_d:
        for t in old_toks:
            d_deltas[t] = d_deltas.get(t, 0) - 1
        rem_d = 1
        rem_l = old_len
    if old_toks:
        sdb.executemany("DELETE FROM d_tf WHERE token=? AND doc_id=?", [(t, old_rowid) for t in old_toks])
    sdb.execute("DELETE FROM d_name_idx WHERE record_id=?", (rid,))
    sdb.execute("DELETE FROM d_records WHERE rowid=?", (old_rowid,))
    return rem_d, rem_l


def _insert_doc_record(sdb, rid, ckey, in_d, record, d_deltas, tf_buffer=None):
    """Insert doc BM25 rows ONLY when in_d == 1 (private/untrusted notes store zero tokens)."""
    if not in_d:
        sdb.execute(
            "INSERT INTO d_records(record_id, content_key, in_default_pool, doc_len, name_tokens_json, tokens_z) "
            "VALUES (?,?,0,0,'[]',?)",
            (rid, ckey, b""),
        )
        return 0, 0
    dlen, counts_dict, name_sets, tokens_text = _record_doc_features(record)
    name_json = json.dumps(name_sets, ensure_ascii=False, separators=(",", ":"))
    tokens_z = zlib.compress(tokens_text.encode("ascii"), 1)
    cur = sdb.execute(
        "INSERT INTO d_records(record_id, content_key, in_default_pool, doc_len, name_tokens_json, tokens_z) "
        "VALUES (?,?,1,?,?,?)",
        (rid, ckey, dlen, name_json, tokens_z),
    )
    new_rowid = cur.lastrowid
    if counts_dict:
        if tf_buffer is not None:
            tf_buffer.extend((t, new_rowid, tf) for t, tf in counts_dict.items())
            if len(tf_buffer) >= 400000:
                tf_buffer.sort()
                sdb.executemany("INSERT INTO d_tf(token, doc_id, tf) VALUES (?,?,?)", tf_buffer)
                tf_buffer.clear()
        else:
            sdb.executemany(
                "INSERT INTO d_tf(token, doc_id, tf) VALUES (?,?,?)",
                [(t, new_rowid, tf) for t, tf in counts_dict.items()],
            )
    if name_sets:
        ntoks = {t for ns in name_sets for t in ns}
        sdb.executemany(
            "INSERT OR IGNORE INTO d_name_idx(token, record_id) VALUES (?, ?)",
            [(t, rid) for t in ntoks],
        )
    for t in counts_dict:
        d_deltas[t] = d_deltas.get(t, 0) + 1
    return 1, dlen


def sync_passage_index(store, mem_db, *, config=None, superseded=None, allow_write=True, deadline=None):
    """Ensure passage FTS5 index in search-index.sqlite3 is synchronized with memory.sqlite3."""
    if not _enabled():
        return False, None, {}
    from beyin_v3_passage import _passages, settings as passage_settings

    if config is None:
        config = passage_settings(store.state_dir)
    exclude = config["exclude"]
    strict_keep = config.get("strict_keep", ())

    if not record_meta_ready(mem_db):
        if store.read_only:
            return False, None, {}
        ensure_record_meta(mem_db)

    igen = get_index_gen(mem_db)
    if superseded is None:
        superseded, _ = resolve_supersedes_cached(mem_db, write=False)
    psig = _pool_sig(exclude, strict_keep, superseded)
    version = _index_version_stamp()

    timeout = min(store.busy_timeout, max(0.15, deadline - time.monotonic())) if deadline is not None else store.busy_timeout

    # Fast read-only check first: zero write locks when already up to date.
    try:
        ro = _connect_search_db(store.state_dir, read_only=True, timeout=timeout)
    except (sqlite3.Error, OSError, ValueError):
        ro = None
    if ro is not None:
        try:
            meta = dict(
                ro.execute(
                    "SELECT key, value FROM idx_meta WHERE key IN "
                    "('version', 'p_records_gen', 'p_pool_sig', 'p_passages_total', 'p_sources_total')"
                ).fetchall()
            )
            if (
                meta.get("version") == version
                and meta.get("p_records_gen") == igen
                and meta.get("p_pool_sig") == psig
            ):
                return True, ro, {
                    "passages_total": int(meta.get("p_passages_total", "0")),
                    "sources_total": int(meta.get("p_sources_total", "0")),
                    "gen": igen,
                    "psig": psig,
                }
        except sqlite3.Error:
            pass
        ro.close()

    if not allow_write:
        return False, None, {}

    try:
        sdb = _connect_search_db(store.state_dir, read_only=False, timeout=timeout)
    except (sqlite3.Error, OSError, ValueError):
        return False, None, {}

    in_tx = False
    try:
        sdb.execute("BEGIN IMMEDIATE")
        in_tx = True
        _ensure_search_schema_in_tx(sdb, version)
        meta = dict(
            sdb.execute(
                "SELECT key, value FROM idx_meta WHERE key IN "
                "('p_records_gen', 'p_pool_sig', 'p_passages_total', 'p_sources_total')"
            ).fetchall()
        )
        if meta.get("p_records_gen") == igen and meta.get("p_pool_sig") == psig:
            sdb.execute("COMMIT")
            in_tx = False
            return True, sdb, {
                "passages_total": int(meta.get("p_passages_total", "0")),
                "sources_total": int(meta.get("p_sources_total", "0")),
                "gen": igen,
                "psig": psig,
            }

        desired = _default_pool_flags(store, mem_db, exclude, strict_keep, superseded)
        existing = {
            row[0]: (row[1], row[2], row[3])
            for row in sdb.execute("SELECT record_id, content_key, in_default_pool, passage_count FROM p_records")
        }

        to_delete = [rid for rid in existing if rid not in desired]
        to_update = []
        to_demote = []
        for rid, (ckey, in_p, _in_d) in desired.items():
            old = existing.get(rid)
            if old is None or old[0] != ckey:
                to_update.append((rid, ckey, in_p))
            elif old[1] != in_p:
                if in_p == 1:
                    to_update.append((rid, ckey, 1))
                else:
                    to_demote.append((rid, ckey, old[1]))

        p_total = int(meta.get("p_passages_total", "0"))
        s_total = int(meta.get("p_sources_total", "0"))
        p_deltas = {}
        removed_from_pool = False

        for rid in to_delete:
            if existing[rid][1]:
                removed_from_pool = True
            rp, rs = _delete_passage_record(sdb, rid, existing[rid][1], p_deltas)
            p_total -= rp
            s_total -= rs

        for rid, ckey, old_in_p in to_demote:
            if old_in_p:
                removed_from_pool = True
            rp, rs = _delete_passage_record(sdb, rid, old_in_p, p_deltas)
            p_total -= rp
            s_total -= rs
            sdb.execute(
                "INSERT OR REPLACE INTO p_records(record_id, content_key, in_default_pool, passage_count) VALUES (?,?,0,0)",
                (rid, ckey),
            )

        complete = True
        built = 0
        for start in range(0, len(to_update), 200):
            if built and deadline is not None and time.monotonic() > deadline:
                complete = False
                break
            chunk = to_update[start : start + 200]
            need_ids = [rid for rid, _ck, in_p in chunk if in_p]
            payloads = {}
            if need_ids:
                ph = ",".join("?" * len(need_ids))
                payloads = dict(
                    mem_db.execute(f"SELECT id, payload FROM records WHERE id IN ({ph})", need_ids).fetchall()
                )
            for rid, ckey, in_p in chunk:
                if built and deadline is not None and time.monotonic() > deadline:
                    complete = False
                    break
                old = existing.get(rid)
                if old is not None:
                    if old[1] and not in_p:
                        removed_from_pool = True
                    rp, rs = _delete_passage_record(sdb, rid, old[1], p_deltas)
                    p_total -= rp
                    s_total -= rs
                if in_p:
                    raw = payloads.get(rid)
                    if raw is None:
                        continue
                    record = json.loads(raw)
                    ap, as_ = _insert_passage_record(sdb, rid, ckey, 1, record, _passages, p_deltas)
                    p_total += ap
                    s_total += as_
                else:
                    _insert_passage_record(sdb, rid, ckey, 0, None, _passages, p_deltas)
                built += 1

        # Verify memory.sqlite3 did not advance mid-build before stamping p_records_gen.
        if get_index_gen(mem_db) != igen:
            sdb.execute("ROLLBACK")
            in_tx = False
            sdb.close()
            return False, None, {}

        _apply_df_deltas(sdb, "p_df", p_deltas, has_block_df=True)
        _purge_after_pool_removal(sdb, optimize_fts=removed_from_pool)
        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('p_passages_total', ?)", (str(max(0, p_total)),))
        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('p_sources_total', ?)", (str(max(0, s_total)),))
        if complete:
            sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('p_records_gen', ?)", (igen,))
            sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('p_pool_sig', ?)", (psig,))
        else:
            sdb.execute("DELETE FROM idx_meta WHERE key='p_records_gen'")
        sdb.execute("COMMIT")
        in_tx = False
        if removed_from_pool:
            _checkpoint_wal_truncate(sdb)

        if not complete:
            sdb.close()
            from beyin_v3_passage import IndexPending

            raise IndexPending("search-index passage build pending")
        return True, sdb, {
            "passages_total": max(0, p_total),
            "sources_total": max(0, s_total),
            "gen": igen,
            "psig": psig,
        }
    except sqlite3.Error:
        if in_tx:
            try:
                sdb.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        sdb.close()
        return False, None, {}
    except BaseException:
        if in_tx:
            try:
                sdb.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        sdb.close()
        raise


def sync_doc_index(store, mem_db, *, superseded=None, allow_write=True):
    """Ensure document BM25 index in search-index.sqlite3 is synchronized with memory.sqlite3."""
    if not _enabled():
        return False, None, {}
    if not record_meta_ready(mem_db):
        if store.read_only:
            return False, None, {}
        ensure_record_meta(mem_db)

    igen = get_index_gen(mem_db)
    if superseded is None:
        superseded, _ = resolve_supersedes_cached(mem_db, write=False)
    dsig = _pool_sig((), (), superseded)
    version = _index_version_stamp()

    try:
        ro = _connect_search_db(store.state_dir, read_only=True, timeout=store.busy_timeout)
    except (sqlite3.Error, OSError, ValueError):
        ro = None
    if ro is not None:
        try:
            meta = dict(
                ro.execute(
                    "SELECT key, value FROM idx_meta WHERE key IN "
                    "('version', 'd_records_gen', 'd_pool_sig', 'd_docs_total', 'd_sum_len')"
                ).fetchall()
            )
            if (
                meta.get("version") == version
                and meta.get("d_records_gen") == igen
                and meta.get("d_pool_sig") == dsig
            ):
                return True, ro, {
                    "docs_total": int(meta.get("d_docs_total", "0")),
                    "sum_len": int(meta.get("d_sum_len", "0")),
                    "gen": igen,
                    "dsig": dsig,
                }
        except sqlite3.Error:
            pass
        ro.close()

    if not allow_write:
        return False, None, {}

    try:
        sdb = _connect_search_db(store.state_dir, read_only=False, timeout=store.busy_timeout)
    except (sqlite3.Error, OSError, ValueError):
        return False, None, {}

    in_tx = False
    try:
        sdb.execute("BEGIN IMMEDIATE")
        in_tx = True
        _ensure_search_schema_in_tx(sdb, version)
        meta = dict(
            sdb.execute(
                "SELECT key, value FROM idx_meta WHERE key IN "
                "('d_records_gen', 'd_pool_sig', 'd_docs_total', 'd_sum_len')"
            ).fetchall()
        )
        if meta.get("d_records_gen") == igen and meta.get("d_pool_sig") == dsig:
            sdb.execute("COMMIT")
            in_tx = False
            return True, sdb, {
                "docs_total": int(meta.get("d_docs_total", "0")),
                "sum_len": int(meta.get("d_sum_len", "0")),
                "gen": igen,
                "dsig": dsig,
            }

        desired = _default_pool_flags(store, mem_db, (), (), superseded)
        existing = {
            row[0]: (row[1], row[2], row[3], row[4])
            for row in sdb.execute("SELECT record_id, rowid, content_key, in_default_pool, doc_len FROM d_records")
        }

        to_delete = [rid for rid in existing if rid not in desired]
        to_update = []
        to_demote = []
        for rid, (ckey, _in_p, in_d) in desired.items():
            old = existing.get(rid)
            if old is None or old[1] != ckey:
                to_update.append((rid, ckey, in_d))
            elif old[2] != in_d:
                if in_d == 1:
                    to_update.append((rid, ckey, 1))
                else:
                    to_demote.append((rid, ckey))

        docs_total = int(meta.get("d_docs_total", "0"))
        sum_len = int(meta.get("d_sum_len", "0"))
        d_deltas = {}
        removed_from_pool = False

        for rid in to_delete:
            rd, rl = _delete_doc_record(sdb, rid, d_deltas)
            if rd:
                removed_from_pool = True
            docs_total -= rd
            sum_len -= rl

        for rid, ckey in to_demote:
            rd, rl = _delete_doc_record(sdb, rid, d_deltas)
            if rd:
                removed_from_pool = True
            docs_total -= rd
            sum_len -= rl
            _insert_doc_record(sdb, rid, ckey, 0, None, d_deltas)

        tf_buffer = [] if len(to_update) > 64 else None
        for start in range(0, len(to_update), 200):
            chunk = to_update[start : start + 200]
            need_ids = [rid for rid, _ck, in_d in chunk if in_d]
            payloads = {}
            if need_ids:
                ph = ",".join("?" * len(need_ids))
                payloads = dict(
                    mem_db.execute(f"SELECT id, payload FROM records WHERE id IN ({ph})", need_ids).fetchall()
                )
            for rid, ckey, in_d in chunk:
                if rid in existing:
                    rd, rl = _delete_doc_record(sdb, rid, d_deltas)
                    if rd and not in_d:
                        removed_from_pool = True
                    docs_total -= rd
                    sum_len -= rl
                if in_d:
                    raw = payloads.get(rid)
                    if raw is None:
                        continue
                    record = json.loads(raw)
                    ad, al = _insert_doc_record(sdb, rid, ckey, 1, record, d_deltas, tf_buffer=tf_buffer)
                    docs_total += ad
                    sum_len += al
                else:
                    _insert_doc_record(sdb, rid, ckey, 0, None, d_deltas)
        if tf_buffer:
            tf_buffer.sort()
            sdb.executemany("INSERT INTO d_tf(token, doc_id, tf) VALUES (?,?,?)", tf_buffer)
            tf_buffer.clear()

        # Verify memory.sqlite3 did not advance mid-build before stamping d_records_gen.
        if get_index_gen(mem_db) != igen:
            sdb.execute("ROLLBACK")
            in_tx = False
            sdb.close()
            return False, None, {}

        _apply_df_deltas(sdb, "d_df", d_deltas, has_block_df=False)
        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('d_docs_total', ?)", (str(max(0, docs_total)),))
        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('d_sum_len', ?)", (str(max(0, sum_len)),))
        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('d_records_gen', ?)", (igen,))
        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('d_pool_sig', ?)", (dsig,))
        sdb.execute("COMMIT")
        in_tx = False
        if removed_from_pool:
            _checkpoint_wal_truncate(sdb)

        return True, sdb, {
            "docs_total": max(0, docs_total),
            "sum_len": max(0, sum_len),
            "gen": igen,
            "dsig": dsig,
        }
    except sqlite3.Error:
        if in_tx:
            try:
                sdb.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        sdb.close()
        return False, None, {}
    except BaseException:
        if in_tx:
            try:
                sdb.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        sdb.close()
        raise


def passage_index_ready(store):
    """True once a passage index of this version has completed (it may trail memory.sqlite3 by a few records).

    The first build is never paid by a waiting hook: until build_search_index completes it in the
    background, query_passages_fast declines and beyin_v3_passage answers from passages.json as before.
    """
    try:
        ro = _connect_search_db(store.state_dir, read_only=True, timeout=min(store.busy_timeout, 0.5))
    except (sqlite3.Error, OSError, ValueError):
        return False
    if ro is None:
        return False
    try:
        meta = dict(ro.execute("SELECT key, value FROM idx_meta WHERE key IN ('version', 'p_records_gen')").fetchall())
    except sqlite3.Error:
        return False
    finally:
        ro.close()
    return meta.get("version") == _index_version_stamp() and "p_records_gen" in meta


def build_search_index(store):
    """Complete the passage and document indexes without a deadline (background maintenance worker).

    Returns True when the passage index is complete afterwards. A failure leaves the previous index
    (or none) in place: every reader then keeps the original passages.json / note-level path.
    """
    if not _enabled() or store.read_only:
        return False
    try:
        with store._connect() as mem_db:
            if not _should_use_search_index(store, mem_db) or has_homepage_projections(mem_db):
                return False
            if not record_meta_ready(mem_db):
                ensure_record_meta(mem_db)
            superseded, _ = resolve_supersedes_cached(mem_db, write=False)
            ok, sdb, _ = sync_passage_index(store, mem_db, superseded=superseded, allow_write=True)
            if sdb is not None:
                sdb.close()
            _, ddb, _ = sync_doc_index(store, mem_db, superseded=superseded, allow_write=True)
            if ddb is not None:
                ddb.close()
            return bool(ok)
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return False


def sync_existing_search_index(
    store, mem_db, *, prev_gen=None, new_gen=None, deleted_ids=None, upserted_records=None
):
    """Incrementally update search-index.sqlite3 after SyncEngine._sync commits mutations."""
    if not _enabled() or not _search_db_path(store.state_dir).is_file():
        return
    try:
        from beyin_v3_passage import _passages, _path_key, settings as passage_settings

        superseded, _ = resolve_supersedes_cached(mem_db, write=False)
        config = passage_settings(store.state_dir)
        exclude = config["exclude"]
        strict_keep = config.get("strict_keep", ())
        psig = _pool_sig(exclude, strict_keep, superseded)
        dsig = _pool_sig((), (), superseded)
        version = _index_version_stamp()

        # Direct O(delta) incremental path up to INCREMENTAL_DIRECT_LIMIT (1000) mutations.
        # Stamps the caller's exact committed new_gen (captured inside the sync transaction)
        # so an intervening writer's generation is never claimed without its mutations.
        if (
            prev_gen is not None
            and new_gen is not None
            and deleted_ids is not None
            and upserted_records is not None
            and len(deleted_ids) + len(upserted_records) <= INCREMENTAL_DIRECT_LIMIT
        ):
            sdb = _connect_search_db(store.state_dir, read_only=False, timeout=store.busy_timeout)
            in_tx = False
            try:
                sdb.execute("BEGIN IMMEDIATE")
                in_tx = True
                meta = dict(
                    sdb.execute(
                        "SELECT key, value FROM idx_meta WHERE key IN "
                        "('version', 'p_records_gen', 'p_pool_sig', 'p_passages_total', 'p_sources_total', "
                        "'d_records_gen', 'd_pool_sig', 'd_docs_total', 'd_sum_len')"
                    ).fetchall()
                )
                if meta.get("version") != version:
                    meta = {}
                p_fast = meta.get("p_records_gen") == prev_gen and meta.get("p_pool_sig") == psig
                d_fast = meta.get("d_records_gen") == prev_gen and meta.get("d_pool_sig") == dsig
                if p_fast or d_fast:
                    prefixes = tuple(_path_key(p) for p in exclude)
                    touch_ids = list(deleted_ids) + [r["id"] for r in upserted_records]
                    p_removed_pool = False
                    d_removed_pool = False

                    if p_fast:
                        p_total = int(meta.get("p_passages_total", "0"))
                        s_total = int(meta.get("p_sources_total", "0"))
                        p_deltas = {}
                        old_p_pool = {}
                        for rid in touch_ids:
                            old_r = sdb.execute(
                                "SELECT in_default_pool FROM p_records WHERE record_id=?", (rid,)
                            ).fetchone()
                            if old_r is not None:
                                old_p_pool[rid] = old_r[0]
                                rp, rs = _delete_passage_record(sdb, rid, old_r[0], p_deltas)
                                p_total -= rp
                                s_total -= rs
                        for rid in deleted_ids:
                            if old_p_pool.get(rid):
                                p_removed_pool = True
                        for rec in upserted_records:
                            ckey, in_p, _ = _flags_for_record(store, rec, prefixes, strict_keep, superseded)
                            if old_p_pool.get(rec["id"]) and not in_p:
                                p_removed_pool = True
                            ap, as_ = _insert_passage_record(sdb, rec["id"], ckey, in_p, rec, _passages, p_deltas)
                            p_total += ap
                            s_total += as_
                        _apply_df_deltas(sdb, "p_df", p_deltas, has_block_df=True)
                        _purge_after_pool_removal(sdb, optimize_fts=p_removed_pool)
                        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('p_passages_total', ?)", (str(max(0, p_total)),))
                        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('p_sources_total', ?)", (str(max(0, s_total)),))
                        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('p_records_gen', ?)", (new_gen,))

                    if d_fast:
                        docs_total = int(meta.get("d_docs_total", "0"))
                        sum_len = int(meta.get("d_sum_len", "0"))
                        d_deltas = {}
                        old_d_pool = {}
                        for rid in touch_ids:
                            rd, rl = _delete_doc_record(sdb, rid, d_deltas)
                            if rd:
                                old_d_pool[rid] = 1
                            docs_total -= rd
                            sum_len -= rl
                        for rid in deleted_ids:
                            if old_d_pool.get(rid):
                                d_removed_pool = True
                        tf_buffer = [] if len(upserted_records) > 64 else None
                        for rec in upserted_records:
                            ckey, _, in_d = _flags_for_record(store, rec, prefixes, strict_keep, superseded)
                            if old_d_pool.get(rec["id"]) and not in_d:
                                d_removed_pool = True
                            ad, al = _insert_doc_record(sdb, rec["id"], ckey, in_d, rec, d_deltas, tf_buffer=tf_buffer)
                            docs_total += ad
                            sum_len += al
                        if tf_buffer:
                            tf_buffer.sort()
                            sdb.executemany("INSERT INTO d_tf(token, doc_id, tf) VALUES (?,?,?)", tf_buffer)
                            tf_buffer.clear()
                        _apply_df_deltas(sdb, "d_df", d_deltas, has_block_df=False)
                        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('d_docs_total', ?)", (str(max(0, docs_total)),))
                        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('d_sum_len', ?)", (str(max(0, sum_len)),))
                        sdb.execute("INSERT OR REPLACE INTO idx_meta VALUES ('d_records_gen', ?)", (new_gen,))

                    sdb.execute("COMMIT")
                    in_tx = False
                    if p_removed_pool or d_removed_pool:
                        _checkpoint_wal_truncate(sdb)
                    if (p_fast or "p_records_gen" not in meta) and (d_fast or "d_records_gen" not in meta):
                        return
                else:
                    sdb.execute("ROLLBACK")
                    in_tx = False
            except sqlite3.Error:
                if in_tx:
                    try:
                        sdb.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
            finally:
                sdb.close()

        # Fallback: delta reconciliation for whichever sub-index has already been built
        ro = _connect_search_db(store.state_dir, read_only=True, timeout=store.busy_timeout)
        if ro is None:
            return
        try:
            keys = {r[0] for r in ro.execute("SELECT key FROM idx_meta WHERE key IN ('p_records_gen', 'd_records_gen')")}
        except sqlite3.Error:
            keys = set()
        finally:
            ro.close()
        if "p_records_gen" in keys:
            _, sdb, _ = sync_passage_index(store, mem_db, superseded=superseded, allow_write=True)
            if sdb is not None:
                sdb.close()
        if "d_records_gen" in keys:
            _, sdb, _ = sync_doc_index(store, mem_db, superseded=superseded, allow_write=True)
            if sdb is not None:
                sdb.close()
    except (sqlite3.Error, OSError, ValueError, TypeError):
        pass  # derived index update must never fail sync


def _fts_quote(token):
    return '"' + token.replace('"', '""') + '"'


def _fts_candidate_rowids(sdb, fts_table, term_groups, min_shared, named_tokens):
    candidates = set()
    if named_tokens:
        expr = " OR ".join(_fts_quote(t) for t in sorted(named_tokens))
        for (rowid,) in sdb.execute(f"SELECT rowid FROM {fts_table} WHERE {fts_table} MATCH ?", (expr,)):
            candidates.add(rowid)

    if not term_groups:
        return candidates

    if min_shared <= 1:
        all_toks = sorted({t for grp in term_groups for t in grp})
        if all_toks:
            expr = " OR ".join(_fts_quote(t) for t in all_toks)
            for (rowid,) in sdb.execute(f"SELECT rowid FROM {fts_table} WHERE {fts_table} MATCH ?", (expr,)):
                candidates.add(rowid)
        return candidates

    if min_shared == 2 and len(term_groups) <= 6:
        grp_exprs = [
            "(" + " OR ".join(_fts_quote(t) for t in sorted(grp)) + ")"
            for grp in term_groups
            if grp
        ]
        pairs = []
        for i in range(len(grp_exprs)):
            for j in range(i + 1, len(grp_exprs)):
                pairs.append(f"({grp_exprs[i]} AND {grp_exprs[j]})")
        if pairs:
            expr = " OR ".join(pairs)
            for (rowid,) in sdb.execute(f"SELECT rowid FROM {fts_table} WHERE {fts_table} MATCH ?", (expr,)):
                candidates.add(rowid)
        return candidates

    counts = Counter()
    for grp in term_groups:
        if not grp:
            continue
        expr = " OR ".join(_fts_quote(t) for t in sorted(grp))
        for (rowid,) in sdb.execute(f"SELECT rowid FROM {fts_table} WHERE {fts_table} MATCH ?", (expr,)):
            counts[rowid] += 1
    for rowid, c in counts.items():
        if c >= min_shared:
            candidates.add(rowid)
    return candidates


def _rank_passages_core(
    store,
    mem_db,
    sdb,
    stats,
    stale_ids,
    terms,
    compounds,
    *,
    floor,
    min_shared,
    ignored,
    today,
):
    """Shared passage scorer for both strict context_for and loose_ranking_fast."""
    from beyin_v3 import (
        _is_closed_task,
        _name_match_score,
        _query_roots,
        _short_root,
        _WHOLE_WORDS,
        is_due_task,
    )
    from beyin_v3_passage import COVERAGE_CAP, LONG_MIN_SHARED, _IDENTIFIER, _weight

    passages_total = stats["passages_total"]
    sources_total = stats["sources_total"]
    if sources_total == 0 or not terms:
        return [], {}, 0, [], [], []

    stale_block_adj = {}
    stale_source_adj = {}
    if stale_ids:
        stale_list = list(stale_ids)
        stale_in_pool = []
        for i in range(0, len(stale_list), _SQL_IN_CHUNK):
            chunk = stale_list[i : i + _SQL_IN_CHUNK]
            ph = ",".join("?" * len(chunk))
            stale_in_pool.extend(
                r[0]
                for r in sdb.execute(
                    f"SELECT record_id FROM p_records WHERE in_default_pool=1 AND record_id IN ({ph})",
                    chunk,
                )
            )
        if stale_in_pool:
            sources_total = max(0, sources_total - len(stale_in_pool))
            by_rec = {}
            for i in range(0, len(stale_in_pool), _SQL_IN_CHUNK):
                chunk = stale_in_pool[i : i + _SQL_IN_CHUNK]
                ph2 = ",".join("?" * len(chunk))
                for rid, toks in sdb.execute(
                    f"SELECT record_id, tokens FROM p_blocks WHERE record_id IN ({ph2})",
                    chunk,
                ):
                    passages_total = max(0, passages_total - 1)
                    split = toks.split()
                    rec_seen = by_rec.setdefault(rid, set())
                    rec_seen.update(split)
                    for t in split:
                        stale_block_adj[t] = stale_block_adj.get(t, 0) + 1
            for rec_seen in by_rec.values():
                for t in rec_seen:
                    stale_source_adj[t] = stale_source_adj.get(t, 0) + 1

    def fetch_dfs(tok_set):
        if not tok_set:
            return {}, {}
        toks_list = list(tok_set)
        bdf, sdf = {}, {}
        for i in range(0, len(toks_list), 500):
            chunk = toks_list[i : i + 500]
            ph = ",".join("?" * len(chunk))
            for tok, b, s in sdb.execute(
                f"SELECT token, block_df, source_df FROM p_df WHERE token IN ({ph})", chunk
            ):
                nb = b - stale_block_adj.get(tok, 0)
                ns = s - stale_source_adj.get(tok, 0)
                if nb > 0:
                    bdf[tok] = nb
                if ns > 0:
                    sdf[tok] = ns
        return bdf, sdf

    cand_roots = {
        _short_root(t)
        for t in terms
        if t not in _WHOLE_WORDS and _short_root(t) is not None
    }
    all_lookup = terms | cand_roots | set(compounds.values())
    block_df, source_df = fetch_dfs(all_lookup)

    needs_long_minimum = min_shared >= LONG_MIN_SHARED
    eff_min_shared = min(min_shared, len(terms))
    p_tot = max(1, passages_total)
    s_tot = max(1, sources_total)
    wanted = min(len(terms), COVERAGE_CAP)
    probes = [(term, " " + term + " ") for term in sorted(terms)]
    exact = {term for term in terms if _IDENTIFIER.fullmatch(term)}
    named = exact | {term.replace("-", "") for term in exact}
    # In a long paste a joined spelling counts toward the minimum like any other rare term.
    minimum_exempt = exact if needs_long_minimum else named
    root_of = _query_roots(terms, lambda tok: source_df.get(tok, 0), ignored)
    roots = [(" " + term + " ", root, " " + root + " ") for term, root in sorted(root_of.items())]
    joined = [
        (" " + term + " ", " " + root_of.get(term, term) + " ", stem, " " + stem + " ")
        for term, stem in sorted(compounds.items())
        if term in terms
    ]

    term_groups = []
    for term in sorted(terms):
        grp = {term}
        if term in root_of:
            grp.add(root_of[term])
        if term in compounds:
            grp.add(compounds[term])
        term_groups.append(grp)

    cand_rowids = _fts_candidate_rowids(sdb, "p_fts", term_groups, eff_min_shared, minimum_exempt)
    if not cand_rowids:
        return [], block_df, p_tot, probes, roots, joined

    admitted_by_rec = {}
    if len(cand_rowids) > 128:
        tok_sets = {}
        all_probe_toks = sorted(terms | set(root_of.values()) | set(compounds.values()))
        for tok in all_probe_toks:
            tok_sets[tok] = {
                r[0]
                for r in sdb.execute("SELECT rowid FROM p_fts WHERE p_fts MATCH ?", (_fts_quote(tok),))
            } & cand_rowids
        b_idf_max = math.log((p_tot + 1) / 2) + 1
        s_idf_max = math.log((s_tot + 1) / 2) + 1
        b_idf = {t: (math.log((p_tot + 1) / (block_df.get(t, 0) + 1)) + 1) / b_idf_max for t in all_probe_toks}
        s_idf = {t: (math.log((s_tot + 1) / (source_df.get(t, 0) + 1)) + 1) / s_idf_max for t in all_probe_toks}
        sorted_terms = sorted(terms)
        root_pairs = sorted(root_of.items())
        joined_triples = [
            (term, root_of.get(term, term), stem)
            for term, stem in sorted(compounds.items())
            if term in terms
        ]

        if floor > 0 and not named and not root_pairs and not joined_triples and len(sorted_terms) <= 4:
            k_t = len(sorted_terms)
            for mask in range(1, 1 << k_t):
                subset = [sorted_terms[bit] for bit in range(k_t) if mask & (1 << bit)]
                if len(subset) < eff_min_shared:
                    continue
                sub_ids = set(tok_sets[subset[0]])
                for t in subset[1:]:
                    sub_ids &= tok_sets[t]
                if not sub_ids:
                    continue
                for bit in range(k_t):
                    if not (mask & (1 << bit)):
                        sub_ids -= tok_sets[sorted_terms[bit]]
                if not sub_ids:
                    continue
                coverage = min(1.0, len(subset) / wanted)
                b_factor = sum(b_idf[t] for t in subset) * coverage
                ratio = b_factor / floor
                max_tok = int(math.exp(ratio) - 10.0) + 1 if ratio < 20.0 else 10**9
                if max_tok < 1:
                    continue
                s_factor = sum(s_idf[t] for t in subset) * coverage
                sub_list = list(sub_ids)
                for i in range(0, len(sub_list), 500):
                    chunk = sub_list[i : i + 500]
                    ph = ",".join("?" * len(chunk))
                    for bid, rid, tok_count in sdb.execute(
                        f"SELECT id, record_id, token_count FROM p_blocks WHERE id IN ({ph}) AND token_count <= ?",
                        chunk + [max_tok],
                    ):
                        if stale_ids and rid in stale_ids:
                            continue
                        inv_log = 1.0 / math.log(10 + tok_count)
                        if b_factor * inv_log < floor:
                            continue
                        lex_rank = s_factor * inv_log
                        cur = admitted_by_rec.get(rid)
                        if cur is None or lex_rank > cur[0]:
                            admitted_by_rec[rid] = (lex_rank, bid, None, None, None, None)
        else:
            cand_list = list(cand_rowids)
            for i in range(0, len(cand_list), 500):
                chunk = cand_list[i : i + 500]
                ph = ",".join("?" * len(chunk))
                for bid, rid, tok_count in sdb.execute(
                    f"SELECT id, record_id, token_count FROM p_blocks WHERE id IN ({ph})", chunk
                ):
                    if stale_ids and rid in stale_ids:
                        continue
                    shared = [t for t in sorted_terms if bid in tok_sets[t]]
                    if root_pairs:
                        shared += [rt for tm, rt in root_pairs if bid not in tok_sets[tm] and bid in tok_sets[rt]]
                    if joined_triples:
                        shared += [
                            st
                            for tm, rt, st in joined_triples
                            if bid not in tok_sets[tm] and bid not in tok_sets[rt] and bid in tok_sets[st]
                        ]
                    has_named = bool(named.intersection(shared)) if named else False
                    has_min_exempt = bool(minimum_exempt.intersection(shared)) if minimum_exempt else False
                    if len(shared) < eff_min_shared and not has_min_exempt:
                        continue
                    coverage = 1.0 if has_named else min(1.0, len(shared) / wanted)
                    inv_log = 1.0 / math.log(10 + tok_count)
                    if floor > 0 and not has_named:
                        bw = sum(b_idf[t] for t in shared) * inv_log * coverage
                        if bw < floor:
                            continue
                    lex_rank = sum(s_idf[t] for t in shared) * inv_log * coverage
                    cur = admitted_by_rec.get(rid)
                    if cur is None or lex_rank > cur[0]:
                        admitted_by_rec[rid] = (lex_rank, bid, None, None, None, None)
    else:
        cand_list = list(cand_rowids)
        raw_passages = []
        for i in range(0, len(cand_list), 500):
            chunk = cand_list[i : i + 500]
            ph = ",".join("?" * len(chunk))
            raw_passages.extend(
                sdb.execute(
                    f"SELECT id, record_id, head, start_off, end_off, token_count, tokens "
                    f"FROM p_blocks WHERE id IN ({ph})",
                    chunk,
                ).fetchall()
            )
        if stale_ids:
            raw_passages = [row for row in raw_passages if row[1] not in stale_ids]
        for bid, rid, head, s_off, e_off, tok_count, toks_raw in raw_passages:
            tokens = " " + toks_raw + " "
            shared = [term for term, probe in probes if probe in tokens]
            shared += [root for term_probe, root, probe in roots if term_probe not in tokens and probe in tokens]
            if joined:
                shared += [
                    stem
                    for term_probe, root_probe, stem, probe in joined
                    if term_probe not in tokens and root_probe not in tokens and probe in tokens
                ]
            if len(shared) < eff_min_shared and not minimum_exempt.intersection(shared):
                continue
            coverage = 1.0 if named.intersection(shared) else min(1.0, len(shared) / wanted)
            if floor > 0 and not named.intersection(shared) and _weight(shared, block_df, p_tot, tok_count) * coverage < floor:
                continue
            lex_rank = _weight(shared, source_df, s_tot, tok_count) * coverage
            cur = admitted_by_rec.get(rid)
            if cur is None or lex_rank > cur[0]:
                admitted_by_rec[rid] = (lex_rank, bid, head, s_off, e_off, tokens)

    if not admitted_by_rec:
        return [], block_df, p_tot, probes, roots, joined

    rec_ids = list(admitted_by_rec.keys())
    meta_map = {}
    for i in range(0, len(rec_ids), 500):
        chunk = rec_ids[i : i + 500]
        ph = ",".join("?" * len(chunk))
        for row in mem_db.execute(
            f"SELECT id, source, title, kind, status_word, updated_at, due_at, aliases_json "
            f"FROM record_meta WHERE id IN ({ph})",
            chunk,
        ):
            meta_map[row[0]] = row

    scored = []
    for rid, (lex_rank, bid, head, s_off, e_off, tokens) in admitted_by_rec.items():
        mrow = meta_map.get(rid)
        if mrow is None:
            continue
        _, source, title, kind, status_word, updated_at, due_at, aliases_json = mrow
        aliases = json.loads(aliases_json) if aliases_json and aliases_json != "[]" else []
        mini_rec = {
            "id": rid,
            "source": source,
            "title": title,
            "kind": kind,
            "status": status_word,
            "updated_at": updated_at,
            "due_at": due_at,
            "aliases": aliases,
        }
        rank = lex_rank
        name_score = _name_match_score(mini_rec, terms)
        if name_score > 0:
            rank += 10.0 * name_score
        if is_due_task(mini_rec, today):
            rank += store.DUE_STRICT_BONUS
        elif _is_closed_task(mini_rec):
            rank -= store.CLOSED_TASK_PENALTY
        scored.append((rank, updated_at, rid, bid, head, s_off, e_off, tokens))

    scored.sort(key=lambda item: (item[1], item[2]), reverse=True)
    scored.sort(key=lambda item: -item[0])
    return scored, block_df, p_tot, probes, roots, joined


def query_passages_fast(
    store,
    harness,
    query,
    project=None,
    audience="internal",
    statuses=None,
    limit=5,
    budget_chars=8000,
    strict=True,
    today=None,
):
    """SQLite FTS5-backed passage retrieval matching beyin_v3_passage.context_for."""
    if not _enabled():
        return None
    from beyin_v3 import HARNESSES, STOPWORDS, _strict_terms, _tokens, pack_context, pack_widened, sensitive_source
    from beyin_v3_evidence import reference, strict_extensions
    from beyin_v3_passage import (
        ACK_WORDS,
        BUILD_SECONDS,
        LONG_CHARS,
        LONG_KEEP,
        LONG_MIN_SHARED,
        LONG_SHARE,
        LONG_TERMS,
        MIN_SHARED,
        _IDENTIFIER,
        _excerpt,
        _partial,
        _query_terms,
        _runner_up,
        settings as passage_settings,
    )

    if harness not in HARNESSES:
        raise ValueError("unsupported harness")
    if strict is not True:
        raise ValueError("passage retrieval is the strict path only")
    if audience not in ("public", "internal", "private"):
        raise ValueError("invalid audience")
    if not isinstance(query, str) or type(limit) is not int or limit < 0 or type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid query or budget")
    if isinstance(statuses, str):
        statuses = [statuses]

    if audience != "internal" or project is not None or statuses is not None:
        return None

    config = passage_settings(store.state_dir)
    ignored = STOPWORDS | _tokens(project or "")
    terms, compounds = _query_terms(query, ignored)

    with store._connect() as mem_db:
        if not _should_use_search_index(store, mem_db):
            return None
        if has_homepage_projections(mem_db):
            return None
        if not passage_index_ready(store):
            # First build belongs to the background worker (build_search_index), never to a waiting hook.
            return None
        if not record_meta_ready(mem_db):
            if store.read_only:
                return None
            ensure_record_meta(mem_db)
        superseded, _ = resolve_supersedes_cached(mem_db, write=False)

        trust_fresh = bool(getattr(store, "_trust_fresh_sync", False))
        stale_ids = set()
        if not trust_fresh:
            meta_items = mem_db.execute(
                "SELECT id, source, source_sha256, visibility, untrusted, rejected FROM record_meta"
            ).fetchall()
            elig_items = [
                (rid, src, sha)
                for rid, src, sha, vis, untrusted, rej in meta_items
                if not sensitive_source(src) and vis in ("public", "internal") and not untrusted and not rej
            ]
            _, stale_ids = verify_records_freshness(store, mem_db, elig_items)
        stale_count = len(stale_ids)

        store._passage_index = None
        from beyin_v3_passage import IndexPending

        try:
            ok, sdb, stats = sync_passage_index(
                store,
                mem_db,
                config=config,
                superseded=superseded,
                allow_write=True,
                deadline=time.monotonic() + BUILD_SECONDS,
            )
        except IndexPending:
            # A catch-up larger than one turn's budget keeps its progress; passages.json answers this turn.
            return None
        if not ok or sdb is None:
            return None

        # Preserve passage memo for Jev loose_ranking within the same process
        store._passage_index = (("internal", None, None), "fast_sqlite", (stats, frozenset(stale_ids), today))

        try:
            if not terms or terms <= ACK_WORDS:
                return pack_context([], limit, budget_chars, stale_count)
            if stats["sources_total"] == 0:
                return pack_context([], limit, budget_chars, stale_count)

            min_shared = MIN_SHARED
            if len(query) > LONG_CHARS or len(terms) > LONG_TERMS:
                stale_src_adj = {}
                stale_pool_count = 0
                if stale_ids:
                    stale_list = list(stale_ids)
                    stale_pool = []
                    for i in range(0, len(stale_list), _SQL_IN_CHUNK):
                        chunk = stale_list[i : i + _SQL_IN_CHUNK]
                        ph_st = ",".join("?" * len(chunk))
                        stale_pool.extend(
                            r[0]
                            for r in sdb.execute(
                                f"SELECT record_id FROM p_records WHERE in_default_pool=1 AND record_id IN ({ph_st})",
                                chunk,
                            )
                        )
                    stale_pool_count = len(stale_pool)
                    if stale_pool:
                        by_rec = {}
                        for i in range(0, len(stale_pool), _SQL_IN_CHUNK):
                            chunk = stale_pool[i : i + _SQL_IN_CHUNK]
                            ph_st2 = ",".join("?" * len(chunk))
                            for rid, toks in sdb.execute(
                                f"SELECT record_id, tokens FROM p_blocks WHERE record_id IN ({ph_st2})",
                                chunk,
                            ):
                                by_rec.setdefault(rid, set()).update(toks.split())
                        for rec_seen in by_rec.values():
                            for tok in rec_seen:
                                stale_src_adj[tok] = stale_src_adj.get(tok, 0) + 1
                toks_list = list(terms | set(compounds.values()))
                sdf_long = {}
                for i in range(0, len(toks_list), 500):
                    chunk = toks_list[i : i + 500]
                    ph = ",".join("?" * len(chunk))
                    for tok, s in sdb.execute(f"SELECT token, source_df FROM p_df WHERE token IN ({ph})", chunk):
                        ns = s - stale_src_adj.get(tok, 0)
                        if ns > 0:
                            sdf_long[tok] = ns
                total_src = max(1, stats["sources_total"] - stale_pool_count)
                max_sources = max(1, int(LONG_SHARE * total_src))
                frequency = {}
                for t in terms:
                    count = sdf_long.get(t, 0)
                    # The joined spelling may be indexed even when the hyphenated spelling is absent.
                    if not count and t in compounds and _IDENTIFIER.fullmatch(t):
                        count = sdf_long.get(compounds[t], 0)
                    if 0 < count <= max_sources:
                        frequency[t] = count
                usable = sorted(frequency, key=lambda t: (frequency[t], -len(t), t))
                terms = set(usable[:LONG_KEEP])
                # A rare exact spelling can have a joined spelling that is too common for a long paste.
                compounds = {
                    t: j for t, j in compounds.items()
                    if t in terms and (not _IDENTIFIER.fullmatch(t) or sdf_long.get(j, 0) <= max_sources)
                }
                min_shared = LONG_MIN_SHARED
                if not terms:
                    return pack_context([], limit, budget_chars, stale_count)

            terms = _strict_terms(terms)
            if not terms:
                return pack_context([], limit, budget_chars, stale_count)

            scored, block_df, p_tot, probes, roots, joined = _rank_passages_core(
                store,
                mem_db,
                sdb,
                stats,
                stale_ids,
                terms,
                compounds,
                floor=config["floor"],
                min_shared=min_shared,
                ignored=ignored,
                today=today,
            )
            if not scored:
                return pack_context([], limit, budget_chars, stale_count)

            chosen_rows = []
            for item in scored:
                if len(chosen_rows) >= limit:
                    break
                rid = item[2]
                row = mem_db.execute("SELECT payload FROM records WHERE id=?", (rid,)).fetchone()
                if row is None:
                    continue
                full_rec = json.loads(row[0])
                # Always verify SHA-256 + privacy/trust gates on every delivered record
                if not verify_delivered_record(store, full_rec, audience="internal", rejected_only=False):
                    if trust_fresh:
                        store._trust_fresh_sync = False
                        return query_passages_fast(
                            store, harness, query, project=project, audience=audience,
                            statuses=statuses, limit=limit, budget_chars=budget_chars,
                            strict=strict, today=today,
                        )
                    return None
                chosen_rows.append((item, full_rec))

            records_out, wider, evidence, extensions = [], {}, {}, {}
            for item, record in chosen_rows:
                _rank, _upd, rid, bid, head, s_off, e_off, tokens = item
                sib_rows = sdb.execute(
                    "SELECT id, head, start_off, end_off, tokens, head_only FROM p_blocks WHERE record_id=? ORDER BY ord",
                    (rid,),
                ).fetchall()
                if head is None:
                    for sbid, sh, ss, se, stoks, _shonly in sib_rows:
                        if sbid == bid:
                            head, s_off, e_off, tokens = sh, ss, se, " " + stoks + " "
                            break
                first = (record, head, s_off, e_off, tokens)
                siblings = [
                    ((record, sh, ss, se, " " + stoks + " "), " " + shonly + " ")
                    for sbid, sh, ss, se, stoks, shonly in sib_rows
                    if sbid != bid
                ]
                second = _runner_up(siblings, probes, block_df, p_tot, roots, joined)
                records_out.append(dict(record, text=_excerpt(record, [first]), text_truncated=_partial(record, [first])))
                evidence[rid] = reference(record, [(first[1], first[2], first[3])], "strict")
                if second is not None:
                    wider[rid] = dict(
                        record,
                        text=_excerpt(record, [first, second]),
                        text_truncated=_partial(record, [first, second]),
                    )
                    evidence[rid]["variants"] += reference(
                        record, [(p[1], p[2], p[3]) for p in (first, second)], "strict"
                    )["variants"]
                selected = [first] + ([second] if second is not None else [])
                choices, variants = strict_extensions(record, [(p[1], p[2], p[3]) for p in selected], budget_chars)
                if choices:
                    extensions[rid] = choices
                    evidence[rid]["variants"][0:0] = variants

            packed = pack_widened(records_out, wider, limit, budget_chars, stale_count, extensions=extensions)
            packed.evidence = {r["id"]: evidence[r["id"]] for r in packed["records"]}
            return packed
        finally:
            sdb.close()


def loose_ranking_fast(store, query, limit=32):
    """Passage-level loose order for Jev auto_context using the fast SQLite index."""
    memo = getattr(store, "_passage_index", None)
    if not memo or len(memo) != 3 or memo[1] != "fast_sqlite":
        return []
    stats, stale_ids, today = memo[2]
    from beyin_v3 import STOPWORDS
    from beyin_v3_passage import _query_terms

    terms, compounds = _query_terms(query, STOPWORDS)
    if not terms:
        return []
    try:
        ro = _connect_search_db(store.state_dir, read_only=True, timeout=store.busy_timeout)
        if ro is None:
            return []
        try:
            with store._connect() as mem_db:
                scored, *_ = _rank_passages_core(
                    store,
                    mem_db,
                    ro,
                    stats,
                    stale_ids,
                    terms,
                    compounds,
                    floor=0.0,
                    min_shared=1,
                    ignored=STOPWORDS,
                    today=today,
                )
            return [item[2] for item in scored[:limit]]
        finally:
            ro.close()
    except (sqlite3.Error, OSError, ValueError):
        return []


def retrieve_docs_fast(
    store,
    query,
    project=None,
    audience="internal",
    statuses=None,
    limit=5,
    budget_chars=8000,
    snapshot=False,
    strict=False,
    candidate_only=False,
    today=None,
    explicit=False,
    share="top",
    list_mode=False,
    also=None,
    near_name=False,
):
    """SQLite inverted-BM25 document retrieval matching MemoryStore._retrieve."""
    if not _enabled():
        return None
    import difflib
    from datetime import date as _date
    from beyin_v3 import (
        MIN_CONTEXT_TEXT,
        SHORT_CONTEXT_TEXT,
        STOPWORDS,
        TASK_SEARCH_FIELDS,
        TOP_CONTEXT_SHARE,
        TOP_CONTEXT_TEXT,
        _clipped_size,
        _delivered_typo_corrections,
        _dictation_aliases,
        _interleave_rankings,
        _is_closed_task,
        _json,
        _query_compounds,
        _query_roots,
        _short_root,
        _token_counts,
        _tokens,
        _WHOLE_WORDS,
        is_due_task,
        pack_context,
        pack_list_context,
        sensitive_source,
    )

    if (
        audience != "internal"
        or project is not None
        or statuses is not None
        or strict
        or snapshot
        or near_name
    ):
        return None

    if explicit:
        min_sh, dom_w = store._unscoped_settings()
        if min_sh > 1 or dom_w < 1:
            return None
        if _dictation_aliases(store.vault_root):
            return None

    with store._connect() as mem_db:
        if not _should_use_search_index(store, mem_db):
            return None
        if has_homepage_projections(mem_db):
            return None
        if not record_meta_ready(mem_db):
            if store.read_only:
                return None
            ensure_record_meta(mem_db)
        superseded, _ = resolve_supersedes_cached(mem_db, write=False)

        trust_fresh = bool(getattr(store, "_trust_fresh_sync", False))
        stale_ids = set()
        if not trust_fresh:
            meta_items = mem_db.execute(
                "SELECT id, source, source_sha256, visibility, untrusted, rejected FROM record_meta"
            ).fetchall()
            elig_items = [
                (rid, src, sha)
                for rid, src, sha, vis, untrusted, rej in meta_items
                if not sensitive_source(src) and vis in ("public", "internal") and not untrusted and not rej
            ]
            _, stale_ids = verify_records_freshness(store, mem_db, elig_items)
        stale_count = len(stale_ids)

        ok, sdb, stats = sync_doc_index(
            store, mem_db, superseded=superseded, allow_write=not store.read_only
        )
        if not ok or sdb is None:
            return None

        try:
            docs_total = stats["docs_total"]
            sum_len = stats["sum_len"]
            stale_df_adj = {}
            if stale_ids:
                stale_list = list(stale_ids)
                for i in range(0, len(stale_list), _SQL_IN_CHUNK):
                    chunk = stale_list[i : i + _SQL_IN_CHUNK]
                    ph = ",".join("?" * len(chunk))
                    for _rid, dlen, toks_z in sdb.execute(
                        f"SELECT record_id, doc_len, tokens_z FROM d_records WHERE in_default_pool=1 AND record_id IN ({ph})",
                        chunk,
                    ):
                        docs_total = max(0, docs_total - 1)
                        sum_len = max(0, sum_len - dlen)
                        if toks_z:
                            for t in zlib.decompress(toks_z).decode("ascii").split():
                                stale_df_adj[t] = stale_df_adj.get(t, 0) + 1

            # Explicit non-strict/non-snapshot queries also search screened task fields
            # (next_action, completion_criterion) without overdue boosting metadata-only hits (#1382).
            screened_tasks = {}
            task_field_deltas = {}
            task_base_info = {}
            task_len_delta = 0
            if explicit:
                screen_task_fields = False
                redact_task_fields = None
                try:
                    from beyin_v3_preferences import read as read_preferences
                    screen_task_fields = read_preferences(store.vault_root)["secret_filter"]
                    if screen_task_fields:
                        from beyin_v3_secrets import redact as redact_task_fields
                except (ImportError, OSError, ValueError):
                    # Standalone readers and invalid settings cannot safely expose these fields.
                    screen_task_fields = True
                task_rows = mem_db.execute(
                    "SELECT r.id, r.payload FROM record_meta m JOIN records r ON r.id = m.id "
                    "WHERE (m.kind = 'task' OR m.source LIKE 'tasks/%') "
                    "AND m.visibility IN ('public', 'internal') AND m.untrusted = 0 AND m.rejected = 0"
                ).fetchall()
                if task_rows:
                    t_ids = [rid for rid, _ in task_rows if rid not in stale_ids]
                    pool_tasks = {}
                    for i in range(0, len(t_ids), _SQL_IN_CHUNK):
                        chunk = t_ids[i : i + _SQL_IN_CHUNK]
                        ph = ",".join("?" * len(chunk))
                        for rid, dlen, toks_z in sdb.execute(
                            f"SELECT record_id, doc_len, tokens_z FROM d_records "
                            f"WHERE in_default_pool=1 AND record_id IN ({ph})",
                            chunk,
                        ):
                            pool_tasks[rid] = (dlen, toks_z)
                    for rid, raw in task_rows:
                        if rid not in pool_tasks:
                            continue
                        rec = json.loads(raw)
                        if screen_task_fields:
                            for key in TASK_SEARCH_FIELDS:
                                if redact_task_fields is None:
                                    rec.pop(key, None)
                                elif isinstance(rec.get(key), str):
                                    rec[key] = redact_task_fields(
                                        rec[key], store.state_dir, preserve_status=True
                                    )[0]
                            screened_tasks[rid] = rec
                        fields = " ".join(
                            rec[key] for key in TASK_SEARCH_FIELDS if isinstance(rec.get(key), str)
                        )
                        if fields.strip():
                            extra = _token_counts(fields)
                            for sw in STOPWORDS & extra.keys():
                                del extra[sw]
                            if extra:
                                dlen, toks_z = pool_tasks[rid]
                                base_set = set(zlib.decompress(toks_z).decode("ascii").split()) if toks_z else set()
                                task_field_deltas[rid] = extra
                                task_base_info[rid] = (dlen, base_set)
                                task_len_delta += sum(extra.values())

            def fetch_doc_df(tok_set):
                if not tok_set:
                    return {}
                out = {}
                lst = list(tok_set)
                for i in range(0, len(lst), 500):
                    chunk = lst[i : i + 500]
                    ph = ",".join("?" * len(chunk))
                    for tok, df in sdb.execute(f"SELECT token, df FROM d_df WHERE token IN ({ph})", chunk):
                        nd = df - stale_df_adj.get(tok, 0)
                        if nd > 0:
                            out[tok] = nd
                return out

            def rank_one(q_text, *, stable_sum):
                query_tokens = _tokens(q_text)
                terms = query_tokens - STOPWORDS
                terms, compounds = _query_compounds(q_text, terms)
                if not terms:
                    return [], terms, None

                name_scores = {}
                t_list = list(terms)
                name_cands_set = set()
                for i in range(0, len(t_list), _SQL_IN_CHUNK):
                    chunk = t_list[i : i + _SQL_IN_CHUNK]
                    ph = ",".join("?" * len(chunk))
                    for r in sdb.execute(
                        f"SELECT DISTINCT record_id FROM d_name_idx WHERE token IN ({ph})", chunk
                    ):
                        name_cands_set.add(r[0])
                name_cands = list(name_cands_set)
                if stale_ids:
                    name_cands = [rid for rid in name_cands if rid not in stale_ids]
                if name_cands:
                    for i in range(0, len(name_cands), 500):
                        chunk = name_cands[i : i + 500]
                        phc = ",".join("?" * len(chunk))
                        for rid, nj in sdb.execute(
                            f"SELECT record_id, name_tokens_json FROM d_records WHERE in_default_pool=1 AND record_id IN ({phc})",
                            chunk,
                        ):
                            best_ns = 0
                            for nset in json.loads(nj):
                                if set(nset).issubset(terms) and len(nset) > best_ns:
                                    best_ns = len(nset)
                            if best_ns:
                                name_scores[rid] = best_ns

                stem_deltas = {}
                stem_len_delta = 0
                stem_df_delta = {}
                if name_scores:
                    nids = list(name_scores.keys())
                    src_map = {}
                    base_toks_map = {}
                    for i in range(0, len(nids), _SQL_IN_CHUNK):
                        chunk = nids[i : i + _SQL_IN_CHUNK]
                        phn = ",".join("?" * len(chunk))
                        src_map.update(
                            mem_db.execute(f"SELECT id, source FROM record_meta WHERE id IN ({phn})", chunk).fetchall()
                        )
                        base_toks_map.update(
                            sdb.execute(f"SELECT record_id, tokens_z FROM d_records WHERE record_id IN ({phn})", chunk).fetchall()
                        )
                    for rid in nids:
                        src = src_map.get(rid, "")
                        source_stem = Path(src).stem.replace("-", " ").replace("_", " ")
                        extra = _token_counts(source_stem)
                        for sw in STOPWORDS & extra.keys():
                            del extra[sw]
                        if extra:
                            tz = base_toks_map.get(rid)
                            base_set = set(zlib.decompress(tz).decode("ascii").split()) if tz else set()
                            stem_deltas[rid] = extra
                            stem_len_delta += sum(extra.values())
                            for tok in extra:
                                if tok not in base_set:
                                    stem_df_delta[tok] = stem_df_delta.get(tok, 0) + 1

                task_df_delta = {}
                if task_field_deltas:
                    for rid, extra in task_field_deltas.items():
                        base_set = task_base_info[rid][1]
                        stem_extra = stem_deltas.get(rid)
                        for tok in extra:
                            if tok not in base_set and (stem_extra is None or tok not in stem_extra):
                                task_df_delta[tok] = task_df_delta.get(tok, 0) + 1

                cand_roots = {
                    _short_root(t)
                    for t in terms
                    if t not in _WHOLE_WORDS and _short_root(t) is not None
                }
                df_map = fetch_doc_df(terms | cand_roots | set(compounds.values()))
                for tok, d in stem_df_delta.items():
                    df_map[tok] = df_map.get(tok, 0) + d
                for tok, d in task_df_delta.items():
                    df_map[tok] = df_map.get(tok, 0) + d

                alternatives = _query_roots(terms, lambda tok: df_map.get(tok, 0), STOPWORDS)

                typo_fixes = {}
                fixes = set()
                missing = {t for t in terms if len(t) >= 4 and not t.isdigit()}
                present_after_fold = {
                    t
                    for t in missing
                    if df_map.get(t, 0) > 0
                    or (t in alternatives and df_map.get(alternatives[t], 0) > 0)
                    or (t in compounds and df_map.get(compounds[t], 0) > 0)
                }
                truly_missing = missing - present_after_fold
                if truly_missing:
                    min_l = min(max(1, int(len(t) * 0.6)) for t in truly_missing)
                    max_l = max(int(len(t) / 0.6) + 1 for t in truly_missing)
                    known = {
                        r[0]
                        for r in sdb.execute(
                            "SELECT token FROM d_df WHERE df > 0 AND length(token) BETWEEN ? AND ?",
                            (min_l, max_l),
                        )
                    }
                    known.update(stem_df_delta.keys())
                    known.update(task_df_delta.keys())
                    for t in truly_missing:
                        letters = Counter(t)
                        typo_fixes[t] = {
                            w
                            for w in difflib.get_close_matches(t, known, n=3, cutoff=0.75)
                            if sum(((letters - Counter(w)) + (Counter(w) - letters)).values()) <= 1
                        }
                        fixes.update(typo_fixes[t])
                    fixes -= terms
                    if fixes:
                        terms = terms | fixes

                search_toks = sorted(terms | set(alternatives.values()) | set(compounds.values()))
                by_doc_id = {}
                for i in range(0, len(search_toks), 500):
                    chunk = search_toks[i : i + 500]
                    phc = ",".join("?" * len(chunk))
                    for tok, doc_id, tf in sdb.execute(
                        f"SELECT token, doc_id, tf FROM d_tf WHERE token IN ({phc})", chunk
                    ):
                        d = by_doc_id.get(doc_id)
                        if d is None:
                            by_doc_id[doc_id] = {tok: tf}
                        else:
                            d[tok] = tf

                cand_docs = {}
                if by_doc_id:
                    dlist = list(by_doc_id.keys())
                    for i in range(0, len(dlist), 500):
                        chunk = dlist[i : i + 500]
                        phc = ",".join("?" * len(chunk))
                        for doc_id, rid, dlen in sdb.execute(
                            f"SELECT rowid, record_id, doc_len FROM d_records "
                            f"WHERE in_default_pool=1 AND rowid IN ({phc})",
                            chunk,
                        ):
                            if rid not in stale_ids:
                                cand_docs[rid] = (dlen, by_doc_id[doc_id])

                missing_name = [rid for rid in name_scores if rid not in cand_docs]
                if missing_name:
                    for i in range(0, len(missing_name), _SQL_IN_CHUNK):
                        chunk = missing_name[i : i + _SQL_IN_CHUNK]
                        phm = ",".join("?" * len(chunk))
                        for rid, dlen in sdb.execute(
                            f"SELECT record_id, doc_len FROM d_records WHERE in_default_pool=1 AND record_id IN ({phm})",
                            chunk,
                        ):
                            if rid not in stale_ids:
                                cand_docs[rid] = (dlen, {})

                if task_field_deltas:
                    search_toks_set = set(search_toks)
                    for rid, extra in task_field_deltas.items():
                        if rid not in cand_docs and (extra.keys() & search_toks_set):
                            cand_docs[rid] = (task_base_info[rid][0], {})

                if not cand_docs:
                    return [], terms, None

                term_counts = {}
                lengths = {}
                field_only = set()
                for rid, (dlen, cdict) in cand_docs.items():
                    if rid in stem_deltas:
                        for k, v in stem_deltas[rid].items():
                            cdict[k] = cdict.get(k, 0) + v
                        dlen += sum(stem_deltas[rid].values())
                    if rid in task_field_deltas:
                        baseline = dict(cdict)
                        for term, root in alternatives.items():
                            if root in baseline:
                                baseline[term] = baseline.get(term, 0) + baseline.pop(root)
                        for term, joined in compounds.items():
                            if term not in baseline and joined in baseline:
                                baseline[term] = baseline.pop(joined)
                        if rid not in name_scores and not (terms & baseline.keys()):
                            field_only.add(rid)
                        extra = task_field_deltas[rid]
                        for k, v in extra.items():
                            cdict[k] = cdict.get(k, 0) + v
                        dlen += sum(extra.values())
                    for term, root in alternatives.items():
                        if root in cdict:
                            cdict[term] = cdict.get(term, 0) + cdict.pop(root)
                    for term, joined in compounds.items():
                        if term not in cdict and joined in cdict:
                            cdict[term] = cdict.pop(joined)
                    term_counts[rid] = cdict
                    lengths[rid] = dlen

                matched_ids = [
                    rid
                    for rid, cdict in term_counts.items()
                    if (terms & cdict.keys()) or rid in name_scores
                ]
                if not matched_ids:
                    return [], terms, None

                total = docs_total
                average = (sum_len + stem_len_delta + task_len_delta) / total if total else 0
                ordered_terms = sorted(terms) if stable_sum else list(terms)
                frequency = {t: sum(1 for cdict in term_counts.values() if t in cdict) for t in ordered_terms}

                meta_map = {}
                for i in range(0, len(matched_ids), 500):
                    chunk = matched_ids[i : i + 500]
                    phm = ",".join("?" * len(chunk))
                    for row in mem_db.execute(
                        f"SELECT id, source, kind, status_word, updated_at, due_at FROM record_meta WHERE id IN ({phm})",
                        chunk,
                    ):
                        meta_map[row[0]] = row

                today_iso = str(today)[:10] if today else _date.today().isoformat()
                k1, b = store.BM25_K1, store.BM25_B
                weighted = []
                for rid in matched_ids:
                    mrow = meta_map.get(rid)
                    if mrow is None:
                        continue
                    _, src, kind, status_word, updated_at, due_at = mrow
                    cdict = term_counts[rid]
                    norm = k1 * (1 - b + b * (lengths[rid] / average if average else 0))
                    weight = 0.0
                    for t in ordered_terms:
                        tf = cdict.get(t)
                        if tf:
                            f = frequency[t]
                            weight += math.log((total - f + 0.5) / (f + 0.5) + 1) * tf * (k1 + 1) / (tf + norm)
                    ns = name_scores.get(rid)
                    if ns:
                        weight += store.NAME_MATCH_WEIGHT * ns
                    if kind == "task" or src.startswith("tasks/"):
                        mini = {"kind": kind, "source": src, "status": status_word, "due_at": due_at}
                        if rid not in field_only and is_due_task(mini, today_iso):
                            weight += store.DUE_BONUS
                        elif _is_closed_task(mini):
                            weight -= store.CLOSED_TASK_PENALTY
                    weighted.append((weight, updated_at, rid))

                weighted.sort(key=lambda item: (item[1], item[2]), reverse=True)
                weighted.sort(key=lambda item: -item[0])

                vocabs = {rid: set(term_counts[rid]) for _, _, rid in weighted} if (explicit and fixes) else None
                evidence = (typo_fixes, fixes, vocabs, {}) if (explicit and fixes) else None
                return [(w, rid) for w, _, rid in weighted], terms, evidence

            multi = also is not None and also != query
            if multi and today is None:
                today = _date.today()
            primary_query = query
            ranked_ids, terms, primary_typos = rank_one(query, stable_sum=multi)
            if multi:
                alt_ids, other_terms, alt_typos = rank_one(also, stable_sum=True)
                p_wrap = [(w, {"id": rid}) for w, rid in ranked_ids]
                a_wrap = [(w, {"id": rid}) for w, rid in alt_ids]
                merged, query, terms = _interleave_rankings((p_wrap, query, terms), (a_wrap, also, other_terms))
                ranked_ids = [(w, r["id"]) for w, r in merged]
            else:
                alt_typos = None

            total_ranked = len(ranked_ids)
            if candidate_only:
                top_ids = [rid for _, rid in ranked_ids[:limit]]
                if not top_ids:
                    return []
                raw_map = {}
                for i in range(0, len(top_ids), _SQL_IN_CHUNK):
                    chunk = top_ids[i : i + _SQL_IN_CHUNK]
                    ph = ",".join("?" * len(chunk))
                    raw_map.update(mem_db.execute(f"SELECT id, payload FROM records WHERE id IN ({ph})", chunk).fetchall())
                out = []
                for rid in top_ids:
                    if rid in raw_map:
                        rec = screened_tasks[rid] if rid in screened_tasks else json.loads(raw_map[rid])
                        if not verify_delivered_record(store, rec, audience="internal", rejected_only=False):
                            if trust_fresh:
                                store._trust_fresh_sync = False
                                return retrieve_docs_fast(
                                    store, primary_query, project=project, audience=audience, statuses=statuses,
                                    limit=limit, budget_chars=budget_chars, snapshot=snapshot, strict=strict,
                                    candidate_only=candidate_only, today=today, explicit=explicit, share=share,
                                    list_mode=list_mode, also=also, near_name=near_name,
                                )
                            return None
                        out.append(rec)
                return out

            # Exact streaming hydration:
            # - list_mode only ever inspects ranked_ids[:limit].
            # - pack_context admits records in rank order up to `limit` using exact floor/reserved/protected
            #   accounting. We track the exact admission state incrementally per slice so we stop as soon as
            #   `limit` slots fill or remaining room falls below _MIN_DELIVERABLE_RECORD_FLOOR (160 chars,
            #   smaller than any deliverable record+citation with 64-hex source_sha256) without quadratic re-packing.
            if list_mode:
                top_pairs = ranked_ids[:limit] if limit > 0 else []
                top_ids = [rid for _, rid in top_pairs]
                raw_map = {}
                for i in range(0, len(top_ids), _SQL_IN_CHUNK):
                    chunk = top_ids[i : i + _SQL_IN_CHUNK]
                    ph = ",".join("?" * len(chunk))
                    raw_map.update(mem_db.execute(f"SELECT id, payload FROM records WHERE id IN ({ph})", chunk).fetchall())
                hydrated = []
                scores = []
                for w, rid in top_pairs:
                    raw = raw_map.get(rid)
                    if raw is not None:
                        hydrated.append(screened_tasks[rid] if rid in screened_tasks else json.loads(raw))
                        scores.append(w)
                scored_recs = [dict(rec, score=round(float(w), 3)) for w, rec in zip(scores, hydrated)]
                result = pack_list_context(
                    scored_recs, limit=limit, budget_chars=budget_chars, stale_count=stale_count,
                    query=query, project=project, terms=terms,
                )
            else:
                _MIN_DELIVERABLE_RECORD_FLOOR = 160
                hydrated = []
                scores = []
                top_admitted_n = 0
                top_reserved = 0
                top_protected = 0
                bal_admitted_n = 0
                bal_reserved = 0
                cursor = 0
                batch_size = max(limit * 4, 32) if limit > 0 else 0
                while cursor < total_ranked and batch_size > 0:
                    slice_pairs = ranked_ids[cursor : cursor + batch_size]
                    cursor += len(slice_pairs)
                    slice_ids = [rid for _, rid in slice_pairs]
                    raw_map = {}
                    for i in range(0, len(slice_ids), _SQL_IN_CHUNK):
                        chunk = slice_ids[i : i + _SQL_IN_CHUNK]
                        ph = ",".join("?" * len(chunk))
                        raw_map.update(mem_db.execute(f"SELECT id, payload FROM records WHERE id IN ({ph})", chunk).fetchall())
                    for w, rid in slice_pairs:
                        raw = raw_map.get(rid)
                        if raw is None:
                            continue
                        rec = screened_tasks[rid] if rid in screened_tasks else json.loads(raw)
                        citation = {"id": rec["id"], "source": rec["source"]}
                        full = len(_json(rec)) + len(_json(citation))
                        floor = _clipped_size(rec, citation, MIN_CONTEXT_TEXT)
                        admitted_here = False
                        if top_admitted_n < limit:
                            claim = full if len(rec["text"]) <= SHORT_CONTEXT_TEXT else floor
                            if top_reserved + claim > budget_chars - top_protected:
                                claim = floor
                            if top_reserved + claim <= budget_chars - top_protected:
                                top_admitted_n += 1
                                top_reserved += claim
                                if top_admitted_n == 1:
                                    keep = max(
                                        _clipped_size(rec, citation, TOP_CONTEXT_TEXT),
                                        int(budget_chars * TOP_CONTEXT_SHARE),
                                    )
                                    top_protected = max(0, min(full, keep, budget_chars) - claim)
                                admitted_here = True
                        if share == "balanced" and bal_admitted_n < limit:
                            if bal_reserved + floor <= budget_chars:
                                bal_admitted_n += 1
                                bal_reserved += floor
                                admitted_here = True
                        if admitted_here:
                            hydrated.append(rec)
                            scores.append(w)
                        top_done = (
                            top_admitted_n >= limit
                            or (budget_chars - top_reserved - top_protected) < _MIN_DELIVERABLE_RECORD_FLOOR
                        )
                        bal_done = (
                            share != "balanced"
                            or bal_admitted_n >= limit
                            or (budget_chars - bal_reserved) < _MIN_DELIVERABLE_RECORD_FLOOR
                        )
                        if top_done and bal_done:
                            break
                    top_done = (
                        top_admitted_n >= limit
                        or (budget_chars - top_reserved - top_protected) < _MIN_DELIVERABLE_RECORD_FLOOR
                    )
                    bal_done = (
                        share != "balanced"
                        or bal_admitted_n >= limit
                        or (budget_chars - bal_reserved) < _MIN_DELIVERABLE_RECORD_FLOOR
                    )
                    if top_done and bal_done:
                        break
                    batch_size = min(256, batch_size * 2)

                result = pack_context(
                    hydrated, limit, budget_chars, stale_count,
                    query=query, project=project, share=share, scores=scores,
                )

            # Verify EVERY delivered record for SHA-256 freshness + privacy/trust gates
            hydrated_by_id = {r["id"]: r for r in hydrated}
            for deliv in result["records"]:
                full_rec = hydrated_by_id.get(deliv["id"])
                if full_rec is None or not verify_delivered_record(store, full_rec, audience="internal", rejected_only=False):
                    if trust_fresh:
                        store._trust_fresh_sync = False
                        return retrieve_docs_fast(
                            store, primary_query, project=project, audience=audience, statuses=statuses,
                            limit=limit, budget_chars=budget_chars, snapshot=snapshot, strict=strict,
                            candidate_only=candidate_only, today=today, explicit=explicit, share=share,
                            list_mode=list_mode, also=also, near_name=near_name,
                        )
                    return None

            extra_omitted = total_ranked - len(hydrated)
            if extra_omitted > 0:
                result["omitted_count"] += extra_omitted
                result["truncated"] = True

            diagnostics = [(primary_query, primary_typos, "corrected_terms")]
            if multi:
                diagnostics.append((also, alt_typos, "also_corrected_terms"))
            for wording, ev, key in diagnostics:
                if ev:
                    delivered = [r for r in result["records"] if not multi or query[r["id"]] == wording]
                    corrections = _delivered_typo_corrections(wording, delivered, *ev[:3])
                    if corrections:
                        result[key] = corrections
            return result
        finally:
            sdb.close()
