"""Read-only monthly counts of records with verifiable dates and sources (#971).

Counts only records whose explicit date and source file can both be verified
without model calls, filesystem mtime guessing, rule-history inference, or
creating permanent vault pages.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata

from beyin_v3 import (
    CLOSED_TASK_STATUSES,
    _status_word,
    _trusted_record,
    effective_visibility,
)
from beyin_v3_compact import DATE as _WRITTEN_DATE_RE, MONTHS as _MONTH_NAMES, _frontmatter_end, archive_directory
from beyin_v3_hygiene import companion_names, fold
from beyin_v3_projections import (
    _hidden_ref_sources,
    _local_zone,
    _receipt_instant,
    _withheld_view_receipts,
    external_work_reason,
    is_distilled_note,
    is_receipt_view_source,
)
from beyin_v3_recap import plain_text, source_filter, write_human_output
from beyin_v3_triage import _threads_source, _unfenced_thread_lines

# The core closed words less the cancellations: a cancelled task is closed, not completed.
COMPLETED_TASK_STATUSES = CLOSED_TASK_STATUSES - {'cancelled', 'canceled', 'iptal'}
_THREAD_CLOSED_STATUSES = COMPLETED_TASK_STATUSES | frozenset({'kapatildi'})
_THREAD_STATUS_KEYS = frozenset({'status', 'durum'})
_THREAD_CLOSING_KEYS = frozenset({
    'closed', 'closed_at', 'closed at', 'closed on', 'closed date', 'closed_date',
    'completed', 'completed_at', 'completed at', 'completed on', 'completed date', 'completed_date',
    'done', 'done_at', 'done at', 'done on',
    'resolved', 'resolved_at', 'resolved at', 'resolved on',
    'tamamlandi', 'tamamlanma', 'tamamlanma tarihi',
    'kapandi', 'kapanis', 'kapanis tarihi', 'kapatildi', 'kapatilma tarihi',
    'bitti', 'cozuldu',
})

_COMPANION_STRUCTURAL_FILES = frozenset({
    'Core.md', 'Soul.md', 'Kurallar.md', 'Kurallar-Detay.md', 'Last-Session.md', 'Threads.md', 'Journal.md', 'Kararlar.md',
})
_NON_CONTENT_NOTES = frozenset({'knowledge/index.md', 'knowledge/log.md'})
_CLOSED_THREADS_HEADING = re.compile(r'(?im)^##[ \t]+(?:Closed|Kapan(?!ma\w|aca)|Kapal[ıi])')
_PLACEHOLDER_ENTRIES = frozenset({'', '-', '—', '(none)', 'none', '(yok)', 'yok'})
# A Markdown divider or a whole-line HTML comment is layout or an example, never a thread.
_THEMATIC_BREAK = re.compile(r'[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*')
_COMMENT_BLOCK = re.compile(r'(?ms)^[ \t]*<!--(?:(?!-->).)*-->[ \t]*(?:\n|\Z)')
_POINTER_LINE = re.compile(r'^(?:Ar[şs]iv(?:lenen metin)?|Archive(?:d text)?):', re.IGNORECASE)
_ISO_DAY_RE = re.compile(r'\d{4}-\d{2}-\d{2}')
# The offset may be basic (+0300), as `date +%FT%T%z` and Templater's ZZ write it.
_ISO_STAMP_RE = re.compile(
    r'\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?'
    r'(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)?'
)
_SLASH_YMD_RE = re.compile(r'(\d{4})/(\d{2})/(\d{2})')
_DAY_FIRST_RE = re.compile(r'(\d{2})([-/.])(\d{2})\2(\d{4})')
_DOT_DMY_INLINE_RE = re.compile(r'(?<!\d)(\d{2})\.(\d{2})\.(\d{4})(?!\d)')
_INLINE_ISO_DAY_RE = re.compile(r'(?<!\d)([0-9]{4})-([0-9]{2})-([0-9]{2})(?!\d)')

_NOTE_DATE_KEYS = (
    'created', 'created_at', 'date', 'tarih',
    'updated_at', 'updated', 'modified', 'last_modified', 'date_modified', 'modified_at',
)
_TASK_DATE_KEYS = (
    'completed_at', 'done_at', 'closed_at', 'resolved_at',
    'completed', 'done', 'closed',
    'completed_date', 'done_date', 'closed_date',
    'tamamlandi_at', 'tamamlanma_tarihi', 'kapanis_tarihi',
)

_COUNT_KEYS = ('notes', 'knowledge_notes', 'completed_tasks', 'closed_threads', 'journal_entries', 'receipts')


def _total(counts):
    return sum(counts[key] for key in _COUNT_KEYS if key != 'knowledge_notes')  # those are among the notes


def _verifiable_date(raw) -> date | None:
    """Parse an explicit metadata date/timestamp into a calendar date without guessing."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    try:
        if _ISO_DAY_RE.fullmatch(text):
            return date.fromisoformat(text)
        if _ISO_STAMP_RE.fullmatch(text):
            stamp = datetime.fromisoformat(text.replace('Z', '+00:00'))
            return (stamp if stamp.tzinfo is None else stamp.astimezone(_local_zone())).date()
        if match := _SLASH_YMD_RE.fullmatch(text):
            return date(int(match[1]), int(match[2]), int(match[3]))
        if match := _DAY_FIRST_RE.fullmatch(text):
            return date(int(match[4]), int(match[3]), int(match[1]))
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _first_month(record, keys) -> str | None:
    """YYYY-MM of the first of these fields that holds a verifiable date."""
    return next((day.isoformat()[:7] for key in keys if (day := _verifiable_date(record.get(key))) is not None), None)


