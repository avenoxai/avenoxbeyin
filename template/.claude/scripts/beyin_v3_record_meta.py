"""Additive SQLite metadata table, generation triggers, and scandir freshness for Beyin V3.

Pure Python standard library (sqlite3 + os.scandir). Keeps all existing memory.sqlite3
tables unchanged for rollback safety; adds only rollback-safe `record_meta` summary rows
and random-token `records_gen` triggers (never calling executescript inside transactions).
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

RECORD_META_SCHEMA = "record-meta/1"
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
_REPARSE_NAME_SURROGATE_BIT = 0x20000000
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_IO_REPARSE_TAG_SYMLINK = 0xA000000C


def is_name_surrogate_stat(st):
    """True if stat_result from lstat/scandir(follow_symlinks=False) is a symlink or Windows junction.

    Non-surrogate cloud placeholders (e.g. OneDrive Files-On-Demand / Dropbox) are NOT
    treated as symlinks here so directories under cloud-synced vaults are never dropped.
    """
    if stat.S_ISLNK(st.st_mode):
        return True
    tag = getattr(st, "st_reparse_tag", 0)
    if tag:
        return bool(
            (tag & _REPARSE_NAME_SURROGATE_BIT)
            or tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT)
        )
    return False


def has_any_reparse_attr(st):
    """True when a file entry has any symlink or reparse attribute requiring full _scan_path proof."""
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(st, "st_reparse_tag", 0):
        return True
    return bool(_REPARSE_ATTR and (getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR))


# Whether a settled (size, mtime_ns, ctime_ns, file id) signature can stand in for the bytes
# when a reader decides what may be delivered. On POSIX st_ctime is the inode change time:
# every write and every utime() moves it and user code cannot set it back. On Windows
# st_ctime is the creation time, so a file rewritten in place with the same size and its
# mtime set back keeps the whole signature, and only SHA-256 notices. There
# verify_records_freshness() reads and hashes every source, as _eligible always did.
SIGNATURE_PROVES_CONTENT = os.name != "nt"


def stat_signature(st, path=None):
    """(size, mtime_ns, ctime_ns, ino_str) matching SyncEngine._SignatureCache.

    On Windows, DirEntry.stat() reports st_ino=0; when path is provided we re-stat
    the full metadata via os.stat(path, follow_symlinks=False) so size, timestamps,
    and file id all come from the file rather than a possibly lagged directory entry.
    """
    if st.st_ino == 0 and os.name == "nt" and path is not None:
        st = os.stat(path, follow_symlinks=False)
    return (st.st_size, st.st_mtime_ns, st.st_ctime_ns, str(st.st_ino))


_TRIGGER_DDL = (
    (
        "beyin_records_ai",
        "CREATE TRIGGER IF NOT EXISTS beyin_records_ai AFTER INSERT ON records BEGIN "
        "INSERT OR REPLACE INTO metadata VALUES ('records_gen', lower(hex(randomblob(8)))); "
        "END",
    ),
    (
        "beyin_records_au",
        "CREATE TRIGGER IF NOT EXISTS beyin_records_au AFTER UPDATE ON records BEGIN "
        "INSERT OR REPLACE INTO metadata VALUES ('records_gen', lower(hex(randomblob(8)))); "
        "END",
    ),
    (
        "beyin_records_ad",
        "CREATE TRIGGER IF NOT EXISTS beyin_records_ad AFTER DELETE ON records BEGIN "
        "INSERT OR REPLACE INTO metadata VALUES ('records_gen', lower(hex(randomblob(8)))); "
        "END",
    ),
)


def ensure_records_triggers(db):
    """Install rollback-safe random-token generation triggers on `records` without executescript().

    Safe to call before BEGIN IMMEDIATE or inside an active transaction: uses individual
    db.execute() statements so Python's sqlite3 module never implicitly commits an open lock.
    """
    existing = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name IN "
            "('beyin_records_ai', 'beyin_records_au', 'beyin_records_ad')"
        ).fetchall()
    }
    created = False
    for name, sql in _TRIGGER_DDL:
        if name not in existing:
            db.execute(sql)
            created = True
    if created or db.execute("SELECT 1 FROM metadata WHERE key='records_gen'").fetchone() is None:
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('records_gen', lower(hex(randomblob(8))))")
    return created


def get_records_gen(db):
    row = db.execute("SELECT value FROM metadata WHERE key='records_gen'").fetchone()
    return row[0] if row else "0"


def get_index_gen(db):
    """Return '<index_id>:<records_gen>' binding derived caches to this specific database instance."""
    rows = dict(
        db.execute("SELECT key, value FROM metadata WHERE key IN ('index_id', 'records_gen')").fetchall()
    )
    return f"{rows.get('index_id', '')}:{rows.get('records_gen', '0')}"


def _ref_key_folded(source):
    from beyin_v3_index import dir_key

    return "/".join(dir_key(part) for part in str(source).replace("\\", "/").split("/"))


def _meta_row_from_record(record, payload=None):
    from beyin_v3 import (
        _json,
        _rejected_inference,
        _status_word,
        _untrusted,
        effective_visibility,
    )

    text = record.get("text", "")
    is_proj = (
        1
        if (
            record.get("workspace_homepage") is True
            or "<!-- beyin-field:" in text
            or "<!-- beyin-homepage-create:" in text
        )
        else 0
    )
    sup = record.get("supersedes", [])
    if isinstance(sup, str):
        sup = [sup]
    elif not isinstance(sup, list):
        sup = []
    aliases = record.get("aliases", [])
    if not isinstance(aliases, list):
        aliases = []
    readers = record.get("workspace_readers")
    readers_json = _json(readers) if isinstance(readers, list) else None
    project = record.get("project")
    if not isinstance(project, str):
        project = None
    due_at = record.get("due_at")
    due_at = str(due_at) if due_at is not None else None
    source = str(record.get("source", ""))
    raw_payload = payload if payload is not None else _json(record)
    payload_sha = hashlib.sha256(raw_payload.encode("utf-8")).hexdigest()
    return (
        record["id"],
        source,
        _ref_key_folded(source),
        str(record.get("source_sha256", "")),
        payload_sha,
        int(record.get("revision", 1)) if isinstance(record.get("revision"), int) else 1,
        str(record.get("title", "")),
        str(effective_visibility(record) or ""),
        1 if _untrusted(record) else 0,
        1 if _rejected_inference(record) else 0,
        _status_word(record),
        str(record.get("kind", "note")),
        project,
        str(record.get("updated_at", "")),
        due_at,
        is_proj,
        _json(sup),
        _json(aliases),
        readers_json,
    )


_RECORD_META_STATEMENTS = (
    """CREATE TABLE IF NOT EXISTS record_meta(
        id TEXT PRIMARY KEY,
        source TEXT NOT NULL,
        source_folded TEXT NOT NULL,
        source_sha256 TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        revision INTEGER NOT NULL,
        title TEXT NOT NULL,
        visibility TEXT NOT NULL,
        untrusted INTEGER NOT NULL,
        rejected INTEGER NOT NULL,
        status_word TEXT NOT NULL,
        kind TEXT NOT NULL,
        project TEXT,
        updated_at TEXT NOT NULL,
        due_at TEXT,
        is_projection INTEGER NOT NULL,
        supersedes_json TEXT NOT NULL,
        aliases_json TEXT NOT NULL,
        workspace_readers_json TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS record_meta_source ON record_meta(source)",
    "CREATE INDEX IF NOT EXISTS record_meta_source_folded ON record_meta(source_folded)",
    "CREATE INDEX IF NOT EXISTS record_meta_proj ON record_meta(is_projection) WHERE is_projection = 1",
)

