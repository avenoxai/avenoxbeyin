#!/usr/bin/env python3
"""Explicitly scoped global lifecycle bridge with opt-in global hook management."""
import sys
if __name__ == '__main__' and sys.path and not getattr(sys.flags, 'safe_path', False):
    # Only this vault's import guard may put the script folder before the standard library.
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
    # A file that does not parse names itself (#587); the exception type is kept.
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
# Observe edits for Stop. Never put PostToolUse or UserPromptSubmit in --event on disk.
# Edit observation for the Stop receipt reminder. No --event choice: an older bridge would refuse it.
EDIT_EVENT = 'PostToolUse'
EDIT_MATCHER = 'Edit|Write|apply_patch|MultiEdit|NotebookEdit'
# Defers the receipt and context-fill reminders to the next prompt. Installed only when asked for; the
# installed command line does not name it, so an older bridge still parses that line.
NEXT_PROMPT_EVENT = 'UserPromptSubmit'
# Only these two events take --native-event, so older bridges accept every command.
ANTIGRAVITY = {'PreInvocation': 'SessionStart', 'Stop': 'Stop'}
ANTIGRAVITY_NATIVE = dict(ANTIGRAVITY, SessionStart='SessionStart', PostToolUse=EDIT_EVENT)
# Mirrors beyin_v3_hook.ANTIGRAVITY_EDIT_MATCHER: the tools whose PostToolUse opens the edit window.
ANTIGRAVITY_EDIT_MATCHER = '^(?:write_file|edit_file|code_action|write_to_file|replace_file_content|multi_replace_file_content)$'


def _prompt_marker(state, payload, suffix):
    digest = hashlib.sha256(payload['session_id'].encode('utf-8')).hexdigest()
    return Path(state) / 'receipt-reminders' / (digest + suffix)


def selected_events(harness, chosen=None):
    chosen = list(dict.fromkeys(chosen or EVENTS))
    lifecycle = [event for event in chosen if event != NEXT_PROMPT_EVENT] or list(EVENTS)
    if NEXT_PROMPT_EVENT in chosen:
        if harness != 'claude' or 'Stop' not in lifecycle:
            raise ValueError(f'{NEXT_PROMPT_EVENT} needs --harness claude and the Stop event')
        return lifecycle + [NEXT_PROMPT_EVENT]
    if harness == 'antigravity':
        lifecycle = [event for event in lifecycle if event in ANTIGRAVITY.values()]
        if not lifecycle:
            raise ValueError('Antigravity offers only SessionStart and Stop')
    return lifecycle


def bridge_command(vault, state, harness, roots, events, context_chars):
    command = [str(Path(__file__).resolve()), '--vault', str(vault),
               '--state', str(state), '--harness', harness, '--context-chars', str(context_chars)]
    for root in roots:
        command.extend(['--project-root', str(root)])
    for event in events:
        if event != NEXT_PROMPT_EVENT:
            command.extend(['--event', event])
    return command


def handled_events(harness, events):
    """Selected lifecycle events, plus edit observation whenever Stop can remind."""
    events = list(events)
    if harness in ('claude', 'codex', 'pi', 'antigravity') and 'Stop' in events:
        events.append(EDIT_EVENT)
    return events


def hook_groups(shell, harness, events):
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
    # PreInvocation covers clients without SessionStart. Its counter resets on every prompt.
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
    try:
        if harness == 'antigravity':
            # Antigravity runs in the hooks.json folder, so only workspacePaths counts.
            paths = payload.get('workspacePaths')
            value = paths[0] if isinstance(paths, list) and paths else None
        else:
            value = payload.get('cwd')
            if value is None and harness == 'claude':
                value = os.environ.get('CLAUDE_PROJECT_DIR')
            if value is None:
                value = os.getcwd()
        if not isinstance(value, str) or not value:
            return None
        path = Path(value)
        return path.resolve(strict=True) if path.is_absolute() else None
    except (RuntimeError, OSError, ValueError):
        return None


def _held_by(cwd, root):
    """The user's root as cwd spells it. Check spelling too: a share may reuse one file id."""
    if cwd.is_relative_to(root):
        return root

    def key(path):
        return unicodedata.normalize('NFC', str(path)).casefold()
    expected = key(root)
    alike = next((folder for folder in (cwd, *cwd.parents) if key(folder) == expected), None)
    if alike is None:
        return None
    from beyin_v3_kapi import fs_id
    identity = fs_id(alike)
    if identity is None or identity != fs_id(root):
        return None
    home = Path.home()
    return None if any(fs_id(folder) == identity for folder in (home, *home.parents)) else alike


def repo_root(cwd, roots):
    """Deepest owning root, unless cwd starts there or crosses another git boundary."""
    if cwd is None:
        return None
    owners = (_held_by(cwd, root) for root in roots)
    owner = max(filter(None, owners), default=None, key=lambda root: len(root.parts))
    if owner is None or cwd == owner:
        return None
    with contextlib.suppress(OSError):
        if (owner / '.git').exists():
            for folder in (cwd, *cwd.parents):
                if folder == owner:
                    return owner
                if (folder / '.git').exists():
                    break
    return None


def bridge_roots(harness, state, vault, home=None):
    """The --project-root folders of this state's own installed global bridge (read only, never executed)."""
    if harness not in ('claude', 'codex'):
        return []
    try:
        _, settings = _settings_snapshot(global_hook_path(harness, home=home))
        want = (Path(state).resolve(), Path(vault).resolve())
        roots = []
        for _, handler in _handlers(settings.get('hooks')):
            for command in _bridge_commands(handler):
                if not command:
                    continue
                arguments = hook_arguments(command)
                if _owner_binding(arguments) != want:
                    continue
                for flag, value in zip(arguments, arguments[1:]):
                    if flag == '--project-root':
                        path = Path(value)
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
        # Composed first: a separate mark is not alphanumeric and would be dropped.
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
    path = Path(state) / 'project-context.json'
    from beyin_v3_sync import atomic
    atomic(path, json.dumps({'schema': 1, 'enabled': bool(enabled)}))
    return bool(enabled)


def _visible(record):
    from beyin_v3 import _trusted_record, effective_visibility
    return effective_visibility(record) in ('public', 'internal') and _trusted_record(record)


def _fresh(vault, record, check_link=None):
    """Indexed source still exists inside the vault and matches the indexed hash.

    check_link is MemoryStore._link_check(): a note moved into a private or excluded folder can
    leave a link at its old path, with the indexed path and bytes unchanged until the next sync.
    """
    # A note moved to a private folder may leave a link with the same path and hash.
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


