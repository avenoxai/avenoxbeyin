"""Review receipt lessons and serialize learning candidates in state/learning-state.jsonl."""
from __future__ import annotations

from contextlib import closing, contextmanager, suppress
from datetime import datetime, timezone
import errno
import hashlib
import io
from itertools import islice
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import time
import unicodedata
try:
    from beyin_v3_files import sqlite_uri, write_file
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

LEARNING_STATE_FILE = "learning-state.jsonl"
LEARNING_LOCK_FILE = "learning-state.lock"

# An agent's declaration invites review. It never authorizes promotion to a preference.
# A receipt is an agent's account of work. A label is a reason for a review, never evidence
# that a claim is correct or permission to promote it to a user preference.
_LEARNING_LABEL = _pattern(
    r"^[\s*#_\-\u2022]*(?:öğrenilen(?:ler)?|ogrenilen(?:ler)?|kalici\s+(?:öğrenim|ogrenim)(?:ler)?|"
    r"ders(?:ler)?|learned|lessons?(?:\s+learned)?|learnings?)[\s*_]*[:\u2014\u2013=][\s*_]*(.*)$", re.I)
# Only a sentence boundary introduces an inline label. "Ders: matematik" needs its own line.
_INLINE_LABEL = _pattern(
    r"(?<=[.!?…;)\]\"”»`*])[ \t]+(?=[*_]{0,3}(?:Öğrenilen(?:ler)?|Ogrenilen(?:ler)?|Kal[ıi]c[ıi][ \t]+(?:öğrenim|ogrenim)(?:ler)?|"
    r"Learned|Lessons?[ \t]+learned)[*_]{0,3}:)")
# "yok, rutin iş" ends the answer, "yok, ama ..." and "No. 5" do not.
_NO_LEARNING = _pattern(
    r"(?:(?:kalici\s+)?(?:öğrenim|ogrenim|ders)(?:ler)?\s+)?"
    r"(?:yok(?:tur)?|hi[çc]\s+yok|hi[çc]biri|bulunmuyor|bulunmadi|none|nothing|no(?!\.\s+\d)|n/?a|-+)"
    r"[*_`]*(?:\s*\((?P<reason>[^()]*)\))?"
    r"(?:\s*(?P<end>[.!,;]|\s[-\u2013\u2014])\s++"
    r"(?!(?:ama|ancak|fakat|lakin|yine\s+de|yaln[ıi]z(?:ca)?|but|except|however)\b).*)?", re.I)
_REVIEW_LIMIT = 10
_REVIEW_RECEIPT_CHARS = 16 * 1024
_OPENING_SOURCE_LIMIT = 8
_OPENING_SOURCE_BYTES = 64 * 1024


def receipt_learning(summary):
    """Keep the original case and punctuation of lessons declared on the same line as a label."""
    if not isinstance(summary, str):
        return 'missing_label', ()
    if len(summary) > _REVIEW_RECEIPT_CHARS:
        return 'oversized', ()  # Never interpret a partial label or a clipped example.
    from beyin_v3_companion import _markdown_text, _visible
    standalone, inline = [], []
    summary = '\n'.join(unicodedata.normalize('NFC', summary).splitlines())
    for _, block in _markdown_text(summary):
        visible = _visible(block)[0] if any(mark in block for mark in ('`', '<', '](', '![')) else block
        for line, shown in zip(block.split('\n'), visible.split('\n')):
            standalone.append((line, shown))
            # Splitting the raw summary first would turn indented examples into prose.
            if line.lstrip().startswith('>'):
                continue
            # Keep punctuation such as a closing backtick, but require a visible label.
            cuts = [m for m in _INLINE_LABEL.finditer(line) if shown[m.end()] != '\x00']
            for index, cut in enumerate(cuts):
                end = cuts[index + 1].start() if index + 1 < len(cuts) else len(line)
                inline.append((line[cut.end():end], shown[cut.end():end]))
    primary = _declarations(standalone)
    if primary[1] or not inline:
        return primary
    fallback = _declarations(inline)
    return fallback if fallback[1] or primary[0] == 'missing_label' else primary


