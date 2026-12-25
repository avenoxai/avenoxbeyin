"""Plain-language Turkish daily summary for `recap --human [--days N]`."""
from __future__ import annotations

from datetime import date, datetime, timezone
from itertools import takewhile
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from textwrap import dedent
import time
import unicodedata
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

try:
    from beyin_v3_files import about
except ImportError:  # not beside this module: an interrupted update, or a load by path
    from contextlib import nullcontext as about



MAX_READ_BYTES = 4 * 1024 * 1024
MAX_THREADS_BYTES = 2 * 1024 * 1024
MAX_OPEN_TASKS_SHOWN = 15
MAX_CARRIED_SHOWN = 15
MAX_OVERDUE_TASKS_SHOWN = 15
MAX_UNREADABLE_SHOWN = 15

# Bidirectional overrides can reorder terminal display; Cc covers ESC/BEL/etc.
_BIDI_CONTROLS = frozenset('\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')

_TR_ASCII = str.maketrans({
    'ğ': 'g', 'Ğ': 'G', 'ü': 'u', 'Ü': 'U', 'ş': 's', 'Ş': 'S',
    'ı': 'i', 'İ': 'I', 'ö': 'o', 'Ö': 'O', 'ç': 'c', 'Ç': 'C',
    '—': '-', '–': '-', '“': '"', '”': '"', '’': "'",
})

_NEXT_LINE = _pattern(
    r'(?i)^[ \t]*(?:[-*+][ \t]+)?(?:\*\*)?'
    r'(?:next(?:[ \t]+step)?|sonraki(?:[ \t]+ad[ıi]m)?|s[ıi]radaki(?:[ \t]+ad[ıi]m)?)'
    r'(?:[ \t]*\([^\n]*?\))?[ \t]*(?::(?:\*\*)?|\*\*[ \t]*:)[ \t]*(.*?)[ \t]*$'
)
# Text below a label that is no step of it: a heading, table, quote, comment or another plain label (`Durum: …`).
_NOT_A_STEP = re.compile(r'[#|>]|<!--|[^\W\d_]+(?:[ \t]+[^\W\d_]+){0,2}[ \t]*:(?:[ \t]|$)')

_PLACEHOLDER_NEXT = frozenset({'', '-', '—', 'none', '(none)', 'yok', '(yok)', 'n/a', 'tbd'})

# The `(kart: …; arşiv: …)` source note companion-compact adds to an open item it carries.
_CARRIED_FROM = _pattern(r'[ \t]*\(kart: (?:(?!\(kart: ).)*\)[ \t]*$')

_STATUS_TR = {
    'waiting': 'beklemede',
    'blocked': 'engelli',
    'inbox': 'henüz planlanmadı',
}

_TR_CASE = str.maketrans({'I': 'ı', 'İ': 'i'})
_DAY_RE = _pattern(r'^\d{4}-\d{2}-\d{2}$')


def _turkish_key(text: str) -> str:
    return unicodedata.normalize('NFC', text).translate(_TR_CASE).casefold()


def plain_text(value) -> str:
    """One safe line from stored text: newlines fold, control and bidi characters become '?'."""
    text = str(value if value is not None else '').replace('\r\n', '\n').strip('\r\n')
    return ''.join(
        ' / ' if ch in '\n\r\u2028\u2029\x85' else
        ' ' if ch == '\t' else
        '?' if unicodedata.category(ch) == 'Cc' or ch in _BIDI_CONTROLS else ch
        for ch in text
    ).strip()


def write_human_output(text: str, stream=None) -> None:
    """Write human text safely even if stdout uses a legacy non-UTF-8 encoding."""
    target = sys.stdout if stream is None else stream
    try:
        print(text, file=target)
    except UnicodeEncodeError:
        encoding = getattr(target, 'encoding', None) or 'ascii'
        fallback = text.translate(_TR_ASCII)
        safe = fallback.encode(encoding, errors='replace').decode(encoding, errors='replace')
        print(safe, file=target)


