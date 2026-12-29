"""Triage and digestion routines: inbox scanning, stale tasks, and weekly knowledge digest."""
from __future__ import annotations

from contextlib import suppress
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import time
from types import SimpleNamespace
import unicodedata

from beyin_v3_hygiene import (
    CODE_DIRS, flat_front_value, fold, inbox_report,
    iso_date_text, read_head, read_inbox_settings, sensitive_excluded, sensitive_source,
)


def _is_safe_file(path: Path) -> bool:
    return not path.name.startswith('.') and not path.name.endswith('~') and stat.S_ISREG(path.lstat().st_mode)


def _front_values(text: str, keys: tuple[str, ...], fold_values: bool = True) -> dict[str, str]:
    """Frontmatter values for given keys from JSON or flat YAML."""
    text = text.lstrip('\ufeff')  # Notepad's UTF-8 BOM; sync's parser strips it before the --- line too
    if not text.startswith('---'):
        return {}
    lines = text.splitlines()
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        return {}
    header = '\n'.join(lines[1:end]).strip()
    if header.startswith('{'):
        try:
            data = json.loads(header)
            return {k: (fold(str(data[k])).strip() if fold_values else str(data[k]).strip())
                    for k in keys if k in data and data[k] is not None}
        except Exception:
            return {}
    from beyin_v3_sync import _BLOCK_START, _block_text
    found = {}
    for number, line in enumerate(lines[1:end], 2):
        m = re.fullmatch(r'([^\W\d][\w-]*):[ \t]*(.*)', line.rstrip())
        if m and m[1] in keys and m[1] not in found:
            if _BLOCK_START.fullmatch(m[2]):  # `title: >-` with its text on the lines below
                value = ' '.join((_block_text(lines[:end], number, m[2][0] == '>')[0] or '').split())
            else:
                value = flat_front_value(m[2])
            if value is not None:
                found[m[1]] = fold(value).strip() if fold_values else value.strip()
    return found


def _parse_timestamp(val: str) -> float | None:
    """Calendar dates are local. Timestamps default to UTC."""
    if not isinstance(val, str):
        return None
    text = val.strip()
    stamp = re.fullmatch(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|([+-]\d{2}:?\d{2}))?', text)
    try:
        if stamp:
            # An impossible offset ends here: the date searches below could match a part of the timestamp.
            if stamp[1] and not re.fullmatch(r'[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9]', stamp[1]):
                return None
            moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
            return (moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment).timestamp()
        # A date may have a label or wiki link around it, but is no part of a longer number.
        day = re.search(r'(?<!\d)(?:\d{1,2}[-/. ]\d{1,2}[-/. ]\d{4}|\d{4}[-/]\d{2}[-/]\d{2})(?!\d)', text)
        match = re.match(r'(\d{4})-(\d{2})-(\d{2})(?!\d)(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?',
                         iso_date_text(text) or day and iso_date_text(day[0].replace(' ', '.')) or '')
        return datetime(*(int(part) for part in match.groups() if part),
                        tzinfo=timezone.utc if match[4] else None).timestamp() if match else None
    except (ValueError, OverflowError, OSError):
        return None


def _first_date(values, keys):
    dates = (_parse_timestamp(values.get(key)) for key in keys)
    return next((stamp for stamp in dates if stamp is not None), None)


def _path_key(path: Path) -> tuple:
    try:
        path = path.resolve()
        st = path.stat()
        return st.st_dev, st.st_ino, str(path).lower()
    except OSError:
        return (str(path).lower(),)


def _inbox_error_code(value):
    codes = ('PermissionError', 'FileNotFoundError', 'NotADirectoryError', 'IsADirectoryError',
             'OSError', 'UnicodeDecodeError', 'ValueError', 'TypeError', 'RuntimeError',
             'ImportError', 'RecursionError', 'not_found')
    return value if value in codes else 'scan_error'


def _inbox_unavailable(reason, error=None):
    report = {'count': 0, 'oldest_days': None, 'attention': True, 'folders': [],
              'status': 'unavailable', 'reason': reason}
    if error is not None:
        report['error'] = _inbox_error_code(error)
    return report


def scan_inbox(vault: Path, now: float, state: Path | None = None, *, include_note=None) -> dict:
    vault = Path(vault).resolve()
    folders = None
    if state is not None:
        try:
            cfg, valid = read_inbox_settings(state)
        except Exception as exc:
            return _inbox_unavailable('inbox_settings_unreadable', type(exc).__name__)
        if not valid:
            return _inbox_unavailable('inbox_settings_invalid')
        folders = cfg.get('folders')

    try:
        rep = inbox_report(vault, state=state, now=now, folders=folders, include_note=include_note)
        folder_rows = rep.get('folders', [])
        result = {
            'count': sum(row.get('notes', 0) for row in folder_rows),
            'oldest_days': max((row['oldest_days'] for row in folder_rows if row.get('oldest_days') is not None),
                               default=None),
            'attention': rep.get('attention', False),
            'folders': folder_rows,
            'has_yakala': any((vault / client / 'skills/beyin-yakala/SKILL.md').is_file()
                              for client in ('.agents', '.claude', '.kiro')),
        }
        if rep.get('error') or any('error' in row for row in folder_rows):
            result.update(status='partial' if folder_rows else 'unavailable',
                          reason='inbox_scan_failed', attention=True)
            if rep.get('error'):
                result['error'] = _inbox_error_code(rep['error'])
            result['folders'] = [dict(row, error=_inbox_error_code(row['error']))
                                 if 'error' in row else row for row in folder_rows]
        return result
    except Exception as exc:
        return _inbox_unavailable('inbox_scan_failed', type(exc).__name__)


