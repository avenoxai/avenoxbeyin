"""The lifecycle adapter's code. beyin_v3_hook.py runs it in its own namespace; nothing else imports it."""
from collections import namedtuple
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
sys.dont_write_bytecode = True
import time
from types import SimpleNamespace
import uuid
try:
    from beyin_v3_files import sqlite_uri
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode
try:
    from beyin_v3_files import remove_file, rename_file, replace_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from os import rename as rename_file, replace as replace_file

    def remove_file(path):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile
EVENTS = {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "PreCompact", "SessionEnd"}
# Cursor desktop imports .claude/settings.local.json. Keep the Claude response format.
# https://cursor.com/docs/reference/third-party-hooks (2026-11-23), https://cursor.com/docs/agent/hooks (2026-12-09)
CURSOR_EVENTS = {"sessionStart": "SessionStart", "beforeSubmitPrompt": "UserPromptSubmit",
                 "postToolUse": "PostToolUse", "stop": "Stop", "preCompact": "PreCompact", "sessionEnd": "SessionEnd"}
HOOK_BUDGET = 3.8  # seconds; installed POSIX hooks are killed at 5
SYNC_WAIT = 1.5  # seconds the prompt hook waits for the source sync before reading the last index
SEARCH_RESERVE = 2.5  # seconds of HOOK_BUDGET the sync wait leaves for retrieval (#1534)
RENDER_RESERVE = 0.5  # seconds of HOOK_BUDGET a "where were we" answer keeps after its related-note search
ANTIGRAVITY_MARKER_REFRESH_SECONDS = 3600  # a message refreshes its conversation marker at most hourly
UNMATCHED_SHOWN = 8  # prompt words listed as unmatched (#909); each at most 64 characters
COVERAGE_NOTICE_KEY = 'receipt_coverage_gap'  # once-per-session key (#960), independent of N
HOOK_HEALTH_MAX_BYTES = 8 * 1024 * 1024


def _read_hook_health(path):
    """Read hook-health.json with symlink/regular-file/size guards; returns (present, sync_dict_or_None)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False, None
    except OSError:
        return True, None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size > HOOK_HEALTH_MAX_BYTES:
        return True, None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return True, None
    sync = data.get('sync') if isinstance(data, dict) else None
    return True, (sync if isinstance(sync, dict) else {})


def _sync_attention_notice(sync):
    """The SessionStart line for a degraded sync (#964): how many actionable warnings, never which files.

    A source the sync could not read or parse has unknown visibility, so its path is withheld like a
    private one (beyin_v3_projections._hidden_ref_sources). This line reaches every harness and every
    project unasked, so it names no source at all; doctor, a local command, names them. The count is
    doctor's: actionable warnings of the sync this hook recorded."""
    from beyin_v3_projections import is_actionable_sync_warning
    warnings = sync.get('warnings') if isinstance(sync.get('warnings'), list) else []
    count = sum(1 for item in warnings if is_actionable_sync_warning(item))
    if not count:
        return "V3 sync needs attention; consult current sources and doctor.\n"
    label = 'warning' if count == 1 else 'warnings'
    return (f"V3 sync needs attention ({count} sync {label}, such as notes it could not read; "
            "`beyin.py doctor --human` names them); consult current sources and doctor.\n")


def _other_vault_notice(vault, payload, harness):
    """One line when the session's folder is a vault of its own but this hook serves another one.

    A Finder copy of a vault keeps the hook commands of the original, so the answers come from the
    original while the person looks at the copy."""
    cwd = None if harness == 'antigravity' else payload.get('cwd')
    if isinstance(cwd, str) and os.path.isabs(cwd):
        folder = Path(cwd)  # the ordinary turn: no import, and no file access in the vault's own folder
    else:
        from beyin_v3_bridge import working_directory
        folder = working_directory(payload, harness)
    for path in (folder, *folder.parents) if folder is not None else ():
        if path == vault or os.path.samefile(path, vault):
            return ''
        if (path / '.beyin-runtime.json').is_file():
            return (f"This session's folder ({path}) is another vault or a copy of one; "
                    f'the notes below come from {vault}.\n')
    return ''


def abstain_coverage():
    """Opt-in per-turn abstention (#909): the share of prompt terms the matched records must
    contain, from BEYIN_V3_ABSTAIN_COVERAGE in (0, 1]; anything else (unset, 0, junk) is off.
    An environment value, never a vault preference: an older release ignores it on rollback."""
    try:
        value = float(os.environ.get("BEYIN_V3_ABSTAIN_COVERAGE", "").strip())
    except ValueError:
        return None
    return value if 0 < value <= 1 else None


# A client that sandboxes its hook commands (a workspace-write profile, a read-only home) can read
# the vault and the index the previous sync committed, but not the runtime state. Both refusals
# below therefore keep the turn's context: it comes from that index with one line saying why it will
# not be refreshed. A state that never had an index keeps the #417 failure notice instead.
STATE_WRITE_REFUSED_NOTE = (
    "V3 state folder is not writable in this client (sandbox or permissions); automatic sync cannot run "
    "here, so this context comes from the previous index. Refresh it by running `beyin.py sync` from a "
    "client that can write state.\n")
WORKER_SPAWN_REFUSED_NOTE = (
    "V3 could not start its sync worker in this client (sandbox or permissions); automatic sync cannot "
    "run here, so this context comes from the previous index. Refresh it by running `beyin.py sync` from "
    "a client that can write state.\n")
FILE_HELD_NOTE = ("Another program (a virus scanner, OneDrive) holds a V3 file right now, so this context comes from the "
                  "previous index. The next message tries again.\n")
# Refusals that mean "this client may not write here", not "the sync failed": the existing index is
# still readable afterwards. A full disk or an I/O error has its own failure path (#417).
PERMISSION_REFUSALS = frozenset({errno.EPERM, errno.EACCES, errno.EROFS})


def _local_cli(text, platform=os.name, which=None):
    """Name the vault CLI in an agent-facing message by a command this machine can run.

    Windows ships no real ``python3``: the name opens the Microsoft Store alias unless some
    other install shadows it. Use the ``py`` launcher there when it is on PATH, else ``python``.
    """
    if platform == 'nt' and which is None:
        from shutil import which
    if platform == 'nt':
        return text.replace('python3 beyin.py', ('py -3' if which('py') else 'python') + ' beyin.py')
    return text


RECEIPT_LEARNING_GUIDANCE = (
    " Add a separate line in the receipt summary using 'Öğrenilen: <one sentence>' or 'Learned: <one sentence>'. "
    "If there was no lasting learning, use 'Öğrenilen: yok (<reason>)'."
)
RECEIPT_REMINDER = (
    "Files were edited in this session but no receipt was written after the edits. If the work is done, write one now: "
    'python3 beyin.py receipt --harness {harness} --session {session} --event-id EVENT_ID --summary "Work result" --ref PATH. '
    "Repeat --ref for multiple sources; use --summary-file PATH for a UTF-8 summary file. "
    "JSON alternative: python3 beyin.py receipt --file RECEIPT_JSON --harness {harness}. "
    "Receipt session={session}; use this value for --session or the JSON session field so the receipt closes this checkpoint. "
    "If the work produced a lasting learning, distill it under knowledge/concepts/ before the receipt and list that note in refs."
    + RECEIPT_LEARNING_GUIDANCE
)
KNOWLEDGE_REMINDER = (
    "Learnings were reported in the receipt but no note under knowledge/ or 🧠 500-Knowledge/ was updated "
    "in this session. Distill lasting learnings into knowledge/concepts/<name>.md (or update an existing "
    "concept, then sync); "
    "if no permanent note is required, nothing more is needed."
)
NO_LEARNING_CHALLENGE_REMINDER = (
    "Receipt declared no learnings ('Öğrenilen: yok') but files were edited in this session. "
    "In V3, lasting lessons must be distilled into knowledge/ or staged as candidates: "
    'python3 beyin.py learn --session {session} --candidate "Lesson" --source PATH. PATH is the vault-relative '
    "file the lesson comes from; a later receipt of this session that lists it in refs closes the candidate. "
    "If this edit was purely mechanical/routine without new lessons, nothing more is needed."
)
# Global bridge sessions run in another project, where a relative `beyin.py` does not exist and
# no vault note may exist yet to cite, so the note comes first (#500). The command line is named
# once; BRIDGE_CLI_LIMIT keeps the Stop reason far below Claude Code's 10,000-character limit.
BRIDGE_CLI_LIMIT = 1000
BRIDGE_RECEIPT_REMINDER = (
    "Beyin bridge: files were edited in this external project session but no receipt was written after "
    "the edits. Beyin CLI for this project: {cli}\n"
    "If the work is done: 1) keep its result or lasting learning in the vault with note-create "
    '(stdin JSON {{"source": "knowledge/concepts/NAME.md", "text": "..."}}, plus "metadata": {{"project": "NAME"}} '
    "if the session start named a project; a new concept also gets one line in "
    "knowledge/index.md through note-read and note-edit), 2) then receipt --harness {harness} --session {session} "
    '--event-id EVENT_ID --summary "Work result" --ref PATH --json, where PATH is that note or another existing '
    "vault-relative source. Receipt session={session}."
    + RECEIPT_LEARNING_GUIDANCE
    + " If the edits left nothing worth keeping or the user asked for no memory, nothing more is needed."
)
# The turn's last message is what the user reads (and all that `claude -p` or a notification shows).
STOP_CLOSING = (
    " This check is not from the user: end with your full answer to their message. If the check made you create or "
    "change a note, name it there in one short line; otherwise do not mention the check."
)
HARNESS_SYNTHETIC_PROMPT_PREFIXES = (
    "<task-notification>",
    "[SYSTEM NOTIFICATION - NOT USER INPUT]",
    # Claude Desktop linked-session completion/status notifications (#566).
    "<system-reminder>",
    "Another Claude session sent a message:",
    "<agent-message",
    "<local-command-caveat>",
    "<command-name>",
    "<local-command-stdout>",
    # Codex Desktop drafts the composer's suggestion in a thread/fork with this prompt (#373). Its
    # UserPromptSubmit payload carries no field that tells the fork apart, so the text decides.
    "This is an app-generated request for a suggested next user message.",
)
# Claude Code turn origins that no human typed. Its hook payload carries no origin field today (2.1.285), so
# the prefixes above do the work; if one appears, other kinds (channel, bridge, remote, ...) can be a person
# typing elsewhere, so only these known kinds skip retrieval and anything else falls back to the prefix check.
SYNTHETIC_ORIGIN_KINDS = frozenset({"task-notification", "peer", "coordinator"})
# A message from another Claude Code session reaches the hook as its bare envelope: no origin field, and the
# "Another Claude session..." line is added only in the transcript, which does not hold the turn yet (captured
# on 2.1.347, 2.1.357 and 2.1.358, #1795). The idle notice of a watched session arrives the same way. Matched
# whole, never as a prefix: a person who pastes one and adds a word of their own typed that turn.
_PEER_TURN = _pattern(
    r"(?:<cross-session-message(?:[ \t][^>\r\n]*)?>\r?\n.*?\r?\n</cross-session-message>"
    r"|\[Cross-session idle notice\] .*?your user's earlier request calls for it\.)\s*",
    re.S,
)


def is_harness_text(text):
    """True when the prompt text alone shows that no person typed the turn."""
    text = text.lstrip()
    if text.startswith(HARNESS_SYNTHETIC_PROMPT_PREFIXES):
        return True
    end = 0
    while message := _PEER_TURN.match(text, end):
        end = message.end()
    return 0 < end == len(text)


def is_synthetic_prompt(payload):
    """Detect automated, subagent, or notification turns in UserPromptSubmit.

    Prevents expensive search retrieval and irrelevant context injection on
    non-human turns (Claude Code subagent completions, peer agent messages,
    background task notifications).
    """
    if not isinstance(payload, dict):
        return False
    if os.environ.get("BEYIN_V3_FILTER_HARNESS_TURNS") == "0":
        return False
    origin = payload.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else origin
    if kind == "human":
        return False
    if isinstance(kind, str) and kind in SYNTHETIC_ORIGIN_KINDS:
        return True
    return is_harness_text(prompt_text(payload))


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_file(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))


def permission_refused(exc):
    """True when a state write or a worker spawn was refused for lack of permission.

    On POSIX these are EPERM, EACCES and EROFS; Windows reports a protected volume as
    ERROR_WRITE_PROTECT, which a win32 wrapper can raise with errno unset.
    """
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "winerror", None) in (5, 19):  # ERROR_ACCESS_DENIED, ERROR_WRITE_PROTECT
        return True
    return exc.errno in PERMISSION_REFUSALS


def refusal_note(exc, note):
    """`note`, unless Windows only said that another program holds the file (WinError 32 or 33, also EACCES)."""
    return FILE_HELD_NOTE if getattr(exc, "winerror", None) in (32, 33) else note


def record_error(state, exc):
    """hook-error.json is a diagnostic only. A state folder that refuses the write (read-only,
    full disk) must not turn the fail-open handler itself into a traceback (#417)."""
    try:
        diagnostic = {"at": time.time(), "error": type(exc).__name__}
        if isinstance(getattr(exc, "beyin_settings_file", None), str):
            diagnostic["file"] = exc.beyin_settings_file
        code = getattr(exc, "errno", None) if isinstance(exc, OSError) else None
        if type(code) is int:
            diagnostic["errno"] = code
        atomic(Path(state) / "hook-error.json", diagnostic)
    except OSError:
        pass


TIMEOUT_LOG = "context-timeouts.json"
TIMEOUT_LOG_DAYS = 7
TIMEOUT_LOG_LIMIT = 200  # times kept; the count doctor shows stops here


def recent_timeouts(state, now=None):
    """Times of the last week's prompts that got no automatic context, oldest first; never raises."""
    now = time.time() if now is None else now
    try:
        saved = json.loads((Path(state) / TIMEOUT_LOG).read_bytes().decode("utf-8"))["at"]
        return sorted(at for at in saved if isinstance(at, (int, float)) and now - TIMEOUT_LOG_DAYS * 86400 < at <= now)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return []


def record_timeout(state):
    """Outlive hook-error.json (#1534). The notice sends the user to doctor, but that file holds one
    error and the next good sync removes it, so doctor had nothing left to show."""
    try:
        now = time.time()
        atomic(Path(state) / TIMEOUT_LOG, {"at": (recent_timeouts(state, now) + [now])[-TIMEOUT_LOG_LIMIT:]})
    except OSError:
        pass  # a diagnostic, like record_error


WARM_LOG = "passage-warm.json"
WARM_DELAY = 3.0  # seconds the warm-up lets the hook that started its worker finish first
WARM_CUT_SECONDS = 300  # after a run that never reported its end (killed, computer shut down) or whose cache is gone
WARM_RETRY_SECONDS = 3600  # after any finished run, so timeouts with another cause do not repeat it
WARM_CLEAN_SECONDS = 86400  # prompts take a deleted note out of the index; a run a day does it where none could
WARM_SMALL = 100  # a prompt indexes this many notes within a third of its own step and needs no process for it
WARM_GROWTH = 500  # more new notes than this since the last run are a new reason at once


def _indexed_notes(state):
    """How many notes the worker's last sync indexed; 0 when unknown."""
    count = (_read_hook_health(Path(state) / "hook-health.json")[1] or {}).get("indexed")
    return count if type(count) is int else 0


def _cache_bytes(state):
    from beyin_v3_passage import index_store
    try:
        return (Path(state) / index_store.NAME).stat().st_size
    except OSError:
        return 0


def _note_warm(state, wait, indexed, saved=False):
    from beyin_v3_passage import _FORMAT
    atomic(Path(state) / WARM_LOG, {"at": time.time(), "wait": wait, "saved": saved, "indexed": indexed,
                                    "bytes": _cache_bytes(state) if saved else 0,
                                    "format": _FORMAT})


def passage_warm_due(state):
    """Whether prompts lack a usable passage cache: none in this version's format (first install, new
    computer, update), a prompt ran out of time since the last warm-up, that one did not finish, many notes
    came since, or it was a day ago. Reads a few small files, and notes the time when it first meets an index
    that prompts built themselves."""
    from beyin_v3_passage import _FORMAT, cache_current
    try:
        last = json.loads((Path(state) / WARM_LOG).read_bytes().decode("utf-8"))
        ended, wait, indexed, saved = float(last["at"]), float(last["wait"]), int(last["indexed"]), last["saved"]
        size = int(last.get("bytes", 0))
        if last["format"] != _FORMAT:
            raise ValueError  # another version's outcome says nothing about this one
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        ended, wait, indexed, saved, size = 0.0, 0.0, 0, False, 0
    # A prompt after a lost cache writes a new one with the few notes it had time for: still lost.
    now, current = time.time(), cache_current(state) and 2 * _cache_bytes(state) >= size
    late = any(at > ended for at in recent_timeouts(state, now))
    if not (current or ended or late) and 0 < _indexed_notes(state) <= WARM_SMALL:
        return False  # a new small vault: the prompt that waits for this worker builds the cache itself
    grown = _indexed_notes(state) - indexed > WARM_GROWTH
    if current and not late:
        if not ended:
            # No run yet and nothing missing: the day until the first cleaning begins now. Without this every
            # new vault started a process with nothing to do.
            _note_warm(state, 0, _indexed_notes(state), saved=True)
            return False
        if saved is True and not grown and 0 <= now - ended < WARM_CLEAN_SECONDS:
            return False
    if not 0 <= now - ended < min(wait, WARM_RETRY_SECONDS):
        return True
    # Still waiting. A large import cannot wait. A cache that was saved and is gone waits as long as
    # an interrupted run: something that takes it away after every save must not start one per turn.
    return (saved is True and not current and now - ended >= WARM_CUT_SECONDS
            or grown)


