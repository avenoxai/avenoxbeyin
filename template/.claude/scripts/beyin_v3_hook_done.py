"""Compact old hook acknowledgements without losing deduplication or doctor history (#304).

Fresh acknowledgements remain JSON files for the existing fast path. Once a file is
old enough, its event ID and lifecycle metadata are committed to the runtime SQLite
database BEFORE the file is removed. The ledger is append-only: forgetting event IDs
would make a delayed duplicate eligible again.
"""
from contextlib import contextmanager, closing
import json
import math
from pathlib import Path
import re
import sqlite3
import stat
import time
try:
    from beyin_v3_files import sqlite_uri
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode

RETENTION_SECONDS = 7 * 86400
CHECK_INTERVAL_SECONDS = 86400
BATCH_SIZE = 256
MAX_EVENT_BYTES = 65536
_KEY_RE = re.compile(r"[a-f0-9]{64}\.json\Z")
# WITHOUT ROWID: the digest is most of a row and is stored once, not again in an index. An older table stays.
_CREATE = ("CREATE TABLE IF NOT EXISTS hook_done_ledger ("
           "key TEXT PRIMARY KEY, harness TEXT NOT NULL, event TEXT NOT NULL) WITHOUT ROWID")


def _is_redirected(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0))


def recover_index(state):
    """Let SQLite undo a write that a power cut or a kill stopped halfway.

    The next reader has to roll the leftover journal back, and a read-only connection cannot:
    every hook and doctor then failed until a command happened to write. One read on a writable
    connection does it. A live writer's journal is neither touched nor waited for, and a state
    folder that refuses writes stays as it was."""
    database = Path(state) / "memory.sqlite3"
    if _is_redirected(database) or not database.is_file():
        return
    try:
        with closing(sqlite3.connect(sqlite_uri(database.resolve(), 'rw'), uri=True, timeout=0)) as db:
            db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        pass  # the read that follows reports what is wrong


@contextmanager
def _reader(state):
    """Read only an existing bound runtime DB; never create one from a hook/doctor."""
    database = Path(state) / "memory.sqlite3"
    if _is_redirected(database):
        raise ValueError("hook ledger database must not be a symlink")
    if not database.is_file():
        yield None
        return
    with closing(sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=1)) as db:
        try:
            yield db
        except sqlite3.OperationalError as exc:
            if "no such table: hook_done_ledger" not in str(exc):
                raise  # older installations have only hook-done/ files


def acknowledged(state, key):
    """True when an old event's durable ledger entry replaces its deleted JSON."""
    with _reader(state) as db:
        if db is not None:
            return db.execute("SELECT 1 FROM hook_done_ledger WHERE key=?", (key,)).fetchone() is not None
    return False


def _markers(done, now=None):
    """(path, content) of the readable marker files; with `now` only the regular ones old enough to archive.
    A corrupt, outside or concurrently removed file is no acknowledgement, and it is never deleted."""
    for path in done.glob("*.json"):
        if now is not None and not _KEY_RE.fullmatch(path.name):
            continue
        try:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) or info.st_size > MAX_EVENT_BYTES:
                continue
            if now is not None and (not stat.S_ISREG(info.st_mode) or now - info.st_mtime < RETENTION_SECONDS):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            yield path, data


def prune(store, now=None):
    """Archive at most one batch of expired, valid JSON markers.

    Serialize migrations on the existing memory DB writer lock. SQLite commits
    before any unlink, so a crash preserves either the old file or the ledger
    entry (possibly both). A completed scan is throttled to once per day;
    backlog batches continue on subsequent successful drains.
    """
    now = time.time() if now is None else now
    done = store.state_dir / "hook-done"
    if _is_redirected(done) or not done.is_dir():
        return 0
    batch = []
    try:
        with store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT value FROM metadata WHERE key='hook_done_last_scan'").fetchone()
            raw = previous[0] if previous else None
            try:
                last = float(raw)
            except (TypeError, ValueError):
                last = math.nan
            if math.isfinite(last) and 0 <= now - last < CHECK_INTERVAL_SECONDS:
                return 0
            stale = raw if not math.isfinite(last) or last > now else None
            db.execute(_CREATE)
            for path, data in _markers(done, now):
                harness, event = data.get("harness"), data.get("event")
                if isinstance(harness, str) and isinstance(event, str):
                    batch.append((path, path.stem, harness, event))
                    if len(batch) == BATCH_SIZE:
                        break
            if batch:
                db.executemany("INSERT OR IGNORE INTO hook_done_ledger VALUES (?,?,?)",
                               [(key, harness, event) for _path, key, harness, event in batch])
            else:
                # No eligible files: avoid a full directory scan on every drain.
                db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('hook_done_last_scan',?)",
                           (str(now),))
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            return 0
        raise

    removed = 0
    complete = 0 < len(batch) < BATCH_SIZE
    for path, *_ in batch:
        try:
            if _is_redirected(path):
                complete = False
                continue
            path.unlink()
            removed += 1
        except FileNotFoundError:
            pass  # another worker removed the committed marker
        except PermissionError:
            complete = False  # Windows can keep a committed marker open; retry on the next drain
    if complete:
        try:
            with store._connect() as db:
                # Replace a stale timestamp only if it is still the one we read.
                db.execute("INSERT INTO metadata(key,value) VALUES('hook_done_last_scan',?) "
                           "ON CONFLICT(key) DO UPDATE SET value=excluded.value "
                           "WHERE metadata.value=? OR CAST(metadata.value AS REAL) < CAST(excluded.value AS REAL)",
                           (str(now), stale))
        except sqlite3.OperationalError as exc:
            if not any(word in str(exc).lower() for word in ('locked', 'busy')):
                raise
    return removed


def summary(state, harnesses):
    """Report unique acknowledgements and lifetime lifecycle events for doctor.

    During an interrupted migration, a marker may exist both on disk and in
    SQLite. COUNT(*) plus live files minus overlapping keys avoids double counts.
    SQL DISTINCT avoids loading the whole historical ledger into Python.
    """
    observed = {harness: set() for harness in harnesses}
    done = Path(state) / "hook-done"
    keys = []
    if not _is_redirected(done):
        for path, event in _markers(done):
            keys.append(path.stem)
            if event.get("harness") in observed:
                observed[event["harness"]].add(event.get("event", "unknown"))
    count = len(keys)
    with _reader(state) as db:
        if db is not None:
            archived = db.execute("SELECT COUNT(*) FROM hook_done_ledger").fetchone()[0]
            count += archived
            for harness, event in db.execute("SELECT DISTINCT harness,event FROM hook_done_ledger"):
                if harness in observed:
                    observed[harness].add(event)
            if archived:
                for offset in range(0, len(keys), 500):
                    chunk = keys[offset:offset + 500]
                    placeholders = ",".join("?" for _ in chunk)
                    count -= db.execute(
                        f"SELECT COUNT(*) FROM hook_done_ledger WHERE key IN ({placeholders})", chunk
                    ).fetchone()[0]
    lifecycle = {name: {"status": "observed_metadata" if events else "never_seen",
                        "events": sorted(events)} for name, events in observed.items()}
    return {"acknowledged_events": count, "lifecycle": lifecycle}