def _scan_exclusion_keys(vault, state):
    if state is None:
        return frozenset(), frozenset()
    from beyin_v3_index import exclusions, root_keys
    keys, report = exclusions(state, vault)
    return keys, root_keys(report)


def _scan_front_values(path, keys):
    """None when the header cannot be read closed: a private note with a BOM, a long, unterminated or
    unparseable header must not be treated as public."""
    from beyin_v3_sync import note_text, parse, raw_header_hides
    limit = 1024 * 1024
    with path.open(encoding='utf-8', errors='replace', buffering=8192) as handle:
        lines, remaining = [], limit
        while True:
            chunk = handle.readline(remaining + 1)
            if not chunk:
                return None if lines else {}
            # Use sync's logical boundaries, including NEL and Unicode line separators.
            for line in chunk.splitlines(keepends=True):
                if not lines and line.lstrip('\ufeff').strip() != '---':
                    unclear = line.lstrip('\ufeff').startswith(('\ufffd', '<<<<<<<'))
                    return None if unclear and raw_header_hides(path.read_bytes()[:limit], trust=True) else {}
                remaining -= len(line)
                if remaining < 0:
                    return None
                lines.append(line)
                if len(lines) > 1 and line.strip() == '---':
                    break
            else:
                continue
            break
    header = ''.join(lines)
    if '\ufffd' in header and raw_header_hides(path.read_bytes()[:limit], trust=True):
        return None
    try:
        # An indented separator may belong to a block. Let sync see what follows.
        metadata, _ = parse(header if line.startswith('---') else note_text(path.read_bytes()[:limit]))
    except (TypeError, ValueError, RecursionError):
        return None
    return {key: None if metadata[key] is None else fold(str(metadata[key])).strip()
            for key in keys if key in metadata and (metadata[key] is not None or key == 'visibility')}


def _scan_allowed(path, vault, excluded, onerror=None, *, index_walk_skips=(), root_excluded=frozenset()):
    from beyin_v3_index import dir_key
    try:
        parts = path.relative_to(vault).parts[:-1]
        # The index walk casefolds built-in names, while configured exclusions also fold Turkish i.
        if any(sensitive_excluded(part) or (dir_key(part) in excluded and part.casefold() not in index_walk_skips)
               for part in parts):
            return False
        if parts and dir_key(parts[0]) in root_excluded and parts[0].casefold() not in index_walk_skips:
            return False
        if not _is_safe_file(path):
            return False
        values = _scan_front_values(path, ('visibility', 'trust', 'trusted', 'status', 'durum', 'kind'))
        if values is None:
            return False
        from beyin_v3 import _untrusted, effective_visibility
        # Missing visibility defaults to internal, explicit null must stay out.
        return effective_visibility(values) in ('public', 'internal') and not _untrusted(values)
    except OSError as exc:
        if onerror is not None:
            onerror(exc)
        return False
    except ValueError:
        return False


def _notes_below(vault, state, onerror, *, tasks):
    """Walk only matching top-level folders. Deduplicate resolved junction targets."""
    from beyin_v3 import _path_redirected
    from beyin_v3_index import dir_key
    from beyin_v3_projections import is_distillation_path_excluded
    from beyin_v3_source_paths import stamped_copy
    excluded, root_excluded = _scan_exclusion_keys(vault, state)
    words = ('task', 'gorev') if tasks else ('knowledge', 'bilgi', 'decision', 'karar')
    try:
        entries = sorted(vault.iterdir())
    except OSError as exc:
        onerror(exc)
        entries = ()
    seen = set()
    for entry in entries:
        name = entry.name
        if name.startswith('.') or name in CODE_DIRS or sensitive_excluded(name):
            continue
        folded = fold(name)
        if not any(word in folded for word in words):
            continue
        if tasks and dir_key(name) in excluded | root_excluded:
            continue
        try:
            if not stat.S_ISDIR(entry.lstat().st_mode):
                continue
            folder = entry.resolve()
        except OSError as exc:
            onerror(exc)
            continue
        if not folder.is_relative_to(vault) or dir_key(folder.name) in excluded | root_excluded:
            continue
        key = _path_key(folder)
        if key in seen:
            continue
        seen.add(key)
        for root, dirs, files in os.walk(folder, onerror=onerror):
            readable = []
            for name in dirs:
                if name.startswith('.') or name in CODE_DIRS or sensitive_excluded(name) or dir_key(name) in excluded:
                    continue
                try:
                    if stat.S_ISDIR((Path(root) / name).lstat().st_mode) and not _path_redirected(Path(root) / name):
                        readable.append(name)
                except OSError as exc:
                    onerror(exc)
            dirs[:] = readable
            for name in files:
                path = Path(root) / name
                relative = path.relative_to(vault).as_posix()
                if (path.suffix.lower() != '.md' or stamped_copy(name)
                        or (not tasks and is_distillation_path_excluded(relative))
                        or not _scan_allowed(path, vault, excluded, onerror=onerror, root_excluded=root_excluded)):
                    continue
                key = _path_key(path)
                if key not in seen:
                    seen.add(key)
                    yield path, relative
    if not tasks and _scan_allowed(vault / 'outcomes.md', vault, excluded, onerror, root_excluded=root_excluded):
        yield vault / 'outcomes.md', 'outcomes.md'