_RECORD_META_COLS = (
    "id, source, source_folded, source_sha256, payload_sha256, revision, title, visibility, untrusted, rejected, "
    "status_word, kind, project, updated_at, due_at, is_projection, "
    "supersedes_json, aliases_json, workspace_readers_json"
)


def _record_meta_epoch():
    """Identify the code that computes record_meta columns and supersedes resolution."""
    base = Path(__file__).resolve().parent
    parts = [RECORD_META_SCHEMA]
    for fname in ("beyin_v3.py", "beyin_v3_index.py", "beyin_v3_record_meta.py"):
        st = os.stat(base / fname)
        parts.append(f"{st.st_size}:{st.st_mtime_ns}:{st.st_ino}")
    return "|".join(parts)


def record_meta_ready(db):
    """True when record_meta exists and matches the current code epoch and (index_id, records_gen)."""
    try:
        expected_schema = _record_meta_epoch()
    except OSError:
        return False
    try:
        rows = dict(
            db.execute(
                "SELECT key, value FROM metadata WHERE key IN "
                "('index_id', 'records_gen', 'record_meta_gen', 'record_meta_schema')"
            ).fetchall()
        )
    except sqlite3.OperationalError:
        return False
    if rows.get("record_meta_schema") != expected_schema:
        return False
    expected = f"{rows.get('index_id', '')}:{rows.get('records_gen', '0')}"
    if rows.get("record_meta_gen") != expected:
        return False
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='record_meta'").fetchone()
        is not None
    )


