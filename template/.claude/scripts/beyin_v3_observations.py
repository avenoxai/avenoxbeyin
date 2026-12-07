"""What the user showed in a session, and the user's decision on it (Refs #94).

`add` keeps a pending observation (the agent's one-line reading `text` and the user's exact words
`quote`) as a row of the machine-local, append-only ledger `state/observations.jsonl`; the last
valid row per id wins. Like a learning candidate it is local state, never a vault source, so
nothing pending reaches context or another device. `approve` writes one ordinary
`kind: inference` note, `notes/gozlemler/<id>.md`, through note_create (`validity: current`,
`approved_at`) and then appends the decision row. `reject` only appends a row: the user's words
of a refused reading never enter the vault. The ledger is the decision record; the one repair it
takes from the vault is a pending row whose approval note exists (a crash between the two writes).
Withdrawing an approval later is the note's own #91 lifecycle (`validity: rejected` by note-edit).

The ledger holds the user's raw words, so each append first proves on the open file that only this
user can open it (POSIX: owner, mode, one link, no extended ACL; Windows: owner and a protected DACL
of the user's SID alone, one link, no reparse point), moves an older wider file to a fresh private
one, and refuses to write where that proof fails. An
approval names the id and the 8-digit `confirm` code that `list` shows beside the reading and quote.

A question the agent needs the user to answer waits in a second ledger of the same kind,
`state/observation-questions.jsonl` (same lock, append and per-line rules). The opening shows at
most one question, the one waiting longest, and records nothing: the agent runs `asked` when it
puts the question to the user, and the question then rests for 7 days. The answer is an
observation like any other (`add`, then the user's yes or no), linked by its id.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

LEDGER = 'observations.jsonl'
LOCK = 'observations.lock'
FOLDER = 'notes/gozlemler'
TYPES = ('tendency', 'reaction', 'correction')
STATUSES = ('pending', 'approved', 'rejected')
IDENTITY = ('session', 'type', 'text', 'quote')
MAX_PENDING = 50
UNKNOWN = 'unknown observation id'
NOT_PRIVATE = 'observation ledger cannot be made private to this user'
NO_CONFIRM = 'approve needs --confirm with the code that observation list shows for this reading and quote'
# Every line boundary of str.splitlines; a run of them becomes one space.
_BREAKS = re.compile(r'[\n\r\v\f\x1c-\x1e\x85  ]+')
_ID = re.compile(r'o-[0-9a-f]{12}', re.ASCII)
_SESSION = re.compile(r'[0-9a-f]{24}', re.ASCII)
QUESTIONS = 'observation-questions.jsonl'
QUESTION_STATUSES = ('open', 'answered', 'dropped')
MAX_OPEN = 20
QUIET = timedelta(days=7)
UNKNOWN_QUESTION = 'unknown question id'
QUESTION_TEXT = 'question must be one line of 1 to 200 characters'
_QID = re.compile(r'q-[0-9a-f]{8}', re.ASCII)


def _lock(state):
    from beyin_v3_learning import _ledger_lock
    return _ledger_lock(Path(state), lock_name=LOCK)


def _identity(session, kind, text, quote):
    return 'o-' + hashlib.sha256('\u0000'.join((session, kind, text, quote)).encode('utf-8')).hexdigest()[:12]


def _valid(row):
    return (isinstance(row, dict) and isinstance(row.get('id'), str) and bool(_ID.fullmatch(row['id']))
            and isinstance(row.get('session'), str) and bool(_SESSION.fullmatch(row['session']))
            and row.get('type') in TYPES and row.get('status') in STATUSES
            and all(isinstance(row.get(key), str) and row[key] for key in ('text', 'quote', 'created_at'))
            and (row.get('note') is None or isinstance(row['note'], str)))


def _question_ledger_reader(path, flags):
    """Open only a regular single-link file, without blocking on a swapped-in pipe."""
    info = os.lstat(path)
    reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, 'st_file_attributes', 0) & reparse):
        raise FileNotFoundError('no regular observation ledger')
    fd = os.open(path, flags | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(info, opened) or opened.st_nlink != 1 or not stat.S_ISREG(opened.st_mode):
            raise FileNotFoundError('observation ledger changed before reading')
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_ledger_for_read(path):
    if path.name == QUESTIONS:
        return open(path, 'rb', buffering=0, opener=_question_ledger_reader)
    if path.is_symlink():
        raise FileNotFoundError('linked observation ledger')
    return path.open('rb')


def _rows(state, ledger=LEDGER, valid=_valid, identity=IDENTITY, bound=None):
    """{id: last valid row}, in first-seen order.

    Each physical line is decoded on its own, so a torn line (also one cut inside a multibyte
    character) or a foreign row is skipped, as in the learning ledger. A later row counts only
    when it carries the first row's identity; it never replaces the observation with other words.
    """
    path = Path(state) / ledger
    try:
        with _open_ledger_for_read(path) as handle:
            data = handle.read()
    except FileNotFoundError:
        return {}
    return _folded(data.split(b'\n'), bound=bound, valid=valid, identity=identity)


def _tail(state, max_rows, max_bytes, ledger=LEDGER, valid=_valid, identity=IDENTITY, bound=None):
    """(rows, cut): the newest max_rows lines within the ledger's last max_bytes, folded as _rows
    folds the whole file; cut is True when older lines were left out. At most max_bytes + 1 bytes
    are read and max_rows lines decoded, whatever the ledger's size. Rows are only appended, so a
    decision is never older than its pending row: a row seen pending here is pending."""
    path = Path(state) / ledger
    try:
        with _open_ledger_for_read(path) as ledger:
            size = ledger.seek(0, os.SEEK_END)
            start = max(0, size - max_bytes)
            # One byte before the window tells whether its first line is whole (as chat_trace's tail).
            ledger.seek(max(0, start - 1))
            data = ledger.read(size - max(0, start - 1))
    except FileNotFoundError:
        return {}, False
    if start:
        data = data.partition(b'\n')[2]
    lines = [line for line in data.split(b'\n') if line]
    # Without the id's first row, the id itself must be the one add (or ask) gives the row's words.
    return (_folded(lines[-max_rows:], bound=bound, valid=valid, identity=identity),
            bool(start) or len(lines) > max_rows)


def _own_id(row):
    return _identity(row['session'], row['type'], row['text'], row['quote']) == row['id']


def _folded(lines, bound=None, valid=_valid, identity=IDENTITY):
    rows = {}
    for line in lines:
        try:
            row = json.loads(line.decode('utf-8'))
        except (ValueError, RecursionError):
            continue
        if not valid(row):
            continue
        if bound is not None and not bound(row):
            continue
        first = rows.get(row['id'])
        if first is None or all(first[key] == row[key] for key in identity):
            rows[row['id']] = row
    return rows


PRIVATE, WIDE, LINKED = 'private', 'wide', 'linked'


def _posix_state(fd):
    """PRIVATE: only this user can open the file; WIDE: a regular single-link file of ours that others
    may open; LINKED: anything else (another owner, a second name, not a regular file)."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        return LINKED
    if stat.S_IMODE(info.st_mode) & 0o077:
        return WIDE
    if sys.platform == 'darwin':
        from beyin_v3_note_metadata import _DarwinAttributes
        try:
            _DarwinAttributes().check_acl(fd)  # raises on an extended ACL or a failed inspection
        except OSError:
            return WIDE
        return PRIVATE
    if not sys.platform.startswith('linux') or not hasattr(os, 'listxattr'):
        return LINKED  # an ACL model this check cannot read is no proof
    import errno
    try:
        names = os.listxattr(fd)
    except OSError as error:
        if error.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
            raise  # an ACL that cannot be read is no proof
        names = []  # no extended attributes on this file system, so no ACL either
    # POSIX ACL (the name the note writer also refuses), NFSv4 ACL, rich ACL.
    if {'system.posix_acl_access', 'system.nfs4_acl', 'system.richacl'} & set(names):
        return WIDE
    return PRIVATE