def _stale_report(items, now, stale_days, kind):
    """Classify by exact age before rounding, and sort by displayed age."""
    stale, undated = [], []
    for stamp, item in items:
        age = max(0.0, (now - stamp) / 86400) if stamp is not None else None
        item['age_days'] = round(age, 1) if age is not None else None
        if age is None:
            undated.append(item)
        elif age >= stale_days:
            stale.append(item)
    stale.sort(key=lambda item: item['age_days'], reverse=True)
    report = {'status': 'ok'} if kind == 'threads' else {}
    report.update(open_count=len(items), stale_count=len(stale), undated_count=len(undated),
                  stale_days_threshold=stale_days)
    if kind == 'threads':
        report['date_basis'] = 'latest_iso_mention'
    report['stale_' + kind] = stale
    report['undated_' + kind] = undated
    return report


def _closed_by_body(lines, closed):
    """One `status: done` line closes a task. `Durum:` may also head a section or a sentence ("Durum: eski vana
    sızdırıyor"), so it does only when every such line is a closed word, alone or with a date or an emoji."""
    from beyin_v3 import _marker, _status_word
    from beyin_v3_compact import DATE
    durum = []
    for line in _unfenced_thread_lines(lines):  # four spaces or a tab: a code example, not task metadata
        if not (match := re.match(r'(?i) {0,3}\**(status|durum)\**:\**\s*(.*)', line)):
            continue
        if match[1].lower() == 'status':
            if _status_word({'status': match[2]}) in closed:
                return True
        else:
            words = re.findall(r'[^\W\d_]+', _marker(DATE.sub(' ', match[2])))  # the month is no second word
            durum.append(len(words) == 1 and words[0] in closed)
    return bool(durum) and all(durum)


def scan_stale_tasks(vault: Path, now: float, stale_days: int = 14, state: Path | None = None) -> dict:
    """Synced files change mtime. A task without a frontmatter date is undated."""
    from beyin_v3 import CLOSED_TASK_STATUSES, RETIRED_STATUSES, MemoryStore, _status_word
    from beyin_v3_lint import is_moc
    from beyin_v3_sync import parse
    not_open = CLOSED_TASK_STATUSES | RETIRED_STATUSES  # as in recap
    vault = Path(vault).resolve()
    # Only the two folders of the store are read; this report also runs without an index.
    screen = MemoryStore.task_screen(SimpleNamespace(vault_root=vault, state_dir=state or vault))
    open_tasks = []
    errors = set()  # File names in exception messages may be private.

    def scan_error(exc):
        errors.add(type(exc).__name__)

    dates = ('updated_at', 'updated', 'modified', 'last_modified', 'date_modified',
             'created_at', 'created', 'date', 'tarih')
    for file_path, relative in _notes_below(vault, state, scan_error, tasks=True):
        try:
            text = file_path.read_text(encoding='utf-8', errors='replace')
        except OSError as exc:
            scan_error(exc)
            continue

        try:
            front, body = parse(text)
        except (TypeError, ValueError, RecursionError):
            front, body = _front_values(text, ('status', 'durum'), fold_values=False), text
        if front.get('kind') != 'task' and is_moc(file_path.name, body):
            continue
        status = _status_word(dict(front, kind='task')) or 'open'  # the core rule on the parsed metadata (#761)
        if status in not_open:
            continue
        # Only legacy 'open' tasks may be closed by unindented body text.
        if status == 'open' and _closed_by_body(body.splitlines(), not_open):
            continue

        try:
            values = _front_values(read_head(file_path), dates, fold_values=False)
            stamp = _first_date(values, dates)
        except OSError as exc:
            scan_error(exc)
            continue
        values = _front_values(text, ('title', 'baslik'), fold_values=False)
        title = values.get('title') or values.get('baslik') or _heading_title(body.splitlines()) or file_path.stem
        try:  # a key in the title is masked as in context
            title = screen({'kind': 'task', 'title': title}).get('title') or file_path.stem
        except (OSError, ValueError) as exc:
            scan_error(exc)
            title = file_path.stem
        open_tasks.append((stamp, dict(path=relative, title=title, status=status)))

    report = _stale_report(open_tasks, now, stale_days, 'tasks')
    if errors:
        report.update(status='partial', reason='task_scan_incomplete', errors=sorted(errors))
    return report


