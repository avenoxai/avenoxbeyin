"""Triage and digestion routines: inbox scanning, stale tasks, and weekly knowledge digest."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import time
import unicodedata

from beyin_v3_hygiene import (
    fold,
    sensitive_excluded,
    companion_names,
    CODE_DIRS,
    inbox_report,
    iso_date_text,
    read_head,
    read_inbox_settings,
)


def _is_safe_file(path: Path, onerror=None) -> bool:
    if path.name.startswith('.') or path.name.endswith('~'):
        return False
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError as exc:
        if onerror is not None:
            onerror(exc)
        return False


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
    from beyin_v3_hygiene import flat_front_value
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
    """Parse a date (`2026-10-12`, `2026/10/12`, `5.10.2026`, `12/10/2026`, `12-10-2026`) or a timestamp.

    A date starts with the local calendar day, as in recap. A timestamp is UTC unless it names its offset.
    """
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
        # A weekday or a bracket may stand before the day, and blanks between its parts.
        day = None if re.match(r'\d{4}-\d{2}-\d{2}[T ]', text) else re.search(
            r'\d{1,2}[-/. ]\d{1,2}[-/. ]\d{4}|(?<!\d)\d{4}[-/]\d{2}[-/]\d{2}(?!\d)', text)
        match = re.match(r'(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?',
                         iso_date_text(text) or day and iso_date_text(day[0].replace(' ', '.')) or '')
        return datetime(*(int(part) for part in match.groups() if part),
                        tzinfo=timezone.utc if match[4] else None).timestamp() if match else None
    except (ValueError, OverflowError, OSError):
        return None


def _front_timestamp(text: str, keys: tuple[str, ...]) -> float | None:
    """The first readable date among these frontmatter keys."""
    values = _front_values(text, keys, fold_values=False)
    return next((stamp for key in keys if (stamp := _parse_timestamp(values.get(key))) is not None), None)


def _note_age_and_source(path: Path, head: str, now: float) -> tuple[float, str]:
    """Age of a knowledge note in days and the date source used ('created', 'updated', or 'mtime').
    Prioritizes creation date for knowledge production rhythm (#469).
    """
    stamp, source = _front_timestamp(head, ('created', 'created_at', 'date', 'tarih')), 'created'
    if stamp is None:
        stamp, source = _front_timestamp(head, ('updated_at', 'updated', 'modified')), 'updated'
    if stamp is None:
        try:
            stamp, source = path.stat().st_mtime, 'mtime'
        except OSError:
            return 0.0, 'mtime'
    return max(0.0, (now - stamp) / 86400.0), source


def _path_key(path: Path) -> tuple:
    """Canonical identifier for a filesystem path across case-insensitive and symlinked systems."""
    try:
        resolved = Path(path).resolve()
        st = resolved.stat()
        return (st.st_dev, st.st_ino, str(resolved).lower())
    except OSError:
        try:
            return (str(Path(path).resolve()).lower(),)
        except OSError:
            return (str(path).lower(),)


def _find_top_matching_dirs(vault: Path, matcher, onerror) -> list[Path]:
    try:
        entries = sorted(vault.iterdir())
    except OSError as exc:
        onerror(exc)
        return []
    matched = {}
    for entry in entries:
        name = entry.name
        if name.startswith('.') or sensitive_excluded(name) or name in CODE_DIRS or not matcher(name, fold(name)):
            continue
        try:
            if stat.S_ISDIR(entry.lstat().st_mode):
                resolved = entry.resolve()
                matched.setdefault(_path_key(resolved), resolved)
        except OSError as exc:
            onerror(exc)
    return list(matched.values())


def _inbox_error_code(value):
    """Only diagnostic codes, never exception text or source paths."""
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
    """Scan inbox items using the unified hygiene inbox report (#253).

    Respects user-configured --inbox-folder / inbox-report.json settings and
    index-excluded lists (#275). Only counts Markdown capture notes, ignoring
    configuration or asset files (such as web clipper JSONs).
    """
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
    """Frontmatter values, or None when the header cannot be read closed.

    A private note whose header is a BOM, longer than the old 4 KiB peek, unterminated, or not
    parseable must not be treated as public. None means fail closed.
    """
    from beyin_v3_sync import note_text, parse, raw_header_hides
    limit = 1024 * 1024
    # Keep small header probes independent of the platform's default file buffer.
    with path.open(encoding='utf-8', errors='replace', buffering=8192) as handle:
        lines, size = [], 0
        while size <= limit:
            chunk = handle.readline(limit - size + 1)
            if not chunk:
                return None if lines else {}
            # readline recognizes physical CR/LF lines; sync.parse uses splitlines,
            # which also recognizes NEL, Unicode separators and ASCII line controls.
            # Keep the same logical boundaries without reading an unbounded body.
            for line in chunk.splitlines(keepends=True):
                if not lines and line.lstrip('\ufeff').strip() != '---':
                    # Two such marks open a UTF-16 file, whose header this does not read.
                    return None if line.startswith('\ufffd') and raw_header_hides(path.read_bytes()[:limit]) else {}
                lines.append(line)
                size += len(line)
                if size > limit:
                    return None
                if len(lines) > 1 and line.strip() == '---':
                    if any('\ufffd' in row for row in lines) and raw_header_hides(path.read_bytes()[:limit]):
                        return None
                    try:
                        # An indented one may not end the header: the parser has to see what follows.
                        metadata, _ = parse(''.join(lines) if line.startswith('---') else note_text(path.read_bytes()[:limit]))
                    except (TypeError, ValueError, RecursionError):
                        return None
                    return {key: None if metadata[key] is None else fold(str(metadata[key])).strip()
                            for key in keys if key in metadata and (metadata[key] is not None or key == 'visibility')}
    return None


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
        if not _is_safe_file(path, onerror=onerror):
            return False
        values = _scan_front_values(path, ('visibility', 'trust', 'trusted', 'status', 'durum', 'kind'))
        if values is None:
            return False
        from beyin_v3 import _untrusted, effective_visibility
        # Missing visibility keeps the internal default. Explicit null, empty, private, restricted,
        # and non-string values such as ["private"] are invalid to sync and stay out.
        return effective_visibility(values) in ('public', 'internal') and not _untrusted(values)
    except OSError as exc:
        if onerror is not None:
            onerror(exc)
        return False
    except ValueError:
        return False


def _notes_below(folders, vault, excluded, root_excluded, onerror, skip=lambda relative: False):
    """Yield (path, vault-relative name) of each Markdown note below the folders that a report may name."""
    from beyin_v3 import _path_redirected
    from beyin_v3_index import dir_key
    seen = set()
    for folder in folders:
        # A junction to another disk is not indexed either.
        if not folder.is_relative_to(vault) or dir_key(folder.name) in excluded | root_excluded:
            continue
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
                if (path.suffix.lower() != '.md' or skip(relative)
                        or not _scan_allowed(path, vault, excluded, onerror=onerror, root_excluded=root_excluded)):
                    continue
                key = _path_key(path)
                if key not in seen:
                    seen.add(key)
                    yield path, relative


def _front_title(text):
    values = _front_values(text, ('title', 'baslik'), fold_values=False)
    return values.get('title') or values.get('baslik')


def scan_stale_tasks(vault: Path, now: float, stale_days: int = 14, state: Path | None = None) -> dict:
    """Scan open tasks (active, waiting and blocked ones) for inactivity.

    Only a frontmatter date counts: synced vaults rewrite the file mtime. A task without
    one is listed as undated (age_days: None).
    """
    from beyin_v3 import CLOSED_TASK_STATUSES, RETIRED_STATUSES, _status_word
    from beyin_v3_index import dir_key
    from beyin_v3_lint import is_moc
    from beyin_v3_sync import parse
    not_open = CLOSED_TASK_STATUSES | RETIRED_STATUSES  # as in recap
    vault = Path(vault).resolve()
    excluded, root_excluded = _scan_exclusion_keys(vault, state)
    open_tasks = []
    # Only exception classes leave this scanner: unreadable source names or raw
    # filesystem messages may contain private information.
    errors = set()

    def scan_error(exc):
        errors.add(type(exc).__name__)

    def is_task_dir(name: str, folded: str) -> bool:
        return ('task' in folded or 'gorev' in folded) and dir_key(name) not in excluded | root_excluded

    task_folders = _find_top_matching_dirs(vault, is_task_dir, scan_error)
    for file_path, relative in _notes_below(task_folders, vault, excluded, root_excluded, scan_error):
        try:
            text = file_path.read_text(encoding='utf-8', errors='replace')
        except OSError as exc:
            scan_error(exc)
            continue

        # Closed by the core rule on the top-level metadata the sync parses (#761).
        try:
            front, body = parse(text)
        except (TypeError, ValueError, RecursionError):
            front, body = _front_values(text, ('status', 'durum'), fold_values=False), text
        if front.get('kind') != 'task' and is_moc(file_path.name, body):
            continue
        status = _status_word(dict(front, kind='task')) or 'open'
        if status in not_open:
            continue
        # Older notes use 'open' as a placeholder and put the actual status in the body.
        # A V3 status such as 'active' or 'waiting' remains authoritative.
        # Four spaces or a tab start a code indent, not task metadata.
        if status == 'open' and any(
                (match := re.match(r'(?i)status:\s*(.+)', line.strip()))
                and _status_word({'kind': 'task', 'status': match[1]}) in not_open
                for line in _unfenced_thread_lines(body.splitlines()) if not re.match(r' {4}| {0,3}\t', line)):
            continue

        try:
            stamp = _front_timestamp(read_head(file_path), (
                'updated_at', 'updated', 'modified', 'last_modified', 'date_modified',
                'created_at', 'created', 'date', 'tarih'))
        except OSError as exc:
            scan_error(exc)
            continue
        age = max(0.0, (now - stamp) / 86400.0) if stamp is not None else None
        open_tasks.append((age, {
            'path': relative,
            'title': _front_title(text) or _heading_title(body.splitlines()) or file_path.stem,
            'status': status,
            'age_days': round(age, 1) if age is not None else None,
        }))

    stale_tasks = [task for age, task in open_tasks if age is not None and age >= stale_days]
    stale_tasks.sort(key=lambda task: task['age_days'], reverse=True)
    undated_tasks = [task for age, task in open_tasks if age is None]
    report = {
        'open_count': len(open_tasks),
        'stale_count': len(stale_tasks),
        'undated_count': len(undated_tasks),
        'stale_days_threshold': stale_days,
        'stale_tasks': stale_tasks,
        'undated_tasks': undated_tasks,
    }
    if errors:
        report.update(status='partial', reason='task_scan_incomplete', errors=sorted(errors))
    return report


def _threads_source(vault, state):
    """Choose the configured identity or the same unambiguous bootstrap discovery."""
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
        source = target / 'Threads.md'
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


_RULE_ITEM = re.compile(r'([ \t]*)(?:[-*+]|\d+[.)])[ \t](?=[ \t]*\S)')
_RULE_FENCE = re.compile(r'[ \t]*(`{3,}(?=[^`]*$)|~{3,})')


def _rule_count(lines):
    """List items of Kurallar.md outside fenced examples and comments.

    A rule may carry its example: the fence then opens on the item's own line or indented below
    it, and ends with the item at the latest, so one missing closer cannot hide the later rules."""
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
    """Yield thread source lines outside fenced examples and comments, as every other reader sees them."""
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
    """Text of the first heading down to `level` outside fences, '' without one.

    #etiket is an Obsidian tag, not a heading: a heading has a space after its #s.
    """
    from beyin_v3_passage import _heading
    for line in _unfenced_thread_lines(lines):
        heading = _heading(line)
        if heading and heading[0] <= level and heading[1]:
            return heading[1]
    return ''


def _bullet_topics(lines):
    """Yield (title, body) from top-level list items in active lines."""
    topics = []
    for line in lines:
        bullet = re.match(r'(?:[-*+]|\d+[.)])[ \t]+(.+)$', line)
        if bullet:
            title = re.sub(r'^\[[ \t]*\][ \t]*', '', bullet[1].strip())
            title = re.sub(r'^\*\*(.*?)\*\*(.*)$', r'\1\2', title)
            # A completed or cancelled ([-]) item and its continuation belong to no open topic, and an item
            # that held only a %% comment %% has no title left.
            closed = re.match(r'\[[xX-]\](?:\s|$)', bullet[1])
            topics.append(('' if closed else title, [line]))
        elif topics:
            topics[-1][1].append(line)
    for title, body in topics:
        if title.strip():
            yield title, '\n'.join(body)


def _heading_word(label):
    """First word of a section heading, folded, without the emoji, number or bold marks around it."""
    label = fold(label).strip()
    word = re.search(r'[^\W\d_](?:\S*[^\W\d_])?', label)
    # "Aktif olmayan konular" and a crossed out heading hold what is no longer open.
    if label.startswith('~~') or word and re.match(r'(?:aktif|acik)\W+(?:olmayan|degil)', label[word.start():]):
        return 'kapali'
    return word[0] if word else ''


def _open_section(level, label):
    """Whether topics below this # or ## heading are open: ## names the active ones, # only closed ones."""
    word = _heading_word(label)
    if level == 2:
        return word.startswith('aktif') or word in ('active', 'acik', 'open')
    return not (word == 'closed' or word.startswith(('kapan', 'kapali')))


def _thread_bullet_topics(lines):
    """Parse each active container separately so dates cannot cross headings."""
    active, section = True, []
    from beyin_v3_passage import _heading
    for line in lines:
        heading = _heading(line) if line.startswith('#') else None  # an indented one is text of its item
        if heading and heading[1] and heading[0] <= 2:  # "##" alone names no section
            yield from _bullet_topics(section)
            section = []
            active = _open_section(*heading)
        elif not heading and active:
            section.append(line)
    yield from _bullet_topics(section)


def _thread_topics(text):
    """Yield active thread topics (### headings or top-level list items when no ### exist)
    in active containers, excluding fenced examples/history.
    """
    from beyin_v3_compact import _frontmatter_end
    from beyin_v3_passage import _heading
    lines = text.splitlines()
    unfenced = list(_unfenced_thread_lines(lines[_frontmatter_end(lines):]))

    topics = []
    active, in_topic = True, False
    for line in unfenced:
        # An indented one is text of its item. "##" alone names no section, but a ### that held only
        # a comment ends the topic above it.
        heading = _heading(line) if line.startswith('#') else None
        if heading and (heading[1] or re.fullmatch(r'###[ \t]{2,}', line)) and heading[0] <= 3:
            level, label = heading
            in_topic = active and level == 3 and bool(label)
            if level < 3:
                active = _open_section(level, label)
            elif in_topic:
                topics.append((label, [label]))
        elif in_topic:
            topics[-1][1].append(line)
    if topics:
        yield from ((title, '\n'.join(body)) for title, body in topics)
    else:
        yield from _thread_bullet_topics(unfenced)


def scan_stale_threads(vault: Path, now: float, stale_days: int = 14, state: Path | None = None) -> dict:
    """Read-only freshness hints from newest valid dates (`2026-12-25`, `25 Aralık 2026`, `25.12.2026`), not verified updates.

    Dates inside fences are ignored. No mtime fallback or status inference; a future
    mention has age zero, and an undated topic remains age None.
    """
    vault = Path(vault).resolve()
    report = {'status': 'ok', 'open_count': 0, 'stale_count': 0, 'undated_count': 0,
              'stale_days_threshold': stale_days, 'date_basis': 'latest_iso_mention',
              'stale_threads': [], 'undated_threads': []}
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
        # Recheck the full normalized header so BOM-prefixed or long privacy metadata cannot leak topic titles/dates.
        values = _front_values(text, ('visibility', 'trust', 'trusted'))
        from beyin_v3 import _untrusted
        if values.get('visibility') == 'private' or _untrusted(values):
            return dict(report, status='unavailable', reason='excluded_or_unreadable_source')
    except (OSError, ValueError):
        return dict(report, status='unavailable', reason='unreadable_source')
    from beyin_v3_compact import DATE, _iso
    for title, body in _thread_topics(text):
        dates = []
        for match in DATE.finditer(unicodedata.normalize('NFC', body)):
            value = _iso(match)
            timestamp = _parse_timestamp(value) if value else None
            if timestamp is not None:
                dates.append((value, timestamp))
        latest, stamp = max(dates) if dates else (None, None)
        age = max(0.0, (now - stamp) / 86400.0) if stamp is not None else None
        row = {'path': source.relative_to(vault).as_posix(), 'title': title,
               'last_date': latest, 'age_days': round(age, 1) if age is not None else None}
        report['open_count'] += 1
        if age is None:
            report['undated_threads'].append(row)
        elif age >= stale_days:
            report['stale_threads'].append(row)
    report['stale_threads'].sort(key=lambda row: row['age_days'], reverse=True)
    report['stale_count'] = len(report['stale_threads'])
    report['undated_count'] = len(report['undated_threads'])
    return report


def scan_knowledge_digest(vault: Path, now: float, digest_days: int = 7, state: Path | None = None) -> dict:
    from beyin_v3_compact import _frontmatter_end
    from beyin_v3_projections import is_distillation_path_excluded

    vault = Path(vault).resolve()
    excluded, root_excluded = _scan_exclusion_keys(vault, state)
    recent_items = []
    errors = set()  # exception classes only, as in scan_stale_tasks: a source name may be private

    def scan_error(exc):
        if not isinstance(exc, FileNotFoundError):  # absent, or deleted during the scan
            errors.add(type(exc).__name__)

    def is_knowledge_dir(name: str, folded: str) -> bool:
        return 'knowledge' in folded or 'bilgi' in folded or 'decision' in folded or 'karar' in folded

    def add_recent(path, relative, title=''):
        try:
            head = read_head(path)
        except OSError:
            head = ''
        age, date_source = _note_age_and_source(path, head, now)
        if age <= digest_days:
            lines = head.splitlines()
            recent_items.append({
                'path': relative,
                'title': title or _front_title(head) or _heading_title(lines[_frontmatter_end(lines):]) or path.stem,
                'age_days': round(age, 1),
                'date_source': date_source,
            })

    knowledge_folders = _find_top_matching_dirs(vault, is_knowledge_dir, scan_error)
    for path, relative in _notes_below(knowledge_folders, vault, excluded, root_excluded, scan_error,
                                       skip=is_distillation_path_excluded):
        add_recent(path, relative)
    outcomes_file = vault / 'outcomes.md'
    if _scan_allowed(outcomes_file, vault, excluded, onerror=scan_error, root_excluded=root_excluded):
        add_recent(outcomes_file, 'outcomes.md', 'Kazanimlar ve Sonuclar')

    recent_items.sort(key=lambda x: x['age_days'])
    report = {
        'digest_days': digest_days,
        'count': len(recent_items),
        'mtime_count': sum(item['date_source'] == 'mtime' for item in recent_items),
        'items': recent_items,
    }
    if errors:
        report.update(status='partial', reason='digest_scan_incomplete', errors=sorted(errors))
    return report


def _active_thread_count(lines):
    """Open topics among the visible lines of Threads.md: below its active ## headings, or without one
    everything above the first closed section."""
    words = [_heading_word(line.strip()[2:]) if re.match(r'\s*##\s+\S', line) else None for line in lines]
    opens = [word is not None and (word.startswith('aktif') or word in ('active', 'acik', 'open')) for word in words]
    if any(opens):
        active, inside = [], False
        for line, word, opening in zip(lines, words, opens):
            if word is not None:
                inside = opening  # as in _thread_topics: only an active heading opens a section
            elif inside:
                active.append(line)
        labelled = active
    else:
        end = next((index for index, word in enumerate(words)
                    if word and word.startswith(('closed', 'kapan', 'kapal', 'onceki', 'arsiv'))), len(lines))
        active, labelled = lines[:end], lines
    # Existing headingless records may contain action bullets.
    from beyin_v3_compact import _frontmatter_end
    return (len(re.findall(r'(?m)^###[ \t]+\S', '\n'.join(active)))
            or len(re.findall(r'(?i)\*\*(?:status|durum):\*\*[ \t]*(?:[^\w\n]*)[ \t]*(?:active|aktif)',
                              '\n'.join(labelled)))
            or sum(1 for _ in _thread_bullet_topics(lines[_frontmatter_end(lines):])))


def scan_companion(vault: Path, state: Path | None = None, now: float | None = None) -> dict:
    """Scan companion folder: rule count, active threads, and latest session stamp.

    Active threads are counted from '### ' headings under ## Active Threads section,
    matching both the template structure and companion-compact conventions.
    """
    vault = Path(vault).resolve()
    info = {'rules_count': 0, 'active_threads': 0, 'last_session': None, 'active_presence': 0}
    unreadable = set()

    def read(path):
        """The text of a companion file; None when it is absent or no regular readable UTF-8 file."""
        mode = None
        try:
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                return path.read_text(encoding='utf-8-sig')
            if stat.S_ISDIR(mode):
                unreadable.add(path.name)
        except (OSError, UnicodeDecodeError) as exc:
            # Absent is no error; a file that vanishes before the read is one.
            if mode is not None or not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                unreadable.add(path.name)
        return None

    from beyin_v3_companion import enabled
    if not enabled(vault):
        return dict(info, status='off')
    names = (*companion_names(vault, state), '🔮 850-Companion', 'Companion', '850-Companion', 'companion')
    comp_dir = next((vault / name for name in names
                     if (vault / name).is_dir() and not (vault / name).is_symlink()), None)
    if comp_dir:
        from beyin_v3_compact import _frontmatter_end
        rules = read(comp_dir / 'Kurallar.md')
        if rules is not None:
            lines = rules.splitlines()
            # Frontmatter lists (Obsidian writes tags that way) and fenced examples are not rules.
            info['rules_count'] = _rule_count(lines[_frontmatter_end(lines):])
        threads = read(comp_dir / 'Threads.md')
        if threads is not None:
            from beyin_v3_companion import without_parked
            lines = list(_unfenced_thread_lines(without_parked(threads).splitlines()))
            info['active_threads'] = _active_thread_count(lines)
        session = re.search(r'##\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})', read(comp_dir / 'Last-Session.md') or '')
        if session:
            info['last_session'] = session[1]

    if unreadable:
        info.update(status='partial', unreadable_sources=sorted(unreadable))

    # Presence check for active sessions across devices (aligned with beyin_v3_parallel)
    presence_dir = vault / '.presence'
    if presence_dir.is_dir() and not presence_dir.is_symlink():
        from beyin_v3_parallel import ACTIVE_SECONDS, _load_presence, _state_key
        now_ts = time.time() if now is None else now
        current_state_key = _state_key(state) if state is not None else None
        try:
            for p_file in presence_dir.glob('*.json'):
                pdata = _load_presence(p_file) if _is_safe_file(p_file) else None
                if (pdata is not None and p_file.name == pdata['session'] + '.json'
                        and (current_state_key is None or pdata['state'] != current_state_key)
                        and -60 <= now_ts - pdata['last_at'] <= ACTIVE_SECONDS):
                    info['active_presence'] += 1
        except OSError:
            pass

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


def triage(
    vault: Path,
    state: Path | None = None,
    stale_days: int = 14,
    digest_days: int = 7,
    now: float | None = None,
    review: dict | None = None,
) -> dict:
    now_ts = time.time() if now is None else now
    vault = Path(vault).resolve()
    inbox_report_res = scan_inbox(vault, now_ts, state=state)
    tasks_report = scan_stale_tasks(vault, now_ts, stale_days=stale_days, state=state)
    digest_report = scan_knowledge_digest(vault, now_ts, digest_days=digest_days, state=state)
    companion_report = scan_companion(vault, state, now=now_ts)
    threads_report = scan_stale_threads(vault, now_ts, stale_days=stale_days, state=state)
    recs = generate_recommendations(inbox_report_res, tasks_report, digest_report, companion_report, threads=threads_report)
    if review and review.get('due_count', 0):
        recs.append(f"{review['due_count']} notun yeniden bakma tarihi (review_at) geldi; kaynaklari gozden gecirin. Bu bir gorev veya otomatik terfi degildir.")

    return {
        'schema': 1,
        'vault': str(vault),
        'generated_at': datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
        'inbox': inbox_report_res,
        'tasks': tasks_report,
        'digest': digest_report,
        'companion': companion_report,
        'threads': threads_report,
        **({'review': review} if review is not None else {}),
        'recommendations': recs,
    }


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

    # Every remaining field (session name, recommendation text) goes through the same filter;
    # the report's own line breaks and tabs stay.
    return _TERMINAL_CONTROLS.sub('', '\n'.join(lines))
