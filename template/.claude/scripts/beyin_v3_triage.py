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
    read_head,
    read_inbox_settings,
)

DATE_PATTERN = re.compile(r'(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?')


def _is_safe_file(path: Path, onerror=None) -> bool:
    name = path.name
    if name.startswith('.') or name.endswith('~'):
        return False
    if onerror is not None:
        try:
            return stat.S_ISREG(path.lstat().st_mode)
        except OSError as exc:
            onerror(exc)
            return False
    return path.is_file() and not path.is_symlink()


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
            if isinstance(data, dict):
                return {k: (fold(str(data[k])).strip() if fold_values else str(data[k]).strip())
                        for k in keys if k in data and data[k] is not None}
        except Exception:
            return {}
    from beyin_v3_hygiene import flat_front_value
    found = {}
    for line in lines[1:end]:
        m = re.fullmatch(r'([^\W\d][\w-]*):[ \t]*(.*)', line.rstrip())
        if m and m[1] in keys and m[1] not in found:
            value = flat_front_value(m[2])
            if value is not None:
                found[m[1]] = fold(value).strip() if fold_values else value.strip()
    return found


def _parse_timestamp(val: str) -> float | None:
    """Parse a date or timestamp.

    Date-only strings (e.g. 2026-10-12) evaluate against the local calendar day,
    matching recap (#229). Timestamps with time use UTC unless offset specified.
    Also accepts Turkish calendar formats (DD.MM.YYYY, DD/MM/YYYY, DD-MM-YYYY).
    """
    if not val or not isinstance(val, str):
        return None
    val_str = val.strip()
    iso_match = re.fullmatch(r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?'
                             r'(?:Z|([+-]\d{2}:?\d{2}))?', val_str)
    if iso_match:
        offset = iso_match[1]
        # Reject invalid offsets before legacy date searches can match a timestamp fragment.
        if offset is not None and not re.fullmatch(r'[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9]', offset):
            return None
        try:
            dt = datetime.fromisoformat(val_str.replace('Z', '+00:00'))
            return dt.replace(tzinfo=timezone.utc).timestamp() if dt.tzinfo is None else dt.timestamp()
        except ValueError:
            return None
    match = DATE_PATTERN.fullmatch(val_str)
    if not match:
        m_tr = re.search(r'(\d{2})[-/. ](\d{2})[-/. ](\d{4})', val_str)
        if m_tr:
            d, m, y = int(m_tr[1]), int(m_tr[2]), int(m_tr[3])
            try:
                return datetime(y, m, d).timestamp()
            except (ValueError, OverflowError, OSError):
                return None
        m_slash = re.search(r'(\d{4})/(\d{2})/(\d{2})', val_str)
        if m_slash:
            y, m, d = int(m_slash[1]), int(m_slash[2]), int(m_slash[3])
            try:
                return datetime(y, m, d).timestamp()
            except (ValueError, OverflowError, OSError):
                return None
        return None

    year, month, day = int(match[1]), int(match[2]), int(match[3])
    has_time = bool(match[4])
    hour = int(match[4]) if match[4] else 0
    minute = int(match[5]) if match[5] else 0
    second = int(match[6]) if match[6] else 0
    try:
        if has_time:
            dt = datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)
            return dt.timestamp()
        else:
            # Naive datetime evaluates to start of local calendar day (#229 compatibility)
            dt = datetime(year, month, day)
            return dt.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _note_frontmatter_timestamp(path: Path, front_keys: tuple[str, ...], onerror=None) -> float | None:
    """Timestamp from frontmatter keys, prioritizing explicit metadata for sync immunity."""
    try:
        values = _front_values(read_head(path), front_keys, fold_values=False)
        for k in front_keys:
            raw = values.get(k)
            if raw:
                ts = _parse_timestamp(raw)
                if ts is not None:
                    return ts
    except OSError as exc:
        if onerror is not None:
            onerror(exc)
    except Exception:
        pass
    return None


def _note_age_and_source(path: Path, now: float) -> tuple[float, str]:
    """Age of a knowledge note in days and the date source used ('created', 'updated', or 'mtime').
    Prioritizes creation date for knowledge production rhythm (#469).
    """
    ts_created = _note_frontmatter_timestamp(path, ('created', 'created_at', 'date', 'tarih'))
    if ts_created is not None:
        return max(0.0, (now - ts_created) / 86400.0), 'created'

    ts_updated = _note_frontmatter_timestamp(path, ('updated_at', 'updated', 'modified'))
    if ts_updated is not None:
        return max(0.0, (now - ts_updated) / 86400.0), 'updated'

    try:
        mtime = path.stat().st_mtime
    except OSError:
        return 0.0, 'mtime'

    return max(0.0, (now - mtime) / 86400.0), 'mtime'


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


