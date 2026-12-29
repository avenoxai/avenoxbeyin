"""Rotate handoff history into a private monthly archive, keeping each topic's newest entry.
Before replacing the live note, copy eligible decisions to Kararlar.md and recent open work to Threads.md.
"""
import bisect
from contextlib import contextmanager, ExitStack, suppress
from datetime import datetime, timedelta, timezone
import difflib
import errno
import os
import hashlib
from itertools import accumulate, groupby
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import time
import unicodedata
from urllib.parse import unquote

from beyin_v3_companion import (LIMITS, PARKED_THREADS, STARTERS, THREAD_CHECKPOINT_MARKER, THREAD_FIELD, _CLOSED_THREADS, _columns, companion_chars,
                                 directory, headings, item_line_fence, one_line, parked_sections, read_limits,
                                 thread_section, without_parked)
from beyin_v3_note_metadata import NoteReplacementRefused, atomic_note as _write, staged_note
from beyin_v3_notes import NoteConflict, vault_locked
try:
    from beyin_v3_files import remove_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)

LINE = re.compile(r'[^\n]*\n|[^\n]+$')
HEADING = re.compile(r'(#{1,6})[ \t]')
FENCE = re.compile(r' {0,3}(`{3,}|~{3,})')
# Keep the legacy suffix grammar. A Checkpoint must instead match both writer delimiters.
CARD_SESSION_KEY = re.compile(r'·[ \t]*([0-9a-fA-F]{8})[ \t]*$')
CHECKPOINT_CARD_START = re.compile(
    r'## \d{4}-\d{2}-\d{2} \d{2}:\d{2} · [^\r\n]+ · ([a-zA-Z0-9_-]{1,8}) '
    r'<!-- beyin-checkpoint:([0-9a-f]{64}):[0-9a-f]{64} -->')
CHECKPOINT_CARD_END = re.compile(r'<!-- /beyin-checkpoint:([0-9a-f]{64}) -->')
# Keep edits to superseded cards in the archive only.
# Below the heading of a card its session replaced; only a person's edit kept it. What it says is
# outdated, so its open work and decisions are not carried.
REPLACED_CARD = '<!-- beyin-checkpoint-replaced -->'
MONTHS = {name: number for number, names in enumerate((
    ('ocak', 'january'), ('şubat', 'subat', 'february'), ('mart', 'march'), ('nisan', 'april'),
    ('mayıs', 'mayis', 'may'), ('haziran', 'june'), ('temmuz', 'july'), ('ağustos', 'agustos', 'august'),
    ('eylül', 'eylul', 'september'), ('ekim', 'october'), ('kasım', 'kasim', 'november'),
    ('aralık', 'aralik', 'december')), 1) for name in names}
# A version number is no date: `9.1.2141`, `1.2.2026.5` and `3.1.12.2026` stay undated.
_DOTTED = r'(?<!\d\.\d)(?<!\d\.\d\d)\.(?=\d{1,2}\.(?:19|20)\d\d(?!\.?\d))'
_DATE = (r'(?:\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])'
         r'|(?:\d{1,2}[ \t]*[-–→][ \t]*)?(\d{1,2})(?:[ \t]+(?!\d)|' + _DOTTED + r')('
         + '|'.join(sorted(MONTHS, key=len, reverse=True)) + r'|0?[1-9]|1[0-2])(?:(?<!\d)[ \t]+|(?<=\d)\.)(\d{4}))(?!\d)')
DATE = re.compile(r'(?<!\d)' + _DATE, re.IGNORECASE)
CLOCK = re.compile(r'(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\.?\d)')
ITEM = re.compile(r'(?:[-*+]|\d{1,3}[.)])[ \t]')
LEADING = re.compile(r'(?:(?:[-*+>]|\d{1,3}[.)])[ \t]+)?[*_`\[(]*' + _DATE, re.IGNORECASE)
_MARK = r'(?:\d{0,2}[^\w\s~][^\w\n~]*)?'  # an emoji, a number or bold before the name, as in _CLOSED_THREADS
HISTORY = {'Last-Session.md': re.compile('(?i)## ' + _MARK + '(?:Previous|Önceki)'), 'Threads.md': _CLOSED_THREADS}
# At or above this heading level a date names a container, never an entry.
CONTAINER = {'Last-Session.md': 1, 'Threads.md': 3}
# A dated line directly under Active may be an entire thread. Only updates inside topics move.
ACTIVE = re.compile(r'(?i)#{1,2}[ \t]+' + _MARK + r'(?:Active|Aktif|Açık|Acik|Open)|#[ \t]')
ADDED_HISTORY = {'Last-Session.md': '## Önceki oturumlar', 'Threads.md': '## Kapanan konular'}
ARCHIVE_DIRECTORY = 'Arşiv'
ARCHIVE_ALTERNATIVES = ('arsiv', 'archive')  # in any case: a vault with ASCII folder names (#1269)
POINTER = 'Arşivlenen metin: `{}`'
BACKUP = '{} karakter tam metin yedeği (needs_rewrite)'
BACKUP_LOOKBACK_MONTHS = 12
BACKUP_LOOKBACK_BYTES = 8 * 1024 * 1024
POINTER_LINE = re.compile(r'Arşivlenen metin: `[^`\n]+`[ \t]*\r?\n?$')
LOCK_NAME = '.beyin-compact.lock'
DECISIONS = 'Kararlar.md'
DECISION = re.compile(r'[ \t]*(?:[-*+][ \t]+(?:\[[ xX]\][ \t]+)?)?\*\*(?:Karar(?:[ \t]+\d+)?(?:[ \t]+\([^*\n)]{1,40}\))?|Decision)(?::[ \t]*\*\*|\*\*:)', re.I)
DECISION_KEY = re.compile(r'<!-- beyin-decision: ([0-9a-f]{64}) -->')
# Only known words extend the label. “Açık kaynak” describes a license.
OPEN_WORDS = (r'iş|işler|is|isler|(?:kalan|konu|sorun?|ad[ıi]m)(?:lar)?|(?:g[öo]rev|madde)(?:ler)?'
              r'|work|(?:item|task|topic|question|step)s?')
OPEN_ITEM = re.compile(r'[ \t]*(?:[-*+][ \t]+(?:\[ \][ \t]+)?)?\*\*(?:A[çÇc][ıiI]k|Open)(?:[ \t]+(?:' + OPEN_WORDS + r')){0,2}'
                       r'(?![^\W\d_])'
                       r'(?::\*\*|\*\*:)[ \t]*(?:(\S[^\n]*?)[ \t]*)?$', re.I)
OPEN_HEADING = "### Last-Session'dan taşınan açık işler"
OPEN_PLACEHOLDERS = {'yok', 'none', 'n/a', '-', '—', '–', 'hiç', 'kalmadi', 'nothing'}
OPEN_PLACEHOLDER_LABEL = re.compile(r'(?:açik|acik|open)(?:[ \t]+(?:' + OPEN_WORDS + r')){0,2}[ \t]+')
CHECKED_BOX = re.compile(r'\[[xX]\](?:[ \t]|$)')  # a checked task box; `[x](url)` is a link
# A list item that is a card field (`- **Dosyalar:** ...`) or a thematic break ends an open list.
CARD_FIELD = re.compile(r'\*\*[^*\n]{1,48}(?::\*\*|\*\*:)')
RULE = re.compile(r'[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$')
HTML_COMMENT = re.compile(r'[ \t]*<!--.*?-->')
CARRIED = re.compile(r'(?m)^- Açık: .*; arşiv: `[^`\n]*`\)$')
# Only cards dated within this many days of the run carry their open work: a first compaction of
# a long history must not fill the opening's topics with stale items.
OPEN_CARRY_DAYS = 14
# Recent cards may belong to another device or to a client without hooks.
RECENT_CARD = timedelta(hours=2)

RECORD_START = '<!-- beyin-compact-v1: '
RECORD_HEADER = re.compile(r'(\{.+\}) -->\r?\n')
RECORD_END = '<!-- /beyin-compact-v1 -->'
RECORD_CLOSING = re.compile(r'\r?\n' + re.escape(RECORD_END))
DELTA_BACKUP = '{} karakter fark yedeği (needs_rewrite)'
# Bound work under the note lock. Beyond either limit, write another complete copy.
ARCHIVE_WORK_CHARS = 16 * 1024 * 1024
DELTA_MAX_LINES = 20000
_UNREAD = object()


def _hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def archive_directory(target):
    """Preserve the disk spelling. Prefer Arşiv, then a single unambiguous alternative."""
    if os.path.lexists(target / ARCHIVE_DIRECTORY):
        return ARCHIVE_DIRECTORY
    names = {}
    try:
        with os.scandir(target) as entries:
            for entry in entries:
                name = unicodedata.normalize('NFC', entry.name).casefold().replace('i\u0307', 'i')  # İ
                if name in ('arşiv', *ARCHIVE_ALTERNATIVES) and entry.is_dir(follow_symlinks=False):
                    names.setdefault(name == 'arşiv', []).append(entry.name)
    except OSError:
        pass
    found = names.get(True) or names.get(False, ())
    return found[0] if len(found) == 1 else ARCHIVE_DIRECTORY