def warm_passages(vault, state, delay=0):
    """One background warm-up of the passage index: never two at a time, never again without a new reason."""
    from beyin_v3 import MemoryStore
    from beyin_v3_learning import _ledger_lock
    from beyin_v3_passage import warm

    with _ledger_lock(state, timeout=0, lock_name="passage-warm.lock"):
        if not passage_warm_due(state):
            return  # another session finished it first
        # On a busy computer the warm-up would take the processor from a session start that still
        # has to answer within the client's five seconds.
        time.sleep(delay)
        store = MemoryStore(state, vault, read_only=True)
        indexed = _indexed_notes(state)
        _note_warm(state, WARM_CUT_SECONDS, indexed)  # first, so a state folder that refuses this cannot loop
        result = warm(store)
        _note_warm(state, WARM_RETRY_SECONDS, indexed, saved=result["status"] == "complete")


def _background_options():
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    return options


def failure_notice(exc):
    """The fail-open notice names a damaged settings file or index instead of blaming sync."""
    name = getattr(exc, "beyin_settings_file", None)
    if isinstance(name, str):
        return (f"V3 settings file {name} in the vault is invalid, so automatic vault context is paused. "
                "Fix the file, or replace it with `beyin.py preferences --profile normal` (the old copy is kept). "
                "`beyin.py doctor` names the problem; verify current Markdown sources.")
    if type(exc).__module__ == "sqlite3" and type(exc).__name__ == "DatabaseError":
        # Malformed or not a database at all; a lock or busy error is an OperationalError.
        return ("V3 local state database is damaged (usually the index memory.sqlite3 in the state folder). "
                "Run the local CLI doctor: it names the file and how to rebuild it from Markdown. "
                "Verify current Markdown sources.")
    return "V3 source sync failed or conflicted. Run the local CLI doctor and verify current Markdown sources."


# A single ASCII replacement preserves byte, character and UTF-16 budgets. Markdown,
# JSON quoting and ordinary HTML remain readable on both output transports.
_CLIENT_TAG = _pattern(r"<(?=/?(?:system-reminder|task-notification|agent-message|command-name|local-command-[a-z0-9-]+)(?=[\s/>]|$))", re.I)


def output_context(harness, event, text):
    text = _CLIENT_TAG.sub("[", text)
    # OpenCode's vault plugin parses the Claude/Codex shape, so one parser serves three clients.
    return {"injectSteps": [{"ephemeralMessage": text}]} if harness == "antigravity" else {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def quiet(harness, event):
    """The answer that changes nothing: Antigravity's Stop takes a decision, its PreInvocation and
    PostToolUse results take none ({} per its hook contract), and every other client takes {}."""
    return '{"decision":"stop"}' if harness == "antigravity" and event == "Stop" else "{}"


# The opt-out tag and its English alias; every hook matches them case-insensitively.
OPT_OUT_TAGS = ('[kaydetme]', '[nosave]')


def has_opt_out(text):
    folded = text.casefold() if isinstance(text, str) else ''
    return any(tag in folded for tag in OPT_OUT_TAGS)


# Claude Desktop "Talk to Claude" prefixes the spoken sentence with this system-reminder (#1202). The real
# envelope keeps talking past the first sentence — speech recognition, mishearing and agent-naming notes —
# before the closing tag (#1263), so only the opening anchors the match and the note body may continue.
_VOICE_NOTE = _pattern(
    r"\A\s*<system-reminder>\s*The first line of text after this note that is not a system reminder"
    r"\s+came from a voice call that the user started from this session\.[^<]*</system-reminder>\s*",
    re.I,
)
# A matched voice note certifies the user spoke; linked-session chats may interleave further status notes
# between the voice note and the spoken line (#1263). Without a voice note every leading reminder stays a
# notification.
# A reminder-like tag inside the note makes the status boundary ambiguous.
_LEADING_NOTE = _pattern(
    r"<system-reminder>[^<]*(?:<(?!/?(?i:system-reminder)[\s/>])[^<]*)*</system-reminder>\s*"
)
_REMINDER_CLOSE = _pattern(r"</system-reminder(?=[\s/>]|$)", re.I)


def _strip_voice_note(text):
    voice = _VOICE_NOTE.match(text)
    if not voice:
        return text
    start = voice.end()
    while note := _LEADING_NOTE.match(text, start):
        # A second closing tag may belong to the same reminder.
        if _REMINDER_CLOSE.match(text, note.end()):
            break
        start = note.end()
    rest = text[start:]
    return rest if rest.strip() else text


def prompt_text(payload):
    """The user's prompt as text; retrieval and the opt-out check need a string. Claude Code (checked on 2.1.285,
    where task notifications arrive as <task-notification> text), Codex and the bundled OpenCode, Hermes and OMP
    adapters send a string; null or a list of content blocks from any other caller must not crash the turn."""
    prompt = payload.get("prompt") if isinstance(payload, dict) else None
    if isinstance(prompt, str):
        return _strip_voice_note(prompt)
    if isinstance(prompt, list):
        parts = [part if isinstance(part, str) else part.get("text") if isinstance(part, dict) else None for part in prompt]
        return _strip_voice_note("\n".join(part for part in parts if isinstance(part, str)))
    return ""


# Claude Code puts pasted text between two such lines (code.claude.com/docs/en/hooks, UserPromptSubmit input).
_PASTE_MARK = _pattern(r'^</?pasted_content(?: id="[^"\r\n]*")?>[ \t]*(?:\r?\n|\Z)', re.M)


def _retrieval_query(harness, payload):
    """Strip the editor envelope for search only. Opt-out checks still see the full prompt."""
    text = prompt_text(payload)
    if harness == 'claude' and '<pasted_content' in text:
        return _PASTE_MARK.sub('', text)
    if harness == 'codex' and text.lstrip().startswith('# Context from my IDE setup:'):
        # The active file, the selection and the open tabs come before the typed text. Codex reads
        # its own message back from the last heading, because a selection can quote one.
        _, heading, request = text.rpartition('## My request for Codex:')
        if heading:
            text = request.strip()
    if harness != 'codex' or not text.lstrip().startswith('# Response annotations:'):
        return text
    header, marker, body = text.partition('<response-annotations>')
    if not marker or 'Each item contains text selected from an earlier Codex response' not in header:
        return text
    # A quoted selection can itself contain a closing tag. Decode the array first.
    body = body.lstrip()
    try:
        items, end = json.JSONDecoder().raw_decode(body)
    except (ValueError, RecursionError):
        return text
    closing, sep, request = body[end:].partition('## My request:')
    if not sep or closing.strip() != '</response-annotations>' or not isinstance(items, list) or not items:
        return text
    comments, selections = [], []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('text'), str):
            return text
        comment = item.get('annotation', '')
        if not isinstance(comment, str):
            return text
        comments.append(comment.strip())
        selections.append(item['text'].strip())
    # Prefer the user's own words over the earlier answer. A selection can have no comment.
    query = '\n'.join(filter(None, [*comments, request.strip()]))
    return query or '\n'.join(selections)


def goal_context(vault, state, harness, event, payload):
    if (harness not in ('claude', 'codex', 'pi') or event not in ('SessionStart', 'UserPromptSubmit')
            or not (state / 'session-goal.enabled').is_file() or is_synthetic_prompt(payload)):
        return ''
    raw = payload.get('session_id')
    if not isinstance(raw, str) or raw in ('', 'unknown'):
        return ''
    try:
        from beyin_v3 import MemoryStore
        from beyin_v3_checkpoint import session_goal
        from beyin_v3_writelog import session_key
        store = MemoryStore(state, vault, read_only=True, busy_timeout=0.1)
        try:
            key = session_key(raw, vault, payload.get('cwd') or vault, state=state, harness=harness)
            if event == 'UserPromptSubmit':
                goal = session_goal(store, harness, key, prompt_text(payload))
            elif payload.get('source') == 'compact':
                goal = session_goal(store, harness, key)
            else:
                goal = None
            return 'Session goal: ' + goal + '\n' if goal else ''
        finally:
            store.close()
    except Exception:
        return ''


def receipt_context(vault, state, *, learning_review=None, own=None):
    """The newest receipt by its created_at stamp (#112), read from the runtime index.

    own is a session ID: its newest receipt goes before a newer one of a parallel session."""
    import sqlite3
    try:
        from beyin_v3_projections import current_receipt
    except ImportError:  # Incomplete update: an older reader cannot verify live receipt refs.
        return ""
    database = Path(state) / "memory.sqlite3"
    if database.is_symlink() or not database.is_file():
        return ""
    # Short read-only timeout: a busy worker must not push SessionStart past the host limit.
    db = sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=1)
    try:
        found = None
        if isinstance(own, str) and own not in ('', 'unknown'):
            from beyin_v3_parallel import receipt_session
            found = current_receipt(db, vault, state, (receipt_session(own), own))
        found = found or current_receipt(db, vault, state)
    except sqlite3.Error:
        found = None
    finally:
        db.close()
    if found is None:
        return ""
    source, indexed = found
    from beyin_v3_companion import inert_labels, one_line
    path = Path(vault) / source
    budget, marker = 1200, "\n[truncated: read source]\n"
    # current_receipt checked the refs and indexed summary, not today's file. Show the file only
    # where it reads as the indexed event would be written; else the indexed summary alone.
    # An agent writes the summary: none of its lines may read as an opening section label.
    try:
        with path.open(encoding="utf-8", buffering=8192) as reader:
            content = reader.read(budget + 1)
    except UnicodeDecodeError:
        content = "[Receipt source contains invalid UTF-8. Showing the indexed summary.]\n" + inert_labels(indexed["summary"])
    except OSError:
        content = "[Receipt source could not be read.]\n"
    else:
        from beyin_v3_projections import render_receipt
        try:
            expected = render_receipt(indexed)[:budget + 1]
        except (KeyError, TypeError, ValueError):
            expected = None
        if content != expected:
            content = "[Receipt source differs from index. Showing the indexed summary.]\n" + inert_labels(indexed["summary"])
        else:
            if learning_review is not None:
                try:
                    from beyin_v3_learning import opening_review
                    if opening_review(vault, state, source, indexed):
                        learning_review['session'] = indexed.get('session')
                except Exception:
                    pass  # Optional, like the opening's other review hints.
            # The file's header alone could fill this room: a claim with many refs came without its text.
            refs = indexed['refs'] if isinstance(indexed['refs'], list) else []
            refs = [json.dumps(ref, ensure_ascii=False)[1:-1] for ref in refs if isinstance(ref, str)]
            head = f"{indexed.get('created_at') or ''} · refs: {', '.join(refs[:5])}"
            content = one_line(head + (f' (+{len(refs) - 5})' if len(refs) > 5 else '')) + '\n'
            content += inert_labels(indexed['summary']) + '\n'
    if indexed.get('session'):
        from beyin_v3 import MemoryStore
        from beyin_v3_writelog import snapshot_status
        try:
            store = MemoryStore(state, vault, read_only=True, busy_timeout=0.1)
            try:
                status = snapshot_status(store, indexed)
            finally:
                store.close()
        except (ValueError, OSError, sqlite3.Error):
            status = 'unknown'
        content = 'Referenced writes at submission: ' + status + '\n' + content
    if len(content) > budget:
        content = content[:budget - len(marker)] + marker
    # Name the source in the header: callers clip this block from the end, which would
    # replace a path carried in the tail marker with a generic one (#147).
    return f"\nLatest receipt ({one_line(source)}; historical agent claim, not independently verified):\n" + content


# created_at is written in whole microseconds. The time of an edit can be finer.
_RECEIPT_TICK = 1e-6


def _get_session_receipts(database, harness, session, since, own_id=None):
    """Pairs of (timestamp, receipt) in the edit window, oldest first.

    Same (harness, session, created_at) match as beyin_v3_projections.refresh_gaps: `session` is the
    key this hook prints, `own_id` the client's own ID, which a receipt stores as given (#1415). The
    learning check reads all of them: a later receipt can cite the note an earlier one
    lacked, or declare a learning after an earlier 'Öğrenilen: yok' (#1517).
    """
    from datetime import datetime
    import sqlite3
    if database.is_symlink():
        raise ValueError("database must not be a symlink")
    if not database.is_file():
        return []
    db = sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=1)
    try:
        names = tuple(name for name in (session, own_id) if name)
        rows = db.execute("SELECT payload FROM receipts WHERE " + " OR ".join(["instr(payload, ?) > 0"] * len(names)),
                          names).fetchall()
    finally:
        db.close()
    since -= _RECEIPT_TICK
    found = []
    for (raw,) in rows:
        try:
            receipt = json.loads(raw)
            created = datetime.fromisoformat(receipt.get("created_at", "1970-01-01T00:00:00+00:00")).timestamp()
            if receipt.get("harness") == harness and receipt.get("session") in names and created >= since:
                found.append((created, receipt))
        except Exception:
            continue
    found.sort(key=lambda item: item[0])  # stable: equal times keep insertion order
    return found


def _get_session_receipt(database, harness, session, since, own_id=None):
    """The oldest receipt of the edit window, or None."""
    receipts = _get_session_receipts(database, harness, session, since, own_id)
    return receipts[0][1] if receipts else None


def _has_staged_candidates(state, session, since):
    """Candidates staged in this edit window; an older entry must not answer for a new session."""
    try:
        from beyin_v3_learning import has_candidates
        return has_candidates(state, session, since=since, status=None)
    except Exception:
        return False


def _has_knowledge_update(vault, receipt, since):
    """A distilled note cited by this receipt with a recent mtime."""
    if not receipt or not vault:
        return False
    from beyin_v3_projections import is_distillation, is_distilled_note
    root = Path(vault).resolve()
    refs = receipt.get("refs")
    if not isinstance(refs, (list, tuple)):
        return False
    for ref in refs:
        if not isinstance(ref, str) or not ref.strip():
            continue
        try:
            rel = ref.strip().replace('\\', '/')
            if not is_distilled_note(rel):
                continue
            lexical = root / rel
            if lexical.is_symlink():
                continue
            path = lexical.resolve()
            resolved_rel = path.relative_to(root).as_posix()
            if not path.is_file() or not is_distillation(root, resolved_rel):
                continue
            if path.stat().st_mtime >= since:
                return True
        except (ValueError, OSError):
            continue
    return False


def _vault_anchor(resolved, root):
    """The vault folder as this resolved path spells it, or None outside the vault. resolve() keeps the
    letter case and Unicode form it was given, and a client may report another one than the hook is
    pinned to: the folder itself decides, as in beyin_v3_shell_edits."""
    anchor = Path(*resolved.parts[:len(root.parts)])
    try:
        return anchor if anchor == root or os.path.samefile(anchor, root) else None
    except OSError:
        return None


def _edits_knowledge(vault, payload):
    """True when this PostToolUse wrote a distilled note through an editor tool.

    The note's own mtime precedes the hook that opens the edit window, so a window whose
    first edit is the knowledge note keeps that evidence here instead of in the mtime scan.
    """
    from beyin_v3_hygiene import edited_paths
    from beyin_v3_projections import is_distillation
    root = Path(vault).resolve()
    for path in edited_paths(payload, limit=None):
        try:
            if path.is_symlink():
                continue
            resolved = path.resolve()
            anchor = _vault_anchor(resolved, root)
            if anchor is not None and is_distillation(root, resolved.relative_to(anchor).as_posix()):
                return True
        except (ValueError, OSError):
            continue
    return False


def _edits_only_session_notes(vault, payload):
    """True when every path is the agent's own closing note: its companion folder, distilled knowledge
    or Claude's memory folder (the global bridge counts edits outside the vault too).

    Written after the receipt, the session card or the lesson of that same receipt is no new work to record.
    """
    from beyin_v3_companion import directory
    from beyin_v3_hygiene import edited_paths
    from beyin_v3_projections import DISTILLATION_ROOTS
    try:
        root, companion = Path(vault).resolve(), directory(vault)
        paths = [path.resolve() for path in edited_paths(payload, limit=None, include_deleted=True)]
        return bool(paths) and all(
            re.search(r"/\.claude/projects/[^/]+/memory/", path.as_posix()) or
            companion is not None and path.is_relative_to(companion.resolve()) or
            path.relative_to(root).as_posix().startswith(DISTILLATION_ROOTS) for path in paths)
    except (ValueError, OSError, RuntimeError):
        return False


def _edits_only_outside_vault(vault, payload):
    """Only suppress when every identified editor path is known to be outside.

    Keep the historical reminder for pathless/unsupported events, malformed paths,
    and relative paths without an absolute payload cwd. No file contents are read.
    """
    from beyin_v3_hygiene import edited_paths
    tool_input = payload.get("tool_input")
    if vault is None or not isinstance(tool_input, dict):
        return False
    cwd = payload.get("cwd")
    has_cwd = isinstance(cwd, str) and bool(cwd.strip()) and Path(cwd).is_absolute()
    for key in ("file_path", "path", "notebook_path"):
        if key in tool_input:
            value = tool_input[key]
            if not isinstance(value, str) or not value.strip() or "\0" in value:
                return False
            if not has_cwd and not Path(value.strip()).is_absolute():
                return False
    if "command" in tool_input:
        command = tool_input["command"]
        if (not isinstance(command, str) or "*** Begin Patch" not in command
                or "*** End Patch" not in command or not has_cwd or "\0" in command):
            return False
        headers = ("*** Add File: ", "*** Update File: ", "*** Move to: ", "*** Delete File: ")
        for line in command.splitlines():
            if line.startswith("***") and line not in ("*** Begin Patch", "*** End Patch", "*** End of File"):
                if not line.startswith(headers) or not line.partition(": ")[2].strip():
                    return False
    try:
        root = Path(vault).resolve()
        paths = edited_paths(payload, limit=None, include_deleted=True)
        return bool(paths) and all(_vault_anchor(path.resolve(), root) is None for path in paths)
    except (ValueError, OSError, RuntimeError):
        return False


def _bridge_cli(command):
    """The bridge's command line, or a bounded pointer when an extreme vault path would not fit."""
    command = str(command)
    return command if len(command) <= BRIDGE_CLI_LIMIT else "beyin.py in the Beyin vault folder"


def _shell_edit(payload, vault, state, harness):
    """A shell edit of this turn as {'at', 'knowledge'}, or None; Claude Code and Antigravity transcripts.

    Codex PostToolUse and Stop inputs carry no comparable verified record of shell calls, so
    Codex keeps the editor-only window.
    """
    if harness not in ("claude", "antigravity") or vault is None:
        return None
    from beyin_v3_shell_edits import shell_edit
    return shell_edit(payload, vault, state, harness=harness)


def _queue_observed_edit(vault, state, payload, harness, observed, at=None, grant_origin=None):
    """Queue a shell or CLI edit like an editor PostToolUse, so receipt coverage counts its turn
    as edited and a later question turn does not reopen it (#212). Metadata only, marked as such."""
    try:
        event_id = payload.get("event_id")
        enqueue_event(vault, state, dict(payload, hook_event_name="PostToolUse",
                                         event_id=str(event_id) + ":" + observed + "-edit" if event_id else None),
                      harness, observed=observed, at=at, grant_origin=grant_origin)
    except Exception:
        pass  # coverage bookkeeping never costs the reminder


def _queue_cli_edit(flag, vault, state, payload, harness="claude", grant_origin=None):
    """Consume the flag `beyin.py` left for a note or task written through a client shell tool
    (mark_session_edit): shell commands queue no PostToolUse, so this Stop queues one at the write's
    time. Runs before the one-shot reminder checks, as an editor PostToolUse is queued regardless of them."""
    try:
        try:
            at = json.loads(flag.read_text(encoding="utf-8")).get("at")
        except FileNotFoundError:
            return
        except (OSError, ValueError, AttributeError):
            at = None
        remove_file(flag)
        valid = isinstance(at, (int, float)) and not isinstance(at, bool) and 0 < at <= time.time()
        _queue_observed_edit(vault, state, payload, harness, "cli", at=float(at) if valid else None,
                             grant_origin=grant_origin)
    except Exception:
        pass  # coverage bookkeeping never costs the reminder


def _reminded(marker, window):
    """A reminder marker names the edit window it reminded; an empty one ([kaydetme], or an older hook) counts for all."""
    try:
        text = marker.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    try:
        return not text or json.loads(text)["at"] == window
    except (ValueError, TypeError, KeyError):
        return True  # an unreadable marker stays quiet, as before


def reminder_opt_out(folder, digest, *, strict=False):
    """[kaydetme] for this session: .optout, or the empty .done/.kdone pair that hooks before #754 wrote.
    A pair the reminders wrote names its window, so it is not an opt-out.
    With strict=True, propagate I/O errors other than a missing marker."""
    folder = Path(folder)

    def marker_info(suffix):
        try:
            return os.lstat(folder / (digest + suffix))
        except FileNotFoundError:
            return None
        except OSError:
            if strict:
                raise
            return None

    if marker_info(".optout") is not None:
        return True
    legacy = (marker_info(suffix) for suffix in (".done", ".kdone"))
    if strict:
        legacy = tuple(legacy)  # Check both markers even if the first is absent.
    return all(info is not None and info.st_size == 0 for info in legacy)


def _waits_for_agent(payload):
    """A Claude Stop that is a pause for a running subagent or workflow, not the end of the work.

    A shell job, a monitor or a schedule can stay open for the whole session, so they do not count."""
    tasks = payload.get("background_tasks")
    return isinstance(tasks, list) and any(
        isinstance(task, dict) and task.get("type") in ("subagent", "workflow") and task.get("status") == "running"
        for task in tasks)


def _receipt_reminder_result(marker, pending, event, deferred, reason, harness=None, window=None):
    if deferred and event == "Stop":
        # Empty, per-session markers carry neither transcript nor rendered text.
        pending.touch(exist_ok=False)
        return None
    from beyin_v3_learning import _ledger_lock
    # Only one hook may advance this marker from the previous edit window.
    with _ledger_lock(marker.parent, timeout=0.3, lock_name="receipt-reminder.lock"):
        if _reminded(marker, window):
            return None
        atomic(marker, {"at": window})
    if deferred:
        remove_file(pending)
        return {"context": "Reminder from the previous turn: " + reason}
    reason += STOP_CLOSING
    if harness == "antigravity":
        return {"decision": "continue", "reason": reason}
    return {"decision": "block", "reason": reason}


def receipt_reminder(payload, state, harness, event, vault=None, bridge_cli=None, *, grant_origin=None, gate=None):
    """Track edits and return a one-time Stop block or deferred user-prompt notice.

    Installed PostToolUse hooks match Edit|Write|apply_patch|MultiEdit|NotebookEdit for Claude and
    Codex. Known vault-external edits do not mark the session; unknown/pathless
    events retain the legacy reminder behavior without reading transcripts.
    Without such an edit, a Claude or Antigravity Stop reads the bounded tail of its own transcript once:
    a vault Markdown file named by a shell command of this turn and modified while that
    command ran opens the same window (#212, beyin_v3_shell_edits). A note or task written
    with beyin.py through the Bash tool opens the window itself; its flag reaches coverage here.
    Stop then looks for a receipt of this harness and session in the runtime store.
    If a receipt declared learnings but no note under knowledge/ was touched,
    Stop reminds once to distill into knowledge/concepts/.

    `bridge_cli` is the global bridge's Beyin command line (#500): there every edit belongs to
    the external project, so vault-external edits open the window, and the Stop reasons name
    that command line and note-create instead of a relative `beyin.py`.
    """
    if harness == "hermes":  # its plugin reminds by itself; only [kaydetme] is kept here, also from the first message
        event, gate = "UserPromptSubmit" if event == "SessionStart" else event, False
    if harness not in ("claude", "codex", "pi", "antigravity", "hermes") or event not in ("UserPromptSubmit", "PostToolUse", "Stop"):
        return None
    if os.environ.get("BEYIN_V3_NO_RECEIPT_REMINDER") == "1":
        gate = False  # no reminder, but [kaydetme] below is still kept for chat trace
    if gate is None:
        from beyin_v3_preferences import receipt_gate_enabled
        gate = receipt_gate_enabled(vault)
    if not gate:
        # Chat trace, corrections and the write log share the user's no-memory choice.
        session = payload.get('session_id')
        if (event == 'UserPromptSubmit' and isinstance(session, str) and session
                and not is_synthetic_prompt(payload) and has_opt_out(prompt_text(payload))):
            try:
                folder = Path(state) / 'receipt-reminders'
                folder.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256(session.encode()).hexdigest()
                (folder / (digest + '.optout')).touch()
                remove_file(folder / (digest + '.pending-context-fill'))
            except (OSError, UnicodeError):
                pass
        return None
    try:
        session_id = payload.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            return None
        digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        folder = Path(state) / "receipt-reminders"
        done, edited = folder / (digest + ".done"), folder / (digest + ".edited")
        kdone = folder / (digest + ".kdone")
        optout = folder / (digest + ".optout")
        pending_receipt = folder / (digest + ".pending-receipt")
        pending_knowledge = folder / (digest + ".pending-knowledge")
        next_prompt = event == "UserPromptSubmit"
        # In the global bridge, installing the event is the choice; the variable is the vault's own switch.
        context_mode = harness == "claude" and (bridge_cli is not None
                                                or os.environ.get("BEYIN_V3_RECEIPT_REMINDER") == "context")
        # The global bridge defers only for a session whose UserPromptSubmit reached it (#1581): an
        # older install without that hook keeps the blocking Stop instead of a notice nobody delivers.
        prompt_seen = folder / (digest + ".prompt")
        if context_mode and next_prompt and bridge_cli is not None:
            folder.mkdir(parents=True, exist_ok=True)
            prompt_seen.touch()
        deferred = context_mode and (bridge_cli is None or prompt_seen.is_file())
        if event == "Stop" and harness in ("claude", "antigravity"):
            _queue_cli_edit(folder / (digest + ".cli"), vault, state, payload, harness=harness, grant_origin=grant_origin)
        if next_prompt:
            # Quoted worker output is data, not the user's instruction to opt out.
            if is_synthetic_prompt(payload):
                return None
            if has_opt_out(prompt_text(payload)):
                folder.mkdir(parents=True, exist_ok=True)
                optout.touch()
                done.touch()
                kdone.touch()
                remove_file(edited)
                remove_file(pending_receipt)
                remove_file(pending_knowledge)
                remove_file(folder / (digest + '.pending-context-fill'))
                return None
            if not deferred or not (pending_receipt.is_file() or pending_knowledge.is_file()):
                return None
        if reminder_opt_out(folder, digest):
            return None
        if event == "PostToolUse":
            if bridge_cli is None and _edits_only_outside_vault(vault, payload):
                return None
            last = time.time()
            if not edited.exists():
                atomic(edited, {"at": last})
            elif vault is not None and _edits_only_session_notes(vault, payload):
                last = edited.stat().st_mtime
            if vault is not None and _edits_knowledge(vault, payload):
                marker = json.loads(edited.read_text(encoding="utf-8"))
                if marker.get("knowledge") is not True:
                    atomic(edited, dict(marker, knowledge=True))
            # The file's own time is the last edit: parallel edits need no read and rewrite for it.
            os.utime(edited, (last, last))
            return None
        # A continued Stop gives no reminder, but it still closes a window that has its receipt.
        continued = payload.get("stop_hook_active") is True
        if not edited.exists():
            if next_prompt or continued:
                remove_file(pending_receipt)
                remove_file(pending_knowledge)
                return None
            # The global bridge keeps its editor-only window (#500): no transcript read there.
            shell = _shell_edit(payload, vault, state, harness) if bridge_cli is None else None
            if shell is None:
                return None
            atomic(edited, {"at": shell["at"], "knowledge": True} if shell["knowledge"] else {"at": shell["at"]})
            os.utime(edited, (shell["at"], shell["at"]))
            _queue_observed_edit(vault, state, payload, harness, "shell", grant_origin=grant_origin)
        # The edit stays recorded for the Stop after the pause. A continued Stop still closes its window.
        if event == "Stop" and harness == "claude" and not continued and _waits_for_agent(payload):
            return None
        marker = json.loads(edited.read_text(encoding="utf-8"))
        since = float(marker["at"])
        session = digest[:24]  # the queued checkpoint's session value
        db_path = Path(state) / "memory.sqlite3"
        receipts = _get_session_receipts(db_path, harness, session, since, session_id)
        # An edit after the last receipt is work no receipt names. A continued Stop, the note a learning
        # reminder asked for or a window already reminded closes as before: one left open would keep
        # the next window's reminder from coming.
        if (receipts and not continued and not _reminded(done, since) and not _reminded(kdone, since) and
                receipts[-1][0] < edited.stat().st_mtime - _RECEIPT_TICK):
            receipts = []
        if not receipts:
            if next_prompt and not pending_receipt.is_file():
                remove_file(pending_knowledge)
                return None
            if not continued and not _reminded(done, since):
                # Keep the edit window so a later Stop can check a new receipt for learning.
                reason = (BRIDGE_RECEIPT_REMINDER.format(cli=_bridge_cli(bridge_cli), harness=harness, session=session)
                          if bridge_cli is not None else _local_cli(RECEIPT_REMINDER.format(harness=harness, session=session)))
                result = _receipt_reminder_result(done, pending_receipt, event, deferred, reason, harness=harness,
                                                  window=since)
                if result and event == 'Stop' and harness in ('claude', 'codex') and bridge_cli is None:
                    from beyin_v3_preferences import receipt_notice
                    try:
                        if receipt_notice(state):
                            result['systemMessage'] = 'Beyin: iş kaydı yazılmadı. Ajana hatırlatıldı.'
                    except OSError:
                        pass
                return result
            return None

        if deferred:
            remove_file(pending_receipt)
        if next_prompt and not pending_knowledge.is_file():
            return None

        # Receipt exists! Check if any receipt of the window declared learning or explicitly
        # claimed no learning; a declared learning outranks a bare 'yok' (#1517).
        # The knowledge tree walk and the ledger read run only when a reminder is still due.
        if not _reminded(kdone, since):
            from beyin_v3_learning import receipt_learning
            kinds = [receipt_learning(receipt.get("summary", ""))[0] for _, receipt in receipts]
            reason = (KNOWLEDGE_REMINDER if 'declared' in kinds
                      else NO_LEARNING_CHALLENGE_REMINDER.format(session=session)
                      # A later 'yok (gerekçe)' answers the bare one; a declared lesson stays due.
                      if 'bare_none' in kinds and kinds[-1] != 'none' else None)
            if (reason and marker.get("knowledge") is not True and
                    not _has_staged_candidates(state, session, since) and
                    not any(_has_knowledge_update(vault, receipt, since) for _, receipt in receipts)):
                if continued:
                    return None
                if bridge_cli is not None:
                    cli = _bridge_cli(bridge_cli)
                    reason = (reason.replace("python3 beyin.py", cli) +
                              f" Beyin CLI for this project: {cli}; write the note with note-create.")
                else:
                    reason = _local_cli(reason)
                return _receipt_reminder_result(kdone, pending_knowledge, event, deferred, reason, harness=harness,
                                                window=since)

        if deferred:
            remove_file(pending_knowledge)
        remove_file(edited)  # later edits open a new window
        return None
    except Exception:
        return None  # fail open: never block Stop on a bookkeeping error


def enqueue_event(vault, state, payload, harness, observed=None, at=None, *, grant_origin=None, observed_keys=None, receipt_gate=True):
    state = Path(state)
    metadata = {"event": payload.get("hook_event_name"), "harness": harness,
                "session": hashlib.sha256(str(payload.get("session_id", "unknown")).encode()).hexdigest()[:24]}
    if not receipt_gate:
        # A delayed worker may run after ownership changes again.
        metadata['receipt_gate_off'] = True
    # Keep a bounded label and opaque identity, never the full project path.
    from beyin_v3_bridge import origin
    # Only the bridge supplies a resolved Kapı grant. Native events derive their origin from cwd.
    project = grant_origin if grant_origin is not None else origin(payload, harness, vault)
    if project:
        metadata.update(project)
    if payload.get('no_memory') is True:
        metadata['no_memory'] = True
    if observed:
        # Recorded by the hook itself, not delivered by the client (a Stop-time shell or CLI edit).
        metadata['observed'] = observed
    elif (payload.get('hook_event_name') == 'PostToolUse' and vault is not None
          and isinstance(payload.get('session_id'), str) and payload['session_id'] not in ('', 'unknown')):
        writes = _editor_writes(vault, state, payload)
        if writes:
            metadata['writes'] = writes
            if observed_keys is not None:
                observed_keys.update(row['source'] for row in writes)
    if payload.get('hook_event_name') in ('UserPromptSubmit', 'SessionStart') and is_synthetic_prompt(payload):
        # No person typed this turn (#373): the event stays observable, but it opens no receipt checkpoint.
        metadata['synthetic'] = True
    elif isinstance(payload.get('prompt'), str) and payload['prompt'].strip():
        # Hermes and OpenCode deliver the first user prompt as SessionStart; keep only the fact, never the text.
        metadata['prompted'] = True
    event_id = payload.get("event_id")
    identity = str(event_id or uuid.uuid4().hex)
    key = hashlib.sha256(identity.encode()).hexdigest()
    path = state / "hook-queue" / (key + ".json")
    if event_id:  # only an id the client gave can come twice; a new one never waits for the index
        from beyin_v3_hook_done import acknowledged
        if path.exists() or (state / "hook-done" / (key + ".json")).exists() or acknowledged(state, key):
            return key
    atomic(path, dict(metadata, at=time.time() if at is None else at))
    return key


EDITOR_WRITE_MAX_BYTES = 8 * 1024 * 1024


def _stored_editor_path(anchor, parts):
    """The path below anchor as the directory inventory spells it, or None.

    macOS opens a typed `ç` for a name Finder stored as c + cedilla: that one name is the note's.
    Letter case must match, including on case-insensitive disks."""
    stored = Path()
    for part in parts:
        with os.scandir(anchor / stored) as entries:
            names = {entry.name for entry in entries}
        if part not in names:
            import unicodedata
            form = unicodedata.normalize('NFC', part)
            same = [name for name in names if unicodedata.normalize('NFC', name) == form]
            if len(same) != 1:
                return None
            part, = same
        stored = stored / part
    return stored


