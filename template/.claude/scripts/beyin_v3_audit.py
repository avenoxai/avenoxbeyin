"""Advisory memory auditor: evaluates notes for near-duplicates, staleness, and status contradictions (#372).

Local-first, deterministic, and strictly read-only:
- Compares candidate notes across knowledge, projects, and notes directories.
- Measures lexical overlap (containment and Jaccard) using V3 stemmer and stopwords.
- Identifies status/outcome contradictions across time (antonym pairs).
- Generates actionable, non-destructive advice (superseding, consolidation, linking).
- Respects privacy (visibility: private) and untrusted boundaries.
- Never deletes, merges, or modifies any user notes.
"""
from __future__ import annotations

from datetime import datetime, timezone
import functools
from itertools import count
import os
from pathlib import Path
import re
import stat
import sys

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

# No local fallback: a weaker copy of the kasa-word list would silently widen what the
# report may print. The runtime modules always ship next to this file.
from beyin_v3 import (
    MemoryStore,
    _tokens,
    _status_value,
    _status_word,
    _trusted_record,
    _link_fold,
    _link_keys,
    RECENCY_ALIASES,
    RETIRED_STATUSES,
    resolve_supersedes,
    STOPWORDS,
    _strict_terms,
    sensitive_source,
    sensitive_excluded,
    sensitive_fold as fold,
)
from beyin_v3_sync import _hash, parse as _parse_note
from beyin_v3_triage import _heading_title


_WORD_RE = re.compile(r'\w+', re.UNICODE)