def _declarations(lines):
    lessons = []
    kinds = set()
    for line, shown in lines:
        match = _LEARNING_LABEL.match(shown)
        if not match:
            continue
        original = line[match.start(1):].strip()
        # Comments, emphasis and invisible formatting cannot turn "none" or a template into a lesson.
        content = re.sub(r'<!--.*?(?:-->|$)', '', original) if '<!--' in original else original
        content = ''.join(c for c in content if unicodedata.category(c) != 'Cf').strip(".!*_` ").strip()
        if not content or content.lower().startswith(('<one sentence>', '<tek cümle>')):
            kinds.add('empty_label')
        elif none := _NO_LEARNING.fullmatch(content):
            reason = (none['reason'] or '').strip() or none['end'] not in (None, '.', '!')
            kinds.add('none' if reason else 'bare_none')
        else:
            lessons.append(original)
    if lessons:
        return 'declared', tuple(lessons)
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
    """Recheck a recap row against the whole immutable source before suggesting anyone open it."""
    from beyin_v3 import _receipt_lf
    from beyin_v3_projections import _receipt_instant, render_receipt
    from beyin_v3_sync import parse
    from beyin_v3_writelog import _regular_bytes
    try:
        raw = _regular_bytes(Path(vault) / item['source'], _REVIEW_RECEIPT_CHARS * 4)
        content = _receipt_lf(raw.decode('utf-8'))
        if len(content) > _REVIEW_RECEIPT_CHARS:
            return False
        # Recap hides event ids and normalizes timestamps: take the source's own spelling when they match.
        meta, _ = parse(content)
        ident, stamp = meta['event_id'], meta['created_at']
        instant, client = _receipt_instant(stamp), meta.get('client')
        if (not isinstance(ident, str)
                or item['source'] != 'receipts/' + hashlib.sha256(ident.encode()).hexdigest() + '.md'
                or instant is None or instant != _receipt_instant(item['created_at'])
                or (item.get('client') or item.get('harness')) != (client or meta['harness'])):
            return False
        # Recap names even native harnesses as clients: the source's own two fields are the ones to render.
        event = dict(item, event_id=ident, created_at=stamp, harness=meta['harness'], client=client)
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

    Only exact declarations citing the same non-concept sources collapse, never paths across case or
    Unicode aliases. A later receipt citing a concept closes the older group in this view only.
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
    if submission_db is not None:  # the hook's event already passed these gates in latest_receipts
        from beyin_v3_projections import _hidden_ref_sources, protected_receipt_refs
        if (_hidden_ref_sources(submission_db, refs, vault)
                or event['event_id'] in protected_receipt_refs(submission_db, [event], vault)):
            return None
    if kind == 'declared' and any(_concept_ref(vault, ref) for ref in refs):
        return None
    return kind if _current_receipt(vault, dict(event, source=source)) else None


def opening_review(vault, state, source, event):
    """Only the gated latest receipt already selected by SessionStart. Never run a recap here."""
    return _review_kind(vault, state, source, event) == 'declared'


def _os_lock(handle, take):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if take else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB if take else fcntl.LOCK_UN)


@contextmanager
def _ledger_lock(state_dir: Path, timeout: float = 10.0, step: float = 0.05, *, lock_name=LEARNING_LOCK_FILE):
    """Serialize ledger writers. The lock file stays: without it a later process would lock a new inode."""
    lock_file = Path(state_dir) / lock_name
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    if lock_file.is_symlink():
        raise OSError("learning ledger lock must not be a symlink")
    handle = open(lock_file, "a+b", opener=lambda path, flags: os.open(path, flags, 0o600))
    with handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _os_lock(handle, True)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                    raise
                time.sleep(step)
        try:
            yield
        finally:
            with suppress(OSError):
                _os_lock(handle, False)