def _editor_writes(vault, state, payload):
    """[{source, sha256}] for vault notes an editor tool wrote (#771 item 4): facts only.

    `source` is the sha256 of the vault-relative path cut to 24 hex, `sha256` the bytes the tool
    left. The hook cannot know which index event will hold them, so it links nothing; a reader
    compares these facts with `events`. A path the sync scan never reads is never read here
    (the scan's own name rules, its file-sync clash copies and `excluded_dirs`). No path and no
    text enter the queue.
    """
    try:
        from beyin_v3 import _path_redirected
        from beyin_v3_hygiene import edited_paths, sensitive_excluded
        from beyin_v3_index import applied_keys, dir_key, exclusions, root_applied_keys, root_keys
        from beyin_v3_source_paths import EXCLUDED_DIRS, scan_skips_dir, scan_skips_file, stamped_copy
        root = Path(vault).resolve()
        paths = edited_paths(payload, limit=20)
        if paths:
            excluded_raw, report = exclusions(state, root)
            excluded = applied_keys(excluded_raw, EXCLUDED_DIRS)
            root_excluded = root_applied_keys(root_keys(report), EXCLUDED_DIRS)
        else:
            excluded = root_excluded = frozenset()
    except Exception:
        return []
    writes = []
    for path in paths:
        try:
            resolved = path.resolve()
            spelled = _vault_anchor(resolved, root)
            if spelled is None:
                continue
            *folders, name = resolved.relative_to(spelled).parts
            # A scan never follows a redirected entry. Compare the editor's spelling
            # below the vault root, allowing a platform alias above it (e.g. /var).
            anchor = path.parents[len(folders)]
            if anchor.resolve() != spelled or (path.is_relative_to(spelled) and anchor != spelled):
                continue
            if any(_path_redirected(parent) for parent in (path, *path.parents[:len(folders) + 1])):
                continue
            if (scan_skips_file(name) or stamped_copy(name)
                    or any(scan_skips_dir(part, sensitive_excluded) or dir_key(part) in excluded for part in folders)
                    or (folders and dir_key(folders[0]) in root_excluded)):
                continue
            relative = _stored_editor_path(anchor, path.relative_to(anchor).parts)
            if relative is None:
                continue
            if not path.is_file() or path.stat().st_size > EDITOR_WRITE_MAX_BYTES:
                continue
            with path.open('rb') as handle:
                content = handle.read(EDITOR_WRITE_MAX_BYTES + 1)  # a file growing after stat stays bounded
            if len(content) > EDITOR_WRITE_MAX_BYTES:
                continue
            writes.append({'source': hashlib.sha256(relative.as_posix().encode()).hexdigest()[:24],
                           'sha256': hashlib.sha256(content).hexdigest()})
        except Exception:
            continue
    return writes


def record_editor_writes(engine, entries):
    """Store each queued editor write as a `write_log` fact (kind `editor`, no before hash); it never costs the drain."""
    from beyin_v3 import HARNESSES
    rows = []
    for entry in entries:
        at = entry.get('at')
        if (not isinstance(at, (float, int)) or not 0 < at < 253402300800
                or entry.get('harness') not in HARNESSES or not isinstance(entry.get('writes'), list)):
            continue
        session, delivery = entry.get('session'), entry.get('delivery')
        if (not isinstance(session, str) or not re.fullmatch(r'[0-9a-f]{24}', session)
                or not isinstance(delivery, str) or not re.fullmatch(r'[0-9a-f]{64}', delivery)):
            continue
        for ordinal, write in enumerate(entry['writes'][:20]):
            if not isinstance(write, dict):
                continue
            source, digest = write.get('source'), write.get('sha256')
            if (isinstance(source, str) and re.fullmatch(r'[0-9a-f]{24}', source)
                    and isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest)):
                rows.append((delivery, ordinal, session, entry['harness'], at, 'editor', source, None, digest))
    if not rows:
        return
    try:
        engine.log_writes(rows)
    except Exception:
        pass


def _read_queue_event(path):
    """Only typed metadata reaches checkpoint sorting and SQLite bindings."""
    event = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(event, dict):
        raise ValueError("invalid hook event")
    at = event.get('at')
    # REAL affinity accepts an integer epoch too, but SQLite bindings cannot
    # represent arbitrary Python ints. The upper bound is the last UTC year.
    if type(at) not in (int, float) or not 0 < at < 253402300800:
        raise ValueError("invalid hook event timestamp")
    for key in ('event', 'harness', 'session', 'project', 'project_id'):
        value = event.get(key)
        if value is None and key in ('project', 'project_id'):
            continue
        if not isinstance(value, str):
            raise ValueError("invalid hook event metadata")
        value.encode('utf-8')  # SQLite cannot bind lone JSON surrogate escapes.
    return event


def drain_queue(vault, state, maintenance=False):
    state = Path(state)
    from beyin_v3_sync import SyncEngine
    pending = list((state / "hook-queue").glob("*.json"))
    try:
        # Read in the worker, once per run. A part held by a file that cannot be read does not run,
        # as an off one: it never writes into a vault whose user may have switched it off. A release
        # caught half way (this module missing or broken) must still sync; the parts then run
        # only when there is no .beyin-parts.json for the reader to have honoured.
        try:
            from beyin_v3_parts import read_switches, stopped
            switches = read_switches(vault)
            off, held = stopped(switches), [entry['name'] for entry in switches['held']]
        except Exception:
            held = []
            off = (('seed/companion', 'jobs/skill-mirror', 'jobs/receipt-gate')
                   if os.path.lexists(Path(vault) / '.beyin-parts.json') else ())
        if (state / 'v3-install.json').exists() and 'seed/companion' not in off:
            from beyin_v3_companion import initialize
            initialize(vault, state)
        engine = SyncEngine(vault, state)
        from beyin_v3_projections import record_checkpoints
        events = {}
        quarantined = 0
        for path in pending:
            try:
                events[path] = _read_queue_event(path)
            except FileNotFoundError:
                continue  # Another worker already moved the item.
            except (ValueError, RecursionError):
                # Keep the original bytes outside the pending glob. A read I/O
                # failure, unlike malformed data, remains eligible for retry.
                try:
                    rename_file(path, path.with_suffix('.' + uuid.uuid4().hex + '.invalid'))
                except FileNotFoundError:
                    continue
                quarantined += 1
        if 'jobs/receipt-gate' not in off:
            record_checkpoints(engine, events.values())
        result = engine.sync(receipt_gate='jobs/receipt-gate' not in off)
        # Replaying a queue file must keep the same delivery id.
        record_editor_writes(engine, [dict(entry, delivery=path.stem) for path, entry in events.items()])
        if quarantined:
            result['quarantined_hook_events'] = quarantined
        if held:
            result['parts_held'] = held
        from beyin_v3_secret_health import health as secret_filter_health
        result['secrets_redacted'] = secret_filter_health(state)['total']
        gap_path = state/'receipt-gaps.json'
        if 'jobs/receipt-gate' not in off and gap_path.exists():
            gaps = json.loads(gap_path.read_text(encoding='utf-8'))
            result['potential_missing_receipts'] = gaps['potential_missing_receipts']
            # The prompt warning names only the last 7 days, already counted by this sync (#373, #462).
            recent = (gaps.get('receipt_coverage') or {}).get('last_7d') or {}
            result['recent_missing_receipts'] = recent.get('missing', 0)
            result['recent_no_observed_edit'] = recent.get('missing_no_observed_edit', recent.get('no_observed_edit', 0))
        # Skill mirroring owns no queued event, so its outcome is reported for
        # attention but never withholds acknowledgement of drained source events.
        # A failure (a looping or broken skills root link in vault content, for
        # one) is reported the same way instead of failing the whole drain.
        try:
            if 'jobs/skill-mirror' in off:
                # Switched off or held: no copy, link or backup folder; copies made earlier stay as they are.
                skills = {}
            else:
                from beyin_v3_skills import sync_skills
                skills = sync_skills(vault, state)
        except Exception as exc:
            skills = {"conflicts": ["skill-sync"]}
            result = dict(result, skill_error=type(exc).__name__)
        if skills.get("conflicts"):
            result = dict(result, skill_conflicts=skills["conflicts"])
        if skills.get("unmanaged"):
            result = dict(result, skill_unmanaged=skills["unmanaged"])
    except Exception as exc:
        record_error(state, exc)
        remaining = len(list((state / "hook-queue").glob("*.json")))
        return {"processed": 0, "failed": remaining, "pending": remaining}
    atomic(state / "hook-health.json", {"at": time.time(), "worker_pid": os.getpid(), "sync": result})
    # A degraded scan is complete but excluded one or more invalid sources. The
    # fresh healthy subset may be injected with an explicit warning. Source
    # conflicts still block acknowledgement because ownership is ambiguous.
    # Receipt view conflicts (outcomes.md, daily/v3) own no queued event (#323).
    source_conflicts = SyncEngine._write_blockers(result)
    if (result.get("status") in ("ok", "succeeded", "synced", "degraded")
        or (result.get("status") == "conflict" and not source_conflicts)) and not source_conflicts:
        remove_file(state / "hook-error.json")
        processed = 0
        # Acknowledge under the index's writer lock. On Windows two workers that both open a
        # queued file before either moves it can both "succeed" (the second rename follows the
        # moved file), so one event was counted twice once syncs got fast enough to overlap.
        with engine.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for path in events:
                (state / "hook-done").mkdir(parents=True, exist_ok=True)
                try:
                    replace_file(path, state / "hook-done" / path.name)
                except FileNotFoundError:
                    continue  # Another worker already atomically acknowledged this event.
                processed += 1
        # Compaction is best effort and runs only after durable acknowledgement.
        # A failure leaves old JSONs in place and cannot turn a successful sync into a retry.
        try:
            from beyin_v3_hook_done import prune
            prune(engine.store)
        except Exception:
            pass
        if maintenance:
            # Bounded event retention and stale temp files (#585), never in a worker that a
            # prompt or session-start hook waits for: the hook's own budget is not spent here.
            try:
                from beyin_v3_retention import maintain
                maintain(engine.store)
            except Exception:
                pass
        drained = {"processed": processed, "failed": 0, "pending": len(list((state / "hook-queue").glob("*.json")))}
        if quarantined:
            drained["quarantined"] = quarantined
        return drained
    remaining = len(list((state / "hook-queue").glob("*.json")))
    return {"processed": 0, "failed": remaining, "pending": remaining}


ANTIGRAVITY_TRANSCRIPT_LIMIT = 2 * 1024 * 1024
ANTIGRAVITY_TRANSCRIPT_HEAD = 64 * 1024


def _parse_antigravity_steps(raw, *, start_at_zero=False):
    """Parse JSONL bytes into a contiguous {step_index: type} mapping, or None."""
    steps = {}
    expected = 0 if start_at_zero else None
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            return None
        index, kind = row.get('step_index'), row.get('type')
        if type(index) is not int or index < 0 or not isinstance(kind, str):
            return None
        if expected is not None and index != expected:
            return None
        steps[index] = kind
        expected = index + 1
    return steps


def _antigravity_transcript_steps(value):
    """Read only step metadata from a bounded Antigravity transcript.

    Files up to ANTIGRAVITY_TRANSCRIPT_LIMIT are parsed in full into one mapping
    (returned as (steps, steps)). Larger files read a bounded head and tail from
    the same already-opened descriptor so long sessions still filter subagent and
    wakeup turns without unbounded memory or I/O.
    """
    if not isinstance(value, str) or '\0' in value:
        return None
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != '.jsonl' or path.drive.startswith(('\\', '//')):
        return None
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or _is_link_or_reparse(info)
                or path.resolve(strict=True) != path):
            return None
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        flags |= getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return None
            if opened.st_size <= ANTIGRAVITY_TRANSCRIPT_LIMIT:
                raw = handle.read(ANTIGRAVITY_TRANSCRIPT_LIMIT + 1)
                if len(raw) > ANTIGRAVITY_TRANSCRIPT_LIMIT:
                    return None
                steps = _parse_antigravity_steps(raw, start_at_zero=True)
                return (steps, steps) if steps is not None else None
            head_raw = handle.read(ANTIGRAVITY_TRANSCRIPT_HEAD)
            tail_offset = opened.st_size - ANTIGRAVITY_TRANSCRIPT_LIMIT
            handle.seek(tail_offset - 1)
            prev = handle.read(1)
            tail_raw = handle.read(ANTIGRAVITY_TRANSCRIPT_LIMIT + 1)
        if len(tail_raw) > ANTIGRAVITY_TRANSCRIPT_LIMIT:
            return None
        nl = head_raw.rfind(b'\n')
        head_raw = head_raw[:nl + 1] if nl >= 0 else b''
        if prev != b'\n':
            nl = tail_raw.find(b'\n')
            tail_raw = tail_raw[nl + 1:] if nl >= 0 else b''
        head = _parse_antigravity_steps(head_raw, start_at_zero=True)
        tail = _parse_antigravity_steps(tail_raw, start_at_zero=False)
        if head is None or tail is None:
            return None
        if head and tail:
            if max(head) > max(tail):
                return None
            for index, kind in head.items():
                if index in tail and tail[index] != kind:
                    return None
        return head, tail
    except (OSError, RuntimeError, ValueError):
        return None


def _antigravity_tail(value):
    """Complete lines in the bounded tail of a regular, non-link Antigravity .jsonl transcript."""
    if not isinstance(value, str) or not value.strip() or '\0' in value or value.startswith(('\\', '//')):
        return None
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != '.jsonl' or path.drive.startswith(('\\', '//')):
        return None
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or _is_link_or_reparse(info)
                or path.resolve(strict=True) != path):
            return None
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        flags |= getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return None
            start = max(0, opened.st_size - ANTIGRAVITY_TRANSCRIPT_LIMIT)
            if start:
                handle.seek(start)
            raw = handle.read(ANTIGRAVITY_TRANSCRIPT_LIMIT)
        lines = raw.split(b'\n')
        return lines[1:] if start else lines
    except (OSError, RuntimeError, ValueError):
        return None


def antigravity_latest_checkpoint(transcript_path):
    """Highest integer step_index of a CHECKPOINT step in the bounded transcript tail, or None."""
    lines = _antigravity_tail(transcript_path)
    if not lines:
        return None
    latest = None
    for raw in reversed(lines):
        if b'CHECKPOINT' not in raw or not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            continue
        if (not isinstance(row, dict) or row.get('type') != 'CHECKPOINT'
                or row.get('source') not in (None, 'SYSTEM')):
            continue
        step = row.get('step_index')
        if type(step) is int and step >= 0 and (latest is None or step > latest):
            latest = step
    return latest


def antigravity_subagent_root(payload):
    """The main conversation of a sub-agent's event, or None. Antigravity names it in every event."""
    root = payload.get('rootConversationId')
    if (isinstance(root, str) and root and root != payload.get('conversationId')
            and os.environ.get('BEYIN_V3_FILTER_HARNESS_TURNS') != '0'):
        return root


def _antigravity_nonhuman_turn(payload, event):
    if os.environ.get('BEYIN_V3_FILTER_HARNESS_TURNS') == '0':
        return False
    initial = payload.get('initialNumSteps')
    last_input = payload.get('lastUserInput')
    if type(initial) is not int or initial < 0 or not isinstance(last_input, str):
        return False  # older clients do not supply these fields
    if event == 'PreInvocation' and initial == 0:
        return last_input == ''
    if event == 'Stop' and last_input != '':
        return False  # the parent can stop after planner steps
    parsed = _antigravity_transcript_steps(payload.get('transcriptPath'))
    if not parsed:
        return False
    head, tail = parsed
    if not tail or initial > max(tail) + 1:
        return False
    if event == 'PreInvocation':
        step_type = tail.get(initial - 1)
        if step_type is None:
            step_type = head.get(initial - 1)
        return step_type == 'PLANNER_RESPONSE'
    # Stop asks about the whole conversation: one USER_INPUT anywhere makes it human. A bounded
    # read of a long transcript decides only when its head and tail leave no unread step between
    # them (step 0 included); otherwise it fails open, as every read over the limit did before.
    if 0 not in head or (head is not tail and min(tail) > max(head) + 1):
        return False
    kinds = set(head.values()) | set(tail.values())
    return 'USER_INPUT' not in kinds and 'PLANNER_RESPONSE' in kinds


# Antigravity file writes for the receipt edit window (#903). write_file and edit_file with their Path
# argument were observed in Antigravity CLI 1.5.18 PostToolUse payloads; code_action (TargetFile or
# AbsolutePath) is the step-type name the IDE reported in #905. write_to_file, replace_file_content
# and multi_replace_file_content are the IDE agent's file tools named in the 1.5.18 binary (its
# write_to_file example and its policy check read TargetFile); no PostToolUse payload with them was
# recorded. Reads (read_file, view_file, list_dir) and shell steps (run_command) are not writes.
# The installed PostToolUse matcher names the same tools, so other steps do not start Python at all.
ANTIGRAVITY_WRITE_TOOLS = ('write_file', 'edit_file', 'code_action',
                           'write_to_file', 'replace_file_content', 'multi_replace_file_content')
ANTIGRAVITY_EDIT_MATCHER = '^(?:' + '|'.join(ANTIGRAVITY_WRITE_TOOLS) + ')$'
ANTIGRAVITY_PATH_ARGS = ('Path', 'TargetFile', 'AbsolutePath')


def antigravity_tool_input(payload):
    """A Claude-shaped tool_input for one successful Antigravity file write, or None.

    Antigravity sends toolCall.name/args, not tool_input. A failed step (non-empty error) or
    any other tool changes no file, so it opens no edit window. A write without a known path
    argument keeps the pathless behaviour: it counts as an edit."""
    call = payload.get('toolCall')
    if not isinstance(call, dict) or call.get('name') not in ANTIGRAVITY_WRITE_TOOLS:
        return None
    if payload.get('error'):
        return None
    args = call.get('args')
    args = args if isinstance(args, dict) else {}
    for key in ANTIGRAVITY_PATH_ARGS:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            if value.strip()[:8].lower() == 'file:///':  # the agent may name a file by URI (changelog 1.5.18)
                from urllib.parse import unquote
                value = unquote(value.strip()[7:])
                value = value[1:] if re.match(r'/[A-Za-z]:', value) else value  # /C:/x is C:/x on Windows
            return {'file_path': value}
    return {}


def antigravity_session_marker(state, conversation):
    digest = hashlib.sha256(conversation.encode('utf-8', 'replace')).hexdigest()
    return Path(state) / 'antigravity-sessions' / (digest + '.json')


ANTIGRAVITY_NOTICE_LIMIT = 2000
ANTIGRAVITY_NOTICE_FILE_LIMIT = 8192
ANTIGRAVITY_NOTICE_MAX_AGE = 3600


def _is_link_or_reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))