def _threads_source(vault, state, file='Threads.md'):
    from beyin_v3_companion import directory, enabled
    if not enabled(vault):
        return None, 'off'
    marker = Path(state) / 'companion-bootstrap.json' if state is not None else None
    try:
        if marker is not None and (marker.exists() or marker.is_symlink()):
            if marker.is_symlink():
                return None, 'invalid_directory_marker'
            data = json.loads(marker.read_text(encoding='utf-8'))
            name = data.get('directory') if isinstance(data, dict) else None
            if (not isinstance(name, str) or not name.strip() or name != name.strip()
                    or '\\' in name or '\0' in name or PureWindowsPath(name).drive
                    or Path(name).is_absolute() or any(p in ('.', '..', '') for p in name.split('/'))):
                return None, 'invalid_directory_marker'
            target = vault / name
        else:
            target = directory(vault)
            if target is None:
                return None, 'ambiguous_directory'
        source = target / file
        current = vault
        for part in source.relative_to(vault).parts:
            current = current / part
            if current.is_symlink():
                return None, 'unsafe_source'
        if not source.resolve().is_relative_to(vault):
            return None, 'unsafe_source'
        return source, None
    except (OSError, ValueError, RuntimeError):
        return None, 'unavailable_source'


_RULE_ITEM = re.compile(r'([ \t]*)(?:[-*+]|\d+[.)])[ \t](?=[ \t\0]*[^\s\0])')  # \0: a comment
_RULE_FENCE = re.compile(r'[ \t]*(`{3,}(?=[^`]*$)|~{3,})')


def _rule_count(lines):
    """Count rules outside comments and examples. A sibling item ends an unclosed example."""
    from beyin_v3_passage import visible_lines
    # visible_lines gives None for a code line; the fences are read below, where an item ends an unclosed one.
    lines = [raw if shown is None else shown for raw, shown in zip(lines, visible_lines(lines))]
    count, fence, owner, last = 0, None, None, None  # owner, last: indentation of a list item
    for line in lines:
        item = _RULE_ITEM.match(line)
        if fence:
            if not (item and owner is not None and len(item[1]) <= owner):
                if re.fullmatch(r'[ \t]*' + re.escape(fence[0]) + '{' + str(len(fence)) + r',}[ \t]*', line):
                    fence = None
                continue
            fence = None
        if item:
            count, last = count + 1, len(item[1])
        opened = _RULE_FENCE.match(line, item.end() if item else 0)
        if opened:
            fence, owner = opened[1], last if item or line[0] in ' \t' else None
    return count


def _unfenced_thread_lines(lines):
    from beyin_v3_passage import visible_lines
    lines = list(lines)
    for raw, line in zip(lines, visible_lines(lines)):
        if line and '\0' in line and '\0' not in raw:  # a file saved as UTF-16 holds NULs of its own: not text
            line = re.sub('\0+', ' ', line)
            if not line.strip():
                continue
        if line is not None:
            yield line


def _heading_title(lines, level=6):
    from beyin_v3_passage import _heading
    for line in _unfenced_thread_lines(lines):
        heading = _heading(line.removeprefix('\ufeff'))
        if heading and heading[0] <= level and heading[1]:
            return heading[1]
    return ''


def _bullet_topics(lines):
    topics = []
    for line in lines:
        bullet = re.match(r'(?:[-*+]|\d+[.)])[ \t]+(.+)$', line)
        if bullet:
            title = re.sub(r'^\[[ \t]*\][ \t]*', '', bullet[1].strip())
            title = re.sub(r'^\*\*(.*?)\*\*(.*)$', r'\1\2', title)
            # Completed and cancelled items also swallow their continuation lines.
            closed = re.match(r'\[[xX-]\](?:\s|$)', bullet[1])
            topics.append(('' if closed else title, [line]))
        elif topics:
            topics[-1][1].append(line)
    for title, body in topics:
        if title.strip():
            yield title, '\n'.join(body)


def _heading_word(label):
    label = fold(label).strip()
    word = re.search(r'[^\W\d_](?:\S*[^\W\d_])?', label)
    # "Aktif olmayan konular" and a crossed out heading hold what is no longer open.
    if label.startswith('~~') or word and re.match(r'(?:aktif|acik)\W+(?:olmayan|degil)', label[word.start():]):
        return 'kapali'
    word = word[0] if word else ''
    return 'active' if word.startswith('aktif') or word in ('acik', 'open') else word


_CLOSED_SECTIONS = ('closed', 'kapan', 'kapal', 'onceki', 'arsiv')


def _active_sections(lines):
    """Keep topic dates inside their section. Indented headings belong to a list item."""
    from beyin_v3_passage import _heading
    active, section = True, []
    for line in lines:
        heading = _heading(line) if line.startswith('#') else None
        if heading and heading[1] and heading[0] <= 2:
            yield section
            section = []
            level, label = heading
            word = _heading_word(label)
            active = word == 'active' if level == 2 else not word.startswith(_CLOSED_SECTIONS)
        elif active:
            section.append((line, heading))
    yield section