def _atomic_append(file_path: Path, record: dict, *, deduplicate: bool = False) -> dict:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    with _ledger_lock(file_path.parent):
        if deduplicate:
            with suppress(FileNotFoundError), file_path.open(encoding="utf-8-sig") as ledger:
                for previous in ledger:
                    existing = _ledger_record(previous)
                    if existing is not None and existing.get("id") == record["id"]:
                        return dict(existing, idempotent=True)
        with open(file_path, "a+b") as f:
            with suppress(OSError):  # A writable ledger in a private state folder may belong to another user.
                os.chmod(file_path, 0o600)
            if f.seek(0, os.SEEK_END):
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    line = b"\n" + line  # an interrupted write left no line end; keep both rows readable
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    return record


def _normalize_session(session: str | None) -> str:
    key = str(session or "cli")
    if re.fullmatch(r"[a-zA-Z0-9_-]{1,24}", key):
        return key
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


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


# A sync can certify that records and markdown_sources describe exactly the same id/path pairs.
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


# A tagged nonce also certifies that there are no supersedes edges.
_FLAT_MAP = b'flat-v1:'


def _current_map(db):
    """Even restoring stale metadata cannot revive a certificate after a private alias changed."""
    # The epoch lives outside metadata: restoring a stale metadata row cannot restore the claim of
    # equality after a private alias has changed.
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
    if not row:
        return None
    if len(row[0]) == 16:
        return 'directory'
    return 'independent' if row[0].startswith(_FLAT_MAP) else None


def remember_verified_map(db, records, indexed, *, independent):
    """Called under sync's writer lock after it has reconciled both tables."""
    guards = _map_guards(db)
    if not _MAP_TRIGGERS.items() <= guards.items():
        db.execute("DELETE FROM metadata WHERE key=?", (_MAP_KEY,))
        db.execute("DELETE FROM learning_map_epoch")
        for name, sql in _MAP_TRIGGERS.items():
            if name not in guards:
                db.execute(sql)
            elif guards[name] != sql:
                return
    elif _current_map(db) == ('independent' if independent else 'directory'):
        return
    # A None row is a signature hit with verified ownership; any deferred or conflicting write leaves
    # the shortcut off.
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
    import beyin_v3
    read = getattr(beyin_v3, 'stored_record', json.loads)  # an older core reads rows as they are
    with store._connect() as db:
        db.execute('BEGIN')
        if _verified_map(db) != 'independent':
            return None
        return [read(payload) for key in sorted(ids)
                for payload, in db.execute('SELECT payload FROM records WHERE id=?', (key,))]


def _verified_map(db):
    return _current_map(db) if _MAP_TRIGGERS.items() <= _map_guards(db).items() else None


def _source_rows(db, targets, opening_refs):
    """Use one snapshot for the proof, the directory and the selected payloads."""
    if opening_refs is not None:
        yield from db.execute("SELECT payload FROM records WHERE id IN (SELECT value FROM json_each(?)) "
                              "AND length(CAST(payload AS BLOB)) <= ?",
                              (json.dumps(sorted(opening_refs)), _OPENING_SOURCE_BYTES))
        return
    db.execute('BEGIN')
    if _verified_map(db):
        for key, source in db.execute('SELECT id,source FROM markdown_sources'):
            if _source_key(key) in targets or _source_key(source) in targets:
                yield from db.execute("SELECT payload FROM records WHERE id=?", (key,))
        return
    yield from db.execute('SELECT payload FROM records')