def review_notice(vault, state, store=None):
    with contextlib.suppress(Exception):
        from beyin_v3_projections import review_health
        if store is None:
            from beyin_v3 import MemoryStore
            store = MemoryStore(state, vault, read_only=True, busy_timeout=0.5)
        review = review_health(store, source_verified=True)
        due = review.get('due') or []
        if review.get('due_count') and due:
            oldest = min(item['review_at'] for item in due if item.get('review_at'))
            return f'Due reviews: {review["due_count"]}; oldest {oldest}.\n'
    return ''


def project_context(vault, state, project_id, project_name, budget=1200, today_iso=None, other_count=True, tasks=True):
    """This project's receipt and due tasks. For other projects at most a count, never titles."""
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
    uri = database.resolve().as_uri() + '?mode=ro'
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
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
                # Never match by name when an id is present, even if invalid.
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
    return path.is_relative_to(vault) or any((p / '.beyin-runtime.json').exists() for p in (path, *path.parents))


def eligible(cwd, vault, roots):
    if cwd is None or not cwd.is_dir() or vault_owned(cwd, vault):
        return False
    return any(_held_by(cwd, root) is not None for root in roots)


# Not imported: hook commands are written and read back with only this file present.
_PS_QUOTES = "'‘’‚‛"
_PS_ESCAPE = str.maketrans({quote: quote * 2 for quote in _PS_QUOTES})


def _powershell_literal(value):
    return "'" + str(value).translate(_PS_ESCAPE) + "'"


# Older bridges and the vault hooks repeat the script path before the argument list.
_POWERSHELL_GUARD_RE = _pattern(r"if \(-not (?:\(Test-Path -LiteralPath '(?:[^']|'')*' -PathType Leaf\)"
                                r"|\[IO\.File\]::Exists\('(?:[^']|'')*'\))\) \{ exit 0 \}; ")


def _powershell_unescape(value):
    for quote in _PS_QUOTES:
        value = value.replace(quote * 2, quote)
    return value


def shell_command(argv):
    """The guard exits zero if a moved vault lost its script. Exit 2 would block prompts."""
    if any(any(c in str(value) for c in '\r\n\x00') for value in argv):
        raise ValueError('Unsupported command path')
    if os.name != 'nt':
        return f'test -f {shlex.quote(str(argv[1]))} && exec {shlex.join(map(str, argv))} ; exit 0'
    # Only ConstrainedLanguage needs Test-Path, which can load a module on every event.
    python, file, *args = map(_powershell_literal, argv)
    script = (f'$py={python}; $file={file}; '
              '$exists = if ("FullLanguage" -eq $ExecutionContext.SessionState.LanguageMode) '
              '{ [IO.File]::Exists($file) } else { Test-Path -LiteralPath $file -PathType Leaf }; '
              'if (-not $exists) { exit 0 }; & $py $file ' + ' '.join(args) + '; exit $LASTEXITCODE')
    encoded = base64.b64encode(script.encode('utf-16le')).decode()
    system = Path(os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or r'C:\Windows')
    launcher = str(system / 'System32/WindowsPowerShell/v1.0/powershell.exe').replace('\\', '/')
    return subprocess.list2cmdline([launcher]) + ' -NoProfile -NonInteractive -EncodedCommand ' + encoded


_HOOK_FILES = {'antigravity': (None, '.gemini/config', 'hooks.json'),
               'codex': ('CODEX_HOME', '.codex', 'hooks.json'),
               'claude': ('CLAUDE_CONFIG_DIR', '.claude', 'settings.json')}


def global_hook_path(harness, home=None):
    if harness == 'opencode':
        return global_opencode_plugin_path(home=home)
    if harness not in _HOOK_FILES:
        raise ValueError(f'Unsupported harness: {harness}')
    variable, folder, name = _HOOK_FILES[harness]
    custom = os.environ.get(variable) if variable and home is None else None
    if custom:
        return Path(custom).resolve() / name
    return (Path.home() if home is None else Path(home)).resolve() / folder / name


def global_gemini_md_path(home=None):
    return global_hook_path('antigravity', home).with_name('GEMINI.md')


def global_opencode_plugin_path(home=None):
    if home is not None:
        config = Path(home).resolve() / '.config'
    else:
        config = Path(os.environ.get('XDG_CONFIG_HOME') or (Path.home() / '.config')).resolve()
    return config / 'opencode/plugins/beyin-v3-bridge.js'


def global_opencode_settings_path(home=None):
    return global_opencode_plugin_path(home=home).parent.parent / 'beyin-v3-bridge.json'


# A project name in an old block may contain a marker. Only a line of its own counts.
GEMINI_BLOCK = _pattern(r"^<!-- beyin-v3-bridge:start -->[ \t\r]*$.*?^<!-- beyin-v3-bridge:end -->[ \t\r]*$",
                          re.S | re.M)
_GEMINI_SPAN = _pattern(r"(?:\r?\n)*" + GEMINI_BLOCK.pattern + r"(?:\r?\n)*", re.S | re.M)
_GEMINI_LEGACY_LINE = _pattern(r"^Vault konumu(?: \(veri\))?:", re.M)
_GEMINI_STRAY = _pattern(r"^(?:<!-- beyin-v3-bridge:(?:start|end) -->[ \t\r]*|Vault konumu \(veri\):.*)$", re.M)


def _read_gemini_md(path):
    """Read text and determine ownership together. A pipe must never block doctor."""
    with contextlib.suppress(OSError, UnicodeError):
        if path.is_file():
            with path.open(encoding='utf-8', newline='') as handle:
                text = handle.read()
            bom = '\ufeff' if text.startswith('\ufeff') else ''
            text = text.removeprefix(bom)
            return bom, text, bool(_GEMINI_STRAY.search(GEMINI_BLOCK.sub('', text)))
    return '', None, path.exists()


def _rewrite_in_place(target, text, what, undo, check=None):
    """Keep hard links together, restoring the original bytes on a failed write."""
    payload = text.encode('utf-8')
    with target.open('r+b', buffering=0) as handle:
        original = handle.read()
        if check is not None:
            check(handle)
        handle.seek(0)
        handle.truncate(0)
        try:
            if handle.write(payload) != len(payload):
                raise OSError(f'Incomplete {what} write')
            os.fsync(handle.fileno())
        except OSError:
            handle.seek(0)
            if handle.write(original) != len(original):
                raise OSError(f'Incomplete {what} {undo}')
            handle.truncate()
            os.fsync(handle.fileno())
            raise