# Status antonym pairs for contradiction detection (Turkish & English)
STATUS_ANTIPAIRS = [
    # Dogrulanmis / Dogrulanmamis (Verification state)
    (
        {"dogrulandi", "dogrulanmis", "verified", "passed", "kanitlandi", "onaylandi", "gecerli"},
        {"dogrulanmadi", "dogrulanmamis", "unverified", "failed", "kanitlanmadi", "reddedildi", "gecersiz"},
    ),
    # Calisiyor / Calismiyor (Operational state). "acik", "kapali", "canli" and "devam" name no
    # state in most Turkish prose ("acik kaynak", "canli yayin", "devam etti"); in a measured
    # 855-note vault they produced 10 of 13 contradictions between live notes.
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


def parse_frontmatter_and_body(text: str) -> tuple[dict, str]:
    """Frontmatter through the sync engine's parser, so a BOM, YAML booleans and Obsidian
    lists read exactly as they do for context. Raises ValueError for frontmatter the
    engine would not index either."""
    meta, body = _parse_note(text)
    return meta, body.strip()


def _scan_error(_error):
    """An incomplete explicit audit is not a healthy report; never expose raw file errors."""
    raise OSError('audit source scan failed') from None


def _auditable(path: Path, rel_path: str, *, strict: bool = False) -> tuple[dict, str] | None:
    """(metadata, body) when a note may appear in the report, else None.

    The context boundary, not a looser copy of it: no symlink (the folder check would name
    one file and the read would open another), no kasa-class folder, frontmatter the engine
    can parse, visibility public or internal (missing means internal) and a trusted record.
    """
    if path.is_symlink() or sensitive_source(rel_path):
        return None
    try:
        info = os.lstat(path)
        # Only a regular file is a note, as for sync and lint: opening a named pipe, device
        # or socket with a .md name would block the scan, so it is skipped like a non-note.
        if not stat.S_ISREG(info.st_mode) or info.st_size > NOTE_READ_MAX_BYTES:
            return None
        text = path.read_bytes().decode('utf-8-sig')  # sync refuses a note in another encoding
        meta, body = parse_frontmatter_and_body(text.replace('\r\n', '\n').replace('\r', '\n'))
    except OSError as exc:
        if strict:
            _scan_error(exc)
        return None
    except ValueError:
        return None
    if meta.get('visibility', 'internal') not in ('public', 'internal') or not _trusted_record(meta):
        return None
    if meta.get('kind') == 'receipt' or meta.get('generated') is True or _status_word(meta) in RETIRED_STATUSES:
        return None
    if MemoryStore._homepage_dependent([dict(meta, text=body)]):
        # A workspace homepage repeats values of other notes: no duplicate of them, and a source
        # that has turned private since would show through it.
        return None
    return meta, body


def _link_keys_from_body(body: str, rel_path: str) -> tuple[tuple[bool, str], ...]:
    """(is_wikilink, folded vault key) for each link in the note body outside code.

    Parsing and skipping code are the core's (`_link_keys`, the same reader `rejected_dependents` uses) so
    [[note|alias]], [[note#heading]], [[note^block]], .md suffixes, URL-encoded and
    folder-relative Markdown paths read the same everywhere; keys are NFC + casefold so an
    NFD (macOS/iCloud) file name still matches the link a person typed.
    """
    keys = []
    for raw, key in _link_keys({'text': body, 'source': rel_path}):
        folded = _link_fold(key)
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
        key = _link_fold(c['path'])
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
    """Split a structured card into template slots (headings + field labels) and value tokens.

    Fenced code blocks stay inside value tokens so YAML/config snippets are never stripped as
    template scaffold. Returns None when the note has fewer than _MIN_SHARED_TEMPLATE_SLOTS
    structural slots, keeping plain prose notes at zero extra tokenization cost.
    """
    headings: set[str] = set()
    fields: set[str] = set()
    value_parts: list[str] = []
    fence_char = ''
    fence_len = 0

    for line in body.splitlines():
        if fence_char:
            value_parts.append(line)
            stripped = line.lstrip(' \t')
            if len(line) - len(stripped) <= 3:
                run = len(stripped) - len(stripped.lstrip(fence_char))
                if run >= fence_len and not stripped[run:].strip(' \t'):
                    fence_char = ''
                    fence_len = 0
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            marker, info = fence_match.group(1), fence_match.group(2)
            if marker[0] == '~' or '`' not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                value_parts.append(line)
                continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            raw_h = re.sub(r'[ \t]+#+$', '', heading_match.group(1).rstrip()).strip()
            key = _norm_slot(raw_h)
            if key and len(key) <= 80 and len(key.split()) <= 8 and any(ch.isalpha() for ch in key):
                headings.add(key)
                continue
            value_parts.append(line)
            continue

        if ':' in line[:96]:
            field_match = _FIELD_RE.match(line)
            if field_match:
                raw_label = field_match.group(1)
                if '__' not in raw_label:
                    key = _norm_slot(raw_label)
                    if key and len(key) <= 60 and len(key.split()) <= 6 and any(ch.isalpha() for ch in key):
                        fields.add(key)
                        raw_val = (field_match.group(2) or '').strip()
                        if raw_val:
                            value_parts.append(raw_val)
                        continue

        value_parts.append(line)

    if len(headings) + len(fields) < _MIN_SHARED_TEMPLATE_SLOTS:
        return None

    value_tokens = _strict_terms(_tokens('\n'.join(value_parts)) - STOPWORDS) if value_parts else set()
    return {
        'headings': frozenset(headings),
        'fields': frozenset(fields),
        'value_tokens': frozenset(value_tokens),
        'norm_title': _norm_slot(explicit_title) if explicit_title else '',
        'title_tokens': frozenset(title_tokens) if explicit_title else frozenset(),
    }


@functools.lru_cache(maxsize=4096)
def _slot_terms(slot: str) -> frozenset[str]:
    """Terms of one folded heading or field label; labels repeat across every card of a template."""
    return frozenset(_strict_terms(_tokens(slot) - STOPWORDS))


def _non_scaffold_tokens(cand: dict, shared_headings: frozenset[str], shared_fields: frozenset[str]) -> set[str]:
    """Substantive tokens of a structured note after discounting shared template slots."""
    tpl = cand['template']
    tokens = set(tpl['value_tokens'])
    if tpl['norm_title'] and tpl['norm_title'] not in shared_headings:
        tokens |= tpl['title_tokens']
    for slot in (tpl['headings'] - shared_headings) | (tpl['fields'] - shared_fields):
        tokens |= _slot_terms(slot)
    return tokens


def _record_words(title: str) -> frozenset[str]:
    """Folded words of the record name a card carries: its title, or its file name without one."""
    return frozenset(re.findall(r'[^\W_]+', fold(title)))


def _template_only_overlap(a: dict, b: dict, threshold: float) -> bool:
    """True when two structured notes only crossed the overlap gate via shared template scaffold.

    Only cards whose titles name different records can go quiet (#953). When every word of
    one note's title (its file name if it has none) is in the other's, as with "North Bakery
    Ltd" and "North Bakery Ltd 2", the notes are copies or revisions of one record: the rule
    stays out and the pair reports exactly as without it, whatever share of the values was
    revised and whether the status changed. Different records under one generic title
    ("Weekly sync") therefore report as before too.

    For the rest the test is the overlap gate itself, applied to what is left once the shared
    headings and field labels are discounted: the smaller value set's containment (shared /
    smaller) stays below `threshold`. So a note whose values are a subset of the other's
    always reports, and two empty templates (no substantive values) report as well.
    """
    tpl_a = a.get('template')
    tpl_b = b.get('template')
    if not tpl_a or not tpl_b:
        return False

    words_a = tpl_a.get('record_words', frozenset())
    words_b = tpl_b.get('record_words', frozenset())
    if words_a <= words_b or words_b <= words_a:
        return False

    shared_headings = tpl_a['headings'] & tpl_b['headings']
    shared_fields = tpl_a['fields'] & tpl_b['fields']
    if len(shared_headings) + len(shared_fields) < _MIN_SHARED_TEMPLATE_SLOTS:
        return False

    val_a = _non_scaffold_tokens(a, shared_headings, shared_fields)
    val_b = _non_scaffold_tokens(b, shared_headings, shared_fields)
    if not val_a or not val_b:
        return False

    return len(val_a & val_b) / min(len(val_a), len(val_b)) < threshold


def _capture_url(meta: dict) -> str | None:
    """The page a Yakala card records, or None. The page's own text stays outside the card, in .ham."""
    if fold(str(meta.get('tur') or '')) != 'yakala':
        return None
    from beyin_v3_yakala import canonical  # as capture compares them: http, www or youtu.be is the same page
    # A shared link gets another ?igsh= or ?utm_ each time: such a pair keeps the ordinary rule.
    return canonical(str(meta.get('url') or '').strip()).partition('?')[0] or None


def _candidate(path: Path, rel_path: str, meta: dict, body: str) -> dict:
    explicit_title = str(meta.get('title') or '').strip()
    if not explicit_title:
        explicit_title = _heading_title(body.splitlines(), level=1)
    title = explicit_title or path.stem
    created_val = meta.get('created') or meta.get('created_at') or meta.get('date')
    created_ts = parse_date_to_timestamp(created_val)
    # The core's recency keys: Obsidian templates date a change as `updated`, not `updated_at`.
    updated_ts = next((stamp for key in ('updated_at', *RECENCY_ALIASES, 'modified_at')
                       if (stamp := parse_date_to_timestamp(meta.get(key))) is not None), None)
    if updated_ts is None:
        # Sync and checkout can rewrite mtime; only a note's own dates establish chronology.
        updated_ts = created_ts if created_ts is not None else 0.0
    if created_ts is None:
        created_ts = updated_ts
    body_tokens = _strict_terms(_tokens(body) - STOPWORDS)
    title_tokens = _strict_terms(_tokens(title) - STOPWORDS)
    supersedes = meta.get('supersedes', [])
    if isinstance(supersedes, str):
        supersedes = [supersedes]
    elif not isinstance(supersedes, list):
        supersedes = []
    note_id = meta.get('id')
    template = _extract_template_structure(body, explicit_title, title_tokens)
    if template is not None:
        template['record_words'] = _record_words(title)
    return {
        # The id sync gives the record, so `supersedes: [<id>]` from note-create resolves here too.
        'id': note_id if isinstance(note_id, str) and note_id else 'md-' + _hash(rel_path)[:24],
        'path': rel_path,
        'full_path': path,
        'title': title,
        'tokens': body_tokens | title_tokens,
        'template': template,
        'capture_url': _capture_url(meta),
        # `durum` stands in for a missing status, as the core reads it.
        'status': str(_status_value(meta) or '').lower().strip(),
        'created_ts': created_ts,
        'updated_ts': updated_ts,
        'words_count': sum(1 for _ in _WORD_RE.finditer(body)),
        'supersedes': [str(s).strip() for s in supersedes if s],
        # Read from the body already in memory; resolved against the whole pool in audit_memory.
        'link_keys': _link_keys_from_body(body, rel_path),
    }


def parse_date_to_timestamp(val: str | None) -> float | None:
    """Compare whole ISO dates/timestamps; timezone-free values retain the UTC default."""
    # The offset may be basic (+0300), as `date +%FT%T%z` and Templater's ZZ write it.
    if not isinstance(val, str):
        return None
    val_str = val.strip()
    if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[T ][0-9]{2}:[0-9]{2}'
                        r'(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?)?', val_str):
        return None
    try:
        dt = datetime.fromisoformat(val_str.replace('Z', '+00:00'))
        return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).timestamp()
    except (ValueError, OverflowError):
        return None


