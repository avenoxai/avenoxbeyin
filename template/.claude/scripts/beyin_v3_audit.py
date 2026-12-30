"""Advisory memory auditor: evaluates notes for near-duplicates, staleness, and status contradictions.

Deterministic and strictly read-only: it only advises, never changes a note, and leaves private and
untrusted notes out.
"""
from __future__ import annotations

from datetime import datetime, timezone
import functools
import heapq
from itertools import count
import os
from pathlib import Path
import re
import sqlite3
import stat
from types import SimpleNamespace

# No local fallback: a weaker copy of the kasa-word list would silently widen what the
# report may print. The runtime modules always ship next to this file.
from beyin_v3 import (
    MemoryStore,
    _tokens,
    _status_value,
    _status_word,
    _trusted_record,
    _link_keys,
    _scope_key,
    RECENCY_ALIASES,
    RETIRED_STATUSES,
    iso_date_text,
    inside_nested_checkout,
    resolve_supersedes,
    STOPWORDS,
    _strict_terms,
    sensitive_source,
    sensitive_excluded,
    sensitive_fold as fold,
)
from beyin_v3_lint import is_moc
from beyin_v3_sync import _hash, parse as _parse_note
from beyin_v3_triage import _heading_title
try:
    from beyin_v3_sync import _captured_files
except ImportError:  # an older one beside this file (interrupted update, rollback)
    def _captured_files(directory): return False


_WORD_RE = re.compile(r'\w+', re.UNICODE)


# Status antonym pairs for contradiction detection (Turkish & English)
STATUS_ANTIPAIRS = [
    # Dogrulanmis / Dogrulanmamis (Verification state)
    (
        {"dogrulandi", "dogrulanmis", "verified", "passed", "kanitlandi", "onaylandi", "gecerli"},
        {"dogrulanmadi", "dogrulanmamis", "unverified", "failed", "kanitlanmadi", "reddedildi", "gecersiz"},
    ),
    # Calisiyor / Calismiyor (Operational state). "acik", "kapali", "canli" and "devam" stay out: they name
    # no state in most Turkish prose ("acik kaynak", "canli yayin", "devam etti").
    (
        {"calisiyor", "working", "aktif", "active"},
        {"calismiyor", "broken", "pasif", "inactive", "calismadi"},
    ),
    # Cozuldu / Cozulmedi (Completion state)
    (
        {"cozuldu", "tamamlandi", "bitti", "resolved", "completed", "done"},
        {"cozulmedi", "bekliyor", "unresolved", "pending"},
    ),
]


def _stems(words):
    """Notes are compared as stems ("doğrulandı" -> "dogruland"), so the table is stemmed the
    same way; each stem keeps its table spelling for the report."""
    table = {}
    for word in sorted(words):
        stems = _tokens(word)
        if len(stems) == 1:
            table.setdefault(next(iter(stems)), word)
    return table


_STATUS_STEMS = [(_stems(positive), _stems(negative)) for positive, negative in STATUS_ANTIPAIRS]

_ARCHIVE_TEMPLATE_DIRS = {'templates', 'sablon', 'sablonlar', 'archive', 'archives', 'arsiv', 'arsivler'}
SYSTEM_EXCLUDED_DIRS = _ARCHIVE_TEMPLATE_DIRS | {
    '.obsidian', '.git', '.claude', '.agents', '.kiro', 'node_modules', '.venv', 'venv', '__pycache__',
    'raw', 'receipts', 'daily'
}
# The official template numbers and decorates its folders: "📦 900-Archive", "📋 Templates".
_LEADING_NON_LETTERS = re.compile(r'^[\W\d_]+')

# A larger note is never read into the report.
NOTE_READ_MAX_BYTES = 32 * 1024 * 1024

SYSTEM_EXCLUDED_FILES = {
    'claude.md', 'agents.md', 'readme.md', 'core.md', 'soul.md', 'kurallar.md', 'last-session.md',
    'threads.md', 'journal.md', 'beyin.py'
}


def _scan_error(_error):
    """An incomplete explicit audit is not a healthy report; never expose raw file errors."""
    raise OSError('audit source scan failed') from None


def _is_link_info(info) -> bool:
    """A symlink, or on Windows any name-surrogate reparse point (junction); cloud placeholders are not links."""
    return stat.S_ISLNK(info.st_mode) or bool((getattr(info, 'st_reparse_tag', 0) or 0) & 0x20000000)


