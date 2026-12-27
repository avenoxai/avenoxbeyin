"""Optional context-fill reminder for Claude Code and Antigravity Stop events.

Tracks accumulated context tokens per session and reminds the agent to write a
handoff card and receipt before the context window fills up.
"""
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


def _config_path(state_dir):
    return Path(state_dir) / CONTEXT_FILL_FILE


def _state_dir(state_dir):
    return Path(state_dir) / CONTEXT_FILL_DIR


def check_config(value):
    """Validate context-fill settings; reject unknown keys, wrong types and out-of-range thresholds."""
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
    """Return (config, valid). Missing file is defaults and valid; damaged or redirected file is defaults and invalid."""
    path = _config_path(state_dir)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return dict(DEFAULT_CONFIG), True
    except OSError:
        return dict(DEFAULT_CONFIG), False
    try:
        if (stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0))
                or not stat.S_ISREG(info.st_mode) or info.st_size > _CONFIG_MAX_BYTES):
            return dict(DEFAULT_CONFIG), False
        with path.open("r", encoding="utf-8-sig") as handle:
            raw = handle.read(_CONFIG_MAX_BYTES + 1)
        if len(raw) > _CONFIG_MAX_BYTES:
            return dict(DEFAULT_CONFIG), False
        return check_config(json.loads(raw)), True
    except (ValueError, OSError, RecursionError):
        return dict(DEFAULT_CONFIG), False


def load_config(state_dir):
    """Load context-fill configuration. Returns dict with defaults if missing/invalid."""
    return read_config(state_dir)[0]


def save_config(state_dir, config):
    """Save context-fill configuration atomically; refuse overwriting an invalid or redirected file."""
    _, valid = read_config(state_dir)
    if not valid:
        raise ValueError(CONTEXT_FILL_FILE + " in the runtime state is invalid; fix or remove it first")
    validated = check_config(config)
    _unlinked(Path(state_dir))
    path = _config_path(state_dir)
    _unlinked(path)
    from beyin_v3_releases import atomic_json
    atomic_json(path, validated)
    return validated


def _session_state_path(state_dir, session_digest):
    folder = _state_dir(state_dir)
    _unlinked(folder)
    return folder / f"{session_digest}.json"


def load_session_state(state_dir, session_digest):
    """Load per-session context-fill state."""
    path = _session_state_path(state_dir, session_digest)
    if not path.exists() or path.is_symlink():
        return dict(tokens=0, last_reminded_at=0, reminders_sent=0)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return dict(tokens=0, last_reminded_at=0, reminders_sent=0)
        result = {key: value for key, value in data.items()
                  if key in ("tokens", "last_reminded_at", "last_reminded_tokens", "reminders_sent")
                  and type(value) in (float, int) and value >= 0}
        cp = data.get("checkpoint_step")
        if type(cp) is int and cp >= 0:
            result["checkpoint_step"] = cp
        return result
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return dict(tokens=0, last_reminded_at=0, reminders_sent=0)


def save_session_state(state_dir, session_digest, state):
    """Save per-session context-fill state atomically."""
    from beyin_v3_releases import atomic_json
    atomic_json(_session_state_path(state_dir, session_digest), state)


def _cleanup_old_states(state_dir):
    """Remove state files older than TTL or beyond max count."""
    state_dir = _state_dir(state_dir)
    if not state_dir.exists() or state_dir.is_symlink():
        return
    now = time.time()
    files = []
    for path in state_dir.glob("*.json"):
        if path.is_symlink() or not re.fullmatch(r"[a-f0-9]{24}\.json", path.name):
            continue
        try:
            if path.stat().st_mtime < now - STATE_TTL_SECONDS:
                path.unlink(missing_ok=True)
            else:
                files.append((path.stat().st_mtime, path))
        except OSError:
            continue
    if len(files) > MAX_STATE_FILES:
        files.sort()
        for _, path in files[:-MAX_STATE_FILES]:
            remove_file(path)


def _usage_tokens(usage):
    if not isinstance(usage, dict):
        return 0
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    return sum(usage[k] for k in keys if type(usage.get(k)) is int and usage[k] > 0)


def _has_optout_text(value):
    if isinstance(value, str):
        from beyin_v3_hook import has_opt_out
        return has_opt_out(value)
    if isinstance(value, list):
        return any(_has_optout_text(item.get("text") if isinstance(item, dict) else item) for item in value)
    return False


def _antigravity_step_tokens(row):
    if not isinstance(row, dict):
        return 0
    return sum(row[k] for k in ("input_tokens", "cache_read_tokens")
               if type(row.get(k)) is int and row[k] > 0)


def _extract_antigravity_context_tokens(payload):
    """Read only the bounded tail of an Antigravity transcript. Never persist transcript content.

    Returns (tokens, checkpoint_step): newest PLANNER_RESPONSE context size after the turn's
    USER_INPUT or latest CHECKPOINT, and the highest integer CHECKPOINT step_index in the tail.
    """
    from beyin_v3_hook import _antigravity_tail
    lines = _antigravity_tail(payload.get("transcriptPath"))
    if not lines:
        return 0, None
    tokens = 0
    checkpoint_step = None
    turn_done = False
    for raw in reversed(lines):
        if not raw.strip():
            continue
        if turn_done and b"CHECKPOINT" not in raw:
            continue
        try:
            row = json.loads(raw)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(row, dict):
            continue
        kind = row.get("type")
        if kind == "CHECKPOINT" and row.get("source") in (None, "SYSTEM"):
            turn_done = True
            step = row.get("step_index")
            if type(step) is int and step >= 0 and (checkpoint_step is None or step > checkpoint_step):
                checkpoint_step = step
            continue
        if turn_done:
            continue
        if kind == "USER_INPUT":
            if _has_optout_text(row.get("content")):
                return 0, None
            turn_done = True
            continue
        if not tokens and kind == "PLANNER_RESPONSE" and row.get("source") in (None, "MODEL"):
            tokens = _antigravity_step_tokens(row)
    return tokens, checkpoint_step


def _extract_context_tokens(payload, transcript_session=None):
    """Read only the bounded tail of this session. Never persist transcript content."""
    filename = payload.get("transcript_path")
    if filename:
        from beyin_v3_shell_edits import _tail, _is_prompt
        path = Path(filename)
        if not path.is_file():
            return 0
        session = transcript_session or payload.get("session_id")
        tokens = 0
        for raw in reversed(_tail(filename) or ()):
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(row, dict) or row.get("isSidechain") or row.get("sessionId") != session:
                continue
            if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
                break
            if row.get("type") == "user" and _is_prompt(row):
                content = row["message"].get("content")
                texts = ([content] if isinstance(content, str) else
                         [part.get("text", "") for part in content if isinstance(part, dict)])
                if any(_has_optout_text(text) for text in texts):
                    return 0
                break
            if not tokens and row.get("type") == "assistant" and not row.get("isApiErrorMessage"):
                message = row.get("message")
                if isinstance(message, dict):
                    tokens = _usage_tokens(message.get("usage"))
        return tokens
    transcript = payload.get("transcript")
    if isinstance(transcript, list):
        tokens = 0
        seen_turn = False
        for row in reversed(transcript):
            if not isinstance(row, dict) or row.get("isSidechain"):
                continue
            if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
                seen_turn = True
                break
            role = row.get("role")
            if role == "user":
                if row.get("isMeta") and "origin" not in row:
                    continue
                content = row.get("content")
                if not isinstance(content, (str, list)):
                    continue
                if isinstance(content, list) and any(
                    isinstance(part, dict) and part.get("type") == "tool_result" for part in content
                ):
                    continue
                texts = (content,) if isinstance(content, str) else (
                    part.get("text") if isinstance(part, dict) else part for part in content
                )
                if any(isinstance(text, str) and _has_optout_text(text) for text in texts):
                    return 0
                seen_turn = True
                break
            if role == "assistant":
                seen_turn = True
                if not tokens and not row.get("isApiErrorMessage"):
                    tokens = _usage_tokens(row.get("usage"))
        if tokens or seen_turn:
            return tokens
    return _usage_tokens(payload.get("usage"))


def _session_digest(session_id):
    """Return a short digest for the session ID."""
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
    """Determine if a context-fill reminder should be shown.

    Returns (should_remind: bool, new_state: dict, reason: str or None)
    """
    if not config.get("enabled"):
        return False, state, None
    if os.environ.get("BEYIN_V3_NO_RECEIPT_REMINDER") == "1":
        return False, state, None

    tokens = state.get("tokens", 0)
    reminders_sent = state.get("reminders_sent", 0)
    threshold = _threshold(config, state)

    if tokens >= threshold:
        new_state = dict(state)
        new_state["last_reminded_tokens"] = tokens
        new_state["last_reminded_at"] = time.time()
        new_state["reminders_sent"] = reminders_sent + 1
        return True, new_state, "context_fill_threshold"

    return False, state, None


def _pending_fill(state_dir, session_id):
    digest = hashlib.sha256(session_id.encode()).hexdigest()
    folder = Path(state_dir) / "receipt-reminders"
    _unlinked(folder)
    return folder / (digest + ".pending-context-fill")


def _pending_counts(path):
    # Never inject marker text. Only the counts needed to reconstruct the notice are stored.
    _unlinked(path)
    if not path.is_file() or path.stat().st_size > 128:
        raise ValueError("invalid context-fill marker")
    counts = json.loads(path.read_bytes())
    if (not isinstance(counts, list) or len(counts) != 2 or not all(type(n) is int for n in counts)
            or not counts[0] >= counts[1] > 0):
        raise ValueError("invalid context-fill counts")
    return counts