def _index_excluded_predicate(state: Path | None, vault: Path):
    if state is None:
        return lambda name, at_root=False: False
    try:
        from beyin_v3_index import dir_key, exclusions, root_keys
        keys, report = exclusions(state, vault)
        rkeys = root_keys(report)
    except Exception:
        keys, rkeys = frozenset(), frozenset()
    if not keys and not rkeys:
        return lambda name, at_root=False: False
    return lambda name, at_root=False: dir_key(name) in keys or (at_root and dir_key(name) in rkeys)


def scan_audit_candidates(vault: Path, state: Path | None = None, *, strict: bool = False) -> list[dict]:
    """Scan eligible notes; strict reads report incomplete file reads or directory enumeration."""
    vault = Path(vault).resolve()
    candidates = []
    is_index_excluded = _index_excluded_predicate(state, vault)

    for root_str, dirs, files in os.walk(vault, onerror=_scan_error if strict else None):
        root_path = Path(root_str)
        at_root = root_path == vault
        # Prune system/excluded directories
        pruned_dirs = []
        for d in dirs:
            dfold = fold(d)
            if (d.startswith('.') or dfold in SYSTEM_EXCLUDED_DIRS
                    or _LEADING_NON_LETTERS.sub('', dfold) in _ARCHIVE_TEMPLATE_DIRS
                    or sensitive_excluded(d) or is_index_excluded(d, at_root=at_root)):
                pruned_dirs.append(d)
        for d in pruned_dirs:
            dirs.remove(d)

        for f in files:
            # A hidden .note is skipped like the cap scan skips it.
            if not f.lower().endswith('.md') or f.startswith('.'):
                continue
            if fold(f) in SYSTEM_EXCLUDED_FILES:
                continue

            full_path = root_path / f
            try:
                rel_path = full_path.relative_to(vault).as_posix()
            except ValueError:
                rel_path = full_path.as_posix()

            checked = _auditable(full_path, rel_path, strict=strict)
            if checked is None:
                continue
            candidates.append(_candidate(full_path, rel_path, *checked))

    return candidates


