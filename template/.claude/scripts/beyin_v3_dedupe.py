"""Session-scoped context deduplication (#363): prevent re-injecting already delivered records.

Each session tracks delivered records under `<state>/session-delivery/`, named by the hash
of harness and session id. The file holds only `{version, harness, at, records: {id: {sha, windows}}, receipt, notice, learning}`;
the raw session id is not stored. A record is a duplicate only if its id, its source_sha256 and its
text window match a delivery earlier in the active session. If the source file was edited on disk, its
sha256 changes and the note is delivered again.

The latest receipt block that a turn appends after its records is a session fact as well: `receipt`
is the sha256 of the receipt text last delivered, so the same receipt is said once per session and
again only when a new receipt (or an edited one) changes that text, or after the ledger is cleared.
Claude Code and Codex get it once without the toggle too (receipt_once).
The receipt coverage notice (`Prior checkpoints may lack structured receipts ...`) is also tracked
under `notice`, independently of the `context-dedupe` toggle (#960): the session hears it once and
not again on later turns even when its count changes, until the ledger is cleared on compaction or
session end. A separate boolean marks a learning review hint that reached this session, without
saving the source or claim. Older releases ignore these keys and still read the records.

Turn context is passage based (#83): one long note answers different prompts with different windows
under the same id and sha. A window is keyed by the hash of its first WINDOW_PREFIX characters, which
budget clipping never touches (the smallest excerpt keeps 150), so another section of a note already
seen is still delivered while the same window, clipped or not, is held back. A note delivered in full
is marked WHOLE instead: every section of that revision is already in the session. Not so for a client
in SILENT_COMPACTION, whose ledger outlives what the session still holds.
A note may leave in another form than the search had it (less room, another start), so a section is also
kept by the hash of its whole text: what the final text would repeat word for word is held back as well.
The ledger keeps at most MAX_RECORDS ids and MAX_WINDOWS windows per id (oldest dropped first), so it
never outgrows MAX_FILE_BYTES and silently resets; session files older than MAX_AGE_SECONDS are pruned
on write.

The toggle lives in `<state>/context-dedupe.json` (default off), never in `.beyin-preferences.json`:
an older release rejects unknown preference keys, so a rollback would break its doctor and hooks.
Every function here fails open: any error in reading or writing the ledger returns all records as novel
and the receipt as new.
The session ledger is cleared on compaction (PreCompact or SessionStart with source: compact) and on SessionEnd.
"""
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
    """read_settings without the environment variable: what the file itself says."""
    path = Path(state) / SETTINGS_FILE
    if not path.exists() and not path.is_symlink():
        return False, True
    try:
        if path.is_symlink():
            raise ValueError('symlink')
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict) or set(data) - {'schema', 'enabled'} or data.get('schema', 1) != 1 \
                or type(data.get('enabled')) is not bool:
            raise ValueError('shape')
        return data['enabled'], True
    except (ValueError, OSError):
        return False, False


def save_settings(state, enabled):
    """Atomically persist enabled setting."""
    if type(enabled) is not bool:
        raise ValueError('enabled must be boolean')
    path = Path(state) / SETTINGS_FILE
    folder = path.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(path, (json.dumps({'schema': 1, 'enabled': enabled}) + '\n').encode('utf-8'), mode=0o600)


def is_enabled(state):
    """Convenience predicate for hook fastpath."""
    enabled, _ = read_settings(state)
    return enabled


def receipt_once(state, harness):
    """The receipt stands in the opening of these clients: a rewind keeps that, a compaction repeats it. A note
    is different, no hook says that a rewind took it out of the conversation, so notes need the toggle."""
    return is_enabled(state) or harness in ('claude', 'codex') and not os.path.lexists(Path(state) / SETTINGS_FILE)


def _window(record):
    text = record.get('text')
    text = text if isinstance(text, str) else ''
    return hashlib.sha256(text[:WINDOW_PREFIX].encode('utf-8')).hexdigest()[:16]


def _exact(record):
    return '=' + hashlib.sha256(str(record.get('text')).encode('utf-8')).hexdigest()[:16]


def _holds(record, passage):
    """Whether the delivered text carries this passage, whole or cut; its heading may be shared, so only the body counts."""
    from beyin_v3 import CONTEXT_MARKER
    text, shown = str(passage.get('text')), str(record.get('text'))
    return (text.partition('\n\n')[2] or text) in shown or bool(shown) and shown.removesuffix(CONTEXT_MARKER) in text


def receipt_key(receipt):
    """Stable key of a rendered receipt block: its text names the receipt source and carries its body."""
    return hashlib.sha256(receipt.encode('utf-8')).hexdigest()


