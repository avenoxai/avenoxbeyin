"""Vault Markdown edits made through the Claude Code or Antigravity shell tool, seen at Stop (#212).

PostToolUse hooks match only file-editing tools, so `sed -i`, a heredoc or an inline Python
write left the receipt reminder silent. Matching Bash itself would start a hook process for
every shell command, and the command text alone cannot prove a write. Stop instead reads the
bounded tail of the session's own transcript and stops at the turn's prompt, so a command is
attributed to the session that ran it. A command counts only when a vault Markdown file it
names (a plain or quoted path, or a glob in the last path component) was last modified while
that command ran: between its call and its result record. Nothing is counted from the command
text alone, and a later write by someone else to a file the command only read falls outside
that window. A variable path, a script that computes its paths, a background write, a rename
or a deletion stays unseen, as before.

Bounded: at most TAIL_BYTES of the transcript, MAX_COMMANDS commands, MAX_STATS file stats,
MAX_LISTED directory entries per glob, PROBE_SECONDS of scanning; no vault walk, and each command
is read in time linear in its length. Nothing from the transcript is kept or logged; the caller
stores only a timestamp. Any unexpected input answers None (fail open).
"""
import json
import os
from pathlib import Path
import re
import stat
import time
import unicodedata
from datetime import datetime
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

TAIL_BYTES = 2 * 1024 * 1024
MAX_COMMANDS = 200
MAX_COMMAND_CHARS = 64 * 1024
MAX_TOKENS = 64
MAX_STATS = 256
MAX_LISTED = 512
# Wall time for the per-command scan of one Stop; past it the probe answers with what it has.
PROBE_SECONDS = 2.0
# A command's writes fall between its call record and its result record; file systems with
# whole or two-second timestamps (HFS+, FAT) and coarse kernel clocks can date them slightly off.
SLACK = 2.0
SHELL_TOOLS = ('Bash', 'PowerShell')
_USER = _pattern(rb'"type"\s*:\s*"user"')
_SHELL = _pattern(rb'"name"\s*:\s*"(?:Bash|PowerShell)"')
_RESULT_ID = _pattern(rb'"tool_use_id"\s*:\s*"([^"\\]{1,200})"')
# A quoted word. Only the scan in _quoted() runs these, so a long unclosed run is read once.
_QUOTE = _pattern(r'["\']')
_DOUBLE_BODY = _pattern(r'(?:[^"\\\n]|\\.)*+')
_SINGLE = _pattern(r"'([^'\n]*)'")
_POSIX_TOKEN = _pattern(r'(?:\\.|[^\s\'"`;|&<>(),=\\])+')
_POWERSHELL_TOKEN = _pattern(r'[^\s\'"`;|&<>(),=]+')
_ESCAPE = _pattern(r'\\(.)')
_GLOB = _pattern(r'[*?\[]')
# The quoted word after `-c` / `-lc` / `-Command` is itself a script, and names its files inside it.
_INLINE_FLAG = _pattern(r'(?:^|\s)-(?:l?c|(command))[ \t]+\Z', re.I)
_POWERSHELL_CALL = _pattern(r'\b(?:powershell|pwsh)\b', re.I)
_POSIX_QUOTED_ESCAPE = _pattern(r'\\(["\\$`])')
_FLAT_DAILY = _pattern(r'daily/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md')
# A directory change inside the same command: its relative names are tried from there as well.
# Blanks after the separator stop at a newline, which starts its own candidate: a run of blank
# lines is read once rather than once per line.
_CHANGE = r'(?:^|[;&|(\n])[^\S\n]*(?:cd|pushd|Set-Location|sl)\s+("[^"\n]+"|\'[^\'\n]+\'|'
_CHANGE_DIR = _pattern(_CHANGE + r'[^\s;&|()<>]+)', re.I)
# A backslash separates folders in PowerShell and escapes the next character in a POSIX word
# (`cd Kasa\ Adim`, group 2). Only the first branch takes a backslash, so a line continuation ends the word.
_POSIX_CHANGE_DIR = _pattern(_CHANGE + r'((?:\\.|[^\s;&|()<>\\])+))', re.I)
MAX_DIRS = 4
# `Set-Location -Path x` / `-LiteralPath x`: the folder follows the parameter name.
_LOCATION_OPTION = re.compile(r'\b(cd|pushd|Set-Location|sl)[ \t]+-(?:LiteralPath|Path)(?:[ \t]+|:)', re.I)
# Git Bash and Cygwin name C:\x as /c/x or /cygdrive/c/x; Python's Windows paths do not.
_MSYS_DRIVE = _pattern(r'^/(?:cygdrive/)?([A-Za-z])(?:/|$)')
# Antigravity cuts a long run_command argument to its quoted prefix followed by this marker.
_TRUNCATED = _pattern(r'<truncated [0-9]+ bytes>\Z')
_LAST_WORD = _pattern(r'\S*\Z')
# An apostrophe inside a single-quoted word (`Ali'nin`): PowerShell doubles it, a POSIX shell closes
# the word, escapes it and reopens. Only between letters or digits, where no word begins or ends.
_POWERSHELL_APOSTROPHE = _pattern(r"(?<=\w)''(?=\w)")
_POSIX_APOSTROPHE = _pattern(r"(?<=\w)'\\''(?=\w)")
_HELD = '\x01'


