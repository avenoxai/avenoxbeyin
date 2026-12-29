"""Byte-preserving Markdown writes. Keep the lock in the vault across AppData redirects."""
from collections import Counter
from contextlib import contextmanager, ExitStack, suppress
import hashlib
import base64
import errno
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import time
import unicodedata
import uuid
try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, *, before_replace=None, **_):
        from beyin_v3_update import atomic
        if before_replace is not None:
            before_replace(path)
        atomic(path, data)
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

LOCAL_DIRECTORY = '.beyin-note-write'
_HELD_LOCKS = threading.local()
# After pruning, the expected hash or source-exists check still guards a late retry.
IDEMPOTENCY_MAX_RECORDS = 256
IDEMPOTENCY_MAX_AGE = 7 * 24 * 3600
_IDEMPOTENCY_KEY = _pattern(r'[A-Za-z0-9_-]{1,128}')
_IDEMPOTENCY_RECORD = _pattern(r'[0-9a-f]{64}\.json')
_IDEMPOTENCY_TEMPORARY = _pattern(r'\.beyin-[0-9a-f]{8}|\.idempotency-[^/\\]*\.tmp')  # the second: older releases


class NoteConflict(Exception):
    pass


class NotePartialWrite(NoteConflict):
    """Replacement completed; the caller must not assume the source is unchanged."""
    def __init__(self, details, cause):
        super().__init__('source written but verification failed after replace (' +
                         type(cause).__name__ + '); reread source and run sync before retrying')
        self.write_occurred = True
        self.details = dict(details, write_occurred=True, cause=type(cause).__name__)


class Utf8InputError(UnicodeError):
    """Rejected before writing, including lone surrogates and CESU-8."""


# A CESU-8 pair takes six escaped bytes. No diagnostic needs the rest of a bad stream.
_SURROGATE = _pattern('[\udc80-\udcff]{1,6}|[\ud800-\udfff]')


def _encoded_surrogate(raw, at, first, last):
    if (len(raw) >= at + 3 and raw[at] == 0xED and first <= raw[at + 1] <= last
            and 0x80 <= raw[at + 2] <= 0xBF):
        return 0xD000 | ((raw[at + 1] & 0x3F) << 6) | (raw[at + 2] & 0x3F)
    return 0


def _pair(high, low):
    return 0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00)


def _byte_problem(raw, start, where):
    first = _encoded_surrogate(raw, start, 0xA0, 0xBF)
    if first:
        low = _encoded_surrogate(raw, start + 3, 0xB0, 0xBF) if first < 0xDC00 else 0
        if low:
            return 'CESU-8 encoded U+%X (surrogate pair U+%04X U+%04X) at %s' % (
                _pair(first, low), first, low, where)
        return 'encoded lone surrogate U+%04X at %s' % (first, where)
    return 'invalid UTF-8 sequence starting with byte 0x%02X at %s' % (raw[start], where)


def utf8_problem(raw, start):
    return _byte_problem(raw, start, 'byte %d' % start)


def decode_utf8(raw, what='source'):
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise Utf8InputError(what + ' is not valid UTF-8: ' + utf8_problem(raw, exc.start) +
                             '; it was left unchanged, re-save it as standard UTF-8 '
                             '(lone surrogates and CESU-8 are rejected)') from exc


def require_utf8_text(value, what, *, allow_nul=False):
    """Reject NUL and surrogates, including undecodable bytes from POSIX argv and streams."""
    if not isinstance(value, str):
        return value
    match = _SURROGATE.search(value)
    if match is None:
        if not allow_nul and '\x00' in value:
            raise ValueError(what + ' cannot contain NUL byte (U+0000 at character %d); '
                             'nothing was written' % value.index('\x00'))
        return value
    at = match.start()
    where = 'character %d' % at
    first = ord(value[at])
    second = ord(value[at + 1]) if at + 1 < len(value) else 0
    if 0xD800 <= first <= 0xDBFF and 0xDC00 <= second <= 0xDFFF:
        problem = 'CESU-8/UTF-16 surrogate pair U+%04X U+%04X instead of U+%X at %s' % (
            first, second, _pair(first, second), where)
    else:
        problem = 'unpaired surrogate U+%04X at %s' % (first, where)
        if 0xDC80 <= first <= 0xDCFF:
            escaped = match[0].encode('utf-8', 'surrogateescape')
            if _encoded_surrogate(escaped, 0, 0xA0, 0xBF):
                problem = _byte_problem(escaped, 0, where) + ' (undecodable input bytes)'
            else:
                problem += ' (undecodable input byte 0x%02X)' % escaped[0]
    raise Utf8InputError(what + ' is not valid UTF-8: ' + problem +
                         '; nothing was written, send standard UTF-8 '
                         '(lone surrogates and CESU-8 are rejected)')


def require_utf8_values(value, what):
    if isinstance(value, dict):
        for key, item in value.items():
            require_utf8_text(key, what + ' key')
            require_utf8_values(item, what + '.' + key if isinstance(key, str) else what)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            require_utf8_values(item, '%s[%d]' % (what, index))
    else:
        require_utf8_text(value, what)
    return value


def _require_request_text(request):
    require_utf8_text(request.get('content'), 'content')
    require_utf8_text(request.get('text'), 'text')
    require_utf8_values(request.get('evidence_refs'), 'evidence_refs')
    edits = request.get('edits')
    if isinstance(edits, list):
        for index, edit in enumerate(edits):
            if isinstance(edit, dict):
                for key in ('old', 'new'):
                    require_utf8_text(edit.get(key), 'edits[%d].%s' % (index, key), allow_nul=(key == 'old'))


