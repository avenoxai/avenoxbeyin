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
    _rejected_inference,
    _status_word,
    _trusted_record,
    effective_visibility,
)
from beyin_v3_compact import DATE as _WRITTEN_DATE_RE, MONTHS as _MONTH_NAMES, _frontmatter_end
from beyin_v3_hygiene import companion_names, fold
from beyin_v3_projections import (
    _local_zone,
    _receipt_instant,
    _withheld_view_receipts,
    is_distilled_note,
    is_receipt_view_source,
)
from beyin_v3_recap import plain_text, source_filter, write_human_output
from beyin_v3_triage import _threads_source, _unfenced_thread_lines

COMPLETED_TASK_STATUSES = frozenset({
    'done', 'completed', 'tamamlandi', 'kapandi', 'kapali', 'closed', 'bitti', 'cozuldu', 'resolved',
})
_THREAD_CLOSED_STATUSES = COMPLETED_TASK_STATUSES | frozenset({'kapatildi'})
_THREAD_STATUS_KEYS = frozenset({'status', 'durum'})
_THREAD_PROSE_KEYS = frozenset({
    'aciklama', 'description', 'desc', 'not', 'notlar', 'note', 'notes',
    'ozet', 'summary', 'detay', 'detaylar', 'details', 'detail',
    'takip', 'follow up', 'followup', 'sonraki', 'sonraki adim', 'next', 'next action', 'next step',
    'baglam', 'context', 'sahip', 'owner', 'karar', 'decision', 'sebep', 'reason', 'sonuc', 'outcome',
})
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
    'Core.md', 'Soul.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md', 'Kararlar.md',
})
_NON_CONTENT_NOTES = frozenset({'knowledge/index.md', 'knowledge/log.md'})
_CLOSED_THREADS_HEADING = re.compile(r'(?im)^##[ \t]+(?:Closed|Kapan|Kapal[ıi])')
_PLACEHOLDER_ENTRIES = frozenset({'', '-', '—', '(none)', 'none', '(yok)', 'yok'})
_POINTER_LINE = re.compile(r'^(?:Ar[şs]iv(?:lenen metin)?|Archive(?:d text)?):', re.IGNORECASE)
_INLINE_THREAD_FIELD_RE = re.compile(
    r'(?i)(?:^|[\s—–/|,-])('
    r'status|durum|'
    r'tamamland[ıi]|tamamlanma(?:[ _]+tarihi)?|'
    r'kapand[ıi]|kapan[ıi][şs](?:[ _]+tarihi)?|kapat[ıi]ld[ıi](?:[ _]+tarihi)?|'
    r'closed(?:[ _]+(?:at|on|date))?|'
    r'completed(?:[ _]+(?:at|on|date))?|'
    r'done(?:[ _]+(?:at|on))?|'
    r'resolved(?:[ _]+(?:at|on))?|'
    r'bitti|[çc][öo]z[üu]ld[üu]'
    r')[ \t]*:[ \t]*(.+)$'
)
_FIELD_VALUE_STOP_RE = re.compile(
    r'(?:[;|]|\.[ \t]+|[ \t]+(?:[-—–][ \t]+)?[^\W\d_][\w \t-]{0,30}[ \t]*:)'
)
_ISO_DAY_RE = re.compile(r'\d{4}-\d{2}-\d{2}')
_ISO_STAMP_RE = re.compile(
    r'\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?'
    r'(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?'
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
    rel = source.replace('\\', '/')
    name = Path(rel).name
    if name == 'Kurallar.md':
        return True
    for cdir in comp_dirs:
        prefix = cdir.rstrip('/') + '/'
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
        if stripped.casefold() in _PLACEHOLDER_ENTRIES or _POINTER_LINE.match(stripped):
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


def _thread_status_word(value: str) -> str:
    head = re.sub(r'^[^\w]+', '', str(value or '').strip())
    return _status_word({'status': head}) if head else ''


def _strip_thread_field_line(raw_line: str) -> str:
    cleaned = raw_line.strip()
    cleaned = re.sub(r'^(?:[-*+]|\d+[.)])[ \t]+', '', cleaned)
    cleaned = re.sub(r'^\[[ xX]\][ \t]*', '', cleaned)
    return cleaned.replace('*', '').replace('`', '').strip()


def _field_first_date(value: str) -> date | None:
    segment = _FIELD_VALUE_STOP_RE.split(value, maxsplit=1)[0]
    dates = _extract_inline_dates(segment)
    return dates[0] if dates else None


def _closed_thread_date(lines: list[str], *, in_closed_section: bool) -> tuple[bool, date | None]:
    """Determine if a thread entry is closed and extract its date from status/closing fields only."""
    has_closed_status = in_closed_section
    explicit_closing_date: date | None = None
    status_closing_date: date | None = None
    header_closing_date: date | None = None

    scan_lines = lines if in_closed_section else lines[1:]
    for idx, raw_line in enumerate(scan_lines):
        cleaned = _strip_thread_field_line(raw_line)
        if not cleaned:
            continue
        m = re.match(r'^([^\W\d_][\w \t-]{0,40}?)[ \t]*:[ \t]*(.*)$', cleaned)
        if m:
            key = fold(m.group(1)).strip()
            val = m.group(2).strip()
            if key in _THREAD_STATUS_KEYS:
                st = _thread_status_word(val)
                if st in _THREAD_CLOSED_STATUSES:
                    has_closed_status = True
                    if status_closing_date is None:
                        status_closing_date = _field_first_date(val)
                elif not in_closed_section:
                    return False, None
                continue
            if key in _THREAD_CLOSING_KEYS or key.replace('_', ' ') in _THREAD_CLOSING_KEYS:
                if explicit_closing_date is None:
                    explicit_closing_date = _field_first_date(val)
                continue
            if key in _THREAD_PROSE_KEYS or key.replace('_', ' ') in _THREAD_PROSE_KEYS:
                continue

        inline = _INLINE_THREAD_FIELD_RE.search(cleaned)
        if inline:
            key = fold(inline.group(1)).replace('_', ' ').strip()
            val = inline.group(2).strip()
            if key in _THREAD_STATUS_KEYS:
                st = _thread_status_word(val)
                if st in _THREAD_CLOSED_STATUSES:
                    has_closed_status = True
                    if status_closing_date is None:
                        status_closing_date = _field_first_date(val)
                elif not in_closed_section:
                    return False, None
                continue
            if key in _THREAD_CLOSING_KEYS or fold(inline.group(1)).strip() in _THREAD_CLOSING_KEYS:
                if explicit_closing_date is None:
                    explicit_closing_date = _field_first_date(val)
                continue

        if idx == 0 and in_closed_section and header_closing_date is None and ':' in cleaned:
            head, _, tail = cleaned.partition(':')
            if _thread_status_word(tail) in _THREAD_CLOSED_STATUSES:
                dates = _extract_inline_dates(head)
                if dates:
                    header_closing_date = dates[0]

    if not has_closed_status:
        return False, None
    return True, explicit_closing_date or status_closing_date or header_closing_date


def _collect_closed_threads(vault: Path, state: Path | None, allowed) -> tuple[list[str], int, Path | None]:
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

    def flush_active_h3():
        nonlocal undated
        if active_h3 is None:
            return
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
            latest = max(dates)
            months.append(f'{latest.year:04d}-{latest.month:02d}')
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
    thread_months, undated_threads, threads_source = _collect_closed_threads(vault, state, allowed)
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

        for receipt_id, payload in db.execute('SELECT id, payload FROM receipts'):
            try:
                event = json.loads(payload)
            except (TypeError, ValueError):
                undated['receipts'] += 1
                continue
            if not isinstance(event, dict):
                undated['receipts'] += 1
                continue
            ident = event.get('event_id')
            if not isinstance(ident, str) or not ident or ident != receipt_id or not isinstance(event.get('summary'), str):
                undated['receipts'] += 1
                continue
            if ident in withheld:
                continue

            filename = hashlib.sha256(receipt_id.encode()).hexdigest() + '.md'
            source = 'receipts/' + filename
            if filename not in present_names:
                try:
                    if not (vault / source).is_symlink() and _receipt_instant(event.get('created_at')) is not None:
                        missing_receipt_sources += 1
                except OSError:
                    pass
                continue

            if not allowed(source):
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

    return {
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
        },
        'meaning': (
            'Read-only monthly counts of records with verifiable dates and sources; '
            'rule history and progress commentary are omitted.'
        ),
    }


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
    if result.get('partial') or (result.get('source_sync') or {}).get('status') == 'degraded':
        lines.append('Uyarı: bazı kaynaklar okunamadı; sayılar eksik olabilir.')
    return '\n'.join(lines)