def msys_drive(text):
    """A Git Bash or Cygwin drive path as a Windows drive path; anything else unchanged."""
    return _MSYS_DRIVE.sub(lambda match: match.group(1).upper() + ':/', text, count=1)


def other_share(path, root):
    """True for a network or device path (\\\\server\\share, \\\\?\\, \\\\.\\) off the vault's own share.

    A command, run or refused, names it in the transcript; looking it up can open a connection to
    that host. A vault file lives only on the vault's own share, so nothing else is ever touched,
    while a vault on a share keeps its own folders (a session working in one of them) as before.
    """
    drive = path.drive
    if not drive.startswith(('\\', '//')):
        return False
    return drive.replace('/', '\\').casefold() != root.drive.replace('/', '\\').casefold()


def _stamp(value):
    """Epoch seconds of an ISO-8601 transcript stamp with an explicit zone, else None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value[:-1] + '+00:00' if value.endswith('Z') else value)
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo is not None else None


def _tail(raw):
    """The complete lines in the last TAIL_BYTES of a regular, non-link .jsonl file."""
    if not isinstance(raw, str) or not raw.strip() or '\0' in raw or raw.startswith(('\\\\', '//')):
        return None
    path = Path(raw)
    if not path.is_absolute() or path.suffix.lower() != '.jsonl' or path.drive.startswith(('\\', '//')):
        return None
    try:
        info = path.lstat()
        reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        if not stat.S_ISREG(info.st_mode) or (getattr(info, 'st_file_attributes', 0) & reparse):
            return None
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        fd = os.open(path, flags)
        try:
            handle = os.fdopen(fd, 'rb')
        except BaseException:
            os.close(fd)
            raise
        with handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
                return None
            start = max(0, opened.st_size - TAIL_BYTES)
            handle.seek(start)
            data = handle.read(TAIL_BYTES)
    except (OSError, ValueError):
        return None
    lines = data.split(b'\n')
    return lines[1:] if start else lines  # the first line of a cut tail is partial


def _is_prompt(record):
    """A turn's opening prompt, by the record shapes scripts/evaluate_v3_usage.py reads."""
    if record.get('isSidechain') is True:
        return False  # a subagent's task prompt, inside the parent turn
    if record.get('isMeta') and 'origin' not in record:
        return False
    message = record.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    if isinstance(content, str):
        return True
    return isinstance(content, list) and not any(
        isinstance(block, dict) and block.get('type') == 'tool_result' for block in content)


