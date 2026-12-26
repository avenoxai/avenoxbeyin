#!/usr/bin/env python3
"""Explicitly scoped global lifecycle bridge with opt-in global hook management."""
import sys
if __name__ == '__main__' and sys.path and not getattr(sys.flags, 'safe_path', False):
    # Python put this script's folder first on sys.path. It sits in the vault, where a stray
    # json.py or msvcrt.py must not replace the standard library: the import guard makes the
    # folder serve only Beyin's own modules. The guard is read from this folder by path, so a
    # copy elsewhere on sys.path cannot stand in for it. Guarded, the folder stays first and this
    # vault's runtime wins over a Beyin copy on PYTHONPATH; without the guard it goes last.
    def _guarded(folder):
        guard = type(sys)('beyin_v3_import_guard')
        guard.__file__ = __import__('os').path.join(folder, 'beyin_v3_import_guard.py')
        with open(guard.__file__, 'rb') as source:  # no bytecode cache in the vault
            exec(compile(source.read(), guard.__file__, 'exec', dont_inherit=True), guard.__dict__)
        if guard.protect(folder) is not True:
            return False
        sys.modules['beyin_v3_import_guard'] = guard
        return True
    _folder = sys.path.pop(0)
    try:
        _first = _guarded(_folder)
    except Exception:  # run alone, outside the installed folder, or a folder from before the guard
        _first = False
    if _first:
        sys.path.insert(0, _folder)
    else:
        sys.path.append(_folder)
    del _guarded, _folder, _first
import base64
import contextlib
import glob
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import time
import unicodedata
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

try:
    from beyin_v3_files import about, explain, remove_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from contextlib import nullcontext as about

    def explain(_exc):
        return {}

    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

sys.dont_write_bytecode = True

EVENTS = ('SessionStart', 'Stop', 'PreCompact', 'SessionEnd')
# Edit observation for the Stop receipt reminder (#500). It is not an --event choice: the
# installed command line stays the one older bridges parse, and they answer {} for this event.
EDIT_EVENT = 'PostToolUse'
EDIT_MATCHER = 'Edit|Write|apply_patch|MultiEdit|NotebookEdit'
# Installing it defers the receipt and context-fill reminders to the next prompt
# (#1581). Installed only when asked for (--event UserPromptSubmit); the installed command line
# does not name it, so an older bridge still parses that line and answers {} for the event.
NEXT_PROMPT_EVENT = 'UserPromptSubmit'
# Antigravity has no SessionEnd/PreCompact; its conversation start and idle Stop are the boundaries.
# --native-event keeps the two values every bridge since 3.10 parses. SessionStart and PostToolUse
# handlers carry no --native-event: the bridge reads hookEventName, and the 3.17.0 bridge (the one
# tested) answers {} for them, so a rollback to it that leaves them in hooks.json breaks nothing (#903).
ANTIGRAVITY = {'PreInvocation': 'SessionStart', 'Stop': 'Stop'}
ANTIGRAVITY_NATIVE = dict(ANTIGRAVITY, SessionStart='SessionStart', PostToolUse=EDIT_EVENT)
# Mirrors beyin_v3_hook.ANTIGRAVITY_EDIT_MATCHER: the tools whose PostToolUse opens the edit window.
ANTIGRAVITY_EDIT_MATCHER = '^(?:write_file|edit_file|code_action|write_to_file|replace_file_content|multi_replace_file_content)$'


def _prompt_marker(state, payload, suffix):
    """The per-session receipt-reminders file the hook names after the namespaced session (#1581)."""
    digest = hashlib.sha256(payload['session_id'].encode('utf-8')).hexdigest()
    return Path(state) / 'receipt-reminders' / (digest + suffix)


def selected_events(harness, chosen=None):
    """The chosen lifecycle events (default all four), plus NEXT_PROMPT_EVENT only when it was asked for."""
    chosen = list(dict.fromkeys(chosen or EVENTS))
    lifecycle = [event for event in chosen if event != NEXT_PROMPT_EVENT] or list(EVENTS)
    if NEXT_PROMPT_EVENT not in chosen:
        return lifecycle
    if harness != 'claude' or 'Stop' not in lifecycle:
        raise ValueError(f'{NEXT_PROMPT_EVENT} needs --harness claude and the Stop event')
    return lifecycle + [NEXT_PROMPT_EVENT]


def event_arguments(events):
    return [part for event in events if event != NEXT_PROMPT_EVENT for part in ('--event', event)]


def handled_events(harness, events):
    """Selected lifecycle events, plus edit observation whenever Stop can remind (Claude, Codex, Antigravity)."""
    events = list(events)
    if harness in ('claude', 'codex', 'antigravity') and 'Stop' in events:
        events.append(EDIT_EVENT)
    return events


def hook_groups(shell, harness, events):
    """One handler group per handled event; --install and --print-config write the same JSON."""
    groups = {}
    for event in handled_events(harness, events):
        handler = {'type': 'command', 'command': shell,
                   'timeout': 3 if event == 'SessionEnd' else (20 if os.name == 'nt' else 5)}
        if harness == 'codex' and os.name == 'nt':
            handler['commandWindows'] = shell
        groups[event] = ({'matcher': EDIT_MATCHER, 'hooks': [handler]} if event == EDIT_EVENT
                         else {'hooks': [handler]})
    return groups


def antigravity_groups(command, events):
    """The named hook's event lists; --install and --print-config write the same JSON.

    Antigravity's SessionStart runs once per conversation, while PreInvocation's invocationNum
    restarts at 0 on every user message (#903): PreInvocation starts a conversation only when
    no SessionStart did (a client without that event, or a conversation begun before it was
    installed). PostToolUse is grouped under a tool-name matcher, the other events are flat."""
    def handler(argv):
        return {'type': 'command', 'command': shell_command(argv), 'timeout': 20 if os.name == 'nt' else 5}
    groups = {}
    if 'SessionStart' in events:
        groups['SessionStart'] = [handler(command)]
        groups['PreInvocation'] = [handler(command + ['--native-event', 'PreInvocation'])]
    if 'Stop' in events:
        groups['PostToolUse'] = [{'matcher': ANTIGRAVITY_EDIT_MATCHER, 'hooks': [handler(command)]}]
        groups['Stop'] = [handler(command + ['--native-event', 'Stop'])]
    return groups


def working_directory(payload, harness):
    if harness == 'antigravity':
        # Antigravity sends no cwd and runs the hook in the hooks.json folder, so the first
        # workspace is the project: a cwd field or the process directory never stands in for it.
        paths = payload.get('workspacePaths')
        value = paths[0] if isinstance(paths, list) and paths else None
    else:
        value = payload.get('cwd')
        if value is None:
            value = os.environ.get('CLAUDE_PROJECT_DIR') if harness == 'claude' else None
        if value is None:
            try:
                value = os.getcwd()
            except OSError:
                return None
    if not isinstance(value, str) or not value:
        return None
    try:
        path = Path(value)
        return path.resolve(strict=True) if path.is_absolute() else None
    except (RuntimeError, OSError, ValueError):
        # Deleted process directories, invalid paths and symlink loops carry no origin.
        return None


def _held_by(cwd, root):
    """root as cwd spells it when cwd is that folder or lies inside it, else None.

    A root is kept as it was typed at install, the client reports the folder as the disk spells it:
    another letter case or Unicode form of one folder is still that folder (Finder stores decomposed
    names). Only the disk decides that, by a file identity that Kapı trusts too, and only two names
    that read alike are put to it: a volume without one (a network share) reports every folder as the
    same, and a wrong match would open another folder to the bridge. The home folder and those above it
    are never matched this way: an install from before refused_root() may hold one that served nothing.
    """
    if cwd.is_relative_to(root):
        return root

    def key(path):
        return unicodedata.normalize('NFC', str(path)).casefold()
    alike = next((folder for folder in (cwd, *cwd.parents) if key(folder) == key(root)), None)
    if alike is None:
        return None
    from beyin_v3_kapi import fs_id
    identity = fs_id(alike)
    if identity is None or identity != fs_id(root):
        return None
    home = Path.home()
    return None if any(fs_id(folder) == identity for folder in (home, *home.parents)) else alike


def repo_root(cwd, roots):
    """The explicit --project-root that is one verified git repo and owns cwd, else None.

    Claude Code carries `cd`, so a subfolder is the same project as its root. Only a root that is
    itself a git repo counts (a plain folder or a generic container stays split per folder), the
    longest owning root wins, and a nested repo or worktree between cwd and the root keeps its own
    boundary.
    """
    if cwd is None:
        return None
    owners = [held for held in (_held_by(cwd, root) for root in roots) if held is not None]
    if not owners:
        return None
    owner = max(owners, key=lambda root: len(root.parts))
    if cwd == owner:
        return None  # already the root: identity unchanged
    try:
        if not (owner / '.git').exists():
            return None
        folder = cwd
        while folder != owner:
            if (folder / '.git').exists():
                return None
            folder = folder.parent
    except OSError:
        return None
    return owner


def bridge_roots(harness, state, vault, home=None):
    """The --project-root folders of this state's own installed global bridge (read only, never executed)."""
    if harness not in ('claude', 'codex'):
        return []
    try:
        _, settings = _settings_snapshot(global_hook_path(harness, home=home))
        want = (Path(state).resolve(), Path(vault).resolve())
        events = settings.get('hooks', {})
        roots = []
        for groups in events.values() if isinstance(events, dict) else ():
            for group in groups if isinstance(groups, list) else ():
                handlers = group.get('hooks', [group]) if isinstance(group, dict) else ()
                for handler in handlers if isinstance(handlers, list) else ():
                    if not isinstance(handler, dict):
                        continue
                    for field in ('command', 'commandWindows'):
                        command = handler.get(field)
                        if not isinstance(command, str) or 'beyin_v3_bridge.py' not in _decoded_command(command):
                            continue
                        arguments = hook_arguments(command)
                        if _owner_binding(arguments) != want:
                            continue
                        for index, value in enumerate(arguments[:-1]):
                            if value == '--project-root':
                                path = Path(arguments[index + 1])
                                if path.is_absolute() and path.is_dir():
                                    roots.append(path.resolve())
        return list(dict.fromkeys(roots))
    except (OSError, ValueError, RuntimeError):
        return []


def origin(payload, harness, vault=None):
    cwd = working_directory(payload, harness)
    if cwd is None:
        return {}
    name = None
    if vault is not None:
        from beyin_v3_projects import resolve_active_project
        name = resolve_active_project(vault, cwd)
    if not name:
        # Composed first, as Kapı names a folder: a separate mark is not alphanumeric and would be dropped.
        name = ''.join(c for c in unicodedata.normalize('NFC', cwd.name) if c.isalnum() or c in ' ._-')[:80] or 'project'
    return dict(project=name, project_id=hashlib.sha256(str(cwd).encode()).hexdigest()[:24])


def project_context_settings(state):
    """(enabled, valid). Missing file: off and valid. A damaged or redirected file reads as off and invalid."""
    path = Path(state) / 'project-context.json'
    if not path.is_file() or path.is_symlink():
        return False, not os.path.lexists(path)
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (ValueError, OSError):
        return False, False
    enabled = data.get('enabled') if isinstance(data, dict) else None
    return enabled is True, type(enabled) is bool


def read_project_context(state):
    """Machine-local opt-in (default off); outside the vault so rollback never sees a new preference key."""
    return project_context_settings(state)[0]


def save_project_context(state, enabled):
    """Save machine-local project-context setting atomically."""
    path = Path(state) / 'project-context.json'
    from beyin_v3_sync import atomic
    atomic(path, json.dumps({'schema': 1, 'enabled': bool(enabled)}))
    return bool(enabled)


def _visible(record):
    """The default internal audience gate shared with retrieval (_eligible)."""
    from beyin_v3 import _rejected_inference, _untrusted, effective_visibility
    return (effective_visibility(record) in ('public', 'internal') and not _untrusted(record)
            and not _rejected_inference(record))


def _fresh(vault, record, check_link=None):
    """Indexed source still exists inside the vault and matches the indexed hash.

    check_link is MemoryStore._link_check(): a note moved into a private or excluded folder can
    leave a link at its old path, with the indexed path and bytes unchanged until the next sync.
    """
    from beyin_v3_hygiene import sensitive_source
    if sensitive_source(record.get('source')):
        return False
    try:
        if check_link is not None:
            check_link(record['source'])
        target = (vault / record['source']).resolve()
        from beyin_v3 import inside_nested_checkout
        return (target.is_relative_to(vault) and not inside_nested_checkout(vault, target) and target.is_file() and
                hashlib.sha256(target.read_bytes()).hexdigest() == record.get('source_sha256'))
    except (KeyError, TypeError, ValueError, OSError):
        return False


