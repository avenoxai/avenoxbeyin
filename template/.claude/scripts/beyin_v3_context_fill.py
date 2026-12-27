"""Opt-in context reminders for Claude and Antigravity Stop events."""
import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path

from beyin_v3_notes import _unlinked
from beyin_v3_learning import _ledger_lock
try:
    from beyin_v3_files import remove_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)

CONTEXT_FILL_FILE = "context-fill.json"
CONTEXT_FILL_DIR = "context-fill"
DEFAULT_FIRST_THRESHOLD = 150000
DEFAULT_REPEAT_THRESHOLD = 75000
DEFAULT_CONFIG = {
    "enabled": False,
    "first_threshold": DEFAULT_FIRST_THRESHOLD,
    "repeat_threshold": DEFAULT_REPEAT_THRESHOLD,
}
THRESHOLD_RANGE = (1000, 1000000)
_CONFIG_MAX_BYTES = 4096
MAX_STATE_FILES = 128
STATE_TTL_SECONDS = 24 * 3600


def check_config(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_CONFIG):
        raise ValueError("context-fill settings accept only " + ", ".join(sorted(DEFAULT_CONFIG)))
    result = dict(DEFAULT_CONFIG, **value)
    if type(result["enabled"]) is not bool:
        raise ValueError("context-fill enabled must be true or false")
    low, high = THRESHOLD_RANGE
    for key in ("first_threshold", "repeat_threshold"):
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f"context-fill {key} must be an integer between {low} and {high}")
    return result


def read_config(state_dir):
    """Only a missing file counts as valid defaults."""
    path = Path(state_dir) / CONTEXT_FILL_FILE
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return dict(DEFAULT_CONFIG), True
    except OSError:
        return dict(DEFAULT_CONFIG), False
    try:
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0) or info.st_size > _CONFIG_MAX_BYTES:
            return dict(DEFAULT_CONFIG), False
        with path.open("r", encoding="utf-8-sig") as handle:
            raw = handle.read(_CONFIG_MAX_BYTES + 1)
        if len(raw) > _CONFIG_MAX_BYTES:
            return dict(DEFAULT_CONFIG), False
        return check_config(json.loads(raw)), True
    except (ValueError, OSError, RecursionError):
        return dict(DEFAULT_CONFIG), False


def load_config(state_dir):
    return read_config(state_dir)[0]


def save_config(state_dir, config):
    _, valid = read_config(state_dir)
    if not valid:
        raise ValueError(CONTEXT_FILL_FILE + " in the runtime state is invalid; fix or remove it first")
    validated = check_config(config)
    _unlinked(Path(state_dir))
    path = Path(state_dir) / CONTEXT_FILL_FILE
    _unlinked(path)
    from beyin_v3_releases import atomic_json
    atomic_json(path, validated)
    return validated


def _state_dir(state_dir):
    return Path(state_dir) / CONTEXT_FILL_DIR


def _session_state_path(state_dir, session_digest):
    folder = _state_dir(state_dir)
    _unlinked(folder)
    return folder / f"{session_digest}.json"


def load_session_state(state_dir, session_digest):
    path = _session_state_path(state_dir, session_digest)
    empty = dict(tokens=0, last_reminded_at=0, reminders_sent=0)
    if not path.exists() or path.is_symlink():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return empty
    if not isinstance(data, dict):
        return empty
    fields = ("tokens", "last_reminded_at", "last_reminded_tokens", "reminders_sent")
    result = {k: v for k, v in data.items() if k in fields and type(v) in (float, int) and v >= 0}
    step = data.get("checkpoint_step")
    if type(step) is int and step >= 0:
        result["checkpoint_step"] = step
    return result


def save_session_state(state_dir, session_digest, state):
    from beyin_v3_releases import atomic_json
    atomic_json(_session_state_path(state_dir, session_digest), state)


def _cleanup_old_states(state_dir):
    state_dir = _state_dir(state_dir)
    if not state_dir.exists() or state_dir.is_symlink():
        return
    cutoff = time.time() - STATE_TTL_SECONDS
    files = []
    for path in state_dir.glob("*.json"):
        if path.is_symlink() or not re.fullmatch(r"[a-f0-9]{24}\.json", path.name):
            continue
        try:
            modified = path.stat().st_mtime
            if modified < cutoff:
                path.unlink(missing_ok=True)
            else:
                files.append((modified, path))
        except OSError:
            continue
    if len(files) > MAX_STATE_FILES:
        files.sort()
        for _, path in files[:-MAX_STATE_FILES]:
            remove_file(path)


def _usage_tokens(usage, keys=("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")):
    if not isinstance(usage, dict):
        return 0
    return sum(usage[k] for k in keys if type(usage.get(k)) is int and usage[k] > 0)


def _has_optout_text(value):
    if isinstance(value, str):
        from beyin_v3_hook import has_opt_out
        return has_opt_out(value)
    if isinstance(value, list):
        return any(_has_optout_text(item.get("text") if isinstance(item, dict) else item) for item in value)
    return False


def _rows(lines, skip=None):
    """Newest first. Ignore malformed lines in the bounded tail."""
    for raw in reversed(lines or ()):
        if not raw.strip() or (skip and skip(raw)):
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row


def _extract_antigravity_context_tokens(payload):
    """After the turn ends, keep looking only for the highest system checkpoint."""
    from beyin_v3_hook import _antigravity_tail
    lines = _antigravity_tail(payload.get("transcriptPath"))
    tokens = 0
    checkpoint_step = None
    turn_done = False
    for row in _rows(lines, lambda raw: turn_done and b"CHECKPOINT" not in raw):
        kind = row.get("type")
        if kind == "CHECKPOINT" and row.get("source") in (None, "SYSTEM"):
            turn_done = True
            step = row.get("step_index")
            if type(step) is int and step >= 0 and (checkpoint_step is None or step > checkpoint_step):
                checkpoint_step = step
        elif turn_done:
            continue
        elif kind == "USER_INPUT":
            if _has_optout_text(row.get("content")):
                return 0, None
            turn_done = True
        elif not tokens and kind == "PLANNER_RESPONSE" and row.get("source") in (None, "MODEL"):
            tokens = _usage_tokens(row, ("input_tokens", "cache_read_tokens"))
    return tokens, checkpoint_step


def _extract_context_tokens(payload, transcript_session=None):
    """Stop at the current prompt or compaction. A file is authoritative even if unreadable."""
    from beyin_v3_shell_edits import _tail, _is_prompt
    filename = payload.get("transcript_path")
    if filename:
        rows = _rows(_tail(filename))
        session = transcript_session or payload.get("session_id")
    else:
        transcript = payload.get("transcript")
        rows = reversed(transcript) if isinstance(transcript, list) else ()

    tokens = 0
    seen_turn = False
    for row in rows:
        if not isinstance(row, dict) or row.get("isSidechain"):
            continue
        if filename and row.get("sessionId") != session:
            continue
        if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
            return tokens
        role = row.get("type" if filename else "role")
        message = row.get("message") if filename else row
        if role == "assistant":
            seen_turn = True
            if not tokens and not row.get("isApiErrorMessage") and isinstance(message, dict):
                tokens = _usage_tokens(message.get("usage"))
        elif role == "user" and _is_prompt(row if filename else dict(row, message=row)):
            content = message["content"]
            if isinstance(content, str):
                return 0 if _has_optout_text(content) else tokens
            # Files carry text blocks. Inline turns also allow plain strings, never nested lists.
            for part in content:
                if isinstance(part, dict):
                    part = part.get("text")
                elif filename:
                    continue
                if (filename or isinstance(part, str)) and _has_optout_text(part):
                    return 0
            return tokens
    if filename or seen_turn:
        return tokens
    return _usage_tokens(payload.get("usage"))


def _session_digest(session_id):
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


def _threshold(config, state):
    """Token count the next reminder waits for: the first threshold, then last reminder + repeat."""
    first_threshold = config.get("first_threshold", DEFAULT_FIRST_THRESHOLD)
    if state.get("reminders_sent", 0) == 0:
        return first_threshold
    repeat_threshold = config.get("repeat_threshold", DEFAULT_REPEAT_THRESHOLD)
    return state.get("last_reminded_tokens", first_threshold) + repeat_threshold


def _format_tokens(count):
    return f"{count:,}".replace(",", ".")