def _is_link(path: Path) -> bool:
    try:
        return _is_link_info(os.lstat(path))
    except OSError:
        return False


def _auditable(path: Path, rel_path: str) -> tuple[dict, str] | None:
    """(metadata, body) when a note may appear in the report, else None.

    The context boundary, not a looser copy of it: no symlink (the folder check would name
    one file and the read would open another), no kasa-class folder, no copy of a captured
    file (it is as private as its card), frontmatter the engine can parse, visibility public
    or internal (missing means internal) and a trusted record.
    """
    if (_is_link(path) or sensitive_source(rel_path)
            or any(_captured_files(parent) or _is_link(parent) for parent in path.parents[:rel_path.count('/')])):
        return None
    try:
        info = os.lstat(path)
        # Only a regular file is a note, as for sync and lint: opening a named pipe, device
        # or socket with a .md name would block the scan, so it is skipped like a non-note.
        if _is_link_info(info) or not stat.S_ISREG(info.st_mode) or info.st_size > NOTE_READ_MAX_BYTES:
            return None
        text = path.read_bytes().decode('utf-8-sig')  # sync refuses a note in another encoding
        meta, body = _parse_note(text.replace('\r\n', '\n').replace('\r', '\n'))
    except OSError as exc:
        _scan_error(exc)
    except ValueError:
        return None
    body = body.strip()
    if meta.get('visibility', 'internal') not in ('public', 'internal') or not _trusted_record(meta):
        return None
    if meta.get('kind') == 'receipt' or meta.get('generated') is True or _status_word(meta) in RETIRED_STATUSES:
        return None
    if is_moc(rel_path, body):
        return None  # a map of a folder: two of them share their form, and each repeats the titles it lists
    if MemoryStore._homepage_dependent([dict(meta, text=body)]):
        # A workspace homepage repeats values of other notes: no duplicate of them, and a source
        # that has turned private since would show through it.
        return None
    return meta, body


def _link_keys_from_body(body: str, rel_path: str) -> tuple[tuple[bool, str], ...]:
    """(is_wikilink, folded vault key) for each link in the note body outside code.

    Keys are NFC + casefold, so an NFD (macOS/iCloud) file name still matches the link a person typed.
    """
    keys = []
    for raw, key in _link_keys({'text': body, 'source': rel_path}):
        folded = _scope_key(key).removesuffix('.md')
        if folded:
            keys.append((raw.startswith('[['), folded))
    return tuple(dict.fromkeys(keys))


def _resolve_links(pool: list[dict]) -> None:
    """Set each candidate's `linked` to the vault paths of the other candidates it links to.

    A Markdown link names a vault path and matches only that path. A wikilink matches a whole
    vault path, else the one note whose path ends with it ([[note]], [[folder/note]]); a name
    two notes share links neither, so an ambiguous link never silences an unrelated pair.
    """
    by_path, by_name = {}, {}
    for c in pool:
        key = _scope_key(c['path']).removesuffix('.md')
        by_path[key] = c['path']
        by_name.setdefault(key.rsplit('/', 1)[-1], []).append((key, c['path']))
    for c in pool:
        linked = set()
        for is_wiki, key in c.get('link_keys', ()):
            target = by_path.get(key)
            if target is None and is_wiki:
                matches = [path for folded, path in by_name.get(key.rsplit('/', 1)[-1], ())
                           if folded.endswith('/' + key)]
                if len(matches) == 1:
                    target = matches[0]
            if target is not None and target != c['path']:
                linked.add(target)
        c['linked'] = frozenset(linked)


def _notes_linked(a: dict, b: dict) -> bool:
    """True when either note links to the other (one direction is enough: a summary names its detail)."""
    return b['path'] in a.get('linked', ()) or a['path'] in b.get('linked', ())


# _evaluate_pair's answers for overlaps it would report but silences with an explicit report count.
_LINKED_PAIR = object()
_TEMPLATE_PAIR = object()

