"""V3 Learning Candidate Ledger (RFC #368 P0-A/Package 2).

Maintains lightweight, source-linked learning candidates before knowledge distillation.
Persisted in state/learning-state.jsonl; zero network, zero external dependencies.
Cross-process concurrency safety via advisory file locks.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import time
import unicodedata
try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

LEARNING_STATE_FILE = "learning-state.jsonl"
LEARNING_LOCK_FILE = "learning-state.lock"


# A receipt is an agent's account of work. A label is a reason for a review, never evidence
# that a claim is correct or permission to promote it to a user preference.
_LEARNING_LABEL = _pattern(
    r"^[\s*#_\-\u2022]*(?:öğrenilen(?:ler)?|ogrenilen(?:ler)?|kalici\s+(?:öğrenim|ogrenim)(?:ler)?|"
    r"ders(?:ler)?|learned|lessons?(?:\s+learned)?|learnings?)[\s*_]*[:\u2014\u2013=][\s*_]*(.*)$", re.I)
# Agents often write the whole summary on one line. There the label counts only as a new
# sentence, "... geçti. Öğrenilen: ...", so "machine learning: ..." stays prose,
# and so do school words, "Plan hazır. Ders: matematik, 10:00": those labels need their own line.
_INLINE_LABEL = _pattern(
    r"(?<=[.!?…;)\]\"”»`*])[ \t]+(?=[*_]{0,3}(?:Öğrenilen(?:ler)?|Ogrenilen(?:ler)?|Kal[ıi]c[ıi][ \t]+(?:öğrenim|ogrenim)(?:ler)?|"
    r"Learned|Lessons?[ \t]+learned)[*_]{0,3}:)")
_NO_LEARNING = _pattern(
    r"(?:(?:(?:kalici|yeni)\s+)?(?:öğrenim|ogrenim|ders)(?:ler)?\s+)?"
    r"(?:yok(?:tur)?|hi[çc]\s+yok|hi[çc]biri|bulunmuyor|bulunmadi|none|nothing|no|n/?a|-+)"
    r"[*_`]*(?:\s*\(([^()]*)\))?", re.I)
# On a one-line summary the reason or the next sentence follows the answer: "Öğrenilen: yok, rutin iş. Testler geçti."
# "No. 5" is a number, not that answer.
_INLINE_NO_LEARNING = re.compile("(" + _NO_LEARNING.pattern + r")\s*(?P<end>[.!,;]|\s[-\u2013\u2014])\s+(?!(?<=\bno\. )\d).*", re.I)
# On its own line only "yok" with nothing but routine words is sure: "yok, çünkü kargo cumartesi kapalı" teaches something.
_LINE_NO_LEARNING = _pattern(
    r"(?:hi[çc]\s+)?yok\s*(?:[,;]|\s[-\u2013\u2014])(?:\s+(?:rutin|sıradan|tamamen|sadece|yaln[ıi]z(?:ca)?|k[üu]ç[üu]k|k[ıi]sa|bir|tek|seferlik|"
    r"bak[ıi]m|yaz[ıi]m|tarih|i[şs](?:lem|ti)?|kontrol|d[üu]zeltme(?:si)?|g[üu]ncelleme(?:si)?|de[ğg]i[şs]iklik|temizlik|okuma|tekrar[ıi]?|test|sync)){1,5}", re.I)
_REVIEW_LIMIT = 10
_REVIEW_RECEIPT_CHARS = 16 * 1024
_OPENING_SOURCE_LIMIT = 8
_OPENING_SOURCE_BYTES = 64 * 1024


def receipt_learning(summary, *, inline=False):
    """Return (classification, declared lines). Empty headings never borrow the next line.

    Keep original case and punctuation in the transient identity. Turkish I, İ, i and ı
    compare alike in the labels, but two case-sensitive paths in a lesson can differ.
    """
    if not isinstance(summary, str):
        return 'missing_label', ()
    if len(summary) > _REVIEW_RECEIPT_CHARS:
        return 'oversized', ()  # Never interpret a partial label or a clipped example.
    from beyin_v3_companion import _markdown_text, _visible
    lessons = []
    kinds = set()
    summary = '\n'.join(unicodedata.normalize('NFC', summary).splitlines())
    for _, block in _markdown_text(summary):
        # A label within a multi-line code span or comment is an example. Keep the
        # original answer after a real label, including inline code that distinguishes it.
        visible = _visible(block)[0] if '\n' in block and ('`' in block or '<' in block) else block
        for line, shown in zip(block.split('\n'), visible.split('\n')):
            match = _LEARNING_LABEL.match(shown)
            if not match:
                continue
            original = line[match.start(1):].strip()
            # Comments, emphasis and invisible formatting cannot turn "none"
            # or a template into a lesson. Keep the original for exact grouping.
            content = re.sub(r'<!--.*?(?:-->|$)', '', original) if '<!--' in original else original
            content = ''.join(c for c in content if unicodedata.category(c) != 'Cf').strip(".!*_` ").strip()
            if inline and (alone := _INLINE_NO_LEARNING.fullmatch(content)):
                content = alone[1]
                if alone['end'] not in '.!':
                    kinds.add('none')  # the reason stands after a comma or a dash instead of in brackets
                    continue
            if not content or content.lower().startswith(('<one sentence>', '<tek cümle>')):
                kinds.add('empty_label')
            elif not inline and _LINE_NO_LEARNING.fullmatch(content):
                kinds.add('none')
            elif none := _NO_LEARNING.fullmatch(content):
                kinds.add('none' if (none[1] or '').strip() else 'bare_none')
            else:
                lessons.append(original)
    if lessons:
        return 'declared', tuple(lessons)
    if not kinds and (split := _INLINE_LABEL.sub('\n', summary)) != summary:
        return receipt_learning(split, inline=True)  # A split label starts a line, so this happens once.
    kind = next((name for name in ('bare_none', 'none', 'empty_label') if name in kinds), 'missing_label')
    return kind, ()


def receipt_advice(sync, receipt):
    """Read one committed, redacted receipt, never the caller's unnormalized text."""
    ident, source = receipt['id'], receipt['source']
    with sync.store._connect() as db:
        row = db.execute('SELECT payload FROM receipts WHERE id=?', (ident,)).fetchone()
        if not row:
            return None
        event = json.loads(row[0])
        if event.get('event_id') != ident:
            return None
        if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_view_receipts'").fetchone()
                and db.execute('SELECT 1 FROM receipt_view_receipts WHERE id=?', (ident,)).fetchone()):
            return None
        kind = _review_kind(sync.root, sync.state, source, event, submission_db=db)
    if kind in ('missing_label', 'empty_label'):
        return {'reason': kind, 'hint': 'Sonraki iş kaydında ayrı bir satıra “Öğrenilen: <tek cümle>” '
                'veya “Öğrenilen: yok (gerekçe)” yazın. Önceki kaydı değiştirmeyin.'}
    if kind == 'declared':
        from beyin_v3_hook import _local_cli
        return {'reason': 'no_concept_ref', 'hint': 'Bu kayıtta kavram notu belirtilmedi. Ders kalıcıysa ve '
                'daha sonra işlenmediyse ' + _local_cli('python3 beyin.py learn --review') + ' ile kaynağı doğrulayın.'}
    return None