def _find_top_matching_dirs(vault: Path, matcher, onerror=None) -> list[Path]:
    vault = Path(vault).resolve()
    matched = []
    seen = set()
    try:
        entries = sorted(vault.iterdir())
    except OSError as exc:
        if onerror is not None:
            onerror(exc)
        return []

    for entry in entries:
        name = entry.name
        if name.startswith('.') or sensitive_excluded(name) or name in CODE_DIRS:
            continue
        folded = fold(name)
        matches = matcher(name, folded)
        if onerror is not None and not matches:
            continue
        try:
            is_directory = (stat.S_ISDIR(entry.lstat().st_mode) if onerror is not None
                            else entry.is_dir() and not entry.is_symlink())
            if not is_directory:
                continue
        except OSError as exc:
            if onerror is None:
                raise
            onerror(exc)
            continue
        if matches:
            try:
                resolved = entry.resolve()
                key = _path_key(resolved)
                if key not in seen:
                    seen.add(key)
                    matched.append(resolved)
            except OSError as exc:
                if onerror is not None:
                    onerror(exc)
    return matched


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
            if not valid:
                return _inbox_unavailable('inbox_settings_invalid')
            if cfg.get('folders'):
                folders = cfg['folders']
        except Exception as exc:
            return _inbox_unavailable('inbox_settings_unreadable', type(exc).__name__)

    try:
        rep = inbox_report(vault, state=state, now=now, folders=folders, include_note=include_note)
        folder_rows = rep.get('folders', [])
        total_notes = sum(f.get('notes', 0) for f in folder_rows)
        oldest_days = None
        for f in folder_rows:
            od = f.get('oldest_days')
            if od is not None:
                if oldest_days is None or od > oldest_days:
                    oldest_days = od

        has_yakala = any((vault / p / 'SKILL.md').is_file() for p in ('.agents/skills/beyin-yakala', '.claude/skills/beyin-yakala', '.kiro/skills/beyin-yakala'))
        result = {
            'count': total_notes,
            'oldest_days': oldest_days,
            'attention': rep.get('attention', False),
            'folders': folder_rows,
            'has_yakala': has_yakala,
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


def _scan_exclusion_keys(vault, state, *, strict=False):
    if state is None:
        return frozenset(), frozenset()
    from beyin_v3_index import READ_BACK, exclusions, root_keys
    keys, report = exclusions(state, vault)
    if strict and report:
        err = report.get('error')
        rerr = report.get('root_error')
        if (err and not str(err).startswith((READ_BACK, 'index-root.json: ' + READ_BACK))) or (
                rerr and not str(rerr).startswith(READ_BACK)):
            raise ValueError('index_exclusions_invalid')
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
                if not lines:
                    if line.lstrip('\ufeff').strip() != '---':
                        # Two such marks open a UTF-16 file, whose header this does not read.
                        return None if line.startswith('\ufffd') and raw_header_hides(path.read_bytes()[:limit]) else {}
                    lines.append(line)
                    size += len(line)
                    if size > limit:
                        return None
                    continue
                lines.append(line)
                size += len(line)
                if size > limit:
                    return None
                if line.strip() == '---':
                    if any('\ufffd' in row for row in lines) and raw_header_hides(path.read_bytes()[:limit]):
                        return None
                    try:
                        # An indented one may not end the header: the parser has to see what follows.
                        metadata, _ = parse(''.join(lines) if line.startswith('---') else note_text(path.read_bytes()[:limit]))
                    except (TypeError, ValueError, RecursionError):
                        return None
                    return {key: fold(str(metadata[key])).strip() for key in keys
                            if key in metadata and metadata[key] is not None}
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
        # Missing visibility keeps the internal default. Anything else must be public or internal:
        # secret, restricted, private, and a list such as ["private"] are invalid to sync and stay out.
        visibility = values.get('visibility')
        if visibility not in (None, 'public', 'internal'):
            return False
        from beyin_v3 import _untrusted
        if _untrusted(values):
            return False
        return True
    except OSError as exc:
        if onerror is not None:
            onerror(exc)
        return False
    except ValueError:
        return False


def scan_stale_tasks(vault: Path, now: float, stale_days: int = 14, state: Path | None = None) -> dict:
    """Scan open tasks for inactivity.

    Follows core sync invariant (beyin_v3.py:637-639: 'file mtime is not a date:
    synced vaults rewrite it'). Tasks without frontmatter date are listed as
    undated (age_days: None) rather than inventing an age from file mtime.
    Open tasks include active, waiting, and blocked tasks.
    """
    from beyin_v3 import CLOSED_TASK_STATUSES, RETIRED_STATUSES, _path_redirected, _status_word
    from beyin_v3_index import dir_key
    from beyin_v3_sync import parse
    not_open = CLOSED_TASK_STATUSES | RETIRED_STATUSES  # as in recap
    vault = Path(vault).resolve()
    try:
        excluded, root_excluded = _scan_exclusion_keys(vault, state, strict=True)
    except (OSError, ValueError, RecursionError):
        return {'status': 'unavailable', 'reason': 'index_exclusions_invalid',
                'stale_days_threshold': stale_days, 'open_count': 0, 'stale_count': 0,
                'undated_count': 0, 'stale_tasks': [], 'undated_tasks': [],
                'errors': ['index_exclusions_invalid']}
    open_tasks = []
    stale_tasks = []
    undated_tasks = []
    seen_files = set()

    # Only exception classes leave this scanner: unreadable source names or raw
    # filesystem messages may contain private information.
    errors = []

    def scan_error(exc):
        errors.append(type(exc).__name__)

    def is_task_dir(name: str, folded: str) -> bool:
        return (dir_key(name) not in excluded and dir_key(name) not in root_excluded
                and ('task' in folded or 'gorev' in folded))

    task_folders = _find_top_matching_dirs(vault, is_task_dir, onerror=scan_error)
    seen_dirs = {_path_key(folder) for folder in task_folders}

    for starter in ('tasks', '500-Tasks', 'Görevler', '✅ 500-Tasks'):
        if dir_key(starter) in excluded or dir_key(starter) in root_excluded:
            continue
        f = vault / starter
        try:
            if stat.S_ISDIR(f.lstat().st_mode):
                res = f.resolve()
                key = _path_key(res)
                if key not in seen_dirs:
                    seen_dirs.add(key)
                    task_folders.append(res)
        except FileNotFoundError:
            pass
        except OSError as exc:
            scan_error(exc)

    for folder in task_folders:
        if dir_key(folder.name) in excluded or dir_key(folder.name) in root_excluded:
            continue
        for root, dirs, files in os.walk(folder, onerror=scan_error):
            readable_dirs = []
            for name in dirs:
                if (name.startswith('.') or name in CODE_DIRS or sensitive_excluded(name)
                        or dir_key(name) in excluded):
                    continue
                try:
                    if stat.S_ISDIR((Path(root) / name).lstat().st_mode) and not _path_redirected(Path(root) / name):
                        readable_dirs.append(name)
                except OSError as exc:
                    scan_error(exc)
            dirs[:] = readable_dirs
            for f in files:
                file_path = Path(root) / f
                if file_path.suffix.lower() != '.md' or not _scan_allowed(
                        file_path, vault, excluded, onerror=scan_error, root_excluded=root_excluded):
                    continue

                f_key = _path_key(file_path)
                if f_key in seen_files:
                    continue
                seen_files.add(f_key)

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
                if not isinstance(front, dict):
                    front = {}
                record = dict(front, kind='task')
                status = _status_word(record) or 'open'
                closed = status in not_open

                # Four spaces or a tab start a code indent, not task metadata.
                live_lines = [line.strip() for line in _unfenced_thread_lines(body.splitlines())
                              if not re.match(r'^(?: {4}| {0,3}\t)', line)]
                # Older notes use 'open' as a placeholder and put the actual status in the body.
                # A V3 status such as 'active' or 'waiting' remains authoritative.
                if status == 'open':
                    for line in live_lines:
                        m = re.match(r'(?i)^status:\s*(.+)', line)
                        if m and _status_word({'kind': 'task', 'status': m.group(1)}) in not_open:
                            closed = True
                            break

                if closed:
                    continue

                # Title
                raw_title_val = _front_values(text, ('title', 'baslik'), fold_values=False)
                title = raw_title_val.get('title') or raw_title_val.get('baslik') or ''
                if not title:
                    title = _heading_title(body.splitlines())
                if not title:
                    title = Path(f).stem

                # Date priority: frontmatter ONLY (sync immunity).
                # Follow core invariant (beyin_v3.py:639): "file mtime is not a date: synced vaults rewrite it".
                errors_before_date = len(errors)
                ts = _note_frontmatter_timestamp(
                    file_path,
                    ('updated_at', 'updated', 'modified', 'last_modified', 'date_modified', 'created_at', 'created', 'date', 'tarih'),
                    onerror=scan_error,
                )
                if len(errors) != errors_before_date:
                    continue

                try:
                    rel = file_path.relative_to(vault).as_posix()
                except ValueError:
                    rel = str(file_path)

                if ts is None:
                    # Date unknown; do not invent age from mtime
                    task_info = {
                        'path': rel,
                        'title': title,
                        'status': status,
                        'age_days': None,
                    }
                    undated_tasks.append(task_info)
                    open_tasks.append(task_info)
                else:
                    age = max(0.0, (now - ts) / 86400.0)
                    task_info = {
                        'path': rel,
                        'title': title,
                        'status': status,
                        'age_days': round(age, 1),
                    }
                    open_tasks.append(task_info)
                    if age >= stale_days:
                        stale_tasks.append(task_info)

    stale_tasks.sort(key=lambda x: x['age_days'], reverse=True)
    report = {
        'open_count': len(open_tasks),
        'stale_count': len(stale_tasks),
        'undated_count': len(undated_tasks),
        'stale_days_threshold': stale_days,
        'stale_tasks': stale_tasks,
        'undated_tasks': undated_tasks,
    }
    if errors:
        report.update(status='partial', reason='task_scan_incomplete', errors=sorted(set(errors)))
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
    item_title, item_body = None, []
    for line in lines:
        if re.match(r'^(?:[-*+]|\d+[.)])[ \t]+\[[xX-]\](?:\s|$)', line):
            if item_title is not None:
                yield item_title, '\n'.join(item_body)
            # A completed or cancelled ([-]) top-level item and its continuation belong to no open topic.
            item_title, item_body = None, []
            continue
        if re.match(r'^[ \t]+', line):
            if item_title is not None:
                item_body.append(line)
            continue
        bullet_match = re.match(r'^(?:[-*+]|\d+[.)])[ \t]+(.+)$', line)
        if bullet_match:
            if item_title is not None:
                yield item_title, '\n'.join(item_body)
            raw_title = bullet_match[1].strip()
            clean_title = re.sub(r'^\[[ \t]*\][ \t]*', '', raw_title)
            m_bold = re.match(r'^\*\*(.*?)\*\*(.*)$', clean_title)
            if m_bold:
                clean_title = m_bold[1] + m_bold[2]
            # An item that held only a %% comment %% has no title left and is no topic.
            item_title = clean_title if clean_title.strip() else None
            item_body = [line]
        elif item_title is not None:
            item_body.append(line)
    if item_title is not None:
        yield item_title, '\n'.join(item_body)


def _heading_word(label):
    """First word of a section heading, folded, without the emoji, number or bold marks around it."""
    label = fold(label).strip()
    word = re.search(r'[^\W\d_](?:\S*[^\W\d_])?', label)
    # "Aktif olmayan konular" and a crossed out heading hold what is no longer open.
    if label.startswith('~~') or word and re.match(r'(?:aktif|acik)\W+(?:olmayan|degil)', label[word.start():]):
        return 'kapali'
    return word[0] if word else ''


def _thread_bullet_topics(lines):
    """Parse each active container separately so dates cannot cross headings."""
    active, section = True, []
    from beyin_v3_passage import _heading
    for line in lines:
        heading = _heading(line) if line.startswith('#') else None  # an indented one is text of its item
        if heading and heading[1] and heading[0] <= 2:  # "##" alone names no section
            yield from _bullet_topics(section)
            section = []
            level, label = heading
            word = _heading_word(label)
            active = (word in ('active', 'aktif', 'acik', 'open') if level == 2
                      else not (word == 'closed' or word.startswith(('kapan', 'kapali'))))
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

    # First pass: collect ### topics in active containers
    hash_topics = []
    active, title, body = True, None, []
    for line in unfenced:
        # An indented one is text of its item. "##" alone names no section, but a ### that held only
        # a comment ends the topic above it.
        heading = _heading(line) if line.startswith('#') else None
        if heading and (heading[1] or re.fullmatch(r'###[ \t]{2,}', line)) and heading[0] <= 3:
            if title is not None:
                hash_topics.append((title, '\n'.join(body)))
            title, body = None, []
            level, label = heading
            if level < 3:
                word = _heading_word(label)
                active = (word in ('active', 'aktif', 'acik', 'open') if level == 2
                          else not (word == 'closed' or word.startswith(('kapan', 'kapali'))))
            elif active:
                title, body = label or None, [label]
        elif title is not None:
            body.append(line)
    if title is not None:
        hash_topics.append((title, '\n'.join(body)))

    if hash_topics:
        for t, b in hash_topics:
            yield t, b
        return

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
        try:
            excluded, root_excluded = _scan_exclusion_keys(vault, state, strict=True)
        except (OSError, ValueError, RecursionError):
            return dict(report, status='unavailable', reason='index_exclusions_invalid')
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
    try:
        from beyin_v3_projections import is_distillation_path_excluded
    except ImportError:  # 3.25.1 projections during an interrupted update or rollback
        def is_distillation_path_excluded(relative):
            folded = relative.casefold()
            return folded.startswith('knowledge/v3/') or folded in ('knowledge/index.md', 'knowledge/log.md')
    from beyin_v3 import _path_redirected
    from beyin_v3_compact import _frontmatter_end
    from beyin_v3_index import dir_key

    vault = Path(vault).resolve()
    try:
        excluded, root_excluded = _scan_exclusion_keys(vault, state, strict=True)
    except (OSError, ValueError, RecursionError):
        return {'status': 'unavailable', 'reason': 'index_exclusions_invalid',
                'digest_days': digest_days, 'count': 0, 'mtime_count': 0, 'items': []}
    recent_items = []
    seen_files = set()
    errors = set()  # exception classes only, as in scan_stale_tasks: a source name may be private

    def scan_error(exc):
        if not isinstance(exc, FileNotFoundError):  # absent, or deleted during the scan
            errors.add(type(exc).__name__)

    def is_knowledge_dir(name: str, folded: str) -> bool:
        return 'knowledge' in folded or 'bilgi' in folded or 'decision' in folded or 'karar' in folded

    knowledge_folders = _find_top_matching_dirs(vault, is_knowledge_dir, onerror=scan_error)
    seen_dirs = {_path_key(folder) for folder in knowledge_folders}

    for starter in ('knowledge', '🧠 500-Knowledge', '500-Knowledge', 'decisions'):
        f = vault / starter
        if f.is_dir() and not f.is_symlink():
            try:
                res = f.resolve()
                key = _path_key(res)
                if key not in seen_dirs:
                    seen_dirs.add(key)
                    knowledge_folders.append(res)
            except OSError:
                pass

    for folder in knowledge_folders:
        if not folder.is_relative_to(vault):
            continue  # a junction to another disk: not indexed either
        if dir_key(folder.name) in excluded or dir_key(folder.name) in root_excluded:
            continue
        for root, dirs, files in os.walk(folder, onerror=scan_error):
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in CODE_DIRS
                       and not sensitive_excluded(d) and dir_key(d) not in excluded and not _path_redirected(Path(root) / d)]
            for f in files:
                file_path = Path(root) / f
                rel = file_path.relative_to(vault).as_posix()
                if (file_path.suffix.lower() != '.md' or is_distillation_path_excluded(rel) or not _scan_allowed(
                        file_path, vault, excluded, onerror=scan_error, root_excluded=root_excluded)):
                    continue

                f_key = _path_key(file_path)
                if f_key in seen_files:
                    continue
                seen_files.add(f_key)

                age, date_source = _note_age_and_source(file_path, now)
                if age <= digest_days:
                    title = ''
                    try:
                        head = read_head(file_path)
                        val = _front_values(head, ('title', 'baslik'), fold_values=False)
                        title = val.get('title') or val.get('baslik') or ''
                        if not title:
                            lines = head.splitlines()
                            title = _heading_title(lines[_frontmatter_end(lines):])
                    except OSError:
                        pass

                    if not title:
                        title = Path(f).stem

                    recent_items.append({
                        'path': rel,
                        'title': title,
                        'age_days': round(age, 1),
                        'date_source': date_source,
                    })

    outcomes_file = vault / 'outcomes.md'
    if _scan_allowed(outcomes_file, vault, excluded, onerror=scan_error, root_excluded=root_excluded):
        age, date_source = _note_age_and_source(outcomes_file, now)
        if age <= digest_days:
            recent_items.append({
                'path': 'outcomes.md',
                'title': 'Kazanimlar ve Sonuclar',
                'age_days': round(age, 1),
                'date_source': date_source,
            })

    recent_items.sort(key=lambda x: x['age_days'])
    mtime_count = sum(1 for it in recent_items if it.get('date_source') == 'mtime')
    report = {
        'digest_days': digest_days,
        'count': len(recent_items),
        'mtime_count': mtime_count,
        'items': recent_items,
    }
    if errors:
        report.update(status='partial', reason='digest_scan_incomplete', errors=sorted(errors))
    return report