def _rebuild_record_meta(db):
    db.execute("DROP TABLE IF EXISTS record_meta")
    for stmt in _RECORD_META_STATEMENTS:
        db.execute(stmt)
    batch = []
    for (payload,) in db.execute("SELECT payload FROM records ORDER BY id"):
        try:
            record = json.loads(payload)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("id"), str):
            batch.append(_meta_row_from_record(record, payload=payload))
        if len(batch) >= 500:
            db.executemany(
                f"INSERT OR REPLACE INTO record_meta({_RECORD_META_COLS}) VALUES ({','.join('?' * 19)})",
                batch,
            )
            batch.clear()
    if batch:
        db.executemany(
            f"INSERT OR REPLACE INTO record_meta({_RECORD_META_COLS}) VALUES ({','.join('?' * 19)})",
            batch,
        )
    igen = get_index_gen(db)
    try:
        schema = _record_meta_epoch()
    except OSError:
        schema = None
    if schema is not None:
        db.execute("INSERT OR REPLACE INTO metadata VALUES ('record_meta_schema', ?)", (schema,))
    else:
        db.execute("DELETE FROM metadata WHERE key='record_meta_schema'")
    db.execute("INSERT OR REPLACE INTO metadata VALUES ('record_meta_gen', ?)", (igen,))


def ensure_record_meta(db):
    """Ensure record_meta is created and synchronized with records (no executescript).

    Python's sqlite3 runs DROP/CREATE TABLE in autocommit mode when no transaction is open,
    so a rebuild outside a transaction would publish an empty table while the generation
    row from an earlier rebuild still marks it ready, and _hidden_ref_sources() would then
    stop withholding private paths. Without a caller transaction the rebuild therefore runs
    in its own BEGIN IMMEDIATE transaction and re-checks readiness once it holds the write
    lock: a concurrent builder that finished first is kept, not dropped and rebuilt.
    Inside a caller's write transaction (SyncEngine._sync) the caller owns commit/rollback.
    """
    if record_meta_ready(db):
        return False
    if db.in_transaction:
        _rebuild_record_meta(db)
        return True
    db.execute("BEGIN IMMEDIATE")
    try:
        if record_meta_ready(db):
            db.rollback()
            return False
        _rebuild_record_meta(db)
    except BaseException:
        db.rollback()
        raise
    db.commit()
    return True


def update_record_meta_incremental(db, deleted_ids, upserted_records, *, assume_ready=False):
    """Apply incremental record_meta changes inside SyncEngine._sync's transaction."""
    if not assume_ready and not record_meta_ready(db):
        ensure_record_meta(db)
        return
    if deleted_ids:
        db.executemany("DELETE FROM record_meta WHERE id=?", [(rid,) for rid in deleted_ids])
    if upserted_records:
        rows = [_meta_row_from_record(rec) for rec in upserted_records]
        db.executemany(
            f"INSERT OR REPLACE INTO record_meta({_RECORD_META_COLS}) VALUES ({','.join('?' * 19)})",
            rows,
        )
    igen = get_index_gen(db)
    db.execute("INSERT OR REPLACE INTO metadata VALUES ('record_meta_gen', ?)", (igen,))


