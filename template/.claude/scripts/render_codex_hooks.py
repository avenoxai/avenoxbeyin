#!/usr/bin/env python3
"""Render project-local Codex hook wiring with absolute, safely quoted paths."""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import shlex
import sys
import tempfile
from typing import Any


HOOKS = {
    "SessionStart": ("session-start", 15, "Beyin memory bridge"),
    "UserPromptSubmit": ("prompt-counter", 5, "Beyin prompt counter"),
    "PreCompact": ("pre-compact", 10, "Beyin pre-compact flush"),
    # Codex caps SessionEnd handlers at three seconds.
    "SessionEnd": ("session-end", 3, "Beyin session flush"),
}
_RUNNERS = tuple(
    f"/.{client}/hooks/{stem}.{ext}"
    for stem, _, _ in HOOKS.values()
    for client, ext in (("claude", "sh"), ("claude", "ps1"), ("codex", "sh"))
)


def _command(path: Path, platform: str) -> str:
    if platform == "windows":
        quoted = '"' + str(path).replace('"', '\\"') + '"'
        return "pwsh.exe -NoProfile -ExecutionPolicy Bypass -File " + quoted
    return shlex.quote(str(path))


def _managed(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    command = str(entry.get("command", "")).replace("\\", "/")
    # A user script may extend a runner name, e.g. session-start.sh.local.
    return any(re.search(re.escape(fragment) + r"""(?=$|[\s'"])""", command)
               for fragment in _RUNNERS)


def render(vault: Path, platform: str) -> dict[str, Any]:
    vault = vault.expanduser().resolve()
    if not vault.is_dir():
        raise ValueError(f"vault-not-directory:{vault}")
    if platform == "windows":
        client, suffix = ".claude", ".ps1"
    else:
        client, suffix = ".codex", ".sh"
    hooks_dir = vault / client / "hooks"
    destination = vault / ".codex" / "hooks.json"
    try:
        current = json.loads(destination.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        current = {}
    except ValueError as exc:
        raise ValueError("codex-hooks-invalid-json; existing file preserved") from exc
    if not isinstance(current, dict):
        raise ValueError("codex-hooks-root-not-object")
    current_hooks = current.setdefault("hooks", {})
    if not isinstance(current_hooks, dict):
        raise ValueError("codex-hooks-not-object")

    # Remove only our own prior registrations. Unrelated project hooks and unfamiliar shapes stay.
    for event, matchers in list(current_hooks.items()):
        if not isinstance(matchers, list):
            raise ValueError(f"codex-hook-event-not-list:{event}")
        kept = []
        for matcher in matchers:
            entries = matcher.get("hooks") if isinstance(matcher, dict) else None
            if isinstance(entries, list):
                matcher["hooks"] = [entry for entry in entries if not _managed(entry)]
                if not matcher["hooks"]:
                    continue
            kept.append(matcher)
        if kept:
            current_hooks[event] = kept
        else:
            del current_hooks[event]

    for event, (stem, timeout, status) in HOOKS.items():
        command = _command(hooks_dir / f"{stem}{suffix}", platform)
        handler = {"type": "command", "command": command,
                   "timeout": timeout, "statusMessage": status}
        current_hooks.setdefault(event, []).append({"hooks": [handler]})

    current.setdefault("description", (
        "Avenox Beyin project hooks for Codex. Commands use absolute paths "
        "because Codex sets neither CODEX_PROJECT_DIR nor CLAUDE_PROJECT_DIR."
    ))
    return current


def write(vault: Path, platform: str) -> Path:
    payload = render(vault, platform)
    destination = vault.expanduser().resolve() / ".codex" / "hooks.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=destination.parent, prefix=".hooks.", suffix=".json"
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", type=Path, required=True)
    default = "windows" if os.name == "nt" else "posix"
    parser.add_argument("--platform", choices=("posix", "windows"), default=default)
    args = parser.parse_args()
    destination = write(args.vault, args.platform)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
