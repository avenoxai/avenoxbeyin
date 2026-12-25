"""Adapt Kiro's plain-text command hooks to the shared V3 lifecycle handler."""
import sys
if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    # Python put this script's folder first on sys.path. It sits in the vault, where a stray
    # json.py or msvcrt.py must not replace the standard library: the import guard makes the
    # folder serve only Beyin's own modules. The guard is read from this folder by path, so a
    # copy elsewhere on sys.path cannot stand in for it. Guarded, the folder stays first and this
    # vault's runtime wins over a Beyin copy on PYTHONPATH; without the guard it goes last.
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
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")


def _is_reparse_or_link(info):
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(stat.S_ISLNK(info.st_mode) or (getattr(info, "st_file_attributes", 0) & reparse))


def _is_plain_hook_path(hook):
    try:
        info = os.lstat(hook)
        if _is_reparse_or_link(info) or not stat.S_ISREG(info.st_mode):
            return False
        parent_info = os.lstat(hook.parent)
        if _is_reparse_or_link(parent_info) or not stat.S_ISDIR(parent_info.st_mode):
            return False
    except OSError:
        return False
    return True


def context(vault, state, event, payload):
    """Return only context text; Kiro inserts successful stdout verbatim."""
    payload = dict(payload) if isinstance(payload, dict) else {}
    payload["hook_event_name"] = event
    prompt = payload.get("prompt")
    if event == "UserPromptSubmit" and (not prompt or isinstance(prompt, str) and not prompt.strip()):
        payload["prompt"] = os.environ.get("USER_PROMPT", "")
    hook = Path(__file__).with_name("beyin_v3_hook.py")
    if not _is_plain_hook_path(hook):
        return ""
    no_bytecode = ["-B"] if sys.flags.dont_write_bytecode else []  # the hook keeps compiled modules
    command = [sys.executable, *no_bytecode, str(hook), "--vault", str(vault), "--state", str(state),
               "--harness", "kiro", "--event", event]
    env = dict(os.environ, NoDefaultCurrentDirectoryInExePath="1")
    try:
        result = subprocess.run(command, input=json.dumps(payload), text=True,
                                encoding="utf-8", capture_output=True, env=env,
                                timeout=18 if os.name == "nt" else 7)
        if result.returncode:
            return ""
        output = json.loads(result.stdout)
        specific = output.get("hookSpecificOutput") if isinstance(output, dict) else None
        value = specific.get("additionalContext") if isinstance(specific, dict) else None
        return value if isinstance(value, str) else ""
    except (OSError, ValueError, RecursionError, subprocess.TimeoutExpired):
        # A hook transport failure cannot block a prompt or leak runtime JSON into context.
        return ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--event", required=True, choices=EVENTS)
    args = parser.parse_args()
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8-sig", errors="replace")
    try:
        payload = json.loads(sys.stdin.read(1_000_000).lstrip("\ufeff").strip() or "{}")
    except (ValueError, RecursionError):  # nesting the decoder cannot finish is invalid too
        payload = {}
    value = context(args.vault, args.state, args.event, payload)
    if value:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(value)


if __name__ == "__main__":
    main()