def take_pending_fill(state_dir, session_id):
    """Claim the vault reminder once, under the same lock as Stop and compaction."""
    if not isinstance(session_id, str) or not session_id:
        return None
    try:
        pending = _pending_fill(state_dir, session_id)
        if not pending.is_file():
            return None
        from beyin_v3_hook import reminder_opt_out
        with _ledger_lock(_state_dir(state_dir), timeout=0.25, lock_name="writer.lock"):
            try:
                counts = _pending_counts(pending)
            finally:
                remove_file(pending, waits=())
            if (load_config(state_dir)["enabled"] and not reminder_opt_out(pending.parent, pending.stem, strict=True)
                    and load_session_state(state_dir, _session_digest(session_id)).get("last_reminded_tokens") == counts[0]):
                return reminder_reason(*counts)
    except (OSError, ValueError):
        pass
    return None


def context_fill_reminder(payload, state_dir, harness, event, *, transcript_session=None, defer=False):
    """Main entry point for context-fill reminder at Stop event.

    Returns {"decision": "block", "reason": "..."} for Claude Code or
    {"decision": "continue", "reason": "..."} for Antigravity if reminder should fire,
    or None if no reminder needed.
    """
    # Only for claude and antigravity harnesses at Stop event
    if harness not in ("claude", "antigravity") or event != "Stop":
        return None

    # Silencing conditions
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

        # Load config
        config = load_config(state_dir)
        if not config["enabled"]:
            return None

        # [kaydetme] holds for the whole session; this reminder asks for a card and a receipt.
        from beyin_v3_hook import reminder_opt_out
        if reminder_opt_out(Path(state_dir) / 'receipt-reminders', hashlib.sha256(session_id.encode()).hexdigest()):
            return None

        # Check for [kaydetme] opt-out in prompt (same as receipt_reminder)
        prompt = payload.get("prompt") or ""
        if _has_optout_text(prompt) or (prompt and _has_optout_text(str(prompt))):
            return None
        if harness == "antigravity":
            last_input = payload.get("lastUserInput") or ""
            if _has_optout_text(last_input) or (last_input and _has_optout_text(str(last_input))):
                return None

        # Extract context tokens from the last model response
        if harness == "antigravity":
            tokens, checkpoint_step = _extract_antigravity_context_tokens(payload)
        else:
            tokens, checkpoint_step = _extract_context_tokens(payload, transcript_session), None
        if tokens == 0 and checkpoint_step is None:
            return None

        # Load session state
        session_digest = _session_digest(session_id)
        if tokens == 0 and not _session_state_path(state_dir, session_digest).is_file():
            return None
        folder = _state_dir(state_dir)
        _unlinked(folder)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _ledger_lock(folder, timeout=0, lock_name="writer.lock"):
            state = load_session_state(state_dir, session_digest)
            saved_cp = state.get("checkpoint_step")
            compacted = checkpoint_step is not None and (saved_cp is None or checkpoint_step > saved_cp)
            had_progress = False
            if compacted:
                had_progress = (state.get("reminders_sent", 0) > 0
                                or state.get("last_reminded_tokens", 0) > 0
                                or _session_state_path(state_dir, session_digest).is_file())
                state = dict(tokens=0, last_reminded_at=0, reminders_sent=0, checkpoint_step=checkpoint_step)
                if tokens == 0:
                    if had_progress:
                        save_session_state(state_dir, session_digest, state)
                    return None
            elif tokens == 0:
                return None
            state["tokens"] = tokens
            threshold = _threshold(config, state)
            remind, new_state, _ = should_remind(state_dir, session_id, config, state)
            if not remind:
                if compacted and had_progress:
                    save_session_state(state_dir, session_digest, state)
                return None
            save_session_state(state_dir, session_digest, new_state)
            _cleanup_old_states(state_dir)
            if defer and harness == "claude":
                try:
                    from beyin_v3_files import write_file
                    pending = _pending_fill(state_dir, session_id)
                    pending.parent.mkdir(parents=True, exist_ok=True)
                    if os.path.lexists(pending):
                        _pending_counts(pending)
                    write_file(pending, json.dumps([tokens, threshold]).encode(), durable=False, waits=())
                    return None
                except (ImportError, OSError, ValueError):
                    pass  # Keep the Stop block if the marker is damaged or cannot be written.

        return {
            "decision": "continue" if harness == "antigravity" else "block",
            "reason": reminder_reason(tokens, threshold),
        }

    except Exception:
        return None  # fail open


def reset_session_state(state_dir, session_id, *, discard_pending=False):
    """Reset context-fill state for a session (called on PreCompact, SessionEnd, SessionStart)."""
    session_digest = _session_digest(session_id)
    try:
        path = _session_state_path(state_dir, session_digest)
        if path.is_file() or discard_pending:
            with _ledger_lock(path.parent, timeout=0.25, lock_name="writer.lock"):
                remove_file(path, waits=())  # a short hook; the next count replaces the file
                if discard_pending:
                    remove_file(_pending_fill(state_dir, session_id), waits=())
    except (OSError, ValueError):
        pass


def get_doctor_status(state_dir):
    """Return status info for doctor output."""
    config, valid = read_config(state_dir)
    if not valid:
        return {"status": "invalid", "error": "context-fill.json is invalid"}
    if not config.get("enabled"):
        return None
    return {"enabled": True, **config}