_MIN_SHARED_TEMPLATE_SLOTS = 3
# Notes whose shared words are counted together.
_BLOCK = 4096
_FENCE_OPEN_RE = re.compile(r'^[ \t]{0,3}(`{3,}|~{3,})([^\r\n]*)$')
_HEADING_RE = re.compile(r'^[ \t]{0,3}#{1,6}[ \t]+(.+)$')
_FIELD_RE = re.compile(
    r'^[ \t]*(?:[-*+][ \t]+)?'
    r'(?:\*{1,2}|_{1,2})?'
    r'([^:\[\]{}`*<>#\r\n]{1,60}?)'
    r'(?:(?:\*{1,2}|_{1,2})?[ \t]*:{1,2}|:{1,2}(?:\*{1,2}|_{1,2})?)'
    r'(?:[ \t]+(.*)|[ \t]*)$'
)


def _norm_slot(text: str) -> str:
    """Fold a heading or field label so case, emphasis, accents and extra spaces match."""
    cleaned = re.sub(r'[*`]+', '', text).strip('_ \t')
    return ' '.join(fold(cleaned).split())


def _extract_template_structure(body: str, explicit_title: str, title_tokens: set[str]) -> dict | None:
    """Split a structured card into template slots (short headings, field labels) and value tokens.

    Fenced code stays inside the values, so a YAML snippet is never taken for template scaffold. None
    when the note has fewer than _MIN_SHARED_TEMPLATE_SLOTS slots: plain prose costs no extra tokens.
    """
    headings, fields = set(), set()
    values = []
    fence = None
    for line in body.splitlines():
        mark = _FENCE_OPEN_RE.match(line)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip(' \t'):
                fence = None
        elif mark and (mark[1][0] == '~' or '`' not in mark[2]):
            fence = mark[1]
        elif heading := _HEADING_RE.match(line):
            key = _norm_slot(re.sub(r'[ \t]+#+$', '', heading[1].rstrip()).strip())
            if len(key) <= 80 and len(key.split()) <= 8 and any(c.isalpha() for c in key):
                headings.add(key)
                continue
        elif ':' in line[:96] and (field := _FIELD_RE.match(line)) and '__' not in field[1]:
            key = _norm_slot(field[1])
            if len(key) <= 60 and len(key.split()) <= 6 and any(c.isalpha() for c in key):
                fields.add(key)
                if value := (field[2] or '').strip():
                    values.append(value)
                continue
        values.append(line)

    if len(headings) + len(fields) < _MIN_SHARED_TEMPLATE_SLOTS:
        return None
    return {
        'headings': frozenset(headings),
        'fields': frozenset(fields),
        'value_tokens': frozenset(_terms('\n'.join(values))),
        'norm_title': _norm_slot(explicit_title) if explicit_title else '',
        'title_tokens': frozenset(title_tokens) if explicit_title else frozenset(),
    }


def _terms(text):
    return _strict_terms(_tokens(text) - STOPWORDS)


@functools.lru_cache(maxsize=4096)
def _slot_terms(slot):
    """Terms of one folded heading or field label; labels repeat across every card of a template."""
    return frozenset(_terms(slot))


def _template_only_overlap(a: dict, b: dict, threshold: float) -> bool:
    """True when two structured notes only crossed the overlap gate via shared template scaffold.

    Only cards whose titles name different records can go quiet. When every word of one title is in
    the other's ("North Bakery Ltd", "North Bakery Ltd 2"), they are revisions of one record and report.
    The rest pass the overlap gate again without the shared headings and field labels; two empty
    templates report as well.
    """
    left, right = a.get('template'), b.get('template')
    if not left or not right:
        return False
    titles_a = left.get('record_words', frozenset())
    titles_b = right.get('record_words', frozenset())
    if titles_a <= titles_b or titles_b <= titles_a:
        return False
    headings = left['headings'] & right['headings']
    fields = left['fields'] & right['fields']
    if len(headings) + len(fields) < _MIN_SHARED_TEMPLATE_SLOTS:
        return False

    def content(card):
        tokens = set(card['value_tokens'])
        if card['norm_title'] and card['norm_title'] not in headings:
            tokens.update(card['title_tokens'])
        for slot in (card['headings'] - headings) | (card['fields'] - fields):
            tokens.update(_slot_terms(slot))
        return tokens

    one, two = content(left), content(right)
    smaller = min(len(one), len(two))
    return smaller > 0 and len(one & two) / smaller < threshold


def _capture_url(meta: dict) -> str | None:
    """The page a Yakala card records, or None. The page's own text stays outside the card, in .ham."""
    if fold(str(meta.get('tur') or '')) != 'yakala':
        return None
    from beyin_v3_yakala import canonical  # as capture compares them: http, www or youtu.be is the same page
    # A shared link gets another ?igsh= or ?utm_ each time: such a pair keeps the ordinary rule.
    return canonical(str(meta.get('url') or '').strip()).partition('?')[0] or None


