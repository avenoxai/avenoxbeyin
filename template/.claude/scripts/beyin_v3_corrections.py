"""Sessions where the user possibly corrected the agent or stated a preference, and no rule file changed.

A correction said only in chat is lost when the agent writes nothing (the hook keeps only
`prompted: true`). On a human UserPromptSubmit with a correction or preference cue this module
writes `correction-cues/<harness>-<session>.json` under the state directory: the time of the cue
and a digest of the rule files' stat values (path, size, mtime_ns). Never the prompt text, and no read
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
try:
    from beyin_v3_files import remove_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path):
        Path(path).unlink(missing_ok=True)
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

FOLDER = 'correction-cues'
CUE_WINDOW_DAYS = 7
COMPANION_RULES = ('Kurallar.md', 'Core.md', 'Soul.md')
PROJECT_RULES = ('Kurallar.md', '.rules.md', 'rules.md')  # the names project_rule_record reads
MAX_CUE_BYTES = 65536
TRANSCRIPT_TAIL = 262144  # bytes; each row names the entrypoint, so the newest whole row is enough
_FILE = _pattern(r'([a-z]+)-([0-9a-f]{24})\.json')
# Matched on sensitive_fold text (Turkish letters folded to ASCII, lower case), as feedback_hint does.
# Narrow on purpose: on one real user's typed messages, broad words (artik, asla, always, never,
# do not) and pasted documents raised 142 of 702 sessions; this list raised 25, about three in
# four of them a real correction or preference. A correction is a short typed line.
# The apostrophe may be typographic (U+2019): macOS and iOS smart punctuation types it.
CUES = _pattern(
    r"^\W*hayir\b|\byanlis (anladin|yaptin|oldu|olmus|yazdin|soyledin)|\boyle degil\b|\bbundan sonra\b"
    r"|\bher zaman\b|\btercih ediyorum\b|\btercihim\b|\bistemiyorum\b|\bdemistim\b|\bsoylemistim\b"
    r"|^\W*(?:no[,.!]|that is wrong\b)|\bthat['’]?s wrong\b|\byou got it wrong\b|\bfrom now on\b|\bi prefer\b|\bi told you\b")
MAX_PROMPT_CHARS = 500


def session_hash(raw):
    """The hook's own session value (enqueue_event, `Receipt session=`)."""
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def has_cue(prompt):
    return (isinstance(prompt, str) and len(prompt) <= MAX_PROMPT_CHARS
            and CUES.search(sensitive_fold(prompt)) is not None)


def rule_signature(vault):
    """sha256 of the sorted [path, size, mtime_ns] of the companion and project-root rule files; stat only.

    A digest, so the state keeps no project name. None when a folder or file cannot be read:
    an incomplete scan must never compare equal to another incomplete scan.
    """
    from beyin_v3 import _path_redirected
    from beyin_v3_companion import directory
    from beyin_v3_projects import candidate_project_folders
    root = Path(vault).resolve()
    paths = []
    companion = directory(root)
    if companion is not None and not _path_redirected(companion):
        paths += [companion / name for name in COMPANION_RULES]
    # Folders mapped in .beyin-projects.json are not read here: their validation prints folder
    # names and lists sibling folders once per mapping, too much for a prompt hook.
    folders = []
    seen = set()
    for name in candidate_project_folders(root):
        parent = root / name
        if _path_redirected(parent) or not parent.is_dir():
            continue  # missing, a link or a junction
        try:
            info = os.stat(parent)
            if (info.st_dev, info.st_ino) in seen:
                continue  # `projects` and `Projects` on a case-insensitive disk
            seen.add((info.st_dev, info.st_ino))
            with os.scandir(parent) as listing:
                folders += [Path(entry.path) for entry in listing
                            if entry.is_dir(follow_symlinks=False) and not _path_redirected(entry.path)]
        except OSError:
            return None
    paths += [folder / name for folder in folders for name in PROJECT_RULES]
    signature = set()
    for path in paths:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_reparse_tag', 0):
            signature.add((path.relative_to(root).as_posix(), info.st_size, info.st_mtime_ns))
    return hashlib.sha256(json.dumps(sorted(signature)).encode()).hexdigest()