def _current_receipt(vault, item):
    """Recheck a recap pointer against the immutable source before suggesting anyone open it."""
    from beyin_v3 import _receipt_lf
    from beyin_v3_projections import render_receipt
    from beyin_v3_sync import parse
    from beyin_v3_writelog import _regular_bytes
    try:
        raw = _regular_bytes(Path(vault) / item['source'], _REVIEW_RECEIPT_CHARS * 4)
        content = _receipt_lf(raw.decode('utf-8'))
        if len(content) > _REVIEW_RECEIPT_CHARS:
            return False
        # Recap hides event ids and normalizes timestamps. Recover their original spelling
        # only when the file name and instant match, then verify the entire canonical source.
        meta, _ = parse(content)
        ident, stamp = meta['event_id'], meta['created_at']
        if (not isinstance(ident, str)
                or item['source'] != 'receipts/' + hashlib.sha256(ident.encode()).hexdigest() + '.md'
                or datetime.fromisoformat(stamp) != datetime.fromisoformat(item['created_at'])):
            return False
        event = dict(item, event_id=ident, created_at=stamp, harness=item.get('client') or item.get('harness'))
        if 'harness' not in item:
            event.pop('client', None)  # Recap names even native harnesses as clients.
        return content == _receipt_lf(render_receipt(event))
    except (KeyError, OSError, TypeError, ValueError):
        return False


def _concept_ref(vault, ref):
    """An entire parsed frontmatter field, never a substring or a 4 KiB prefix."""
    from beyin_v3_projections import is_distilled_note
    from beyin_v3_triage import _scan_front_values
    if not is_distilled_note(ref):
        return False
    values = _scan_front_values(Path(vault) / ref, ('generated',))
    if values is None:
        raise ValueError('concept header unavailable')
    return values.get('generated') != 'true'