def turn_commands(lines):
    """[(issued, finished, command, cwd, powershell)] of the current turn, oldest first.

    Read backward from the end to the turn's prompt; without a prompt in the tail every
    record in it belongs to the current turn. Only lines that can be a prompt or a shell
    call are decoded, then the tool_result lines that answer one of those calls. A call
    without its result in the tail (still running, cut off) is left out.
    """
    calls, start = [], 0
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        user = _USER.search(line) is not None and b'"tool_result"' not in line
        shell = b'"tool_use"' in line and _SHELL.search(line) is not None
        if not user and not shell:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        if record.get('type') == 'user':
            # The summary of a compaction in mid-turn is a user row too; the turn began above it.
            if _is_prompt(record) and record.get('isCompactSummary') is not True:
                start = index + 1
                break
            continue
        if record.get('type') != 'assistant':
            continue
        moment = _stamp(record.get('timestamp'))
        message = record.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        if moment is None or not isinstance(content, list):
            continue
        cwd = record.get('cwd') if isinstance(record.get('cwd'), str) else None
        for block in reversed(content):
            if not isinstance(block, dict) or block.get('type') != 'tool_use' or block.get('name') not in SHELL_TOOLS:
                continue
            data = block.get('input')
            command = data.get('command') if isinstance(data, dict) else None
            if isinstance(command, str) and command.strip() and isinstance(block.get('id'), str) and block['id']:
                calls.append((block['id'], moment, command[:MAX_COMMAND_CHARS], cwd, block.get('name') == 'PowerShell'))
        if len(calls) >= MAX_COMMANDS:
            break
    if not calls:
        return []
    pending, finished = {call[0] for call in calls}, {}
    for line in lines[start:]:
        if b'"tool_result"' not in line:
            continue
        ids = {match.group(1).decode('utf-8', 'replace') for match in _RESULT_ID.finditer(line)} & pending
        if not ids:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get('type') != 'user':
            continue
        message = record.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        moment = _stamp(record.get('timestamp'))
        if moment is None or not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id') in ids:
                finished.setdefault(block['tool_use_id'], moment)
    found = [(moment, finished[tool], command, cwd, powershell)
             for tool, moment, command, cwd, powershell in calls if tool in finished]
    found.reverse()
    return found