def _detect_status_conflict(older: dict, newer: dict, allow_body: bool = True) -> dict | None:
    """Detect status or outcome contradiction between an older note and a newer note."""
    older_status_tokens = _tokens(older.get('status', ''))
    newer_status_tokens = _tokens(newer.get('status', ''))

    # Check explicit frontmatter status first (authoritative declaration)
    for positive, negative in _STATUS_STEMS:
        old_pos, old_neg = older_status_tokens & positive.keys(), older_status_tokens & negative.keys()
        new_pos, new_neg = newer_status_tokens & positive.keys(), newer_status_tokens & negative.keys()
        if old_pos and new_neg and not old_neg and not new_pos:
            return {
                'older_term': positive[min(old_pos)],
                'newer_term': negative[min(new_neg)],
                'direction': 'positive_to_negative',
            }
        if old_neg and new_pos and not old_pos and not new_neg:
            return {
                'older_term': negative[min(old_neg)],
                'newer_term': positive[min(new_pos)],
                'direction': 'negative_to_positive',
            }

    if not allow_body:
        return None

    older_tokens = older['tokens'] | older_status_tokens
    newer_tokens = newer['tokens'] | newer_status_tokens

    for positive, negative in _STATUS_STEMS:
        old_pos, old_neg = older_tokens & positive.keys(), older_tokens & negative.keys()
        new_pos, new_neg = newer_tokens & positive.keys(), newer_tokens & negative.keys()
        # Only a flip counts: a note that names both sides ("12 passed, 0 failed") states no
        # single status, so it neither starts nor ends a contradiction.
        if old_pos and new_neg and not old_neg and not new_pos:
            return {
                'older_term': positive[min(old_pos)],
                'newer_term': negative[min(new_neg)],
                'direction': 'positive_to_negative',
            }
        if old_neg and new_pos and not old_pos and not new_neg:
            return {
                'older_term': negative[min(old_neg)],
                'newer_term': positive[min(new_pos)],
                'direction': 'negative_to_positive',
            }

    return None