def _first_inline_date(text: str) -> date | None:
    """The first valid calendar date embedded in prose/headings."""
    text = unicodedata.normalize('NFC', text)
    found = [(match.start(), match[1], match[2], match[3]) for match in _INLINE_ISO_DAY_RE.finditer(text)]
    found += [(match.start(), match[3], _MONTH_NAMES.get(match[2].replace('İ', 'i').lower(), 0), match[1])
              for match in _WRITTEN_DATE_RE.finditer(text) if match[1]]
    found += [(match.start(), match[3], match[2], match[1]) for match in _DOT_DMY_INLINE_RE.finditer(text)]
    for _, year, month, day in sorted(found, key=lambda item: item[0]):
        try:
            return date(int(year), int(month), int(day))
        except ValueError:
            continue
    return None


def _companion_dirs(vault: Path, state: Path | None, threads_source: Path | None) -> set[str]:
    folders = [folder for name in companion_names(vault, state)
               if (folder := vault / name).is_relative_to(vault) and folder.is_dir() and not folder.is_symlink()]
    if threads_source is not None:
        folders.append(threads_source.parent)
    return {folder.relative_to(vault).as_posix() for folder in folders}


def _is_companion_structural(source: str, comp_dirs: set[str]) -> bool:
    rel = unicodedata.normalize('NFC', source.replace('\\', '/'))
    name = Path(rel).name
    if name == 'Kurallar.md':
        return True
    for cdir in comp_dirs:
        prefix = unicodedata.normalize('NFC', cdir.rstrip('/')) + '/'
        if rel.startswith(prefix):
            sub = rel[len(prefix):]
            if sub in _COMPANION_STRUCTURAL_FILES or sub.startswith(('Arşiv/', 'Arsiv/', 'Archive/')):
                return True
    return False


def _read_visible_companion_text(path: Path | None, vault: Path, allowed) -> str | None:
    """Read a companion markdown file only when safe, allowed, visible, and trusted."""
    if path is None or not path.exists() or not allowed(path.relative_to(vault).as_posix()):
        return None
    try:
        from beyin_v3_sync import parse
        text = path.read_text(encoding='utf-8').lstrip('\ufeff')
        meta, _ = parse(text)
    except (OSError, ValueError, UnicodeError, TypeError):
        return None
    if effective_visibility(meta) not in ('public', 'internal') or not _trusted_record(meta):
        return None
    return text


def _split_closed_section_entries(lines: list[str]) -> list[str]:
    """Split lines under a closed-threads heading into discrete thread entries."""
    lines = _COMMENT_BLOCK.sub('', '\n'.join(lines)).split('\n')
    preface, cards = [], []
    for line in lines:
        if re.match(r'^###[ \t]+\S', line):
            cards.append([line])
        else:
            (cards[-1] if cards else preface).append(line)
    return _split_bullet_entries(preface) + ['\n'.join(card) for card in cards]