def _screen(vault, state):
    return MemoryStore.task_screen(SimpleNamespace(vault_root=vault, state_dir=state or vault))


def _candidate(path: Path, rel_path: str, meta: dict, body: str, screen=list) -> dict:
    # Before the text falls apart into terms: a piece of a key is no longer recognized.
    explicit_title, body = screen([str(meta.get('title') or '').strip(), body])
    if not explicit_title:
        explicit_title = _heading_title(body.splitlines(), level=1)
    title = explicit_title or path.stem
    created_ts = next((stamp for key in ('created', 'created_at', 'date', 'tarih')
                       if (stamp := parse_date_to_timestamp(meta.get(key))) is not None), None)
    # The core's recency keys: Obsidian templates date a change as `updated`, not `updated_at`.
    updated_ts = next((stamp for key in ('updated_at', *RECENCY_ALIASES, 'modified_at')
                       if (stamp := parse_date_to_timestamp(meta.get(key))) is not None), None)
    if updated_ts is None:
        # Sync and checkout can rewrite mtime; only a note's own dates establish chronology.
        updated_ts = created_ts if created_ts is not None else 0.0
    if created_ts is None:
        created_ts = updated_ts
    body_tokens = _terms(body)
    title_tokens = _terms(title)
    supersedes = meta.get('supersedes', [])
    if isinstance(supersedes, str):
        supersedes = [supersedes]
    elif not isinstance(supersedes, list):
        supersedes = []
    note_id = meta.get('id')
    # `durum` stands in for a missing status, as the core reads it.
    status_tokens = _tokens(str(_status_value(meta) or '').lower().strip())
    template = _extract_template_structure(body, explicit_title, title_tokens)
    if template is not None:
        template['record_words'] = frozenset(re.findall(r'[^\W_]+', fold(title)))
    return {
        # The id sync gives the record, so `supersedes: [<id>]` from note-create resolves here too.
        'id': note_id if isinstance(note_id, str) and note_id else 'md-' + _hash(rel_path)[:24],
        'path': rel_path,
        'title': title,
        'tokens': body_tokens | title_tokens,
        'template': template,
        'capture_url': _capture_url(meta),
        'status_sides': _status_sides(status_tokens),
        'all_sides': _status_sides(body_tokens | title_tokens | status_tokens),
        'created_ts': created_ts,
        'updated_ts': updated_ts,
        'words_count': sum(1 for _ in _WORD_RE.finditer(body)),
        'supersedes': [str(s).strip() for s in supersedes if s],
        'link_keys': _link_keys_from_body(body, rel_path),
    }


def parse_date_to_timestamp(val: str | None) -> float | None:
    """Compare whole ISO dates/timestamps; timezone-free values retain the UTC default."""
    # The offset may be basic (+0300), as `date +%FT%T%z` and Templater's ZZ write it.
    if not isinstance(val, str):
        return None
    val_str = iso_date_text(val) or ''  # 20.12.2026 too, as sync reads it
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}'
                        r'(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?)?', val_str):
        return None
    try:
        dt = datetime.fromisoformat(val_str.replace('Z', '+00:00'))
        return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()
    except (ValueError, OverflowError):
        return None


def _index_excluded_predicate(state: Path | None, vault: Path):
    if state is not None:
        try:
            from beyin_v3_index import dir_key, exclusions, root_keys
            keys, report = exclusions(state, vault)
            rkeys = root_keys(report)
            return lambda name, at_root=False: dir_key(name) in keys or (at_root and dir_key(name) in rkeys)
        except Exception:
            pass  # a damaged list never stops the report
    return lambda name, at_root=False: False