def antigravity_arg(value, *, prefix=False):
    """A run_command string argument as the command received it, or None.

    Antigravity writes every string argument JSON-quoted (`"\\"echo x >> a.md\\""`) and cuts a
    long one to its quoted prefix followed by `<truncated N bytes>`. With `prefix`, such a cut
    value keeps the whole words of that prefix (its last word may be cut). A value that does not
    start with a quote is taken as written; any other quoted value is unreadable.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith('"'):
        return text or None
    decoded = None
    if len(text) >= 2 and text.endswith('"'):
        try:
            decoded = json.loads(text)
        except ValueError:
            return None
    elif prefix and _TRUNCATED.search(text):
        head = text[:_TRUNCATED.search(text).start()]
        for drop in range(7):  # the cut may split a backslash escape (at most six characters)
            try:
                decoded = json.loads(head[:len(head) - drop] + '"')
            except ValueError:
                continue
            if isinstance(decoded, str):
                decoded = _LAST_WORD.sub('', decoded)
            break
    if not isinstance(decoded, str) or not decoded.strip():
        return None
    return decoded


def antigravity_turn_commands(lines, *, powershell=None):
    """[(issued, finished, command, cwd, powershell)] of the current Antigravity turn, oldest first.

    Read backward from the end to the current turn's USER_INPUT or CHECKPOINT compaction boundary.
    Reads only step-level metadata (type, created_at, tool_calls[].name and the CommandLine and
    Cwd arguments of run_command), never untrusted GENERIC content. `cwd` is the command's own
    working directory, the counterpart of a Claude record's cwd, or None. A run_command without a
    valid subsequent timestamp (finished >= issued) in the tail is omitted.
    """
    is_powershell = (os.name == 'nt') if powershell is None else bool(powershell)
    calls = []
    next_planner = None
    latest_after = None
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        if not line or not line.strip():
            continue
        if next_planner is not None:
            if isinstance(line, bytes):
                if b'PLANNER_RESPONSE' not in line and b'USER_INPUT' not in line and b'CHECKPOINT' not in line:
                    continue
            elif isinstance(line, str):
                if 'PLANNER_RESPONSE' not in line and 'USER_INPUT' not in line and 'CHECKPOINT' not in line:
                    continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        step_type = row.get('type')
        if step_type in ('USER_INPUT', 'CHECKPOINT'):
            break
        moment = _stamp(row.get('created_at'))
        if step_type == 'PLANNER_RESPONSE':
            finished = next_planner if next_planner is not None else latest_after
            tool_calls = row.get('tool_calls')
            if moment is not None and finished is not None and finished >= moment and isinstance(tool_calls, list):
                for call in reversed(tool_calls):
                    if not isinstance(call, dict) or call.get('name') != 'run_command':
                        continue
                    args = call.get('args')
                    if not isinstance(args, dict):
                        continue
                    command = antigravity_arg(args.get('CommandLine'), prefix=True)
                    if command is not None:
                        cwd = antigravity_arg(args.get('Cwd'))
                        calls.append((moment, finished, command[:MAX_COMMAND_CHARS], cwd, is_powershell))
                        if len(calls) >= MAX_COMMANDS:
                            break
            if moment is not None:
                next_planner = moment
            if len(calls) >= MAX_COMMANDS:
                break
        if moment is not None and (latest_after is None or moment > latest_after):
            latest_after = moment
    calls.reverse()
    return calls


def _quoted(command):
    """(start, end, inner text, double) of each quoted word, left to right, in linear time.

    A double-quoted word runs to the next unescaped double quote on its line; a single-quoted
    word to the next single quote on its line. An unclosed double quote is read once: every
    double quote inside the stretch it covered was escaped there, so it cannot close a word
    either, and the scan goes on after that stretch.
    """
    position, dead = 0, 0
    while True:
        found = _QUOTE.search(command, position)
        if found is None:
            return
        start = found.start()
        if command[start] == "'":
            single = _SINGLE.match(command, start)
            if single is None:
                position = start + 1
                continue
            yield start, single.end(), single.group(1), False
            position = single.end()
            continue
        if start < dead:
            position = start + 1
            continue
        stop = _DOUBLE_BODY.match(command, start + 1).end()
        if command.startswith('"', stop):
            yield start, stop + 1, command[start + 1:stop], True
            position = stop + 1
        else:
            dead, position = stop, start + 1


def markdown_tokens(command, powershell=False, *, scripts=None):
    """Path-like `.md` words of a command: quoted strings first, then the unquoted words.

    Variables, command substitutions and URLs are skipped; their path is not in the text. The
    scripts given after `-c` / `-Command` are added to `scripts` as (text, powershell): their
    names are read apart, so that they never take the place of the command's own names.
    """
    found = []

    command = (_POWERSHELL_APOSTROPHE if powershell else _POSIX_APOSTROPHE).sub(_HELD, command)

    def add(text):
        text = text.strip().replace(_HELD, "'")
        if (text and len(text) <= 4096 and text.casefold().endswith('.md') and '://' not in text
                and not any(mark in text for mark in ('$', '`', '\0', '\n', '{', '}'))):
            if text not in found and len(found) < MAX_TOKENS:
                found.append(text)

    pieces, last = [], 0
    for start, end, text, double in _quoted(command):
        if powershell and double:
            text = text.replace(_HELD, "''")  # two apostrophes in a double-quoted word stay two
        add(text if powershell or not double else _ESCAPE.sub(r'\1', text))
        flag = _INLINE_FLAG.search(command[max(0, start - 16):start]) if scripts is not None else None
        if flag:
            # One level only; inside a POSIX double-quoted script only the shell's own escapes go.
            script = text if powershell or not double else _POSIX_QUOTED_ESCAPE.sub(r'\1', text)
            scripts.append((script, powershell or bool(
                flag.group(1) or _POWERSHELL_CALL.search(command[max(0, start - 200):start]))))
        pieces.append(command[last:start])
        last = end
    rest = ' '.join(pieces + [command[last:]])
    for match in (_POWERSHELL_TOKEN if powershell else _POSIX_TOKEN).finditer(rest):
        add(match.group(0) if powershell else _ESCAPE.sub(r'\1', match.group(0)))
    return found


class _Probe:
    """Stat budget and vault containment for one Stop."""

    def __init__(self, vault, state):
        self.root = Path(vault).resolve()
        self.key = self._key(self.root)
        self.state = state
        self.stats = 0
        self.views = None
        self.listings = {}

    @staticmethod
    def _key(path):
        return unicodedata.normalize('NFC', str(path)).replace('\\', '/').casefold().rstrip('/')

    def _same_root(self, resolved):
        """The vault folder itself, told by directory identity rather than spelling (#1295):
        on a case-sensitive disk `/x/vault` beside `/x/Vault` is another folder."""
        anchor = Path(*resolved.parts[:len(self.root.parts)])
        return anchor == self.root or os.path.samefile(anchor, self.root)

    def relative(self, path):
        """The vault-relative Markdown source this path names, or None (outside, link, dot folder)."""
        try:
            if other_share(path, self.root):
                return None
            if path.is_symlink():
                return None
            resolved = path.resolve()
            key = self._key(resolved)
            if not key.startswith(self.key + '/') or not self._same_root(resolved):
                return None
        except (OSError, RuntimeError, ValueError):
            return None
        parts = resolved.parts[len(self.root.parts):]
        if not parts or any(part.startswith('.') for part in parts) or not parts[-1].casefold().endswith('.md'):
            return None
        return '/'.join(unicodedata.normalize('NFC', part) for part in parts)

    def generated(self, relative):
        """Receipt views the sync rewrites for any session's receipt are not this session's edit.

        Compared case-insensitively too: on a case-insensitive volume resolve() keeps the typed
        case, so `Daily/V3/...` is the same view file. On a case-sensitive one this only skips.
        """
        from beyin_v3_projections import is_receipt_view_source
        folded = relative.casefold()
        if is_receipt_view_source(relative) or is_receipt_view_source(folded):
            return True
        if not _FLAT_DAILY.fullmatch(folded):
            return False
        if self.views is None:
            self.views = self._view_rows()
        return self.views is True or relative in self.views or folded in self.views

    def _view_rows(self):
        import sqlite3
        from beyin_v3_projections import receipt_view_rows
        if self.state is None:
            return True
        database = Path(self.state) / 'memory.sqlite3'
        try:
            if database.is_symlink() or not database.is_file():
                return set()
            db = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
            try:
                return {path for path, _ in receipt_view_rows(db)}
            finally:
                db.close()
        except (sqlite3.Error, OSError, ValueError):
            return True  # unknown ownership: a dated daily note is treated as a view

    def changed(self, path, since, until):
        """(relative, mtime) of a vault Markdown file last modified within [since, until], else None."""
        if self.stats >= MAX_STATS:
            return None
        self.stats += 1
        relative = self.relative(path)
        if relative is None:
            return None
        try:
            info = os.stat(path)
        except (OSError, ValueError):
            return None
        if not stat.S_ISREG(info.st_mode) or not since <= info.st_mtime <= until or self.generated(relative):
            return None
        return relative, info.st_mtime

    def expand(self, path):
        """A path, or the names its last component matches as a glob in one listed directory.

        A note can be named `[Taslak] plan.md`: a path that exists as written is that note."""
        if not _GLOB.search(path.name):
            return [path]
        if self.stats >= MAX_STATS or self.relative_dir(path.parent) is None:
            return []
        self.stats += 1
        matches = [path] if os.path.lexists(path) else []
        if _GLOB.search(str(path.parent)):
            return matches
        import fnmatch
        try:
            with os.scandir(path.parent) as entries:
                for count, entry in enumerate(entries):
                    if count >= MAX_LISTED or len(matches) >= MAX_STATS:
                        break
                    if fnmatch.fnmatchcase(entry.name, path.name):
                        matches.append(path.parent / entry.name)
        except (OSError, ValueError):
            return matches
        return sorted(matches)

    def relative_dir(self, path):
        try:
            if other_share(path, self.root):
                return None
            if path.is_symlink():
                return None
            resolved = path.resolve()
            key = self._key(resolved)
            if (key == self.key or key.startswith(self.key + '/')) and self._same_root(resolved):
                return key
        except (OSError, RuntimeError, ValueError):
            pass
        return None

    def listed(self, path):
        """The vault-relative spelling the directory listing gives a changed file, or None.

        The editor rows and the write log key a note by this spelling, so the Stop counter sees
        one file once whichever NFC/NFD or case spelling the command used (#1295). Called only
        for changed files; each folder is listed at most once per Stop.
        """
        try:
            parts = path.resolve().parts[len(self.root.parts):]
        except (OSError, RuntimeError, ValueError):
            return None
        folder, names = self.root, []
        for part in parts:
            if folder not in self.listings:
                try:
                    with os.scandir(folder) as entries:
                        self.listings[folder] = {entry.name for entry in entries}
                except (OSError, ValueError):
                    return None
            listing = self.listings[folder]
            if part not in listing:
                matches = [name for name in listing if self._key(name) == self._key(part)]
                if len(matches) != 1:
                    return None
                part = matches[0]
            names.append(part)
            folder = folder / part
        return '/'.join(names) or None


def _paths(token, bases, powershell=False):
    if os.name == 'nt' and not powershell:
        token = msys_drive(token)
    variants = [token]
    for form in ('NFC', 'NFD'):
        other = unicodedata.normalize(form, token)
        if other not in variants:
            variants.append(other)
    for text in variants:
        path = Path(os.path.expanduser(text) if text.startswith('~') else text)
        if path.is_absolute():
            yield path
        else:
            for base in bases:
                yield base / path


def shell_edit(payload, vault, state=None, *, harness='claude', observed_paths=None):
    """{'at': stamp, 'knowledge': bool} for the first shell command of this turn that changed a
    vault Markdown file it names, or None. `at` is the command's own call stamp."""
    try:
        if harness == 'claude':
            lines = _tail(payload.get('transcript_path'))
            commands = turn_commands(lines) if lines else []
        elif harness == 'antigravity':
            lines = _tail(payload.get('transcriptPath'))
            commands = antigravity_turn_commands(lines) if lines else []
        else:
            return None
        if not commands:
            return None
        probe, script_probe = _Probe(vault, state), _Probe(vault, state)  # a stat budget for each
        cwd = payload.get('cwd')
        workspaces = payload.get('workspacePaths') if harness == 'antigravity' else None
        workspace_bases = list(workspaces[:16]) if isinstance(workspaces, (list, tuple)) else []
        first, knowledge = None, False
        deadline = time.monotonic() + PROBE_SECONDS
        for moment, done, command, record_cwd, powershell in commands:
            if time.monotonic() > deadline:
                break
            if powershell:
                command = _LOCATION_OPTION.sub(r'\1 ', command)
            bases = []
            for base in (record_cwd, cwd, *workspace_bases, str(probe.root)):
                if not isinstance(base, str) or not base.strip() or '\0' in base:
                    continue
                candidate = Path(base)
                # The same share rule as every lookup: a folder on the vault's own share stays a base.
                if candidate.is_absolute() and not other_share(candidate, probe.root) and candidate not in bases:
                    bases.append(candidate)
            limit = len(bases) + MAX_DIRS
            for match in (_CHANGE_DIR if powershell else _POSIX_CHANGE_DIR).finditer(command):
                folder = match.group(1).strip('\'"')
                if not powershell and match.group(2):  # an escaped quote belongs to the name
                    folder = _ESCAPE.sub(r'\1', match.group(2))
                if folder == '~' or folder.startswith(('~/', '~\\')):  # ~baska hesap sorgusu ister
                    folder = os.path.expanduser(folder)
                if not folder or '$' in folder or '`' in folder or folder.startswith('~'):
                    continue
                if os.name == 'nt' and not powershell:
                    folder = msys_drive(folder)
                for base in list(bases):
                    if len(bases) < limit and base / folder not in bases:
                        bases.append(base / folder)
            hits = []
            seen = set()
            scripts = []
            names = [(token, probe) for token in markdown_tokens(command, powershell=powershell, scripts=scripts)]
            for script, nested in scripts:
                names += [(token, script_probe) for token in markdown_tokens(script, powershell=nested)]
            for token, source in names:
                for path in _paths(token, bases, powershell):
                    for concrete in source.expand(path):
                        if concrete in seen:
                            continue
                        seen.add(concrete)
                        hit = source.changed(concrete, moment - SLACK, done + SLACK)
                        if hit is not None:
                            hits.append(hit[0])
                            if observed_paths is not None:
                                spelling = probe.listed(concrete)
                                if spelling is not None:
                                    observed_paths.add(spelling)
            if hits:
                if first is None:
                    first = moment
                if not knowledge:
                    from beyin_v3_projections import is_distillation
                    knowledge = any(is_distillation(probe.root, relative) for relative in hits)
            if probe.stats >= MAX_STATS or (observed_paths is None and first is not None and knowledge):
                break
        return None if first is None else {'at': first, 'knowledge': knowledge}
    except Exception:
        return None
