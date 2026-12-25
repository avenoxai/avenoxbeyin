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
    """The hook's classifier, independent of this machine's BEYIN_V3_FILTER_HARNESS_TURNS opt-out:
    the report counts what a turn was, not whether retrieval was filtered for it."""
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
    """(path, is_subagent) for main transcripts and <session>/subagents/*.jsonl, newest window only."""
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
        drive = re.match(r'^[A-Za-z]:', path)
        head, rest = (path[:2], path[2:]) if drive else ('', path)
        return head + posixpath.normpath(rest)

    def relative(self, path, cwd, *, strict_posix=False):
        if not isinstance(path, str) or not path.strip():
            return None
        path = self.absolute(path, cwd)
        for root in self.roots:
            if len(path) <= len(root) + 1 or path[len(root)] != '/':
                continue
            prefix = path[:len(root)]
            if strict_posix and not re.match(r'^[A-Za-z]:/', root):
                matches = prefix == root
            else:
                matches = prefix.casefold() == root.casefold()
            if matches:
                return path[len(root) + 1:]
        return None


def clean_source(source):
    source = slash(source).strip()
    while source.startswith('./'):
        source = source[2:]
    return source


def is_note(relative):
    return relative.lower().endswith('.md') and not any(part.startswith('.') for part in relative.split('/'))


def parse_context(text):
    """Return injected items [(kind, source, detail)] or None when the V3 marker is not parseable.

    kind: ranked (detail=rank), companion (detail='full'|'clipped'), map, receipt.
    """
    start = text.find(JSON_MARKER)
    if start >= 0:
        try:
            data, end = json.JSONDecoder().raw_decode(text, start + len(JSON_MARKER))
        except ValueError:
            return None
        records = data.get('records') if isinstance(data, dict) else None
        if not isinstance(records, list):
            return None
        items, seen = [], set()
        for record in records:
            source = record.get('source') if isinstance(record, dict) else None
            if not isinstance(source, str) or not source.strip():
                return None
            source = clean_source(source)
            if source not in seen:
                seen.add(source)
                items.append(('ranked', source, len(seen)))
        receipt = RECEIPT.search(text, end)
        if receipt:
            items.append(('receipt', clean_source(receipt.group(1)), None))
        return items
    start = text.find(MARKER)
    if start < 0:
        return None
    body = text[start:]
    if 'companion protocol' not in body[:200]:
        return None
    # The receipt is appended last; a note quoting the hook's own wording must not end the sections early.
    receipt = None
    for receipt in RECEIPT.finditer(body):
        pass
    end = receipt.start() if receipt else len(body)
    # Only the hook's own section labels are boundaries; a bracketed line inside a note is body text.
    labels = [m for m in LABEL.finditer(body, 0, end) if m.group(1).startswith(('Related source: ', 'Knowledge map: '))
              or posixpath.basename(slash(m.group(1))) in COMPANION_NAMES]
    items, rank, seen = [], 0, set()
    for i, label in enumerate(labels):
        name = label.group(1)
        section = body[label.end():labels[i + 1].start() if i + 1 < len(labels) else end]
        if name.startswith('Related source: '):
            source = clean_source(name[len('Related source: '):])
            if source not in seen:
                seen.add(source)
                rank += 1
                items.append(('ranked', source, rank))
        elif name.startswith('Knowledge map: '):
            items.append(('map', clean_source(name[len('Knowledge map: '):]), None))
        else:
            items.append(('companion', clean_source(name), 'clipped' if TRUNCATED in section else 'full'))
    if receipt:
        items.append(('receipt', clean_source(receipt.group(1)), None))
    return items