def _split_bullet_entries(lines: list[str]) -> list[str]:
    entries = []
    in_item = False  # an indented line belongs to the list item above it
    for line in lines:
        stripped = line.strip()
        indented = in_item and line[:1] in (' ', '\t')
        if (not stripped or stripped.casefold() in _PLACEHOLDER_ENTRIES or _POINTER_LINE.match(stripped)
                or (_THEMATIC_BREAK.fullmatch(line) and not indented)):
            in_item = False
        elif indented:
            entries[-1].append(line)
        else:
            entries.append([line])
            in_item = re.match(r'(?:[-*+]|\d+[.)])[ \t]+\S', line) is not None
    return ['\n'.join(entry) for entry in entries]


def _strip_thread_field_line(raw_line: str) -> str:
    cleaned = raw_line.strip()
    cleaned = re.sub(r'^(?:[-*+]|\d+[.)])[ \t]+', '', cleaned)
    cleaned = re.sub(r'^\[[ xX]\][ \t]*', '', cleaned)
    return cleaned.replace('*', '').replace('`', '').strip()


def _closing_date(value: str) -> date | None:
    """Accept a whole field value, optionally enclosed in parentheses."""
    value = value.strip()
    if value.startswith('(') and value.endswith(')'):
        value = value[1:-1].strip()
    return _verifiable_date(value) or (_first_inline_date(value) if _WRITTEN_DATE_RE.fullmatch(value) else None)


def _closed_thread_date(lines: list[str], *, in_closed_section: bool) -> tuple[bool, date | None]:
    """Only attribute dates directly attached to a thread's closure."""
    closed = in_closed_section
    explicit = status_date = heading_date = None
    for i, raw in enumerate(lines):
        cleaned = _strip_thread_field_line(raw)
        head, colon, value = cleaned.partition(':')
        if not colon:
            continue
        key = fold(head).strip().replace('_', ' ')
        if key in _THREAD_STATUS_KEYS:
            # The seeded Threads.md writes "🟢 Active: created DATE": an icon may lead and a colon or dash may follow.
            status = re.match(r'[\s\u2300-\u23ff\u2600-\u27bf\U0001f000-\U0001faff\ufe0f\u200d]*(\w+)\s*(?:[:\u2013\u2014-]\s*)?(.*)$', value)
            if status and fold(status[1]) in _THREAD_CLOSED_STATUSES:
                closed = True
                status_date = status_date or _closing_date(status[2])
            elif not in_closed_section:
                return False, None
        elif key in _THREAD_CLOSING_KEYS:
            explicit = explicit or _closing_date(value)
        elif i == 0 and in_closed_section and fold(value.strip().rstrip('.')) in _THREAD_CLOSED_STATUSES:
            # Historical bullet form: "Topic (12 Ekim 2026): Tamamlandı."
            suffix = re.search(r'\(([^()]*)\)\s*$', head)
            heading_date = _closing_date(suffix[1] if suffix else head)
    return closed, explicit or status_date or heading_date


def _opening_month(entry: list[str]) -> str | None:
    """YYYY-MM of a thread's opening field; None without one or when two of them disagree."""
    days = set()
    for line in entry:
        head, _, value = _strip_thread_field_line(line).partition(':')
        if fold(head).replace('_', ' ') in ('opened', 'opened at', 'opened on', 'opened date',
                                            'acilis', 'acilis tarihi', 'acilma tarihi'):
            days.add(_closing_date(value))
    days.discard(None)
    return days.pop().isoformat()[:7] if len(days) == 1 else None