def _evaluate_pair(a: dict, b: dict, threshold: float, min_shared: int) -> dict | None:
    """Evaluate two candidate notes for lexical overlap, status contradiction, and context bloat."""
    tokens_a = a['tokens']
    tokens_b = b['tokens']
    if not tokens_a or not tokens_b:
        return None

    shared = tokens_a & tokens_b
    shared_count = len(shared)
    if shared_count < min_shared:
        return None

    min_vocab = min(len(tokens_a), len(tokens_b))
    max_vocab = max(len(tokens_a), len(tokens_b))
    if min_vocab == 0:
        return None

    overlap = shared_count / min_vocab
    if overlap < threshold:
        return None

    union_count = len(tokens_a | tokens_b)
    jaccard = (shared_count / union_count) if union_count else 0.0
    vocab_ratio = max_vocab / min_vocab

    # An asymmetric pair (e.g. giant note containing words of a tiny note)
    # is neither a true near duplicate nor a valid context for body-level status conflict (#466).
    symmetric_pair = vocab_ratio <= 3.0 and jaccard >= 0.20

    # Determine temporal order
    time_a = a.get('updated_ts') or a.get('created_ts') or 0.0
    time_b = b.get('updated_ts') or b.get('created_ts') or 0.0
    if time_a < time_b:
        older, newer = a, b
    elif time_b < time_a:
        older, newer = b, a
    else:
        # Tie-break deterministically by path
        if a['path'] <= b['path']:
            older, newer = a, b
        else:
            older, newer = b, a

    # If newer note explicitly supersedes older note, it is already resolved
    older_stem = Path(older['path']).stem
    if any(ref in (older['path'], older_stem) for ref in newer.get('supersedes', [])):
        return None

    # A path tie-break keeps output stable but cannot establish a change over time.
    chronology_known = time_a > 0 and time_b > 0 and time_a != time_b
    conflict = _detect_status_conflict(older, newer, allow_body=symmetric_pair) if chronology_known else None
    novel_newer = sorted(newer['tokens'] - older['tokens'])
    novel_sample = novel_newer[:6]

    # Context bloat heuristic
    context_bloat = older['words_count'] >= 500 and newer['words_count'] >= 500 and overlap >= 0.70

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
        pct = int(round(overlap * 100))
        recom = (
            f"Iki kayit buyuk olcude ortusuyor (%{pct}). Ayri not acmak yerine '{older['path']}' "
            f"kaydini guncellemek veya yeni bulgulari mevcut nota eklemek baglam yukunu azaltabilir."
        )
    elif jaccard >= 0.20 and vocab_ratio <= 4.0:
        finding_type = 'substantial_overlap'
        severity = 'info'
        pct = int(round(overlap * 100))
        novel_str = ', '.join(f"'{w}'" for w in novel_sample[:4]) if novel_sample else 'ek kavramlar'
        recom = (
            f"Notlar ortak bir konuyu paylasiyor (%{pct} ortusme). Yeni not {novel_str} gibi ek kavramlar "
            f"iceriyor; bagimsiz bir dogrulama veya ayri bir deneme amaci tasimiyorsa iki notu birbirine "
            f"baglamayi ([[link]]) veya tek kaynakta birlestirmeyi degerlendir."
        )
    else:
        return None
    if a.get('capture_url') and b.get('capture_url') and a['capture_url'] != b['capture_url']:
        # Two Yakala cards record two sources; what they share is the card's own form.
        return _TEMPLATE_PAIR
    if _template_only_overlap(a, b, threshold):
        # Sibling cards that only crossed the gate via shared headings and field labels describe
        # different records; skip both overlap noise and false cross-entity status flips (#953).
        return _TEMPLATE_PAIR
    if not conflict and _notes_linked(a, b):
        # Explicitly linked notes (e.g. summary <-> detail pairs) still surface status
        # contradictions, without repeating near_duplicate/overlap "link them" noise; the
        # report counts them so a silenced pair is not invisible.
        return _LINKED_PAIR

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
    if context_bloat:
        finding['context_bloat'] = True

    return finding


