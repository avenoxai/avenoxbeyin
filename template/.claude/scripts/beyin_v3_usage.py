# -*- coding: utf-8 -*-
"""Machine-local note counters and session-bound feedback."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

try:
    from beyin_v3_files import remove_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
from beyin_v3 import _untrusted, effective_visibility, sensitive_fold, sensitive_source

DATABASE = "note-usage.sqlite3"
MAX_ENTRIES = 2000
DEAD_WEIGHT_THRESHOLD = 10
VERDICTS = ("ok", "wrong", "stale")
NO_SESSION = "Geri bildirim oturumu belirlenemedi; --session ile hook'un gösterdiği oturumu belirtin."
NAME_LEFT_OUT = ("Adı veya klasörü hassas sayılan notlar (key, token, secret, private gibi) sayaçların dışında kalır; "
                 "bu not için geri bildirim kaydedilmedi.")
# Sensitive as words, with plural and Turkish endings and joined names such as apikey or accesstoken:
# the same letters inside keyword, keyif or jokey mean nothing.
KEY_WORDS = re.compile(r"(?:(?:[a-z]*(?:api|ssh|gpg|pgp|rsa|auth|access|pass))?key|[a-z]*token)"
                       r"(?:s|(?:ler|lar)?(?:i|im|in|imiz|iniz)?)")


def session_key(raw):
    if isinstance(raw, str) and raw.strip() and raw != "unknown":
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return None


def _sensitive_name(source):
    source = source.replace("\\", "/")
    name = sensitive_fold(source)
    return (sensitive_source(source)
            or any(part in name for part in (".env", "secret", "password", "credential", "private"))
            or any(KEY_WORDS.fullmatch(word) for word in re.findall(r"[^\W\d_]+", name)))


def _is_private_or_sensitive(record):
    if record.get("private") or record.get("is_private") or record.get("trusted") is False:
        return True
    # Count only what the default internal audience may already see; any other or unknown visibility stays out.
    if effective_visibility(record) not in ("public", "internal"):
        return True
    if record.get("trust") in ("false", "private") or _untrusted(record):
        return True
    if any(record.get(key) == "private" for key in ("status", "kind")):
        return True
    return _sensitive_name(record["source"])


def _trackable(record):
    return (isinstance(record.get("id"), str) and record["id"].strip()
            and isinstance(record.get("source"), str) and record["source"].strip()
            and not _is_private_or_sensitive(record))


def _version(record):
    """Bind a verdict to the full source the user saw, never to a prompt or excerpt."""
    digest, revision = record.get("source_sha256"), record.get("revision")
    if not (isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest)
            and type(revision) is int and revision > 0):
        return None
    identity = [record["id"], record["source"], revision, digest]
    return hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()


def version_warnings(state, records):
    """Only explicit, exact-version negatives, restricted to already eligible local results."""
    if not records or not (state / DATABASE).is_file():
        return {}
    versions = {key: row["id"] for row in records if _trackable(row) and (key := _version(row))}
    if not versions:
        return {}
    try:
        with _connect(state, mode="ro") as db:
            matches = db.execute("SELECT version, verdict FROM version_feedback "
                                 "WHERE version IN (SELECT value FROM json_each(?))",
                                 (json.dumps(list(versions)),))
            return {versions[key]: verdict for key, verdict in matches
                    if key in versions and verdict in ("wrong", "stale")}
    except (sqlite3.Error, ValueError):
        return {}  # Previous schema, contention or damaged counters cannot block retrieval.


def _names_database(run):
    """An unreadable or damaged counter database is named; a locked one is not damaged."""
    @wraps(run)
    def named(state, *args, **kwargs):
        try:
            return run(state, *args, **kwargs)
        except sqlite3.DatabaseError as exc:
            if 'locked' not in str(exc):
                exc.beyin_file = str(state / DATABASE)
            raise
    return named


def _connect(state, *, mode="rw", timeout=0):
    path = state / DATABASE
    if path.is_symlink():
        raise ValueError("Usage database must not be a symlink")
    try:
        from beyin_v3_files import sqlite_uri
    except ImportError:  # an older one or none beside this file (interrupted update, rollback)
        sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode
    uri = sqlite_uri(path.absolute(), mode)
    db = closing(sqlite3.connect(uri, uri=True, timeout=timeout))
    if mode != "ro":
        try:
            path.chmod(0o600)  # SQLite creates with the umask; an earlier 0644 file is closed here too
        except OSError:
            pass  # another account's file: still writable, and the state folder is private
    return db


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS notes (
        id TEXT PRIMARY KEY, source TEXT NOT NULL, injected INTEGER NOT NULL DEFAULT 0,
        recent TEXT NOT NULL DEFAULT '[]', cited INTEGER NOT NULL DEFAULT 0,
        ok INTEGER NOT NULL DEFAULT 0, wrong INTEGER NOT NULL DEFAULT 0,
        stale INTEGER NOT NULL DEFAULT 0, touched REAL NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS notes_touched ON notes(touched)")
    db.execute("""CREATE TABLE IF NOT EXISTS turns (
        session TEXT PRIMARY KEY, at REAL NOT NULL, targets TEXT NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS turns_at ON turns(at)")
    # A rolled-back writer can replace a turn but cannot bind an old verdict to its new target.
    db.execute("CREATE TABLE IF NOT EXISTS turn_versions (session TEXT PRIMARY KEY, versions TEXT NOT NULL)")
    for action in ("UPDATE", "DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS clear_turn_versions_{action}
                       AFTER {action} ON turns BEGIN
                       DELETE FROM turn_versions WHERE session = OLD.session;
                       END""")
    db.execute("""CREATE TABLE IF NOT EXISTS version_feedback (
        version TEXT PRIMARY KEY, verdict TEXT NOT NULL, at REAL NOT NULL
    )""")
    db.execute("CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS citations (id TEXT PRIMARY KEY)")


def _inserted(db, sql, params):
    """True when the statement added a row; rowcount is -1 for INSERT under a Turkish locale on Python 3.12."""
    before = db.total_changes
    db.execute(sql, params)
    return db.total_changes != before


def _timestamp(now):
    return (now if now is not None else datetime.now(timezone.utc)).timestamp()


def _prune(db, table, limit):
    db.execute(f"DELETE FROM {table} WHERE rowid IN ("
               f"SELECT rowid FROM {table} ORDER BY {'touched' if table == 'notes' else 'at'} DESC, rowid DESC "
               "LIMIT -1 OFFSET ?)", (limit,))


def _remember_injection(previous, at):
    values = sorted([*json.loads(previous), at])[-DEAD_WEIGHT_THRESHOLD:]
    return json.dumps(values)


def _gap(state, session):
    return state / ("feedback-gap-" + hashlib.sha256(session.encode()).hexdigest())


def missed_delivery(state, session):
    """A locked counter DB cannot invalidate its own stale feedback target."""
    if not session or not (state / DATABASE).is_file():
        return
    try:
        with _connect(state, mode="ro") as db:
            if not _turn(db, session):
                return  # No previous target could be mistaken for this delivery.
    except sqlite3.Error:
        pass  # An exclusive writer may even block the read.
    write_file(_gap(state, session), b'', durable=False)


def _gap_stat(state, session):
    try:
        return _gap(state, session).lstat() if session else None
    except FileNotFoundError:
        return None


def record_injected(state, records, *, session, turn, now=None, keep_target=False):
    """Record the delivered projection in one non-waiting transaction."""
    gap = _gap_stat(state, session)
    try:
        won = _record_injected(state, records, session, turn, now, keep_target)
    except (OSError, ValueError, sqlite3.Error):
        if not keep_target:
            missed_delivery(state, session)
        raise
    # A replay, older delivery or failed commit cannot restore a binding.
    if won and gap and gap == _gap_stat(state, session):
        remove_file(_gap(state, session))


def _record_injected(state, records, session, turn, now, keep_target):
    records = [r for r in records if _trackable(r)]
    targets = {r["id"]: r["source"] for r in records}
    if not targets and (not session or not (state / DATABASE).is_file()):
        return
    at = _timestamp(now)
    with _connect(state, mode="rwc" if targets else "rw") as db, db:
        db.execute("BEGIN IMMEDIATE")
        if targets:
            _schema(db)
        elif _turn(db, session) is None:
            return True  # No previous target or replay to protect, so an orphan gap can clear.
        event = hashlib.sha256((str(session) + ":" + turn).encode("utf-8")).hexdigest()
        if not _inserted(db, "INSERT OR IGNORE INTO deliveries VALUES (?)", (event,)):
            return
        db.create_function("remember_injection", 2, _remember_injection)
        db.executemany("""INSERT INTO notes(id, source, injected, recent, touched)
                          VALUES (?, ?, 1, remember_injection('[]', ?), ?)
                          ON CONFLICT(id) DO UPDATE SET source=excluded.source, injected=injected+1,
                          recent=remember_injection(recent, excluded.touched), touched=MAX(touched, excluded.touched)""",
                       ((note_id, source, at, at) for note_id, source in targets.items()))
        won = False
        if session and not keep_target:
            won = _inserted(db, """INSERT INTO turns VALUES (?, ?, ?) ON CONFLICT(session) DO UPDATE
                                   SET at=excluded.at, targets=excluded.targets WHERE excluded.at >= turns.at""",
                            (session, at, json.dumps(targets, ensure_ascii=False)))
            if won and targets:
                versions = {r["id"]: key for r in records if (key := _version(r))}
                if versions:
                    db.execute("INSERT OR REPLACE INTO turn_versions VALUES (?, ?)",
                               (session, json.dumps(versions)))
            _prune(db, "turns", MAX_ENTRIES)
        _prune(db, "notes", MAX_ENTRIES)
        db.execute("DELETE FROM deliveries WHERE rowid <= (SELECT MAX(rowid) - ? FROM deliveries)",
                   (MAX_ENTRIES * 10,))
        return won


def record_cited(state, event_id, refs, sync):
    # The receipt has already validated the paths and synced the source index.
    sources = {Path(ref).as_posix() for ref in refs}
    ids = {sync.source_ids[source] for source in sources if source in sync.source_ids}
    aliases = {}
    for source in sources.difference(sync.source_ids):
        aliases.setdefault(sensitive_fold(source), set()).add(sync._source_identity(sync.root / source))
    if aliases:
        for source, note_id in sync.source_ids.items():
            candidates = aliases.get(sensitive_fold(source))
            if candidates and sync._source_identity(sync.root / source) in candidates:
                ids.add(note_id)

    with sync.store._connect() as db:
        records = []
        for note_id in ids:
            row = db.execute("SELECT payload FROM records WHERE id=?", (note_id,)).fetchone()
            if row:
                records.append(json.loads(row[0]))
    targets = {record["id"]: record["source"] for record in records if _trackable(record)}
    if not targets:
        return
    at = _timestamp(None)
    with _connect(state, mode="rwc", timeout=1) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _schema(db)
        event = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
        if not _inserted(db, "INSERT OR IGNORE INTO citations VALUES (?)", (event,)):
            return
        db.executemany("""INSERT INTO notes(id, source, cited, touched) VALUES (?, ?, 1, ?)
                          ON CONFLICT(id) DO UPDATE SET source=excluded.source, cited=cited+1,
                          touched=MAX(touched, excluded.touched)""",
                       ((note_id, source, at) for note_id, source in targets.items()))
        _prune(db, "notes", MAX_ENTRIES)


def _turn(db, session):
    row = db.execute("SELECT targets FROM turns WHERE session = ?", (session,)).fetchone()
    return json.loads(row[0]) if row else None


def _delivered_version(db, session, note_id):
    # An older installation may have written the turn: its counter is valid, but names no revision.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='turn_versions'").fetchone():
        return None
    row = db.execute("SELECT versions FROM turn_versions WHERE session=?", (session,)).fetchone()
    if not row:
        return None
    try:
        versions = json.loads(row[0])
    except (ValueError, TypeError, RecursionError):
        return None
    key = versions.get(note_id) if isinstance(versions, dict) else None
    return key if isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key) else None


@_names_database
def record_feedback(state, target, verdict, *, session):
    # No session holds such a note, so an error about the session would send the reader the wrong way.
    # The words above the vault in a full path (/private/tmp on a Mac) say nothing about the note.
    left_out = (NAME_LEFT_OUT if target.strip().casefold().endswith(".md") and not os.path.isabs(target.strip())
                and _sensitive_name(target) else None)
    if not session or not (state / DATABASE).is_file():
        raise ValueError(left_out or NO_SESSION)
    if verdict not in VERDICTS:
        raise ValueError("Geri bildirim değeri ok, wrong veya stale olmalı.")
    target = target.strip()
    if not target:
        raise ValueError("Geri bildirim için bir not kimliği veya yolu belirtin.")
    with _connect(state, timeout=1) as db, db:
        db.execute("BEGIN IMMEDIATE")
        targets = None if _gap_stat(state, session) else _turn(db, session)
        if not targets:
            raise ValueError(left_out or "Bu oturumda geri bildirim verilebilecek bir not kaydı yok; "
                             "--session değerini doğrulayın.")
        normalized = target.replace("\\", "/").removeprefix("./")  # a shell completes the path with it
        matches = [(note_id, source) for note_id, source in targets.items()
                   if note_id == target or source.replace("\\", "/") == normalized]
        if not matches:  # a decomposed (NFD) file name looks the same as the typed path
            normalized = unicodedata.normalize("NFC", normalized)
            matches = [(note_id, source) for note_id, source in targets.items()
                       if unicodedata.normalize("NFC", source.replace("\\", "/")) == normalized]
        if len(matches) != 1:
            raise ValueError(left_out or "Geri bildirim hedefi bu oturumda sunulan tek bir notla eşleşmeli.")
        note_id, source = matches[0]
        db.execute(f"""INSERT INTO notes(id, source, {verdict}, touched) VALUES (?, ?, 1, ?)
                       ON CONFLICT(id) DO UPDATE SET {verdict}={verdict}+1,
                       touched=MAX(touched, excluded.touched)""", (note_id, source, _timestamp(None)))
        # Never infer a version from today's index: feedback can arrive after an edit.
        key = _delivered_version(db, session, note_id)
        if key and verdict == "ok":
            db.execute("DELETE FROM version_feedback WHERE version=?", (key,))
        elif key:
            db.execute("INSERT OR REPLACE INTO version_feedback VALUES (?, ?, ?)",
                       (key, verdict, _timestamp(None)))
            _prune(db, "version_feedback", MAX_ENTRIES)
        counts = db.execute("SELECT ok, wrong, stale FROM notes WHERE id=?", (note_id,)).fetchone()
        _prune(db, "notes", MAX_ENTRIES)
    return {"success": True, "target": note_id, "verdict": verdict, "feedback": dict(zip(VERDICTS, counts))}


def summarize_usage(state, *, window_days=30, now=None):
    totals = dict.fromkeys(VERDICTS, 0)
    result = {"tracked": 0, "dead_weight_count": 0, "feedback_totals": totals}
    if not (state / DATABASE).is_file():
        return result
    cutoff = _timestamp(now) - timedelta(days=window_days).total_seconds()
    with _connect(state, mode="ro") as db:
        for recent, cited, ok, wrong, stale in db.execute("SELECT recent, cited, ok, wrong, stale FROM notes"):
            result["tracked"] += 1
            if cited == 0 and ok == 0 and sum(at >= cutoff for at in json.loads(recent)) >= DEAD_WEIGHT_THRESHOLD:
                result["dead_weight_count"] += 1
            for verdict, count in zip(VERDICTS, (ok, wrong, stale)):
                totals[verdict] += count
    return result


# SessionStart budget for the flagged-note hint.
OPENING_MAX_FLAGGED_NOTES = 64
OPENING_MAX_FLAGGED_BYTES = 512 * 1024


def _supersedes_needs_full_graph(subset):
    """True when a non-ID supersedes link resolves to one record in a subset and could be ambiguous in full."""
    from beyin_v3 import _link_index, _replacement_links, _supersedes_key, _supersedes_matches, _trusted_record
    trusted = [record for record in subset if isinstance(record, dict) and _trusted_record(record)]
    by_id, by_path, by_name = _link_index(trusted)
    for record in trusted:
        origin = record.get("source", "")
        for raw in _replacement_links(record):
            key = _supersedes_key(raw)
            if key in by_id:
                continue
            if len(_supersedes_matches(raw, by_id, by_path, by_name, origin)) == 1:
                return True
    return False


@_names_database
def flagged_notes(state, store, *, max_notes=None, max_bytes=None):
    """Notes with more wrong/stale than ok verdicts that the internal audience may still be given.

    With a budget (the SessionStart hint) the result is None, never a partial list, when the
    check would pass max_notes flagged notes, max_bytes of index payload or of live note files
    (the freshness gate hashes each file), or a homepage dependency (it reads the whole index).
    `feedback --list` passes no budget and stays exact.
    """
    if not (state / DATABASE).is_file():
        return []
    query = "SELECT id, ok, wrong, stale FROM notes WHERE wrong + stale > ok"
    with _connect(state, mode="ro") as db:
        rows = (db.execute(query).fetchall() if max_notes is None
                else db.execute(query + " LIMIT ?", (max_notes + 1,)).fetchall())
    if max_notes is not None and len(rows) > max_notes:
        return None
    counts = {note_id: (ok, wrong, stale) for note_id, ok, wrong, stale in rows}
    if not counts:
        return []
    # Only the flagged ids, never the whole index; the usage writer's own filter also applies,
    # so a note renamed to a name the counters refuse is not listed under that name.
    ids = json.dumps(sorted(counts))
    with store._connect() as db:
        if max_bytes is None:
            rows = db.execute("SELECT payload FROM records WHERE id IN (SELECT value FROM json_each(?))",
                              (ids,)).fetchall()
        else:
            # One statement, so the measured rows are the fetched rows. octet_length needs SQLite 3.43.
            size = "octet_length(payload)" if sqlite3.sqlite_version_info >= (3, 43) else "length(CAST(payload AS BLOB))"
            rows = db.execute(
                f"WITH total(n) AS (SELECT coalesce(sum({size}), 0) FROM records "
                "WHERE id IN (SELECT value FROM json_each(?1))) "
                "SELECT n, NULL FROM total UNION ALL SELECT NULL, payload FROM records, total "
                "WHERE n <= ?2 AND id IN (SELECT value FROM json_each(?1))", (ids, max_bytes)).fetchall()
            if next(n for n, _ in rows if n is not None) > max_bytes:
                return None
            rows = [(payload,) for n, payload in rows if n is None]
        records = [json.loads(row[0]) for row in rows]
        graph_records = None
        if max_bytes is not None:
            # The whole index would slow every opening: there, only the notes that replace another are read first.
            newer = [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM records WHERE id NOT IN (SELECT value FROM json_each(?)) "
                "AND NOT instr(payload, ?) AND instr(payload, ?)", (ids, '"supersedes":[]', '"supersedes"'))]
            graph_records = records + newer
            if _supersedes_needs_full_graph(graph_records):
                all_rows = db.execute(
                    f"WITH total(n) AS (SELECT coalesce(sum({size}), 0) FROM records) "
                    "SELECT n, NULL FROM total UNION ALL SELECT NULL, payload FROM records, total WHERE n <= ?1",
                    (max_bytes,),
                ).fetchall()
                if next(n for n, _ in all_rows if n is not None) > max_bytes:
                    return None
                graph_records = [json.loads(payload) for n, payload in all_rows if n is None]
    from beyin_v3 import ReadBudgetExceeded, _status_allowed
    replaced = store._superseded_ids(graph_records)
    records = [record for record in records if record.get("id") in counts and record["id"] not in replaced
               and _status_allowed(record, None)
               and isinstance(record.get("source"), str) and not _is_private_or_sensitive(record)]
    if max_bytes is not None:
        if store._homepage_dependent(records):
            return None
        size = 0
        for record in records:
            try:
                size += (store.vault_root / record["source"]).stat().st_size
            except (OSError, ValueError):
                continue  # the bounded read below still covers it
        if size > max_bytes:
            return None  # cheap early exit; the read itself is bounded too
    try:
        eligible, _ = store._eligible("internal", records=records, max_read=max_bytes)
    except ReadBudgetExceeded:
        return None  # a note grew after the size check
    return [dict(id=record["id"], source=record["source"], **dict(zip(VERDICTS, counts[record["id"]])))
            for record in sorted(eligible, key=lambda record: record["source"])]


def feedback_hint(state, query, *, session, vault=None):
    if not session or not query:
        return ""
    query = query.strip()
    if not query or len(query) > 40:
        return ""
    cues = {"yanlis", "eski", "eskimis", "dogru", "wrong", "stale", "ok"}
    words = re.findall(r"[^\W_]+", sensitive_fold(query))
    if cues.isdisjoint(words) or not (state / DATABASE).is_file():
        return ""
    with _connect(state, mode="ro") as db:
        targets = _turn(db, session)
    if not targets or _gap_stat(state, session):
        return ""
    sources = list(targets.values())[:10]
    if vault is not None:
        from beyin_v3_recap import source_filter
        allowed = source_filter(vault, state)
        sources = [source for source in sources if allowed(source, reference=True)]
    if not sources:
        return ""
    sources = ", ".join(sources)
    return (f"[Hafıza geri bildirimi] Önceki turda sunulan kaynaklar: {sources}. "
            f"Geri bildirim vermek için: beyin.py feedback <hedef> <ok|wrong|stale> --session {session}")
