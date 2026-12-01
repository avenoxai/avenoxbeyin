"""Sessions where the user corrected the agent or stated a preference, and nothing was saved.

A correction said only in chat is lost when the agent writes nothing (the hook keeps only
`prompted: true`). On UserPromptSubmit this module counts prompts that contain a correction or
preference cue, in `correction-cues/<harness>-<session>.json` under the state directory: a count,
the first and last time and the session's write-log keys. Never the prompt text. At SessionStart
it reads the write log (`beyin_v3_writelog.report`) of each other session with cues in the last
CUE_WINDOW_DAYS, and counts the sessions that wrote no file named Kurallar.md, Core.md or Soul.md.

Only Claude and Pi: their CLI writes and editor writes are both attributed to a session in the
write log (`write_log_client`); for another client a saved rule would still look unsaved.
"""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import time

from beyin_v3 import sensitive_fold

FOLDER = 'correction-cues'
CUE_WINDOW_DAYS = 7
HARNESSES = ('claude', 'pi')
RULE_FILES = frozenset(('Kurallar.md', 'Core.md', 'Soul.md'))
_FILE = re.compile(r'(claude|pi)-([0-9a-f]{24})\.json')
# Matched on sensitive_fold text (Turkish letters folded to ASCII, lower case), as feedback_hint does.
# Narrow on purpose: on one real user's typed messages, broad words (artik, asla, always, never,
# do not) and pasted documents raised 142 of 702 sessions; this list raised 25, about three in
# four of them a real correction or preference. A correction is a short typed line.
CUES = re.compile(
    r"^\W*hayir\b|\byanlis (anladin|yaptin|oldu|olmus|yazdin|soyledin)|\boyle degil\b|\bbundan sonra\b"
    r"|\bher zaman\b|\btercih ediyorum\b|\btercihim\b|\bistemiyorum\b|\bdemistim\b|\bsoylemistim\b"
    r"|^\W*no[,.!]|\bthat'?s wrong\b|\byou got it wrong\b|\bfrom now on\b|\bi prefer\b|\bi told you\b")
MAX_PROMPT_CHARS = 500


def session_hash(raw):
    """The hook's own session value (enqueue_event, `Receipt session=`)."""
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def has_cue(prompt):
    return (isinstance(prompt, str) and len(prompt) <= MAX_PROMPT_CHARS
            and CUES.search(sensitive_fold(prompt)) is not None)


def record_prompt(vault, state, harness, payload, prompt, opted_out):
    """Count one human prompt with a cue; an opted-out session keeps no file at all."""
    raw = payload.get('session_id')
    if harness not in HARNESSES or not isinstance(raw, str) or raw in ('', 'unknown'):
        return
    from beyin_v3_hook import atomic
    path = Path(state) / FOLDER / f'{harness}-{session_hash(raw)}.json'
    if opted_out:
        path.unlink(missing_ok=True)
        return
    if not has_cue(prompt):
        return
    from beyin_v3_writelog import session_key
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        value = {}
    now = time.time()
    keys = set(value.get('keys') or ()) | {session_key(raw, vault, payload.get('cwd') or vault,
                                                         state=state, harness=harness)}
    atomic(path, {'count': int(value.get('count') or 0) + 1, 'first': value.get('first') or now,
                  'last': now, 'keys': sorted(keys)})


def _ledger(state):
    try:
        from beyin_v3_chat_backfill import _read_ledger
        return _read_ledger(state)
    except Exception:
        return {}


def unsaved_sessions(vault, state, store, current=None, now=None):
    """[(last time, harness, session)] of other recent sessions with cues and no rule-file write."""
    from beyin_v3_writelog import report
    folder = Path(state) / FOLDER
    if folder.is_symlink() or not folder.is_dir():
        return []
    now = time.time() if now is None else now
    ledger = None
    found = []
    with os.scandir(folder) as listing:
        entries = list(listing)
    for entry in entries:
        match = _FILE.fullmatch(entry.name)
        if not match or not entry.is_file(follow_symlinks=False):
            continue
        harness, session = match.groups()
        try:
            value = json.loads(Path(entry.path).read_text(encoding='utf-8'))
            last = float(value['last'])
            keys = {session, *(key for key in value.get('keys') or () if re.fullmatch(r'[0-9a-f]{24}', key))}
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if now - last > CUE_WINDOW_DAYS * 86400:
            Path(entry.path).unlink(missing_ok=True)  # past the window: nothing reads it again
            continue
        if session == current:
            continue
        if ledger is None:
            ledger = _ledger(state)
        if session in ledger:
            continue  # chat-trace backfill already wrote it or marked it as nothing worth keeping
        if any(PurePosixPath(write['source']).name in RULE_FILES
               for key in sorted(keys) for write in report(store, vault, key=key, client=harness)['writes']):
            continue
        found.append((last, harness, session))
    return sorted(found)


def session_notice(vault, state, store, current=None):
    found = unsaved_sessions(vault, state, store, current)
    if not found:
        return ''
    last, harness, session = found[-1]
    read = 'Read it'
    if harness == 'claude':
        from beyin_v3_chat_trace import settings
        if settings(state)['enabled']:
            read = f'Read it with beyin.py chat-trace backfill --session {session} --show'
    return (f'Earlier sessions with a user correction or preference and no write to Kurallar.md, Core.md or '
            f'Soul.md: {len(found)} (latest {datetime.fromtimestamp(last).date().isoformat()}, session '
            f'{session[:8]}). {read} and save what still holds.\n')