def _write_gemini_md(path, text):
    from beyin_v3_sync import atomic
    target = Path(path).resolve()
    if not target.parent.is_dir():
        raise FileNotFoundError(f'GEMINI.md folder is missing: {target.parent}')
    current = _global_json_stat(target)
    if current is not None and current.st_nlink > 1:
        return _rewrite_in_place(target, text, 'GEMINI.md', 'restore')

    original = None if current is None else target.read_bytes()

    def prepare_replace(staged):
        if current is not None:
            _copy_global_json_metadata(target, staged, current)

    def unchanged():
        if (target.read_bytes() if target.exists() else None) != original:
            raise OSError('GEMINI.md changed before write')

    atomic(target, text, prepare_replace=prepare_replace, before_replace=unchanged)


def _gemini_eol(text):
    return '\r\n' if '\r\n' in text else '\n' if '\n' in text else os.linesep


def gemini_md_content():
    """The user-level pointer Antigravity loads in every workspace: it must name no vault or project path."""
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


def _legacy_paths(text):
    return bool(text) and any(_GEMINI_LEGACY_LINE.search(m.group()) for m in GEMINI_BLOCK.finditer(text))


def gemini_md_has_paths(home=None):
    return _legacy_paths(_read_gemini_md(global_gemini_md_path(home))[1])


def gemini_md_unclear(home=None):
    return _read_gemini_md(global_gemini_md_path(home))[2]


def antigravity_pointer(state, home=None, vault=None):
    """Report a leftover pointer even if no handler remains."""
    _, text, unclear = _read_gemini_md(global_gemini_md_path(home))
    if not unclear and not _legacy_paths(text):
        return None
    target = global_hook_path('antigravity', home)
    owner = 'absent'
    if target.exists():
        try:
            data = _read_global_settings(target) if target.is_file() else None
        except ValueError:
            data = None
        owner = 'unidentified' if data is None else _bridge_owner('antigravity', state, data, vault)['state']
    return {'status': 'manual_cleanup' if unclear else 'legacy_paths', 'owner': owner}


def _backup_file(path, *, source=None):
    source = path if source is None else source
    if not source.is_file():
        return None
    raw = source.read_bytes()
    # Client settings can carry API keys: the copy is owner-only whatever the source mode or umask.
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


# Windows drops this provenance bit when copying an otherwise identical DACL.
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
    """The mandatory integrity label entries of path, b'' without one (header flags differ by themselves)."""
    raw = _windows_security_descriptor(path, 0x10)  # LABEL_SECURITY_INFORMATION
    start = int.from_bytes(raw[12:16], 'little')
    return raw[start + 8:start + int.from_bytes(raw[start + 2:start + 4], 'little')] if start else b''


def _windows_owner_name(path):
    """Best-effort account name, falling back to the numeric SID."""
    try:
        import ctypes
        from ctypes import byref, c_void_p, POINTER
        from ctypes.wintypes import BOOL, DWORD, LPDWORD, LPWSTR

        raw = _windows_security_descriptor(path, 0x01)
        advapi = ctypes.WinDLL('advapi32', use_last_error=True)
        get_owner = advapi.GetSecurityDescriptorOwner
        get_owner.argtypes = [c_void_p, POINTER(c_void_p), POINTER(BOOL)]
        get_owner.restype = BOOL
        sid = c_void_p()
        if not get_owner(raw, byref(sid), byref(BOOL())) or not sid.value:
            return None

        account = advapi.LookupAccountSidW
        account.argtypes = [LPWSTR, c_void_p, LPWSTR, LPDWORD, LPWSTR, LPDWORD, LPDWORD]
        account.restype = BOOL
        name_len, domain_len, sid_type = DWORD(), DWORD(), DWORD()

        def lookup(name, domain):
            return account(None, sid, name, byref(name_len), domain, byref(domain_len), byref(sid_type))

        lookup(None, None)  # ask for the required sizes
        if name_len.value:
            name = ctypes.create_unicode_buffer(name_len.value)
            domain = ctypes.create_unicode_buffer(max(domain_len.value, 1))
            if lookup(name, domain):
                return f'{domain.value}\\{name.value}' if domain.value else name.value

        convert = advapi.ConvertSidToStringSidW
        convert.argtypes = [c_void_p, POINTER(c_void_p)]
        convert.restype = BOOL
        text = c_void_p()
        if convert(sid, byref(text)) and text.value:
            try:
                return ctypes.wstring_at(text.value)
            finally:
                free = ctypes.WinDLL('kernel32', use_last_error=True).LocalFree
                free.argtypes = [c_void_p]
                free.restype = c_void_p
                free(text)
    except Exception:
        return None


def _copy_windows_security_metadata(source, staged):
    """Try copying the note's owner. The metadata gate below still refuses any difference."""
    import ctypes
    from ctypes import wintypes

    def _apply(parts, descriptor):
        set_security = ctypes.WinDLL('advapi32', use_last_error=True).SetFileSecurityW
        set_security.argtypes = [ctypes.c_wchar_p, wintypes.DWORD, ctypes.c_void_p]
        set_security.restype = wintypes.BOOL
        return bool(set_security(str(staged), parts, descriptor))

    descriptor = _windows_security_descriptor(source, 0x06)  # group + DACL
    # FAT and exFAT may refuse even a no-op write.
    if descriptor != _windows_security_descriptor(staged, 0x06):
        if not _apply(0x06, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())

    owner = _windows_security_descriptor(source, 0x01)  # owner
    if owner != _windows_security_descriptor(staged, 0x01):
        # A changed integrity label must still trigger the owner refusal.
        with contextlib.suppress(OSError):
            if _windows_label(source) == _windows_label(staged):
                _apply(0x01, owner)


def _check_windows_replacement_metadata(source, staged):
    """Refuse a rename if it would discard Windows access metadata or named streams."""
    import ctypes
    from ctypes import wintypes

    def same(parts):
        return _windows_security_descriptor(source, parts) == _windows_security_descriptor(staged, parts)

    # Only the combined owner/group/DACL read decides. Partial reads explain a refusal.
    if not same(0x07):
        try:
            owner_only = same(0x06) and not same(0x01)
        except OSError:
            owner_only = False
        if owner_only:
            source_owner = _windows_owner_name(source)
            staged_owner = _windows_owner_name(staged)
            target_owner = staged_owner or '<user>'
            if target_owner.startswith('S-1-'):
                # An account name that did not resolve; icacls takes a numeric SID only after '*'.
                target_owner = '*' + target_owner
            detail = ''
            if source_owner and staged_owner:
                detail = f' (source: {source_owner}, staged: {staged_owner})'
            raise OSError(
                f'Windows replacement has a different owner than the source ({source}){detail}; '
                f'source preserved. Set the owner to match the current session, then rerun: '
                f'icacls "{source}" /setowner "{target_owner}"'
            )
        try:
            group_only = same(0x05)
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
    with contextlib.suppress(OSError, AttributeError):
        os.chown(staged, current.st_uid, current.st_gid)

    mode = stat.S_IMODE(current.st_mode)
    if os.name == 'nt':
        _check_windows_replacement_metadata(source, staged)
        # A read-only staging file could neither replace the target nor be cleaned up.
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
    # On Windows stat and fstat can mean different things by ctime (CPython #157671).
    identity_time = (getattr(current, 'st_birthtime_ns', current.st_ctime_ns)
                     if os.name == 'nt' else current.st_ctime_ns)
    return (current.st_dev, current.st_ino, current.st_nlink, current.st_mode,
            current.st_mtime_ns, identity_time, current.st_size)


