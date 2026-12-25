"""Print a client-specific SessionStart entry for explicit review and installation."""
import argparse
import json
from pathlib import Path
import re
import sys


def entry(client):
    py = Path(sys.executable)
    script = Path(__file__).resolve().parent/"research/chat.py"
    if any(re.search(r'[^\w .:/\\-]', str(p)) for p in (py,script)):
        raise ValueError("Inspect shell quoting for this path manually")
    command = f'"{py.as_posix()}" -I -B -X utf8 "{script.as_posix()}" {client}'
    hook = {"type":"command","command":command,"timeout":5}
    if sys.platform == "win32" and client == "codex":
        hook["commandWindows"] = command
    return {"hooks":[hook]}


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("client", choices=("claude","codex"))
    print(json.dumps(entry(parser.parse_args().client),indent=2,ensure_ascii=False))