def _source(target, name, vault):
    return unicodedata.normalize('NFC', (target / name).relative_to(vault).as_posix())


def _record(kind, source, identity, payload, newline):
    metadata = dict(kind=kind, source=source, id=identity, chars=len(payload), sha256=_hash(payload))
    return ('<!-- beyin-compact-v1: ' + json.dumps(metadata, ensure_ascii=False) + ' -->' + newline
            + payload + newline + RECORD_END + newline)


def _apply_delta(base, parts, limit=None):
    """Validate the full size before copying slices of the base."""
    size = 0
    for part in parts:
        if isinstance(part, str):
            size += len(part)
        elif (isinstance(part, list) and len(part) == 2 and all(type(i) is int for i in part)
              and 0 <= part[0] <= part[1] <= len(base)):
            size += part[1] - part[0]
        else:
            raise ValueError('invalid archive slice')
        if limit is not None and size > limit:
            raise ValueError('archive delta exceeds the work budget')
    return ''.join(part if isinstance(part, str) else base[part[0]:part[1]] for part in parts)


def _newline_equivalent_record(content, start, size, digest):
    """Recover only a payload whose original length and hash agree after a Git newline conversion."""
    limit = min(len(content), start + 2 * size + 2 + len(RECORD_END))
    previous, crlfs, newlines = start, 0, 0
    for marker in RECORD_CLOSING.finditer(content, start, limit):
        stop = marker.start()
        crlfs += content.count('\r\n', previous, stop)
        newlines += content.count('\n', previous, stop)
        previous = stop
        lf_size = stop - start - crlfs
        if lf_size > size:
            break
        # An embedded closing marker is legal text. Copy and hash only length-matching candidates.
        if size not in (lf_size, lf_size + newlines):
            continue
        normalized = content[start:stop].replace('\r\n', '\n')
        candidate = normalized if lf_size == size else normalized.replace('\n', '\r\n')
        if _hash(candidate) == digest:
            return candidate, marker.end()
    return None


def _archive_headers(content):
    """Only the first opening with '{' on each line can match. Never rescan a failed line."""
    position = 0
    while (start := content.find(RECORD_START + '{', position)) >= 0:
        header = RECORD_HEADER.match(content, start + len(RECORD_START))
        if header:
            yield start, header[1], header.end()
        position = content.find('\n', start)
        if position < 0:
            return


def _records(content, source, restore=None):
    """Verify moves and full backups before resolving deltas against their own month's base."""
    moves, fulls, deltas, gaps = {}, {}, [], []
    latest_full, end = None, 0
    budget = ARCHIVE_WORK_CHARS + 8 * len(content)
    for header_start, header, body in _archive_headers(content):
        if header_start < end:
            continue  # Do not interpret markers embedded in a committed payload.
        try:
            meta = json.loads(header)
            size, digest = meta['chars'], meta['sha256']
            if type(size) is not int or size < 0 or not isinstance(digest, str) or budget <= 0:
                continue
            stop = body + size
            closing = RECORD_CLOSING.match(content, stop) if stop <= len(content) else None
            payload = content[body:stop] if closing else None
            if closing and _hash(payload) == digest:
                record_end = closing.end()
            else:
                if closing:
                    budget -= size
                recovered = _newline_equivalent_record(content, body, size, digest)
                if recovered is None:
                    budget -= min(len(content) - body, 2 * size + 2 + len(RECORD_END))
                    continue
                payload, record_end = recovered
            gaps.append(content[end:header_start])
            end = record_end
            if not isinstance(meta['source'], str) or unicodedata.normalize('NFC', meta['source']) != source:
                continue
            if meta['kind'] == 'move':
                moves.setdefault(meta['id'], payload)
            elif meta['kind'] == 'full' and meta['id'] == meta['sha256']:
                fulls[meta['id']] = payload
                latest_full = meta['id']
            elif meta['kind'] == 'delta':
                deltas.append((meta['id'], payload))
        except (KeyError, TypeError, ValueError, RecursionError):
            continue  # Incomplete/edited records never authorize removing live text.
    versions = dict(fulls)
    budget = ARCHIVE_WORK_CHARS + 8 * len(content) if restore is not None else None
    for identity, payload in deltas:
        try:
            if identity in versions or (restore is not None and identity not in restore):
                continue  # Already known, or not asked for: rebuilding it proves nothing new.
            delta = json.loads(payload)
            base = fulls[delta['base']]
            # A valid delta copies disjoint slices plus literals.
            limit = len(base) + len(payload)
            restored = _apply_delta(base, delta['parts'], limit if budget is None else min(limit, budget))
            if budget is not None:
                budget -= len(restored)
            if _hash(restored) == identity:
                versions.setdefault(identity, restored)
        except (KeyError, TypeError, ValueError, RecursionError):
            continue  # A missing, damaged or other-month base cannot authorize deduplication.
    gaps.append(content[end:])
    return moves, versions, latest_full, gaps


def _archive_files(target, name, vault, now=None, current=_UNREAD):
    """Nearest month first. Only offline recovery (now=None) reads every month."""
    archives = target / archive_directory(target)
    stem = Path(name).stem
    if now is None:
        paths = sorted(archives.glob(stem + '-????-??.md'), reverse=True)
    else:
        month_number = now.year * 12 + now.month - 1
        paths = []
        # Local time can be one month ahead of a UTC caller.
        for offset in (0, -1, *range(1, BACKUP_LOOKBACK_MONTHS + 1)):
            year, month = divmod(month_number - offset, 12)
            paths.append(archives / f'{stem}-{year:04d}-{month + 1:02d}.md')
    remaining = BACKUP_LOOKBACK_BYTES
    for index, path in enumerate(paths):
        if now is not None and index == 0 and current is not _UNREAD:
            if current is not None:
                yield path, current
            continue
        try:
            _inside(path, vault)
            if not path.is_file():
                continue
            if now is None or index == 0:
                raw = path.read_bytes()
            else:
                if path.stat().st_size > remaining:
                    continue
                with path.open('rb') as handle:
                    raw = handle.read(remaining + 1)
                remaining -= len(raw)
                if remaining < 0:
                    break
            yield path, raw.decode('utf-8')
        except (OSError, UnicodeError, ValueError):
            continue


def _archive_history(target, name, vault, now=None, backup=None, locations=None, current=_UNREAD):
    source = _source(target, name, vault)
    locations = {} if locations is None else locations
    # Built once: a gap test per verified record must not copy the backup each time.
    needles = [BACKUP.format(len(backup)) + nl + nl + backup for nl in ('\n', '\r\n')] if backup is not None else []
    restore = None if now is None else () if backup is None else (_hash(backup),)
    moves, versions = {}, {}
    for path, content in _archive_files(target, name, vault, now, current):
        if now is not None and _archive_in_conflict(content):
            continue  # one side of that merge may be dropped yet: a copy there is not counted on
        relative = path.relative_to(vault).as_posix()
        found_moves, found_versions, _, gaps = _records(content, source, restore)
        for identity, payload in found_moves.items():
            moves.setdefault(identity, (payload, relative))
        for identity, text in found_versions.items():
            versions.setdefault(identity, text)
            locations.setdefault(identity, relative)
        # A pre-record backup needs its heading, outside any verified record.
        if needles and any(needle in gap for gap in gaps for needle in needles):
            locations.setdefault(_hash(backup), relative)
    return moves, versions


def _delta_parts(base, backup):
    old, new = base.splitlines(keepends=True), backup.splitlines(keepends=True)
    offsets = [0, *accumulate(map(len, old))]
    head, shortest = 0, min(len(old), len(new))
    while head < shortest and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < shortest - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    old_mid, new_mid = old[head:len(old) - tail], new[head:len(new) - tail]
    if len(old_mid) + len(new_mid) > DELTA_MAX_LINES:
        return None
    parts = [[0, offsets[head]]] if head else []
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old_mid, new_mid).get_opcodes():
        if tag == 'equal':
            parts.append([offsets[head + a], offsets[head + b]])
        elif tag in ('replace', 'insert'):
            parts.append(''.join(new_mid[c:d]))
    if tail:
        parts.append([offsets[len(old) - tail], len(base)])
    return parts if _apply_delta(base, parts) == backup else None


def _backup_record(backup, source, current, newline):
    identity = _hash(backup)
    if current is not None:
        _, versions, base_id, _ = _records(current, source, restore=())
        parts = _delta_parts(versions[base_id], backup) if base_id is not None else None
        if parts is not None:
            # Spaces keep nested JSON arrays from looking like wikilinks.
            encoded_parts = json.dumps(parts, ensure_ascii=False)
            delta = '{"base": ' + json.dumps(base_id) + ', "parts": [ ' + encoded_parts[1:-1] + ' ]}'
            if 2 * len(delta) <= len(backup):
                return 'delta', _record('delta', source, identity, delta, newline)
    return 'full', _record('full', source, identity, backup, newline)


