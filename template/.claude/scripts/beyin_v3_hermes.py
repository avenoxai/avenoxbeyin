"""Hermes calls register through the installed plugin shim.

Only pre_llm_call injects context. on_session_finalize queues SessionEnd.
The shared hook runs in a bounded subprocess. Transport failures leave the turn silent.
"""
from contextlib import contextmanager
import errno
import hashlib
import importlib.util
import json
import math
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

HOOK_TIMEOUT = 20 if os.name == "nt" else 6
HOOK_TIMEOUT_ENV = "BEYIN_HERMES_HOOK_TIMEOUT"
MAX_HOOK_TIMEOUT = 25.0  # Leave room inside Hermes' 30-second hook budget.
_INVALID_HOOK_TIMEOUT_WARNED = False
PLUGIN_NAME = "beyin-v3"
LOGGER = logging.getLogger(__name__)
# Nobody sits in front of these to submit a receipt: their SessionEnd is not a missing one.
DEFAULT_UNATTENDED_PLATFORMS = frozenset({"a2a", "cron", "telegram", "discord", "slack", "whatsapp", "signal", "matrix", "email", "sms", "webhook"})
MESSAGING_PLATFORMS = frozenset({"telegram", "discord", "whatsapp", "whatsapp_cloud", "slack", "signal", "mattermost",
                                 "matrix", "email", "sms", "dingtalk", "feishu", "wecom", "wecom_callback", "weixin",
                                 "bluebubbles", "qqbot", "yuanbao", "relay"})
GATEWAY_PLATFORMS = DEFAULT_UNATTENDED_PLATFORMS | MESSAGING_PLATFORMS
LOCAL_PLATFORMS = frozenset({"cli", "tui", "gui", "desktop", "acp", "tool", "oneshot", "local"})
SETTINGS_FILE = "hermes-platforms.json"
REMINDER_EVERY = 15
REMINDER = "[Hafıza] {n}. mesaj. Anlamlı iş bittiyse `beyin.py receipt --harness hermes` ile kaynak bağlantılı makbuz yaz."
# Keep the first platform across restarts. Finalize only knows a generic platform.
TURNS_FILE = "hermes-turns.json"
TURNS_LOCK = "hermes-turns.lock"
TURNS_LOCK_TIMEOUT = 1.0
TURNS_KEEP_SECONDS = 7 * 86400
TURNS_KEEP_MAX = 200


def _clean_platforms(items):
    if not isinstance(items, (list, tuple, set)):
        return []
    return sorted({item.strip().lower() for item in items if isinstance(item, str) and item.strip()})


def read_platforms(state=None, vault=None):
    empty = {"attended": [], "unattended": []}
    path = Path(state) / SETTINGS_FILE if state else None
    if not path or not path.exists():
        return empty, True
    if path.is_symlink():
        return empty, False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return empty, False
    if not isinstance(data, dict):
        return empty, False
    lists = {key: data.get(key, []) for key in empty}
    if any(not isinstance(values, list) or any(not isinstance(p, str) or not p.strip() for p in values)
           for values in lists.values()):
        return empty, False
    return {key: _clean_platforms(values) for key, values in lists.items()}, True


def resolve_unattended_platforms(vault=None, state=None):
    conf, _ = read_platforms(state=state)
    return (DEFAULT_UNATTENDED_PLATFORMS - set(conf["attended"])) | set(conf["unattended"])


def _files():
    # Hermes loads this plugin by path, outside sys.path.
    def load(name):
        try:
            return importlib.import_module(name)
        except ImportError:
            spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    try:
        return load('beyin_v3_files')
    except FileNotFoundError:  # interrupted update, rollback
        return SimpleNamespace(write_file=lambda path, data, **_: load('beyin_v3_update').atomic(path, data),
                               remove_file=lambda path: Path(path).unlink(missing_ok=True))


