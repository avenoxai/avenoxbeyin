"""At Stop, look for vault Markdown files modified during a shell call in this turn.
Read only a bounded transcript tail. Never log commands or infer edits from text alone.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import stat
import time
import unicodedata
from datetime import datetime
try:
    from beyin_v3_files import sqlite_uri
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode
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
PROBE_SECONDS = 2.0  # past this one Stop answers with what it has
SLACK = 2.0  # coarse filesystem timestamps (FAT, HFS+)
SHELL_TOOLS = ('Bash', 'PowerShell')
_USER = _pattern(rb'"type"\s*:\s*"user"')
_SHELL = _pattern(rb'"name"\s*:\s*"(?:Bash|PowerShell)"')
_RESULT_ID = _pattern(rb'"tool_use_id"\s*:\s*"([^"\\]{1,200})"')
_QUOTE = _pattern(r'"|\'([^\'\n]*)\'')
_DOUBLE_BODY = _pattern(r'(?:[^"\\\n]|\\.)*+')
_POWERSHELL_DOUBLE_BODY = _pattern(r'(?:[^"`\n]|`.)*+')
_POWERSHELL_QUOTED_ESCAPE = _pattern(r'`(["`$])')
_QUOTED_NOTE = _pattern(r'"([^"\n]*\.md)"|\'([^\'\n]*\.md)\'', re.I)
_POSIX_TOKEN = _pattern(r'(?:\\.|[^\s\'"`;|&<>(),=\\])+')
_POWERSHELL_TOKEN = _pattern(r'[^\s\'"`;|&<>(),=]+')
_ESCAPE = _pattern(r'\\(.)')
_GLOB = _pattern(r'[*?\[]')
# The quoted word after `-c` / `-lc` / `-Command` is itself a script, and names its files inside it.
_INLINE_FLAG = _pattern(r'(?:^|\s)-(?:l?c|(command))[ \t]+\Z', re.I)
_POWERSHELL_CALL = _pattern(r'\b(?:powershell|pwsh)\b', re.I)
_POSIX_QUOTED_ESCAPE = _pattern(r'\\(["\\$`])')
_FLAT_DAILY = _pattern(r'daily/[0-9]{4}-[0-9]{2}-[0-9]{2}\.md')
# Do not let whitespace cross line boundaries: scan runs of blank lines once.
_CHANGE = r'(?:^|[;&|(\n])[^\S\n]*(?:cd|pushd|Set-Location|sl)\s+("[^"\n]+"|\'[^\'\n]+\'|'
_CHANGE_DIR = _pattern(_CHANGE + r'[^\s;&|()<>]+)', re.I)
# Group 2: in a POSIX word a backslash escapes the next character (`cd Kasa\ Adim`).
_POSIX_CHANGE_DIR = _pattern(_CHANGE + r'((?:\\.|[^\s;&|()<>\\])+))', re.I)
MAX_DIRS = 4
# `Set-Location -Path x` / `-LiteralPath x`: the folder follows the parameter name.
_LOCATION_OPTION = _pattern(r'\b(cd|pushd|Set-Location|sl)[ \t]+-(?:LiteralPath|Path)(?:[ \t]+|:)', re.I)
# Git Bash and Cygwin name C:\x as /c/x or /cygdrive/c/x; Python's Windows paths do not.
_MSYS_DRIVE = _pattern(r'^/(?:cygdrive/)?([A-Za-z])(?:/|$)')
_TRUNCATED = _pattern(r'<truncated [0-9]+ bytes>\Z')
_LAST_WORD = _pattern(r'\S*\Z')
# Hold escaped apostrophes within words until after tokenization.
_POWERSHELL_APOSTROPHE = _pattern(r"(?<=\w)''(?=\w)")
_POSIX_APOSTROPHE = _pattern(r"(?<=\w)'\\''(?=\w)")
_HELD = '\x01'


def msys_drive(text):
    return _MSYS_DRIVE.sub(lambda match: match.group(1).upper() + ':/', text, count=1)


def other_share(path, root):
    """Avoid contacting another share, even for a command the user refused."""
    drive = path.drive
    return drive.startswith(('\\', '//')) and (
        drive.replace('/', '\\').casefold() != root.drive.replace('/', '\\').casefold())


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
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
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
            return None
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(path, flags), 'rb') as handle:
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


def _record(line):
    try:
        value = json.loads(line)
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _content(record):
    message = record.get('message')
    return message.get('content') if isinstance(message, dict) else None


def _is_prompt(record):
    if record.get('isSidechain') is True:
        return False  # a subagent's task prompt, inside the parent turn
    if record.get('isMeta') and 'origin' not in record:
        return False
    content = _content(record)
    return isinstance(content, str) or isinstance(content, list) and not any(
        isinstance(block, dict) and block.get('type') == 'tool_result' for block in content)


def turn_commands(lines):
    """Current turn's completed (issued, finished, command, cwd, powershell), oldest first.
    Without a prompt in the tail every record in it belongs to the current turn."""
    calls, start = [], 0
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        user = _USER.search(line) is not None and b'"tool_result"' not in line
        shell = b'"tool_use"' in line and _SHELL.search(line) is not None
        if not user and not shell:
            continue
        record = _record(line)
        if record.get('type') == 'user':
            # The summary of a compaction in mid-turn is a user row too; the turn began above it.
            if _is_prompt(record) and record.get('isCompactSummary') is not True:
                start = index + 1
                break
            continue
        if record.get('type') != 'assistant':
            continue
        moment = _stamp(record.get('timestamp'))
        content = _content(record)
        if moment is None or not isinstance(content, list):
            continue
        cwd = record.get('cwd') if isinstance(record.get('cwd'), str) else None
        for block in reversed(content):
            match block:
                case {'type': 'tool_use', 'name': name, 'id': str(tool), 'input': {'command': str(command)}}:
                    if name in SHELL_TOOLS and tool and command.strip():
                        calls.append((tool, moment, command[:MAX_COMMAND_CHARS], cwd, name == 'PowerShell'))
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
        record = _record(line)
        if record.get('type') != 'user':
            continue
        content = _content(record)
        moment = _stamp(record.get('timestamp'))
        if moment is None or not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id') in ids:
                finished.setdefault(block['tool_use_id'], moment)
    return [(moment, finished[tool], command, cwd, powershell)
            for tool, moment, command, cwd, powershell in reversed(calls) if tool in finished]


def antigravity_arg(value, *, prefix=False):
    """Decode JSON-quoted arguments. For truncated commands retain only complete words."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith('"'):
        return text or None
    if prefix and (cut := _TRUNCATED.search(text)):
        # Truncation can split a six-character JSON escape.
        head = text[:cut.start()]
        for drop in range(7):
            try:
                decoded = json.loads(head[:len(head) - drop] + '"')
                text = _LAST_WORD.sub('', decoded)
                return text if text.strip() else None
            except ValueError:
                continue
        return None
    try:
        decoded = json.loads(text)
    except ValueError:
        return None
    return decoded if decoded.strip() else None