def _one_line(value, limit):
    text = ' '.join(str(value or '').split())
    if len(text) <= limit:
        return text
    if limit < 20:
        return ''
    cut = text[:limit - 3]
    return (cut.rsplit(' ', 1)[0] if ' ' in cut else cut) + '...'


def review_notice(vault, state):
    """Return only a bounded, source-independent due-review summary for SessionStart."""
    try:
        from beyin_v3 import MemoryStore
        from beyin_v3_projections import review_health
        review = review_health(MemoryStore(state, vault, read_only=True, busy_timeout=0.5), source_verified=True)
        due = review.get('due') or []
        if review.get('due_count') and due:
            oldest = min(item['review_at'] for item in due if item.get('review_at'))
            return f'Due reviews: {review["due_count"]}; oldest {oldest}.\n'
    except Exception:
        pass
    return ''


def project_context(vault, state, project_id, project_name, budget=1200, today_iso=None, other_count=True, tasks=True):
    """Scoped, read-only project block for an opted-in external SessionStart.

    - Latest receipt of this project_id (receipt_checkpoints session match) by created_at;
      skipped when its source file is gone or it or any ref is private/untrusted. The gate is
      beyin_v3_projections.current_receipt, shared with the vault SessionStart hook.
    - Due tasks (due_at <= local today, an open status word) of this project, after the retrieval
      visibility/trust, supersession and source-freshness gates; sorted by due date, title.
    - Other due tasks: count only, never titles; none at all with other_count=False (a linked folder).
    - Whole lines only, within budget; no model call, no write.
    """
    if budget < 80 or not project_id:
        return ''
    import sqlite3
    from datetime import date
    from beyin_v3_kapi import _name_key
    import beyin_v3_projections as projections
    vault = Path(vault).resolve()
    today = str(today_iso or date.today().isoformat())[:10]
    database = Path(state) / 'memory.sqlite3'
    if database.is_symlink() or not database.is_file():
        return ''
    # Short read-only timeout: a busy worker must not push SessionStart past the host limit.
    db = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)
    try:
        db.execute('PRAGMA query_only=ON')
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        summary = ''
        if {'receipt_checkpoints', 'receipts'} <= tables:
            cols = {row[1] for row in db.execute('PRAGMA table_info(receipt_checkpoints)')}
            sessions = ({row[0] for row in db.execute('SELECT session FROM receipt_checkpoints WHERE project_id=?', (project_id,))}
                        if 'project_id' in cols else set())
            found = (projections.current_receipt(db, vault, state, sessions)
                     if sessions and hasattr(projections, 'current_receipt') else None)
            if found:
                summary = _one_line(found[1]['summary'], 600)
        current, other_due = [], 0
        wanted = _name_key((project_name or '').strip())
        if tasks and 'records' in tables:
            records = []
            for (payload,) in db.execute('SELECT payload FROM records ORDER BY id'):
                try:
                    record = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    records.append(record)
            from beyin_v3 import MemoryStore, _is_open_task
            # Every trusted record can retire a task, also one this project may not see (#201).
            store = MemoryStore(state, vault, read_only=True, busy_timeout=0.5)
            superseded = store._superseded_ids(records)
            check_link = store._link_check()
            for record in records:
                if not _is_open_task(record) or record.get('id') in superseded or not _visible(record):
                    continue
                try:
                    due = date.fromisoformat(str(record.get('due_at') or '')[:10]).isoformat()
                except ValueError:
                    continue
                if due > today or not _fresh(vault, record, check_link):
                    continue
                # An explicit identity is authoritative, including a mismatch or invalid value.
                # Display-name fallback is only for legacy records without this field.
                if 'project_id' in record:
                    match = isinstance(record['project_id'], str) and record['project_id'] == project_id
                else:
                    match = bool(wanted and _name_key(str(record.get('project') or '').strip()) == wanted)
                if match:
                    title = _one_line(record.get('title'), 160)
                    if title:
                        current.append((due, title, _one_line(record.get('next_action'), 200)))
                elif other_count:
                    other_due += 1
    finally:
        db.close()
    if not summary and not current and not other_due:
        return ''
    header = f'Project context ({project_name}):'
    tail = f'(bu proje disinda {other_due} tarihi gelmis gorev)' if other_due else ''
    room = budget - len(header) - (len(tail) + 1 if tail else 0)
    body = []
    if summary:
        # With due tasks present, continuity gets at most half of the room so tasks are not crowded out.
        clipped = _one_line(summary, min(600, room // 2 if current else room) - len('Son kayit: ') - 1)
        if clipped:
            body.append('Son kayit: ' + clipped)
            room -= len(body[-1]) + 1
    if current:
        heading, note_room = 'Tarihi gelen gorevler:', len('(+999 tarihi gelen gorev sigmadi)') + 1
        room -= len(heading) + 1 + note_room  # heading and a possible omission note are reserved
        task_lines = []
        for due, title, action in sorted(current):
            line = f'- {title}: {action}' if action else f'- {title}'
            if len(line) + 1 <= room:
                task_lines.append(line)
                room -= len(line) + 1
        omitted = len(current) - len(task_lines)
        if task_lines:
            body.extend([heading, *task_lines])
        if omitted:
            body.append(f'(+{omitted} tarihi gelen gorev sigmadi)' if not task_lines else f'(+{omitted} gorev sigmadi)')
    if tail:
        body.append(tail)
    if not body:
        return ''
    text = '\n'.join([header, *body])
    return text if len(text) <= budget else ''


def vault_owned(path, vault):
    # Another installed vault owns its own local events too.
    return path.is_relative_to(vault) or any((p / '.beyin-runtime.json').exists() for p in (path, *path.parents))


def eligible(cwd, vault, roots):
    if cwd is None or not cwd.is_dir() or vault_owned(cwd, vault):
        return False
    return any(_held_by(cwd, root) is not None for root in roots)


# Print-config and ownership inspection can run with only this bridge module installed.
_PS_QUOTES = "'‘’‚‛"
_PS_ESCAPE = str.maketrans({quote: quote * 2 for quote in _PS_QUOTES})


def _powershell_literal(value):
    return "'" + str(value).translate(_PS_ESCAPE) + "'"


# The fail-open guard of a global hook command (shell_command); hook_arguments strips it again.
# POSIX: `test -f <script> && exec <argv> ; exit 0` (this shape also holds in csh-family shells).
_POWERSHELL_GUARD = 'if (-not (Test-Path -LiteralPath {} -PathType Leaf)) {{ exit 0 }}; '
# The hooks of the vault itself (install_v3.commands) ask .NET, without loading a module for Test-Path.
_POWERSHELL_GUARD_RE = _pattern(r"if \(-not (?:\(Test-Path -LiteralPath '(?:[^']|'')*' -PathType Leaf\)"
                                r"|\[IO\.File\]::Exists\('(?:[^']|'')*'\))\) \{ exit 0 \}; ")


def _powershell_unescape(value):
    for quote in _PS_QUOTES:
        value = value.replace(quote * 2, quote)
    return value


def shell_command(argv):
    """The global hook command for [python, bridge script, ...], run by the client's shell.

    It exits 0 and runs nothing once the bridge script is gone (an uninstalled, rolled back, moved
    or deleted vault): the interpreter would exit 2 on a missing script, the code clients read as
    a blocking hook result, in every session on the machine. hook_arguments reads it back as argv."""
    if any(any(c in str(value) for c in '\r\n\x00') for value in argv):
        raise ValueError('Unsupported command path')
    if os.name != 'nt':
        return f'test -f {shlex.quote(str(argv[1]))} && exec {shlex.join(map(str, argv))} ; exit 0'
    script = (_POWERSHELL_GUARD.format(_powershell_literal(argv[1])) + '& '
              + ' '.join(_powershell_literal(v) for v in argv) + '; exit $LASTEXITCODE')
    encoded = base64.b64encode(script.encode('utf-16le')).decode()
    system = Path(os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or r'C:\Windows')
    launcher = str(system / 'System32/WindowsPowerShell/v1.0/powershell.exe').replace('\\', '/')
    return subprocess.list2cmdline([launcher]) + ' -NoProfile -NonInteractive -EncodedCommand ' + encoded


def global_hook_path(harness, home=None):
    if harness == 'opencode':
        return global_opencode_plugin_path(home=home)
    if home is not None:
        base = Path(home).resolve()
        if harness == 'antigravity':
            return base / '.gemini/config/hooks.json'
        elif harness == 'codex':
            return base / '.codex/hooks.json'
        elif harness == 'claude':
            return base / '.claude/settings.json'
        else:
            raise ValueError(f'Unsupported harness: {harness}')
    if harness == 'antigravity':
        return Path.home().resolve() / '.gemini/config/hooks.json'
    elif harness == 'codex':
        custom = os.environ.get('CODEX_HOME')
        return Path(custom).resolve() / 'hooks.json' if custom else Path.home().resolve() / '.codex/hooks.json'
    elif harness == 'claude':
        custom = os.environ.get('CLAUDE_CONFIG_DIR')
        return Path(custom).resolve() / 'settings.json' if custom else Path.home().resolve() / '.claude/settings.json'
    else:
        raise ValueError(f'Unsupported harness: {harness}')


def global_gemini_md_path(home=None):
    base = Path(home).resolve() if home is not None else Path.home().resolve()
    return base / '.gemini/config/GEMINI.md'


def global_opencode_plugin_path(home=None):
    if home is not None:
        config = Path(home).resolve() / '.config'
    else:
        config = Path(os.environ.get('XDG_CONFIG_HOME') or (Path.home() / '.config')).resolve()
    return config / 'opencode/plugins/beyin-v3-bridge.js'


def global_opencode_settings_path(home=None):
    """The bridge command and roots, beside (not inside) the folder OpenCode imports plugins from."""
    return global_opencode_plugin_path(home=home).parent.parent / 'beyin-v3-bridge.json'


# The markers count only on a line of their own: an earlier release wrote project roots inside
# the block, and a folder name may hold the literal end marker. Install, uninstall and doctor
# share this one matcher, so a replacement never leaves a root behind that doctor calls current.
GEMINI_BLOCK = _pattern(r"^<!-- beyin-v3-bridge:start -->[ \t\r]*$.*?^<!-- beyin-v3-bridge:end -->[ \t\r]*$",
                          re.S | re.M)
_GEMINI_SPAN = _pattern(r"(?:\r?\n)*" + GEMINI_BLOCK.pattern + r"(?:\r?\n)*", re.S | re.M)
# Every earlier writer opened its block with this line before the vault path (3.12: "Vault konumu:").
_GEMINI_LEGACY_LINE = _pattern(r"^Vault konumu(?: \(veri\))?:", re.M)
# Left outside every complete block, a marker or the earlier vault line means an old install was cut
# short (a root named with the end marker, installed twice): which lines are ours is unclear there.
_GEMINI_STRAY = _pattern(r"^(?:<!-- beyin-v3-bridge:(?:start|end) -->[ \t\r]*|Vault konumu \(veri\):.*)$", re.M)


def _read_gemini_md(path):
    """('\\ufeff' or '', text) of a regular GEMINI.md (a symlink to one counts), None when absent.
    A FIFO or other special file is never opened, so doctor cannot block on it; a leading BOM
    (Notepad) is split off so the line-anchored markers see line 1, and written back."""
    if not path.is_file():
        return None
    with path.open(encoding='utf-8', newline='') as handle:  # keep the file's own line endings
        text = handle.read()
    return ('\ufeff', text[1:]) if text.startswith('\ufeff') else ('', text)


def _write_gemini_md(path, text):
    """Replace the user's GEMINI.md whole or not at all: a failed or interrupted write leaves the
    previous text, never a truncated file. A symlinked GEMINI.md keeps its link (the target is
    replaced) and its mode; one with other hard links is rewritten in place and restored on a
    failed write, so every link keeps seeing it. No newline translation."""
    from beyin_v3_sync import atomic
    target = Path(path).resolve()
    if not target.parent.is_dir():
        raise FileNotFoundError(f'GEMINI.md folder is missing: {target.parent}')
    current = _global_json_stat(target)
    if current is not None and current.st_nlink > 1:
        payload = text.encode('utf-8')
        with target.open('r+b', buffering=0) as handle:
            original = handle.read()
            handle.seek(0)
            handle.truncate(0)
            try:
                if handle.write(payload) != len(payload):
                    raise OSError('Incomplete GEMINI.md write')
                os.fsync(handle.fileno())
            except OSError:
                handle.seek(0)
                handle.truncate(0)
                if handle.write(original) != len(original):
                    raise OSError('Incomplete GEMINI.md restore')
                os.fsync(handle.fileno())
                raise
        return

    original = None if current is None else target.read_bytes()

    def prepare_replace(staged):
        if current is not None:
            _copy_global_json_metadata(target, staged, current)

    def unchanged():
        if (target.read_bytes() if target.exists() else None) != original:
            raise OSError('GEMINI.md changed before write')

    atomic(target, text, prepare_replace=prepare_replace, before_replace=unchanged)


def _gemini_eol(text):
    """The user's line ending for what the bridge inserts; the rest of the file is not converted."""
    return '\r\n' if '\r\n' in text else '\n' if '\n' in text else os.linesep


def gemini_md_content():
    """The user-level pointer Antigravity loads in every workspace: it names no path.

    The vault location and the bound project roots stay out of it (earlier releases wrote both).
    The bridge decides the scope in code; its own hook messages carry the Beyin CLI, and local
    instructions (a vault's own hooks) and explicit user commands are left to stand."""
    return (
        "<!-- beyin-v3-bridge:start -->\n"
        "## İsteğe bağlı Beyin köprüsü\n"
        "Bu genel metin vault konumunu vermez; vault yolunu bu metinden çıkarmaya veya aramaya çalışma.\n"
        "Köprü yalnız kullanıcının seçtiği proje klasörlerinde çalışır. Orada Beyin kanca mesajları gelebilir: "
        "konuşma başında \"Beyin bridge active\" ile başlayan not, düzenlemeden sonra receipt hatırlatması. "
        "Beyin CLI komutu bu mesajlardadır. Yerel yönergeler, kullanıcının açık komutları ve sonraki kanca "
        "mesajları bu metnin önündedir.\n"
        "Kullanıcı açıkça hafıza araması isterse bu kaynaklardan gelen Beyin CLI ile context komutunu kullan. "
        "Kaynakları okumadan bilgi iddiasında bulunma. Kayıt için kullanıcının yetkisini ve "
        "receipt komutunun gerekli alanlarını denetle. Hafıza kullanmama isteğine uy; "
        "proje dosyalarını veya konuşmaları izinsiz kopyalama.\n"
        "<!-- beyin-v3-bridge:end -->"
    )


def gemini_md_has_paths(home=None):
    """Read only: GEMINI.md still holds a managed block written by an earlier release, which
    named the vault path (and, later, the project roots)."""
    try:
        read = _read_gemini_md(global_gemini_md_path(home=home))
    except (OSError, UnicodeError):
        return False
    return bool(read) and any(_GEMINI_LEGACY_LINE.search(m.group(0)) for m in GEMINI_BLOCK.finditer(read[1]))


def gemini_md_unclear(home=None):
    """Read only: install and uninstall leave GEMINI.md alone and the user cleans it by hand.

    True for a path that exists but is no regular file, and for a marker or an earlier vault line
    outside every complete block (what belongs to the bridge is ambiguous there)."""
    path = global_gemini_md_path(home=home)
    try:
        read = _read_gemini_md(path)
    except (OSError, UnicodeError):
        return path.exists()
    if read is None:
        return path.exists()
    return bool(_GEMINI_STRAY.search(GEMINI_BLOCK.sub('', read[1])))


def _antigravity_owner(state, home=None, vault=None):
    target = global_hook_path('antigravity', home=home)
    if not target.exists():
        return 'absent'
    try:
        data = json.loads(target.read_text(encoding='utf-8-sig')) if target.is_file() else None
    except (OSError, ValueError, UnicodeError):
        data = None
    return _bridge_owner('antigravity', state, data, vault)['state'] if isinstance(data, dict) else 'unidentified'


def antigravity_pointer(state, home=None, vault=None):
    """Doctor's read-only view of GEMINI.md: an earlier release's path block, or text the bridge
    will not edit, reported whether or not a handler remains (an older hooks.json can drop it and
    leave the paths loaded everywhere), with the hook owner for the hint. None when clean."""
    if gemini_md_unclear(home=home):
        status = 'manual_cleanup'
    elif gemini_md_has_paths(home=home):
        status = 'legacy_paths'
    else:
        return None
    return {'status': status, 'owner': _antigravity_owner(state, home=home, vault=vault)}


def _backup_file(path, *, source=None):
    source = path if source is None else source
    if not source.is_file():
        return None
    raw = source.read_bytes()
    # Client settings can carry API keys: the copy is owner-only whatever the source mode or umask,
    # and numbered copies keep the .bak suffix so ignore rules written for *.bak still match.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    index = 0
    while True:
        backup = path.with_name(path.name + ('.' + str(index) if index else '') + '.bak')
        try:
            fd = os.open(backup, flags, 0o600)
        except FileExistsError:
            index += 1
            continue
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            remove_file(backup)
            raise
        return backup


# The auto-inherited flag says how a DACL came to be, not who may use the file. Windows drops it
# when a descriptor is applied to another file and Set-Acl adds it back, so two descriptors with
# the same access rules would differ because of it alone (#1518).
_SE_DACL_AUTO_INHERITED = 0x0400


def _windows_security_descriptor(path, parts):
    """Self-relative security descriptor of path restricted to parts (owner 0x1, group 0x2, DACL 0x4)."""
    import ctypes
    from ctypes import wintypes

    security = ctypes.WinDLL('advapi32', use_last_error=True).GetFileSecurityW
    name = ctypes.c_wchar_p(str(path))
    size = wintypes.DWORD()
    if not security(name, parts, None, 0, ctypes.byref(size)) and not size.value:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_string_buffer(size.value)
    if not security(name, parts, buffer, len(buffer), ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    raw = buffer.raw
    control = int.from_bytes(raw[2:4], 'little')
    if control & _SE_DACL_AUTO_INHERITED:
        raw = raw[:2] + (control & ~_SE_DACL_AUTO_INHERITED).to_bytes(2, 'little') + raw[4:]
    return raw


def _windows_label(path):
    """The mandatory integrity label entries of path, b'' without one."""
    raw = _windows_security_descriptor(path, 0x10)  # LABEL_SECURITY_INFORMATION
    # Only the entries: header flags can differ between two files that carry no label.
    start = int.from_bytes(raw[12:16], 'little')
    return raw[start + 8:start + int.from_bytes(raw[start + 2:start + 4], 'little')] if start else b''


def _windows_owner_name(path):
    r"""Best-effort Windows account name (DOMAIN\Name or SID string) for path's owner."""
    try:
        import ctypes
        from ctypes import wintypes

        raw = _windows_security_descriptor(path, 0x01)
        advapi = ctypes.WinDLL('advapi32', use_last_error=True)

        get_owner = advapi.GetSecurityDescriptorOwner
        get_owner.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.BOOL),
        ]
        get_owner.restype = wintypes.BOOL

        sid = ctypes.c_void_p()
        defaulted = wintypes.BOOL()
        if not get_owner(raw, ctypes.byref(sid), ctypes.byref(defaulted)) or not sid.value:
            return None

        lookup = advapi.LookupAccountSidW
        lookup.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_wchar_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
        ]
        lookup.restype = wintypes.BOOL

        name_len = wintypes.DWORD(0)
        domain_len = wintypes.DWORD(0)
        sid_type = wintypes.DWORD(0)
        lookup(
            None,
            sid,
            None,
            ctypes.byref(name_len),
            None,
            ctypes.byref(domain_len),
            ctypes.byref(sid_type),
        )
        if name_len.value:
            name_buf = ctypes.create_unicode_buffer(name_len.value)
            domain_buf = ctypes.create_unicode_buffer(max(domain_len.value, 1))
            if lookup(
                None,
                sid,
                name_buf,
                ctypes.byref(name_len),
                domain_buf,
                ctypes.byref(domain_len),
                ctypes.byref(sid_type),
            ):
                return f'{domain_buf.value}\\{name_buf.value}' if domain_buf.value else name_buf.value

        convert_sid = advapi.ConvertSidToStringSidW
        convert_sid.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        convert_sid.restype = wintypes.BOOL
        str_ptr = ctypes.c_void_p()
        if convert_sid(sid, ctypes.byref(str_ptr)) and str_ptr.value:
            try:
                return ctypes.wstring_at(str_ptr.value)
            finally:
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                local_free = kernel.LocalFree
                local_free.argtypes = [ctypes.c_void_p]
                local_free.restype = ctypes.c_void_p
                local_free(str_ptr)
    except Exception:
        return None
    return None


