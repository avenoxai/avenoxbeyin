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


def _rows(state, ledger=LEDGER, valid=_valid, identity=IDENTITY):
    """{id: last valid row}, in first-seen order.

    Each physical line is decoded on its own, so a torn line (also one cut inside a multibyte
    character) or a foreign row is skipped, as in the learning ledger. A later row counts only
    when it carries the first row's identity; it never replaces the observation with other words.
    """
    rows = {}
    path = Path(state) / ledger
    if path.is_symlink():
        return rows  # a linked ledger could be any file; like the lock file, it is never followed
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return rows
    for line in data.split(b'\n'):
        try:
            row = json.loads(line.decode('utf-8'))
        except ValueError:
            continue
        if not valid(row):
            continue
        first = rows.get(row['id'])
        if first is None or all(first[key] == row[key] for key in identity):
            rows[row['id']] = row
    return rows


def _append(state, row, ledger=LEDGER):
    """Append one row under the ledger lock's protection; a torn last line is ended first."""
    path = Path(state) / ledger
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise OSError('observation ledger must not be a link')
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
            and _instant(row.get('created_at')) is not None
            and (row.get('asked_at') is None or _instant(row['asked_at']) is not None)
            and (row.get('answer') is None or (isinstance(row['answer'], str) and bool(_ID.fullmatch(row['answer'])))))


def _questions(state):
    """{id: last valid question row}; a later row never changes a question's words."""
    return _rows(state, QUESTIONS, _valid_question, ('text', 'created_at'))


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
    ident = 'q-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]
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
    rows = sorted((row for row in _questions(state).values() if row['status'] == 'open'),
                  key=lambda row: (row['created_at'], row['id']))
    listed = []
    for row in rows:
        item = {'id': row['id'], 'date': receipt_day(row['created_at'], _local_zone()), 'asked_at': row['asked_at']}
        item.update(text=row['text']) if _clean(state, row) else item.update(withheld=True)
        listed.append(item)
    return listed


def opening_question(state, now=None):
    """(id, text, open count) of the question the opening shows, or None; read-only.

    The open question never asked comes first (oldest first), else the one asked longest ago, and
    only when that was at least 7 days ago. Every render and every session gets the same answer
    until the agent records `asked`, `answer` or `drop`."""
    now = now or datetime.now(timezone.utc)
    candidates = [row for row in _questions(state).values() if row['status'] == 'open' and _clean(state, row)]
    waiting = [(_instant(row['asked_at']), row) for row in candidates]
    waiting = [(last, row) for last, row in waiting if last is None or now - last >= QUIET]
    if not waiting:
        return None
    last, row = min(waiting, key=lambda item: (item[0] is not None, item[0] or now, item[1]['created_at'], item[1]['id']))
    return row['id'], row['text'], len(candidates)
