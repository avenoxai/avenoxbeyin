"""Cooperative, byte-preserving writes of human Markdown sources (stdlib only).

The persistent OS lock is vault-local: an MSIX AppData redirect can split even a
pinned state path between clients. Uncooperative editors do not take this lock.
"""
from collections import Counter
from contextlib import contextmanager, ExitStack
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
# The retry journal is local and bounded. Pruning only forgets a replay answer: a late
# retry then meets the ordinary expected-hash or source-exists check and cannot write twice.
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
    """Text that is not standard UTF-8; raised before any source write (#543).

    Lone surrogates and CESU-8 encoded supplementary characters are rejected, never
    passed through or replaced. A UnicodeError, so also a ValueError for callers.
    """


_SURROGATE = _pattern('[\ud800-\udfff]')


def _encoded_surrogate(raw, at, first, last):
    """The surrogate a 3-byte ED sequence encodes, as CESU-8/WTF-8 do; 0 otherwise."""
    if (len(raw) >= at + 3 and raw[at] == 0xED and first <= raw[at + 1] <= last
            and 0x80 <= raw[at + 2] <= 0xBF):
        return 0xD000 | ((raw[at + 1] & 0x3F) << 6) | (raw[at + 2] & 0x3F)
    return 0


def _pair(high, low):
    return 0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00)


def _byte_problem(raw, start, where):
    high = _encoded_surrogate(raw, start, 0xA0, 0xAF)
    low = _encoded_surrogate(raw, start + 3, 0xB0, 0xBF) if high else 0
    if low:
        return 'CESU-8 encoded U+%X (surrogate pair U+%04X U+%04X) at %s' % (
            _pair(high, low), high, low, where)
    single = _encoded_surrogate(raw, start, 0xA0, 0xBF)
    if single:
        return 'encoded lone surrogate U+%04X at %s' % (single, where)
    return 'invalid UTF-8 sequence starting with byte 0x%02X at %s' % (raw[start], where)


def utf8_problem(raw, start):
    """Describe the invalid UTF-8 at raw[start], e.g. from UnicodeDecodeError.start."""
    return _byte_problem(raw, start, 'byte %d' % start)


def decode_utf8(raw, what='source'):
    """Strict UTF-8 decode whose error names CESU-8 and lone surrogates."""
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise Utf8InputError(what + ' is not valid UTF-8: ' + utf8_problem(raw, exc.start) +
                             '; it was left unchanged, re-save it as standard UTF-8 '
                             '(lone surrogates and CESU-8 are rejected)') from exc


def require_utf8_text(value, what, *, allow_nul=False):
    """Reject surrogates and (by default) NUL bytes; other types are left to the caller.

    A str only keeps surrogates that could not form a character: JSON decodes a valid
    \\ud83d\\ude00 escape pair to one character. Adjacent high/low code points came from
    CESU-8 or UTF-16 units decoded one by one; POSIX argv and streams carry
    undecodable bytes as U+DC80..U+DCFF (surrogateescape).
    """
    if not isinstance(value, str):
        return value
    match = _SURROGATE.search(value)
    if match is None:
        if not allow_nul:
            nul = value.find('\x00')
            if nul != -1:
                raise ValueError(what + ' cannot contain NUL byte (U+0000 at character %d); '
                                 'nothing was written' % nul)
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
            end = at
            while end < len(value) and 0xDC80 <= ord(value[end]) <= 0xDCFF:
                end += 1
            escaped = bytes(ord(char) - 0xDC00 for char in value[at:end])
            if _encoded_surrogate(escaped, 0, 0xA0, 0xBF):
                problem = _byte_problem(escaped, 0, where) + ' (undecodable input bytes)'
            else:
                problem += ' (undecodable input byte 0x%02X)' % escaped[0]
    raise Utf8InputError(what + ' is not valid UTF-8: ' + problem +
                         '; nothing was written, send standard UTF-8 '
                         '(lone surrogates and CESU-8 are rejected)')


def require_utf8_values(value, what):
    """require_utf8_text over JSON-like nested dict keys, values and list items."""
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
    # Evidence paths are hashed into the retry identity and checked as vault paths (#443).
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


def read_json(path):
    """JSON from a file somebody may have saved with a BOM (Notepad, PowerShell 5.1); never through a link."""
    _unlinked(path)
    return json.loads(path.read_text(encoding='utf-8-sig'))