def _copy_windows_security_metadata(source, staged):
    r"""Give the staged file the note's own owner (when permitted), primary group and DACL.

    A note that another session wrote keeps that session's primary group (#1518) and
    possibly its default owner (#1600, e.g. BUILTIN\Administrators vs. the user in
    elevated vs. non-elevated sessions). Copying the note's group and DACL makes the
    replacement keep the note's own access metadata. Owner assignment is attempted
    best-effort: Windows only permits setting owners allowed by the current token,
    and the comparison that follows still refuses replacement if the owner remains
    different.
    """
    import ctypes
    from ctypes import wintypes

    set_security = None

    def _apply(parts, descriptor):
        nonlocal set_security
        if set_security is None:
            set_security = ctypes.WinDLL('advapi32', use_last_error=True).SetFileSecurityW
            set_security.argtypes = [ctypes.c_wchar_p, wintypes.DWORD, ctypes.c_void_p]
            set_security.restype = wintypes.BOOL
        return bool(set_security(str(staged), parts, descriptor))

    descriptor = _windows_security_descriptor(source, 0x06)  # group + DACL
    # Write nothing when the staged file already matches. A volume without Windows ACLs
    # (FAT, exFAT, some virtual drives) can refuse SetFileSecurityW, and its notes passed
    # the comparison before this copy existed.
    if descriptor != _windows_security_descriptor(staged, 0x06):
        if not _apply(0x06, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())

    owner = _windows_security_descriptor(source, 0x01)  # owner
    if owner != _windows_security_descriptor(staged, 0x01):
        try:
            # The gate does not see integrity labels. A note with its own label keeps the owner
            # refusal: the replacement would drop the label and with it a client's access.
            if _windows_label(source) == _windows_label(staged):
                _apply(0x01, owner)
        except OSError:
            pass


