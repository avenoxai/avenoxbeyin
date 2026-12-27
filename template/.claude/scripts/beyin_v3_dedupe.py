"""Remember hashes of delivered note windows per harness and session until compaction or exit (#363, #83).

A clipped passage keeps its prefix. A whole revision also covers other passages unless
the client compacts silently. Exact hashes catch repeats after the final render.
An unreadable ledger suppresses nothing. Notices are independent of the note toggle (#960).
The toggle has its own file: an older release rejects an unknown key in .beyin-preferences.json, so a
rollback would break its doctor and hooks.
"""
from contextlib import suppress
from copy import copy
import hashlib
import json
import os
from pathlib import Path
import stat
import time
try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

SETTINGS_FILE = 'context-dedupe.json'
DELIVERY_DIR = 'session-delivery'
MAX_SESSIONS = 128
MAX_AGE_SECONDS = 24 * 3600
MAX_FILE_BYTES = 262144
MAX_RECORDS = 256    # up to ~750 bytes per id: below MAX_FILE_BYTES
MAX_WINDOWS = 32     # keys remembered per id: one for each passage a turn showed and one for its whole text
WHOLE = '*'          # stands for every window of a revision delivered in full
SILENT_COMPACTION = frozenset(('hermes', 'kiro'))  # they compact without sending any event
WINDOW_PREFIX = 150  # beyin_v3.MIN_CONTEXT_TEXT: clipping keeps at least this much of a window


def _is_link_or_reparse(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))


def _session_file(state, harness, session, create=False):
    if not isinstance(session, str) or not session or session == 'unknown' or len(session) > 512:
        return None
    folder = Path(state) / DELIVERY_DIR
    if _is_link_or_reparse(folder):
        return None
    if create:
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            return None
        if _is_link_or_reparse(folder):
            return None
    digest = hashlib.sha256((str(harness) + '\0' + session).encode('utf-8')).hexdigest()
    path = folder / (digest + '.json')
    return None if _is_link_or_reparse(path) else path


def read_settings(state):
    """Return (enabled, valid). Missing file: off and valid. Damaged file: off and invalid."""
    if os.environ.get('BEYIN_V3_CONTEXT_DEDUPE') == '1':
        return True, True
    return read_file(state)


def read_file(state):
    path = Path(state) / SETTINGS_FILE
    if not path.exists() and not path.is_symlink():
        return False, True
    try:
        if path.is_symlink():
            return False, False
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict) or set(data) - {'schema', 'enabled'} or data.get('schema', 1) != 1 \
                or type(data.get('enabled')) is not bool:
            return False, False
        return data['enabled'], True
    except (ValueError, OSError):
        return False, False


def save_settings(state, enabled):
    if type(enabled) is not bool:
        raise ValueError('enabled must be boolean')
    path = Path(state) / SETTINGS_FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(path, (json.dumps({'schema': 1, 'enabled': enabled}) + '\n').encode('utf-8'), mode=0o600)


def is_enabled(state):
    return read_settings(state)[0]


def receipt_once(state, harness):
    """A rewind keeps the opening of these clients and a compaction repeats it. Notes need the toggle: no hook
    says that a rewind took one out."""
    return is_enabled(state) or _default_receipt(state, harness)


def _default_receipt(state, harness):
    return harness in ('claude', 'codex') and not os.path.lexists(Path(state) / SETTINGS_FILE)


def _window(record):
    text = record.get('text')
    text = text if isinstance(text, str) else ''
    return receipt_key(text[:WINDOW_PREFIX])[:16]


def _exact(record):
    return '=' + receipt_key(str(record.get('text')))[:16]


def _holds(record, passage):
    """A shared heading alone does not count as a delivered passage."""
    from beyin_v3 import CONTEXT_MARKER
    text, shown = str(passage.get('text')), str(record.get('text'))
    return (text.partition('\n\n')[2] or text) in shown or bool(shown) and shown.removesuffix(CONTEXT_MARKER) in text


def receipt_key(receipt):
    return hashlib.sha256(receipt.encode('utf-8')).hexdigest()