def scan_audit_candidates(vault: Path, state: Path | None = None) -> list[dict]:
    """Scan eligible notes; an unreadable file or folder is an error, not a shorter list."""
    from beyin_v3_source_paths import stamped_copy
    vault = Path(vault).resolve()
    candidates = []
    is_index_excluded = _index_excluded_predicate(state, vault)
    screen = _screen(vault, state)

    for root_str, dirs, files in os.walk(vault, onerror=_scan_error):
        root_path = Path(root_str)
        at_root = root_path == vault
        dirs[:] = [d for d in dirs
                   if not (d.startswith('.') or fold(d) in SYSTEM_EXCLUDED_DIRS
                           or _LEADING_NON_LETTERS.sub('', fold(d)) in _ARCHIVE_TEMPLATE_DIRS
                           or sensitive_excluded(d) or is_index_excluded(d, at_root=at_root)
                           or _is_link(root_path / d)
                           or os.path.lexists(root_path / d / '.git'))]  # a checkout, left out as sync does

        for f in files:
            # A hidden .note is skipped like the cap scan skips it.
            if not f.lower().endswith('.md') or f.startswith('.'):
                continue
            if fold(f) in SYSTEM_EXCLUDED_FILES or stamped_copy(f):  # sync reports a conflict copy
                continue

            full_path = root_path / f
            rel_path = full_path.relative_to(vault).as_posix()
            checked = _auditable(full_path, rel_path)
            if checked is None:
                continue
            candidates.append(_candidate(full_path, rel_path, *checked, screen))

    return candidates


def _status_sides(tokens):
    """The status words of a note by row and side of _STATUS_STEMS, empty when it has none.

    Read once per note: records of one template meet in every pair."""
    sides = tuple((tokens & positive.keys(), tokens & negative.keys()) for positive, negative in _STATUS_STEMS)
    return sides if any(map(any, sides)) else ()


def _status_flip(older, newer):
    """The status words that turn around between the _status_sides of two notes, or None.

    Only a flip counts: a note that names both sides ("12 passed, 0 failed") states no single
    status, so it neither starts nor ends a contradiction."""
    for (positive, negative), (old_pos, old_neg), (new_pos, new_neg) in zip(_STATUS_STEMS, older, newer):
        if old_pos and new_neg and not old_neg and not new_pos:
            return {'older_term': positive[min(old_pos)], 'newer_term': negative[min(new_neg)],
                    'direction': 'positive_to_negative'}
        if old_neg and new_pos and not old_pos and not new_neg:
            return {'older_term': negative[min(old_neg)], 'newer_term': positive[min(new_pos)],
                    'direction': 'negative_to_positive'}
    return None


def _detect_status_conflict(older: dict, newer: dict, allow_body: bool = True) -> dict | None:
    """Detect status or outcome contradiction between an older note and a newer note."""
    # Check explicit frontmatter status first (authoritative declaration)
    found = _status_flip(older['status_sides'], newer['status_sides'])
    if found or not allow_body:
        return found
    return _status_flip(older['all_sides'], newer['all_sides'])