def _collect_closed_threads(vault: Path, state: Path | None, allowed) -> tuple[list[str], int, Path | None, Counter]:
    """Return (list of YYYY-MM for dated closed threads, undated count, threads_source, opened threads by month)."""
    source, reason = _threads_source(vault, state)
    if reason:
        return [], 0, None, Counter()
    text = _read_visible_companion_text(source, vault, allowed)
    if text is None:
        return [], 0, source, Counter()

    lines = text.splitlines()
    open_cards, closed_sections = [], []
    current, in_closed = None, False
    for line in _unfenced_thread_lines(lines[_frontmatter_end(lines):]):
        if re.match(r'^##[ \t]+\S', line):
            in_closed = bool(_CLOSED_THREADS_HEADING.match(line))
            current = [] if in_closed else None
            if in_closed:
                closed_sections.append(current)
        elif not in_closed and re.match(r'^###[ \t]+\S', line):
            current = [line]
            open_cards.append(current)
        elif current is not None:
            current.append(line)

    months, undated = [], 0
    entries = [(card, False) for card in open_cards]
    entries += [(entry.splitlines(), True)
                for section in closed_sections for entry in _split_closed_section_entries(section)]
    for entry, in_closed in entries:
        is_closed, closed_day = _closed_thread_date(entry, in_closed_section=in_closed)
        if is_closed and closed_day is not None:
            months.append(closed_day.isoformat()[:7])
        elif is_closed:
            undated += 1
    opened = Counter(month for entry, _ in entries if (month := _opening_month(entry)))
    return months, undated, source, opened


def _has_archived_threads(threads_source: Path | None) -> bool:
    """Whether companion-compact moved text out of Threads.md. The archive is private: it is not opened or counted."""
    if threads_source is None:
        return False
    folder = threads_source.parent
    return next((folder / archive_directory(folder)).glob('Threads-????-??.md'), None) is not None


def _collect_journal_entries(vault: Path, state: Path | None, threads_source: Path | None,
                             allowed) -> tuple[list[str], int]:
    """Return (list of YYYY-MM for dated Journal.md headings, undated heading count)."""
    if threads_source is not None:
        journal_path = threads_source.parent / 'Journal.md'
    else:
        candidates = [vault / folder / 'Journal.md' for folder in sorted(_companion_dirs(vault, state, None))]
        journal_path = next((path for path in candidates if path.exists()), None)
    text = _read_visible_companion_text(journal_path, vault, allowed)
    if text is None:
        return [], 0

    lines = text.splitlines()
    days = [_first_inline_date(line[2:]) for line in _unfenced_thread_lines(lines[_frontmatter_end(lines):])
            if re.match(r'^##[ \t]+\S', line) and not ('{{' in line and '}}' in line)]
    return [day.isoformat()[:7] for day in days if day], days.count(None)


def _month_window(months: int, today: date) -> tuple[str, str]:
    year, month = divmod(today.year * 12 + today.month - months, 12)
    return f'{year:04d}-{month + 1:02d}', today.isoformat()[:7]