def _read_ledger(path, now=None):
    """Records, receipt key, coverage key and learning notice flag for this session."""
    try:
        if path is None:
            return {}, None, None, False
        info = os.lstat(path)
        if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0)
                or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES):
            return {}, None, None, False
        now = time.time() if now is None else now
        with open(path, 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if (not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened)
                    or opened.st_size > MAX_FILE_BYTES):
                return {}, None, None, False
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            return {}, None, None, False
        value = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(value, dict) or value.get('version') != 1:
            return {}, None, None, False
        at = value.get('at')
        if type(at) not in (int, float) or not 0 <= now - at < MAX_AGE_SECONDS:
            return {}, None, None, False
        records = value.get('records')
        if not isinstance(records, dict):
            return {}, None, None, False
        receipt = value.get('receipt')
        notice = value.get('notice')
        return ({rid: entry for rid, entry in records.items()
                 if isinstance(entry, dict) and isinstance(entry.get('sha'), str)
                 and isinstance(entry.get('windows'), list)},
                receipt if isinstance(receipt, str) else None,
                notice if isinstance(notice, str) else None, value.get('learning') is True)
    except (OSError, ValueError):
        return {}, None, None, False


def filter_novel(state, harness, session, records, now=None):
    """Separate records into (novel, duplicates).

    A record is a duplicate only if both its id and its source_sha256 were already recorded
    in this session's delivery ledger. Fail open: on any error, all records are novel.
    """
    if not records:
        return [], []
    if not is_enabled(state):
        return list(records), []
    delivered = _read_ledger(_session_file(state, harness, session), now=now)[0]
    if not delivered:
        return list(records), []
    novel, duplicates = [], []
    for r in records:
        if not isinstance(r, dict):
            novel.append(r)
            continue
        rid = r.get('id')
        sha = r.get('source_sha256')
        entry = delivered.get(rid) if rid and sha else None
        if entry is not None and entry['sha'] == sha and (WHOLE in entry['windows'] or _window(r) in entry['windows']):
            duplicates.append(r)
        else:
            novel.append(r)
    return novel, duplicates


def drop_delivered(state, harness, session, context, now=None):
    """Return (context without held-back records, duplicates).

    The returned context keeps the same type, unclipped `sources`, and the `wider`
    and `evidence` attributes of kept records (beyin_v3.PackedContext), so render_context repacks
    them from the originals and hands the budget of the held-back records to the new ones instead
    of re-clipping earlier clips.

    A record joins the passages that match with those around them, so it may begin with one the
    session has and still bring something new, or the other way round. A note whose matching
    passages were all given is held back; of another one only a missing one goes, without the
    versions that repeat what was given.
    """
    records = list(context.get('records') or [])
    duplicates = filter_novel(state, harness, session, records, now=now)[1]
    passages = passages_of(context) if is_enabled(state) else {}
    delivered = _read_ledger(_session_file(state, harness, session), now=now)[0] if passages else {}
    held, unseen, wider = {id(r) for r in duplicates}, {}, dict(getattr(context, 'wider', {}))
    for r in records:
        entry = delivered.get(r.get('id'))
        if not entry or entry['sha'] != r.get('source_sha256') or WHOLE in entry['windows'] or r['id'] not in passages:
            continue
        given = [p for p in passages[r['id']] if _window(p) in entry['windows']
                 or _exact(r) in entry['windows'] and _holds(r, p)]
        missing = [p for p in context.matching[r['id']] if p not in given]
        if given and missing:
            held.discard(id(r))
            unseen[r['id']] = missing[0]
            wider[r['id']] = [w for w in wider.get(r['id'], ()) if not any(_holds(w, p) for p in given)]
        elif given:
            held.add(id(r))
    duplicates = [r for r in records if id(r) in held]
    return _without(_swapped(context, unseen, wider) if unseen else context, duplicates)


def passages_of(context):
    """id -> every passage a turn may show of that note, each a record of its own: those that match, then those around."""
    beside = getattr(context, 'beside', {})
    return {key: [*found, *beside.get(key, ())] for key, found in getattr(context, 'matching', {}).items()}


def _swapped(context, replacements, wider):
    """The context with these records (id -> record) in place of its own, in the same rank order."""
    swapped = type(context)(context)
    swapped.__dict__.update(context.__dict__)
    swapped['records'] = [replacements.get(r.get('id'), r) if isinstance(r, dict) else r
                          for r in context['records']]
    swapped.sources = tuple(replacements.get(s['id'], s) for s in getattr(context, 'sources', ()))
    swapped.wider = wider
    return swapped