def resolve_supersedes_cached(db, *, write=False):
    """Return (retired_set, dead_list) using cached metadata when code epoch and index_gen match.

    Read paths pass write=False so readers never acquire a write lock on memory.sqlite3.
    """
    from beyin_v3 import resolve_supersedes

    try:
        expected_schema = _record_meta_epoch()
    except OSError:
        expected_schema = None
    igen = get_index_gen(db)
    meta = dict(
        db.execute(
            "SELECT key, value FROM metadata WHERE key IN "
            "('supersedes_cache_gen', 'supersedes_cache_schema', 'supersedes_cache_json')"
        ).fetchall()
    )
    if (
        expected_schema is not None
        and meta.get("supersedes_cache_schema") == expected_schema
        and meta.get("supersedes_cache_gen") == igen
        and meta.get("supersedes_cache_json")
    ):
        try:
            cached = json.loads(meta["supersedes_cache_json"])
            return set(cached["retired"]), cached["dead"]
        except (ValueError, KeyError, TypeError):
            pass

    if record_meta_ready(db):
        proxies = []
        for rid, source, untrusted, rejected, sup_json in db.execute(
            "SELECT id, source, untrusted, rejected, supersedes_json FROM record_meta ORDER BY id"
        ):
            if untrusted or rejected:
                continue
            sup = json.loads(sup_json) if sup_json != "[]" else []
            proxies.append({"id": rid, "source": source, "supersedes": sup})
        retired, dead = resolve_supersedes(proxies)
    else:
        records = [json.loads(row[0]) for row in db.execute("SELECT payload FROM records ORDER BY id")]
        retired, dead = resolve_supersedes(records)

    if write:
        try:
            if expected_schema is None:
                db.execute(
                    "DELETE FROM metadata WHERE key IN "
                    "('supersedes_cache_gen', 'supersedes_cache_schema', 'supersedes_cache_json')"
                )
            else:
                payload = json.dumps({"retired": sorted(retired), "dead": dead}, ensure_ascii=False, separators=(",", ":"))
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('supersedes_cache_gen', ?)", (igen,))
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('supersedes_cache_schema', ?)", (expected_schema,))
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('supersedes_cache_json', ?)", (payload,))
        except sqlite3.Error:
            pass
    return retired, dead


def has_homepage_projections(db):
    """Fast O(1) check whether any indexed record is a workspace homepage projection."""
    if record_meta_ready(db):
        return db.execute("SELECT 1 FROM record_meta WHERE is_projection = 1 LIMIT 1").fetchone() is not None
    return (
        db.execute(
            "SELECT 1 FROM records WHERE instr(payload, '\"workspace_homepage\"') > 0 "
            "OR instr(payload, 'beyin-field:') > 0 OR instr(payload, 'beyin-homepage-create:') > 0 LIMIT 1"
        ).fetchone()
        is not None
    )


def scan_vault_stats(vault_root, needed_dirs=None):
    """Targeted os.scandir walk returning ({rel_posix: (stat_result, full_path)}, redirected_set).

    Skips name-surrogate symlinks/junctions; any file with reparse attributes or non-regular
    mode is placed in redirected_set so callers fall back to exact store._source + SHA-256.
    """
    root_str = str(vault_root)
    result = {}
    redirected_files = set()
    try:
        root_st = os.lstat(root_str)
        if has_any_reparse_attr(root_st):
            return None, None
    except OSError:
        return None, None

    if needed_dirs is not None:
        checked_dirs = {"": True}

        def dir_safe(rel_dir):
            if rel_dir in checked_dirs:
                return checked_dirs[rel_dir]
            parent = rel_dir.rsplit("/", 1)[0] if "/" in rel_dir else ""
            if not dir_safe(parent):
                checked_dirs[rel_dir] = False
                return False
            full = os.path.join(root_str, rel_dir.replace("/", os.sep))
            try:
                st = os.lstat(full)
                safe = (
                    stat.S_ISDIR(st.st_mode)
                    and not has_any_reparse_attr(st)
                    and not os.path.lexists(os.path.join(full, ".git"))
                )
            except OSError:
                safe = False
            checked_dirs[rel_dir] = safe
            return safe

        for rel_dir in needed_dirs:
            if not dir_safe(rel_dir):
                continue
            full = root_str if not rel_dir else os.path.join(root_str, rel_dir.replace("/", os.sep))
            prefix = (rel_dir + "/") if rel_dir else ""
            try:
                with os.scandir(full) as it:
                    for entry in it:
                        name = entry.name
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            continue
                        rel = prefix + name
                        if has_any_reparse_attr(st) or not stat.S_ISREG(st.st_mode):
                            redirected_files.add(rel)
                        else:
                            result[rel] = (st, entry.path)
            except OSError:
                continue
        return result, redirected_files

    stack = [(root_str, "")]
    while stack:
        cur_dir, prefix = stack.pop()
        try:
            with os.scandir(cur_dir) as it:
                entries = list(it)
        except OSError:
            continue
        if cur_dir != root_str and any(e.name == ".git" for e in entries):
            continue
        for entry in entries:
            name = entry.name
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                if not is_name_surrogate_stat(st):
                    stack.append((entry.path, prefix + name + "/"))
                continue
            if has_any_reparse_attr(st) or not stat.S_ISREG(st.st_mode):
                redirected_files.add(prefix + name)
            else:
                result[prefix + name] = (st, entry.path)
    return result, redirected_files