def _global_json_snapshot(path):
    resolved = path.resolve()
    return resolved, _global_json_stamp(_global_json_stat(resolved))


def _write_global_json(path, data, *, expected=None, text=None):
    from beyin_v3_sync import atomic
    path = Path(path)
    target = path.resolve()
    if text is None:
        text = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
    current = _global_json_stat(target)
    stamp = _global_json_stamp(current)

    def check_target():
        _check_snapshot(path, (target, stamp))

    if expected is not None:
        if expected != (target, stamp):
            raise OSError('Global settings changed before write')
        _backup_file(path, source=target)
        check_target()

    if current is not None and current.st_nlink > 1:
        def same_file(handle):
            if _global_json_stamp(os.fstat(handle.fileno())) != stamp:
                raise OSError('Global settings changed before write')
            check_target()
        return _rewrite_in_place(target, text, 'global settings', 'rollback', same_file)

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
    if arguments[:2] == ['test', '-f'] and arguments[3:5] == ['&&', 'exec'] and arguments[-3:] == [';', 'exit', '0']:
        return arguments[5:-3]
    return arguments


def _group_handlers(group):
    handlers = group.get('hooks', [group]) if isinstance(group, dict) else None
    return handlers if isinstance(handlers, list) else ()


def _handlers(events):
    for event, groups in events.items() if isinstance(events, dict) else ():
        for group in groups if isinstance(groups, list) else ():
            for handler in _group_handlers(group):
                if isinstance(handler, dict):
                    yield event, handler


def _bridge_commands(handler):
    # A non-bridge companion command makes this whole handler unsafe to replace.
    for field in ('command', 'commandWindows'):
        if field in handler:
            command = handler[field]
            yield command if 'beyin_v3_bridge.py' in _decoded_command(command) else None


def _flag(arguments, name):
    if arguments.count(name) == 1 and arguments[-1] != name:
        return arguments[arguments.index(name) + 1]
    return None


def _owner_binding(arguments):
    if not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments):
        return None
    state, vault = _flag(arguments, '--state'), _flag(arguments, '--vault')
    if state is not None and vault is not None:
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            state, vault = Path(state), Path(vault)
            if state.is_absolute() and vault.is_absolute():
                return state.resolve(), vault.resolve()
    return None


def _settings_path(harness, home=None):
    return global_opencode_settings_path(home=home) if harness == 'opencode' else global_hook_path(harness, home=home)


def bridge_owner(harness, state=None, home=None):
    _, settings = _settings_snapshot(_settings_path(harness, home))
    return _bridge_owner(harness, state, settings)


def _bridge_owner(harness, state, settings, vault=None):
    """A bridge of this state that calls another vault still installed (a copied vault that kept the state
    pin, not a move) is 'other', as in Kapı (#765)."""
    my_state = Path(state).resolve() if state is not None else None
    bindings = set()
    if harness == 'opencode':
        if settings.get('managed_by') == OPENCODE_MANAGED:
            bindings.add(_owner_binding(settings.get('command')))
    else:
        key = 'beyin-v3-bridge' if harness == 'antigravity' else 'hooks'
        for _, handler in _handlers(settings.get(key)):
            commands = list(_bridge_commands(handler))
            if any(commands):
                bindings.update(_owner_binding(hook_arguments(cmd)) if cmd else None for cmd in commands)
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
    """Report only a missing absolute path. Permission and network failures prove nothing."""
    if not isinstance(python, str) or not os.path.isabs(python):
        return False
    try:
        os.stat(python)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        pass  # The optional block never costs the startup instructions.
    return False


def global_bridge_paths(vault: Path, state: Path, only_harness=None, home=None) -> dict | None:
    """Read only: whether the global bridges bound to this state still run this vault. Another vault may
    legitimately own the user's bridge, so other commands and unreadable settings are passed over."""
    here, owner = vault.resolve(), state.resolve()
    expected = (here / '.claude/scripts/beyin_v3_bridge.py').resolve()
    stale, checked = [], 0

    def check(harness, event, python, script, arguments):
        nonlocal checked
        bound_state, bound_vault = _flag(arguments, '--state'), _flag(arguments, '--vault')
        if (bound_state is None or bound_vault is None or not Path(bound_state).is_absolute()
                or Path(bound_state).resolve() != owner):
            return
        same_vault = Path(bound_vault).resolve() == here
        same_script = Path(script).resolve() == expected and (harness != 'opencode' or expected.is_file())
        checked += 1
        for reason, same in (('other_vault', same_vault), ('other_script', same_script),
                             ('python_missing', not python_gone(python))):
            entry = {'harness': harness, 'event': event, 'reason': reason}
            if not same and entry not in stale:
                stale.append(entry)

    for harness in ('claude', 'codex', 'antigravity', 'opencode'):
        if only_harness and harness != only_harness:
            continue
        try:
            data = _read_global_settings(_settings_path(harness, home))
        except (OSError, ValueError):
            continue
        if harness == 'opencode':
            command = data.get('command')
            if (data.get('managed_by') == OPENCODE_MANAGED and isinstance(command, list) and command
                    and all(isinstance(value, str) for value in command)):
                check(harness, 'global', data.get('python'), command[0], command)
            continue
        for event, handler in _handlers(data.get('beyin-v3-bridge' if harness == 'antigravity' else 'hooks')):
            command = (handler.get('commandWindows', handler.get('command'))
                       if sys.platform == 'win32' else handler.get('command'))
            arguments = hook_arguments(command) if isinstance(command, str) else []
            script = next((arg for arg in arguments
                           if arg.replace('\\', '/').endswith('/beyin_v3_bridge.py')), None)
            if script is None:
                continue
            try:
                check(harness, event, arguments[0], script, arguments)
            except (OSError, ValueError, RuntimeError):
                continue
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
        with contextlib.suppress(Exception):
            return base64.b64decode(match.group(1)).decode("utf-16le")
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
    """Text of a .bak whose content is what uninstall leaves, so the user's own formatting comes back."""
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


