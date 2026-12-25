"""Opt-in conversation checkpoints: metadata-only hints, explicit short Markdown writes.

This prototype never reads transcript message bodies or infers what a conversation meant. The
switch and counters stay in state; only an explicit write creates a searchable
source. Unknown turn origins are deliberately silent. Older Claude Code transcripts are read only
by the separate, explicitly invoked backfill (beyin_v3_chat_backfill), never from a hook.
"""
from contextlib import contextmanager, nullcontext
from datetime import date, datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

try:
    from beyin_v3_files import about
except ImportError:  # not beside this module: an interrupted update
    about = nullcontext

SETTINGS = 'chat-trace.json'
SESSIONS = 'chat-trace-sessions'
MAX_PARAGRAPH = 450
MAX_NOTE_BYTES = 256_000
ANTIGRAVITY_META_LIMIT = 65_536
WRITER_WAIT = 15  # seconds an explicit write waits for another session's write
# (originator, source) in the session metadata of the interactive Codex terminal. The TUI names itself codex-tui
# (read in the 0.163.0 and 0.177.0 sources); its source is vscode when it runs through the shared app-server.
CODEX_TERMINAL = (('codex_cli_rs', 'cli'), ('codex-tui', 'cli'), ('codex-tui', 'vscode'))


def _read(path, limit=4096):
    from beyin_v3_notes import _unlinked
    _unlinked(path)
    with path.open(encoding='utf-8-sig') as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('chat trace metadata is too large')
    return json.loads(raw)


def settings(state):
    """Read without creating anything; malformed/unknown settings disable the feature."""
    try:
        value = _read(Path(state) / SETTINGS)
        valid = (isinstance(value, dict) and set(value) == {'schema', 'enabled'}
                 and type(value['schema']) is int and value['schema'] == 1
                 and type(value['enabled']) is bool)
        return {'enabled': value['enabled'] if valid else False, 'valid': valid}
    except FileNotFoundError:
        return {'enabled': False, 'valid': True}
    except (OSError, ValueError):
        return {'enabled': False, 'valid': False}


def require_enabled(state, message):
    current = settings(state)
    if not current['enabled']:
        with nullcontext() if current['valid'] else about(Path(state) / SETTINGS):  # off, or damaged
            raise ValueError(message)


def configure(state, enabled):
    from beyin_v3_notes import _unlinked
    from beyin_v3_sync import atomic
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    with about(state / SETTINGS):
        _unlinked(state / SETTINGS)
        atomic(state / SETTINGS, json.dumps({'schema': 1, 'enabled': bool(enabled)}) + '\n')
    return settings(state)


def _human_content(payload):
    """Reject synthetic and delegated messages before considering an opt-out."""
    from beyin_v3_hook import is_harness_text, prompt_text
    origin = payload.get('origin')
    kind = origin.get('kind') if isinstance(origin, dict) else origin
    if (payload.get('no_memory') is True or payload.get('agent_id') or payload.get('agent_type')
            or not prompt_text(payload).strip() or kind in ('task-notification', 'peer', 'coordinator')
            or is_harness_text(prompt_text(payload))):
        return False
    return True


def _scan_antigravity_lines(raw):
    """True when a JSON object row carries USER_INPUT + USER_EXPLICIT; None on bad JSON."""
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            return None
        if not isinstance(row, dict):
            return None
        if row.get('type') == 'USER_INPUT' and row.get('source') == 'USER_EXPLICIT':
            return True
    return False