def collect_journey(
    vault: Path,
    state: Path | None,
    store,
    db,
    *,
    months: int | None = None,
    today: date | None = None,
    details: bool = False,
    publication: bool = False,
) -> dict:
    """Count verifiable dated records by calendar month (read-only, no model calls)."""
    if months is not None and not 1 <= months <= 120:
        raise ValueError('journey months must be 1..120')

    vault = Path(vault).resolve()
    allowed = source_filter(vault, state)
    local_today = today or datetime.now(_local_zone()).date()

    buckets: dict[str, dict[str, int]] = {}
    undated = {
        'notes': 0,
        'completed_tasks': 0,
        'closed_threads': 0,
        'journal_entries': 0,
        'receipts': 0,
    }
    missing_receipt_sources = 0

    def bump(ym: str, key: str) -> None:
        buckets.setdefault(ym, dict.fromkeys(_COUNT_KEYS, 0))[key] += 1

    # 1. Closed threads and journal entries from visible companion sources
    first_clients = {}
    thread_months, undated['closed_threads'], threads_source, opened = _collect_closed_threads(vault, state, allowed)
    for ym in thread_months:
        bump(ym, 'closed_threads')
    journal_months, undated['journal_entries'] = _collect_journal_entries(vault, state, threads_source, allowed)
    for ym in journal_months:
        bump(ym, 'journal_entries')

    # 2. Notes and completed tasks from indexed records (verified against current vault files)
    comp_dirs = _companion_dirs(vault, state, threads_source)
    try:
        superseded = store._superseded_ids()
    except Exception:  # also without a store: then no task counts as replaced
        superseded = set()

    seen_sources = set()
    for (payload,) in db.execute('SELECT payload FROM records ORDER BY id'):
        try:
            record = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if (not isinstance(record, dict) or not _trusted_record(record)
                or effective_visibility(record) not in ('public', 'internal') or record.get('generated') is True):
            continue

        source = record.get('source')
        if not isinstance(source, str) or not source:
            continue
        rel = source.replace('\\', '/')
        if (rel in seen_sources or rel in _NON_CONTENT_NOTES or is_receipt_view_source(rel, proven=True)
                or _is_companion_structural(rel, comp_dirs) or not allowed(rel)):
            continue
        seen_sources.add(rel)

        parts = Path(rel).parts[:-1]
        top_folder = fold(parts[0]) if parts else ''
        if record.get('kind') == 'task' or 'task' in top_folder or 'gorev' in top_folder:
            if record.get('id') in superseded or _status_word(record) not in COMPLETED_TASK_STATUSES:
                continue
            keys, counted = _TASK_DATE_KEYS, 'completed_tasks'
        else:
            keys, counted = _NOTE_DATE_KEYS, 'notes'
        ym = _first_month(record, keys)
        if ym is None:
            undated[counted] += 1
            continue
        bump(ym, counted)
        if counted == 'notes' and is_distilled_note(rel):
            bump(ym, 'knowledge_notes')

    # 3. Receipts from receipts table + live receipts/ directory
    withheld = _withheld_view_receipts(db)
    try:
        present_names = {entry.name for entry in os.scandir(vault / 'receipts') if entry.is_file(follow_symlinks=False)}
    except OSError:
        present_names = set()

    candidates = []
    for receipt_id, payload in db.execute('SELECT id, payload FROM receipts'):
        if receipt_id in withheld:
            continue
        filename = hashlib.sha256(receipt_id.encode()).hexdigest() + '.md'
        try:
            event = json.loads(payload)
        except (TypeError, ValueError):
            continue
        if not isinstance(event, dict) or event.get('event_id') != receipt_id:
            continue
        refs = event.get('refs', [])
        if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
            continue
        if external_work_reason(event):
            refs = []  # The compatibility self-reference is not a cited source; recap drops it too.
        candidates.append((filename, 'receipts/' + filename, event, refs))

    ref_allowed = functools.cache(allowed)  # many receipts cite the same sources
    hidden = _hidden_ref_sources(db, [ref for _, source, _, refs in candidates for ref in [source, *refs]])
    import beyin_v3_projections as projections
    protected = (projections.protected_receipt_refs(db, (event for _, _, event, _ in candidates), vault, hidden,
                                                    source_allowed=ref_allowed)
                 if hasattr(projections, 'protected_receipt_refs') else {})  # an update from 3.25 that is not finished
    for filename, source, event, refs in candidates:
        if (event['event_id'] in protected or source in hidden or
                any(ref in hidden or not ref_allowed(ref, reference=True) for ref in refs)):
            continue
        stamp = _receipt_instant(event.get('created_at'))
        if filename not in present_names:
            try:
                if stamp is not None and not (vault / source).is_symlink():
                    missing_receipt_sources += 1
            except OSError:
                pass
            continue
        if not allowed(source) or not isinstance(event.get('summary'), str):
            continue
        try:
            day = stamp.astimezone(_local_zone()).date()
        except (AttributeError, ValueError, OverflowError, OSError):  # no stamp, or one outside the calendar
            undated['receipts'] += 1
            continue
        bump(day.isoformat()[:7], 'receipts')
        client = event.get('client') or event.get('harness')
        if isinstance(client, str) and client:
            observed = (day.isoformat(), source)
            first_clients[client] = min(observed, first_clients.get(client, observed))

    # Filter window if --months N was requested
    if months is not None:
        from_month, through_month = _month_window(months, local_today)
    else:
        from_month, through_month = min(buckets, default=None), max(buckets, default=None)
    selected_months = sorted(ym for ym in buckets if from_month <= ym <= through_month)
    month_rows = [{'month': ym, **buckets[ym], 'total': _total(buckets[ym])} for ym in selected_months]
    totals = {key: sum(row[key] for row in month_rows) for key in _COUNT_KEYS}

    result = {
        'status': 'ok',
        'read_only': True,
        'timezone': 'local',
        'window': {
            'months': months,
            'from': from_month,
            'through': through_month,
        },
        'months': month_rows,
        'totals': {
            'months': len(month_rows),
            **totals,
            'total': _total(totals),
        },
        'omitted': {
            'undated': {**undated, 'total': sum(undated.values())},
            'missing_receipt_sources': missing_receipt_sources,
            'archived_threads': _has_archived_threads(threads_source),
        },
        'meaning': (
            'Read-only monthly counts of records with verifiable dates and sources; '
            'rule history and progress commentary are omitted.'
        ),
    }

    if details or publication:
        result['opened_threads'] = {month: count for month, count in sorted(opened.items())
                                    if months is None or from_month <= month <= through_month}
    if details:
        result['details'] = live_details(vault, state, store, result['window'], first_clients)
    return result