def _carried(title):
    """companion-compact adds this heading itself: it does not turn a list of topics into a file of headings."""
    from beyin_v3_compact import OPEN_HEADING
    return unicodedata.normalize('NFC', title) == OPEN_HEADING.lstrip('# ')


def _thread_topics(text):
    """Active ### topics, falling back to top-level list items."""
    from beyin_v3_compact import _frontmatter_end
    lines = re.split(r'\r\n?|\n', text)  # as the opening: no reader sees a code block that starts behind U+2028
    topics, bullets = [], []
    for section in _active_sections(_unfenced_thread_lines(lines[_frontmatter_end(lines):])):
        body, above = None, []
        for line, heading in section:
            if heading and heading[0] == 3 and (heading[1] or re.fullmatch(r'###[ \t]{2,}', line)):
                body = [heading[1]] if heading[1] else None
                if body:
                    topics.append(body)
            elif body:
                body.append(line)
            elif not heading:
                above.append(line)
        bullets += _bullet_topics(above)
    if all(_carried(body[0]) for body in topics):
        yield from bullets
    for body in topics:
        yield body[0], '\n'.join(body)


def scan_stale_threads(vault: Path, now: float, stale_days: int = 14, state: Path | None = None) -> dict:
    """Use the latest date mentioned outside examples, never file mtime."""
    vault = Path(vault).resolve()
    report = _stale_report([], now, stale_days, 'threads')
    source, reason = _threads_source(vault, state)
    if reason == 'off':
        return dict(report, status='off')
    if reason:
        return dict(report, status='unavailable', reason=reason)
    try:
        if not source.exists():
            return dict(report, status='absent')
        excluded, root_excluded = _scan_exclusion_keys(vault, state)
        if not _scan_allowed(source, vault, excluded, root_excluded=root_excluded):
            return dict(report, status='unavailable', reason='excluded_or_unreadable_source')
        text = source.read_text(encoding='utf-8').lstrip('\ufeff')
        # Recheck the full header before exposing titles and dates.
        values = _front_values(text, ('visibility', 'trust', 'trusted'))
        from beyin_v3 import MemoryStore, _untrusted
        if values.get('visibility') == 'private' or _untrusted(values):
            return dict(report, status='unavailable', reason='excluded_or_unreadable_source')
        screen = MemoryStore.task_screen(SimpleNamespace(vault_root=vault, state_dir=state or vault))
        from beyin_v3_compact import DATE, _iso
        topics = []
        for title, body in _thread_topics(text):
            title = screen({'kind': 'task', 'title': title}).get('title')
            if title is None:
                return dict(report, status='unavailable', reason='unreadable_source')
            dates = map(_iso, DATE.finditer(unicodedata.normalize('NFC', body)))
            valid = ((day, stamp) for day in dates if (stamp := _parse_timestamp(day)) is not None)
            latest, stamp = max(valid, default=(None, None))
            row = dict(path=source.relative_to(vault).as_posix(), title=title, last_date=latest)
            topics.append((stamp, row))
    except (OSError, ValueError):
        return dict(report, status='unavailable', reason='unreadable_source')
    return _stale_report(topics, now, stale_days, 'threads')


def scan_knowledge_digest(vault: Path, now: float, digest_days: int = 7, state: Path | None = None) -> dict:
    from beyin_v3 import MemoryStore
    from beyin_v3_compact import _frontmatter_end
    vault = Path(vault).resolve()
    screen = MemoryStore.task_screen(SimpleNamespace(vault_root=vault, state_dir=state or vault))
    recent_items = []
    errors = set()

    def scan_error(exc):
        if not isinstance(exc, FileNotFoundError):  # absent, or deleted during the scan
            errors.add(type(exc).__name__)

    # Creation comes first: the digest shows the rhythm of knowledge production (#469).
    created = ('created', 'created_at', 'date', 'tarih')
    updated = ('updated_at', 'updated', 'modified', 'last_modified', 'date_modified')

    for path, relative in _notes_below(vault, state, scan_error, tasks=False):
        head = ''
        with suppress(OSError):
            head = read_head(path)
        values = _front_values(head, created + updated + ('title', 'baslik'), fold_values=False)
        stamp, source = _first_date(values, created), 'created'
        if stamp is None:
            stamp, source = _first_date(values, updated), 'updated'
        if stamp is None:
            stamp, source = now, 'mtime'
            with suppress(OSError):
                stamp = path.stat().st_mtime
        age = max(0.0, (now - stamp) / 86400)
        if age <= digest_days:
            lines = head.splitlines()
            title = 'Kazanimlar ve Sonuclar' if relative == 'outcomes.md' else values.get('title') or values.get('baslik')
            title = title or _heading_title(lines[_frontmatter_end(lines):]) or path.stem
            try:  # a key in the title is masked as in context
                title = screen({'kind': 'task', 'title': title}).get('title') or path.stem
            except (OSError, ValueError) as exc:
                scan_error(exc)
                title = path.stem
            recent_items.append(dict(path=relative, title=title, age_days=round(age, 1), date_source=source))

    recent_items.sort(key=lambda x: x['age_days'])
    report = dict(digest_days=digest_days, count=len(recent_items),
                  mtime_count=sum(item['date_source'] == 'mtime' for item in recent_items), items=recent_items)
    if errors:
        report.update(status='partial', reason='digest_scan_incomplete', errors=sorted(errors))
    return report


