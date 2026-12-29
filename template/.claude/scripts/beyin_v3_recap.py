"""Plain-language Turkish daily summary for `recap --human [--days N]`."""
from __future__ import annotations

from collections import Counter
from contextlib import suppress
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
MAX_SHOWN = 15

# Unicode Cc is the C0 and C1 ranges (including DEL). Override line breaks and tabs last.
_BIDI_CONTROLS = '\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069'
_DISPLAY = dict.fromkeys((*range(32), *range(127, 160), *map(ord, _BIDI_CONTROLS)), '?')
_DISPLAY.update(dict.fromkeys(map(ord, '\n\r\u2028\u2029\x85'), ' / '))
_DISPLAY[ord('\t')] = ' '

_TR_ASCII = str.maketrans({
    'ğ': 'g', 'Ğ': 'G', 'ü': 'u', 'Ü': 'U', 'ş': 's', 'Ş': 'S',
    'ı': 'i', 'İ': 'I', 'ö': 'o', 'Ö': 'O', 'ç': 'c', 'Ç': 'C',
    '—': '-', '–': '-', '“': '"', '”': '"', '’': "'",
})

# Text, compiled on first use: hooks import this module for its file checks only.
_NEXT_LINE = (
    r'(?i)^[ \t]*(?:[-*+][ \t]+(?:\[ \][ \t]+)?)?(?:\*\*)?'
    r'(?:next(?:[ \t]+steps?)?|(?:sonraki|s[ıi]radaki)(?:[ \t]+ad[ıi]m(?:lar)?)?)'
    r'(?:[ \t]*\([^\n]*?\))?[ \t]*(?::(?:\*\*)?|\*\*[ \t]*:)[ \t]*(.*?)[ \t]*$'
)
# Text below a label that is no step of it: a heading, table, quote, comment or another plain label (`Durum: …`).
_NOT_A_STEP = re.compile(r'[#|>]|<!--|[^\W\d_]+(?:[ \t]+[^\W\d_]+){0,2}[ \t]*:(?:[ \t]|$)')