def reminder_reason(tokens, threshold):
    """Say what was reached, not that the window is full: auto-compaction can come long before."""
    return (f"Bağlam {_format_tokens(tokens)} tokene ulaştı (eşik {_format_tokens(threshold)}). "
            "Otomatik sıkıştırma pencere dolmadan gelebilir; önce devir kartını güncelle, "
            "sonra receipt yaz.")


def should_remind(state_dir, session_id, config, state):
    if not config.get("enabled") or os.environ.get("BEYIN_V3_NO_RECEIPT_REMINDER") == "1":
        return False, state, None
    tokens = state.get("tokens", 0)
    if tokens >= _threshold(config, state):
        updated = dict(state, last_reminded_tokens=tokens, last_reminded_at=time.time(),
                       reminders_sent=state.get("reminders_sent", 0) + 1)
        return True, updated, "context_fill_threshold"
    return False, state, None


def context_fill_reminder(payload, state_dir, harness, event, *, transcript_session=None):
    if harness not in ("claude", "antigravity") or event != "Stop":
        return None

    if os.environ.get("BEYIN_V3_NO_RECEIPT_REMINDER") == "1":
        return None
    if payload.get("stop_hook_active") is True:
        return None
    if harness == "antigravity":
        count = payload.get("executionNum")
        if payload.get("continuationActive") is True or (type(count) is int and count > 0):
            return None

    try:
        session_id = payload.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            return None

        config = load_config(state_dir)
        if not config["enabled"]:
            return None
        # [kaydetme] holds for the whole session.
        from beyin_v3_hook import reminder_opt_out
        digest = hashlib.sha256(session_id.encode()).hexdigest()
        if reminder_opt_out(Path(state_dir) / "receipt-reminders", digest):
            return None
        fields = ("prompt", "lastUserInput") if harness == "antigravity" else ("prompt",)
        for key in fields:
            text = payload.get(key)
            if text and (_has_optout_text(text) or _has_optout_text(str(text))):
                return None

        if harness == "antigravity":
            tokens, checkpoint_step = _extract_antigravity_context_tokens(payload)
        else:
            tokens, checkpoint_step = _extract_context_tokens(payload, transcript_session), None
        if tokens == 0 and checkpoint_step is None:
            return None

        session_digest = digest[:24]
        if tokens == 0 and not _session_state_path(state_dir, session_digest).is_file():
            return None
        folder = _state_dir(state_dir)
        _unlinked(folder)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _ledger_lock(folder, timeout=0, lock_name="writer.lock"):
            state = load_session_state(state_dir, session_digest)
            saved_cp = state.get("checkpoint_step")
            compacted = checkpoint_step is not None and (saved_cp is None or checkpoint_step > saved_cp)
            if compacted:
                # A checkpoint alone may reset existing progress, never create a new session.
                had_progress = (state.get("reminders_sent", 0) > 0 or state.get("last_reminded_tokens", 0) > 0
                                or _session_state_path(state_dir, session_digest).is_file())
                state = dict(tokens=0, last_reminded_at=0, reminders_sent=0, checkpoint_step=checkpoint_step)
            state["tokens"] = tokens
            remind, updated, _ = should_remind(state_dir, session_id, config, state)
            if remind or (compacted and had_progress):
                save_session_state(state_dir, session_digest, updated)
            if not remind:
                return None
            _cleanup_old_states(state_dir)

        return {
            "decision": "continue" if harness == "antigravity" else "block",
            "reason": reminder_reason(tokens, _threshold(config, state)),
        }

    except Exception:
        return None  # fail open


def reset_session_state(state_dir, session_id):
    """Reset context-fill state for a session (called on PreCompact, SessionEnd, SessionStart)."""
    session_digest = _session_digest(session_id)
    try:
        path = _session_state_path(state_dir, session_digest)
        if path.is_file():
            with _ledger_lock(path.parent, timeout=0.25, lock_name="writer.lock"):
                remove_file(path, waits=())  # a short hook; the next count replaces the file
    except (OSError, ValueError):
        pass


def get_doctor_status(state_dir):
    config, valid = read_config(state_dir)
    if not valid:
        return {"status": "invalid", "error": "context-fill.json is invalid"}
    return config if config["enabled"] else None