def _unlinked(path):
    """Also reject junctions on Python 3.11, which has no Path.is_junction()."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
        raise ValueError('symlink or junction path rejected')
    return info


def read_json(path):
    """JSON from a file somebody may have saved with a BOM (Notepad, PowerShell 5.1); never through a link."""
    _unlinked(path)
    return json.loads(path.read_text(encoding='utf-8-sig'))


# A new name must be one that Windows, macOS and Linux can all store, so the vault can move between
# them. 255 UTF-8 bytes is the smallest per-name limit (ext4); the whole source stays under half of
# macOS' 1024-byte path limit, leaving room for the vault folder.
MAX_NAME_BYTES = 255
MAX_SOURCE_BYTES = 512
_RESERVED = _pattern(r'[\x00-\x1f\x7f<>:"|?*]')
# Windows ignores spaces before an extension and accepts superscript device digits.
_DEVICE = _pattern(r'(?i)con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³⁰⁴-⁹]')


def validate_source_name(source):
    _source_name(source, creating=True)


def _source_name(source, *, creating, root=None):
    # Windows drops trailing dots and spaces. Elsewhere allow them only on existing paths.
    if not isinstance(source, str) or not source or '\\' in source or (':' in source and not creating):
        raise ValueError('use a vault-relative Markdown path with / separators')
    require_utf8_text(source, 'source')
    parts = source.split('/')
    if creating:
        _portable_name(source, parts)
    if any(not part or part.startswith('.') for part in parts) or (
            any(part.endswith((' ', '.')) for part in parts) and
            (os.name == 'nt' or root is None or not os.path.lexists(root / source))):
        raise ValueError('only visible vault-relative sources are supported')
    if not creating and any(re.fullmatch(r'(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part)
                            for part in parts):
        raise ValueError('device paths are not sources')


def _portable_name(source, parts):
    size = len(source.encode('utf-8'))
    for part in parts:
        if not part or part in ('.', '..'):
            continue  # reported by the shared visible-path check
        reserved = sorted(set(_RESERVED.findall(part)))
        if reserved:
            raise ValueError('source name %r has characters Windows cannot store (%s); choose another name'
                             % (part, ' '.join(repr(character)[1:-1] for character in reserved)))
        if part.endswith((' ', '.')):
            raise ValueError('source name %r ends with a dot or space, which Windows drops; choose another name'
                             % part)
        if _DEVICE.fullmatch(part.partition('.')[0].rstrip(' ')):
            raise ValueError('source name %r is a reserved Windows device name (CON, PRN, AUX, NUL, COM0-9, '
                             'LPT0-9); device paths are not sources' % part)
        if len(part.encode('utf-8')) > MAX_NAME_BYTES:
            raise ValueError('source name is %d UTF-8 bytes; each folder or file name may be at most %d'
                             % (len(part.encode('utf-8')), MAX_NAME_BYTES))
    if size > MAX_SOURCE_BYTES:
        raise ValueError('source path is %d UTF-8 bytes; a new source may be at most %d' % (size, MAX_SOURCE_BYTES))


def refuse_unicode_alias(root, source):
    """Prevent two spellings that collide on a normalization-insensitive volume."""
    cursor, parts = Path(root), source.split('/')
    for index, part in enumerate(parts):
        try:
            names = os.listdir(cursor)
        except OSError:
            return  # nothing below exists yet; the writer reports any other failure itself
        if part in names:
            cursor = cursor / part
            continue
        key = unicodedata.normalize('NFC', part)
        existing = next((name for name in names if unicodedata.normalize('NFC', name) == key), None)
        if existing is not None:
            raise ValueError('%r already exists in another Unicode form (NFC/NFD) of the same name; '
                             'use the existing spelling' % '/'.join(parts[:index] + [existing]))
        return


# What to run instead, by the kind of managed file. The text never names the file.
_MANAGED = {
    'task': 'task-create or task-update writes a task; no command reads one, so open the file itself',
    'receipt': 'receipt writes a new one and an existing one is never edited; recap lists them, or open the file itself',
    'view': 'sync writes this view from the receipts; recap lists the same receipts, or open the file itself',
    'generated': 'the command that generated this file writes it again; to read it, open the file itself',
}


def _managed_source(kind):
    return ValueError('managed source; use the dedicated V3 command: ' + _MANAGED[kind])


def _checked_source(engine, source):
    from beyin_v3_sync import _refuse_configuration_source
    _source_name(source, creating=False, root=engine.root)
    folded = source.casefold().split('/')
    if Path(source).suffix.lower() != '.md':
        raise ValueError('only Markdown sources are supported')
    if folded[0] in ('tasks', 'receipts'):
        raise _managed_source(folded[0][:-1])
    if folded[:2] in (['daily', 'v3'], ['knowledge', 'v3']):
        raise _managed_source('view')
    _refuse_configuration_source(source)
    from beyin_v3 import sensitive_source
    if sensitive_source(source):
        raise ValueError('source is under a sensitive directory excluded from the memory index')
    path = engine._path(source)
    # Sync follows a junction that stays inside the vault; a cooperative writer is stricter
    # and never writes through any link or reparse point between the vault and the note.
    cursor = path
    while cursor != engine.root and cursor != cursor.parent:
        _unlinked(cursor)
        cursor = cursor.parent
    return path


def source_path(engine, source):
    """Resolve aliases by file identity. Recheck the stored spelling against all exclusions."""
    path = _checked_source(engine, source)
    if not os.path.lexists(path):
        with suppress(ValueError):  # the store also finds a name in the other Unicode form
            path = engine.root / engine.store._source(source)
    cursor = engine.root
    info = None
    for part in path.relative_to(engine.root).parts:
        parent, cursor = cursor, cursor / part
        info = _unlinked(cursor)
        if info is None:
            continue
        names = os.listdir(parent)
        if part in names:
            continue
        matches = [name for name in names if os.path.samestat(info, (parent / name).lstat())]
        if len(matches) != 1:
            raise ValueError('ambiguous source alias; use the stored path spelling')
        cursor = parent / matches[0]
    # A note is a regular file: never read, stage or replace a pipe, socket, device or folder.
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise ValueError('source is not a regular file')
    return _checked_source(engine, cursor.relative_to(engine.root).as_posix())


def _fsync_parent(path):
    # Windows has no directory fsync here, nor do some network and FUSE drives. Another failure on POSIX is raised:
    # the write is unverified.
    if os.name != 'nt':
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        except OSError as exc:
            if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise
        finally:
            os.close(directory)


def _human(text):
    from beyin_v3_sync import parse
    metadata, _ = parse(text)
    kind = str(metadata.get('kind', '')).casefold()
    if kind in ('task', 'receipt', 'receipt-index') or metadata.get('generated'):
        raise _managed_source({'receipt-index': 'view'}.get(kind, kind if kind in _MANAGED else 'generated'))
    return metadata


def _refuse_tracked_view(engine, source):
    # The projection tables still identify a generated view if its header was removed.
    with engine.store._connect() as db:
        for table in ('receipt_views', 'receipt_flat_views'):
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not exists:
                continue
            for view, in db.execute(f'SELECT path FROM {table} WHERE path=? COLLATE NOCASE', (source,)):
                with suppress(OSError):  # One of the two names may be missing.
                    if view == source or os.path.samefile(engine.root / view, engine.root / source):
                        raise _managed_source('view')


def _bytes(path):
    """Read a regular note or return None for a missing path. Never block on a pipe."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('source is not a regular file')
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) |
             getattr(os, 'O_NONBLOCK', 0))
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError('symlink or junction path rejected') from None
        raise
    with os.fdopen(fd, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('source is not a regular file')
        return handle.read()


def locked(engine, timeout=15):
    return vault_locked(engine.root, timeout=timeout)


def _file_lock(handle, *, shared=False, release=False):
    # Windows can lock byte zero beyond EOF. A sentinel write races the holder.
    handle.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN if release else mode | fcntl.LOCK_NB)


