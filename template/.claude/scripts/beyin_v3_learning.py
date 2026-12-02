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
import stat
import time
import unicodedata

LEARNING_STATE_FILE = "learning-state.jsonl"
LEARNING_LOCK_FILE = "learning-state.lock"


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
    handle = open(lock_file, "a+b")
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


def _atomic_append(file_path: Path, record: dict, *, deduplicate: bool = False) -> dict:
    file_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with _ledger_lock(file_path.parent):
        if deduplicate:
            try:
                with file_path.open(encoding="utf-8") as ledger:
                    for previous in ledger:
                        try:
                            existing = json.loads(previous)
                        except ValueError:
                            continue
                        if isinstance(existing, dict) and existing.get("id") == record["id"]:
                            return dict(existing, idempotent=True)
            except FileNotFoundError:
                pass
        with open(file_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    return record


def _normalize_session(session: str | None) -> str:
    if not session or session == "cli":
        return "cli"
    session_str = str(session).strip()
    if len(session_str) > 24:
        return hashlib.sha256(session_str.encode("utf-8")).hexdigest()[:24]
    return session_str[:24]


def _source_key(source: str) -> str:
    """Compare source identities across Windows separators and Unicode filename forms."""
    return unicodedata.normalize("NFC", posixpath.normpath(source.strip().replace("\\", "/"))).casefold()


def _check_source_trust(state: Path, source: str) -> None:
    """Validate that source is not marked private or untrusted."""
    if not source:
        return
    db_path = Path(state) / "memory.sqlite3"
    if db_path.is_file():
        try:
            from contextlib import closing
            import sqlite3
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                # Learning is an explicit CLI write, not a hook hot path. Compare all own
                # identities so alternate path spelling cannot bypass private metadata.
                target = _source_key(source)
                rows = db.execute("SELECT payload FROM records").fetchall()
                for (payload,) in rows:
                    rec = json.loads(payload)
                    identities = (_source_key(value) for value in (rec.get("id"), rec.get("source"))
                                  if isinstance(value, str) and value.strip())
                    if target not in identities:
                        continue
                    from beyin_v3 import effective_visibility
                    if (effective_visibility(rec) not in ("public", "internal") or
                        rec.get("trust") == "untrusted" or
                        rec.get("trusted") is False or
                        rec.get("status") == "untrusted" or
                        rec.get("kind") == "untrusted"):
                        raise ValueError(f"source '{source}' is private or untrusted")
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(f"trust check failed: {e}")


def stage_candidate(state: Path, session: str, candidate: str, source: str = "", scope: str = "global",
                    *, deduplicate: bool = False) -> dict:
    """Stage a learning candidate into learning-state.jsonl."""
    state = Path(state)
    source = str(source).strip()
    _check_source_trust(state, source)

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


def _matches_session(item: dict, target: str | None, *, include_cli_fallback: bool = False) -> bool:
    if target is None:
        return True
    session = item.get("session")
    return session == target or (include_cli_fallback and session == "cli")


def list_candidates(state: Path, session: str | None = None, status: str = "candidate", scope: str | None = None,
                    since: float | None = None, *, strict: bool = False,
                    include_cli_fallback: bool = True) -> list[dict]:
    """Read learning candidates matching session, status, and scope.

    Explicit CLI reads opt into IO errors; hook callers remain best effort.

    `since` (epoch seconds) keeps only candidates staged at or after that moment. Hook
    callers additionally see recent unscoped "cli" candidates. An explicit session list
    disables that fallback so it matches the resolver's session boundary.
    """
    try:
        return list(_iter_candidates(state, session, status, scope, since, strict=strict,
                                     include_cli_fallback=include_cli_fallback))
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
        with open(ledger, "r", encoding="utf-8") as handle:
            yield handle
        return
    with open(ledger, "rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise _StartupBudgetExceeded
    with io.StringIO(data.decode("utf-8"), newline=None) as handle:
        yield handle


def _iter_candidates(state, session, status, scope, since, *, strict, include_cli_fallback, max_bytes=None):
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
    # Legacy callers treated a session that normalizes to empty as unfiltered.
    if include_cli_fallback and target_sess == "":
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
                yield item
    except OSError as exc:
        raise _LedgerReadError('learning candidate listing failed') from exc


def open_candidates_summary(state: Path, *, max_bytes: int = 512 * 1024) -> tuple[int, str | None] | None:
    """Return the count and oldest candidate date, or None if startup cannot read the full ledger within budget."""
    count, oldest = 0, None
    try:
        for item in _iter_candidates(state, None, "candidate", None, None, strict=True,
                                     include_cli_fallback=False, max_bytes=max_bytes):
            count += 1
            created = _created_at(item)
            if created is not None and (oldest is None or created < oldest):
                oldest = created
    except _StartupBudgetExceeded:
        return None
    return count, datetime.fromtimestamp(oldest, timezone.utc).date().isoformat() if oldest is not None else None


def has_candidates(state: Path, session: str | None = None, scope: str | None = None,
                   since: float | None = None, status: str | None = "candidate") -> bool:
    """True if active candidates exist for this session (or overall), staged at or after `since`."""
    return len(list_candidates(state, session=session, status=status, scope=scope, since=since)) > 0


def resolve_candidates(state: Path, session: str | None = None, target_status: str = "distilled",
                       sources: list[str] | None = None, *, strict: bool = False) -> int:
    """Mark candidates distilled or discarded; explicit CLI requests opt into IO errors.

    The default remains best effort for receipt bookkeeping and existing callers.
    """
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
    records = []
    count = 0
    target_session = _normalize_session(session) if session else None
    source_keys = {_source_key(source) for source in sources} if sources is not None else None
    try:
        with _ledger_lock(ledger.parent):
            with open(ledger, "r", encoding="utf-8", newline="") as f:
                for line in f:
                    try:
                        item = json.loads(line)
                        if not isinstance(item, dict):
                            records.append(line)
                            continue
                        matches = item.get("status") == "candidate" and _matches_session(item, target_session)
                        if source_keys is not None:
                            source = item.get("source")
                            matches = matches and isinstance(source, str) and _source_key(source) in source_keys
                        if matches:
                            item["status"] = target_status
                            item["resolved_at"] = datetime.now(timezone.utc).isoformat()
                            count += 1
                            records.append(json.dumps(item, ensure_ascii=False) + "\n")
                        else:
                            records.append(line)
                    except (ValueError, TypeError):
                        records.append(line)
            # Same byte-preserving resolver contract as the independent #493 fix.
            temp = ledger.parent / (ledger.name + ".tmp")
            with open(temp, "w", encoding="utf-8", newline="") as out:
                out.writelines(records)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, ledger)
    except OSError as exc:
        if strict:
            # Exception messages can contain private paths or ledger contents.
            raise OSError('learning candidate resolution failed') from exc
        return 0
    return count