def live_details(vault, state, store, window, first_clients):
    from beyin_v3 import _list_title
    from beyin_v3_notes import repeated_rules

    allowed = source_filter(vault, state)
    records, _ = store._eligible()
    superseded = store._superseded_ids()
    concepts = []
    earliest = {('receipt_client', plain_text(name)): seen for name, seen in first_clients.items()}

    def in_window(day):
        return window['months'] is None or window['from'] <= day[:7] <= window['through']

    for record in records:
        source = record['source']
        if (record['id'] in superseded or record.get('generated') or not allowed(source)
                or source.startswith(('receipts/', 'knowledge/v3/')) or source in _NON_CONTENT_NOTES):
            continue
        day = next((stamp.isoformat() for field in ('created', 'created_at', 'date', 'tarih')
                    if (stamp := _verifiable_date(record.get(field))) is not None), None)
        if not day:
            continue
        if is_distilled_note(source) and in_window(day):
            concepts.append({'date': day, 'title': plain_text(_list_title(record)), 'source': source})
        tags = record.get('tags', [])
        names = [('project', record.get('project'))]
        if isinstance(tags, list):
            names.extend(('tag', tag) for tag in tags)
        for kind, name in names:
            if isinstance(name, str) and name.strip():
                key = (kind, plain_text(name))
                if key not in earliest or (day, source) < earliest[key]:
                    earliest[key] = (day, source)
    return {
        'concepts': sorted(concepts, key=lambda item: (item['date'], item['source'])),
        'first_observed': sorted(({'kind': kind, 'name': name, 'date': day, 'source': source}
                                  for (kind, name), (day, source) in earliest.items() if in_window(day)),
                                 key=lambda item: (item['date'], item['kind'], item['name'])),
        'last_observed_rule_repeats': repeated_rules(store, vault, state, with_evidence=True),
        'basis': 'Earliest explicitly dated record among currently visible, source-verified records.',
        'rule_history': 'unavailable: retained snapshots do not establish dated monthly changes',
        'nonrecurrence': 'unavailable: local repeated-rule counts do not establish coverage of all later edits',
    }


def _owned_page(kind, data):
    marker = hashlib.sha256(data).hexdigest()
    header = f'---\nvisibility: private\ngenerated: true\n---\n<!-- beyin-journey:{kind}:v1 {marker} -->\n'
    return header.encode('utf-8') + data


def _page_target(path, kind, body):
    from beyin_v3_notes import _unlinked
    _unlinked(path)
    desired = _owned_page(kind, body.encode('utf-8'))
    if not path.exists():
        return None, desired, 'created'
    if not path.is_file() or path.stat().st_size > 4_000_000:
        return None, desired, 'user_owned'
    original = path.read_bytes()
    # Git for Windows checks the page out with CRLF; only that difference is not a user edit.
    page = original.replace(b'\r\n', b'\n')
    if page == desired:
        return original, desired, 'unchanged'
    # Any user edit breaks the page's own hash.
    content = page.partition(b' -->\n')[2]
    return original, desired, 'updated' if page == _owned_page(kind, content) else 'user_owned'