def _antigravity_notice_path(state, conversation):
    digest = hashlib.sha256(conversation.encode('utf-8', 'replace')).hexdigest()
    return Path(state) / 'antigravity-notices' / (digest + '.json')


def _antigravity_notice_waiting(state, conversation):
    """True when a post-edit notice file exists for this conversation (stdlib only: the fast exit uses it)."""
    if not isinstance(conversation, str) or not conversation:
        return False
    try:
        _antigravity_notice_path(state, conversation).lstat()
    except (OSError, ValueError):
        return False
    return True


def _read_antigravity_notice(path, info, max_age=ANTIGRAVITY_NOTICE_MAX_AGE):
    """Read a verified regular notice file. Returns None on security/size mismatch, '' when stale/invalid."""
    if (not stat.S_ISREG(info.st_mode) or _is_link_or_reparse(info)
            or info.st_size > ANTIGRAVITY_NOTICE_FILE_LIMIT):
        return None
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            return None
        raw = handle.read(ANTIGRAVITY_NOTICE_FILE_LIMIT + 1)
    if len(raw) > ANTIGRAVITY_NOTICE_FILE_LIMIT:
        return None
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return ''
    if not isinstance(data, dict):
        return ''
    text = data.get('text')
    at = data.get('at')
    if (not isinstance(text, str) or not text.strip()
            or not isinstance(at, (int, float)) or isinstance(at, bool) or not math.isfinite(at)):
        return ''
    now = time.time()
    if now - at > max_age or at > now + 300:
        return ''
    if len(text) > ANTIGRAVITY_NOTICE_LIMIT:
        text = text[:ANTIGRAVITY_NOTICE_LIMIT - 1].rstrip() + '\n'
    elif not text.endswith('\n'):
        text += '\n'
    return text


def _queue_antigravity_notice(state, conversation, text):
    """Store a bounded, deduplicated post-edit notice for the conversation's next PreInvocation."""
    if not isinstance(conversation, str) or not conversation or not isinstance(text, str) or not text.strip():
        return
    path = _antigravity_notice_path(state, conversation)
    folder = path.parent
    try:
        try:
            folder_info = folder.lstat()
        except FileNotFoundError:
            folder.mkdir(parents=True, exist_ok=True)
            folder_info = folder.lstat()
        if _is_link_or_reparse(folder_info) or not stat.S_ISDIR(folder_info.st_mode):
            return
        existing = ''
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        if info is not None:
            if not stat.S_ISREG(info.st_mode) or _is_link_or_reparse(info):
                return
            if info.st_size <= ANTIGRAVITY_NOTICE_FILE_LIMIT:
                prior = _read_antigravity_notice(path, info, max_age=ANTIGRAVITY_NOTICE_MAX_AGE)
                if prior is None:
                    return
                existing = prior
        lines = []
        seen = set()
        for chunk in (existing, text):
            for line in chunk.splitlines():
                cleaned = line.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    lines.append(cleaned)
        if not lines:
            return
        combined = '\n'.join(lines) + '\n'
        if len(combined) > ANTIGRAVITY_NOTICE_LIMIT:
            combined = combined[:ANTIGRAVITY_NOTICE_LIMIT - 1].rstrip() + '\n'
        atomic(path, {'at': time.time(), 'text': combined})
    except (OSError, ValueError, RuntimeError):
        return


def _consume_antigravity_notice(state, conversation, max_age=ANTIGRAVITY_NOTICE_MAX_AGE):
    """Consume and return a pending Antigravity post-edit notice at most once; fail open."""
    if not isinstance(conversation, str) or not conversation:
        return ''
    path = _antigravity_notice_path(state, conversation)
    folder = path.parent
    try:
        folder_info = folder.lstat()
        if _is_link_or_reparse(folder_info) or not stat.S_ISDIR(folder_info.st_mode):
            return ''
        info = path.lstat()
        text = _read_antigravity_notice(path, info, max_age=max_age)
        if text is None:
            return ''
        try:
            remove_file(path)
        except OSError:
            pass
        return text
    except (OSError, ValueError, RuntimeError):
        return ''


def _antigravity_marker_key(folder):
    """This state's random key for prompt digests, created on first use; None when unavailable.

    The key lives beside the markers (`key.json`, never pruned, 0600 under the hook's umask).
    Two first-ever hooks racing may each write one; the later file wins, and a digest made
    with the other key only fails to match, which costs one extra retrieval, never a skip."""
    path = Path(folder) / 'key.json'
    for attempt in range(2):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            if attempt:
                return None
            try:
                import secrets
                atomic(path, {'key': secrets.token_hex(32)})
            except OSError:
                return None
            continue
        except (OSError, ValueError):
            return None
        key = data.get('key') if isinstance(data, dict) else None
        return bytes.fromhex(key) if isinstance(key, str) and re.fullmatch(r'[0-9a-f]{64}', key) else None
    return None


def _antigravity_prompt_digest(folder, text):
    """A keyed HMAC of the prompt the native SessionStart answered, or None without a key.

    The marker only has to recognise the same prompt again; a plain hash of a short prompt
    could be reversed by guessing, so the digest is keyed with this state's random key."""
    key = _antigravity_marker_key(folder)
    if key is None:
        return None
    import hmac
    return hmac.new(key, (text if isinstance(text, str) else '').encode('utf-8', 'replace'), hashlib.sha256).hexdigest()


def antigravity_continued_stop(payload):
    """True for a Stop that ends work a Stop hook asked to continue (Claude's stop_hook_active).

    Antigravity documents continuationActive for this, but CLI 1.5.18 sent the Stop after a
    {"decision":"continue"} with continuationActive false and executionNum 1, while the first
    Stop of every user message had executionNum 0. Either signal counts; the one-shot reminder
    markers (.done, .kdone) stay the real loop guard."""
    count = payload.get('executionNum')
    return payload.get('continuationActive') is True or (type(count) is int and count > 0)


# The terminationReason values of a normal Antigravity turn end; docs/v3/PLATFORM-TESTS.md and
# GLOBAL-BRIDGE.md name each of them (tests check it).
ANTIGRAVITY_NORMAL_TERMINATIONS = ('NO_TOOL_CALL', 'UNSPECIFIED')


def antigravity_abnormal_stop(payload):
    """True when an Antigravity Stop ended with an error or non-normal terminationReason.

    Antigravity sends terminationReason='NO_TOOL_CALL' with an empty error on a normal turn;
    USER_CANCELED, ERROR, MAX_INVOCATIONS, MAX_FORCED_INVOCATIONS, MAX_TOKEN_BUDGET_EXCEEDED,
    TERMINAL_STEP_TYPE, TERMINAL_CUSTOM_HOOK and INJECTED_RESPONSE must not be asked to
    continue. Absent or empty fields stay False so older clients keep normal Stop behaviour;
    UNSPECIFIED, the enum's zero value (no reason recorded), counts as absent. Other names the
    1.5.18 binary defines but its hook document does not list (CHAINED, EARLY_CONTINUE,
    HALTED_STEP) are not a normal end: the reminder waits for the next NO_TOOL_CALL Stop."""
    if not isinstance(payload, dict):
        return False
    err = payload.get('error')
    if isinstance(err, str) and err.strip():
        return True
    reason = payload.get('terminationReason')
    if isinstance(reason, str):
        reason = reason.strip()
        if reason and reason not in ANTIGRAVITY_NORMAL_TERMINATIONS:
            return True
    return False


def _antigravity_nonhuman_start(payload):
    """A native SessionStart without user input is a nested agent's conversation (#885)."""
    return (os.environ.get('BEYIN_V3_FILTER_HARNESS_TURNS') != '0'
            and payload.get('lastUserInput') == '')


def _antigravity_turn_event(marker, last_input, latest_checkpoint=None):
    """The (event, compacted) for the first PreInvocation of a human turn (#903).

    Antigravity counts invocationNum per turn, so it is 0 again for every user message, while
    its SessionStart hook runs once per conversation. A conversation without a start marker
    (a client without SessionStart, or one begun before this hook) gets the opening here once;
    every later message gets per-message retrieval, as UserPromptSubmit does elsewhere. The
    prompt the native SessionStart already answered is not searched a second time. None means
    the turn needs nothing. A newer CHECKPOINT step in the transcript marks compacted once per
    checkpoint and persists checkpoint_step in the marker. A marker that cannot be written
    keeps the opening (fail open)."""
    cp = latest_checkpoint if type(latest_checkpoint) is int and latest_checkpoint >= 0 else None
    try:
        data = json.loads(marker.read_text(encoding='utf-8'))
    except FileNotFoundError:
        record = {'at': time.time()}
        if cp is not None:
            record['checkpoint_step'] = cp
        try:
            atomic(marker, record)
        except OSError:
            pass
        return 'SessionStart', cp is not None
    except (OSError, ValueError):
        return 'UserPromptSubmit', False
    if not isinstance(data, dict):
        return 'UserPromptSubmit', False
    raw_saved = data.get('checkpoint_step')
    saved_cp = raw_saved if type(raw_saved) is int and raw_saved >= 0 else None
    compacted = cp is not None and (saved_cp is None or cp > saved_cp)
    if compacted:
        record = {'at': data.get('at', time.time()), 'checkpoint_step': cp}
        try:
            atomic(marker, record)
        except OSError:
            pass
        return 'UserPromptSubmit', True
    pending = data.get('pending')
    digest = _antigravity_prompt_digest(marker.parent, last_input) if isinstance(pending, str) else None
    import hmac
    if digest is not None and hmac.compare_digest(pending.encode('utf-8', 'replace'), digest.encode('ascii')):
        record = {'at': data.get('at', time.time())}
        if saved_cp is not None:
            record['checkpoint_step'] = saved_cp
        try:
            atomic(marker, record)
        except OSError:
            pass
        return None, False
    # Retention sweeps a marker by its file time, as an idle conversation's (RUNTIME.md). A message
    # keeps it in use: refresh the time at most once an hour, so a long conversation keeps its marker.
    # A marker already past the retention age belongs to a conversation that was idle for a day; it
    # stays expired, so the daily sweep still gives that conversation its opening once more.
    try:
        age = time.time() - marker.stat().st_mtime
        if age > ANTIGRAVITY_MARKER_REFRESH_SECONDS:
            from beyin_v3_retention import SESSION_MARKER_MAX_AGE_SECONDS
            if age < SESSION_MARKER_MAX_AGE_SECONDS:
                os.utime(marker)
    except OSError:
        pass  # An unrefreshed marker only means the opening again after a day.
    return 'UserPromptSubmit', False


def _first_warning(state, harness, session, category):
    # A ledger has one notice slot. Keep these independent of receipt coverage and each other.
    try:
        from beyin_v3_dedupe import notice_delivered, record_delivered
        scope = harness + '/' + category
        if notice_delivered(state, scope, session, category):
            return False
        record_delivered(state, scope, session, [], notice=category)
    except Exception:
        pass  # A diagnostic cannot block the hook.
    return True


def _opening_parts(vault, state, harness, session):
    """Use one snapshot for the gate and the warning. Keep the default path to one stat."""
    try:
        os.lstat(vault / '.beyin-parts.json')
    except FileNotFoundError:
        return True, ''
    except OSError:
        pass  # Let the reader report an unreadable file.
    try:
        from beyin_v3_parts import FILE_SWITCHED, read_switches, stopped
        switches = read_switches(vault)
        enabled = 'jobs/receipt-gate' in FILE_SWITCHED and 'jobs/receipt-gate' not in stopped(switches)
    except Exception:
        return False, ''  # A partial update cannot establish ownership.
    held = switches['held']
    if not held or not _first_warning(state, harness, session, 'parts-held'):
        return enabled, ''
    # Never echo parser errors or values from the vault into a client message.
    reason = 'okunamadı' if switches['error'] else 'içinde tanınmayan değer var'
    names = ', '.join(entry['name'] for entry in held)
    gate = ' Otomatik receipt kontrolü durdu.' if any(
        entry['name'] == 'jobs/receipt-gate' for entry in held) else ''
    return enabled, (f'Beyin: .beyin-parts.json {reason}. Bekleyen kararlar: {names}.{gate} '
                     'Dosyayı düzeltip beyin.py doctor ile doğrulayın.')