# A list item at the margin that is not done and opens with neither a date nor a bold label.
_FINISHED_ITEM = r'\[[xX-]\](?:[ \t]|$)|~~|✅'  # [x](url) is a link, not a checked box
_PLAIN_ITEM = (r'[-*+][ \t]+(?!' + _FINISHED_ITEM + r'|[-*][ \t]|\*\*[^*\n]*(?::\*\*|\*\*[ \t]*:)'
               r'|\W*(?:\d{4}-\d\d-|\d\d?[./](?:(?:19|20)?\d\d(?!\d)|\d[./])|\d\d?[ \t]+[^\W\d]+[ \t]+\d{4}))'
               r'(?:\[ \][ \t]+)?(\S.*)')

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
    return text.translate(_DISPLAY).strip()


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
    """A Windows reparse attribute alone could be an ordinary OneDrive file."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))


def _safe_regular_file(path: Path, vault: Path, *, max_bytes: int = MAX_READ_BYTES) -> bool:
    """Reject links and junctions at every level, hard links and oversized files."""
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
    from beyin_v3_index import dir_key, exclusions, path_excluded, root_keys
    from beyin_v3_sync import raw_header_hides
    from beyin_v3_triage import _scan_allowed

    vault = Path(vault).resolve()
    keys, report = exclusions(state, vault) if state is not None else (frozenset(), None)
    rkeys = root_keys(report)
    if report and report.get('error'):
        with about(Path(state) / ('index-root.json' if str(report['error']).startswith('index-root.json') else 'index.json')):
            raise ValueError('Dizin gizlilik ayarları okunamadı.')

    def allowed(source, *, reference=False, broken=False):
        relative = Path(source)
        if not relative.parts or relative.is_absolute() or relative.drive:
            return False
        if any(part.startswith('.') for part in relative.parts) or sensitive_source(source):
            return False
        # A receipt can describe other withheld sources.
        if reference and dir_key(relative.parts[0]) == 'receipts':
            return False
        path = vault / relative
        if broken:  # only to name a note whose header cannot be read: no line of it may ask to stay private
            with suppress(OSError):
                return (_safe_regular_file(path, vault) and not path_excluded(source, keys, rkeys)
                        and not raw_header_hides(path.read_bytes(), trust=True))
            return False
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
    """Group receipts per session. Keep sessionless receipts separate."""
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
    """Read the indented list or single line beneath a standalone step label."""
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
        return items
    text = next((line.strip() for line in below if line.strip()), '')
    return [] if any(other.match(text) for other in (ITEM, CARD_FIELD, RULE, _NOT_A_STEP)) else [text]


def _thread_secret_filter(vault: Path, state: Path | None):
    """Mask secrets in Threads.md when secret_filter is on; invalid preferences fail closed."""
    try:
        from beyin_v3_preferences import read as read_preferences
        if not read_preferences(vault)['secret_filter']:
            return None
    except (ImportError, OSError, ValueError):
        pass  # invalid preferences fail closed
    from beyin_v3_secrets import redact
    target_state = state or vault
    return lambda value: redact(value, target_state, preserve_status=True)[0]


def _collect_thread_nexts(vault: Path, state: Path | None) -> tuple[list[dict], bool]:
    """Prefer Next, then the first open item, then the last plain one. Keep every item carried over by compact."""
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
            meta, body = parse(text)
        except Exception:
            return [], True
        if isinstance(meta, dict):
            from beyin_v3 import _untrusted, effective_visibility
            if effective_visibility(meta) not in ('public', 'internal') or _untrusted(meta):
                return [], False
        screen = _thread_secret_filter(vault, state)
        if screen is not None:
            text = text[:len(text) - len(body)] + screen(body)
    except (OSError, ValueError, UnicodeError):
        return [], True

    open_line = (
        r'(?i)[ \t]*(?:[-*+][ \t]+(?:\[ \][ \t]+)?)?(?:\*\*)?(?:A[çÇc][ıiI]k|Open)(?:[ \t]+(?:' + OPEN_WORDS + r')){0,2}'
        r'[ \t]*(?::(?:\*\*)?|\*\*[ \t]*:)[ \t]*(.*?)[ \t]*$')
    carried_title = OPEN_HEADING.lstrip('# ')

    def steps(pattern, body):
        lines = body.splitlines()
        for index, line in enumerate(lines):
            # Do not offer a discarded label again as the last plain bullet.
            if pattern == _PLAIN_ITEM and (re.match(_NEXT_LINE, line) or re.match(open_line, line)):
                continue
            match = re.match(pattern, line)
            if not match:
                continue
            step = match.group(1).strip()
            for step in [step] if step.strip('*') else _below_label(lines, index):
                step = plain_text(re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', r'\1', step).strip())
                step = re.sub(r'^\[ \][ \t]+', '', step)
                if re.match(_FINISHED_ITEM, step):
                    continue
                if step.casefold() not in _PLACEHOLDER_NEXT and not _placeholder(step):
                    yield step

    found = {}

    def add(topic, step, **kind):
        key = (_turkish_key(topic), _turkish_key(step))
        found.setdefault(key, {'topic': topic, 'next': step, **kind})

    try:
        for raw_title, body in _thread_topics(text):
            title = str(raw_title or '')
            topic = plain_text(re.sub(r'(?i)^(?:thread|konu):\s*', '', title).strip() or title.strip())
            if topic == carried_title:
                for step in steps(open_line, body):
                    add(topic, re.sub(_CARRIED_FROM, '', step) or step, carried=True)
                continue
            for pattern, kind in ((_NEXT_LINE, {}), (open_line, {'open': True})):
                step = next(steps(pattern, body), None)
                if step is not None:
                    add(topic, step, **kind)
                    break
            else:  # checkpoint writes a next step without a label, below the topic's earlier items
                for step in list(steps(_PLAIN_ITEM, body.partition('\n')[2]))[-1:]:
                    add(topic, step, last=True)
    except Exception:
        return list(found.values()), True
    return list(found.values()), False


def _parse_iso_day(raw) -> date | None:
    # fromisoformat alone would also read a week date (2026-W10-1).
    if isinstance(raw, str) and re.match(r'\d{4}-\d{2}-\d{2}', raw.strip()):
        with suppress(ValueError):
            return date.fromisoformat(raw.strip()[:10])


def _unreadable_day(raw) -> str | None:
    """Ignore empty dates, placeholders and words without a digit."""
    value = '' if raw is None else ' '.join(str(raw).split())
    if not re.search(r'\d', value) or value.startswith(('{{', '<%')) or _parse_iso_day(value) is not None:
        return None
    return plain_text(value[:40])


def _collect_tasks(store, db, local_today: date, allowed) -> tuple[list[dict], list[dict], bool]:
    """Split trusted open tasks by due date."""
    try:
        import beyin_v3
        from beyin_v3 import (CLOSED_TASK_STATUSES, RETIRED_STATUSES, _marker, _status_word, _trusted_record,
                              effective_visibility, iso_date_text)
        from beyin_v3_compact import DATE
        from beyin_v3_hygiene import fold
        from beyin_v3_index import turkish_order
        from beyin_v3_lint import is_moc
        from beyin_v3_triage import _heading_title, _unfenced_thread_lines
        superseded = store._superseded_ids()
        screen = store.task_screen()
        rows = db.execute('SELECT payload FROM records ORDER BY id').fetchall()
    except Exception:
        return [], [], True

    closed_statuses = CLOSED_TASK_STATUSES | RETIRED_STATUSES
    open_tasks, overdue_tasks = {}, {}
    incomplete = False
    is_form = getattr(beyin_v3, 'is_task_form', lambda record: False)  # an older core
    for (payload,) in rows:
        try:
            record = json.loads(payload)
        except (TypeError, ValueError):
            record = None
        if not isinstance(record, dict):
            incomplete = True
            continue
        if (record.get('id') in superseded or is_form(record) or not _trusted_record(record)
                or effective_visibility(record) not in ('public', 'internal')):
            continue

        source = str(record.get('source') or '')
        if not source or source in open_tasks or source in overdue_tasks:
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
        if status in closed_statuses:
            continue
        lines = body_text.splitlines()
        # An indented code example is not task metadata; triage reads it the same way.
        said = [match for line in _unfenced_thread_lines(lines)
                if (match := re.match(r'(?i) {0,3}\**(status|durum)\**:\**\s*(\S.*)', line))]
        if any(match[1].lower() == 'status' and _status_word({'status': match[2]}) in closed_statuses for match in said):
            continue
        # `Durum:` also opens a sentence or a section, and a reopened task may keep its old line.
        # The month of `(24 Aralık 2026)` is no second word.
        said = [re.findall(r'[^\W\d_]+', _marker(DATE.sub(' ', match[2]))) for match in said if match[1].lower() == 'durum']
        if _status_word(dict(record, kind='task')) in ('', 'open') and said and all(
                len(words) == 1 and words[0] in closed_statuses for words in said):
            continue

        title = str(record.get('title') or '').strip() or _heading_title(lines) or Path(source).stem
        try:  # an agent reads these lines too: a key in the title is masked as in context
            title = screen({'kind': 'task', 'title': title}).get('title') or Path(source).stem
        except (ValueError, OSError):  # secret-patterns.txt cannot be read
            title, incomplete = Path(source).stem, True
        # A task-update can clear the date with due_at: null while preserving a handwritten due.
        raw_due = record.get('due_at', record.get('due'))
        due_date = _parse_iso_day(iso_date_text(raw_due))
        task = {
            'title': plain_text(title),
            'source': plain_text(source),
            'due_date': due_date.isoformat() if due_date is not None else None,
        }
        if due_date is not None and due_date < local_today:
            overdue_tasks[source] = dict(task, days_overdue=(local_today - due_date).days, status=status)
            continue
        unreadable = None
        if due_date is None:
            unreadable = _unreadable_day(raw_due)
        open_tasks[source] = dict(task, due_today=due_date == local_today, status=status, due_unreadable=unreadable)

    def ordered(tasks):
        return sorted(tasks.values(), key=lambda item: (item['due_date'] is None, item['due_date'],
                                                        turkish_order(item['title'])))
    return ordered(open_tasks), ordered(overdue_tasks), incomplete


def _waiting_cards(vault: Path, state: Path | None) -> set[Path]:
    """Private Yakala cards contribute only to a count."""
    try:
        from beyin_v3_yakala_notice import _card_head, _card_head_status, find_inbox
        waiting = set()
        for path in (vault / find_inbox(vault, state)).glob('*.md'):
            with suppress(OSError):
                if _safe_regular_file(path, vault) and _card_head_status(_card_head(path)) == 'bekliyor':
                    waiting.add(path)
        return waiting
    except Exception:
        return set()


def _collect_inbox(vault: Path, state: Path | None, now_ts: float, allowed) -> dict:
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
    if not isinstance(sync_result, dict):
        return []
    from beyin_v3 import agent_sync_warnings
    visible, _held = agent_sync_warnings(sync_result.get('warnings'))
    kinds = {}
    for warning in visible:
        source = warning.get('source') if isinstance(warning, dict) else None
        if not isinstance(source, str) or not source.strip() or not (
                allowed(source) or allowed(source, broken=True)):
            continue
        kind = _classify_warning_kind(warning)
        if kind is not None:
            kinds.setdefault(plain_text(source), kind)
    return [{'source': source, 'kind': kind} for source, kind in kinds.items()]


def _collect_over_limit_files(vault: Path, state: Path | None, store, allowed,
                             *, max_projects: int = 50) -> tuple[list[dict], bool]:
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
    count = len(receipt_result.get('items') or [])

    return {
        'days': int(days),
        'date': local_today.isoformat(),
        'sessions': sessions,
        'write_evidence': evidence_counts(receipt_result),
        'total_receipts': int(receipt_result.get('total', count)),
        'shown_receipts': int(receipt_result.get('shown', count)),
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


def _listed(items: list, line, more: str) -> list[str]:
    lines = [line(item) for item in items[:MAX_SHOWN]]
    if len(items) > MAX_SHOWN:
        lines.append(more.format(len(items) - MAX_SHOWN))
    return lines


def _done_section(summary: dict) -> list[str]:
    days = summary['days']
    period = 'Bugün' if days == 1 else f'Son {days} günde'
    lines = [f'## {period} yapılanlar']
    if summary['write_evidence']:
        lines.append(evidence_sentence(summary['write_evidence']))
    if summary['sessions']:
        lines.append('Oturum özetleri ajanların kayıtlarına dayanır. Bağımsız olarak doğrulanmamıştır.')
        lines += [_format_session_line(session, multi_day=days > 1) for session in summary['sessions']]
    elif summary['partial']:
        lines.append('Kaynaklar eksik olduğu için oturum kayıtlarının tamamı kontrol edilemedi.')
    else:
        lines.append(f'{period} kaydedilmiş bir oturum özeti bulunmuyor.')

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
    carried = topics = 0
    for item in summary['thread_nexts']:
        if item.get('carried'):
            carried += 1
            if carried <= MAX_SHOWN:
                lines.append(_ensure_period(f'- Önceki oturumdan açık kalan iş: {item["next"]}'))
            continue
        topics += 1
        if topics <= MAX_SHOWN:  # like every other shown list, the rest is counted, not printed
            label = 'açık kalan iş' if item.get('open') else 'son madde' if item.get('last') else 'sıradaki adım'
            lines.append(_ensure_period(f'- Açık konu "{item["topic"]}" için {label}: {item["next"]}'))
    if topics > MAX_SHOWN:
        lines.append(f'- Ayrıca {topics - MAX_SHOWN} açık konu daha bulunuyor.')
    if carried > MAX_SHOWN:
        lines.append(f'- Önceki oturumlardan {carried - MAX_SHOWN} açık iş daha bulunuyor.')
    lines += _listed(summary['open_tasks'], _format_open_task_line,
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
    lines += _listed(unreadable,
                     lambda item: f'- "{item["source"]}" {_UNREADABLE_TR[item["kind"]]}',
                     '- Okunamayan {} not daha var; dosyaların biçimini kontrol edin.')
    lines += [_format_over_limit_line(item) for item in summary['over_limit_files']]
    lines += _listed(summary['overdue_tasks'],
                     lambda task: f'- "{task["title"]}" görevinin son tarihi {task["due_date"]} idi '
                                  f'({task["days_overdue"]} gün geçti); '
                                  'görevi tamamlayın ya da yeni bir son tarih belirleyin.',
                     '- Son tarihi geçmiş {} görev daha var; tarihlerini gözden geçirin.')
    lines += _listed([task for task in summary['open_tasks'] if task['due_unreadable']],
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
    summary = result['daily_summary']
    sections = (_done_section(summary), _pending_section(summary), _attention_section(summary))
    return '\n\n'.join('\n'.join(lines) for lines in sections)
