"""Quiet runner: `beyin.py sessiz <name> -- <command...>`.

The whole output (stdout and stderr) goes to <state>/sessiz/<project>/<name>.log, overwritten on every
run. <state> is this machine's local, non-synced state directory (never the vault, which Git or a sync
tool may copy to other machines) and <project> is a hash of the current project root, so two projects
never share a log. The log is written to a fresh private temp file that replaces the old one, so a
planted symlink, junction or hardlink at the log name is replaced, never followed or truncated, and a
link as a log folder is refused. Screen gets one status line; a failure adds at most 20 error lines
from the last MAX_SCAN bytes of the log, each passed through the secret filter. The exit code is the
command's; a command ended by a signal reports 128 + signal, like a shell. A stop request to the runner
(Ctrl+C, SIGTERM, SIGHUP, Ctrl+Break) stops the command too, keeps its partial log and reports 128 + signal.
No timeout: the caller's applies. No network. Stdlib only.
"""
import hashlib
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
WINDOWS_DEVICE_NAMES = {'CON', 'PRN', 'AUX', 'NUL'} | {
    f'{prefix}{digit}' for prefix in ('COM', 'LPT') for digit in range(1, 10)
}
ERROR_LINE = re.compile(r'error|fail|fatal|traceback|exception', re.IGNORECASE)
MAX_LINES = 20
MAX_WIDTH = 240
MAX_SCAN = 4 * 1024 * 1024  # preview reads at most this many trailing bytes of a log
MAX_LINE = 4096  # characters of one line that are filtered and shown
CUT_GUARD = 256  # characters before the MAX_LINE cut that are never shown: a secret cut in half is not masked
WITHHELD = '[preview withheld: secret filter unavailable]'
USAGE = 'Kullanim: beyin.py sessiz <ad> -- <komut...>'
GRACE = 5  # seconds a stopped command gets to exit before it is killed
STOP_SIGNALS = tuple(getattr(signal, name) for name in ('SIGTERM', 'SIGHUP', 'SIGBREAK') if hasattr(signal, name))


def project_root():
    """Nearest folder with a .git entry above the working directory, else the working directory."""
    here = Path.cwd().resolve()
    return next((p for p in (here, *here.parents) if (p / '.git').exists()), here)


def log_folder(state):
    """<state>/sessiz/<project hash>: machine-local, one folder per project root."""
    key = hashlib.sha256(str(project_root()).encode('utf-8', 'surrogatepass')).hexdigest()[:16]
    return Path(state) / 'sessiz' / key


def _is_link(path):
    """True for a symlink or, on Windows, any reparse point (junction included)."""
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _private_folder(path):
    """Create the log folder, refusing a link or a non-folder at any level below the state root."""
    Path(path).parent.parent.mkdir(parents=True, exist_ok=True)
    for level in (Path(path).parent, Path(path)):
        try:
            level.mkdir(mode=0o700)
        except FileExistsError:
            pass
        if _is_link(level) or not level.is_dir():
            raise OSError(f'{level} is a link or not a folder')


class _Stopped(Exception):
    """A stop signal reached the runner."""


def _stop(number, frame):
    raise _Stopped(number)


def _run(command, out):
    """The command's exit status; 128 + N when signal N ended it or stopped the runner. OSError: not started."""
    handled = [number for number in STOP_SIGNALS if signal.getsignal(number) is not signal.SIG_IGN]  # nohup keeps its say
    previous = {}
    process = None
    try:
        try:
            for number in handled:
                previous[number] = signal.signal(number, _stop)
        except ValueError:  # not the main thread: signals keep their current handling
            pass
        process = subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        code = process.wait()
    except (_Stopped, KeyboardInterrupt) as stop:
        interrupt = None
        try:  # one stop is enough: finish the log within GRACE seconds (finally restores the others)
            for number in previous:
                signal.signal(number, signal.SIG_IGN)
            interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN)
        except ValueError:
            pass
        code = -(stop.args[0] if isinstance(stop, _Stopped) else signal.SIGINT)
        try:  # the direct child; a process group signal (Ctrl+C, most timeouts) reaches its own children
            if process is not None:
                process.terminate()
                process.wait(timeout=GRACE)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        except OSError:  # already gone
            pass
        if interrupt is not None:
            signal.signal(signal.SIGINT, interrupt)
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return 128 - code if code < 0 else code


def _preview(out, state, format_line):
    """Up to MAX_LINES error lines from the tail of the open log, secret-filtered; bounded by MAX_SCAN."""
    out.flush()
    size = out.seek(0, os.SEEK_END)
    start = max(0, size - MAX_SCAN)
    out.seek(start)
    if start:
        out.readline(MAX_SCAN)  # the first line is probably cut: drop it
    redact = None
    lines = []
    for raw in iter(lambda: out.readline(MAX_LINE * 4), b''):
        piece, cut = raw, False
        while piece and not piece.endswith(b'\n'):  # a longer line: only its head is used, the rest is skipped
            piece = out.readline(MAX_LINE * 4)
            cut = cut or bool(piece)
        line = raw.decode('utf-8', errors='replace').strip()
        if not ERROR_LINE.search(line):
            continue
        try:
            if redact is None:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                from beyin_v3_secrets import redact
            shown = redact(line[:MAX_LINE], state)[0]
        except (ImportError, OSError, ValueError):
            return [WITHHELD]
        if cut or len(line) > MAX_LINE:  # the filter cannot recognize a secret halved by the cut: hide its end
            shown = shown[:-CUT_GUARD].strip() or '[REDACTED]'
        lines.append(format_line(shown.strip()[:MAX_WIDTH]))
        if len(lines) == MAX_LINES:
            break
    return lines


def main(argv, vault, *, state, format_line=str):
    if (len(argv) < 3 or argv[1] != '--' or not NAME.fullmatch(argv[0])
            or argv[0].partition('.')[0].upper() in WINDOWS_DEVICE_NAMES):
        print(USAGE + ' (ad: harf, rakam, . _ -)', file=sys.stderr)
        return 2
    name, command = argv[0], argv[2:]
    folder = log_folder(state)
    try:
        _private_folder(folder)
        fd, temporary = tempfile.mkstemp(prefix='.' + name + '-', suffix='.tmp', dir=folder)  # O_EXCL, 0600
    except OSError as exc:
        print('beyin sessiz: log klasoru guvenli degil: ' + str(exc), file=sys.stderr)
        return 126
    log = folder / (name + '.log')
    start = time.monotonic()
    try:
        with os.fdopen(fd, 'w+b') as out:
            try:
                code = _run(command, out)
            except OSError as exc:
                out.write(('beyin sessiz: komut baslatilamadi: ' + str(exc) + '\n').encode('utf-8'))
                code = 127
            seconds = int(time.monotonic() - start)
            shown = [] if code == 0 else _preview(out, state, format_line)
        try:  # Windows cannot rename an open file, so this runs after the with block
            os.replace(temporary, log)  # swaps the name: a link or other file there is replaced, never written through
        except OSError as exc:
            print('beyin sessiz: log yazilamadi: ' + str(exc), file=sys.stderr)
            return code or 126
        if code == 0:
            print(f'OK  {name}  {seconds}s  ({format_line(log)})')
            return 0
        print(f'FAIL {name} rc={code}  {seconds}s  ({format_line(log)})')
        for line in shown:
            print(line)
        return code
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass
