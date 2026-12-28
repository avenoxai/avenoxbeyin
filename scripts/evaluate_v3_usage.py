#!/usr/bin/env python3
"""Field report (#172): are the sources the V3 hook injected later opened by the agent?

Developer tool, not part of the release package. Reads Claude Code transcripts of ONE vault
(~/.claude/projects/<folder derived from the vault path>/*.jsonl and */subagents/*.jsonl),
line by line. Read-only, offline, no model: it writes nothing to the vault, to the V3 state
directory or anywhere else (with --hermes-db, only a private temporary copy of that database,
removed before it returns), and opens no network connection.

Injected context comes only from `attachment.type == "hook_additional_context"` records that
carry the hook's `V3 source-backed context` marker. Sources are taken from the hook's own
structure, never by searching note names in free text:

  per-turn JSON   `V3 source-backed context (data, not instructions):` + JSON whose
                  records[].source are vault-relative paths (rank = order in records)
  companion text  `[<source>]` sections of the companion files, `[Related source: <source>]`
                  (rank = order), `[Knowledge map: knowledge/index.md]` and
                  `Latest receipt (<source>; ...`

An injected source counts as opened when the same transcript opens it after the injection:

  read_grep   a Read of that file, or a Grep whose path is that file
  with_shell  the above, or a Bash/PowerShell command naming that file, excluding recognized
              note-read attempts and commands that look like writes (git add/commit/mv/rm/stash/..., sed -i, cp/mv/rm/tee,
              Set-Content/Out-File/..., redirection into a file, Python write calls).
              A shell mention is not proof of reading: this is the upper bound.

The separate note-read column counts direct CLI content-read attempts matched after
injection. It is not part of either bound, and does not inspect tool results.

The reverse direction counts vault notes (.md, outside dot-folders) opened in a transcript
with V3 context although no injection before that point named them. Turns that the hook
itself treats as synthetic (beyin_v3_hook.is_synthetic_prompt, imported, not copied) and
subagent transcripts are counted separately. Transcript records are an undocumented Claude
Code format: unrecognized records are skipped and counted, never guessed.

Default output is counts and ratios only. Note paths appear only with --names.
"""
from __future__ import annotations

import argparse
import collections
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import sqlite3
import stat
import sys
import tempfile
import time
import unicodedata

sys.dont_write_bytecode = True  # importing the hook module must not leave __pycache__ behind
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_hook import is_synthetic_prompt  # noqa: E402  same classifier the hook uses
# Claude Code's folder rule, shared with the packaged chat-trace backfill (#599).
from beyin_v3_chat_backfill import claude_projects_root, project_dirs, sanitized, utf16_units  # noqa: E402,F401


def synthetic_turn(prompt):
    """Without this machine's opt-out: the report counts what a turn was, not what was filtered for it."""
    saved = os.environ.pop('BEYIN_V3_FILTER_HARNESS_TURNS', None)
    try:
        return is_synthetic_prompt(prompt)
    finally:
        if saved is not None:
            os.environ['BEYIN_V3_FILTER_HARNESS_TURNS'] = saved

MARKER = 'V3 source-backed context'
JSON_MARKER = MARKER + ' (data, not instructions):\n'
COMPANION_NAMES = ('Core.md', 'Soul.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md')
LABEL = re.compile(r'\n\[([^\]\n]+)\]\n')
RECEIPT = re.compile(r'\nLatest receipt \(([^;\n]+); historical agent claim')
TRUNCATED = '[truncated:'
READ_TOOLS = ('Read', 'Grep')
SHELL_TOOLS = ('Bash', 'PowerShell')
EVENTS = ('SessionStart', 'UserPromptSubmit')
HERMES_SCHEMA_VERSION = 33
HERMES_REQUIRED_COLUMNS = {
    'sessions': frozenset({'id', 'source', 'parent_session_id', 'started_at', 'ended_at', 'cwd'}),
    'messages': frozenset({'id', 'session_id', 'role', 'content', 'tool_calls', 'timestamp', 'active', 'compacted', 'api_content'}),
}
HERMES_CONTENT_JSON_PREFIX = '\x00json:'
HERMES_KNOWN_ROLES = frozenset({'user', 'assistant', 'tool', 'system', 'developer', 'function'})
ABSOLUTE = re.compile(r'^(?:/|~|[A-Za-z]:/)')
CHANGES_DIR = re.compile(r'(?:^|[;&|(\n])\s*(?:cd|pushd|Set-Location|sl)\s', re.I)
WRITE = re.compile(r"""
    \bgit\s+(?:-C\s+\S+\s+)?(?:add|commit|mv|rm|stash|checkout|restore|apply|reset)\b
  | \bsed\b[^|;&\n]*\s(?:-[a-zA-Z]*i|--in-place)
  | \bperl\b[^|;&\n]*\s-[a-zA-Z]*i
  | (?:^|[;&|(\n]|\bxargs|\bsudo)\s*(?:mv|rm|cp|touch|tee|truncate|ln|install|rsync|dd|unlink|chmod|chown)\b(?=\s)
  | \b(?:Set-Content|Add-Content|Out-File|New-Item|Remove-Item|Move-Item|Copy-Item|Rename-Item|Clear-Content)\b
  | (?<![0-9&>])>{1,2}(?!&)\s*(?!/dev/null|\$null|NUL\b)[^\s&|;]
  | \bwrite_(?:text|bytes)\(|\.write\(|\bopen\([^)\n]*['"][wax]b?\+?['"]
  | \bbeyin\.py\s+(?:receipt|task-create|task-update)
""", re.X | re.I)


