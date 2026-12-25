"""User-owned, portable controls for local checks and automatic context. No models."""
from contextlib import closing
import errno
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import time

PROFILES = {
    'normal': dict(auto_sync=True, interval_minutes=0, context_mode='turn', context_chars=5000, secret_filter=False),
    'economical': dict(auto_sync=True, interval_minutes=15, context_mode='session', context_chars=2000, secret_filter=False),
    'manual': dict(auto_sync=False, interval_minutes=15, context_mode='off', context_chars=2000, secret_filter=False),
}
CONTEXT_SHARE_FILE = 'context-share.json'
CONTEXT_SHARE_MODES = ('top', 'balanced')
_CONTEXT_SHARE_MAX_BYTES = 4096
_PERSON_TEMPLATE_MAX_BYTES = 1024


def replace_file(source, destination):
    """os.replace; a target another program holds open for a moment on Windows gets the core's short retries."""
    try:
        os.replace(source, destination)
    except PermissionError as exc:
        if getattr(exc, 'winerror', None) not in (5, 32, 33):
            raise
        from beyin_v3_sync import _safe_replace  # only then: this module loads without the engine
        _safe_replace(source, destination)


def validate(value):
    if not isinstance(value, dict) or set(value) - set(PROFILES['normal']):
        raise ValueError('Unsupported .beyin-preferences.json; fix the file or replace it with '
                         'beyin.py preferences --profile normal (the old copy is kept)')
    result = dict(PROFILES['normal'], **value)
    if type(result['auto_sync']) is not bool:
        raise ValueError('auto_sync must be boolean')
    if type(result['secret_filter']) is not bool:
        raise ValueError('secret_filter must be boolean')
    for key, low, high in [('interval_minutes', 0, 1440), ('context_chars', 1000, 12000)]:
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f'{key} must be an integer between {low} and {high}')
    if result['context_mode'] not in ('turn', 'session', 'off'):
        raise ValueError('context_mode must be turn, session or off')
    return result


def preferences_path(vault):
    path = Path(vault) / '.beyin-preferences.json'
    if path.is_symlink():
        raise ValueError('Preferences must be a regular vault-local file')
    return path