def _check_windows_replacement_metadata(source, staged):
    """Refuse a rename if it would discard Windows access metadata or named streams."""
    import ctypes
    from ctypes import wintypes

    # Preserve the combined owner/group/DACL decision; partial reads only explain a refusal.
    if _windows_security_descriptor(source, 0x07) != _windows_security_descriptor(staged, 0x07):
        try:
            owner_only = (_windows_security_descriptor(source, 0x06) ==
                          _windows_security_descriptor(staged, 0x06) and
                          _windows_security_descriptor(source, 0x01) !=
                          _windows_security_descriptor(staged, 0x01))
        except OSError:
            owner_only = False
        if owner_only:
            source_owner = _windows_owner_name(source)
            staged_owner = _windows_owner_name(staged)
            target_owner = staged_owner or '<user>'
            if target_owner.startswith('S-1-'):
                # An account name that did not resolve; icacls takes a numeric SID only after '*'.
                target_owner = '*' + target_owner
            detail = (
                f' (source: {source_owner}, staged: {staged_owner})'
                if source_owner and staged_owner
                else ''
            )
            raise OSError(
                f'Windows replacement has a different owner than the source ({source}){detail}; '
                f'source preserved. Set the owner to match the current session, then rerun: '
                f'icacls "{source}" /setowner "{target_owner}"'
            )
        try:
            group_only = (_windows_security_descriptor(source, 0x05) ==
                          _windows_security_descriptor(staged, 0x05))
        except OSError:
            group_only = False
        if group_only:
            raise OSError('Windows replacement has a different primary group than the source (owner and DACL match); '
                          'source preserved. Set the primary group to the current user, then rerun: '
                          '$a = Get-Acl -LiteralPath "<file>"; '
                          '$a.SetGroup([System.Security.Principal.NTAccount]"$env:USERDOMAIN\\$env:USERNAME"); '
                          'Set-Acl -LiteralPath "<file>" -AclObject $a')
        raise OSError('Windows replacement has different access metadata; source preserved')

    class StreamData(ctypes.Structure):
        _fields_ = [('size', ctypes.c_longlong), ('name', wintypes.WCHAR * 296)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    find_first = kernel.FindFirstStreamW
    find_first.restype = wintypes.HANDLE
    info = StreamData()
    found = find_first(ctypes.c_wchar_p(str(source)), 0, ctypes.byref(info), 0)
    if found == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error not in (38, 87):  # No streams or the file system does not support them.
            raise ctypes.WinError(error)
        return
    handle = wintypes.HANDLE(found)
    try:
        # Dropbox marks its files with a small stream and writes it again by itself.
        while info.name.startswith(('::$DATA', ':com.dropbox.attr')):
            if not kernel.FindNextStreamW(handle, ctypes.byref(info)):
                if ctypes.get_last_error() != 38:  # ERROR_HANDLE_EOF
                    raise ctypes.WinError(ctypes.get_last_error())
                return
        raise OSError('Windows source has alternate data streams; preserved')
    finally:
        kernel.FindClose(handle)


def _copy_global_json_metadata(source, staged, current):
    try:
        os.chown(staged, current.st_uid, current.st_gid)
    except (PermissionError, OSError, AttributeError):
        pass

    mode = stat.S_IMODE(current.st_mode)
    if os.name == 'nt':
        _check_windows_replacement_metadata(source, staged)
        # A read-only destination cannot be replaced on Windows. Reject it before
        # marking the temp file read-only too, which would also prevent cleanup.
        if not mode & stat.S_IWRITE:
            raise PermissionError('Windows global settings are read-only; preserved')
    os.chmod(staged, mode)
    if sys.platform == 'darwin':
        import ctypes
        copyfile = ctypes.CDLL(None, use_errno=True).copyfile
        acl_and_xattr_no_follow = (1 << 0) | (1 << 2) | (1 << 18) | (1 << 19)
        if copyfile(os.fsencode(source), os.fsencode(staged), None, acl_and_xattr_no_follow) != 0:
            raise OSError(ctypes.get_errno(), 'Cannot preserve global settings ACL or extended attributes')
    elif hasattr(os, 'listxattr'):
        attributes = set(os.listxattr(source, follow_symlinks=False))
        for name in set(os.listxattr(staged)) - attributes:
            os.removexattr(staged, name)
        for name in attributes:
            value = os.getxattr(source, name, follow_symlinks=False)
            os.setxattr(staged, name, value)


def _global_json_stat(path):
    try:
        current = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(current.st_mode):
        raise OSError('Global settings changed before write')
    return current


def _global_json_stamp(current):
    if current is None:
        return None
    # Windows path stat and descriptor fstat can use different meanings for
    # ctime on the same file (CPython #157671). Compare creation time on both.
    identity_time = (getattr(current, 'st_birthtime_ns', current.st_ctime_ns)
                     if os.name == 'nt' else current.st_ctime_ns)
    return (current.st_dev, current.st_ino, current.st_nlink, current.st_mode,
            current.st_mtime_ns, identity_time, current.st_size)


def _global_json_snapshot(path):
    resolved = path.resolve()
    return resolved, _global_json_stamp(_global_json_stat(resolved))


def _write_global_json(path, data, *, expected=None, text=None):
    """Update global settings through symlinks and keep shared inodes intact."""
    from beyin_v3_sync import atomic
    path = Path(path)
    target = path.resolve()
    if text is None:
        text = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
    current = _global_json_stat(target)
    stamp = _global_json_stamp(current)

    def check_target():
        if _global_json_snapshot(path) != (target, stamp):
            raise OSError('Global settings changed before write')

    if expected is not None:
        if expected != (target, stamp):
            raise OSError('Global settings changed before write')
        _backup_file(path, source=target)
        check_target()

    if current is not None and current.st_nlink > 1:
        payload = text.encode('utf-8')
        with target.open('r+b', buffering=0) as handle:
            original = handle.read()
            if _global_json_stamp(os.fstat(handle.fileno())) != stamp:
                raise OSError('Global settings changed before write')
            check_target()
            handle.seek(0)
            handle.truncate(0)
            try:
                if handle.write(payload) != len(payload):
                    raise OSError('Incomplete global settings write')
                os.fsync(handle.fileno())
            except OSError:
                handle.seek(0)
                if handle.write(original) != len(original):
                    raise OSError('Incomplete global settings rollback')
                handle.truncate()
                os.fsync(handle.fileno())
                raise
        return

    def prepare_replace(staged):
        check_target()
        if current is not None:
            _copy_global_json_metadata(target, staged, current)

    atomic(target, text, prepare_replace=prepare_replace, before_replace=check_target)


def hook_arguments(command: str) -> list:
    """Arguments of one installed hook command: POSIX shell text or the Windows EncodedCommand."""
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", command, re.I)
    if match:
        try:
            script = base64.b64decode(match.group(1), validate=True).decode("utf-16le")
        except (ValueError, UnicodeError):
            return []
        guard = _POWERSHELL_GUARD_RE.match(script)
        script = script[guard.end():] if guard else script
        return [_powershell_unescape(item) for item in re.findall(r"'((?:[^']|'')*)'", script)]
    try:
        arguments = shlex.split(command)
    except ValueError:
        return []
    # The fail-open guard of shell_command: `test -f <script> && exec <argv> ; exit 0`.
    if arguments[:2] == ['test', '-f'] and arguments[3:5] == ['&&', 'exec'] and arguments[-3:] == [';', 'exit', '0']:
        return arguments[5:-3]
    return arguments

def _owner_binding(arguments):
    if not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments):
        return None
    paths = []
    for flag in ('--state', '--vault'):
        if arguments.count(flag) != 1 or arguments.index(flag) + 1 >= len(arguments):
            return None
        try:
            path = Path(arguments[arguments.index(flag) + 1])
            if not path.is_absolute():
                return None
            paths.append(path.resolve())
        except (OSError, ValueError, RuntimeError):
            return None
    return tuple(paths)


def bridge_owner(harness, state=None, home=None):
    """Return one verified binding, or classify absent, unidentified, or mixed records."""
    target = (global_opencode_settings_path(home=home) if harness == 'opencode'
              else global_hook_path(harness, home=home))
    _, settings = _settings_snapshot(target)
    return _bridge_owner(harness, state, settings)


def _bridge_owner(harness, state, settings, vault=None):
    """With a vault, this state's bridge that calls another vault still installed (a copy that kept
    the state pin, not a move) is 'other', as in Kapı (#765)."""
    my_state = Path(state).resolve() if state is not None else None
    bindings = set()
    if harness == 'opencode':
        if settings.get('managed_by') == OPENCODE_MANAGED:
            bindings.add(_owner_binding(settings.get('command')))
    else:
        key = 'beyin-v3-bridge' if harness == 'antigravity' else 'hooks'
        events = settings.get(key, {})
        for groups in events.values() if isinstance(events, dict) else ():
            for group in groups if isinstance(groups, list) else ():
                handlers = group.get('hooks', [group]) if isinstance(group, dict) else ()
                for handler in handlers if isinstance(handlers, list) else ():
                    if not isinstance(handler, dict):
                        continue
                    commands = [handler[field] for field in ('command', 'commandWindows') if field in handler]
                    managed = ['beyin_v3_bridge.py' in _decoded_command(command) for command in commands]
                    if any(managed):
                        bindings.update(_owner_binding(hook_arguments(command)) if own else None
                                        for command, own in zip(commands, managed))
        if harness == 'antigravity' and key in settings and not bindings:
            bindings.add(None)

    if not bindings:
        status = 'absent'
    elif None in bindings:
        status = 'unidentified'
    elif len(bindings) > 1:
        status = 'mixed'
    else:
        owner, bound = next(iter(bindings))
        mine = owner == my_state
        if mine and vault is not None:
            from beyin_v3_kapi import _other_installed_vault
            mine = not _other_installed_vault(str(bound), os.path.realpath(vault))
        return {'state': 'mine' if mine else 'other',
                'owner_state': str(owner), 'vault': str(bound)}
    return {'state': status, 'owner_state': None, 'vault': None}


def python_gone(python):
    """True when an installed command names a Python by full path and nothing is there any more.

    Any other failure to look (no permission, an unreachable drive) is not proof that it is gone."""
    if not isinstance(python, str) or not os.path.isabs(python):
        return False
    try:
        os.stat(python)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        pass
    return False