def antigravity_turn_commands(lines, *, powershell=None):
    """Only planner metadata is trusted. Bound each call by the next planner or last timestamp."""
    is_powershell = (os.name == 'nt') if powershell is None else bool(powershell)
    calls = []
    next_planner = None
    latest_after = None
    for line in reversed(lines):
        if (next_planner is not None
                and b'PLANNER_RESPONSE' not in line and b'USER_INPUT' not in line and b'CHECKPOINT' not in line):
            continue
        row = _record(line)
        step_type = row.get('type')
        if step_type in ('USER_INPUT', 'CHECKPOINT'):
            break
        moment = _stamp(row.get('created_at'))
        if step_type != 'PLANNER_RESPONSE' or moment is None:
            if moment is not None and (latest_after is None or moment > latest_after):
                latest_after = moment
            continue
        finished = next_planner if next_planner is not None else latest_after
        next_planner = moment
        tool_calls = row.get('tool_calls')
        if finished is None or finished < moment or not isinstance(tool_calls, list):
            continue
        for call in reversed(tool_calls):
            match call:
                case {'name': 'run_command', 'args': dict(args)}:
                    command = antigravity_arg(args.get('CommandLine'), prefix=True)
                    if command is not None:
                        cwd = antigravity_arg(args.get('Cwd'))
                        calls.append((moment, finished, command[:MAX_COMMAND_CHARS], cwd, is_powershell))
                        if len(calls) >= MAX_COMMANDS:
                            return calls[::-1]
    return calls[::-1]


