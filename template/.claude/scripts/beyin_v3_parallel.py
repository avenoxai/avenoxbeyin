"""Opt-in parallel-session notice (#170): one line when another session is open on this vault.

Each session keeps one small local marker, and with a vault one presence file under `.presence`
for the user's other devices (#205). Neither holds the prompt or the working directory. The switch
lives in `<state>/parallel-sessions.json`, never in `.beyin-preferences.json`: an older release
rejects unknown preference keys, so a rollback would break its doctor and hooks. A marker error
drops the line, never the hook.
"""
from contextlib import closing, suppress
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time
import uuid
try:
    from beyin_v3_files import remove_file, sqlite_uri, write_file
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode

    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

SETTINGS_FILE = 'parallel-sessions.json'
MARKERS = 'session-markers'
PRESENCE_DIR = '.presence'
ACTIVE_SECONDS = 45 * 60      # another session counts as open if it was active this recently
MAX_AGE_SECONDS = 24 * 3600   # older markers are pruned on every write
MAX_MARKERS = 128
MAX_SHOWN = 2
MAX_MARKER_BYTES = 8192
# What a killed write left: write_file's name, or the one of an older release.
_temporary = re.compile(r'\.beyin-[0-9a-f]{8}|\.marker-.*\.tmp').fullmatch


def read_settings(state):
    """(enabled, valid). Missing file: off and valid. A damaged file reads as off and invalid."""
    path = Path(state) / SETTINGS_FILE
    try:
        data = None if path.is_symlink() else json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return False, True
    except (ValueError, OSError):
        return False, False
    valid = (isinstance(data, dict) and not set(data) - {'schema', 'enabled'} and data.get('schema', 1) == 1
             and type(data.get('enabled')) is bool)
    return valid and data['enabled'], valid


def enabled(state):
    return read_settings(state)[0]


def save_settings(state, value):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    path = state / SETTINGS_FILE
    if path.is_symlink():
        raise ValueError(SETTINGS_FILE + ' must be a regular file')
    write_file(path, (json.dumps({'schema': 1, 'enabled': bool(value)}) + '\n').encode('utf-8'))
    return bool(value)


def receipt_session(session_id):
    """The `Receipt session=` value the hook prints (24 hex); its first 8 name the card."""
    return hashlib.sha256(str(session_id).encode()).hexdigest()[:24]


def _is_redirected(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))


def _folder(state, create=False, name=MARKERS):
    folder = Path(state) / name
    if _is_redirected(folder):
        return None
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def _marker_name(harness, session_id):
    if not isinstance(harness, str) or not isinstance(session_id, str) or session_id in ('', 'unknown') \
            or len(session_id) > 512:
        return None
    return hashlib.sha256((harness + '\0' + session_id).encode()).hexdigest() + '.json'


def _load(path, *, presence=False):
    try:
        with open(path, encoding='utf-8') as source:
            raw = source.read(MAX_MARKER_BYTES + 1)
        if len(raw) > MAX_MARKER_BYTES:
            return None
        value = json.loads(raw)
        if not isinstance(value, dict) or value.get('schema') != 1:
            return None
        session = value.get('session')
        if not isinstance(session, str) or len(session) != 24 or type(value.get('last_at')) not in (int, float):
            return None
        if presence:
            state = value.get('state')
            if (not re.fullmatch(r'[0-9a-f]{24}', session) or not isinstance(state, str)
                    or not re.fullmatch(r'[0-9a-f]{16,32}', state) or not math.isfinite(value['last_at'])):
                return None
        elif (not isinstance(value.get('harness'), str) or type(value.get('first_at')) not in (int, float)
              or not isinstance(value.get('announced'), list)):
            return None
        return value
    except (OSError, ValueError):
        return None


def _load_presence(path):
    return _load(path, presence=True)