def drop_repeated(state, harness, session, context, shown, now=None):
    """drop_delivered for the records as rendered: the ones this session was given word for word before."""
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
    sources = getattr(context, 'sources', ())
    if len(sources) == len(records):
        kept.sources = tuple(s for s, r in zip(sources, records) if id(r) not in held)
    kept_ids = {r.get('id') for r in novel if isinstance(r, dict)}
    # Every per-record attribute travels with its kept record (#530, #574): the
    # final envelope repacks from these, so a dropped record must not take a
    # retained record's second passage or evidence ranges with it.
    for name in ('wider', 'matching', 'beside', 'evidence', 'local_feedback'):
        value = getattr(context, name, None)
        if isinstance(value, dict):
            setattr(kept, name, {key: item for key, item in value.items() if key in kept_ids})
    query = getattr(context, 'query', None)
    if isinstance(query, dict):
        kept.query = {key: item for key, item in query.items() if key in kept_ids}
    elif query is not None:
        kept.query = query
    if hasattr(context, 'project'):
        kept.project = context.project
    if hasattr(context, 'share'):
        kept.share = context.share
    scores = getattr(context, 'scores', None)
    if scores is not None and len(scores) == len(records):
        kept.scores = tuple(score for score, r in zip(scores, records) if id(r) not in held)
    return kept, duplicates


def receipt_delivered(state, harness, session, receipt, now=None):
    """True only if this exact receipt text was already delivered in the session. Fail open: False."""
    if not isinstance(receipt, str) or not receipt or not receipt_once(state, harness):
        return False
    path = _session_file(state, harness, session)
    if path is None:
        return False
    return _read_ledger(path, now=now)[1] == receipt_key(receipt)


def notice_delivered(state, harness, session, notice, now=None):
    """True only if this notice key was already delivered in the session.

    Applies regardless of the context-dedupe toggle (#960). Fail open: False.
    """
    if not isinstance(notice, str) or not notice:
        return False
    path = _session_file(state, harness, session)
    if path is None:
        return False
    return _read_ledger(path, now=now)[2] == receipt_key(notice)


def learning_delivered(state, harness, session, now=None):
    """Learning and receipt coverage notices must not clear each other."""
    return _read_ledger(_session_file(state, harness, session), now=now)[3]


def record_delivered(state, harness, session, records, now=None, receipt=None, notice=None, *, learning=False, passages=None):
    """Update the session delivery ledger with newly delivered records and, when the turn
    showed them, the receipt and notice keys. `passages` (passages_of) names the passages a
    delivered record may join, so each one it holds counts as given.

    Records are recorded only when context-dedupe is enabled, receipts as receipt_once says; session
    notices always, so they stay once-per-session even when dedupe is off (#960). Fail open.
    """
    if not is_enabled(state):
        records = []
    receipt = receipt_key(receipt) if isinstance(receipt, str) and receipt and receipt_once(state, harness) else None
    notice = receipt_key(notice) if isinstance(notice, str) and notice else None
    if not records and receipt is None and notice is None and not learning:
        return
    now = time.time() if now is None else now
    path = _session_file(state, harness, session, create=True)
    if path is None:
        return
    existing, delivered_receipt, delivered_notice, delivered_learning = _read_ledger(path, now=now)
    changed = ((receipt is not None and receipt != delivered_receipt)
               or (notice is not None and notice != delivered_notice) or (learning and not delivered_learning))
    receipt = receipt or delivered_receipt
    notice = notice or delivered_notice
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
    for rid in list(existing)[:max(0, len(existing) - MAX_RECORDS)]:
        del existing[rid]
    payload = {
        'version': 1,
        'harness': harness,
        'at': now,
        'records': existing,
    }
    if receipt is not None:
        payload['receipt'] = receipt
    if notice is not None:
        payload['notice'] = notice
    if learning or delivered_learning:
        payload['learning'] = True
    try:
        parent = path.parent
        files = []
        for candidate in parent.glob('*.json'):
            if candidate == path or _is_link_or_reparse(candidate):
                continue
            try:
                info = os.lstat(candidate)
                if not stat.S_ISREG(info.st_mode):
                    continue
                mtime = info.st_mtime
            except OSError:
                continue  # another hook removed it meanwhile
            if now - mtime >= MAX_AGE_SECONDS:
                candidate.unlink(missing_ok=True)
            else:
                files.append((mtime, candidate))
        files.sort(key=lambda item: item[0], reverse=True)
        for _, candidate in files[MAX_SESSIONS - 1:]:
            candidate.unlink(missing_ok=True)
        write_file(path, (json.dumps(payload) + '\n').encode('utf-8'), mode=0o600, durable=False)
    except (OSError, ValueError):
        pass


def reset_session(state, harness, session):
    """Remove the delivery ledger for a session (e.g. on compaction or session end)."""
    try:
        path = _session_file(state, harness, session)
        if path is not None and stat.S_ISREG(os.lstat(path).st_mode):
            path.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def doctor(state):
    """Read-only: status of the dedupe toggle and number of cached session delivery ledgers."""
    value, valid = read_settings(state)
    result = {'enabled': value, 'valid': valid, 'sessions': 0}
    folder = Path(state) / DELIVERY_DIR
    if folder.is_dir() and not _is_link_or_reparse(folder):
        try:
            with os.scandir(folder) as listing:
                result['sessions'] = sum(
                    1 for e in listing if e.name.endswith('.json') and not _is_link_or_reparse(e.path)
                )
        except OSError:
            pass
    return result