def save_platforms(state, attended=None, unattended=None, reset=False):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    path = state / SETTINGS_FILE
    if reset:
        _files().remove_file(path)
        return {"attended": [], "unattended": [], "effective_unattended": sorted(DEFAULT_UNATTENDED_PLATFORMS)}

    current, _ = read_platforms(state=state)
    attend = set(_clean_platforms(attended))
    ignore = set(_clean_platforms(unattended))
    new_attended = (set(current["attended"]) | attend) - ignore
    new_unattended = (set(current["unattended"]) - attend) | ignore
    lists = {"attended": sorted(new_attended), "unattended": sorted(new_unattended)}
    data = {"schema": 1, **lists}
    _files().write_file(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return {**lists, "effective_unattended": sorted((DEFAULT_UNATTENDED_PLATFORMS - new_attended) | new_unattended)}


def _session_key(session_id):
    return hashlib.sha256(session_id.encode("utf-8", errors="surrogatepass")).hexdigest()


def _opted_out(state, session_id):
    return os.path.exists(Path(state) / "receipt-reminders" / (_session_key(session_id) + ".optout"))


def _touch_turn(sessions, key, info):
    # Dict order (also preserved by JSON) breaks equal wall-clock ties by last touch.
    sessions.pop(key, None)
    sessions[key] = info


def _recent_turns(sessions, now):
    recent = [(sid, info) for sid, info in sessions.items()
              if 0 <= now - info["at"] <= TURNS_KEEP_SECONDS]
    recent.sort(key=lambda item: item[1]["at"])
    return dict(recent[-TURNS_KEEP_MAX:])


@contextmanager
def _turns_lock(state):
    """Bounded OS lock, like the learning ledger; never unlink the stable lock inode."""
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    path = state / TURNS_LOCK
    if path.is_symlink():
        raise OSError("turn lock must not be a symlink")
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "r+b") as handle:
        acquired = False
        try:
            deadline = time.monotonic() + TURNS_LOCK_TIMEOUT
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)
            yield
        finally:
            if acquired:
                try:
                    if os.name == "nt":
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError as exc:
                    # Closing also releases the lock. Do not reapply an already committed delta.
                    LOGGER.warning("Beyin V3 Hermes turn lock release failed (%s)", type(exc).__name__)


def load_turns(state):
    """Read hash-keyed records. Missing is empty; damage/refusal must not authorize overwrite."""
    path = Path(state) / TURNS_FILE
    if path.is_symlink():
        raise OSError("turn state must not be a symlink")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if (not isinstance(data, dict) or type(data.get("schema")) is not int
            or data["schema"] != 2 or not isinstance(data.get("sessions"), dict)):
        raise ValueError("invalid turn state")
    clean = {}
    for session_id, info in data["sessions"].items():
        if not isinstance(session_id, str) or not isinstance(info, dict):
            continue
        turns, platform, at = info.get("turns"), info.get("platform"), info.get("at")
        if isinstance(turns, bool) or not isinstance(turns, int) or turns < 0:
            continue
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            continue
        try:
            if not math.isfinite(at):
                continue
        except OverflowError:
            continue
        if len(session_id) != 64 or any(c not in "0123456789abcdef" for c in session_id):
            continue
        clean[session_id] = {"platform": platform if isinstance(platform, str) else None, "turns": turns, "at": at}
    return _recent_turns(clean, time.time())