def _at_least(planes: list[int], least: int, everyone: int) -> int:
    """Bits of the notes whose count, spread over planes (ones, twos, fours), reaches least."""
    if least >> len(planes):
        return 0
    more, equal = 0, everyone
    for k in reversed(range(len(planes))):
        if least >> k & 1:
            equal &= planes[k]
        else:
            more |= equal & planes[k]
            equal &= ~planes[k]
    return more | equal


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

    candidates = scan_audit_candidates(vault, state=state, strict=True)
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
        target_key = _link_fold(target_rel)
        for c in candidates:
            if c['path'] == target_rel or (_link_fold(c['path']) == target_key and
                                           os.path.samefile(vault / c['path'], target_path)):
                target_candidate, target_rel = c, c['path']
                break

        if target_candidate is None:
            # A folder the scan skips by name (daily/, archive/) may still be audited on request,
            # but never a note the context itself would not show.
            checked = _auditable(given, target_rel, strict=True)
            if checked is None:
                raise ValueError("audit target is private, untrusted, retired, generated, a symlink or unreadable")
            target_candidate = _candidate(target_path, target_rel, *checked)

    # A note another trusted note supersedes is history for every read route. The core resolver
    # matches record ids, vault paths with or without .md, [[links]] and unique file names.
    pool = candidates + ([target_candidate] if target_candidate is not None and target_candidate not in candidates else [])
    retired = resolve_supersedes([{'id': c['id'], 'source': c['path'], 'supersedes': c['supersedes']} for c in pool])[0]
    candidates = [c for c in candidates if c['id'] not in retired]
    if target_candidate is not None and target_candidate['id'] in retired:
        raise ValueError("audit target is retired by supersedes")
    _resolve_links(pool)

    findings = []
    pairs_compared = 0
    linked_pairs_skipped = 0
    template_pairs_skipped = 0

    if target_candidate:
        for c in candidates:
            if c['path'] == target_candidate['path']:
                continue
            pairs_compared += 1
            f = _evaluate_pair(target_candidate, c, threshold=threshold, min_shared=min_shared)
            if f is _LINKED_PAIR:
                linked_pairs_skipped += 1
            elif f is _TEMPLATE_PAIR:
                template_pairs_skipped += 1
            elif f:
                findings.append(f)
    else:
        for compared, pairs in _overlapping(candidates, threshold, min_shared):
            pairs_compared += compared
            for a, b in pairs:
                f = _evaluate_pair(a, b, threshold=threshold, min_shared=min_shared)
                if f is _LINKED_PAIR:
                    linked_pairs_skipped += 1
                elif f is _TEMPLATE_PAIR:
                    template_pairs_skipped += 1
                elif f:
                    findings.append(f)

    # Sort findings: status contradictions first, then highest overlap. A short note inside
    # a long one also overlaps fully, so jaccard puts real copies ahead of it. Pairs come out of set
    # order, which changes between runs, so equal findings go by path: the limit keeps the same ones.
    type_priority = {'status_contradiction': 0, 'near_duplicate': 1, 'substantial_overlap': 2}
    findings.sort(key=lambda item: (type_priority.get(item['type'], 3), -item['overlap'], -item['jaccard'],
                                    item['older_note'], item['newer_note']))
    findings_total = len(findings)
    findings = findings[:limit]

    return {
        'schema': 1,
        'vault': str(vault),
        'target': target_rel,
        'notes_scanned': len(candidates),
        'pairs_compared': pairs_compared,
        # Overlaps not reported because one note already links the other (summary <-> detail).
        'linked_pairs_skipped': linked_pairs_skipped,
        # Overlaps not reported because the notes only share template headings/field labels (#953).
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
    pairs_compared = report.get('pairs_compared', 0)
    findings = report.get('findings', [])
    linked_skipped = report.get('linked_pairs_skipped', 0)
    template_skipped = report.get('template_pairs_skipped', 0)
    total = report.get('findings_total', len(findings))
    shown = str(len(findings))
    if total > len(findings):
        shown += f" / {total} (kalanlar icin --limit {total})"

    if target:
        lines.append(f"Hedef Not: {target}")
        lines.append(f"Karsilastirilan Not: {notes_scanned} | Bulgu: {shown}\n")
    else:
        lines.append(f"Taranan Not: {notes_scanned} | Aday Karsilastirma: {pairs_compared} | Bulgu: {shown}\n")

    if linked_skipped:
        lines.append(f"Birbirine bagli oldugu icin raporlanmayan ortusme: {linked_skipped} cift\n")
    if template_skipped:
        lines.append(f"Ortak sablon yapisi disinda icerigi ayri oldugu icin raporlanmayan ortusme: {template_skipped} cift\n")

    if not total:
        lines.append("Belirgin bir tekrar, celiski veya guncellik sorunu tespit edilmedi; hafiza durumu dengeli.")
        return '\n'.join(lines)

    contradictions = [f for f in findings if f.get('type') == 'status_contradiction']
    duplicates = [f for f in findings if f.get('type') == 'near_duplicate']
    overlaps = [f for f in findings if f.get('type') == 'substantial_overlap']

    if contradictions:
        lines.append("[Celiski ve Guncellik Sinyalleri]")
        for c in contradictions:
            lines.append(f"  - {c['older_note']} <-> {c['newer_note']}")
            pct = int(round(c.get('overlap', 0) * 100))
            lines.append(f"    Ortusme: %{pct} ({c.get('shared_terms_count', 0)} ortak terim)")
            conf = c.get('conflict', {})
            if conf:
                lines.append(f"    Eski durum: \"{conf.get('older_term')}\" -> Yeni durum: \"{conf.get('newer_term')}\"")
            lines.append(f"    Tavsiye: {c.get('recommendation', '')}")
            lines.append("")

    if duplicates:
        lines.append("[Yuksek Tekrar ve Ortusme]")
        for d in duplicates:
            lines.append(f"  - {d['older_note']} <-> {d['newer_note']}")
            pct = int(round(d.get('overlap', 0) * 100))
            lines.append(f"    Ortusme: %{pct} ({d.get('shared_terms_count', 0)} ortak terim)")
            nov = d.get('novel_terms_newer_sample', [])
            if nov:
                lines.append(f"    Yeni terimler: {', '.join(nov[:5])}")
            if d.get('context_bloat'):
                lines.append(f"    Baglam boyutu: {d.get('words_older', 0)} ve {d.get('words_newer', 0)} kelime")
            lines.append(f"    Tavsiye: {d.get('recommendation', '')}")
            lines.append("")

    if overlaps:
        lines.append("[Kismi Ortusme ve Iliskilendirme]")
        for o in overlaps:
            lines.append(f"  - {o['older_note']} <-> {o['newer_note']}")
            pct = int(round(o.get('overlap', 0) * 100))
            lines.append(f"    Ortusme: %{pct} ({o.get('shared_terms_count', 0)} ortak terim)")
            nov = o.get('novel_terms_newer_sample', [])
            if nov:
                lines.append(f"    Ek kavramlar: {', '.join(nov[:5])}")
            lines.append(f"    Tavsiye: {o.get('recommendation', '')}")
            lines.append("")

    lines.append("[Denetci Siniri]")
    lines.append("  Benzerlik tek basina gereksizlik degildir; bagimsiz dogrulamalar ve kanitlar")
    lines.append("  korunmaya deger olabilir. Denetci yalniz tavsiye verir; hicbir notu silmez.")
    return '\n'.join(lines)