def scan_companion(vault: Path, state: Path | None = None, now: float | None = None) -> dict:
    """Scan companion folder: rule count, active threads, and latest session stamp.

    Active threads are counted from '### ' headings under ## Active Threads section,
    matching both the template structure and companion-compact conventions.
    """
    vault = Path(vault).resolve()
    info = {'rules_count': 0, 'active_threads': 0, 'last_session': None, 'active_presence': 0}
    unreadable = set()

    def eligible(path):
        try:
            mode = path.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            unreadable.add(path.name)
            return False
        if stat.S_ISDIR(mode):
            unreadable.add(path.name)
        return stat.S_ISREG(mode)

    from beyin_v3_companion import enabled
    if not enabled(vault):
        return dict(info, status='off')
    comp_dir = None
    companions = companion_names(vault, state)

    for name in companions:
        c = vault / name
        if c.is_dir() and not c.is_symlink():
            comp_dir = c
            break

    if not comp_dir:
        for d in ('🔮 850-Companion', 'Companion', '850-Companion', 'companion'):
            c = vault / d
            if c.is_dir() and not c.is_symlink():
                comp_dir = c
                break

    if comp_dir:
        rules_file = comp_dir / 'Kurallar.md'
        if eligible(rules_file):
            try:
                from beyin_v3_compact import _frontmatter_end
                lines = rules_file.read_text(encoding='utf-8-sig').splitlines()
                # Frontmatter lists (Obsidian writes tags that way) and fenced examples are not rules.
                info['rules_count'] = _rule_count(lines[_frontmatter_end(lines):])
            except (OSError, UnicodeDecodeError):
                unreadable.add(rules_file.name)

        threads_file = comp_dir / 'Threads.md'
        if eligible(threads_file):
            try:
                from beyin_v3_companion import without_parked
                text = without_parked(threads_file.read_text(encoding='utf-8-sig'))
                lines = list(_unfenced_thread_lines(text.splitlines()))
                text = '\n'.join(lines)
                closed = ('closed', 'kapan', 'kapal', 'onceki', 'arsiv')
                in_active = False
                has_active_section = False
                active_lines = []
                for line in lines:
                    word = _heading_word(line.strip()[2:]) if re.match(r'\s*##\s', line) else ''
                    if word == 'open' or word.startswith(('active', 'aktif', 'acik')):
                        in_active = True
                        has_active_section = True
                        continue
                    elif in_active and word.startswith(closed):
                        in_active = False
                        break
                    elif in_active:
                        active_lines.append(line)

                if not has_active_section:
                    for line in lines:
                        if re.match(r'\s*##\s', line) and _heading_word(line.strip()[2:]).startswith(closed):
                            break
                        active_lines.append(line)

                active_text = '\n'.join(active_lines)
                headers = re.findall(r'(?m)^###[ \t]+\S', active_text)
                if headers:
                    info['active_threads'] = len(headers)
                else:
                    legacy_count = len(re.findall(
                        r'(?i)\*\*(?:status|durum):\*\*[ \t]*(?:[^\w\n]*)[ \t]*(?:active|aktif)',
                        active_text or text
                    ))
                    if legacy_count:
                        # Existing headingless records may contain action bullets.
                        info['active_threads'] = legacy_count
                    else:
                        from beyin_v3_compact import _frontmatter_end
                        source_lines = text.splitlines()
                        info['active_threads'] = sum(1 for _ in _thread_bullet_topics(
                            source_lines[_frontmatter_end(source_lines):]))
            except (OSError, UnicodeDecodeError):
                unreadable.add(threads_file.name)

        session_file = comp_dir / 'Last-Session.md'
        if eligible(session_file):
            try:
                text = session_file.read_text(encoding='utf-8-sig')
                m = re.search(r'##\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})', text)
                if m:
                    info['last_session'] = m.group(1)
            except (OSError, UnicodeDecodeError):
                unreadable.add(session_file.name)

    if unreadable:
        info.update(status='partial', unreadable_sources=sorted(unreadable))

    # Presence check for active sessions across devices
    presence_dir = vault / '.presence'
    if presence_dir.is_dir() and not presence_dir.is_symlink():
        active = 0
        now_ts = time.time() if now is None else now
        try:
            for p_file in presence_dir.glob('*.json'):
                if not _is_safe_file(p_file):
                    continue
                try:
                    data = json.loads(p_file.read_text(encoding='utf-8'))
                    heartbeat = data.get('heartbeat') or p_file.stat().st_mtime
                    if now_ts - heartbeat < 2700:  # < 45 minutes
                        active += 1
                except Exception:
                    pass
        except OSError:
            pass
        info['active_presence'] = active

    return info