def nfc(text):
    return unicodedata.normalize('NFC', text)


def slash(path):
    return nfc(str(path)).replace('\\', '/')


def transcripts(folder, since):
    for path, subagent in [(p, False) for p in sorted(folder.glob('*.jsonl'))] + \
                          [(p, True) for p in sorted(folder.glob('*/subagents/*.jsonl'))]:
        try:
            if path.is_file() and not path.is_symlink() and (since is None or path.stat().st_mtime >= since):
                yield path, subagent
        except OSError:
            continue


class Roots:
    """Map tool paths to vault-relative POSIX paths without touching the file system."""

    def __init__(self, vault):
        roots = set()
        for path in (os.path.abspath(vault), os.path.realpath(vault)):
            root = slash(path).rstrip('/')
            roots.add(root)
            if root.startswith('/private/'):
                roots.add(root[len('/private'):])  # macOS /tmp and /var spellings
        self.roots = sorted(roots, key=len, reverse=True)
        self.home = slash(Path.home())

    def absolute(self, path, cwd):
        path = slash(path).strip()
        if path.startswith('~/'):
            path = self.home + path[1:]
        if not (path.startswith('/') or re.match(r'^[A-Za-z]:/', path)):
            path = slash(cwd or self.roots[0]).rstrip('/') + '/' + path
        if re.match(r'^[A-Za-z]:', path):
            return path[:2] + posixpath.normpath(path[2:])
        return posixpath.normpath(path)

    def relative(self, path, cwd, *, strict_posix=False):
        if not isinstance(path, str) or not path.strip():
            return None
        path = self.absolute(path, cwd)
        for root in self.roots:
            if len(path) <= len(root) + 1 or path[len(root)] != '/':
                continue
            prefix = path[:len(root)]
            exact = strict_posix and not re.match(r'^[A-Za-z]:/', root)
            if prefix == root or (not exact and prefix.casefold() == root.casefold()):
                return path[len(root) + 1:]
        return None


def clean_source(source):
    return re.sub(r'^(?:\./)+', '', slash(source).strip())


def is_note(relative):
    return relative.lower().endswith('.md') and not any(part.startswith('.') for part in relative.split('/'))


def parse_context(text):
    """Rank each distinct source once. Only hook section labels delimit companion text."""
    items, seen = [], set()

    def ranked(raw):
        source = clean_source(raw)
        if source not in seen:
            seen.add(source)
            items.append(('ranked', source, len(seen)))

    start = text.find(JSON_MARKER)
    if start >= 0:
        try:
            data, end = json.JSONDecoder().raw_decode(text, start + len(JSON_MARKER))
        except ValueError:
            return None
        records = data.get('records') if isinstance(data, dict) else None
        if not isinstance(records, list):
            return None
        for record in records:
            match record:
                case {'source': str(source)} if source.strip():
                    ranked(source)
                case _:
                    return None
        receipt = RECEIPT.search(text, end)
        if receipt:
            items.append(('receipt', clean_source(receipt.group(1)), None))
        return items
    start = text.find(MARKER)
    if start < 0 or 'companion protocol' not in text[start:start + 200]:
        return None
    body = text[start:]
    # Only the last receipt is the hook's. Earlier mentions may be quoted in notes.
    receipt = max(RECEIPT.finditer(body), key=lambda m: m.start(), default=None)
    end = receipt.start() if receipt else len(body)
    labels = [m for m in LABEL.finditer(body, 0, end) if m.group(1).startswith(('Related source: ', 'Knowledge map: '))
              or posixpath.basename(slash(m.group(1))) in COMPANION_NAMES]
    for i, label in enumerate(labels):
        name = label.group(1)
        section = body[label.end():labels[i + 1].start() if i + 1 < len(labels) else end]
        if name.startswith('Related source: '):
            ranked(name[len('Related source: '):])
        elif name.startswith('Knowledge map: '):
            items.append(('map', clean_source(name[len('Knowledge map: '):]), None))
        else:
            items.append(('companion', clean_source(name), 'clipped' if TRUNCATED in section else 'full'))
    if receipt:
        items.append(('receipt', clean_source(receipt.group(1)), None))
    return items