def _drop_bridge(hooks_map, wanted=()):
    """Keep user handlers in order, including empty groups we did not touch."""
    total = 0
    for event, groups in list(hooks_map.items()):
        if not isinstance(groups, list):
            continue
        cleaned = []
        before = total
        for group in groups:
            handlers = _group_handlers(group)
            kept = [h for h in handlers if not (isinstance(h, dict) and any(_bridge_commands(h)))]
            total += len(handlers) - len(kept)
            if len(handlers) == len(kept):
                cleaned.append(group)
            elif kept:
                cleaned.append(dict(group, hooks=kept))
        if total != before:
            if cleaned or event in wanted:
                hooks_map[event] = cleaned
            else:
                del hooks_map[event]
    return total


def update_gemini_md(home=None):
    gemini_path = global_gemini_md_path(home=home)
    gemini_path.parent.mkdir(parents=True, exist_ok=True)
    block = gemini_md_content()
    bom, original, unclear = _read_gemini_md(gemini_path)
    if unclear:
        return gemini_path  # left alone; install reports the manual cleanup
    if original is not None:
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
    bom, original, unclear = _read_gemini_md(gemini_path)
    if unclear or original is None or not _GEMINI_SPAN.search(original):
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


def opencode_settings_content(vault, state, roots, events, context_chars):
    command = bridge_command(vault, state, 'opencode', roots, events, context_chars)
    return json.dumps({'managed_by': OPENCODE_MANAGED, 'schema': 1, 'python': sys.executable, 'command': command},
                      indent=2, ensure_ascii=False) + '\n'


def _managed_opencode_file(path):
    # The JSON owner comes from the settings snapshot. Only the plugin carries a marker.
    try:
        return path.suffix == '.js' and OPENCODE_MARKER in path.read_text(encoding='utf-8')
    except (OSError, ValueError):
        return False


def _state_in_vault(state, vault):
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


def _checked_roots(roots, vault, home=None):
    roots = [Path(p).expanduser().resolve() for p in roots]
    if any(not p.is_dir() for p in roots):
        raise ValueError('Project roots must exist')
    for p in roots:
        reason = refused_root(p, vault, home)
        if reason:
            raise ValueError(f'Project root is too broad ({reason}): {p}')
    return roots


def _configure_hooks(data, vault, state, harness, roots, events, context_chars, settings_file=None):
    command = [sys.executable, *bridge_command(vault, state, harness, roots, events, context_chars)]
    if harness == 'antigravity':
        data['beyin-v3-bridge'] = antigravity_groups(command, events)
    else:
        hooks_map = data.setdefault('hooks', {})
        if not isinstance(hooks_map, dict) or any(not isinstance(groups, list) for groups in hooks_map.values()):
            with about(settings_file):
                raise ValueError('Invalid global hooks configuration; preserved')
        wanted = hook_groups(shell_command(command), harness, events)
        # A narrower reinstall has to retire handlers for deselected events too.
        _drop_bridge(hooks_map, wanted)
        for event, group in wanted.items():
            hooks_map.setdefault(event, []).append(group)

    return data


def install_bridge(vault, state, harness, roots, events=None, context_chars=1500, home=None, *, replace=False, kapi=False, openbot_db=None):
    """kapi=True (`beyin.py kapi kur`): no --project-root, the bridge serves the folders in <state>/kapi.json."""
    vault = Path(vault).expanduser().resolve()
    if not vault.is_dir() or not 0 <= context_chars <= 4000:
        raise ValueError('Invalid vault or context budget')
    state = Path(state).expanduser().resolve()
    if _state_in_vault(state, vault):
        raise ValueError('Runtime state must be absolute and outside vault')
    if harness == 'openbot':
        from beyin_v3_openbot import install_openbot_bridge
        return install_openbot_bridge(vault, state, roots, openbot_db=openbot_db, home=home, replace=replace)
    if not roots and not kapi:
        raise ValueError('Project roots must exist')
    roots = _checked_roots(roots, vault, home)
    events = selected_events(harness, events)

    target = global_hook_path(harness, home=home)
    settings_path = _settings_path(harness, home)
    snapshot, data = _settings_snapshot(settings_path)
    owner_info = _bridge_owner(harness, state, data, vault)
    if owner_info['state'] in ('unidentified', 'mixed'):
        raise ValueError(f'Global bridge for {harness} has {owner_info["state"]} ownership; preserved')
    if owner_info['state'] == 'other' and not replace:
        raise ValueError(f'Global bridge for {harness} is already owned by another vault ({owner_info["owner_state"]}); use --replace to overwrite')

    def installed(gemini_path=None):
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
        if owner_info['state'] == 'other':
            result['replaced_owner'] = owner_info['owner_state']
        return result

    if harness == 'opencode':
        plugin_snapshot = _global_json_snapshot(target)
        files = ((settings_path, snapshot, data.get('managed_by') == OPENCODE_MANAGED,
                  opencode_settings_content(vault, state, roots, events, context_chars)),
                 (target, plugin_snapshot, _managed_opencode_file(plugin_snapshot[0]),
                  OPENCODE_PLUGIN))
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
        # Settings first: a running plugin reads them on the next event.
        for path, previous, _, content in files:
            if previous[1] is None or path.read_bytes() != content.encode('utf-8'):
                check_files()
                _backup_file(path)
                atomic(path, content, before_replace=check_files)
                new_snapshot = _global_json_snapshot(path)
                if path.read_bytes() != content.encode('utf-8'):
                    raise OSError('Global bridge path changed after write')
                _check_snapshot(path, new_snapshot)
                snapshots[path] = new_snapshot
        return installed()

    target.parent.mkdir(parents=True, exist_ok=True)
    settings_file = snapshot[0]
    _configure_hooks(data, vault, state, harness, roots, events, context_chars, settings_file)
    text = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
    if not settings_file.is_file() or settings_file.read_bytes() != text.encode('utf-8'):
        _write_global_json(target, data, expected=snapshot, text=text)
    else:
        _check_snapshot(target, snapshot)
    # A Kapı-only install (no roots) writes no GEMINI.md pointer.
    return installed(update_gemini_md(home=home) if harness == 'antigravity' and roots else None)