def _windows_open(path, new):
    """(fd, state) of the file opened for append. A new file is created with an owner and a protected
    DACL that name only this user's SID; the proof reads both back from the open handle. The final
    path is opened as itself (a link is not followed) and must be a single-link regular file."""
    import ctypes
    import msvcrt
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR), ctypes.c_void_p]
    advapi.GetSecurityInfo.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p,
                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]

    def check(ok):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    token, size = wintypes.HANDLE(), wintypes.DWORD()
    check(advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)))  # TOKEN_QUERY
    try:
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        user = ctypes.create_string_buffer(size.value)
        check(advapi.GetTokenInformation(token, 1, user, size, ctypes.byref(size)))
    finally:
        kernel.CloseHandle(token)
    sid_text = wintypes.LPWSTR()
    check(advapi.ConvertSidToStringSidW(ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.byref(sid_text)))
    try:
        sid = sid_text.value
    finally:
        kernel.LocalFree(ctypes.cast(sid_text, ctypes.c_void_p))

    def sddl(descriptor):
        """(owner, DACL flags, ACE set) of a descriptor, in Windows' own SDDL text."""
        text = wintypes.LPWSTR()
        check(advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 5, ctypes.byref(text), None))
        try:
            owner, _, dacl = text.value.partition('D:')
        finally:
            kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        flags, _, rest = dacl.partition('(')
        return owner, flags, set(('(' + rest).strip('()').split(')(')) if rest else set()

    wanted = ctypes.c_void_p()
    check(advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f'O:{sid}D:P(A;;FA;;;{sid})', 1, ctypes.byref(wanted), None))

    class Attributes(ctypes.Structure):
        _fields_ = [('length', wintypes.DWORD), ('descriptor', ctypes.c_void_p), ('inherit', wintypes.BOOL)]

    try:
        own_owner, _, own = sddl(wanted)
        attributes = Attributes(ctypes.sizeof(Attributes), wanted, False)
        # GENERIC_READ | GENERIC_WRITE; share read and write like os.open; CREATE_NEW or OPEN_EXISTING;
        # FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT.
        handle = kernel.CreateFileW(str(path), 0x80000000 | 0x40000000, 0x1 | 0x2,
                                    ctypes.byref(attributes) if new else None, 1 if new else 3,
                                    0x80 | 0x00200000, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            descriptor = ctypes.c_void_p()
            error = advapi.GetSecurityInfo(handle, 1, 5, None, None, None, None, ctypes.byref(descriptor))
            if error:
                raise ctypes.WinError(error)
            try:
                owner, flags, found = sddl(descriptor)
            finally:
                kernel.LocalFree(descriptor)
            fd = msvcrt.open_osfhandle(handle, os.O_APPEND)
        except BaseException:
            kernel.CloseHandle(handle)
            raise
    finally:
        kernel.LocalFree(wanted)
    try:
        info = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return fd, LINKED
    return fd, PRIVATE if owner == own_owner and 'P' in flags and found and found <= own else WIDE


def _open_state(path, new):
    """(fd, state) of the file opened for append; new: create it, and fail if anything is there."""
    if os.name == 'nt':
        return _windows_open(path, new)
    flags = os.O_RDWR | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0) | (os.O_CREAT | os.O_EXCL if new else 0)
    fd = os.open(path, flags, 0o600)
    try:
        return fd, _posix_state(fd)
    except BaseException:
        os.close(fd)
        raise