def _active_thread_count(lines):
    """Prefer active ## sections. Without one, count everything outside the closed sections."""
    words = [_heading_word(line.strip().lstrip('#')) if re.match(r'\s*##\s+\S|# +\S', line) else None for line in lines]
    named = any(word == 'active' and not line.startswith('# ') for line, word in zip(lines, words))
    active, inside = [], not named
    for line, word in zip(lines, words):
        closed = (word or '').startswith(_CLOSED_SECTIONS)
        # A file title or `# Notes` changes nothing.
        if word is not None and (closed or word == 'active' or not line.startswith('# ')):
            inside = word == 'active' if named else not closed
        elif inside:
            active.append(line)
    active_text = '\n'.join(active)
    titles = re.findall(r'(?m)^###[ \t]+(\S.*?)[ \t]*$', active_text)
    if not all(map(_carried, titles)):
        return len(titles)
    labels = len(re.findall(r'(?i)\*\*(?:status|durum):\*\*[ \t]*(?:[^\w\n]*)[ \t]*(?:active|aktif)', active_text))
    return labels + len(titles) if labels else sum(1 for _ in _thread_topics('\n'.join(lines)))


def scan_companion(vault: Path, state: Path | None = None, now: float | None = None) -> dict:
    vault = Path(vault).resolve()
    info = {'rules_count': 0, 'active_threads': 0, 'last_session': None, 'active_presence': 0}
    unreadable = set()

    def read(path):
        mode = None
        try:
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                text = path.read_text(encoding='utf-8-sig')
                return None if header_hides(text, trust=True) else text
            if stat.S_ISDIR(mode):
                unreadable.add(path.name)
        except (OSError, UnicodeDecodeError) as exc:
            # Absent is no error; a file that vanishes before the read is one.
            if mode is not None or not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                unreadable.add(path.name)
        return None

    comp_dir, reason = _threads_source(vault, state, '')  # the folder: one file that cannot be read keeps the rest
    if reason == 'off':
        return dict(info, status='off')
    from beyin_v3_index import path_excluded
    relative = comp_dir and (comp_dir / 'Kurallar.md').relative_to(vault).as_posix()
    if relative and not sensitive_source(relative) and not path_excluded(relative, *_scan_exclusion_keys(vault, state)):
        from beyin_v3_compact import _frontmatter_end
        from beyin_v3_companion import without_parked
        from beyin_v3_sync import header_hides
        rules = (read(comp_dir / 'Kurallar.md') or '').split('\n')
        info['rules_count'] = _rule_count(rules[_frontmatter_end(rules):])
        threads = without_parked(read(comp_dir / 'Threads.md') or '')
        info['active_threads'] = _active_thread_count(list(_unfenced_thread_lines(threads.split('\n'))))
        session = re.search(r'##\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})', read(comp_dir / 'Last-Session.md') or '')
        if session:
            info['last_session'] = session[1]

    if unreadable:
        info.update(status='partial', unreadable_sources=sorted(unreadable))

    presence_dir = vault / '.presence'
    if presence_dir.is_dir() and not presence_dir.is_symlink():
        from beyin_v3_parallel import ACTIVE_SECONDS, _load_presence, _state_key
        now_ts = time.time() if now is None else now
        current_state_key = _state_key(state) if state is not None else None
        with suppress(OSError):
            for p_file in presence_dir.glob('*.json'):
                try:
                    pdata = _load_presence(p_file) if _is_safe_file(p_file) else None
                except OSError:
                    continue
                if (pdata is not None and p_file.name == pdata['session'] + '.json'
                        and (current_state_key is None or pdata['state'] != current_state_key)
                        and -60 <= now_ts - pdata['last_at'] <= ACTIVE_SECONDS):
                    info['active_presence'] += 1

    return info


