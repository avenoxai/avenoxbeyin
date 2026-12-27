#!/usr/bin/env python3
"""Translate Antigravity hook events to the canonical Avenox Beyin engine."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Sequence

sys.dont_write_bytecode = True
import _portalock
import flush


SCRIPT_DIR = Path(__file__).resolve().parent
VAULT_ROOT = SCRIPT_DIR.parent.parent
STATE_DIR = SCRIPT_DIR / ".state"


def _read_payload(stream: Any = sys.stdin) -> dict[str, Any]:
    with suppress(Exception):
        stream.reconfigure(encoding="utf-8-sig", errors="replace")
    raw = stream.read()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    payload = json.loads(raw.lstrip("\ufeff").strip() or "{}")
    if not isinstance(payload, dict):
        raise ValueError("hook-input-not-object")
    return payload


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _session_start_command() -> list[str]:
    hooks = VAULT_ROOT / ".claude" / "hooks"
    if os.name == "nt":
        return ["pwsh.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(hooks / "session-start.ps1")]
    return [str(hooks / "session-start.sh")]


def _conversation_state_path(conversation_id: str, prefix: str = "") -> Path:
    key = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()
    return STATE_DIR / f"antigravity-{prefix}{key}.json"


@contextmanager
def _locked(path: Path):
    with path.with_suffix(".lock").open("a+b") as handle, _portalock.exclusive(handle):
        yield


def _read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def pre_invocation(
    payload: dict[str, Any],
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    if os.environ.get("BEYIN_INVOKED_BY") or payload.get("invocationNum") != 0:
        return {}
    conversation_id = payload.get("conversationId")
    if not isinstance(conversation_id, str) or not conversation_id:
        return {}

    state_path = _conversation_state_path(conversation_id, "start-")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - 7 * 86400
    for candidate in STATE_DIR.glob("antigravity-*.json"):
        with suppress(OSError):
            if not candidate.is_symlink() and candidate.stat().st_mtime < cutoff:
                candidate.unlink()
    with _locked(state_path):
        if state_path.is_file():
            return {}
        translated = {
            "session_id": conversation_id,
            "cwd": str(VAULT_ROOT),
            "hook_event_name": "SessionStart",
            "source": "startup",
        }
        environment = dict(os.environ, CLAUDE_PROJECT_DIR=str(VAULT_ROOT), BEYIN_MODEL_RUNNER="antigravity")
        try:
            result = runner(
                _session_start_command(),
                input=json.dumps(translated, ensure_ascii=False),
                text=True, encoding="utf-8", errors="replace",
                capture_output=True, cwd=VAULT_ROOT, env=environment,
                timeout=12, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if result.returncode != 0:
            return {}
        try:
            emitted = json.loads(result.stdout)
            context = emitted["hookSpecificOutput"]["additionalContext"]
        except (KeyError, TypeError, ValueError):
            return {}
        if not isinstance(context, str) or not context:
            return {}
        _atomic_write_json(state_path, {"ts": int(time.time())})
        return {"injectSteps": [{"ephemeralMessage": context}]}


def _latest_exchange(turns: list[tuple[str, str]]) -> list[tuple[str, str]]:
    for index in range(len(turns) - 1, -1, -1):
        if turns[index][0] == "user":
            return turns[index:]
    return []


def _temporary(prefix, suffix=".json"):
    fd, name = tempfile.mkstemp(dir=STATE_DIR, prefix=prefix, suffix=suffix)
    os.close(fd)
    return Path(name)


def _flush(session_id, turns, state_path, digest):
    turn_path = _temporary("antigravity-turn-", ".jsonl")
    hook_path = _temporary("hookin-antigravity-")
    try:
        with turn_path.open("w", encoding="utf-8") as handle:
            for role, content in turns:
                line = json.dumps({"role": role, "content": content}, ensure_ascii=False)
                handle.write(line + "\n")
        _atomic_write_json(hook_path, {
            "session_id": session_id,
            "transcript_path": str(turn_path),
            "hook_event_name": "SessionEnd",
            "source": "antigravity-stop",
        })
        environment = dict(os.environ, BEYIN_MODEL_RUNNER="antigravity")
        environment.pop("BEYIN_INVOKED_BY", None)
        command = [sys.executable, str(SCRIPT_DIR / "flush.py"),
                   "--hook-input", str(hook_path), "--reason", "sessionend"]
        subprocess.run(command, cwd=VAULT_ROOT, env=environment,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=270, check=False)
        if _read_object(flush._session_state_path(STATE_DIR, session_id)).get("status") == "ok":
            _atomic_write_json(state_path, {"last_turn_digest": digest, "ts": int(time.time())})
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        turn_path.unlink(missing_ok=True)
        hook_path.unlink(missing_ok=True)


def _run_worker(payload: dict[str, Any]) -> None:
    conversation_id = payload.get("conversationId")
    transcript_value = payload.get("transcriptPath")
    if not isinstance(conversation_id, str) or not conversation_id:
        return
    if not isinstance(transcript_value, str) or not transcript_value:
        return
    transcript = Path(transcript_value).expanduser()
    try:
        if transcript.is_symlink() or not transcript.is_file():
            return
        turns = _latest_exchange(flush.read_transcript(transcript))
    except (OSError, ValueError):
        return
    if not turns:
        return

    encoded = json.dumps(turns, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    session_id = f"antigravity:{conversation_id}:{digest}"
    state_path = _conversation_state_path(conversation_id)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with _locked(state_path):
        if _read_object(state_path).get("last_turn_digest") == digest:
            return
        _flush(session_id, turns, state_path, digest)


def _spawn_worker(payload: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = _temporary("antigravity-stop-")
    _atomic_write_json(path, payload)
    command = [sys.executable, str(Path(__file__).resolve()), "worker", "--hook-input", str(path)]
    try:
        subprocess.Popen(command, cwd=VAULT_ROOT, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, **_portalock.detached_kwargs())
    except OSError:
        path.unlink(missing_ok=True)


def stop(payload: dict[str, Any]) -> dict[str, str]:
    if not os.environ.get("BEYIN_INVOKED_BY") and payload.get("fullyIdle") is True:
        _spawn_worker(payload)
    return {"decision": "stop"}


def _worker_from_path(path: Path) -> int:
    try:
        with suppress(OSError, ValueError):
            _run_worker(_read_object(path))
    finally:
        path.unlink(missing_ok=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pre-invocation", "stop", "worker"))
    parser.add_argument("--hook-input", type=Path)
    args = parser.parse_args(argv)
    if args.action == "worker":
        return _worker_from_path(args.hook_input) if args.hook_input is not None else 0
    try:
        payload = _read_payload()
        output = pre_invocation(payload) if args.action == "pre-invocation" else stop(payload)
    except (OSError, ValueError, RecursionError):
        output = {} if args.action == "pre-invocation" else {"decision": "stop"}
    with suppress(AttributeError, OSError, ValueError):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