def open_private_new(path):
    """fd of a new file that only this user can open; FileExistsError when the path exists; ValueError
    (and no file left) where the platform cannot prove it."""
    try:
        fd, state = _open_state(path, new=True)
    except FileExistsError:
        raise
    except BaseException:
        Path(path).unlink(missing_ok=True)  # created by this call, then its check failed
        raise
    if state != PRIVATE:
        os.close(fd)
        os.unlink(path)
        raise ValueError(NOT_PRIVATE)
    return fd


def _moved_to_private(path):
    """Copy a wide ledger into a fresh private file and rename it over the old name: a reader that
    opened the old file keeps the old file, never a later row. Call with the ledger lock held."""
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.private')
    fd = open_private_new(temporary)
    try:
        with os.fdopen(fd, 'r+b') as fresh:
            fresh.write(path.read_bytes())
            fresh.flush()
            os.fsync(fresh.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _open_private(path):
    """The ledger opened for append, proven readable only by this user; ValueError where it is not.

    A new ledger is created private. An older one that others may open (a wider mode or an inherited
    access list) is moved to a fresh private file first. A ledger with another owner, a second name
    or a link is refused, as is any file the platform cannot prove."""
    try:
        try:
            return open_private_new(path)
        except FileExistsError:
            pass
        fd, state = _open_state(path, new=False)
        if state == WIDE:
            os.close(fd)
            _moved_to_private(path)
            fd, state = _open_state(path, new=False)
        if state == PRIVATE:
            return fd
        os.close(fd)
    except OSError:
        pass
    raise ValueError(NOT_PRIVATE)


def _append(state, row, ledger=LEDGER):
    """Append one row under the ledger lock's protection; a torn last line is ended first."""
    path = Path(state) / ledger
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError('observation ledger must not be a link')
    data = (json.dumps(row, ensure_ascii=False) + '\n').encode('utf-8')
    # The user's own words: nothing is written before only this user can open the file.
    fd = _open_private(path)
    with os.fdopen(fd, 'r+b') as ledger:
        size = ledger.seek(0, os.SEEK_END)
        if size:
            ledger.seek(size - 1)
            if ledger.read(1) != b'\n':
                data = b'\n' + data
        ledger.write(data)
        ledger.flush()
        os.fsync(ledger.fileno())


def _record(state, row):
    """Append the row unless the ledger already says the same; call with the ledger lock held."""
    current = _rows(state).get(row['id'])
    if current is None or any(current.get(key) != row.get(key) for key in ('status', 'note')):
        _append(state, row)


def confirmation(row):
    """The code `list` shows beside one reading and quote; `approve` must name it."""
    return hashlib.sha256('\u0000'.join(('confirm', row['id'], row['text'], row['quote'])).encode('utf-8')).hexdigest()[:8]


def note_source(ident):
    return f'{FOLDER}/{ident}.md'


def _approved_note(vault, row):
    """True when the approval note of this row is on disk (written, its ledger row maybe not): the
    note of the id that carries the row's own session and quote as its evidence."""
    from beyin_v3_sync import parse
    ident = row['id']
    root = Path(vault)
    path = root / note_source(ident)
    try:
        if path.is_symlink() or root.resolve() not in path.resolve().parents:
            return False
        metadata, body = parse(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return _carries(row, metadata, body)


def _carries(row, metadata, body):
    """True when a note's fields and body are the approval of this row: its reading, type and quote."""
    return (metadata.get('kind') == 'inference' and metadata.get('observation_of') == row['id']
            and metadata.get('observation_type') == row['type']
            and metadata.get('evidence') == [{'session': row['session'], 'quote': row['quote']}]
            and isinstance(body, str) and body.split('\n', 1)[0] == '# ' + row['text'])


def _reconciled(vault, state):
    """The ledger rows after a missed approval row is recorded; call with the ledger lock held."""
    rows = _rows(state)
    for ident, row in rows.items():
        if row['status'] == 'pending' and _approved_note(vault, row):
            rows[ident] = dict(row, status='approved', note=note_source(ident))
            _record(state, rows[ident])
    return rows


def _fold(value):
    return _BREAKS.sub(' ', value) if isinstance(value, str) else value


def _refuse_secret(state, *values):
    from beyin_v3_secrets import redact as redact_secrets
    if any(redact_secrets(value, state)[1] for value in values):
        raise ValueError('observation contains a secret')


def add(vault, state, session, kind, text, quote):
    """Keep one pending observation; the same input again returns its id and writes nothing."""
    from beyin_v3_notes import require_utf8_text
    if not isinstance(session, str) or not _SESSION.fullmatch(session):
        raise ValueError('observation session must be the 24-character session key')
    if kind not in TYPES:
        raise ValueError('observation type must be ' + ', '.join(TYPES))
    folded = {}
    for field, value, limit in (('text', text, 300), ('quote', quote, 500)):
        if not isinstance(value, str):
            raise ValueError(f'observation {field} must be one line of 1 to {limit} characters')
        require_utf8_text(value, 'observation ' + field)
        # Unconditional, like links: the original and the stored spelling are both screened.
        _refuse_secret(state, value, _fold(value))
        folded[field] = value if field == 'text' else _fold(value)
        stored = folded[field]
        if not stored.strip() or len(stored) > limit or stored.splitlines() != [stored]:
            raise ValueError(f'observation {field} must be one line of 1 to {limit} characters')
    text, quote = folded['text'], folded['quote']
    ident = _identity(session, kind, text, quote)
    with _lock(state):
        rows = _reconciled(vault, state)
        if ident in rows:
            if (rows[ident]['session'], rows[ident]['type'], rows[ident]['text'], rows[ident]['quote']) != (session, kind, text, quote):
                raise ValueError('observation id collision; change the text slightly and add again')
            return {'status': 'unchanged', 'id': ident, 'decision': rows[ident]['status']}
        if sum(row['status'] == 'pending' for row in rows.values()) >= MAX_PENDING:
            raise ValueError(f'at most {MAX_PENDING} observations can wait for a decision')
        _append(state, {'id': ident, 'session': session, 'type': kind, 'text': text, 'quote': quote,
                        'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'pending', 'note': None})
    return {'status': 'added', 'id': ident, 'decision': 'pending'}


def list_items(vault, state, include_decided=False):
    from beyin_v3_projections import _local_zone, receipt_day
    with _lock(state):
        rows = _reconciled(vault, state)
    items = [{'id': row['id'], 'date': receipt_day(row['created_at'], _local_zone()), 'type': row['type'],
              'text': row['text'], 'quote': row['quote'], 'confirm': confirmation(row),
              'decision': row['status'], 'note': row['note']}
             for row in sorted(rows.values(), key=lambda row: (row['created_at'], row['id']))]
    return [item for item in items if include_decided or item['decision'] == 'pending']


def decide(engine, ident, decision, reason=None, confirm=None):
    """Approve (note, then row) or reject (row only); the same decision again changes nothing.

    An approval is the user's yes to one reading and its quote: `confirm` must be the code that
    `list` showed beside them. A reject keeps the words out of the vault and takes no code."""
    from beyin_v3_notes import locked
    from beyin_v3_sync import _hash
    if decision not in ('approve', 'reject'):
        raise ValueError('decision must be approve or reject')
    if decision == 'reject' and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError('reject requires a reason')
    if decision == 'approve' and reason is not None:
        raise ValueError('approve takes no reason')
    if decision == 'reject' and confirm is not None:
        raise ValueError('reject takes no confirm code')
    if reason is not None:
        try:
            _refuse_secret(engine.state, reason)
        except ValueError:
            raise ValueError('reason contains a secret') from None
    if not isinstance(ident, str) or not _ID.fullmatch(ident) or ident not in _rows(engine.state):
        raise ValueError(UNKNOWN)  # Before the writer lock leaves its folder in the vault.
    if decision == 'approve' and confirm != confirmation(_rows(engine.state)[ident]):
        raise ValueError(NO_CONFIRM)  # The code binds the id, reading and quote, which a row never changes.
    wanted = 'approved' if decision == 'approve' else 'rejected'
    # One writer at a time decides and writes: a parallel approve and reject leave one decision.
    with locked(engine):
        with _lock(engine.state):
            row = _reconciled(engine.root, engine.state)[ident]
            if row['status'] == 'pending' and decision == 'reject':
                _record(engine.state, dict(row, status='rejected', note=None, reason=reason.strip()))
                return {'status': 'recorded', 'decision': 'rejected', 'id': ident}
        if row['status'] != 'pending':
            if row['status'] != wanted:
                hint = f"; withdraw it with note-edit (validity: rejected) on {row['note']}" if row['note'] else ''
                raise ValueError(f"observation already {row['status']}{hint}")
            result = {'status': 'unchanged', 'decision': wanted, 'id': ident}
            if row['note']:
                path = engine.root / row['note']
                result.update(source=row['note'], sha256=_hash(path.read_bytes()) if path.is_file() else None)
            return result
        # The secret rules can have grown since `add`: screen what is about to leave the ledger.
        _refuse_secret(engine.state, row['text'], row['quote'])
        now = datetime.now(timezone.utc).isoformat()
        metadata = {'kind': 'inference', 'validity': 'current', 'approved_at': now,
                    'observation_type': row['type'], 'observation_of': ident,
                    'evidence': [{'session': row['session'], 'quote': row['quote']}], 'visibility': 'internal'}
        body = f"# {row['text']}\n\n{row['text']}\n\nKanıt: \"{row['quote']}\""
        source = note_source(ident)
        with _lock(engine.state):
            # The decision row must be able to land before the quote leaves the ledger.
            os.close(_open_private(Path(engine.state) / LEDGER))
        written = engine.note_create(source, body, metadata)
        with _lock(engine.state):
            _record(engine.state, dict(row, status='approved', note=source))
    result = {'status': 'written', 'decision': 'approved', 'id': ident, 'source': source, 'sha256': written['sha256']}
    if 'source_sync' in written:
        result['source_sync'] = written['source_sync']
    return result


# SessionStart window, with main's budget for the learning ledger (#1126) and the flagged notes (#1089).
OPENING_MAX_NOTES = 64
OPENING_MAX_BYTES = 512 * 1024


def opening_counts(store, max_notes=OPENING_MAX_NOTES, max_bytes=OPENING_MAX_BYTES):
    """Read-only, for the session opening and doctor: ((index record, reading) of each approved
    note, newest approval first; pending count; at_least), from the index alone: no note file is read.

    The opening's window, whatever the vault's and the ledger's size: of the newest max_notes approval
    note records of the index (by their last change, the events sequence), each that fits in
    max_bytes of payload, then in max_bytes of the files the caller reads; and the newest max_notes ledger
    rows within its last max_bytes (_tail). at_least names each count the window may have cut
    ('approved', 'pending'): that count is a lower bound, never a claim that nothing is outside.

    Approved: an indexed approval note `notes/gozlemler/<id>.md` of this id (kind inference,
    observation_of the id) with validity current and a readable approved_at that passes the gates
    every companion source passes (sensitive folder, visibility, trust, withdrawal), so another
    device that shares the vault (and not this ledger) sees it too, unless this device's ledger
    holds the id with a no or the note is not the approval of the row's reading (_carries). The
    caller reads them from disk through _eligible's bounded freshness check. Pending: what list
    shows, with a row whose approval note is indexed counted as decided; a row whose note is
    indexed outside the window is not counted, since the window cannot tell. No lock, no row."""
    import sqlite3
    from beyin_v3 import _rejected_inference, _untrusted, effective_visibility, sensitive_source
    from beyin_v3_projections import _receipt_instant
    local, ledger_cut = _tail(store.state_dir, max_notes, max_bytes, bound=_own_id)
    # As flagged_notes: octet_length (SQLite 3.43) takes the size from the record header.
    size = 'octet_length(r.payload)' if sqlite3.sqlite_version_info >= (3, 43) else 'length(CAST(r.payload AS BLOB))'
    with store._connect() as db:
        try:
            # The newest records by their last change (events keeps each current record's newest
            # event, #585), measured, no payload: the order key comes from the events index.
            newest = db.execute(
                f'SELECT p.id, {size} FROM (SELECT m.id AS id, '
                '(SELECT max(e.sequence) FROM events e WHERE e.record_id = m.id) AS k '
                'FROM markdown_sources m WHERE m.source LIKE ? ORDER BY k DESC, m.id LIMIT ?) p '
                'JOIN records r ON r.id = p.id ORDER BY p.k DESC, p.id',
                (FOLDER + '/o-%.md', max_notes + 1)).fetchall()
        except sqlite3.OperationalError as error:
            if 'no such table: markdown_sources' not in str(error):
                raise  # a locked or broken index is no count of zero
            newest = []  # a store that never synced Markdown has no ownership table
        approved_cut, chosen, room = len(newest) > max_notes, [], max_bytes
        for record_id, length in newest[:max_notes]:
            if length > room:
                approved_cut = True  # left out, never decoded
                continue
            room -= length
            chosen.append(record_id)
        rows = []
        if chosen:
            # As flagged_notes: one statement, so the measured rows are the fetched rows.
            fetched = db.execute(
                f'WITH total(n) AS (SELECT coalesce(sum({size}), 0) FROM records r '
                'WHERE r.id IN (SELECT value FROM json_each(?1))) '
                'SELECT n, NULL, NULL, NULL FROM total UNION ALL '
                'SELECT NULL, m.source, m.id, r.payload FROM records r JOIN markdown_sources m ON m.id = r.id, total '
                'WHERE n <= ?2 AND r.id IN (SELECT value FROM json_each(?1))',
                (json.dumps(chosen), max_bytes)).fetchall()
            if next(n for n, _, _, _ in fetched if n is not None) > max_bytes:
                approved_cut = True  # a sync between the two reads grew them: nothing decoded
            rows = [(source, record_id, payload) for n, source, record_id, payload in fetched if n is None]
    decided, approved = {}, []
    for source, record_id, payload in rows:
        ident = Path(source).stem
        if source != note_source(ident) or not _ID.fullmatch(ident):
            continue
        try:
            record = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get('kind') != 'inference' or record.get('observation_of') != ident:
            continue
        text = record.get('text')
        if not isinstance(text, str):
            continue
        # The body as _approved_note reads it (read_text: universal newlines); the index keeps the raw bytes.
        body = text.replace('\r\n', '\n').replace('\r', '\n')
        # As _approved_note: the approval note of the row's own reading decides the row, whatever it says now.
        decided[ident] = record, body
        # The gates of MemoryStore.source_snapshot and _eligible, before any file is read.
        if (sensitive_source(source) or effective_visibility(record) not in ('public', 'internal')
                or _untrusted(record) or _rejected_inference(record)):
            continue
        # Without this device's row, the id itself binds the approved reading and quote (_identity).
        row = local.get(ident) or _row_of(ident, record, body)
        if row is None or row['status'] == 'rejected' or not _carries(row, record, body):
            continue  # a no, or not the reading and words the user approved
        instant = _receipt_instant(record.get('approved_at'))
        if record.get('validity') == 'current' and instant is not None:
            approved.append((instant, source, record, row['text']))
    approved.sort(reverse=True)
    kept, room = [], max_bytes
    for item in approved:
        try:
            length = (store.vault_root / item[1]).stat().st_size
        except (OSError, ValueError):
            length = 0  # the freshness check reads nothing for it either
        if length > room:
            approved_cut = True  # the caller hashes each kept file: this one stays unread
            continue
        room -= length
        kept.append(item)
    pending = [ident for ident, row in local.items()
               if row['status'] == 'pending' and not (ident in decided and _carries(row, *decided[ident]))]
    unknown = set()
    outside = [note_source(ident) for ident in pending if note_source(ident) not in {row[0] for row in rows}]
    if approved_cut and outside:
        with store._connect() as db:
            unknown = {Path(source).stem for (source,) in db.execute(
                'SELECT source FROM markdown_sources WHERE source IN (SELECT value FROM json_each(?))',
                (json.dumps(outside),))}
    at_least = [name for name, cut in (('approved', approved_cut), ('pending', ledger_cut or bool(unknown))) if cut]
    return ([(record, reading) for _, _, record, reading in kept],
            len(pending) - len(unknown), at_least)


def _row_of(ident, metadata, body):
    """The approved row an approval note stands for when this device has no row: only when the id is
    the one add gives its type, heading, session and quote, else None."""
    evidence = metadata.get('evidence')
    if not (isinstance(evidence, list) and len(evidence) == 1 and isinstance(evidence[0], dict)):
        return None
    heading = body.split('\n', 1)[0]
    row = {'id': ident, 'session': evidence[0].get('session'), 'type': metadata.get('observation_type'),
           'text': heading[2:], 'quote': evidence[0].get('quote'), 'status': 'approved'}
    if (not heading.startswith('# ') or not all(isinstance(row[key], str) for key in IDENTITY)
            or _identity(row['session'], row['type'], row['text'], row['quote']) != ident):
        return None
    return row


def _question_text(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 200 or text.splitlines() != [text]:
        return False
    try:
        text.encode('utf-8')  # an escaped lone surrogate in a hand-edited row is no question
    except UnicodeEncodeError:
        return False
    return True


def _instant(value):
    from beyin_v3_projections import _receipt_instant
    return _receipt_instant(value) if isinstance(value, str) else None


def _valid_question(row):
    return (isinstance(row, dict) and isinstance(row.get('id'), str) and bool(_QID.fullmatch(row['id']))
            and row.get('status') in QUESTION_STATUSES and _question_text(row.get('text'))
            and _instant(row.get('created_at')) is not None and 'asked_at' in row and 'answer' in row
            and (row['asked_at'] is None or _instant(row['asked_at']) is not None)
            and (row['answer'] is None or (isinstance(row['answer'], str) and bool(_ID.fullmatch(row['answer'])))))


def _questions(state):
    """{id: last valid question row}; a later row never changes a question's words.

    Read as the opening's window reads it (opening_question): a row counts only when its id is the
    id ask gives its text, so the newest row of an id is the question's state in both readers."""
    return _rows(state, QUESTIONS, _valid_question, QUESTION_IDENTITY, _own_question_id)


# The id binds the text (_own_question_id), so the text is the whole identity.
QUESTION_IDENTITY = ('text',)


def _created(row):
    """Oldest first by the instant, not by the spelling of the time; the id breaks a tie."""
    return _instant(row['created_at']), row['id']


def _question_id(text):
    return 'q-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]


def _own_question_id(row):
    return _question_id(row['text']) == row['id']


def ask(state, text):
    """Keep one open question; the same text again returns its id and writes nothing."""
    from beyin_v3_notes import require_utf8_text
    if not isinstance(text, str):
        raise ValueError(QUESTION_TEXT)
    require_utf8_text(text, 'question')
    try:
        # Unconditional, like add: the original and the folded spelling are both screened.
        _refuse_secret(state, text, _fold(text))
    except ValueError:
        raise ValueError('question contains a secret') from None
    if not _question_text(text):
        raise ValueError(QUESTION_TEXT)
    ident = _question_id(text)
    with _lock(state):
        rows = _questions(state)
        if ident in rows:
            if rows[ident]['text'] != text:
                raise ValueError('question id collision; change the text slightly and ask again')
            return {'status': 'unchanged', 'id': ident, 'question': rows[ident]['status']}
        if sum(row['status'] == 'open' for row in rows.values()) >= MAX_OPEN:
            raise ValueError(f'at most {MAX_OPEN} questions can be open')
        _append(state, {'id': ident, 'text': text, 'status': 'open',
                        'created_at': datetime.now(timezone.utc).isoformat(), 'asked_at': None, 'answer': None},
                QUESTIONS)
    return {'status': 'added', 'id': ident, 'question': 'open'}


def _open_row(state, ident):
    if not isinstance(ident, str) or not _QID.fullmatch(ident):
        raise ValueError(UNKNOWN_QUESTION)
    row = _questions(state).get(ident)
    if row is None:
        raise ValueError(UNKNOWN_QUESTION)
    return row


def _close(state, ident, status, answer=None):
    """Move an open question to answered or dropped; the same close again changes nothing."""
    with _lock(state):
        row = _open_row(state, ident)
        if answer is not None and answer not in _rows(state):
            raise ValueError(UNKNOWN)
        result = {'id': ident, 'question': status}
        if answer is not None:
            result['answer'] = answer
        if row['status'] == status and row['answer'] == answer:
            return dict(result, status='unchanged')
        if row['status'] != 'open':
            raise ValueError(f"question already {row['status']}")
        _append(state, dict(row, status=status, answer=answer), QUESTIONS)
    return dict(result, status='recorded')


def answer(vault, state, ident, observation):
    """Link the observation that holds the user's answer (its `add` id) and close the question.

    The observation keeps its own life: it waits for the user's yes to its reading like any other."""
    if not isinstance(observation, str) or not _ID.fullmatch(observation):
        raise ValueError(UNKNOWN)
    return _close(state, ident, 'answered', observation)


def drop(state, ident):
    return _close(state, ident, 'dropped')


def asked(state, ident, now=None):
    """The agent put the open question to the user: it rests for 7 days. The only show record."""
    with _lock(state):
        row = _open_row(state, ident)
        if row['status'] != 'open':
            raise ValueError(f"question already {row['status']}")
        at = (now or datetime.now(timezone.utc)).isoformat()
        _append(state, dict(row, asked_at=at), QUESTIONS)
    return {'status': 'recorded', 'id': ident, 'asked_at': at}


def _clean(state, row):
    try:
        _refuse_secret(state, row['text'])  # the secret rules can have grown since ask
    except ValueError:
        return False
    return True


def questions(state):
    """The open questions; one whose text the current secret rules refuse is listed without it."""
    from beyin_v3_projections import _local_zone, receipt_day
    rows = sorted((row for row in _questions(state).values() if row['status'] == 'open'), key=_created)
    listed = []
    for row in rows:
        item = {'id': row['id'], 'date': receipt_day(row['created_at'], _local_zone()), 'asked_at': row['asked_at']}
        item.update(text=row['text']) if _clean(state, row) else item.update(withheld=True)
        listed.append(item)
    return listed


def opening_question(state, now=None, max_rows=OPENING_MAX_NOTES, max_bytes=OPENING_MAX_BYTES):
    """(id, text, open count, cut) of the question the opening shows, or None; read-only.

    The open question never asked comes first (oldest first), else the one asked longest ago, and
    only when that was at least 7 days ago. While the window holds the same rows, every render and
    every session gets the same answer until the agent records `asked`, `answer` or `drop`. Only the opening's window of the ledger is
    read (_tail: the newest max_rows rows within its last max_bytes); a question's newest row is its
    state, so each question seen there is seen as it is now. cut: older rows were left out, so the
    open count is a lower bound and an older open question can wait unseen (`questions` lists it).
    The count is of every open question in the window, also one the secret rules withhold."""
    now = now or datetime.now(timezone.utc)
    rows, cut = _tail(state, max_rows, max_bytes, QUESTIONS, _valid_question, QUESTION_IDENTITY, _own_question_id)
    open_rows = [row for row in rows.values() if row['status'] == 'open']
    waiting = [(_instant(row['asked_at']), row) for row in open_rows if _clean(state, row)]
    waiting = [(last, row) for last, row in waiting if last is None or now - last >= QUIET]
    if not waiting:
        return None
    last, row = min(waiting, key=lambda item: (item[0] is not None, item[0] or now, _created(item[1])))
    return row['id'], row['text'], len(open_rows), cut