def learning_review(vault, recent):
    """Summarize the already privacy-filtered, newest-first recap. No text leaves this view.

    Collapse only *exact* declarations citing the same non-concept sources. A later
    receipt citing a concept closes that older group in this view, not in the ledger.
    A citation is not proof of an edit. Never merge paths across case or Unicode aliases.
    """
    counts = dict(reviewed=0, missing_label=0, empty_label=0, declared=0, with_concept_ref=0)
    groups, covered, missing = {}, set(), []
    truncated = recent['truncated']
    for item in recent['items']:
        if (item.get('summary_withheld') or item.get('refs_withheld') or not item['refs']
                or not isinstance(item.get('client'), str) or item['client'] == 'manual'
                or (item.get('session') is not None and not isinstance(item['session'], str))):
            continue
        if not _current_receipt(vault, item):
            truncated = True
            continue
        kind, lessons = receipt_learning(item['summary'])
        if lessons:
            refs = set(item['refs'])
            try:
                origins = frozenset(ref for ref in refs if not _concept_ref(vault, ref))
            except (OSError, ValueError):
                truncated = True
                continue  # A concept may have changed since the source gate.
        counts['reviewed'] += 1
        if kind in counts:
            counts[kind] += 1
        if not lessons:
            if kind == 'missing_label':
                missing.append(item['source'])
            continue
        key = lessons, origins
        if origins != refs:
            counts['with_concept_ref'] += 1
            covered.add(key)
        elif key not in covered:
            row = groups.setdefault(key, {'source': item['source'], 'created_at': item['created_at'],
                                          'occurrences': 0, 'sessions': set()})
            row['occurrences'] += 1
            if item.get('session'):
                row['sessions'].add((item.get('client'), item['session']))
    for row in groups.values():
        row['session_count'] = len(row.pop('sessions'))
    # Multiple submissions in one session do not outrank independent sessions.
    items = sorted(groups.values(), key=lambda row: row['session_count'], reverse=True)
    return dict(status='ok', **counts, pending=len(items), items=items[:_REVIEW_LIMIT],
                missing_sources=missing[:_REVIEW_LIMIT],
                truncated=truncated or max(len(items), len(missing)) > _REVIEW_LIMIT)


def _review_kind(vault, state, source, event, *, submission_db=None):
    """Apply the same bounded, live gates to the accepted receipt and the latest at startup."""
    from beyin_v3_recap import source_filter
    refs = event.get('refs')
    if (event.get('summary_withheld') or event.get('refs_withheld') or event.get('harness') == 'manual'
            or not isinstance(refs, list) or not 1 <= len(refs) <= _OPENING_SOURCE_LIMIT
            or len(event['summary']) > _REVIEW_RECEIPT_CHARS):
        return None
    stamp = datetime.fromisoformat(event['created_at'])
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    stamp = stamp.astimezone(timezone.utc).date()
    if not 0 <= (datetime.now(timezone.utc).date() - stamp).days < 7:
        return None
    kind, _ = receipt_learning(event['summary'])
    if kind != 'declared' and not (submission_db is not None and kind in ('missing_label', 'empty_label')):
        return None
    allowed = source_filter(vault, state)
    if not allowed(source) or not all(allowed(ref, reference=True) for ref in refs):
        return None
    if submission_db is not None:
        # The hook already selected a visible event via latest_receipts. On a
        # submission check the same gates for just the accepted event.
        import beyin_v3_projections as projections
        if projections._hidden_ref_sources(submission_db, refs, vault):
            return None
        protected = getattr(projections, 'protected_receipt_refs', None)
        if protected and event['event_id'] in protected(submission_db, [event], vault):
            return None
    if kind == 'declared' and any(_concept_ref(vault, ref) for ref in refs):
        return None
    return kind if _current_receipt(vault, dict(event, source=source)) else None


def opening_review(vault, state, source, event):
    """Only the gated latest receipt already selected by SessionStart. Never run a recap here."""
    return _review_kind(vault, state, source, event) == 'declared'