def _ago(seconds):
    minutes = int(seconds // 60)
    return 'az once' if minutes < 1 else str(minutes) + ' dk once'


def line(others, now):
    """ASCII Turkish, like the other hook lines. `others` is newest first."""
    shown = ', '.join('#' + item['session'][:8] + ' (' + _ago(max(0, now - item['last_at'])) + ')'
                      for item in others[:MAX_SHOWN])
    rest = len(others) - MAX_SHOWN
    return ("[Paralel oturum] Bu vault'ta " + str(len(others)) + ' oturum daha acik: ' + shown +
            (' ve ' + str(rest) + ' tane daha' if rest > 0 else '') +
            '. Ayni dosyaya dokunmadan once diskten yeniden oku; commit oncesi git status.\n')


def _state_key(state, create=False):
    """A local identity, since two devices can use exactly the same state pathname. It stays out of
    the vault's sync, and only an enabled, real prompt creates it."""
    path = Path(state) / 'parallel-presence-device.json'
    if path.is_symlink():
        return None
    try:
        from beyin_v3_notes import read_json
        value = read_json(path)
        key = value.get('device') if isinstance(value, dict) else None
        return key if isinstance(key, str) and re.fullmatch(r'[0-9a-f]{32}', key) else None
    except FileNotFoundError:
        if not create:
            return None
        key = uuid.uuid4().hex
        try:
            with path.open('x', encoding='utf-8') as out:
                json.dump({'schema': 1, 'device': key}, out)
                out.flush(); os.fsync(out.fileno())
            return key
        except FileExistsError:
            return _state_key(state)
    except (OSError, ValueError):
        return None


def _entries(folder, skip=None, *, temporary=False):
    if folder is None:
        return
    with os.scandir(folder) as listing:
        for entry in listing:
            if entry.name == skip or entry.is_symlink():
                continue
            if entry.name.endswith('.json') or temporary and _temporary(entry.name):
                yield entry


def touch(state, harness, session_id, now=None, vault=None):
    """Refresh this session's marker; return the notice line for newly seen sessions, or ''."""
    try:
        name = _marker_name(harness, session_id)
        folder = _folder(state, create=True) if name else None
        if folder is None:
            return ''
        now = time.time() if now is None else now
        session_key = receipt_session(session_id)
        current_state_key = _state_key(state, create=True) if vault is not None else None
        own = folder / name
        saved = None if own.is_symlink() else _load(own)
        announced = [key for key in (saved or {}).get('announced', []) if isinstance(key, str)][-MAX_MARKERS:]

        pfolder = _folder(vault, True, PRESENCE_DIR) if current_state_key else None
        presence_name = session_key + '.json'
        if pfolder is not None:
            path = pfolder / presence_name
            previous = None if path.is_symlink() else _load_presence(path)
            # A synced file, so it is written at most once in five minutes.
            if previous is None or not 0 <= now - previous['last_at'] < 300:
                _write(path, dict(schema=1, session=session_key, harness=harness,
                                  last_at=now, state=current_state_key))

        entries = []
        for entry in _entries(folder, name, temporary=True):
            with suppress(OSError):
                if not entry.is_file():
                    continue
                modified = entry.stat().st_mtime
                if now - modified > MAX_AGE_SECONDS:
                    os.unlink(entry.path)
                else:
                    entries.append((modified, entry))
        entries.sort(key=lambda item: item[0], reverse=True)
        for _, entry in entries[MAX_MARKERS - 1:]:
            with suppress(OSError):
                os.unlink(entry.path)

        fresh = []
        active = set()
        for modified, entry in entries[:MAX_MARKERS - 1]:
            if _temporary(entry.name):
                continue
            if now - modified > ACTIVE_SECONDS:
                break  # sorted newest first; last_at never trails the file time
            key = entry.name[:24]
            value = _load(entry.path)
            if value is not None and -60 <= now - value['last_at'] <= ACTIVE_SECONDS:
                active.add(value['session'])
                if key not in announced:
                    fresh.append(dict(value, key=key))

        with suppress(OSError):
            for entry in _entries(pfolder, presence_name):
                with suppress(OSError):
                    if not entry.is_file():
                        continue
                    age = now - entry.stat().st_mtime
                    value = _load_presence(entry.path)
                    if value is None or entry.name != value['session'] + '.json':
                        continue
                    peer = value['session']
                    if value['state'] == current_state_key:
                        # Our device's local markers are authoritative.
                        if peer not in active:
                            os.unlink(entry.path)
                        continue
                    idle = now - value['last_at']
                    if age > MAX_AGE_SECONDS or idle > MAX_AGE_SECONDS:
                        os.unlink(entry.path)
                    elif -60 <= idle <= ACTIVE_SECONDS and peer not in active:
                        active.add(peer)
                        if peer not in announced:
                            fresh.append(dict(value, key=peer))

        fresh.sort(key=lambda item: item['last_at'], reverse=True)
        marker = {'schema': 1, 'harness': harness, 'session': session_key,
                  'first_at': saved['first_at'] if saved else now, 'last_at': now,
                  'announced': (announced + [item['key'] for item in fresh])[-MAX_MARKERS:]}
        if not _write(own, marker):
            return ''  # never announce what could not be recorded: no repeat on the next prompt
        return line(fresh, now) if fresh else ''
    except Exception:
        return ''


def _write(path, value):
    try:
        if path.is_symlink():
            return False
        # Another session reads this marker for a moment; a prompt is waiting, so only two short waits.
        write_file(path, json.dumps(value).encode('utf-8'), waits=(0.015, 0.03))
        return True
    except OSError:
        return False


def end(state, harness, session_id, vault=None):
    """SessionEnd removes this session's own marker, so /clear leaves no ghost session.

    One attempt each: the client ends that hook after 3 seconds, and an old marker is pruned anyway."""
    with suppress(OSError):
        name = _marker_name(harness, session_id)
        folder = _folder(state) if name else None
        if folder is not None:
            remove_file(folder / name, waits=())
        if vault is not None and session_id:
            pfolder = _folder(vault, name=PRESENCE_DIR)
            if pfolder is not None:
                remove_file(pfolder / (receipt_session(session_id) + '.json'), waits=())


def active_session_keys(state, vault=None, now=None):
    """Short keys of active local and remote sessions; reads only.

    The markers exist only with the notice on; the hook records every real prompt in
    receipt_checkpoints either way, so a session that prompted recently counts too (#759)."""
    if state is None:
        return set()
    now = time.time() if now is None else now
    _, sessions = _sessions(state, vault, now)
    return {session[:8] for session in sessions} | _prompted_session_keys(state, now)


def _prompted_session_keys(state, now):
    """A read error raises, so compaction can keep every card instead of guessing."""
    import sqlite3
    database = Path(state) / 'memory.sqlite3'
    if database.is_symlink() or not database.is_file():
        return set()
    with closing(sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=1)) as db:
        db.execute('PRAGMA query_only=ON')
        columns = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
        if 'session' not in columns:
            return set()
        # An older index may lack a column until a writer migrates it (receipt_coverage).
        last = 'MAX(%s)' % ','.join('COALESCE(%s,0)' % field if field in columns else '0'
                                    for field in ('turn_at', 'prompt_at'))
        rows = db.execute(f'SELECT session FROM receipt_checkpoints WHERE {last} BETWEEN ? AND ?',
                          (now - ACTIVE_SECONDS, now + 60))
        return {session[:8] for (session,) in rows
                if isinstance(session, str) and re.fullmatch(r'[0-9a-f]{24}', session)}


def _sessions(state, vault, now):
    seen, active = set(), set()
    device = _state_key(state)
    remote = _folder(vault, name=PRESENCE_DIR) if vault is not None else None
    for folder, presence in ((_folder(state), False), (remote, True)):
        with suppress(OSError):
            for entry in _entries(folder):
                if not entry.is_file():
                    continue
                value = _load(entry.path, presence=presence)
                if value is None:
                    continue
                session = value['session']
                if presence and (value['state'] == device or session in seen):
                    continue
                seen.add(session)
                if now - entry.stat().st_mtime <= ACTIVE_SECONDS and -60 <= now - value['last_at'] <= ACTIVE_SECONDS:
                    active.add(session)
    return len(seen), active


def doctor(state, vault=None, now=None):
    """Read-only: the switch and how many markers look active. Never creates the folder."""
    now = time.time() if now is None else now
    value, valid = read_settings(state)
    markers, active = _sessions(state, vault, now)
    return dict(enabled=value, valid=valid, markers=markers, active=len(active))