def _signature_epoch_no_import():
    """Compute SyncEngine's source_signature_epoch without importing beyin_v3_sync."""
    base = Path(__file__).resolve().parent
    parts = ["source-signatures/4"]
    for fname in ("beyin_v3_sync.py", "beyin_v3.py"):
        st = os.stat(base / fname)
        parts.append(f"{st.st_size}:{st.st_mtime_ns}:{st.st_ino}")
    return "|".join(parts)


def verify_records_freshness(store, db, items):
    """Return (fresh_items, stale_ids) for items=[(id, source, source_sha256, ...)].

    Uses settled source_signatures + targeted os.scandir when index_gen matches
    sync_records_gen and source_signature_epoch matches, and only where
    SIGNATURE_PROVES_CONTENT (not on Windows). Falls back to exact
    store._source + read_bytes + sha256 for any unsettled, changed, missing, or
    redirected source.
    """
    if not items:
        return [], set()

    sig_rows = None
    meta_shas = None
    try:
        epoch = _signature_epoch_no_import() if SIGNATURE_PROVES_CONTENT else None
        if epoch is not None and record_meta_ready(db):
            meta = dict(
                db.execute(
                    "SELECT key, value FROM metadata WHERE key IN "
                    "('source_signature_epoch', 'index_id', 'records_gen', 'sync_records_gen')"
                ).fetchall()
            )
            cur_igen = f"{meta.get('index_id', '')}:{meta.get('records_gen', '0')}"
            if (
                meta.get("source_signature_epoch") == epoch
                and meta.get("sync_records_gen") == cur_igen
            ):
                cand_sigs = {
                    row[0]: row[1:]
                    for row in db.execute(
                        "SELECT source, id, size, mtime_ns, ctime_ns, ino, payload_sha256 FROM source_signatures"
                    )
                }
                cand_shas = dict(db.execute("SELECT id, source_sha256 FROM record_meta").fetchall())
                # Verify generation did not move between reading signatures and record_meta.
                if get_index_gen(db) == cur_igen:
                    sig_rows = cand_sigs
                    meta_shas = cand_shas
    except (sqlite3.Error, OSError, AttributeError):
        sig_rows = None
        meta_shas = None

    scanned = None
    redirected = None
    if sig_rows is not None and meta_shas is not None:
        needed_dirs = {
            (item[1].rsplit("/", 1)[0] if "/" in item[1] else "")
            for item in items
            if isinstance(item[1], str)
        }
        scanned, redirected = scan_vault_stats(store.vault_root, needed_dirs=needed_dirs)

    fresh = []
    stale_ids = set()
    vault_root = store.vault_root
    for item in items:
        rid, source, expected_sha = item[0], item[1], item[2]
        if scanned is not None and source not in redirected:
            entry = scanned.get(source)
            sig = sig_rows.get(source)
            if (
                entry is not None
                and sig is not None
                and sig[0] == rid
                and sig[5]  # non-empty payload_sha256 => settled past RACY_WINDOW_NS
                and meta_shas.get(rid) == expected_sha
            ):
                st, full_path = entry
                try:
                    if sig[1:5] == stat_signature(st, full_path):
                        fresh.append(item)
                        continue
                except OSError:
                    pass
        try:
            store._source(source)
            actual = hashlib.sha256((vault_root / source).read_bytes()).hexdigest()
            if actual != expected_sha:
                stale_ids.add(rid)
                continue
        except (ValueError, OSError):
            stale_ids.add(rid)
            continue
        fresh.append(item)
    return fresh, stale_ids