def shell_paths(command, powershell=False):
    """Path-like .md tokens of a shell command (globs and URLs skipped)."""
    try:
        lexer = shlex.shlex(command, posix=not powershell, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
        if powershell:
            tokens = [t[1:-1] if len(t) > 1 and t[0] == t[-1] and t[0] in '"\'' else t for t in tokens]
    except ValueError:
        tokens = re.split(r'[\s;|&()<>]+', command)
    found = []
    for token in tokens:
        for part in token.split('='):
            part = part.strip('\'"`,;')
            if (part.lower().endswith('.md') and '://' not in part and not any(c in part for c in '*?[{$')):
                found.append(part)
    return found


def note_read_source(command, roots, cwd, powershell=False):
    """Recognize a single literal invocation of this vault's CLI, not its outcome."""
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
    # note-read takes a vault-relative POSIX path, independent of the shell cwd.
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


def _record_context_items(items, event, prompt, position, scope, injections, injected, seen_prompt_sources=None):
    synthetic = False
    if event == 'UserPromptSubmit':
        if prompt is None:
            scope.counts['contexts_without_prompt'] += 1
        synthetic = prompt is not None and synthetic_turn(prompt)
    elif event == 'SessionStart' and seen_prompt_sources is not None:
        seen_prompt_sources.clear()
    label = 'UserPromptSubmit_synthetic' if synthetic else event
    scope.counts['contexts_' + label] += 1
    if not any(item[0] == 'ranked' for item in items):
        scope.counts['contexts_without_ranked_sources_' + label] += 1
    for item_kind, source, detail in items:
        injected.add(source)
        if synthetic:
            keys = ['synthetic_turns']
        elif item_kind == 'ranked':
            keys = ['ranked', 'ranked.' + event, 'ranked.rank_' + (str(detail) if detail <= 3 else '4+')]
            if event == 'UserPromptSubmit' and seen_prompt_sources is not None:
                scope.counts['repeated_suggested'] += 1
                if source in seen_prompt_sources:
                    scope.counts['repeated_hits'] += 1
                else:
                    seen_prompt_sources.add(source)
        elif item_kind == 'companion':
            name = posixpath.basename(source)
            keys = ['companion.' + detail, f'companion.{detail}.{name}']
        else:
            keys = [{'map': 'knowledge_map', 'receipt': 'latest_receipt'}[item_kind]]
        injections.append((position, keys, source))


def _record_shell_command(command, roots, cwd, powershell, position, scope, last_note_read, injected):
    scope.counts['shell_commands'] += 1
    attempted = note_read_source(command, roots, cwd, powershell=powershell)
    if attempted is not None:
        last_note_read[attempted] = position
        scope.counts['note_read_attempts'] += 1
        return None
    if WRITE.search(command):
        scope.counts['shell_commands_write_excluded'] += 1
        return None
    opened = set()
    moves = CHANGES_DIR.search(command) is not None
    for token in shell_paths(command, powershell=powershell):
        relative = roots.relative(token, cwd)
        tail = clean_source(token)
        # Inside the vault, or after a cd in the same command, a file may be named by its tail
        # only: match sources injected so far by whole path components, and then do not also
        # count the cwd-joined guess. An absolute path names exactly one file.
        matches = set() if ABSOLUTE.match(tail) or (relative is None and not moves) else \
            {s for s in injected if s == tail or s.endswith('/' + tail)}
        if relative is not None and (relative in injected or not matches):
            opened.add(relative)
        opened |= matches
    return opened


def _record_opened(opened, bounds, position, has_context, injected, last, scope):
    for relative in opened:
        for bound in bounds:
            last[bound][relative] = position
        if is_note(relative):
            for bound in bounds:
                scope.note_opens[bound] += 1
            if has_context and relative not in injected:
                for bound in bounds:
                    scope.unsuggested[bound][relative] += 1


def _finalize_injections(injections, last, last_note_read, scope):
    for position, keys, source in injections:
        strict = last['read_grep'].get(source, 0) > position
        broad = last['with_shell'].get(source, 0) > position
        for target in [scope.rows[key] for key in keys] + [scope.names[source]]:
            target['suggested'] += 1
            target['opened_read_grep'] += strict
            target['opened_with_shell'] += broad
            target['attempted_note_read'] += last_note_read.get(source, 0) > position


def analyse(path, roots, scope, errors):
    """Stream one transcript; update scope counters in place."""
    injections = []  # (position, row keys, source)
    last = {'read_grep': {}, 'with_shell': {}}  # source -> last open position
    last_note_read = {}
    injected = set()
    seen_prompt_sources = set()
    has_context = False
    prompt = None
    position = 0
    scope.counts['transcripts'] += 1
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            position += 1
            if not ('hook_additional_context' in line or 'tool_use' in line or '"user"' in line or 'compact_boundary' in line):
                continue
            try:
                record = json.loads(line)
            except ValueError:
                errors['malformed_lines'] += 1
                continue
            if not isinstance(record, dict):
                errors['unrecognized_records'] += 1
                continue
            kind = record.get('type')
            if kind == 'system' and record.get('subtype') == 'compact_boundary':
                seen_prompt_sources.clear()
                continue
            cwd = record.get('cwd') if isinstance(record.get('cwd'), str) else None
            attachment = record.get('attachment')
            if isinstance(attachment, dict) and attachment.get('type') == 'hook_additional_context':
                content = attachment.get('content')
                texts = [content] if isinstance(content, str) else content if isinstance(content, list) else None
                if texts is None or not all(isinstance(t, str) for t in texts):
                    errors['unrecognized_contexts'] += 1
                    continue
                event = attachment.get('hookEvent')
                for text in texts:
                    if MARKER not in text:
                        errors['other_hook_contexts'] += 1
                        continue
                    items = parse_context(text)
                    if items is None or event not in EVENTS:
                        errors['unrecognized_contexts'] += 1
                        continue
                    has_context = True
                    _record_context_items(items, event, prompt, position, scope, injections, injected,
                                          seen_prompt_sources)
                continue
            if kind == 'user':
                if record.get('isCompactSummary') is True:
                    seen_prompt_sources.clear()
                message = record.get('message')
                content = message.get('content') if isinstance(message, dict) else None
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
            message = record.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            if not isinstance(content, list):
                errors['unrecognized_records'] += 1
                continue
            for block in content:
                if not isinstance(block, dict) or block.get('type') != 'tool_use':
                    continue
                name, data = block.get('name'), block.get('input')
                if name not in READ_TOOLS + SHELL_TOOLS:
                    continue
                if not isinstance(data, dict):
                    errors['unrecognized_tool_inputs'] += 1
                    continue
                opened = set()
                if name in READ_TOOLS:
                    relative = roots.relative(data.get('file_path') if name == 'Read' else data.get('path'), cwd)
                    if relative is not None and (name == 'Read' or relative.lower().endswith('.md')):
                        opened.add(relative)
                    bounds = ('read_grep', 'with_shell')
                else:
                    command = data.get('command')
                    if not isinstance(command, str):
                        errors['unrecognized_tool_inputs'] += 1
                        continue
                    shell_opened = _record_shell_command(command, roots, cwd, name == 'PowerShell',
                                                         position, scope, last_note_read, injected)
                    if shell_opened is None:
                        continue
                    opened |= shell_opened
                    bounds = ('with_shell',)
                _record_opened(opened, bounds, position, has_context, injected, last, scope)
    if has_context:
        scope.counts['transcripts_with_v3_context'] += 1
    _finalize_injections(injections, last, last_note_read, scope)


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
        companion[detail] = {'all': pick('companion.' + detail)}
        for name in COMPANION_NAMES:
            if f'companion.{detail}.{name}' in rows:
                companion[detail][name] = pick(f'companion.{detail}.{name}')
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
        'repeated_sources': {'suggested': scope.counts['repeated_suggested'],
                             'repeated': scope.counts['repeated_hits'],
                             'rate_repeated': rate(scope.counts['repeated_hits'], scope.counts['repeated_suggested'])},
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
    """Decode a Hermes messages.content / api_content column to plain text."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    if raw.startswith(HERMES_CONTENT_JSON_PREFIX):
        try:
            parsed = json.loads(raw[len(HERMES_CONTENT_JSON_PREFIX):])
        except ValueError:
            return raw
        if isinstance(parsed, list):
            parts = [item.get('text') for item in parsed
                     if isinstance(item, dict) and item.get('type') == 'text' and isinstance(item.get('text'), str)]
            return '\n\n'.join(parts)
        return raw
    return raw


def _verify_hermes_schema(conn):
    """Verify the pinned Hermes v0.23.5 SQLite schema without writing anything."""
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
    injections = []
    last = {'read_grep': {}, 'with_shell': {}}
    last_note_read = {}
    injected = set()
    seen_prompt_sources = set()
    prev_compacted = False
    has_context = False
    position = 0
    scope.counts['transcripts'] += 1
    rows = conn.execute(
        'SELECT id, role, content, tool_calls, timestamp, active, compacted, api_content '
        'FROM messages WHERE session_id = ? AND (active = 1 OR compacted = 1) ORDER BY id',
        (session_id,),
    )
    for row in rows:
        position += 1
        is_compacted = bool(row['compacted'])
        if prev_compacted and not is_compacted:
            seen_prompt_sources.clear()
        prev_compacted = is_compacted
        role = row['role']
        if role not in HERMES_KNOWN_ROLES:
            errors['unrecognized_records'] += 1
            continue
        if role == 'user':
            api_text = _decode_hermes_content(row['api_content'])
            content_text = _decode_hermes_content(row['content'])
            text = api_text if (api_text and MARKER in api_text) else content_text
            if not text or MARKER not in text:
                continue
            items = parse_context(text)
            if items is None:
                errors['unrecognized_contexts'] += 1
                continue
            has_context = True
            start = text.find(MARKER)
            event = 'SessionStart' if 'companion protocol' in text[start:start + 200] else 'UserPromptSubmit'
            prompt = {'prompt': content_text} if content_text is not None else None
            _record_context_items(items, event, prompt, position, scope, injections, injected, seen_prompt_sources)
            continue
        if role != 'assistant' or not row['tool_calls']:
            continue
        try:
            tool_calls = json.loads(row['tool_calls']) if isinstance(row['tool_calls'], str) else row['tool_calls']
        except ValueError:
            errors['unrecognized_tool_inputs'] += 1
            continue
        if not isinstance(tool_calls, list):
            errors['unrecognized_tool_inputs'] += 1
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                errors['unrecognized_tool_inputs'] += 1
                continue
            fn = tc.get('function')
            if not isinstance(fn, dict) or not isinstance(fn.get('name'), str):
                errors['unrecognized_tool_inputs'] += 1
                continue
            name = fn['name']
            if name not in ('read_file', 'search_files', 'terminal'):
                continue
            raw_args = fn.get('arguments')
            if isinstance(raw_args, str):
                try:
                    data = json.loads(raw_args)
                except ValueError:
                    errors['unrecognized_tool_inputs'] += 1
                    continue
            else:
                data = raw_args
            if not isinstance(data, dict):
                errors['unrecognized_tool_inputs'] += 1
                continue
            opened = set()
            if name in ('read_file', 'search_files'):
                relative = roots.relative(data.get('path'), cwd)
                if relative is not None and (name == 'read_file' or relative.lower().endswith('.md')):
                    opened.add(relative)
                bounds = ('read_grep', 'with_shell')
            else:
                command = data.get('command')
                if not isinstance(command, str):
                    errors['unrecognized_tool_inputs'] += 1
                    continue
                workdir = data.get('workdir')
                cmd_cwd = workdir if isinstance(workdir, str) and workdir.strip() else cwd
                shell_opened = _record_shell_command(command, roots, cmd_cwd, False,
                                                      position, scope, last_note_read, injected)
                if shell_opened is None:
                    continue
                opened |= shell_opened
                bounds = ('with_shell',)
            _record_opened(opened, bounds, position, has_context, injected, last, scope)
    if has_context:
        scope.counts['transcripts_with_v3_context'] += 1
    _finalize_injections(injections, last, last_note_read, scope)


# The copy of state.db and its -wal together: larger databases are skipped, not copied.
HERMES_COPY_MAX_BYTES = 1 << 30
# A copy taken while Hermes wrote is discarded; after this many attempts the source is unavailable.
HERMES_SNAPSHOT_ATTEMPTS = 3


class HermesSnapshotTooLarge(Exception):
    pass


class HermesSnapshotUnstable(Exception):
    pass


def _hermes_mark(path):
    """Identity, size, mtime and header bytes of one file, or None when it does not exist."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OSError('not a regular file')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with open(os.open(path, flags), 'rb') as stream:
        header = stream.read(100)  # the database header, or the WAL header and first frame header
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, header


def _hermes_copy_once(db_path, copied):
    sources = [(Path(str(db_path) + suffix), Path(str(copied) + suffix)) for suffix in ('-wal', '')]
    budget = HERMES_COPY_MAX_BYTES
    for source, target in sources:
        if target.exists():
            target.unlink()
        try:
            info = os.lstat(source)
        except FileNotFoundError:
            if source.name.endswith('-wal'):
                continue
            raise
        if not stat.S_ISREG(info.st_mode):
            raise OSError('not a regular file')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with open(os.open(source, flags), 'rb') as stream, open(target, 'xb') as out:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError('not a regular file')
            while chunk := stream.read(1 << 20):
                budget -= len(chunk)
                if budget < 0:
                    raise HermesSnapshotTooLarge()
                out.write(chunk)


def _hermes_snapshot(db_path, directory):
    """Copy state.db (and its -wal) into a private folder; never open the original with SQLite.

    Even `mode=ro` makes SQLite create -wal and -shm beside a WAL database, and a reader of
    the live file shares its locks. A copy is kept only when neither file changed while it
    was taken (device, inode, size, mtime and header bytes before and after) and the copy
    passes SQLite's quick_check: a commit plus a checkpoint between the two copies otherwise
    leaves a torn database. A changed copy is retried, then reported unavailable. This runs
    in its own process: a raw read of the file there never touches the locks Hermes holds.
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
        try:
            check = sqlite3.connect(f'{copied.resolve().as_uri()}?mode=ro', uri=True, timeout=1.0)
            try:
                ok = check.execute('PRAGMA quick_check').fetchone() == ('ok',)
            finally:
                check.close()
        except sqlite3.Error:
            ok = False
        if ok:
            return copied
    raise HermesSnapshotUnstable()


# Hermes platform names a report may show; any other sessions.source value is counted as 'other'.
HERMES_REPORTED_SOURCES = frozenset({'cli', 'tui', 'gui', 'desktop', 'acp', 'cron', 'local', 'oneshot', 'tool',
                                     'telegram', 'discord', 'slack', 'whatsapp', 'signal', 'matrix', 'email',
                                     'sms', 'mattermost', 'homeassistant', 'dingtalk', 'feishu', 'wecom',
                                     'bluebubbles', 'qqbot', 'yuanbao', 'relay', 'webhook', 'api_server'})


def _hermes_served_keys(vault):
    """Session keys (sha256 of the Hermes session id) this vault's Beyin plugin served.

    The plugin records them in the vault's state (hermes-turns.json, last 7 days, at most
    200 sessions). The state is resolved as beyin.py resolves it. Read only.
    """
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
    """True only for an absolute cwd that exists here and whose canonical path is the vault or
    lies under it. Compared by file identity, not by spelling: case never conflates two POSIX
    folders, a case-insensitive volume still matches, and a symlink out of the vault is out."""
    if vault_info is None or not isinstance(cwd, str) or '\0' in cwd:
        return False
    path = Path(cwd)
    if not path.is_absolute():
        return False  # A relative cwd names no folder on its own.
    try:
        real = path.resolve(strict=True)
        for candidate in (real, *real.parents):
            if os.path.samestat(os.stat(candidate), vault_info):
                return True
    except (OSError, RuntimeError, ValueError):
        return False
    return False


def _hermes_in_vault(rows, vault, served):
    """Session ids of this vault. Precedence, first match decides:

    1. a recorded cwd: inside the vault (canonical containment) or not;
    2. no cwd, and this vault's Beyin plugin served the session (a gateway chat, which
       Hermes v0.23.5 stores without cwd): inside;
    3. no own evidence: the parent session's membership (a subagent of a served chat);
    4. otherwise outside.
    A session's own cwd is the strongest fact: a subagent started in another vault's
    folder works there, whatever its parent was.
    """
    try:
        vault_info = os.stat(Path(vault).resolve(strict=True)) if vault is not None else None
    except (OSError, RuntimeError, ValueError):
        vault_info = None
    by_id = {row['id']: row for row in rows}
    decided = {}

    def inside(session_id, seen=()):
        if session_id in decided:
            return decided[session_id]
        row = by_id.get(session_id)
        if row is None or session_id in seen:
            return False
        cwd = row['cwd']
        if isinstance(cwd, str) and cwd.strip():
            result = _hermes_cwd_inside(vault_info, cwd)
        elif isinstance(session_id, str) and hashlib.sha256(
                session_id.encode('utf-8', errors='surrogatepass')).hexdigest() in served:
            result = True
        elif row['parent_session_id'] is not None:
            result = inside(row['parent_session_id'], (*seen, session_id))
        else:
            result = False
        decided[session_id] = result
        return result

    return {row['id'] for row in rows if inside(row['id'])}


def analyse_hermes_db(hermes_db, roots, since, names, vault=None):
    """Read a private copy of a Hermes Agent v0.23.5 state.db; only this vault's sessions count."""
    db_path = Path(hermes_db)
    try:
        exists = db_path.is_file()
    except OSError:
        exists = False
    if not exists:
        return {'status': 'unsupported', 'schema_version': None, 'reason': 'missing_db'}
    with tempfile.TemporaryDirectory(prefix='beyin-hermes-usage-') as private:
        try:
            copied = _hermes_snapshot(db_path, Path(private))
        except HermesSnapshotTooLarge:
            return {'status': 'skipped', 'schema_version': None, 'reason': 'too_large',
                    'limit_bytes': HERMES_COPY_MAX_BYTES}
        except HermesSnapshotUnstable:
            return {'status': 'unavailable', 'schema_version': None, 'reason': 'unstable_snapshot'}
        except OSError:
            return {'status': 'unsupported', 'schema_version': None, 'reason': 'unreadable_db'}
        try:
            conn = sqlite3.connect(f'{copied.resolve().as_uri()}?mode=ro', uri=True, timeout=1.0)
        except sqlite3.Error:
            return {'status': 'unsupported', 'schema_version': None, 'reason': 'unreadable_db'}
        conn.row_factory = sqlite3.Row
        try:
            try:
                version, reason = _verify_hermes_schema(conn)
            except sqlite3.Error:
                return {'status': 'unsupported', 'schema_version': None, 'reason': 'invalid_sqlite'}
            if reason is not None:
                return {'status': 'unsupported', 'schema_version': version, 'reason': reason}
            scopes = {'main': Scope(), 'subagent': Scope()}
            errors = collections.Counter()
            source_counts = collections.Counter()
            sessions_total = outside = 0
            try:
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
                    sessions_total += 1
                    source = srow['source']
                    source_counts[source if source in HERMES_REPORTED_SOURCES else 'other'] += 1
                    scope_key = 'subagent' if srow['parent_session_id'] is not None else 'main'
                    _analyse_hermes_session(conn, srow, roots, scopes[scope_key], errors)
            except sqlite3.Error:
                return {'status': 'unsupported', 'schema_version': version, 'reason': 'invalid_sqlite'}
            return {
                'status': 'ok',
                'schema_version': version,
                'sessions': sessions_total,
                'sessions_outside_vault': outside,
                'sources': dict(sorted(source_counts.items())),
                'skipped': {key: errors[key] for key in ('unrecognized_records', 'unrecognized_contexts',
                                                         'unrecognized_tool_inputs')},
                'main': scope_report(scopes['main'], names),
                'subagent': scope_report(scopes['subagent'], names),
            }
        finally:
            conn.close()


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
        rep = scope['repeated_sources']
        lines.append(f"  Oturum içi tekrar (mesaj başı kaynaklar): {rep['repeated']} / {rep['suggested']} "
                     f"({percent(rep['rate_repeated'])})")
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
                rep = scope['repeated_sources']
                lines.append(f"    Oturum içi tekrar (mesaj başı kaynaklar): {rep['repeated']} / {rep['suggested']} "
                             f"({percent(rep['rate_repeated'])})")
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