def _evaluate_pair(a: dict, b: dict, threshold: float, min_shared: int) -> dict | None:
    """Evaluate two candidate notes for lexical overlap, status contradiction, and context bloat."""
    shared = a['tokens'] & b['tokens']
    shared_count = len(shared)
    small, large = sorted((len(a['tokens']), len(b['tokens'])))
    if not small or shared_count < min_shared:
        return None
    overlap = shared_count / small
    if overlap < threshold:
        return None

    jaccard = shared_count / (small + large - shared_count)
    vocab_ratio = large / small
    # An asymmetric pair (e.g. giant note containing words of a tiny note)
    # is neither a true near duplicate nor a valid context for body-level status conflict.
    symmetric_pair = vocab_ratio <= 3.0 and jaccard >= 0.20

    time_a = a.get('updated_ts') or a.get('created_ts') or 0.0
    time_b = b.get('updated_ts') or b.get('created_ts') or 0.0
    older, newer = a, b
    if (time_b, b['path']) < (time_a, a['path']):  # the path only breaks a tie
        older, newer = b, a

    # A path tie-break keeps output stable but cannot establish a change over time.
    chronology_known = time_a > 0 and time_b > 0 and time_a != time_b
    conflict = _detect_status_conflict(older, newer, allow_body=symmetric_pair) if chronology_known else None
    if not conflict and (jaccard < 0.20 or vocab_ratio > 4.0):
        return None
    if a.get('capture_url') and b.get('capture_url') and a['capture_url'] != b['capture_url']:
        # Two Yakala cards record two sources; what they share is the card's own form.
        return _TEMPLATE_PAIR
    if _template_only_overlap(a, b, threshold):
        return _TEMPLATE_PAIR
    if not conflict and _notes_linked(a, b):
        # Linked notes (summary <-> detail) need no "link them" advice; a status contradiction still shows.
        return _LINKED_PAIR

    novel_sample = sorted(newer['tokens'] - older['tokens'])[:6]
    pct = int(round(overlap * 100))

    if conflict:
        finding_type = 'status_contradiction'
        severity = 'warning'
        recom = (
            f"Eski kayittaki durum ('{conflict['older_term']}') yeni kayitta ('{conflict['newer_term']}') "
            f"olarak degismis gorunuyor. Eski kaydi tarihsel (supersedes veya status: archived) olarak "
            f"isaretlemeyi ya da guncel durumu tek kaynakta toplamayi degerlendir."
        )
    elif overlap >= 0.80 and jaccard >= 0.30 and vocab_ratio <= 3.0:
        finding_type = 'near_duplicate'
        severity = 'warning' if overlap >= 0.85 else 'info'
        recom = (
            f"Iki kayit buyuk olcude ortusuyor (%{pct}). Ayri not acmak yerine '{older['path']}' "
            f"kaydini guncellemek veya yeni bulgulari mevcut nota eklemek baglam yukunu azaltabilir."
        )
    else:
        finding_type = 'substantial_overlap'
        severity = 'info'
        novel_str = ', '.join(f"'{w}'" for w in novel_sample[:4]) if novel_sample else 'ek kavramlar'
        recom = (
            f"Notlar ortak bir konuyu paylasiyor (%{pct} ortusme). Yeni not {novel_str} gibi ek kavramlar "
            f"iceriyor; bagimsiz bir dogrulama veya ayri bir deneme amaci tasimiyorsa iki notu birbirine "
            f"baglamayi ([[link]]) veya tek kaynakta birlestirmeyi degerlendir."
        )

    finding = {
        'type': finding_type,
        'severity': severity,
        'older_note': older['path'],
        'newer_note': newer['path'],
        'overlap': round(overlap, 3),
        'jaccard': round(jaccard, 3),
        'shared_terms_count': shared_count,
        'shared_terms_sample': sorted(shared)[:8],
        'novel_terms_newer_sample': novel_sample,
        'words_older': older['words_count'],
        'words_newer': newer['words_count'],
        'recommendation': recom,
    }
    if conflict:
        finding['conflict'] = conflict
    if min(older['words_count'], newer['words_count']) >= 500 and overlap >= 0.70:
        finding['context_bloat'] = True

    return finding


def _at_least(planes: list[int], least: int, everyone: int) -> int:
    """Bits of the notes whose count, spread over planes (ones, twos, fours), reaches least."""
    if least >> len(planes):
        return 0
    enough = everyone  # from the lowest bit up: a higher bit that differs decides anew
    for bit, plane in enumerate(planes):
        if least & (1 << bit):
            enough &= plane
        else:
            enough |= plane
    return enough


def _overlapping(candidates: list[dict], threshold: float, min_shared: int):
    """For each note: how many others share min_shared words with it, and the pairs that also pass threshold.

    One bit per note: adding the numbers of a note's words counts the shared words of thousands of
    pairs at once. Larger vocabularies come first, so a row's own size is the smaller one of each of
    its pairs. A block of notes at a time keeps memory small in a large vault.
    """
    order = sorted((c for c in candidates if c['tokens']), key=lambda c: -len(c['tokens']))
    for start in range(0, len(order), _BLOCK):
        holders = {}  # word -> bits of the notes of this block that hold it
        for row in range(start, len(order)):
            note, planes = order[row], []
            size, everyone = len(note['tokens']), (1 << min(row - start, _BLOCK)) - 1
            for word in note['tokens']:
                carry = holders.get(word, 0)
                for k, plane in enumerate(planes):
                    if not carry:
                        break
                    planes[k], carry = plane ^ carry, plane & carry
                if carry:
                    planes.append(carry)
                if row < start + _BLOCK:
                    holders[word] = holders.get(word, 0) | 1 << row - start
            least = next(n for n in count(min_shared) if n / size >= threshold)
            found, pairs = _at_least(planes, least, everyone), []
            while found:
                last = found.bit_length() - 1
                found ^= 1 << last
                pairs.append((order[start + last], note))
            yield _at_least(planes, min_shared, everyone).bit_count(), pairs