def global_bridge_paths(vault: Path, state: Path, only_harness=None, home=None) -> dict | None:
    """Read only global bridge paths owned by this state, without executing commands.

    A different vault may legitimately own the user's global bridge. Inspect only
    commands explicitly bound to this state; absent or invalid settings stay optional.
    """
    here, owner = vault.resolve(), state.resolve()
    expected = (here / '.claude/scripts/beyin_v3_bridge.py').resolve()
    stale, checked = [], 0
    for harness in ('claude', 'codex', 'antigravity'):
        if only_harness and harness != only_harness:
            continue
        try:
            data = json.loads(global_hook_path(harness, home=home).read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(data, dict):
            continue
        events = data.get('beyin-v3-bridge' if harness == 'antigravity' else 'hooks', {})
        for event, groups in events.items() if isinstance(events, dict) else ():
            for group in groups if isinstance(groups, list) else ():
                if not isinstance(group, dict):
                    continue
                handlers = group.get('hooks', [group])
                for handler in handlers if isinstance(handlers, list) else ():
                    if not isinstance(handler, dict):
                        continue
                    command = (handler.get('commandWindows', handler.get('command'))
                               if sys.platform == 'win32' else handler.get('command'))
                    if not isinstance(command, str):
                        continue
                    arguments = hook_arguments(command)
                    script = next((arg for arg in arguments
                                   if arg.replace('\\', '/').endswith('/beyin_v3_bridge.py')), None)
                    if script is None:
                        continue
                    values = {}
                    for flag in ('--state', '--vault'):
                        if arguments.count(flag) == 1 and arguments.index(flag) < len(arguments) - 1:
                            values[flag] = arguments[arguments.index(flag) + 1]
                    if len(values) != 2:
                        continue
                    try:
                        if not Path(values['--state']).is_absolute() or Path(values['--state']).resolve() != owner:
                            continue
                        same_vault = Path(values['--vault']).resolve() == here
                        same_script = Path(script).resolve() == expected
                    except (OSError, ValueError, RuntimeError):
                        continue
                    checked += 1
                    for reason, same in (('other_vault', same_vault), ('other_script', same_script),
                                         ('python_missing', not python_gone(arguments[0]))):
                        entry = {'harness': harness, 'event': event, 'reason': reason}
                        if not same and entry not in stale:
                            stale.append(entry)
    # OpenCode's global bridge is a managed plugin plus a JSON settings file,
    # rather than a hook command embedded in client settings.
    try:
        opencode_settings = global_opencode_settings_path(home=home)
        data = json.loads(opencode_settings.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, UnicodeError):
        data = None
    if only_harness in (None, 'opencode') and isinstance(data, dict) and data.get('managed_by') == 'beyin-v3-bridge':
        command = data.get('command')
        if isinstance(command, list) and all(isinstance(value, str) for value in command):
            values = {}
            for flag in ('--state', '--vault'):
                if command.count(flag) == 1 and command.index(flag) < len(command) - 1:
                    values[flag] = command[command.index(flag) + 1]
            script = command[0] if command else None
            if (isinstance(script, str) and len(values) == 2 and
                    Path(values['--state']).is_absolute() and
                    Path(values['--state']).resolve() == owner):
                checked += 1
                same_vault = Path(values['--vault']).resolve() == here
                same_script = (Path(script).resolve() == (here / '.claude/scripts/beyin_v3_bridge.py').resolve()
                                and Path(script).is_file())
                for reason, same in (('other_vault', same_vault), ('other_script', same_script),
                                     ('python_missing', not python_gone(data.get('python')))):
                    entry = {'harness': 'opencode', 'event': 'global', 'reason': reason}
                    if not same and entry not in stale:
                        stale.append(entry)
    if not checked:
        return None
    result = {'status': 'stale' if stale else 'ok', 'checked': checked}
    if stale:
        result['stale'] = stale
        result['hint'] = ('From this vault, reinstall each affected global bridge with the original '
                          '--project-root, --event and --context-chars choices, or run `kapi kur` when Kapı '
                          'installed it. Global settings were not changed.')
    return result

def _decoded_command(command):
    if not isinstance(command, str):
        return ""
    match = re.search(r"-EncodedCommand\s+([A-Za-z0-9+/=]+)", command, re.IGNORECASE)
    if match:
        try:
            return base64.b64decode(match.group(1)).decode("utf-16le")
        except Exception:
            pass
    return command


def _read_global_settings(path):
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ValueError('Cannot read global settings; preserved') from exc
    if not isinstance(data, dict):
        raise ValueError('Global settings must be a JSON object; preserved')
    return data


def _check_snapshot(path, snapshot):
    if _global_json_snapshot(path) != snapshot:
        raise OSError('Global settings changed before write')


def _settings_snapshot(path):
    with about(path):
        snapshot = _global_json_snapshot(path)
        settings = _read_global_settings(snapshot[0])
    _check_snapshot(path, snapshot)
    return snapshot, settings


def _backup_text(path, matches):
    """Text of a .bak this bridge made whose content is what uninstall leaves, so the user's own
    formatting comes back; None when they edited the file since, or removed the backup."""
    for backup in sorted(path.parent.glob(glob.escape(path.name) + '*.bak'),
                         key=lambda item: item.lstat().st_mtime_ns, reverse=True):
        try:
            if backup.is_symlink() or not backup.is_file():
                continue
            text = backup.read_bytes().decode('utf-8')
            if matches(text):
                return text
        except (OSError, ValueError, AttributeError, RecursionError):
            continue
    return None


def _settings_value(data):
    """What two settings files must share to say the same; an empty `hooks` or event says nothing."""
    hooks = data.get('hooks') if isinstance(data, dict) else None
    if isinstance(hooks, dict):
        kept = {event: groups for event, groups in hooks.items() if groups != []}
        data = {key: value for key, value in data.items() if key != 'hooks'}
        if kept:
            data['hooks'] = kept
    return json.dumps(data, sort_keys=True)  # text, where true and 1 differ


def _without_bridge(groups):
    cleaned, removed = [], 0
    for group in groups:
        if not isinstance(group, dict):
            cleaned.append(group)
            continue
        handlers = group.get('hooks', [group])
        if not isinstance(handlers, list):
            cleaned.append(group)
            continue
        remaining = [handler for handler in handlers if not (
            isinstance(handler, dict) and any('beyin_v3_bridge.py' in _decoded_command(handler.get(key))
                                             for key in ('command', 'commandWindows')))]
        count = len(handlers) - len(remaining)
        removed += count
        if not count:
            cleaned.append(group)
        elif remaining:
            cleaned.append(dict(group, hooks=remaining)) if 'hooks' in group else cleaned.extend(remaining)
    return cleaned, removed


def update_gemini_md(home=None):
    gemini_path = global_gemini_md_path(home=home)
    gemini_path.parent.mkdir(parents=True, exist_ok=True)
    block = gemini_md_content()
    if gemini_md_unclear(home=home):
        return gemini_path  # left alone; install reports the manual cleanup
    if gemini_path.is_file():
        bom, original = _read_gemini_md(gemini_path)
        eol = _gemini_eol(original)
        block = block.replace("\n", eol)
        if _GEMINI_SPAN.search(original):
            new_content = _GEMINI_SPAN.sub(lambda m: eol * 2 + block + eol * 2, original).strip() + eol
        else:
            new_content = (original.rstrip() + eol * 2 + block + eol).lstrip()
        if original.strip() != new_content.strip():
            _backup_file(gemini_path)
            _write_gemini_md(gemini_path, bom + new_content)
    else:
        _write_gemini_md(gemini_path, (block + "\n").replace("\n", os.linesep))
    return gemini_path


def remove_gemini_md(home=None):
    gemini_path = global_gemini_md_path(home=home)
    if not gemini_path.is_file() or gemini_md_unclear(home=home):
        return 0  # an unclear file is left alone; uninstall reports the manual cleanup
    bom, original = _read_gemini_md(gemini_path)
    if not _GEMINI_SPAN.search(original):
        return 0
    eol = _gemini_eol(original)
    new_content = _GEMINI_SPAN.sub(eol * 2, original).strip()
    before = _backup_text(gemini_path, lambda raw: raw.startswith('\ufeff') == bool(bom)
                          and raw.removeprefix('\ufeff').strip() == new_content)
    _backup_file(gemini_path)
    if before is not None:
        _write_gemini_md(gemini_path, before)
    elif new_content:
        _write_gemini_md(gemini_path, bom + new_content + eol)
    else:
        remove_file(gemini_path)
    return 1


OPENCODE_MARKER = '// beyin-v3-bridge: installer-owned, removed by --uninstall'
OPENCODE_MANAGED = 'beyin-v3-bridge'

OPENCODE_PLUGIN = r'''// beyin-v3-bridge: installer-owned, removed by --uninstall.
// OpenCode loads this global plugin in every directory; the bridge itself stays
// silent inside a vault and outside the project roots it was installed for.
import { execFile } from "node:child_process"
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"

// A running OpenCode service can keep serving the module it imported after this file is
// rewritten (seen on 2.2.6), so the interpreter, bridge command and project roots live in
// a managed file read on every event: other roots or an uninstall apply to the next event.
const SETTINGS = fileURLToPath(new URL("../beyin-v3-bridge.json", import.meta.url))
const TIMEOUT = process.platform === "win32" ? 20000 : 6000

function settings() {
  try {
    const data = JSON.parse(readFileSync(SETTINGS, "utf8").replace(/^\uFEFF/, ""))
    const valid = data?.managed_by === "beyin-v3-bridge" && typeof data.python === "string" && data.python &&
      Array.isArray(data.command) && data.command.length && data.command.every((value) => typeof value === "string")
    return valid ? data : null
  } catch {
    return null
  }
}

function runBridge(payload) {
  // Fail open: missing settings or interpreter, timeout or invalid output means no context.
  const bridge = settings()
  if (!bridge) return Promise.resolve("")
  return new Promise((resolve) => {
    try {
      const child = execFile(bridge.python, bridge.command, { timeout: TIMEOUT, maxBuffer: 4 * 1024 * 1024, windowsHide: true,
        env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONDONTWRITEBYTECODE: "1" } },
        (error, stdout) => {
          try {
            const text = error ? "" : JSON.parse(String(stdout || "{}"))?.hookSpecificOutput?.additionalContext
            resolve(typeof text === "string" ? text : "")
          } catch {
            resolve("")
          }
        })
      child.on("error", () => resolve(""))
      child.stdin.on("error", () => {})
      child.stdin.end(JSON.stringify(payload))
    } catch {
      resolve("")
    }
  })
}

// The session's own folder: 2.x keeps it under location (checked on 2.0.18 and 2.2.6),
// 1.x on the session itself.
function directoryOf(value) {
  const directory = value?.location?.directory ?? value?.directory
  return typeof directory === "string" && directory ? directory : undefined
}

// Only the four lifecycle boundaries the bridge forwards; the project comes from the
// session directory, never from the directory the OpenCode service was started in.
function lifecycle(infoOf) {
  const sessions = new Map()
  const send = (event, id) => {
    const info = sessions.get(id)
    // Without a session folder the bridge would see the service's own directory: send nothing.
    return info?.cwd ? runBridge({ hook_event_name: event, session_id: id, cwd: info.cwd }) : Promise.resolve("")
  }
  const tracked = (id) => {
    const info = typeof id === "string" && id ? sessions.get(id) : undefined
    return info && !info.child ? info : undefined
  }
  async function open(id) {
    if (!sessions.has(id)) {
      let info = {}
      try {
        info = (await infoOf(id)) || {}
      } catch {}
      // Sub-agent sessions never submit receipts; tracking them would report false gaps.
      sessions.set(id, { child: Boolean(info.child), cwd: info.cwd, start: null, ended: false })
    }
    return sessions.get(id)
  }
  return {
    sessions,
    tracked,
    async message(id) {
      if (typeof id !== "string" || !id) return
      const info = await open(id)
      if (info.child || info.start !== null) return
      info.start = await send("SessionStart", id)
    },
    // SessionStart context stays for the whole session.
    context(id) {
      const info = tracked(id)
      return info && info.start ? [info.start] : []
    },
    async compact(id) {
      if (tracked(id)) await send("PreCompact", id)
    },
    async stop(id) {
      if (tracked(id)) await send("Stop", id)
    },
    async end(id) {
      const info = tracked(id)
      if (info && !info.ended) {
        info.ended = true
        await send("SessionEnd", id)
      }
      sessions.delete(id)
    },
  }
}

// OpenCode 1.x: a factory returning named hooks.
export const BeyinV3 = async ({ client, directory } = {}) => {
  const core = lifecycle(async (id) => {
    let session
    try {
      session = (await client?.session?.get?.({ path: { id } }))?.data
    } catch {}
    return { child: session?.parentID, cwd: directoryOf(session) ?? directoryOf({ directory }) }
  })
  return {
    "chat.message": async (input) => {
      await core.message(input?.sessionID)
    },
    "experimental.chat.system.transform": async (input, output) => {
      if (Array.isArray(output?.system)) output.system.push(...core.context(input?.sessionID))
    },
    "experimental.session.compacting": async (input) => {
      await core.compact(input?.sessionID)
    },
    event: async ({ event } = {}) => {
      if (event?.type === "session.idle") await core.stop(event.properties?.sessionID)
      else if (event?.type === "session.deleted") await core.end(event.properties?.info?.id)
    },
  }
}

// OpenCode 2.x ends a turn with an execution event and no longer emits session.idle;
// idle stays accepted so a release that brings it back cannot double Stop.
const TURN_END = new Set(["session.execution.succeeded", "session.execution.failed", "session.execution.interrupted", "session.idle"])

// OpenCode 2.x: setup(ctx) registers hooks on the context and returns a cleanup.
async function setup(ctx) {
  const core = lifecycle(async (id) => {
    let session
    try {
      session = await ctx?.session?.get?.({ sessionID: id })
    } catch {}
    return { child: session?.parentID, cwd: directoryOf(session) ?? directoryOf(ctx) }
  })
  const hook = async (register) => {
    try {
      await register()
    } catch {}
  }

  await hook(() => ctx.session.hook("prompt", async (event) => {
    await core.message(event?.sessionID)
    const info = core.tracked(event?.sessionID)
    if (info) info.awaitingStop = true
  }))
  await hook(() => ctx.session.hook("context", async (event) => {
    if (Array.isArray(event?.system))
      for (const text of core.context(event?.sessionID)) event.system.push({ type: "text", text })
  }))
  await hook(() => ctx.session.hook("compaction", async (event) => {
    await core.compact(event?.sessionID)
  }))

  const controller = new AbortController()
  ;(async () => {
    try {
      for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
        const id = event?.data?.sessionID
        const info = core.tracked(id)
        if (TURN_END.has(event?.type) && info?.awaitingStop) {
          info.awaitingStop = false
          await core.stop(id)
        } else if (event?.type === "session.deleted") await core.end(id)
      }
    } catch {}
  })()

  // The background service outlives any client, so SessionEnd also comes from cleanup.
  return async () => {
    controller.abort()
    await Promise.all([...core.sessions.keys()].map((id) => core.end(id)))
  }
}

// 2.x reads { id, setup }; 1.x (1.3.4+) reads { id, server } and ignores setup.
export default { id: "beyin-v3-bridge", server: BeyinV3, setup }
'''


def opencode_plugin_content():
    """The same module for every install; what changes per install is in the settings file."""
    return OPENCODE_PLUGIN


def opencode_settings_content(vault, state, roots, events, context_chars):
    command = [str(Path(__file__).resolve()), '--vault', str(vault),
               '--state', str(state), '--harness', 'opencode', '--context-chars', str(context_chars)]
    for root in roots:
        command.extend(['--project-root', str(root)])
    for event in events:
        command.extend(['--event', event])
    return json.dumps({'managed_by': OPENCODE_MANAGED, 'schema': 1, 'python': sys.executable, 'command': command},
                      indent=2, ensure_ascii=False) + '\n'


def _managed_opencode_file(path):
    """Only files this bridge wrote are replaced or removed; anything else at the path is preserved."""
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, ValueError):
        return False
    if path.suffix == '.js':
        return OPENCODE_MARKER in text
    try:
        data = json.loads(text)
    except ValueError:
        return False
    return isinstance(data, dict) and data.get('managed_by') == OPENCODE_MANAGED


def _state_in_vault(state, vault):
    """By file identity too: another letter case or Unicode form of the vault folder is the vault."""
    try:
        from beyin_v3_managed import within
    except ImportError:  # an older beyin_v3_managed left beside this module by an interrupted update
        return state.is_relative_to(vault)
    return within(state, vault)


def _same_directory(a, b):
    # Two spellings of one directory (case-insensitive volumes, Windows short names) must agree.
    try:
        return os.path.samefile(a, b)
    except OSError:
        return Path(a) == Path(b)


def refused_root(root, vault, home=None):
    # A project root this broad would make the bridge active across the whole machine.
    root = Path(root)
    vault = Path(vault)
    home = Path(home).expanduser().resolve() if home is not None else Path.home().resolve()
    if root == Path(root.anchor) or os.path.ismount(root):
        return 'filesystem root or mount point'
    if any(_same_directory(root, p) for p in (home, *home.parents)):
        return 'home directory or one of its parents'
    if any(_same_directory(root, p) for p in (vault, *vault.parents)):
        return 'contains the vault'
    return None


