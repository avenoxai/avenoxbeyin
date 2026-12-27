"""Plain-language Turkish daily summary for `recap --human [--days N]`."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone
from itertools import takewhile
import json
import os
from pathlib import Path
import re
import stat
import sys
from textwrap import dedent
import time
import unicodedata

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

# Text, compiled on first use: hooks import this module for its file checks only.
_NEXT_LINE = (
    r'(?i)^[ \t]*(?:[-*+][ \t]+)?(?:\*\*)?'
    r'(?:next(?:[ \t]+step)?|sonraki(?:[ \t]+ad[ıi]m)?|s[ıi]radaki(?:[ \t]+ad[ıi]m)?)'
    r'(?:[ \t]*\([^\n]*?\))?[ \t]*(?::(?:\*\*)?|\*\*[ \t]*:)[ \t]*(.*?)[ \t]*$'
)
# Text below a label that is no step of it: a heading, table, quote, comment or another plain label (`Durum: …`).
_NOT_A_STEP = re.compile(r'[#|>]|<!--|[^\W\d_]+(?:[ \t]+[^\W\d_]+){0,2}[ \t]*:(?:[ \t]|$)')

_PLACEHOLDER_NEXT = frozenset({'', '-', '—', 'none', '(none)', 'yok', '(yok)', 'n/a', 'tbd'})

# The `(kart: …; arşiv: …)` source note companion-compact adds to an open item it carries.
_CARRIED_FROM = r'[ \t]*\(kart: (?:(?!\(kart: ).)*\)[ \t]*$'

_STATUS_TR = {
    'waiting': 'beklemede',
    'blocked': 'engelli',
    'inbox': 'henüz planlanmadı',
}

_UNREADABLE_TR = {
    'conflict_markers': 'dosyasında çözülmemiş birleştirme çakışması var; dosyayı açıp çakışma işaretlerini temizleyin.',
    'encoding': 'dosyası bozuk metin kodlaması nedeniyle okunamadı; dosyayı UTF-8 olarak yeniden kaydedin.',
    'frontmatter': 'notunun üst bilgi bölümü okunamadı; dosyayı açıp başındaki "---" alanını düzeltin.',
    'sync_copy': 'eşitleme çakışma kopyası; iki sürümü asıl notta birleştirin, sonra kopyayı kasanın dışına taşıyın.',
    'duplicate_id': 'notunun kimliği (id) başka bir notta da var; ikisi de aramaya girmiyor. '
                    'Fazla kopyayı silin ya da kopyanın kimliğini değiştirin.',
    'receipt_view': 'özet görünümünde elle yapılmış değişiklikler korundu; dosyayı kontrol edip gerekirse yenileyin.',
    'unreadable': 'notu okunamadı; dosyayı açıp biçimini ve içeriğini kontrol edin.',
}

_TR_CASE = str.maketrans({'I': 'ı', 'İ': 'i'})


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
        parts = path.relative_to(vault_root).parts
    except (OSError, ValueError):
        return False
    current, info = vault_root, None
    try:
        for part in parts:
            current = current / part
            info = os.lstat(current)
            if _is_link_or_reparse(info):
                return False
        return (info is not None and stat.S_ISREG(info.st_mode) and info.st_nlink <= 1
                and info.st_size <= max_bytes and path.resolve().is_relative_to(vault_root))
    except OSError:
        return False


def _ensure_period(sentence: str) -> str:
    return sentence if sentence[-1] in '.!?' else sentence + '.'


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
    return dict(Counter(status for item in receipts.get('items', []) if (status := item.get('write_evidence'))))


def evidence_sentence(counts):
    labels = [('verified', 'yazımı gözlendi'), ('partial', 'kısmen gözlendi'),
              ('claim_only', 'yalnızca beyan'), ('external', 'kasa dışı iş'), ('unknown', 'kanıt durumu bilinmiyor')]
    return 'Gösterilen iş kayıtlarında kaynak değişikliği: ' + ', '.join(
        f'{counts[status]} {label}' for status, label in labels if counts.get(status)) + '.'


def _group_receipt_sessions(receipt_result: dict) -> list[dict]:
    """Group receipt items by session (one entry per session; sessionless receipts stay distinct)."""
    groups = {}
    for item in receipt_result.get('items') or []:
        session_id = item.get('session')
        key = (item.get('day'), item.get('client'), session_id) if session_id else (None, item.get('source', ''))
        groups.setdefault(key, []).append(item)

    def cleaned(values):
        """The texts that are not empty, each once, in their first order."""
        return list(dict.fromkeys(text for value in values if (text := plain_text(value))))

    sessions = []
    for newest_first in groups.values():
        latest, items = newest_first[0], newest_first[::-1]
        summaries = cleaned(item.get('summary', '') for item in items if not item.get('summary_withheld'))
        withheld_count = sum(bool(item.get('summary_withheld')) for item in items)
        withheld_refs = [item.get('refs_withheld') or {} for item in items]
        sessions.append({
            'day': plain_text(latest.get('day') or str(latest.get('created_at', ''))[:10]),
            'summaries': summaries,
            'all_withheld': bool(withheld_count and not summaries),
            'withheld_count': withheld_count,
            'refs': cleaned(ref for item in items for ref in item.get('refs') or []),
            'links_count': len(cleaned(link for item in items for link in item.get('links') or [])),
            'private_refs': sum(int(refs.get('private') or 0) for refs in withheld_refs),
            'missing_refs': sum(int(refs.get('missing') or 0) for refs in withheld_refs),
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

    open_line = (
        r'(?i)[ \t]*(?:[-*+][ \t]+)?(?:\*\*)?(?:A[çÇc][ıiI]k|Open)(?:[ \t]+(?:' + OPEN_WORDS + r')){0,2}'
        r'[ \t]*(?::(?:\*\*)?|\*\*[ \t]*:)[ \t]*(.*?)[ \t]*$')
    carried_title = OPEN_HEADING.lstrip('# ')

    def steps(pattern, body):
        lines = body.splitlines()
        for index, line in enumerate(lines):
            match = re.match(pattern, line)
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
                    add(topic, re.sub(_CARRIED_FROM, '', step) or step, carried=True)
                continue
            for pattern, kind in ((_NEXT_LINE, {}), (open_line, {'open': True})):
                step = next(steps(pattern, body), None)
                if step is not None:
                    add(topic, step, **kind)
                    break
    except Exception:
        return found, True
    return found, False


def _parse_iso_day(raw) -> date | None:
    # fromisoformat alone would also read a week date (2026-W10-1).
    if not isinstance(raw, str) or not re.match(r'\d{4}-\d{2}-\d{2}', raw.strip()):
        return None
    try:
        return date.fromisoformat(raw.strip()[:10])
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
        superseded = store._superseded_ids()
        rows = db.execute('SELECT payload FROM records ORDER BY id').fetchall()
    except Exception:
        return [], [], True

    closed_statuses = CLOSED_TASK_STATUSES | RETIRED_STATUSES
    open_tasks = []
    overdue_tasks = []
    seen_sources = set()
    incomplete = False
    for (payload,) in rows:
        try:
            record = json.loads(payload)
        except (TypeError, ValueError):
            record = None
        if not isinstance(record, dict):
            incomplete = True
            continue
        if (record.get('id') in superseded or not _trusted_record(record)
                or effective_visibility(record) not in ('public', 'internal')):
            continue

        source = str(record.get('source') or '')
        if not source or source in seen_sources:
            continue
        parts = Path(source).parts[:-1]
        top_folder = fold(parts[0]) if parts else ''
        is_task = record.get('kind') == 'task'
        if not (is_task or 'task' in top_folder or 'gorev' in top_folder) or not allowed(source):
            continue

        status = _status_word(record) or 'active'
        body_text = str(record.get('text') or '')
        if not is_task and is_moc(source, body_text):
            continue
        if status not in closed_statuses:
            for line in _unfenced_thread_lines(body_text.splitlines()):
                if re.match(r'^(?: {4}| {0,3}\t)', line):
                    continue  # an indented code example is not task metadata; triage reads it the same way
                match = re.match(r'(?i)^status:\s*(\S.*)', line.strip())
                if match and _status_word({'status': match.group(1)}) in closed_statuses:
                    status = _status_word({'status': match.group(1)})
                    break
        if status in closed_statuses:
            continue

        seen_sources.add(source)
        title = (str(record.get('title') or '').strip() or _heading_title(body_text.splitlines())
                 or Path(source).stem)
        # The index holds `due_at` as ISO text; a day-first `due: 24.12.2026` is read here.
        due_date = _parse_iso_day(record.get('due_at')) or _parse_iso_day(iso_date_text(record.get('due')))
        task = {
            'title': plain_text(title),
            'source': plain_text(source),
            'due_date': due_date.isoformat() if due_date is not None else None,
        }
        if due_date is not None and due_date < local_today:
            overdue_tasks.append(dict(task, days_overdue=(local_today - due_date).days, status=status))
            continue
        unreadable = None
        if due_date is None:
            unreadable = _unreadable_day(record.get('due_at')) or _unreadable_day(record.get('due'))
        open_tasks.append(dict(task, due_today=due_date == local_today, status=status, due_unreadable=unreadable))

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

    folders = [{'folder': plain_text(row['folder']), 'notes': row['notes'], 'oldest_days': row['oldest_days']}
               for row in report['folders'] if row['notes']]
    return {'count': report['count'], 'folders': folders,
            'scan_error': report.get('status') in ('unavailable', 'partial'), **waiting}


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
    kinds = {}
    for warning in visible:
        source = warning.get('source') if isinstance(warning, dict) else None
        if not isinstance(source, str) or not source.strip() or not allowed(source):
            continue
        kind = _classify_warning_kind(warning)
        if kind is not None:
            kinds.setdefault(plain_text(source), kind)
    return [{'source': source, 'kind': kind} for source, kind in kinds.items()]


def _collect_over_limit_files(vault: Path, state: Path | None, store, allowed,
                             *, max_projects: int = 50) -> tuple[list[dict], bool]:
    """Collect over-limit companion files and clipped Kurallar.md files fail-open."""
    items = {}
    incomplete = False
    directory = None

    def add(source, label, chars, limit, kind):
        if allowed(source):
            label = plain_text(label)
            items.setdefault(label, {'path': label, 'chars': int(chars or 0), 'limit': int(limit or 0), 'kind': kind})

    try:
        import beyin_v3_companion as companion
        report = companion.hygiene(vault, state, include_projects=True)
        incomplete = report.get('status') == 'ambiguous_directory'
        directory = report.get('directory')
        for place in [report, *(report.get('projects') or [])]:
            for name, entry in place['files'].items():
                if entry.get('over_limit'):
                    source = (Path(place['directory']) / name).as_posix()
                    add(source, name if place is report else source, entry['chars'], entry['limit'], 'companion')
    except Exception:
        incomplete = True

    # Check clipped Kurallar.md / project Kurallar.md (same measurement as doctor).
    try:
        import beyin_v3_companion as companion
        import beyin_v3_preferences as preferences
        prefs = preferences.read(vault) if state is not None and store is not None else {'context_mode': 'off'}
        if prefs.get('context_mode') != 'off':
            budget = companion.client_budget(
                'claude', companion.opening_budget(state, prefs.get('context_chars', 8000), vault, 'claude')
            )
            rules = companion.rules_opening(store, budget)
            if rules and rules.get('clipped') and not rules.get('stale') and directory:
                add((Path(directory) / 'Kurallar.md').as_posix(), rules.get('source') or 'Kurallar.md',
                    rules.get('chars'), rules.get('share') or budget, 'rules')
            measured = {}
            for rules in companion.project_rules_opening(store, budget, max_projects=max_projects, report=measured):
                if rules.get('clipped') and not rules.get('stale'):
                    add(rules['source'], rules['source'], rules.get('chars'), rules.get('share') or budget, 'rules')
            # Project rule files past the cap were not measured: no false clean result.
            incomplete = incomplete or measured.get('checked', 0) < measured.get('total', 0)
    except Exception:
        incomplete = True

    return list(items.values()), incomplete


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
    if session['all_withheld']:
        summary_text = 'Kaynakları doğrulanamayan oturum özeti gizlendi'
    else:
        summary_text = '; '.join(session['summaries'])
        if session['withheld_count']:
            summary_text += '; ayrıca bir kayıt gizlendi'

    evidence_parts = []
    refs = session['refs']
    if refs:
        shown = ', '.join(refs[:3])
        if len(refs) > 3:
            shown += f' ve {len(refs) - 3} kaynak daha'
        evidence_parts.append(f'dayanak: {shown}')
    for key, label in (('missing_refs', 'kaynak dosyası bulunamıyor'), ('private_refs', 'özel kaynak gizlendi'),
                       ('links_count', 'dış bağlantı')):
        if session[key]:
            evidence_parts.append(f'{session[key]} {label}')
    evidence_text = '; '.join(evidence_parts) or 'ek kaynak bağlantısı belirtilmedi'

    prefix = f"{session['day']} tarihinde: " if multi_day and session['day'] else ''
    body = f'{prefix}{summary_text}'
    if body and body[-1] in '.!?':
        return f'- {body} ({evidence_text[0].upper()}{evidence_text[1:]}.)'
    return f'- {body} ({evidence_text}).'


def _format_over_limit_line(item: dict) -> str:
    size = f"({item['chars']} karakter, sınır {item['limit']} karakter)"
    if item['kind'] == 'rules':
        return (f'- "{item["path"]}" kural dosyası açılış sınırını aşıyor {size}; '
                'uzun açıklamaları ayrı bir nota taşıyıp kuralları kısaltın.')
    return (f'- "{item["path"]}" dosyası önerilen uzunluğu aşıyor {size}; '
            'eski kayıtları silmeden arşive taşımak için ajanınızdan dosyayı sıkıştırmasını isteyin.')


def _format_open_task_line(task: dict) -> str:
    status = _STATUS_TR.get(task['status'])
    due = 'bugün' if task['due_today'] else task['due_date']
    return (f'- Açık görev: "{task["title"]}"' + (f' ({status})' if status else '')
            + (f' (son tarih: {due})' if due else '') + '.')


def _listed(items: list, limit: int, line, more: str) -> list[str]:
    """One line for each of the first `limit` items; `more` tells how many are left out."""
    lines = [line(item) for item in items[:limit]]
    return [*lines, more.format(len(items) - limit)] if len(items) > limit else lines


def _done_section(summary: dict) -> list[str]:
    days = summary['days']
    lines = ['## Bugün yapılanlar' if days == 1 else f'## Son {days} günde yapılanlar']
    if summary['write_evidence']:
        lines.append(evidence_sentence(summary['write_evidence']))
    if summary['sessions']:
        lines.append('Oturum özetleri ajanların kayıtlarına dayanır. Bağımsız olarak doğrulanmamıştır.')
        lines += [_format_session_line(session, multi_day=days > 1) for session in summary['sessions']]
    elif summary['partial']:
        lines.append('Kaynaklar eksik olduğu için oturum kayıtlarının tamamı kontrol edilemedi.')
    else:
        lines.append(('Bugün' if days == 1 else f'Son {days} günde') + ' kaydedilmiş bir oturum özeti bulunmuyor.')

    shown, total = summary['shown_receipts'], summary['total_receipts']
    if summary['truncated_receipts']:
        lines.append(f'En güncel {shown} kayıt gösterildi; toplam {total} kayıttan {total - shown} kayıt daha bulunuyor.')
    if summary['undated_omitted']:
        lines.append(f"Tarihi okunamayan {summary['undated_omitted']} eski kayıt bu özete dahil edilmedi.")
    if summary['missing_source_omitted']:
        lines.append(f"Dosyası artık bulunmayan {summary['missing_source_omitted']} eski kayıt bu listede yer almadı.")
    return lines


def _pending_section(summary: dict) -> list[str]:
    lines = ['## Bekleyenler']
    carried = 0
    for item in summary['thread_nexts']:
        if item.get('carried'):
            carried += 1
            if carried <= MAX_CARRIED_SHOWN:
                lines.append(_ensure_period(f'- Önceki oturumdan açık kalan iş: {item["next"]}'))
            continue
        label = 'açık kalan iş' if item.get('open') else 'sıradaki adım'
        lines.append(_ensure_period(f'- Açık konu "{item["topic"]}" için {label}: {item["next"]}'))
    if carried > MAX_CARRIED_SHOWN:
        lines.append(f'- Önceki oturumlardan {carried - MAX_CARRIED_SHOWN} açık iş daha bulunuyor.')
    lines += _listed(summary['open_tasks'], MAX_OPEN_TASKS_SHOWN, _format_open_task_line,
                     '- Ayrıca {} açık görev daha bulunuyor.')

    inbox = summary['inbox']
    count, folders = inbox['count'], inbox['folders']
    if len(folders) == 1:
        oldest = folders[0]['oldest_days']
        age = f' (en eskisi {oldest} gün önce eklendi)' if oldest else ''
        lines.append(f'- Gelen kutusunda ({folders[0]["folder"]}) işlenmeyi bekleyen {count} not var{age}.')
    elif folders:
        parts = ', '.join(f'{row["folder"]}: {row["notes"]} not' for row in folders[:5])
        lines.append(f'- Gelen kutusunda toplam {count} işlenmemiş not bekliyor ({parts}).')
    if inbox.get('waiting_cards'):
        lines.append(f"- Yakaladığınız {inbox['waiting_cards']} kaynak işlenmeyi bekliyor; "
                     'ajanınıza "yakalananları işle" deyin.')

    if summary['threads_unavailable']:
        lines.append('Açık konular kontrol edilemedi.')
    if summary['tasks_unavailable']:
        lines.append('Görevlerin tamamı kontrol edilemedi.')
    if inbox['scan_error']:
        lines.append('Gelen kutusunun tamamı kontrol edilemedi.')
    if summary['partial']:
        lines.append('Bazı kaynaklar okunamadığı için bekleyen işler eksik olabilir.')
    if len(lines) == 1:
        lines.append('Bekleyen başka bir konu, görev ya da gelen kutusu notu görünmüyor; geciken görevler aşağıda listelendi.'
                     if summary['overdue_tasks'] else
                     'Şu an bekleyen bir açık konu, görev ya da gelen kutusu notu görünmüyor.')
    return lines


def _attention_section(summary: dict) -> list[str]:
    lines = ['## Sizden beklenen']
    unreadable = summary['unreadable_notes']
    lines += _listed(unreadable, MAX_UNREADABLE_SHOWN,
                     lambda item: f'- "{item["source"]}" {_UNREADABLE_TR[item["kind"]]}',
                     '- Okunamayan {} not daha var; dosyaların biçimini kontrol edin.')
    lines += [_format_over_limit_line(item) for item in summary['over_limit_files']]
    lines += _listed(summary['overdue_tasks'], MAX_OVERDUE_TASKS_SHOWN,
                     lambda task: f'- "{task["title"]}" görevinin son tarihi {task["due_date"]} idi '
                                  f'({task["days_overdue"]} gün geçti); '
                                  'görevi tamamlayın ya da yeni bir son tarih belirleyin.',
                     '- Son tarihi geçmiş {} görev daha var; tarihlerini gözden geçirin.')
    lines += _listed([task for task in summary['open_tasks'] if task['due_unreadable']], MAX_OVERDUE_TASKS_SHOWN,
                     lambda task: f'- "{task["title"]}" görevinin son tarihi okunamıyor ({task["due_unreadable"]}); '
                                  'yıl-ay-gün biçiminde yazın, örneğin 2026-12-31.',
                     '- Son tarihi okunamayan {} görev daha var.')

    if summary['inbox']['scan_error']:
        lines.append('- Gelen kutusu klasörlerinden biri okunamadı; klasör izinlerini kontrol edip özeti yeniden çalıştırın.')
    if summary['partial'] and not unreadable:
        lines.append('Bazı kaynaklar okunamadı. Özet eksik olabilir.')
    if summary['limits_unavailable']:
        lines.append('Dosya uzunluklarının tamamı kontrol edilemedi.')
    if summary['tasks_unavailable']:
        lines.append('Geciken görevlerin tamamı kontrol edilemedi.')
    if len(lines) == 1:
        lines.append('Şu an müdahale etmeniz gereken bir sorun görünmüyor.')
    return lines


def format_human(result: dict) -> str:
    """Render the plain-language Turkish daily summary with three clear headings."""
    summary = result['daily_summary']
    sections = (_done_section(summary), _pending_section(summary), _attention_section(summary))
    return '\n\n'.join('\n'.join(lines) for lines in sections)