def _remote_control(payload):
    """True when a person types through Claude Code's Remote Control (phone or claude.ai). Its environment
    reads like `claude -p` (`sdk-cli`, attended=0) and an inner `claude -p` inherits the rest; the entrypoint
    on the transcript's newest rows tells them apart. `claude remote-control` as a server hands its hooks a
    second log, <session>/remote-control/<session>.jsonl, whose rows say `sdk-cli` too: there the place, or
    the newest prompt a client app sent, names the person. No message is kept."""
    path = payload.get('transcript_path')
    if not isinstance(path, str) or not path.endswith('.jsonl') or path.startswith(('\\\\', '//')):
        return False
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        with open(path, 'rb') as handle:
            start = max(0, handle.seek(0, os.SEEK_END) - TRANSCRIPT_TAIL)
            handle.seek(start)
            tail = handle.read(TRANSCRIPT_TAIL)
    except (OSError, ValueError):
        return False
    if Path(path).parts[-3:-1] == (Path(path).stem, 'remote-control'):
        return True
    entry = None
    for line in reversed((tail.partition(b'\n')[2] if start else tail).splitlines()):
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(row, dict):
            continue
        if entry is None and isinstance(row.get('entrypoint'), str):
            entry = row['entrypoint']
            if entry != 'sdk-cli':
                return entry == 'remote-control'
        origin = row.get('origin') if isinstance(row.get('origin'), dict) else {}
        if row.get('type') == 'user' and row.get('promptSource') and origin.get('kind') not in ('task-notification', 'peer'):
            # `claude -p` leaves both fields empty, also when it resumes a session a person typed in.
            return origin.get('kind') == 'human' and bool(row.get('clientPlatform'))
    return False


def _automated(harness, payload):
    """Turns the chat-trace pilot (human_turn) already names as automated, without its stricter allow list."""
    if harness == 'codex':
        from beyin_v3_chat_trace import codex_meta
        # Codex's hook payload has no originator; the first line of its session file names it.
        return 'codex_exec' in (payload.get('originator'), codex_meta(payload).get('originator'))
    if harness == 'claude':
        return ((os.environ.get('CLAUDE_CODE_ENTRYPOINT', '') == 'sdk-cli'
                 or os.environ.get('CLAUDE_CODE_SESSION_ATTENDED', '').lower() in ('0', 'false'))
                and not _remote_control(payload))
    return harness == 'pi' and payload.get('one_shot') is True  # its extension sends it at Stop


def _receipt_opt_out(state, raw):
    """The receipt reminder's own session marker (beyin_v3_hook.receipt_reminder), which also holds
    for a session that opted out before correction cues existed."""
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    return (Path(state) / 'receipt-reminders' / (digest + '.optout')).exists()


def record_prompt(vault, state, harness, payload, opt_out_only=False):
    """Note one human prompt with a cue; an opt-out (`[kaydetme]` or `[nosave]`) keeps a marker that ends it for the session.

    opt_out_only: a first prompt that a client sends with SessionStart (OpenCode, Hermes) can only opt out.
    """
    raw = payload.get('session_id')
    if not isinstance(raw, str) or raw in ('', 'unknown') or not re.fullmatch(r'[a-z]+', harness):
        return
    from beyin_v3_chat_trace import _human_content
    from beyin_v3_hook import atomic, has_opt_out, prompt_text
    from beyin_v3_notes import _unlinked
    if not _human_content(payload):
        return  # delegated, synthetic or no-memory turns are not the person's words
    prompt = prompt_text(payload)
    opt_out = has_opt_out(prompt)
    if not opt_out and (opt_out_only or not has_cue(prompt) or _automated(harness, payload)):
        return  # an unattended turn (a Codex one costs a file read) is no correction, but its opt-out still holds
    folder = Path(state) / FOLDER
    name = f'{harness}-{session_hash(raw)}'
    cue, marker = folder / (name + '.json'), folder / (name + '.optout')
    for path in (folder, cue, marker):
        _unlinked(path)  # never write or delete through a link or junction
    if opt_out:
        atomic(marker, {})
        remove_file(cue)
    elif not marker.exists() and not _receipt_opt_out(state, raw):
        rules = rule_signature(vault)
        if rules is not None:
            atomic(cue, {'last': time.time(), 'rules': rules})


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
        names = set(os.listdir(folder))
    except (OSError, ValueError):
        return []
    now = time.time() if now is None else now
    rules = ledger = None
    found = []
    for name in names:
        match = _FILE.fullmatch(name)
        if not match or match.groups() == current or name[:-5] + '.optout' in names:
            continue
        harness, session = match.groups()
        try:
            info = os.lstat(folder / name)
            if not stat.S_ISREG(info.st_mode) or _is_link_or_reparse(info):
                continue
            value = _read(folder / name)
            last = value.get('last') if isinstance(value, dict) else None
            if (type(last) not in (int, float) or not math.isfinite(last) or not isinstance(value.get('rules'), str)
                    or not 0 <= now - last <= CUE_WINDOW_DAYS * 86400):
                continue
        except (OSError, ValueError, OverflowError, RecursionError):
            continue  # one damaged file hides only itself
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
            if rules is None:
                return []  # the rule files cannot be read now, so whether one changed is unknown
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