def _quoted(command, powershell=False):
    """Skip escaped quotes already scanned in an unterminated double-quoted word."""
    body = _POWERSHELL_DOUBLE_BODY if powershell else _DOUBLE_BODY
    position = dead = 0
    while found := _QUOTE.search(command, position):
        start, position = found.span()
        if found[1] is not None:
            yield start, position, found[1], False
            continue
        if start < dead:
            continue
        stop = body.match(command, start + 1).end()
        if command.startswith('"', stop):
            yield start, stop + 1, command[start + 1:stop], True
            position = stop + 1
        else:
            dead = stop


_HERE_START = _pattern(r"(?:^|[ \t=;,(|])@([\"'])[ \t]*\r?$", re.M)
# Consume backtick escapes in pairs. Keep only flat, single-line $(...) expressions;
# skip an ambiguous remainder rather than treating an inner quoted example as code.
_HERE_EXPR = _pattern(r'`[^\r\n]|\$\(([^()\r\n]*)\)|\$\([^\r\n]*')
_STDIN_SCRIPT = _pattern(r'[ \t]*\|[ \t]*(?:pwsh|powershell)(?:\.exe)?[ \t]+'
                         r'(?:-(?:NoProfile|NonInteractive|NoLogo)[ \t]+)*-(?:Command|c)[ \t]+-(?=$|[\s;|&)])', re.I)


def _powershell_outer(command):
    """Keep the pipeline after a here-string, not commands in its example text."""
    if '@' not in command or '\n' not in command:
        return command
    parts = []
    start = cursor = 0
    while match := _HERE_START.search(command, cursor):
        pos = match.start(1) - 1
        end = command.find('\n' + match[1] + '@', match.end())
        if end < 0:
            break
        cursor = end + 3
        if _INLINE_FLAG.search(command[max(0, pos - 16):pos]) or _STDIN_SCRIPT.match(command, cursor):
            continue  # a script argument or a pipeline into pwsh -Command - can name real files
        parts.append(command[start:pos])
        if match[1] == '"' and end > match.end():
            for expr in _HERE_EXPR.finditer(command, match.end(), end):
                if expr[1]:
                    parts.append(expr[0])
        start = cursor
    return ' '.join([*parts, command[start:]]) if parts else command


def markdown_tokens(command, powershell=False, *, scripts=None):
    """Quoted paths first. Collect inline scripts separately so they get their own budget."""
    found = []

    if powershell:
        command = _powershell_outer(command)
    command = (_POWERSHELL_APOSTROPHE if powershell else _POSIX_APOSTROPHE).sub(_HELD, command)

    def add(text):
        text = text.strip().replace(_HELD, "'")
        if (text and len(text) <= 4096 and text.casefold().endswith('.md') and '://' not in text
                and not any(mark in text for mark in ('$', '`', '\0', '\n', '{', '}'))):
            if text not in found and len(found) < MAX_TOKENS:
                found.append(text)

    pieces, last = [], 0
    for start, end, text, double in _quoted(command, powershell):
        if powershell and double:
            # Two apostrophes in a double-quoted word stay two.
            text = _POWERSHELL_QUOTED_ESCAPE.sub(r'\1', text.replace(_HELD, "''"))
        add(text if powershell or not double else _ESCAPE.sub(r'\1', text))
        flag = _INLINE_FLAG.search(command[max(0, start - 16):start]) if scripts is not None else None
        if flag:
            # One level only; inside a double-quoted script only the shell's own escapes go.
            script = text if powershell or not double else _POSIX_QUOTED_ESCAPE.sub(r'\1', text)
            scripts.append((script, powershell or bool(
                flag.group(1) or _POWERSHELL_CALL.search(command[max(0, start - 200):start]))))
        pieces.append(command[last:start])
        last = end
    rest = ' '.join(pieces + [command[last:]])
    for match in (_POWERSHELL_TOKEN if powershell else _POSIX_TOKEN).finditer(rest):
        add(match.group(0) if powershell else _ESCAPE.sub(r'\1', match.group(0)))
    if '\n' in command:  # the end of a longer text (`"@ | Out-File "a b.md"`) pairs its quote with that of the name
        for match in _QUOTED_NOTE.finditer(command):
            add(match[1] or match[2])
    return found


