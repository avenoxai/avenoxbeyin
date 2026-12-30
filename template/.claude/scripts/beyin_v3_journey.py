"""Monthly counts from verified sources and explicit dates, plus optional private publication."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

from beyin_v3 import CLOSED_TASK_STATUSES, _status_word, _trusted_record, effective_visibility
from beyin_v3_companion import _CLOSED_THREADS
from beyin_v3_compact import DATE as _WRITTEN_DATE_RE, MONTHS as _MONTH_NAMES, _frontmatter_end, archive_directory
from beyin_v3_hygiene import companion_names, fold
from beyin_v3_projections import (
    _hidden_ref_sources, _local_zone, _receipt_instant, _withheld_view_receipts,
    external_work_reason, is_distilled_note, is_receipt_view_source,
)
from beyin_v3_recap import plain_text, source_filter, write_human_output
from beyin_v3_triage import _threads_source, _unfenced_thread_lines

COMPLETED_TASK_STATUSES = CLOSED_TASK_STATUSES - {'cancelled', 'canceled', 'iptal'}  # closed, not completed
_THREAD_CLOSED_STATUSES = COMPLETED_TASK_STATUSES | frozenset({'kapatildi'})
_THREAD_STATUS_KEYS = frozenset({'status', 'durum'})
_THREAD_CLOSING_KEYS = frozenset({
    'closed', 'closed at', 'closed on', 'closed date',
    'completed', 'completed at', 'completed on', 'completed date',
    'done', 'done at', 'done on', 'resolved', 'resolved at', 'resolved on',
    'tamamlandi', 'tamamlanma', 'tamamlanma tarihi',
    'kapandi', 'kapanis', 'kapanis tarihi', 'kapatildi', 'kapatilma tarihi',
    'bitti', 'cozuldu',
})

_COMPANION_STRUCTURAL_FILES = frozenset({
    'Core.md', 'Soul.md', 'Kurallar.md', 'Kurallar-Detay.md', 'Last-Session.md', 'Threads.md', 'Journal.md', 'Kararlar.md',
})
_NON_CONTENT_NOTES = frozenset({'knowledge/index.md', 'knowledge/log.md'})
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
_DAY_FIRST_RE = re.compile(r'(?<!\d)(\d{1,2})([-/.])(\d{1,2})\2(\d{4})(?!\d)')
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


def _first_day(record, keys):
    days = (_verifiable_date(record.get(key)) for key in keys)
    return next((day.isoformat() for day in days if day), None)


def _written_month(token: str) -> int:
    return _MONTH_NAMES.get(token.replace('İ', 'i').lower()) or (int(token) if token.isascii() and token.isdigit() else 0)


def _first_inline_date(text: str) -> date | None:
    text = unicodedata.normalize('NFC', text)
    found = [(match.start(), match[1], match[2], match[3]) for match in _INLINE_ISO_DAY_RE.finditer(text)]
    found += [(match.start(), match[3], _written_month(match[2]), match[1])
              for match in _WRITTEN_DATE_RE.finditer(text) if match[1]]
    # Dotted dates already go through compact's version-number checks above.
    found += [(match.start(), match[4], match[3], match[1]) for match in _DAY_FIRST_RE.finditer(text)
              if match[2] != '.']
    for _, year, month, day in sorted(found, key=lambda item: item[0]):
        try:
            return date(int(year), int(month), int(day))
        except ValueError:
            continue
    return None


def _is_redirected(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0) & 0x20000000)


def _is_companion_structural(source: str, comp_dirs: set[str]) -> bool:
    rel = unicodedata.normalize('NFC', source.replace('\\', '/'))
    if Path(rel).name == 'Kurallar.md':
        return True
    for cdir in comp_dirs:
        prefix = unicodedata.normalize('NFC', cdir.rstrip('/')) + '/'
        if rel.startswith(prefix):
            sub = rel[len(prefix):]
            head, sep, _ = sub.partition('/')
            if sub in _COMPANION_STRUCTURAL_FILES or (sep and fold(head) in ('arsiv', 'archive')):
                return True
    return False


def _companion_body(path, vault, allowed) -> list[str] | None:
    """Unfenced body lines, only of a file that is allowed, visible and trusted."""
    if path is None or _is_redirected(path) or not path.is_file():
        return None
    if not allowed(path.relative_to(vault).as_posix()):
        return None
    try:
        from beyin_v3_sync import parse
        text = path.read_text(encoding='utf-8').lstrip('\ufeff')
        meta, _ = parse(text)
    except (OSError, ValueError, TypeError):
        return None
    if effective_visibility(meta) in ('public', 'internal') and _trusted_record(meta):
        lines = text.split('\n')  # as the opening: no reader sees a code block that starts behind U+2028
        return list(_unfenced_thread_lines(lines[_frontmatter_end(lines):]))
    return None


def _companion_lines(path, vault, allowed):
    body = _companion_body(path, vault, allowed)
    if body is not None:
        yield from body


_CARDS = re.compile(r'(?m)^(?=###[ \t]+\S)')


def _split_closed_section_entries(lines: list[str]) -> list[str]:
    """Before the first card, a bullet and its continuations make one entry."""
    text = _COMMENT_BLOCK.sub('', '\n'.join(lines))
    preface, *cards = _CARDS.split(text)
    entries = []
    in_item = False  # an indented line belongs to the list item above it
    for line in preface.split('\n'):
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
    return ['\n'.join(entry) for entry in entries] + [card.removesuffix('\n') for card in cards]


_FIELD_PREFIX = re.compile(r'^(?:(?:[-*+]|\d+[.)])[ \t]+)?(?:\[[ xX]\][ \t]*)?')


def _closing_date(value: str) -> date | None:
    value = unicodedata.normalize('NFC', value.strip())
    if value.startswith('(') and value.endswith(')'):
        value = value[1:-1].strip()
    return _verifiable_date(value) or (_first_inline_date(value) if _WRITTEN_DATE_RE.fullmatch(value) else None)


def _thread_dates(entry, in_closed_section):
    """Read opening and closure together. Conflicting opening dates count as unknown."""
    opened = set()
    closed, active = in_closed_section, False
    explicit = status_date = heading_date = None
    for i, raw in enumerate(entry.splitlines()):
        cleaned = _FIELD_PREFIX.sub('', raw.strip()).replace('*', '').replace('`', '').strip()
        head, colon, value = cleaned.partition(':')
        if not colon:
            continue
        key = fold(head).strip().replace('_', ' ')
        if key in ('opened', 'opened at', 'opened on', 'opened date', 'acilis', 'acilis tarihi', 'acilma tarihi'):
            if day := _closing_date(value):
                opened.add(day)
        if key in _THREAD_STATUS_KEYS:
            # The seeded Threads.md writes "🟢 Active: created DATE": an icon may lead, a colon or dash may follow.
            # Split the date after composing Turkish letters, then apply the same negation rule as tasks.
            value = unicodedata.normalize('NFC', value)
            status = re.match(r'[\s\u2300-\u23ff\u2600-\u27bf\U0001f000-\U0001faff\ufe0f\u200d]*[^\W_]+(?!\w)\s*(?:[:\u2013\u2014-]\s*)?(.*)$', value)
            if status and _status_word({'status': value}) in _THREAD_CLOSED_STATUSES:
                closed = True
                status_date = status_date or _closing_date(status[1])
            elif not in_closed_section:
                active = True
        elif key in _THREAD_CLOSING_KEYS:
            explicit = explicit or _closing_date(value)
        elif i == 0 and in_closed_section and fold(value.strip().rstrip('.')) in _THREAD_CLOSED_STATUSES:
            # Historical bullet form: "Topic (12 Ekim 2026): Tamamlandı."
            suffix = re.search(r'\(([^()]*)\)\s*$', head)
            heading_date = _closing_date(suffix[1] if suffix else head)
    opening = opened.pop() if len(opened) == 1 else None
    return opening, closed and not active, explicit or status_date or heading_date


def _threads(lines):
    """All cards, plus plain and bulleted entries under a closed heading."""
    for section in re.split(r'(?m)^(?=##[ \t]+\S)', '\n'.join(lines)):
        if _CLOSED_THREADS.match(section):
            entries = _split_closed_section_entries(section.split('\n')[1:])
            closed = True
        else:
            entries = _CARDS.split(section)[1:]
            closed = False
        for entry in entries:
            yield _thread_dates(entry, closed)


def collect_journey(vault: Path, state: Path | None, store, db, *, months: int | None = None,
                    today: date | None = None, details: bool = False, publication: bool = False) -> dict:
    if months is not None and not 1 <= months <= 120:
        raise ValueError('journey months must be 1..120')

    vault = Path(vault).resolve()
    allowed = source_filter(vault, state)
    local_today = today or datetime.now(_local_zone()).date()

    buckets: dict[str, dict[str, int]] = {}
    undated = dict.fromkeys((key for key in _COUNT_KEYS if key != 'knowledge_notes'), 0)
    missing_receipt_sources = 0

    def bump(ym, key):
        if ym is None:
            undated[key] += 1
        else:
            buckets.setdefault(ym, dict.fromkeys(_COUNT_KEYS, 0))[key] += 1

    opened = Counter()
    threads_source, _ = _threads_source(vault, state)
    threads_body = _companion_body(threads_source, vault, allowed)
    for opening, closed, day in _threads(threads_body or ()):
        if opening:
            opened[opening.isoformat()[:7]] += 1
        if closed:
            bump(day.isoformat()[:7] if day else None, 'closed_threads')

    folders = [folder for name in companion_names(vault, state)
               if (folder := vault / name).is_relative_to(vault) and not _is_redirected(folder) and folder.is_dir()]
    if threads_source is not None:
        folders.append(threads_source.parent)
    comp_dirs = {folder.relative_to(vault).as_posix() for folder in folders}
    archived = False
    if threads_source is not None:
        folder = threads_source.parent
        journal = folder / 'Journal.md'
        if threads_body is not None and not _is_redirected(folder):
            arch_dir = folder / archive_directory(folder)
            if not _is_redirected(arch_dir) and arch_dir.is_dir() and arch_dir.resolve().is_relative_to(vault):
                archived = any(
                    not _is_redirected(p) and p.is_file() and p.resolve().is_relative_to(vault)
                    for p in arch_dir.glob('Threads-????-??.md')
                )
    else:
        candidates = (vault / folder / 'Journal.md' for folder in sorted(comp_dirs))
        journal = next((path for path in candidates if path.exists()), None)
    for line in _companion_lines(journal, vault, allowed):
        if re.match(r'^##[ \t]+\S', line) and not ('{{' in line and '}}' in line):
            day = _first_inline_date(line[2:])
            bump(day.isoformat()[:7] if day else None, 'journal_entries')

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
        if (rel in seen_sources or rel in _NON_CONTENT_NOTES or is_receipt_view_source(rel)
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
        day = _first_day(record, keys)
        bump(day and day[:7], counted)
        if day and counted == 'notes' and is_distilled_note(rel):
            bump(day[:7], 'knowledge_notes')

    first_clients = {}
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

    if months is not None:
        year, month = divmod(local_today.year * 12 + local_today.month - months, 12)
        from_month, through_month = f'{year:04d}-{month + 1:02d}', local_today.isoformat()[:7]
    else:
        from_month, through_month = min(buckets, default=None), max(buckets, default=None)
    selected_months = sorted(ym for ym in buckets if from_month <= ym <= through_month)
    month_rows = [{'month': ym, **buckets[ym], 'total': _total(buckets[ym])} for ym in selected_months]
    totals = {key: sum(row[key] for row in month_rows) for key in _COUNT_KEYS}

    result = {
        'status': 'ok',
        'read_only': True,
        'timezone': 'local',
        'window': {'months': months, 'from': from_month, 'through': through_month},
        'months': month_rows,
        'totals': {'months': len(month_rows), **totals, 'total': _total(totals)},
        'omitted': {
            'undated': {**undated, 'total': sum(undated.values())},
            'missing_receipt_sources': missing_receipt_sources,
            'archived_threads': archived,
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
        day = _first_day(record, ('created', 'created_at', 'date', 'tarih'))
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
