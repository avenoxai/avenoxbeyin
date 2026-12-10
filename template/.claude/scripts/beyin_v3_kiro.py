"""Adapt Kiro's plain-text command hooks to the shared V3 lifecycle handler."""
import sys
if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    # Python put this script's folder first on sys.path. It sits in the vault, where a stray
    # json.py or msvcrt.py must not replace the standard library: the folder goes last and
    # serves only Beyin's own modules.
    sys.path.append(sys.path.pop(0))
    _bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no cache in the vault
    try:
        import beyin_v3_import_guard
        beyin_v3_import_guard.protect(sys.path[-1])
    except ImportError:  # run alone, outside the installed folder
        pass
    sys.dont_write_bytecode = _bytecode
    del _bytecode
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
    command = [sys.executable, str(hook), "--vault", str(vault), "--state", str(state),
               "--harness", "kiro", "--event", event]
    try:
        result = subprocess.run(command, input=json.dumps(payload), text=True,
                                encoding="utf-8", capture_output=True,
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