def shell_paths(command, powershell=False):
    try:
        lexer = shlex.shlex(command, posix=not powershell, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        tokens = re.split(r'[\s;|&()<>]+', command)
    parts = (part.strip('\'"`,;') for token in tokens for part in token.split('='))
    return [p for p in parts if p.lower().endswith('.md') and '://' not in p and not any(c in p for c in '*?[{$')]


def note_read_source(command, roots, cwd, powershell=False):
    if re.search(r'[;&|()<>\r\n`$#*?\[\]{}]', command):
        return None  # don't interpret shell syntax, expansions or globbing
    if powershell and not re.fullmatch(r"""[^\s'"]+(?:[ \t]+(?:[^\s'"]+|'[^']*'|"[^"]*"))*""", command.strip(' \t')):
        return None  # a bare command followed by whitespace-separated literals
    try:
        tokens = shlex.split(command, posix=not powershell)
    except ValueError:
        return None
    if powershell:
        tokens = [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in '"\'' else t for t in tokens]
    if not tokens:
        return None
    interpreter = tokens.pop(0)
    python = posixpath.basename(slash(interpreter)).lower()
    if not re.fullmatch(r'(?:python(?:3(?:\.\d+)?)?|py)(?:\.exe)?', python):
        return None
    if python in ('py', 'py.exe') and tokens[:1] == ['-3']:
        tokens.pop(0)
    if len(tokens) == 4 and tokens[-1] == '--must-exist':
        tokens.pop()
    if len(tokens) != 3 or tokens[1] != 'note-read':
        return None
    launch, _, source = tokens
    if launch != launch.strip() or launch.startswith('~') or (not powershell and '\\' in interpreter + launch):
        return None  # preserve literal POSIX paths; don't trim or expand the launcher
    # A relative launcher belongs to this vault only when the transcript gives a cwd.
    if not cwd and not ABSOLUTE.match(slash(launch)):
        return None
    if roots.relative(launch, cwd, strict_posix=True) != 'beyin.py':
        return None
    if ('\\' in source or ':' in source or source.startswith(('-', '~'))
            or any(not part or part.startswith('.') or part.endswith((' ', '.')) for part in source.split('/'))
            or not is_note(source)):
        return None
    return nfc(source)


def row():
    return {'suggested': 0, 'opened_read_grep': 0, 'opened_with_shell': 0, 'attempted_note_read': 0}


class Scope:
    def __init__(self):
        self.counts = collections.Counter()
        self.rows = collections.defaultdict(row)
        self.unsuggested = {'read_grep': collections.Counter(), 'with_shell': collections.Counter()}
        self.note_opens = {'read_grep': 0, 'with_shell': 0}
        self.names = collections.defaultdict(row)


class Session:
    def __init__(self, roots, scope, errors):
        self.roots, self.scope, self.errors = roots, scope, errors
        self.position = 0
        self.injections = []  # (position, row keys, source)
        self.last = {'read_grep': {}, 'with_shell': {}}  # source -> last open position
        self.last_note_read = {}
        self.injected = set()
        self.has_context = False
        scope.counts['transcripts'] += 1

    def context(self, items, event, prompt):
        scope = self.scope
        self.has_context = True
        if event == 'UserPromptSubmit' and prompt is None:
            scope.counts['contexts_without_prompt'] += 1
        synthetic = event == 'UserPromptSubmit' and prompt is not None and synthetic_turn(prompt)
        label = 'UserPromptSubmit_synthetic' if synthetic else event
        scope.counts['contexts_' + label] += 1
        if not any(item[0] == 'ranked' for item in items):
            scope.counts['contexts_without_ranked_sources_' + label] += 1
        for item_kind, source, detail in items:
            self.injected.add(source)
            if synthetic:
                keys = ['synthetic_turns']
            elif item_kind == 'ranked':
                keys = ['ranked', 'ranked.' + event, 'ranked.rank_' + (str(detail) if detail <= 3 else '4+')]
            elif item_kind == 'companion':
                name = posixpath.basename(source)
                keys = ['companion.' + detail, f'companion.{detail}.{name}']
            else:
                keys = [{'map': 'knowledge_map', 'receipt': 'latest_receipt'}[item_kind]]
            self.injections.append((self.position, keys, source))

    def read(self, path, cwd, *, search):
        relative = self.roots.relative(path, cwd)
        if relative is not None and (not search or relative.lower().endswith('.md')):
            self._opened({relative}, ('read_grep', 'with_shell'))

    def shell(self, command, cwd, *, powershell=False):
        if not isinstance(command, str):
            self.errors['unrecognized_tool_inputs'] += 1
            return
        counts, roots = self.scope.counts, self.roots
        counts['shell_commands'] += 1
        attempted = note_read_source(command, roots, cwd, powershell=powershell)
        if attempted is not None:
            self.last_note_read[attempted] = self.position
            counts['note_read_attempts'] += 1
            return
        if WRITE.search(command):
            counts['shell_commands_write_excluded'] += 1
            return
        opened = set()
        moves = CHANGES_DIR.search(command) is not None
        for token in shell_paths(command, powershell=powershell):
            relative = roots.relative(token, cwd)
            tail = clean_source(token)
            # Prefer injected suffixes to guessing a cwd after cd. Absolute names are exact.
            matches = set() if ABSOLUTE.match(tail) or (relative is None and not moves) else \
                {s for s in self.injected if s == tail or s.endswith('/' + tail)}
            if relative is not None and (relative in self.injected or not matches):
                opened.add(relative)
            opened |= matches
        self._opened(opened, ('with_shell',))

    def _opened(self, opened, bounds):
        for relative in opened:
            for bound in bounds:
                self.last[bound][relative] = self.position
                if is_note(relative):
                    self.scope.note_opens[bound] += 1
                    if self.has_context and relative not in self.injected:
                        self.scope.unsuggested[bound][relative] += 1

    def finish(self):
        self.scope.counts['transcripts_with_v3_context'] += self.has_context
        for position, keys, source in self.injections:
            strict = self.last['read_grep'].get(source, 0) > position
            broad = self.last['with_shell'].get(source, 0) > position
            for target in [self.scope.rows[key] for key in keys] + [self.scope.names[source]]:
                target['suggested'] += 1
                target['opened_read_grep'] += strict
                target['opened_with_shell'] += broad
                target['attempted_note_read'] += self.last_note_read.get(source, 0) > position


def _json(value):
    try:
        return json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None


def analyse(path, roots, scope, errors):
    session = Session(roots, scope, errors)
    prompt = None
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            session.position += 1
            if not ('hook_additional_context' in line or 'tool_use' in line or '"user"' in line):
                continue
            record = _json(line)
            if record is None:
                errors['malformed_lines'] += 1
                continue
            if not isinstance(record, dict):
                errors['unrecognized_records'] += 1
                continue
            kind = record.get('type')
            attachment = record.get('attachment')
            if isinstance(attachment, dict) and attachment.get('type') == 'hook_additional_context':
                texts = attachment.get('content')
                if isinstance(texts, str):
                    texts = [texts]
                if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
                    errors['unrecognized_contexts'] += 1
                    continue
                event = attachment.get('hookEvent')
                for text in texts:
                    if MARKER not in text:
                        errors['other_hook_contexts'] += 1
                    elif (items := parse_context(text)) is None or event not in EVENTS:
                        errors['unrecognized_contexts'] += 1
                    else:
                        session.context(items, event, prompt)
                continue
            message = record.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            if kind == 'user':
                if isinstance(content, list) and any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in content):
                    continue
                if content is None:
                    errors['unrecognized_records'] += 1
                    continue
                if not record.get('isMeta') or 'origin' in record:
                    prompt = {'prompt': content}
                    if 'origin' in record:
                        prompt['origin'] = record['origin']
                continue
            if kind != 'assistant':
                continue
            if not isinstance(content, list):
                errors['unrecognized_records'] += 1
                continue
            cwd = record.get('cwd') if isinstance(record.get('cwd'), str) else None
            for block in content:
                match block:
                    case {'type': 'tool_use', 'name': name} if name in READ_TOOLS + SHELL_TOOLS:
                        data = block.get('input')
                        if not isinstance(data, dict):
                            errors['unrecognized_tool_inputs'] += 1
                        elif name in READ_TOOLS:
                            key = 'file_path' if name == 'Read' else 'path'
                            session.read(data.get(key), cwd, search=name == 'Grep')
                        else:
                            session.shell(data.get('command'), cwd, powershell=name == 'PowerShell')
    session.finish()