# A new note or task name must be one that Windows, macOS and Linux can all store, so the vault
# stays movable between them. 255 UTF-8 bytes is the smallest common per-name limit (ext4);
# the whole source stays under half of macOS' 1024-byte path limit, leaving room for the vault
# folder. Windows' 260-character path limit still depends on where the vault lives.
MAX_NAME_BYTES = 255
MAX_SOURCE_BYTES = 512
_RESERVED_CHARACTERS = '<>:"|?*'


def validate_source_name(source):
    """Reject nonportable names before note-create, task-create or a creating note-edit writes.

    Reading or editing a file that already exists does not use this. An existing note
    whose name is legal on macOS or Linux, such as knowledge/Neden?.md, stays readable.
    """
    _source_name(source, creating=True)


def _source_name(source, *, creating, root=None):
    """creating adds the portability checks. Read and edit keep main's set.

    A dot or space at the end of a name (`Örnek A.Ş./plan.md`) is refused unless that path is on
    disk under root. Windows drops both, so there it could open another file and stays refused.
    """
    if not isinstance(source, str) or not source or '\\' in source or (':' in source and not creating):
        raise ValueError('use a vault-relative Markdown path with / separators')
    # A surrogate would reach the filesystem as a CESU-8/raw-byte or UTF-16 name.
    require_utf8_text(source, 'source')
    parts = source.split('/')
    if creating:
        _portable_name(source, parts)
    if any(not part or part in ('.', '..') or part.startswith('.') for part in parts) or (
            any(part.endswith((' ', '.')) for part in parts) and
            (os.name == 'nt' or root is None or not os.path.lexists(root / source))):
        raise ValueError('only visible vault-relative sources are supported')
    if not creating and any(re.fullmatch(r'(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part)
                            for part in parts):
        raise ValueError('device paths are not sources')


def _portable_name(source, parts):
    try:
        size = len(source.encode('utf-8'))
    except UnicodeEncodeError:
        raise ValueError('source name is not valid Unicode text') from None
    for part in parts:
        if not part or part in ('.', '..'):
            continue  # reported by the shared visible-path check
        reserved = sorted({character for character in part
                           if ord(character) < 32 or ord(character) == 127 or character in _RESERVED_CHARACTERS})
        if reserved:
            raise ValueError('source name %r has characters Windows cannot store (%s); choose another name'
                             % (part, ' '.join(repr(character)[1:-1] for character in reserved)))
        if part.endswith((' ', '.')):
            raise ValueError('source name %r ends with a dot or space, which Windows drops; choose another name'
                             % part)
        if _windows_device(part):
            raise ValueError('source name %r is a reserved Windows device name (CON, PRN, AUX, NUL, COM0-9, '
                             'LPT0-9); device paths are not sources' % part)
        if len(part.encode('utf-8')) > MAX_NAME_BYTES:
            raise ValueError('source name is %d UTF-8 bytes; each folder or file name may be at most %d'
                             % (len(part.encode('utf-8')), MAX_NAME_BYTES))
    if size > MAX_SOURCE_BYTES:
        raise ValueError('source path is %d UTF-8 bytes; a new source may be at most %d' % (size, MAX_SOURCE_BYTES))


def _windows_device(part):
    # Windows trims trailing dots/spaces before the extension and treats these names, including
    # CONIN$/CONOUT$ and superscript digits (COM¹), as device paths whatever the extension.
    stem, dot, rest = part.partition('.')
    candidate = stem.rstrip(' .') + (dot + rest if dot else '')
    return re.fullmatch(
        r'(?i)(?:con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3\u2070\u2074-\u2079]|'
        r'lpt[0-9\u00b9\u00b2\u00b3\u2070\u2074-\u2079])(?:\..*)?',
        candidate) is not None


def refuse_unicode_alias(root, source):
    """Refuse a new source when a folder or file on its path already exists in another Unicode form.

    macOS treats NFC and NFD spellings as one name, Linux and Windows as two. A second
    spelling beside the first cannot move between them, and on macOS the write lands under
    a spelling the index readback does not know. Checked before anything is written.
    """
    cursor, parts = Path(root), source.split('/')
    for index, part in enumerate(parts):
        try:
            with os.scandir(cursor) as entries:
                names = [entry.name for entry in entries]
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


# What to run instead, by the kind of managed file (#1741). The text never names the file.
_MANAGED = {
    'task': 'task-create or task-update writes a task; no command reads one, so open the file itself',
    'receipt': 'receipt writes a new one and an existing one is never edited; recap lists them, or open the file itself',
    'view': 'sync writes this view from the receipts; recap lists the same receipts, or open the file itself',
    'generated': 'the command that generated this file writes it again; to read it, open the file itself',
}


def _managed_source(kind):
    return ValueError('managed source; use the dedicated V3 command: ' + _MANAGED[kind])


def _checked_source(engine, source):
    from beyin_v3_source_paths import EXCLUDED_DIRS, EXCLUDED_FILES
    _source_name(source, creating=False, root=engine.root)
    parts = source.split('/')
    folded = [part.casefold() for part in parts]
    if Path(source).suffix.lower() != '.md':
        raise ValueError('only Markdown sources are supported')
    if folded[0] in ('tasks', 'receipts'):
        raise _managed_source(folded[0][:-1])
    if folded[:2] in (['daily', 'v3'], ['knowledge', 'v3']):
        raise _managed_source('view')
    if (folded[-1] in EXCLUDED_FILES or folded[-1].startswith('setup-') or
            any(part in EXCLUDED_DIRS for part in folded[:-1])):
        raise ValueError('configuration or excluded source rejected')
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
    """Use the directory entry spelling, including case and Windows short aliases.

    A casefolded SQL lookup would conflate distinct files on a case-sensitive
    volume. Match actual filesystem identity, preferring an exact entry name,
    and recheck the stored path so an 8.3 alias cannot bypass source exclusions.
    """
    path = _checked_source(engine, source)
    cursor = engine.root
    info = None
    for part in path.relative_to(engine.root).parts:
        candidate = cursor / part
        _unlinked(candidate)
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            info = None
            cursor = candidate
            continue
        with os.scandir(cursor) as entries:
            children = list(entries)
        exact = next((entry for entry in children if entry.name == part), None)
        if exact is not None:
            cursor = cursor / exact.name
            continue
        # DirEntry.stat reports zero st_ino/st_dev on Windows; use lstat for
        # both identities instead of its cached FindFirstFile attributes.
        matches = [entry.name for entry in children
                   if os.path.samestat(info, (cursor / entry.name).lstat())]
        if len(matches) != 1:
            raise ValueError('ambiguous source alias; use the stored path spelling')
        cursor = cursor / matches[0]
    # A note is a regular file: never read, stage or replace a pipe, socket, device or folder.
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise ValueError('source is not a regular file')
    return _checked_source(engine, cursor.relative_to(engine.root).as_posix())


def _fsync_parent(path):
    # Windows does not expose directory fsync through this API. On POSIX, a
    # failed fsync must report a committed but unverified write, not success.
    if os.name != 'nt':
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _human(text):
    from beyin_v3_sync import parse
    metadata, _ = parse(text)
    kind = str(metadata.get('kind', '')).casefold()
    if kind in ('task', 'receipt', 'receipt-index') or metadata.get('generated'):
        raise _managed_source({'receipt-index': 'view'}.get(kind, kind if kind in _MANAGED else 'generated'))


def _refuse_tracked_view(engine, source):
    # A generated flat daily can lose its frontmatter during an external edit.
    # Current ownership rows still make it a managed view. Use the canonical
    # source, not a filename pattern or historical provenance of a retired view.
    with engine.store._connect() as db:
        # #411 keeps flat ownership outside the table understood by older engines.
        # Check both schemas so either PR can be installed independently.
        for table in ('receipt_views', 'receipt_flat_views'):
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not exists:
                continue
            # The view keeps its own spelling: on a case-insensitive volume the folder can be Daily.
            for view, in db.execute(f'SELECT path FROM {table} WHERE path=? COLLATE NOCASE', (source,)):
                if view == source or _same_file(engine.root / view, engine.root / source):
                    raise _managed_source('view')


def _effective_note_id(source, metadata, hash_fn):
    raw_id = metadata.get('id')
    if isinstance(raw_id, str) and raw_id.strip():
        return raw_id
    if raw_id is None:
        return 'md-' + hash_fn(source)[:24]
    return None


def _refuse_colliding_id(engine, source, raw, original, text, hash_fn):
    """Refuse note-edit before disk mutation when the resulting id belongs to another live note."""
    if not hasattr(engine, '_refuse_id_in_use') or _index_excluded(engine, source):
        return
    from beyin_v3_sync import parse
    new_id = _effective_note_id(source, parse(text)[0], hash_fn)
    if not isinstance(new_id, str):
        return
    if raw is not None:
        old_id = _effective_note_id(source, parse(original)[0], hash_fn)
        if new_id == old_id:
            return
    with engine.store._connect() as db:
        engine._refuse_id_in_use(db, source, new_id)


def _same_file(first, second):
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False  # one of the names does not exist, so they are not one file


def _bytes(path):
    """A note's bytes, or None when it is missing.

    Only a regular file is read. A named pipe, socket or device named like a note would
    block or never end while the caller holds the vault-wide writer lock.
    """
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
        # Recheck the opened file: the entry can be swapped after lstat.
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError('source is not a regular file')
        return handle.read()


@contextmanager
def locked(engine, timeout=15):
    """Engine entry point; all human-note writers share the vault protocol."""
    with vault_locked(engine.root, timeout=timeout) as folder:
        yield folder


@contextmanager
def vault_locked(vault, timeout=15, *, shared=False):
    """Persistent vault-wide OS lock, also usable without a database/SyncEngine.

    Order: note lock -> optional companion lock -> database transaction.
    Recovery already holding the DB may only try this lock with timeout=0.
    shared is for a reader that may not write here: it waits for a running writer through a
    read-only handle and creates nothing, so a missing or unreadable lock file is an OSError.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ValueError('timeout must be a number')
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError('timeout must be finite and non-negative')
    vault = Path(vault).resolve()
    # Recovery can run inside note-create/note-edit's sync. Reuse only this
    # thread's lock; a forked child and other threads still need their own OS lock.
    held = getattr(_HELD_LOCKS, 'held', None)
    if held is None:
        held = _HELD_LOCKS.held = {}
    key = (os.getpid(), os.path.normcase(str(vault)))
    if key in held:
        yield held[key]
        return
    folder = vault / LOCAL_DIRECTORY
    _unlinked(folder)
    if not shared:
        folder.mkdir(exist_ok=True, mode=0o700)
        # Also protects existing installs whose top-level .gitignore is user-owned.
        ignore = folder / '.gitignore'
        _unlinked(ignore)
        try:
            with ignore.open('x', encoding='utf-8') as out:
                out.write('*\n')
        except FileExistsError:
            pass
    lock = folder / 'writer.lock'
    _unlinked(lock)
    deadline = time.monotonic() + timeout
    while True:
        _unlinked(lock)
        with lock.open('rb' if shared else 'a+b') as handle:
            # Windows can lock byte zero beyond EOF. Do not write a sentinel before
            # acquisition: another handle may already own that byte of an empty file.
            while True:
                try:
                    handle.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        # NFS grants an exclusive lock only to a handle opened for writing.
                        fcntl.flock(handle.fileno(), (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise NoteConflict('writer busy; reread the source and retry') from exc
                    time.sleep(0.05)

            stale = False
            try:
                st1 = os.fstat(handle.fileno())
                _unlinked(lock)
                st2 = os.stat(lock)
                if st1.st_dev != st2.st_dev or st1.st_ino != st2.st_ino:
                    stale = True
            except OSError:
                stale = True

            if stale:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                if time.monotonic() >= deadline:
                    raise NoteConflict('writer busy; reread the source and retry')
                time.sleep(0.05)
                continue

            try:
                if not shared:  # a shared hold never stands in for the writer's lock
                    held[key] = folder
                try:
                    yield folder
                    return
                finally:
                    held.pop(key, None)
            finally:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _enter_read_lock(stack, engine):
    """Reading waits for a running writer but needs no right to write (#1679).

    A read-only sandbox refuses to create the lock or open it for writing; the existing lock is
    then held shared. Where it cannot be opened at all the note is read without it, and False is
    returned: a writer publishes whole files only and note-edit compares the SHA-256 again.
    """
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
    # A missing note reads as nulls so the caller can create it; `exists` says so
    # without a null check (#587).
    return {'source': source, 'exists': raw is not None,
            'sha256': _hash(raw) if raw is not None else None, 'content': text}


def apply(engine, request, *, finalize=None):
    committed = {}
    try:
        return _apply(engine, request, committed, finalize)
    except Exception as exc:
        # Includes cleanup, path checks, directory fsync, sync, DB readback,
        # diagnostics and lock release. Every exception after replace is explicit.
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
    """Note evidence follows the task contract: existing vault sources, stored as POSIX paths.

    Free-form session or candidate ids are not sources; cite the session's receipt
    source instead. Note metadata is delivered with the note, so a source under a
    sensitive folder is rejected rather than named. existing=False only canonicalizes,
    which lets a retry be matched before its evidence is checked again.
    """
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
    from beyin_v3_index import exclusions as index_exclusions, path_excluded, root_keys
    if not engine.state:
        return False
    excluded_keys, report = index_exclusions(engine.state, engine.root)
    return path_excluded(source, excluded_keys, root_keys(report))


def _idempotency_path(folder, key):
    directory = folder / 'idempotency'
    _unlinked(directory)
    directory.mkdir(exist_ok=True, mode=0o700)
    _unlinked(directory)
    # Case-insensitive volumes would merge keys that differ only in case; a digest keeps
    # every key distinct and keeps caller text out of file names.
    path = directory / (hashlib.sha256(key.encode('ascii')).hexdigest() + '.json')
    _unlinked(path)
    return path


def _request_digest(request):
    return hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def _save_idempotency(path, details, fingerprint):
    _unlinked(path.parent)
    _unlinked(path)

    def unlinked_still(_):
        _unlinked(path.parent)
        _unlinked(path)
    write_file(path, json.dumps(dict(details, request_sha256=fingerprint), ensure_ascii=False).encode('utf-8'),
               before_replace=unlinked_still)


def _prune_idempotency(directory, keep, now=None):
    """Keep at most IDEMPOTENCY_MAX_RECORDS recent records; the caller holds the writer lock."""
    now = time.time() if now is None else now
    records = []
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        record = _IDEMPOTENCY_RECORD.fullmatch(name)
        if not record and not _IDEMPOTENCY_TEMPORARY.fullmatch(name):
            continue
        try:
            info = os.lstat(directory / name)
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
            continue
        if not record:
            # Only lock holders write here, so a temporary left now is from a crash.
            _discard(directory / name)
        elif name != keep.name:
            records.append((info.st_mtime, name))
    records.sort(reverse=True)
    for position, (modified, name) in enumerate(records):
        if position >= IDEMPOTENCY_MAX_RECORDS - 1 or now - modified > IDEMPOTENCY_MAX_AGE:
            _discard(directory / name)


def _discard(path):
    try:
        os.unlink(path)
    except OSError:
        pass  # Pruning is best effort; it never fails the write it follows.


def _journal_idempotency(path, details, fingerprint, state):
    """'pending' is written before the source changes; 'committed' after it is verified."""
    _save_idempotency(path, dict(details, state=state), fingerprint)
    _prune_idempotency(path.parent, path)


def _seal_idempotency(path, details, fingerprint, output):
    # The source write is already verified, so a journal failure here must not turn it
    # into a conflict. The record stays pending, which still replays matching bytes.
    try:
        _save_idempotency(path, dict(details, state='committed'), fingerprint)
    except (OSError, ValueError):
        output['idempotency_journal'] = 'pending'
    return output


def _finalize_write(finalize, details, path, fingerprint):
    if finalize is None:
        return

    def checkpoint(written):
        # Only a verified write to this operation's source can advance its hash.
        # An interruption after cell refresh can then resume from pending bytes.
        if written['source'] == details['source']:
            details['sha256'] = written['sha256']
            if path:
                _journal_idempotency(path, details, fingerprint, 'pending')

    finalize(details, checkpoint)


def _replay_idempotency(engine, path, source, fingerprint, source_path, refs=(), finalize=None):
    """Answer a retry from the journal, or None when the keyed request never replaced the source."""
    from beyin_v3_sync import _hash
    _unlinked(path)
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
        # The original answer wrote nothing and verified no projection; neither does its replay.
        return dict(answer, **({'evidence_refs': list(refs)} if refs else {}), idempotent=True)
    # Recover a write interrupted after source replacement but before final publication.
    result = engine.sync()
    if _index_excluded(engine, source):
        if _bytes(source_path) != current:
            raise NoteConflict('idempotent source requires projection review')
    else:
        with engine.store._connect() as db:
            row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                             'WHERE m.source=?', (source,)).fetchone()
        if (engine._source_issues(result, source) or _bytes(source_path) != current or not row or
                json.loads(row[0]).get('source_sha256') != saved['sha256']):
            raise NoteConflict('idempotent source requires projection review')
    _finalize_write(finalize, answer, path, fingerprint)
    if saved['state'] != 'committed' or answer['sha256'] != saved['sha256']:
        _seal_idempotency(path, answer, fingerprint, answer)
    if refs:
        answer['evidence_refs'] = list(refs)
    answer['idempotent'] = True
    return answer


# A line break in an edit anchor: a whole CRLF pair or a bare LF, never the LF half of a pair.
_ANCHOR_LINE_BREAK = r'(?:\r\n|(?<!\r)\n)'
_RULE_CHANGE_CONTEXT_BUDGET = 2 * 1024 * 1024


def _anchor_matches(text, old, crlf):
    """(start, end) of every occurrence of old in text, overlapping ones included.

    crlf says whether the note had CRLF endings before the request, decided once per request,
    so an edit that brings a CRLF into an LF note cannot change how later edits match. A note
    without CRLF keeps the exact byte search of 3.18.0. In a note with CRLF endings a line break
    in old matches either ending, so an agent's LF anchor finds CRLF and mixed lines, and every
    spelling counts towards 'exactly once' instead of the first one found winning (#951).
    """
    if old == text:
        # The whole note, the shape internal writers send, occurs once at 0 in either mode;
        # the lookahead scan below would grow with the square of a long repetitive note.
        return [(0, len(text))]
    if not crlf or '\n' not in old:
        found, start = [], text.find(old)
        while start >= 0:
            found.append((start, start + len(old)))
            start = text.find(old, start + 1)
        return found
    pattern = _ANCHOR_LINE_BREAK.join(re.escape(piece) for piece in re.split(r'\r?\n', old))
    return [(match.start(), match.start() + len(match.group(1)))
            for match in re.finditer('(?=(%s))' % pattern, text)]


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
    """(old line, new line) pairs that one targeted edit replaced: the old line is in that edit's
    matched lines and leaves the file, the new line is in what the same edit wrote.

    The response verifies unambiguous pairs against each edit's Markdown context.
    Repeat counts retain their original matching rules.
    """
    crlf = '\r\n' in original
    text = original
    context_budget = _RULE_CHANGE_CONTEXT_BUDGET
    pairs = set()
    for edit in edits or ():
        old, new = (edit.get('old'), edit.get('new')) if isinstance(edit, dict) else (None, None)
        if not isinstance(old, str) or not old or not isinstance(new, str):
            continue
        matches = _anchor_matches(text, old, crlf)
        if len(matches) != 1:
            continue
        start, end = matches[0]
        first = text.rfind('\n', 0, start) + 1
        last = text.find('\n', end)
        last = len(text) if last < 0 else last
        before_text = text[first:last]
        after_text = text[first:start] + new + text[end:last]
        if first == 0:
            before_text = before_text.removeprefix('\ufeff')
            after_text = after_text.removeprefix('\ufeff')
        before = {line.strip() for line in before_text.splitlines()}
        after = {line.strip() for line in after_text.splitlines()}
        gone, written = (before - after) & removed, (after - before) & added
        if in_context:
            if new == old:
                continue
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


def _rule_change(original, updated, edits):
    """Unambiguous rule replacements in Kurallar.md, as {'old', 'new'}, in file order.

    Only informs: whether the new wording reverses the old one is not decided here, and nothing
    is rejected. Pairs come from the same edit and do not depend on similarity.
    """
    old = Counter(_rule_lines(original))
    new = Counter(_rule_lines(updated))
    added = new - old
    if len(old) > 1000 or sum(added.values()) > 20:
        return None  # the same bound as the repeat diagnostics
    removed = {line for line in old if not new[line]}
    if not removed or not added:
        return None
    pairs = _replaced_rules(original, edits, removed, set(added), in_context=True)
    old_order = {line: index for index, line in enumerate(old)}
    new_order = {line: index for index, line in enumerate(new)}
    ordered = sorted(pairs, key=lambda pair: (old_order[pair[0]], new_order[pair[1]]))
    return [{'old': gone, 'new': line} for gone, line in ordered] or None


def _similar_rule(engine, source, original, updated, edits=None):
    """Repeat counts for Kurallar.md and a hint about one newly added rule.

    Word overlap cannot tell a repeat, a reversal and an independent rule apart, so similarity
    is only a hint and changes no count. A count grows only for an exact repeat of a rule line,
    and moves to a new wording only when one edit replaced the old line with it.
    """
    from beyin_v3 import _tokens
    from beyin_v3_companion import rule_scopes, SCOPE_TAG
    from beyin_v3_writelog import connect_log, source_key
    old = Counter(_rule_lines(original))
    new = Counter(_rule_lines(updated))
    added = new - old
    # Bound diagnostics for huge rewrites without delaying the actual edit.
    if len(old) > 1000 or sum(added.values()) > 20:
        return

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
    removed = {line for line in old if not new[line]}
    moves = {}
    for score, gone, line in sorted(((similarity(line, gone), gone, line) for gone, line
                                     in _replaced_rules(original, edits, removed, set(added))
                                     if similarity(line, gone)), reverse=True):
        if gone not in moves and line not in moves.values():
            moves[gone] = (line, score)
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
            entry = {'line': by_source[source][key], 'count': count}
            if with_evidence:
                entry.update(source=source, last_at=last_at)
            matched.append(entry)
    return matched


def _header_secret(engine, raw, text):
    """True when this request writes a secret the text scan cannot see: a list under `parola`, or a
    recovery phrase with one word per key. A secret the header held before is no reason to refuse."""
    from beyin_v3_sync import parse

    def header(content):
        try:
            return parse(content)[0]
        except ValueError:
            return {}  # sync names the unreadable header

    def values(field):
        items = field.values() if isinstance(field, dict) else field if isinstance(field, list) else None
        return [field] if items is None else [value for item in items for value in values(item)]

    def hidden(fields):
        """The words the filter takes out of these fields, not the text that shares a line with them."""
        masked = engine._protect_metadata(fields)[0]
        return {word for value, shown in zip(values(fields), values(masked)) if value != shown
                for word in set(str(value).split()) - set(str(shown).split()) or {value}}

    before, fields = header(decode_utf8(raw or b'')), header(text)
    if fields == before:
        return False
    policy = engine.secret_policy
    try:
        if policy == 'refuse':
            engine.secret_policy = 'mask'  # it would refuse an old secret too, before the comparison
        return bool(hidden(fields) - hidden(before))
    finally:
        engine.secret_policy = policy


def _apply(engine, request, committed, finalize=None):
    from beyin_v3_sync import _hash
    from beyin_v3_note_metadata import staged_note
    if not isinstance(request, dict):
        raise ValueError('note-edit request must be an object')
    source = request.get('source')
    source_path(engine, source)
    # expected_source_hash is an alias with the same meaning; both may be sent only if equal.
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
    # 'text' is an alias for 'content' on new-file creation; both may be sent only if equal.
    # A null 'text' counts as absent, so a request without the alias behaves as before it.
    has_content = 'content' in request
    has_text = request.get('text') is not None
    if has_content and has_text:
        if type(request['content']) is not type(request['text']) or request['content'] != request['text']:
            raise ValueError("provide either 'content' or 'text', not both with different values")
    has_body = has_content or has_text
    body_value = request['content'] if has_content else request.get('text')
    idempotency_key = check_idempotency_key(request.get('idempotency_key'))
    refs = evidence_refs(engine, request.get('evidence_refs'), existing=False)
    with locked(engine) as folder:
        path = source_path(engine, source)  # Revalidate after waiting for the lock.
        source = path.relative_to(engine.root).as_posix()
        _refuse_tracked_view(engine, source)
        idempotency_file = None
        # Bind the key to the canonical request, so alias spellings cannot split a retry.
        canonical_fields = {}
        if has_body:
            canonical_fields['content'] = body_value
        if 'edits' in request:
            canonical_fields['edits'] = request['edits']
        fingerprint = _request_digest(dict(canonical_fields,
                                           operation='note-edit', source=source,
                                           expected_sha256=expected, evidence_refs=refs))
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
            # A missing note is a create. Same name gates as note-create, before any write.
            validate_source_name(source)
            refuse_unicode_alias(engine.root, source)
            if 'edits' in request or not has_body or not isinstance(body_value, str):
                raise ValueError('new source requires content (or text) and expected_sha256:null')
            text = body_value
        else:
            if has_body:
                raise ValueError('existing source requires nonempty targeted edits, not '
                                 + ('content' if has_content else 'text'))
            if 'edits' in request and not isinstance(request['edits'], list):
                raise ValueError('edits must be a list of {old, new} objects')
            if not request.get('edits'):
                raise ValueError('existing source requires nonempty targeted edits')
            original = text = decode_utf8(raw)
            _human(text)
            # Like checkpoint: any CRLF makes new edit text CRLF, so a note mixed by an older
            # LF edit heals instead of mixing further. A note without CRLF keeps exact bytes.
            # The line endings are read once, from the note as it stood before this request:
            # both how anchors match and how new text is written follow that one reading.
            crlf = '\r\n' in text
            for edit in request['edits']:
                if not isinstance(edit, dict):
                    raise ValueError('each edit must be an object')
                old, new = edit.get('old'), edit.get('new')
                # The empty source has one unambiguous insertion point. The full
                # source hash was checked under the writer lock above.
                empty_source_edit = raw == b'' and len(request['edits']) == 1 and old == ''
                if not isinstance(old, str) or (not old and not empty_source_edit) or not isinstance(new, str):
                    raise ValueError('each edit requires nonempty old and string new')
                matches = _anchor_matches(text, old, crlf)
                if not matches:
                    raise NoteConflict('edit anchor not found; must occur exactly once')
                if len(matches) > 1:
                    raise NoteConflict(f'edit anchor occurs {len(matches)} times; must occur exactly once')
                if new != old:  # An exact no-op leaves the matched bytes, line endings included.
                    start, end = matches[0]
                    text = _replace_anchor(text, start, end, new, crlf)
        _human(text)  # Do not create a managed source or convert a human note into one.
        updated = text.encode('utf-8')  # Keeps BOM and untouched CRLF bytes exactly.
        if updated == raw:
            res = {'status': 'unchanged', 'source': source, 'sha256': actual}
            _finalize_write(finalize, res, idempotency_file, fingerprint)
            if idempotency_file:
                _journal_idempotency(idempotency_file, res, fingerprint, 'committed')
            if refs:
                res['evidence_refs'] = refs
            return res
        # Check the actual replacement bytes before staging or backing up.
        # During a mixed-version update an older scanner has no size limit.
        import beyin_v3_sync
        if hasattr(beyin_v3_sync, '_check_source_size'):
            beyin_v3_sync._check_source_size(len(updated))
        # Preserve the exact requested bytes. With the opt-in filter enabled,
        # reject a secret-bearing result instead of silently rewriting its anchors.
        if engine._protect(text)[1] or _header_secret(engine, raw, text):
            engine._refuse_or(text, text, 1)  # outside the vault: with that refusal's own words
            raise ValueError('secret_filter rejected note-edit content; remove secrets before retrying')
        # hasattr: during a mixed-version update an older engine has no id check.
        if raw is None and hasattr(engine, '_refuse_id_in_use') and not _index_excluded(engine, source):
            record_id = beyin_v3_sync.parse(text)[0].get('id')
            if isinstance(record_id, str):
                with engine.store._connect() as db:
                    engine._refuse_id_in_use(db, source, record_id)
        _refuse_colliding_id(engine, source, raw, original if raw is not None else '', text, _hash)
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
                with backup.open('x', encoding='utf-8', newline='') as out:
                    json.dump(backup_dict, out)
                    out.flush()
                    os.fsync(out.fileno())
            path = source_path(engine, source)
            _refuse_tracked_view(engine, path.relative_to(engine.root).as_posix())
            if _bytes(path) != raw:
                raise NoteConflict('external edit detected before replace; source preserved')
            details = {'source': source, 'written_sha256': _hash(updated),
                       'backup': backup.relative_to(engine.root).as_posix() if backup else None}
            journal = {'status': 'written', 'source': source, 'sha256': _hash(updated),
                       'backup': details['backup']}
            if idempotency_file:
                # Journal before replacement: a failure here leaves the source untouched.
                _journal_idempotency(idempotency_file, journal, fingerprint, 'pending')
            publish()
            if engine.writes is not None:
                engine.writes.append((source, actual, _hash(updated), bool(getattr(engine, '_refreshing', False))))
            committed.update(details)
        _fsync_parent(path)
        if _bytes(source_path(engine, source)) != updated:
            raise NoteConflict('external edit detected after replace; reread source')
        # Keep the lock through indexing so another participating writer cannot
        # change this source between the write and projection readback.
        result = engine.sync()
        if not _index_excluded(engine, source):
            with engine.store._connect() as db:
                row = db.execute('SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id '
                                 'WHERE m.source=?', (source,)).fetchone()
            if (engine._source_issues(result, source) or not row or
                    json.loads(row[0]).get('source_sha256') != _hash(updated) or
                    _bytes(source_path(engine, source)) != updated):
                raise NoteConflict('source written but index readback failed; reread and run sync')
        else:
            if _bytes(source_path(engine, source)) != updated:
                raise NoteConflict('external edit detected after replace; reread source')
        written_details = dict(journal)
        # Derived homepage cells may update this source again. Finish them under
        # the writer lock before publishing the keyed operation's final hash.
        _finalize_write(finalize, written_details, idempotency_file, fingerprint)
        change = None
        if raw is not None and Path(source).name == 'Kurallar.md':
            try:
                similar = _similar_rule(engine, source, original, text, request.get('edits'))
            except Exception:
                similar = None  # Optional local diagnostics cannot invalidate a committed write.
            try:
                change = _rule_change(original, text, request.get('edits'))
            except Exception:
                change = None
            try:
                if (similar or change) and engine._protect(original)[1]:
                    similar = change = None  # Do not echo a secret the edit removed.
            except Exception:
                similar = change = None
            if similar:
                written_details['similar_rule'] = similar
        if idempotency_file:
            _seal_idempotency(idempotency_file, written_details, fingerprint, written_details)
        if change:
            written_details['rule_change'] = change  # Return rule text only in the live response.
    if refs:
        written_details['evidence_refs'] = refs
    return engine._write_diagnostics(written_details, result)