def save_turns(state, sessions):
    """Caller holds _turns_lock across read/modify/write; errors retain dirty memory."""
    data = {"schema": 2, "sessions": _recent_turns(sessions, time.time())}
    state = Path(state)
    if (state / TURNS_FILE).is_symlink():
        raise OSError("turn state must not be a symlink")
    _files().write_file(state / TURNS_FILE, (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8"))


def _update_turns(state, sessions, session_id, platform=None, first=False, finalize=False):
    """Merge only uncommitted increments with fresh disk counts. Another writer may have finalized."""
    now = time.time()
    recent = _recent_turns(sessions, now)
    sessions.clear()
    sessions.update(recent)
    key = _session_key(session_id)
    local = sessions.get(key)
    pending = (local or {}).get("pending", 0)
    reset_at = (local or {}).get("reset_at")
    candidate = None
    committed = False

    def change(stored, readable=True):
        # A failed finalize suppresses only the old row, not another writer's
        # later new session. Keep this boundary until its deletion/reset commits.
        reopened = stored and reset_at is not None and stored["at"] > reset_at
        if stored and reset_at is not None and not reopened:
            stored = None
        info = dict(stored or {"platform": None, "turns": 0})
        if not readable and local and not local.get("closed"):
            info = dict(local)
        else:
            info["turns"] += pending
        if (local and local.get("platform") is not None and not reopened
                and (pending or (finalize and info["platform"] is None))):
            info["platform"] = local["platform"]
        if not finalize:
            if (first or info["platform"] is None) and isinstance(platform, str):
                info["platform"] = platform
            info["turns"] += 1
        return {"platform": info["platform"], "turns": info["turns"], "at": time.time()}

    try:
        with _turns_lock(state):
            stored = load_turns(state)
            candidate = change(stored.get(key))
            if finalize:
                stored.pop(key, None)
            else:
                _touch_turn(stored, key, candidate)
            save_turns(state, stored)
        committed = True
        pending = 0
    except (OSError, ValueError, RecursionError) as exc:
        LOGGER.warning("Beyin V3 Hermes turn state unavailable (%s); using process memory", type(exc).__name__)
        if candidate is None:
            # A lock refusal may still allow a committed, atomically written snapshot
            # to seed memory. Never write it back without successfully taking the lock.
            try:
                candidate = change(load_turns(state).get(key))
            except (OSError, ValueError, RecursionError):
                candidate = change(None, readable=False)
        pending = 0 if finalize else pending + 1
    if committed and finalize:
        sessions.pop(key, None)
    else:
        cached = dict(candidate, pending=pending, closed=finalize)
        if not committed and (finalize or reset_at is not None):
            cached["reset_at"] = candidate["at"] if finalize else reset_at
        _touch_turn(sessions, key, cached)
    recent = _recent_turns(sessions, time.time())
    sessions.clear()
    sessions.update(recent)
    return candidate


RUNTIME_PIN_BYTES = 64 * 1024  # the installer writes about a hundred bytes


def _runtime_pin_bytes(vault):
    """Bound the runtime pin read and refuse pipes and devices, including after open."""
    import stat
    path = os.path.join(os.path.expanduser(os.fspath(vault)), ".beyin-runtime.json")
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError(".beyin-runtime.json normal bir dosya degil")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0))
    with open(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError(".beyin-runtime.json normal bir dosya degil")
        data = stream.read(RUNTIME_PIN_BYTES + 1)
    if len(data) > RUNTIME_PIN_BYTES:
        raise ValueError(".beyin-runtime.json beklenenden buyuk")
    return data


def _runtime(vault):
    vault = Path(vault).expanduser()
    runtime = vault / ".beyin-runtime.json"
    try:
        data = json.loads(_runtime_pin_bytes(vault).decode("utf-8-sig"))
    except RecursionError:  # as beyin_v3.load_json: nesting past the decoder's limit is malformed JSON
        raise json.JSONDecodeError(runtime.name + " is not valid JSON: nested too deeply", "", 0) from None
    except json.JSONDecodeError as exc:
        raise json.JSONDecodeError(runtime.name + " is not valid JSON: " + exc.msg, exc.doc, exc.pos) from None
    except UnicodeDecodeError as exc:
        raise UnicodeDecodeError(exc.encoding, exc.object, exc.start, exc.end,
                                 exc.reason + " (" + runtime.name + " is not UTF-8)") from None
    if not isinstance(data, dict) or not isinstance(data.get("state"), str) or not data["state"]:
        raise ValueError("runtime state missing")
    state = Path(data["state"]).expanduser()
    if not state.is_absolute():
        raise ValueError("runtime state must be absolute")
    return state


LOADED_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
LOCAL_CONTEXT_FILE = "hermes-local-context.json"


def record_local_context(state, enabled):
    """For doctor. A state that cannot be written never affects Hermes."""
    try:
        value = {"enabled": bool(enabled), "at": time.time(), "module_sha256": LOADED_SHA256}
        _files().write_file(Path(state) / LOCAL_CONTEXT_FILE, json.dumps(value).encode("utf-8"), durable=False)
    except OSError:
        pass


def hook_command(vault, state, python=None):
    hook = Path(vault) / ".claude/scripts/beyin_v3_hook.py"
    return [python or sys.executable, str(hook), "--vault", str(vault), "--state", str(state), "--harness", "hermes"]


def _hook_timeout():
    global _INVALID_HOOK_TIMEOUT_WARNED
    raw = os.environ.get(HOOK_TIMEOUT_ENV)
    if raw is None:
        return HOOK_TIMEOUT
    try:
        timeout = float(raw)
    except (TypeError, ValueError):
        timeout = None
    if timeout is None or not math.isfinite(timeout) or not 1 <= timeout <= MAX_HOOK_TIMEOUT:
        if not _INVALID_HOOK_TIMEOUT_WARNED:
            LOGGER.warning("Ignoring invalid %s; using the default hook timeout", HOOK_TIMEOUT_ENV)
            _INVALID_HOOK_TIMEOUT_WARNED = True
        return HOOK_TIMEOUT
    return timeout


def run_hook(vault, state, payload, python=None, timeout=None):
    if timeout is None:
        timeout = _hook_timeout()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    # Lone surrogates round-trip as JSON escapes.
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8", "backslashreplace")
    reminder_turn = payload.get('hermes_reminder_turn')
    command = hook_command(vault, state, python)
    if reminder_turn:
        command.append('--hermes-receipt-gate')
    try:
        # Decode here so a Windows reader thread cannot swallow the codec error.
        completed = subprocess.run(command, input=body, capture_output=True, timeout=timeout, env=env)
        stdout = completed.stdout.decode("utf-8")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        LOGGER.warning("Beyin V3 adapter transport failed (%s)", type(exc).__name__)
        return ""
    if completed.returncode:
        LOGGER.warning("Beyin V3 adapter exited with status %s", completed.returncode)
        return ""
    try:
        output = json.loads(stdout or "{}")
    except ValueError:
        LOGGER.warning("Beyin V3 adapter returned invalid JSON")
        return ""
    specific = output.get("hookSpecificOutput") if isinstance(output, dict) else None
    text = specific.get("additionalContext") if isinstance(specific, dict) else None
    text = text if isinstance(text, str) else ""
    if (reminder_turn and isinstance(output, dict) and output.get('receipt_gate') is True
            and not _opted_out(state, payload["session_id"])):
        return (text + "\n\n" if text else "") + REMINDER.format(n=reminder_turn)
    return text


def make_hooks(vault, state=None, python=None, session_cwd=None, submission_cwd=None, is_viewer_submission=None):
    """Viewers need a fresh native-local directory every turn, even on a remembered channel."""
    vault = Path(vault).expanduser().resolve()
    state = Path(state).expanduser().resolve() if state else _runtime(vault)
    sessions = {}
    # Kept separate from turn state so filesystem paths never go to disk.
    session_cwds = {}
    sessions_lock = threading.Lock()

    def gateway(platform):
        configured, _ = read_platforms(state, vault)
        gateways = GATEWAY_PLATFORMS | set(configured["attended"]) | set(configured["unattended"])
        return isinstance(platform, str) and platform in gateways and platform not in LOCAL_PLATFORMS

    def cwd_payload(kw):
        # Explicit values, including invalid ones, belong to the bridge validator.
        if "cwd" in kw:
            return {"cwd": kw["cwd"] if kw["cwd"] is not None else ""}
        if callable(session_cwd):
            try:
                cwd = session_cwd()
            except Exception:
                LOGGER.warning("Beyin V3 session cwd unavailable")
                return {"cwd": ""}
            if cwd:
                return {"cwd": cwd}
        # A chat has no workspace: its checkpoint belongs to the vault, never the gateway folder.
        return {"cwd": str(vault)}

    def run_prompt(kw, selected_cwd, reminder_turn=None):
        event = "SessionStart" if kw.get("is_first_turn") else "UserPromptSubmit"
        prompt = kw.get("user_message") if isinstance(kw.get("user_message"), str) else ""
        payload = {"hook_event_name": event, "session_id": kw["session_id"], "prompt": prompt, **selected_cwd}
        if reminder_turn:
            payload['hermes_reminder_turn'] = reminder_turn
        return run_hook(vault, state, payload, python)

    def before(**kw):
        nonlocal session_cwds
        session_id = kw.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            return None
        first = bool(kw.get("is_first_turn"))
        if is_viewer_submission is not None or submission_cwd is not None:
            if not callable(is_viewer_submission):
                return None
            try:
                viewer = is_viewer_submission()
                if viewer is True:
                    # Only the host can identify an ordinary CLI/TUI submission; an attached
                    # viewer may inherit a channel platform. Never cache its current directory.
                    raw = submission_cwd() if callable(submission_cwd) else None
                    if not isinstance(raw, str) or not Path(raw).is_absolute():
                        return None
                    directory = Path(raw).resolve(strict=True)
                    # The folders, not their names: macOS getcwd() can spell the vault another way than the install.
                    if not directory.is_dir() or not any(
                            os.path.samefile(folder, vault) for folder in (directory, *directory.parents)):
                        return None
                elif viewer is not False:
                    return None
            except Exception:
                # The host or filesystem may reject this lookup. Paths stay out of logs.
                return None
            if viewer:
                text = run_prompt(kw, {"cwd": str(directory)})
                return {"context": text} if text else None
        if not gateway(kw.get("platform")):
            return None
        with sessions_lock:
            info = _update_turns(state, sessions, session_id, kw.get("platform"), first)
            turns = info["turns"]
            platform = info["platform"]
            selected_cwd = cwd_payload(kw)
            _touch_turn(session_cwds, _session_key(session_id), {"at": time.time(), "payload": selected_cwd})
            session_cwds = _recent_turns(session_cwds, time.time())
        due = turns % REMINDER_EVERY == 0 and platform not in resolve_unattended_platforms(vault, state)
        # The runtime is not on sys.path here: the usual hook subprocess reads a configured switch.
        configured = False
        if due:
            try:
                os.lstat(vault / '.beyin-parts.json')
                configured = True
            except FileNotFoundError:
                pass
            except OSError:
                configured = True
        text = run_prompt(kw, selected_cwd, turns if configured else None)
        parts = [text] if text else []
        if due and not configured and not _opted_out(state, session_id):  # after the hook read this message
            parts.append(REMINDER.format(n=turns))
        return {"context": "\n\n".join(parts)} if parts else None

    def finalize(**kw):
        session_id = kw.get("session_id")
        if not isinstance(session_id, str) or not session_id:
            return None
        with sessions_lock:
            info = _update_turns(state, sessions, session_id, finalize=True)
            cached_cwd = session_cwds.pop(_session_key(session_id), None)
        # Only a counted session on an attended channel closes a vault checkpoint. A local row
        # (counted by an older release), a never-seen, expired or consumed one ends silently.
        unattended = resolve_unattended_platforms(vault, state)
        if not info or not info["turns"] or not gateway(info["platform"]) or info["platform"] in unattended:
            return None
        payload = {"hook_event_name": "SessionEnd", "session_id": session_id}
        if "cwd" in kw:
            payload["cwd"] = kw["cwd"] if kw["cwd"] is not None else ""
        elif cached_cwd and 0 <= time.time() - cached_cwd["at"] <= TURNS_KEEP_SECONDS:
            payload.update(cached_cwd["payload"])
        else:
            payload["cwd"] = str(vault)  # never another session's context or the gateway folder
        run_hook(vault, state, payload, python)
        return None

    return {"pre_llm_call": before, "on_session_finalize": finalize}


def register(ctx, vault=None, state=None):
    vault = vault or os.environ.get("BEYIN_VAULT")
    if not vault:
        return  # An unmounted or uninstalled vault must leave Hermes fully usable.
    vault_path = Path(vault).expanduser()
    if not (vault_path / ".beyin-runtime.json").is_file():
        return  # An unmounted or uninstalled vault must leave Hermes fully usable.
    try:
        resolved_state = Path(state).expanduser().resolve() if state else _runtime(vault_path)
        cwd_reader = getattr(ctx, "session_cwd", None)
        hooks = make_hooks(vault_path, resolved_state,
                           session_cwd=(lambda: ctx.session_cwd()) if callable(cwd_reader) else None,
                           submission_cwd=getattr(ctx, "submission_cwd", None),
                           is_viewer_submission=getattr(ctx, "is_viewer_submission", None))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        # A damaged runtime file disables this plugin, never Hermes; its contents stay out of the log.
        LOGGER.warning("Beyin V3 runtime unavailable (%s); memory hooks not registered", type(exc).__name__)
        return
    for name, hook in hooks.items():
        ctx.register_hook(name, hook)
    record_local_context(resolved_state, callable(getattr(ctx, "is_viewer_submission", None))
                         and callable(getattr(ctx, "submission_cwd", None)))


def plan_plugin(vault, state):
    vault = Path(vault).resolve()
    init = (
        '"""Hermes plugin shim for Beyin V3; the implementation lives in the vault."""\n'
        "import importlib.util, os\n"
        "from pathlib import Path\n\n"
        f"VAULT = Path(os.environ.get('BEYIN_VAULT') or {str(vault)!r}).expanduser()\n\n\n"
        "def register(ctx):\n"
        "    module_path = VAULT / '.claude/scripts/beyin_v3_hermes.py'\n"
        "    if not module_path.is_file():\n"
        "        return\n"
        "    spec = importlib.util.spec_from_file_location('beyin_v3_hermes', module_path)\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(module)\n"
        "    module.register(ctx, vault=VAULT)\n"
    )
    manifest = (
        f"name: {PLUGIN_NAME}\n"
        "version: 1.0.0\n"
        "description: Beyin V3 source-backed context and receipt tracking for Hermes.\n"
        "provides_hooks:\n"
        "  - pre_llm_call\n"
        "  - on_session_finalize\n"
    )
    return {".claude/hermes-plugin/__init__.py": init.encode(), ".claude/hermes-plugin/plugin.yaml": manifest.encode()}