def uninstall_bridge(harness, home=None, *, state=None, roots=None, vault=None):
    if harness == 'openbot':
        from beyin_v3_openbot import uninstall_openbot_bridge
        return uninstall_openbot_bridge(roots, vault=vault, home=home)
    target = global_hook_path(harness, home=home)
    settings_path = _settings_path(harness, home)
    snapshot, data = _settings_snapshot(settings_path)
    owner = _bridge_owner(harness, state, data, vault)['state'] if state is not None else None
    # With no Beyin handler left at all, the GEMINI.md block has no owner to keep it.
    pointer = harness == 'antigravity' and owner in (None, 'mine', 'absent')
    mine = owner in (None, 'mine')
    removed_count = 0
    if mine and harness == 'opencode':
        plugin_snapshot = _global_json_snapshot(target)
        plugin_managed = _managed_opencode_file(plugin_snapshot[0])
        settings_managed = data.get('managed_by') == OPENCODE_MANAGED
        _check_snapshot(settings_path, snapshot)
        _check_snapshot(target, plugin_snapshot)
        # Scoped removal needs settings ownership as well as the plugin marker.
        if settings_managed and not settings_path.is_symlink():
            remove_file(settings_path, recheck=lambda: _check_snapshot(settings_path, snapshot))
            removed_count += 1
            snapshot = (snapshot[0], None)
        if plugin_managed and not target.is_symlink() and (state is None or removed_count):
            _check_snapshot(settings_path, snapshot)
            _check_snapshot(target, plugin_snapshot)
            remove_file(target, recheck=lambda: _check_snapshot(target, plugin_snapshot))
            removed_count += 1
    elif mine and snapshot[1] is not None:
        if harness == 'antigravity':
            removed_count = int('beyin-v3-bridge' in data)
            data.pop('beyin-v3-bridge', None)
        elif isinstance(data.get('hooks'), dict):
            removed_count = _drop_bridge(data['hooks'])
            if removed_count and not data['hooks']:
                del data['hooks']
        if removed_count:
            text = _backup_text(target, lambda raw: _settings_value(json.loads(raw.removeprefix('\ufeff')))
                                == _settings_value(data))
            if (text is None and not data and not target.is_symlink()
                    and target.stat().st_nlink == 1 and os.access(target, os.W_OK)):
                _check_snapshot(target, snapshot)
                target.unlink()  # install made this file: an existing one has its backup
            else:
                _write_global_json(target, data, expected=snapshot, text=text)

    if pointer:
        removed_count += remove_gemini_md(home=home)
    result = {
        'status': 'uninstalled', 'harness': harness, 'hook_file': str(target), 'removed_count': removed_count,
    }
    if pointer and gemini_md_unclear(home=home):
        result['gemini_md_manual_cleanup'] = str(global_gemini_md_path(home=home))
    return result


RUNTIME_PIN_BYTES = 64 * 1024  # the installer writes about a hundred bytes


def _runtime_pin_bytes(vault):
    """Read a bounded, regular file only, as in beyin.py. A pipe would block the hook."""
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
    from beyin_v3 import default_state, resolve_state

    pinned = Path(raw_state)
    if not pinned.expanduser().is_absolute():
        return default_state(vault).resolve()
    return resolve_state(vault, pinned)


def utf8_result():
    """Let stdout take a management result, which names the project roots as typed: a pipe or a file gets
    UTF-8 (Windows would use the ANSI code page), and what a terminal cannot show is escaped."""
    if hasattr(sys.stdout, 'reconfigure'):
        with contextlib.suppress(OSError, ValueError):
            if sys.stdout.isatty():
                sys.stdout.reconfigure(errors='backslashreplace')
            else:
                sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')


def _read_payload():
    if hasattr(sys.stdin, 'reconfigure'):
        sys.stdin.reconfigure(encoding='utf-8-sig', errors='replace')
    payload = json.loads(sys.stdin.read(1_000_000).lstrip('\ufeff').strip() or '{}')
    if not isinstance(payload, dict):
        raise ValueError('Invalid hook payload')
    return payload


def _arguments(argv):
    import argparse
    # Python 3.14 argparse would name `python -m <module>` here.
    prog = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else 'beyin_v3_bridge.py'
    parser = argparse.ArgumentParser(prog=prog, description=__doc__)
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

    managing = args.print_config + args.install + args.uninstall
    if managing > 1:
        parser.error('--print-config, --install, and --uninstall are mutually exclusive')
    if argv is None and managing:
        utf8_result()  # a call with arguments leaves the stream to its caller

    if args.uninstall and args.harness == 'openbot' and not args.project_root:
        parser.error('--project-root is required with --uninstall for openbot')
    if not args.uninstall and not (managing and args.harness == 'pi'):
        if not args.vault:
            parser.error('--vault is required')
        if not args.project_root and managing:
            parser.error('--project-root is required')
    return args, managing