@contextmanager
def _ledger_lock(state_dir: Path, timeout: float = 10.0, step: float = 0.05, *, lock_name=LEARNING_LOCK_FILE):
    """Serialize ledger writers with an OS advisory lock.

    Inline on purpose: the release packages only beyin_v3*.py, so the source tree's
    _portalock.py helper is missing from an installed vault (#151). The lock file stays,
    since unlinking a held lock file lets a later process lock a new inode.
    """
    lock_file = Path(state_dir) / lock_name
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    if lock_file.is_symlink():
        raise OSError("learning ledger lock must not be a symlink")
    handle = open(lock_file, "a+b", opener=lambda path, flags: os.open(path, flags, 0o600))
    acquired = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                    raise
                time.sleep(step)
        yield
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _owner_only(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # another account's file: still writable, and the state folder is private


def _atomic_append(file_path: Path, record: dict, *, deduplicate: bool = False) -> dict:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    with _ledger_lock(file_path.parent):
        if deduplicate:
            try:
                with file_path.open(encoding="utf-8-sig") as ledger:
                    for previous in ledger:
                        try:
                            existing = json.loads(previous)
                        except ValueError:
                            continue
                        if isinstance(existing, dict) and existing.get("id") == record["id"]:
                            return dict(existing, idempotent=True)
            except FileNotFoundError:
                pass
        with open(file_path, "a+b") as f:
            _owner_only(file_path)  # also closes a ledger an earlier version left at 0644
            if f.seek(0, os.SEEK_END):
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    line = b"\n" + line  # an interrupted write left no line end; keep both rows readable
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    return record


def _normalize_session(session: str | None) -> str:
    if not session or session == "cli":
        return "cli"
    session_str = str(session)
    # Match the checkpoint receipt key for invalid raw IDs without trimming them.
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", session_str):
        return hashlib.sha256(session_str.encode("utf-8")).hexdigest()[:24]
    return session_str


def _source_key(source: str) -> str:
    """Compare source identities across Windows separators and Unicode filename forms."""
    return unicodedata.normalize("NFC", posixpath.normpath(source.strip().replace("\\", "/"))).casefold()


def _current_identity(root, record):
    """Verify a bare note id after the live source gate. Bound growth during the read."""
    from beyin_v3_recap import MAX_READ_BYTES
    from beyin_v3_writelog import _regular_bytes
    path = root / record['source']
    try:
        raw = _regular_bytes(path, min(path.stat().st_size, MAX_READ_BYTES))
    except (OSError, ValueError):
        return False
    return hashlib.sha256(raw).hexdigest() == record.get('source_sha256')


# A sync can certify that records and the existing Markdown directory describe
# exactly the same id/path pairs. No note, path or visibility decision is copied.
_MAP_KEY = 'learning_markdown_map_v1'
_MAP_TRIGGERS = {}
for _table in ('records', 'markdown_sources'):
    for _action in ('INSERT', 'UPDATE', 'DELETE'):
        _name = f'invalidate_learning_{_table}_{_action.lower()}'
        _MAP_TRIGGERS[_name] = (f'CREATE TRIGGER {_name} AFTER {_action} ON {_table} BEGIN '
                                f"DELETE FROM metadata WHERE key='{_MAP_KEY}'; "
                                "DELETE FROM learning_map_epoch; END")


def _map_guards(db):
    return dict(db.execute("SELECT lower(name),sql FROM sqlite_master WHERE type='trigger' "
                           "AND lower(name) GLOB 'invalidate_learning_*'"))


# Unprefixed 16-byte generations certify only the directory. A tagged
# generation certifies aligned ids and no supersedes edges as well. Older
# readers require exactly 16 bytes and safely fall back to the full scan.
_FLAT_MAP = b'flat-v1:'


def _current_map(db):
    """Return the certified kind, or None if the generation is no longer current."""
    # The generation is invalidated on either table, including by old writers.
    # Restoring a stale metadata row (even the whole metadata table) cannot
    # restore a claim of equality after a private alias has changed.
    if not next(iter(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='learning_map_epoch'")), None):
        return None
    # A dropped trigger can be recreated verbatim after a write it missed.
    schema = next(iter(db.execute('PRAGMA schema_version')))[0]
    proof = db.execute(
        "SELECT e.nonce FROM metadata AS m, learning_map_epoch AS e "
        "WHERE m.key=? AND typeof(e.nonce)='blob' AND length(e.nonce) IN (16,?) "
        "AND m.value=(hex(e.nonce)||':'||?) "
        "AND e.entries=(SELECT count(*) FROM records) "
        "AND e.entries=(SELECT count(*) FROM markdown_sources)", (_MAP_KEY, len(_FLAT_MAP) + 16, schema))
    row = next(iter(proof), None)
    if row is not None:
        nonce = row[0]
        if len(nonce) == 16:
            return 'directory'
        if nonce.startswith(_FLAT_MAP):
            return 'independent'
    return None


def remember_verified_map(db, records, indexed, *, independent):
    """Called under sync's writer lock after it has reconciled both tables."""
    guards = _map_guards(db)
    if any(guards.get(k) != sql for k, sql in _MAP_TRIGGERS.items()):
        db.execute("DELETE FROM metadata WHERE key=?", (_MAP_KEY,))
        db.execute("DELETE FROM learning_map_epoch")
        for name, sql in _MAP_TRIGGERS.items():
            if name not in guards:
                db.execute(sql)
            elif guards[name] != sql:
                return
    elif _current_map(db) == ('independent' if independent else 'directory'):
        return
    # Non-None rows were just read. Any deferred or conflicting write leaves
    # the shortcut off. None rows are signature hits with verified ownership
    # and a matching payload hash. An independent ingest must also opt out.
    if any(row is not None and (key not in indexed or row.get('id') != key) for key, row in records.items()):
        return
    counts = db.execute("SELECT (SELECT count(*) FROM records), (SELECT count(*) FROM markdown_sources)").fetchone()
    if counts == (len(records), len(records)):
        nonce = (_FLAT_MAP if independent else b'') + os.urandom(16)
        db.execute("INSERT OR REPLACE INTO learning_map_epoch VALUES (1,?,?)", (nonce, len(records)))
        schema = db.execute('PRAGMA schema_version').fetchone()[0]
        db.execute("INSERT OR REPLACE INTO metadata VALUES (?,hex(?)||':'||?)", (_MAP_KEY, nonce, schema))


def topic_records(store, ids):
    """Read one snapshot or return None to require global supersession resolution."""
    with store._connect() as db:
        db.execute('BEGIN')
        if _verified_map(db) != 'independent':
            return None
        return [json.loads(payload) for key in sorted(ids)
                for payload, in db.execute('SELECT payload FROM records WHERE id=?', (key,))]


def _verified_map(db):
    guards = _map_guards(db)
    if all(guards.get(k) == sql for k, sql in _MAP_TRIGGERS.items()):
        return _current_map(db)
    return None


def _source_rows(db, targets):
    """Use one snapshot for the proof, the directory and the selected payloads."""
    if not db.in_transaction:
        db.execute('BEGIN')
    if _verified_map(db):
        for key, source in db.execute('SELECT id,source FROM markdown_sources'):
            if _source_key(key) in targets or _source_key(source) in targets:
                yield from db.execute("SELECT payload FROM records WHERE id=?", (key,))
        return
    yield from db.execute('SELECT payload FROM records')


def _hidden_sources(state: Path, sources, *, vault=None, opening=False) -> set[str]:
    """One index walk for one or many sources, then live checks against a caller-bound vault.

    Explicit reads and writes check all indexed aliases. The startup hint only
    probes exact ids and live files, so it cannot supply a count or authorize a
    decision. Lower-level callers with only a ledger retain the index-only gate.
    """
    targets = {_source_key(source) for source in sources if source}
    if not targets:
        return set()
    hidden, note_ids = set(), set()
    if vault is not None:
        from beyin_v3 import inside_nested_checkout
        from beyin_v3_projections import _plain_vault_file
        from beyin_v3_recap import source_filter
        root = Path(vault).resolve()
        allowed = source_filter(root, state)
        checked = set()

        def live(ref):
            if not isinstance(ref, str) or not ref:
                return False
            if ref not in checked:
                try:
                    if (not _plain_vault_file(root, ref) or inside_nested_checkout(root, root / ref)
                            or (opening and (root / ref).stat().st_size > _OPENING_SOURCE_BYTES)
                            or not allowed(ref, reference=True)):
                        return False
                except (OSError, ValueError):
                    return False
                if len(checked) < 256:  # Invocation-local only, never a durable visibility decision.
                    checked.add(ref)
            return True

    db_path = Path(state) / "memory.sqlite3"
    if db_path.is_file():
        try:
            from contextlib import closing
            import sqlite3
            from beyin_v3 import _untrusted, effective_visibility
            uri = db_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0 if opening else 5)) as db:
                if opening:
                    rows = db.execute("SELECT payload FROM records WHERE id IN (SELECT value FROM json_each(?)) "
                                      "AND length(CAST(payload AS BLOB)) <= ?",
                                      (json.dumps(sorted(sources)), _OPENING_SOURCE_BYTES))
                else:
                    rows = _source_rows(db, targets)

                def check(payload):
                    # Drop each decoded record before SQLite loads the next potentially large note.
                    rec = json.loads(payload)
                    identities = (_source_key(value) for value in (rec.get("id"), rec.get("source"))
                                  if isinstance(value, str) and value.strip())
                    matched = targets.intersection(identities)
                    if not matched:
                        return
                    if (effective_visibility(rec) not in ("public", "internal") or _untrusted(rec)
                            or (vault is not None and not live(rec.get("source")))):
                        hidden.update(matched)
                    elif vault is not None and isinstance(rec.get("id"), str):
                        ident = _source_key(rec["id"])
                        if ident in matched:
                            # The indexed id alone cannot authorize a different
                            # file now occupying that path. Require sync after edits.
                            if _current_identity(root, rec):
                                note_ids.add(ident)
                            else:
                                hidden.add(ident)

                with closing(rows):
                    for (payload,) in rows:
                        check(payload)
        except ValueError:
            raise
        except Exception as exc:
            if vault is not None:
                raise ValueError("learning source trust check failed") from exc
            raise ValueError(f"trust check failed: {exc}") from exc
    if vault is not None:
        for source in sources:
            if not source:
                continue
            ref = source.strip().replace("\\", "/")
            key = _source_key(ref)
            if key in hidden:
                continue
            # Resolve a bare note id via its indexed file, but always require a
            # usable file for a path, including one that has not been synced yet.
            if (key in note_ids and "/" not in ref and not ref.lower().endswith(".md")
                    and not Path(ref).anchor and not os.path.lexists(root / ref)):
                continue
            if not live(ref):
                hidden.add(key)
    return hidden


def _check_source_trust(state: Path, source: str, *, vault=None) -> None:
    if source and _hidden_sources(state, [source], vault=vault):
        raise ValueError("learning source is unavailable, private or untrusted")


def stage_candidate(state: Path, session: str, candidate: str, source: str = "", scope: str = "global",
                    *, deduplicate: bool = False, vault: Path | None = None) -> dict:
    """Stage a learning candidate into learning-state.jsonl."""
    state = Path(state)
    source = str(source).strip()
    _check_source_trust(state, source, vault=vault)

    cand_text = str(candidate).strip()
    if not cand_text:
        raise ValueError("candidate text required")
    # Fail closed: a filter that cannot run (an invalid secret-patterns.txt) refuses the
    # candidate instead of storing it raw. Only the aggregate health counter is best effort.
    from beyin_v3_secrets import redact, record as record_redactions
    cand_text, count = redact(cand_text, state)
    norm_session = _normalize_session(session)
    scope = str(scope).strip() or "global"
    if deduplicate:
        cand_text = cand_text.replace("\r\n", "\n").replace("\r", "\n")
        identity = json.dumps(["checkpoint-learn", session, cand_text, source, scope], ensure_ascii=False)
    else:
        identity = f"{norm_session}:{time.time()}:{cand_text}"
    record_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    now = datetime.now(timezone.utc).isoformat()
    record = {
        "id": record_id,
        "created_at": now,
        "session": norm_session,
        "candidate": cand_text,
        "source": str(source).strip(),
        "scope": scope,
        "status": "candidate"
    }
    ledger = state / LEARNING_STATE_FILE
    result = _atomic_append(ledger, record, deduplicate=deduplicate)
    if count > 0 and not result.get("idempotent"):
        try:
            record_redactions(state, count)
        except Exception:
            pass
    return result


def _created_at(item: dict) -> float | None:
    try:
        return datetime.fromisoformat(item["created_at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


_HASHED_SESSION = _pattern(r"[0-9a-f]{24}")


def _matches_session(item: dict, target: str | None, *, include_cli_fallback: bool = False) -> bool:
    if target is None:
        return True
    session = item.get("session")
    if session == target or (include_cli_fallback and session == "cli"):
        return True
    if not isinstance(session, str) or not session or not _HASHED_SESSION.fullmatch(target):
        return False
    # Older rows kept invalid short keys. Normalize the exact stored spelling on read only.
    # Old trimming lost any padding; a valid stored key cannot be attributed to a padded ID.
    try:
        return _normalize_session(session) == target
    except UnicodeEncodeError:
        return False  # An escaped lone surrogate could not have been written by staging.


def list_candidates(state: Path, session: str | None = None, status: str = "candidate", scope: str | None = None,
                    since: float | None = None, *, strict: bool = False,
                    include_cli_fallback: bool = True, vault: Path | None = None) -> list[dict]:
    """Read learning candidates matching session, status, and scope.

    Explicit CLI reads opt into IO errors; hook callers remain best effort.

    `since` (epoch seconds) keeps only candidates staged at or after that moment. Hook
    callers additionally see recent unscoped "cli" candidates. An explicit session list
    disables that fallback so it matches the resolver's session boundary.
    """
    try:
        items = list(_iter_candidates(state, session, status, scope, since, strict=strict,
                                      include_cli_fallback=include_cli_fallback))
        if vault is None:
            return items
        items = [row for row in items if isinstance(row.get("source", ""), str)]
        sources = {row.get("source", "") for row in items}
        hidden = _hidden_sources(state, sources, vault=vault)
        return [row for row in items if not row.get("source") or _source_key(row["source"]) not in hidden]
    except _LedgerReadError as exc:
        # A failed read never returns the rows read before it.
        if strict:
            raise OSError('learning candidate listing failed') from exc.__cause__
        return []


class _LedgerReadError(OSError):
    pass


class _StartupBudgetExceeded(Exception):
    pass


@contextmanager
def _ledger_lines(ledger, max_bytes):
    if max_bytes is None:
        with open(ledger, "r", encoding="utf-8-sig") as handle:
            yield handle
        return
    with open(ledger, "rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise _StartupBudgetExceeded
    with io.StringIO(data.decode("utf-8-sig"), newline=None) as handle:
        yield handle


def _iter_candidates(state, session, status, scope, since, *, strict, include_cli_fallback,
                     max_bytes=None, first_only=False):
    """Yield the rows list_candidates returns, one at a time; a failed read raises _LedgerReadError."""
    ledger = Path(state) / LEARNING_STATE_FILE
    if strict:
        # is_file suppresses more IO errors on newer Python versions. Keep absent
        # and nonregular ledgers empty without hiding explicit read failures.
        try:
            regular = stat.S_ISREG(ledger.stat().st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return
        except OSError as exc:
            raise OSError('learning candidate listing failed') from exc
        if not regular:
            return
    elif not ledger.is_file():
        return
    target_sess = _normalize_session(session) if session else None
    # Legacy listing treats a whitespace-only session as unfiltered.
    if include_cli_fallback and session and str(session).isspace():
        target_sess = None
    try:
        with _ledger_lines(ledger, max_bytes) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    if not _matches_session(item, target_sess, include_cli_fallback=include_cli_fallback):
                        continue
                    if status and item.get("status") != status:
                        continue
                    if scope and item.get("scope") not in (scope, "global"):
                        continue
                    if since is not None:
                        created = _created_at(item)
                        if created is None or created < since:
                            continue
                except Exception:
                    continue
                if first_only:
                    # The Stop hook asks only whether a match exists. Still drain the stream:
                    # a late IO or UTF-8 failure must invalidate even the first matching row.
                    for _ in f:
                        pass
                    yield item
                    return
                yield item
    except (OSError, UnicodeDecodeError) as exc:
        raise _LedgerReadError('learning candidate listing failed') from exc


def open_candidates_summary(state: Path, *, max_bytes: int = 512 * 1024,
                            vault: Path | None = None) -> tuple[int | None, str | None] | None:
    """Count unsourced candidates exactly. A sourced opening can only suggest a live review.

    A full alias walk belongs to the explicit CLI, not SessionStart. (None, None)
    means a count and oldest date would risk describing hidden rows. A bare None
    means there is no safe hint or that the ledger exceeded its read budget.
    """
    count, oldest, refs = 0, None, set()
    try:
        for item in _iter_candidates(state, None, "candidate", None, None, strict=True,
                                     include_cli_fallback=False, max_bytes=max_bytes):
            source = item.get("source", "")
            if vault is not None and not isinstance(source, str):
                continue
            if vault is not None and source:
                if len(refs) < _OPENING_SOURCE_LIMIT:
                    refs.add(source)
                continue
            count += 1
            created = _created_at(item)
            if created is not None and (oldest is None or created < oldest):
                oldest = created
    except _StartupBudgetExceeded:
        return None
    if refs:
        if not count:
            hidden = _hidden_sources(state, refs, vault=vault, opening=True)
            if all(_source_key(ref) in hidden for ref in refs):
                return None
        return None, None
    if oldest is None:
        return count, None
    # A person reads it: the local day, as in daily/v3 (#149).
    from beyin_v3_projections import _local_zone, receipt_day
    return count, receipt_day(datetime.fromtimestamp(oldest, timezone.utc).isoformat(), _local_zone())


def has_candidates(state: Path, session: str | None = None, scope: str | None = None,
                   since: float | None = None, status: str | None = "candidate") -> bool:
    """True if active candidates exist for this session (or overall), staged at or after `since`."""
    try:
        # Exhaust the iterator so a close-time read failure also invalidates the answer.
        return bool(list(_iter_candidates(state, session, status, scope, since, strict=False,
                                          include_cli_fallback=True, first_only=True)))
    except _LedgerReadError:
        return False


def _resolution_match(line, target_session, source_keys, scope=None):
    try:
        item = json.loads(line)
    except (ValueError, TypeError):
        return None
    if (not isinstance(item, dict) or item.get("status") != "candidate"
            or not _matches_session(item, target_session)):
        return None
    if scope is not None and item.get("scope", "global") != scope:
        return None
    source = item.get("source")
    if source_keys is not None and (not isinstance(source, str) or _source_key(source) not in source_keys):
        return None
    return item


def _resolution_rows(lines, target_session, source_keys, scope, *, state, vault, automatic):
    """Choose visible rows under the writer lock, keeping unrelated ledger bytes out of memory."""
    groups, refs = {}, set()
    literal_only = target_session is not None and not _HASHED_SESSION.fullmatch(target_session)
    for position, line in enumerate(lines):
        # An unescaped JSON string must contain its decoded value verbatim.
        # A hashed target can also match an old row without the literal key.
        if literal_only and target_session not in line and "\\" not in line:
            continue
        item = _resolution_match(line, target_session, source_keys, scope)
        if item is None:
            continue
        source = item.get("source", "")
        if not isinstance(source, str):
            continue
        refs.add(source)
        # A receipt cites sources, not scopes. A shared source cannot choose
        # one project. Explicit requests already chose their precise boundary.
        owner = item.get("scope", "global") if automatic else "explicit"
        if not isinstance(owner, str) or not owner.strip():
            owner = None
        scopes = groups.setdefault(_source_key(source) if source else None, {})
        scopes.setdefault(owner, []).append(position)
    hidden = _hidden_sources(state, refs, vault=vault) if vault is not None else set()
    selected = []
    for source, scopes in groups.items():
        if source not in hidden and len(scopes) == 1 and None not in scopes:
            selected.extend(next(iter(scopes.values())))
    return selected


def resolve_candidates(state: Path, session: str | None = None, target_status: str = "distilled",
                       sources: list[str] | None = None, *, strict: bool = False, scope: str | None = None,
                       vault: Path | None = None) -> int:
    """Mark candidates distilled or discarded; explicit CLI requests opt into IO errors.

    A scope is exact here: a project decision cannot also resolve global rows.
    Without a scope, receipts update only sources with unambiguous ownership.
    """
    if scope is not None:
        scope = scope.strip()
        if not scope:
            raise ValueError('learning scope cannot be empty')
    ledger = Path(state) / LEARNING_STATE_FILE
    if strict:
        # is_file suppresses more IO errors on newer Python versions. An explicit
        # request must distinguish an absent/nonregular ledger from an unreadable one.
        try:
            regular = stat.S_ISREG(ledger.stat().st_mode)
        except (FileNotFoundError, NotADirectoryError):
            return 0
        except OSError as exc:
            raise OSError('learning candidate resolution failed') from exc
        if not regular:
            return 0
    elif not ledger.is_file():
        return 0
    count = 0
    target_session = _normalize_session(session) if session else None
    source_keys = {_source_key(source) for source in sources} if sources is not None else None
    try:
        with _ledger_lock(ledger.parent):
            with open(ledger, "r", encoding="utf-8-sig", newline="") as f:
                selected = _resolution_rows(f, target_session, source_keys, scope, state=state, vault=vault,
                                            automatic=not strict and source_keys is not None and scope is None)
                if not selected and not strict:
                    return 0  # Explicit CLI requests still probe writes on a miss.
                f.seek(0)
                records = list(f)
            for position in selected:
                item = _resolution_match(records[position], target_session, source_keys, scope)
                if item is None:
                    continue
                item["status"] = target_status
                item["resolved_at"] = datetime.now(timezone.utc).isoformat()
                try:
                    records[position] = json.dumps(item, ensure_ascii=False) + "\n"
                except (ValueError, TypeError):
                    continue  # Preserve a malformed entry verbatim.
                count += 1
            # Same byte-preserving resolver contract as the independent #493 fix.
            write_file(ledger, "".join(records).encode("utf-8"), mode=0o600)
    except (OSError, UnicodeDecodeError) as exc:
        if strict:
            # Exception messages can contain private paths or ledger contents.
            raise OSError('learning candidate resolution failed') from exc
        return 0
    return count