def _read_ledger(path, now=None):
    """Return revision windows and independently delivered markers."""
    empty = {}, {}
    if path is None:
        return empty
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_reparse_tag', 0) or info.st_size > MAX_FILE_BYTES:
            return empty
        now = time.time() if now is None else now
        with open(path, 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if (not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened)
                    or opened.st_size > MAX_FILE_BYTES):
                return empty
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            return empty
        value = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(value, dict) or value.get('version') != 1:
            return empty
        at, records = value.get('at'), value.get('records')
        if type(at) not in (int, float) or not 0 <= now - at < MAX_AGE_SECONDS or not isinstance(records, dict):
            return empty
        markers = {key: value[key] for key in ('receipt', 'notice') if isinstance(value.get(key), str)}
        if value.get('learning') is True:
            markers['learning'] = True
        return {rid: entry for rid, entry in records.items()
                if isinstance(entry, dict) and isinstance(entry.get('sha'), str)
                and isinstance(entry.get('windows'), list)}, markers
    except (OSError, ValueError):
        return empty


def _seen(record, windows):
    return WHOLE in windows or _window(record) in windows


def filter_novel(state, harness, session, records, now=None):
    if not records:
        return [], []
    delivered = _read_ledger(_session_file(state, harness, session), now)[0] if is_enabled(state) else {}
    novel, duplicates = [], []
    for record in records:
        rid = record.get('id') if isinstance(record, dict) else None
        entry = delivered.get(rid) if delivered and rid and record.get('source_sha256') else None
        if entry and entry['sha'] == record['source_sha256'] and _seen(record, entry['windows']):
            duplicates.append(record)
        else:
            novel.append(record)
    return novel, duplicates


def drop_delivered(state, harness, session, context, now=None):
    """Use one ledger snapshot for both notes and passages. Prefer a missing match to dropping a note."""
    records = list(context.get('records') or [])
    enabled = is_enabled(state)
    delivered = _read_ledger(_session_file(state, harness, session), now)[0] if enabled and records else {}
    passages = passages_of(context) if enabled else {}
    duplicates, unseen, wider = [], {}, dict(getattr(context, 'wider', {}))
    for r in records:
        rid = r.get('id')
        entry = delivered.get(rid)
        if not entry or entry['sha'] != r.get('source_sha256'):
            continue
        windows = entry['windows']
        given = []
        if rid in passages and WHOLE not in windows:
            exact = _exact(r) in windows
            given = [p for p in passages[rid] if _window(p) in windows or exact and _holds(r, p)]
        if given:
            missing = [p for p in context.matching[rid] if p not in given]
            if missing:
                unseen[rid] = missing[0]
                wider[rid] = [w for w in wider.get(rid, ()) if not any(_holds(w, p) for p in given)]
                continue
        if given or rid and entry['sha'] and _seen(r, windows):
            duplicates.append(r)
    if unseen:
        context = copy(context)
        context['records'] = [unseen.get(r.get('id'), r) for r in records]
        context.sources = tuple(unseen.get(s['id'], s) for s in getattr(context, 'sources', ()))
        context.wider = wider
    return _without(context, duplicates)


def passages_of(context):
    beside = getattr(context, 'beside', {})
    return {key: [*found, *beside.get(key, ())] for key, found in getattr(context, 'matching', {}).items()}


def drop_repeated(state, harness, session, context, shown, now=None):
    delivered = _read_ledger(_session_file(state, harness, session), now=now)[0] if is_enabled(state) else {}
    held = {r['id'] for r in shown if (entry := delivered.get(r.get('id')))
            and entry['sha'] == r.get('source_sha256') and _exact(r) in entry['windows']}
    return _without(context, [r for r in context.get('records') or [] if r.get('id') in held])


def _without(context, duplicates):
    if not duplicates:
        return context, []
    records = list(context.get('records') or [])
    held = {id(r) for r in duplicates}
    novel = [r for r in records if id(r) not in held]
    kept = type(context)(context)
    kept['records'] = novel
    kept_ids = {r.get('id') for r in novel if isinstance(r, dict)}
    # Every per-record attribute travels with its kept record (#530, #574): the final envelope repacks from these.
    for name in ('sources', 'wider', 'matching', 'beside', 'evidence', 'local_feedback',
                 'query', 'project', 'share', 'scores'):
        if not hasattr(context, name):
            continue
        value = getattr(context, name)
        if name in ('sources', 'scores'):
            if value is not None and len(value) == len(records):
                setattr(kept, name, tuple(item for item, r in zip(value, records) if id(r) not in held))
        elif name in ('project', 'share'):
            setattr(kept, name, value)
        elif isinstance(value, dict):
            setattr(kept, name, {key: item for key, item in value.items() if key in kept_ids})
        elif name == 'query' and value is not None:
            kept.query = value
    return kept, duplicates


