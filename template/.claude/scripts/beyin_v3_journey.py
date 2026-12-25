"""Read-only monthly counts of records with verifiable dates and sources (#971).

Counts only records whose explicit date and source file can both be verified
without model calls, filesystem mtime guessing, rule-history inference, or
creating permanent vault pages.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata

from beyin_v3 import (
    CLOSED_TASK_STATUSES,
    _rejected_inference,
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
_INLINE_ISO_DAY_RE = re.compile(r'(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)')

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


def _empty_bucket() -> dict[str, int]:
    return {key: 0 for key in _COUNT_KEYS}


def _verifiable_date(raw) -> date | None:
    """Parse an explicit metadata date/timestamp into a calendar date without guessing."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or (text.startswith('{{') and text.endswith('}}')):
        return None
    if _ISO_DAY_RE.fullmatch(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    if _ISO_STAMP_RE.fullmatch(text):
        try:
            stamp = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except ValueError:
            return None
        if stamp.tzinfo is None:
            return stamp.date()
        try:
            return stamp.astimezone(_local_zone()).date()
        except (ValueError, OverflowError, OSError):
            return None
    match = _SLASH_YMD_RE.fullmatch(text)
    if match:
        try:
            return date(int(match[1]), int(match[2]), int(match[3]))
        except ValueError:
            return None
    match = _DAY_FIRST_RE.fullmatch(text)
    if match:
        try:
            return date(int(match[4]), int(match[3]), int(match[1]))
        except ValueError:
            return None
    return None


def _verifiable_month(raw) -> str | None:
    parsed = _verifiable_date(raw)
    return f'{parsed.year:04d}-{parsed.month:02d}' if parsed is not None else None


def _extract_inline_dates(text: str) -> list[date]:
    """Extract all valid calendar dates embedded in prose/headings in order of appearance."""
    normalized = unicodedata.normalize('NFC', text or '')
    found: list[tuple[int, date]] = []
    for match in _INLINE_ISO_DAY_RE.finditer(normalized):
        try:
            found.append((match.start(), date.fromisoformat(match[1])))
        except ValueError:
            continue
    for match in _WRITTEN_DATE_RE.finditer(normalized):
        if not match[1]:
            continue
        month_name = match[2].replace('İ', 'i').lower()
        month_num = _MONTH_NAMES.get(month_name)
        if not month_num:
            continue
        try:
            found.append((match.start(), date(int(match[3]), month_num, int(match[1]))))
        except ValueError:
            continue
    for match in _DOT_DMY_INLINE_RE.finditer(normalized):
        try:
            found.append((match.start(), date(int(match[3]), int(match[2]), int(match[1]))))
        except ValueError:
            continue
    found.sort(key=lambda item: item[0])
    return [item[1] for item in found]


def _companion_dirs(vault: Path, state: Path | None, threads_source: Path | None) -> set[str]:
    dirs = set()
    if threads_source is not None:
        try:
            dirs.add(threads_source.parent.relative_to(vault).as_posix())
        except ValueError:
            pass
    for name in companion_names(vault, state):
        cand = vault / name
        if cand.is_dir() and not cand.is_symlink():
            try:
                dirs.add(cand.relative_to(vault).as_posix())
            except ValueError:
                pass
    return dirs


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
    if path is None or not path.exists():
        return None
    try:
        rel = path.relative_to(vault).as_posix()
    except ValueError:
        return None
    if not allowed(rel):
        return None
    try:
        from beyin_v3_sync import parse
        text = path.read_text(encoding='utf-8').lstrip('\ufeff')
        meta, _ = parse(text)
    except (OSError, ValueError, UnicodeError, TypeError):
        return None
    if isinstance(meta, dict):
        if effective_visibility(meta) not in ('public', 'internal'):
            return None
        if not _trusted_record(meta):
            return None
    return text


def _split_closed_section_entries(lines: list[str]) -> list[str]:
    """Split lines under a closed-threads heading into discrete thread entries."""
    lines = _COMMENT_BLOCK.sub('', '\n'.join(lines)).split('\n')
    entries = []
    current_h3 = None
    has_h3 = any(re.match(r'^###[ \t]+\S', line) for line in lines)
    if has_h3:
        preface = []
        for line in lines:
            if re.match(r'^###[ \t]+\S', line):
                if current_h3 is not None:
                    entries.append('\n'.join(current_h3))
                current_h3 = [line]
            elif current_h3 is not None:
                current_h3.append(line)
            else:
                preface.append(line)
        if current_h3 is not None:
            entries.append('\n'.join(current_h3))
        if preface:
            entries = _split_bullet_entries(preface) + entries
        return entries
    return _split_bullet_entries(lines)


def _split_bullet_entries(lines: list[str]) -> list[str]:
    entries = []
    current = None
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if current is not None:
                entries.append('\n'.join(current))
                current = None
            continue
        if (stripped.casefold() in _PLACEHOLDER_ENTRIES or _POINTER_LINE.match(stripped)
                or (_THEMATIC_BREAK.fullmatch(line) and not (current is not None and line[0] in ' \t'))):
            if current is not None:
                entries.append('\n'.join(current))
                current = None
            continue
        if re.match(r'^(?:[-*+]|\d+[.)])[ \t]+\S', line):
            if current is not None:
                entries.append('\n'.join(current))
            current = [line]
        elif re.match(r'^[ \t]+', line) and current is not None:
            current.append(line)
        else:
            if current is not None:
                entries.append('\n'.join(current))
                current = None
            entries.append(line)
    if current is not None:
        entries.append('\n'.join(current))
    return entries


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
    parsed = _verifiable_date(value)
    if parsed is not None:
        return parsed
    if _WRITTEN_DATE_RE.fullmatch(value):
        dates = _extract_inline_dates(value)
        return dates[0] if dates else None
    return None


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


def _collect_closed_threads(vault: Path, state: Path | None, allowed, opening_counts=None) -> tuple[list[str], int, Path | None]:
    """Return (list of YYYY-MM for dated closed threads, undated count, threads_source)."""
    source, reason = _threads_source(vault, state)
    if reason or source is None:
        return [], 0, None
    text = _read_visible_companion_text(source, vault, allowed)
    if text is None:
        return [], 0, source

    lines = text.splitlines()
    unfenced = list(_unfenced_thread_lines(lines[_frontmatter_end(lines):]))

    months = []
    undated = 0
    in_closed = False
    closed_buf = []
    active_h3 = None

    def count_opening(entry):
        if opening_counts is None:
            return
        days = set()
        for line in entry:
            head, _, value = _strip_thread_field_line(line).partition(':')
            if fold(head).replace('_', ' ') in ('opened', 'opened at', 'opened on', 'opened date',
                                                'acilis', 'acilis tarihi', 'acilma tarihi'):
                day = _closing_date(value)
                if day:
                    days.add(day)
        if len(days) == 1:
            month = days.pop().isoformat()[:7]
            opening_counts[month] = opening_counts.get(month, 0) + 1

    def flush_active_h3():
        nonlocal undated
        if active_h3 is None:
            return
        count_opening(active_h3)
        is_closed, closed_day = _closed_thread_date(active_h3, in_closed_section=False)
        if not is_closed:
            return
        if closed_day is not None:
            months.append(f'{closed_day.year:04d}-{closed_day.month:02d}')
        else:
            undated += 1

    def flush_closed():
        nonlocal undated
        if not closed_buf:
            return
        for entry in _split_closed_section_entries(closed_buf):
            count_opening(entry.splitlines())
            _, closed_day = _closed_thread_date(entry.splitlines(), in_closed_section=True)
            if closed_day is not None:
                months.append(f'{closed_day.year:04d}-{closed_day.month:02d}')
            else:
                undated += 1
        closed_buf.clear()

    for line in unfenced:
        heading2 = re.match(r'^##[ \t]+(\S.*)$', line)
        if heading2:
            flush_active_h3()
            active_h3 = None
            if in_closed:
                flush_closed()
            in_closed = bool(_CLOSED_THREADS_HEADING.match(line))
            continue
        if in_closed:
            closed_buf.append(line)
            continue
        if re.match(r'^###[ \t]+\S', line):
            flush_active_h3()
            active_h3 = [line]
        elif active_h3 is not None:
            active_h3.append(line)

    flush_active_h3()
    if in_closed:
        flush_closed()
    return months, undated, source


def _has_archived_threads(threads_source: Path | None) -> bool:
    """Whether companion-compact moved text out of Threads.md. The archive is private: it is not opened or counted."""
    if threads_source is None:
        return False
    folder = threads_source.parent
    return next((folder / archive_directory(folder)).glob('Threads-????-??.md'), None) is not None


def _collect_journal_entries(vault: Path, state: Path | None, threads_source: Path | None,
                             allowed) -> tuple[list[str], int]:
    """Return (list of YYYY-MM for dated Journal.md headings, undated heading count)."""
    journal_path = None
    if threads_source is not None:
        journal_path = threads_source.parent / 'Journal.md'
    else:
        for cdir in sorted(_companion_dirs(vault, state, None)):
            cand = vault / cdir / 'Journal.md'
            if cand.exists():
                journal_path = cand
                break
    text = _read_visible_companion_text(journal_path, vault, allowed)
    if text is None:
        return [], 0

    lines = text.splitlines()
    unfenced = list(_unfenced_thread_lines(lines[_frontmatter_end(lines):]))
    months = []
    undated = 0
    for line in unfenced:
        m = re.match(r'^##[ \t]+(\S.*)$', line)
        if not m:
            continue
        heading_text = m.group(1).strip()
        if '{{' in heading_text and '}}' in heading_text:
            continue
        dates = _extract_inline_dates(heading_text)
        if dates:
            entry_date = dates[0]
            months.append(f'{entry_date.year:04d}-{entry_date.month:02d}')
        else:
            undated += 1
    return months, undated


def _month_window(months: int, today: date) -> tuple[str, str]:
    total = today.year * 12 + (today.month - 1)
    start_total = total - (months - 1)
    sy, sm = divmod(start_total, 12)
    return f'{sy:04d}-{sm + 1:02d}', f'{today.year:04d}-{today.month:02d}'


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
        bucket = buckets.setdefault(ym, _empty_bucket())
        bucket[key] += 1

    # 1. Closed threads and journal entries from visible companion sources
    opening_counts = {} if (details or publication) else None
    first_clients = {}
    thread_months, undated_threads, threads_source = _collect_closed_threads(vault, state, allowed, opening_counts)
    for ym in thread_months:
        bump(ym, 'closed_threads')
    undated['closed_threads'] = undated_threads

    journal_months, undated_journal = _collect_journal_entries(vault, state, threads_source, allowed)
    for ym in journal_months:
        bump(ym, 'journal_entries')
    undated['journal_entries'] = undated_journal

    comp_dirs = _companion_dirs(vault, state, threads_source)

    # 2. Notes and completed tasks from indexed records (verified against current vault files)
    superseded = set()
    if store is not None:
        try:
            superseded = store._superseded_ids()
        except Exception:
            superseded = set()

    has_records = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'"
    ).fetchone() is not None
    if has_records:
        seen_sources = set()
        for (payload,) in db.execute('SELECT payload FROM records ORDER BY id'):
            try:
                record = json.loads(payload)
            except (TypeError, ValueError):
                continue
            if not isinstance(record, dict):
                continue
            if not _trusted_record(record) or _rejected_inference(record):
                continue
            if effective_visibility(record) not in ('public', 'internal'):
                continue
            if record.get('generated') is True:
                continue

            source = record.get('source')
            if not isinstance(source, str) or not source:
                continue
            rel = source.replace('\\', '/')
            if rel in seen_sources:
                continue
            if rel in _NON_CONTENT_NOTES or is_receipt_view_source(rel, proven=True):
                continue
            if _is_companion_structural(rel, comp_dirs):
                continue
            if not allowed(rel):
                continue
            seen_sources.add(rel)

            parts = Path(rel).parts[:-1]
            is_task = record.get('kind') == 'task' or (
                bool(parts) and ('task' in fold(parts[0]) or 'gorev' in fold(parts[0]))
            )
            if is_task:
                if record.get('id') in superseded:
                    continue
                status = _status_word(record)
                if status not in COMPLETED_TASK_STATUSES:
                    continue
                ym = next(
                    (val for key in _TASK_DATE_KEYS if (val := _verifiable_month(record.get(key))) is not None),
                    None,
                )
                if ym is None:
                    undated['completed_tasks'] += 1
                else:
                    bump(ym, 'completed_tasks')
            else:
                ym = next(
                    (val for key in _NOTE_DATE_KEYS if (val := _verifiable_month(record.get(key))) is not None),
                    None,
                )
                if ym is None:
                    undated['notes'] += 1
                else:
                    bump(ym, 'notes')
                    if is_distilled_note(rel):
                        bump(ym, 'knowledge_notes')

    # 3. Receipts from receipts table + live receipts/ directory
    has_receipts = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipts'"
    ).fetchone() is not None
    if has_receipts:
        withheld = _withheld_view_receipts(db)
        receipts_dir = vault / 'receipts'
        try:
            present_names = {entry.name for entry in os.scandir(receipts_dir) if entry.is_file(follow_symlinks=False)}
        except OSError:
            present_names = set()

        candidates = []
        for receipt_id, payload in db.execute('SELECT id, payload FROM receipts'):
            if receipt_id in withheld:
                continue
            filename = hashlib.sha256(receipt_id.encode()).hexdigest() + '.md'
            source = 'receipts/' + filename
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
            candidates.append((filename, source, event, refs))
        ref_allowed_cache: dict[str, bool] = {}

        def ref_allowed(ref: str, *, reference: bool = True) -> bool:
            if not reference:
                return allowed(ref)
            cached = ref_allowed_cache.get(ref)
            if cached is None:
                cached = bool(allowed(ref, reference=True))
                ref_allowed_cache[ref] = cached
            return cached

        hidden = _hidden_ref_sources(db, [ref for _, source, _, refs in candidates for ref in [source, *refs]])
        import beyin_v3_projections as projections
        protected = (projections.protected_receipt_refs(db, (event for _, _, event, _ in candidates), vault, hidden,
                                                         source_allowed=ref_allowed)
                     if hasattr(projections, 'protected_receipt_refs') else {})
        for filename, source, event, refs in candidates:
            if (event['event_id'] in protected or source in hidden or
                    any(ref in hidden or not ref_allowed(ref) for ref in refs)):
                continue
            if filename not in present_names:
                try:
                    if not (vault / source).is_symlink() and _receipt_instant(event.get('created_at')) is not None:
                        missing_receipt_sources += 1
                except OSError:
                    pass
                continue
            if not allowed(source) or not isinstance(event.get('summary'), str):
                continue

            stamp = _receipt_instant(event.get('created_at'))
            if stamp is None:
                undated['receipts'] += 1
                continue
            try:
                day = stamp.astimezone(_local_zone()).date()
            except (ValueError, OverflowError, OSError):
                undated['receipts'] += 1
                continue
            bump(f'{day.year:04d}-{day.month:02d}', 'receipts')
            if details:
                client = event.get('client') or event.get('harness')
                observed = (day.isoformat(), source)
                if isinstance(client, str) and client and (client not in first_clients or observed < first_clients[client]):
                    first_clients[client] = observed

    # Filter window if --months N was requested
    from_month = None
    through_month = None
    if months is not None:
        from_month, through_month = _month_window(months, local_today)
        selected_months = sorted(ym for ym in buckets if from_month <= ym <= through_month)
    else:
        selected_months = sorted(buckets)
        if selected_months:
            from_month = selected_months[0]
            through_month = selected_months[-1]

    month_rows = []
    totals = _empty_bucket()
    for ym in selected_months:
        counts = buckets[ym]
        row_total = (
            counts['notes']
            + counts['completed_tasks']
            + counts['closed_threads']
            + counts['journal_entries']
            + counts['receipts']
        )
        row = {'month': ym, **counts, 'total': row_total}
        month_rows.append(row)
        for key in _COUNT_KEYS:
            totals[key] += counts[key]

    totals_total = (
        totals['notes']
        + totals['completed_tasks']
        + totals['closed_threads']
        + totals['journal_entries']
        + totals['receipts']
    )
    undated_total = sum(undated.values())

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
            'total': totals_total,
        },
        'omitted': {
            'undated': {**undated, 'total': undated_total},
            'missing_receipt_sources': missing_receipt_sources,
            'archived_threads': _has_archived_threads(threads_source),
        },
        'meaning': (
            'Read-only monthly counts of records with verifiable dates and sources; '
            'rule history and progress commentary are omitted.'
        ),
    }

    if opening_counts is not None:
        result['opened_threads'] = {month: count for month, count in sorted(opening_counts.items())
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


def _owned_page(kind, body):
    data = body.encode('utf-8')
    marker = hashlib.sha256(data).hexdigest()
    header = f'---\nvisibility: private\ngenerated: true\n---\n<!-- beyin-journey:{kind}:v1 {marker} -->\n'
    return header.encode('utf-8') + data


def _page_target(path, kind, body):
    from beyin_v3_notes import _unlinked
    _unlinked(path)
    desired = _owned_page(kind, body)
    if not path.exists():
        return None, desired, 'created'
    if not path.is_file() or path.stat().st_size > 4_000_000:
        return None, desired, 'user_owned'
    original = path.read_bytes()
    # Git for Windows checks the page out with CRLF; only that difference is not a user edit.
    page = original.replace(b'\r\n', b'\n')
    _, marker, content = page.partition(b' -->\n')
    if not marker:
        return original, desired, 'user_owned'
    try:
        owned = _owned_page(kind, content.decode('utf-8'))
    except UnicodeError:
        return original, desired, 'user_owned'
    if owned != page:
        return original, desired, 'user_owned'
    return original, desired, 'unchanged' if page == desired else 'updated'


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
    rows = result.get('months') or []
    totals = result.get('totals') or {}
    if rows:
        lines.append('')
        lines.append('| Ay | Not | Bilgi notu | Tamamlanan görev | Kapanan konu | Günlük | İş kaydı | Toplam |')
        lines.append('| --- | --- | --- | --- | --- | --- | --- | --- |')
        for row in rows:
            lines.append(
                f"| {plain_text(row.get('month', ''))} "
                f"| {int(row.get('notes', 0))} "
                f"| {int(row.get('knowledge_notes', 0))} "
                f"| {int(row.get('completed_tasks', 0))} "
                f"| {int(row.get('closed_threads', 0))} "
                f"| {int(row.get('journal_entries', 0))} "
                f"| {int(row.get('receipts', 0))} "
                f"| {int(row.get('total', 0))} |"
            )
        lines.append(
            f"| Toplam "
            f"| {int(totals.get('notes', 0))} "
            f"| {int(totals.get('knowledge_notes', 0))} "
            f"| {int(totals.get('completed_tasks', 0))} "
            f"| {int(totals.get('closed_threads', 0))} "
            f"| {int(totals.get('journal_entries', 0))} "
            f"| {int(totals.get('receipts', 0))} "
            f"| {int(totals.get('total', 0))} |"
        )
        lines.append('')
        lines.append('Not: Bilgi notu sayısı toplam not sayısının içindedir.')
    else:
        lines.append('Tarihi ve kaynağı doğrulanabilen aylık kayıt bulunamadı.')

    omitted = result.get('omitted') or {}
    undated_total = int((omitted.get('undated') or {}).get('total', 0))
    missing_receipts = int(omitted.get('missing_receipt_sources', 0))
    if undated_total > 0:
        lines.append(f'Tarihi doğrulanamayan {undated_total} kayıt aylık sayıma dahil edilmedi.')
    if missing_receipts > 0:
        lines.append(f'Dosyası artık bulunmayan {missing_receipts} eski iş kaydı sayıma dahil edilmedi.')
    if omitted.get('archived_threads'):
        lines.append('Arşivde kapanmış konu varsa sayılmaz; geçmiş ayların kapanan konu sayısı eksik olabilir.')
    if result.get('partial') or (result.get('source_sync') or {}).get('status') == 'degraded':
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
