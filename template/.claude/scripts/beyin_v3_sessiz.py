"""Quiet runner: `beyin.py sessiz <name> -- <command...>`.

The whole output (stdout and stderr) goes to <vault>/.logs/<name>.log, overwritten on every run.
Screen gets one status line; a failure adds at most 20 error lines from the log. The exit code is
the command's. No state, no network, nothing persistent besides the log. Dot folders are never
indexed, so `.logs/` stays out of the index. Stdlib only.
"""
import re
import subprocess
import sys
import time
from pathlib import Path

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
WINDOWS_DEVICE_NAMES = {'CON', 'PRN', 'AUX', 'NUL'} | {
    f'{prefix}{digit}' for prefix in ('COM', 'LPT') for digit in range(1, 10)
}
ERROR_LINE = re.compile(r'error|fail|fatal|traceback|exception', re.IGNORECASE)
MAX_LINES = 20
MAX_WIDTH = 240
USAGE = 'Kullanim: beyin.py sessiz <ad> -- <komut...>'


def main(argv, vault, *, format_line=str):
    if (len(argv) < 3 or argv[1] != '--' or not NAME.fullmatch(argv[0])
            or argv[0].partition('.')[0].upper() in WINDOWS_DEVICE_NAMES):
        print(USAGE + ' (ad: harf, rakam, . _ -)', file=sys.stderr)
        return 2
    name, command = argv[0], argv[2:]
    logs = Path(vault) / '.logs'
    logs.mkdir(exist_ok=True)
    log = logs / (name + '.log')
    start = time.monotonic()
    with open(log, 'wb') as out:
        try:
            code = subprocess.run(command, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
        except OSError as exc:
            out.write(('beyin sessiz: komut baslatilamadi: ' + str(exc) + '\n').encode('utf-8'))
            code = 127
    seconds = int(time.monotonic() - start)
    shown = log.relative_to(Path(vault)).as_posix()
    if code == 0:
        print(f'OK  {name}  {seconds}s  ({shown})')
        return 0
    print(f'FAIL {name} rc={code}  {seconds}s  ({shown})')
    hits = 0
    for line in log.read_text(encoding='utf-8', errors='replace').splitlines():
        if ERROR_LINE.search(line):
            print(format_line(line.strip()[:MAX_WIDTH]))
            hits += 1
            if hits == MAX_LINES:
                break
    return code