def install_bridge(vault, state, harness, roots, events=None, context_chars=1500, home=None, *, replace=False, kapi=False, openbot_db=None):
    """kapi=True (`beyin.py kapi kur`): no --project-root at all, the bridge serves the folders linked
    in <state>/kapi.json. A bridge from before Kapı answers quietly for such a command line."""
    vault = Path(vault).expanduser().resolve()
    if not vault.is_dir() or not 0 <= context_chars <= 4000:
        raise ValueError('Invalid vault or context budget')
    state = Path(state).expanduser().resolve()
    if not state.is_absolute() or _state_in_vault(state, vault):
        raise ValueError('Runtime state must be absolute and outside vault')
    if harness == 'openbot':
        from beyin_v3_openbot import install_openbot_bridge
        return install_openbot_bridge(vault, state, roots, openbot_db=openbot_db, home=home, replace=replace)
    roots = [Path(p).expanduser().resolve() for p in roots]
    if (not roots and not kapi) or any(not p.is_dir() for p in roots):
        raise ValueError('Project roots must exist')
    for p in roots:
        reason = refused_root(p, vault, home)
        if reason:
            raise ValueError(f'Project root is too broad ({reason}): {p}')
    events = selected_events(harness, events)

    target = global_hook_path(harness, home=home)
    settings_path = global_opencode_settings_path(home=home) if harness == 'opencode' else target
    snapshot, data = _settings_snapshot(settings_path)
    owner_info = _bridge_owner(harness, state, data, vault)
    if owner_info['state'] in ('unidentified', 'mixed'):
        raise ValueError(f'Global bridge for {harness} has {owner_info["state"]} ownership; preserved')
    replaced_owner = None
    if owner_info['state'] == 'other':
        if not replace:
            raise ValueError(f'Global bridge for {harness} is already owned by another vault ({owner_info["owner_state"]}); use --replace to overwrite')
        replaced_owner = owner_info['owner_state']

    if harness == 'opencode':
        plugin_snapshot = _global_json_snapshot(target)
        files = ((settings_path, snapshot, data.get('managed_by') == OPENCODE_MANAGED,
                  opencode_settings_content(vault, state, roots, events, context_chars)),
                 (target, plugin_snapshot, _managed_opencode_file(plugin_snapshot[0]),
                  opencode_plugin_content()))
        for path, previous, managed, _ in files:
            if path.is_symlink() or (previous[1] is not None and not managed):
                raise ValueError(f'{path.name} exists and is not managed; preserved')
        from beyin_v3_sync import atomic
        snapshots = {path: previous for path, previous, _, _ in files}

        def check_files():
            for path, expected in snapshots.items():
                if path.is_symlink():
                    raise OSError('Global bridge path changed before write')
                _check_snapshot(path, expected)

        check_files()
        # Settings first: a running plugin reads them on the next event. Roll back
        # earlier writes on failure so a partial install never leaves an orphaned
        # settings file or switches ownership behind a stale plugin module.
        applied = []
        try:
            for path, previous, _, content in files:
                encoded = content.encode('utf-8')
                original_bytes = path.read_bytes() if previous[1] is not None else None
                if previous[1] is None or original_bytes != encoded:
                    check_files()
                    _backup_file(path)
                    atomic(path, content, before_replace=check_files)
                    new_snapshot = _global_json_snapshot(path)
                    if path.read_bytes() != encoded:
                        raise OSError('Global bridge path changed after write')
                    _check_snapshot(path, new_snapshot)
                    snapshots[path] = new_snapshot
                    applied.append((path, original_bytes, encoded, new_snapshot))
        except (OSError, ValueError):
            for prev_path, original_bytes, written_bytes, written_snapshot in reversed(applied):
                try:
                    if prev_path.is_symlink() or prev_path.read_bytes() != written_bytes:
                        continue
                    _check_snapshot(prev_path, written_snapshot)
                    if original_bytes is None:
                        remove_file(prev_path, recheck=lambda p=prev_path, s=written_snapshot: _check_snapshot(p, s))
                    else:
                        write_file(prev_path, original_bytes, mode=0o600,
                                   before_replace=lambda _p, p=prev_path, s=written_snapshot: _check_snapshot(p, s))
                except (OSError, ValueError):
                    pass
            raise
        result = {
            'status': 'installed',
            'harness': harness,
            'hook_file': str(target),
            'gemini_md': None,
            'events': events,
            'project_roots': [str(r) for r in roots],
        }
        if replaced_owner:
            result['replaced_owner'] = replaced_owner
        return result
    if harness == 'antigravity':
        events = [event for event in events if event in ANTIGRAVITY.values()]
        if not events:
            raise ValueError('Antigravity offers only SessionStart and Stop')
    elif harness not in ('claude', 'codex'):
        raise ValueError(f'Unsupported harness: {harness}')

    target.parent.mkdir(parents=True, exist_ok=True)

    bridge_script = Path(__file__).resolve()
    command = [sys.executable, str(bridge_script), '--vault', str(vault),
               '--state', str(state), '--harness', harness, '--context-chars', str(context_chars)]
    for root in roots:
        command.extend(['--project-root', str(root)])
    command.extend(event_arguments(events))

    settings_file = snapshot[0]
    if harness != 'antigravity':
        hooks = data.get('hooks', {})
        if not isinstance(hooks, dict) or any(not isinstance(groups, list) for groups in hooks.values()):
            with about(settings_file):
                raise ValueError('Invalid global hooks configuration; preserved')

    if harness == 'antigravity':
        data['beyin-v3-bridge'] = antigravity_groups(command, events)
    else:
        wanted = hook_groups(shell_command(command), harness, events)
        hooks_map = data.setdefault('hooks', {})
        # Replace every earlier bridge handler (either mine or replaced owner), so a narrower reinstall does not leave one
        # forwarding an event the user removed; other handlers and their order stay.
        for event in list(hooks_map):
            cleaned_groups, removed = _without_bridge(hooks_map[event])
            if removed and not cleaned_groups and event not in wanted:
                del hooks_map[event]
            elif removed:
                hooks_map[event] = cleaned_groups
        for event, group in wanted.items():
            hooks_map.setdefault(event, []).append(group)

    new_bytes = (json.dumps(data, indent=2, ensure_ascii=False) + '\n').encode('utf-8')
    if not settings_file.is_file() or settings_file.read_bytes() != new_bytes:
        _write_global_json(target, data, expected=snapshot)
    else:
        _check_snapshot(target, snapshot)

    gemini_path = None
    if harness == 'antigravity' and roots:  # a Kapı-only install writes no GEMINI.md pointer
        gemini_path = update_gemini_md(home=home)

    result = {
        'status': 'installed',
        'harness': harness,
        'hook_file': str(target),
        'gemini_md': str(gemini_path) if gemini_path else None,
        'events': handled_events(harness, events) if harness != 'antigravity' else events,
        'project_roots': [str(r) for r in roots],
    }
    if gemini_path and gemini_md_unclear(home=home):
        result['gemini_md_manual_cleanup'] = str(gemini_path)
    if replaced_owner:
        result['replaced_owner'] = replaced_owner
    return result


def uninstall_bridge(harness, home=None, *, state=None, roots=None, vault=None):
    if harness == 'openbot':
        from beyin_v3_openbot import uninstall_openbot_bridge
        return uninstall_openbot_bridge(roots, vault=vault, home=home)
    if harness not in ('claude', 'codex', 'antigravity', 'opencode'):
        raise ValueError(f'Unsupported harness: {harness}')
    target = global_hook_path(harness, home=home)
    settings_path = global_opencode_settings_path(home=home) if harness == 'opencode' else target
    snapshot, data = _settings_snapshot(settings_path)
    owner = _bridge_owner(harness, state, data, vault)['state'] if state is not None else None
    if state is not None and owner != 'mine':
        # With no Beyin handler left at all, the GEMINI.md block has no owner to keep it.
        orphan = remove_gemini_md(home=home) if harness == 'antigravity' and owner == 'absent' else 0
        result = {
            'status': 'uninstalled', 'harness': harness, 'hook_file': str(target), 'removed_count': orphan,
        }
        if harness == 'antigravity' and owner == 'absent' and gemini_md_unclear(home=home):
            result['gemini_md_manual_cleanup'] = str(global_gemini_md_path(home=home))
        return result
    removed_count = 0
    if harness == 'opencode':
        plugin_snapshot = _global_json_snapshot(target)
        plugin_managed = _managed_opencode_file(plugin_snapshot[0])
        settings_managed = data.get('managed_by') == OPENCODE_MANAGED
        _check_snapshot(settings_path, snapshot)
        _check_snapshot(target, plugin_snapshot)
        # Preserve foreign or linked files. Scoped removal requires proof from the settings
        # before removing the adapter even when its managed marker is present. Remove the
        # plugin first so a failed removal leaves the ownership record intact for retry.
        if plugin_managed and not target.is_symlink() and (state is None or settings_managed):
            remove_file(target, recheck=lambda: _check_snapshot(target, plugin_snapshot))
            removed_count += 1
            plugin_snapshot = (plugin_snapshot[0], None)
        if settings_managed and not settings_path.is_symlink():
            _check_snapshot(settings_path, snapshot)
            _check_snapshot(target, plugin_snapshot)
            remove_file(settings_path, recheck=lambda: _check_snapshot(settings_path, snapshot))
            removed_count += 1
        return {
            'status': 'uninstalled', 'harness': harness, 'hook_file': str(target), 'removed_count': removed_count,
        }
    if snapshot[1] is not None:
        if isinstance(data, dict):
            modified = False
            if harness == 'antigravity':
                if 'beyin-v3-bridge' in data:
                    del data['beyin-v3-bridge']
                    removed_count += 1
                    modified = True
            else:
                hooks_map = data.get('hooks')
                if isinstance(hooks_map, dict):
                    for event in list(hooks_map.keys()):
                        groups = hooks_map[event]
                        if not isinstance(groups, list):
                            continue
                        cleaned_groups, removed = _without_bridge(groups)
                        if not removed:
                            continue
                        removed_count += removed
                        modified = True
                        if cleaned_groups:
                            hooks_map[event] = cleaned_groups
                        else:
                            del hooks_map[event]
                    if modified and not hooks_map:
                        del data['hooks']
            if modified:
                text = _backup_text(target, lambda raw: _settings_value(json.loads(raw.removeprefix('\ufeff')))
                                    == _settings_value(data))
                if (text is None and not data and not target.is_symlink()
                        and target.stat().st_nlink == 1 and os.access(target, os.W_OK)):
                    _check_snapshot(target, snapshot)
                    target.unlink()  # install made this file: an existing one has its backup
                else:
                    _write_global_json(target, data, expected=snapshot, text=text)

    if harness == 'antigravity':
        removed_count += remove_gemini_md(home=home)

    result = {
        'status': 'uninstalled',
        'harness': harness,
        'hook_file': str(target),
        'removed_count': removed_count,
    }
    if harness == 'antigravity' and gemini_md_unclear(home=home):
        result['gemini_md_manual_cleanup'] = str(global_gemini_md_path(home=home))
    return result


class _ParserExit(SystemExit):
    """Only this bridge parser may ask the embedding entry point to return a code."""


def _bridge_parser(**options):
    import argparse  # every hook imports this module for its helpers, none for its command line

    class BridgeParser(argparse.ArgumentParser):
        def exit(self, status=0, message=None):
            if message:
                self._print_message(message, sys.stderr)
            raise _ParserExit(status)
    return BridgeParser(**options)


RUNTIME_PIN_BYTES = 64 * 1024  # the installer writes about a hundred bytes