def rate(part, whole):
    return round(part / whole, 4) if whole else None


def finish(row_data):
    return dict(row_data, rate_read_grep=rate(row_data['opened_read_grep'], row_data['suggested']),
                rate_with_shell=rate(row_data['opened_with_shell'], row_data['suggested']),
                rate_note_read_attempt=rate(row_data['attempted_note_read'], row_data['suggested']))


def scope_report(scope, names):
    rows = scope.rows
    pick = lambda key: finish(rows[key]) if key in rows else finish(row())
    companion = {}
    for detail in ('full', 'clipped'):
        prefix = 'companion.' + detail
        companion[detail] = {'all': pick(prefix)}
        for name in COMPANION_NAMES:
            if (key := f'{prefix}.{name}') in rows:
                companion[detail][name] = pick(key)
    report = {
        'transcripts': scope.counts['transcripts'],
        'transcripts_with_v3_context': scope.counts['transcripts_with_v3_context'],
        'contexts': {label: scope.counts['contexts_' + label] for label in ('SessionStart', 'UserPromptSubmit', 'UserPromptSubmit_synthetic')},
        'contexts_without_ranked_sources': {label: scope.counts['contexts_without_ranked_sources_' + label]
                                            for label in ('SessionStart', 'UserPromptSubmit', 'UserPromptSubmit_synthetic')},
        'contexts_without_prompt': scope.counts['contexts_without_prompt'],
        'ranked': {'all': pick('ranked'),
                   'by_event': {event: pick('ranked.' + event) for event in EVENTS},
                   'by_rank': {rank: pick('ranked.rank_' + rank) for rank in ('1', '2', '3', '4+')}},
        'companion': companion,
        'knowledge_map': pick('knowledge_map'),
        'latest_receipt': pick('latest_receipt'),
        'synthetic_turns': pick('synthetic_turns'),
        'unsuggested_opened': {bound: {'opens': sum(counter.values()), 'distinct_notes': len(counter)}
                               for bound, counter in scope.unsuggested.items()},
        'vault_note_opens': dict(scope.note_opens),
        'note_read_attempts': scope.counts['note_read_attempts'],
        'shell_commands': scope.counts['shell_commands'],
        'shell_commands_write_excluded': scope.counts['shell_commands_write_excluded'],
    }
    if names:
        report['names'] = {
            'suggested': [dict(finish(data), source=source) for source, data in
                          sorted(scope.names.items(), key=lambda item: (-item[1]['suggested'], item[0]))],
            'unsuggested_opened': [{'source': source, 'opens_read_grep': scope.unsuggested['read_grep'][source],
                                    'opens_with_shell': count} for source, count in
                                   sorted(scope.unsuggested['with_shell'].items(), key=lambda item: (-item[1], item[0]))],
        }
    return report