@contextmanager
def vault_locked(vault, timeout=15, *, shared=False):
    """Lock before companion and DB. Recovery holding the DB must use timeout=0."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ValueError('timeout must be a number')
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError('timeout must be finite and non-negative')
    vault = Path(vault).resolve()
    # Reuse only this thread's writer lock. A forked child must take its own.
    held = _HELD_LOCKS.__dict__.setdefault('held', {})
    key = (os.getpid(), os.path.normcase(str(vault)))
    if key in held:
        yield held[key]
        return
    folder = vault / LOCAL_DIRECTORY
    _unlinked(folder)
    if not shared:
        folder.mkdir(exist_ok=True, mode=0o700)
        ignore = folder / '.gitignore'
        info = _unlinked(ignore)
        # An empty one is left by a writer killed before its line reached the disk.
        if info is None or (stat.S_ISREG(info.st_mode) and not info.st_size):
            write_file(ignore, b'*\n')
    lock = folder / 'writer.lock'
    deadline = time.monotonic() + timeout
    while True:
        _unlinked(lock)
        with lock.open('rb' if shared else 'a+b') as handle:
            while True:
                try:
                    _file_lock(handle, shared=shared)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise NoteConflict('writer busy; reread the source and retry') from exc
                    time.sleep(0.05)

            stale = True
            with suppress(OSError):
                opened = os.fstat(handle.fileno())
                current = _unlinked(lock)
                stale = current is None or not os.path.samestat(opened, current)

            if stale:
                _file_lock(handle, release=True)
                if time.monotonic() >= deadline:
                    raise NoteConflict('writer busy; reread the source and retry')
                time.sleep(0.05)
                continue

            try:
                if not shared:  # a shared hold never stands in for the writer's lock
                    held[key] = folder
                yield folder
                return
            finally:
                held.pop(key, None)
                _file_lock(handle, release=True)


def _enter_read_lock(stack, engine):
    """In a read-only sandbox try the existing shared lock, then rely on atomic publication."""
    try:
        stack.enter_context(locked(engine))
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES, errno.EROFS):
            raise
        try:
            stack.enter_context(vault_locked(engine.root, shared=True))
        except (FileNotFoundError, PermissionError):
            return False
    return True


def read(engine, source):
    from beyin_v3_sync import _hash
    source_path(engine, source)
    with ExitStack() as stack:
        waited = _enter_read_lock(stack, engine)
        path = source_path(engine, source)
        source = path.relative_to(engine.root).as_posix()
        _refuse_tracked_view(engine, source)
        raw = _bytes(path)
        if raw == b'' and not waited:
            time.sleep(0.2)  # Without hard links a new note's name is reserved empty for a moment.
            raw = _bytes(path)
        text = decode_utf8(raw) if raw is not None else None
        if text is not None:
            _human(text)
    return {'source': source, 'exists': raw is not None,
            'sha256': _hash(raw) if raw is not None else None, 'content': text}


def apply(engine, request, *, finalize=None):
    committed = {}
    try:
        return _apply(engine, request, committed, finalize)
    except Exception as exc:
        # Any failure after the replace, lock release included, must say that the note was written.
        if committed:
            raise NotePartialWrite(committed, exc) from exc
        raise


def check_idempotency_key(key):
    if key is None:
        return None
    if not isinstance(key, str) or not _IDEMPOTENCY_KEY.fullmatch(key):
        raise ValueError('idempotency_key must be 1-128 ASCII letters, digits, _ or -')
    return key


def evidence_refs(engine, refs, own_source=None, existing=True):
    """Reject sensitive evidence even when only canonicalizing paths for a retry."""
    if refs is None:
        return []
    if not isinstance(refs, list) or not all(isinstance(ref, str) and ref.strip() for ref in refs):
        raise ValueError('evidence_refs must be a list of source paths')
    from beyin_v3 import sensitive_source
    own = None
    if existing and own_source is not None:
        own = engine._source_identity(engine._path(own_source))
    canonical, seen = [], set()
    for ref in refs:
        try:
            path = engine._path(ref, existing=existing)
        except ValueError:
            raise ValueError('evidence ref must be an existing vault source') from None
        relative = path.relative_to(engine.root).as_posix()
        if sensitive_source(relative):
            raise ValueError('evidence ref is under a sensitive directory excluded from the memory index')
        if existing:
            identity = engine._source_identity(path)
            if identity in seen:
                raise ValueError('evidence_refs must not repeat a source')
            if own is not None and identity == own:
                raise ValueError('evidence ref cannot be the note source itself')
            seen.add(identity)
        canonical.append(relative)
    return canonical


def _index_excluded(engine, source):
    import beyin_v3_sync
    # Yakala's file copies stay out of the index too. Older releases have no such rule (interrupted update).
    captured = getattr(beyin_v3_sync, '_captured_files', None)
    if captured and any(captured(engine.root / parent) for parent in Path(source).parents[:-1]):
        return True
    from beyin_v3_index import exclusions as index_exclusions, path_excluded, root_keys
    excluded_keys, report = index_exclusions(engine.state, engine.root)
    return path_excluded(source, excluded_keys, root_keys(report))


def _idempotency_path(folder, key):
    directory = folder / 'idempotency'
    _unlinked(directory)
    directory.mkdir(exist_ok=True, mode=0o700)
    _unlinked(directory)
    # A digest: a case-insensitive volume would merge keys that differ only in case.
    path = directory / (hashlib.sha256(key.encode('ascii')).hexdigest() + '.json')
    _unlinked(path)
    return path


def _request_digest(request):
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def _save_idempotency(path, details, fingerprint):
    def unlinked(_=None):
        _unlinked(path.parent)
        _unlinked(path)
    unlinked()
    write_file(path, json.dumps(dict(details, request_sha256=fingerprint), ensure_ascii=False).encode('utf-8'),
               before_replace=unlinked)


def _prune_idempotency(directory, keep):
    """Best effort. Pruning must never fail the write it follows."""
    now = time.time()
    records = []
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        record = _IDEMPOTENCY_RECORD.fullmatch(name)
        if not record and not _IDEMPOTENCY_TEMPORARY.fullmatch(name):
            continue
        with suppress(OSError):
            info = os.lstat(directory / name)
            if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
                continue
            if not record:
                os.unlink(directory / name)
            elif name != keep.name:
                records.append((info.st_mtime, name))
    records.sort(reverse=True)
    for position, (modified, name) in enumerate(records):
        if position >= IDEMPOTENCY_MAX_RECORDS - 1 or now - modified > IDEMPOTENCY_MAX_AGE:
            with suppress(OSError):
                os.unlink(directory / name)


def _journal_idempotency(path, details, fingerprint, state):
    _save_idempotency(path, dict(details, state=state), fingerprint)
    _prune_idempotency(path.parent, path)


def _seal_idempotency(path, details, fingerprint, output):
    # A pending journal can still replay matching bytes after a verified write.
    try:
        _save_idempotency(path, dict(details, state='committed'), fingerprint)
    except (OSError, ValueError):
        output['idempotency_journal'] = 'pending'


def _finalize_write(finalize, details, path, fingerprint):
    if finalize is None:
        return

    def checkpoint(written):
        # The homepage refresh wrote this source again; an interruption after it can still be replayed.
        if written['source'] == details['source']:
            details['sha256'] = written['sha256']
            if path:
                _journal_idempotency(path, details, fingerprint, 'pending')

    finalize(details, checkpoint)


def _replay_idempotency(engine, path, source, fingerprint, source_path, refs=(), finalize=None):
    from beyin_v3_sync import _hash
    raw = _bytes(path)
    if raw is None:
        return None
    try:
        saved = json.loads(raw.decode('utf-8'))
    except ValueError:
        saved = None
    if (not isinstance(saved, dict) or saved.get('state') not in ('pending', 'committed') or
            not isinstance(saved.get('sha256'), str)):
        raise ValueError('idempotency record unreadable; use a new idempotency_key')
    if saved.get('source') != source:
        raise ValueError('idempotency_key already used for a different source')
    if saved.get('request_sha256') != fingerprint:
        raise ValueError('idempotency_key already used for a different request')
    current = _bytes(source_path)
    if current is None or _hash(current) != saved['sha256']:
        if saved['state'] == 'pending':
            return None  # Interrupted before replacement: the ordinary checks decide.
        # A completed request is never applied again, even if the source was reverted.
        raise NoteConflict('idempotency_key request already completed and the source changed since; '
                           'note-read again')
    answer = {k: v for k, v in saved.items() if k not in ('request_sha256', 'state')}
    if saved.get('status') == 'unchanged':
        return dict(answer, **({'evidence_refs': list(refs)} if refs else {}), idempotent=True)
    result = engine.sync()
    if _index_excluded(engine, source):
        verified = _bytes(source_path) == current
    else:
        row = _source_record(engine, source)
        verified = (not engine._source_issues(result, source) and _bytes(source_path) == current
                    and row and json.loads(row[0]).get('source_sha256') == saved['sha256'])
    if not verified:
        raise NoteConflict('idempotent source requires projection review')
    _finalize_write(finalize, answer, path, fingerprint)
    if saved['state'] != 'committed' or answer['sha256'] != saved['sha256']:
        _seal_idempotency(path, answer, fingerprint, answer)
    if refs:
        answer['evidence_refs'] = list(refs)
    answer['idempotent'] = True
    return answer


def _source_record(engine, source):
    with engine.store._connect() as db:
        return db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                          'WHERE m.source=?', (source,)).fetchone()


_ANCHOR_LINE_BREAK = r'(?:\r\n|(?<!\r)\n)'
_RULE_CHANGE_CONTEXT_BUDGET = 2 * 1024 * 1024


def _anchor_matches(text, old, crlf):
    """All spans including overlaps. In CRLF notes either line ending matches a whole break."""
    if old == text:
        # Avoid a quadratic lookahead for a repetitive whole-note replacement.
        return [(0, len(text))]
    if not crlf or '\n' not in old:
        found, start = [], text.find(old)
        while start >= 0:
            found.append((start, start + len(old)))
            start = text.find(old, start + 1)
        return found
    pattern = _ANCHOR_LINE_BREAK.join(re.escape(piece) for piece in re.split(r'\r?\n', old))
    return [match.span(1) for match in re.finditer('(?=(%s))' % pattern, text)]


def _replace_anchor(text, start, end, new, crlf):
    # A whole-note replacement states its exact bytes. Only partial edits inherit CRLF.
    if crlf and (start, end) != (0, len(text)):
        new = new.replace('\r\n', '\n').replace('\n', '\r\n')
    return text[:start] + new + text[end:]


def _rule_lines(text, *, body_only=False):
    from beyin_v3_companion import FENCE, RULE, item_line_fence
    from beyin_v3_sync import parse
    if not body_only:
        _, text = parse(text.removeprefix('\ufeff'))
    fence, lines = None, text.splitlines()
    in_item = item_line_fence(lines)
    for index, line in enumerate(lines):
        marker = None if fence is None and in_item(index) else FENCE.match(line)
        if marker:
            delimiter = marker.group(1)
            if fence is None:
                fence = delimiter
            elif delimiter.startswith(fence) and not line[marker.end():].strip():
                fence = None
        elif fence is None and len(line) <= 1000 and RULE.match(line):
            yield line.strip()


def _replaced_rules(original, edits, removed, added, *, in_context=False):
    """Match repeats against the original. For change reports replay edits in Markdown context."""
    crlf = '\r\n' in original
    text = original
    context_budget = _RULE_CHANGE_CONTEXT_BUDGET
    pairs = set()
    for edit in edits:
        old, new = edit['old'], edit['new']
        if not old or old == new:
            continue
        matches = _anchor_matches(text, old, crlf)
        if len(matches) != 1:
            continue
        start, end = matches[0]
        first = text.rfind('\n', 0, start) + 1
        last = text.find('\n', end)
        if last < 0:
            last = len(text)
        before = _edited_lines(text[first:last], first)
        after = _edited_lines(text[first:start] + new + text[end:last], first)
        gone, written = (before - after) & removed, (after - before) & added
        if in_context:
            previous, text = text, _replace_anchor(text, start, end, new, crlf)
            if not gone or not written:
                continue
            # Confirm the candidates as rules in context. A fenced copy can share their text.
            prefix = previous[:first].removeprefix('\ufeff')
            needs_prefix = prefix.lstrip().startswith('---') or any(
                marker in prefix for marker in ('```', '~~~', '<<<<<<<'))
            scope_start = 0 if needs_prefix else first
            before_scope = previous[scope_start:last]
            after_end = last + len(text) - len(previous)
            after_scope = text[scope_start:after_end]
            context_budget -= len(before_scope) + len(after_scope)
            if context_budget < 0:
                return set()  # Bound optional parsing under the writer lock.
            try:
                before_counts = Counter(_rule_lines(before_scope, body_only=bool(scope_start)))
                after_counts = Counter(_rule_lines(after_scope, body_only=bool(scope_start)))
            except ValueError:
                continue  # An intermediate edit may temporarily leave invalid frontmatter.
            gone = {line for line in gone if after_counts[line] < before_counts[line]}
            written = {line for line in written if after_counts[line] > before_counts[line]}
            if len(gone) != 1 or len(written) != 1:
                continue  # A block replacement does not establish individual pairs.
        pairs.update((old_line, new_line) for old_line in gone for new_line in written)
    return pairs


def _edited_lines(text, offset):
    if not offset:
        text = text.removeprefix('\ufeff')
    return set(map(str.strip, text.splitlines()))


def _rule_diagnostics(engine, source, original, updated, edits):
    old = Counter(_rule_lines(original))
    new = Counter(_rule_lines(updated))
    added = new - old
    if not added or len(old) > 1000 or sum(added.values()) > 20:
        return None, None
    removed = old.keys() - new.keys()
    try:
        pairs = _replaced_rules(original, edits, removed, added.keys()) if removed else ()
        similar = _similar_rule(engine, source, old, new, added, pairs)
    except Exception:
        similar = None  # A failed count update must not suppress the change report.
    change = None
    if removed:
        try:
            pairs = _replaced_rules(original, edits, removed, added.keys(), in_context=True)
            old_order = {line: i for i, line in enumerate(old)}
            new_order = {line: i for i, line in enumerate(new)}
            ordered = sorted(pairs, key=lambda pair: (old_order[pair[0]], new_order[pair[1]]))
            change = [{'old': gone, 'new': line} for gone, line in ordered]
        except Exception:
            pass
    if (similar or change) and engine._protect(original)[1]:
        return None, None  # Never echo a secret that the edit removed.
    return similar, change


def _similar_rule(engine, source, old, new, added, pairs):
    """Only exact repeats increase a count. A replacement may transfer it to the new wording."""
    from beyin_v3 import _tokens
    from beyin_v3_companion import rule_scopes, SCOPE_TAG
    from beyin_v3_writelog import connect_log, source_key

    def similarity(line, existing):
        if line == existing:
            return 1.0
        terms, old_terms = _tokens(SCOPE_TAG.sub('', line)), _tokens(SCOPE_TAG.sub('', existing))
        common = terms & old_terms
        if rule_scopes(line) != rule_scopes(existing) or len(common) < 2:
            return None
        score = len(common) / len(terms | old_terms)
        return score if score >= 1 / 3 else None

    repeats = [line for line in added if old[line]]
    scores = [(score, gone, line) for gone, line in pairs if (score := similarity(line, gone))]
    moves = {}
    for score, gone, line in sorted(scores, reverse=True):
        moves.setdefault(gone, (line, score))
    best = None
    for line in added:
        for existing in old:
            score = similarity(line, existing) if new[existing] else None
            if score and (best is None or score > best[0]):
                best = (score, existing, line)
    if not repeats and not moves and best is None:
        return
    source = source_key(source)
    count_of = 'SELECT count FROM repeated_rules WHERE source=? AND rule=?'
    hint = None
    with connect_log(engine.store, write=True) as db:
        db.execute('CREATE TABLE IF NOT EXISTS repeated_rules '
                   '(source TEXT, rule TEXT, count INTEGER, last_at REAL, PRIMARY KEY(source, rule))')
        for line in repeats:
            db.execute('INSERT INTO repeated_rules VALUES (?,?,2,?) ON CONFLICT(source,rule) '
                       'DO UPDATE SET count=count+1,last_at=excluded.last_at',
                       (source, hashlib.sha256(line.encode()).hexdigest(), time.time()))
        for gone, (line, score) in moves.items():
            old_key = hashlib.sha256(gone.encode()).hexdigest()
            row = db.execute(count_of, (source, old_key)).fetchone()
            if row is None:
                continue  # nothing stored to move
            key = hashlib.sha256(line.encode()).hexdigest()
            db.execute('DELETE FROM repeated_rules WHERE source=? AND rule=?', (source, old_key))
            db.execute('INSERT INTO repeated_rules VALUES (?,?,?,?) ON CONFLICT(source,rule) '
                       'DO UPDATE SET count=max(count,excluded.count),last_at=excluded.last_at',
                       (source, key, row[0], time.time()))
            count, = db.execute(count_of, (source, key)).fetchone()
            if hint is None or score > hint['similarity']:
                hint = {'existing': gone, 'similarity': round(score, 3), 'count': count,
                        'suggestion': 'Eski satır bu düzenlemede değiştirildi; tekrar sayısı yeni yazıma taşındı.'}
        if hint is None and best is not None:
            score, existing, line = best
            row = db.execute(count_of, (source, hashlib.sha256(existing.encode()).hexdigest())).fetchone()
            hint = {'existing': existing, 'similarity': round(score, 3), 'count': row[0] if row else 1,
                    'suggestion': ('Aynı kural yeniden yazıldı; tekrar sayısı arttı.' if existing == line else
                                   'Benzer bir kural var; sayı değişmedi. Yeni kural eskisini tersine '
                                   'çeviriyorsa eskisini aynı düzenlemede yeni yazımla değiştirin; aynı '
                                   'kuralın tekrarıysa ikisini birleştirin; ikisi de geçerliyse ikisini bırakın.')}
    return hint


def repeated_rules(store, vault, state, *, with_evidence=False):
    from beyin_v3_recap import source_filter
    from beyin_v3_writelog import authorized, connect_log
    with connect_log(store) as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='repeated_rules'").fetchone():
            return []
        rows = db.execute('SELECT source, rule, count, last_at FROM repeated_rules ORDER BY count DESC, source, rule').fetchall()
    if not rows:
        return []
    screen = True  # unreadable settings never disable screening
    with suppress(OSError, ValueError):
        from beyin_v3_preferences import read as read_preferences
        screen = read_preferences(vault)['secret_filter']
    redact = None
    if screen:
        try:
            from beyin_v3_secrets import redact
            redact('', state)  # a damaged secret-patterns.txt fails closed before emitting any line
        except (ImportError, OSError, ValueError):
            return []
    allowed = source_filter(vault, state)
    keys = {source for source, _, _, _ in rows}
    visible = authorized(store, vault, keys, 'internal')
    by_source = {}
    matched = []
    for source_hash, key, count, last_at in rows:
        record = visible.get(source_hash)
        if not record:
            continue
        source = record[0]
        if source not in by_source:
            lines = {}
            if Path(source).name == 'Kurallar.md' and allowed(source):
                raw = (Path(vault) / source).read_bytes()
                if hashlib.sha256(raw).hexdigest() == record[2]:
                    for line in _rule_lines(decode_utf8(raw)):
                        lines[hashlib.sha256(line.encode()).hexdigest()] = line
            by_source[source] = lines
        if key in by_source[source]:
            line = by_source[source][key]
            if redact is not None:
                line = redact(line, state, preserve_status=True)[0]
            entry = {'line': line, 'count': count}
            if with_evidence:
                entry.update(source=source, last_at=last_at)
            matched.append(entry)
    return matched


def _header_secret(engine, before, fields):
    """True when this request writes a secret the text scan cannot see: a list under `parola`, or a recovery
    phrase with one word per key. A secret the header held before is no reason to refuse."""
    if fields == before:
        return False

    def values(field):
        if field == ['REDACTED']:  # YAML reads the filter's unquoted [REDACTED] as a one-item list.
            return ['[REDACTED]']
        items = field.values() if isinstance(field, dict) else field if isinstance(field, list) else None
        return [field] if items is None else [value for item in items for value in values(item)]

    def hidden(fields):
        masked = engine._protect_metadata(fields)[0]
        return {word for value, shown in zip(values(fields), values(masked)) if value != shown
                for word in set(str(value).split()) - set(str(shown).split()) or {value}}

    policy = engine.secret_policy
    try:
        if policy == 'refuse':
            engine.secret_policy = 'mask'  # it would refuse an old secret too, before the comparison
        return bool(hidden(fields) - hidden(before))
    finally:
        engine.secret_policy = policy


def _apply(engine, request, committed, finalize=None):
    from beyin_v3_sync import _check_source_size, _hash
    from beyin_v3_note_metadata import staged_note
    if not isinstance(request, dict):
        raise ValueError('note-edit request must be an object')
    source = request.get('source')
    source_path(engine, source)
    if 'expected_sha256' not in request and 'expected_source_hash' not in request:
        raise ValueError('expected_sha256 is required; use note-read first')
    if 'expected_sha256' in request and 'expected_source_hash' in request:
        if request['expected_sha256'] != request['expected_source_hash']:
            raise ValueError('expected_sha256 and expected_source_hash must match if both provided')
    expected = request.get('expected_source_hash', request.get('expected_sha256'))
    if expected is not None and (not isinstance(expected, str) or
                                 not re.fullmatch('[0-9a-f]{64}', expected)):
        raise ValueError('expected_sha256 must be a SHA-256 hex digest or null')
    _require_request_text(request)  # Before the lock: invalid text writes nothing at all.
    alias = request.get('text')
    body_value = request.get('content', alias)
    if 'content' in request and alias is not None and (type(body_value) is not type(alias) or body_value != alias):
        raise ValueError("provide either 'content' or 'text', not both with different values")
    has_body = 'content' in request or alias is not None
    idempotency_key = check_idempotency_key(request.get('idempotency_key'))
    refs = evidence_refs(engine, request.get('evidence_refs'), existing=False)
    with locked(engine) as folder:
        path = source_path(engine, source)  # Revalidate after waiting for the lock.
        source = path.relative_to(engine.root).as_posix()
        _refuse_tracked_view(engine, source)
        idempotency_file = None
        # Bind the key to the canonical request, so alias spellings cannot split a retry.
        canonical = dict(operation='note-edit', source=source, expected_sha256=expected, evidence_refs=refs)
        if has_body:
            canonical['content'] = body_value
        if 'edits' in request:
            canonical['edits'] = request['edits']
        fingerprint = _request_digest(canonical)
        if idempotency_key is not None:
            idempotency_file = _idempotency_path(folder, idempotency_key)
            replay = _replay_idempotency(engine, idempotency_file, source, fingerprint, path, refs, finalize)
            if replay is not None:
                return replay
        refs = evidence_refs(engine, refs, source)
        raw = _bytes(path)
        actual = _hash(raw) if raw is not None else None
        if actual != expected:
            raise NoteConflict('source changed; note-read again and rebuild the targeted edits')
        if raw is None:
            validate_source_name(source)
            refuse_unicode_alias(engine.root, source)
            if 'edits' in request or not has_body or not isinstance(body_value, str):
                raise ValueError('new source requires content (or text) and expected_sha256:null')
            before, text = {}, body_value
        else:
            if has_body:
                raise ValueError('existing source requires nonempty targeted edits, not '
                                 + ('content' if 'content' in request else 'text'))
            if 'edits' in request and not isinstance(request['edits'], list):
                raise ValueError('edits must be a list of {old, new} objects')
            if not request.get('edits'):
                raise ValueError('existing source requires nonempty targeted edits')
            original = text = decode_utf8(raw)
            before = _human(text)
            # Any CRLF makes new edit text CRLF, so a mixed note heals instead of mixing further. Read once,
            # before the first edit: an edit that brings a CRLF must not change how later ones match.
            crlf = '\r\n' in text
            for edit in request['edits']:
                if not isinstance(edit, dict):
                    raise ValueError('each edit must be an object')
                old, new = edit.get('old'), edit.get('new')
                empty_source_edit = raw == b'' and len(request['edits']) == 1 and old == ''
                if not isinstance(old, str) or (not old and not empty_source_edit) or not isinstance(new, str):
                    raise ValueError('each edit requires nonempty old and string new (fields: old, new)')
                matches = _anchor_matches(text, old, crlf)
                if not matches:
                    raise NoteConflict('edit anchor not found; must occur exactly once')
                if len(matches) > 1:
                    raise NoteConflict(f'edit anchor occurs {len(matches)} times; must occur exactly once')
                if new != old:  # An exact no-op leaves the matched bytes, line endings included.
                    start, end = matches[0]
                    text = _replace_anchor(text, start, end, new, crlf)
        fields = _human(text)  # Do not create a managed source or convert a human note into one.
        updated = text.encode('utf-8')  # Keeps BOM and untouched CRLF bytes exactly.
        if updated == raw:
            res = {'status': 'unchanged', 'source': source, 'sha256': actual}
            _finalize_write(finalize, res, idempotency_file, fingerprint)
            if idempotency_file:
                _journal_idempotency(idempotency_file, res, fingerprint, 'committed')
            if refs:
                res['evidence_refs'] = refs
            return res
        _check_source_size(len(updated))
        # A result that holds a secret is refused, not masked: only the exact requested bytes are written.
        if engine._protect(text)[1] or _header_secret(engine, before, fields):
            engine._refuse_or(text, text, 1)  # outside the vault: with that refusal's own words
            raise ValueError('secret_filter rejected note-edit content; remove secrets before retrying')
        if fields != before and not _index_excluded(engine, source):
            # As in note-create: a header sync refuses would leave the note out of the index and use the key up.
            # A header that was already so does not stop an edit of the text below it.
            engine._check_text_fields(text, fields)
            record = engine.store._validate({'id': 'md-' + _hash(source)[:24], **fields, 'text': text}, _written=False)
            try:
                json.dumps(record, ensure_ascii=False).encode('utf-8')
            except UnicodeEncodeError:
                raise ValueError('frontmatter holds a lone surrogate escape (such as \\ud800); '
                                 'write the intended character instead') from None
            record_id = fields.get('id')
            if record_id != before.get('id') and isinstance(record_id, str) and hasattr(engine, '_refuse_id_in_use'):
                with engine.store._connect() as db:
                    engine._refuse_id_in_use(db, source, record_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path = source_path(engine, source)
        with staged_note(path, updated, expected_exists=raw is not None) as publish:
            backup = None
            if raw is not None:
                backups = folder / 'backups'
                _unlinked(backups)
                backups.mkdir(exist_ok=True, mode=0o700)
                backup = backups / (uuid.uuid4().hex + '.json')
                backup_dict = {'source': source, 'sha256': actual,
                               'bytes_base64': base64.b64encode(raw).decode('ascii')}
                if refs:
                    backup_dict['evidence_refs'] = refs
                write_file(backup, json.dumps(backup_dict).encode('ascii'))
            path = source_path(engine, source)
            _refuse_tracked_view(engine, path.relative_to(engine.root).as_posix())
            if _bytes(path) != raw:
                raise NoteConflict('external edit detected before replace; source preserved')
            digest = _hash(updated)
            backup_name = backup.relative_to(engine.root).as_posix() if backup else None
            written_details = {'status': 'written', 'source': source, 'sha256': digest, 'backup': backup_name}
            if idempotency_file:
                # Journal before replacement: a failure here leaves the source untouched.
                _journal_idempotency(idempotency_file, written_details, fingerprint, 'pending')
            publish()
            if engine.writes is not None:
                engine.writes.append((source, actual, digest, bool(getattr(engine, '_refreshing', False))))
            committed.update(source=source, written_sha256=digest, backup=backup_name)
        _fsync_parent(path)
        if _bytes(source_path(engine, source)) != updated:
            raise NoteConflict('external edit detected after replace; reread source')
        result = engine.sync()
        if not _index_excluded(engine, source):
            row = _source_record(engine, source)
            if (engine._source_issues(result, source) or not row or
                    json.loads(row[0]).get('source_sha256') != digest or
                    _bytes(source_path(engine, source)) != updated):
                raise NoteConflict('source written but index readback failed; reread and run sync')
        elif _bytes(source_path(engine, source)) != updated:
            raise NoteConflict('external edit detected after replace; reread source')
        _finalize_write(finalize, written_details, idempotency_file, fingerprint)
        change = None
        if raw is not None and Path(source).name == 'Kurallar.md':
            try:
                similar, change = _rule_diagnostics(engine, source, original, text, request['edits'])
            except Exception:
                similar = change = None  # Optional hints cannot invalidate a committed write.
            if similar:
                written_details['similar_rule'] = similar
        if idempotency_file:
            _seal_idempotency(idempotency_file, written_details, fingerprint, written_details)
        if change:
            written_details['rule_change'] = change  # Return rule text only in the live response.
    if refs:
        written_details['evidence_refs'] = refs
    return engine._write_diagnostics(written_details, result)