def main(argv=None):
    # Return argparse exits to embedders. A SystemExit in a real command still propagates.
    try:
        args, managing = _arguments(argv)
    except SystemExit as exc:
        return exc.code

    harness = args.harness
    quiet = '{"decision":"stop"}' if harness == 'antigravity' and args.native_event == 'Stop' else '{}'

    def answer(result=None, *, escape=False):
        if result is None:
            print(quiet)
        elif managing:
            print(json.dumps(result, indent=2, ensure_ascii=escape))
        else:
            print(json.dumps(result))
        return 0

    try:
        if harness == 'pi' and managing:
            raise ValueError('Pi uses the installed extension with --beyin-project-root, not hook JSON')
        if args.uninstall:
            if harness == 'openbot':
                return answer(uninstall_bridge(harness, vault=args.vault, roots=args.project_root))
            target_state = args.state.expanduser() if args.state else None
            vault_dir = args.vault.expanduser().resolve() if args.vault else None
            if not target_state and vault_dir:
                try:
                    pinned_state = json.loads(_runtime_pin_bytes(vault_dir).decode('utf-8-sig'))['state']
                except (OSError, ValueError, RecursionError, KeyError, TypeError):
                    pinned_state = None
                if isinstance(pinned_state, str):
                    target_state = _resolve_runtime_state(vault_dir, pinned_state)
            if target_state is None:
                raise ValueError('Uninstall requires --state or a vault with installed runtime settings')
            return answer(uninstall_bridge(harness, state=target_state, vault=vault_dir))

        if (not args.project_root and args.state is None) or (harness == 'openbot' and not managing):
            return answer()

        payload = None
        if harness == 'antigravity' and not managing:
            # Skip model calls and non-idle pauses before any paths or hook imports.
            payload = _read_payload()
            native = args.native_event or payload.get('hookEventName')
            if native == 'Stop':
                quiet = '{"decision":"stop"}'
                if payload.get('fullyIdle') is not True:
                    return answer()
            if native == 'PreInvocation' and payload.get('invocationNum') != 0:
                return answer()

        vault = args.vault.expanduser().resolve()
        if not vault.is_dir() or not 0 <= args.context_chars <= 4000:
            raise ValueError('Invalid vault or context budget')
        if args.state:
            state = args.state.expanduser()
        else:
            with about(vault / '.beyin-runtime.json'):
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
        if args.install:
            result = install_bridge(vault, state, harness, args.project_root, args.event, args.context_chars,
                                    replace=args.replace, openbot_db=args.openbot_db)
            return answer(result)
        if harness == 'openbot':
            from beyin_v3_openbot import plan_openbot_bridge
            result = plan_openbot_bridge(vault, args.project_root, replace=args.replace, openbot_db=args.openbot_db)
            return answer(result)
        if args.print_config:
            roots = _checked_roots(args.project_root, vault)
            events = selected_events(harness, args.event)
            if harness == 'opencode':
                result = {'plugin': str(global_opencode_plugin_path()), 'content': OPENCODE_PLUGIN,
                          'settings': str(global_opencode_settings_path()),
                          'settings_content': opencode_settings_content(vault, state, roots, events, args.context_chars)}
                return answer(result)
            result = _configure_hooks({}, vault, state, harness, roots, events, args.context_chars)
            return answer(result, escape=True)

        # A deleted root covers nothing, but must not silence the remaining roots and links.
        roots = [p for p in (p.expanduser().resolve() for p in args.project_root or ()) if p.is_dir()]
        events = selected_events(harness, args.event)
        links = []
        if harness != 'pi' and Path(__file__).resolve() == (vault / '.claude/scripts/beyin_v3_bridge.py').resolve():
            from beyin_v3_kapi import read_links
            links = read_links(state, vault, harness)
        if not roots and not links and harness != 'pi':
            return answer()

        if payload is None:
            payload = _read_payload()
        opt_out = opened = False
        if harness == 'antigravity':
            from beyin_v3_hook import (has_opt_out, antigravity_tool_input, antigravity_session_marker, antigravity_continued_stop,
                                       antigravity_abnormal_stop, antigravity_subagent_root, _antigravity_nonhuman_start,
                                       _antigravity_nonhuman_turn)
            main_id = antigravity_subagent_root(payload)
            if main_id:
                if native != 'PostToolUse':
                    return answer()
                payload['conversationId'] = main_id  # the main conversation owes the receipt for this write
            conversation = payload.get('conversationId')
            marker = (antigravity_session_marker(state, json.dumps(['bridge', conversation, payload.get('workspacePaths')]))
                      if isinstance(conversation, str) and conversation else None)
            if native == 'SessionStart':
                first = not _antigravity_nonhuman_start(payload)
            elif native == 'PreInvocation':
                opened = marker is not None and marker.exists()
                opt_out = has_opt_out(payload.get('lastUserInput'))
                first = (opt_out or not opened) and not _antigravity_nonhuman_turn(payload, native)
            elif native == 'PostToolUse':
                payload['tool_input'] = antigravity_tool_input(payload)
                first = payload['tool_input'] is not None
            else:
                first = (native == 'Stop'
                         and not antigravity_abnormal_stop(payload)  # before any transcript read
                         and not _antigravity_nonhuman_turn(payload, native))
            paths = payload.get('workspacePaths')
            if not first or not isinstance(paths, list) or not paths:
                return answer()
            if not all(isinstance(p, str) and Path(p).is_absolute() for p in paths):
                return answer()
            if native == 'Stop' and antigravity_continued_stop(payload):
                payload['stop_hook_active'] = True  # a Stop that ends work a Stop hook asked for
            payload.update(hook_event_name=ANTIGRAVITY_NATIVE[native], session_id=conversation)
        event = payload.get('hook_event_name')
        # Pi forwards every prompt for [kaydetme]. Claude forwards only when opted in.
        prompt_hook = event == NEXT_PROMPT_EVENT and harness in ('claude', 'pi') and 'Stop' in events
        if not (prompt_hook or event in handled_events(harness, events)):
            return answer()
        if payload.get('no_memory') is True or os.environ.get('BEYIN_V3_INTERNAL') or os.environ.get('BEYIN_V3_SKIP') == '1':
            return answer()
        original_session = payload.get('session_id')
        if not isinstance(original_session, str) or original_session in ('', 'unknown'):
            return answer()
        if harness == 'antigravity':
            folders = [Path(p).resolve(strict=True) for p in paths]
            cwd = folders[0]
        else:
            # The OpenCode service directory has no relation to the session.
            if harness == 'opencode' and not isinstance(payload.get('cwd'), str):
                return answer()
            cwd = working_directory(payload, harness)
            folders = [cwd]
        link = None
        if links:
            from beyin_v3_kapi import linked_root
            link = linked_root(folders, vault, links)
        # Both routes exclude vault-owned folders and must cover every workspace.
        if link is None and not all(eligible(folder, vault, roots) for folder in folders):
            return answer()
        from beyin_v3_preferences import read
        settings = read(vault)
        if not settings['auto_sync'] and not opt_out and event != NEXT_PROMPT_EVENT:
            return answer()
        if (settings['auto_sync'] and harness == 'antigravity' and native in ('SessionStart', 'PreInvocation')
                and marker is not None):
            with contextlib.suppress(OSError):
                from beyin_v3_hook import atomic
                atomic(marker, {'at': time.time()})
        # Equal session ids in different projects or generations of a grant are unrelated.
        # Per project, so that equal session IDs in two projects do not satisfy each other's receipts. A
        # linked folder is named by its grant id: nothing recorded under an old grant reaches a new one.
        payload['cwd'] = str(cwd)
        owner = repo_root(cwd, roots) if link is None and harness != 'antigravity' else None
        scope = link['id'] if link else str(owner or cwd)
        grant_origin = None
        if link:
            grant_origin = dict(project=link['project'], project_id=link['id'])
        elif owner is not None:
            grant_origin = origin({'cwd': scope}, harness, vault)
        payload['session_id'] = json.dumps([scope, original_session])
        if not settings['auto_sync']:
            # As in the vault's own hook: nothing runs, but [kaydetme] is still kept for chat trace.
            from beyin_v3_hook import receipt_reminder
            if opt_out:
                payload.update(prompt=payload['lastUserInput'])
            receipt_reminder(payload, state, harness, NEXT_PROMPT_EVENT, vault=vault, gate=False)
            return answer()
        if event == 'SessionStart':
            from beyin_v3_writelog import remember_bridged
            remember_bridged(state, harness, original_session, payload['session_id'])
        if payload.get('event_id'):
            payload['event_id'] = json.dumps([harness, scope, event, payload['event_id']])
        # The hook reads Antigravity's session from conversationId; keep the namespaced one.
        payload['conversationId'] = payload['session_id']
        # Markers use the full digest. Receipt commands use its first 24 characters.
        receipt_marker = _prompt_marker(state, payload, '')
        session = receipt_marker.name[:24]
        pending = receipt_marker.with_suffix('.pending-context-fill')
        cli = [sys.executable, str(vault / 'beyin.py')]
        if os.name == 'nt':
            command = '& ' + ' '.join(_powershell_literal(v) for v in cli)
        else:
            command = shlex.join(cli)
        from beyin_v3_hook import main as hook_main, output_context, receipt_reminder
        from beyin_v3_preferences import receipt_gate_enabled
        gate = receipt_gate_enabled(vault)

        def remind(payload, event):
            return receipt_reminder(payload, state, harness, event, vault=vault, bridge_cli=command,
                                    grant_origin=grant_origin, gate=gate)
        if opt_out:
            # Antigravity has no UserPromptSubmit: its PreInvocation carries the person's [kaydetme].
            remind(dict(payload, hook_event_name=NEXT_PROMPT_EVENT, prompt=payload['lastUserInput']), NEXT_PROMPT_EVENT)
            if opened:
                return answer()  # the conversation already had its opening
        if event in (EDIT_EVENT, NEXT_PROMPT_EVENT):
            # Outside edits and deferred prompts only manage reminders, never checkpoints.
            reminder = remind(payload, event)
            if event == EDIT_EVENT:
                return answer()
            context = reminder.get('context') if isinstance(reminder, dict) else None
            from beyin_v3_hook import is_synthetic_prompt
            if pending.is_file() and not is_synthetic_prompt(payload):
                try:
                    reason = pending.read_text(encoding='utf-8').strip()
                    remove_file(pending, waits=())
                except (OSError, UnicodeError):
                    reason = ''
                if reason:
                    note = 'Reminder from the previous turn: ' + reason
                    context = context + '\n' + note if context else note
            return answer(output_context(harness, event, context) if context else None)
        previous_argv, previous_stdin = sys.argv, sys.stdin
        try:
            sys.argv = ['beyin_v3_hook.py', '--vault', str(vault), '--state', str(state),
                        '--harness', harness, '--metadata-only']
            sys.stdin = io.StringIO(json.dumps(payload))
            with contextlib.redirect_stdout(io.StringIO()):
                hook_main(grant_origin=grant_origin, gate=gate)
        finally:
            sys.argv, sys.stdin = previous_argv, previous_stdin
        if harness == 'claude' and (state / 'context-fill').is_dir() and (
                event in ('SessionEnd', 'PreCompact') or (event == 'SessionStart' and payload.get('source') == 'compact')):
            from beyin_v3_context_fill import reset_session_state
            reset_session_state(state, payload['session_id'])
            remove_file(pending, waits=())  # the count is stale now
        if event == 'Stop':
            reminder = remind(payload, event)
            if gate and not reminder and harness in ('claude', 'antigravity') and (state / 'context-fill.json').is_file():
                from beyin_v3_context_fill import context_fill_reminder
                reminder = context_fill_reminder(payload, state, harness, event, transcript_session=original_session)
                if reminder and harness == 'claude' and receipt_marker.with_suffix('.prompt').is_file():
                    with contextlib.suppress(OSError, KeyError, TypeError):
                        write_file(pending, reminder['reason'].encode('utf-8'), durable=False, waits=())
                        reminder = None
            return answer(reminder or None)
        # Never inject Companion/history into an unrelated repository: the agent asks for scoped context.
        if event != 'SessionStart' or not args.context_chars or settings['context_mode'] == 'off':
            return answer()
        from beyin_v3_companion import receipt_header
        lookup = ''
        if link:
            project = link['project']
            label = json.dumps(project, ensure_ascii=False)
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
                  f'harness={harness}.\n'
                  + review_notice(vault, state) +
                  f'Beyin CLI: {command}\n'
                  'Prefix commands with that CLI.\n'
                  f'{lookup}')
        if gate:
            prefix += 'After meaningful authorized work: 1) note-create '
            note = ('(set metadata.project as above for project notes), ' if project else
                    'with stdin JSON {"source":"knowledge/concepts/NAME.md","text":"..."} '
                    'keeps the result or lasting learning, ')
            suffix = (f'2) receipt --harness {harness} --session {session} --event-id EVENT_ID --summary "Work result" --ref PATH --json.\n'
                      'EVENT_ID unique; PATH an existing vault-relative source such as that note, repeatable; --summary-file FILE reads UTF-8. '
                      'JSON alternative: --file RECEIPT.json with event_id, summary, refs, session. ')
        else:
            note = ''
            suffix = 'Follow the vault owner workflow for handoff. '
        suffix += ('Read vault sources before claiming facts. Do not infer completion from checkpoints. '
                   'Do not copy external project files or transcripts without authorization. No-memory requests take precedence.')
        block = ''
        if link:
            with contextlib.suppress(Exception):
                # The approved block is included whole or left out.
                from beyin_v3_kapi import project_block
                extra = project_block(vault, state, link)
                if extra and len(prefix + note + suffix) + 2 + len(extra) <= args.context_chars:
                    block = '\n\n' + extra
        if gate and project:
            # Fall back to the short example if the full one would displace the summary.
            example = {'source': 'knowledge/concepts/NAME.md', 'text': '...', 'metadata': {'project': project}}
            scoped = ('with stdin JSON ' + json.dumps(example, ensure_ascii=False, separators=(',', ':'))
                      + ' for project notes, ')
            if len(prefix + scoped + suffix + block) <= args.context_chars:
                note = scoped
        if link:
            for also in (' --also "same topic in synonyms and English"', ''):
                recall = f'\nFor recall within this project: context "topic"{also} --project {shlex.quote(link["project"])} --json.'
                if len(prefix + note + suffix + recall + block) <= args.context_chars:
                    suffix += recall
                    break
        text = prefix + note + suffix + block
        if not link and read_project_context(state):
            with contextlib.suppress(Exception):
                proj_info = grant_origin or origin(payload, harness, vault)
                rem_budget = min(1200, max(0, args.context_chars - len(text) - 2))
                extra = project_context(vault, state, proj_info.get('project_id', ''), proj_info.get('project', ''),
                                        budget=rem_budget)
                if extra:
                    text = text + '\n\n' + extra
        # Do not cut a command, path or JSON token in half for a small budget.
        return answer(output_context(harness, event, text) if len(text) <= args.context_chars else None)
    except Exception as exc:
        if managing:
            found = explain(exc)
            print(f'Bridge error: {exc}' + ('\n' + found['hint'] + '\nDosya: ' + found['file'] if found else ''), file=sys.stderr)
            return 1
        return answer()  # Never block the host or expose a path/payload in an error.


if __name__ == '__main__':
    raise SystemExit(main())