def receipt_delivered(state, harness, session, receipt, now=None):
    if not isinstance(receipt, str) or not receipt or not receipt_once(state, harness):
        return False
    path = _session_file(state, harness, session)
    return path is not None and _read_ledger(path, now)[1].get('receipt') == receipt_key(receipt)


def notice_delivered(state, harness, session, notice, now=None):
    if not isinstance(notice, str) or not notice:
        return False
    path = _session_file(state, harness, session)
    return path is not None and _read_ledger(path, now)[1].get('notice') == receipt_key(notice)


def learning_delivered(state, harness, session, now=None):
    return 'learning' in _read_ledger(_session_file(state, harness, session), now)[1]


def record_delivered(state, harness, session, records, now=None, receipt=None, notice=None, *, learning=False, passages=None):
    enabled = is_enabled(state)
    if not enabled:
        records = []
    added = {}
    if isinstance(receipt, str) and receipt and (enabled or _default_receipt(state, harness)):
        added['receipt'] = receipt_key(receipt)
    if isinstance(notice, str) and notice:
        added['notice'] = receipt_key(notice)
    if learning:
        added['learning'] = True
    if not records and not added:
        return
    now = time.time() if now is None else now
    path = _session_file(state, harness, session, create=True)
    if path is None:
        return
    existing, markers = _read_ledger(path, now)
    changed = any(markers.get(k) != v for k, v in added.items())
    markers.update(added)
    for r in records:
        if not (isinstance(r, dict) and r.get('id') and isinstance(r.get('source_sha256'), str)):
            continue
        before = existing.pop(r['id'], None)  # re-insert: the dict order is the drop order
        windows = before['windows'] if before is not None and before['sha'] == r['source_sha256'] else []
        whole = r.get('text_truncated') is False and harness not in SILENT_COMPACTION
        held = [_window(p) for p in (passages or {}).get(r['id'], ()) if _holds(r, p)]
        keys = [WHOLE] if whole else list(dict.fromkeys([*held, _window(r), _exact(r)]))
        windows = ([w for w in windows if w not in keys] + keys)[-MAX_WINDOWS:]
        existing[r['id']] = {'sha': r['source_sha256'], 'windows': windows}
        changed = True
    if not changed:
        return
    for rid in list(existing)[:-MAX_RECORDS]:
        del existing[rid]
    payload = {'version': 1, 'harness': harness, 'at': now, 'records': existing}
    payload.update((k, markers[k]) for k in ('receipt', 'notice', 'learning') if k in markers)
    with suppress(OSError, ValueError):
        files = []
        for candidate in path.parent.glob('*.json'):
            if candidate == path:
                continue
            try:
                info = candidate.lstat()
            except OSError:
                continue  # another hook removed it meanwhile
            if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
                continue
            if now - info.st_mtime >= MAX_AGE_SECONDS:
                candidate.unlink(missing_ok=True)
            else:
                files.append((info.st_mtime, candidate))
        files.sort(key=lambda item: item[0], reverse=True)
        for _, candidate in files[MAX_SESSIONS - 1:]:
            candidate.unlink(missing_ok=True)
        write_file(path, (json.dumps(payload) + '\n').encode('utf-8'), mode=0o600, durable=False)


def reset_session(state, harness, session):
    with suppress(OSError, ValueError):
        path = _session_file(state, harness, session)
        if path is not None and stat.S_ISREG(os.lstat(path).st_mode):
            path.unlink(missing_ok=True)


def doctor(state):
    value, valid = read_settings(state)
    result = {'enabled': value, 'valid': valid, 'sessions': 0}
    folder = Path(state) / DELIVERY_DIR
    if folder.is_dir() and not _is_link_or_reparse(folder):
        with suppress(OSError), os.scandir(folder) as listing:
            result['sessions'] = sum(1 for e in listing
                                     if e.name.endswith('.json') and not _is_link_or_reparse(e.path))
    return result
