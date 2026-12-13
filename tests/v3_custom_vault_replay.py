"""Replay a stage in one disposable interpreter, importing only its installed runtime."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import sys


def replay(calls):
    results = []
    sys.path.insert(0, str(Path.cwd() / ".claude/scripts"))
    for argv, payload in calls:
        sys.argv = argv
        sys.stdin = io.StringIO(json.dumps(payload))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            if argv[0] == 'dispatch.py':
                runpy.run_path(argv[0], run_name='__main__')
            else:
                import beyin_v3_hook
                beyin_v3_hook.run_installed()
        results.append(json.loads(output.getvalue()))
    return results


if __name__ == '__main__':
    print(json.dumps(replay(json.load(sys.stdin))))