def audit_memory(
    vault: Path | str,
    state: Path | str | None = None,
    target_file: str | Path | None = None,
    threshold: float = 0.60,
    min_shared: int = 5,
    limit: int = 20,
    store: MemoryStore | None = None,
) -> dict:
    """Audit vault memory for near-duplicates, staleness, and contradictions."""
    vault = Path(vault).resolve()
    state = Path(state).resolve() if state else None

    if not 0.0 <= threshold <= 1.0:
        raise ValueError("threshold must be between 0.0 and 1.0")
    if min_shared < 1:
        raise ValueError("min_shared must be at least 1")
    if limit < 0:
        raise ValueError("limit must be nonnegative")

    candidates = scan_audit_candidates(vault, state=state)
    target_rel = None
    target_candidate = None

    if target_file:
        given = Path(target_file)
        if not given.is_absolute():
            given = vault / given
        target_path = given.resolve()

        if not target_path.is_file():
            raise FileNotFoundError(f"Target file not found: {target_file}")

        try:
            target_rel = target_path.relative_to(vault).as_posix()
        except ValueError:
            raise ValueError("audit target must be a note inside the vault") from None

        # Find or construct target candidate. macOS and Windows open a note typed in another letter case
        # or Unicode form: it is the scanned note under its disk name, not a copy of it.
        target_key = _scope_key(target_rel)
        for c in candidates:
            if c['path'] == target_rel or (_scope_key(c['path']) == target_key and
                                           os.path.samefile(vault / c['path'], target_path)):
                target_candidate, target_rel = c, c['path']
                break

        if target_candidate is None:
            # A folder the scan skips by name (daily/, archive/) may still be audited on request,
            # but never a note the context itself would not show.
            parts = target_rel.split('/')
            if not parts[-1].lower().endswith('.md') or any(part.startswith('.') for part in parts):
                raise ValueError("audit target must be a visible Markdown note inside the vault")
            is_index_excluded = _index_excluded_predicate(state, vault)
            if any(is_index_excluded(part, at_root=(i == 0)) for i, part in enumerate(parts[:-1])):
                raise ValueError("audit target is in an index-excluded folder")
            if inside_nested_checkout(vault, target_path):
                raise ValueError("audit target is inside a nested git repository")
            checked = None if given.is_symlink() else _auditable(target_path, target_rel)
            if checked is None:
                raise ValueError("audit target is private, untrusted, retired, generated, a symlink or unreadable")
            target_candidate = _candidate(target_path, target_rel, *checked, _screen(vault, state))

    # A note another trusted note supersedes is history for every read route. The core resolver
    # matches record ids, vault paths with or without .md, [[links]] and unique file names.
    pool = candidates + ([target_candidate] if target_candidate is not None and target_candidate not in candidates else [])
    retired = resolve_supersedes([{'id': c['id'], 'source': c['path'], 'supersedes': c['supersedes']} for c in pool])[0]
    if state is not None:
        try:  # the index also knows the links of the private and archived notes the scan leaves out
            retired |= (store or MemoryStore(state, vault, read_only=True))._superseded_ids()
        except (OSError, ValueError, sqlite3.Error):
            pass
    candidates = [c for c in candidates if c['id'] not in retired]
    if target_candidate is not None and target_candidate['id'] in retired:
        raise ValueError("audit target is retired by supersedes")
    _resolve_links(pool)

    findings_total = 0
    pairs_compared = 0
    linked_pairs_skipped = 0
    template_pairs_skipped = 0

    if target_candidate:
        pairs = [(target_candidate, c) for c in candidates if c['path'] != target_candidate['path']]
        batches = [(len(pairs), pairs)]
    else:
        batches = _overlapping(candidates, threshold, min_shared)

    def matches():
        nonlocal pairs_compared, linked_pairs_skipped, template_pairs_skipped, findings_total
        for compared, pairs in batches:
            pairs_compared += compared
            for a, b in pairs:
                f = _evaluate_pair(a, b, threshold=threshold, min_shared=min_shared)
                if f is _LINKED_PAIR:
                    linked_pairs_skipped += 1
                elif f is _TEMPLATE_PAIR:
                    template_pairs_skipped += 1
                elif f:
                    findings_total += 1
                    yield f

    # Sort findings: status contradictions first, then highest overlap. A short note inside
    # a long one also overlaps fully, so jaccard puts real copies ahead of it. Pairs come out of set
    # order, which changes between runs, so equal findings go by path: the limit keeps the same ones.
    type_priority = {'status_contradiction': 0, 'near_duplicate': 1, 'substantial_overlap': 2}
    def priority(item):
        return (type_priority.get(item['type'], 3), -item['overlap'], -item['jaccard'],
                item['older_note'], item['newer_note'])

    # nsmallest(0) would skip the scan, and a report of numbers alone needs all of them.
    findings = heapq.nsmallest(limit or 1, matches(), key=priority)[:limit]

    return {
        'schema': 1,
        'vault': str(vault),
        'target': target_rel,
        'notes_scanned': len(candidates),
        'pairs_compared': pairs_compared,
        # Overlaps not reported because one note already links the other (summary <-> detail).
        'linked_pairs_skipped': linked_pairs_skipped,
        # Overlaps not reported because the notes only share template headings/field labels.
        'template_pairs_skipped': template_pairs_skipped,
        'threshold': threshold,
        'min_shared': min_shared,
        'findings': findings,
        # Present only when --limit cut the list: how many findings there were.
        **({'findings_total': findings_total} if findings_total > len(findings) else {}),
    }