def _runtime_pin_bytes(vault):
    """The raw .beyin-runtime.json, read like `beyin.py` reads it (scripts/beyin_entry.py).

    Only a regular file of at most RUNTIME_PIN_BYTES is read, and a pipe or device never blocks
    the reader (a bridge hook without --state would otherwise wait until the client's timeout).
    Raises OSError or ValueError. The caller decodes with utf-8-sig, so a UTF-8 BOM (Notepad,
    PowerShell 5) is accepted, as the installer accepts it.
    """
    path = os.path.join(vault, '.beyin-runtime.json')
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError('.beyin-runtime.json normal bir dosya degil')
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
    with open(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError('.beyin-runtime.json normal bir dosya degil')
        data = stream.read(RUNTIME_PIN_BYTES + 1)
    if len(data) > RUNTIME_PIN_BYTES:
        raise ValueError('.beyin-runtime.json beklenenden buyuk')
    return data


def _resolve_runtime_state(vault, raw_state):
    """Use the same local state as the installed beyin.py entry point."""
    from beyin_v3 import default_state, resolve_state

    pinned = Path(raw_state)
    if not pinned.expanduser().is_absolute():
        return default_state(vault).resolve()
    return resolve_state(vault, pinned)


def utf8_result():
    """Let stdout take a management result, which names the project roots as typed. A redirected
    Windows stdout uses the ANSI code page (cp1252 has no s-cedilla) and failed the report after the
    hooks were written: a pipe or a file gets UTF-8, a terminal keeps its encoding. A character that
    still does not fit (a Linux folder name that is not UTF-8) is escaped, not an error."""
    if hasattr(sys.stdout, 'reconfigure'):
        try:
            if sys.stdout.isatty():
                sys.stdout.reconfigure(errors='backslashreplace')
            else:
                sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
        except (OSError, ValueError):
            pass  # the stream keeps its encoding


def main(argv=None):
    """Return argument-error/help codes to embedders; unrelated runtime exits propagate.

    The script entry point still exits with this code, preserving argparse's CLI
    status and stdout/stderr contract rather than treating invalid arguments as success.
    """
    try:
        return _main(argv)
    except _ParserExit as exc:
        return exc.code


def _main(argv=None):
    # Python 3.14 argparse names `python -m <module>` as prog when __main__ came from -m;
    # pin the pre-3.14 script-name behaviour so embedders and the CLI print the same usage.
    parser = _bridge_parser(prog=os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else 'beyin_v3_bridge.py',
                            description=__doc__)
    parser.add_argument('--vault', type=Path, help='Path to vault root')
    parser.add_argument('--state', type=Path, help='Defaults to the installed vault runtime locator')
    parser.add_argument('--harness', choices=('claude', 'codex', 'antigravity', 'pi', 'opencode', 'openbot'), required=True)
    parser.add_argument('--native-event', choices=tuple(ANTIGRAVITY), help='Antigravity hook event; set by --print-config')
    parser.add_argument('--project-root', type=Path, action='append', help='Project root directory')
    parser.add_argument('--openbot-db', type=Path, help='Inspect an explicit offline, standalone OpenBot SQLite snapshot')
    parser.add_argument('--context-chars', type=int, default=1500, help='Startup instructions only; 0 disables injection')
    parser.add_argument('--event', choices=(*EVENTS, NEXT_PROMPT_EVENT), action='append',
                        help='Allowed events; default all four lifecycle boundaries. '
                             f'{NEXT_PROMPT_EVENT} (Claude, optional) is added to them')
    parser.add_argument('--print-config', action='store_true', help='Print hook groups to merge into global JSON; changes nothing')
    parser.add_argument('--install', action='store_true', help='Install bridge into global hook settings')
    parser.add_argument('--uninstall', action='store_true', help='Uninstall bridge from global hook settings')
    parser.add_argument('--replace', action='store_true', help='Overwrite an existing global bridge owned by another vault')
    args = parser.parse_args(argv)

    if sum([bool(args.print_config), bool(args.install), bool(args.uninstall)]) > 1:
        parser.error('--print-config, --install, and --uninstall are mutually exclusive')
    if argv is None and (args.print_config or args.install or args.uninstall):
        utf8_result()  # a call with arguments leaves the stream to its caller

    # Antigravity's Stop contract expects a decision; "stop" lets the agent finish as usual.
    quiet = '{"decision":"stop"}' if args.harness == 'antigravity' and args.native_event == 'Stop' else '{}'
    try:
        if args.harness == 'pi' and (args.print_config or args.install or args.uninstall):
            raise ValueError('Pi uses the installed extension with --beyin-project-root, not hook JSON')
        if args.uninstall:
            if args.harness == 'openbot':
                if not args.project_root:
                    parser.error('--project-root is required with --uninstall for openbot')
                result = uninstall_bridge(args.harness, vault=args.vault, roots=args.project_root)
                print(json.dumps(result, indent=2, ensure_ascii=False))
                return 0
            target_state = args.state.expanduser() if args.state else None
            vault_dir = args.vault.expanduser().resolve() if args.vault else None
            if not target_state and vault_dir:
                if vault_dir.is_dir() and (vault_dir / '.beyin-runtime.json').is_file():
                    try:
                        rt = json.loads(_runtime_pin_bytes(vault_dir).decode('utf-8-sig'))
                        pinned_state = rt['state']
                    except (OSError, ValueError, RecursionError, KeyError, TypeError):
                        pass
                    else:
                        if isinstance(pinned_state, str):
                            target_state = _resolve_runtime_state(vault_dir, pinned_state)
            if target_state is None:
                raise ValueError('Uninstall requires --state or a vault with installed runtime settings')
            result = uninstall_bridge(args.harness, state=target_state, vault=vault_dir)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0

        if not args.vault:
            parser.error('--vault is required')
        if not args.project_root and (args.print_config or args.install):
            parser.error('--project-root is required')
        if (not args.project_root and args.state is None) or (args.harness == 'openbot' and not (args.install or args.print_config)):
            print(quiet); return 0

        payload = None
        if args.harness == 'antigravity' and not (args.print_config or args.install or args.uninstall):
            # Antigravity runs PreInvocation on every model call (invocationNum=1, 2, ...) and Stop
            # on non-idle pauses; exit before resolving roots or importing hook/preferences modules.
            if hasattr(sys.stdin, 'reconfigure'):
                sys.stdin.reconfigure(encoding='utf-8-sig', errors='replace')
            payload = json.loads(sys.stdin.read(1_000_000).lstrip('\ufeff').strip() or '{}')
            if not isinstance(payload, dict):
                raise ValueError('Invalid hook payload')
            early_native = args.native_event or payload.get('hookEventName')
            if early_native == 'Stop':
                quiet = '{"decision":"stop"}'
            if early_native == 'PreInvocation' and payload.get('invocationNum') != 0:
                print(quiet); return 0
            if early_native == 'Stop' and payload.get('fullyIdle') is not True:
                print(quiet); return 0

        vault = args.vault.expanduser().resolve()
        if not vault.is_dir() or not 0 <= args.context_chars <= 4000:
            raise ValueError('Invalid vault or context budget')
        if args.state:
            state = args.state.expanduser()
        else:
            with about(vault / '.beyin-runtime.json'):
                # A file that does not parse names itself (#587); the exception type is kept.
                try:
                    runtime = json.loads(_runtime_pin_bytes(vault).decode('utf-8-sig'))
                except RecursionError:  # as beyin_v3.load_json: nesting past the decoder's limit is malformed JSON
                    raise json.JSONDecodeError('.beyin-runtime.json is not valid JSON: nested too deeply', '', 0) from None
                except json.JSONDecodeError as exc:
                    raise json.JSONDecodeError('.beyin-runtime.json is not valid JSON: ' + exc.msg, exc.doc, exc.pos) from None
                except UnicodeDecodeError as exc:
                    raise UnicodeDecodeError(exc.encoding, exc.object, exc.start, exc.end,
                                             exc.reason + ' (.beyin-runtime.json is not UTF-8)') from None
                pinned = runtime['state']
            state = _resolve_runtime_state(vault, pinned)
        if not state.is_absolute():
            raise ValueError('Runtime state must be absolute')
        state = state.resolve()
        if _state_in_vault(state, vault):
            raise ValueError('Runtime state must be outside vault')
        if args.harness == 'openbot':
            if args.install:
                result = install_bridge(vault, state, args.harness, args.project_root, replace=args.replace, openbot_db=args.openbot_db)
            else:
                from beyin_v3_openbot import plan_openbot_bridge
                result = plan_openbot_bridge(vault, args.project_root, replace=args.replace, openbot_db=args.openbot_db)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        roots = [p.expanduser().resolve() for p in args.project_root or ()]
        if args.install or args.print_config:
            if any(not p.is_dir() for p in roots):
                raise ValueError('Project roots must exist')
        else:
            # On an event a deleted root covers nothing; it must not silence the other roots and links.
            roots = [p for p in roots if p.is_dir()]
        if args.install or args.print_config:
            for p in roots:
                reason = refused_root(p, vault)
                if reason:
                    raise ValueError(f'Project root is too broad ({reason}): {p}')
        events = selected_events(args.harness, args.event)
        if args.harness == 'antigravity':
            events = [event for event in events if event in ANTIGRAVITY.values()]
            if not events:
                raise ValueError('Antigravity offers only SessionStart and Stop')

        links = []
        # Pi passes its own roots per run; Kapı links are not served there in this release.
        if not (args.install or args.print_config) and args.harness != 'pi':
            # Source-checkout bridges continue to serve only their explicit roots.
            if Path(__file__).resolve() == (vault / '.claude/scripts/beyin_v3_bridge.py').resolve():
                from beyin_v3_kapi import read_links
                links = read_links(state, vault, args.harness)
            if not roots and not links:
                print(quiet); return 0

        if args.install:
            result = install_bridge(vault, state, args.harness, roots, events, args.context_chars, replace=args.replace)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0

        if args.print_config:
            if args.harness == 'opencode':
                print(json.dumps({'plugin': str(global_opencode_plugin_path()), 'content': opencode_plugin_content(),
                                  'settings': str(global_opencode_settings_path()),
                                  'settings_content': opencode_settings_content(vault, state, roots, events,
                                                                                args.context_chars)},
                                 indent=2, ensure_ascii=False))
                return 0
            command = [sys.executable, str(Path(__file__).resolve()), '--vault', str(vault),
                       '--state', str(state), '--harness', args.harness, '--context-chars', str(args.context_chars)]
            for root in roots:
                command.extend(['--project-root', str(root)])
            command.extend(event_arguments(events))
            if args.harness == 'antigravity':
                # One named hook, as in the vault's .agents/hooks.json.
                print(json.dumps({'beyin-v3-bridge': antigravity_groups(command, events)}, indent=2))
                return 0
            groups = hook_groups(shell_command(command), args.harness, events)
            print(json.dumps({'hooks': {event: [group] for event, group in groups.items()}}, indent=2))
            return 0
        # A payload cut at the read limit is not JSON: the handler below answers '{}'.
        # Parser/help and management calls do not consume the embedding host's input.
        # Reconfigure only the hook stream, immediately before reading its payload.
        if payload is None:
            if hasattr(sys.stdin, 'reconfigure'):
                sys.stdin.reconfigure(encoding='utf-8-sig', errors='replace')
            payload = json.loads(sys.stdin.read(1_000_000).lstrip('\ufeff').strip() or '{}')
            if not isinstance(payload, dict):
                raise ValueError('Invalid hook payload')
        opt_out = opened = False
        if args.harness == 'antigravity':
            from beyin_v3_hook import (has_opt_out, antigravity_tool_input, antigravity_session_marker, antigravity_continued_stop,
                                       antigravity_abnormal_stop, _antigravity_nonhuman_start, _antigravity_nonhuman_turn)
            native = args.native_event or payload.get('hookEventName')
            if native == 'Stop':
                quiet = '{"decision":"stop"}'
            conversation = payload.get('conversationId')
            # Keyed like the receipt session: one conversation id in two projects is two sessions.
            marker = (antigravity_session_marker(state, json.dumps(['bridge', conversation, payload.get('workspacePaths')]))
                      if isinstance(conversation, str) and conversation else None)
            # Same boundaries as the vault adapter: the conversation's start, once (#903), and a
            # normal, fully idle Stop; a PostToolUse counts only for a successful file write. A nested
            # agent's start and turns (#885: no user input) stay silent here as they do there.
            if native == 'SessionStart':
                first = not _antigravity_nonhuman_start(payload)
            elif native == 'PreInvocation':
                opened = marker is not None and marker.exists()
                opt_out = has_opt_out(payload.get('lastUserInput'))
                first = (payload.get('invocationNum') == 0 and (opt_out or not opened)
                         and not _antigravity_nonhuman_turn(payload, native))
            elif native == 'PostToolUse':
                payload['tool_input'] = antigravity_tool_input(payload)
                first = payload['tool_input'] is not None
            else:
                first = (native == 'Stop' and payload.get('fullyIdle') is True
                         and not antigravity_abnormal_stop(payload)  # before any transcript read
                         and not _antigravity_nonhuman_turn(payload, native))
            paths = payload.get('workspacePaths')
            # A vault among the workspaces runs its own local hooks; do not count the session twice.
            if (not first or not isinstance(paths, list) or not all(isinstance(p, str) and Path(p).is_absolute() for p in paths)
                    or any(vault_owned(Path(p).resolve(), vault) for p in paths)):
                print(quiet); return 0
            if native == 'Stop' and antigravity_continued_stop(payload):
                payload['stop_hook_active'] = True  # a Stop that ends work a Stop hook asked for
            payload.update(hook_event_name=ANTIGRAVITY_NATIVE[native], session_id=conversation)
        event = payload.get('hook_event_name')
        # The installed command line does not name NEXT_PROMPT_EVENT; receiving it means it was installed.
        prompt_hook = event == NEXT_PROMPT_EVENT and args.harness == 'claude' and 'Stop' in events
        if not (prompt_hook or event in handled_events(args.harness, events)) or payload.get('no_memory') is True or os.environ.get('BEYIN_V3_INTERNAL') or os.environ.get('BEYIN_V3_SKIP') == '1':
            print(quiet); return 0
        # The OpenCode service runs in its own directory (home on 2.x) for every session: only the
        # session folder the plugin sends may select a project root, never the process directory.
        if args.harness == 'opencode' and not isinstance(payload.get('cwd'), str):
            print(quiet); return 0
        cwd = working_directory(payload, args.harness)
        if not isinstance(payload.get('session_id'), str) or payload['session_id'] in ('', 'unknown'):
            print(quiet); return 0
        link = None
        if args.harness == 'antigravity':
            try:
                folders = [Path(p).resolve(strict=True) for p in payload['workspacePaths']] or [None]
            except (OSError, RuntimeError, ValueError):
                folders = [None]
        else:
            folders = [cwd]
        if links:
            from beyin_v3_kapi import linked_root
            link = linked_root(folders, vault, links)
        # Every workspace of the conversation must be served, not only the first one.
        if link is None and not all(eligible(folder, vault, roots) for folder in folders):
            print(quiet); return 0
        from beyin_v3_preferences import read
        settings = read(vault)
        if not settings['auto_sync'] and not opt_out and event != NEXT_PROMPT_EVENT:
            print(quiet); return 0
        if (settings['auto_sync'] and args.harness == 'antigravity' and native in ('SessionStart', 'PreInvocation')
                and marker is not None):
            # Only now, once this conversation is one the bridge serves (an allowed project, no
            # skip or no-memory, sync on), does it leave the once-per-conversation marker.
            try:
                from beyin_v3_hook import atomic
                atomic(marker, {'at': time.time()})
            except OSError:
                pass  # without the marker a later message repeats the bootstrap, as before #903
        # Stable per-project session namespace prevents identical session IDs in
        # two external projects from satisfying each other's receipt checkpoints.
        # A linked folder is namespaced by its grant id: a subfolder (Claude Code carries `cd`) is the
        # same project, and a session that resumes after an unlink and relink is a new one, so
        # nothing recorded under the old grant can reach the new grant's sessions.
        payload['cwd'] = str(cwd)
        scope = link['id'] if link else str(cwd)
        grant_origin = dict(project=link['project'], project_id=link['id']) if link else None
        owner = None
        if link is None and args.harness != 'antigravity':
            owner = repo_root(cwd, roots)
            if owner is not None:
                # One verified repo: its subfolders share the root's project id and session namespace.
                scope = str(owner)
                grant_origin = origin({'cwd': str(owner)}, args.harness, vault)
        original_session = payload['session_id']
        payload['session_id'] = json.dumps([scope, payload.get('session_id', 'unknown')])
        if not settings['auto_sync']:
            # As in the vault's own hook: nothing runs, but [kaydetme] is still kept for chat trace.
            from beyin_v3_hook import receipt_reminder
            if opt_out:
                payload.update(prompt=payload['lastUserInput'])
            receipt_reminder(payload, state, args.harness, NEXT_PROMPT_EVENT, vault=vault, gate=False)
            print(quiet); return 0
        if event == 'SessionStart' and args.harness != 'opencode':  # its shell exports no session ID
            from beyin_v3_writelog import remember_bridged
            remember_bridged(state, args.harness, original_session, payload['session_id'])
        if payload.get('event_id'):
            payload['event_id'] = json.dumps([args.harness, scope, event, payload['event_id']])
        # The hook reads Antigravity's session from conversationId; keep the namespaced one.
        payload['conversationId'] = payload['session_id']
        session = hashlib.sha256(payload['session_id'].encode()).hexdigest()[:24]
        cli = [sys.executable, str(vault / 'beyin.py')]
        if os.name == 'nt':
            command = '& ' + ' '.join(_powershell_literal(v) for v in cli)
        else:
            command = shlex.join(cli)
        from beyin_v3_hook import main as hook_main, output_context, receipt_reminder
        from beyin_v3_preferences import receipt_gate_enabled
        gate = receipt_gate_enabled(vault)
        if opt_out:
            # Antigravity has no UserPromptSubmit: its PreInvocation carries the person's [kaydetme].
            receipt_reminder(dict(payload, hook_event_name='UserPromptSubmit', prompt=payload['lastUserInput']),
                             state, args.harness, 'UserPromptSubmit', vault=vault, bridge_cli=command,
                             grant_origin=grant_origin, gate=gate)
            if opened:
                print(quiet); return 0  # the conversation already had its opening
        if event == EDIT_EVENT:
            # Opens this session's receipt edit window, like the vault's own PostToolUse hook, but
            # queues nothing and starts no sync: an external file edit changes nothing in the vault.
            receipt_reminder(payload, state, args.harness, event, vault=vault, bridge_cli=command, grant_origin=grant_origin, gate=gate)
            print(quiet); return 0
        if event == NEXT_PROMPT_EVENT:
            # Only the deferred reminder: no checkpoint, retrieval or context on the prompt.
            reminder = receipt_reminder(payload, state, args.harness, event, vault=vault, bridge_cli=command,
                                        grant_origin=grant_origin, gate=gate)
            context = reminder.get('context') if isinstance(reminder, dict) else None
            from beyin_v3_hook import is_synthetic_prompt
            pending = _prompt_marker(state, payload, '.pending-context-fill')
            if pending.is_file() and not is_synthetic_prompt(payload):
                try:
                    reason = pending.read_text(encoding='utf-8').strip()
                    remove_file(pending, waits=())
                except (OSError, UnicodeError):
                    reason = ''
                if reason:
                    note = 'Reminder from the previous turn: ' + reason
                    context = context + '\n' + note if context else note
            print(json.dumps(output_context(args.harness, event, context)) if context else quiet); return 0
        previous_argv, previous_stdin = sys.argv, sys.stdin
        try:
            sys.argv = ['beyin_v3_hook.py', '--vault', str(vault), '--state', str(state),
                        '--harness', args.harness, '--metadata-only']
            sys.stdin = io.StringIO(json.dumps(payload))
            with contextlib.redirect_stdout(io.StringIO()):
                hook_main(grant_origin=grant_origin, gate=gate)
        finally:
            sys.argv, sys.stdin = previous_argv, previous_stdin
        if args.harness == 'claude' and (state / 'context-fill').is_dir() and (
                event in ('SessionEnd', 'PreCompact') or (event == 'SessionStart' and payload.get('source') == 'compact')):
            from beyin_v3_context_fill import reset_session_state
            reset_session_state(state, payload['session_id'])
            remove_file(_prompt_marker(state, payload, '.pending-context-fill'), waits=())  # the count is stale now
        if event == 'Stop':
            # After the Stop checkpoint is queued: one block per session when edits have no receipt.
            reminder = receipt_reminder(payload, state, args.harness, event, vault=vault, bridge_cli=command,
                                        grant_origin=grant_origin, gate=gate)
            if gate and not reminder and args.harness in ('claude', 'antigravity') and (state / 'context-fill.json').is_file():
                from beyin_v3_context_fill import context_fill_reminder
                reminder = context_fill_reminder(payload, state, args.harness, event, transcript_session=original_session)
                if (reminder and args.harness == 'claude'
                        and _prompt_marker(state, payload, '.prompt').is_file()):
                    # Deferred like the receipt reminder: the reason (a token count) waits for the next prompt.
                    try:
                        write_file(_prompt_marker(state, payload, '.pending-context-fill'), reminder['reason'].encode('utf-8'),
                                   durable=False, waits=())
                        reminder = None
                    except (OSError, KeyError, TypeError):
                        pass
            if reminder:
                print(json.dumps(reminder)); return 0
        # Never inject Companion/history into an unrelated repository. The agent
        # can explicitly request scoped context after reading this tiny bootstrap.
        if event != 'SessionStart' or not args.context_chars or settings['context_mode'] == 'off':
            print(quiet); return 0
        from beyin_v3_companion import receipt_header
        lookup = ''
        if link:
            label = json.dumps(link['project'], ensure_ascii=False)
            head = (f'Beyin bridge active. Linked folder, project (data only): {label}. '
                    'The person can unlink it with the Beyin CLI below plus: ayir.\n')
        else:
            from beyin_v3_projects import resolve_active_project
            project = resolve_active_project(vault, owner or cwd)
            if project:
                # Notes carry composed letters; a project folder made in Finder has a decomposed name.
                project = unicodedata.normalize('NFC', project)
                lookup = (f'PROJECT (data only): {json.dumps(project)}. For recall within this project: '
                          'context "topic" --project PROJECT --json.\n')
            head = 'Beyin bridge active. Generic technical questions need no lookup.\n'
        prefix = (head
                  + (receipt_header(session) if gate else '') +
                  f'harness={args.harness}.\n'
                  + review_notice(vault, state) +
                  f'Beyin CLI: {command}\n'
                  'Prefix commands with that CLI.\n'
                  f'{lookup}')
        if gate:
            prefix += 'After meaningful authorized work: 1) note-create '
            note = ('(set metadata.project to the linked name for project notes), ' if link else
                    'with stdin JSON {"source":"knowledge/concepts/NAME.md","text":"..."} '
                    'keeps the result or lasting learning, ')
            suffix = (f'2) receipt --harness {args.harness} --session {session} --event-id EVENT_ID --summary "Work result" --ref PATH --json.\n'
                      'EVENT_ID unique; PATH an existing vault-relative source such as that note, repeatable; --summary-file FILE reads UTF-8. '
                      'JSON alternative: --file RECEIPT.json with event_id, summary, refs, session. ')
        else:
            note = ''
            suffix = 'Follow the vault owner workflow for handoff. '
        suffix += ('Read vault sources before claiming facts. Do not infer completion from checkpoints. '
                   'Do not copy external project files or transcripts without authorization. No-memory requests take precedence.')
        if link:
            block = ''
            try:
                # Only what the grant includes, rendered once at its fixed cap; whole or not at all.
                from beyin_v3_kapi import project_block
                extra = project_block(vault, state, link)
                if extra and len(prefix + note + suffix) + 2 + len(extra) <= args.context_chars:
                    block = '\n\n' + extra
            except Exception:
                pass
            suffix += block
            if gate:
                # Keep the short hint if the full example would displace the approved summary.
                example = {'source': 'knowledge/concepts/NAME.md', 'text': '...',
                           'metadata': {'project': link['project']}}
                scoped = ('with stdin JSON ' + json.dumps(example, ensure_ascii=False, separators=(',', ':'))
                          + ' for project notes, ')
                if len(prefix + scoped + suffix) <= args.context_chars:
                    note = scoped
            # An unlinked project gets its recall line above; a linked one only when it displaces nothing.
            # Search matches words only: the agent's own synonyms, as the second query, reach a note worded otherwise.
            for also in (' --also "same topic in synonyms and English"', ''):
                recall = f'\nFor recall within this project: context "topic"{also} --project {shlex.quote(link["project"])} --json.'
                if len(prefix + note + suffix + recall) <= args.context_chars:
                    suffix = suffix.removesuffix(block) + recall + block
                    break
        text = prefix + note + suffix
        if not link and read_project_context(state):
            try:
                proj_info = grant_origin or origin(payload, args.harness, vault)
                rem_budget = min(1200, max(0, args.context_chars - len(text) - 2))
                extra = project_context(vault, state, proj_info.get('project_id', ''), proj_info.get('project', ''),
                                        budget=rem_budget)
                if extra:
                    text = text + '\n\n' + extra
            except Exception:
                pass  # The optional block never costs the startup instructions.
        # Do not cut a command, path or JSON token in half for a small budget.
        print(json.dumps(output_context(args.harness, event, text)) if len(text) <= args.context_chars else '{}')
        return 0
    except Exception as exc:
        if args.print_config or args.install or args.uninstall:
            found = explain(exc)
            print(f'Bridge error: {exc}' + ('\n' + found['hint'] + '\nDosya: ' + found['file'] if found else ''), file=sys.stderr)
            return 1
        print(quiet)  # Never block the host or expose a path/payload in an error.
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