def read_settings_bytes(path):
    """The bytes of a vault settings file (.beyin-*.json); a pipe, socket or device raises ValueError.

    Opening a FIFO waits for a writer, so a pipe planted under a settings name used to stop doctor,
    the hooks and sync until killed. Only a regular file is read; the open never blocks, and the
    descriptor is checked again in case the name was swapped in between. A missing file and a folder
    raise the OS error they always raised. Callers keep their own symlink rule and their own decoding.
    """
    path = Path(path)
    message = path.name + ' must be a regular vault-local file'
    mode = os.stat(path).st_mode
    if stat.S_ISDIR(mode):
        return path.read_bytes()  # raises the OS error a folder always gave (IsADirectoryError)
    if not stat.S_ISREG(mode):
        raise ValueError(message)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
    with open(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(message)
        return stream.read()


def _load(path):
    """A settings file that does not parse names itself (#587); the exception type is kept."""
    try:
        # Decode first so an incomplete BOM still raises UnicodeDecodeError.
        text = read_settings_bytes(path).decode('utf-8')
    except UnicodeDecodeError as exc:
        raise UnicodeDecodeError(exc.encoding, exc.object, exc.start, exc.end,
                                 exc.reason + ' (' + path.name + ' is not UTF-8)') from None
    text = text.removeprefix('\ufeff')
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise json.JSONDecodeError(path.name + ' is not valid JSON: ' + exc.msg, exc.doc, exc.pos) from None
    except RecursionError:
        raise json.JSONDecodeError(path.name + ' is not valid JSON: nesting is too deep', text, 0) from None


def read(vault):
    path = preferences_path(vault)
    return validate(_load(path) if path.exists() else {})


def note_language_tag(value):
    if not isinstance(value, str) or (value and not re.fullmatch(r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,5}', value)):
        raise ValueError('note-language requires a language tag such as en or pt-BR, or an empty string')
    return value


def read_note_language(vault):
    path = Path(vault) / '.beyin-note-language.json'
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ''
    if _is_redirected_or_nonregular(info) or info.st_size > 1024:
        raise ValueError('Invalid .beyin-note-language.json')
    return note_language_tag(_load(path))


def save_note_language(vault, tag):
    from beyin_v3_sync import atomic
    read_note_language(vault)
    path = Path(vault) / '.beyin-note-language.json'
    atomic(path, json.dumps(note_language_tag(tag)) + '\n')
    return tag


def _daily_layout_path(vault):
    # Vault-owned like exclusions: all machines must project to the same paths.
    # Separate from the old strict schema so older releases can still read it.
    path = Path(vault) / '.beyin-daily-layout.json'
    if path.is_symlink():
        raise ValueError('Daily layout must be a regular vault-local file')
    return path


def read_daily_layout(vault):
    path = _daily_layout_path(vault)
    if not path.exists():
        return 'v3'
    value = _load(path)
    if (not isinstance(value, dict) or set(value) != {'schema', 'daily_layout'} or
            type(value['schema']) is not int or value['schema'] != 1 or
            value['daily_layout'] not in ('flat', 'v3', 'off')):
        raise ValueError('Invalid daily layout; expected schema 1 and daily_layout flat, v3 or off')
    return value['daily_layout']


def save_daily_layout(vault, layout):
    read_daily_layout(vault)  # never overwrite malformed user settings
    if layout not in ('flat', 'v3', 'off'):
        raise ValueError('daily_layout must be flat, v3 or off')
    path = _daily_layout_path(vault)
    fd, temporary = tempfile.mkstemp(prefix='.beyin-daily-layout-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump({'schema': 1, 'daily_layout': layout}, out, indent=2)
            out.write('\n'); out.flush(); os.fsync(out.fileno())
        replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return layout


def _person_template_path(vault):
    # Vault-owned and separate from .beyin-exclusions.json and the strict preferences schema:
    # releases up to 3.20.0 reject an unknown component name or key in those files, but never
    # read this one, so a rollback ignores it (and seeds the template again) without an error.
    return Path(vault) / '.beyin-person-template.json'


def read_person_template(vault):
    """Missing file -> 'seed'. Present but redirected, non-regular, oversized or invalid -> ValueError."""
    path = _person_template_path(vault)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 'seed'
    if _is_redirected_or_nonregular(info) or info.st_size > _PERSON_TEMPLATE_MAX_BYTES:
        raise ValueError('Person template setting must be a small regular vault-local file')
    with path.open('rb') as handle:
        raw = handle.read(_PERSON_TEMPLATE_MAX_BYTES + 1)
    if len(raw) > _PERSON_TEMPLATE_MAX_BYTES:
        raise ValueError('Person template setting must be a small regular vault-local file')
    try:
        value = json.loads(raw.decode('utf-8-sig'))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError(path.name + ' is not valid UTF-8 JSON') from None
    if (not isinstance(value, dict) or set(value) != {'schema', 'person_template'} or
            type(value['schema']) is not int or value['schema'] != 1 or
            value['person_template'] not in ('seed', 'off')):
        raise ValueError('Invalid person template setting; expected schema 1 and person_template seed or off')
    return value['person_template']


def save_person_template(vault, mode):
    read_person_template(vault)  # never overwrite malformed user settings
    if mode not in ('seed', 'off'):
        raise ValueError('person_template must be seed or off')
    path = _person_template_path(vault)
    fd, temporary = tempfile.mkstemp(prefix='.beyin-person-template-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump({'schema': 1, 'person_template': mode}, out, indent=2)
            out.write('\n'); out.flush(); os.fsync(out.fileno())
        replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return mode


def _is_redirected_or_nonregular(info):
    return (stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))
            or not stat.S_ISREG(info.st_mode))


def receipt_gate_enabled(vault):
    """Keep the common hook path to one stat. Only a missing file implies defaults on read failure."""
    if vault is None:
        return True
    try:
        os.lstat(Path(vault) / '.beyin-parts.json')
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        from beyin_v3_parts import FILE_SWITCHED, read_switches, stopped
        return 'jobs/receipt-gate' in FILE_SWITCHED and 'jobs/receipt-gate' not in stopped(read_switches(vault))
    except Exception:  # A partial update cannot establish ownership.
        return False


def receipt_notice(state, setting=None):
    """An empty local marker opts into the client-visible missing-receipt notice."""
    path = Path(state) / 'receipt-notice.enabled'
    if setting == 'on':
        try:
            with path.open('xb'):
                pass
        except FileExistsError:
            pass
    elif setting == 'off':
        path.unlink(missing_ok=True)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    valid = not _is_redirected_or_nonregular(info) and info.st_size == 0
    if setting == 'on' and not valid:
        raise ValueError('receipt-notice.enabled must be an empty regular file')
    return valid


def read_context_share(state):
    """(mode, valid). Machine-local in <state>/context-share.json, never in .beyin-preferences.json:
    older releases reject unknown vault preference keys, so rollback stays safe (#975).
    Missing file: ('top', True). Symlink/reparse, non-regular, oversized or invalid: ('top', False).
    """
    path = Path(state) / CONTEXT_SHARE_FILE
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 'top', True
    except OSError:
        return 'top', False
    try:
        if _is_redirected_or_nonregular(info) or info.st_size > _CONTEXT_SHARE_MAX_BYTES:
            return 'top', False
        with path.open('r', encoding='utf-8-sig') as handle:
            raw = handle.read(_CONTEXT_SHARE_MAX_BYTES + 1)
        if len(raw) > _CONTEXT_SHARE_MAX_BYTES:
            return 'top', False
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {'schema', 'context_share'} or
                type(data.get('schema')) is not int or data['schema'] != 1 or
                data.get('context_share') not in CONTEXT_SHARE_MODES):
            return 'top', False
        return data['context_share'], True
    except (ValueError, OSError, RecursionError):
        return 'top', False


def save_context_share(state, mode):
    """Atomically persist machine-local context_share preference ('top' or 'balanced')."""
    if mode not in CONTEXT_SHARE_MODES:
        raise ValueError('context_share must be top or balanced')
    _, valid = read_context_share(state)
    if not valid:
        raise ValueError(CONTEXT_SHARE_FILE + ' in the runtime state is invalid; fix or remove it first')
    folder = Path(state)
    try:
        dir_info = os.lstat(folder)
        if stat.S_ISLNK(dir_info.st_mode) or bool(getattr(dir_info, 'st_reparse_tag', 0)):
            raise ValueError('runtime state directory must not be a symlink')
    except FileNotFoundError:
        pass
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / CONTEXT_SHARE_FILE
    try:
        info = os.lstat(path)
        if _is_redirected_or_nonregular(info):
            raise ValueError(CONTEXT_SHARE_FILE + ' must be a regular file')
    except FileNotFoundError:
        pass
    fd, temporary = tempfile.mkstemp(prefix='.context-share-', dir=folder)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump({'schema': 1, 'context_share': mode}, out)
            out.write('\n'); out.flush(); os.fsync(out.fileno())
        replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return mode


def damaged_switch(state, name, read):
    """The path of a damaged machine-local switch its own flag may replace; None when absent or valid.

    Raises for a link, a folder, a pipe or an unreadable file, whose bytes could not be kept. The
    caller asks before it saves anything, and keeps the file with _keep_beside(path, link=False).
    """
    path = Path(state) / name
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(name + ' in the runtime state must be a regular file; fix or remove it first')
    try:
        if read(state)[1]:
            return None
    except RecursionError:  # nested too deep to parse
        pass
    with path.open('rb'):  # a file this user cannot read is not known to be damaged
        return path


def _keep_beside(path, link=True):
    """Keep the bytes of path under a new .invalid-<time> name while path itself stays in place.

    A hard link where the folder allows one, otherwise an exclusive copy: never replaces a name.
    link=False always copies, so the kept file is 0600 whatever the mode of the damaged one was.
    """
    stamp = time.strftime('%Y%m%d-%H%M%S')
    for attempt in range(100):
        kept = path.with_name(path.name + '.invalid-' + stamp + ('' if not attempt else '-' + str(attempt)))
        try:
            if not link or not hasattr(os, 'link'):  # Termux CPython has no os.link; same as a volume without hard links
                raise OSError(errno.ENOSYS, 'hard links are not available on this platform')
            os.link(path, kept)
            return kept
        except FileExistsError:
            continue
        except OSError:
            if os.path.lexists(kept):
                continue
        try:  # no hard links here (some synced or FAT folders)
            fd = os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0), 0o600)
        except FileExistsError:
            continue
        try:
            with os.fdopen(fd, 'wb') as out, open(path, 'rb') as source:
                for block in iter(lambda: source.read(1 << 16), b''):
                    out.write(block)
                out.flush(); os.fsync(out.fileno())
        except BaseException:
            os.unlink(kept)  # only the partial copy made just above; the original is untouched
            raise
        return kept
    raise ValueError('could not find a free name to keep the damaged ' + path.name)


