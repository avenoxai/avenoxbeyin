#!/usr/bin/env python3
"""Render Antigravity hooks without duplicating the canonical beyin engine."""

from __future__ import annotations

import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
from typing import Any


MANAGED_KEY = "avenox-beyin"


def _quote(value: str, platform: str) -> str:
    if platform == "windows":
        return '"' + value.replace('"', '\\"') + '"'
    return shlex.quote(value)


def render(
    vault: Path, platform: str, python_executable: Path | None = None
) -> dict[str, Any]:
    vault = vault.expanduser().resolve()
    if not vault.is_dir():
        raise ValueError(f"vault-not-directory:{vault}")
    adapter = vault / ".claude" / "scripts" / "antigravity_hooks.py"
    if not adapter.is_file():
        raise ValueError(f"adapter-missing:{adapter}")
    python = (python_executable or Path(sys.executable)).resolve()

    destination = vault / ".agents" / "hooks.json"
    try:
        current = json.loads(destination.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        current = {}
    except ValueError as exc:
        raise ValueError("antigravity-hooks-invalid-json; existing file preserved") from exc
    if not isinstance(current, dict):
        raise ValueError("antigravity-hooks-root-not-object")

    prefix = " ".join(_quote(str(path), platform) for path in (python, adapter))

    def hook(action, timeout):
        command = prefix + " " + _quote(action, platform)
        return [{"type": "command", "command": command, "timeout": timeout}]

    current[MANAGED_KEY] = {
        "PreInvocation": hook("pre-invocation", 15),
        "Stop": hook("stop", 5),
    }
    return current


def write(vault: Path, platform: str, python_executable: Path | None = None) -> Path:
    payload = render(vault, platform, python_executable)
    destination = vault.expanduser().resolve() / ".agents" / "hooks.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(dir=destination.parent, prefix=".hooks.", suffix=".json")
    temporary = Path(name)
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
    with suppress(AttributeError, OSError, ValueError):
        encoding = None if sys.stdout.isatty() else "utf-8"
        sys.stdout.reconfigure(encoding=encoding, errors="backslashreplace")
    print(write(args.vault, args.platform))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
