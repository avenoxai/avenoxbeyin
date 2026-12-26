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
import subprocess
import sys


EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")


def context(vault, state, event, payload):
    """Return only context text; Kiro inserts successful stdout verbatim."""
    payload = dict(payload) if isinstance(payload, dict) else {}
    payload["hook_event_name"] = event
    prompt = payload.get("prompt")
    if event == "UserPromptSubmit" and (not prompt or isinstance(prompt, str) and not prompt.strip()):
        payload["prompt"] = os.environ.get("USER_PROMPT", "")
    hook = Path(__file__).with_name("beyin_v3_hook.py")
    no_bytecode = ["-B"] if sys.flags.dont_write_bytecode else []  # the hook keeps compiled modules
    command = [sys.executable, *no_bytecode, str(hook), "--vault", str(vault), "--state", str(state),
               "--harness", "kiro", "--event", event]
    try:
        # Bytes, decoded here: on Windows subprocess decodes text output in a reader thread,
        # where a codec error prints a stray traceback and leaves stdout as None.
        result = subprocess.run(command, input=json.dumps(payload).encode("utf-8"),
                                capture_output=True,
                                timeout=18 if os.name == "nt" else 7)
        if result.returncode or not isinstance(result.stdout, (bytes, bytearray)):
            return ""
        stdout = result.stdout.decode("utf-8")
        output = json.loads(stdout)
        specific = output.get("hookSpecificOutput") if isinstance(output, dict) else None
        value = specific.get("additionalContext") if isinstance(specific, dict) else None
        return value if isinstance(value, str) else ""
    except (OSError, ValueError, TypeError, RecursionError, subprocess.TimeoutExpired):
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