def _decode_hermes_content(raw):
    if not isinstance(raw, str):
        return None
    if raw.startswith(HERMES_CONTENT_JSON_PREFIX):
        parsed = _json(raw[len(HERMES_CONTENT_JSON_PREFIX):])
        if isinstance(parsed, list):
            return '\n\n'.join(item['text'] for item in parsed if isinstance(item, dict) and item.get('type') == 'text'
                               and isinstance(item.get('text'), str))
    return raw


def _verify_hermes_schema(conn):
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('schema_version', 'sessions', 'messages')"
    )}
    if tables != {'schema_version', 'sessions', 'messages'}:
        return None, 'missing_tables'
    row = conn.execute('SELECT version FROM schema_version LIMIT 1').fetchone()
    version = row[0] if row is not None else None
    if version != HERMES_SCHEMA_VERSION:
        return version, 'unsupported_schema_version'
    for table, required in HERMES_REQUIRED_COLUMNS.items():
        cols = {info[1] for info in conn.execute(f'PRAGMA table_info({table})')}
        if not required.issubset(cols):
            return version, 'missing_columns'
    return version, None


def _analyse_hermes_session(conn, session_row, roots, scope, errors):
    session_id = session_row['id']
    cwd = session_row['cwd'] if isinstance(session_row['cwd'], str) and session_row['cwd'].strip() else None
    session = Session(roots, scope, errors)
    rows = conn.execute(
        'SELECT id, role, content, tool_calls, timestamp, active, compacted, api_content '
        'FROM messages WHERE session_id = ? AND (active = 1 OR compacted = 1) ORDER BY id',
        (session_id,),
    )
    for row in rows:
        session.position += 1
        role = row['role']
        if role not in HERMES_KNOWN_ROLES:
            errors['unrecognized_records'] += 1
            continue
        if role == 'user':
            api_text = _decode_hermes_content(row['api_content'])
            content_text = _decode_hermes_content(row['content'])
            text = api_text if (api_text and MARKER in api_text) else content_text
            if not text or (start := text.find(MARKER)) < 0:
                continue
            if (items := parse_context(text)) is None:
                errors['unrecognized_contexts'] += 1
                continue
            event = 'SessionStart' if 'companion protocol' in text[start:start + 200] else 'UserPromptSubmit'
            prompt = {'prompt': content_text} if content_text is not None else None
            session.context(items, event, prompt)
            continue
        if role != 'assistant' or not row['tool_calls']:
            continue
        tool_calls = _json(row['tool_calls'])
        if not isinstance(tool_calls, list):
            errors['unrecognized_tool_inputs'] += 1
            continue
        for call in tool_calls:
            match call:
                case {'function': {'name': str(name)} as fn}:
                    if name not in ('read_file', 'search_files', 'terminal'):
                        continue
                    data = _json(fn.get('arguments'))
                case _:
                    errors['unrecognized_tool_inputs'] += 1
                    continue
            if not isinstance(data, dict):
                errors['unrecognized_tool_inputs'] += 1
                continue
            if name == 'terminal':
                workdir = data.get('workdir')
                session.shell(data.get('command'), workdir if isinstance(workdir, str) and workdir.strip() else cwd)
            else:
                session.read(data.get('path'), cwd, search=name == 'search_files')
    session.finish()


# Shared budget for state.db and its WAL.
HERMES_COPY_MAX_BYTES = 1 << 30
HERMES_SNAPSHOT_ATTEMPTS = 3


