#!/usr/bin/env python3
"""Local-first CLI for the shared V3 memory foundation."""
# No `from __future__` import: it would load before the path guard below. Annotations here use
# only names that exist when the function is defined.
import sys
if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    # Python put this script's folder first on sys.path. Installed, it sits in the vault, where a
    # stray json.py or msvcrt.py must not replace the standard library: the import guard makes the
    # folder serve only Beyin's own modules. The guard is read from this folder by path, so a copy
    # elsewhere on sys.path cannot stand in for it. Guarded, the folder stays first and this
    # vault's runtime wins over a Beyin copy on PYTHONPATH; without the guard (the source tree has
    # none beside this file) it goes last.
    def _guarded(folder):
        guard = type(sys)("beyin_v3_import_guard")
        guard.__file__ = __import__("os").path.join(folder, "beyin_v3_import_guard.py")
        with open(guard.__file__, "rb") as source:  # no bytecode cache in the vault
            exec(compile(source.read(), guard.__file__, "exec", dont_inherit=True), guard.__dict__)
        if guard.protect(folder) is not True:
            return False
        sys.modules["beyin_v3_import_guard"] = guard
        return True
    _folder = sys.path.pop(0)
    try:
        _first = _guarded(_folder)
    except Exception:  # run alone, outside the installed folder, or a folder from before the guard
        _first = False
    if _first:
        sys.path.insert(0, _folder)
    else:
        sys.path.append(_folder)
    del _guarded, _folder, _first

import argparse
import base64
from contextlib import contextmanager
import errno
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import subprocess
import sys
import time
import unicodedata
import uuid


def default_state(vault: Path) -> Path:
    """Keep mutable state outside the vault, separated by canonical vault path."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    key = hashlib.sha256(str(Path(vault).resolve()).encode()).hexdigest()[:16]
    return base / "beyin-v3" / key


SOURCE_WRITE_COMMANDS = ("note-create", "note-edit", "homepage-create", "task-create", "task-update")
WRITE_LOG_ENV = {
    "claude": "CLAUDE_CODE_SESSION_ID",
    "antigravity": "ANTIGRAVITY_CONVERSATION_ID",
    "pi": "PI_SESSION_ID",
    "codex": "CODEX_THREAD_ID",
    "opencode": "OPENCODE_SESSION_ID",
}
NOTE_JSON_COMMANDS = ("note-read", "note-edit", "homepage-create")
RECEIPT_HARNESSES = ("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi", "dsh", "openbot")
# Commands that add caller-supplied content to the vault. Run from a folder outside the vault
# while secret_filter is off, such a request is refused before anything is read from state or
# written if any string in it holds a recognized secret (refuse_outside_secret). Nothing is
# masked, so a retry, duplicate or conflict compares exactly what was asked, as before.
OUTSIDE_SECRET_COMMANDS = SOURCE_WRITE_COMMANDS + ("receipt", "checkpoint", "chat-trace", "mutation-queue", "observation")

# Strict allowlist of non-secret BEYIN_V3_* runtime toggle env vars (#961).
# Never iterate arbitrary os.environ keys or expose session/token variables here.
ENV_OVERRIDE_VARS = (
    ("BEYIN_V3_SKIP", "1 disables hooks and global bridge"),
    ("BEYIN_V3_INTERNAL", "non-empty internal recursion guard; suppresses hooks"),
    ("BEYIN_V3_NO_RECEIPT_REMINDER", "1 disables receipt reminders"),
    ("BEYIN_V3_RECEIPT_REMINDER", "context moves Claude Code vault Stop reminder to next prompt"),
    ("BEYIN_V3_ABSTAIN_COVERAGE", "(0, 1] lexical coverage threshold below which hook abstains (e.g. 0.6)"),
    ("BEYIN_V3_CONTEXT_DEDUPE", "1 enables in-session context deduplication"),
    ("BEYIN_V3_FILTER_HARNESS_TURNS", "0 disables synthetic harness turn filtering"),
    ("BEYIN_V3_NO_SPAWN", "1 disables detached background worker/update spawns"),
)
_ENV_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_ENV_VALUE_MAX_LEN = 64


def _sanitize_env_value(raw: str) -> str:
    """Strip control/bidi/line-break chars and bound length for safe JSON and terminal output."""
    cleaned = "".join(
        " " if ch in "\r\n\t\u2028\u2029\x85" else
        "" if unicodedata.category(ch) == "Cc" or ch in _ENV_BIDI_CONTROLS else ch
        for ch in str(raw)
    )
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return "?"
    if len(cleaned) > _ENV_VALUE_MAX_LEN:
        return cleaned[:_ENV_VALUE_MAX_LEN - 3] + "..."
    return cleaned


def read_env_overrides(environ=None) -> dict[str, str]:
    """Read allowlisted BEYIN_V3_* runtime toggle overrides from the current process environment."""
    source = os.environ if environ is None else environ
    active: dict[str, str] = {}
    for name, _ in ENV_OVERRIDE_VARS:
        raw = source.get(name)
        if isinstance(raw, str) and raw:
            active[name] = _sanitize_env_value(raw)
    return active


def _preferences_env_epilog() -> str:
    """Help epilog documenting process/hook environment toggles (#961)."""
    lines = ["Environment toggles (set in process/hook environment, not saved in .beyin-preferences.json):"]
    for name, summary in ENV_OVERRIDE_VARS:
        lines.append(f"  {name:<30} {summary}")
    lines.append("Run `beyin.py doctor` to inspect active overrides in the current process environment.")
    return "\n".join(lines)


class NoteUsageError(ValueError):
    pass


def mark_session_edit(state: Path, vault: Path | None = None, source: str | None = None) -> None:
    """Open the Stop edit window for a CLI write from Claude, Antigravity, or Pi's shell tool (#212).

    Shell writes have no editor PostToolUse event. These clients expose the real session ID to
    shell subprocesses (CLAUDE_CODE_SESSION_ID, ANTIGRAVITY_CONVERSATION_ID, PI_SESSION_ID), as
    their hooks receive it; never guess an ID in a plain shell. When multiple client IDs are
    present (one client started inside another's shell, in either direction), mark every present
    session so neither client drops its Stop reminder or Claude/Antigravity `.cli` flag. External
    project writes use the same project/session namespace as the global bridge; successful
    distilled-note writes retain knowledge evidence even though the note mtime precedes this
    marker. Bookkeeping cannot cost the write itself.
    A Claude or Antigravity write also leaves its time in a `.cli` flag: no PostToolUse event
    exists for it, so the next Stop of that session queues it for receipt coverage as an observed edit.
    """
    candidates = [
        (harness, raw)
        for harness, env_var in (
            ("claude", "CLAUDE_CODE_SESSION_ID"),
            ("antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
            ("pi", "PI_SESSION_ID"),
        )
        if (raw := os.environ.get(env_var))
    ]
    if not candidates or os.environ.get("BEYIN_V3_NO_RECEIPT_REMINDER") == "1":
        return
    try:
        _ensure_scripts_path()
        from beyin_v3_preferences import receipt_gate_enabled
        if not receipt_gate_enabled(vault):
            return
        from beyin_v3_writelog import session_digest
        folder = Path(state) / "receipt-reminders"
        now = time.time()
        folder.mkdir(parents=True, exist_ok=True)

        def put(path, value):
            _files().write_file(path, json.dumps(value).encode("utf-8"), durable=False)

        has_knowledge = False
        if vault is not None and source:
            # Knowledge evidence is optional: a source that cannot be classified still opens the window.
            try:
                from beyin_v3_projections import is_distillation
                lexical = Path(vault) / source
                canonical = lexical.resolve().relative_to(Path(vault).resolve()).as_posix()
                if not lexical.is_symlink() and lexical.is_file() and is_distillation(vault, canonical):
                    has_knowledge = True
            except Exception:
                pass

        for harness, raw_session in candidates:
            try:
                name = session_digest(raw_session, vault, state=state, harness=harness)
                if harness in ("claude", "antigravity"):
                    # First: an unreadable window marker cannot drop it. Claude and Antigravity Stops consume it.
                    put(folder / (name + ".cli"), {"at": now})
                edited = folder / (name + ".edited")
                previous = json.loads(edited.read_text(encoding="utf-8")) if edited.exists() else None
                # The window opened by the first edit stays, as for PostToolUse; only knowledge evidence is added.
                marker = dict(previous) if previous is not None else {"at": now}
                if has_knowledge:
                    marker['knowledge'] = True
                if marker != previous:
                    last = edited.stat().st_mtime if previous is not None else now
                    put(edited, marker)
                    os.utime(edited, (last, last))  # the file's time is the last edit; the evidence alone is none
            except Exception:
                pass  # one unreadable sibling marker cannot drop another present client's reminder
    except Exception:
        pass  # reminder bookkeeping never costs the write that already succeeded


def raw_env_session(harness=None):
    """Session ID of the agent whose shell runs this command, as its hooks key it (#212).

    Claude Code, Antigravity, Pi, Codex and OpenCode can export a session ID to shell subprocesses. A receipt
    names its client, so `--harness pi` or `--harness antigravity` reads that client's ID even when
    it runs inside a Claude Code shell and inherits the outer CLAUDE_CODE_SESSION_ID. Nothing is
    guessed in a plain shell.
    """
    names = (("CODEX_THREAD_ID", "BEYIN_V3_SESSION_ID") if harness == "codex"
             else ("PI_SESSION_ID", "BEYIN_V3_SESSION_ID") if harness in ("pi", "omp")  # OMP's shell exports it too
             else ("ANTIGRAVITY_CONVERSATION_ID", "BEYIN_V3_SESSION_ID") if harness == "antigravity"
             else ("OPENCODE_SESSION_ID", "BEYIN_V3_SESSION_ID") if harness == "opencode"
             else ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "BEYIN_V3_SESSION_ID", "PI_SESSION_ID") if harness is None
             else ("CLAUDE_CODE_SESSION_ID", "BEYIN_V3_SESSION_ID"))
    return next((os.environ[name] for name in names if os.environ.get(name)), None)


def env_session(harness=None):
    raw = raw_env_session(harness)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24] if raw else None


def write_log_session(vault, harness, explicit, state=None):
    """The write-log key of this command's session, or None; it never costs the command (#967)."""
    if explicit is not None and not isinstance(explicit, str):
        return None  # receipt validation reports the invalid input
    try:
        from beyin_v3_writelog import session_key
        raw = raw_env_session(harness)
        if explicit and explicit != raw and re.fullmatch(r"[0-9a-f]{24}", explicit):
            return explicit  # the key printed by the hook
        session = explicit or raw
        return session_key(session, vault, state=state, harness=harness) if session else None
    except Exception:
        return None  # e.g. a removed working directory: evidence becomes unknown, the receipt still lands


def writes_source(args):
    """A command that writes a vault source: write-log rows and the Stop edit window follow it."""
    return args.command in SOURCE_WRITE_COMMANDS or (args.command == "observation" and args.action == "approve")


def write_log_client():
    """Only one client identity may attribute a CLI write; nested client identities are ambiguous."""
    clients = [(harness, os.environ[name]) for harness, name in WRITE_LOG_ENV.items() if os.environ.get(name)]
    return clients[0] if len(clients) == 1 else None


def log_session_write(sync, vault=None) -> None:
    """Record each source a CLI write command replaced, per client session, in `write_log` (#771 item 4).

    The engine notes each source at the moment it replaces it, with the hash it checked before
    and the hash it wrote (`SyncEngine.writes`). A row is therefore what the writer knows, not an
    inference from the index: a keyed replay, an unchanged edit or a file the command only
    indexed adds no row. The write the command asked for has kind `cli`; each homepage refresh
    write during the command has kind `refresh`, because it can publish a pending edit of
    someone else. Rows are logged whatever the command's top-level status. No event
    is linked: a reader that needs one matches `after_sha256` with the event snapshots. The
    session is hashed as the hook queue keys it, with the global bridge's project namespace outside
    the vault. With both client IDs set (one client started inside the other's shell) the
    writer is unknown and no row is written. The table holds the hashed session, the client, the
    time, the hashed source path and two content hashes: no path, no text. Bookkeeping cannot
    cost the write itself.
    """
    client = write_log_client()
    writes = [write for write in (sync.writes or ()) if write[1] != write[2]]
    if client is None or not writes:
        return
    harness, session = client
    try:
        _ensure_scripts_path()
        from beyin_v3_writelog import session_key
        session = session_key(session, vault, state=sync.state, harness=harness)
        now, operation = time.time(), uuid.uuid4().hex
        sync.log_writes([(operation, ordinal, session, harness, now, "refresh" if refresh else "cli",
                          hashlib.sha256(source.encode("utf-8")).hexdigest()[:24], before, after)
                         for ordinal, (source, before, after, refresh) in enumerate(writes)])
    except Exception:
        pass


def _is_absolute_cross_platform(raw: str) -> bool:
    """True if a path is absolute on any supported platform (Windows or POSIX)."""
    return bool(re.match(r"^([A-Za-z]:[/\\]|[/\\])", raw))


def _resolve_state_path(pinned: Path) -> Path:
    """Validate a pin even when non-strict realpath suppresses invalid-path errors."""
    if "\0" in str(pinned):
        raise ValueError("embedded null character in state path")
    resolved = Path(pinned).expanduser().resolve()
    try:
        resolved.stat()
    except FileNotFoundError:
        pass  # A valid state directory may not have been created yet.
    return resolved


def _foreign_windows_drive_state(raw: str) -> bool:
    # A drive, a \\server share or %LOCALAPPDATA%. Path("C:/") is spelled "C:" on POSIX.
    return os.name != "nt" and bool(re.match(r"(?:[A-Za-z]:|\\|%\w+%(?:$|[\\/]))", raw))


def _relative_on_posix(pinned: Path) -> bool:
    """A saved state is absolute. On POSIX a Windows path (`E:\\...`, `\\\\server\\...`, `%LOCALAPPDATA%\\...`) is not, and
    would name a folder inside the working directory of whichever command reads it."""
    try:
        return os.name != "nt" and not Path(pinned).expanduser().is_absolute()
    except RuntimeError:  # "~name" of an unknown user
        return True


# Complete standard layouts, rather than a generic /state/ or /local/ suffix.
# A copied vault normally changes its absolute path and therefore its hash.
_CONVENTIONAL_STATE = re.compile(
    r"(?:[A-Za-z]:/Users/[^/]+/AppData/Local|/home/[^/]+/\.local/state|"
    r"/root/\.local/state|/Users/[^/]+/Library/Application Support)/beyin-v3/[0-9a-f]{16}", re.IGNORECASE)


def _other_os_path(raw, windows=None) -> bool:
    """True for a path only the other operating system can open: E:\\Beyin-State here, /mnt/state on Windows."""
    if not isinstance(raw, str):
        return False
    if os.name == "nt" if windows is None else windows:
        return raw.startswith("/") and not PureWindowsPath(raw).is_absolute()
    return PureWindowsPath(raw).is_absolute() and not PurePosixPath(raw).is_absolute()


def resolve_state(vault: Path, pinned: Path) -> Path:
    """Resolve a foreign OS/user's conventional default; preserve custom and local pins."""
    expected = default_state(vault).resolve()
    raw = str(pinned)
    if not raw.strip() or _relative_on_posix(pinned):
        return expected
    if _in_package_container(raw):
        try:
            resolved = _resolve_state_path(pinned)
            if _is_absolute_cross_platform(str(resolved)):
                return resolved
        except (OSError, ValueError, RuntimeError):
            pass
        return expected
    portable = raw.replace("\\", "/")
    conventional = _CONVENTIONAL_STATE.fullmatch(portable)
    local_parent = str(expected.parent).replace("\\", "/").casefold()
    if conventional and portable.rsplit("/", 1)[0].casefold() != local_parent:
        return expected
    try:
        resolved = _resolve_state_path(pinned)
    except (OSError, ValueError, RuntimeError):
        return expected

    if not Path(pinned).expanduser().is_absolute():
        if re.match(r"^[A-Za-z]:[/\\]", raw) or (sys.platform == "win32" and raw.startswith(("/", "\\"))):
            return expected
    return resolved


def _in_package_container(pinned: str) -> bool:
    """True when a pinned path runs through an MSIX package container.

    Reads the string, not the local path flavour: a Windows pin is inspected the
    same way when the tests run on POSIX.
    """
    parts = [part.lower() for part in pinned.replace("\\", "/").split("/") if part]
    return "packages" in parts and "localcache" in parts[parts.index("packages") + 1:]


def _sibling_state_roots(pinned: Path) -> list:
    """Installed state roots for the same vault key on both sides of a package redirect.

    Default roots end in beyin-v3/<vault key>. When %LOCALAPPDATA% is redirected,
    an install run inside the package and one run outside it produce two such
    roots for the same vault, each with its own database. Both are real and
    populated, so neither looks broken on its own. An explicit --state root has
    no key layout and is skipped. Returns an empty list on any lookup error.
    """
    parts = list(pinned.parts)
    lowered = [part.lower() for part in parts]
    if "beyin-v3" not in lowered or lowered.index("beyin-v3") + 2 != len(parts):
        return []
    index = lowered.index("beyin-v3")
    base = parts[:index]
    if "packages" in lowered[:index]:
        base = parts[:lowered.index("packages")]
    if not base:
        return []
    local, key = Path(*base), parts[index + 1]
    candidates = [local / "beyin-v3" / key]
    try:
        packages = local / "Packages"
        if packages.is_dir():
            # Literal path per package, not a glob: a key is never read as a pattern.
            candidates += [entry / "LocalCache" / "Local" / "beyin-v3" / key
                           for entry in sorted(packages.iterdir())]
    except OSError:
        return []
    found, identities = [], []
    for candidate in candidates:
        try:
            if not (candidate / "v3-install.json").is_file():
                continue
            # Inside the package the plain spelling is redirected into the container, so
            # both spellings reach one directory there. Count directories, not strings.
            identity = os.path.normcase(str(candidate.resolve()))
            if identity in identities or any(os.path.samefile(candidate, other) for other in found):
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        found.append(str(candidate))
        identities.append(identity)
    return found


def _listing_refusal(folder):
    """The PermissionError this process gets for the folder's contents, or None; a missing folder is no refusal."""
    try:
        with os.scandir(folder):
            return None
    except PermissionError as exc:
        return exc
    except OSError:
        return None


def state_location(vault: Path, state: Path, windows=None) -> dict:
    """Compare the pinned state root with the one this process actually reads.

    Windows redirects %LOCALAPPDATA% for an MSIX-packaged client into
    Packages/<id>/LocalCache/Local. A pin inside that container is one string and
    two directories for processes in and out of the package, so each side can end
    up holding half the memory. Information only: it writes nothing, makes no
    model call and does not raise the doctor status. A pin that resolves elsewhere
    is only warned about on Windows: a POSIX symlink resolves the same for every
    process, so a relocated state behind one is not a split. The note writer's folder is
    named when this process may not list it (a sandboxed client, #1680): note writes fail there.
    So is the state's markdown-journal, which new notes, tasks and receipts are written through.
    """
    windows = sys.platform == "win32" if windows is None else windows
    report = {"effective_state": str(state),
              "installed_at_effective_state": (state / "v3-install.json").is_file(),
              "pin_status": "absent", "pinned_state": None, "pinned_resolves_here_to": None,
              "pinned_in_package_container": False, "pin_resolves_elsewhere": False,
              "installed_at_pinned_state": None, "sibling_state_roots": [], "warnings": []}
    note_folder = vault / ".beyin-note-write"
    if _listing_refusal(note_folder) is not None:
        report["warnings"].append(
            "note_folder_refused: this process may not open " + str(note_folder) + ", so note writes fail here. "
            "Beyin creates it for the owner's account only and a sandboxed client can run without that access. "
            "Do not widen the permissions: run the write outside the sandbox or in a normal terminal.")
    journal = state / "markdown-journal"
    if _listing_refusal(journal) is not None:
        report["warnings"].append(
            "journal_folder_refused: this process may not open " + str(journal) + ", so note-create, task-create, "
            "task-update, receipt, observation approve and the receipt step of checkpoint fail here. sync runs, but "
            "cannot finish a write left pending there. Do not widen the permissions: run the command outside the "
            "sandbox or in a normal terminal.")
    config = vault / ".beyin-runtime.json"
    pinned = None
    if config.is_file():
        try:  # a BOM is accepted, as by beyin.py and the installer
            data = json.loads(config.read_text(encoding="utf-8-sig"))
            value = data.get("state") if isinstance(data, dict) else None
        except (ValueError, OSError, RecursionError):  # RecursionError: nested past the decoder limit
            value = None
        pinned = value if isinstance(value, str) and value.strip() else None
        report["pin_status"] = "present" if pinned else "unreadable"
    if pinned is None:
        return report
    report["pinned_state"] = pinned
    try:
        local_pin = Path(pinned).expanduser()
        resolved = _resolve_state_path(pinned) if local_pin.is_absolute() else None
    except (OSError, ValueError, RuntimeError):
        report["installed_at_pinned_state"] = False
        report["warnings"].append(
            "invalid_state_path: the pinned state root cannot be resolved on this machine; "
            "the local default is used. Reinstall here to bind lifecycle commands.")
        return report
    if resolved is None:
        report["warnings"].append(
            "pinned_state_not_absolute: the pinned state root is not an absolute path on this "
            "machine. The installer pins an absolute path, so this one was written by another OS "
            "through a synced vault or edited by hand (#249); the installed beyin.py reads this "
            "machine's default state instead. Installation files are per machine and stay out of "
            "the sync; see https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md.")
    elif resolve_state(vault, Path(pinned)) != resolved:
        report['warnings'].append('foreign_default_state: the synced default state belongs to another user or OS; '
                                  'this machine uses its local default. Reinstall here to bind lifecycle commands.')
    # This advisory describes the pin text and does not require a local path.
    report["pinned_in_package_container"] = _in_package_container(pinned)
    if report["pinned_in_package_container"]:
        report["warnings"].append(
            "pinned_in_package_container: the pinned state root runs through an MSIX package "
            "container (Packages\\...\\LocalCache). That path carries the package "
            "identity and goes away when the package is reset or reinstalled under another "
            "identity. Moving the state to a plain local directory is the durable fix; "
            "see https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/UPDATE.md.")
    if resolved is None:
        return report
    same = os.path.normcase(str(resolved)) == os.path.normcase(pinned)
    report.update({"pinned_resolves_here_to": str(resolved), "pin_resolves_elsewhere": not same,
                   "installed_at_pinned_state": (resolved / "v3-install.json").is_file()})
    if report["pin_resolves_elsewhere"] and windows:
        report["warnings"].append(
            "pin_resolves_elsewhere: this process resolves the pinned path to " + str(resolved) +
            ". A process on the other side of an MSIX redirect reads the same string and may "
            "reach a different directory; run doctor inside and outside the package and compare.")
    if not report["installed_at_pinned_state"]:
        report["warnings"].append(
            "pinned_state_empty: no v3-install.json under the pinned state root as this process "
            "reads it. Either the pin names a directory this process cannot see, or the state "
            "was moved without reinstalling with the new --state.")
    if os.path.normcase(str(resolved)) != os.path.normcase(str(state)):
        report["warnings"].append(
            "effective_state_differs: this run reads " + str(state) + " rather than the pinned "
            "root. Pass the pinned --state, or use the installed beyin.py, which reads the pin.")
    report["sibling_state_roots"] = _sibling_state_roots(resolved)
    if len(report["sibling_state_roots"]) > 1:
        report["warnings"].append(
            "state_split: this vault has an installed state root on both sides of the package "
            "redirect (" + ", ".join(report["sibling_state_roots"]) + "). Each one carries its own "
            "database, so which half a session reads depends on whether it runs inside the "
            "package. Keep one and move it out of the container; see https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/UPDATE.md.")
    return report


# Git variables that only say which of the user's own config files to read or how far up to look.
# The receipt probe keeps them: core.autocrlf usually lives in the global or system config.
_DOCTOR_GIT_USER_ENV = frozenset({'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_SYSTEM', 'GIT_CONFIG_NOSYSTEM',
                                  'GIT_CEILING_DIRECTORIES'})