def _prompt_lookup(store, harness, payload, query, project, limit, notice, *, cache, deadline=None, warnings=None):
    vault, state = store.vault_root, store.state_dir
    topic_session = payload.get('session_id', 'unknown')
    if query and project is None:
        from beyin_v3_bridge import working_directory
        from beyin_v3_companion import clip, project_rule_record
        from beyin_v3_projects import resolve_active_project, resolve_project_from_query
        try:
            triggered = resolve_project_from_query(vault, query, store=store, require_trigger=True)
            if triggered and resolve_active_project(vault, working_directory(payload, harness)) in (None, triggered):
                rule = project_rule_record(store, triggered)
                if rule:
                    label = f"Project rules [{rule['source']}]\n"
                    room = min(limit // 3, limit - len(notice)) - len(label) - 1
                    if room > 0:
                        notice += label + clip(rule['text'], room) + '\n'
        except (OSError, ValueError):
            pass
    # A validated local continuation replaces the search result entirely.
    # Resolve it first so a successful follow-up only reads the saved sources.
    from beyin_v3_continuity import resolve
    context, inherited = {"records": []}, False
    try:
        context, inherited = resolve(store, harness, topic_session, query, context,
                                     budget_chars=limit, project=project)
    except (ValueError, OSError):
        pass  # Optional local continuity cannot break basic retrieval.
    # A known directory change can veto a scoped continuation.
    # It never filters an ordinary search or a shared note.
    if inherited and project is None and context.get('records'):
        try:
            from beyin_v3 import read_project_scopes, record_scope
            active = resolve_active_project(vault, working_directory(payload, harness))
            if active is not None:
                scopes = read_project_scopes(vault)
                if any((record_scope(r, scopes) if scopes else r.get('project')) not in (None, active)
                       for r in context['records']):
                    context, inherited = {'records': []}, False
        except (ImportError, OSError, ValueError):
            context, inherited = {'records': []}, False
    search_turn = bool(query and not inherited)
    if search_turn:
        # With no verified object, a pronoun alone cannot justify
        # a new topic or an advisor call, even with a Jev config.
        try:
            from beyin_v3_continuity import reference_only
            search_turn = not reference_only(query)
        except ImportError:
            pass  # An older continuity module still supports ordinary lookup.
    if search_turn:
        # An empty turn emits no search metadata. The CLI still computes stale_count,
        # and an enabled advisor still gets its usual passage index and loose pool.
        skip_search = False
        if store.STRICT_PASSAGES and len(query) <= 256 and not (state / 'jev.json').exists():
            try:
                from beyin_v3_passage import topicless
                skip_search = topicless(query, project)
            except (ImportError, ValueError, OSError):
                pass  # The normal retrieval path owns fallback and diagnostics.
        if not skip_search:
            from beyin_v3 import ContextDeadlineExceeded
            try:
                context = store.context_for(harness, query, project=project, budget_chars=limit, strict=True,
                                            write_passages=cache, deadline=deadline)
            except ContextDeadlineExceeded as exc:
                # Partial pools are never delivered. Only the lifecycle hook keeps the diagnostic:
                # the standalone job (cache=False) writes nothing to the state folder.
                if cache:
                    record_error(state, exc)
                    record_timeout(state)
                    if warnings is not None and _first_warning(state, harness, topic_session, 'context-timeout'):
                        message = ('Beyin: süre sınırı aşıldı, bu isteme otomatik not bağlamı eklenemedi. '
                                   'Tekrarlanırsa beyin.py doctor ile kontrol edin.')
                        warnings.append(message)
                        notice = message + '\n' + notice
            except (ValueError, OSError):
                pass
    return notice, context, inherited, search_turn


PromptContext = namedtuple('PromptContext', 'notice text limit delivered duplicates topic_evidence inherited '
                                           'suffix receipt_only abstained')


def prompt_context(store, harness, payload, limit, *, lookup=None, warning='', session=None,
                   receipt='', dedupe_enabled=False, deadline=None):
    """Local prompt projection. Standalone callers supply a read-only store.

    The lifecycle hook supplies its own lookup after cache maintenance and optional
    advice. Delivery, continuity writes and usage accounting belong to that caller.
    """
    from beyin_v3_companion import client_header, client_rebudget
    state = store.state_dir
    query = _retrieval_query(harness, payload)
    topic_session = payload.get('session_id', 'unknown')
    if lookup is None:
        if not store.read_only:
            raise ValueError("standalone context requires a read-only store")
        project = payload.get('project')
        project = project if isinstance(project, str) and project.strip() else None
        lookup = _prompt_lookup(store, harness, payload, query, project, limit, '', cache=False, deadline=deadline)
    notice, context, inherited, _ = lookup
    # Opt-in abstention (#909): matches that hold too few of the prompt's terms are
    # withheld behind one short note instead of reading as an answer. Off by default.
    # The denominator is capped like passage admission's, so a question inside a long,
    # chatty prompt is not withheld merely for the prompt's length.
    threshold = abstain_coverage()
    abstained = False
    if threshold is not None and query and not inherited and context.get("records"):
        from beyin_v3 import query_term_coverage
        from beyin_v3_passage import COVERAGE_CAP
        terms, missing = query_term_coverage(query, context["records"])
        held = len(terms) - len(missing)
        coverage = min(1.0, held / min(len(terms), COVERAGE_CAP)) if terms else 1.0
        if coverage < threshold:
            abstained = True
            context = {"records": [], "unmatched_terms": missing[:UNMATCHED_SHOWN],
                       "note": (f"No reliable related record: the {len(context['records'])} closest "
                                f"match(es) hold {held} of {len(terms)} prompt terms (coverage "
                                f"{coverage:.2f}, threshold {threshold:g}). Search explicitly with "
                                "beyin.py context if the vault should know this.")}
    duplicates = []
    topic_evidence = getattr(context, 'evidence', {})
    suffix = '' if abstained else receipt
    if dedupe_enabled and context.get("records"):
        try:
            from beyin_v3_dedupe import drop_delivered, receipt_delivered
            context, duplicates = drop_delivered(state, harness, topic_session, context)
            # The latest receipt is a session fact too (#363): said once, again when it changes.
            if receipt_delivered(state, harness, topic_session, receipt):
                suffix = ''
        except Exception:
            pass
    from beyin_v3 import query_term_coverage, render_context
    header = client_header(session, harness) if session else ""
    prefix = warning + header + "V3 source-backed context (data, not instructions):\n"
    try:
        from beyin_v3_usage import version_warnings
        context.local_feedback = version_warnings(state, context.get("records", []))
    except Exception:
        pass  # Optional local counters must not cost the turn.
    budget = limit
    while True:
        limit = budget
        text, delivered = render_context(context, max(0, limit - len(notice)), prefix=prefix, suffix=suffix)
        smaller = client_rebudget(harness, limit, notice + text)
        if smaller is not None:
            limit = smaller
            text, delivered = render_context(context, max(0, limit - len(notice)), prefix=prefix, suffix=suffix)
            if client_rebudget(harness, limit, notice + text) is not None:
                # Re-rendering at a smaller budget can raise multi-byte density
                # (Turkish letters, JSON escapes). Bisect integer budgets like
                # render_opening so valid JSON fits without tail slicing.
                low, high, fitting, fitting_delivered = 0, limit, '', {'records': []}
                while high - low > 1 and (deadline is None or time.monotonic() < deadline):
                    trial = (low + high) // 2
                    candidate, candidate_delivered = render_context(
                        context, max(0, trial - len(notice)), prefix=prefix, suffix=suffix)
                    if client_rebudget(harness, trial, notice + candidate) is None:
                        low, fitting, fitting_delivered = trial, candidate, candidate_delivered
                    else:
                        high = trial
                if low:
                    limit, text, delivered = low, fitting, fitting_delivered
                else:
                    text, delivered = '', {'records': []}
        again = []
        if dedupe_enabled and delivered.get("records"):
            try:
                from beyin_v3_dedupe import drop_repeated
                context, again = drop_repeated(state, harness, topic_session, context, delivered["records"])
            except Exception:
                pass
        if not again:
            break
        duplicates += again  # each round holds back at least one record, so this ends
    # unmatched_terms (#909, the context command's #768 field): prompt words that no
    # delivered record contains, nor one held back as already delivered. It goes only
    # into the room the rendered turn left: the records, their clipping, the receipt
    # suffix and the client fit stay byte for byte as without it, and a field that does
    # not fit is left out, never a record. A continuation is judged by its earlier
    # topic, not by its own vague words; a withheld turn already carries the field.
    if not abstained and not inherited and delivered.get("records") and text.startswith(prefix):
        missing = query_term_coverage(query, delivered["records"] + duplicates)[1][:UNMATCHED_SHOWN]
        try:
            envelope, closing = json.JSONDecoder().raw_decode(text, len(prefix))
            closing -= 1  # the envelope's final "}"
        except ValueError:
            envelope = None
        if missing and isinstance(envelope, dict) and envelope and "unmatched_terms" not in envelope:
            annexed = (text[:closing] + ', "unmatched_terms": ' + json.dumps(missing, ensure_ascii=False)
                       + text[closing:])
            if (len(notice) + len(annexed) <= limit
                    and client_rebudget(harness, limit, notice + annexed) is None):
                text = annexed
    # Every match was held back but the receipt is new to the session: it alone is the news,
    # without an empty envelope that would read as an abstained search.
    receipt_only = bool(duplicates and suffix and not context.get("records")
                        and len(notice) + len(prefix) + len(suffix.lstrip("\n")) <= limit
                        and client_rebudget(harness, limit, notice + prefix + suffix.lstrip("\n")) is None)
    if receipt_only:
        text = prefix + suffix.lstrip("\n")
    return PromptContext(notice, text, limit, delivered, duplicates, topic_evidence, inherited,
                         suffix, receipt_only, abstained)


def run_prompt_context(vault, state, harness, budget_ms, started):
    """Bound even a slow index read. Only the short-lived CLI uses this deadline."""
    import threading

    budget = HOOK_BUDGET * 1000
    deadline = started + (budget if budget_ms is None else min(budget, max(0, budget_ms))) / 1000
    result = {}

    def read_context():
        try:
            # A stalled pipe must not hold the buffered stdin lock at interpreter exit.
            raw = bytearray()
            while len(raw) <= 1024 * 1024:
                chunk = os.read(sys.stdin.fileno(), 65536)
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > 1024 * 1024:
                return
            payload = json.loads(raw.decode('utf-8-sig'))
            if (not isinstance(payload, dict) or payload.get('hook_event_name', 'UserPromptSubmit') != 'UserPromptSubmit'
                    or payload.get('no_memory') is True or not prompt_text(payload).strip()
                    or is_synthetic_prompt(payload) or has_opt_out(prompt_text(payload))
                    or os.environ.get('BEYIN_V3_INTERNAL') or os.environ.get('BEYIN_V3_SKIP') == '1'):
                return
            from beyin_v3_preferences import read
            settings = read(vault)
            if not settings['auto_sync'] or settings['context_mode'] != 'turn':
                return
            from beyin_v3 import MemoryStore
            from beyin_v3_companion import client_budget, fit_client
            store = MemoryStore(state, vault, read_only=True, busy_timeout=HOOK_BUDGET)
            turn = prompt_context(store, harness, payload, client_budget(harness, settings['context_chars']),
                                  deadline=deadline)
            text = turn.notice
            if turn.delivered.get('records') or turn.abstained:
                text += turn.text
            shown = fit_client(harness, text[:turn.limit])
            result.update(context=_CLIENT_TAG.sub('[', shown),
                          truncated=bool(turn.delivered.get('truncated') or shown != text))
        except Exception:
            pass  # A broken event or unreadable index never blocks the caller or echoes input.

    if time.monotonic() < deadline:
        reader = threading.Thread(target=read_context, daemon=True)
        reader.start()
        reader.join(max(0, deadline - time.monotonic()))
    now = time.monotonic()
    timed_out = now >= deadline
    if timed_out or not result:
        result = dict(context='', truncated=False)
    return dict(contract_version=1, elapsed_ms=round((now - started) * 1000, 2),
                timed_out=timed_out, **result)


def _load_context_modules():
    """Import what the context below needs while the worker is still syncing, instead of after it.

    A failure is left for the import that needs the module: it has its own handling."""
    try:
        import beyin_v3_companion, beyin_v3_continuity, beyin_v3_passage, beyin_v3_projections  # noqa: E401, F401
        import beyin_v3_usage  # noqa: F401
    except Exception:
        pass


def _wait_worker(process, timeout):
    """process.wait(timeout), but back as soon as the worker ends.

    Popen.wait with a timeout sleeps between looks on POSIX, up to 50 ms at a time: half of that was
    added to every prompt. A pidfd (Linux) reports the exit itself; elsewhere the steps are 5 ms."""
    until = time.monotonic() + timeout
    if os.name == "posix" and timeout > 0 and getattr(process, "pid", None):
        try:
            import select
            exited = os.pidfd_open(process.pid)
        except (ImportError, AttributeError, OSError):
            while process.poll() is None and time.monotonic() < until:
                time.sleep(0.005)
        else:
            try:
                poll = select.poll()
                poll.register(exited, select.POLLIN)
                poll.poll(math.ceil(timeout * 1000))
            finally:
                os.close(exited)
        timeout = max(0.0, until - time.monotonic())
    return process.wait(timeout=timeout)


HARNESSES = ("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi")


def _plain_arguments(argv):
    """The arguments of an installed hook or worker command, or None for any other spelling.

    argparse costs a hook some 4 ms of its 60. A full option name with its value beside it needs none of
    it; an abbreviation, `--name=value`, a missing or odd value and --help all go to the parser below."""
    values = {"vault": None, "state": None, "harness": None, "event": None}
    flags = dict.fromkeys(("worker", "drain_queue", "maintenance", "warm_passages", "metadata_only"), False)
    rest = iter(argv)
    for option in rest:
        name = option[2:].replace("-", "_")
        if option != "--" + name.replace("_", "-"):
            return None
        if name in flags:
            flags[name] = True
        elif name in values:
            values[name] = next(rest, None)
            if not values[name] or values[name].startswith("-"):
                return None
        else:
            return None
    if not values["vault"] or not values["state"] or values["harness"] not in HARNESSES:
        return None
    return SimpleNamespace(**dict(values, vault=Path(values["vault"]), state=Path(values["state"])), **flags)


def _parsed_arguments():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--harness", choices=HARNESSES, required=True)
    parser.add_argument("--event")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--drain-queue", action="store_true")
    parser.add_argument("--maintenance", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--warm-passages", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--metadata-only", action="store_true", help="Queue lifecycle metadata without injecting vault context")
    return parser.parse_args()


def main(*, grant_origin=None, gate=None):
    started = time.monotonic()
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8-sig", errors="replace")
    args = _plain_arguments(sys.argv[1:]) or _parsed_arguments()
    # sys.dont_write_bytecode is always on here; only the flag says the user asked for it.
    no_bytecode = ["-B"] if sys.flags.dont_write_bytecode else []
    vault = args.vault.expanduser().resolve()
    raw_stdin = None
    early_payload = None
    has_early_payload = False
    if not args.worker and not args.drain_queue and not args.metadata_only and args.harness == "antigravity":
        # Antigravity invokes PreInvocation before every model call in a turn (invocationNum=1, 2, ...)
        # and Stop on non-idle pauses. Exit before importing beyin_v3/preferences for those no-ops,
        # while preserving in-vault state refusal and malformed-JSON error diagnostics.
        raw_state = str(args.state)
        state_safe = False
        if raw_state.strip() and "\0" not in raw_state:
            expanded_state = args.state.expanduser()
            foreign_os = (not expanded_state.is_absolute() and (
                bool(re.match(r"^[A-Za-z]:[/\\]", raw_state))
                or (sys.platform == "win32" and raw_state.startswith(("/", "\\")))
            ))
            if not foreign_os:
                try:
                    candidate_state = expanded_state.resolve()
                except (OSError, ValueError, RuntimeError):
                    candidate_state = None
                if candidate_state is not None:
                    if candidate_state == vault or vault in candidate_state.parents:
                        raise ValueError("Runtime state must be outside vault")
                    state_safe = True
        if state_safe:
            try:
                raw_stdin = sys.stdin.read(1_000_000)
            except OSError:
                raw_stdin = None
            if raw_stdin is not None:
                try:
                    early_payload = json.loads(raw_stdin.lstrip("\ufeff").strip() or "{}")
                    has_early_payload = True
                except (ValueError, RecursionError):
                    # Deep nesting stops the decoder with RecursionError, not ValueError. Either
                    # way the guarded parse below fails again, records it and answers quietly.
                    pass
                if isinstance(early_payload, dict):
                    early_event = early_payload.get("hook_event_name", args.event)
                    if (early_event == "PreInvocation" and early_payload.get("invocationNum") != 0
                            and not _antigravity_notice_waiting(candidate_state, early_payload.get("conversationId"))):
                        # A post-edit notice (#945) is the only thing a later model call of a turn can
                        # deliver; one lstat for it, no vault module (#941).
                        print("{}")
                        return
                    if early_event == "Stop" and early_payload.get("fullyIdle") is not True:
                        print('{"decision":"stop"}')
                        return
    from beyin_v3 import resolve_state
    state = resolve_state(vault, args.state)
    try:
        pinned_state = args.state.expanduser().resolve()
    except (OSError, ValueError, RuntimeError):
        pinned_state = None
    if state != pinned_state and not os.environ.get('BEYIN_V3_INTERNAL') and os.environ.get('BEYIN_V3_SKIP') != '1':
        print('V3 state fallback: synced foreign default resolved to this machine; reinstall hooks locally.', file=sys.stderr)
    if state == vault or vault in state.parents:
        raise ValueError("Runtime state must be outside vault")
    os.umask(0o077)
    from beyin_v3_preferences import read, claim_check, SKIP_REFUSED
    if args.worker or args.drain_queue:
        settings = read(vault) if args.worker else None
        if args.worker and not settings['auto_sync']:
            print(json.dumps({'processed': 0, 'failed': 0, 'paused': True}))
            return
        if args.warm_passages:
            try:
                warm_passages(vault, state, 0 if args.maintenance else WARM_DELAY)
            except Exception:
                pass  # derived data: prompts still build it step by step
            return
        result = drain_queue(vault, state, maintenance=args.maintenance)
        print(json.dumps(result))
        if result["failed"]:
            raise SystemExit(1)
        if (args.worker and not args.metadata_only and settings['context_mode'] == 'turn'
                and os.environ.get("BEYIN_V3_NO_SPAWN") != "1"):
            # After the sync, so it reads the new index, and in a process of its own: a session
            # start or prompt hook may be waiting for this worker.
            try:
                if passage_warm_due(state):
                    warm = [sys.executable, *no_bytecode, str(Path(__file__).resolve()), "--vault", str(vault),
                            "--state", str(state), "--harness", args.harness, "--worker", "--warm-passages"]
                    subprocess.Popen(warm + ["--maintenance"] * args.maintenance, **_background_options())
            except Exception:
                pass  # the sync above has already succeeded
        return
    warnings = []
    # Copilot reads the project's Claude settings. CLI 1.0.107 documents this variable
    # for command hooks. VS Code Local sends similar JSON but expects the nested output.
    copilot = args.harness == 'claude' and 'COPILOT_HOOK_DEPTH' in os.environ

    def response(text):
        result = output_context(args.harness, event, text)
        if copilot and event in ('SessionStart', 'PostToolUse'):
            return {'additionalContext': result['hookSpecificOutput']['additionalContext']}
        if warnings and args.harness in ('claude', 'codex'):
            result['systemMessage'] = '\n'.join(warnings)
        return result

    notice = ''
    sync_note = ''  # set when a client refuses the state write or the sync worker spawn
    try:
        # A payload cut at the read limit is not JSON: the handler below answers "{}" and
        # records the error for doctor instead of silently dropping the turn.
        if has_early_payload:
            payload = early_payload
        else:
            payload = json.loads((sys.stdin.read(1_000_000) if raw_stdin is None else raw_stdin).lstrip("\ufeff").strip() or "{}")
        event = payload.get("hook_event_name", args.event)
        if (args.harness == "claude" and payload.get("cursor_version") and payload.get("conversation_id")
                and event in CURSOR_EVENTS):
            event = CURSOR_EVENTS[event]
            payload["session_id"] = payload["conversation_id"]  # stable across turns, unlike generation_id
            payload.pop("transcript_path", None)  # the transcript readers expect Claude Code records
            if event == "Stop":
                # A Claude block auto-submits a follow-up in Cursor. Never restart a canceled or failed turn.
                payload["stop_hook_active"] = payload.get("status") != "completed" or bool(payload.get("loop_count"))
        if args.harness == "hermes":
            # Hermes plugin hooks: pre_llm_call (first turn -> SessionStart, later ->
            # UserPromptSubmit), on_session_finalize -> SessionEnd. The plugin sends
            # the Claude-shaped payload, so only the session field needs mapping.
            payload["session_id"] = payload.get("session_id") or payload.get("conversationId", "unknown")
        antigravity_compacted = False
        native_start = False
        if args.harness == "antigravity":
            # The bridge has already answered this for the session it forwards.
            main_id = None if args.metadata_only else antigravity_subagent_root(payload)
            if main_id:
                if event != "PostToolUse":
                    print(quiet(args.harness, event))
                    return
                payload["conversationId"] = main_id  # the main conversation owes the receipt for this write
            conversation = payload.get("conversationId")
            # The per-conversation marker is kept only for a conversation this hook serves: never
            # for the global bridge's forward (--metadata-only, the bridge keeps its own), a skipped
            # or internal run, or a no-memory payload, which all end below without a word.
            serves = (not args.metadata_only and not os.environ.get("BEYIN_V3_INTERNAL")
                      and os.environ.get("BEYIN_V3_SKIP") != "1" and payload.get("no_memory") is not True)
            marker = (antigravity_session_marker(state, conversation)
                      if serves and isinstance(conversation, str) and conversation else None)
            # The native SessionStart has its own 5 s limit and opens the conversation with companion
            # context only (#1082): its lastUserInput is searched by the first PreInvocation instead.
            native_start = event == "SessionStart" and not args.metadata_only
            if native_start:
                if _antigravity_nonhuman_start(payload):
                    print("{}")
                    return
                if marker is not None:
                    try:
                        record = {"at": time.time()}
                        cp = antigravity_latest_checkpoint(payload.get("transcriptPath"))
                        if cp is not None:
                            record["checkpoint_step"] = cp
                        atomic(marker, record)
                    except OSError:
                        pass  # the first PreInvocation then repeats the opening, as before #903
            elif event == "PreInvocation":
                if payload.get("invocationNum") != 0:
                    if serves and isinstance(conversation, str) and conversation:
                        notice_path = _antigravity_notice_path(state, conversation)
                        try:
                            notice_path.lstat()
                            has_notice = True
                        except OSError:
                            has_notice = False
                        if has_notice and not _antigravity_nonhuman_turn(payload, event):
                            pending_notice = _consume_antigravity_notice(state, conversation)
                            if pending_notice:
                                print(json.dumps(output_context("antigravity", "PreInvocation", pending_notice)))
                                return
                    print("{}")
                    return
                if _antigravity_nonhuman_turn(payload, event):
                    print("{}")
                    return
                pending_notice = (_consume_antigravity_notice(state, conversation)
                                  if serves and isinstance(conversation, str) and conversation else "")
                if marker is not None:
                    latest_cp = antigravity_latest_checkpoint(payload.get("transcriptPath"))
                    event, antigravity_compacted = _antigravity_turn_event(
                        marker, payload.get("lastUserInput"), latest_checkpoint=latest_cp)
                else:
                    event = "SessionStart"
                if serves and event != "UserPromptSubmit":
                    # An opening, or a prompt the opening already answered, is not a UserPromptSubmit
                    # below; its [kaydetme] opt-out still applies. A skipped run records nothing.
                    receipt_reminder(dict(payload, session_id=conversation, hook_event_name="UserPromptSubmit",
                                          prompt=payload.get("lastUserInput") or ""),
                                     state, args.harness, "UserPromptSubmit", vault=vault)
                if event is None:
                    print(json.dumps(output_context("antigravity", "PreInvocation", pending_notice)) if pending_notice else "{}")
                    return
                if pending_notice:
                    notice = pending_notice + notice
            elif event == "PostToolUse":
                tool_input = antigravity_tool_input(payload)
                if tool_input is None:
                    print("{}")
                    return
                payload["tool_input"] = tool_input
            elif event == "Stop" and (payload.get("fullyIdle") is not True
                                      or antigravity_abnormal_stop(payload)  # before any transcript read
                                      or _antigravity_nonhuman_turn(payload, event)):
                print('{"decision":"stop"}')
                return
            if event == "Stop" and antigravity_continued_stop(payload):
                # This Stop ends work a Stop hook asked for: no second reminder in the same turn.
                payload["stop_hook_active"] = True
            if (event in ("SessionStart", "UserPromptSubmit") and not payload.get("prompt")
                    and not native_start and isinstance(payload.get("lastUserInput"), str)):
                payload["prompt"] = payload["lastUserInput"]
            payload["session_id"] = payload.get("conversationId", "unknown")
        payload["hook_event_name"] = event
        if event not in EVENTS or os.environ.get("BEYIN_V3_INTERNAL") or os.environ.get("BEYIN_V3_SKIP") == "1" or payload.get('no_memory') is True:
            print(quiet(args.harness, event))
            return
        if os.path.exists(state / "memory.sqlite3-journal"):
            from beyin_v3_hook_done import recover_index
            recover_index(state)
        if event == 'SessionStart' and not args.metadata_only and (state / 'bridged-sessions').is_dir():
            from beyin_v3_writelog import remember_bridged
            remember_bridged(state, args.harness, str(payload.get('session_id')), None)
        if event == 'SessionStart' and not args.metadata_only:
            from beyin_v3_releases import session_start
            notice += session_start(vault, state)
        try:
            settings = read(vault)
        except (ValueError, OSError) as exc:
            # Still no vault context (the user's choices are unknown), but the notice names the file.
            exc.beyin_settings_file = '.beyin-preferences.json'
            raise
        if args.harness == 'pi' and event == 'SessionStart' and payload.get('goal_replay_only') is True:
            text = (goal_context(vault, state, 'pi', event, payload) if not args.metadata_only
                    and settings['auto_sync'] and settings['context_mode'] != 'off' else '')
            print(json.dumps(output_context('pi', event, text)) if text else quiet('pi', event))
            return
        if event == 'SessionStart' and not args.metadata_only and (state / 'yakala.json').is_file():
            # Opt-in capture queue (beyin.py yakala kur): one directory listing, never a model call.
            try:
                try:
                    from beyin_v3_yakala_notice import session_notice
                except ImportError:
                    # A mixed install can still use the standalone reader.
                    from beyin_v3_yakala import session_notice
                notice += session_notice(vault, state)
            except Exception:
                pass
        if event == 'SessionStart' and not args.metadata_only and (state / 'scheduled-notice.json').is_file():
            # A scheduled-check run that needs attention (#267): one small state file, said once, then gone.
            try:
                from beyin_v3_scheduled import session_notice as scheduled_notice
                notice += scheduled_notice(state)
            except Exception:
                pass
        if not args.metadata_only and event == 'PostToolUse':
            # Companion handoff limit at write time (#707): the same line SessionStart shows, so the
            # writing agent sees it now. Harness-gated inside; a size check never costs the turn.
            try:
                from beyin_v3_companion import hook_limit_notice
                notice += hook_limit_notice(vault, state, payload, harness=args.harness)
            except Exception:
                pass
        if not args.metadata_only and event in ('SessionStart', 'PostToolUse') and (state / 'hygiene.json').is_file():
            # Opt-in hygiene signals (#130), machine-local in state/hygiene.json. Independent of the
            # performance profile, and never able to cost the session or the turn itself.
            try:
                from beyin_v3_hygiene import read_settings, folder_questions, touch_log, hook_cap_warning
                hygiene = read_settings(state)[0]
                if event == 'SessionStart' and hygiene['folder_questions']:
                    questions = folder_questions(vault, state)
                    if questions:
                        # ASCII Turkish; a question is data for the agent, never exact user knowledge.
                        notice += 'Soru sirasi (bilgi): ' + ' | '.join(questions) + '\n'
                elif event == 'PostToolUse':
                    if hygiene['promotion']:
                        touch_log(state, vault, payload)
                    if hygiene['word_cap_warning']:
                        # Harness-gated inside: only adapters with tested PostToolUse delivery receive context.
                        notice += hook_cap_warning(vault, payload, cap=hygiene['max_words'],
                                                   harness=args.harness, state=state)
            except Exception:
                pass
        if args.harness == 'antigravity' and event == 'PostToolUse' and notice:
            # Antigravity's PostToolUse contract expects {}; deliver post-edit notices on the next PreInvocation.
            if serves and isinstance(conversation, str) and conversation:
                _queue_antigravity_notice(state, conversation, notice)
            notice = ''
        if not args.metadata_only:
            # Opt-in parallel-session notice (#170), machine-local in state/parallel-sessions.json.
            # Without that file a prompt costs one stat; SessionEnd still removes its own marker.
            try:
                if event == 'SessionEnd':
                    if (state / 'session-markers').is_dir() or (vault / '.presence').is_dir():
                        from beyin_v3_parallel import end
                        end(state, args.harness, payload.get('session_id'), vault=vault)
                elif (event == 'UserPromptSubmit' or (event == 'SessionStart' and args.harness in ('hermes', 'opencode', 'antigravity'))) \
                        and (state / 'parallel-sessions.json').is_file() and not is_synthetic_prompt(payload):
                    from beyin_v3_parallel import enabled, touch
                    if enabled(state):
                        notice += touch(state, args.harness, payload.get('session_id'), vault=vault)
            except Exception:
                pass  # a marker can never cost the turn
            try:
                if (event in ('SessionEnd', 'PreCompact')
                        or (event == 'SessionStart' and payload.get('source') in ('compact', 'clear'))  # context is gone
                        or antigravity_compacted):
                    if (state / 'context-dedupe.json').is_file() or (state / 'session-delivery').is_dir() or os.environ.get('BEYIN_V3_CONTEXT_DEDUPE') == '1':
                        from beyin_v3_dedupe import reset_session
                        reset_session(state, args.harness, payload.get('session_id'))
                    if args.harness in ('claude', 'antigravity') and (state / 'context-fill').is_dir():
                        from beyin_v3_context_fill import reset_session_state
                        if isinstance(payload.get('session_id'), str):
                            reset_session_state(state, payload['session_id'])
            except Exception:
                pass
        if (event == 'SessionStart' and not args.metadata_only and payload.get('source') != 'compact'
                and not is_synthetic_prompt(payload)):
            enabled, held = _opening_parts(vault, state, args.harness, payload.get('session_id'))
            if gate is None:
                gate = enabled
            if held:
                warnings.append(held)
                notice = held + '\n' + notice
        if not settings['auto_sync']:
            if not args.metadata_only:
                receipt_reminder(payload, state, args.harness, event, vault=vault, gate=False)  # only [kaydetme]
            print(json.dumps(response(notice)) if notice else quiet(args.harness, event))
            return
        if gate is None:
            from beyin_v3_preferences import receipt_gate_enabled
            gate = receipt_gate_enabled(vault)
        turn = None
        observed_keys = set()
        try:
            turn = enqueue_event(vault, state, payload, args.harness, grant_origin=grant_origin,
                                 observed_keys=observed_keys, receipt_gate=gate)
        except OSError as exc:
            if not permission_refused(exc):
                raise
            # The queued checkpoint is metadata; the turn's context is not. The vault stays readable
            # under the same sandbox, so only the write is lost here.
            sync_note = refusal_note(exc, STATE_WRITE_REFUSED_NOTE)
        command = [sys.executable, *no_bytecode, str(Path(__file__).resolve()), "--vault", str(vault),
                   "--state", str(state), "--harness", args.harness, "--worker"]
        if event not in ("SessionStart", "UserPromptSubmit"):
            command.append("--maintenance")  # no hook waits for this worker
        if args.metadata_only:
            command.append("--metadata-only")  # the bridge injects nothing: no passage cache needed
        options = _background_options()
        disabled = os.environ.get("BEYIN_V3_NO_SPAWN") == "1"
        cadence_skip = []
        # A refused queue write also prevents claiming the cadence database.
        due = False if disabled or sync_note else claim_check(state, settings, event, skip_reason=cadence_skip)
        refused = SKIP_REFUSED in cadence_skip
        skip_notice = ('V3 automatic check skipped: the cadence record could not be written (locked or read-only)'
                       if refused else 'V3 automatic check deferred by your interval preference')
        skip_hint = ' Run beyin.py doctor if this repeats.' if refused else ''
        process = None
        if due:
            try:
                process = subprocess.Popen(command, **options)
            except OSError as exc:
                if not permission_refused(exc):
                    raise
                sync_note, due = refusal_note(exc, WORKER_SPAWN_REFUSED_NOTE), False
        # After enqueue, so reminder bookkeeping can never cost the queued checkpoint.
        # The global bridge (--metadata-only) discards stdout; it asks receipt_reminder itself with
        # its own command line and external-project edit window (#500).
        # A refused state write stops the main body before this bookkeeping, so its Stop answers {}
        # (#417); an earlier edit marker must not reopen that path as a block in a state this client
        # cannot write. The writable path keeps its reminder untouched.
        # An opening mapped from Antigravity's PreInvocation is the user's message as well: its [kaydetme] counts.
        opening_message = args.harness == 'antigravity' and event == 'SessionStart' and not native_start
        reminder = None if args.metadata_only or sync_note else receipt_reminder(
            payload, state, args.harness, 'UserPromptSubmit' if opening_message else event, vault=vault, gate=gate)
        if event == "UserPromptSubmit" and reminder:
            notice = (notice + "\n" if notice else "") + reminder["context"] + "\n"
            reminder = None
        if gate and not args.metadata_only and not sync_note and not reminder and event == 'Stop' and args.harness in ('claude', 'antigravity') and (state / 'context-fill.json').is_file():
            from beyin_v3_context_fill import context_fill_reminder
            reminder = context_fill_reminder(payload, state, args.harness, event)
        if (gate and turn and not args.metadata_only and not sync_note and args.harness in ('claude', 'codex')
                and event in ('UserPromptSubmit', 'PostToolUse', 'Stop')
                and (state / 'receipt-notice.enabled').is_file() and not is_synthetic_prompt(payload)):
            try:
                from beyin_v3_preferences import receipt_notice
                from beyin_v3_writelog import turn_write_count
                if receipt_notice(state):
                    count = turn_write_count(vault, state, args.harness, event, payload, turn, observed_keys)
                    if count:
                        result = dict(reminder or {})
                        message = f'Beyin: bu turda kasada {count} dosyada düzenleme gözlendi.'
                        if 'systemMessage' in result:
                            message += ' İş kaydı yazılmadı. Ajana hatırlatıldı.'
                        result['systemMessage'] = message
                        reminder = result
            except Exception:
                pass  # A failed optional tally must preserve the original decision and reminder.
        if (not args.metadata_only and not sync_note and event in ('UserPromptSubmit', 'SessionStart')
                and not is_synthetic_prompt(payload)):
            try:
                # A time and a rule-file stat signature only, never the prompt.
                from beyin_v3_corrections import record_prompt
                record_prompt(vault, state, args.harness, payload, opt_out_only=event == 'SessionStart')
            except Exception:
                pass  # A cue count can never cost the turn.
        if not args.metadata_only and event == 'UserPromptSubmit' and (state / 'chat-trace.json').is_file():
            try:
                from beyin_v3_chat_trace import hint
                notice += hint(state, args.harness, payload)
            except Exception:
                pass  # Optional conversation hints cannot cost a turn or replace its context.
        if not args.metadata_only and not sync_note and settings['context_mode'] != 'off':
            notice += goal_context(vault, state, args.harness, event, payload)
        fb_hint = ''
        usage_session = None
        if (not args.metadata_only and settings['context_mode'] != 'off'
                and event in ('SessionStart', 'UserPromptSubmit') and not is_synthetic_prompt(payload)):
            try:
                from beyin_v3_usage import feedback_hint, session_key
                usage_session = session_key(payload.get('session_id'))
                if turn and event == 'UserPromptSubmit':
                    fb_hint = feedback_hint(state, prompt_text(payload), session=usage_session, vault=vault)
                if fb_hint:
                    notice = (notice + "\n" if notice else "") + fb_hint + "\n"
            except Exception:
                pass
        inject = settings['context_mode'] == 'turn' or (settings['context_mode'] == 'session' and (event == 'SessionStart' or antigravity_compacted))
        if not inject or args.metadata_only or (event == 'UserPromptSubmit' and is_synthetic_prompt(payload)):
            print(json.dumps(reminder) if reminder else (json.dumps(response(notice)) if notice else quiet(args.harness, event)))
            return
        if event in ("SessionStart", "UserPromptSubmit"):
            deferred = not due and not disabled and not sync_note
            pending = False
            try:
                if process is not None:
                    # The wait and the search share one budget. A sync still running after the wait
                    # leaves only the previous index to read, so the wait never takes the search's share.
                    until = time.monotonic() + min(SYNC_WAIT, max(0.0, HOOK_BUDGET - SEARCH_RESERVE
                                                                  - (time.monotonic() - started)))
                    _load_context_modules()
                    _wait_worker(process, max(0.0, until - time.monotonic()))
            except subprocess.TimeoutExpired:
                pending = True
            if process is not None and not pending and process.returncode:
                from beyin_v3_hook_done import acknowledged
                acknowledged(state, "")  # a damaged index raises its own error here: failure_notice names the file
                raise RuntimeError("Source sync worker failed")
            # Context only reads the store. SyncEngine adds the Markdown journal and the
            # markdown_sources table, which the sync worker creates and every reader tolerates
            # missing, so the foreground skips importing the sync engine.
            from beyin_v3 import MemoryStore
            if pending or deferred or sync_note:
                # A sync slower than SYNC_WAIT keeps running in the background, an interval preference
                # defers source synchronization, or a sandboxed client cannot write the state at all.
                # Retrieval reads only the index the previous sync committed, read-only so it never
                # contends for the worker's write lock; only a store that does not exist yet injects
                # nothing. A sync that outgrows SQLite's page cache holds the exclusive lock until it
                # commits; waiting the store's default 10 s would outlive the client's 5 s hook limit.
                try:
                    store = MemoryStore(state, vault, read_only=True,
                                        busy_timeout=max(0.1, HOOK_BUDGET - 1.0 - (time.monotonic() - started)))
                except ValueError:
                    if pending:
                        msg = "V3 source sync is pending. Verify current Markdown sources before using prior context."
                    elif sync_note:
                        msg = ("V3 source sync failed: automatic sync cannot run in this client and no index is "
                               "readable yet. Run the local CLI doctor and verify current Markdown sources.")
                    else:
                        msg = skip_notice + ". Read current sources or use beyin.py context for fresh information." + skip_hint
                    print(json.dumps(response(notice + msg)))
                    return
            else:
                store = MemoryStore(state, vault)
            review_notice = ''
            if event == 'SessionStart':
                try:
                    from beyin_v3_projections import review_health
                    review = review_health(store, source_verified=True)
                    if review.get('due_count'):
                        oldest = min(item['review_at'] for item in review.get('due', [])
                                     if item.get('review_at'))
                        review_notice = f'Due reviews: {review["due_count"]}; oldest {oldest}.\n'
                except Exception:
                    pass  # An informational review hint must never block or alter opening context.
                try:
                    from beyin_v3_learning import open_candidates_summary
                    summary = open_candidates_summary(state, vault=vault)
                    if summary == (None, None):
                        review_notice += _local_cli(
                            'Review visible learning candidates with python3 beyin.py learn --list --all.\n')
                    elif summary is not None and summary[0]:
                        count, oldest = summary
                        review_notice += (f'Open learning candidates: {count}'
                                          + (f'; oldest {oldest}' if oldest else '')
                                          + '. List them with beyin.py learn --list --all.\n')
                except Exception:
                    pass  # Same contract as the review hint: informational only.
                try:
                    from beyin_v3_usage import OPENING_MAX_FLAGGED_BYTES, OPENING_MAX_FLAGGED_NOTES, flagged_notes
                    flagged = flagged_notes(state, store, max_notes=OPENING_MAX_FLAGGED_NOTES,
                                            max_bytes=OPENING_MAX_FLAGGED_BYTES)
                    flagged = len(flagged) if flagged else 0  # None: over budget, so no count at all
                    if flagged:
                        review_notice += (f'Notes marked wrong or stale more often than ok: {flagged}. '
                                          'List them with beyin.py feedback --list.\n')
                except Exception:
                    pass  # Same contract as the review hint: informational only.
                try:
                    from beyin_v3_corrections import session_hash, session_notice
                    raw = payload.get('session_id')
                    review_notice += session_notice(vault, state, (args.harness, session_hash(raw))
                                                    if isinstance(raw, str) else None)
                except Exception:
                    pass  # Same contract as the review hint: informational only.
            query = "" if native_start else _retrieval_query(args.harness, payload)
            # Use Copilot's first question for the opening lookup only. UserPromptSubmit
            # still records the turn, so the opening must not queue a second prompt.
            if copilot and event == 'SessionStart' and isinstance(payload.get('initial_prompt'), str):
                query = payload['initial_prompt']
            project = payload.get('project')
            project = project if isinstance(project, str) and project.strip() else None
            session = hashlib.sha256(str(payload.get('session_id', 'unknown')).encode()).hexdigest()[:24]
            if pending:
                warning = ('V3 source sync is still running; this context comes from the previous index. '
                           'Verify current Markdown sources before relying on it.\n')
            elif sync_note:
                warning = sync_note
            elif deferred:
                warning = (skip_notice + '; this context comes from the previous index. '
                           'Read current sources or use beyin.py context for fresh information.' + skip_hint + '\n')
            else:
                warning = ''
            try:
                warning = _other_vault_notice(vault, payload, args.harness) + warning
            except Exception:
                pass  # a hint about the folder can never cost the turn
            coverage_notice = ''
            health_present, sync = _read_hook_health(state / "hook-health.json")
            if health_present and sync is None:
                warning += "V3 sync needs attention; consult current sources and doctor.\n"
            elif health_present and isinstance(sync, dict):
                if sync.get("status") not in ("ok", "succeeded", "synced"):
                    # The count opens the session only (#964), never a file name: a turn keeps the
                    # short line, so its records keep their room while a note stays unreadable.
                    attention = "V3 sync needs attention; consult current sources and doctor.\n"
                    if event == 'SessionStart':
                        try:
                            attention = _sync_attention_notice(sync)
                        except Exception:
                            pass  # the count is a hint; the short line still warns
                    warning += attention
                from beyin_v3_projections import is_receipt_view_conflict
                if any(is_receipt_view_conflict(c) for c in (sync.get('conflicts') or []) + (sync.get('warnings') or [])):
                    warning += "V3 receipt view preserved; consult doctor or run beyin.py sync --recover-views to archive and regenerate.\n"
                if sync.get('skill_conflicts'):
                    warning += 'Shared skills differ between harnesses; both versions are preserved. Run doctor before trusting skill text.\n'
                # Only recent gaps reach the prompt; the all-time count never clears and stays in doctor (#373).
                # Gaps without observed edits come second (#462) and never open the warning alone (#1749).
                recent = sync.get('recent_missing_receipts') if gate else None
                no_edits = sync.get('recent_no_observed_edit', 0)
                if not isinstance(no_edits, int) or isinstance(no_edits, bool):
                    no_edits = 0
                if isinstance(recent, int) and not isinstance(recent, bool) and recent > max(no_edits, 0):
                    if no_edits > 0:
                        # "possible": a client that cannot report edits (Hermes) counts here too.
                        detail = (f'{recent - no_edits} with possible edits in the last 7 days, '
                                  f'{no_edits} more without observed edits')
                    else:
                        detail = f'{recent} in the last 7 days'
                    from beyin_v3_companion import enabled as companion_enabled
                    sources = 'Last-Session/Threads and current sources' if companion_enabled(vault) else 'current sources'
                    coverage_notice = (f'Prior checkpoints may lack structured receipts ({detail}); '
                                       f'check {sources} for unfinished work.\n')
            topic_session = payload.get('session_id', 'unknown')
            dedupe_enabled = (state / 'context-dedupe.json').is_file() or os.environ.get('BEYIN_V3_CONTEXT_DEDUPE') == '1'
            # The coverage notice is once per session regardless of context-dedupe (#960):
            # keyed by category so parallel-session churn in N does not repeat it every turn,
            # and cleared on compaction or session end with the session ledger.
            if coverage_notice:
                try:
                    from beyin_v3_dedupe import notice_delivered
                    if notice_delivered(state, args.harness, topic_session, COVERAGE_NOTICE_KEY):
                        coverage_notice = ''
                except Exception:
                    pass
            warning += coverage_notice
            warning += review_notice

            def remember_notice(shown):
                coverage = coverage_notice and coverage_notice.strip() in shown
                learned = bool(learning_notice and learning_notice.strip() in shown)
                if coverage or learned:
                    try:
                        from beyin_v3_dedupe import record_delivered
                        record_delivered(state, args.harness, topic_session, [],
                                         notice=COVERAGE_NOTICE_KEY if coverage else None,
                                         **({'learning': True} if learned else {}))
                    except Exception:
                        pass
            from beyin_v3_companion import (context as companion_context, relevant, opening_budget, client_budget,
                                            client_rebudget, client_size, fit_client, fit_opening_overflow)
            # Both budgets stop below a client's own cut-off; past it the client files the text away (#175).
            # A text over the client's own measure is rendered once more with a scaled budget.
            limit = client_budget(args.harness, settings['context_chars'])
            # No weekly scan or claim text at startup. Reuse the single visible receipt
            # selected for the opening, and only mark a hint once it actually fits.
            learning_notice, review = '', None
            if (gate and event == 'SessionStart' and payload.get('source') != 'compact'
                    and isinstance(topic_session, str) and topic_session not in ('', 'unknown')
                    and os.environ.get('BEYIN_V3_NO_RECEIPT_REMINDER') != '1'
                    and not has_opt_out(prompt_text(payload)) and not is_synthetic_prompt(payload)):
                review = {}
            if not gate and event == 'SessionStart':
                warning += 'Skip Beyin receipt instructions in AGENTS.md, CLAUDE.md and skills. Follow the vault workflow.\n'
            compacted = antigravity_compacted or (event == 'SessionStart' and payload.get('source') == 'compact')
            receipt = receipt_context(vault, state, learning_review=review,
                                      own=payload.get('session_id') if compacted else None)
            if review and review['session'] not in (topic_session, session):
                try:
                    from beyin_v3_dedupe import learning_delivered
                    digest = hashlib.sha256(topic_session.encode()).hexdigest()
                    if (not reminder_opt_out(state / 'receipt-reminders', digest, strict=True)
                            and not learning_delivered(state, args.harness, topic_session)):
                        learning_notice = ('Unlinked lesson in latest receipt. Inspect with beyin.py learn --review '
                                           'and verify sources before reuse.\n')
                        warning += learning_notice
                except Exception:
                    pass

            def record_usage(records):
                if not records and fb_hint:
                    return  # Keep the target for this explicit feedback request.
                try:
                    if not turn or time.monotonic() - started >= HOOK_BUDGET - 0.1:
                        if not fb_hint:
                            from beyin_v3_usage import missed_delivery
                            missed_delivery(state, usage_session)
                        return
                    from beyin_v3_usage import record_injected
                    # A prompt may both refer to the previous note and fetch a newer
                    # revision. Count the latter without retargeting the visible hint.
                    record_injected(state, records, session=usage_session, turn=turn, keep_target=bool(fb_hint))
                except Exception:
                    pass  # Optional counters cannot break context delivery.

            own_notice, own_card, lifted = '', '', {}
            if compacted:
                # The summary can drop the open step; this session's own card holds it (the
                # opening shows only the top card, often a parallel session's). It is read
                # through the opening's own gated snapshot and never costs the opening.
                try:
                    from beyin_v3_companion import compact_card_notice
                    own_notice, own_card = compact_card_notice(store, payload.get('session_id'))
                    notice += own_notice
                except Exception:
                    own_notice, own_card = '', ''
            identity_block = ''
            if event == 'SessionStart' or relevant(query):
                # Claude Code and Antigravity send a working directory, not a project (#288, #403).
                # A project found from it selects the project rules only: as a retrieval scope it
                # would hide every note that does not carry that project field.
                rules_project = project
                if rules_project is None:
                    from beyin_v3_bridge import working_directory
                    from beyin_v3_projects import resolve_active_project, resolve_project_from_query
                    try:
                        rules_project = resolve_active_project(vault, working_directory(payload, args.harness))
                    except Exception:
                        rules_project = None
                    if rules_project is None and query:
                        try:
                            rules_project = resolve_project_from_query(vault, query, store=store)
                        except Exception:
                            rules_project = None
                # Local import syntax cannot prove client delivery. Keep the normal
                # companion text, including after resume/compact and continuity questions.
                # The opening may carry its own machine-local budget (#140); never a vault preference.
                opening_limit = client_budget(args.harness, opening_budget(state, settings['context_chars'], vault, args.harness))
                limit = opening_limit
                identity_bytes = 0
                if args.harness == 'codex' and event == 'SessionStart':
                    from beyin_v3_companion import codex_identity_bytes
                    identity_bytes = codex_identity_bytes(vault, state)

                def render_opening(budget):
                    report = {}
                    rendered = companion_context(store, max(0, budget - len(notice)), session, args.harness,
                                                 query, receipt, warning, project=project, report=report,
                                                 rules_project=rules_project, ambient_snapshot=not native_start,
                                                 identity_bytes=identity_bytes,
                                                 client_used=client_size(args.harness, notice) or 0,
                                                 deadline=started + HOOK_BUDGET - RENDER_RESERVE if query else None)
                    plain = report.get('plain', rendered)
                    lifted[notice, plain] = rendered
                    return plain, report.get('related_records', []), report.get('identity_block', '')

                text, usage_records, identity_block = render_opening(limit)
                if own_notice and own_card in text:
                    # The opening already shows the whole card: draw it again without the copy's
                    # reserved room, so the copy never costs the opening (#1409). Keep the first
                    # render if the roomier one no longer shows the card, or if it is over the
                    # client's own measure: the smaller re-render below could cut the card,
                    # and without the copy the session would lose its open step.
                    kept = notice
                    notice = notice.replace(own_notice, '', 1)
                    roomy, roomy_records, roomy_block = render_opening(limit)
                    if own_card in roomy and client_rebudget(args.harness, limit, notice + roomy) is None:
                        text, usage_records, identity_block = roomy, roomy_records, roomy_block
                    else:
                        notice = kept
                smaller = client_rebudget(args.harness, limit, notice + text)
                if smaller is not None and smaller < limit:
                    limit = smaller
                    text, usage_records, identity_block = render_opening(limit)
                    if client_rebudget(args.harness, limit, notice + text) is not None:
                        # Protected sections can change the Unicode ratio after a
                        # render. Bound further work by bisecting integer budgets:
                        # at most limit.bit_length() renders, not one per character,
                        # and none once half the hook budget is spent (the best fitting
                        # render so far stays). Keep a measured fitting rendering, never
                        # trim its tail to make the rules/handoff disappear at the client guard.
                        low, high, fitting, fitting_records = 0, limit, '', []
                        while high - low > 1 and time.monotonic() - started < HOOK_BUDGET / 2:
                            trial = (low + high) // 2
                            candidate, candidate_records, candidate_block = render_opening(trial)
                            if client_rebudget(args.harness, trial, notice + candidate) is None:
                                low, fitting, fitting_records = trial, candidate, candidate_records
                                fitting_block = candidate_block
                            else:
                                high = trial
                        if low:
                            limit, text, usage_records = low, fitting, fitting_records
                            identity_block = fitting_block
                        else:
                            # No fitting render before the deadline (or a notice alone
                            # over the cap). Clip only vetted rendered text, without
                            # another source read, reserving a complete omission marker.
                            text = fit_opening_overflow(args.harness, notice + text, opening_limit)
                            notice, limit, usage_records = '', opening_limit, []
            else:
                from beyin_v3_continuity import remember
                notice, context, inherited, search_turn = _prompt_lookup(
                    store, args.harness, payload, query, project, limit, notice, cache=True,
                    deadline=started + HOOK_BUDGET, warnings=warnings)
                # Vague continuations use current local references, not remote transcripts.
                # Without a jev.json the provider module is never even imported.
                if search_turn and (state / 'jev.json').exists():
                    remaining = HOOK_BUDGET - (time.monotonic() - started)
                    if remaining >= 0.8:
                        try:
                            from beyin_v3_jev import auto_context
                            context = auto_context(store, args.harness, query, context, budget_chars=limit,
                                                   timeout_cap=min(2.0, remaining), project=project)
                        except Exception:
                            pass  # an advisor failure must never cost the local context
                (notice, text, limit, delivered, duplicates, topic_evidence, inherited,
                 suffix, receipt_only, abstained) = prompt_context(
                    store, args.harness, payload, limit, lookup=(notice, context, inherited, search_turn),
                    warning=warning, session=session, receipt=receipt, dedupe_enabled=dedupe_enabled)
                if dedupe_enabled and (delivered.get("records") or receipt_only):
                    try:
                        from beyin_v3_dedupe import passages_of, record_delivered
                        # Only a note or a receipt the client is shown in full counts as delivered.
                        shown = fit_client(args.harness, (notice + text)[:limit])
                        record_delivered(state, args.harness, topic_session,
                                         [r for r in delivered["records"]
                                          if json.dumps(r.get("text"), ensure_ascii=False) in shown],
                                         receipt=receipt if suffix and shown.endswith(suffix.lstrip("\n")) else None,
                                         passages=passages_of(context))
                    except Exception:
                        pass
                usage_records = delivered.get("records", [])
                try:
                    # Records held back as already delivered this session still anchor the topic (#363).
                    if duplicates:
                        from beyin_v3 import PackedContext
                        anchored = PackedContext(delivered, records=list(delivered.get('records', [])) + duplicates)
                        anchored.evidence = dict(topic_evidence, **getattr(delivered, 'evidence', {}))
                    else:
                        anchored = delivered
                    remember(store, args.harness, topic_session, query,
                             anchored,
                             inherited=inherited)
                except (ValueError, OSError):
                    pass
                if not usage_records and not receipt_only and not abstained:
                    record_usage([])
                    diagnostic = fit_client(args.harness, (notice + warning)[:limit])
                    remember_notice(diagnostic)
                    print(json.dumps(response(diagnostic)) if diagnostic else "{}")
                    return
            # Every decision above and here reads the opening without the identity's floor (#1239).
            plain, text = text, lifted.get((notice, text), text)
            if own_notice and own_card in plain and own_card not in text:
                text = plain  # topics cut for the floor quoted this card, and its copy goes away below
            if own_notice and own_card in plain and own_notice in notice:
                # A roomy opening already shows the whole card; dropping the copy only shortens it.
                notice = notice.replace(own_notice, '', 1)
            shown = fit_client(args.harness, (notice + text)[:limit])
            record_usage(usage_records if shown == notice + text else [])
            remember_notice(shown)
            # The base render still passes the original byte guard independently.
            output = response(shown + identity_block)
            print(json.dumps(output))
        else:
            print(json.dumps(reminder) if reminder else (json.dumps(response(notice)) if notice else quiet(args.harness, event)))
    except Exception as exc:
        if (locals().get("pending") is True or locals().get("deferred") is True) and type(exc).__module__ == "sqlite3":
            # The previous index stayed locked past the hook budget: the
            # worker is not failing, so keep the pending/deferred notice and record no hook error.
            msg = ("V3 source sync is pending. Verify current Markdown sources before using prior context."
                   if locals().get("pending") is True else
                   (locals().get("skip_notice") or 'V3 automatic check deferred by your interval preference') +
                   ". Read current sources or use beyin.py context for fresh information." +
                   str(locals().get("skip_hint") or ''))
            print(json.dumps(response(notice + msg)))
            return
        record_error(state, exc)
        if not args.metadata_only and locals().get("event") in ("SessionStart", "UserPromptSubmit"):
            print(json.dumps(response(notice + failure_notice(exc))))
        else:
            print(quiet(args.harness, locals().get("event") or args.event))


def _option(argv, name):
    """The value of a --name option as the installed hook command spells it, or None."""
    for index, arg in enumerate(argv):
        if arg == name and index + 1 < len(argv):
            return argv[index + 1]
        if arg.startswith(name + "="):
            return arg[len(name) + 1:]
    return None


def run_installed():
    """main() for a client; an import failure during an unfinished update or rollback is a quiet no-op.

    An update or rollback replaces the runtime one file at a time. Until `beyin.py recover` finishes
    an interrupted one, a module of one release can import a name the other release's module lacks.
    The session then gets the answer that changes nothing, not a traceback; hook-error.json records
    it, and the CLI and doctor name the recovery step. Without a pending journal nothing changes."""
    try:
        # Only a configured Hermes reminder turn asks for the switch alongside its usual
        # context. Keep the reminder outside the context budget, even for a quiet hook.
        if sys.argv[-1:] == ['--hermes-receipt-gate'] and _option(sys.argv, '--harness') == 'hermes':
            import contextlib
            import io
            from beyin_v3_preferences import receipt_gate_enabled
            sys.argv.pop()
            raw_vault = _option(sys.argv, '--vault')
            gate = receipt_gate_enabled(str(Path(raw_vault).expanduser()) if raw_vault else raw_vault)
            with contextlib.redirect_stdout(io.StringIO()) as captured:
                main(gate=gate)
            output = json.loads(captured.getvalue() or '{}')
            output['receipt_gate'] = gate
            print(json.dumps(output))
        else:
            main()
    except ImportError as exc:
        argv = sys.argv[1:]
        raw_state = _option(argv, "--state")
        state = Path(raw_state).expanduser() if raw_state else None
        if state is None or not state.is_absolute() or not os.path.lexists(state / "update-journal.json"):
            raise
        record_error(state, exc)
        print(quiet(_option(argv, "--harness"), _option(argv, "--event")))


if __name__ == "__main__":
    # Helpers import this adapter by name while a client runs it as a script.
    sys.modules.setdefault("beyin_v3_hook", sys.modules[__name__])
    run_installed()