def format_audit_human(report: dict) -> str:
    """Format auditor report as clean ASCII Turkish terminal output."""
    lines = ['=== Ikinci Beyin Hafiza Denetim Raporu (Auditor) ===\n']
    target = report.get('target')
    notes_scanned = report.get('notes_scanned', 0)
    pairs_compared = report.get('pairs_compared', notes_scanned if target else 0)
    findings = report.get('findings', [])
    linked_skipped = report.get('linked_pairs_skipped', 0)
    template_skipped = report.get('template_pairs_skipped', 0)
    total = report.get('findings_total', len(findings))
    shown = str(len(findings))
    if total > len(findings):
        shown += f" / {total} (kalanlar icin --limit {total})"

    if target:
        lines.append(f"Hedef Not: {target}")
        lines.append(f"Karsilastirilan Not: {pairs_compared} | Bulgu: {shown}\n")
    else:
        lines.append(f"Taranan Not: {notes_scanned} | Aday Karsilastirma: {pairs_compared} | Bulgu: {shown}\n")

    if linked_skipped:
        lines.append(f"Birbirine bagli oldugu icin raporlanmayan ortusme: {linked_skipped} cift\n")
    if template_skipped:
        lines.append(f"Ortak sablon yapisi disinda icerigi ayri oldugu icin raporlanmayan ortusme: {template_skipped} cift\n")

    if not total:
        lines.append("Belirgin bir tekrar, celiski veya guncellik sorunu tespit edilmedi; hafiza durumu dengeli.")
        return '\n'.join(lines)

    for kind, heading, novel_label in (
            ('status_contradiction', '[Celiski ve Guncellik Sinyalleri]', None),
            ('near_duplicate', '[Yuksek Tekrar ve Ortusme]', 'Yeni terimler'),
            ('substantial_overlap', '[Kismi Ortusme ve Iliskilendirme]', 'Ek kavramlar')):
        section = [f for f in findings if f.get('type') == kind]
        if section:
            lines.append(heading)
        for f in section:
            lines.append(f"  - {f['older_note']} <-> {f['newer_note']}")
            pct = int(round(f.get('overlap', 0) * 100))
            lines.append(f"    Ortusme: %{pct} ({f.get('shared_terms_count', 0)} ortak terim)")
            conf = f.get('conflict')
            if conf and kind == 'status_contradiction':
                lines.append(f"    Eski durum: \"{conf.get('older_term')}\" -> Yeni durum: \"{conf.get('newer_term')}\"")
            novel = f.get('novel_terms_newer_sample')
            if novel and novel_label:
                lines.append(f"    {novel_label}: {', '.join(novel[:5])}")
            if f.get('context_bloat') and kind == 'near_duplicate':
                lines.append(f"    Baglam boyutu: {f.get('words_older', 0)} ve {f.get('words_newer', 0)} kelime")
            lines.append(f"    Tavsiye: {f.get('recommendation', '')}")
            lines.append("")

    lines.append("[Denetci Siniri]")
    lines.append("  Benzerlik tek basina gereksizlik degildir; bagimsiz dogrulamalar ve kanitlar")
    lines.append("  korunmaya deger olabilir. Denetci yalniz tavsiye verir; hicbir notu silmez.")
    return '\n'.join(lines)