def doctor_git(vault, *args, timeout=2, user_config=False):
    """Run one read-only doctor Git probe in `vault` and return the CompletedProcess (bytes).

    Git comes from the absolute PATH entries only, never from the vault or the current folder
    (on Windows a bare name is searched in the current folder first). The command line turns off
    core.fsmonitor and core.untrackedCache, so an index read runs no program the repository's own
    config names; inherited GIT_* variables cannot redirect the repository, index or config.
    With user_config the user's global and system config stay readable. Raises
    FileNotFoundError when no usable git exists, like a missing program would."""
    _ensure_scripts_path()
    from beyin_v3_devices import find_git
    exe = find_git(vault)
    if not exe:
        raise FileNotFoundError(errno.ENOENT, 'git not found')
    keep = _DOCTOR_GIT_USER_ENV if user_config else frozenset()
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith('GIT_') or key.upper() in keep}
    env.update(GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1',
               GIT_ALLOW_PROTOCOL='', LC_ALL='C')
    if not user_config:
        env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
    if os.name == 'nt':
        env['NoDefaultCurrentDirectoryInExePath'] = '1'
    return subprocess.run([exe, '-c', 'core.fsmonitor=false', '-c', 'core.untrackedCache=false',
                           '-C', str(vault), *args], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def backup_advisory(vault: Path) -> dict:
    """Local configuration hint only; never contacts remotes or asserts a backup exists."""
    report = {'status': 'unknown', 'backup_verified': False, 'remote_configured': False,
              'guide': 'https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/BACKUP.md'}

    def run(*args):
        return doctor_git(vault, *args)

    try:
        inside = run('rev-parse', '--is-inside-work-tree')
        if inside.returncode:
            reason = 'not_git_repository' if b'not a git repository' in inside.stderr.lower() else 'git_error'
            return dict(report, status='unknown' if reason == 'not_git_repository' else 'unavailable', reason=reason)
        if inside.stdout.strip() != b'true':
            return dict(report, reason='not_worktree')
        # Only local config: global remote settings and environment overrides are not vault evidence.
        # Never return remote names, URLs, stderr or exception messages (they can contain secrets).
        remotes = run('config', '--local', '--get-regexp', r'^remote\..*\.url$')
        if remotes.returncode not in (0, 1):
            return dict(report, status='unavailable', reason='git_config_error')
        configured = any(len(line.split(None, 1)) == 2 and line.split(None, 1)[1].strip()
                         for line in remotes.stdout.splitlines())
        return dict(report, status='remote_configured' if configured else 'unknown',
                    remote_configured=bool(configured),
                    reason='remote_not_verified' if configured else 'no_remote_url')
    except (OSError, subprocess.SubprocessError):
        return dict(report, status='unavailable', reason='git_unavailable')


def receipt_line_endings(vault: Path) -> dict:
    """Report whether git can rewrite receipt line endings in this vault (#205).

    With core.autocrlf=true (the Git for Windows default), a pulled receipt can
    be checked out as CRLF. Current receipt identity tolerates newline-only changes;
    pinning receipts/ still avoids byte churn and keeps older clients compatible.
    Read-only, information only; a vault that is not a git work tree reports not_applicable.
    """
    def git(*args):
        done = doctor_git(vault, *args, timeout=10, user_config=True)
        return done.returncode, done.stdout.decode("utf-8", "replace").strip()
    try:
        code, inside = git("rev-parse", "--is-inside-work-tree")
        if code != 0 or inside != "true":
            return {"status": "not_applicable", "reason": "vault is not a git work tree"}
        _, autocrlf = git("config", "--type=bool", "--get", "core.autocrlf")
        if autocrlf != "true":
            return {"status": "ok", "autocrlf": autocrlf or "unset"}
        _, attrs = git("check-attr", "text", "eol", "--", "receipts/x.md")
        found = dict((line.split(": ")[1], line.split(": ")[2]) for line in attrs.splitlines() if line.count(": ") == 2)
        if found.get("text") == "unset" or found.get("eol") == "lf":
            return {"status": "ok", "autocrlf": "true", "receipts_attributes": found}
        return {"status": "warning", "autocrlf": "true", "receipts_attributes": found,
                "warning": "line_endings: core.autocrlf=true and receipts/ is not pinned, so a receipt synced "
                           "from another machine can be checked out as CRLF. Current receipt identity accepts "
                           "newline-only changes; older clients may report collisions. Add 'receipts/** -text' to the "
                           "vault's .gitattributes and check the receipts out again; see https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md."}
    except Exception as exc:  # no git, a hung git or a broken config must never hide the rest of doctor
        return {"status": "unavailable", "error": type(exc).__name__}


def load_engine():
    _ensure_scripts_path()
    adjacent = Path(__file__).resolve().parent / "beyin_v3.py"
    path = adjacent if adjacent != Path(__file__).resolve() and adjacent.exists() else Path(__file__).resolve().parents[1] / "template/.claude/scripts/beyin_v3.py"
    spec = importlib.util.spec_from_file_location("beyin_v3_shared_engine", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Shared V3 engine could not be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _guard_scripts_folder(directory):
    """Put the vault's scripts folder first on sys.path, serving only Beyin's own modules.

    A stray json.py or msvcrt.py there must not replace the standard library, and this vault's
    runtime must win over a Beyin copy elsewhere on the path (a checkout on PYTHONPATH, another
    vault). The import guard is read from the folder by path, so a copy elsewhere on sys.path
    cannot stand in for it. Without the guard (an interrupted update, a rollback) the folder goes
    after the standard library instead."""
    folder = str(directory)
    path = Path(directory) / "beyin_v3_import_guard.py"
    try:
        guard = sys.modules.get("beyin_v3_import_guard")
        known = getattr(guard, "__file__", None)
        if not known or Path(known).resolve() != path.resolve():
            guard = type(sys)("beyin_v3_import_guard")
            guard.__file__ = str(path)  # read by path, never written back as a bytecode cache
            exec(compile(path.read_bytes(), guard.__file__, "exec", dont_inherit=True), guard.__dict__)
        protected = guard.protect(folder) is True
    except Exception:  # an older runtime folder without the guard
        protected = False
    if protected:
        sys.modules["beyin_v3_import_guard"] = guard
        if sys.path[:1] != [folder]:
            sys.path.insert(0, folder)
    elif folder not in sys.path:
        sys.path.append(folder)


def _files():
    """The shared way to write files; the updater's writer when an update stopped before that file."""
    _ensure_scripts_path()
    try:
        import beyin_v3_files
        return beyin_v3_files
    except ImportError:
        from beyin_v3_update import atomic

        def write_file(path, data, *, before_replace=None, **_):
            if before_replace is not None:
                before_replace(path)
            mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
            atomic(path, data)
            path.chmod(mode)
        return argparse.Namespace(write_file=write_file)


def _ensure_scripts_path():
    """Put the runtime scripts directory on sys.path without importing the sync engine.
    Helpers that only need sibling modules (skills, preferences, the advisor client, compaction)
    call this instead of load_sync(). In the source tree the directory must stay first so
    `beyin_v3` resolves to the runtime, never to this CLI file. Installed, this file is
    beyin_v3_cli.py beside the runtime and the folder is in the vault: it serves only Beyin's own
    modules, so a stray json.py or msvcrt.py there never runs, and stays first so this vault's
    runtime wins over a Beyin copy elsewhere on the path."""
    adjacent = Path(__file__).resolve().parent
    if (adjacent / "beyin_v3_sync.py").exists():
        _guard_scripts_folder(adjacent)
        return
    directory = str(Path(__file__).resolve().parents[1] / "template/.claude/scripts")
    if sys.path[:1] != [directory]:
        sys.path.insert(0, directory)


def load_sync():
    _ensure_scripts_path()
    from beyin_v3_sync import SyncEngine
    return SyncEngine


def note_reader(vault, state):
    """note-read's engine: with an initialized index nothing in state is created, chmodded or written (#1679).

    Every other case (no index yet, another vault's binding, a damaged database) goes to the
    ordinary engine, which initializes the runtime or names the problem as before.
    """
    SyncEngine = load_sync()
    from beyin_v3 import MemoryStore
    try:
        return SyncEngine.reader(MemoryStore(state, vault, read_only=True))
    except ValueError:
        return SyncEngine(vault, state)


INDEX_LOCKED_HINT = ("Yerel indeksi şu an başka bir işlem kullanıyor, büyük olasılıkla süren bir eşitleme. Birkaç saniye "
                     "sonra komutu yeniden çalıştır. Sürerse: beyin.py doctor.")
# The tables a listing's read-only open relies on, as MemoryStore creates them.
INDEX_SCHEMA = {"records": ["id", "payload"], "receipts": ["id", "payload"], "metadata": ["key", "value"],
                "events": ["sequence", "event_type", "record_id", "revision", "record"]}


def index_locked(exc):
    """True when SQLite gave up waiting for another process's lock."""
    return isinstance(exc, sqlite3.OperationalError) and (getattr(exc, "sqlite_errorcode", None) or 0) & 0xff == sqlite3.SQLITE_BUSY


def synced_index(store):
    """True for an index with the core schema this version writes and at least one completed sync."""
    with store._connect() as db:
        return (all([row[1] for row in db.execute(f"PRAGMA table_info({table})")] == columns
                    for table, columns in INDEX_SCHEMA.items())
                and db.execute("SELECT 1 FROM metadata WHERE key='last_sync_time'").fetchone() is not None)


class JevProviders:
    """Defer the optional client import until Jev is selected, including after registration."""

    def __iter__(self):
        return iter(jev_client().PROVIDERS)

    def __contains__(self, value):
        return value in jev_client().PROVIDERS

    def __eq__(self, other):
        return jev_client().PROVIDERS == other


JEV_FEATURES = ("context", "review", "answer", "auto_context")
JEV_PROVIDERS = JevProviders()
LAYA_MODELS = ("multilingual", "english")
OPENROUTER_MODEL = re.compile(r"~typesafe/jev-latest|typesafe/jev-[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?(?:-[0-9]{8})?")
GOOGLE_MODEL = re.compile(r"gemini-decision-[0-9]{1,3}(?:-[0-9a-z]{1,32})?")
OPENAI_MODEL = re.compile(r"gpt-[0-9]{1,2}(?:\.[0-9]{1,2})?-luna(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?")


VENDOR_MODEL = re.compile(r"[a-z]{1,16}/[a-z0-9.]{1,8}(?:-[a-z0-9.]{1,8}){0,3}")


class JevModels(tuple):
    """`jev --model` choices: a Laya checkpoint, a Jev model id for OpenRouter, a Gemini Decisions
    model id for Google or a Luna model id for OpenAI. Any other value is refused by argparse as
    before (exit 2), and the message still lists the Laya checkpoints."""

    def __contains__(self, value):
        return tuple.__contains__(self, value) or (isinstance(value, str) and bool(
            OPENROUTER_MODEL.fullmatch(value) or GOOGLE_MODEL.fullmatch(value) or OPENAI_MODEL.fullmatch(value)))


JEV_NOTICE = ("auto_context is on: every turn sends the prompt plus the title and a query-selected passage of up to "
              "600 characters (from any section) of up to 8 candidate internal/public notes to the provider. Private notes are never sent.")
JEV_NOTICE_LAYA = ("auto_context is on: every turn sends the prompt plus the title and a query-selected passage of up to "
                   "600 characters (from any section) of up to 8 candidate internal/public notes to the local Laya server, one request per note. "
                   "Private notes are never sent. Laya is shadow-only: its scores are only logged and never change the context.")
# OpenRouter is used only when saved with --provider openrouter; a missing key never switches providers.
OPENROUTER_NOTICE = ("provider openrouter (chosen with --provider openrouter): the prompt and candidate note titles and "
                     "excerpts go to {endpoint} (OpenRouter Decisions API, alpha), which forwards them to TypeSafe; "
                     "model {model}; key OPENROUTER_API_KEY.")
# Thresholds were measured on one model; status says which answers may change results.
OPENROUTER_CALIBRATION = {
    "measured": "Scores change results only in answers that report model {measured}, the one measured.",
    "checked_per_answer": ("Model {model} can move to another version: scores change results only in answers that "
                           "report model {measured}, the one measured; answers from any other model are logged like shadow."),
    "jev_thresholds_unverified_for_openrouter": ("Model {model} was not measured: its scores are logged like shadow and "
                                                 "never change results. Measured model: {measured}."),
}
# Google is used only when saved with --provider google; a missing key never switches providers.
GOOGLE_NOTICE = ("provider google (chosen with --provider google): the prompt and candidate note titles and "
                 "excerpts go to {endpoint} (Gemini Decisions API, v1beta), model {model}; key GEMINI_API_KEY.")
# Gemini's answer names no model, so the configured model decides which thresholds apply.
GOOGLE_CALIBRATION = {
    "measured": ("Thresholds were measured on {model}. Gemini answers do not name the model that answered; "
                 "check shadow mode on your own notes first."),
    "jev_thresholds_unverified_for_google": ("Model {model} was not measured: its scores are logged like shadow and "
                                             "never change results. Measured models: {measured}."),
}
# OpenAI is used only when saved with --provider openai; a missing key never switches providers.
OPENAI_NOTICE = ("provider openai (chosen with --provider openai): the prompt and candidate note titles and "
                 "excerpts go to {endpoint} (OpenAI Decisions API), model {model}; key OPENAI_API_KEY.")
# OpenAI's answer names its model; no OpenAI model has measured thresholds yet.
OPENAI_CALIBRATION = {
    "checked_per_answer": "Scores change results only in answers that report a measured model: {measured}.",
    "jev_thresholds_unverified_for_openai": ("Model {model} was not measured: its scores are logged like shadow and "
                                             "never change results, even with jev on. Measured models: {measured}."),
}
VERCEL_SAVED_NOTICE = ("provider vercel was saved by 3.29.0 or an older version and works as it did there: it reads "
                       "TYPESAFE_API_KEY and TYPESAFE_BASE_URL (or the saved base_url) and uses api.typesafe.ai when no address "
                       "is set. Choosing it again with --provider vercel needs VERCEL_API_KEY and VERCEL_BASE_URL.")
LAYA_NOTICE = ("provider laya: calls go only to the local laya-serve at {base_url}; start it with LAYA_HOST=127.0.0.1. "
               "Laya is shadow-only: scores are logged for measurement and never change results.")
# Coded refusals that deserve a next step. ASCII Turkish, like the other human lines.
ERROR_HINTS = {
    "laya_shadow_only": ("Laya yalnız gölge modda çalışır: puanları ölçüm için kaydedilir, gördüğün sonucu değiştirmez. "
                         "Laya için: jev shadow --provider laya. Açık mod için: jev on --provider typesafe."),
    "provider_not_chosen": ("jev.json içindeki sağlayıcı adı eski sürümde yalnız bir etiketti, bu servise veri gönderme seçimi "
                            "değildi; Jev seçim yapılana kadar kapalı. Bu servis için: jev shadow --provider <ad>. "
                            "TypeSafe için: jev shadow --provider typesafe."),
    "credential_in_setting": ("Adreste ya da model adında bir anahtar görünüyor; bu değerler jev.json'a yazılır ve durum "
                              "çıktısında görünür. Anahtarı sağlayıcının ortam değişkenine koyun, adresi anahtarsız verin."),
    "google_model_invalid": ("Google modeli bir Gemini Decisions modeli olmalı: gemini-decision-2 (varsayılan, ölçülen), "
                             "gemini-decision-1 (ölçülen) ya da gemini-decision-N[-surum]."),
    "openai_model_invalid": ("OpenAI modeli bir Decisions modeli olmalı: gpt-6-luna (varsayılan, ölçülmedi) "
                             "ya da gpt-N-luna[-YYYY-AA-GG]."),
    "openrouter_model_invalid": ("OpenRouter modeli bir Jev modeli olmalı: typesafe/jev-1.14-20261014 (varsayılan, ölçülen), "
                                 "~typesafe/jev-latest ya da typesafe/jev-X.Y[-YYYYMMDD]."),
}
# A sandboxed client (a workspace-write profile, a restricted Windows token) can run the CLI in the
# vault but not write the runtime state outside it. The hook already answers that case from the
# previous index (2614eab); the CLI names the refusal instead of leaving a bare PermissionError.
STATE_WRITE_REFUSED_HINT = (
    "State klasörü bu istemcide yazılamıyor (sandbox ya da izin); komutun state'e yazan adımı burada "
    "tamamlanamadı. Komutu state klasörüne yazabilen bir istemciden ya da normal bir terminalden yeniden "
    "çalıştır. State konumu: beyin.py doctor -> state_location.")
# Without the folder's contents every check reads "missing" or "damaged" (or raises, before Python 3.14),
# and following that advice would reinstall or delete a healthy state (#1680).
STATE_LISTING_REFUSED_HINT = (
    "Bu istemci state klasörünü listeleyemiyor (sandbox ya da izin); sağlık raporu burada çıkarılamaz. Yeniden "
    "kurmayın, dosya silmeyin, izinleri genişletmeyin; komutu sandbox dışında ya da normal bir terminalde çalıştırın.")
# The hook's permission_refused: "this client may not write here", not a full disk or an I/O error.
STATE_PERMISSION_REFUSALS = frozenset({errno.EPERM, errno.EACCES, errno.EROFS})
# An update or rollback replaces the runtime one file at a time. Until recover finishes an interrupted
# one, a module of one release can import a name the other release's module lacks; the ImportError
# then names the recovery step, in the shape doctor's update check reports it (recovery_status).
RECOVERY_REQUIRED = {"status": "recovery_required", "command": "beyin.py recover"}
RECOVERY_REQUIRED_HINT = (
    "Tamamlanmamış güncelleme veya geri alma var; Beyin dosyaları iki sürüm arasında kalmış olabilir. "
    "Kurtarmak için: beyin.py recover")
# Kept equal to beyin_entry._MISSING_FILES_HINT, which covers what fails before this module runs.
MISSING_FILES_HINT = (
    "Kasadaki .claude/scripts klasöründe Beyin dosyaları eksik. Geri getirmek için resmi paketin kurucusunu "
    "(scripts/install_v3.py) aynı --vault ve --state ile çalıştırın; notlarınıza dokunmaz.")
# The way out for each settings or state file doctor can find damaged. Never a key of the file itself.
DAMAGED_REPAIRS = {
    '.beyin-preferences.json': ('Dosyayı düzeltin ya da yerine bir profil yazın: beyin.py preferences --profile normal '
                                '(eski dosya yanına saklanır). Düzelene kadar otomatik vault bağlamı verilmez.'),
    '.beyin-workspaces.json': 'Dosyayı düzeltin; düzelene kadar beyin.py context çalışmaz.',
    '.beyin-person-template.json': 'Dosyayı düzeltin ya da silin (silinirse varsayılan seed kullanılır).',
    '.beyin-daily-layout.json': 'Dosyayı düzeltin; düzelene kadar daily oturum özeti görünümleri olduğu gibi kalır.',
    '.beyin-parts.json': ('Dosyayı düzeltin. Hangi parçayı kapattığınız okunamadığı için bu dosyanın açıp kapattığı '
                          'hooks/claude, hooks/codex, seed/person-template, seed/companion, jobs/skill-mirror ve '
                          "jobs/receipt-gate bekler. Kişi şablonu ve companion notları ekilmez, skill'ler kökler arasında "
                          'eşitlenmez, kanca kayıtları olduğu gibi korunur, receipt kapısı bekler. Dosyayı silerseniz bu '
                          'dosyadaki kararlar kalkar.'),
    'hook-health.json': ('Bir sonraki kanca çalışması bu dosyayı yeniden yazar; hemen temizlemek için state '
                         'klasöründen silebilirsiniz.'),
    'hook-error.json': ('Başarılı bir sonraki kanca çalışması bu dosyayı kaldırır; hemen temizlemek için state '
                        'klasöründen silebilirsiniz.'),
    'release-preferences.json': ('State klasöründeki dosyayı düzeltin veya bir yedeğe taşıyın. Dosya yokken sürüm bildirimi '
                                 'açıktır; kapalı kalsın istiyorsanız taşıdıktan sonra beyin.py preferences '
                                 '--update-notifications off çalıştırın.'),
    'receipt-gaps.json': 'Bir sonraki beyin.py sync bu dosyayı yeniden yazar; state klasöründen silebilirsiniz.',
    'v3-install.json': ('Kurulum kaydı okunamıyor; dosyayı state klasörünün yedeğinden geri yükleyin. Yedek yoksa dosyayı '
                        'state klasöründen başka bir yere taşıyın ve kasadaki sürümle aynı paketin install_v3.py '
                        'kurucusunu aynı vault ve state ile çalıştırın; notlarınıza dokunmaz. Kurucu kaydı son '
                        'işlemin yedeğinden (last-update.json) geri kurar; o yedek de yoksa sonraki --uninstall '
                        'Beyin dosyalarını yerinde bırakır, elle temizlemeniz gerekir.'),
    'v2-migration.json': ('Dosyayı state klasörünün yedeğinden geri yükleyin; düzelene kadar güncelleme durur ve daily '
                          'oturum özeti görünümleri olduğu gibi kalır, kayıt ve arama çalışır. Yedek yoksa ve kasa '
                          "V2'den geçmediyse dosyayı state klasöründen başka bir yere taşımak yeterlidir."),
    'memory.sqlite3': 'Arama dizini bozuk, notlarınız sağlam. Dizini notlarınızdan yeniden kurmak için: beyin.py sync --full',
}
def python_command():
    """What a person types before beyin.py on this system."""
    if os.name != "nt":
        return "python3"
    import shutil
    return "py -3" if shutil.which("py") else "python"


def refuse_unscanned_copy(state, vault):
    """Before the first scan only the install record names the vault, and the first command that opens the
    index would bind it. A copy of the vault must not take these records over; a renamed vault has
    `update --rebind-state`, or hook-reconcile, which this does not stop."""
    if (Path(state) / "memory.sqlite3").exists() or not (Path(state) / "last-update.json").is_file():
        return
    try:
        _ensure_scripts_path()
        from beyin_v3_managed import installed_vault, same_spelling
    except ImportError:
        return  # deleted by hand: doctor names that, the notes stay readable
    bound = installed_vault(Path(state), Path(vault))
    if bound is not None and bound != str(vault) and not same_spelling(bound, vault):
        raise ValueError("runtime belongs to another vault")


def moved_vault_hint(state, vault):
    """The way out of "runtime belongs to another vault" (#593): both folders and one next step.

    The index names the folder it was built for, and a moved vault still reaches it through the pin.
    While that folder still exists this one may be a copy, and the installer refuses to rebind it."""
    old = None
    try:
        database = Path(state) / "memory.sqlite3"
        db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            row = db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
        finally:
            db.close()
        old = row[0] if row else None
    except (OSError, ValueError, sqlite3.Error):
        try:  # before the first sync there is no index: the install record names the folder
            old = json.loads((Path(state) / "last-update.json").read_text(encoding="utf-8-sig")).get("vault")
        except (OSError, ValueError, AttributeError):
            pass
    stopped = False
    try:  # an unfinished update, rollback or uninstall accepts only the folder it was working on
        journal = json.loads((Path(state) / "update-journal.json").read_text(encoding="utf-8-sig")).get("vault")
        if isinstance(journal, str) and journal != str(vault):
            old, stopped = journal, True
    except (OSError, ValueError, AttributeError):
        pass
    old = old if isinstance(old, str) else None
    vault = Path(vault)
    lines = ["Beyin'in kayıtları başka bir klasör yoluna bağlı.",
             "Eski yol: " + (old or "okunamadı"), "Yeni yol: " + str(vault)]
    rebind = python_command() + " beyin.py update --rebind-state"
    if stopped:
        lines.append("Yarım kalan bir işlem var ve yalnız eski yolda tamamlanabilir. Önce klasöre eski adını ve yerini "
                     "geri verin, sonra o klasörde çalıştırın: " + python_command() + " beyin.py recover")
        lines.append("Klasörü bundan sonra yeniden adlandırırsanız yeni klasörde çalıştırın: " + rebind)
        return "\n".join(lines)
    if old and os.path.lexists(old):
        lines.append("Eski klasör hala duruyor; bu klasör onun kopyası olabilir. Eski klasörde çalışmaya devam edin. "
                     "İkisini de ayrı ayrı kullanmak için: "
                     "https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md")
        lines.append("Eski klasörü artık kullanmıyorsanız başka bir yere taşıyın, sonra bu klasörde çalıştırın: " + rebind)
        return "\n".join(lines)
    same_parent = old and Path(old).parent == vault.parent
    lines.append("En kolay çözüm: " + ('klasöre eski adını geri verin ("' + Path(old).name + '").' if same_parent
                                       else "klasörü eski yerine, eski adıyla geri taşıyın."))
    lines.append("Klasör yeni yolunda kalacaksa bu klasörde çalıştırın: " + rebind)
    return "\n".join(lines)


UNSEARCHED_WALK_LIMIT = 2000  # folders looked at for the names below, so an empty search stays quick


def unsearched_folders(vault):
    """What the built-in privacy name filter keeps out of the index: (top-level names, how many deeper).

    The rule of the sync scan (beyin_v3_source_paths.scan_skips_dir), asked about names only: no note
    is opened. Doctor and search answers reach agents, so a deeper folder is counted, never named: its
    path can say what the private part of a project is about."""
    _ensure_scripts_path()
    from beyin_v3 import sensitive_excluded
    from beyin_v3_source_paths import EXCLUDED_DIRS
    top, deeper, stack, visited = [], 0, [str(vault)], 0
    while stack and visited < UNSEARCHED_WALK_LIMIT:
        directory = stack.pop(0)
        at_root, visited = not visited, visited + 1
        try:
            with os.scandir(directory) as listing:
                entries = [entry for entry in listing if entry.is_dir(follow_symlinks=False) or entry.name == ".git"]
        except OSError:
            continue
        if not at_root and any(entry.name == ".git" for entry in entries):
            continue  # another repository: the scan does not enter it either
        for entry in sorted(entries, key=lambda entry: entry.name):
            if entry.name.startswith(".") or entry.name.casefold() in EXCLUDED_DIRS:
                continue
            if not sensitive_excluded(entry.name):
                stack.append(entry.path)
            elif at_root:
                top.append(entry.name)
            else:
                deeper += 1
    return top, deeper


def unsearched_text(folders, deeper, limit=5):
    """The folders as one phrase: `Finans, Müşteriler ve 2 alt klasör`."""
    named = ", ".join(folders[:limit]) + (" ve " + str(len(folders) - limit) + " klasör daha" if len(folders) > limit else "")
    below = str(deeper) + " alt klasör" + ("" if named else " (adı Müşteriler, Finans, Gizli ya da Şifre gibi olanlar)")
    return (named + " ve " + below if named else below) if deeper else named


def unsearched_hint(folders, deeper):
    """One line for an empty search: what was not searched and what changes that."""
    return ("Aranmayan klasörler: " + unsearched_text(folders, deeper) + ". Adları yerleşik gizlilik süzgecine takılıyor; "
            "içlerindeki notlar aranmaz ve hatırlanmaz. Not başka bir klasöre taşınırsa ya da klasörün adı değişirse aranır; "
            "karar sizin.")


# How a state folder this client may not write to shows in a context answer (source_sync.reason).
STATE_NOT_WRITABLE_CONTEXT = ("Bu ortamda Beyin'in kayıt klasörüne yazılamıyor (sandbox ya da izin). Arama son okunan "
                              "notlarla yapıldı; o zamandan beri değişen notlar eksik olabilir.")


def state_writable(state):
    """False when this client may not write the state folder or its index. Asks the system, writes nothing.

    True also means "no refusal seen": Windows folders and some Linux sandboxes answer only a real write."""
    try:
        return all(os.access(path, os.W_OK) for path in (Path(state), Path(state) / "memory.sqlite3") if path.exists())
    except OSError:
        return True


# Row of the index's metadata table: the privacy counts of the last `sync` a person ran.
PRIVACY_SYNC_ROW = "last_cli_sync_privacy"


def privacy_counts(warnings):
    """How many notes a sync named for their privacy fields: all of them, and those that stay open."""
    named = [w for w in warnings or [] if isinstance(w, dict) and w.get("kind") == "privacy_frontmatter"]
    return {"privacy_frontmatter_count": len(named),
            "privacy_open_count": sum("does not keep this note private" in str(w.get("reason")) for w in named)}


def remember_privacy_counts(store, warnings):
    """Keep the counts of a manual sync for doctor, which otherwise knows only the hook's. Never the names."""
    try:
        with store._connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",
                       (PRIVACY_SYNC_ROW, json.dumps(dict(privacy_counts(warnings), at=time.time()))))
    except sqlite3.Error:
        pass  # derived: the sync itself has succeeded, and the next one writes the row again


def privacy_records(records, companion=None):
    """(private notes, sources marked against sending only) of the indexed records.

    `remote_allowed: false` or a restricting `sensitivity` keeps a note from the parts that send text
    out (Jev, the web bridge, dream research), not from the AI client. Records Beyin itself writes with that mark (chat traces, homepages, the decision ledger
    in the companion folder) are its own design, not a person's wish to hide a note."""
    from beyin_v3 import effective_visibility
    private, remote_only = 0, []
    for record in records:
        if not isinstance(record, dict):
            continue
        if effective_visibility(record) == "private":
            private += 1
            continue
        closed = (record.get("remote_allowed", True) is not True
                  or record.get("sensitivity", "internal") not in ("public", "internal", "normal"))
        source = record.get("source")
        if (closed and isinstance(source, str) and not record.get("chat_trace") and record.get("workspace_homepage") is not True
                and not (companion and source.startswith(companion + "/"))):
            remote_only.append(source)
    return private, sorted(remote_only)


def companion_name(vault):
    try:
        from beyin_v3_companion import directory
        found = directory(vault)
        return found.name if found is not None else None
    except Exception:  # a naming detail of one information line
        return None


def remote_only_sources(store, vault):
    """privacy_records()'s second half without decoding every record of a large index."""
    with store._connect() as db:
        rows = db.execute("SELECT payload FROM records WHERE payload LIKE '%\"remote\\_allowed\"%' ESCAPE '\\' "
                          "OR payload LIKE '%\"sensitivity\"%'").fetchall()
    return privacy_records([json.loads(row[0]) for row in rows], companion_name(vault))[1]


def sync_blocked(message):
    """The error of a read stopped by a source conflict, with the step that names the files.

    No path here: this answer reaches agents, and the conflict may be about a private note."""
    exc = RuntimeError(message)
    exc.beyin_hint = ("Notlarda bir çakışma var; bu düzelene kadar arama durur. Hangi dosyalar olduğunu ve ne yapacağınızı "
                      "görmek için: " + python_command() + " beyin.py sync --human")
    return exc


def skill_backups(vault):
    """Every parked skill copy beside the three skill roots, vault-relative."""
    found = set()
    for root in (".agents", ".claude", ".kiro"):
        try:
            found.update(root + "/.skill-backups/" + name for name in os.listdir(vault / root / ".skill-backups")
                         if name.startswith(".v3-backup-"))
        except OSError:
            pass
    return found


def skill_overwrites(vault, before, present, relocated=()):
    """What a skill sync replaced: the copy, the folder its new content came from and the old copy.

    sync_skills parks each replaced folder as <root>/.skill-backups/.v3-backup-<name>-<32 hex>; a
    backup that was not there before is therefore one overwritten copy. `present` holds the real
    skill folders seen before the sync, the only possible sources."""
    made = {}
    for backup in sorted(skill_backups(vault) - before):
        root, _, parked = backup.split("/")
        match = re.fullmatch(r"\.v3-backup-(.+)-[0-9a-f]{32}", parked)
        if match and parked not in relocated:
            made.setdefault(match[1], []).append((root + "/skills/" + match[1], backup))
    rows = []
    for name, copies in sorted(made.items()):
        replaced = {copy for copy, _ in copies}
        source = next((root + "/skills/" + name for root in (".agents", ".claude", ".kiro")
                       if root + "/skills/" + name in present and root + "/skills/" + name not in replaced), None)
        rows += [{"skill": name, "copy": copy, "source": source, "backup": backup} for copy, backup in copies]
    return rows


def skill_folders(vault):
    """The real (not linked) skill folders of the three roots, vault-relative."""
    found = set()
    for root in (".agents", ".claude", ".kiro"):
        try:
            with os.scandir(vault / root / "skills") as entries:
                found.update(root + "/skills/" + entry.name for entry in entries if entry.is_dir(follow_symlinks=False))
        except OSError:
            pass
    return found


GIT_CONFLICT_REPAIR = ('Dosyada git çakışma işaretleri var: iki sürümü birleştirip <<<<<<<, ======= ve >>>>>>> '
                       'satırlarını kaldırın. ')


def _has_conflict_markers(path):
    """True when a small regular file holds git merge-conflict lines. Never follows a link or opens a pipe."""
    import stat
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1 << 20:
            return False
        with open(path, 'rb') as handle:
            return re.search(rb'^(<{7}|>{7})(?: |\r?$)', handle.read(1 << 20), re.M) is not None
    except OSError:
        return False


def damaged_entry(name, location, exc, path=None):
    """One doctor item for a damaged file: its name, the reader's message (a parse position, never
    the file's content) and the repair step."""
    reason = type(exc).__name__ + ': ' + str(exc)
    if isinstance(exc, RecursionError):
        reason = 'RecursionError: ' + name + ' is not valid JSON: nesting is too deep'
    elif name == '.beyin-workspaces.json' and not str(exc).startswith(('invalid workspace registry', name)):
        reason = type(exc).__name__ + ': a workspace entry has a field of the wrong type'  # no entry names
    repair = DAMAGED_REPAIRS[name]
    if path is not None and _has_conflict_markers(path):
        repair = GIT_CONFLICT_REPAIR + repair
    return {'file': name, 'location': location, 'reason': reason[:240], 'repair': repair}


def doctor_state_json(path, damaged):
    """A state JSON object for doctor, or None when absent. A damaged one is added to damaged."""
    try:
        if not os.path.lexists(path):
            return None
        value = json.loads(Path(path).read_bytes().decode('utf-8-sig'))
        if not isinstance(value, dict):
            raise ValueError('expected a JSON object, found ' + type(value).__name__)
        return value
    except (OSError, ValueError, RecursionError) as exc:
        damaged.append(damaged_entry(Path(path).name, 'state', exc))
        return None


def damaged_index(state):
    """True when SQLite itself finds memory.sqlite3 damaged. Only called after a DatabaseError, so
    a healthy index never pays for the check (sync --full does); a busy or locked one is not reported as damaged."""
    database = Path(state) / 'memory.sqlite3'
    try:
        if database.is_symlink() or not database.is_file():
            return False
        db = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
        try:
            row = db.execute('PRAGMA quick_check(1)').fetchone()
        finally:
            db.close()
        return not row or row[0] != 'ok'
    except sqlite3.DatabaseError as exc:
        return type(exc) is sqlite3.DatabaseError
    except (OSError, ValueError):
        return False


def set_index_aside(state, vault):
    """Give a damaged index another name, so that the sync somebody asked for builds a new one from the notes.

    Returns that name, or None when another sync was faster. The index alone remembers which folders an
    unreadable exclusion list kept out, so it stays until that list is readable again."""
    replace_file = getattr(_files(), "replace_file", None)
    if replace_file is None:
        raise OSError("an update stopped halfway")  # `recover` comes first
    from beyin_v3_index import exclusions
    state = Path(state)
    report = exclusions(state, vault)[1] or {}
    if report.get("error"):
        raise ValueError("Arama dizini bozuk, dışarıda tuttuğunuz klasörlerin listesi de okunamıyor (" + str(report["error"]) +
                         "). O klasörler aramaya karışmasın diye dizin yeniden kurulmadı. Kayıt klasöründeki index.json ya da "
                         "index-root.json dosyasını düzeltin, sonra: beyin.py sync --full")
    try:
        owner = json.loads((state / "last-update.json").read_text(encoding="utf-8-sig")).get("vault")
        if isinstance(owner, str) and not (owner == str(vault) or Path(owner).samefile(vault)):
            raise OSError("runtime belongs to another vault")
    except (ValueError, AttributeError, FileNotFoundError):
        pass
    lock = sqlite3.connect(state / "update-lock.sqlite3", timeout=30)
    try:
        lock.execute("BEGIN IMMEDIATE")  # an update holds the same lock
        if not damaged_index(state):
            return None
        name, number = "memory.sqlite3.bozuk", 1
        while (state / name).exists():
            number += 1
            name = "memory.sqlite3.bozuk-" + str(number)
        for suffix in ("-journal", "-wal", "-shm", ""):  # the index last: a new one must never meet an old journal
            if (state / ("memory.sqlite3" + suffix)).exists():
                replace_file(state / ("memory.sqlite3" + suffix), state / (name + suffix))
        return name
    finally:
        lock.close()


def _at_or_around(path, root):
    """True when path is root, lies under it, or is a parent the runtime creates on the way to it."""
    try:
        candidate = os.path.normcase(os.path.abspath(os.fspath(path)))
        root = os.path.normcase(os.path.abspath(os.fspath(root)))
        common = os.path.commonpath([candidate, root])
    except (TypeError, ValueError):  # no path, or two Windows drives
        return False
    return common in (candidate, root)


def state_write_refused(exc, state):
    """True when a write to the runtime state was refused for lack of permission.

    The refusals are the hook's (EPERM, EACCES, EROFS; WinError 5 or 19, which a win32 wrapper
    can raise with errno unset), counted only on a path at or under the state folder or on a
    parent created for it: a refused vault note is not a state problem. SQLite reports a
    read-only database without a path; every database this CLI opens for writing is in state.
    """
    # Not imported here: a command that never loaded sqlite3 cannot have raised its error.
    sqlite = sys.modules.get("sqlite3")
    if sqlite is not None and isinstance(exc, sqlite.OperationalError):
        return getattr(exc, "sqlite_errorcode", None) in (sqlite.SQLITE_READONLY, sqlite.SQLITE_READONLY_DIRECTORY)
    if not isinstance(exc, OSError):
        return False
    if getattr(exc, "winerror", None) not in (5, 19) and exc.errno not in STATE_PERMISSION_REFUSALS:
        return False
    names = [name for name in (exc.filename, getattr(exc, "filename2", None)) if name is not None]
    if any(str(name).endswith((".json", ".jsonl", ".sqlite3")) and os.path.isdir(name) for name in names):
        return False  # a folder where a file belongs: Windows refuses that with the same code, explain_file names it
    return any(_at_or_around(name, state) for name in names)


def jev_client():
    _ensure_scripts_path()
    import beyin_v3_jev_client as client
    return client


def jev_status(state: Path):
    """Doctor path: with no config and no kill switch the optional client is not imported."""
    if (not (state / "jev.json").exists() and not (state / "jev.disabled").exists()
            and os.environ.get("BEYIN_JEV_DISABLE") is None):
        return {"mode": "off", "configured": False}
    return jev_client().status(state)


def jev_remote_policy(vault):
    """.beyin-remote.json for jev status and doctor: absent, its paths, or error (no remote request)."""
    _ensure_scripts_path()
    from beyin_v3_jev import remote_policy_status
    return remote_policy_status(vault)


def jev_context_mode(vault):
    """The vault's context_mode for the Jev notice only. Jev status and its off switch never depend on a
    valid preferences file: a malformed or newer file (a key this version does not know) gives no notice."""
    try:
        import beyin_v3_preferences as preferences
        return preferences.read(vault).get("context_mode")
    except (ValueError, OSError):
        return None


def jev_advice(result):
    provider = result.get("provider")
    laya = provider == "laya"
    if provider == "vercel" and "vercel" not in result:
        # Saved before Vercel had its own variables: the client reads the TypeSafe ones, as then.
        result["key_variable"] = jev_client().key_variable("typesafe")
        if result.get("mode") != "off":
            result["provider_notice"] = VERCEL_SAVED_NOTICE
    if result.get("automatic_model_calls"):
        result["notice"] = JEV_NOTICE_LAYA if laya else JEV_NOTICE
        if result.get("context_mode") and result.get("context_mode") != "turn":
            result["context_mode_notice"] = (
                f"Automatic context requires context_mode 'turn', but current mode is '{result['context_mode']}'. "
                "Enable with: beyin.py preferences --context-mode turn"
            )
    if laya:
        result["provider_notice"] = LAYA_NOTICE.format(base_url=result.get("laya", {}).get("base_url", "?"))
    elif result.get("mode") != "off" and not result.get("key_present"):
        key = result.get("key_variable") or jev_client().key_variable(provider or "typesafe")
        result["warning"] = f"{key} is not set; calls degrade to local results."
    block = result.get(provider)
    if provider == "vercel" and isinstance(block, dict) and not block.get("endpoint"):
        if block.get("missing"):
            result["warning"] = (f"Missing or not usable: {', '.join(block['missing'])}. Nothing is sent: "
                                 "Vercel needs VERCEL_API_KEY and VERCEL_BASE_URL together.")
    elif not laya and isinstance(block, dict):
        notice, calibration = {
            "openrouter": (OPENROUTER_NOTICE, OPENROUTER_CALIBRATION),
            "google": (GOOGLE_NOTICE, GOOGLE_CALIBRATION),
            "openai": (OPENAI_NOTICE, OPENAI_CALIBRATION),
        }.get(provider, (None, {}))
        endpoint, model = block.get("endpoint", "?"), block.get("model", "?")
        if notice:
            result["provider_notice"] = notice.format(endpoint=endpoint, model=model)
        else:
            result["provider_notice"] = (
                f"provider {provider} (chosen with --provider {provider}): the prompt and candidate note titles "
                f"and excerpts go to {endpoint}, model {model}.")
        template = calibration.get(result.get("calibration"))
        if template:
            measured = block.get("measured_model") or ", ".join(block.get("measured_models", [])) or "none"
            result["calibration_notice"] = template.format(model=model, measured=measured)
        elif result.get("auto_context_applied") is False:
            result["calibration_notice"] = (
                "Unmeasured model: scores are logged like shadow and never change results, even with jev on.")
    return result


def jev_audit_config(state: Path, mode: str, include_scores: bool, no_include_scores: bool,
                     include_topical: bool, no_include_topical: bool) -> dict:
    """Configure auto_context per-note audit logging (machine-local, opt-in)."""
    _ensure_scripts_path()
    import beyin_v3_jev as jev
    cfg = jev.load_audit_config(state)
    if mode == "status":
        return {"audit": cfg, "path": str(jev._audit_config_path(state)), "log_path": str(jev._audit_log_path(state))}
    if mode == "on":
        cfg["enabled"] = True
    elif mode == "off":
        cfg["enabled"] = False
    if include_scores:
        cfg["include_scores"] = True
    if no_include_scores:
        cfg["include_scores"] = False
    if include_topical:
        cfg["include_topical"] = True
    if no_include_topical:
        cfg["include_topical"] = False
    jev.save_audit_config(state, cfg)
    return {"audit": cfg, "path": str(jev._audit_config_path(state)), "log_path": str(jev._audit_log_path(state))}


HOOK_FILES = (".claude/settings.local.json", ".codex/hooks.json", ".agents/hooks.json",
              ".kiro/hooks/beyin-v3.json")
ADAPTER_FILES = (
    (".claude/hermes-plugin/__init__.py", "beyin_v3_hermes.py"),
    (".opencode/plugins/beyin-v3.js", "beyin_v3_opencode.py"),
    (".omp/hooks/pre/beyin-v3.ts", "beyin_v3_omp.py"),
    (".pi/extensions/beyin-v3.ts", "beyin_v3_pi.py"),
)


# Fixed machine-local installation paths only, not all managed files/user scripts.
MACHINE_LOCAL_FILES = tuple(sorted(set(HOOK_FILES + (
    '.beyin-runtime.json', 'Beyni Guncelle.cmd', 'Beyni Güncelle.command',
    'Beyni Güncelle.sh', 'Beyni Güncelle.desktop',
    '.codex/config.toml', '.claude/hermes-plugin/__init__.py',
    '.opencode/plugins/beyin-v3.js', '.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts',
    '.claude/scripts/compile.py', '.claude/scripts/flush.py',
) + tuple('.claude/hooks/' + name + suffix
          for name in ('session-start', 'session-end', 'pre-compact', 'prompt-counter')
          for suffix in ('.sh', '.ps1')))))


def tracked_machine_files(vault: Path) -> dict:
    """Advisory only: query the local Git index, never source contents, remotes or Git writes.

    Sparse checkouts/indexes are explicitly unavailable rather than expanded (which
    could lazily fetch objects). Fixed literals exclude same-name directory children.
    Each command has a two-second timeout; no raw Git stderr reaches the report.
    """
    report = {'status': 'ok', 'tracked': [], 'coverage': 'fixed_machine_local_installation_paths'}

    def run(*args):
        return doctor_git(vault, *args)

    try:
        inside = run('rev-parse', '--is-inside-work-tree')
        if inside.returncode:
            reason = ('not_git_repository' if b'not a git repository' in inside.stderr.lower() else 'git_error')
            return dict(report, status='skipped' if reason == 'not_git_repository' else 'unavailable', reason=reason)
        if inside.stdout.strip() != b'true':
            return dict(report, status='skipped', reason='not_worktree')
        # Checking both flags also covers an index awaiting sparse expansion after a
        # configuration change. --bool produces only a bounded boolean, not config text.
        for key in ('core.sparseCheckout', 'index.sparse'):
            sparse = run('config', '--bool', '--get', key)
            if sparse.returncode not in (0, 1):
                return dict(report, status='unavailable', reason='git_config_error')
            if sparse.returncode == 0 and sparse.stdout.strip() != b'false':
                return dict(report, status='unavailable', reason='sparse_checkout_or_index')
        pathspecs = [':(literal)' + name for name in MACHINE_LOCAL_FILES]
        pathspecs += [':(exclude,glob)' + name + '/**' for name in MACHINE_LOCAL_FILES]
        indexed = run('ls-files', '--cached', '--sparse', '-z', '--', *pathspecs)
        if indexed.returncode:
            return dict(report, status='unavailable', reason='git_index_error')
        # Output has only fixed paths (at most three conflict stages per path).
        limit = 3 * sum(len(name.encode('utf-8')) + 1 for name in MACHINE_LOCAL_FILES)
        if len(indexed.stdout) > limit:
            return dict(report, status='unavailable', reason='unexpected_index_output')
        names = {name.decode('utf-8') for name in indexed.stdout.split(b'\0') if name}
        if not names.issubset(MACHINE_LOCAL_FILES):
            return dict(report, status='unavailable', reason='unexpected_index_output')
        return dict(report, status='warning' if names else 'ok', tracked=sorted(names))
    except FileNotFoundError:
        return dict(report, status='skipped', reason='git_unavailable')
    except subprocess.TimeoutExpired:
        return dict(report, status='unavailable', reason='git_timeout')
    except (OSError, UnicodeError, ValueError):
        return dict(report, status='unavailable', reason='git_error')


def _hook_arguments(command: str) -> list:
    from beyin_v3_bridge import hook_arguments
    return hook_arguments(command)


def _adapter_embedded_paths(name: str, text: str) -> list:
    """Extract installer-pinned VAULT and PYTHON string literals from managed adapter files."""
    import ast
    found = []
    if name == ".claude/hermes-plugin/__init__.py":
        match = re.search(
            r"VAULT\s*=\s*Path\(os\.environ\.get\('BEYIN_VAULT'\)\s+or\s+((?:'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"))\)",
            text,
        )
        if match:
            try:
                value = ast.literal_eval(match.group(1))
                if isinstance(value, str):
                    found.append(("adapter_vault", "vault", value))
            except (SyntaxError, ValueError):
                pass
        return found
    for event, kind, pattern in (
        ("adapter_python", "python", r'const\s+PYTHON\s*=\s*process\.env\.BEYIN_PYTHON\s*\|\|\s*("(?:\\.|[^"\\])*")'),
        ("adapter_vault", "vault", r'const\s+VAULT\s*=\s*(?:process\.env\.BEYIN_VAULT\s*\|\|\s*)?("(?:\\.|[^"\\])*")'),
    ):
        match = re.search(pattern, text)
        if match:
            try:
                value = json.loads(match.group(1))
                if isinstance(value, str):
                    found.append((event, kind, value))
            except ValueError:
                pass
    return found