class HermesSnapshotTooLarge(Exception):
    pass


def _hermes_open(path):
    """Never follow a link or wait for a pipe."""
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    return open(os.open(path, flags), 'rb')


def _hermes_mark(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OSError('not a regular file')
    with _hermes_open(path) as stream:
        header = stream.read(100)  # the database header, or the WAL header and first frame header
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, header


def _hermes_copy_once(db_path, copied):
    sources = [(Path(str(db_path) + suffix), Path(str(copied) + suffix)) for suffix in ('-wal', '')]
    budget = HERMES_COPY_MAX_BYTES
    for source, target in sources:
        target.unlink(missing_ok=True)
        try:
            info = os.lstat(source)
        except FileNotFoundError:
            if source.name.endswith('-wal'):
                continue
            raise
        if not stat.S_ISREG(info.st_mode):
            raise OSError('not a regular file')
        with _hermes_open(source) as stream, open(target, 'xb') as out:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError('not a regular file')
            while chunk := stream.read(1 << 20):
                budget -= len(chunk)
                if budget < 0:
                    raise HermesSnapshotTooLarge()
                out.write(chunk)


def _hermes_snapshot(db_path, directory):
    """SQLite may write beside even a read-only database. Open only the private copy.
    Retry on concurrent writes (including checkpoints) or a failed quick_check.
    This report is its own process, so a raw read never drops the locks Hermes holds.
    """
    copied = directory / 'state.db'
    wal = Path(str(db_path) + '-wal')
    for _ in range(HERMES_SNAPSHOT_ATTEMPTS):
        before = (_hermes_mark(db_path), _hermes_mark(wal))
        if before[0] is None:
            raise FileNotFoundError(str(db_path))
        if sum(mark[2] for mark in before if mark) > HERMES_COPY_MAX_BYTES:
            raise HermesSnapshotTooLarge()
        _hermes_copy_once(db_path, copied)
        if (_hermes_mark(db_path), _hermes_mark(wal)) != before:
            continue
        conn = None
        try:
            conn = sqlite3.connect(f'{copied.resolve().as_uri()}?mode=ro', uri=True, timeout=1.0)
            if conn.execute('PRAGMA quick_check').fetchone() == ('ok',):
                return conn
        except sqlite3.Error:
            pass
        if conn is not None:
            conn.close()
    return None


# Hermes platform names a report may show; any other sessions.source value is counted as 'other'.
HERMES_REPORTED_SOURCES = frozenset({'cli', 'tui', 'gui', 'desktop', 'acp', 'cron', 'local', 'oneshot', 'tool',
                                     'telegram', 'discord', 'slack', 'whatsapp', 'signal', 'matrix', 'email',
                                     'sms', 'mattermost', 'homeassistant', 'dingtalk', 'feishu', 'wecom',
                                     'bluebubbles', 'qqbot', 'yuanbao', 'relay', 'webhook', 'api_server'})


def _hermes_served_keys(vault):
    try:
        import beyin_v3
        from beyin_v3_hermes import load_turns
        state = None
        pin = Path(vault) / '.beyin-runtime.json'
        if pin.is_file() and not pin.is_symlink() and pin.stat().st_size <= 64 * 1024:
            saved = json.loads(pin.read_text(encoding='utf-8-sig')).get('state')
            if isinstance(saved, str) and saved.strip() and Path(saved).expanduser().is_absolute():
                state = beyin_v3.resolve_state(Path(vault), Path(saved))
        state = Path(state or beyin_v3.default_state(Path(vault)))
        turns = state / 'hermes-turns.json'
        if not turns.is_file() or turns.is_symlink() or turns.stat().st_size > 1024 * 1024:
            return set()
        return set(load_turns(state))
    except Exception:
        return set()


def _hermes_cwd_inside(vault_info, cwd):
    """By file identity: case never conflates two folders, and a link out of the vault is out."""
    if vault_info is None or '\0' in cwd or not Path(cwd).is_absolute():
        return False
    try:
        real = Path(cwd).resolve(strict=True)
        return any(os.path.samestat(os.stat(path), vault_info) for path in (real, *real.parents))
    except (OSError, RuntimeError, ValueError):
        return False


def _hermes_in_vault(rows, vault, served):
    """An explicit cwd overrides plugin evidence. Inherit only when both are absent."""
    try:
        vault_info = os.stat(Path(vault).resolve(strict=True)) if vault is not None else None
    except (OSError, RuntimeError, ValueError):
        vault_info = None
    by_id = {row['id']: row for row in rows}
    decided = {}

    def inside(session_id):
        if session_id not in by_id:
            return False
        if session_id in decided:
            return decided[session_id]
        decided[session_id] = False  # parent cycles without evidence remain outside
        row = by_id[session_id]
        cwd = row['cwd']
        if isinstance(cwd, str) and cwd.strip():
            decided[session_id] = _hermes_cwd_inside(vault_info, cwd)
        elif isinstance(session_id, str) and hashlib.sha256(
                session_id.encode('utf-8', errors='surrogatepass')).hexdigest() in served:
            decided[session_id] = True
        elif row['parent_session_id'] is not None:
            decided[session_id] = inside(row['parent_session_id'])
        return decided[session_id]

    return {key for key in by_id if inside(key)}


def analyse_hermes_db(hermes_db, roots, since, names, vault=None):
    db_path = Path(hermes_db)
    try:
        exists = db_path.is_file()
    except OSError:
        exists = False
    if not exists:
        return {'status': 'unsupported', 'schema_version': None, 'reason': 'missing_db'}
    with tempfile.TemporaryDirectory(prefix='beyin-hermes-usage-') as private:
        try:
            conn = _hermes_snapshot(db_path, Path(private))
        except HermesSnapshotTooLarge:
            return {'status': 'skipped', 'schema_version': None, 'reason': 'too_large',
                    'limit_bytes': HERMES_COPY_MAX_BYTES}
        except OSError:
            return {'status': 'unsupported', 'schema_version': None, 'reason': 'unreadable_db'}
        if conn is None:
            return {'status': 'unavailable', 'schema_version': None, 'reason': 'unstable_snapshot'}
        with closing(conn):
            conn.row_factory = sqlite3.Row
            version = None
            try:
                version, reason = _verify_hermes_schema(conn)
                if reason is not None:
                    return {'status': 'unsupported', 'schema_version': version, 'reason': reason}
                scopes = {'main': Scope(), 'subagent': Scope()}
                errors, source_counts = collections.Counter(), collections.Counter()
                outside = 0
                rows = conn.execute('SELECT id, source, parent_session_id, started_at, ended_at, cwd '
                                    'FROM sessions ORDER BY started_at, id').fetchall()
                own = _hermes_in_vault(rows, vault, _hermes_served_keys(vault) if vault is not None else set())
                for srow in rows:
                    if since is not None:
                        ts = srow['ended_at'] if srow['ended_at'] is not None else srow['started_at']
                        if not isinstance(ts, (int, float)) or ts < since:
                            continue
                    if srow['id'] not in own:
                        outside += 1
                        continue
                    source = srow['source']
                    source_counts[source if source in HERMES_REPORTED_SOURCES else 'other'] += 1
                    scope_key = 'subagent' if srow['parent_session_id'] is not None else 'main'
                    _analyse_hermes_session(conn, srow, roots, scopes[scope_key], errors)
            except sqlite3.Error:
                return {'status': 'unsupported', 'schema_version': version, 'reason': 'invalid_sqlite'}
            return {
                'status': 'ok',
                'schema_version': version,
                'sessions': source_counts.total(),
                'sessions_outside_vault': outside,
                'sources': dict(sorted(source_counts.items())),
                'skipped': {key: errors[key] for key in ('unrecognized_records', 'unrecognized_contexts',
                                                         'unrecognized_tool_inputs')},
                'main': scope_report(scopes['main'], names),
                'subagent': scope_report(scopes['subagent'], names),
            }


def build(vault, projects_dir=None, days=14, names=False, now=None, hermes_db=None):
    started = time.monotonic()
    roots = Roots(vault)
    folders = [Path(projects_dir)] if projects_dir else project_dirs(vault, claude_projects_root())
    folders = [folder for folder in folders if folder.is_dir()]
    since = None if not days else (now if now is not None else time.time()) - days * 86400
    scopes = {'main': Scope(), 'subagent': Scope()}
    errors = collections.Counter()
    for folder in folders:
        for path, subagent in transcripts(folder, since):
            try:
                analyse(path, roots, scopes['subagent' if subagent else 'main'], errors)
            except OSError:
                errors['unreadable_transcripts'] += 1
    report = {
        'schema': 1,
        'window_days': days or None,
        'project_folders': len(folders),
        'skipped': {key: errors[key] for key in ('malformed_lines', 'unrecognized_records', 'unrecognized_contexts',
                                                 'unrecognized_tool_inputs', 'other_hook_contexts', 'unreadable_transcripts')},
        'main': scope_report(scopes['main'], names),
        'subagent': scope_report(scopes['subagent'], names),
        'elapsed_seconds': round(time.monotonic() - started, 3),
    }
    if hermes_db is not None:
        report['hermes'] = analyse_hermes_db(hermes_db, roots, since, names, vault=vault)
    return report


def percent(value):
    return '-' if value is None else f'%{value * 100:.1f}'.replace('.', ',')


def human(report):
    window = f"son {report['window_days']} gün" if report['window_days'] else 'tüm geçmiş'
    lines = [f"Pencere: {window} | proje klasörü: {report['project_folders']} | süre: {report['elapsed_seconds']} sn",
             'Atlanan: ' + ', '.join(f'{k}={v}' for k, v in report['skipped'].items())]

    def table_row(label, data):
        return (f"  {label:<40} {data['suggested']:>7} {data['opened_read_grep']:>7} {percent(data['rate_read_grep']):>7}"
                f" {data['opened_with_shell']:>7} {percent(data['rate_with_shell']):>7}"
                f" {data['attempted_note_read']:>9} {percent(data['rate_note_read_attempt']):>7}")

    for name in ('main', 'subagent'):
        scope = report[name]
        lines += ['', f"[{'Ana oturumlar' if name == 'main' else 'Alt ajanlar'}] transkript {scope['transcripts']}, "
                      f"V3 bağlamlı {scope['transcripts_with_v3_context']}",
                  '  Bağlam: ' + ', '.join(f'{k}={v}' for k, v in scope['contexts'].items()),
                  f"  {'satır':<40} {'öneri':>7} {'Read':>7} {'oran':>7} {'+kabuk':>7} {'oran':>7} {'note-read':>9} {'oran':>7}",
                  table_row('sıralı kaynaklar (toplam)', scope['ranked']['all'])]
        lines += [table_row('  tür ' + event, data) for event, data in scope['ranked']['by_event'].items()]
        lines += [table_row('  sıra ' + rank, data) for rank, data in scope['ranked']['by_rank'].items()]
        for detail, label in (('full', 'tam basılan'), ('clipped', 'kırpılan')):
            lines += [table_row(f'companion {label}' + ('' if key == 'all' else ' ' + key), data)
                      for key, data in scope['companion'][detail].items()]
        lines += [table_row('bilgi haritası (index)', scope['knowledge_map']),
                  table_row('son receipt', scope['latest_receipt']),
                  table_row('sentetik turlar (ayrı)', scope['synthetic_turns'])]
        rev = scope['unsuggested_opened']
        lines.append(f"  Önerilmeden açılan notlar: Read/Grep {rev['read_grep']['opens']} açılış / "
                     f"{rev['read_grep']['distinct_notes']} not; kabuk dahil {rev['with_shell']['opens']} / "
                     f"{rev['with_shell']['distinct_notes']}")
        lines.append(f"  note-read girişimi (başarı doğrulanmadı): {scope['note_read_attempts']}")
        lines.append(f"  Kabuk komutu {scope['shell_commands']}, yazma sayılıp dışarıda bırakılan "
                     f"{scope['shell_commands_write_excluded']}")
        for item in scope.get('names', {}).get('suggested', []):
            lines.append(f"    öneri {item['source']}: {item['suggested']} / Read {item['opened_read_grep']} / "
                         f"kabuk {item['opened_with_shell']} / note-read girişimi {item['attempted_note_read']}")
        for item in scope.get('names', {}).get('unsuggested_opened', []):
            lines.append(f"    önerilmeden {item['source']}: Read {item['opens_read_grep']} / kabuk {item['opens_with_shell']}")
    if 'hermes' in report:
        hermes = report['hermes']
        lines.append('')
        if hermes.get('status') != 'ok':
            label = {'skipped': 'atlandı', 'unavailable': 'okunamadı'}.get(hermes.get('status'), 'desteklenmiyor')
            lines.append(f"[Hermes Agent] durum: {label} ({hermes.get('reason', 'unknown')})")
        else:
            sources = ', '.join(f'{k}={v}' for k, v in hermes.get('sources', {}).items()) or 'yok'
            lines.append(f"[Hermes Agent] şema v{hermes['schema_version']} | oturum {hermes['sessions']} ({sources})")
            lines.append('  Atlanan: ' + ', '.join(f'{k}={v}' for k, v in hermes['skipped'].items()))
            for name in ('main', 'subagent'):
                scope = hermes[name]
                lines.append(f"  [{'Ana oturumlar' if name == 'main' else 'Alt ajanlar'}] oturum {scope['transcripts']}, "
                             f"V3 bağlamlı {scope['transcripts_with_v3_context']}")
                lines.append(table_row('  sıralı kaynaklar (toplam)', scope['ranked']['all']))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--vault', type=Path, default=Path.cwd(), help='vault root the Claude Code sessions ran in (default: cwd)')
    parser.add_argument('--projects-dir', type=Path,
                        help="this vault's transcript folder, instead of the one derived from --vault")
    parser.add_argument('--hermes-db', type=Path, default=None,
                        help='optional path to Hermes Agent v0.23.5 state.db (read-only)')
    parser.add_argument('--days', type=int, default=14, help='only transcripts modified in the last N days (0: all)')
    parser.add_argument('--names', action='store_true', help='also list note paths (private; off by default)')
    parser.add_argument('--human', action='store_true', help='readable table instead of JSON')
    args = parser.parse_args(argv)
    if args.days < 0:
        parser.error('--days must be >= 0')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    report = build(args.vault, args.projects_dir, args.days, args.names, hermes_db=args.hermes_db)
    print(human(report) if args.human else json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