def _antigravity_human_transcript(value):
    """Verify bounded metadata of an Antigravity transcript; never retain message bodies."""
    if not isinstance(value, str) or '\0' in value or value.startswith(('\\\\', '//')):
        return False
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != '.jsonl' or path.drive.startswith(('\\', '//')):
        return False
    try:
        info = path.lstat()
        reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        if (not stat.S_ISREG(info.st_mode)
                or getattr(info, 'st_reparse_tag', 0)
                or getattr(info, 'st_file_attributes', 0) & reparse
                or path.resolve(strict=True) != path):
            return False
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        flags |= getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return False
            head = handle.read(ANTIGRAVITY_META_LIMIT + 1)
            more = len(head) > ANTIGRAVITY_META_LIMIT
            if more:
                head = head[:ANTIGRAVITY_META_LIMIT]
                if not head.endswith(b'\n'):
                    head = head.rsplit(b'\n', 1)[0] if b'\n' in head else b''
            found = _scan_antigravity_lines(head)
            if found is True:
                return True
            if found is None or not more:
                return False
            tail_offset = opened.st_size - ANTIGRAVITY_META_LIMIT
            if tail_offset <= 0:
                return False
            handle.seek(tail_offset - 1)
            chunk = handle.read(ANTIGRAVITY_META_LIMIT + 2)
        tail_more = len(chunk) > ANTIGRAVITY_META_LIMIT + 1
        if tail_more:
            chunk = chunk[:ANTIGRAVITY_META_LIMIT + 1]
        _, sep, tail = chunk.partition(b'\n')
        if not sep:
            return False
        if tail_more and not tail.endswith(b'\n'):
            tail = tail.rsplit(b'\n', 1)[0] if b'\n' in tail else b''
        return _scan_antigravity_lines(tail) is True
    except (OSError, RuntimeError, ValueError):
        return False


def codex_meta(payload):
    """The session metadata of the file Codex names in this payload; {} when missing, unreadable or another session's.

    Codex 0.163.0 does not include originator in UserPromptSubmit JSON. Read only
    the bounded first metadata line; no message body or transcript is retained.
    """
    try:
        from beyin_v3_notes import _unlinked
        raw = payload.get('transcript_path')
        if not isinstance(raw, str) or not Path(raw).is_absolute() or not raw.endswith('.jsonl'):
            return {}
        path = Path(raw)
        _unlinked(path)
        if not stat.S_ISREG(path.stat().st_mode):
            return {}
        with path.open('rb') as source:
            line = source.readline(65_537)
        if len(line) > 65_536:
            return {}
        record = json.loads(line)
        meta = record.get('payload', {})
        return meta if (record.get('type') == 'session_meta' and isinstance(meta, dict)
                        and meta.get('id') == payload.get('session_id')) else {}
    except (OSError, ValueError, AttributeError, RecursionError):
        return {}


def human_turn(harness, payload):
    """Conservative pilot policy; these signals are not a client-wide identity API."""
    if not _human_content(payload):
        return False
    if harness == 'claude':
        entry = os.environ.get('CLAUDE_CODE_ENTRYPOINT', '')
        attended = os.environ.get('CLAUDE_CODE_SESSION_ATTENDED', '').lower()
        if entry in ('sdk-cli', 'cli') or attended in ('0', 'false'):
            return False
        return entry == 'claude-desktop' or attended in ('1', 'true')
    if harness == 'antigravity':
        from beyin_v3_hook import _antigravity_nonhuman_turn, prompt_text
        check = (payload if isinstance(payload.get('lastUserInput'), str)
                 else dict(payload, lastUserInput=prompt_text(payload)))
        if _antigravity_nonhuman_turn(check, 'PreInvocation'):
            return False
        return _antigravity_human_transcript(payload.get('transcriptPath'))
    if harness != 'codex' or payload.get('originator') == 'codex_exec' or payload.get('agent_id'):
        return False
    meta = codex_meta(payload)
    return (meta.get('originator'), meta.get('source')) in CODEX_TERMINAL