def _load_script_module(filename: str, module_name: str):
    # Use the planner shipped alongside this CLI or installer, including when reconciling a moved vault.
    candidate = Path(__file__).resolve().parent / filename
    if not candidate.is_file():
        candidate = Path(__file__).resolve().parents[1] / "template/.claude/scripts" / filename
    if not candidate.is_file():
        return None
    spec = importlib.util.spec_from_file_location(module_name, candidate)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _windows_side_hook(command) -> bool:
    """True off Windows for a commandWindows whose runner is a Windows path.

    This machine never runs it and cannot tell whether it still works there."""
    return os.name != "nt" and isinstance(command, str) and any(
        argument.replace("\\", "/").endswith("/beyin_v3_hook.py") and _other_os_path(argument)
        for argument in _hook_arguments(command))


def hook_paths(vault: Path, state: Path | None = None, *, limit: int | None = 20) -> dict:
    """Read-only (#204): hook commands that still name another install location.

    A vault moved to another account or machine together with its hook files keeps commands
    such as C:\\Users\\<old>\\...\\beyin_v3_hook.py; every lifecycle hook then fails with a
    generic error. With a state, a hook bound to another state folder is stale too: beyin.py and the
    hooks would read and write two different states. Reads only managed hook files; never writes and
    never walks the vault."""
    _ensure_scripts_path()  # The source installer also calls hook_reconcile directly.
    stale, checked = [], 0
    try:
        here = vault.resolve()
    except OSError:
        here = vault
    from beyin_v3_parts import unmanaged_hooks
    skipped = unmanaged_hooks(vault)
    for name in HOOK_FILES:
        if name in skipped:
            continue
        path = vault / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))  # a BOM is valid, as for the installer
        except (OSError, ValueError, UnicodeError):
            stale.append({"file": name, "reason": "unreadable"})
            continue
        if not isinstance(data, dict):
            error = ValueError(name + " must hold a JSON object")
            error.beyin_file = str(path)
            raise error
        handlers = []
        if name == ".kiro/hooks/beyin-v3.json":
            for item in data.get("hooks", []) if isinstance(data.get("hooks"), list) else ():
                if isinstance(item, dict) and isinstance(item.get("action"), dict):
                    command = item["action"].get("command")
                    if isinstance(command, str):
                        handlers.append((item.get("trigger", ""), command))
        else:
            events = data.get("beyin-v3", {}) if name == ".agents/hooks.json" else data.get("hooks", {})
            for event, groups in (events.items() if isinstance(events, dict) else ()):
                for group in groups if isinstance(groups, list) else ():
                    if not isinstance(group, dict):
                        continue
                    grouped = group.get("hooks", [group])
                    for handler in grouped if isinstance(grouped, list) else ():
                        for field in ("command", "commandWindows"):  # Codex runs commandWindows on Windows
                            if isinstance(handler, dict) and isinstance(handler.get(field), str):
                                if field == "commandWindows" and _windows_side_hook(handler[field]):
                                    continue  # a shared vault's Windows side (#1768)
                                handlers.append((event, handler[field]))
        for event, command in handlers:
            arguments = _hook_arguments(command)
            expected = "/beyin_v3_kiro.py" if name == ".kiro/hooks/beyin-v3.json" else "/beyin_v3_hook.py"
            script = next((a for a in arguments if a.replace("\\", "/").endswith(expected)), None)
            if script is None:
                continue
            checked += 1
            reasons = []
            if not Path(script).is_file():
                reasons.append(("hook_script_missing", script))
            if "--vault" in arguments[:-1]:
                bound = arguments[arguments.index("--vault") + 1]
                try:
                    same = Path(bound).resolve() == here
                except OSError:
                    same = False
                if not same:
                    reasons.append(("other_vault", bound))
            bound = None  # read as the hook's argparse does: "--state X" or "--state=X", the last one wins
            for index, argument in enumerate(arguments):
                if argument == "--state" and index + 1 < len(arguments):
                    bound = arguments[index + 1]
                elif argument.startswith("--state="):
                    bound = argument[len("--state="):]
            if state is not None and bound is not None:
                try:
                    same = Path(bound).resolve() == Path(state).resolve()
                except OSError:
                    same = False
                if not same:
                    reasons.append(("other_state", bound))
            if arguments and Path(arguments[0]).is_absolute() and not Path(arguments[0]).exists():
                reasons.append(("python_missing", arguments[0]))
            for reason, value in reasons:
                entry = {"file": name, "event": event, "reason": reason, "path": value}
                if entry not in stale:
                    stale.append(entry)
    adapters_checked = 0
    for name, _ in ADAPTER_FILES:
        path = vault / name
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            stale.append({"file": name, "reason": "unreadable"})
            continue
        embedded = _adapter_embedded_paths(name, text)
        if not embedded:
            continue
        adapters_checked += 1
        for event, kind, value in embedded:
            if kind == "vault":
                try:
                    same = Path(value).resolve() == here
                except OSError:
                    same = False
                if not same:
                    entry = {"file": name, "event": event, "reason": "other_vault", "path": value}
                    if entry not in stale:
                        stale.append(entry)
            elif kind == "python":
                if Path(value).is_absolute() and not Path(value).exists():
                    entry = {"file": name, "event": event, "reason": "python_missing", "path": value}
                    if entry not in stale:
                        stale.append(entry)
    if not checked and not adapters_checked and not stale:
        return {"status": "not_installed", "checked": 0}
    result = {"status": "stale" if stale else "ok", "checked": checked}
    if adapters_checked:
        result["adapters_checked"] = adapters_checked
    if stale:
        all_stale_files = sorted({item["file"] for item in stale})
        if limit is not None and len(stale) > limit:
            # Keep at least one entry per affected file within the bounded preview so later
            # hook files (.agents, .kiro) and adapters are never hidden behind earlier ones.
            selected, seen_files = [], set()
            for item in stale:
                if item["file"] not in seen_files:
                    selected.append(item)
                    seen_files.add(item["file"])
                    if len(selected) == limit:
                        break
            if len(selected) < limit:
                for item in stale:
                    if item not in selected:
                        selected.append(item)
                        if len(selected) == limit:
                            break
            result["stale"] = selected
        else:
            result["stale"] = stale
        result["stale_files"] = all_stale_files
        result["files"] = all_stale_files
        result["hint"] = ("Hook commands point to another install location (vault moved, or hook files synced "
                          "from another machine). Run the installer again on this machine with this vault; if the "
                          "vault moved from another account or folder, pass the old state folder (or a copy) with "
                          "--state, and --rebind-state when the installer asks for it. Keep hook files out of sync: "
                          "https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md")
    return result


def global_bridge_paths(vault: Path, state: Path) -> dict | None:
    _ensure_scripts_path()
    from beyin_v3_bridge import global_bridge_paths as inspect
    return inspect(vault, state)


def antigravity_pointer(state: Path, vault: Path | None = None) -> dict | None:
    _ensure_scripts_path()
    from beyin_v3_bridge import antigravity_pointer as inspect
    return inspect(state, vault=vault)


def _hook_commands(argv, guard=False):
    """Build POSIX and Windows command strings for hook invocations, the same as install_v3.commands."""
    import shlex
    if any(any(c in str(value) for c in "\n\r\x00") for value in argv):
        raise ValueError("Newlines or NUL in command paths are unsupported")
    portable_argv = [str(value).replace("\\", "/") if os.name == "nt" else str(value) for value in argv]
    posix = shlex.join(portable_argv)
    if guard:
        posix = "test -f " + shlex.quote(portable_argv[1]) + " && exec " + posix + " ; exit 0"
    # PowerShell recognizes typographic single quotes as delimiters too.
    quote_map = str.maketrans({quote: quote * 2 for quote in "'‘’‚‛"})
    script = "& " + " ".join("'" + str(value).translate(quote_map) + "'" for value in argv)
    script += "; exit $LASTEXITCODE"
    if guard:
        # Not Test-Path: a cmdlet loads its module first, and this runs before every message.
        script = "if (-not [IO.File]::Exists('" + str(argv[1]).translate(quote_map) + "')) { exit 0 }; " + script
    encoded = base64.b64encode(script.encode("utf-16le")).decode()
    launcher = "powershell.exe"
    if os.name == "nt":
        windows_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
        launcher_path = str(Path(windows_root) / "System32/WindowsPowerShell/v1.0/powershell.exe").replace("\\", "/")
        launcher = subprocess.list2cmdline([launcher_path])
    windows = launcher + " -NoProfile -NonInteractive -EncodedCommand " + encoded
    return posix, windows


def _local_hook_file(root, path):
    root = root.resolve()
    path.relative_to(root)
    cursor = path
    while cursor != root:
        if cursor.is_symlink():
            error = ValueError('hook configuration paths must not be symlinks')
            error.beyin_file = str(cursor)
            raise error
        cursor = cursor.parent
    return path


def _backup_hook_file(path, raw):
    # Existing backups are user data too. Exclusive creation preserves all prior copies.
    # The copy can hold the env block of settings.local.json: owner-only whatever the umask,
    # and numbered copies keep the .bak suffix so the vault's ignore rules still cover them.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    index = 0
    while True:
        backup = path.with_name(path.name + ('.' + str(index) if index else '') + '.bak')
        try:
            fd = os.open(backup, flags, 0o600)
        except FileExistsError:
            index += 1
            continue
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(raw); out.flush(); os.fsync(out.fileno())
        except BaseException:
            backup.unlink(missing_ok=True)
            raise
        return backup


def _write_unchanged(path, original, data, message):
    def look(_):
        if path.read_bytes() != original:
            raise RuntimeError(message)
    _files().write_file(path, data, before_replace=look)


def _write_hook_json(path, data):
    _files().write_file(path, _hook_json(data))


