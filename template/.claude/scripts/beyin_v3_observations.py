"""What the user showed in a session, and the user's decision on it (Refs #94).

`add` keeps a pending observation (the agent's one-line reading `text` and the user's exact words
`quote`) as a row of the machine-local, append-only ledger `state/observations.jsonl`; the last
row per id wins. Like a learning candidate it is local state, never a vault source, so nothing
pending reaches context or another device. `decide` writes one ordinary `kind: inference` note
under notes/gozlemler/ through note_create (`validity: current` with `approved_at`, or the #91
rejected fields) and then appends the decision row. The note is the decision: a ledger row that
disagrees with the note (a crash between the two writes, a later note-edit) is corrected from
the note by the next list or decision.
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
MAX_PENDING = 50
UNKNOWN = 'unknown observation id'
# Every line boundary of str.splitlines; a run of them becomes one space.
_BREAKS = re.compile(r'[\n\r\v\f\x1c-\x1e\x85  ]+')
_ID = re.compile(r'o-[0-9a-f]{12}', re.ASCII)
_SESSION = re.compile(r'[0-9a-f]{24}', re.ASCII)


def _lock(state):
    from beyin_v3_learning import _ledger_lock
    return _ledger_lock(Path(state), lock_name=LOCK)


def _rows(state):
    """{id: last row}, in first-seen order. Blank, torn or foreign lines are skipped, as in the learning ledger."""
    rows = {}
    try:
        with open(Path(state) / LEDGER, encoding='utf-8') as ledger:
            for line in ledger:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(row.get('id'), str) and _ID.fullmatch(row['id']):
                    rows[row['id']] = row
    except FileNotFoundError:
        pass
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


def _decisions(vault):
    """{id: (decision, note source)} from the decision notes on disk."""
    from beyin_v3 import _rejected_inference
    from beyin_v3_sync import parse
    folder = Path(vault) / FOLDER
    decided = {}
    if not folder.is_dir() or folder.is_symlink():
        return decided
    for path in sorted(folder.glob('*.md')):
        try:
            if path.is_symlink():
                continue
            metadata, _ = parse(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        ident = metadata.get('observation_of')
        if (metadata.get('kind') == 'inference' and isinstance(ident, str) and _ID.fullmatch(ident)
                and ident not in decided):
            decided[ident] = ('rejected' if _rejected_inference(metadata) else 'approved',
                              path.relative_to(vault).as_posix())
    return decided


def _reconciled(vault, state):
    """The ledger rows after any decision note they miss is recorded; call with the ledger lock held."""
    rows = _rows(state)
    decided = _decisions(vault)
    for ident, row in rows.items():
        # No decision note (never written, or removed by hand): the observation waits again.
        decision, note = decided.get(ident, ('pending', None))
        if (row.get('status'), row.get('note')) != (decision, note):
            rows[ident] = dict(row, status=decision, note=note)
            _append(state, rows[ident])
    return rows


def _fold(value):
    return _BREAKS.sub(' ', value) if isinstance(value, str) else value


def add(vault, state, session, kind, text, quote):
    """Keep one pending observation; the same input again returns its id and writes nothing."""
    from beyin_v3_notes import require_utf8_text
    from beyin_v3_secrets import redact as redact_secrets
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
        if redact_secrets(value, state)[1] or redact_secrets(_fold(value), state)[1]:
            raise ValueError('observation contains a secret')
        folded[field] = value if field == 'text' else _fold(value)
        stored = folded[field]
        if not stored.strip() or len(stored) > limit or stored.splitlines() != [stored]:
            raise ValueError(f'observation {field} must be one line of 1 to {limit} characters')
    text, quote = folded['text'], folded['quote']
    ident = 'o-' + hashlib.sha256('\u0000'.join((session, kind, text, quote)).encode('utf-8')).hexdigest()[:12]
    with _lock(state):
        rows = _reconciled(vault, state)
        if ident in rows:
            return {'status': 'unchanged', 'id': ident, 'decision': rows[ident].get('status')}
        if sum(row.get('status') == 'pending' for row in rows.values()) >= MAX_PENDING:
            raise ValueError(f'at most {MAX_PENDING} observations can wait for a decision')
        _append(state, {'id': ident, 'session': session, 'type': kind, 'text': text, 'quote': quote,
                        'created_at': datetime.now(timezone.utc).isoformat(), 'status': 'pending', 'note': None})
    return {'status': 'added', 'id': ident, 'decision': 'pending'}


def list_items(vault, state, include_decided=False):
    from beyin_v3_projections import _local_zone, receipt_day
    with _lock(state):
        rows = _reconciled(vault, state)
    items = [{'id': row['id'], 'date': receipt_day(row.get('created_at'), _local_zone()), 'type': row.get('type'),
              'text': row.get('text'), 'quote': row.get('quote'), 'decision': row.get('status'), 'note': row.get('note')}
             for row in sorted(rows.values(), key=lambda row: (str(row.get('created_at')), row['id']))]
    return [item for item in items if include_decided or item['decision'] == 'pending']


def decide(engine, ident, decision, reason=None):
    """Write the decision note of one observation, then its ledger row; the same decision again returns that note."""
    from beyin_v3_notes import locked
    from beyin_v3_secrets import redact as redact_secrets
    from beyin_v3_sync import _hash
    from beyin_v3_yakala import _unique, slug
    if decision not in ('approve', 'reject'):
        raise ValueError('decision must be approve or reject')
    if decision == 'reject' and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError('reject requires a reason')
    if decision == 'approve' and reason is not None:
        raise ValueError('approve takes no reason')
    if reason is not None and redact_secrets(reason, engine.state)[1]:
        raise ValueError('reason contains a secret')
    if not isinstance(ident, str) or not _ID.fullmatch(ident) or ident not in _rows(engine.state):
        raise ValueError(UNKNOWN)  # Before the writer lock leaves its folder in the vault.
    wanted = 'approved' if decision == 'approve' else 'rejected'
    # One writer at a time decides and writes: a parallel approve and reject leave one note.
    with locked(engine):
        with _lock(engine.state):
            row = _reconciled(engine.root, engine.state)[ident]
        if row['status'] != 'pending':
            if row['status'] != wanted:
                raise ValueError(f"observation already {row['status']}: {row['note']}; change the decision with note-edit")
            raw = (engine.root / row['note']).read_bytes()
            return {'status': 'unchanged', 'decision': wanted, 'id': ident, 'source': row['note'], 'sha256': _hash(raw)}
        now = datetime.now(timezone.utc).isoformat()
        metadata = {'kind': 'inference'}
        if decision == 'approve':
            metadata.update(validity='current', approved_at=now)
        else:
            metadata.update(validity='rejected', rejected_reason=reason, rejected_at=now)
        metadata.update(observation_type=row['type'], observation_of=ident,
                        evidence=[{'session': row['session'], 'quote': row['quote']}], visibility='internal')
        body = f"# {row['text']}\n\n{row['text']}\n\nKanıt: \"{row['quote']}\""
        path = _unique(engine.root / FOLDER / (slug(row['text']) + '.md'))
        source = path.relative_to(engine.root).as_posix()
        written = engine.note_create(source, body, metadata)
        with _lock(engine.state):
            _append(engine.state, dict(row, status=wanted, note=source))
    return {'status': 'written', 'decision': wanted, 'id': ident, 'source': source, 'sha256': written['sha256']}