class _LockError(Exception):
    pass


def _iso(match):
    try:
        if not match[1]:
            return datetime.strptime(match[0], '%Y-%m-%d').strftime('%Y-%m-%d')
        month = match[2].replace('İ', 'i').lower()
        return datetime(int(match[3]), MONTHS.get(month) or int(month), int(match[1])).strftime('%Y-%m-%d')
    except (KeyError, ValueError):
        return None


def stamp(line, heading=False):
    """Entry date and optional time. Dotted dates in prose or future plans are ignored."""
    text = unicodedata.normalize('NFC', line.strip())
    for date in DATE.finditer(text, 0, 48):
        iso = _iso(date)
        if '.' in date[0]:
            if not iso or not (heading or LEADING.match(text)):
                continue
            if iso > (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d'):
                continue
        if not iso or not heading and ':' in text[:date.start()]:
            return None
        clock = CLOCK.search(text, date.end(), date.end() + 12)
        return iso, (clock[1].zfill(2) + ':' + clock[2]) if clock else ''


def _frontmatter_end(lines):
    if not lines or lines[0].lstrip('\ufeff').rstrip('\r\n') != '---':
        return 0
    for index in range(1, len(lines)):
        if lines[index].rstrip('\r\n') in ('---', '...'):
            return index + 1
    return 0


def _open_fence(line):
    # As in CommonMark: inline code like ```code``` cannot swallow the cards and markers below it.
    opened = FENCE.match(line)
    if opened and not (opened[1][0] == '`' and '`' in line[opened.end():]):
        return opened[1]
    return None


def _close_fence(line, fence):
    return re.match(r' {0,3}' + re.escape(fence[0]) + '{' + str(len(fence)) + r',}[ \t]*$', line)


# Rebase only simple inline ./ and ../ links in plain paragraphs. Ambiguous markup keeps its bytes.
_LINK_HEAD = r'(?<![\\\[\]])(!?\[[^\[\]\\`<>\r\n]*\]\([ \t]*(?![ \t]))'  # no backtracking into the spaces
_LINK_TAIL = r'((?:[ \t]+"[^"\\`$|\r\n]*")?[ \t]*\))'
_RELINK_DEST = r'(<{prefix}[^<>\\&`$|\[\]\r\n]*>|{prefix}[^\s()<>\\&"`$|\[\]\x00-\x1f\x7f]*)'
_EXPLICIT_DEST = re.compile(_RELINK_DEST.format(prefix=r'\.\.?/'))
_LEGACY_RELINK = re.compile(_LINK_HEAD + _RELINK_DEST.format(prefix=r'\.\./') + _LINK_TAIL)
_ANY_LINK = re.compile(_LINK_HEAD + r'(<[^<>\\`$|\[\]\r\n]*>|[^\s()<>\\`$|\[\]\x00-\x1f\x7f]*)' + _LINK_TAIL)
# Scan each kind separately so a false opening cannot swallow another kind.
_RELINK_OPAQUE = [re.compile(p, re.S | re.I) for p in (
    r'<!--.*?(?:-->|\Z)', r'<\?.*?(?:\?>|\Z)', r'<!\[CDATA\[.*?(?:\]\]>|\Z)', r'<![A-Za-z].*?(?:>|\Z)',
    r'<(?:script|pre|style|textarea)\b.*?(?:</(?:script|pre|style|textarea)>|\Z)', r'(?:%%|\$\$).*')]
_RELINK_CONTAINER = r'(?:[ \t>]|(?:[-*+]|\d{1,9}[.)])(?=[ \t]))*'
_RELINK_FENCE = re.compile('(' + _RELINK_CONTAINER + ')(?:`{3}|~{3})')
_RELINK_HTML = re.compile(_RELINK_CONTAINER + '<')
_RELINK_QUOTE = re.compile(_RELINK_CONTAINER + '>')
_RELINK_PLAIN = re.compile(r' {0,3}(?:(?:[-*+]|\d{1,9}[.)]) {1,4}(?=[^ \t]))*(?!(?:[-*+]|\d{1,9}[.)])[ \t])[^ \t>]')
_RELINK_RISKY = re.compile(r'[`<|$]|\[\[|\]\]|\[\^|\^\[|\]:|\]\(|://|www\.', re.I)


def _relink_line(line, depth, *, legacy=False):
    def target(match):
        if not legacy and not _EXPLICIT_DEST.fullmatch(match[2]):
            return match[0]
        bare = match[2].strip('<>')
        path = re.split('[#?]', bare, maxsplit=1)[0]
        for form in (path, unquote(path)):
            if '\\' in form or posixpath.normpath('/'.join(['d'] * depth + [form])).startswith('..'):
                return match[0]  # leaves the vault or is not a plain path: as written
        pointy = match[2][:1] == '<'
        return match[1] + '<' * pointy + '../' + match[2][pointy:] + match[3]
    # The whole link is consumed, even one left alone: its title can hold text shaped like another link.
    return (_LEGACY_RELINK if legacy else _ANY_LINK).sub(target, line)


def _relink_safe(source):
    """Line texts that sit, at every occurrence in `source`, on a plain paragraph line."""
    source = source.removeprefix('\ufeff')
    lines = LINE.findall(source)
    if re.search(r'\r(?!\n)', source):
        return set()  # A bare CR is a line ending this scan does not see.
    starts = [0, *accumulate(map(len, lines))]
    front, opaque = _frontmatter_end(lines), set()
    for span in (span for kind in _RELINK_OPAQUE for span in kind.finditer(source)):
        opaque.update(range(bisect.bisect_right(starts, span.start()) - 1,
                            bisect.bisect_right(starts, max(span.end() - 1, span.start()))))
    unsafe, fence, html, quoted, run = set(range(front)) | opaque, None, False, False, []
    for index in range(len(lines) + 1):
        bare = lines[index].rstrip('\r\n') if index < len(lines) else ''
        if not bare.strip(' \t'):
            html = quoted = False
            text = ''.join(lines[i] for i in run)
            if run and _RELINK_RISKY.search(_ANY_LINK.sub('x', text) if '](' in text else text):
                unsafe.update(run)
            run = []
            continue
        run.append(index)
        if index < front:
            continue
        fenced = _RELINK_FENCE.match(bare)
        if fenced and (fenced[1] or html or index in opaque):
            return set()  # A fence in a container, an indent or HTML: no sure code boundary.
        if fence:
            unsafe.add(index)
            fence = None if _close_fence(bare, fence) else fence
        elif fenced and (fence := _open_fence(bare)):
            unsafe.add(index)
        else:
            html = html or bool(_RELINK_HTML.match(bare))
            quoted = quoted or bool(_RELINK_QUOTE.match(bare))
            if quoted or not _RELINK_PLAIN.match(bare):
                unsafe.add(index)
    texts = [line.rstrip('\r\n') for line in lines]
    return set(texts) - {texts[index] for index in unsafe}


def relink_for_archive(text, source, folder):
    safe = _relink_safe(source) if '](' in text else ()
    depth = len(PurePosixPath(folder).parts)
    return ''.join(_relink_line(line, depth) if '](' in line and line.rstrip('\r\n') in safe else line
                   for line in LINE.findall(text))


def _relink_variant(committed, raw, folder):
    depth, old, new = len(PurePosixPath(folder).parts), LINE.findall(committed), LINE.findall(raw)
    return len(old) == len(new) and all(
        a == b or a == _relink_line(b, depth) or a == _relink_line(b, depth, legacy=True)
        for a, b in zip(old, new)
    )


def _numbered_lines(lines, start=0):
    """Yield (index, bare line, fence). None means outside code, empty means code ending here."""
    fence, in_item = None, item_line_fence(lines)
    for index in range(start, len(lines)):
        bare = lines[index].rstrip('\r\n')
        if fence:
            fence = '' if _close_fence(bare, fence) else fence
        else:
            fence = '' if in_item(index) else _open_fence(bare)
        yield index, bare, fence


def _checkpoint_ranges(lines, start):
    """Pair exact, unfenced writer delimiters, without crossing the next checkpoint."""
    ranges, pending = {}, None
    for index, bare, code in _numbered_lines(lines, start):
        if code is not None or 'beyin-checkpoint:' not in bare:
            continue
        opening = CHECKPOINT_CARD_START.fullmatch(bare)
        if opening:
            pending = index, opening[1].lower(), opening[2]
        elif pending and (ending := CHECKPOINT_CARD_END.fullmatch(bare)):
            first, key, owner = pending
            if ending[1] == owner:
                ranges[first] = index, key if re.fullmatch(r'[0-9a-f]{8}', key) else None, owner
            pending = None
    return ranges


def _topic_fields(lines, start):
    """Protect a topic's standalone status, next step or open work. Repeated fields belong to updates."""
    found, topic, boundary, seen = {}, None, True, set()
    for index, bare, code in _numbered_lines(lines, start):
        if code is not None:
            boundary = False
            continue
        heading = HEADING.match(bare)
        if heading and len(heading[1]) <= CONTAINER['Threads.md']:
            topic = index
            seen.clear()
        elif OPEN_ITEM.match(bare) or (boundary and bare[:1].isalpha()
                                       and OPEN_ITEM.match('**' + bare.replace(':', ':**', 1))):
            label = bare.partition(':')[0]
            if label not in seen:  # `**Açık:**` lines with no dated entry between them are one list
                seen.add(label)
                own = boundary and (bare.startswith('**') or bare[0].isalpha())
                found.setdefault((topic, label), []).append(index if own else None)
        elif field := THREAD_FIELD.match(bare):
            label = field[1].lower()
            kind = 'status' if label in ('status', 'durum') else 'short' if label.endswith('ki') else 'next'
            own = boundary and (bare.startswith('**') or bare[0].isalpha())
            # Counted apart, `**Durum**:` or `Sonraki:` in an update never takes the topic's own field to the archive.
            other = bool(re.search(r'(?i)\*[ \t]*:|steps|ad[ıi]mlar', field[0]))
            found.setdefault((topic, kind, other), []).append(index if own else None)
        elif seen and bare.strip() and stamp(bare):
            seen.clear()
        boundary = not bare.strip() or bool(heading)
    return {rows[0] for rows in found.values() if len(rows) == 1 and rows[0] is not None}


def blocks(lines, name):
    """Split lines into contiguous static, entry and history blocks; together they cover every line."""
    top, history = CONTAINER[name], HISTORY[name]
    found = []
    container = code = None
    in_history = in_parked = False
    boundary = True

    def begin(kind, index, key=None, level=None):
        if found:
            found[-1]['end'] = index
        found.append({'kind': kind, 'start': index, 'end': None, 'container': container, 'key': key, 'level': level})

    start = _frontmatter_end(lines)
    checkpoints = _checkpoint_ranges(lines, start) if name == 'Last-Session.md' else {}
    fields = _topic_fields(lines, start) if name == 'Threads.md' else ()
    checkpoint_end = -1
    if start:
        begin('static', 0)
    begin('static', start)
    for index, bare, code in _numbered_lines(lines, start):
        if index <= checkpoint_end:
            continue  # All body headings are content through the matching owner close.
        if code is not None:
            boundary = False
            continue
        # A dated card owns all deeper headings, including dated ones.
        card = found[-1]['level'] if found[-1]['kind'] == 'entry' else None
        heading = HEADING.match(bare)
        if heading:
            level = len(heading[1])
            if (in_history or in_parked) and level > 2:
                continue
            in_history = False
            in_parked = name == 'Threads.md' and bool(PARKED_THREADS.match(bare))  # stays whole (#1284)
            if level == 2 and history.match(bare):
                in_history = True
                begin('history', index)
            elif level <= top:
                container = index
                begin('static', index)
            elif card and level > card:
                pass  # A deeper heading, dated or not, stays inside the card.
            elif key := stamp(bare, heading=True):
                begin('entry', index, key, level)
                if index in checkpoints:
                    checkpoint_end, session_key, owner_key = checkpoints[index]
                    found[-1]['checkpoint_session'] = session_key
                    found[-1]['checkpoint_owner'] = owner_key
            elif found[-1]['kind'] in ('history', 'entry'):
                begin('static', index)  # the file's own structure, not part of the old entry
            boundary = True
            continue
        if in_history or in_parked:
            continue
        key = stamp(bare) if bare.strip() and not card else None
        if index in fields and not card and (key or found[-1]['kind'] == 'entry'):
            # Keep the separating blank line too, so the field remains standalone after compaction.
            begin('entry' if key else 'static', index - (found[-1]['kind'] == 'entry'), key)
            found[-1]['field'] = True
            boundary = False
            continue
        if key and (boundary or ITEM.match(bare) or LEADING.match(unicodedata.normalize('NFC', bare))):
            begin('entry', index, key)
        boundary = not bare.strip()
    if code and name == 'Threads.md' and found[-1]['kind'] == 'entry':
        found[-1]['field'] = True  # a block that never closes can hide current topics: the entry stays
    found[-1]['end'] = len(lines)
    return [block for block in found if block['end'] > block['start']]


def _card_session_protected(block, lines, active_sessions, protected_owners, now=None):
    if block.get('checkpoint_owner') in {owner.lower() for owner in protected_owners or ()}:
        return True
    active_keys = {key.lower() for key in active_sessions or ()}
    below = block['start'] + 1
    if below < block['end'] and lines[below].strip() == REPLACED_CARD:
        return False  # a session in progress uses its live card, not the ones that card replaced
    if now and f'{now - RECENT_CARD:%Y-%m-%d %H:%M}' <= ' '.join(block['key']) <= f'{now + RECENT_CARD:%Y-%m-%d %H:%M}':
        return True
    key = block.get('checkpoint_session')
    if key is None:
        first_line = lines[block['start']].rstrip('\r\n')
        match = CARD_SESSION_KEY.search(first_line)
        key = match[1].lower() if match else None
    return key in active_keys


def _deferred_active_cards(text, name, limit, active_sessions=None, protected_owners=None, now=None):
    if name != 'Last-Session.md':
        return 0
    # Match plan() so a nested dated heading cannot split the first protected card.
    lines = LINE.findall(text.removeprefix('\ufeff'))
    entries = [block for block in blocks(lines, name) if block['kind'] == 'entry']
    if len(entries) <= 1:
        return 0
    # Deferral cannot resolve overflow caused by the non-card content alone.
    if len(text) - sum(len(lines[i]) for block in entries for i in range(block['start'], block['end'])) > limit:
        return 0
    return len(entries) if all(_card_session_protected(block, lines, active_sessions, protected_owners, now) for block in entries) else 0


def waits(vault, state, text, limit):
    from beyin_v3_parallel import active_session_keys
    now, name = datetime.now(timezone.utc).astimezone(), 'Last-Session.md'
    try:
        active = active_session_keys(state, vault=vault, now=now.timestamp())
    except Exception:
        return False
    return (plan(text, name, limit * 7 // 10, '', active, None, now) is None
            and _deferred_active_cards(text, name, limit, active, None, now) > 0)


def plan(text, name, limit, pointer, active_sessions=None, protected_owners=None, now=None):
    # A leading BOM belongs to the live file, never to the first card.
    prefix = '\ufeff' if text.startswith('\ufeff') else ''
    lines = LINE.findall(text[len(prefix):])
    parsed = blocks(lines, name)
    marker_lines = {i for i, line in enumerate(lines) if THREAD_CHECKPOINT_MARKER.fullmatch(line)} if name == 'Threads.md' else set()
    chars = companion_chars(name, text)
    newline = '\r\n' if '\r\n' in text else '\n'
    pointer_line = pointer + newline
    # For ties, follow each container's own ordering.
    groups = {}
    for position, block in enumerate(parsed):
        owner = block['container']
        if block['kind'] == 'entry' and (name != 'Threads.md' or (owner is not None and not ACTIVE.match(lines[owner]))):
            groups.setdefault(owner, []).append(position)
    order, protected = {}, set()
    today = (now if now.tzinfo is None else now.astimezone()).date().isoformat() if now else None
    for positions in groups.values():
        keys = [parsed[p]['key'] for p in positions]
        rising = any(a < b for a, b in zip(keys, keys[1:]))
        falling = any(a > b for a, b in zip(keys, keys[1:]))
        # Mixed or equal dates default to newest first for sessions, last for updates.
        newest_first = falling if rising != falling else name == 'Last-Session.md'
        for rank, p in enumerate(positions):
            order[p] = (parsed[p]['key'], -rank if newest_first else rank, p)
            if name == 'Last-Session.md' and _card_session_protected(parsed[p], lines, active_sessions, protected_owners, now):
                protected.add(p)
        # A topic's field stays anyway, so it takes the place of the newest update only when it is of a later day.
        protected.add(max(positions, key=lambda p: (parsed[p]['key'][0], not parsed[p].get('field'), order[p])))
        protected.update(p for p in positions if parsed[p].get('field'))
        if today and name == 'Threads.md':
            # A deadline or a planned step is not old history: the nearest one would leave first.
            protected.update(p for p in positions if parsed[p]['key'][0] > today)

    def terminated(line):
        return line if not line or line.endswith('\n') else line + newline

    histories = [block for block in parsed if block['kind'] == 'history']
    kept = {i for block in histories for i in range(block['start'] + 1, block['end'])
            if POINTER_LINE.match(lines[i])}
    if any(lines[i].rstrip() == pointer for i in kept):
        pointer_line = ''
    moved_lines = set()
    for block in histories:
        body = [i for i in range(block['start'] + 1, block['end']) if i not in kept and i not in marker_lines]
        if any(lines[i].strip() for i in body):
            if not lines[body[-1]].strip():
                body.pop()
            moved_lines.update(body)
    moved_history = bool(moved_lines)
    if histories:
        first = histories[0]['start']
        extra = len(terminated(lines[first])) - len(lines[first]) + len(pointer_line)
    else:
        pointer_line = newline + ADDED_HISTORY[name] + newline * 2 + pointer_line
        extra = len(pointer_line)

    moved_chars = sum(len(lines[i]) for i in moved_lines)
    moved_entries = 0
    for p in sorted(order.keys() - protected, key=order.get):
        needs_lf = not histories and not text.endswith('\n') and len(lines) - 1 not in moved_lines
        if chars + extra + (len(newline) if needs_lf else 0) - moved_chars <= limit:
            break
        moved_entries += 1
        for i in range(parsed[p]['start'], parsed[p]['end']):
            if i not in marker_lines:
                moved_lines.add(i)
                moved_chars += len(lines[i])
    if not moved_lines:
        return None
    archive, label = [], None
    for block in parsed:
        start = block['start']
        body = [lines[i] for i in range(start, block['end']) if i in moved_lines]
        if block['kind'] == 'history':
            lines[start] = terminated(lines[start])
            if body:
                archive.append(lines[start])
                label = None
        elif body:
            owner = block['container']
            if owner is not None and owner != label and lines[owner].startswith('##'):
                archive.append(terminated(lines[owner]))
                label = owner
        archive.extend(body)
    if histories:
        lines[first] += pointer_line
    live = prefix + ''.join(line for i, line in enumerate(lines) if i not in moved_lines)
    if not histories:
        live = terminated(live) + pointer_line
    return {'live': live, 'archive': terminated(''.join(archive)), 'newline': newline,
            'moved_lines': sorted(moved_lines), 'moved_chars': moved_chars,
            'moved_entries': moved_entries, 'moved_history': moved_history}


def _moved_card_lines(lines, moved, checkpoint_cards):
    """Yield moved prose with its card heading, skipping replaced checkpoints."""
    heading = card_level = None
    body, replaced = set(), set()
    if checkpoint_cards:
        for first, (last, _, _) in _checkpoint_ranges(lines, _frontmatter_end(lines)).items():
            body.update(range(first + 1, last + 1))
            if lines[first + 1].strip() == REPLACED_CARD:
                replaced.update(range(first, last + 1))
    for index, bare, code in _numbered_lines(lines):
        if code is not None:
            continue
        level = HEADING.match(bare)
        if level and len(level[1]) >= 2:
            if index in body:
                continue
            depth = len(level[1])
            if not card_level or depth <= card_level:
                heading = bare.strip()
                card_level = depth if stamp(heading, heading=True) else None
        elif index in moved and index not in replaced:
            yield index, heading, bare


def _decision_block(lines, index, line, moved, dated=False):
    """Keep the list below a bare decision label. A dated thread update ends the list."""
    first = line
    if first[DECISION.match(first).end():].strip():
        return _open_text(lines, index, first, moved)
    column = len(first) - len(first.lstrip(' \t'))
    listed = ITEM.match(first.lstrip(' \t'))
    block, blank = [first], []
    for following in range(index + 1, len(lines)):
        line = lines[following].rstrip('\r\n')
        body = line.strip()
        if following not in moved:
            break
        if not body:
            blank.append(line)
            continue
        if (HEADING.match(body) or RULE.match(line) or _open_fence(body) or body.startswith('<!--')
                or DECISION.match(line) or OPEN_ITEM.match(line)):
            break
        bullet = ITEM.match(body)
        update = dated and LEADING.match(unicodedata.normalize('NFC', body))
        wrapped = not update and not blank and block[-1].rstrip().endswith(',') and _wraps(block[-1], line)
        if not wrapped and len(line) - len(line.lstrip(' \t')) <= column and (
                listed or not bullet or CARD_FIELD.match(body[bullet.end():].lstrip()) or update):
            break
        block += blank + [line]
        blank = []
    return '\n'.join(block)


def decisions(text, moved_lines, checkpoint_cards=False):
    lines = LINE.findall(text.removeprefix('\ufeff'))
    moved = set(moved_lines)
    rows = _moved_card_lines(lines, moved, checkpoint_cards)
    return [(heading, _decision_block(lines, index, line, moved, dated=not checkpoint_cards))
            for index, heading, line in rows if DECISION.match(lines[index])]


def _following_open_list(lines, start, moved, above=-1):
    """Collect sibling items under an empty label. A checked parent keeps its open child."""
    items, indent, nested, labelled, fence, in_item = [], None, False, False, None, item_line_fence(lines)
    for index in range(start, len(lines)):
        if index not in moved:
            break
        line = lines[index].rstrip('\r\n')
        body = line.lstrip(' \t')
        if fence:
            if _close_fence(body, fence):
                fence = None
            continue
        if not body.strip():
            continue
        if in_item(index):
            nested = True
            continue
        column = _columns(line)
        if indent is not None and (column > indent or _wraps(lines[index - 1], line)):
            fence, child = _open_fence(body), ITEM.match(body)
            if labelled:
                continue
            if fence:
                nested = True
            elif child:
                own = OPEN_ITEM.match(body)
                text = None if own and own[1] else _open_box_below(items[-1], body)
                nested = text is None
                if not nested:
                    items[-1] += ' ' + text
            elif not nested and not OPEN_ITEM.match(body):  # an open-work line carries itself
                items[-1] += ' ' + body.strip()
            continue
        bullet = ITEM.match(body)
        if not bullet or column <= above or above < 0 and column > 3 or indent not in (None, column) or RULE.match(line):
            break
        item = body[bullet.end():].strip()
        labelled = item.startswith('[ ]') and OPEN_ITEM.match(body) is not None
        if labelled:
            indent = column
            continue
        if not item or _open_fence(item) or OPEN_ITEM.match(body) or CARD_FIELD.match(item):
            break
        indent, nested = column, False
        items.append(item)
    return items


def _open_box_below(parent, body):
    child = ITEM.match(body)
    text = body[child.end():].strip() if child else ''
    return text if text.startswith('[ ]') and CHECKED_BOX.match(parent) else None


def _wraps(above, line):
    """Whether `line` continues the value, decision or list item of the line `above` it.
    One at the margin does only after a comma: otherwise it may be the card's next sentence."""
    body = line.strip()
    return not (not above.strip() or not body or HEADING.match(body) or ITEM.match(body) or CARD_FIELD.match(body)
                or RULE.match(line) or _open_fence(body) or body.startswith(('|', '>', '<!--'))
                or not (line[0] in ' \t' or above.rstrip().endswith(',')))


def _open_text(lines, index, item, moved):
    if _placeholder(item):
        return item
    for following in range(index + 1, len(lines)):
        line = lines[following].rstrip('\r\n')
        if following not in moved or not _wraps(item, line):
            break
        item = item.rstrip() + ' ' + line.strip()
    return item


def _held_text(section):
    """Index lines outside code both separately and joined as wrapped values or items."""
    lines = LINE.findall(section)
    single, values, items, indent, last = [], [], [], 0, None
    for index, _, line in _moved_card_lines(lines, range(len(lines)), False):
        line, body = line.rstrip(), line.strip()
        column = _columns(line)
        follows = last == index - 1  # no heading or code between them
        if follows and _wraps(single[-1], line):
            values[-1].append(body)
        else:
            values.append([line])
        below = follows and column > indent and _open_box_below(ITEM.sub('', items[-1][0].lstrip(), count=1), body)
        if below or body and follows and column > indent and not ITEM.match(body):
            items[-1].append(below or body)
        elif body or not follows:
            items.append([line])
            indent = column
        single.append(line)
        last = index
    return '\n'.join(single + [' '.join(parts) for parts in values + items if len(parts) > 1])


def open_items(text, moved_lines, now):
    """(card heading, open item) pairs among the moved lines of cards dated within OPEN_CARRY_DAYS.

    An undated card cannot be placed in that window and carries nothing."""
    first = (now.date() - timedelta(days=OPEN_CARRY_DAYS)).isoformat()
    lines = LINE.findall(text.removeprefix('\ufeff'))
    moved = set(moved_lines)
    found = []
    for index, heading, line in _moved_card_lines(lines, moved, checkpoint_cards=True):
        match = OPEN_ITEM.match(line)
        if not match:
            continue
        moment = stamp(heading, heading=True) if heading else None
        if moment and moment[0] >= first:
            item, above = match[1], -1 if re.match(r' {0,3}\*\*', line) else _columns(line)
            if item is not None:
                item = _open_text(lines, index, item, moved)
                found.append((heading, item))
                if _done(item):  # the list below a finished value can still be open
                    start = index + 1
                    while start < len(lines) and _wraps(lines[start - 1], lines[start].rstrip('\r\n')):
                        start += 1
                    found.extend((heading, below) for below in _following_open_list(lines, start, moved, above) if '[ ]' in below)
            else:
                below, start = [], index + 1
                while above < 1 and start in moved and _wraps(',', lines[start].rstrip('\r\n')):
                    below.append(lines[start].strip())
                    start += 1
                if below and _placeholder(below[0]):
                    continue
                # A paragraph is open work itself, unless it only introduces the list below it.
                intro = below and below[-1][-1] == ':'
                items = (_following_open_list(lines, start, moved, above)
                         if not below or intro or lines[start:] and lines[start].strip() else [])
                if below and not (intro and items):
                    items.insert(0, ' '.join(below))
                found.extend((heading, item) for item in items)
    found = [(heading, one_line(item).strip()) for heading, item in found]
    return [(heading, item) for heading, item in found if not _placeholder(item) and not _done(item)]


def _done(item):
    return bool(CHECKED_BOX.match(item)) and '[ ]' not in item


def _line_starts(content, offsets):
    """Reject splitlines() boundaries that would split a physical Markdown line."""
    return [pos for pos in offsets
            if pos == 0 or content[pos - 1] == '\n' or (pos == 1 and content[0] == '\ufeff')]


def _placeholder(item):
    value = item.replace('İ', 'i').replace('I', 'i').replace('ı', 'i').lower().rstrip('.!?… ')
    if value.startswith('(') and value.endswith(')'):
        value = value[1:-1].strip().rstrip('.!?… ')
    label = OPEN_PLACEHOLDER_LABEL.match(value)
    return (value[label.end():] if label else value) in OPEN_PLACEHOLDERS


def _present(path, vault, what):
    """Whether the file exists. Anything but a real file inside the vault is refused."""
    _inside(path, vault)
    if path.exists() and not path.is_file():
        raise ValueError(what + ' must be a real UTF-8 file inside the vault')
    return path.exists()


def _destination(target, vault, name, preview=None):
    path = target / name
    present = _present(path, vault, 'decision ledger' if name == DECISIONS else name)
    if preview is None and not present:
        return None, None
    # A Threads.md that sync rejects would hide the carried items while their cards leave the live file.
    from beyin_v3_sync import parse
    text = preview if preview is not None else path.read_bytes().decode('utf-8')
    metadata, _ = parse(text)
    if name == DECISIONS and metadata.get('visibility') != 'private' and metadata.get('remote_allowed') is not False:
        raise ValueError('existing decision ledger must have remote_allowed: false or visibility: private')
    return text, metadata


def _carry_policy_allowed(vault, target, source_meta, threads_meta):
    """Never carry a local-only item into remotely readable Threads, by path or metadata."""
    try:
        from beyin_v3_jev import policy_local_only, remote_allowed
        by_path = policy_local_only(vault)
    except (ImportError, ValueError):
        return False

    def local(name, metadata):
        if by_path is not None and by_path(_source(target, name, vault)):
            return True
        return metadata is not None and not remote_allowed(metadata)
    return not local('Last-Session.md', source_meta) or local('Threads.md', threads_meta)


def _known_open_item(known, item):
    """Match a whole item at a line, label, list or sentence boundary."""
    if item not in known:
        return False
    return re.search(r'(?m)(?:^[ \t]*(?:(?:[-*+]|\d{1,3}[.)])[ \t]+(?:\[ \][ \t]+)?)?(?:\*\*[^*\n]{1,48}\*\*:?[ \t]*)?|[.!?:][ \t]+)'
                     + re.escape(item) + r'(?=[ \t]*(?:\(kart:|$))', known) is not None


def _new_open_items(existing, found):
    known = (existing or '').replace('\r\n', '\n')
    # Parked work is still open. Closed work can reopen.
    parked, known = [known[a:b] for a, b in parked_sections(known)], without_parked(known)
    active, closed = thread_section(known)
    known = '\n'.join([known[active or 0:closed], *parked])
    # A previously carried line counts even below an unclosed fence.
    known = '\n'.join([*CARRIED.findall(known), _held_text(known)])
    fresh = {}
    for heading, item in found:
        if item not in fresh and not _known_open_item(known, item):
            fresh[item] = (heading, item)
    return list(fresh.values())


def _carry_open_items(target, vault, found, archive_relative):
    existing, _ = _destination(target, vault, 'Threads.md')
    fresh = _new_open_items(existing, found)
    if not fresh:
        return 0
    content = existing if existing is not None else STARTERS['Threads.md']
    newline = '\r\n' if '\r\n' in content else '\n'
    labels = [one_line(HTML_COMMENT.sub('', heading.lstrip('#'))).strip() for heading, _ in fresh]
    lines = ''.join(f'- Açık: {item} (kart: {label}; arşiv: `{archive_relative}`)' + newline
                    for label, (_, item) in zip(labels, fresh))
    starts = _line_starts(content, headings(content, 3))
    active, closed = thread_section(content)
    # Only the topic in the section the opening shows: one moved to the closed section stays closed.
    end_active = len(content) if closed is None else closed
    own = [start for start in starts if (active or 0) <= start < end_active
           and unicodedata.normalize('NFC', content[start:].split('\n', 1)[0].rstrip('\r \t')) == OPEN_HEADING]
    if own:
        start = own[0]
        boundaries = starts + _line_starts(content, headings(content, 2) + headings(content, 1))
        end = min((pos for pos in boundaries if pos > start), default=len(content))
        body = content[start:end]
        trimmed = body.rstrip('\r\n')
        content = content[:start] + trimmed + newline + lines + body[len(trimmed):][len(newline):] + content[end:]
    else:
        block = OPEN_HEADING + newline + lines
        if active is not None:
            title, lf, section = content[active:closed].partition('\n')
            if unicodedata.normalize('NFC', section.strip()) == 'Henüz açık bir konu kaydedilmedi.':
                content = content[:active] + title + lf + content[active + len(title + lf + section):]
                closed = None if closed is None else active + len(title + lf)
        if closed is not None:
            content = content[:closed].rstrip('\r\n') + newline * 2 + block + newline + content[closed:]
        else:
            content = content.rstrip('\r\n') + newline * 2 + block
    _write_over(target / 'Threads.md', None if existing is None else existing.encode('utf-8'), content)
    return len(fresh)


def _copy_metadata(text):
    from beyin_v3_sync import parse
    from beyin_v3 import _rejected_inference, _untrusted
    try:
        metadata, _ = parse(text)
    except (ValueError, TypeError):
        return None
    # A copied line must never broaden the source's local visibility or trust policy.
    if (metadata.get('visibility', 'internal') in ('internal', 'public')
            and not _untrusted(metadata) and not _rejected_inference(metadata)):
        return metadata


def _archive_private(text):
    """Read only the archive header. The body may quote a merge conflict."""
    from beyin_v3 import effective_visibility
    from beyin_v3_sync import parse
    # The front matter exactly as sync delimits it, so both read the same metadata.
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].lstrip('\ufeff').strip() != '---':
        return False
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        return False
    try:
        metadata, _ = parse(''.join(lines[:end + 1]))
    except (ValueError, TypeError, RecursionError):
        return False
    return effective_visibility(metadata) == 'private'


def _archive_in_conflict(text):
    """True when a merge stopped in this archive: two computers' records stand between git's markers. A merge
    example quoted in moved text holds no record, so it does not count."""
    lines = iter(text.splitlines())
    inside = False
    for line in lines:
        if line.startswith(('<<<<<<<', '>>>>>>>')):
            inside = line.startswith('<<<<<<<')
        elif inside and line.startswith(RECORD_START):
            # A merge example quoted inside a record closes nothing.
            return any(rest.startswith('>>>>>>>') for rest in lines)
    return False


def _archive_text(vault, relative):
    path = vault / relative
    if not _present(path, vault, 'companion archive'):
        raise ValueError('companion archive must be a real UTF-8 file inside the vault')
    return path.read_bytes().decode('utf-8')


def _os_reason(exc):
    """Why a read or write failed, without the temporary file names the raw message carries."""
    return 'file could not be read or written: ' + (exc.strerror or str(exc))


def _current_bytes(path):
    """None means absent. False means locked, so neither bytes nor absence can match."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except PermissionError:
        return False


def _undo(path, previous, written):
    """Undo only our own write, never an intervening edit."""
    def ours():
        if path.read_bytes() != written.encode('utf-8'):
            raise ValueError('changed')

    if path.exists() and path.read_bytes() == written.encode('utf-8'):
        if previous is None:
            with suppress(OSError, ValueError):
                remove_file(path, recheck=ours)
        else:
            _write(path, previous.decode('utf-8'))


def _new_decisions(existing, found, source_relative):
    known = set(DECISION_KEY.findall(existing or ''))
    fresh = []
    for heading, line in found:
        key = _hash(json.dumps([source_relative, heading, line], ensure_ascii=False))
        if key not in known:
            known.add(key)
            fresh.append((heading, line, key))
    return fresh


def _record_decisions(target, vault, found, archive_relative, newline, source_relative=None, written=None):
    """Append each source/card/line once, without losing identical decisions in other cards. `written`
    receives what the caller needs to undo the append."""
    path = target / DECISIONS
    previous = path.read_bytes() if _present(path, vault, 'decision ledger') else None
    existing = previous.decode('utf-8') if previous is not None else None
    fresh = _new_decisions(existing, found, source_relative or archive_relative)
    if not fresh:
        return 0
    if existing is None:
        existing = newline.join([
            '---', '{"kind": "note", "visibility": "internal", "remote_allowed": false, "title": "Kararlar"}', '---', '# Kararlar', '',
            '`beyin.py companion-compact` arşive taşıdığı kartlardaki karar satırlarını buraya, kartın başlığı '
            've arşiv yoluyla kelimesi kelimesine ekler. Dosya yalnız eklenerek büyür; elle düzenleyebilirsin.', ''])
    else:
        newline = '\r\n' if '\r\n' in existing else '\n'
        if not existing.endswith('\n'):
            existing += newline
    added = []
    for heading, group in groupby(fresh, key=lambda row: row[0]):
        group = list(group)
        added.append(newline + ''.join('<!-- beyin-decision: ' + key + ' -->' + newline for _, _, key in group))
        added.append((heading if heading else '## (başlıksız)') + newline + 'Arşiv: `' + archive_relative + '`' + newline)
        added.extend(line.replace('\n', newline) + newline for _, line, _ in group)
    text = existing + ''.join(added)
    _write_over(path, previous, text)
    if written is not None:
        written.append((path, previous, text))
    return len(fresh)


def _write_over(path, previous, text):
    if _current_bytes(path) != previous:
        raise NoteReplacementRefused(path.name + ' changed during compaction')
    _write(path, text)


def _inside(path, vault):
    cursor = path
    while cursor != vault and cursor != cursor.parent:
        if cursor.is_symlink():
            raise ValueError('symlink in companion archive path')
        cursor = cursor.parent
    if not path.resolve().is_relative_to(vault):
        raise ValueError('companion archive escapes vault')


def _previous_backup(backup, locations):
    return locations.get(_hash(backup))


@contextmanager
def _compact_lock(target, timeout=10.0, step=0.1):
    """Never unlink the lock. Another writer could lock a different inode."""
    lock_path = Path(target).resolve() / LOCK_NAME
    try:
        if lock_path.is_symlink():
            raise OSError('compaction lock must not be a symlink')
        handle = lock_path.open('a+b')
    except OSError as exc:
        raise _LockError(f'cannot open compaction lock {lock_path}: {exc}') from exc

    deadline = time.monotonic() + timeout
    acquired = False
    def lock(posix, windows):
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), getattr(msvcrt, windows), 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), getattr(fcntl, posix) | fcntl.LOCK_NB)
    try:
        while not acquired:
            try:
                lock('LOCK_EX', 'LK_NBLCK')
                acquired = True
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise _LockError(f'cannot use compaction lock {lock_path}: {exc}') from exc
                if time.monotonic() >= deadline:
                    raise TimeoutError('vault compaction lock busy; wait for completion') from None
                time.sleep(step)
        yield
    finally:
        with suppress(OSError):
            if acquired:
                lock('LOCK_UN', 'LK_UNLCK')
        with suppress(OSError):
            handle.close()


def compact(vault, state, dry_run=False, now=None, protected_owners=None, overrides=None):
    if overrides is not None and not dry_run:
        raise ValueError('overrides are only supported in dry_run mode')
    vault = Path(vault).resolve()
    from beyin_v3_companion import enabled
    if not enabled(vault):
        return {'status': 'off', 'part': 'seed/companion', 'files': {}}
    target = directory(vault, strict=True)
    if target is None:
        return {'status': 'needs_attention', 'reason': 'Multiple companion directories; nothing moved.', 'files': {}}
    configured, valid = read_limits(state)
    if not valid:
        # The user chose limits that can no longer be read; moving text by the defaults
        # could archive far more than they wanted.
        return {'status': 'needs_attention', 'files': {}, 'limits_file': 'invalid',
                'reason': 'companion-limits.json in the runtime state is invalid; nothing moved. Fix or remove it first.'}
    if dry_run:
        return _compact_files(vault, target, configured, dry_run=True, now=now, state=state,
                              protected_owners=protected_owners, overrides=overrides)
    # The lock lives beside the files it protects: an uninitialized vault must not gain a folder for it.
    if not target.is_dir():
        return {'status': 'within_limit', 'directory': target.relative_to(vault).as_posix(), 'files': {},
                'dry_run': False, 'limits_file': 'ok', 'deleted_chars': 0, 'model_calls': False}
    with ExitStack() as guard:
        # All note writers share the vault lock. Older compactors take only the inner one.
        try:
            guard.enter_context(vault_locked(vault))
        except NoteConflict as exc:
            return {'status': 'conflict', 'reason': str(exc), 'files': {}}
        except (OSError, ValueError) as exc:
            return {'status': 'needs_attention', 'reason': 'cannot acquire note lock: ' + str(exc), 'files': {}}
        try:
            with _compact_lock(target):
                return _compact_files(vault, target, configured, dry_run=False, now=now, state=state,
                                      protected_owners=protected_owners)
        except TimeoutError as exc:
            return {'status': 'conflict', 'reason': str(exc), 'files': {}}
        except _LockError as exc:
            return {'status': 'needs_attention', 'reason': str(exc), 'files': {}}


def _compact_files(vault, target, configured, dry_run=False, now=None, state=None,
                   protected_owners=None, overrides=None):
    now = now or datetime.now(timezone.utc)
    # The archive month and the open-item window follow the local day, like the card headings and daily/v3 (#149).
    now = now.astimezone() if now.tzinfo else now
    month = now.strftime('%Y-%m')
    relative = target.relative_to(vault).as_posix()
    archive_folder = archive_directory(target)
    try:
        from beyin_v3_parallel import active_session_keys
        active_keys = active_session_keys(state, vault=vault, now=now.timestamp())
    except Exception:
        active_keys = None

    def compact_file(name):
        path = target / name
        limit = configured[name]

        preview = dry_run and overrides and name in overrides
        if path.is_symlink() or ((not preview or path.exists()) and not path.is_file()):
            return None
        _inside(path, vault)
        if preview:
            text = overrides[name]
        else:
            # Before the card leaves: if this fails the card stays live and the next run reuses the archive copy.
            try:
                raw = path.read_bytes()
                text = raw.decode('utf-8')
            except PermissionError as exc:
                # One file another program holds must not cost the report for the others.
                return {'status': 'needs_attention', 'reason': _os_reason(exc) + '; nothing moved', 'limit': limit}
            except UnicodeDecodeError:
                return {'status': 'needs_attention', 'reason': 'not UTF-8; nothing moved', 'limit': limit}
        chars = companion_chars(name, text)
        report = {'chars': chars, 'limit': limit}

        def refused(reason):
            return dict(report, status='needs_attention', reason=reason)

        written = []

        def conflict():
            # Keep carried items. Retries deduplicate them.
            for entry in reversed(written):
                _undo(*entry)
            for key in ('backup', 'decisions_added'):
                report.pop(key, None)
            return dict(report, status='conflict', reason='file changed during compaction; nothing moved, retry')

        if not limit or chars <= limit:
            return dict(report, status='within_limit' if limit else 'limit_off')
        from beyin_v3_sync import _has_conflict_markers
        if _has_conflict_markers(text):
            # Moving the markers into the private archive would make the live file look resolved.
            return refused('unresolved git conflict markers; nothing moved, resolve the merge first')
        if active_keys is None and name == 'Last-Session.md':
            # A running session's card must not move on a guess (#759).
            return refused('running sessions could not be read; nothing moved')
        archive_name = f'{Path(name).stem}-{month}.md'
        archive_relative = f'{relative}/{archive_folder}/{archive_name}'
        goal = limit * 7 // 10 if name == 'Last-Session.md' else limit
        result = plan(text, name, goal, POINTER.format(archive_relative), active_keys, protected_owners, now)
        report.update(archive=archive_relative)
        # A file that stays over the limit is rewritten by the agent next, which may summarize: its full
        # remaining text goes to the archive first, so the rewrite is never the only copy of anything.
        backup = text
        if result is not None:
            after = companion_chars(name, result['live'])
            report.update(chars_after=after, moved_chars=result['moved_chars'], moved_entries=result['moved_entries'],
                          moved_history=result['moved_history'], within_limit_after=after <= limit)
            backup = result['live'] if after > limit else None
        if backup is not None:
            deferred_cards = _deferred_active_cards(backup, name, limit, active_keys, protected_owners, now)
            if deferred_cards and result is None:
                return dict(report, status='deferred_active_sessions', protected_cards=deferred_cards,
                            reason='Taşınabilir içerik yok; kartlar süren oturumlara ait ya da son iki saatte yazılmış, sonra arşivlenecek.')
            if deferred_cards:  # No move or backup, so an old archive need not even be read.
                report.update(protected_cards=deferred_cards)
                backup = None

        found, carried = [], []
        metadata = _copy_metadata(text) if result is not None else None
        if metadata is not None:
            # shortcut: a move an older version left between its ledger and live writes is recorded once more on
            # retry; its record named only the body heading, so skipping it could drop another card's decision.
            found = decisions(text, result['moved_lines'], checkpoint_cards=name == 'Last-Session.md')
        try:
            if found:
                ledger_text, _ = _destination(target, vault, DECISIONS)
            if metadata is not None and name == 'Last-Session.md':
                carried = open_items(text, result['moved_lines'], now)
            if carried:
                preview = overrides.get('Threads.md') if dry_run and overrides else None
                threads_text, threads_meta = _destination(target, vault, 'Threads.md', preview)
        except (ValueError, OSError) as exc:
            return refused(str(exc) + '; nothing moved')
        if carried and not _carry_policy_allowed(vault, target, metadata, threads_meta):
            carried = []
        if dry_run:
            if found:
                report.update(decisions_planned=len(found))
            if carried:
                report.update(open_items_planned=len(_new_open_items(threads_text, carried)))
            if backup is not None:
                report.update(backup='planned')
            if result is None:
                return dict(report, status='needs_rewrite',
                            reason='No Previous/Closed section and no older dated entry to move; a real run backs '
                                   'up the full file to the archive first. Then rewrite the file within the limit.')
            return dict(report, status='planned')
        archive = target / archive_folder / archive_name
        _inside(archive, vault)
        try:
            previous = archive.read_bytes() if archive.exists() else None
            existing = previous.decode('utf-8') if previous is not None else None
        except PermissionError as exc:
            return refused(_os_reason(exc) + '; nothing moved')
        except UnicodeDecodeError:
            return refused('existing archive is not UTF-8; nothing moved')
        if existing and _archive_in_conflict(existing):
            return refused('unresolved git conflict markers in the archive; nothing moved, resolve the merge first')
        newline = result['newline'] if result else '\r\n' if '\r\n' in text else '\n'
        utc_now = now.astimezone(timezone.utc) if now.tzinfo else now
        heading = '## ' + utc_now.strftime('%Y-%m-%d %H:%M UTC') + ', ' + name + ', '
        source = _source(target, name, vault)
        locations = {}
        try:
            moves, _ = _archive_history(target, name, vault, now, backup, locations, current=existing)
        except (ValueError, UnicodeError, OSError) as exc:
            return refused(str(exc) + '; nothing moved')
        added, reused, previous_backup = [], None, None
        if result is not None:
            # Identity follows the exact moved payload, so unrelated live edits and a new month
            # do not turn a retry into a new archive operation.
            identity = _hash(json.dumps([source, _hash(result['archive'])], ensure_ascii=False))
            committed = moves.get(identity)
            replanned = (plan(text, name, goal, POINTER.format(committed[1]), active_keys, protected_owners, now)
                         if committed is not None and _relink_variant(committed[0], result['archive'], relative)
                         else None)
            if replanned is not None and replanned['archive'] == result['archive']:
                # A retry in another month must point at the archive that holds the text.
                archive_relative = reused = committed[1]
                result = replanned
                after = companion_chars(name, result['live'])
                report.update(archive=archive_relative, chars_after=after, within_limit_after=after <= limit)
                backup = None if report['within_limit_after'] or report.get('protected_cards') else result['live']
                if backup is not None and _hash(backup) not in locations:
                    # The scan above rebuilt only the pre-retry backup's delta; look up this one.
                    _archive_history(target, name, vault, now, backup, locations)
            else:
                added.append(newline + heading + str(result['moved_chars']) + ' karakter taşındı' + newline + newline
                             + _record('move', source, identity, relink_for_archive(result['archive'], text, relative),
                                       newline))
        if backup is not None:
            previous_backup = _previous_backup(backup, locations)
            if previous_backup is not None:
                report.update(backup='exists', backup_archive=previous_backup)
                if result is None:
                    report.update(archive=previous_backup)
            else:
                kind, record = _backup_record(backup, source, existing, newline)
                marker = (BACKUP if kind == 'full' else DELTA_BACKUP).format(len(backup))
                added.append(newline + heading + marker + newline + newline + record)
                report.update(backup='written', backup_format=kind, backup_archive=archive.relative_to(vault).as_posix())
        # Check every archive we rely on, even when no new record is needed.
        # Moved text and backups are kept only in the archive; one that is no longer private
        # (another tool, a synced device, an edit) would serve them as automatic context.
        current_relative = archive.relative_to(vault).as_posix()
        relied_on = {current_relative} if added and existing is not None else set()
        relied_on.update(other for other in (reused, previous_backup) if other is not None)
        try:
            exposed = sorted(other for other in relied_on if not _archive_private(
                existing if other == current_relative and existing is not None else _archive_text(vault, other)))
        except (ValueError, UnicodeError, OSError) as exc:
            return refused(str(exc) + '; nothing moved')
        if exposed:
            report.pop('backup', None)
            return refused('existing archive is not visibility: private (' + ', '.join(exposed) + '); nothing moved. '
                           'Mark it private or move it out of the archive folder, then retry.')
        if result is not None and (added or found or carried):
            try:
                with staged_note(path, b'', expected_exists=True):
                    pass
                if added and found and _new_decisions(ledger_text, found, f'{relative}/{name}'):
                    with staged_note(target / DECISIONS, b'', expected_exists=ledger_text is not None):
                        pass
                if added and carried and _new_open_items(threads_text, carried):
                    with staged_note(target / 'Threads.md', b'', expected_exists=threads_text is not None):
                        pass
            except OSError as exc:
                return {'status': 'needs_attention', 'chars': chars, 'limit': limit,
                        'reason': str(exc) + '; nothing moved'}
        if added:
            if existing is None:
                existing = newline.join([
                    '---', '{"kind": "note", "visibility": "private", "title": "' + name + ' arşivi ' + month + '"}', '---',
                    '# ' + name + ' arşivi: ' + month, '',
                    '`beyin.py companion-compact` bu dosyaya yalnız ekleme yapar. Taşınan metin kelimesi kelimesine '
                    'korunur (yalnız `../` ile başlayan bağlantılara arşiv klasörü için bir `../` eklenir), '
                    'hiçbir şey silinmez. `visibility: private` olduğu için otomatik bağlama girmez; '
                    'gerektiğinde bu dosyayı doğrudan aç.', ''])
            elif not existing.endswith('\n'):
                existing += newline
            archive_written = existing + ''.join(added)
            if _current_bytes(path) != raw or _current_bytes(archive) != previous:
                return conflict()
            try:
                _write(archive, archive_written)
            except PermissionError as exc:
                for key in ('backup', 'backup_format', 'backup_archive'):
                    report.pop(key, None)
                return refused(_os_reason(exc) + '; nothing moved')
            written.append((archive, previous, archive_written))
        if _current_bytes(path) != raw:
            return conflict()
        if result is None:
            return dict(report, status='needs_rewrite',
                        reason='No Previous/Closed section and no older dated entry to move; full file backed up to '
                               'the archive. Rewrite the file within the limit.')
        if found:
            try:
                report.update(decisions_added=_record_decisions(target, vault, found, archive_relative,
                                                               result['newline'], source_relative=f'{relative}/{name}',
                                                               written=written))
            except (PermissionError, NoteReplacementRefused) as exc:
                return refused(_os_reason(exc) + '; card kept live, retry')
        if carried:
            try:
                report.update(open_items_carried=_carry_open_items(target, vault, carried, archive_relative))
            except (ValueError, UnicodeError, OSError) as exc:
                return refused(str(exc) + '; card kept live, retry')
        if _current_bytes(path) != raw:
            return conflict()
        try:
            _write(path, result['live'])
        except NoteReplacementRefused:
            if _current_bytes(path) != raw:
                return conflict()
            raise
        except PermissionError as exc:
            return refused(_os_reason(exc) + '; card kept live, retry')
        return dict(report, status='compacted')

    files = {name: report for name in LIMITS if (report := compact_file(name))}
    statuses = {entry['status'] for entry in files.values()}
    still_over = any(entry.get('within_limit_after') is False and not entry.get('protected_cards')
                     for entry in files.values())
    status = ('conflict' if 'conflict' in statuses else
              'needs_attention' if 'needs_attention' in statuses else
              'dry_run' if dry_run else
              'needs_rewrite' if 'needs_rewrite' in statuses or still_over else
              'compacted' if 'compacted' in statuses else
              'deferred_active_sessions' if 'deferred_active_sessions' in statuses else
              'within_limit')
    return {'status': status, 'directory': relative, 'files': files, 'dry_run': bool(dry_run),
            'limits_file': 'ok', 'deleted_chars': 0, 'model_calls': False}