def generate_recommendations(inbox: dict, tasks: dict, digest: dict, companion: dict, threads: dict | None = None) -> list[str]:
    recs = []
    if tasks.get('status') == 'partial':
        recs.append('Gorev taramasi eksik; sayilar yalniz okunabilen kaynaklari kapsiyor. Dosya/klasor erisimini kontrol edip triage komutunu yeniden calistirin.')
    if inbox.get('count', 0) > 0:
        if inbox.get('has_yakala', False):
            recs.append(
                f"Gelen kutusunda bekleyen {inbox['count']} kaynak var. Kalici bilgi notlarina donusturmek icin 'beyin-yakala' kullanin."
            )
        else:
            recs.append(
                f"Gelen kutusunda bekleyen {inbox['count']} kaynak var. Kalici bilgi notlarina donusturmek icin 'note-create' / beyin skill'inin ham notu bilgi notuna cevirme akisini kullanin."
            )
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
    elif digest.get('count', 0) == 0:
        recs.append(
            f"Son {digest['digest_days']} gunde yeni bilgi/karar notu uretilmedi. Ogrenilenleri knowledge/ altina damitin."
        )
    else:
        mtime_count = digest.get('mtime_count', 0)
        mtime_note = f" ({mtime_count} notta mtime'a dayandi)" if mtime_count > 0 else ""
        recs.append(
            f"Son {digest['digest_days']} gunde {digest['count']} bilgi notu tarih onceligine gore yeni sayildi{mtime_note}; ritim saglikli."
        )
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
    inbox = report.get('inbox', {})
    lines.append('[Gelen Kutusu / Yakalananlar]')
    if inbox.get('status') == 'unavailable':
        reason = inbox.get('reason', 'inbox_scan_failed')
        detail = 'inbox-report.json: ' if reason.startswith('inbox_settings_') else ''
        lines.append('  Taranamadi: ' + detail + _strip_terminal_controls(reason))
        if inbox.get('error'):
            lines.append('  Hata: ' + _inbox_error_code(inbox['error']))
    elif inbox.get('status') == 'partial':
        lines.append(f"  Taranabilen bekleyen kaynak: {inbox.get('count', 0)} (eksik tarama)")
        if inbox.get('error'):
            lines.append('  Hata: ' + _inbox_error_code(inbox['error']))
    else:
        lines.append(f"  Bekleyen kaynak: {inbox.get('count', 0)}")
    folders = inbox.get('folders', [])
    if folders:
        for f in folders:
            fn = _strip_terminal_controls(f.get('folder', ''))
            cnt = f.get('notes', 0)
            od = f.get('oldest_days')
            if 'error' in f:
                detail = f'{cnt} not sayilabildi; tarama eksik' if cnt else 'Taranamadi'
                lines.append(f"  - {fn}: {detail} ({_inbox_error_code(f['error'])})")
            elif od is not None:
                lines.append(f"  - {fn}: {cnt} not (en eski: {od} gun once)")
            else:
                lines.append(f"  - {fn}: {cnt} not")
    elif inbox.get('oldest_days') is not None:
        lines.append(f"  En eski: {inbox.get('oldest_days')} gun once")
    lines.append('')

    tasks = report.get('tasks', {})
    stale_count = tasks.get('stale_count', 0)
    undated_count = tasks.get('undated_count', 0)
    stale_thresh = tasks.get('stale_days_threshold', 14)
    lines.append(f"[Hareketsiz Gorevler] (>{stale_thresh} gun)")
    if tasks.get('status') == 'unavailable':
        lines.append('  Taranamadi: ' + _strip_terminal_controls(tasks.get('reason', 'unavailable')))
        lines.append('')
    else:
        if tasks.get('status') == 'partial':
            lines.append('  Gorev taramasi eksik; sayilar yalniz okunabilen kaynaklari kapsiyor.')
            summary_parts = [f"Taranabilen acik gorev: {tasks.get('open_count', 0)}", f"Hareketsiz: {stale_count}"]
        else:
            summary_parts = [f"Acik gorev: {tasks.get('open_count', 0)}", f"Hareketsiz: {stale_count}"]
        if undated_count > 0:
            summary_parts.append(f"Tarihsiz: {undated_count}")
        lines.append('  ' + ', '.join(summary_parts))

        for t in tasks.get('stale_tasks', [])[:5]:
            title = _strip_terminal_controls(t.get('title', ''))
            st = t.get('status', 'open')
            st_label = f" [{st}]" if st not in ('open', 'active') else ""
            path = _strip_terminal_controls(t.get('path'))
            lines.append(f"  - {path}: {title}{st_label} ({t.get('age_days', 0)} gun once)")
        if stale_count > 5:
            lines.append(f"  ... ve {stale_count - 5} gorev daha")
        if undated_count > 0:
            lines.append(f"  (Not: {undated_count} gorevde frontmatter tarih alani yok; mtime yerine tarihsiz sayildi)")
        lines.append('')

    if 'threads' in report and report['threads'].get('status') != 'off':
        threads = report['threads']
        lines.append('[Acik Konular / Threads]')
        lines.append(f"  Acik: {threads.get('open_count', 0)}, Hareketsiz: {threads.get('stale_count', 0)}, "
                     f"Tarihsiz: {threads.get('undated_count', 0)}")
        lines.append('  En yeni ISO tarih anmasi kullanilir; durumun dogrulandigi anlamina gelmez. mtime kullanilmaz.')
        if threads.get('status') == 'unavailable':
            lines.append('  Taranamadi: ' + _strip_terminal_controls(threads.get('reason', 'unavailable')))
        for key in ('stale_threads', 'undated_threads'):
            for item in threads.get(key, [])[:5]:
                title = _strip_terminal_controls(item.get('title', ''))
                path = _strip_terminal_controls(item.get('path', ''))
                age = f"{item['last_date']}, {item['age_days']} gun once" if item.get('last_date') else 'tarihsiz'
                lines.append(f"  - {path}: {title} ({age})")
            if len(threads.get(key, [])) > 5:
                lines.append(f"  ... ve {len(threads[key]) - 5} konu daha")
        lines.append('')

    if 'review' in report:
        review = report['review']
        lines.append('[Yeniden Bakilacak Notlar] (review_at, bilgi)')
        if review.get('status') == 'unavailable':
            lines.append('  Taranamadi; doctor ve sync ile kontrol edin.')
        else:
            lines.append(f"  Tarihi gelen: {review.get('due_count', 0)}")
            for item in review.get('due', [])[:5]:
                source = _strip_terminal_controls(item.get('source') or '')
                lines.append(f"  - {source}: {item['review_at']} ({item['days_overdue']} gun once)")
            if review.get('due_count', 0) > 5:
                lines.append(f"  ... ve {review['due_count'] - 5} not daha")
            if review.get('stale_count', 0):
                lines.append('  Degismis veya okunamayan indeks kaynaklari sayilmadi; sync calistirin.')
            if review.get('invalid_count', 0):
                lines.append(f"  Gecersiz review_at: {review['invalid_count']}; doctor ile kontrol edin.")
        lines.append('')

    digest = report.get('digest', {})
    digest_days = digest.get('digest_days', 7)
    digest_count = digest.get('count', 0)
    mtime_count = digest.get('mtime_count', 0)
    lines.append(f"[Bilgi ve Karar Ozeti] (son {digest_days} gun)")
    if digest.get('status') == 'unavailable':
        lines.append('  Taranamadi: ' + _strip_terminal_controls(digest.get('reason', 'unavailable')))
        lines.append('')
    else:
        lines.append("  Tarih onceligi: created, yoksa updated, yoksa mtime; eski created varsa yeni updated sayilmaz.")
        if digest.get('status') == 'partial':
            lines.append('  Bilgi notu taramasi eksik; sayi yalniz okunabilen kaynaklari kapsiyor.')
        if mtime_count > 0:
            lines.append(f"  Tarih onceligine gore yeni sayilan not: {digest_count} ({mtime_count} notta mtime'a dayanildi)")
        else:
            lines.append(f"  Tarih onceligine gore yeni sayilan not: {digest_count}")
        for k in digest.get('items', [])[:5]:
            title = _strip_terminal_controls(k.get('title', ''))
            lines.append(f"  - {_strip_terminal_controls(k.get('path'))}: {title}")
        if digest_count > 5:
            lines.append(f"  ... ve {digest_count - 5} not daha")
        lines.append('')

    comp = report.get('companion', {})
    if comp.get('status') != 'off':
        lines.append('[Eslikci ve Akis]')
        unreadable = comp.get('unreadable_sources', [])
        if comp.get('status') == 'partial':
            lines.append('  Eslikci taramasi eksik; okunamayan kaynaklar sayilmadi.')
        if 'Kurallar.md' in unreadable:
            lines.append('  Kurallar: taranamadi')
        else:
            lines.append(f"  Kurallar: {comp.get('rules_count', 0)} kural")
        if 'Threads.md' in unreadable:
            lines.append('  Acik is parcaciklari: taranamadi')
        else:
            lines.append(f"  Acik is parcaciklari: {comp.get('active_threads', 0)} thread")
        if 'Last-Session.md' in unreadable:
            lines.append('  Son oturum: taranamadi')
        elif comp.get('last_session'):
            lines.append(f"  Son oturum: {comp.get('last_session')}")
        if comp.get('active_presence', 0) > 0:
            lines.append(f"  Aktif diger cihaz oturumlari: {comp.get('active_presence')}")
        lines.append('')

    recs = report.get('recommendations', [])
    if recs:
        lines.append('[Sindirim Onerileri]')
        for i, r in enumerate(recs, 1):
            lines.append(f"  {i}. {r}")

    # Every remaining field (session name, recommendation text) goes through the same filter;
    # the report's own line breaks and tabs stay.
    return _TERMINAL_CONTROLS.sub('', '\n'.join(lines))