def replace_invalid(vault, changes, profile):
    """Write a chosen profile over a damaged .beyin-preferences.json; the damaged bytes are kept beside it.

    Returns (settings, kept_name), or (None, None) when the file is absent, valid or not a regular
    file, so the caller saves as usual. Only an explicit profile choice calls this; a partial change
    never merges into unknown values. The new values are validated and written to a temporary file
    before the damaged one is touched, and the damaged file stays in place until one atomic replace:
    a refused value or a failed write leaves it as it was, and a hook never sees the vault without
    it (it keeps withholding context instead of falling back to the defaults). The old secret filter
    choice survives when still readable; an unknown one is set to on, the side that never sends an
    unscreened secret.
    """
    path = Path(vault) / '.beyin-preferences.json'
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, None
    if _is_redirected_or_nonregular(info):
        return None, None  # read() names a link or a folder; it is not ours to replace
    try:
        read(vault)
        return None, None
    except ValueError:
        pass
    changes = dict(changes)
    if 'secret_filter' not in changes:
        changes['secret_filter'] = True
        try:
            raw = json.loads(path.read_bytes().decode('utf-8-sig'))
            if isinstance(raw, dict) and type(raw.get('secret_filter')) is bool:
                changes['secret_filter'] = raw['secret_filter']
        except (ValueError, OSError, RecursionError):
            pass
    result = validate(dict(PROFILES[profile], **changes))  # a refused value changes nothing
    fd, temporary = tempfile.mkstemp(prefix='.beyin-preferences-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
            out.write('\n'); out.flush(); os.fsync(out.fileno())
        kept = _keep_beside(path)
        try:
            replace_file(temporary, path)
        except BaseException:
            os.unlink(kept)  # the damaged file is still in place; drop the extra name
            raise
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return result, kept.name


def save(vault, changes, profile=None):
    # Validate the existing file too: malformed user settings must not be overwritten.
    current = read(vault)
    # The secret filter is an independent safety choice; changing performance
    # profiles must not silently enable or disable it.
    base = dict(PROFILES[profile], secret_filter=current['secret_filter']) if profile else current
    result = validate(dict(base, **changes))
    path = preferences_path(vault)
    fd, temporary = tempfile.mkstemp(prefix='.beyin-preferences-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(result, out, ensure_ascii=False, indent=2)
            out.write('\n'); out.flush(); os.fsync(out.fileno())
        replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return result


# The cadence record is a rate limiter, not the turn's data: when it cannot be written right
# now, that turn simply runs no automatic check. Only these refusals are skipped -- another
# client holds the lock, the state file or directory is unwritable or unopenable, the filesystem
# is read-only, the disk is full, a permission is missing. Every other failure stays visible, so
# a damaged cadence schema is never hidden behind a silent skip (#417 keeps its notice).
_REFUSED_SQLITE_CODES = frozenset((
    3,   # SQLITE_PERM: access permission denied
    5,   # SQLITE_BUSY: another client holds the cadence lock
    6,   # SQLITE_LOCKED: the cadence table is locked
    8,   # SQLITE_READONLY: attempt to write a readonly database
    13,  # SQLITE_FULL: database or disk is full
    14,  # SQLITE_CANTOPEN: unable to open database file
))
_REFUSED_ERRNOS = frozenset(code for code in (
    errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC,
    getattr(errno, 'EDQUOT', None)) if code is not None)

# Why a check did not run: the user's interval has not elapsed, or the record could not be
# written. They need different notices -- a refusal that repeats must not read as a preference.
SKIP_INTERVAL = 'interval'
SKIP_REFUSED = 'refused'


def _cadence_write_refused(exc):
    if isinstance(exc, OSError):
        # A sandboxed or read-only runtime directory refuses mkdir before SQLite is reached.
        return exc.errno in _REFUSED_ERRNOS
    # Extended result codes keep the primary code in the low byte; getattr keeps a build
    # without sqlite_errorcode on the visible-error path instead of guessing.
    code = getattr(exc, 'sqlite_errorcode', None)
    return code is not None and (code & 0xFF) in _REFUSED_SQLITE_CODES


def claim_check(state, settings, event, now=None, skip_reason=None):
    """Atomically rate-limit automatic launches, across clients, not manual CLI reads.

    A new session always refreshes. The interval is a minimum between subsequent
    event-triggered checks, never a timer or an always-on service.

    A lock held by another client or a state directory that cannot be written skips this
    turn's automatic check instead of failing: the turn still reads the previous index, and
    no hook error replaces its context. Only refusals skip; any other SQLite error still
    surfaces, and #417 keeps its notice for a worker that genuinely failed.

    `skip_reason` is an optional list the caller passes to tell the two skips apart: it
    receives `SKIP_INTERVAL` or `SKIP_REFUSED`, and stays empty when the check runs. A
    refusal that keeps repeating is a broken record, not a chosen interval, and the turn
    has to say so.
    """
    def skip(reason):
        if skip_reason is not None:
            skip_reason.append(reason)
        return False

    if not settings['auto_sync']:
        return skip(SKIP_INTERVAL)
    if not settings['interval_minutes']:
        return True
    now = time.time() if now is None else now
    state = Path(state)
    try:
        state.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(state / 'check-cadence.sqlite3', timeout=1)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS cadence (id INTEGER PRIMARY KEY, started REAL)')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT started FROM cadence WHERE id=1').fetchone()
            retry = (state / 'hook-error.json').exists()
            if event != 'SessionStart' and not retry and row and 0 <= now-row[0] < settings['interval_minutes']*60:
                return skip(SKIP_INTERVAL)
            db.execute('INSERT OR REPLACE INTO cadence VALUES (1, ?)', (now,))
    except (OSError, sqlite3.OperationalError) as exc:
        if not _cadence_write_refused(exc):
            raise
        return skip(SKIP_REFUSED)
    return True