def write_journey(vault, state, result):
    """Publish only aggregate counts. The private MOC carries a fixed navigation link."""
    from beyin_v3_index import exclusions, path_excluded, root_keys
    from beyin_v3_note_metadata import staged_note
    from beyin_v3_notes import _unlinked, vault_locked
    keys, report = exclusions(state, vault)
    if (report and report.get('error')) or path_excluded('knowledge/v3/journey.md', keys, root_keys(report)):
        raise ValueError('Journey destination is excluded or its index settings are invalid')
    folder = vault / 'knowledge' / 'v3'
    # A fixed private MOC never advertises a private page in a shared MOC.
    pages = [('journey.md', 'page', format_human({k: result[k] for k in ('months', 'totals', 'omitted', 'opened_threads')}) + '\n'),
             ('MOC.md', 'moc', '# Yolculuk\n\n- [[knowledge/v3/journey|Aylık kayıt sayıları]]\n')]
    with vault_locked(vault):
        for parent in (folder.parent, folder):
            _unlinked(parent)
            parent.mkdir(exist_ok=True)
        targets = [(name, *_page_target(folder / name, kind, body)) for name, kind, body in pages]
        if any(status == 'user_owned' for _, _, _, status in targets):
            return {'status': 'skipped_user_edit'}
        for name, original, desired, status in targets:
            if status == 'unchanged':
                continue
            path = folder / name
            with staged_note(path, desired, expected_exists=original is not None) as publish:
                for parent in (folder.parent, folder, path):
                    _unlinked(parent)
                if original is not None and path.read_bytes() != original:
                    raise ValueError('Journey page changed during publication')
                publish()
        return {'status': 'ok', 'files': {f'knowledge/v3/{name}': status for name, _, _, status in targets}}


def format_human(result: dict) -> str:
    """Render plain-language Turkish monthly counts without commentary or permanent writes."""
    lines = [
        '## Aylık kayıt sayıları',
        'Yalnız tarihi ve kaynağı doğrulanabilen kayıtlar sayılır; dosya değişiklik zamanı veya kural geçmişi kullanılmaz.',
    ]
    rows = result['months']
    if rows:
        lines.append('')
        lines.append('| Ay | Not | Bilgi notu | Tamamlanan görev | Kapanan konu | Günlük | İş kaydı | Toplam |')
        lines.append('| --- | --- | --- | --- | --- | --- | --- | --- |')
        for row in [*rows, {**result['totals'], 'month': 'Toplam'}]:
            lines.append('| ' + ' | '.join(str(row[key]) for key in ('month', *_COUNT_KEYS, 'total')) + ' |')
        lines.append('')
        lines.append('Not: Bilgi notu sayısı toplam not sayısının içindedir.')
    else:
        lines.append('Tarihi ve kaynağı doğrulanabilen aylık kayıt bulunamadı.')

    omitted = result['omitted']
    if omitted['undated']['total']:
        lines.append(f"Tarihi doğrulanamayan {omitted['undated']['total']} kayıt aylık sayıma dahil edilmedi.")
    if omitted['missing_receipt_sources']:
        lines.append(f"Dosyası artık bulunmayan {omitted['missing_receipt_sources']} eski iş kaydı sayıma dahil edilmedi.")
    if omitted['archived_threads']:
        lines.append('Arşivde kapanmış konu varsa sayılmaz; geçmiş ayların kapanan konu sayısı eksik olabilir.')
    if result.get('partial'):
        lines.append('Uyarı: bazı kaynaklar okunamadı; sayılar eksik olabilir.')
    for month, count in result.get('opened_threads', {}).items():
        lines.append(f'{month} · Açılış tarihi yazılı konular: {count}')
    details = result.get('details', {})
    for entry in details.get('last_observed_rule_repeats', []):
        try:
            observed = datetime.fromtimestamp(entry['last_at'], _local_zone()).date().isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        lines.append(f"{observed} · Son kayıtlı tekrar ({entry['count']}): {plain_text(entry['line'])}")
    for entry in details.get('concepts', []):
        lines.append(f"{entry['date']} · {entry['title']} ({plain_text(entry['source'])})")
    for entry in details.get('first_observed', []):
        lines.append(f"İlk gözlem ({entry['kind']}): {entry['name']} · {entry['date']} ({plain_text(entry['source'])})")
    if result.get('publication'):
        lines.append('Yolculuk sayfası: ' + result['publication']['status'])
    return '\n'.join(lines)