def _hook_json(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def lost_hook_entries(vault: Path, state: Path, lifecycle: dict) -> dict:
    """beyin_v3_managed.lost_registrations_in with this machine's install record and .beyin-parts.json.

    Only for a client that ran here: whoever never opened Codex does not miss its hooks."""
    _ensure_scripts_path()
    try:
        from beyin_v3_managed import lost_registrations_in
        from beyin_v3_parts import unmanaged_hooks
    except ImportError:  # an interrupted update can leave an older module beside this CLI
        return {}
    try:
        record = json.loads((state / "v3-install.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    lost = lost_registrations_in(vault, record, unmanaged_hooks(vault)) if isinstance(record, dict) else {}
    return {name: events for name, events in lost.items()
            if lifecycle.get("codex" if name.startswith(".codex/") else "claude", {}).get("events")}


def _restore_hook_entries(vault: Path, state: Path) -> tuple:
    """Put the hook entries a file lost back beside what the user keeps there; the same rows as hook_reconcile's
    files, and the names of files whose `hooks` has a shape no client reads: those stay as they are."""
    rows, refused = [], []
    _ensure_scripts_path()
    from beyin_v3_hook_done import summary
    try:
        lifecycle = summary(state, ("codex", "claude"))["lifecycle"]
    except sqlite3.DatabaseError:
        lifecycle = {}  # doctor names the damaged index; old paths are still renewed below
    for name, lost in lost_hook_entries(vault, state, lifecycle).items():
        path = _local_hook_file(vault, vault / name)
        original = path.read_bytes() if path.is_file() else None
        data = json.loads(original.decode("utf-8-sig")) if original is not None else {}
        if isinstance(data, dict) and not data.get("hooks"):
            data["hooks"] = {}  # null or an empty list holds nothing of the user's
        hooks = data["hooks"] if isinstance(data, dict) else None
        if not isinstance(hooks, dict) or not all(isinstance(hooks.get(event) or [], list) for event in lost):
            refused.append(name)
            continue
        for event, groups in lost.items():
            hooks[event] = (hooks.get(event) or []) + groups
        path.parent.mkdir(exist_ok=True)
        backup = _backup_hook_file(path, original).relative_to(vault).as_posix() if original is not None else None
        if (path.read_bytes() if path.is_file() else None) != original:
            raise RuntimeError("Hook configuration changed during reconciliation; preserved")
        _write_hook_json(path, data)
        rows.append({"file": name, "backup": backup, "added": list(lost),
                     "reconciled": sum(len(group["hooks"]) for groups in lost.values() for group in groups), "changes": []})
    return rows, refused


def hook_reconcile(vault: Path, state: Path, force: bool = False) -> dict:
    """Explicitly reconcile hook commands pointing to another install location (#205).

    Puts back the Claude Code and Codex entries this machine's install wrote and the file has lost.
    Creates a .bak backup of each modified hook file before changing it.
    Replaces stale Python and vault paths with current local interpreter and vault paths.
    A custom state pin and a commandWindows that only the other OS of a shared vault can use
    stay as they are unless force is set (#1768).
    Never runs automatically or silently.
    """
    vault = vault.resolve()
    state = state.resolve()
    hook_script = vault / ".claude/scripts/beyin_v3_hook.py"
    kiro_script = vault / ".claude/scripts/beyin_v3_kiro.py"
    _local_hook_file(vault, hook_script)
    if not hook_script.is_file():
        raise RuntimeError(f"Hook script not found at {hook_script}. Reinstall or repair the vault first.")
    main = hook_script.with_name("beyin_v3_hook_main.py")
    if not main.is_file() and main.name.encode() in hook_script.read_bytes():  # before 3.36.0 it was one file
        raise RuntimeError(f"Hook script not found at {main}. Reinstall or repair the vault first.")
    if (vault / ".kiro/hooks/beyin-v3.json").is_file():
        _local_hook_file(vault, kiro_script)
        if not kiro_script.is_file():
            raise RuntimeError(f"Kiro hook adapter not found at {kiro_script}. Reinstall or repair the vault first.")

    _ensure_scripts_path()
    from beyin_v3_parts import unmanaged_hooks
    skipped = unmanaged_hooks(vault)
    for name in HOOK_FILES:
        if name not in skipped:
            _local_hook_file(vault, vault / name)
    _local_hook_file(state, state / "v3-install.json")
    restored, refused = _restore_hook_entries(vault, state)  # first, so an old path in the record is renewed below
    paths_report = hook_paths(vault, state, limit=None)
    if paths_report.get("status") == "not_installed":
        return {
            "status": "not_installed",
            "checked": 0,
            "reconciled_count": 0,
            "files": [],
            "message": "No installed hooks found to reconcile.",
        }

    expected_state = str(state.resolve())
    runtime_stale = False
    kept_pin = {}
    runtime_path = vault / ".beyin-runtime.json"
    if runtime_path.is_file():
        _local_hook_file(vault, runtime_path)
        try:
            rdata = json.loads(runtime_path.read_text(encoding="utf-8-sig"))
            if isinstance(rdata, dict) and rdata.get("state") != expected_state:
                pinned = rdata.get("state")
                # Another OS's default layout can go: that machine finds its own default again.
                if not force and _other_os_path(pinned) and not _CONVENTIONAL_STATE.fullmatch(pinned.replace("\\", "/")):
                    kept_pin = {"kept_state_pin": {"pinned": pinned, "hooks_state": expected_state}}
                else:
                    runtime_stale = True
        except (OSError, ValueError):
            pass

    launchers_stale = False
    planned_launchers = {}
    launcher_baselines = {}
    try:
        manifest = json.loads((state / "v3-install.json").read_text(encoding="utf-8-sig"))
        launcher_baselines = {name: base64.b64decode(info.get("installed_content") or "")
                              for name, info in manifest.get("files", {}).items() if isinstance(info, dict)}
    except (OSError, ValueError):
        pass
    except AttributeError as exc:  # a list where an object belongs
        exc.beyin_file = str(state / "v3-install.json")
        raise
    launcher_script = vault / ".claude/scripts/beyin_v3_launchers.py"
    if not launcher_script.is_file():
        launcher_script = Path(__file__).resolve().parent / "beyin_v3_launchers.py"
        if not launcher_script.is_file():
            launcher_script = Path(__file__).resolve().parents[1] / "template/.claude/scripts/beyin_v3_launchers.py"
    if launcher_script.is_file():
        try:
            spec = importlib.util.spec_from_file_location("beyin_reconcile_launchers", launcher_script)
            lmod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(lmod)
            planned_launchers = lmod.plan_launchers(vault, state)
            for lname, lbytes in planned_launchers.items():
                lpath = vault / lname
                if lpath.is_file():
                    _local_hook_file(vault, lpath)
                    original = lpath.read_bytes()
                    baseline = launcher_baselines.get(lname)
                    if baseline is not None and original.replace(b"\r\n", b"\n") == baseline.replace(b"\r\n", b"\n") and original != lbytes:
                        launchers_stale = True
        except Exception:
            pass

    adapters_stale = False
    planned_adapters = {}
    for idx, (aname, script_name) in enumerate(ADAPTER_FILES):
        apath = vault / aname
        if not apath.is_file():
            continue
        _local_hook_file(vault, apath)
        try:
            amod = _load_script_module(script_name, f"beyin_reconcile_adapter_{idx}")
            if amod is None:
                continue
            planned_map = amod.plan_plugin(vault, state)
            if aname not in planned_map:
                continue
            expected_bytes = planned_map[aname]
            planned_adapters[aname] = expected_bytes
            original = apath.read_bytes()
            baseline = launcher_baselines.get(aname)
            if baseline is not None and original.replace(b"\r\n", b"\n") == baseline.replace(b"\r\n", b"\n") and original != expected_bytes:
                adapters_stale = True
        except Exception:
            pass

    unread = {"unreadable_files": refused} if refused else {}
    if paths_report.get("status") != "stale" and not force and not runtime_stale and not launchers_stale and not adapters_stale:
        if restored:
            return {"status": "reconciled", "checked": paths_report.get("checked", 0),
                    "reconciled_count": sum(row["reconciled"] for row in restored), "files": restored, **kept_pin, **unread}
        return {
            "status": "pin_kept" if kept_pin else "ok",
            "checked": paths_report.get("checked", 0),
            "reconciled_count": 0,
            "files": [],
            "message": ("Hook paths are valid, but .beyin-runtime.json still names another operating system's state "
                        "folder. If only this machine uses the vault, run hook-reconcile --force."
                        if kept_pin else "Hook paths are already valid; no reconciliation needed."),
            **kept_pin, **unread,
        }

    stale_files = set(paths_report.get("stale_files", ())) if not force else set(HOOK_FILES)
    reconciled_files = []
    unreadable_files = []
    total_reconciled = 0
    all_new_commands = []
    reconciled_originals = {}
    kept_windows = {}  # (event, managed handler number): commandWindows left for the other OS, for the recorded baseline too

    def rewrite(name, data):
        """Point the managed handlers of one parsed hook file at this vault, state and interpreter."""
        file_reconciled = 0
        changes = []

        if name == ".kiro/hooks/beyin-v3.json":
            for item in data.get("hooks", []) if isinstance(data.get("hooks"), list) else ():
                if not isinstance(item, dict) or not isinstance(item.get("action"), dict):
                    continue
                event = item.get("trigger")
                old_cmd = item["action"].get("command")
                if event not in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop") or not isinstance(old_cmd, str):
                    continue
                args = _hook_arguments(old_cmd)
                if not any(a.replace("\\", "/").endswith("/beyin_v3_kiro.py") for a in args):
                    continue
                posix, windows = _hook_commands([sys.executable, kiro_script, "--vault", vault, "--state", state,
                                                  "--event", event], guard=True)
                all_new_commands.extend([posix, windows])
                target_cmd = windows if os.name == "nt" else posix
                if old_cmd != target_cmd or force:
                    changes.append({"event": event, "old_command": old_cmd, "new_command": target_cmd,
                                    "old_summary": " ".join(args[:2]),
                                    "new_summary": f"{sys.executable} {kiro_script}"})
                    item["action"]["command"] = target_cmd
                    item["timeout"] = 25 if os.name == "nt" else 10
                    file_reconciled += 1
        elif name == ".agents/hooks.json":
            managed = data.get("beyin-v3")
            if isinstance(managed, dict):
                for event in ("SessionStart", "PreInvocation", "PostToolUse", "Stop"):
                    if event in managed and isinstance(managed[event], list):
                        posix, windows = _hook_commands([sys.executable, hook_script, "--vault", vault, "--state", state,
                                                         "--harness", "antigravity", "--event", event])
                        all_new_commands.extend([posix, windows])
                        target_cmd = windows if os.name == "nt" else posix
                        timeout = 20 if os.name == "nt" else 5
                        # PostToolUse handlers sit in matcher groups (#903); the other events are flat.
                        handlers = [handler for group in managed[event] if isinstance(group, dict)
                                    for handler in (group.get("hooks") if isinstance(group.get("hooks"), list) else [group])]
                        for handler in handlers:
                            if isinstance(handler, dict):
                                old_cmd = handler.get("command", "")
                                if not isinstance(old_cmd, str):
                                    continue
                                args = _hook_arguments(old_cmd)
                                if not any(a.replace("\\", "/").endswith("/beyin_v3_hook.py") for a in args):
                                    continue
                                if old_cmd != target_cmd or force:
                                    old_args = _hook_arguments(old_cmd)
                                    changes.append({
                                        "event": event,
                                        "old_command": old_cmd,
                                        "new_command": target_cmd,
                                        "old_summary": " ".join(old_args[:2]) if len(old_args) >= 2 else old_cmd[:60],
                                        "new_summary": f"{sys.executable} {hook_script}",
                                    })
                                    handler["command"] = target_cmd
                                    handler["timeout"] = timeout
                                    file_reconciled += 1
        else:
            harness = "claude" if "claude" in name else "codex"
            hooks_map = data.get("hooks", {})
            if isinstance(hooks_map, dict):
                posix, windows = _hook_commands([sys.executable, hook_script, "--vault", vault, "--state", state,
                                                 "--harness", harness], guard=harness == "claude")
                all_new_commands.extend([posix, windows])
                target_cmd = windows if os.name == "nt" else posix

                for event, groups in hooks_map.items():
                    if not isinstance(groups, list):
                        continue
                    timeout = 3 if event == "SessionEnd" else (20 if os.name == "nt" else 5)
                    number = 0
                    for group in groups:
                        if not isinstance(group, dict):
                            continue
                        handlers = group.get("hooks", [group])
                        for handler in handlers if isinstance(handlers, list) else ():
                            if not isinstance(handler, dict):
                                continue
                            old_cmd = handler.get("command", "")
                            if not isinstance(old_cmd, str):
                                continue
                            args = _hook_arguments(old_cmd)
                            script = next((a for a in args if a.replace("\\", "/").endswith("/beyin_v3_hook.py")), None)
                            if script is None:
                                continue
                            number += 1
                            if harness == "codex" and not force and _windows_side_hook(handler.get("commandWindows")):
                                kept_windows[event, number] = handler["commandWindows"]
                            shell = kept_windows.get((event, number), windows)
                            needs_update = (old_cmd != target_cmd or force or
                                            (harness == "codex" and handler.get("commandWindows") != shell))
                            if needs_update:
                                changes.append({
                                    "event": event,
                                    "old_command": old_cmd,
                                    "new_command": target_cmd,
                                    "old_summary": " ".join(args[:2]) if len(args) >= 2 else old_cmd[:60],
                                    "new_summary": f"{sys.executable} {hook_script}",
                                })
                                handler["command"] = target_cmd
                                handler["timeout"] = timeout
                                if harness == "codex":
                                    handler["commandWindows"] = shell
                                file_reconciled += 1
        return file_reconciled, changes

    for name in HOOK_FILES:
        if name in skipped:
            continue
        path = vault / name
        if not path.is_file():
            continue
        if name not in stale_files and not force:
            continue

        try:
            original_bytes = path.read_bytes()
            data = json.loads(original_bytes.decode("utf-8-sig"))
            if not isinstance(data, dict):
                unreadable_files.append(name)
                continue
        except (OSError, ValueError, UnicodeError):
            unreadable_files.append(name)
            continue

        file_reconciled, changes = rewrite(name, data)

        if file_reconciled > 0:
            if path.read_bytes() != original_bytes:
                raise RuntimeError("Hook configuration changed during reconciliation; preserved")
            backup_path = _backup_hook_file(path, original_bytes)
            _local_hook_file(vault, path)
            _write_unchanged(path, original_bytes, _hook_json(data), "Hook configuration changed after backup; preserved")
            reconciled_originals[name] = original_bytes
            reconciled_files.append({
                "file": name,
                "backup": str(backup_path.relative_to(vault).as_posix()),
                "reconciled": file_reconciled,
                "changes": changes,
            })
            total_reconciled += file_reconciled

    if runtime_path.is_file() and (runtime_stale or force):
        try:
            original_bytes = runtime_path.read_bytes()
            rdata = json.loads(original_bytes.decode("utf-8-sig"))
            old_state = rdata.get("state", "")
            if old_state != expected_state or force:
                rdata["state"] = expected_state
                target_bytes = (json.dumps(rdata, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                if runtime_path.read_bytes() != original_bytes:
                    raise RuntimeError("Runtime configuration changed during reconciliation; preserved")
                backup_path = _backup_hook_file(runtime_path, original_bytes)
                _local_hook_file(vault, runtime_path)
                _write_unchanged(runtime_path, original_bytes, target_bytes, "Runtime configuration changed after backup; preserved")
                reconciled_originals[".beyin-runtime.json"] = original_bytes
                reconciled_files.append({
                    "file": ".beyin-runtime.json",
                    "backup": str(backup_path.relative_to(vault).as_posix()),
                    "reconciled": 1,
                    "changes": [{
                        "event": "runtime_state",
                        "old_command": str(old_state),
                        "new_command": expected_state,
                        "old_summary": str(old_state),
                        "new_summary": expected_state,
                    }],
                })
                total_reconciled += 1
        except (OSError, ValueError, UnicodeError):
            pass

    planned = [("launcher", *item) for item in planned_launchers.items()]
    planned += [("adapter", *item) for item in planned_adapters.items()]
    for kind, name, expected_bytes in planned:
        path = vault / name
        if not path.is_file():
            continue
        try:
            original_bytes = path.read_bytes()
            baseline = launcher_baselines.get(name)
            if baseline is None or original_bytes.replace(b"\r\n", b"\n") != baseline.replace(b"\r\n", b"\n"):
                continue  # A user-edited launcher or adapter remains user-owned, including with --force.
            if original_bytes != expected_bytes or force:
                if path.read_bytes() != original_bytes:
                    raise RuntimeError(kind.capitalize() + " changed during reconciliation; preserved")
                backup_path = _backup_hook_file(path, original_bytes)
                _local_hook_file(vault, path)
                _write_unchanged(path, original_bytes, expected_bytes, kind.capitalize() + " changed after backup; preserved")
                reconciled_originals[name] = original_bytes
                reconciled_files.append({
                    "file": name,
                    "backup": str(backup_path.relative_to(vault).as_posix()),
                    "reconciled": 1,
                    "changes": [{
                        "event": kind,
                        "old_command": "",
                        "new_command": "",
                        "old_summary": name,
                        "new_summary": name,
                    }],
                })
                total_reconciled += 1
        except OSError:
            pass

    manifest_path = state / "v3-install.json"
    if manifest_path.is_file() and (all_new_commands or reconciled_files):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            cmds = set(manifest.get("commands", []))
            cmds.update(all_new_commands)
            manifest["commands"] = sorted(cmds)
            files = manifest.get("files", {})
            for rec in reconciled_files:
                name = rec["file"]
                if name in files and isinstance(files[name], dict):
                    file_path = vault / name
                    baseline = base64.b64decode(files[name].get("installed_content") or "")
                    original = reconciled_originals.get(name, b"")
                    if not baseline and original and hashlib.sha256(original).hexdigest() == files[name].get("installed_hash"):
                        baseline = original  # an older record keeps only the hash: the bytes it names
                    # Never adopt user edits as installer-owned content.
                    adopt = False
                    if baseline.replace(b"\r\n", b"\n") == original.replace(b"\r\n", b"\n"):
                        adopt = True
                    elif name == ".beyin-runtime.json":
                        try:
                            orig_json = json.loads(original.decode("utf-8-sig"))
                            base_json = json.loads(baseline.decode("utf-8-sig"))
                            if isinstance(orig_json, dict) and isinstance(base_json, dict) and dict(orig_json, state=None) == dict(base_json, state=None):
                                adopt = True
                        except Exception:
                            pass
                    if file_path.is_file() and adopt:
                        file_bytes = file_path.read_bytes()
                        files[name]["installed_hash"] = hashlib.sha256(file_bytes).hexdigest()
                        files[name]["installed_content"] = base64.b64encode(file_bytes).decode("ascii")
                    elif not adopt and name in HOOK_FILES and baseline:
                        # The user's own keys stay out of the record: the baseline gets only this
                        # reconcile's handler rewrite, so it keeps matching the managed handlers (#353).
                        base_data = json.loads(baseline.decode("utf-8-sig"))
                        if isinstance(base_data, dict) and rewrite(name, base_data)[0]:
                            base_bytes = (json.dumps(base_data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                            files[name]["installed_hash"] = hashlib.sha256(base_bytes).hexdigest()
                            files[name]["installed_content"] = base64.b64encode(base_bytes).decode("ascii")
            try:
                _write_hook_json(manifest_path, manifest)
            except OSError as exc:
                # Files and record change together or not at all: a plain rerun would find valid hooks
                # and stop, so put the reconciled files back before reporting the failure.
                kept = []
                for name, data in reconciled_originals.items():
                    try:
                        _files().write_file(vault / name, data)
                    except OSError:
                        kept.append(name)
                raise RuntimeError("v3-install.json could not be updated (" + str(exc) + "); " +
                                   ("reconciled files left changed: " + ", ".join(kept) + "; fix the cause, then run "
                                    "beyin.py hook-reconcile --force" if kept else
                                    "nothing changed; fix the cause, then run beyin.py hook-reconcile again")) from exc
        except (OSError, ValueError, UnicodeError):
            pass

    result = {
        "status": "reconciled" if total_reconciled > 0 or restored else "pin_kept" if kept_pin else "noop",
        "checked": paths_report.get("checked", 0),
        "reconciled_count": total_reconciled + sum(row["reconciled"] for row in restored),
        "files": restored + reconciled_files,
        **kept_pin,
    }
    if refused or unreadable_files:
        result["unreadable_files"] = refused + [name for name in unreadable_files if name not in refused]
    return result


def explain_file(exc, state=None):
    """{file, hint} when an error is about one settings, state or input file; {} otherwise."""
    try:
        _ensure_scripts_path()
        from beyin_v3_files import explain
        database = Path(state or "") / "memory.sqlite3"
        if (state is not None and str(exc) in ("unable to open database file", "read-only runtime is not initialized")
                and (database.is_dir() or database.exists() and not os.access(database, os.R_OK))):
            exc.beyin_file = str(database)
        return explain(exc, state)
    except Exception:  # an interrupted update: the error itself is still reported
        return {}


def input_file(exc, args):
    """{file, hint} for a refused request that came from --file: which file was read. The reason
    can also lie elsewhere (a changed note), so the hint does not blame the file."""
    name = getattr(args, "file", None)
    if (name in (None, "-") or args.command == "moc" or type(exc) not in (ValueError, KeyError, TypeError, AttributeError)
            or str(exc).startswith(("chat trace is off", "mutation queue is off"))):
        return {}
    return {"file": str(name), "hint": "Okunan girdi dosyası: " + Path(name).name +
            ". Yukarıdaki neden bu dosyadaysa orada düzeltip komutu yeniden çalıştırın."}


@contextmanager
def reading_input(name):
    """Errors raised in this block are about the input file `name` ('-' for standard input)."""
    try:
        yield
    except (OSError, ValueError, RecursionError) as exc:
        exc.beyin_file, exc.beyin_input = str(name), True
        raise


def read_json(filename: str):
    with reading_input(filename):
        return _read_json(filename)


def _read_json(filename: str):
    try:
        if filename == "-":
            if hasattr(sys.stdin, "reconfigure"):
                try:
                    sys.stdin.reconfigure(encoding="utf-8-sig")
                except Exception:
                    pass
            raw = sys.stdin.read()
            return json.loads(raw.lstrip("\ufeff").strip() or "{}")
        with Path(filename).open(encoding="utf-8-sig") as stream:
            return json.load(stream)
    except UnicodeDecodeError as exc:
        # Strict, never replaced; name CESU-8 and lone surrogates instead of a codec error (#543).
        _ensure_scripts_path()
        from beyin_v3_notes import Utf8InputError, utf8_problem
        raise Utf8InputError("JSON input is not valid UTF-8: " + utf8_problem(exc.object, exc.start)
                             + "; nothing was written, send standard UTF-8 (lone surrogates and CESU-8 are rejected)") from exc


def read_text_input(path, option, limit=-1, newline=None):
    """One caller-named text file, without a PowerShell BOM. A decode error names the option and the file."""
    with reading_input(path):
        try:
            with Path(path).open(encoding="utf-8-sig", newline=newline) as stream:
                return stream.read(limit)
        except UnicodeDecodeError as exc:
            _ensure_scripts_path()
            from beyin_v3_notes import Utf8InputError, utf8_problem
            raise Utf8InputError(f"{option} {path} is not valid UTF-8: {utf8_problem(exc.object, exc.start)}; "
                                 "nothing was written, save the file as standard UTF-8 and run the command again") from exc


class OutsideSecretRefused(ValueError):
    pass


def _outside_inputs(args, receipt_flags):
    """The inputs of a covered action, one that adds caller-supplied content, as {option: kind}.

    None for every other command or action: reads, previews, settings, and retry or dismiss of
    an item already queued are never checked.
    """
    command = args.command
    if command in SOURCE_WRITE_COMMANDS:
        return {"--file": "json"}
    if command == "checkpoint":
        return None if args.dry_run else {"--file": "json"}
    if command == "mutation-queue":
        return {"--file": "json"} if args.enqueue else None
    if command == "observation":
        return {} if args.action in ("add", "reject") else None  # flags only; approve copies the ledger row
    if command == "receipt":
        if receipt_flags:
            return {} if args.summary_file is None else {"--summary-file": "text"}
        return {"--file": "json"}
    if command == "chat-trace":
        summary = args.text is not None or args.file is not None
        if args.action == "write" or (args.action == "backfill" and summary and not (args.show or args.skip)):
            return {"--file": "trace"} if args.file is not None else {}
    return None


def _read_input(args, kind):
    """Read one input exactly as its command does; the command then uses this value, never a second read."""
    if kind == "json":
        return read_json(args.file if args.file is not None else "-")
    if kind == "text":
        # Same as receipt flag mode: utf-8-sig drops a PowerShell BOM, line endings are kept.
        return read_text_input(args.summary_file, "--summary-file", newline="")
    if args.file == "-":
        return sys.stdin.read(4097)
    return read_text_input(args.file, "--file", 4097)


def state_inside_vault(state, vault):
    """Whether the resolved state path is the vault or lies under it, by spelling or by file identity.

    On macOS resolve() keeps the caller's letter case and Unicode form, so on a case- or
    normalization-insensitive volume another spelling of the vault folder compares as a different
    path. Each existing ancestor of state is compared with the vault by device and file number
    (the same rule as beyin_v3_managed.within); a lookup that fails proves nothing."""
    if state == vault or vault in state.parents:
        return True
    try:
        target = os.stat(vault)
    except (OSError, ValueError):
        return False
    if not target.st_ino:
        return False  # a file system without file numbers cannot prove identity
    for candidate in (state, *state.parents):
        try:
            if os.path.samestat(os.stat(candidate), target):
                return True
        except (OSError, ValueError):
            continue
    return False


def outside_vault(vault):
    """Whether this process works in a folder outside the vault.

    The resolved working folder and each of its parents are compared with the vault by file
    identity, not by spelling, so a symlink into the vault counts as inside and a project
    linked under the vault as outside. A lookup that fails cannot prove inside: it is outside.
    """
    try:
        target = os.stat(vault)
        folder = Path.cwd().resolve()
        for candidate in (folder, *folder.parents):
            if os.path.samestat(os.stat(candidate), target):
                return False
    except (OSError, RuntimeError, ValueError):
        pass
    return True


def refuse_outside_secret(args, receipt_flags, vault, state):
    """Refuse a covered write run outside the vault whose request holds a recognized secret.

    Pure: it reads the request, the vault preferences and the optional secret-patterns.txt,
    and writes nothing, so it works before any index exists. Inside the vault, and for any
    other command or action, it returns ({}, None) and nothing changes.
    Returns (inputs, policy): the inputs it read, {option: value}, for the command to use instead
    of reading again, and the sync engine's secret_policy for this invocation, taken from one
    preference snapshot: 'mask' (preference on) or 'refuse' (off; the engine refuses whatever
    the existing filter would have masked, in the text it writes).
    """
    kinds = _outside_inputs(args, receipt_flags)
    if kinds is None or not outside_vault(vault):
        return {}, None
    _ensure_scripts_path()
    # A refusal or a preflight error leaves no cache; only a request that passes turns it back on.
    bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    policy = None
    try:
        from beyin_v3_preferences import read as read_preferences
        policy = "mask" if read_preferences(vault)["secret_filter"] else "refuse"
    except Exception:
        pass  # The command reports an unreadable preferences file itself; the check still runs.
    if policy == "mask":
        sys.dont_write_bytecode = bytecode
        return {}, policy
    try:
        from beyin_v3_secrets import refusal, secret_field
    except ImportError:
        # A partial runtime cannot screen the request, so it cannot write it either.
        raise OutsideSecretRefused(
            "refused: the secret check (beyin_v3_secrets.py) is missing from this installation, so a "
            "write from a folder outside the vault cannot be checked; nothing was written. Reinstall "
            "or update Beyin, or run the command from the vault folder.") from None
    found = None
    # Every flag value, --vault, --state and input file names included (named by option, never by value).
    for name, value in sorted(vars(args).items()):
        if isinstance(value, Path):
            value = str(value)
        if name != "command" and isinstance(value, (str, list)):
            found = found or secret_field(value, state, "--" + name.replace("_", "-"))
    inputs = {}
    for option, kind in kinds.items():
        if found:
            break
        inputs[option] = value = _read_input(args, kind)
        label = "stdin" if getattr(args, option[2:].replace("-", "_")) in (None, "-") else option
        found = secret_field(value, state, "" if isinstance(value, dict) else label)
    if found:
        # Backfill checks its summary itself wherever it runs, so the vault folder is no way out there.
        raise OutsideSecretRefused(refusal(found, inside_hint=not (args.command == "chat-trace"
                                                                     and args.action == "backfill")))
    sys.dont_write_bytecode = bytecode
    return inputs, policy


def note_request(filename, args, read=read_json):
    """--idempotency-key/--evidence-ref fill the JSON request; a differing duplicate is refused."""
    payload = read(filename)
    if not isinstance(payload, dict):
        raise ValueError(args.command + " payload must be a JSON object")
    for field in ("idempotency_key", "evidence_refs"):
        value = getattr(args, field, None)
        if value is None:
            continue
        if payload.get(field, value) != value:
            raise ValueError(field + " given in the request and on the command line with different values")
        payload[field] = value
    return payload


def _body_text(payload, command):
    """Accept 'text' or 'content' as the body field; refuse conflicting duplicates.

    A null field counts as absent, so a request that names only 'text' (plus a null
    'content') behaves exactly as before the alias existed.
    """
    has_text = payload.get("text") is not None
    has_content = payload.get("content") is not None
    if has_text and has_content:
        if type(payload["text"]) is not type(payload["content"]) or payload["text"] != payload["content"]:
            raise ValueError("provide either 'text' or 'content', not both with different values")
        body = payload["text"]
    elif has_text:
        body = payload["text"]
    elif has_content:
        body = payload["content"]
    else:
        raise ValueError(f"{command} requires 'text' (or 'content') string")
    if not isinstance(body, str) or not body.strip():
        raise ValueError(f"{command} requires 'text' (or 'content') string")
    return body


def skill_mirror_stopped(vault):
    """'off' when .beyin-parts.json switches jobs/skill-mirror off; raises when the file holds it.

    A held part is not run by a command either: the file is there but this release cannot tell what
    it says about the mirror, so nothing is written and the user is told how to fix it."""
    _ensure_scripts_path()
    from beyin_v3_parts import PARTS_FILE, read_switches
    switches = read_switches(vault)
    if 'jobs/skill-mirror' in switches['off']:
        return 'off'
    held = next((entry for entry in switches['held'] if entry['name'] == 'jobs/skill-mirror'), None)
    if held is not None:
        raise ValueError('jobs/skill-mirror beklemede: ' + (switches['error'] or PARTS_FILE + ' bu sürümün bilmediği '
                         'bir değer taşıyor') + '. Hiçbir şey yazılmadı; dosyayı düzeltin (beyin.py parts '
                         'ayrıntıyı gösterir).')
    return None


def load_skills():
    _ensure_scripts_path()
    import beyin_v3_skills
    return beyin_v3_skills


# Hours and minutes are bounded here so every supported Python accepts the same strings
# (datetime.fromisoformat alone also takes 20260924, 2026-W39-4, a zone-less time or, on newer
# versions, 24:00).
RECAP_BOUND = (r"\d{4}-\d{2}-\d{2}"
               r"(T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:[0-5]\d))?")


def recap_bound(value: str):
    """argparse type of recap --since/--until: a local calendar day or an exact instant.

    YYYY-MM-DD returns a date; the projection compares it with each receipt's local day, the
    day daily/v3 is named by. A full ISO 8601 timestamp must end in Z or a UTC offset and
    returns that instant in UTC. A zone-less time is refused instead of guessed.
    """
    import re
    from datetime import date, datetime, timezone
    try:
        match = re.fullmatch(RECAP_BOUND, value, re.ASCII)
        if not match:
            raise ValueError(value)
        if match.group(1) is None:
            return date.fromisoformat(value)
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        stamp.astimezone()  # from/through report its local day; Windows cannot place every instant
        return stamp
    except (ValueError, OverflowError, OSError):
        raise argparse.ArgumentTypeError(
            "invalid date format: %r (use YYYY-MM-DD or an ISO 8601 timestamp with Z or a UTC offset, "
            "such as 2026-09-24T18:30:00+03:00)" % value) from None


def recap_bounds_inverted(since, until):
    """True when --since lies after --until. Two instants compare directly; with a bare date
    on either side both are compared as local calendar days, the unit a bare date selects."""
    from datetime import datetime
    if isinstance(since, datetime) and isinstance(until, datetime):
        return since > until
    first, last = (bound.astimezone().date() if isinstance(bound, datetime) else bound for bound in (since, until))
    return first > last


INGEST_TOKEN_FILE_MAX_BYTES = 4096


class IngestCommandLineToken(str):
    """A Bearer token that came from ingest-server --token. The server warns once at start that
    other local accounts can read it in the process list; the token itself is never printed."""
    on_command_line = True


def ingest_token_on_argv(value: str):
    """argparse type of ingest-server --token: still accepted, so launch entries and scripts
    written for earlier releases keep starting. The marker lets the server warn at start."""
    return IngestCommandLineToken(value)


def ingest_token_file(value: str) -> str:
    """argparse type of ingest-server --token-file: the Bearer token from a private file, or one
    line of stdin for '-'. A missing file is created with a fresh random token, readable only by
    its owner, so the user gets a strong token without typing it on the command line."""
    import secrets
    import stat
    if value == "-":
        token = sys.stdin.readline().strip()
    else:
        path = Path(value).expanduser()
        binary = getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | binary, 0o600)
        except FileExistsError:
            fd = None
        except OSError as exc:
            raise argparse.ArgumentTypeError(f"token dosyası oluşturulamadı: {path} ({exc.strerror or exc})") from None
        if fd is not None:
            token = secrets.token_urlsafe(32)
            with os.fdopen(fd, "w", encoding="ascii", newline="\n") as output:
                output.write(token + "\n")
            utf8_output()  # argparse runs this before main() switches the streams (#594)
            # The switched stream is strict: a Linux file name that is not UTF-8 would stop the server here.
            shown = str(path).encode("utf-8", "backslashreplace").decode("utf-8")
            sys.stderr.write(f"Yeni ingest token'i oluşturuldu: {shown}\n"
                             "Telefondaki Authorization başlığına 'Bearer ' ve bu dosyadaki değeri yazın.\n")
            return token
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | binary)
        except OSError as exc:
            raise argparse.ArgumentTypeError(f"token dosyası okunamadı: {path} ({exc.strerror or exc})") from None
        # Inspect the descriptor before wrapping it: a directory opens fine on POSIX but cannot be
        # wrapped or read, and every refusal must close the descriptor.
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise argparse.ArgumentTypeError(f"token dosyası düz bir dosya olmalı: {path}")
            if os.name != "nt" and info.st_uid != os.geteuid():
                raise argparse.ArgumentTypeError(f"token dosyası başka bir hesaba ait: {path}")
            if os.name != "nt" and info.st_mode & 0o077:
                raise argparse.ArgumentTypeError(
                    f"token dosyasını başka hesaplar da okuyabiliyor; önce şu komutu çalıştırın: chmod 600 {path}")
            with os.fdopen(fd, "rb") as handle:
                fd = None
                raw = handle.read(INGEST_TOKEN_FILE_MAX_BYTES + 1)
        except OSError as exc:
            raise argparse.ArgumentTypeError(f"token dosyası okunamadı: {path} ({exc.strerror or exc})") from None
        finally:
            if fd is not None:
                os.close(fd)
        if len(raw) > INGEST_TOKEN_FILE_MAX_BYTES:
            raise argparse.ArgumentTypeError(f"token dosyası çok büyük: {path}")
        try:
            token = raw.decode("utf-8-sig").strip()
        except UnicodeDecodeError:
            raise argparse.ArgumentTypeError(f"token dosyası UTF-8 metin değil: {path}") from None
    if not token or "\n" in token or "\r" in token:
        raise argparse.ArgumentTypeError("token dosyası tek satırlık bir token içermeli")
    return token


class ArgumentParsingError(Exception):
    pass


OBSERVATION_USAGE = ("observation usage: add --type tendency|reaction|correction --text TEXT --quote QUOTE "
                     "[--session SESSION] [--harness HARNESS] | list [--all] | approve ID --confirm CODE | reject ID --reason TEXT")


def without_typed_values(message, typed):
    """A usage error for `jev` without the values from the command line.

    argparse repeats what it rejects, and a key can end up after any option (`--key` does not
    exist, but people try it). A plain lower-case word or a short vendor/model name is no key.
    """
    for token in typed:
        value = token.partition("=")[2] if token.startswith("-") else token
        if value and not re.fullmatch(r"[a-z_-]{1,24}", value) and not VENDOR_MODEL.fullmatch(value):
            message = message.replace(repr(value), "(value not repeated)").replace(value, "(value not repeated)")
    return message


def parser(note_namespace=None, is_json=False, embedded=True, typed=()):
    class ResultParser(argparse.ArgumentParser):
        def error(self, message):
            # argparse assigns the root command before parsing the subparser.
            # The shared namespace also covers unknown options reported by root.
            if (self.prog.endswith((" receipt-forget-preview", " receipt-forget")) or
                    getattr(note_namespace, "command", None) in ("receipt-forget-preview", "receipt-forget")):
                raise ArgumentParsingError("receipt-forget-preview requires exactly one event ID or receipt hash")
            if self.prog.endswith(" observation") or getattr(note_namespace, "command", None) == "observation":
                # Fixed text: the message never repeats an argument, which can hold the user's words.
                raise ArgumentParsingError(OBSERVATION_USAGE)
            if self.prog.endswith(" jev") or getattr(note_namespace, "command", None) == "jev":
                message = without_typed_values(message, typed)
            if getattr(note_namespace, 'command', None) in NOTE_JSON_COMMANDS:
                raise NoteUsageError(message)
            if is_json:
                raise ArgumentParsingError(message)
            super().error(message)

        def print_help(self, file=None):
            # argparse writes the help inside parse_args, before any output path reaches
            # utf8_output(), and the text is not ASCII (an emoji in a path, a curly apostrophe).
            # Same rule as the installed entry's human output: a pipe or a file gets UTF-8, an
            # interactive terminal keeps its encoding and replaces what it cannot show. Hooked
            # here, not on the argument list, so an abbreviated --hel is covered as well.
            # embedded: a call with return_result leaves the caller's streams as they are.
            stream = sys.stdout if file is None else file
            if not embedded and hasattr(stream, "reconfigure"):
                try:
                    if stream.isatty():
                        stream.reconfigure(errors="replace")
                    else:
                        stream.reconfigure(encoding="utf-8")
                except (OSError, ValueError):
                    pass  # the stream keeps its encoding
            super().print_help(file)

    root = ResultParser(description=__doc__)
    root.add_argument("--vault", required=True, type=Path, help="Existing vault directory")
    root.add_argument("--state", type=Path, help="Local state directory outside the vault")
    root.add_argument("--json", action="store_true", help="Format output as JSON")
    sub = root.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Initialize local state; installs no hooks or services")
    sync_parser = sub.add_parser("sync", help="Reconcile Markdown sources into local state")
    sync_parser.add_argument("--full", action="store_true",
                             help="Read every source instead of trusting unchanged file signatures")
    sync_parser.add_argument("--recover-views", action="store_true",
                             help="Archive conflicting receipt views and regenerate from immutable receipts")
    sync_parser.add_argument("--passages", action="store_true",
                             help="Then bring the passage cache up to date (for vaults whose own dispatcher "
                                  "calls hook run prompt-context); slower, meant for the background")
    sub.add_parser("recover-views", help="Archive conflicting receipt views and regenerate from immutable receipts")
    sub.add_parser("skill-sync", help="Reconcile project-local shared skills")
    doctor_parser = sub.add_parser("doctor", help="Read local hook health and pending metadata counts")
    doctor_parser.add_argument("--harness", choices=("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi"), default=None,
                               help="Target client for read-only --query project-rule diagnosis")
    doctor_parser.add_argument("--query", default=None,
                               help="Sample prompt to diagnose project-rule matching and budget fit without saving or calling any model")
    sub.add_parser("parts", help="Read-only list of the parts Beyin writes into this vault and their on/off state")
    sub.add_parser("rehber", help="Print the beyin skill's steps for a job: beyin.py rehber <name>; no name lists them")
    scheduled = sub.add_parser("scheduled-check", help="Sync then doctor for an OS scheduler you set up; no model call, no service")
    scheduled.add_argument("--notify", action="store_true",
                           help="Opt-in OS notification when the result changes; issue kinds and counts only")
    hook = sub.add_parser("hook", help="Run an individual read-only hook job")
    hook.add_argument("action", choices=("run",))
    hook.add_argument("job", choices=("prompt-context",))
    hook.add_argument("--harness", required=True, choices=("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi"))
    hook.add_argument("--budget-ms", type=int, default=None, help="Remaining time in milliseconds")
    hook_rec = sub.add_parser("hook-reconcile", help="Reconcile stale hook paths with backup")
    hook_rec.add_argument("--force", action="store_true", help="Reconcile hook paths even if not reported stale, and replace "
                               "a state pin and Windows commands that belong to another operating system")
    sub.add_parser("hafta", help="Son yedi günün iş kayıtlarını, öğrenilenleri ve açık görevleri göster")
    recap = sub.add_parser("recap", help="Read recent source-linked outcomes without a model call")
    recap.add_argument("--days", type=int, help="Calendar days including today (1..366): human summary uses local days (default 1), JSON uses UTC (default 7); "
                                                "not allowed with --since/--until")
    recap.add_argument("--limit", type=int, default=20, help="Maximum recent receipts to return (1..100)")
    recap.add_argument("--since", type=recap_bound, metavar="DATE",
                       help="Explicit range start: YYYY-MM-DD (local calendar day, as daily/v3 is named) or an "
                            "ISO 8601 timestamp with Z or a UTC offset")
    recap.add_argument("--until", type=recap_bound, metavar="DATE",
                       help="Explicit range end, inclusive: YYYY-MM-DD covers that whole local day; without "
                            "--since there is no lower bound")
    recap.add_argument("--human", action="store_true",
                       help="Plain-language Turkish daily summary (defaults to --days 1 unless specified)")
    recap.set_defaults(usage_error=recap.error)  # cross-flag checks in main() report with recap's own usage
    journey = sub.add_parser("journey", help="Monthly counts of records with verifiable dates and sources; --write publishes a private aggregate page")
    journey.add_argument("--months", type=int, default=None,
                         help="Optional number of recent local calendar months to include (1..120)")
    journey.add_argument("--details", action="store_true", help="Show dated concept titles and first observed project/tag sources")
    journey.add_argument("--write", action="store_true", help="Publish a private aggregate page and private MOC in knowledge/v3")
    journey.add_argument("--human", action="store_true",
                         help="Plain-language Turkish monthly summary table")
    triage = sub.add_parser("triage", help="Vault digestion report: inbox items, stale tasks/threads, and weekly knowledge summary")
    triage.add_argument("--stale-days", type=int, default=14, help="Age threshold for open tasks and Threads ISO date mentions (default: 14)")
    triage.add_argument("--digest-days", type=int, default=7, help="Days to look back for knowledge notes and outcomes (default: 7)")
    audit_parser = sub.add_parser("audit", help="Advisory memory auditor: detect near-duplicates, staleness, and contradictions")
    audit_parser.add_argument("target", nargs="?", default=None, help="Specific markdown note to audit against vault memory (optional)")
    audit_parser.add_argument("--threshold", type=float, default=0.60, help="Lexical overlap threshold 0.0..1.0 (default: 0.60)")
    audit_parser.add_argument("--min-shared", type=int, default=5, help="Minimum shared topical terms (default: 5)")
    audit_parser.add_argument("--limit", type=int, default=20, help="Maximum findings to return (default: 20)")
    settings = sub.add_parser(
        "preferences",
        help="Control automatic local checks and injected context",
        epilog=_preferences_env_epilog(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    settings.add_argument("--note-language", help="Vault note language tag (e.g. en); an empty value (--note-language=) clears it")
    settings.add_argument("--profile", choices=("normal", "economical", "manual"))
    settings.add_argument("--auto-sync", choices=("on", "off"))
    settings.add_argument("--interval-minutes", type=int)
    settings.add_argument("--context-mode", choices=("turn", "session", "off"))
    settings.add_argument("--context-chars", type=int)
    settings.add_argument("--companion-context-chars", type=int,
                          help="Opening context budget (SessionStart, continuity questions), 1000..24000; 0 uses --context-chars")
    # Context-fill reminder (issue #685): machine-local, opt-in, never in preferences file.
    settings.add_argument("--receipt-notice", choices=("on", "off"),
                          help="Show users a short notice when Stop delivers a missing-receipt reminder")
    settings.add_argument("--context-fill", choices=("on", "off"),
                          help="Opt-in reminder at Stop when context tokens exceed threshold; never a preferences key")
    settings.add_argument("--context-fill-first", type=int,
                          help="First threshold in tokens for context-fill reminder (default 150000)")
    settings.add_argument("--context-fill-repeat", type=int,
                          help="Repeat threshold in tokens for context-fill reminder (default 75000)")
    settings.add_argument("--secret-filter", choices=("on", "off"))
    settings.add_argument("--daily-layout", choices=("flat", "v3", "off"),
                          help="Vault-wide receipt views (default v3, off disables them); applied by the next sync")
    settings.add_argument("--person-template", choices=("seed", "off"),
                          help="off: install and update no longer create 📋 Templates/Kisi.md (an existing file is kept)")
    settings.add_argument("--update-notifications", choices=("on", "off"))
    settings.add_argument("--last-session-chars", type=int, help="Hygiene limit for Last-Session.md; 0 turns it off")
    settings.add_argument("--threads-chars", type=int, help="Hygiene limit for Threads.md; 0 turns it off")
    settings.add_argument("--exclude-component", action="append", default=[], metavar="COMPONENT",
                          help="Disable/exclude a managed component or skill (repeatable)")
    settings.add_argument("--include-component", action="append", default=[], metavar="COMPONENT",
                          help="Re-enable a previously excluded component (repeatable)")
    settings.add_argument("--project-context", choices=("on", "off"),
                          help="Inject scoped project receipt and due tasks at SessionStart")
    settings.add_argument("--word-cap-warning", choices=("on", "off"),
                          help="Opt-in PostToolUse split signal for a long note (Claude, Codex, Pi, and Antigravity)")
    settings.add_argument("--max-words", type=int, help="Word cap for --word-cap-warning (10..100000, default 500)")
    settings.add_argument("--folder-questions", choices=("on", "off"),
                          help="Opt-in SessionStart question for a long-quiet top-level folder")
    settings.add_argument("--promotion", choices=("on", "off"),
                          help="Opt-in touch log for the doctor's hot/cold folder report")
    settings.add_argument("--inbox-report", choices=("on", "off"),
                          help="Opt-in doctor report of notes waiting in top-level inbox folders")
    settings.add_argument("--inbox-max-items", type=int, help="Inbox report threshold in notes (1..100000, default 10)")
    settings.add_argument("--inbox-max-days", type=int, help="Inbox report threshold in days (1..3650, default 7)")
    settings.add_argument("--inbox-folder", action="append",
                          help="Top-level inbox folder name for the report (repeat for several; replaces the "
                               "generic name detection; an empty value, --inbox-folder=, returns to it)")
    settings.add_argument("--index-exclude-dir", action="append", default=[], metavar="NAME",
                          help="Keep directories with this bare name out of the index, at any depth (repeatable); applied by the next sync")
    settings.add_argument("--index-include-dir", action="append", default=[], metavar="NAME",
                          help="Remove a name from the index exclusion list (repeatable)")
    settings.add_argument("--index-exclude-root-dir", action="append", default=[], metavar="NAME",
                          help="Keep a top-level directory with this bare name out of the index, at the "
                               "vault root only (repeatable); applied by the next sync")
    settings.add_argument("--index-include-root-dir", action="append", default=[], metavar="NAME",
                          help="Remove a name from the root-only index exclusion list (repeatable)")
    settings.add_argument("--session-goal", choices=("on", "off"), help="Remember a short filtered goal in local session state")
    settings.add_argument("--parallel-sessions", choices=("on", "off"),
                          help="Opt-in one-line notice when another session is open on this vault")
    settings.add_argument("--context-dedupe", choices=("on", "off"),
                          help="Prevent re-injecting already delivered records within the same session (#363)")
    settings.add_argument("--context-share", choices=("top", "balanced"),
                          help="Default budget sharing for local context searches: top (default) or balanced (#975)")
    settings.add_argument("--hermes-attended-platform", action="append", default=[], metavar="PLATFORM",
                          help="Treat platform as attended/interactive in Hermes (e.g. slack); repeatable")
    settings.add_argument("--hermes-unattended-platform", action="append", default=[], metavar="PLATFORM",
                          help="Treat platform as unattended in Hermes (e.g. custom bot); repeatable")
    settings.add_argument("--hermes-reset-platforms", action="store_true",
                          help="Reset Hermes platform overrides to defaults")
    compact = sub.add_parser("companion-compact", help="Move older Last-Session/Threads entries verbatim into a private archive; deletes nothing")
    compact.add_argument("--dry-run", action="store_true", help="Report what would move without writing")
    state_compact = sub.add_parser("state-compact", help="Drop event snapshots past retention and stale temp files "
                                   "from local state, then VACUUM the index; in the vault it removes only leftover staging "
                                   "copies of interrupted writes, never a note")
    state_compact.add_argument("--dry-run", action="store_true", help="Report what would be removed without writing")
    trace = sub.add_parser("chat-trace", help="Opt-in short conversation checkpoints; never saves transcripts")
    trace.add_argument("action", choices=("status", "on", "off", "write", "backfill"))
    trace.add_argument("--harness", choices=("claude", "codex", "antigravity"))
    trace.add_argument("--session", help="The 24-character Receipt session value shown by the hook")
    trace_text = trace.add_mutually_exclusive_group()
    trace_text.add_argument("--text", help="Explicit short summary; dated paragraph must fit 450 characters")
    trace_text.add_argument("--file", help="UTF-8 summary file, or - for stdin")
    trace.add_argument("--show", action="store_true",
                       help="backfill: print one session's bounded, secret-filtered digest; stores nothing")
    trace.add_argument("--page", type=int, help="backfill --show: digest page (default 1)")
    trace.add_argument("--skip", action="store_true",
                       help="backfill: remember that this session has nothing worth keeping")
    trace.add_argument("--projects-dir", type=Path,
                       help="backfill: one explicitly chosen Claude Code project folder instead of this vault's")
    trace.add_argument("--limit", type=int, help="backfill dry run: pending sessions to list (1-200, default 20)")
    skill = sub.add_parser("skill-import", help="Import one explicitly chosen skill directory")
    skill.add_argument("--source", type=Path, required=True)
    skill.add_argument("--name")
    skill.add_argument("--replace", action="store_true",
                       help="Update the installed skill of this name from the folder; every old copy stays in .skill-backups")
    skill.add_argument("--plan", action="store_true",
                       help="Read-only review of the source folder (docs/v3/DIS-PARCALAR.md); imports and writes nothing")
    ingest = sub.add_parser("ingest", help="Ingest one JSON record or a JSON list")
    ingest.add_argument("--file", default="-", help="JSON input path, or - for stdin")
    note = sub.add_parser("note-create", help="Create a semantic Markdown source without overwriting")
    note.add_argument("--file", default="-", help="JSON {source, text, metadata}")
    note.add_argument("--idempotency-key", help="Optional retry key (1-128 of A-Z a-z 0-9 _ -), bound to this exact request")
    note.add_argument("--evidence-ref", action="append", dest="evidence_refs", help="Existing vault source path backing the note; repeatable")
    note_read = sub.add_parser("note-read", help="Read a human Markdown source and its byte SHA-256")
    note_read.add_argument("source")
    note_read.add_argument("--sha-only", action="store_true",
                           help="Return source, exists and SHA-256 without the note content")
    note_read.add_argument("--must-exist", action="store_true",
                           help="Report a missing source as an error (exit 1) instead of exists: false")
    note_edit = sub.add_parser("note-edit", help="Edit a human Markdown source with an expected SHA-256")
    note_edit.add_argument("--file", default="-", help="JSON {source, expected_sha256, edits} or new content; - for stdin")
    note_edit.add_argument("--idempotency-key", help="Optional retry key (1-128 of A-Z a-z 0-9 _ -), bound to this exact request")
    note_edit.add_argument("--evidence-ref", action="append", dest="evidence_refs", help="Existing vault source path backing the edit; repeatable")
    homepage = sub.add_parser("homepage-create", help="Create or attach a selected Workspace homepage")
    homepage.add_argument("--file", default="-", help="JSON {source, expected_sha256, title, project, selections}; - for stdin")
    task = sub.add_parser("task-create", help="Create and verify an explicit new task")
    task.add_argument("--file", default="-", help="JSON {source: tasks/name.md, text, metadata: {id,status,owner}}")
    feedback_p = sub.add_parser("feedback", help="Record feedback (ok, wrong, stale) for a note or source")
    feedback_p.add_argument("target", nargs="?", help="Note ID, source path, or identifier")
    feedback_p.add_argument("verdict", nargs="?", choices=["ok", "wrong", "stale"], help="Feedback verdict")
    feedback_p.add_argument("--list", action="store_true",
                            help="Read-only: notes with more wrong/stale than ok verdicts that the internal audience may see")
    feedback_p.add_argument("--session", help="Session identifier or the receipt session value shown by the hook")

    goal = sub.add_parser("goal", help="Inspect or change this session’s opt-in local goal")
    goal.add_argument("--set", dest="goal_text")
    goal.add_argument("--session", required=True)
    goal.add_argument("--harness", required=True, choices=("claude", "codex", "pi"))
    checkpoint_p = sub.add_parser("checkpoint", help="Execute unified session checkpoint handoff")
    checkpoint_p.add_argument("--file", default="-", help="JSON checkpoint payload; - for stdin")
    checkpoint_p.add_argument("--harness", default=None, help="Client harness identifier")
    checkpoint_p.add_argument("--session", default=None, help="Session identifier")
    checkpoint_p.add_argument("--dry-run", action="store_true", help="Plan checkpoint steps without writing")
    mutation_queue = sub.add_parser("mutation-queue", help="Opt-in local offline mutation queue (off by default; machine-local state)")
    queue_action = mutation_queue.add_mutually_exclusive_group()
    queue_action.add_argument("--enable", action="store_true", help="Turn the queue on for this machine")
    queue_action.add_argument("--disable", action="store_true", help="Turn the queue off; queued records are kept")
    queue_action.add_argument("--enqueue", action="store_true", help="Enqueue mutation from --file")
    queue_action.add_argument("--list", action="store_true", help="List queued mutations")
    queue_action.add_argument("--replay", action="store_true", help="Replay pending mutations against vault")
    queue_action.add_argument("--clear-applied", action="store_true", help="Clear applied and dismissed mutations from queue")
    queue_action.add_argument("--retry", metavar="MUTATION_ID", help="Set a reviewed conflict or failed mutation back to pending")
    queue_action.add_argument("--dismiss", metavar="MUTATION_ID", help="Dismiss a reviewed conflict or failed mutation")
    mutation_queue.add_argument("--status", choices=["pending", "applied", "conflict", "failed", "dismissed"], help="Filter status for --list")
    mutation_queue.add_argument("--file", default="-", help="JSON {action, source, payload, mutation_id?} for --enqueue, or - for stdin")
    devices = sub.add_parser("devices", help="Opt-in staged multi-device layout (off by default): detect, plan, apply, sync-once")
    devices_action = devices.add_mutually_exclusive_group()
    devices_action.add_argument("--detect", action="store_true", help="Describe this machine and the levels it is ready for; writes nothing")
    devices_action.add_argument("--plan", action="store_true", help="Show what --apply would store and the steps left to you; writes nothing")
    devices_action.add_argument("--apply", action="store_true", help="Store the chosen level in the runtime state; writes nothing in the vault")
    devices_action.add_argument("--sync-once", action="store_true", help="Run one bounded Git fetch/rebase + local sync turn (computers level only)")
    devices.add_argument("--level", choices=["solo", "phone", "computers"], help="solo: one computer; phone: + phone/tablet via file sync; computers: multiple computers via Git")
    devices.add_argument("--phone-sync", choices=["icloud", "obsidian-sync", "other"], help="How the phone sees the vault")
    devices.add_argument("--push", action="store_true", help="With --sync-once: push local commits after a clean rebase and local sync")
    context = sub.add_parser("context", help="Retrieve source-backed shared context")
    context.add_argument("--compact-json", action="store_true", help="Use compact UTF-8 when displaying the result as JSON")
    context.add_argument("query", nargs="?", help="Query; alternatively use --file")
    context.add_argument("--near-name", action="store_true", help="Expand a missing word to a unique nearby title or alias in local context")
    context.add_argument("--also", action="append", metavar="QUERY",
                         help="Search one additional wording in the same local scope and alternate unique results")
    context.add_argument("--file", help="JSON retrieval arguments, or - for stdin")
    context.add_argument("--harness", choices=("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi", "dsh", "openbot"), default="codex")
    context.add_argument("--project")
    context.add_argument("--audience", choices=("internal", "public"), default="internal")
    context.add_argument("--status", action="append", dest="statuses")
    context.add_argument("--limit", type=int, default=None)
    context.add_argument("--budget-chars", type=int, default=8000)
    context.add_argument("--no-sync", action="store_true", help="Read an existing index without writing to the vault or runtime")
    context.add_argument("--strip-fillers", action="store_true", help="Drop Turkish question wrappers in local context searches")
    context.add_argument("--share", choices=("top", "balanced"), default=None,
                         help="Budget sharing across matched records in local context: top (default) or balanced")
    context.add_argument("--list", action="store_true", dest="list_mode", help="Return a compact candidate list with short matching snippets instead of full note bodies")
    context.add_argument("--jev", action="store_true", help="Explicit optional remote advisor; requires state/jev.json and --project")
    review = sub.add_parser("jev-review", help="Advisory source review; never saves or approves a candidate")
    review.add_argument("--file", required=True, help="JSON proposal (maximum 24,000 characters)")
    review.add_argument("--project", required=True)
    memory = sub.add_parser("jev-memory", help="Optional typed memory triage; never writes or approves")
    memory.add_argument("--file", required=True, help="Source-backed JSON proposal, optional prior_record_ids (max 4)")
    memory.add_argument("--project", required=True)
    jev = sub.add_parser("jev", help="Read or set the optional remote advisor; never accepts a key")
    jev.add_argument("mode", choices=("status", "off", "shadow", "on"))
    jev.add_argument("--enable", action="append", choices=JEV_FEATURES, default=[])
    jev.add_argument("--disable", action="append", choices=JEV_FEATURES, default=[])
    # Python 3.14 expands help during add_argument. Attach the dynamic choices
    # afterwards so only explicit provider selection or Jev help loads the client.
    provider_option = jev.add_argument("--provider", metavar="PROVIDER")
    provider_option.choices = JEV_PROVIDERS
    provider_option.help = ("Choose explicitly: %(choices)s. Keys never select a provider. "
                            "Unmeasured models run in shadow even with jev on.")
    jev.add_argument("--base-url", dest="base_url",
                     help="Laya loopback URL or OpenAI-compatible API base URL (include /v1 if required)")
    jev.add_argument("--model", metavar="MODEL",
                     help="Laya checkpoint, OpenRouter Jev, Google gemini-decision-2 or gemini-decision-1, "
                     "OpenAI, Anthropic, or the model ID accepted by your OpenAI-compatible service")
    jev.add_argument("--check", action="store_true", help="with status: one GET /health to the local Laya server")
    jev_audit = sub.add_parser("jev-audit", help="Configure auto_context per-note audit logging (local, opt-in)")
    jev_audit.add_argument("mode", choices=("status", "on", "off"), help="Enable, disable, or show audit status")
    jev_audit.add_argument("--include-scores", action="store_true", help="Include per-note scores in audit log")
    jev_audit.add_argument("--no-include-scores", action="store_true", help="Exclude per-note scores from audit log")
    jev_audit.add_argument("--include-topical", action="store_true", help="Include topical gate score in audit log")
    jev_audit.add_argument("--no-include-topical", action="store_true", help="Exclude topical gate score from audit log")
    answer = sub.add_parser("jev-answer", help="Advisory answer claim verification against exact source quotes")
    answer.add_argument("--file", required=True, help="JSON list of claims (maximum 32,000 characters)")
    answer.add_argument("--project", required=True)
    preview = sub.add_parser("receipt-forget-preview", help="Inspect one receipt's local footprint (read-only)")
    forget = sub.add_parser("receipt-forget", help="Preview one receipt or explicitly forget it")
    action = forget.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true", help="Inspect without changing anything (default)")
    action.add_argument("--apply", action="store_true", help="Forget the selected receipt and refresh generated views")
    for command_parser in (preview, forget):
        selector = command_parser.add_mutually_exclusive_group(required=True)
        selector.add_argument("--event-id", help="Exact receipt event identifier")
        selector.add_argument("--hash", help="64-digit SHA-256 receipt filename stem")
    receipt = sub.add_parser("receipt", help="Submit an idempotent source-linked receipt")
    receipt.add_argument("--file", help="JSON input path, or - for stdin (default without receipt flags)")
    receipt.add_argument("--harness", choices=RECEIPT_HARNESSES, default=None)
    receipt.add_argument("--event-id", help="Required receipt event identifier in flag mode")
    receipt.add_argument("--summary", help="Receipt summary text, preserving literal newlines")
    receipt.add_argument("--summary-file", type=Path, metavar="PATH", help="Read the receipt summary from a UTF-8 file")
    receipt.add_argument("--evidence", choices=["none"], help="Explicitly declare work outside the vault")
    receipt.add_argument("--reason", help="A short reason for outside-vault work")
    receipt.add_argument("--ref", action="append", help="Vault-relative source path; repeat for multiple refs")
    receipt.add_argument("--link", action="append",
                         help="External result as an http(s) URL (pull request, published page); repeatable, never a vault source")
    receipt.add_argument("--session", help="Optional session identifier")
    update = sub.add_parser("task-update", help="Update task with expected revision")
    update.add_argument("--file", default="-", help="JSON {id, expected_revision, changes}")
    history = sub.add_parser("history", help="Read ordered revision snapshots for a record")
    history.add_argument("record_id")
    for report in (recap, history, journey):
        report.add_argument("--no-wait", action="store_true",
                            help="Fail immediately on a busy SQLite index instead of waiting for the lock")
    writes = sub.add_parser("session-writes", help="Read-only: sources a client session wrote, or sessions that wrote a source")
    who = writes.add_mutually_exclusive_group(required=True)
    who.add_argument("--session", help="Client session ID, hashed as the writer hashes it")
    who.add_argument("--session-key", help="24-hex session key, as receipts and the write log show it")
    who.add_argument("--harness", choices=tuple(WRITE_LOG_ENV),
                     help="This client's own session from the environment")
    who.add_argument("--source", help="Vault-relative note path: every session that wrote it")
    writes.add_argument("--client", help="With --session or --session-key: only this client's rows (claude, pi, codex, ...)")
    undo = sub.add_parser("session-undo", help="Preview session note restores and archives; apply only a reviewed plan")
    undo_mode = undo.add_mutually_exclusive_group()
    undo_mode.add_argument("--plan", action="store_true", help="Read-only preview (default)")
    undo_mode.add_argument("--apply", metavar="PLAN_ID", help="Apply exactly the preview with this digest")
    undo.add_argument("--note", help="Limit preview or application to this exact source")
    undo_who = undo.add_mutually_exclusive_group(required=True)
    undo_who.add_argument("--session", help="Client session ID (hashed as the writer hashes it) or 24-hex Receipt session key")
    undo_who.add_argument("--session-key", help="24-hex session key, as receipts and the write log show it")
    undo.add_argument("--client", help="Only this client's rows (required when the key has rows of several clients)")
    # Like context: the CLI never serves the private audience.
    undo.add_argument("--audience", choices=["public", "internal"], default="internal",
                      help="Leave out notes above this visibility (default internal)")
    writes.add_argument("--audience", choices=["public", "internal"], default="internal",
                        help="Leave out notes above this visibility (default internal)")
    pscope = sub.add_parser("project-scope", help="Manage folder project scopes in .beyin-projects.json")
    pscope.add_argument("action", choices=["list", "add", "remove", "prune"], nargs="?", default="list",
                        help="Action to perform: list, add, remove, prune")
    pscope.add_argument("--folder", help="Vault-relative folder path")
    pscope.add_argument("--project", help="Project identifier for the folder")
    pscope.add_argument("--shared-unscoped", choices=["on", "off"],
                        help="add only: toggle whether unassigned notes are visible in project scope")
    selftest_parser = sub.add_parser("selftest", help="Run vault-local read-only retrieval self-test")
    selftest_parser.add_argument("--questions", type=Path, help="Questions JSON path inside vault (default knowledge/v3/selftest.json)")
    selftest_parser.add_argument("--limit", type=int, default=5, help="Candidate retrieval limit (default 5)")
    selftest_parser.add_argument("--mode", choices=("candidates", "context"), default="candidates")
    selftest_parser.add_argument("--budget", type=int, help="Context-mode character budget (default 8000)")
    selftest_parser.add_argument("--audience", choices=("internal", "public"), default="internal", help="Retrieval audience")
    selftest_parser.add_argument("--add-question", help="Add a test query")
    selftest_parser.add_argument("--source", help="Vault-relative source note for --add-question")
    selftest_parser.add_argument("--sentence", help="Optional expected sentence snippet for --add-question")
    ingest_server = sub.add_parser("ingest-server", help="Local-first HTTP ingest server for mobile captures")
    ingest_server.add_argument("--host", default="127.0.0.1", help="Host interface to bind (default 127.0.0.1)")
    ingest_server.add_argument("--port", type=int, default=8484, help="Port to listen on (default 8484)")
    ingest_server.add_argument("--token-file", dest="token", type=ingest_token_file, metavar="PATH",
                               help="Read the Bearer token from a private file (created with a random token "
                                    "if missing), or from stdin with '-'; BEYIN_INGEST_TOKEN also works")
    ingest_server.add_argument("--token", dest="token", type=ingest_token_on_argv, metavar="TOKEN",
                               help="Works, with a warning: other local accounts can read the command line; "
                                    "prefer --token-file or BEYIN_INGEST_TOKEN")
    bridge = sub.add_parser("bridge", help="Manage global lifecycle bridge configuration")
    bridge.add_argument("--harness", choices=("claude", "codex", "antigravity", "opencode", "openbot"), required=True)
    bridge.add_argument("--project-root", type=Path, action="append", help="Project root to bridge (repeatable)")
    bridge.add_argument("--openbot-db", type=Path, help="Inspect an explicit offline, standalone OpenBot SQLite snapshot")
    bridge.add_argument("--install", action="store_true", help="Install global bridge hooks")
    bridge.add_argument("--uninstall", action="store_true", help="Uninstall global bridge hooks")
    bridge.add_argument("--print-config", action="store_true", help="Print global hook JSON without installing")
    bridge.add_argument("--event", choices=("SessionStart", "Stop", "PreCompact", "SessionEnd", "UserPromptSubmit"), action="append")
    bridge.add_argument("--context-chars", type=int, default=1500)
    bridge.add_argument("--replace", action="store_true", help="Overwrite an existing global bridge owned by another vault")
    observation = sub.add_parser("observation", help="Keep what the user showed in a session, or write the user's decision on it as a note")
    observation.add_argument("action", choices=("add", "list", "approve", "reject"))
    observation.add_argument("id", nargs="?", help="approve/reject: the observation id that list shows")
    observation.add_argument("--session", help="add: the Receipt session value of the hook, or the client session ID")
    observation.add_argument("--harness", choices=("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi", "dsh", "openbot"), help="add without --session: this client's session from the environment")
    observation.add_argument("--type", dest="observation_type", choices=("tendency", "reaction", "correction"))
    observation.add_argument("--text", help="add: your one-line reading of what the user showed (1-300 characters)")
    observation.add_argument("--quote", help="add: the user's exact words of this session (1-500 characters)")
    observation.add_argument("--reason", help="reject: why the user said no")
    observation.add_argument("--confirm", help="approve: the code that list shows beside the reading and quote the user said yes to")
    observation.add_argument("--all", action="store_true", help="list: also observations that have a decision")
    learn = sub.add_parser("learn", help="Stage or inspect learning candidates before distillation (RFC #368)")
    learn.add_argument("--candidate", help="Candidate learning content text")
    learn.add_argument("--source", default=None, help="Source file or note path linking to this learning")
    learn.add_argument("--scope", default=None, help="Scope of the learning: global or project name")
    learn.add_argument("--session", default="", help="Session ID associated with candidate")
    learn.add_argument("--list", action="store_true", help="List active candidates; --session limits the list to that session")
    learn.add_argument("--review", action="store_true", help="Read recent, source-checked receipt learning gaps without changing the vault or ledger")
    learn.add_argument("--resolve", choices=("distilled", "discarded"), default=None,
                       help="Resolve session candidates as distilled or discarded, optionally restricted to the exact --scope and --source")
    learn.add_argument("--all", action="store_true", help="When resolving or listing, apply across all sessions")
    ws = sub.add_parser("workspace", help="Unified workspace registry management (RFC #368 P0-C)")
    ws.add_argument("action", choices=["list", "create", "inspect", "connect", "disconnect", "archive", "unarchive", "plan", "provision"],
                    nargs="?", default="list",
                    help="Workspace action to perform (default: list)")
    ws.add_argument("workspace_id", nargs="?", default=None, help="Workspace identifier")
    ws.add_argument("--id", dest="explicit_id", default=None, help="Workspace identifier (flag form)")
    ws.add_argument("--name", help="Workspace display name")
    ws.add_argument("--kind", default=None, help="Workspace domain kind (software, learning, career, etc.)")
    ws.add_argument("--description", help="Workspace purpose or description")
    ws.add_argument("--rules", help="Initial custom workspace rules text for Kurallar.md")
    ws.add_argument("--source", help="Vault-relative source folder path to connect/disconnect")
    ws.add_argument("--dry-run", action="store_true", help="Preview workspace provisioning without making changes")
    ws.add_argument("--all", action="store_true", help="Include archived workspaces in listing")
    lint_parser = sub.add_parser("lint", help="Lint vault markdown notes for broken wikilinks and orphans (RFC #368 P0-E)")
    lint_parser.add_argument("--folder", default=None, help="Vault-relative folder to lint (default: entire vault)")
    moc_parser = sub.add_parser("moc", help="Generate or update Obsidian Map of Content (MOC) note (RFC #368 P0-E)")
    moc_parser.add_argument("--folder", default="knowledge", help="Vault-relative folder for MOC (default: knowledge)")
    moc_parser.add_argument("--file", default="MOC.md", help="Filename of MOC (default: MOC.md)")
    return root


def utf8_output():
    """Write this process's own output as UTF-8 (#594). A piped or redirected Windows console
    otherwise uses the ANSI code page (cp1254, cp1252): a Turkish character then fails on
    stdout or turns into an escape on stderr. An embedded call (return_result) never calls this:
    it prints nothing and the caller's streams stay as they are."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass  # the stream keeps its encoding; print_error still writes valid JSON


def readable_json(value, *, separators=None):
    """JSON with real characters (#587). Characters a terminal acts on, hides or reorders (control
    characters such as DEL and the C1 range, bidi and other format controls, line separators) and
    lone surrogates stay escaped, as ensure_ascii wrote them."""
    import unicodedata
    return "".join(json.dumps(ch)[1:-1] if unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Zl", "Zp") else ch
                   for ch in json.dumps(value, ensure_ascii=False, separators=separators))


def writes_utf8(stream):
    import codecs
    try:
        return codecs.lookup(getattr(stream, "encoding", None) or "ascii").name == "utf-8"
    except LookupError:
        return False


def print_error(error, stream, embedded=False):
    """An error object a person may read: real characters in UTF-8 (#587), not \\u escapes.
    Stays valid JSON either way; a stream that cannot take UTF-8 gets the escaped form.
    embedded: a call with return_result leaves the caller's streams as they are, so it writes
    real characters only to a stream that already writes UTF-8."""
    if not embedded:
        utf8_output()
    elif not writes_utf8(stream):
        print(json.dumps(error, ensure_ascii=True), file=stream)
        return
    try:
        print(readable_json(error), file=stream)
    except UnicodeEncodeError:
        print(json.dumps(error, ensure_ascii=True), file=stream)


def main(argv=None, return_result=False, outside_check=True):
    started = time.monotonic()
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8-sig")
    args_list = list(sys.argv[1:] if argv is None else argv)
    args = argparse.Namespace()
    argument_parser = parser(note_namespace=args, is_json="--json" in args_list, embedded=return_result,
                             typed=args_list)
    try:
        args = argument_parser.parse_args(args_list, namespace=args)
        receipt_flags = args.command == "receipt" and any(
            getattr(args, name) is not None for name in ("event_id", "summary", "summary_file", "ref", "link", "session", "evidence", "reason"))
        if receipt_flags:
            if not return_result:
                utf8_output()
            if args.file is not None:
                argument_parser.error("--file cannot be combined with receipt flags")
            if args.event_id is None:
                argument_parser.error("--event-id is required in flag mode")
            if args.summary is not None and args.summary_file is not None:
                argument_parser.error("use exactly one of --summary and --summary-file")
            if args.summary is None and args.summary_file is None:
                argument_parser.error("--summary or --summary-file is required in flag mode")
            if args.evidence == 'none':
                if not args.reason or args.ref:
                    argument_parser.error("--evidence none requires --reason and no --ref")
            elif args.reason:
                argument_parser.error("--reason requires --evidence none")
            elif not args.ref:
                argument_parser.error("--ref is required in flag mode (at least one)")
        if (args.command == "learn" and args.review and
                (args.candidate is not None or args.list or args.resolve or args.all or args.session
                 or args.scope is not None or args.source)):
            argument_parser.error("learn --review cannot be combined with other learn options")
        if args.command == "learn" and sum((args.candidate is not None, args.list, args.resolve is not None)) > 1:
            # One of the three ran and the others were dropped without a word.
            argument_parser.error("use only one of --candidate, --list and --resolve")
        if args.command == "observation":
            adding = args.action == "add"
            if ((args.id is None) != (args.action in ("add", "list"))
                    or (args.reason is not None) != (args.action == "reject")
                    or (args.confirm is not None) != (args.action == "approve")
                    or (args.all and args.action != "list")
                    or any((value is not None) != adding for value in (args.observation_type, args.text, args.quote))
                    or (not adding and (args.session is not None or args.harness is not None))):
                argument_parser.error(OBSERVATION_USAGE)
        if args.command == "journey" and args.no_wait and args.write:
            argument_parser.error("--no-wait cannot be combined with journey --write")
        if args.command == "doctor" and args.harness is not None and args.query is None:
            argument_parser.error("--harness requires --query")
        if args.command == "recap":
            # Usage errors, raised before any state is opened or synced.
            if args.days is not None and (args.since is not None or args.until is not None):
                args.usage_error("argument --days: not allowed with argument --since/--until")
            if args.since is not None and args.until is not None and recap_bounds_inverted(args.since, args.until):
                args.usage_error("argument --since: must not be after --until")
    except ArgumentParsingError as exc:
        error = {"error": "SystemExit", "message": str(exc)}
        if return_result:
            return error, 2
        print_error(error, sys.stderr)
        return 2
    except NoteUsageError as exc:
        result = {'status': 'usage_error', 'error': type(exc).__name__, 'message': str(exc)}
        if return_result:
            return result, 64
        print_error(result, sys.stdout)
        return 64
    state = sync = doctor_index_damage = context_refusal = None
    try:
        vault = args.vault.expanduser().resolve()
        if not vault.is_dir():
            raise ValueError("--vault must be an existing directory")
        if args.state is not None and _foreign_windows_drive_state(str(args.state)):
            raise ValueError("--state cannot be a Windows drive or network path on POSIX. Pass a local --state path.")
        state = (args.state.expanduser() if args.state else default_state(vault)).resolve()
        if state_inside_vault(state, vault):
            raise ValueError("--state must be outside the vault")
        if args.command == "rehber":  # listed for --help; beyin.py answers it before it loads this CLI
            raise ValueError("use beyin.py rehber <name>")
        if args.command == "hook":
            sys.dont_write_bytecode = True
            _ensure_scripts_path()
            from beyin_v3_hook import run_prompt_context
            result = run_prompt_context(vault, state, args.harness, args.budget_ms, started)
            if return_result:
                return result, 0
            print(json.dumps(result))
            return 0
        read_only_context = args.command == "context" and args.no_sync
        context_selftest = args.command == "selftest" and args.mode == "context"
        if args.command == "selftest" and args.budget is not None and (not context_selftest or args.budget < 0):
            raise ValueError("--budget requires --mode context and a nonnegative value")
        if context_selftest and args.add_question:
            raise ValueError("--add-question cannot be combined with --mode context")
        read_only_doctor = args.command == "doctor"
        if read_only_doctor:
            refusal = _listing_refusal(state)
            if refusal is not None:
                refusal.beyin_hint = STATE_LISTING_REFUSED_HINT
                raise refusal
        read_only_review = args.command == "learn" and args.review
        dry_checkpoint = args.command == "checkpoint" and args.dry_run
        skill_plan = args.command == "skill-import" and args.plan
        if skill_plan or context_selftest or read_only_context or read_only_doctor or read_only_review or args.command in ("parts", "triage", "feedback", "session-writes", "session-undo", "receipt-forget-preview", "receipt-forget") or dry_checkpoint:
            # The source CLI can run without the installed entry point, which
            # already disables bytecode. Merely importing runtime code must not write.
            sys.dont_write_bytecode = True
        if os.path.exists(state / "memory.sqlite3-journal"):
            _ensure_scripts_path()
            from beyin_v3_hook_done import recover_index
            recover_index(state)
        # Before any index, engine or queue is opened; after the bytecode switch, since the check
        # imports runtime modules (a dry-run checkpoint must not leave a cache behind).
        # The local web page is the owner's own door, like Yakala: it passes outside_check=False.
        inputs, policy = refuse_outside_secret(args, receipt_flags, vault, state) if outside_check else ({}, None)

        def request_json(filename):
            return inputs.pop("--file") if "--file" in inputs else read_json(filename)

        if args.command == "receipt":
            harness = args.harness or "codex"
            if args.harness is None and not receipt_flags:
                # Reject an invalid JSON harness before opening the writable index.
                payload = request_json(args.file if args.file is not None else "-")
                if isinstance(payload, dict) and "harness" in payload:
                    raw_harness = payload["harness"]
                    if not isinstance(raw_harness, str) or raw_harness not in RECEIPT_HARNESSES:
                        raise ValueError("invalid receipt harness")
                    harness = raw_harness
        if read_only_context and args.jev:
            raise ValueError("context --no-sync cannot be combined with --jev")
        if args.command == "context" and args.list_mode and args.jev:
            raise ValueError("--list is only available for local context")
        if args.command == "context" and args.also:
            if args.jev or args.file:
                raise ValueError("--also requires local context with a positional query")
            if len(args.also) != 1 or not args.also[0].strip():
                raise ValueError("--also accepts one nonempty alternate query")
        sync = None
        if args.command in ("recap", "hafta", "history", "journey", "sync", "recover-views", "receipt", "task-update", "note-create",
                            "note-edit", "homepage-create", "task-create", "context", "jev-review", "jev-answer",
                            "jev-memory", "checkpoint", "observation"):  # these open the index before the rest does below
            refuse_unscanned_copy(state, vault)
        if args.command in ("recap", "history", "journey"):
            # A busy index must never bypass the source refresh, even for read-only reports.
            sync = load_sync()(vault, state, busy_timeout=0 if args.no_wait else None)
        elif ((args.command in ("sync", "hafta", "recover-views", "receipt", "task-update", "note-create", "note-edit",
                                "homepage-create", "task-create", "context", "jev-review", "jev-answer", "jev-memory")
               and not read_only_context) or (args.command == "observation" and args.action in ("approve", "reject"))):
            try:
                sync = load_sync()(vault, state)
            except (OSError, sqlite3.Error) as exc:
                if args.command != "context" or args.jev or not state_write_refused(exc, state):
                    raise
                context_refusal = exc  # a sandboxed client may still read the index: answered as --no-sync is
        if args.command == "note-read":
            sync = note_reader(vault, state)
        if sync is not None and policy:
            sync.secret_policy = policy
        if writes_source(args) and write_log_client() is not None:
            sync.writes = []
        store = None
        if sync is not None:
            # SyncEngine has already loaded the runtime and opened its MemoryStore.
            # context, recap and history still call runtime helpers; the module is already loaded.
            store = sync.store
            import beyin_v3 as engine
        else:
            # The advisor switch reads and writes one small file; it needs no index or sync engine.
            engine = load_engine() if not context_selftest and not skill_plan and args.command not in ("parts", "jev", "project-scope", "ingest-server", "bridge", "chat-trace", "mutation-queue", "devices", "workspace", "lint", "moc", "triage", "feedback", "checkpoint", "session-writes", "session-undo", "receipt-forget-preview", "receipt-forget", "scheduled-check") else None
            database = state / "memory.sqlite3"
            doctor_without_index = read_only_doctor and not (database.exists() or database.is_symlink())
            if engine and not doctor_without_index and args.command != "hook-reconcile":
                refuse_unscanned_copy(state, vault)
            if engine and not doctor_without_index:
                # These only list or measure; they neither write the index nor wait for its lock (#1739).
                read_only_list = (args.command == "audit" or (args.command == "observation" and args.action == "list")
                                  or (args.command == "learn" and args.list and not args.resolve and not args.candidate))
                try:
                    store = engine.MemoryStore(state, vault, read_only=(read_only_context or read_only_doctor
                                                                        or read_only_review or read_only_list
                                                                        or context_refusal is not None))
                    if read_only_list and not synced_index(store):
                        store = engine.MemoryStore(state, vault)
                except sqlite3.OperationalError as exc:
                    if args.command != "state-compact" or not index_locked(exc):
                        raise
                except ValueError as exc:
                    if not read_only_doctor and index_locked(exc.__cause__):
                        raise exc.__cause__ from None  # it has waited for the lock already
                    if context_refusal is not None and str(exc) == "read-only runtime is not initialized":
                        raise context_refusal from None  # no index to fall back to: the refusal is the news
                    if read_only_list:
                        # No index yet, or another vault's: open it as before, which creates it or names the problem.
                        store = engine.MemoryStore(state, vault)
                    # A database file that exists but was never initialized is reported like a
                    # missing index; doctor must not create the schema to answer.
                    elif not read_only_doctor or str(exc) != "read-only runtime is not initialized":
                        raise
                    if type(exc.__cause__) is sqlite3.DatabaseError and damaged_index(state):
                        doctor_index_damage = exc.__cause__  # named below, with the rebuild step
        if args.command == "bridge":
            if sum([bool(args.print_config), bool(args.install), bool(args.uninstall)]) > 1:
                argument_parser.error("--print-config, --install, and --uninstall are mutually exclusive")
            _ensure_scripts_path()
            import beyin_v3_bridge as bridge_mod
            events = list(dict.fromkeys(args.event or bridge_mod.EVENTS))
            if args.harness == "antigravity":
                events = [e for e in events if e in bridge_mod.ANTIGRAVITY.values()]
                if not events:
                    argument_parser.error("Antigravity offers only SessionStart and Stop")
            if not return_result:  # an embedded call leaves the caller's streams as they are
                bridge_mod.utf8_result()
            if args.uninstall:
                if args.harness == "openbot":
                    if not args.project_root:
                        argument_parser.error("--project-root is required with --uninstall for openbot")
                    result = bridge_mod.uninstall_bridge(args.harness, vault=vault, state=state, roots=args.project_root)
                else:
                    result = bridge_mod.uninstall_bridge(args.harness, state=state, vault=vault)
            elif args.install:
                if not args.project_root:
                    argument_parser.error("--project-root is required with --install")
                result = bridge_mod.install_bridge(vault, state, args.harness, args.project_root, events, args.context_chars, replace=args.replace, openbot_db=args.openbot_db)
            elif args.print_config:
                if not args.project_root:
                    argument_parser.error("--project-root is required with --print-config")
                bridge_args = ["--vault", str(vault), "--state", str(state), "--harness", args.harness,
                               "--context-chars", str(args.context_chars), "--print-config"]
                if args.replace: bridge_args.append("--replace")
                for r in args.project_root: bridge_args.extend(["--project-root", str(r)])
                if args.openbot_db is not None:
                    bridge_args.extend(["--openbot-db", str(args.openbot_db)])
                for event in events: bridge_args.extend(["--event", event])
                code = bridge_mod.main(bridge_args)
                if return_result:
                    return None, code
                return code
            else:
                argument_parser.error("specify one of --install, --uninstall, or --print-config")
            if return_result:
                return result, 0
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        elif args.command == "ingest-server":
            _ensure_scripts_path()
            import beyin_v3_ingest_server
            utf8_output()
            beyin_v3_ingest_server.run_server(vault, host=args.host, port=args.port, token=args.token)
            return 0
        elif args.command == "init":
            result = {"initialized": True, "state": str(state), "network": False,
                      "hooks_installed": False, "optional_provider": None}
        elif args.command == "parts":
            _ensure_scripts_path()
            import beyin_v3_parts as parts
            result = parts.status(vault)
        elif args.command == "preferences":
            _ensure_scripts_path()
            import beyin_v3_preferences as preferences
            settings_notices = []

            def sibling_setting(read, option, name):
                # Changing this setting validates its file before anything is saved; a damaged
                # file for a setting left alone is named instead of blocking every other change.
                if getattr(args, option) is not None:
                    return read(vault)
                try:
                    return read(vault)
                except (ValueError, OSError, RecursionError) as exc:
                    settings_notices.append(name + ' geçersiz, bu ayar okunamadı; dosyayı düzeltin ya da silin: ' +
                                            (type(exc).__name__ + ': ' + str(exc))[:240])
                    return None

            note_language = sibling_setting(preferences.read_note_language, 'note_language', '.beyin-note-language.json')
            if args.note_language is not None:
                preferences.note_language_tag(args.note_language)
            daily_layout = sibling_setting(preferences.read_daily_layout, 'daily_layout', '.beyin-daily-layout.json')
            person_template = sibling_setting(preferences.read_person_template, 'person_template',
                                              '.beyin-person-template.json')
            import beyin_v3_companion as companion
            limits = {name: value for name, value in (('Last-Session.md', args.last_session_chars),
                                                      ('Threads.md', args.threads_chars)) if value is not None}
            import beyin_v3_hygiene as hygiene
            hygiene_changes = {key: getattr(args, key) == 'on' for key in ('word_cap_warning', 'folder_questions', 'promotion')
                               if getattr(args, key) is not None}
            if args.max_words is not None:
                hygiene_changes['max_words'] = args.max_words
            inbox_changes = {key: value for key, value in (
                ('enabled', None if args.inbox_report is None else args.inbox_report == 'on'),
                ('max_items', args.inbox_max_items), ('max_days', args.inbox_max_days),
                ('folders', None if args.inbox_folder is None else [name for name in args.inbox_folder if name]))
                if value is not None}
            if inbox_changes:  # validated before anything is saved
                current_inbox, inbox_valid = hygiene.read_inbox_settings(state)
                if not inbox_valid:
                    raise ValueError('inbox-report.json in the runtime state is invalid; fix or remove it first')
                hygiene.check_inbox_settings(dict(current_inbox, **inbox_changes))
            import beyin_v3_index as index_settings
            # A name in the built-in privacy filter stays closed whatever the user's lists say. Taking it
            # off a list that holds it is still saved; asking to open it saves nothing and says why.
            from beyin_v3 import sensitive_excluded
            filtered_names = list(dict.fromkeys(
                name for name in (*args.index_include_dir, *args.index_include_root_dir) if sensitive_excluded(name)))
            if filtered_names:
                listed = {index_settings.dir_key(name) for name in index_settings.read(state, vault)[0]}
                root_listed = {index_settings.dir_key(name) for name in index_settings.read_root(state, vault)[0]}
                args.index_include_dir = [name for name in args.index_include_dir
                                          if name not in filtered_names or index_settings.dir_key(name) in listed]
                args.index_include_root_dir = [name for name in args.index_include_root_dir
                                               if name not in filtered_names or index_settings.dir_key(name) in root_listed]
            index_changes = bool(args.index_exclude_dir or args.index_include_dir
                                 or args.index_exclude_root_dir or args.index_include_root_dir)
            if index_changes:  # validated before anything is saved
                index_settings.plan_lists(state, vault, args.index_exclude_dir, args.index_include_dir,
                                          args.index_exclude_root_dir, args.index_include_root_dir)
            if hygiene_changes:  # validated before anything is saved, like the companion limits
                current_hygiene, hygiene_valid = hygiene.read_settings(state)
                if not hygiene_valid:
                    raise ValueError('hygiene.json in the runtime state is invalid; fix or remove it first')
                hygiene.check_settings(dict(current_hygiene, **hygiene_changes))
            if args.companion_context_chars is not None:  # validated before anything is saved
                current_context, context_valid = companion.read_context(state)
                if not context_valid:
                    raise ValueError(companion.CONTEXT_FILE + ' in the runtime state is invalid; fix or remove it first')
                companion.check_context(dict(current_context, context_chars=args.companion_context_chars))
            if limits:  # validate before anything is saved, so a bad value changes nothing
                current_limits, limits_valid = companion.read_limits(state)
                if not limits_valid:
                    raise ValueError('companion-limits.json in the runtime state is invalid; fix or remove it first')
                companion.check_limits(dict(current_limits, **limits))
            if args.context_share is not None:  # validated before anything is saved
                _, share_valid = preferences.read_context_share(state)
                if not share_valid:
                    raise ValueError(preferences.CONTEXT_SHARE_FILE + ' in the runtime state is invalid; fix or remove it first')
            if args.receipt_notice == 'on':  # validated before anything is saved, as receipt_notice() checks it
                try:
                    marker = (Path(state) / 'receipt-notice.enabled').lstat()
                except FileNotFoundError:
                    marker = None
                if marker is not None and (preferences._is_redirected_or_nonregular(marker) or marker.st_size != 0):
                    raise ValueError('receipt-notice.enabled must be an empty regular file')
            import beyin_v3_releases as releases
            release_notice = ''
            try:
                update_notifications = releases.preferences(state)
            except (ValueError, OSError, RecursionError) as exc:
                # Preference options default to None, False or an empty list. Zero
                # and an empty string are explicit values for some settings.
                if any(value is not None and value is not False and value != []
                       for key, value in vars(args).items() if key not in ('command', 'vault', 'state', 'json')):
                    raise releases.ReleaseError(
                        'invalid_update_preferences: release-preferences.json in the runtime state is invalid; '
                        'fix or remove it first') from exc
                update_notifications = {'effective': False}
                release_notice = 'release-preferences.json geçersiz; sürüm bildirimi kapalı sayılıyor.'
            # Context-fill config (issue #685): machine-local in state/context-fill.json
            import beyin_v3_context_fill as context_fill
            fill_changes = {}
            if args.context_fill is not None:
                fill_changes['enabled'] = args.context_fill == 'on'
            if args.context_fill_first is not None:
                if not 1000 <= args.context_fill_first <= 1000000:
                    raise ValueError('--context-fill-first must be between 1000 and 1000000')
                fill_changes['first_threshold'] = args.context_fill_first
            if args.context_fill_repeat is not None:
                if not 1000 <= args.context_fill_repeat <= 1000000:
                    raise ValueError('--context-fill-repeat must be between 1000 and 1000000')
                fill_changes['repeat_threshold'] = args.context_fill_repeat
            if fill_changes:  # validated before anything is saved, like hygiene and context-share
                current_fill, fill_valid = context_fill.read_config(state)
                if not fill_valid:
                    raise ValueError(context_fill.CONTEXT_FILL_FILE + ' in the runtime state is invalid; fix or remove it first')
                context_fill.check_config(dict(current_fill, **fill_changes))
            # The flag of these four switches also repairs a damaged file (#1770). A file that cannot be
            # kept refuses here, before anything is saved; the others are kept before the first state write.
            damaged = []
            if args.parallel_sessions is not None:
                import beyin_v3_parallel as parallel
                damaged.append(preferences.damaged_switch(state, parallel.SETTINGS_FILE, parallel.read_settings))
            if args.context_dedupe is not None:
                import beyin_v3_dedupe as dedupe
                damaged.append(preferences.damaged_switch(state, dedupe.SETTINGS_FILE, dedupe.read_file))
            if args.project_context is not None:
                from beyin_v3_bridge import project_context_settings
                damaged.append(preferences.damaged_switch(state, 'project-context.json', project_context_settings))
            if args.hermes_attended_platform or args.hermes_unattended_platform or args.hermes_reset_platforms:
                try:
                    import beyin_v3_hermes as hermes_settings
                    damaged.append(preferences.damaged_switch(state, hermes_settings.SETTINGS_FILE,
                                                              hermes_settings.read_platforms))
                except ImportError:
                    pass  # named below, where the setting is written
            changes = {key: getattr(args, key) for key in ('interval_minutes', 'context_mode', 'context_chars') if getattr(args, key) is not None}
            if args.auto_sync is not None:
                changes['auto_sync'] = args.auto_sync == 'on'
            if args.secret_filter is not None:
                changes['secret_filter'] = args.secret_filter == 'on'
            import beyin_v3_exclusions as exclusions
            exclusion_notice = None
            if args.exclude_component or args.include_component:
                exclude_args = [name.replace('\\', '/') for name in args.exclude_component]
                include_args = [name.replace('\\', '/') for name in args.include_component]
                exclusions.validate_exclusions(exclude_args + include_args)
                current_excluded = set(exclusions.read_exclusions(vault))
                current_excluded.update(exclude_args)
                current_excluded.difference_update(include_args)
                exclusion_notice = ('Hariç tutma tercihleri kaydedildi; daha yeni bir sürüme güncellenince ya da '
                                    'kurucu (scripts/install_v3.py) yeniden çalıştırılınca uygulanır.')
            else:
                # A hand-edited typo must not block unrelated preference changes.
                try:
                    result_excluded = exclusions.read_exclusions(vault)
                except (ValueError, OSError) as exc:
                    result_excluded, exclusion_notice = [], 'Hariç tutma dosyası geçersiz: ' + str(exc)
            set_aside = settings = None
            opening_was_default = companion.default_opening(state, vault)
            try:
                if args.profile and hasattr(preferences, 'replace_invalid'):
                    # A whole profile is an explicit replacement: a damaged file is kept beside it,
                    # never merged or deleted, and stays in place until the new values are valid and
                    # written. Its secret filter choice survives when still readable; an unknown one
                    # is set to on, the side that never sends an unscreened secret.
                    settings, set_aside = preferences.replace_invalid(vault, changes, args.profile)
                if settings is None:
                    settings = preferences.save(vault, changes, args.profile) if changes or args.profile else preferences.read(vault)
            except (ValueError, OSError) as exc:
                try:  # a refused value from this command needs no hint; a damaged file gets the way out
                    preferences.read(vault)
                except (ValueError, OSError):
                    path = vault / '.beyin-preferences.json'
                    exc.beyin_file = str(path)
                    if path.is_file() and not path.is_symlink():  # a profile replaces only a plain file
                        exc.beyin_hint = DAMAGED_REPAIRS['.beyin-preferences.json']
                raise
            if args.exclude_component or args.include_component:  # saved only after every value above is valid
                result_excluded = exclusions.save_exclusions(vault, current_excluded)
            result = {'status': 'saved' if changes or args.profile or (args.exclude_component or args.include_component) else 'current',
                      'preferences': settings, 'excluded_components': result_excluded,
                      'model_calls': False, 'timer_installed': False}
            for path in filter(None, damaged):
                settings_notices.append(path.name + ' bozuktu; eski hali ' + preferences._keep_beside(path, link=False).name +
                                        ' adıyla yanında saklandı.')
            if fill_changes:
                cfg = dict(current_fill, **fill_changes)
                context_fill.save_config(state, cfg)
                result.update(status='saved', context_fill=cfg)
            else:
                result['context_fill'], fill_valid = context_fill.read_config(state)
                if not fill_valid:
                    result['context_fill_notice'] = 'context-fill.json geçersiz; bağlam doluluk hatırlatması kapalı sayılıyor.'
            result['note_language'] = note_language
            if args.note_language is not None:
                result['note_language'] = preferences.save_note_language(vault, args.note_language)
                result['status'] = 'saved'
            result['daily_layout'] = daily_layout
            if args.daily_layout is not None:
                result['daily_layout'] = preferences.save_daily_layout(vault, args.daily_layout)
                result['status'] = 'saved'
            result['person_template'] = person_template
            if args.person_template is not None:
                result['person_template'] = preferences.save_person_template(vault, args.person_template)
                result['status'] = 'saved'
            if set_aside is not None:
                result['preferences_set_aside'] = set_aside
                settings_notices.append('Bozuk .beyin-preferences.json ' + set_aside + ' adıyla saklandı; seçilen profil '
                                        'yerine yazıldı. Sır süzgeci: ' + ('açık' if settings['secret_filter'] else 'kapalı') + '.')
            if settings_notices:
                result['settings_notices'] = settings_notices
            if exclusion_notice:
                result['exclusion_notice'] = exclusion_notice
            # Machine-local like update notifications: rollback-safe, outside the vault schema.
            result['companion_limits'] = companion.save_limits(state, limits) if limits else companion.read_limits(state)[0]
            if limits:
                result['status'] = 'saved'
            # Machine-local like the limits (#140): a larger opening budget must survive a rollback.
            if args.companion_context_chars is not None:
                result['companion_context'] = companion.save_context(state, args.companion_context_chars)
                result['status'] = 'saved'
            else:
                result['companion_context'], context_valid = companion.read_context(state)
                if not context_valid:
                    result['companion_context_notice'] = companion.CONTEXT_FILE + ' geçersiz; oturum başı bağlamı context_chars ile sınırlı.'
                if companion.default_opening(state, vault):
                    result['companion_context_default'] = companion.DEFAULT_OPENING
                elif opening_was_default and args.context_chars is None and settings['context_mode'] != 'off':  # never shrink it silently
                    result['companion_context_notice'] = (
                        f"Tercih dosyası oluştu: Claude Code ve Codex'te oturum başı bağlamı artık {settings['context_chars']} karakter. "
                        f'{companion.DEFAULT_OPENING} için: beyin.py preferences --companion-context-chars {companion.DEFAULT_OPENING}')
            widest = max(result['companion_context']['context_chars'], settings['context_chars'])
            if companion.client_budget('claude', widest) < widest:  # #175: say so instead of silently using less
                result['client_context_notice'] = (f"Claude Code ve Codex oturumlarında otomatik bağlam {companion.client_budget('claude', widest)} "
                                                   'karakterde tutulur: Claude Code 10.000 karakteri, Codex yaklaşık 10.000 baytı '
                                                   'aşan hook bağlamını dosyaya taşıyıp modele yalnız bir önizleme gösterir.')
            if args.update_notifications is not None:
                update_notifications = releases.preferences(state, args.update_notifications == 'on')
                result['status'] = 'saved'
            result['update_notifications'] = update_notifications
            if release_notice:
                result['update_notifications_notice'] = release_notice
            from beyin_v3_bridge import project_context_settings, save_project_context
            if args.project_context is not None:
                save_project_context(state, args.project_context == 'on')
                result['status'] = 'saved'
            project_on, project_valid = project_context_settings(state)
            result['project_context'] = 'on' if project_on else 'off'
            if not project_valid:
                result['project_context_notice'] = 'project-context.json geçersiz; proje oturum başı bağlamı kapalı sayılıyor.'
            # Machine-local and rollback-safe like companion limits: never a .beyin-preferences.json key.
            if hygiene_changes:
                result['hygiene'] = hygiene.save_settings(state, hygiene_changes)
                result['status'] = 'saved'
            else:
                result['hygiene'], hygiene_valid = hygiene.read_settings(state)
                if not hygiene_valid:
                    result['hygiene_notice'] = 'hygiene.json geçersiz; tüm hijyen sinyalleri kapalı sayılıyor.'
            if inbox_changes:
                result['inbox_report'] = hygiene.save_inbox_settings(state, inbox_changes)
                result['status'] = 'saved'
            else:
                result['inbox_report'], inbox_valid = hygiene.read_inbox_settings(state)
                if not inbox_valid:
                    result['inbox_report_notice'] = 'inbox-report.json geçersiz; gelen kutusu raporu kapalı sayılıyor.'
            # Machine-local index settings (state/index.json and state/index-root.json);
            # a release before either file ignores it.
            if index_changes:
                index_settings.save(state, vault, args.index_exclude_dir, args.index_include_dir,
                                    args.index_exclude_root_dir, args.index_include_root_dir)
            index_report = index_settings.exclusions(state, vault)[1]
            if index_report is not None:  # a vault that never set either keeps its exact output
                result['index_exclusions'] = {key: value for key, value in index_report.items()
                                              if key not in ('pruned', 'pruned_dirs')}
            if index_changes:
                result['index_exclusions_notice'] = 'Klasör hariç tutma listesi kaydedildi; bir sonraki sync ile uygulanır.'
                result['status'] = 'saved'
            elif index_report is not None and 'error' in index_report:
                root_error, error = index_report.get('root_error'), index_report['error']
                bad_file = (index_settings.CONFIG_NAME if root_error is None
                            else index_settings.ROOT_CONFIG_NAME
                            if error == f'{index_settings.ROOT_CONFIG_NAME}: {root_error}'
                            else f'{index_settings.CONFIG_NAME} / {index_settings.ROOT_CONFIG_NAME}')
                result['index_exclusions_notice'] = (
                    bad_file + ' geçersiz; listede okunabilen adlar ve son taramanın '
                    'dışarıda tuttuğu klasörler indeks dışında kalmaya devam ediyor.')
            if filtered_names:
                result['index_include_blocked'] = filtered_names
                result['index_include_notice'] = (
                    'Bu ad yerleşik gizlilik süzgecinde: ' + ', '.join(filtered_names) + '. Bu seçenek onu aramaya açamaz; '
                    'klasör aranmaz ve hatırlanmaz. Aranmasını istediğiniz notu başka bir klasöre taşıyın ya da klasörün '
                    'adını değiştirin.')
            # Machine-local (#170): an older release would reject a new .beyin-preferences.json key.
            import beyin_v3_parallel as parallel
            if args.parallel_sessions is not None:
                parallel.save_settings(state, args.parallel_sessions == 'on')
                result['status'] = 'saved'
            parallel_on, parallel_valid = parallel.read_settings(state)
            result['parallel_sessions'] = 'on' if parallel_on else 'off'
            if not parallel_valid:
                result['parallel_sessions_notice'] = 'parallel-sessions.json geçersiz; paralel oturum bildirimi kapalı sayılıyor.'
            from beyin_v3_checkpoint import goal_setting
            result['session_goal'] = 'on' if goal_setting(state, args.session_goal) else 'off'
            if args.session_goal is not None:
                result['status'] = 'saved'
            # Machine-local context deduplication (#363)
            import beyin_v3_dedupe as dedupe
            if args.context_dedupe is not None:
                dedupe.save_settings(state, args.context_dedupe == 'on')
                result['status'] = 'saved'
            dedupe_on, dedupe_valid = dedupe.read_settings(state)
            result['context_dedupe'] = 'on' if dedupe_on else 'off'
            if not dedupe_valid:
                result['context_dedupe_notice'] = 'context-dedupe.json geçersiz; oturum içi tekrar önleme kapalı sayılıyor.'
            # Machine-local context budget sharing (#975); never a .beyin-preferences.json key.
            if args.context_share is not None:
                result['context_share'] = preferences.save_context_share(state, args.context_share)
                result['status'] = 'saved'
            else:
                share_mode, share_valid = preferences.read_context_share(state)
                result['context_share'] = share_mode
                if not share_valid:
                    result['context_share_notice'] = 'context-share.json geçersiz; bağlam paylaşımı varsayılan (top) olarak kullanılıyor.'
            result['receipt_notice'] = 'on' if preferences.receipt_notice(state, args.receipt_notice) else 'off'
            if args.receipt_notice is not None:
                result['status'] = 'saved'
            # Machine-local Hermes platform settings (state/hermes-platforms.json, #350)
            try:
                import beyin_v3_hermes as hermes_settings
                if args.hermes_attended_platform or args.hermes_unattended_platform or args.hermes_reset_platforms:
                    result['hermes_platforms'] = hermes_settings.save_platforms(
                        state,
                        attended=args.hermes_attended_platform,
                        unattended=args.hermes_unattended_platform,
                        reset=args.hermes_reset_platforms
                    )
                    result['status'] = 'saved'
                else:
                    h_conf, h_valid = hermes_settings.read_platforms(state, vault)
                    effective = sorted(hermes_settings.resolve_unattended_platforms(vault, state))
                    result['hermes_platforms'] = {**h_conf, 'effective_unattended': effective}
                    if not h_valid:
                        result['hermes_platforms_notice'] = 'hermes-platforms.json geçersiz; varsayılan platformlar kullanılıyor.'
            except ImportError:
                if args.hermes_attended_platform or args.hermes_unattended_platform or args.hermes_reset_platforms:
                    raise ValueError("Hermes platform settings module is unavailable; reinstall the vault")
            env_overrides = read_env_overrides()
            if env_overrides:
                result['env_overrides'] = env_overrides
        elif args.command == "jev":
            options = {key: value for key, value in (("base_url", args.base_url), ("model", args.model)) if value is not None}
            if args.mode == "status":
                if args.enable or args.disable or args.provider or options:
                    raise ValueError("jev status reads only; use jev off/shadow/on with --enable/--disable/--provider")
                result = jev_client().status(state)
                if args.check:
                    result["server"] = jev_client().probe(state)
                result["context_mode"] = jev_context_mode(vault)
                policy = jev_remote_policy(vault)
                if policy["status"] != "absent":  # without the file the JSON stays as before
                    result["remote_policy"] = policy
                result = jev_advice(result)
            else:
                if args.check:
                    raise ValueError("--check works only with jev status")
                try:
                    result = jev_client().set_mode(state, args.mode, enable=args.enable, disable=args.disable,
                                                   provider=args.provider, laya=options or None)
                except ValueError as exc:
                    # Each provider validates its own model. Preserve the legacy CLI usage error
                    # for unknown names without restricting model IDs accepted by other providers.
                    if (args.model is not None and args.model not in JevModels(LAYA_MODELS)
                            and str(exc) in ("openrouter_model_invalid", "google_model_invalid", "openai_model_invalid",
                                             "laya_option_invalid", "laya_option_requires_laya_provider")):
                        shown = "(value not repeated)" if jev_client().is_known_key(state, args.model) else repr(args.model)
                        argument_parser.error(f"argument --model: invalid choice: {shown} "
                                              "(choose from 'multilingual', 'english')")
                    raise
                result["context_mode"] = jev_context_mode(vault)
                result = jev_advice(result)
                result["changed"] = True
        elif args.command == "jev-audit":
            result = jev_audit_config(state, args.mode, args.include_scores, args.no_include_scores,
                                      args.include_topical, args.no_include_topical)
            result["changed"] = args.mode != "status"
        elif args.command == "hook-reconcile":
            result = hook_reconcile(vault, state, force=getattr(args, 'force', False))
        elif args.command == "doctor":
            _ensure_scripts_path()
            from beyin_v3_hook_done import summary as hook_done_summary
            # A damaged settings or state file is named with its repair, one needs-attention item
            # each, and the rest of doctor still runs (it is the command every hook notice names).
            damaged = []
            done = {'acknowledged_events': 0, 'lifecycle': {}}  # unknown while the index is damaged
            if doctor_index_damage is None:
                try:
                    done = hook_done_summary(state, ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi'))
                except sqlite3.DatabaseError as exc:
                    if type(exc) is not sqlite3.DatabaseError or not damaged_index(state):
                        raise
                    doctor_index_damage = exc
            if doctor_index_damage is not None:
                store = None  # every later section reports without the index
                damaged.append(damaged_entry('memory.sqlite3', 'state', doctor_index_damage))
            result = {"pending_events": len(list((state / "hook-queue").glob("*.json"))),
                      "quarantined_hook_events": sum(1 for _ in (state / "hook-queue").glob("*.invalid")),
                      **done}
            # .beyin-parts.json: a file that cannot be read, or an entry this release cannot apply,
            # holds the parts it switches (they do not run). These keys are absent without the file.
            try:
                import beyin_v3_parts as parts_module
                switches = parts_module.read_switches(vault)
                ownership = parts_module.hook_states(switches)
            except Exception as exc:  # a half-applied update: reported, never hiding the rest of doctor
                from beyin_v3_preferences import receipt_gate_enabled
                gate = receipt_gate_enabled(vault)
                result['parts_file'] = {'status': 'unavailable', 'error': type(exc).__name__}
            else:
                gate = 'jobs/receipt-gate' not in parts_module.stopped(switches)
                if ownership:
                    result['hook_ownership'] = ownership
                if 'jobs/receipt-gate' in switches['off']:
                    result['parts_off'] = switches['off']
                if switches['error']:
                    damaged.append(damaged_entry(parts_module.PARTS_FILE, 'vault', ValueError(
                        switches['error'].removeprefix(parts_module.PARTS_FILE + ': ')), vault / parts_module.PARTS_FILE))
                elif switches['held']:
                    result['parts_held'] = switches['held']
            try:  # information only (#1534); absent when no prompt ran out of time
                from beyin_v3_hook import TIMEOUT_LOG_DAYS, recent_timeouts
                timeouts = recent_timeouts(state)
                if timeouts:
                    result['context_timeouts'] = {'days': TIMEOUT_LOG_DAYS, 'count': len(timeouts), 'last_at': timeouts[-1]}
            except ImportError:
                pass  # an interrupted update can leave an older hook module beside this CLI
            if done['lifecycle'].get('claude', {}).get('events'):  # other clients keep no such record (#1534)
                try:
                    from beyin_v3_chat_backfill import hook_times
                    result['claude_hook_times'] = hook_times(vault, state)
                except Exception:  # information only: never hides the rest of doctor, never names a path
                    result['claude_hook_times'] = {'status': 'unavailable'}
            for filename in ("hook-health.json", "hook-error.json", "receipt-gaps.json"):
                if not gate and filename == 'receipt-gaps.json':
                    result[filename] = None
                    continue
                result[filename] = doctor_state_json(state / filename, damaged)
            # A note kept private through a non-standard spelling (#963) is named by `sync`, where the
            # user fixes it; doctor output reaches agents, so it carries only the count, not the path.
            last_sync = (result["hook-health.json"] or {}).get("sync") if isinstance(result["hook-health.json"], dict) else None
            if not gate and isinstance(last_sync, dict):
                for key in ('potential_missing_receipts', 'recent_missing_receipts', 'recent_no_observed_edit'):
                    last_sync.pop(key, None)
            if isinstance(last_sync, dict) and isinstance(last_sync.get("warnings"), list):
                kept, withheld = engine.agent_sync_warnings(last_sync["warnings"])
                if withheld:
                    # The other side of the same warning: a property that hides nothing (`is_private: true`).
                    last_sync["privacy_open_count"] = sum(
                        "does not keep this note private" in str(w.get("reason")) for w in last_sync["warnings"]
                        if isinstance(w, dict) and w.get("kind") == "privacy_frontmatter")
                    last_sync["warnings"] = kept
                    last_sync["privacy_frontmatter_count"] = withheld
            if not isinstance(last_sync, dict):
                last_sync = {}
            # The other lists of that result follow the same rule. Without a readable index nobody can
            # say which note is private, so they stay out; the next sync finds them again.
            homepages = None  # what the last refresh of the workspace homepages left open, whichever sync ran it
            try:
                from beyin_v3_homepages import remembered_open
                from beyin_v3_projections import withhold_private_rows
                with store._connect() as db:
                    records = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records')]
                    homepages = remembered_open(db)
                if homepages is None:  # an older release stored it only in the hook's own result
                    homepages = last_sync.get('workspace_homepages')
                withhold_private_rows(last_sync, records)
                withhold_private_rows({'workspace_homepages': homepages}, records)
            except Exception:
                homepages = None
                for key in ('supersedes_issues', 'sync_copy_candidates', 'workspace_homepages'):
                    last_sync.pop(key, None)
            if isinstance(homepages, dict) and (homepages.get('conflicts') or homepages.get('warnings')):
                result['workspace_homepages'] = homepages
            try:  # information only (#1085): whether Hermes can serve the local CLI/TUI
                local_context = json.loads((state / 'hermes-local-context.json').read_text(encoding='utf-8-sig'))
                result['hermes_local_context'] = ({'enabled': local_context['enabled']}
                                                  if isinstance(local_context, dict)
                                                  and isinstance(local_context.get('enabled'), bool) else None)
            except (OSError, ValueError):
                local_context = None
                result['hermes_local_context'] = None
            result['hermes_module_current'] = None
            if isinstance(local_context, dict):
                digest = local_context.get('module_sha256')
                if isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest):
                    try:
                        module = vault / '.claude/scripts/beyin_v3_hermes.py'
                        result['hermes_module_current'] = hashlib.sha256(module.read_bytes()).hexdigest() == digest
                    except OSError:
                        pass
            result['legacy_external_schedules'] = 'not_inspected; review custom OS/compiler schedules before migration'
            try:  # information only: the last scheduled-check run, if the user set one up (#267)
                _ensure_scripts_path()
                import beyin_v3_scheduled as scheduled
                result['scheduled_check'] = scheduled.doctor(state)
            except Exception as exc:
                result['scheduled_check'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # information only: a stale-path report must never hide the rest of doctor
                result['hook_paths'] = hook_paths(vault, state)
                missing = [{'file': name, 'events': list(lost)}
                           for name, lost in lost_hook_entries(vault, state, done['lifecycle']).items()]
                if missing:
                    result['hook_paths'].update(status='stale', missing=missing)
            except Exception as exc:
                result['hook_paths'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # optional global bridge belongs to the user, never reconcile it automatically
                bridge_paths = global_bridge_paths(vault, state)
                if bridge_paths is not None:
                    result['global_bridge_paths'] = bridge_paths
            except Exception as exc:
                result['global_bridge_paths'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # read only: an earlier release's GEMINI.md block outlives an update and its handler
                pointer = antigravity_pointer(state, vault)
                if pointer is not None:
                    result['antigravity_pointer'] = pointer
            except Exception as exc:
                result['antigravity_pointer'] = {'status': 'unavailable', 'error': type(exc).__name__}
            if store is not None:
                from beyin_v3_notes import repeated_rules
                from beyin_v3_projections import recent_receipts
                from beyin_v3_recap import evidence_counts, evidence_sentence, source_filter
                from beyin_v3_writelog import snapshot_status
                try:
                    with store._connect() as db:
                        shown = recent_receipts(db, days=7, limit=100, vault=vault, include_session=True,
                                                source_allowed=source_filter(vault, state),
                                                evidence_status=lambda event: snapshot_status(store, event))
                    counts = evidence_counts(shown)
                    if counts:
                        result['weekly_write_evidence'] = {'counts': counts, 'truncated': shown['truncated'],
                                                           'message': evidence_sentence(counts)}
                    # Use the same gated weekly view. Doctor reports counts only, never pointers or text.
                    from beyin_v3_learning import learning_review
                    review = learning_review(vault, shown)
                    result['learning_review'] = {key: review[key] for key in (
                        'status', 'reviewed', 'declared', 'with_concept_ref', 'missing_label', 'empty_label',
                        'pending', 'truncated')}
                except (ImportError, ValueError, OSError, sqlite3.Error):
                    pass
                try:
                    result['repeated_rules'] = repeated_rules(store, vault, state)
                except (ValueError, OSError, sqlite3.Error):
                    result['repeated_rules'] = []
            result['tracked_machine_files'] = tracked_machine_files(vault)
            # Information only; a split or container-bound state root never raises the status.
            try:
                result['state_location'] = state_location(vault, state)
            except Exception as exc:  # a location report must never hide the rest of doctor
                result['state_location'] = {'status': 'unavailable', 'error': type(exc).__name__, 'warnings': []}
            manifest_data = doctor_state_json(state / 'v3-install.json', damaged) or {}
            if not isinstance(manifest_data.get('files', {}), dict):
                damaged.append(damaged_entry('v3-install.json', 'state', ValueError('"files" is not a JSON object')))
                manifest_data = {}
            # Only its one optional list is read on every sync; a damaged marker leaves receipt views as they are.
            doctor_state_json(state / 'v2-migration.json', damaged)
            result['kept_legacy_runners'] = manifest_data.get('kept_legacy', [])
            result['excluded_components'] = manifest_data.get('excluded_components', [])
            load_sync()
            import beyin_v3_exclusions as exclusions
            try:
                configured_excluded = exclusions.read_exclusions(vault)
            except (ValueError, OSError) as exc:
                # doctor reports the broken file instead of failing; update/install stay strict.
                configured_excluded = result['excluded_components']
                result['exclusions_error'] = str(exc)
            if set(configured_excluded) != set(result['excluded_components']):
                result['pending_exclusions'] = sorted(set(configured_excluded) ^ set(result['excluded_components']))
                result['exclusions_pending'] = True
            import beyin_v3_managed as managed
            result['katman'] = {'degisen_yonetilen': managed.changed_files(
                vault, manifest_data.get('files', {}), configured_excluded),
                'skill_ekleri': managed.skill_additions(vault),
                # Information only, never part of the status: other tools' handlers on Beyin's events.
                'diger_hooklar': managed.other_hooks_in(vault, manifest_data)}
            if result['katman']['diger_hooklar']:
                result['katman']['diger_hooklar_notu'] = managed.OTHER_HOOKS_NOTE
            try:  # absent when every client that works here is still registered
                missing = managed.missing_registrations(vault, manifest_data, done['lifecycle'],
                                                        set(configured_excluded) | set(result['excluded_components']))
                if missing:
                    result['hook_registrations_missing'] = missing
                # One deleted hook file is one problem, not two; one that was moved is none.
                named = {row['file'] for row in missing} | managed.registered_elsewhere(vault, manifest_data)
                result['katman']['degisen_yonetilen'] = [
                    row for row in result['katman']['degisen_yonetilen'] if row['path'] not in named]
            except Exception:  # a half-applied update must never hide the rest of doctor
                pass
            if result.get('hook_ownership'):
                # Information only: a client the vault keeps for itself whose file still starts Beyin.
                import beyin_v3_parts as parts_module
                left = [dict(row, part=part) for part in result['hook_ownership']
                        for row in managed.beyin_registrations_in(vault, parts_module.HOOK_PARTS[part], manifest_data)]
                if left:
                    result['hook_registrations_left'] = left
            import beyin_v3_preferences as preferences
            try:
                prefs = preferences.read(vault)
            except (ValueError, OSError) as exc:
                prefs = None  # the hook withholds vault context until the file is fixed or replaced
                damaged.append(damaged_entry('.beyin-preferences.json', 'vault', exc, vault / '.beyin-preferences.json'))
            result['preferences'] = prefs
            try:
                result['note_language'] = preferences.read_note_language(vault)
            except (ValueError, OSError):
                result['note_language_notice'] = 'Invalid .beyin-note-language.json'
            # Vault-owned files shared between machines: a git conflict or a hand edit lands here.
            vault_settings = [('.beyin-person-template.json', preferences.read_person_template),
                              ('.beyin-daily-layout.json', preferences.read_daily_layout)]
            try:
                import beyin_v3_workspaces as workspaces
                vault_settings.insert(0, (workspaces.WORKSPACES_FILE, workspaces._read_registry))
            except ImportError:
                pass
            for name, check in vault_settings:
                try:
                    check(vault)
                except (ValueError, OSError, RecursionError) as exc:  # a parser gives up on deep nesting
                    damaged.append(damaged_entry(name, 'vault', exc, vault / name))
            result['env_overrides'] = read_env_overrides()
            # First-use setup summary: context budget, secret filter, remote transmission (#691.3)
            if prefs is not None:
                result['setup_summary'] = {
                    'profile': next((name for name, values in preferences.PROFILES.items() if values == prefs), 'custom'),
                    'context_mode': prefs['context_mode'],
                    'context_chars': prefs['context_chars'],
                    'secret_filter': prefs['secret_filter'],
                    'auto_sync': prefs['auto_sync'],
                    'interval_minutes': prefs['interval_minutes'],
                    'warnings': []
                }
                if prefs['context_mode'] != 'off' and not prefs['secret_filter']:
                    result['setup_summary']['warnings'].append(
                        'Automatic context may reach the configured model provider without secret filtering. '
                        'Enable with: beyin.py preferences --secret-filter on')
                if prefs['context_mode'] == 'off':
                    result['setup_summary']['warnings'].append(
                        'Automatic context injection is off.')
            import beyin_v3_releases as releases
            result['updates'] = releases.status(vault, state)
            try:
                releases.preferences(state)
            except (ValueError, OSError, RecursionError) as exc:
                name = 'release-preferences.json'
                damaged.append(damaged_entry(name, 'state', exc, state / name))

            from beyin_v3_secrets import health as secret_filter_health
            result['secret_filter'] = secret_filter_health(state)
            result['secrets_redacted'] = result['secret_filter']['total']
            try:
                import beyin_v3_companion as companion
                result['companion_hygiene'] = companion.hygiene(vault, state, include_projects=True)
            except Exception as exc:  # a size report must never hide the rest of doctor
                result['companion_hygiene'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # information only (#964): missing expected companion files (Core.md/Soul.md etc.)
                import beyin_v3_companion as companion
                result['companion_sources'] = companion.sources_health(vault, state)
            except Exception as exc:  # never hides the rest of doctor
                result['companion_sources'] = {'status': 'unavailable', 'error': type(exc).__name__, 'missing': []}
            # Information only (#374): how much of Kurallar.md the Claude Code opening shows whole.
            # The hook's own render on a read-only store; never raises the doctor status.
            try:
                import beyin_v3_companion as companion
                prefs = result['preferences']
                if not companion.enabled(vault):
                    result['companion_rules_opening'] = {'status': 'off'}
                    result['companion_opening'] = {'status': 'off'}
                elif prefs is None:
                    result['companion_rules_opening'] = {'status': 'preferences_invalid'}
                    result['companion_opening'] = {'status': 'preferences_invalid'}
                elif prefs['context_mode'] == 'off':
                    result['companion_rules_opening'] = {'status': 'context_off'}
                    result['companion_opening'] = {'status': 'context_off'}
                elif store is None and doctor_index_damage is None:  # no index before the first sync
                    result['companion_rules_opening'] = {'status': 'not_synced'}
                    result['companion_opening'] = {'status': 'not_synced'}
                else:
                    from beyin_v3_hook import receipt_context
                    budget = companion.client_budget('claude', companion.opening_budget(state, prefs['context_chars'], vault, 'claude'))
                    ro_store = engine.MemoryStore(state, vault, read_only=True)
                    opening_receipt = receipt_context(vault, state)
                    rules, opening = companion.opening_report(ro_store, budget, opening_receipt)
                    result['companion_rules_opening'] = dict(
                        rules or {}, status='stale' if rules and rules.get('stale') else
                        'clipped' if rules and rules['clipped'] else 'ok' if rules else 'no_rules',
                        budget=budget, harness='claude')
                    if rules and not rules.get('stale'):
                        result['companion_rules_opening']['measurement'] = 'reference_opening'
                    result['companion_opening'] = opening
                    scanned = {}
                    project_rules = companion.project_rules_opening(ro_store, budget, opening_receipt, report=scanned)
                    if project_rules:
                        result['companion_rules_opening']['project_rules'] = project_rules
                    if scanned.get('total'):
                        # Past the per-call cap the rest are not measured; say how many.
                        result['companion_rules_opening'].update(project_rules_checked=scanned['checked'],
                                                                 project_rules_total=scanned['total'])
            except Exception as exc:  # never hides the rest of doctor
                result['companion_rules_opening'] = {'status': 'unavailable', 'error': type(exc).__name__}
                result['companion_opening'] = {'status': 'unavailable', 'error': type(exc).__name__}
            if args.query is not None:  # its own guard: a failed diagnosis keeps the results above
                diagnosis = {'harness': args.harness or 'claude', 'measurement': 'reference_only'}
                try:
                    import beyin_v3_companion as companion
                    prefs = result['preferences']
                    if prefs is None:
                        diagnosis['status'] = 'preferences_invalid'
                    elif prefs['context_mode'] == 'off':
                        diagnosis['status'] = 'context_off'
                    elif store is None and doctor_index_damage is None:
                        diagnosis['status'] = 'not_synced'
                    else:
                        from beyin_v3_hook import receipt_context
                        diagnosis = companion.diagnose_project_rule_query(
                            engine.MemoryStore(state, vault, read_only=True), diagnosis['harness'], args.query,
                            prefs['context_chars'], receipt_context(vault, state),
                            context_mode=prefs['context_mode'], cwd=os.getcwd())
                except Exception as exc:  # never hides the rest of doctor
                    diagnosis.update(status='unavailable', error=type(exc).__name__)
                result['project_rule_diagnosis'] = diagnosis
            try:
                import beyin_v3_references as references
                result['instruction_references'] = references.check(vault)
            except Exception as exc:  # information only; never hides the rest of doctor
                result['instruction_references'] = {'status': 'unavailable', 'error': type(exc).__name__}
            result['jev'] = jev_status(state)
            if result['jev'].get('configured'):  # without jev.json the advisor stays unimported
                policy = jev_remote_policy(vault)
                if policy['status'] != 'absent':  # without the file the JSON stays as before
                    result['jev']['remote_policy'] = policy
            if result['jev'].get('automatic_model_calls') and (prefs or {}).get('context_mode') != 'turn':
                result['jev']['context_mode'] = (prefs or {}).get('context_mode')
                result['jev'] = jev_advice(result['jev'])
            result['automatic_model_calls'] = result['jev'].get('automatic_model_calls', False)
            # Context-fill reminder (issue #685)
            import beyin_v3_context_fill as context_fill
            result['context_fill'] = context_fill.get_doctor_status(state)
            # Read-only questions about this run: can this client write the state, and was the vault ever read?
            result['state_writable'] = state_writable(state)
            result['first_sync_done'] = None if doctor_index_damage is not None else False
            if store is not None:
                try:
                    result['first_sync_done'] = synced_index(store)
                except sqlite3.Error:
                    result['first_sync_done'] = None
            health = result['hook-health.json'] or {}
            gaps_info = result['receipt-gaps.json']
            result['potential_missing_receipts'] = gaps_info.get('potential_missing_receipts') if gaps_info is not None else None
            result['receipt_coverage'] = None
            if gate and store is not None:
                from beyin_v3_projections import hermes_without_terminal, receipt_coverage
                try:
                    with store._connect() as db:
                        coverage = receipt_coverage(db, now=time.time(), read_only=True) if gaps_info is not None else {}
                        coverage['hermes_without_terminal'] = hermes_without_terminal(db)
                    result['receipt_coverage'] = coverage
                except sqlite3.DatabaseError as exc:
                    # Damage the first index read did not reach: named once, the rest runs without it.
                    if type(exc) is not sqlite3.DatabaseError or not damaged_index(state):
                        raise
                    damaged.append(damaged_entry('memory.sqlite3', 'state', exc))
                    store = None
            from beyin_v3_projections import knowledge_freshness, check_instruction_conflicts
            try:  # a recency report must never hide the rest of doctor, conflicts included
                if store is None:
                    result['knowledge_freshness'] = knowledge_freshness(vault, None, now=time.time())
                else:
                    with store._connect() as db:
                        result['knowledge_freshness'] = knowledge_freshness(vault, db, now=time.time())
            except Exception as exc:
                result['knowledge_freshness'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # information only (#1740): old paths in receipts are expected and never raise the status
                if store is not None:
                    from beyin_v3_projections import missing_receipt_refs
                    with store._connect() as db:
                        result['receipt_refs'] = missing_receipt_refs(vault, db)
            except Exception as exc:
                result['receipt_refs'] = {'status': 'unavailable', 'error': type(exc).__name__}
            result['instruction_conflicts'] = check_instruction_conflicts(vault)
            result['skill_conflicts'] = health.get('sync', {}).get('skill_conflicts', [])
            # Entries beside the skills that this vault never owned. Information only.
            result['skill_unmanaged'] = health.get('sync', {}).get('skill_unmanaged', [])
            # The two above are what the last hook run saw. An edit made since then, or outside a vault
            # session, leaves clients on the old copy until the next one. Information only: it heals itself.
            try:
                result['skill_copies_behind'] = ([] if skill_mirror_stopped(vault)
                                                 else load_skills().copies_behind(vault, state))
            except Exception:  # an unreadable copy or a held part must never hide the rest of doctor
                result['skill_copies_behind'] = []
            from beyin_v3_projections import is_receipt_view_conflict, is_actionable_sync_warning, LAST_SYNC_WARNINGS_ROW, UNREADABLE_SOURCES_ROW
            hook_sync = health.get('sync') if isinstance(health, dict) and isinstance(health.get('sync'), dict) else None
            hook_at = 0.0
            if hook_sync is not None:
                try:
                    hook_at = float(health.get('at') or 0.0)
                except (TypeError, ValueError):
                    hook_at = 0.0
                try:
                    hook_health_path = state / 'hook-health.json'
                    if hook_health_path.is_file() and not hook_health_path.is_symlink():
                        hook_at = max(hook_at, hook_health_path.stat().st_mtime)
                except OSError:
                    pass
            db_sync = None
            db_unreadable_fallback = []
            if store is not None:
                try:
                    with store._connect() as db:
                        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'metadata' COLLATE NOCASE").fetchone():
                            row = db.execute('SELECT value FROM metadata WHERE key = ?', (LAST_SYNC_WARNINGS_ROW,)).fetchone()
                            if row and row[0]:
                                parsed = json.loads(row[0])
                                if isinstance(parsed, dict):
                                    db_sync = parsed
                            else:
                                row2 = db.execute('SELECT value FROM metadata WHERE key = ?', (UNREADABLE_SOURCES_ROW,)).fetchone()
                                if row2 and row2[0]:
                                    names = json.loads(row2[0])
                                    if isinstance(names, list):
                                        db_unreadable_fallback = [
                                            {'source': name, 'reason': 'unreadable or invalid source'}
                                            for name in names if isinstance(name, str)
                                        ]
                except Exception:
                    pass
            db_at = 0.0
            if isinstance(db_sync, dict):
                try:
                    db_at = float(db_sync.get('at') or 0.0)
                except (TypeError, ValueError):
                    db_at = 0.0
            use_db_sync = isinstance(db_sync, dict) and (hook_sync is None or db_at > hook_at)
            # The privacy counts too: the newer of the hook's sync and the last `sync` a person ran.
            hook_privacy = {key: hook_sync.get(key) or 0 for key in ('privacy_frontmatter_count', 'privacy_open_count')
                            } if hook_sync is not None else None
            cli_privacy = None
            if store is not None:
                try:
                    with store._connect() as db:
                        row = db.execute('SELECT value FROM metadata WHERE key = ?', (PRIVACY_SYNC_ROW,)).fetchone()
                    parsed = json.loads(row[0]) if row else None
                    if (isinstance(parsed, dict) and all(type(parsed.get(key)) is int for key in privacy_counts(()))
                            and type(parsed.get('at')) in (int, float)):
                        cli_privacy = parsed
                except (sqlite3.Error, ValueError, TypeError):
                    pass
            if cli_privacy is not None and (hook_privacy is None or cli_privacy['at'] > hook_at):
                result['sync_privacy'] = {key: cli_privacy[key] for key in privacy_counts(())} | {'source': 'cli'}
            elif hook_privacy is not None:
                result['sync_privacy'] = hook_privacy | {'source': 'hook'}
            if use_db_sync:
                raw_sync_warnings = [w for w in (db_sync.get('warnings') or []) if is_actionable_sync_warning(w)]
                raw_count = db_sync.get('count')
                sync_warning_count = max(raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else 0, len(raw_sync_warnings))
                effective_sync_status = db_sync.get('status')
            elif hook_sync is not None:
                raw_sync_warnings = [w for w in (hook_sync.get('warnings') or []) if is_actionable_sync_warning(w)]
                sync_warning_count = len(raw_sync_warnings)
                effective_sync_status = hook_sync.get('status')
            elif db_unreadable_fallback:
                raw_sync_warnings = db_unreadable_fallback
                sync_warning_count = len(raw_sync_warnings)
                effective_sync_status = 'degraded'
            else:
                raw_sync_warnings = []
                sync_warning_count = 0
                effective_sync_status = None
            # Views and note warnings are separate: only a sync that checked
            # views may replace their diagnosis. Older rows use the hook fallback.
            view_conflicts = db_sync.get('receipt_view_conflicts') if use_db_sync else None
            if not isinstance(view_conflicts, list):
                view_sync = hook_sync or {}
                view_conflicts = (view_sync.get('conflicts') or []) + (view_sync.get('warnings') or [])
            result['receipt_view_conflicts'] = [c for c in view_conflicts if is_receipt_view_conflict(c)]
            if result['receipt_view_conflicts'] and effective_sync_status not in ('conflict', 'degraded', 'error'):
                effective_sync_status = 'degraded'
            # sync() refreshes the workspace homepages after its own row is committed.
            if result.get('workspace_homepages') and effective_sync_status not in ('conflict', 'degraded', 'error'):
                effective_sync_status = 'degraded'
            result['sync_status'] = effective_sync_status
            result['sync_warnings'] = {
                'count': sync_warning_count,
                'warnings': [{'source': w.get('source'), 'reason': w.get('reason')} for w in raw_sync_warnings[:20]],
                'truncated': sync_warning_count > 20,
            }
            if store is None:
                result['task_completion'] = {'strict_issue_count': 0, 'strict_issues': [], 'legacy_done_count': 0,
                                             'legacy_done': [], 'truncated': False}
                result['validity'] = {'ignored_rejection_count': 0, 'ignored_rejections': [],
                                      'rejected_dependent_count': 0, 'rejected_dependents': [],
                                      'ambiguous_rejected_link_count': 0, 'ambiguous_rejected_links': [],
                                      'truncated': False}
                result['supersedes'] = {'dead_count': 0, 'dead': [], 'truncated': False}
                result['review'] = {'due_count': 0, 'due': [], 'invalid_count': 0, 'invalid': [], 'truncated': False}
            try:
                if store is not None:
                    result['task_completion'] = load_sync().reader(store).completion_health()
            except Exception as exc:
                result['task_completion'] = {
                    'strict_issue_count': 0, 'strict_issues': [], 'legacy_done_count': 0,
                    'legacy_done': [], 'truncated': False,
                    'error': (type(exc).__name__ + ': ' + str(exc))[:240],
                }
            # A rejection on a plain note leaves the claim in current context; sync stays healthy.
            # Notes that link to a rejected inference are listed for review only and never raise
            # the doctor status: citing a rejected claim can be legitimate (explaining why it fell).
            try:
                if store is not None:
                    result['validity'] = load_sync().reader(store).validity_health()
            except Exception as exc:
                result['validity'] = {'ignored_rejection_count': 0, 'ignored_rejections': [], 'truncated': False,
                                      'rejected_dependent_count': 0, 'rejected_dependents': [],
                                      'ambiguous_rejected_link_count': 0, 'ambiguous_rejected_links': [],
                                      'error': (type(exc).__name__ + ': ' + str(exc))[:240]}
            # Information only: a supersedes link that retires nothing keeps the old note in
            # context, as before #206; it never raises the doctor status.
            try:
                if store is not None:
                    result['supersedes'] = load_sync().reader(store).supersedes_health()
            except Exception as exc:
                result['supersedes'] = {'status': 'unavailable', 'error': type(exc).__name__}
            # Information only: a note's own review_at date has come; never raises the doctor status.
            try:
                if store is not None:
                    result['review'] = load_sync().reader(store).review_health()
            except Exception as exc:
                result['review'] = {'status': 'unavailable', 'error': type(exc).__name__}
            # Read-only information: each scan fails alone and never hides the rest of doctor.
            # The word cap and promotion reports follow the user's opt-in (state/hygiene.json):
            # a default install gets no new doctor lines and no whole-vault read.
            for key in ('boundary', 'closed_tasks', 'word_cap', 'promotion', 'inbox'):
                try:
                    import beyin_v3_hygiene as hygiene
                    opted, _ = hygiene.read_settings(state)
                    if key == 'word_cap':
                        result[key] = (hygiene.cap_scan(vault, cap=opted['max_words'], state=state)
                                       if opted['word_cap_warning'] else {'enabled': False})
                    elif key == 'promotion':
                        result[key] = hygiene.promotion(vault, state) if opted['promotion'] else {'enabled': False}
                    elif key == 'inbox':
                        inbox, _ = hygiene.read_inbox_settings(state)
                        result[key] = (hygiene.inbox_report(vault, state, inbox['max_items'], inbox['max_days'],
                                                            folders=inbox['folders'])
                                       if inbox['enabled'] else {'enabled': False})
                    else:
                        result[key] = getattr(hygiene, key)(vault)
                except Exception as exc:
                    result[key] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # read-only report of the opt-in parallel-session notice (#170)
                import beyin_v3_parallel as parallel
                result['parallel_sessions'] = parallel.doctor(state, vault=vault)
            except Exception as exc:
                result['parallel_sessions'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # read-only report of context deduplication (#363)
                import beyin_v3_dedupe as dedupe
                result['context_dedupe'] = dedupe.doctor(state)
            except Exception as exc:
                result['context_dedupe'] = {'status': 'unavailable', 'error': type(exc).__name__}
            # Information only: the user's index exclusions, an index.json that is not applied, and
            # indexed trees that look vendored or top-level folders whose name looks private. Reads the
            # index, one small file and the vault's top-level listing; no vault walk.
            try:
                import beyin_v3_index as index_settings
                # Before the first sync this table may legitimately be absent. Any
                # other query or payload error must reach the unavailable report below.
                rows = []
                if store is not None:
                    with store._connect() as db:
                        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'markdown_sources' COLLATE NOCASE").fetchone():
                            rows = db.execute('SELECT m.source, r.payload FROM markdown_sources m LEFT JOIN records r ON r.id = m.id').fetchall()
                indexed_sources = [row[0] for row in rows]
                indexed_records = [json.loads(row[1]) if row[1] else {'source': row[0]} for row in rows]
                # Counts and folder names only: how much is private, and what the search never sees.
                # Without a read index the notes are not counted: 0 would claim that none is private.
                private_notes, remote_only = (privacy_records(indexed_records, companion_name(vault))
                                              if result['first_sync_done'] else (None, None))
                skipped, deeper = unsearched_folders(vault)
                result['privacy'] = {'private_notes': private_notes, 'remote_only_notes': None if remote_only is None else len(remote_only),
                                     'unsearched_folders': skipped[:20], 'unsearched_subfolder_count': deeper}
                result['index_exclusions'] = index_settings.doctor(state, vault, indexed_sources, records=indexed_records)
                result['index_exclusions']['always_excluded'] = sorted(sys.modules['beyin_v3_sync'].EXCLUDED_DIRS)
            except Exception as exc:  # never hides the rest of doctor
                result['index_exclusions'] = {'status': 'unavailable', 'error': type(exc).__name__}
            result['backup'] = backup_advisory(vault)  # information only; no network, writes or health escalation
            result['receipt_line_endings'] = receipt_line_endings(vault)  # information only: the status below is untouched
            try:  # information only (#585): index size, free pages, leftover temp files; reads only
                _ensure_scripts_path()
                import beyin_v3_retention as retention
                result['state_storage'] = retention.storage_report(state)
            except Exception as exc:
                result['state_storage'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:
                _ensure_scripts_path()
                import beyin_v3_projects as projects
                result['project_scopes'] = projects.check_project_scopes(vault)
            except Exception as exc:
                result['project_scopes'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:
                _ensure_scripts_path()
                import beyin_v3_mutation as mutation
                result['mutation_queue'] = mutation.doctor(state)
            except Exception as exc:
                result['mutation_queue'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:
                _ensure_scripts_path()
                import beyin_v3_usage as usage
                result['note_usage'] = usage.summarize_usage(state)
            except Exception as exc:
                result['note_usage'] = {'status': 'unavailable', 'error': type(exc).__name__}
            try:  # information only: the opt-in multi-device layout
                _ensure_scripts_path()
                import beyin_v3_devices as devices_mod
                result['devices'] = devices_mod.doctor(state, vault=vault)
            except Exception as exc:
                result['devices'] = {'status': 'unavailable', 'error': type(exc).__name__}
            result['status'] = ('needs_attention' if effective_sync_status in ('conflict', 'degraded') or sync_warning_count > 0 or result['hook_paths'].get('status') == 'stale' or result['skill_conflicts'] or result.get('instruction_conflicts') or result['hook-error.json'] or result['quarantined_hook_events'] or result['task_completion']['strict_issue_count'] or result['task_completion'].get('error') or result['validity']['ignored_rejection_count'] or result['validity'].get('error') or result.get('project_scopes', {}).get('status') in ('error', 'warning') else 'pending' if result['pending_events'] else 'observed_metadata' if result['acknowledged_events'] else 'never_seen')
            if (result['updates'].get('status') == 'recovery_required' or result['katman']['degisen_yonetilen']
                    or result.get('hook_registrations_missing')
                    or result.get('exclusions_error')):  # update and install stop until that file is fixed
                result['status'] = 'needs_attention'
            if damaged:  # absent on a healthy install, so its JSON stays as before
                result['damaged_files'] = damaged
                result['status'] = 'needs_attention'
            if result.get('parts_held'):
                result['status'] = 'needs_attention'
            # Information only: a leftover global OMP hook copy predates the vault-owned plan
            # (OMP.md says the installer never updates or removes it). After an engine update the
            # copy can be older than the installed vault hook, so a session outside the vault can
            # keep running an outdated adapter without any health signal. Report a digest mismatch;
            # never mutate or delete the user file. Symlinks (user-linked to the vault hook) are
            # always fresh by construction and reported as absent.
            try:
                adjacent_scripts = Path(__file__).resolve().parent
                template_scripts = adjacent_scripts if (adjacent_scripts / 'beyin_v3_omp.py').exists() else Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
                omp_planner = template_scripts / 'beyin_v3_omp.py'
                if omp_planner.exists():
                    spec = importlib.util.spec_from_file_location('beyin_doctor_omp', omp_planner)
                    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
                    generated = next(iter(module.plan_plugin(vault, state).values()))
                    global_copy = Path.home() / '.omp/agent/hooks/pre/beyin-v3.ts'
                    if global_copy.exists() and not global_copy.is_symlink():
                        current_digest = hashlib.sha256(global_copy.read_bytes()).hexdigest()
                        generated_digest = hashlib.sha256(generated).hexdigest()
                        if current_digest != generated_digest:
                            result['omp_global_hook'] = {
                                'path': str(global_copy),
                                'stale': True,
                                'note': 'global copy differs from the installed vault hook; it is not updated by install/rollback, and OMP.md advises against keeping one',
                            }
                        else:
                            result['omp_global_hook'] = {'path': str(global_copy), 'stale': False}
            except Exception as exc:  # a stale-copy report must never hide the rest of doctor
                result['omp_global_hook'] = {'status': 'unavailable', 'error': type(exc).__name__}
        elif args.command == "scheduled-check":
            _ensure_scripts_path()
            import beyin_v3_scheduled as scheduled
            result, code = scheduled.run(vault, state, Path(__file__).resolve(), notify=args.notify)
            if return_result:
                return result, code
            print(json.dumps(result, ensure_ascii=True, indent=2))
            return code
        elif args.command == "skill-sync":
            if skill_mirror_stopped(vault) == 'off':
                result = {'status': 'off', 'part': 'jobs/skill-mirror', 'synced': [], 'conflicts': [],
                          'note': 'jobs/skill-mirror .beyin-parts.json ile kapalı; skill kökleri eşitlenmedi.'}
            else:
                backups, folders = skill_backups(vault), skill_folders(vault)
                result = load_skills().sync_skills(vault, state)
                overwritten = skill_overwrites(vault, backups, folders, result.get('relocated_backups') or ())
                if overwritten:
                    result['overwritten'] = overwritten
        elif skill_plan:
            _ensure_scripts_path()
            import beyin_v3_imports as imports
            result = imports.review(args.source, name=args.name, vault=vault,
                                    replace=load_skills().check_replace if args.replace else None)
        elif args.command == "skill-import":
            # The import mirrors every skill across the roots, the user's own too: not while that part is off.
            if skill_mirror_stopped(vault) == 'off':
                raise ValueError('jobs/skill-mirror .beyin-parts.json ile kapalı; skill-import bütün skill '
                                 'köklerini eşitlediği için hiçbir şey yazılmadı. Skill klasörünü kendiniz '
                                 'kopyalayın ya da parçayı açın.')
            backups, folders = skill_backups(vault), skill_folders(vault)
            result = load_skills().import_skill(vault, state, args.source, name=args.name, replace=args.replace)
            overwritten = skill_overwrites(vault, backups, folders, result.get('relocated_backups') or ())
            for row in overwritten if args.replace else ():
                if row['skill'] == (args.name or args.source.expanduser().resolve().name):
                    row['source'] = str(args.source)
            if overwritten:
                result['overwritten'] = overwritten
        elif args.command == "project-scope":
            _ensure_scripts_path()
            import beyin_v3_projects as projects
            result = projects.manage(vault, args.action, folder=args.folder, project=args.project,
                                     shared_unscoped=args.shared_unscoped)
        elif args.command == "companion-compact":
            _ensure_scripts_path()
            import beyin_v3_compact
            result = beyin_v3_compact.compact(vault, state, dry_run=args.dry_run)
            if any(entry['status'] == 'compacted' for entry in result['files'].values()):
                # Index the shorter sources and the private archive before anyone reads them.
                result['sync'] = {'status': load_sync()(vault, state).sync().get('status')}
        elif args.command == "state-compact":
            _ensure_scripts_path()
            import beyin_v3_retention as retention
            result = ({'status': 'busy', 'vacuum': 'skipped'} if store is None  # locked since before the open
                      else retention.compact(store, dry_run=args.dry_run))
        elif args.command == "chat-trace":
            _ensure_scripts_path()
            import beyin_v3_chat_trace as chat_trace

            def trace_text():
                if args.file is None:
                    return args.text
                if '--file' in inputs:
                    return inputs.pop('--file')
                if args.file == '-':
                    return sys.stdin.read(4097)  # main() already reads stdin as utf-8-sig
                return read_text_input(args.file, '--file', 4097)

            backfill_only = (args.show or args.skip or args.page is not None
                             or args.projects_dir is not None or args.limit is not None)
            if args.action == 'backfill':
                # Explicit, opt-in import of older Claude Code sessions (#599); the default is a dry run.
                import beyin_v3_chat_backfill as backfill
                summary = args.text is not None or args.file is not None
                if args.harness not in (None, 'claude'):
                    raise ValueError('backfill reads Claude Code transcripts only')
                if args.show + args.skip + summary > 1:
                    raise ValueError('use only one of --show, --skip or --text/--file')
                if (args.show or args.skip or summary) != bool(args.session):
                    raise ValueError('--show, --skip and --text/--file each need --session, and --session needs one of them')
                if args.page is not None and not args.show:
                    raise ValueError('--page is only valid with --show')
                if args.limit is not None and args.session:
                    raise ValueError('--limit is only valid for the dry run')
                if args.show:
                    result = backfill.show(vault, state, args.session, args.projects_dir,
                                           1 if args.page is None else args.page)
                    if return_result:
                        return result, 0
                    # A digest is read by people and agents; keep Turkish text readable.
                    if hasattr(sys.stdout, "reconfigure"):
                        sys.stdout.reconfigure(encoding="utf-8")
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                    return 0
                if args.skip:
                    result = backfill.skip(vault, state, args.session, args.projects_dir)
                elif summary:
                    result = backfill.write(vault, state, args.session, trace_text(), args.projects_dir)
                else:
                    result = backfill.plan(vault, state, args.projects_dir,
                                           backfill.LIST_DEFAULT if args.limit is None else args.limit)
            elif backfill_only:
                raise ValueError('--show, --skip, --page, --projects-dir and --limit are only valid with chat-trace backfill')
            elif args.action == 'write':
                if not args.harness or not args.session or (args.text is None and args.file is None):
                    raise ValueError('write requires --harness, --session and --text or --file')
                result = chat_trace.write(vault, state, args.harness, args.session, trace_text(),
                                         secret_policy=policy)
            elif args.harness or args.session or args.text is not None or args.file is not None:
                raise ValueError('summary arguments are only valid with chat-trace write')
            else:
                result = (chat_trace.settings(state) if args.action == 'status' else
                          chat_trace.configure(state, args.action == 'on'))
        elif args.command in ("sync", "recover-views"):
            if getattr(args, "full", False) and damaged_index(state):  # damage that a plain sync never reads
                raise sqlite3.DatabaseError("database disk image is malformed")
            recover = getattr(args, "recover_views", False) or args.command == "recover-views"
            result = sync.sync(full=getattr(args, "full", False), recover_views=recover)
            # Doctor sends queued hook events here; with auto sync off no worker takes the leftovers.
            if next((state / 'hook-queue').glob('*.json'), None) is not None:
                from beyin_v3_hook import drain_queue, record_error
                previous_umask = os.umask(0o077)  # as in the hook's own run: its state files are owner-only
                try:
                    drain_queue(vault, state)
                except Exception as exc:  # the sync above has already succeeded; doctor shows this
                    record_error(state, exc)
                finally:
                    os.umask(previous_umask)
            remember_privacy_counts(store, result.get("warnings"))
            try:  # information only: these notes are in the index and the AI client reads them
                open_to_client = remote_only_sources(store, vault)
            except (sqlite3.Error, ValueError):
                open_to_client = []
            if open_to_client:
                result["remote_only_notes"] = {"count": len(open_to_client), "sources": open_to_client[:5]}
            if getattr(args, "passages", False):
                # Only on request: on a large vault this reads every source again. Plain sync stays as fast as before.
                _ensure_scripts_path()
                from beyin_v3_passage import warm
                try:
                    result["passages"] = warm(store)
                except Exception as exc:  # derived data: the sync above has already succeeded
                    result["passages"] = {"status": "error", "error": type(exc).__name__}
        elif args.command == "hafta":
            from datetime import date
            from beyin_v3_recap import collect_week, source_filter
            refreshed = sync.sync(index_only=True)
            with store._connect() as db:
                result = collect_week(vault, state, store, db, source_filter(vault, state), date.today())
            result["partial"] = refreshed.get("status") != "succeeded"
        elif args.command == "recap":
            human = args.human and not args.json
            is_daily_human = human and args.since is None and args.until is None
            days = (1 if is_daily_human else 7) if args.days is None else args.days
            if not 1 <= days <= 366 or not 1 <= args.limit <= 100:
                raise ValueError('recap days must be 1..366 and limit must be 1..100')
            refreshed = sync.sync(index_only=human)
            from beyin_v3_projections import is_receipt_view_conflict
            source_conflicts = [c for c in refreshed.get('conflicts', []) if not is_receipt_view_conflict(c)]
            if source_conflicts:
                raise sync_blocked('Recap blocked: source sync conflict. Run sync to inspect sources.')
            from beyin_v3_projections import recent_receipts
            allowed = None
            if human:
                _ensure_scripts_path()
                import beyin_v3_recap as recap_mod
                allowed = recap_mod.source_filter(vault, state)
            with store._connect() as db:
                if is_daily_human:
                    from datetime import datetime, timedelta, timezone
                    local_today = datetime.now(timezone.utc).astimezone().date()
                    from beyin_v3_writelog import snapshot_status
                    since_day = local_today - timedelta(days=days - 1)
                    result = recent_receipts(db, days=days, limit=args.limit, vault=vault,
                                             since=since_day, until=local_today, source_allowed=allowed, include_session=True,
                                             evidence_status=lambda event: snapshot_status(store, event))
                    result = {'daily_summary': recap_mod.collect_daily_summary(
                        vault, state, store, db, result, refreshed, allowed, days=days, today=local_today
                    )}
                else:
                    # Without the range flags this is exactly the call recap made before they existed.
                    bounds = {name: bound for name, bound in (('since', args.since), ('until', args.until)) if bound is not None}
                    result = recent_receipts(db, days=days, limit=args.limit, vault=vault, source_allowed=allowed, **bounds)
            view_conflicts = [c for c in refreshed.get('conflicts', []) if is_receipt_view_conflict(c)]
            if view_conflicts:
                result['view_conflicts'] = view_conflicts
            if not is_daily_human and refreshed.get('status') == 'degraded':
                warnings, withheld = engine.agent_sync_warnings(refreshed.get('warnings', []))
                result['partial'] = True
                if human:
                    warnings = [w for w in warnings if allowed(w.get('source') or '')]
                    warnings = [{'kind': w.get('kind')} for w in warnings]
                result['source_sync'] = {'status': 'degraded', 'warnings': warnings[:20],
                                         'warning_count': len(warnings), 'truncated': len(warnings) > 20}
                if withheld:
                    result['source_sync']['privacy_frontmatter_count'] = withheld
        elif args.command == "session-undo":
            _ensure_scripts_path()
            import beyin_v3_writelog as write_log
            if args.session == "":
                raise ValueError("--session cannot be empty")
            if args.apply == "":
                # An unset shell variable read as "preview only" and exited 0: nothing was restored.
                raise ValueError("--apply cannot be empty; pass the plan_id of the reviewed preview")
            key = args.session_key
            if args.session is not None:
                if args.client is not None:
                    raw = raw_env_session(args.client)
                    env_raw = {raw} if raw else set()
                else:
                    env_raw = {os.environ[name] for name in (
                        "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID",
                        "BEYIN_V3_SESSION_ID", "PI_SESSION_ID", "CODEX_THREAD_ID",
                    ) if os.environ.get(name)}
                if re.fullmatch(r"[0-9a-f]{24}", args.session) and args.session not in env_raw:
                    key = args.session
                else:
                    key = write_log.session_key(args.session, vault, state=state, harness=args.client)
            if not re.fullmatch(r"[0-9a-f]{24}", key):
                raise ValueError("session key must be 24 lowercase hex characters")
            if args.client is not None and not re.fullmatch(r"[a-z]{1,32}", args.client):
                raise ValueError("--client names a client, such as claude or pi")
            if args.note is not None:
                write_log.check_source(args.note)
            if args.apply and not (state / "memory.sqlite3").is_file():
                raise ValueError('no local history for the reviewed plan')
            if args.apply:
                restore_sync = load_sync()(vault, state)
                result = write_log.apply_restore(restore_sync, key, args.client, args.audience, args.note, args.apply)
            elif not (state / "memory.sqlite3").exists():
                result = {"session": key, "client": args.client, "applied": False, "log": "absent",
                          "limits": write_log.UNDO_LIMITS, "notes": []}
            else:
                reader = load_engine().MemoryStore(state, vault, read_only=True)
                result = write_log.undo_plan(reader, vault, key, client=args.client, audience=args.audience)
                if args.note:
                    result['notes'] = [row for row in result['notes'] if row.get('source') == args.note]
                selected = write_log.restore_selection(reader, result, args.audience, args.note)
                result['apply_actions'] = [{'source': row['source'], 'action': row['action']} for row in selected['entries']]
                if selected['entries']:
                    result['plan_id'] = write_log.restore_token(selected)
                pending, foreign = write_log.restore_journals(vault, {row['source'] for row in selected['entries']},
                                                              store=reader)
                if pending:
                    result['pending_transactions'] = [name for name, _ in pending]
                if foreign:
                    # Another device or an earlier state directory: never rerun here, so it does not block.
                    result['foreign_pending_transactions'] = [name for name, _ in foreign]
        elif args.command == "session-writes":
            _ensure_scripts_path()
            import beyin_v3_writelog as write_log
            key, client = args.session_key, args.client
            if args.session == "":
                raise ValueError("--session cannot be empty")
            if args.session is not None:
                key = write_log.session_key(args.session, vault, state=state, harness=args.client)
            elif args.harness:
                if client is not None:
                    raise ValueError("--harness already names the client; --client needs --session or --session-key")
                raw = os.environ.get(WRITE_LOG_ENV[args.harness])
                if not raw:
                    raise ValueError("no " + args.harness + " session ID in this environment")
                key, client = write_log.session_key(raw, vault, state=state, harness=args.harness), args.harness
            if key is not None and not re.fullmatch(r"[0-9a-f]{24}", key):
                raise ValueError("session key must be 24 lowercase hex characters")
            if client is not None and (args.source or not re.fullmatch(r"[a-z]{1,32}", client)):
                raise ValueError("--client names a client of a session query, such as claude or pi")
            if args.source is not None:
                write_log.check_source(args.source)
            if not (state / "memory.sqlite3").exists():
                result = {"session": key, "client": client, "source": None, "log": "absent",
                          "limits": write_log.LIMITS, "writes": []}
            else:
                result = write_log.report(load_engine().MemoryStore(state, vault, read_only=True), vault,
                                          key=key, source=args.source, client=client, audience=args.audience)
        elif args.command == "journey":
            if args.months is not None and not 1 <= args.months <= 120:
                raise ValueError('journey months must be 1..120')
            refreshed = sync.sync(index_only=True)
            from beyin_v3_projections import is_receipt_view_conflict
            source_conflicts = [c for c in refreshed.get('conflicts', []) if not is_receipt_view_conflict(c)]
            if source_conflicts:
                raise sync_blocked('Journey blocked: source sync conflict. Run sync to inspect sources.')
            _ensure_scripts_path()
            import beyin_v3_journey as journey_mod
            with store._connect() as db:
                result = journey_mod.collect_journey(vault, state, store, db, months=args.months,
                                                     details=args.details, publication=args.write)
            view_conflicts = [c for c in refreshed.get('conflicts', []) if is_receipt_view_conflict(c)]
            if view_conflicts:
                result['view_conflicts'] = view_conflicts
            if refreshed.get('status') == 'degraded':
                allowed = journey_mod.source_filter(vault, state)
                warnings, _ = engine.agent_sync_warnings(refreshed.get('warnings', []))
                warnings = [{'kind': w.get('kind')} for w in warnings if allowed(w.get('source') or '')]
                if warnings:
                    result['partial'] = True
                    result['source_sync'] = {'status': 'degraded', 'warnings': warnings[:20],
                                             'warning_count': len(warnings), 'truncated': len(warnings) > 20}
            if args.write:
                if result.get('partial'):
                    raise ValueError('Journey publication requires a successful source sync')
                result['publication'] = journey_mod.write_journey(vault, state, result)
                result['read_only'] = False
        elif args.command == "triage":
            _ensure_scripts_path()
            import beyin_v3_triage as triage_module
            try:
                review_store = load_engine().MemoryStore(state, vault, read_only=True)
                review = load_sync().reader(review_store).review_health(source_verified=True)
            except Exception as exc:
                review = {'status': 'unavailable', 'error': type(exc).__name__}
            result = triage_module.triage(vault, state=state, stale_days=args.stale_days,
                                          digest_days=args.digest_days, review=review)
        elif args.command == "audit":
            _ensure_scripts_path()
            import beyin_v3_audit as audit_module
            result = audit_module.audit_memory(
                vault,
                state=state,
                target_file=args.target,
                threshold=args.threshold,
                min_shared=args.min_shared,
                limit=args.limit,
            )
        elif args.command == "ingest":
            payload = read_json(args.file)
            if not isinstance(payload, list):
                result = store.ingest(payload)
            else:
                # Each record commits in its own transaction, so a batch used to stop at the
                # first bad item with the earlier ones already stored and nothing saying so.
                # Validate the whole batch before the first write and keep the failing index.
                validated = []
                for index, record in enumerate(payload):
                    try:
                        validated.append(store._validate(record))
                    except Exception as exc:
                        exc.batch_ingest = {"failed_index": index, "written_ids": []}
                        raise
                # A duplicate id in the list, or one already stored with a different payload,
                # used to commit the earlier items before ingest raised. Refuse the batch first.
                seen = {}
                for index, record in enumerate(validated):
                    previous = seen.get(record["id"])
                    if previous is not None and engine._json(previous) != engine._json(record):
                        exc = engine.RevisionConflict("existing id; use update_task with expected revision")
                        exc.batch_ingest = {"failed_index": index, "written_ids": []}
                        raise exc
                    seen[record["id"]] = record
                with store._connect() as db:
                    for index, record in enumerate(validated):
                        old = db.execute("SELECT payload FROM records WHERE id=?", (record["id"],)).fetchone()
                        if old and old[0] != engine._json(record):
                            exc = engine.RevisionConflict("existing id; use update_task with expected revision")
                            exc.batch_ingest = {"failed_index": index, "written_ids": []}
                            raise exc
                result = []
                for index, record in enumerate(payload):
                    try:
                        result.append(store.ingest(record))
                    except Exception as exc:
                        exc.batch_ingest = {"failed_index": index,
                                            "written_ids": [item["id"] for item in result]}
                        raise
        elif args.command == "selftest":
            _ensure_scripts_path()
            import beyin_v3_selftest as selftest_mod
            if args.add_question:
                if not args.source:
                    argument_parser.error("--source is required with --add-question")
                result = selftest_mod.add_question(vault, args.questions, args.add_question, args.source, args.sentence)
            else:
                result = selftest_mod.run_selftest(
                    vault, state, args.questions, args.limit, args.audience,
                    mode=args.mode, budget=8000 if args.budget is None else args.budget)
        elif args.command == "note-read":
            result = sync.note_read(args.source)
            if args.must_exist and not result['exists']:
                # The documented note error: status error, exit 1. Exit 2 stays "conflict".
                raise FileNotFoundError('note not found: ' + result['source'])
            if args.sha_only:
                # Keep the normal read validations; only shorten the output.
                result = {key: result[key] for key in ('source', 'exists', 'sha256')}
        elif args.command == "note-edit":
            result = sync.note_edit(note_request(args.file, args, request_json))
        elif args.command == "note-create":
            payload = note_request(args.file, args, request_json)
            source = payload.get("source")
            if not isinstance(source, str) or not source.strip():
                raise ValueError("note-create requires 'source' (string path)")
            body = _body_text(payload, "note-create")
            metadata = payload.get("metadata")
            if metadata is not None and not isinstance(metadata, dict):
                raise ValueError("note-create 'metadata' must be a JSON object")
            result = sync.note_create(source, body, metadata,
                                      idempotency_key=payload.get("idempotency_key"),
                                      evidence_refs=payload.get("evidence_refs"))
        elif args.command == "homepage-create":
            _ensure_scripts_path()
            from beyin_v3_homepages import create
            result = create(sync, request_json(args.file))
        elif args.command == "task-create":
            payload = request_json(args.file)
            if not isinstance(payload, dict):
                raise ValueError("task-create payload must be a JSON object")
            source = payload.get("source")
            if not isinstance(source, str) or not source.strip():
                raise ValueError("task-create requires 'source' (string path)")
            body = _body_text(payload, "task-create")
            metadata = payload.get("metadata")
            if not isinstance(metadata, dict):
                raise ValueError("task-create requires 'metadata' object")
            result = sync.task_create(source, body, metadata)
        elif args.command == "feedback":
            _ensure_scripts_path()
            import beyin_v3_usage as usage
            if args.list:
                if args.target is not None or args.verdict is not None or args.session is not None:
                    raise ValueError("feedback --list takes no target, verdict or --session")
                listed = []
                if (state / "memory.sqlite3").exists():
                    listed = usage.flagged_notes(state, load_engine().MemoryStore(state, vault, read_only=True))
                result = {"notes": listed}
            elif args.target is None or args.verdict is None:
                raise ValueError("feedback needs a target and a verdict, or --list")
            else:
                if args.session is not None:
                    session = args.session if re.fullmatch(r"[0-9a-f]{24}", args.session) else usage.session_key(args.session)
                else:
                    identities = {os.environ[name] for name in ("BEYIN_V3_SESSION_ID", *WRITE_LOG_ENV.values())
                                  if os.environ.get(name)}
                    session = usage.session_key(identities.pop()) if len(identities) == 1 else None
                result = usage.record_feedback(state, args.target, args.verdict, session=session)

        elif args.command == "goal":
            from beyin_v3_checkpoint import goal_setting, session_goal
            if not goal_setting(state):
                raise ValueError('enable local goals with preferences --session-goal on')
            key = write_log_session(vault, args.harness, args.session, state)
            if not key:
                raise ValueError('a valid session is required')
            if args.goal_text is not None and not session_goal(store, args.harness, key, args.goal_text, replace=True):
                raise ValueError('the goal must contain 1 to 12000 characters')
            result = {'goals': session_goal(store, args.harness, key, history=True) or []}
        elif args.command == "checkpoint":
            payload = request_json(args.file)
            _ensure_scripts_path()
            import beyin_v3_checkpoint
            checkpoint_sync = None if dry_checkpoint else load_sync()(vault, state)
            if checkpoint_sync is not None and policy:
                checkpoint_sync.secret_policy = policy
            result = beyin_v3_checkpoint.run_checkpoint(
                checkpoint_sync, vault, state, payload,
                harness=args.harness, session=args.session or env_session(args.harness),
                dry_run=args.dry_run,
                write_session=write_log_session(vault, args.harness, args.session, state)
            )
        elif args.command == "mutation-queue":
            _ensure_scripts_path()
            import beyin_v3_mutation as mutation
            if args.status is not None and not args.list:
                raise ValueError("--status filters --list")
            if args.enable or args.disable:
                result = mutation.set_enabled(state, args.enable)
            elif args.enqueue:
                payload = request_json(args.file)
                if not isinstance(payload, dict):
                    raise ValueError("enqueue file must be a JSON object {action, source, payload}")
                result = mutation.enqueue_mutation(state, payload.get('action'), payload.get('source'), payload.get('payload'),
                                                   vault=vault, mutation_id=payload.get('mutation_id'))
            elif args.replay:
                # The engine is built only after the switch and queue checks, so an off queue opens nothing.
                result = mutation.replay_mutations(vault, state, on_write=lambda: mark_session_edit(state, vault))
            elif args.clear_applied:
                result = mutation.clear_applied(state)
            elif args.retry or args.dismiss:
                result = mutation.resolve(state, args.retry or args.dismiss, retry=bool(args.retry))
            elif args.list:
                result = mutation.list_mutations(state, status=args.status)
            else:
                result = mutation.status(state)
        elif args.command == "devices":
            _ensure_scripts_path()
            import beyin_v3_devices as devices_mod
            options = {"level": args.level, "phone_sync": args.phone_sync}
            given = [name for name, value in options.items() if value is not None]
            if given and not (args.plan or args.apply):
                raise ValueError("--" + given[0].replace("_", "-") + " is only valid with --plan or --apply")
            if args.push and not args.sync_once:
                raise ValueError("--push is only valid with --sync-once")
            if args.detect:
                result = devices_mod.detect(vault, state)
            elif args.plan:
                result = devices_mod.public_plan(devices_mod.plan(vault, state, options))
            elif args.apply:
                result = devices_mod.apply(vault, state, options)
            elif args.sync_once:
                def _run_local_sync():
                    return load_sync()(vault, state).sync()
                result = devices_mod.sync_once(vault, state, push=bool(args.push), sync_callback=_run_local_sync)
            else:
                result = devices_mod.status(vault, state)
        elif args.command == "context":
            default_limit = 20 if args.list_mode else 5
            params = {"query": args.query, "project": args.project, "audience": args.audience,
                      "statuses": args.statuses,
                      "limit": default_limit if args.limit is None else args.limit,
                      "budget_chars": args.budget_chars}
            if args.near_name and args.jev:
                raise ValueError("--near-name requires local context")
            explicit_share = args.share
            if args.file:
                supplied = read_json(args.file)
                if not isinstance(supplied, dict) or set(supplied) - (set(params) | {"share"}):
                    raise ValueError("Context JSON contains unsupported fields")
                if "share" in supplied:
                    file_share = supplied.pop("share")
                    if explicit_share is None:
                        explicit_share = file_share
                params.update(supplied)
            if args.near_name:
                params["near_name"] = True
            if args.project is not None:
                params["project"] = args.project
            if params["audience"] not in ("internal", "public"):
                raise ValueError("context audience must be internal or public")
            if not isinstance(params["query"], str) or not params["query"].strip():
                raise ValueError('Ne arayacağınızı da yazın, örneğin: beyin.py ara "toplantı kararı"')
            named_workspaces = []
            also = args.also[0] if args.also else None
            if params["project"] is None:
                params["project"], named_workspaces = engine.context_workspaces(vault, params["query"])
                if also is not None:
                    _, other_names = engine.context_workspaces(vault, also)
                    scopes = set(named_workspaces) | set(other_names)
                    if len(scopes) > 1:
                        raise ValueError("--also names multiple workspaces; select one with --project")
                    params["project"] = next(iter(scopes), None)
            if args.strip_fillers:
                if args.jev:
                    raise ValueError("--strip-fillers is only available for local context")
                params["query"] = engine.strip_query_fillers(params["query"])
                if also is not None:
                    also = engine.strip_query_fillers(also)
            if also is not None and also.strip():
                params["also"] = also
            if args.list_mode:
                if explicit_share is not None:
                    raise ValueError("--share cannot be combined with --list")
                params["list_mode"] = True
            if explicit_share is not None:
                if args.jev:
                    raise ValueError("--share is only available for local context")
                if explicit_share not in ("top", "balanced"):
                    raise ValueError("share must be 'top' or 'balanced'")
                share = explicit_share
            elif args.list_mode:
                share = "top"  # a candidate list carries no note bodies to share a budget across
            elif not args.jev:
                share_pref = state / "context-share.json"
                if share_pref.exists() or share_pref.is_symlink():
                    try:
                        _ensure_scripts_path()
                        import beyin_v3_preferences as preferences
                        share = preferences.read_context_share(state)[0]
                    except ImportError:
                        share = "top"
                else:
                    share = "top"
            else:
                share = None

            if not read_only_context and context_refusal is None:
                try:
                    refreshed = sync.sync()
                except (OSError, sqlite3.Error) as exc:
                    if args.jev or not state_write_refused(exc, state):
                        raise
                    context_refusal = exc
                    store = engine.MemoryStore(state, vault, read_only=True)
            if read_only_context or context_refusal is not None:
                result = store.context_for(args.harness, explicit=True, share=share, term_dictionary=True, **params)
                result['source_sync'] = {'status': 'skipped', 'reason': 'explicit_no_sync' if read_only_context
                                         else 'state_not_writable'}
            else:
                from beyin_v3_projections import is_receipt_view_conflict
                source_conflicts = [c for c in refreshed.get('conflicts', []) if not is_receipt_view_conflict(c)]
                if source_conflicts:
                    raise sync_blocked('Context blocked: source sync '+str(refreshed.get('status', 'failed'))+'. Run sync with the same vault/state to inspect and reconcile source issues, then retry context.')
                # Harness selection deliberately does not change retrieval semantics.
                if args.jev:
                    from beyin_v3_jev import advise_context
                    result = advise_context(sync.store, **params)
                else:
                    result = sync.store.context_for(args.harness, explicit=True, share=share, term_dictionary=True, **params)
                view_conflicts = [c for c in refreshed.get('conflicts', []) if is_receipt_view_conflict(c)]
                if view_conflicts:
                    result['view_conflicts'] = view_conflicts
                if refreshed.get('status') == 'degraded':
                    warnings, withheld = engine.agent_sync_warnings(refreshed.get('warnings', []))
                    result['partial'] = True
                    result['source_sync'] = {
                        'status': 'degraded',
                        'warning_count': len(warnings),
                        'warnings': warnings[:20],
                        'truncated': len(warnings) > 20,
                    }
                    if withheld:
                        result['source_sync']['privacy_frontmatter_count'] = withheld
            # Diagnose only the final delivered payload, never hidden/stale/unselected
            # records. This is lexical coverage, not evidence that a topic is absent.
            def delivered_text(value):
                if isinstance(value, str):
                    return value
                if isinstance(value, dict):
                    return ' '.join(delivered_text(item) for item in value.values())
                if isinstance(value, list):
                    return ' '.join(delivered_text(item) for item in value)
                return str(value) if value is not None else ''

            covered = set()
            for record in result.get('records', []):
                keys = ('text', 'title', 'facts', 'aliases')
                if not args.jev and engine._is_task(record):
                    keys += engine.TASK_SEARCH_FIELDS
                covered.update(engine._tokens(' '.join(
                    delivered_text(record.get(key, '')) for key in keys)))
            def unmatched(wording):
                return sorted({word for word in re.findall(r'[a-z0-9]+', engine._fold(wording))
                               if engine._stem(word) not in engine.STOPWORDS | covered})

            hints = [STATE_NOT_WRITABLE_CONTEXT] if context_refusal is not None else []
            if not args.jev and also is None and result.get('abstained'):
                import beyin_v3_preferences as preferences
                try:
                    language = preferences.read_note_language(vault)
                except (ValueError, OSError):
                    language = ''
                if language:
                    hints.append(f'The configured note language is {language}. If your query uses another '
                                 'language, retry with --also and subject words in the note language. Keep names as given.')
            # Nothing found, and part of the vault was never looked at: say so (never to a public reader).
            if not result.get('records') and params['audience'] == 'internal':
                skipped, deeper = unsearched_folders(vault)
                if skipped or deeper:
                    result['unsearched_folders'], result['unsearched_subfolder_count'] = skipped[:20], deeper
                    hints.append(unsearched_hint(skipped, deeper))
            if hints:
                result['hint'] = ' '.join(hints)
            result['unmatched_terms'] = unmatched(params['query'])
            if also is not None:
                result['also_unmatched_terms'] = unmatched(also)
            result['project'] = params['project']
            if len(named_workspaces) > 1:
                result['named_workspaces'] = list(named_workspaces)
        elif args.command in ("jev-review", "jev-answer", "jev-memory"):
            from beyin_v3_jev import review_candidate, verify_answer
            max_chars = 32000 if args.command == "jev-answer" else 24000
            # Bounded read also applies to stdin; never echo raw proposal errors.
            if args.file == "-":
                raw = sys.stdin.read(max_chars + 1)
            else:
                # utf-8-sig, as every other --file reader: Windows PowerShell 5.1 writes a BOM.
                with reading_input(args.file), Path(args.file).open(encoding="utf-8-sig") as handle:
                    raw = handle.read(max_chars + 1)
            if len(raw) > max_chars:
                raise ValueError("proposal_too_large")
            refreshed = sync.sync()
            if refreshed.get('status') != 'succeeded':
                raise ValueError("proposal_source_sync_incomplete")
            handler = verify_answer if args.command == "jev-answer" else review_candidate
            if args.command == "jev-memory":
                from beyin_v3_memory_assessment import assess_memory
                handler = assess_memory
            with reading_input(args.file):
                proposal = json.loads(raw)
            result = handler(sync.store, proposal, project=args.project)
        elif args.command == "receipt-forget":
            _ensure_scripts_path()
            from beyin_v3_receipt_forget import apply, plan
            result = plan(vault, state, args.event_id, args.hash)
            if args.apply:
                result = apply(load_sync()(vault, state), args.event_id, args.hash)
        elif args.command == "receipt-forget-preview":
            _ensure_scripts_path()
            from beyin_v3_receipt_preview import preview
            result = preview(vault, state, args.event_id, args.hash)
        elif args.command == "receipt":
            if receipt_flags:
                summary = args.summary
                if args.summary_file is not None:
                    # Read the same text as JSON mode; the receipt engine normalizes line endings.
                    # utf-8-sig drops the BOM from Windows PowerShell 5.1 -Encoding UTF8.
                    if "--summary-file" in inputs:
                        summary = inputs.pop("--summary-file")
                    else:
                        summary = read_text_input(args.summary_file, "--summary-file", newline="")
                payload = {"event_id": args.event_id, "summary": summary, "refs": args.ref}
                if args.evidence:
                    payload.update(evidence=args.evidence, reason=args.reason)
                if args.session is not None:
                    payload["session"] = args.session
                if args.link:
                    payload["links"] = args.link
            elif args.harness is not None:
                # An explicit harness needs no preflight read for client selection.
                payload = request_json(args.file if args.file is not None else "-")
            if not isinstance(payload, dict):
                raise ValueError("receipt payload must be a JSON object")
            _ensure_scripts_path()
            # A bare receipt in Claude Code must still resolve this session's learning candidates.
            # Keep client and write-log attribution together. Never lend Claude's ID to named Codex.
            ambiguous = False
            if args.harness is None and 'harness' not in payload and 'session' not in payload:
                client = write_log_client()
                if client and client[0] == 'claude':
                    harness = 'claude'
                # Defaulting to Codex in a nested shell could attest to an outer session's older write.
                ambiguous = client is None and bool(os.environ.get('CODEX_THREAD_ID'))
            log_key = None
            if not ambiguous:
                log_key = write_log_session(vault, harness, payload.get('session'), state)
                if 'session' not in payload and (session := env_session(harness)):
                    payload['session'] = session
            session = payload.get('session')
            # A raw ID a receipt cannot store takes the checkpoint's and the hook's key (#1415): Hermes
            # Desktop IDs are too long, channel IDs such as telegram:42 use characters it refuses.
            if isinstance(session, str) and session.strip() and not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', session):
                from beyin_v3_parallel import receipt_session
                session = receipt_session(session)
            result = sync.receipt(payload.get("event_id"), payload.get("summary"),
                                  payload.get('refs'), harness, session=session,
                                  links=payload.get('links'), write_session=log_key,
                                  evidence=payload.get('evidence'), reason=payload.get('reason'))
            import beyin_v3_writelog as write_log
            # Read-time evidence for the accepted receipt (#967); it never changes the receipt status.
            result["evidence"] = write_log.receipt_evidence_for(sync, vault, result.get("source"))
            if harness != "manual" and payload.get("refs"):
                try:
                    from beyin_v3_learning import receipt_advice
                    advice = receipt_advice(sync, result)
                    if advice:
                        result["learning"] = advice
                except Exception:
                    pass  # A learning hint must never fail a committed receipt, including on a mixed install.
        elif args.command == "history":
            # History is source-verified, so refresh first like context: an edit
            # made just before this command must not hide the audit trail.
            refreshed = sync.sync()
            if refreshed.get('status') == 'conflict':
                raise sync_blocked('History blocked: source sync conflict. Run sync with the same vault/state to inspect and reconcile source issues, then retry history.')
            result = sync.store.history(args.record_id)
            if refreshed.get('status') == 'degraded':
                # The public stdout contract remains a JSON list. Warning sources are vault
                # paths a person reads, so they keep their real characters (#587).
                warnings, withheld = engine.agent_sync_warnings(refreshed.get('warnings', []))
                report = {'status': 'degraded', 'warnings': warnings[:20],
                          'warning_count': len(warnings), 'truncated': len(warnings) > 20}
                if withheld:
                    report['privacy_frontmatter_count'] = withheld
                print_error({'source_sync': report}, sys.stderr, embedded=return_result)
        elif args.command == "observation":
            _ensure_scripts_path()
            import beyin_v3_observations as observations
            if args.action == "add":
                session = write_log_session(vault, args.harness, args.session, state)
                if session is None:
                    raise ValueError("observation add needs --session (the Receipt session value) or a client session")
                result = observations.add(vault, state, session, args.observation_type, args.text, args.quote)
            elif args.action == "list":
                result = {"observations": observations.list_items(vault, state, include_decided=args.all)}
            else:
                result = observations.decide(sync, args.id, args.action, reason=args.reason, confirm=args.confirm)
        elif read_only_review:
            from beyin_v3_learning import learning_review
            from beyin_v3_projections import recent_receipts
            from beyin_v3_recap import source_filter
            with store._connect() as db:
                shown = recent_receipts(db, days=7, limit=100, vault=vault, include_session=True,
                                        source_allowed=source_filter(vault, state))
            result = learning_review(vault, shown)
            if result['pending'] or result['missing_label']:
                result['next_step'] = ('Beyanları kaynaklarından doğrulayın. Kalıcıysa aynı kapsamdaki kavram '
                                       'notunu güncelleyin veya oluşturun. Eski iş kaydını değiştirmeyin. '
                                       'Kullanıcı hakkındaki çıkarımlar ayrıca onay gerektirir.')
        elif args.command == "learn":
            _ensure_scripts_path()
            from beyin_v3_learning import stage_candidate, list_candidates, resolve_candidates
            # Codex and OpenCode receipts bind their own shell ID, so a candidate staged in such a
            # shell must use it too. Any other client identity in the environment still comes first.
            sess = args.session or env_session() or env_session("codex") or env_session("opencode") or "cli"
            if getattr(args, "all", False):
                target_sess = None
            else:
                target_sess = sess
            if args.resolve:
                if args.source is not None and not args.source.strip():
                    # An empty shell variable must not close every candidate; nothing reopens them.
                    raise ValueError("learning source cannot be empty")
                count = resolve_candidates(state, session=target_sess, target_status=args.resolve, strict=True,
                                           sources=None if args.source is None else [args.source],
                                           scope=args.scope, vault=vault)
                result = {"status": "succeeded", "resolved_count": count, "session": target_sess, "target_status": args.resolve}
            elif args.candidate:
                result = stage_candidate(state, sess, args.candidate, source=args.source or "", scope=args.scope or "global",
                                         vault=vault)
            elif args.list:
                list_sess = None if getattr(args, "all", False) else (args.session or None)
                result = {"candidates": list_candidates(state, session=list_sess, scope=args.scope, strict=True,
                                                         include_cli_fallback=False, vault=vault)}
            else:
                raise ValueError("one of --candidate, --list, or --resolve is required")
        elif args.command == "workspace":
            _ensure_scripts_path()
            import beyin_v3_workspaces as workspaces
            wid = args.workspace_id or args.explicit_id
            result = workspaces.manage(
                vault,
                args.action,
                workspace_id=wid,
                name=args.name,
                kind=args.kind,
                description=getattr(args, "description", None),
                rules=getattr(args, "rules", None),
                source=args.source,
                dry_run=getattr(args, "dry_run", False),
                include_archived=getattr(args, "all", False),
            )
        elif args.command == "lint":
            _ensure_scripts_path()
            import beyin_v3_lint as linter
            result = linter.manage(vault, "lint", folder=args.folder, state=state)
        elif args.command == "moc":
            _ensure_scripts_path()
            import beyin_v3_lint as linter
            result = linter.manage(vault, "moc", folder=args.folder, moc_file=args.file)
        else:
            payload = request_json(args.file)
            if not isinstance(payload, dict):
                raise ValueError("task-update payload must be a JSON object")
            task_id = payload.get("id")
            if not isinstance(task_id, str) or not task_id.strip():
                raise ValueError("task-update requires 'id' (string task id)")
            if "expected_revision" not in payload or type(payload["expected_revision"]) is not int:
                raise ValueError("task-update requires 'expected_revision' (integer)")
            changes = payload.get("changes")
            if not isinstance(changes, dict):
                raise ValueError("task-update requires 'changes' object")
            result = sync.update_task(task_id, payload["expected_revision"], changes)
        if (writes_source(args)
                and (args.command not in ("note-edit", "homepage-create", "observation") or result.get('status') == 'written')
                and (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
                     or os.environ.get("PI_SESSION_ID"))):
            mark_session_edit(state, vault, result.get("source"))
        exit_code = 0
        if (args.command == "devices" and args.sync_once and isinstance(result, dict)
                and result.get("status") in ("conflict", "dirty_worktree", "busy", "push_rejected", "push_timeout",
                                         "sync_degraded", "unsafe_incoming")):
            exit_code = 2
        if return_result:
            return result, exit_code
        if args.command == "recap" and args.human and not args.json and isinstance(result.get("daily_summary"), dict):
            _ensure_scripts_path()
            import beyin_v3_recap as recap_mod
            recap_mod.write_human_output(recap_mod.format_human(result), stream=sys.stdout)
            return exit_code
        if args.command == "journey" and args.human and not args.json:
            _ensure_scripts_path()
            import beyin_v3_journey as journey_mod
            journey_mod.write_human_output(journey_mod.format_human(result), stream=sys.stdout)
            return exit_code
        if args.command == "context" and args.compact_json:
            utf8_output()
            separators = (",", ":")
            print(readable_json(result, separators=separators) if writes_utf8(sys.stdout)
                  else json.dumps(result, ensure_ascii=True, separators=separators))
        elif args.command == "context" and args.list_mode:
            print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
        else:
            print(json.dumps(result, ensure_ascii=True, indent=2))
        return exit_code
    except Exception as exc:
        if args.command == "sync" and type(exc) is sqlite3.DatabaseError and state is not None and damaged_index(state):
            try:
                aside = set_index_aside(state, vault)
            except ValueError as refused:
                exc = refused
            except (OSError, sqlite3.Error):
                pass  # another program holds it, or it is another vault's: the error below names the file
            else:
                result, code = main(argv, return_result=True, outside_check=outside_check)
                if aside:
                    result["index_rebuilt"] = aside
                if return_result:
                    return result, code
                print(json.dumps(result, ensure_ascii=True, indent=2))
                return code
        # No traceback or raw input dump: callers retain their local source files.
        error = {"error": type(exc).__name__, "message": str(exc)}
        if args.command in ("receipt-forget", "receipt-forget-preview"):
            if type(exc).__name__ != "PreviewError":
                error = {"error": "PreviewError", "message": "Local receipt scope could not be verified"}
        # A record that raised after validating a batch still reports which index failed and
        # what was already written; the error name and message keep their existing shape.
        batch = getattr(exc, "batch_ingest", None)
        if isinstance(batch, dict):
            error.update(batch)
        # A failed workspace provision names what its rollback removed and anything it had to keep.
        reconciliation = getattr(exc, "workspace_reconciliation", None)
        if isinstance(reconciliation, dict):
            error["reconciliation"] = reconciliation
        code = 1
        if isinstance(exc, ArgumentParsingError):
            error["error"] = "SystemExit"
            code = 2
        if args.command in NOTE_JSON_COMMANDS and type(exc).__name__ == "OutsideSecretRefused":
            error['status'] = 'error'  # Before the notes import: a partial runtime still says why.
        elif args.command in NOTE_JSON_COMMANDS:
            from beyin_v3_notes import NoteConflict, NotePartialWrite
            code = 2 if isinstance(exc, NoteConflict) else 1
            error['status'] = 'conflict' if code == 2 else 'error'
            if isinstance(exc, NotePartialWrite):
                error.update(exc.details)
        if type(exc) is sqlite3.DatabaseError and state is not None and damaged_index(state):
            # "database disk image is malformed" names no file; this one is rebuilt from the notes.
            error["file"] = str(state / "memory.sqlite3")
            error["hint"] = DAMAGED_REPAIRS["memory.sqlite3"]
        elif isinstance(getattr(exc, "beyin_hint", None), str):
            error.update(explain_file(exc) or {"hint": exc.beyin_hint})
        elif index_locked(exc):
            error["hint"] = INDEX_LOCKED_HINT
        elif isinstance(exc, ValueError) and str(exc) == "runtime belongs to another vault" and state is not None:
            error["hint"] = moved_vault_hint(state, vault)
        elif isinstance(exc, ValueError) and str(exc) in ERROR_HINTS:
            error["hint"] = ERROR_HINTS[str(exc)]
        elif args.command != "doctor" and state is not None and state_write_refused(exc, state):  # doctor only reads
            error.setdefault("hint", STATE_WRITE_REFUSED_HINT)
        elif isinstance(exc, ImportError) and state is not None and os.path.lexists(state / "update-journal.json"):
            for key, value in RECOVERY_REQUIRED.items():
                error.setdefault(key, value)  # a note command keeps its status: error contract
            error["hint"] = RECOVERY_REQUIRED_HINT
        elif (isinstance(exc, ModuleNotFoundError) and str(exc.name).startswith("beyin_v3") or
              isinstance(exc, FileNotFoundError) and
              re.search(r"[\\/]\.claude[\\/]scripts[\\/]beyin_v3\w*\.py$", str(exc.filename))):
            error["hint"] = MISSING_FILES_HINT
        if "hint" not in error:
            error.update(explain_file(exc, state) or input_file(exc, args))
        if return_result:
            return error, code
        print_error(error, sys.stdout if args.command in NOTE_JSON_COMMANDS else sys.stderr)
        return code
    finally:
        # Also after a failure: a source replaced before a later step failed (a partial note write,
        # a refresh conflict) was still written. Not for a mutation-queue replay: it applies writes
        # that other sessions queued.
        if sync is not None and writes_source(args):
            log_session_write(sync, vault)


if __name__ == "__main__":
    raise SystemExit(main())