def _hidden_sources(state: Path, sources, *, vault=None, opening=False) -> set[str]:
    """Check every indexed alias and live file. Opening probes only exact ids and cannot authorize writes."""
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
            import sqlite3
            from beyin_v3 import _untrusted, effective_visibility
            uri = sqlite_uri(db_path.resolve())
            with closing(sqlite3.connect(uri, uri=True, timeout=0 if opening else 5)) as db:
                with closing(_source_rows(db, targets, sources if opening else None)) as rows:
                    for payload, in rows:
                        rec = json.loads(payload)
                        ident, source = rec.get("id"), rec.get("source")
                        matched = targets.intersection(_source_key(v) for v in (ident, source)
                                                       if isinstance(v, str) and v.strip())
                        if matched:
                            if (effective_visibility(rec) not in ("public", "internal") or _untrusted(rec)
                                    or (vault is not None and not live(source))):
                                hidden.update(matched)
                            elif vault is not None and isinstance(ident, str) and _source_key(ident) in matched:
                                # The id alone cannot authorize another file that now has that path.
                                verified = note_ids if _current_identity(root, rec) else hidden
                                verified.add(_source_key(ident))
                        del rec  # Release the decoded note before SQLite loads another.
        except ValueError:
            raise
        except Exception as exc:
            message = "learning source trust check failed" if vault is not None else f"trust check failed: {exc}"
            raise ValueError(message) from exc
    if vault is not None:
        for source in sources:
            if not source:
                continue
            ref = source.strip().replace("\\", "/")
            key = _source_key(ref)
            if key in hidden:
                continue
            # A bare note id was checked via its indexed file; a path always needs a usable file.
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
    # Fail closed: a filter that cannot run (an invalid secret-patterns.txt) refuses the candidate.
    from beyin_v3_secrets import redact, record as record_redactions
    cand_text, count = redact(cand_text, state)
    norm_session = _normalize_session(session)
    scope = str(scope).strip() or "global"
    if deduplicate:
        cand_text = cand_text.replace("\r\n", "\n").replace("\r", "\n")
        identity = json.dumps(["checkpoint-learn", session, cand_text, source, scope], ensure_ascii=False)
    else:
        identity = f"{norm_session}:{time.time()}:{cand_text}"
    record = {
        "id": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "session": norm_session,
        "candidate": cand_text,
        "source": source,
        "scope": scope,
        "status": "candidate"
    }
    result = _atomic_append(state / LEARNING_STATE_FILE, record, deduplicate=deduplicate)
    if count > 0 and not result.get("idempotent"):
        with suppress(Exception):  # only the health counter
            record_redactions(state, count)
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
    # Rows of older releases kept invalid short keys: normalize the exact stored spelling on read only.
    try:
        return _normalize_session(session) == target
    except UnicodeEncodeError:
        return False  # An escaped lone surrogate could not have been written by staging.


class _LedgerReadError(OSError):
    pass