def generate_recommendations(inbox: dict, tasks: dict, digest: dict, companion: dict, threads: dict | None = None) -> list[str]:
    recs = []
    if tasks.get('status') == 'partial':
        recs.append('Gorev taramasi eksik; sayilar yalniz okunabilen kaynaklari kapsiyor. Dosya/klasor erisimini kontrol edip triage komutunu yeniden calistirin.')
    if inbox.get('count', 0) > 0:
        tool = ("'beyin-yakala'" if inbox.get('has_yakala') else
                "'note-create' / beyin skill'inin ham notu bilgi notuna cevirme akisini")
        recs.append(f"Gelen kutusunda bekleyen {inbox['count']} kaynak var. Kalici bilgi notlarina donusturmek icin {tool} kullanin.")
    if tasks.get('stale_count', 0) > 0:
        recs.append(
            f"{tasks['stale_count']} gorev {tasks['stale_days_threshold']} gunden uzun suredir hareketsiz (waiting/blocked dahil). Bu gorevleri tamamlayin, takibini yapin veya guncelleyin."
        )
    if tasks.get('undated_count', 0) > 0:
        recs.append(
            f"{tasks['undated_count']} gorevde frontmatter tarih bilgisi (updated_at/created_at) eksik. Senkron guvenligi icin tarih ekleyin."
        )
    if threads and threads.get('stale_count', 0):
        recs.append(f"{threads['stale_count']} acik konunun son ISO tarih anmasi eski; gercek durumu kaynagindan dogrulayin.")
    if companion.get('active_threads', 0) > 4:
        recs.append(
            f"Threads.md icinde {companion['active_threads']} aktif konu var. Tamamlananlari 'beyin.py companion-compact' ile arsivleyin."
        )
    if companion.get('rules_count', 0) > 35:
        recs.append(
            f"Kurallar.md dosyasinda {companion['rules_count']} kural birikmis. Ajanin dikkat penceresini rahatlatmak icin eski veya genel kurallari sadelestirin."
        )
    if digest.get('status') == 'partial':
        recs.append('Bilgi notu taramasi eksik; sayi yalniz okunabilen kaynaklari kapsiyor. Dosya/klasor erisimini kontrol edip triage komutunu yeniden calistirin.')
    return recs


def triage(vault: Path, state: Path | None = None, stale_days: int = 14, digest_days: int = 7,
           now: float | None = None, review: dict | None = None) -> dict:
    now = time.time() if now is None else now
    vault = Path(vault).resolve()
    report = {
        'schema': 1,
        'vault': str(vault),
        'generated_at': datetime.fromtimestamp(now, timezone.utc).isoformat(),
        'inbox': scan_inbox(vault, now, state),
        'tasks': scan_stale_tasks(vault, now, stale_days, state),
        'digest': scan_knowledge_digest(vault, now, digest_days, state),
        'companion': scan_companion(vault, state, now),
        'threads': scan_stale_threads(vault, now, stale_days, state),
    }
    if review is not None:
        report['review'] = review
    recs = generate_recommendations(report['inbox'], report['tasks'], report['digest'],
                                    report['companion'], report['threads'])
    if review and review.get('due_count', 0):
        recs.append(f"{review['due_count']} notun yeniden bakma tarihi (review_at) geldi; kaynaklari gozden gecirin. Bu bir gorev veya otomatik terfi degildir.")
    report['recommendations'] = recs
    return report


# Bidi overrides reorder what a terminal shows (Trojan Source); C0/C1 carry ESC, BEL and 8-bit CSI.
_BIDI_CONTROLS = '\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069'
_LINE_BREAKS = re.compile(r'[\t\n\r\x0b\x0c\x85\u2028\u2029]')
_TERMINAL_CONTROLS = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f' + _BIDI_CONTROLS + ']')


def _strip_terminal_controls(text) -> str:
    """One report field: line breaks become spaces, control and bidi characters are dropped."""
    return _TERMINAL_CONTROLS.sub('', _LINE_BREAKS.sub(' ', str(text if text is not None else '')))


