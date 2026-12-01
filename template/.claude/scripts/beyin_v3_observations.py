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
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re

LEDGER = 'observations.jsonl'
LOCK = 'observations.lock'
FOLDER = 'notes/gozlemler'
TYPES = ('tendency', 'reaction', 'correction')
STATUSES = ('pending', 'approved', 'rejected')
IDENTITY = ('session', 'type', 'text', 'quote')
MAX_PENDING = 50
UNKNOWN = 'unknown observation id'
# Every line boundary of str.splitlines; a run of them becomes one space.
_BREAKS = re.compile(r'[\n\r\v\f\x1c-\x1e\x85  ]+')
_ID = re.compile(r'o-[0-9a-f]{12}', re.ASCII)
_SESSION = re.compile(r'[0-9a-f]{24}', re.ASCII)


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


def _rows(state):
    """{id: last valid row}, in first-seen order.

    Each physical line is decoded on its own, so a torn line (also one cut inside a multibyte
    character) or a foreign row is skipped, as in the learning ledger. A later row counts only
    when it carries the first row's identity; it never replaces the observation with other words.
    """
    rows = {}
    try:
        data = (Path(state) / LEDGER).read_bytes()
    except FileNotFoundError:
        return rows
    for line in data.split(b'\n'):
        try:
            row = json.loads(line.decode('utf-8'))
        except ValueError:
            continue
        if not _valid(row):
            continue
        first = rows.get(row['id'])
        if first is None or all(first[key] == row[key] for key in IDENTITY):
            rows[row['id']] = row
    return rows


def _append(state, row):
    """Append one row under the ledger lock's protection; a torn last line is ended first."""
    path = Path(state) / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(row, ensure_ascii=False) + '\n').encode('utf-8')
    # The user's own words: owner-only from the first append, like the mutation queue.
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, 'O_BINARY', 0), 0o600)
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


def note_source(ident):
    return f'{FOLDER}/{ident}.md'


def _approved_note(vault, ident):
    """True when the approval note of this id is on disk (written, its ledger row maybe not)."""
    from beyin_v3_sync import parse
    root = Path(vault)
    path = root / note_source(ident)
    try:
        if path.is_symlink() or root.resolve() not in path.resolve().parents:
            return False
        metadata, _ = parse(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return metadata.get('kind') == 'inference' and metadata.get('observation_of') == ident


def _reconciled(vault, state):
    """The ledger rows after a missed approval row is recorded; call with the ledger lock held."""
    rows = _rows(state)
    for ident, row in rows.items():
        if row['status'] == 'pending' and _approved_note(vault, ident):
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
              'text': row['text'], 'quote': row['quote'], 'decision': row['status'], 'note': row['note']}
             for row in sorted(rows.values(), key=lambda row: (row['created_at'], row['id']))]
    return [item for item in items if include_decided or item['decision'] == 'pending']


def decide(engine, ident, decision, reason=None):
    """Approve (note, then row) or reject (row only); the same decision again changes nothing."""
    from beyin_v3_notes import locked
    from beyin_v3_sync import _hash
    if decision not in ('approve', 'reject'):
        raise ValueError('decision must be approve or reject')
    if decision == 'reject' and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError('reject requires a reason')
    if decision == 'approve' and reason is not None:
        raise ValueError('approve takes no reason')
    if reason is not None:
        try:
            _refuse_secret(engine.state, reason)
        except ValueError:
            raise ValueError('reason contains a secret') from None
    if not isinstance(ident, str) or not _ID.fullmatch(ident) or ident not in _rows(engine.state):
        raise ValueError(UNKNOWN)  # Before the writer lock leaves its folder in the vault.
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
        written = engine.note_create(source, body, metadata)
        with _lock(engine.state):
            _record(engine.state, dict(row, status='approved', note=source))
    result = {'status': 'written', 'decision': 'approved', 'id': ident, 'source': source, 'sha256': written['sha256']}
    if 'source_sync' in written:
        result['source_sync'] = written['source_sync']
    return result


def opening_counts(vault, state):
    """Read-only, for the session opening and doctor: (approved note sources, newest approval first;
    pending count). Approved: an approval note `notes/gozlemler/<id>.md` of this id with validity
    current and a readable approved_at, read from the folder, so another device that shares the
    vault (and not this ledger) sees it too. Pending: what list shows, corrected in memory only:
    no lock, no ledger row."""
    from beyin_v3_projections import _receipt_instant
    from beyin_v3_sync import parse
    root = Path(vault)
    folder = root / FOLDER
    approved = []
    if folder.is_dir() and not folder.is_symlink():
        for path in sorted(folder.glob('o-*.md')):
            ident = path.stem
            if not _ID.fullmatch(ident) or not _approved_note(vault, ident):
                continue
            try:
                metadata, _ = parse(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            instant = _receipt_instant(metadata.get('approved_at'))
            if metadata.get('validity') == 'current' and instant is not None:
                approved.append((instant, note_source(ident)))
    approved.sort(reverse=True)
    pending = sum(row['status'] == 'pending' and not _approved_note(vault, ident)
                  for ident, row in _rows(state).items())
    return [source for _, source in approved], pending