def _has_ledger(ledger, strict, failure):
    """False for an absent or nonregular ledger; with `strict` an unreadable one is an error."""
    if not strict:
        return ledger.is_file()
    try:  # is_file suppresses more IO errors on newer Python versions
        return stat.S_ISREG(ledger.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise OSError(failure) from exc


def _session_lines(lines, target, fallback=False):
    """Skip clear session misses. Escaped strings and legacy session keys need full parsing."""
    if target is None or _HASHED_SESSION.fullmatch(target):
        return enumerate(lines)
    return ((i, line) for i, line in enumerate(lines)
            if target in line or "\\" in line or (fallback and "cli" in line))


def _matching_rows(lines, target=None, status="candidate", scope=None, since=None, fallback=False):
    """Ignore malformed rows, but never a failure reading the stream itself."""
    for _, line in _session_lines(lines, target, fallback):
        try:
            item = json.loads(line.strip())
            if not _matches_session(item, target, include_cli_fallback=fallback):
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
        yield item


def _read_candidates(state, session, status, scope, since, *, strict, fallback, first_only=False):
    ledger = Path(state) / LEARNING_STATE_FILE
    if not _has_ledger(ledger, strict, 'learning candidate listing failed'):
        return []
    # Legacy listing treats a whitespace-only session as unfiltered.
    target = _normalize_session(session) if session else None
    if fallback and session and str(session).isspace():
        target = None
    try:
        with open(ledger, encoding="utf-8-sig") as lines:
            matches = _matching_rows(lines, target, status, scope, since, fallback)
            if not first_only:
                return list(matches)
            result = list(islice(matches, 1))
            for _ in lines:  # A late IO or decoding error invalidates even the first match.
                pass
            return result
    except (OSError, UnicodeDecodeError) as exc:
        if strict:
            raise OSError('learning candidate listing failed') from exc
        return []


def list_candidates(state: Path, session: str | None = None, status: str = "candidate", scope: str | None = None,
                    since: float | None = None, *, strict: bool = False,
                    include_cli_fallback: bool = True, vault: Path | None = None) -> list[dict]:
    """Explicit CLI lists use strict IO and disable the hook's fallback to session "cli"."""
    items = _read_candidates(state, session, status, scope, since, strict=strict, fallback=include_cli_fallback)
    if vault is None:
        return items
    items = [row for row in items if isinstance(row.get("source", ""), str)]
    sources = {row.get("source", "") for row in items}
    hidden = _hidden_sources(state, sources, vault=vault)
    return [row for row in items if not row.get("source") or _source_key(row["source"]) not in hidden]


def has_candidates(state: Path, session: str | None = None, scope: str | None = None,
                   since: float | None = None, status: str | None = "candidate") -> bool:
    # To the end: a close-time read failure also invalidates the answer.
    return bool(_read_candidates(state, session, status, scope, since,
                                 strict=False, fallback=True, first_only=True))


def open_candidates_summary(state: Path, *, max_bytes: int = 512 * 1024,
                            vault: Path | None = None) -> tuple[int | None, str | None] | None:
    """SessionStart shows (count, oldest local day), a count-free hint (None, None), or nothing."""
    ledger = Path(state) / LEARNING_STATE_FILE
    if not _has_ledger(ledger, True, 'learning candidate listing failed'):
        return 0, None
    count, oldest, refs = 0, None, set()
    try:
        with open(ledger, encoding="utf-8-sig") as lines:
            if max_bytes is not None:
                data = lines.buffer.read(max_bytes + 1)
                if len(data) > max_bytes:
                    return None
                lines = io.StringIO(data.decode("utf-8-sig"), newline=None)
            for item in _matching_rows(lines):
                source = item.get("source", "")
                if vault is not None and source != "":
                    if isinstance(source, str) and len(refs) < _OPENING_SOURCE_LIMIT:
                        refs.add(source)
                    continue
                count += 1
                created = _created_at(item)
                if created is not None and (oldest is None or created < oldest):
                    oldest = created
    except (OSError, UnicodeDecodeError) as exc:
        raise _LedgerReadError('learning candidate listing failed') from exc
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


def _ledger_record(line):
    try:
        item = json.loads(line)
    except (ValueError, TypeError):
        return None
    return item if isinstance(item, dict) else None


def _resolution_match(line, target_session, source_keys, scope):
    item = _ledger_record(line)
    if item is None or item.get("status") != "candidate" or not _matches_session(item, target_session):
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
    for position, line in _session_lines(lines, target_session):
        item = _resolution_match(line, target_session, source_keys, scope)
        if item is None:
            continue
        source = item.get("source", "")
        if not isinstance(source, str):
            continue
        refs.add(source)
        # A receipt cites sources, not scopes: a source shared by two projects cannot choose one.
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
    """Resolve one exact scope: a project decision cannot also resolve global rows. Without a scope, receipts
    update only sources with unambiguous ownership."""
    if scope is not None:
        scope = scope.strip()
        if not scope:
            raise ValueError('learning scope cannot be empty')
    ledger = Path(state) / LEARNING_STATE_FILE
    if not _has_ledger(ledger, strict, 'learning candidate resolution failed'):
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
                records[position] = json.dumps(item, ensure_ascii=False) + "\n"
                count += 1
            write_file(ledger, "".join(records).encode("utf-8"), mode=0o600)
    except (OSError, UnicodeDecodeError) as exc:
        if strict:
            # Exception messages can contain private paths or ledger contents.
            raise OSError('learning candidate resolution failed') from exc
        return 0
    return count