@contextmanager
def _lock(state, wait=None):
    """Process lock. An explicit writer waits for its turn; the prompt hook passes wait=0, so a
    busy writer can never hold it up."""
    from beyin_v3_notes import _unlinked
    folder = Path(state) / SESSIONS
    _unlinked(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = folder / 'writer.lock'
    _unlinked(lock)
    with lock.open('a+b') as handle:
        deadline = time.monotonic() + (WRITER_WAIT if wait is None else wait)
        while True:
            try:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise  # no locks here at all (a network share): waiting does not help
                if time.monotonic() >= deadline:
                    raise TimeoutError('another session is still writing a chat trace; '
                                       'this trace was not written, run the command again') from None
                time.sleep(0.05)
        try:
            yield folder
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _marker(folder, harness, session, now):
    if harness not in ('claude', 'codex', 'antigravity') or not re.fullmatch(r'[0-9a-f]{24}', session):
        raise ValueError('use the 24-character Receipt session value and its harness')
    path = folder / (harness + '-' + session + '.json')
    try:
        with about(path):
            value = _read(path)
        if (not isinstance(value, dict) or value.get('schema') != 1
                or any(type(value.get(k)) is not int or not 0 <= value[k] <= 1_000_000
                       for k in ('turns', 'covered', 'notices', 'next_due'))
                or value['covered'] > value['turns'] or value['notices'] > 3
                or type(value.get('since')) not in (int, float)
                or not 0 <= value['since'] <= now
                or type(value.get('suppressed')) is not bool
                or not isinstance(value.get('last_event'), str)):
            with about(path):
                raise ValueError('invalid chat trace counter; remove this session marker to reset')
    except FileNotFoundError:
        value = {'schema': 1, 'turns': 0, 'covered': 0, 'notices': 0, 'next_due': 2,
                 'since': now, 'suppressed': False, 'last_event': ''}
    return path, value


def _reminder_opt_out(state, session):
    """[kaydetme] the receipt reminder hook marked for this Receipt session, also while chat trace was off.

    Its marker is named by the whole sha256 of the raw session id; the Receipt session is its first 24 digits.
    """
    from beyin_v3_hook import reminder_opt_out
    folder = Path(state) / 'receipt-reminders'
    try:
        try:
            listing = os.scandir(folder)
        except FileNotFoundError:
            return False
        digests = set()
        with listing:
            for entry in listing:
                name = entry.name
                candidate = name.lower()
                if candidate.startswith(session) and re.fullmatch(r'[0-9a-f]{64}\..+', candidate):
                    if name == candidate and name[64:] == '.optout':
                        return True  # The listing already proves the explicit marker exists.
                    # Let lstat resolve case variants according to the filesystem.
                    digests.add(candidate[:64])
        return any(reminder_opt_out(folder, digest, strict=True) for digest in digests)
    except OSError:
        raise ValueError('receipt reminder opt-out markers cannot be read; chat trace write refused') from None


def hint(state, harness, payload):
    """Only called on UserPromptSubmit. Fail open; never return a Stop decision."""
    if not settings(state)['enabled']:
        return ''
    from beyin_v3_hook import _get_session_receipt, _local_cli, has_opt_out, prompt_text
    from beyin_v3_sync import atomic
    suppress = has_opt_out(prompt_text(payload))
    # Human refusal survives silent clients, but agent quotations cannot opt out.
    if not _human_content(payload) or (not suppress and not human_turn(harness, payload)):
        return ''
    raw_session = payload.get('session_id')
    if not isinstance(raw_session, str) or raw_session in ('', 'unknown') or len(raw_session) > 512:
        return ''
    digest = hashlib.sha256(raw_session.encode()).hexdigest()
    session = digest[:24]
    try:
        from beyin_v3_hook import reminder_opt_out
        # [kaydetme] said while chat trace was off: the receipt reminder hook marked it.
        suppress = suppress or reminder_opt_out(Path(state) / 'receipt-reminders', digest, strict=True)
        with _lock(state, wait=0) as folder:
            now = time.time()
            path, value = _marker(folder, harness, session, now)
            if value['suppressed']:
                return ''
            if suppress:
                value['suppressed'] = True
                atomic(path, json.dumps(value))
                return ''
            event_id = payload.get('event_id') or payload.get('turn_id')
            if (not isinstance(event_id, str) or not event_id) and harness == 'antigravity':
                steps = payload.get('initialNumSteps')
                if type(steps) is int and steps >= 0:
                    event_id = f'antigravity:{steps}'
            event = hashlib.sha256(event_id.encode()).hexdigest() if isinstance(event_id, str) and event_id else ''
            if event and event == value['last_event']:
                return ''
            # A receipt closes the counted turns before this prompt, not this new turn.
            if _get_session_receipt(Path(state) / 'memory.sqlite3', harness, session, value['since'], raw_session):
                value.update(covered=value['turns'], since=now, next_due=value['turns'] + 2)
            value['turns'] += 1
            value['last_event'] = event
            due = value['turns'] >= value['next_due'] and value['notices'] < 3
            if due:
                value['notices'] += 1
                value['next_due'] = value['turns'] + 8
            atomic(path, json.dumps(value))
            if due:
                return ('[Sohbet izi] Anlamli bir sonuc varsa tek kisa paragrafla kaydet: '
                        + _local_cli('python3 beyin.py chat-trace write') + ' --harness ' + harness + ' --session ' + session +
                        ' --file IZ_DOSYASI. Tarihle birlikte en cok 450 karakter; hassas bilgiyi ekleme. '
                        'Kaydedilecek sonuc yoksa devam et. [kaydetme] bu oturumun iz ipuclarini susturur.\n')
    except Exception:
        pass
    return ''


def write(vault, state, harness, session, text, *, day=None, record=None, checkpoint_key=None,
          secret_policy=None):
    """Append only the explicitly supplied summary through the existing source writer.

    `day` is set only by the explicit backfill (#599): a past session's own first day, so its
    trace lands in that month instead of the day the summary was written. It also passes `record`
    (#766): a callable run under this same writer lock once the note is confirmed, so the backfill
    ledger entry and the note can never be separated by another process taking the lock between them.
    A unified checkpoint pins its original journal date across retries using a content key.
    """
    require_enabled(state, 'chat trace is off; explicitly enable it before writing')
    if not isinstance(text, str) or len(text) > 4096 or not text.strip():
        raise ValueError('supply a short nonempty summary, never a transcript')
    current = datetime.now().astimezone().date()
    if day is not None and (type(day) is not date or not date(2000, 1, 1) <= day <= current):
        raise ValueError('a trace can be dated only to a past session day')
    today = (day or current).isoformat()
    paragraph = today + ': ' + ' '.join(text.split())
    if len(paragraph) > MAX_PARAGRAPH:
        raise ValueError('dated trace paragraph exceeds 450 characters; shorten it explicitly')
    from beyin_v3_sync import SyncEngine, atomic, parse, render
    from beyin_v3_notes import NoteConflict, locked
    with _lock(state) as folder:
        path, value = _marker(folder, harness, session, time.time())
        if value['suppressed'] or _reminder_opt_out(state, session):
            raise ValueError('chat trace was suppressed for this session by [kaydetme]')
        checkpoint = None
        if checkpoint_key is not None:
            if not re.fullmatch(r'[0-9a-f]{64}', checkpoint_key) or record is not None:
                raise ValueError('invalid chat trace checkpoint key')
            checkpoint = folder / ('checkpoint-' + checkpoint_key + '.json')
            try:
                saved = _read(checkpoint)
            except FileNotFoundError:
                saved = {'day': today, 'complete': False}
                atomic(checkpoint, json.dumps(saved))
            if (not isinstance(saved, dict) or type(saved.get('complete')) is not bool or
                    not isinstance(saved.get('day'), str)):
                raise ValueError('invalid chat trace checkpoint record')
            today = date.fromisoformat(saved['day']).isoformat()
            paragraph = today + ': ' + ' '.join(text.split())
            if saved['complete']:
                return {'status': 'unchanged', 'source': 'knowledge/conversations/' + today[:7] + '.md',
                        'paragraph_chars': len(paragraph), 'covered_turns': value['covered'],
                        'remote_allowed': False}
        engine = SyncEngine(vault, state)
        engine.secret_policy = secret_policy  # The CLI's outside decision for this invocation.
        recovered_month = value.get('backfill_month') if record is not None and value.get('backfill_digest') else None
        month = recovered_month or today[:7]
        if not isinstance(month, str) or not re.fullmatch(r'[0-9]{4}-(0[1-9]|1[0-2])', month):
            raise ValueError('invalid backfill journal month')
        source = 'knowledge/conversations/' + month + '.md'
        with locked(engine):
            previous = engine.note_read(source)
            content = previous['content']
            metadata = {'kind': 'note', 'title': 'Sohbet izleri ' + month,
                        'visibility': 'internal', 'remote_allowed': False, 'chat_trace': 1}
            if record is not None:
                # A process can exit after replacing the note and before updating its
                # ledger. Keep only a digest in private state so a retry can recognize
                # that paragraph even when the caller supplied a different summary.
                pending = value.get('backfill_digest')
                if pending and content and len(content.encode('utf-8')) <= MAX_NOTE_BYTES:
                    _, existing_body = parse(content)
                    for part in existing_body.replace('\r\n', '\n').split('\n\n'):
                        candidate = part.strip()
                        if hashlib.sha256(candidate.encode()).hexdigest() == pending:
                            paragraph = candidate
                            break
                digest = hashlib.sha256(paragraph.encode()).hexdigest()
                if recovered_month and recovered_month != today[:7] and digest != pending:
                    raise ValueError('backfill session month changed during an interrupted write; review the original trace')
                if digest != pending:
                    value['backfill_month'] = today[:7]
                    value['backfill_digest'] = digest
                    atomic(path, json.dumps(value))
            if content is None:
                body = ('# Sohbet izleri ' + month + '\n\n'
                        'Kisa oturum ozetleri; ajan beyanidir, dogrulanmis karar kaydi degildir.\n\n' + paragraph + '\n')
                expected = render(metadata, body)
                result = engine.note_edit({'source': source, 'expected_sha256': None,
                                           'content': expected})
            else:
                if len(content.encode('utf-8')) > MAX_NOTE_BYTES:
                    raise ValueError('monthly trace note is full; review it before adding more')
                current, body = parse(content)
                if any(current.get(k) != metadata[k] for k in ('chat_trace', 'visibility', 'remote_allowed')):
                    raise ValueError('existing monthly note has different ownership/privacy; preserved')
                paragraphs = [part.strip() for part in body.replace('\r\n', '\n').split('\n\n')]
                if paragraph in paragraphs:
                    expected = content
                    result = {'status': 'unchanged', 'source': source}
                else:
                    newline = '\r\n' if '\r\n' in content else '\n'
                    separator = ('' if content.endswith(newline * 2) else
                                 newline if content.endswith(newline) else newline * 2)
                    expected = content + separator + paragraph + newline
                    result = engine.note_edit({'source': source, 'expected_sha256': previous['sha256'],
                                               'edits': [{'old': content, 'new': expected}]})
            if result.get('status') not in ('written', 'unchanged'):
                raise NoteConflict('chat trace write was not confirmed; checkpoint left open')
            # Cooperative locking does not cover Obsidian or git. Check our exact
            # intended bytes again before acknowledging the checkpoint, including
            # the replay path which performed no write of its own.
            if engine.note_read(source)['content'] != expected:
                raise NoteConflict('chat trace changed before acknowledgement; checkpoint left open')
        if record is not None:
            record()
            value.pop('backfill_digest', None)
            value.pop('backfill_month', None)
        elif harness == 'claude' and re.fullmatch(r'[0-9a-f]{24}', session):
            # A live trace answers for the session too: backfill must not offer it again once it ends.
            from beyin_v3_chat_backfill import _record_locked, session_hash
            try:
                keys = [session]
                raw = os.environ.get('CLAUDE_CODE_SESSION_ID')
                if raw:
                    # A bridged session's receipt key is scoped to its project; its transcript is named by
                    # the raw id. Record that name too, only when this process's session gives this key.
                    from beyin_v3_writelog import session_key
                    if session_key(raw, vault, state=state, harness='claude') == session:
                        keys.append(session_hash(raw))
                for key in dict.fromkeys(keys):
                    _record_locked(state, key, 'written')
            except (OSError, ValueError):
                pass  # a full or damaged ledger is backfill's own loud error; the trace stays written
        # A committed, verified trace closes this checkpoint. Replaying after a crash
        # finds the exact paragraph before acknowledging, so it cannot duplicate it.
        value.update(covered=value['turns'], since=time.time(), next_due=value['turns'] + 2)
        atomic(path, json.dumps(value))
        if checkpoint is not None:
            atomic(checkpoint, json.dumps({'day': today, 'complete': True}))
        return {'status': result['status'], 'source': source, 'paragraph_chars': len(paragraph),
                'covered_turns': value['covered'], 'remote_allowed': False,
                **({'session_date': paragraph[:10]} if record is not None else {})}