def format_human(report: dict) -> str:
    lines = ['=== Ikinci Beyin Sindirim ve Durum Raporu (Triage) ===\n']
    clean = _strip_terminal_controls
    inbox = report.get('inbox', {})
    lines.append('[Gelen Kutusu / Yakalananlar]')
    if inbox.get('status') == 'unavailable':
        reason = inbox.get('reason', 'inbox_scan_failed')
        detail = 'inbox-report.json: ' if reason.startswith('inbox_settings_') else ''
        lines.append('  Taranamadi: ' + detail + clean(reason))
    elif inbox.get('status') == 'partial':
        lines.append(f"  Taranabilen bekleyen kaynak: {inbox.get('count', 0)} (eksik tarama)")
    else:
        lines.append(f"  Bekleyen kaynak: {inbox.get('count', 0)}")
    if inbox.get('error'):
        lines.append('  Hata: ' + _inbox_error_code(inbox['error']))
    for row in inbox.get('folders', []):
        count, oldest = row.get('notes', 0), row.get('oldest_days')
        detail = f'{count} not' + (f' (en eski: {oldest} gun once)' if oldest is not None else '')
        if 'error' in row:
            detail = f'{count} not sayilabildi; tarama eksik' if count else 'Taranamadi'
            detail += f" ({_inbox_error_code(row['error'])})"
        lines.append(f"  - {clean(row.get('folder', ''))}: {detail}")
    lines.append('')

    tasks = report.get('tasks', {})
    stale_count = tasks.get('stale_count', 0)
    undated_count = tasks.get('undated_count', 0)
    lines.append(f"[Hareketsiz Gorevler] (>{tasks.get('stale_days_threshold', 14)} gun)")
    open_label = 'Acik gorev'
    if tasks.get('status') == 'partial':
        lines.append('  Gorev taramasi eksik; sayilar yalniz okunabilen kaynaklari kapsiyor.')
        open_label = 'Taranabilen acik gorev'
    lines.append(f"  {open_label}: {tasks.get('open_count', 0)}, Hareketsiz: {stale_count}"
                 + (f', Tarihsiz: {undated_count}' if undated_count else ''))
    for task in tasks.get('stale_tasks', [])[:5]:
        status = f" [{task['status']}]" if task.get('status', 'open') not in ('open', 'active') else ''
        lines.append(f"  - {clean(task['path'])}: {clean(task['title'])}{status} ({task['age_days']} gun once)")
    if stale_count > 5:
        lines.append(f"  ... ve {stale_count - 5} gorev daha")
    if undated_count > 0:
        lines.append(f"  (Not: {undated_count} gorevde frontmatter tarih alani yok; mtime yerine tarihsiz sayildi)")
    lines.append('')

    threads = report.get('threads', {'status': 'off'})
    if threads.get('status') != 'off':
        lines.append('[Acik Konular / Threads]')
        lines.append(f"  Acik: {threads.get('open_count', 0)}, Hareketsiz: {threads.get('stale_count', 0)}, "
                     f"Tarihsiz: {threads.get('undated_count', 0)}")
        lines.append('  En yeni ISO tarih anmasi kullanilir; durumun dogrulandigi anlamina gelmez. mtime kullanilmaz.')
        if threads.get('status') == 'unavailable':
            lines.append('  Taranamadi: ' + clean(threads.get('reason', 'unavailable')))
        for key in ('stale_threads', 'undated_threads'):
            topics = threads.get(key, [])
            for item in topics[:5]:
                age = f"{item['last_date']}, {item['age_days']} gun once" if item.get('last_date') else 'tarihsiz'
                lines.append(f"  - {clean(item['path'])}: {clean(item['title'])} ({age})")
            if len(topics) > 5:
                lines.append(f"  ... ve {len(topics) - 5} konu daha")
        lines.append('')

    if 'review' in report:
        review = report['review']
        lines.append('[Yeniden Bakilacak Notlar] (review_at, bilgi)')
        if review.get('status') == 'unavailable':
            lines.append('  Taranamadi; doctor ve sync ile kontrol edin.')
        else:
            lines.append(f"  Tarihi gelen: {review.get('due_count', 0)}")
            for item in review.get('due', [])[:5]:
                lines.append(f"  - {clean(item.get('source') or '')}: {item['review_at']} ({item['days_overdue']} gun once)")
            if review.get('due_count', 0) > 5:
                lines.append(f"  ... ve {review['due_count'] - 5} not daha")
            if review.get('stale_count', 0):
                lines.append('  Degismis veya okunamayan indeks kaynaklari sayilmadi; sync calistirin.')
            if review.get('invalid_count', 0):
                lines.append(f"  Gecersiz review_at: {review['invalid_count']}; doctor ile kontrol edin.")
        lines.append('')

    digest = report.get('digest', {})
    digest_count = digest.get('count', 0)
    lines.append(f"[Bilgi ve Karar Ozeti] (son {digest.get('digest_days', 7)} gun)")
    lines.append("  Tarih onceligi: created, yoksa updated, yoksa mtime; eski created varsa yeni updated sayilmaz.")
    if digest.get('status') == 'partial':
        lines.append('  Bilgi notu taramasi eksik; sayi yalniz okunabilen kaynaklari kapsiyor.')
    mtime_note = f" ({digest['mtime_count']} notta mtime'a dayanildi)" if digest.get('mtime_count') else ''
    lines.append(f"  Tarih onceligine gore yeni sayilan not: {digest_count}{mtime_note}")
    for item in digest.get('items', [])[:5]:
        lines.append(f"  - {clean(item['path'])}: {clean(item['title'])}")
    if digest_count > 5:
        lines.append(f"  ... ve {digest_count - 5} not daha")
    lines.append('')

    comp = report.get('companion', {})
    if comp.get('status') != 'off':
        lines.append('[Eslikci ve Akis]')
        unreadable = comp.get('unreadable_sources', [])
        if comp.get('status') == 'partial':
            lines.append('  Eslikci taramasi eksik; okunamayan kaynaklar sayilmadi.')
        rules = f"{comp.get('rules_count', 0)} kural"
        topics = f"{comp.get('active_threads', 0)} thread"
        lines.append('  Kurallar: ' + ('taranamadi' if 'Kurallar.md' in unreadable else rules))
        lines.append('  Acik is parcaciklari: ' + ('taranamadi' if 'Threads.md' in unreadable else topics))
        if 'Last-Session.md' in unreadable or comp.get('last_session'):
            lines.append(f"  Son oturum: {comp.get('last_session') or 'taranamadi'}")
        if comp.get('active_presence', 0) > 0:
            lines.append(f"  Aktif diger cihaz oturumlari: {comp.get('active_presence')}")
        lines.append('')

    recs = report.get('recommendations', [])
    if recs:
        lines.append('[Sindirim Onerileri]')
        lines += [f'  {number}. {text}' for number, text in enumerate(recs, 1)]

    return _TERMINAL_CONTROLS.sub('', '\n'.join(lines))