class _Probe:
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

    def _inside(self, path):
        try:
            # A missing name ends here: resolve() on Windows would try its parents one by one, and the time is short.
            if other_share(path, self.root) or not os.path.lexists(path) or path.is_symlink():
                return None
            resolved = path.resolve()
            key = self._key(resolved)
            if key == self.key or key.startswith(self.key + '/'):
                # Also check directory identity: /x/vault beside /x/Vault can be another folder (#1295).
                anchor = Path(*resolved.parts[:len(self.root.parts)])
                if anchor == self.root or os.path.samefile(anchor, self.root):
                    return resolved
        except (OSError, RuntimeError, ValueError):
            pass
        return None

    def generated(self, relative):
        # A view rewritten by sync is not this session's edit. Folded: `Daily/V3/...` can be the same file.
        from beyin_v3_projections import is_receipt_view_source
        folded = relative.casefold()
        if is_receipt_view_source(folded):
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
            with closing(sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=1)) as db:
                return {path for path, _ in receipt_view_rows(db)}
        except (sqlite3.Error, OSError, ValueError):
            return True  # unknown ownership: a dated daily note is treated as a view

    def changed(self, path, since, until):
        if self.stats >= MAX_STATS:
            return None
        self.stats += 1
        resolved = self._inside(path)
        if resolved is None:
            return None
        parts = resolved.parts[len(self.root.parts):]
        if not parts or any(part.startswith('.') for part in parts) or not parts[-1].casefold().endswith('.md'):
            return None
        relative = '/'.join(unicodedata.normalize('NFC', part) for part in parts)
        try:
            info = os.stat(path)
        except (OSError, ValueError):
            return None
        if not stat.S_ISREG(info.st_mode) or not since <= info.st_mtime <= until or self.generated(relative):
            return None
        return relative, parts

    def expand(self, path):
        """Also try the literal path since [Taslak] plan.md can be a real name."""
        if not _GLOB.search(path.name):
            return [path]
        if self.stats >= MAX_STATS or self._inside(path.parent) is None:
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

    def listed(self, parts):
        """Use the directory spelling, as the write log does, so one file counts once in any case or NFC/NFD (#1295)."""
        folder, names = self.root, []
        for part in parts:
            if folder not in self.listings:
                try:
                    self.listings[folder] = set(os.listdir(folder))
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
    for text in dict.fromkeys((token, unicodedata.normalize('NFC', token), unicodedata.normalize('NFD', token))):
        path = Path(os.path.expanduser(text) if text.startswith('~') else text)
        if path.is_absolute():
            yield path
        else:
            yield from (base / path for base in bases)


def shell_edit(payload, vault, state=None, *, harness='claude', observed_paths=None):
    """Return the first edit time and whether any hit was knowledge, or None."""
    try:
        if harness == 'claude':
            key, parse = 'transcript_path', turn_commands
        elif harness == 'antigravity':
            key, parse = 'transcriptPath', antigravity_turn_commands
        else:
            return None
        commands = parse(_tail(payload.get(key)) or [])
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
                command = _LOCATION_OPTION.sub(r'\1 ', _powershell_outer(command))
            bases = []
            for base in (record_cwd, cwd, *workspace_bases, str(probe.root)):
                if not isinstance(base, str) or not base.strip() or '\0' in base:
                    continue
                candidate = Path(base)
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
                                spelling = probe.listed(hit[1])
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
