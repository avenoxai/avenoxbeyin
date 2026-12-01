"""Sessions where the user possibly corrected the agent or stated a preference, and no rule file changed.

A correction said only in chat is lost when the agent writes nothing (the hook keeps only
`prompted: true`). On a human UserPromptSubmit with a correction or preference cue this module
writes `correction-cues/<harness>-<session>.json` under the state directory: the time of the cue
and a stat signature (path, size, mtime_ns) of the rule files. Never the prompt text, and no read
of the old file. At SessionStart a session counts while the current signature still equals the
stored one: no rule file changed since its last cue, by anyone (an agent, the CLI, an editor, the
person). The worker retention step removes cue files after CUE_WINDOW_DAYS; SessionStart deletes
nothing.
"""
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time

from beyin_v3 import sensitive_fold

FOLDER = 'correction-cues'
CUE_WINDOW_DAYS = 7
COMPANION_RULES = ('Kurallar.md', 'Core.md', 'Soul.md')
PROJECT_RULES = 'Kurallar.md'
MAX_CUE_BYTES = 65536
_FILE = re.compile(r'([a-z]+)-([0-9a-f]{24})\.json')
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


def rule_signature(vault):
    """Sorted [path, size, mtime_ns] of the companion rule files and projects' Kurallar.md; stat only."""
    from beyin_v3 import _path_redirected
    from beyin_v3_companion import directory
    from beyin_v3_projects import candidate_project_folders
    root = Path(vault).resolve()
    paths = []
    companion = directory(root)
    if companion is not None and not _path_redirected(companion):
        paths += [companion / name for name in COMPANION_RULES]
    seen = set()
    for folder in candidate_project_folders(root):
        parent = root / folder
        try:
            if _path_redirected(parent):
                continue  # missing, a link or a junction
            info = os.stat(parent)
            if (info.st_dev, info.st_ino) in seen:
                continue  # `projects` and `Projects` on a case-insensitive disk
            seen.add((info.st_dev, info.st_ino))
            with os.scandir(parent) as listing:
                paths += [Path(entry.path) / PROJECT_RULES for entry in listing
                          if entry.is_dir(follow_symlinks=False) and not _path_redirected(entry.path)]
        except OSError:
            continue
    signature = []
    for path in paths:
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_reparse_tag', 0):
            signature.append([path.relative_to(root).as_posix(), info.st_size, info.st_mtime_ns])
    return sorted(signature)


def record_prompt(vault, state, harness, payload):
    """Note one human prompt with a cue; `[kaydetme]` keeps a marker that ends it for the session."""
    raw = payload.get('session_id')
    if not isinstance(raw, str) or raw in ('', 'unknown') or not re.fullmatch(r'[a-z]+', harness):
        return
    from beyin_v3_chat_trace import _human_content
    from beyin_v3_hook import atomic, prompt_text
    from beyin_v3_notes import _unlinked
    if not _human_content(payload):
        return  # delegated, synthetic or no-memory turns are not the person's words
    prompt = prompt_text(payload)
    opt_out = '[kaydetme]' in prompt.casefold()
    if not opt_out and not has_cue(prompt):
        return
    folder = Path(state) / FOLDER
    name = f'{harness}-{session_hash(raw)}'
    cue, marker = folder / (name + '.json'), folder / (name + '.optout')
    for path in (folder, cue, marker):
        _unlinked(path)  # never write or delete through a link or junction
    if opt_out:
        atomic(marker, {})
        cue.unlink(missing_ok=True)
    elif not marker.exists():
        atomic(cue, {'last': time.time(), 'rules': rule_signature(vault)})


def _read(path):
    with open(path, encoding='utf-8') as handle:
        raw = handle.read(MAX_CUE_BYTES + 1)
    return json.loads(raw) if len(raw) <= MAX_CUE_BYTES else None


def unsaved_sessions(vault, state, current=None, now=None):
    """[(last time, harness, session)] of other recent cue sessions whose rule files are unchanged."""
    from beyin_v3_hook import _is_link_or_reparse
    from beyin_v3_notes import _unlinked
    folder = Path(state) / FOLDER
    try:
        _unlinked(folder)
        if not folder.is_dir():
            return []
        with os.scandir(folder) as listing:
            entries = list(listing)
    except (OSError, ValueError):
        return []
    now = time.time() if now is None else now
    names = {entry.name for entry in entries}
    rules = ledger = None
    found = []
    for entry in entries:
        match = _FILE.fullmatch(entry.name)
        if not match or match.groups() == current or entry.name[:-5] + '.optout' in names:
            continue
        harness, session = match.groups()
        try:
            info = entry.stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or _is_link_or_reparse(info):
                continue
            value = _read(entry.path)
        except (OSError, ValueError):
            continue
        last = value.get('last') if isinstance(value, dict) else None
        if (type(last) not in (int, float) or not math.isfinite(last) or not isinstance(value.get('rules'), list)
                or not 0 <= now - last <= CUE_WINDOW_DAYS * 86400):
            continue
        if harness == 'claude':
            if ledger is None:
                try:
                    from beyin_v3_chat_backfill import _read_ledger
                    ledger = _read_ledger(state)
                except Exception:
                    ledger = False  # unreadable: whether backfill reviewed it is unknown, so not named
            if ledger is False or session in ledger:
                continue  # chat-trace backfill already wrote it or marked it as nothing worth keeping
        if rules is None:
            rules = rule_signature(vault)
        if value['rules'] == rules:
            found.append((last, harness, session))
    return sorted(found)


def session_notice(vault, state, current=None):
    """current is the opening session's (harness, 24-hex session) pair."""
    found = unsaved_sessions(vault, state, current)
    if not found:
        return ''
    last, harness, session = found[-1]
    read = 'Read it'
    if harness == 'claude':
        from beyin_v3_chat_trace import settings
        if settings(state)['enabled']:
            read = f'Read it with beyin.py chat-trace backfill --session {session} --show'
    return (f'Earlier sessions with a possible user correction or preference and no change to Kurallar.md, '
            f'Core.md or Soul.md since: {len(found)} (latest {datetime.fromtimestamp(last).date().isoformat()}, '
            f'session {session[:8]}). {read} and save what still holds.\n')