def _is_link_or_reparse(info) -> bool:
    """True for symlinks and Windows junctions. os.lstat gives a tag for those only; a file that OneDrive
    manages can carry the reparse attribute as well and is no link."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))


def _safe_regular_file(path: Path, vault: Path, *, max_bytes: int = MAX_READ_BYTES) -> bool:
    """Verify every component from vault to path has no symlink/reparse and target is a bounded file."""
    try:
        vault_root = vault.resolve()
        rel = path.relative_to(vault_root)
    except (OSError, ValueError):
        return False
    current = vault_root
    for part in rel.parts:
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return False
        if _is_link_or_reparse(info):
            return False
    try:
        final_info = os.lstat(path)
        if _is_link_or_reparse(final_info) or not stat.S_ISREG(final_info.st_mode):
            return False
        if final_info.st_nlink > 1 or final_info.st_size > max_bytes:
            return False
        return path.resolve().is_relative_to(vault_root)
    except (OSError, ValueError):
        return False


def _ensure_period(sentence: str) -> str:
    text = sentence.rstrip()
    if not text:
        return ''
    if text[-1] in '.!?':
        return text
    return text + '.'


def source_filter(vault: Path, state: Path | None, *, index_walk_skips=()):
    """Authorize live evidence against privacy and index exclusions, accounting for any supplied scan skips."""
    from beyin_v3 import sensitive_source
    from beyin_v3_index import dir_key, exclusions, root_keys
    from beyin_v3_triage import _scan_allowed

    # Resolve the trusted root once, leaving each candidate component for lstat.
    vault = Path(vault).resolve()
    keys, report = exclusions(state, vault) if state is not None else (frozenset(), None)
    rkeys = root_keys(report)
    if report and report.get('error'):
        with about(Path(state) / ('index-root.json' if str(report['error']).startswith('index-root.json') else 'index.json')):
            raise ValueError('Dizin gizlilik ayarları okunamadı.')

    def allowed(source, *, reference=False):
        relative = Path(source)
        if not relative.parts or relative.is_absolute() or relative.drive:
            return False
        if any(part.startswith('.') for part in relative.parts) or sensitive_source(source):
            return False
        # A receipt used as evidence can describe other withheld sources.
        # Its own public header alone cannot authorize a second-hand claim.
        if reference and dir_key(relative.parts[0]) == 'receipts':
            return False
        path = vault / relative
        return _safe_regular_file(path, vault) and _scan_allowed(
            path, vault, keys, index_walk_skips=index_walk_skips, root_excluded=rkeys)

    return allowed


def evidence_counts(receipts):
    counts = {}
    for item in receipts.get('items', []):
        status = item.get('write_evidence')
        if status:
            counts[status] = counts.get(status, 0) + 1
    return counts


def evidence_sentence(counts):
    labels = [('verified', 'yazımı gözlendi'), ('partial', 'kısmen gözlendi'),
              ('claim_only', 'yalnızca beyan'), ('external', 'kasa dışı iş'), ('unknown', 'kanıt durumu bilinmiyor')]
    return 'Gösterilen iş kayıtlarında kaynak değişikliği: ' + ', '.join(
        f'{counts[status]} {label}' for status, label in labels if counts.get(status)) + '.'


def _group_receipt_sessions(receipt_result: dict) -> list[dict]:
    """Group receipt items by session (one entry per session; sessionless receipts stay distinct)."""
    items = receipt_result.get('items') or []
    if not items:
        return []

    groups = []
    index_by_key = {}
    for item in items:
        source = item.get('source', '')
        session_id = item.get('session')
        key = (item.get('day'), item.get('client'), session_id) if session_id else (None, source)
        idx = index_by_key.get(key)
        if idx is None:
            index_by_key[key] = len(groups)
            groups.append({
                'day': item.get('day') or str(item.get('created_at', ''))[:10],
                'items': [item],
            })
        else:
            groups[idx]['items'].append(item)

    sessions = []
    for group in groups:
        # receipt_result['items'] is newest-first; reverse within a session so summaries read chronologically.
        ordered = list(reversed(group['items']))
        summaries = []
        seen_summaries = set()
        visible_refs = []
        seen_refs = set()
        links = []
        seen_links = set()
        private_refs = 0
        missing_refs = 0
        withheld_count = 0

        for item in ordered:
            if item.get('summary_withheld'):
                withheld_count += 1
            else:
                text = plain_text(item.get('summary', ''))
                if text and text not in seen_summaries:
                    seen_summaries.add(text)
                    summaries.append(text)
            for ref in item.get('refs') or []:
                cleaned = plain_text(ref)
                if cleaned and cleaned not in seen_refs:
                    seen_refs.add(cleaned)
                    visible_refs.append(cleaned)
            for link in item.get('links') or []:
                cleaned = plain_text(link)
                if cleaned and cleaned not in seen_links:
                    seen_links.add(cleaned)
                    links.append(cleaned)
            withheld = item.get('refs_withheld') or {}
            private_refs += int(withheld.get('private') or 0)
            missing_refs += int(withheld.get('missing') or 0)

        sessions.append({
            'day': plain_text(group['day']),
            'summaries': summaries,
            'all_withheld': bool(withheld_count and not summaries),
            'withheld_count': withheld_count,
            'refs': visible_refs,
            'links_count': len(links),
            'private_refs': private_refs,
            'missing_refs': missing_refs,
        })
    return sessions


def _below_label(lines: list[str], index: int) -> list[str]:
    """The steps under a label that stands alone on its line: its open list items, or the text right below it."""
    from beyin_v3_compact import CARD_FIELD, ITEM, RULE, _following_open_list
    label, below = lines[index], lines[index + 1:]
    if ITEM.match(label.lstrip()):  # a label that is a list item itself holds only the lines indented deeper
        depth = len(label) - len(label.lstrip())
    else:  # an indented list below a plain label ends with its own indent
        first = next((line for line in below if line.strip()), '')
        depth = len(first) - len(first.lstrip()) - 1
    if depth >= 0:
        below = list(takewhile(lambda line: not line.strip() or len(line) - len(line.lstrip()) > depth, below))
        below = dedent('\n'.join(below)).split('\n')
    items = _following_open_list(below, 0, range(len(below)))
    if items:
        return [re.sub(r'^\[ \][ \t]+', '', item) for item in items if not re.match(r'\[[xX]\](?:[ \t]|$)', item)]
    text = below[0].strip() if below else ''
    return [] if any(other.match(text) for other in (ITEM, CARD_FIELD, RULE, _NOT_A_STEP)) else [text]


def _collect_thread_nexts(vault: Path, state: Path | None) -> tuple[list[dict], bool]:
    """Read active Threads.md Next lines fail-open, obeying privacy, symlink, and fence guards.

    A topic without a Next line gives its first open-work line (`Açık: …`), and the section
    companion-compact fills gives every item it carried there. A label alone on its line stands
    for the steps written below it.
    """
    try:
        from beyin_v3_triage import _scan_allowed, _scan_exclusion_keys, _thread_topics, _threads_source
        from beyin_v3_compact import OPEN_HEADING, OPEN_WORDS, _placeholder
        from beyin_v3_sync import parse
    except Exception:
        return [], True

    try:
        source, reason = _threads_source(vault, state)
        if reason or source is None:
            return [], reason != 'off'
        try:
            source.stat()
        except FileNotFoundError:
            return [], False
        if not _safe_regular_file(source, vault, max_bytes=MAX_THREADS_BYTES):
            return [], True
        read_errors = []
        excluded, root_excluded = _scan_exclusion_keys(vault, state)
        if not _scan_allowed(source, vault, excluded, onerror=read_errors.append, root_excluded=root_excluded):
            return [], bool(read_errors)
        text = unicodedata.normalize('NFC', source.read_text(encoding='utf-8').lstrip('\ufeff'))
        # Re-check full frontmatter so private/untrusted Threads.md never leaks.
        try:
            meta, _ = parse(text)
        except Exception:
            return [], True
        if isinstance(meta, dict):
            from beyin_v3 import _untrusted, effective_visibility
            if effective_visibility(meta) not in ('public', 'internal') or _untrusted(meta):
                return [], False
    except (OSError, ValueError, UnicodeError):
        return [], True

    open_line = re.compile(
        r'[ \t]*(?:[-*+][ \t]+)?(?:\*\*)?(?:A[çÇc][ıiI]k|Open)(?:[ \t]+(?:' + OPEN_WORDS + r')){0,2}'
        r'[ \t]*(?::(?:\*\*)?|\*\*[ \t]*:)[ \t]*(.*?)[ \t]*$', re.I)
    carried_title = OPEN_HEADING.lstrip('# ')

    def steps(pattern, body):
        lines = body.splitlines()
        for index, line in enumerate(lines):
            match = pattern.match(line)
            if not match:
                continue
            step = match.group(1).strip()
            for step in [step] if step.strip('*') else _below_label(lines, index):
                step = plain_text(re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', r'\1', step).strip())
                if step.casefold() not in _PLACEHOLDER_NEXT and not _placeholder(step):
                    yield step

    found = []
    seen = set()

    def add(topic, step, **kind):
        key = (_turkish_key(topic), _turkish_key(step))
        if key not in seen:
            seen.add(key)
            found.append({'topic': topic, 'next': step, **kind})

    try:
        for raw_title, body in _thread_topics(text):
            topic = re.sub(r'(?i)^(?:thread|konu):\s*', '', str(raw_title or '')).strip() or str(raw_title or '').strip()
            topic = plain_text(topic)
            if topic == carried_title:
                for step in steps(open_line, body):
                    add(topic, _CARRIED_FROM.sub('', step) or step, carried=True)
                continue
            step = next(steps(_NEXT_LINE, body), None)
            if step is not None:
                add(topic, step)
                continue
            step = next(steps(open_line, body), None)
            if step is not None:
                add(topic, step, open=True)
    except Exception:
        return found, True
    return found, False


def _parse_iso_day(raw) -> date | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if len(val) < 10 or not _DAY_RE.match(val[:10]):
        return None
    try:
        return date.fromisoformat(val[:10])
    except ValueError:
        return None


def _unreadable_day(raw) -> str | None:
    """A due date the user wrote that is no date here (24.12.2026). Words without a digit ("yakında"),
    an empty property and a template placeholder name no day to get wrong."""
    value = '' if raw is None else ' '.join(str(raw).split())
    if not re.search(r'\d', value) or value.startswith(('{{', '<%')) or _parse_iso_day(value) is not None:
        return None
    return plain_text(value[:40])


def _collect_tasks(store, db, local_today: date, allowed) -> tuple[list[dict], list[dict], bool]:
    """Collect visible, trusted, open tasks split into non-overdue and overdue lists."""
    try:
        from beyin_v3 import (CLOSED_TASK_STATUSES, RETIRED_STATUSES, _status_word, _trusted_record,
                              effective_visibility, iso_date_text)
        from beyin_v3_hygiene import fold
        from beyin_v3_index import turkish_order
        from beyin_v3_lint import is_moc
        from beyin_v3_triage import _heading_title, _unfenced_thread_lines
    except Exception:
        return [], [], True

    try:
        superseded = store._superseded_ids()
    except Exception:
        return [], [], True

    closed_statuses = CLOSED_TASK_STATUSES | RETIRED_STATUSES
    open_tasks = []
    overdue_tasks = []
    seen_sources = set()

    try:
        rows = db.execute('SELECT payload FROM records ORDER BY id').fetchall()
    except Exception:
        return [], [], True

    incomplete = False
    for (payload,) in rows:
        try:
            record = json.loads(payload)
        except (TypeError, ValueError):
            incomplete = True
            continue
        if not isinstance(record, dict):
            incomplete = True
            continue
        if record.get('id') in superseded:
            continue
        if not _trusted_record(record):
            continue
        if effective_visibility(record) not in ('public', 'internal'):
            continue

        source = str(record.get('source') or '')
        if not source or source in seen_sources:
            continue
        parts = Path(source).parts[:-1]

        is_task = record.get('kind') == 'task'
        if not is_task and parts:
            top_folded = fold(parts[0])
            is_task = 'task' in top_folded or 'gorev' in top_folded
        if not is_task or not allowed(source):
            continue

        status = _status_word(record) or 'active'
        body_text = str(record.get('text') or '')
        if record.get('kind') != 'task' and is_moc(source, body_text):
            continue
        if status not in closed_statuses and body_text:
            for line in _unfenced_thread_lines(body_text.splitlines()):
                if re.match(r'^(?: {4}| {0,3}\t)', line):
                    continue  # an indented code example is not task metadata; triage reads it the same way
                match = re.match(r'(?i)^status:\s*(\S.*)', line.strip())
                if match:
                    body_status = _status_word({'status': match.group(1)})
                    if body_status in closed_statuses:
                        status = body_status
                        break
        if status in closed_statuses:
            continue

        seen_sources.add(source)
        title = str(record.get('title') or '').strip()
        if not title and body_text:
            title = _heading_title(body_text.splitlines())
        if not title:
            title = Path(source).stem
        title = plain_text(title)

        # The index holds `due_at` as ISO text; a day-first `due: 24.12.2026` is read here.
        due_date = _parse_iso_day(record.get('due_at')) or _parse_iso_day(iso_date_text(record.get('due')))
        if due_date is not None and due_date < local_today:
            overdue_tasks.append({
                'title': title,
                'source': plain_text(source),
                'due_date': due_date.isoformat(),
                'days_overdue': (local_today - due_date).days,
                'status': status,
            })
        else:
            open_tasks.append({
                'title': title,
                'source': plain_text(source),
                'due_date': due_date.isoformat() if due_date is not None else None,
                'due_today': due_date == local_today,
                'status': status,
                'due_unreadable': None if due_date is not None else
                                  _unreadable_day(record.get('due_at')) or _unreadable_day(record.get('due')),
            })

    overdue_tasks.sort(key=lambda item: (item['due_date'], turkish_order(item['title'])))
    open_tasks.sort(key=lambda item: (item['due_date'] is None, item['due_date'] or '', turkish_order(item['title'])))
    return open_tasks, overdue_tasks, incomplete


def _waiting_cards(vault: Path, state: Path | None) -> set[Path]:
    """Captured Yakala cards that nobody has processed yet. Yakala marks its cards private, so the
    summary gives their number only, as SessionStart and triage do."""
    try:
        from beyin_v3_yakala_notice import _card_head, _card_head_status, find_inbox
        waiting = set()
        for path in (vault / find_inbox(vault, state)).glob('*.md'):
            try:
                if _safe_regular_file(path, vault) and _card_head_status(_card_head(path)) == 'bekliyor':
                    waiting.add(path)
            except OSError:
                continue
        return waiting
    except Exception:
        return set()


def _collect_inbox(vault: Path, state: Path | None, now_ts: float, allowed) -> dict:
    """Collect unprocessed inbox note counts fail-open."""
    cards = _waiting_cards(vault, state)
    waiting = {'waiting_cards': len(cards)} if cards else {}
    try:
        from beyin_v3_triage import scan_inbox
        report = scan_inbox(vault, now_ts, state=state, include_note=lambda path: path not in cards
                            and allowed(path.relative_to(vault).as_posix()))
    except Exception:
        return {'count': 0, 'folders': [], 'scan_error': True, **waiting}

    folders = []
    scan_error = report.get('status') in ('unavailable', 'partial')
    for row in report.get('folders') or []:
        if row.get('error'):
            scan_error = True
        notes = int(row.get('notes') or 0)
        if notes > 0:
            folders.append({
                'folder': plain_text(row.get('folder', '')),
                'notes': notes,
                'oldest_days': row.get('oldest_days'),
            })
    total = sum(f['notes'] for f in folders)
    return {'count': total, 'folders': folders, 'scan_error': scan_error, **waiting}


def _classify_warning_kind(warning: dict) -> str | None:
    from beyin_v3_projections import is_informational_sync_warning
    if is_informational_sync_warning(warning):
        return None
    kind = warning.get('kind')
    if kind in ('receipt_view', 'duplicate_id'):
        return kind
    reason = str(warning.get('reason') or '').lower()
    if 'conflict markers' in reason:
        return 'conflict_markers'
    if 'file sync' in reason:
        return 'sync_copy'
    if any(tok in reason for tok in ('utf-8', 'utf8', 'decode', 'surrogate', 'cesu-8')):
        return 'encoding'
    if any(tok in reason for tok in ('frontmatter', 'yaml', 'json', 'revision', 'metadata', 'mapping')):
        return 'frontmatter'
    return 'unreadable'


def _collect_unreadable_notes(sync_result: dict | None, allowed) -> list[dict]:
    """Turn sync warnings into deduplicated, privacy-safe unreadable note entries."""
    if not isinstance(sync_result, dict):
        return []
    from beyin_v3 import agent_sync_warnings
    visible, _held = agent_sync_warnings(sync_result.get('warnings'))
    items = []
    seen = set()
    for warning in visible:
        if not isinstance(warning, dict):
            continue
        source = warning.get('source')
        if not isinstance(source, str) or not source.strip():
            continue
        if not allowed(source):
            continue
        kind = _classify_warning_kind(warning)
        if kind is None:
            continue
        cleaned = plain_text(source)
        if cleaned in seen:
            continue
        seen.add(cleaned)
        items.append({'source': cleaned, 'kind': kind})
    return items


def _collect_over_limit_files(vault: Path, state: Path | None, store, allowed,
                             *, max_projects: int = 50) -> tuple[list[dict], bool]:
    """Collect over-limit companion files and clipped Kurallar.md files fail-open."""
    items = []
    seen = set()
    incomplete = False
    directory = None
    try:
        import beyin_v3_companion as companion
        report = companion.hygiene(vault, state, include_projects=True)
        incomplete = report.get('status') == 'ambiguous_directory'
        directory = report.get('directory')
        for name, entry in (report.get('files') or {}).items():
            if (isinstance(entry, dict) and entry.get('over_limit')
                    and directory and allowed((Path(directory) / name).as_posix())):
                label = plain_text(name)
                if label not in seen:
                    seen.add(label)
                    items.append({
                        'path': label,
                        'chars': int(entry.get('chars') or 0),
                        'limit': int(entry.get('limit') or 0),
                        'kind': 'companion',
                    })
        for proj in report.get('projects') or []:
            proj_dir = proj.get('directory') or ''
            for name, entry in (proj.get('files') or {}).items():
                if (isinstance(entry, dict) and entry.get('over_limit')
                        and allowed((Path(proj_dir) / name).as_posix())):
                    label = plain_text((Path(proj_dir) / name).as_posix())
                    if label not in seen:
                        seen.add(label)
                        items.append({
                            'path': label,
                            'chars': int(entry.get('chars') or 0),
                            'limit': int(entry.get('limit') or 0),
                            'kind': 'companion',
                        })
    except Exception:
        incomplete = True

    # Check clipped Kurallar.md / project Kurallar.md (same measurement as doctor).
    try:
        if state is not None and store is not None:
            import beyin_v3_companion as companion
            import beyin_v3_preferences as preferences
            prefs = preferences.read(vault)
            if prefs.get('context_mode') != 'off':
                budget = companion.client_budget(
                    'claude', companion.opening_budget(state, prefs.get('context_chars', 8000), vault, 'claude')
                )
                rules = companion.rules_opening(store, budget)
                if rules and rules.get('clipped') and not rules.get('stale') and directory and allowed((Path(directory) / 'Kurallar.md').as_posix()):
                    label = plain_text(rules.get('source') or 'Kurallar.md')
                    if label not in seen:
                        seen.add(label)
                        items.append({
                            'path': label,
                            'chars': int(rules.get('chars') or 0),
                            'limit': int(rules.get('share') or budget),
                            'kind': 'rules',
                        })
                opening_report = {}
                for proj in companion.project_rules_opening(store, budget, max_projects=max_projects,
                                                            report=opening_report) or []:
                    if proj.get('clipped') and not proj.get('stale') and allowed(proj.get('source') or ''):
                        label = plain_text(proj.get('source') or proj.get('project') or 'Kurallar.md')
                        if label not in seen:
                            seen.add(label)
                            items.append({
                                'path': label,
                                'chars': int(proj.get('chars') or 0),
                                'limit': int(proj.get('share') or budget),
                                'kind': 'rules',
                            })
                if opening_report.get('checked', 0) < opening_report.get('total', 0):
                    # The scan cut project rule files (checked < total): keep the
                    # "lengths not fully checked" warning instead of a false clean result.
                    incomplete = True
    except Exception:
        incomplete = True

    return items, incomplete


def collect_daily_summary(
    vault: Path,
    state: Path | None,
    store,
    db,
    receipt_result: dict,
    sync_result: dict | None,
    allowed,
    *,
    days: int = 1,
    today: date | None = None,
    now: float | None = None,
) -> dict:
    """Gather all data for the plain-language daily summary without model calls."""
    vault = Path(vault).resolve()
    local_today = today or datetime.now(timezone.utc).astimezone().date()
    now_ts = time.time() if now is None else now

    sessions = _group_receipt_sessions(receipt_result)
    thread_nexts, threads_unavailable = _collect_thread_nexts(vault, state)
    open_tasks, overdue_tasks, tasks_unavailable = _collect_tasks(store, db, local_today, allowed)
    inbox = _collect_inbox(vault, state, now_ts, allowed)
    unreadable_notes = _collect_unreadable_notes(sync_result, allowed)
    over_limit_files, limits_unavailable = _collect_over_limit_files(vault, state, store, allowed)

    return {
        'days': int(days),
        'date': local_today.isoformat(),
        'sessions': sessions,
        'write_evidence': evidence_counts(receipt_result),
        'total_receipts': int(receipt_result.get('total', len(receipt_result.get('items') or []))),
        'shown_receipts': int(receipt_result.get('shown', len(receipt_result.get('items') or []))),
        'truncated_receipts': bool(receipt_result.get('truncated', False)),
        'undated_omitted': int(receipt_result.get('undated_omitted', 0)),
        'missing_source_omitted': int(receipt_result.get('missing_source_omitted', 0)),
        'threads_unavailable': threads_unavailable,
        'tasks_unavailable': tasks_unavailable,
        'limits_unavailable': limits_unavailable,
        'thread_nexts': thread_nexts,
        'open_tasks': open_tasks,
        'overdue_tasks': overdue_tasks,
        'inbox': inbox,
        'partial': (sync_result or {}).get('status') == 'degraded',
        'unreadable_notes': unreadable_notes,
        'over_limit_files': over_limit_files,
    }


def _format_session_line(session: dict, *, multi_day: bool) -> str:
    if session.get('all_withheld'):
        summary_text = 'Kaynakları doğrulanamayan oturum özeti gizlendi'
    else:
        summary_text = '; '.join(session.get('summaries') or [])
        if session.get('withheld_count'):
            summary_text = f'{summary_text}; ayrıca bir kayıt gizlendi' if summary_text else 'Bir kayıt gizlendi'

    evidence_parts = []
    refs = session.get('refs') or []
    if refs:
        shown = ', '.join(refs[:3])
        if len(refs) > 3:
            shown += f' ve {len(refs) - 3} kaynak daha'
        evidence_parts.append(f'dayanak: {shown}')
    missing = int(session.get('missing_refs') or 0)
    if missing > 0:
        evidence_parts.append(f'{missing} kaynak dosyası bulunamıyor')
    private = int(session.get('private_refs') or 0)
    if private > 0:
        evidence_parts.append(f'{private} özel kaynak gizlendi')
    links_count = int(session.get('links_count') or 0)
    if links_count > 0:
        evidence_parts.append(f'{links_count} dış bağlantı')
    if not evidence_parts:
        evidence_parts.append('ek kaynak bağlantısı belirtilmedi')

    evidence_text = '; '.join(evidence_parts)
    prefix = f"{session['day']} tarihinde: " if multi_day and session.get('day') else ''
    body = f'{prefix}{summary_text}'
    if body and body[-1] in '.!?':
        return f'- {body} ({evidence_text[0].upper()}{evidence_text[1:]}.)'
    return f'- {body} ({evidence_text}).'


def _format_unreadable_line(item: dict) -> str:
    source = plain_text(item.get('source', ''))
    kind = item.get('kind', 'unreadable')
    if kind == 'conflict_markers':
        return f'- "{source}" dosyasında çözülmemiş birleştirme çakışması var; dosyayı açıp çakışma işaretlerini temizleyin.'
    if kind == 'encoding':
        return f'- "{source}" dosyası bozuk metin kodlaması nedeniyle okunamadı; dosyayı UTF-8 olarak yeniden kaydedin.'
    if kind == 'frontmatter':
        return f'- "{source}" notunun üst bilgi bölümü okunamadı; dosyayı açıp başındaki "---" alanını düzeltin.'
    if kind == 'sync_copy':
        return f'- "{source}" dosyası eşitleme kopyası gibi görünüyor; asıl notla karşılaştırıp fazlalık olanı silin.'
    if kind == 'duplicate_id':
        return (f'- "{source}" notunun kimliği (id) başka bir notta da var; ikisi de aramaya girmiyor. '
                'Fazla kopyayı silin ya da kopyanın kimliğini değiştirin.')
    if kind == 'receipt_view':
        return f'- "{source}" özet görünümünde elle yapılmış değişiklikler korundu; dosyayı kontrol edip gerekirse yenileyin.'
    return f'- "{source}" notu okunamadı; dosyayı açıp biçimini ve içeriğini kontrol edin.'


def _format_over_limit_line(item: dict) -> str:
    path = plain_text(item.get('path', ''))
    chars = int(item.get('chars') or 0)
    limit = int(item.get('limit') or 0)
    if item.get('kind') == 'rules':
        return (
            f'- "{path}" kural dosyası açılış sınırını aşıyor ({chars} karakter, sınır {limit} karakter); '
            'uzun açıklamaları ayrı bir nota taşıyıp kuralları kısaltın.'
        )
    return (
        f'- "{path}" dosyası önerilen uzunluğu aşıyor ({chars} karakter, sınır {limit} karakter); '
        'eski kayıtları silmeden arşive taşımak için ajanınızdan dosyayı sıkıştırmasını isteyin.'
    )


def format_human(result: dict) -> str:
    """Render the plain-language Turkish daily summary with three clear headings."""
    summary = result.get('daily_summary') if isinstance(result.get('daily_summary'), dict) else result
    days = int(summary.get('days') or 1)

    # 1. Bugün yapılanlar / Son N günde yapılanlar
    done_heading = '## Bugün yapılanlar' if days == 1 else f'## Son {days} günde yapılanlar'
    done_lines = [done_heading]
    if summary.get('write_evidence'):
        done_lines.append(evidence_sentence(summary['write_evidence']))
    sessions = summary.get('sessions') or []
    if sessions:
        done_lines.append('Oturum özetleri ajanların kayıtlarına dayanır. Bağımsız olarak doğrulanmamıştır.')
        for session in sessions:
            done_lines.append(_format_session_line(session, multi_day=days > 1))
    elif summary.get('partial'):
        done_lines.append('Kaynaklar eksik olduğu için oturum kayıtlarının tamamı kontrol edilemedi.')
    else:
        if days == 1:
            done_lines.append('Bugün kaydedilmiş bir oturum özeti bulunmuyor.')
        else:
            done_lines.append(f'Son {days} günde kaydedilmiş bir oturum özeti bulunmuyor.')

    if summary.get('truncated_receipts'):
        shown = int(summary.get('shown_receipts') or len(sessions))
        total = int(summary.get('total_receipts') or shown)
        remaining = max(0, total - shown)
        if remaining > 0:
            done_lines.append(f'En güncel {shown} kayıt gösterildi; toplam {total} kayıttan {remaining} kayıt daha bulunuyor.')
    undated = int(summary.get('undated_omitted') or 0)
    if undated > 0:
        done_lines.append(f'Tarihi okunamayan {undated} eski kayıt bu özete dahil edilmedi.')
    missing_sources = int(summary.get('missing_source_omitted') or 0)
    if missing_sources > 0:
        done_lines.append(f'Dosyası artık bulunmayan {missing_sources} eski kayıt bu listede yer almadı.')

    # 2. Bekleyenler
    pending_lines = ['## Bekleyenler']

    carried = 0
    for item in summary.get('thread_nexts') or []:
        topic = plain_text(item.get('topic', ''))
        step = plain_text(item.get('next', ''))
        if not topic or not step:
            continue
        if item.get('carried'):
            carried += 1
            if carried <= MAX_CARRIED_SHOWN:
                pending_lines.append(_ensure_period(f'- Önceki oturumdan açık kalan iş: {step}'))
            continue
        label = 'açık kalan iş' if item.get('open') else 'sıradaki adım'
        pending_lines.append(_ensure_period(f'- Açık konu "{topic}" için {label}: {step}'))
    if carried > MAX_CARRIED_SHOWN:
        pending_lines.append(f'- Önceki oturumlardan {carried - MAX_CARRIED_SHOWN} açık iş daha bulunuyor.')

    open_tasks = summary.get('open_tasks') or []
    for task in open_tasks[:MAX_OPEN_TASKS_SHOWN]:
        title = plain_text(task.get('title', ''))
        st_label = _STATUS_TR.get(task.get('status', ''), '')
        st_part = f' ({st_label})' if st_label else ''
        if task.get('due_today'):
            due_part = ' (son tarih: bugün)'
        elif task.get('due_date'):
            due_part = f" (son tarih: {plain_text(task['due_date'])})"
        else:
            due_part = ''
        pending_lines.append(f'- Açık görev: "{title}"{st_part}{due_part}.')
    if len(open_tasks) > MAX_OPEN_TASKS_SHOWN:
        extra = len(open_tasks) - MAX_OPEN_TASKS_SHOWN
        pending_lines.append(f'- Ayrıca {extra} açık görev daha bulunuyor.')

    inbox = summary.get('inbox') or {}
    inbox_count = int(inbox.get('count') or 0)
    inbox_folders = inbox.get('folders') or []
    if inbox_count > 0:
        if len(inbox_folders) == 1:
            row = inbox_folders[0]
            folder_name = plain_text(row.get('folder', 'gelen kutusu'))
            oldest = row.get('oldest_days')
            age_part = f' (en eskisi {int(oldest)} gün önce eklendi)' if isinstance(oldest, int) and oldest > 0 else ''
            pending_lines.append(f'- Gelen kutusunda ({folder_name}) işlenmeyi bekleyen {inbox_count} not var{age_part}.')
        elif len(inbox_folders) > 1:
            parts = ', '.join(f"{plain_text(r.get('folder', ''))}: {int(r.get('notes', 0))} not" for r in inbox_folders[:5])
            pending_lines.append(f'- Gelen kutusunda toplam {inbox_count} işlenmemiş not bekliyor ({parts}).')
        else:
            pending_lines.append(f'- Gelen kutusunda işlenmeyi bekleyen {inbox_count} not var.')
    if inbox.get('waiting_cards'):
        pending_lines.append(f"- Yakaladığınız {int(inbox['waiting_cards'])} kaynak işlenmeyi bekliyor; "
                             'ajanınıza "yakalananları işle" deyin.')

    overdue_tasks = summary.get('overdue_tasks') or []
    if summary.get('threads_unavailable'):
        pending_lines.append('Açık konular kontrol edilemedi.')
    if summary.get('tasks_unavailable'):
        pending_lines.append('Görevlerin tamamı kontrol edilemedi.')
    if inbox.get('scan_error'):
        pending_lines.append('Gelen kutusunun tamamı kontrol edilemedi.')
    if summary.get('partial'):
        pending_lines.append('Bazı kaynaklar okunamadığı için bekleyen işler eksik olabilir.')
    if len(pending_lines) == 1:
        if overdue_tasks:
            pending_lines.append('Bekleyen başka bir konu, görev ya da gelen kutusu notu görünmüyor; geciken görevler aşağıda listelendi.')
        else:
            pending_lines.append('Şu an bekleyen bir açık konu, görev ya da gelen kutusu notu görünmüyor.')

    # 3. Sizden beklenen
    attention_lines = ['## Sizden beklenen']
    attention_count = 0

    unreadable = summary.get('unreadable_notes') or []
    for item in unreadable[:MAX_UNREADABLE_SHOWN]:
        attention_lines.append(_format_unreadable_line(item))
        attention_count += 1
    if len(unreadable) > MAX_UNREADABLE_SHOWN:
        extra = len(unreadable) - MAX_UNREADABLE_SHOWN
        attention_lines.append(f'- Okunamayan {extra} not daha var; dosyaların biçimini kontrol edin.')

    for item in summary.get('over_limit_files') or []:
        attention_lines.append(_format_over_limit_line(item))
        attention_count += 1

    for task in overdue_tasks[:MAX_OVERDUE_TASKS_SHOWN]:
        title = plain_text(task.get('title', ''))
        due_date = plain_text(task.get('due_date', ''))
        days_overdue = int(task.get('days_overdue') or 0)
        attention_lines.append(
            f'- "{title}" görevinin son tarihi {due_date} idi ({days_overdue} gün geçti); '
            'görevi tamamlayın ya da yeni bir son tarih belirleyin.'
        )
        attention_count += 1
    if len(overdue_tasks) > MAX_OVERDUE_TASKS_SHOWN:
        extra = len(overdue_tasks) - MAX_OVERDUE_TASKS_SHOWN
        attention_lines.append(f'- Son tarihi geçmiş {extra} görev daha var; tarihlerini gözden geçirin.')

    unreadable_due = [task for task in summary.get('open_tasks') or [] if task.get('due_unreadable')]
    for task in unreadable_due[:MAX_OVERDUE_TASKS_SHOWN]:
        attention_lines.append(
            f'- "{plain_text(task.get("title", ""))}" görevinin son tarihi okunamıyor ({plain_text(task["due_unreadable"])}); '
            'yıl-ay-gün biçiminde yazın, örneğin 2026-12-31.'
        )
        attention_count += 1
    if len(unreadable_due) > MAX_OVERDUE_TASKS_SHOWN:
        extra = len(unreadable_due) - MAX_OVERDUE_TASKS_SHOWN
        attention_lines.append(f'- Son tarihi okunamayan {extra} görev daha var.')

    if inbox.get('scan_error'):
        attention_lines.append('- Gelen kutusu klasörlerinden biri okunamadı; klasör izinlerini kontrol edip özeti yeniden çalıştırın.')
        attention_count += 1

    if summary.get('partial') and not unreadable:
        attention_lines.append('Bazı kaynaklar okunamadı. Özet eksik olabilir.')
        attention_count += 1

    if summary.get('limits_unavailable'):
        attention_lines.append('Dosya uzunluklarının tamamı kontrol edilemedi.')
        attention_count += 1
    if summary.get('tasks_unavailable'):
        attention_lines.append('Geciken görevlerin tamamı kontrol edilemedi.')
        attention_count += 1

    if attention_count == 0:
        attention_lines.append('Şu an müdahale etmeniz gereken bir sorun görünmüyor.')

    sections = ['\n'.join(done_lines), '\n'.join(pending_lines), '\n'.join(attention_lines)]
    return '\n\n'.join(sections)


# A decision note with one of these statuses is not decided (yet), or no longer holds.
_NOT_DECIDED = frozenset(('rejected', 'reddedildi', 'cancelled', 'canceled', 'iptal', 'draft', 'taslak', 'proposed', 'oneri'))


def collect_week(vault: Path, state: Path, store, db, allowed, today: date) -> dict:
    """The last seven local days for `beyin.py hafta`.

    Shown and cited are two separate counts: neither says that a note helped, and a note that was
    shown first and cited later need not have been the reason."""
    from collections import Counter
    from datetime import timedelta
    from beyin_v3 import RETIRED_STATUSES, _list_title, _status_word
    from beyin_v3_journey import _companion_dirs, _is_companion_structural, _verifiable_date
    from beyin_v3_learning import receipt_learning
    from beyin_v3_projections import recent_receipts
    from beyin_v3_usage import shown_between

    start = today - timedelta(days=6)
    found = recent_receipts(db, limit=None, vault=vault, since=start, until=today, source_allowed=allowed)
    receipts = [item for item in found['items'] if not item.get('summary_withheld')]
    refs = {ref for item in receipts for ref in item['refs']}

    def decided(record):
        """The day of a decision note of this week; a decision without a date of its own is left out."""
        if record.get('kind') != 'decision' or _status_word(record) in RETIRED_STATUSES | _NOT_DECIDED:
            return None
        days = (_verifiable_date(record.get(key)) for key in ('date', 'tarih', 'created', 'created_at'))
        day = next(filter(None, days), None)
        return day if day and start <= day <= today else None

    records, retired, companions = store._records(), store._superseded_ids(), _companion_dirs(vault, state, None)
    records = [record for record in records if record['id'] not in retired and (record['source'] in refs or decided(record))
               and not record.get('generated') and not _is_companion_structural(record['source'], companions)]
    notes = {record['source']: record for record in store._eligible(records=records)[0] if allowed(record['source'], reference=True)}
    cited = Counter(ref for item in receipts for ref in set(item['refs']) if ref in notes)
    try:
        shown = len(shown_between(state, start, today))
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError):
        shown = None  # locked or damaged: doctor names it, the week does not guess
    open_tasks, overdue, incomplete = _collect_tasks(store, db, today, allowed)

    def title(record):
        return plain_text(_list_title(record))

    return {
        'status': 'ok', 'from': start.isoformat(), 'through': today.isoformat(),
        'receipts': len(receipts), 'receipts_withheld': len(found['items']) - len(receipts),
        'receipts_citing_a_note': sum(bool(item['refs']) for item in receipts),
        'most_cited': [{'title': title(notes[ref]), 'source': ref, 'receipts': count}
                       for ref, count in sorted(cited.items(), key=lambda item: (-item[1], item[0]))[:3] if count > 1],
        'notes_shown': shown,
        'learned': list(dict.fromkeys(plain_text(lesson) for item in receipts for lesson in receipt_learning(item['summary'])[1])),
        'decisions': [title(record) for record in sorted(filter(decided, notes.values()), key=decided, reverse=True)],
        'open_tasks': len(open_tasks) + len(overdue), 'overdue_tasks': len(overdue),
        'next_task': next(iter(overdue + open_tasks), None), 'tasks_incomplete': incomplete,
        'meaning': 'Agent-authored outcomes. A shown or cited note is not evidence that it helped.',
    }


def format_week(week: dict) -> str:
    def day(iso):
        return '.'.join(reversed(iso.split('-')))

    def short(text):
        return text if len(text) <= 120 else text[:119].rstrip() + '…'

    def block(heading, rows):
        more = [f'- ve {len(rows) - 3} tane daha'] if len(rows) > 3 else []
        return '\n'.join([heading, *('- ' + short(row) for row in rows[:3]), *more]) if rows else None

    count, citing = week['receipts'], week['receipts_citing_a_note']
    work = [f"Son 7 gün ({day(week['from'])} ile {day(week['through'])} arası)"]
    if count:
        work.append(f'Ajanlar {count} iş kaydı bıraktı. ' + (
            f"Bu kayıtta notların kaynak {'gösterildi' if citing else 'gösterilmedi'}." if count == 1 else
            'Hiçbirinde notların kaynak gösterilmedi.' if not citing else
            f"{'Hepsinde' if citing == count else f'{citing} tanesinde'} notların kaynak gösterildi."))
    else:
        work.append('Bu hafta görünür iş kaydı yok. Ajanın bitirdiği işi kaydettiğinde burada görürsün.')
    if week['receipts_withheld']:
        work.append(f"Gizli ya da artık bulunmayan bir kaynağa dayanan {week['receipts_withheld']} kayıt sayılmadı.")
    if week['notes_shown']:
        work.append(f"Beyin bu cihazda ajanlara kendiliğinden {week['notes_shown']} farklı not gösterdi.")
    cited = block('En çok kaynak gösterilen notlar:',
                  [f"{short(note['title'])} ({note['receipts']} iş kaydı)" for note in week['most_cited']])
    tasks = None
    if week['open_tasks']:
        task = week['next_task']
        due = f" (son tarih: {day(task['due_date'])})" if task.get('due_date') else ''
        late = f", {week['overdue_tasks']} tanesi gecikti" if week['overdue_tasks'] else ''
        tasks = f"Şu an {week['open_tasks']} açık görev var{late}. Sıradaki: \"{short(task['title'])}\"{due}."
    partial = 'Bazı notlar okunamadı, sayılar eksik olabilir.' if week.get('partial') or week['tasks_incomplete'] else None
    return '\n\n'.join(filter(None, ('\n'.join(work), cited, block('Öğrenilenler:', week['learned']),
                                     block('Bu haftanın kararları:', week['decisions']), tasks, partial)))
