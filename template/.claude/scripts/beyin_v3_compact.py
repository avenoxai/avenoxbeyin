"""Lossless size control for the two companion handoff files (#96): rotate, never delete.

Runs only as the explicit `beyin.py companion-compact` command: no timer, no model call,
no interpretation of the text. When Last-Session.md or Threads.md is over its limit, the
Previous/Closed history section and then the oldest dated entries move verbatim into a
private monthly archive beside the companion files, until the file fits. The newest entry
of every container (the handoff, each thread) always stays. Every line either stays or
moves; nothing is rewritten, summarized or dropped, except that a plain link starting with
`../` or `./` in moved text gets an extra `../` so it reaches the same file from Arşiv/ (#1289).

Decision lines (`**Karar:**`, `**Karar (Ad):**`, `**Decision:**`) in the moved text are also
copied, verbatim and once each, to Kararlar.md beside the companion files with the heading of
the card they came from, so a decision stays in plain sight after its card is archived.

Open-work lines (`**Açık:**`, `**Açık iş:**`, `**Open:**`) of a recent Last-Session card are
carried the same way into Threads.md, under one active topic, before the card leaves the live
file: the archive is private and stays out of search and the opening, so an open item written
only on its card would otherwise reach no later session (#1400).
"""
import bisect
from contextlib import contextmanager, ExitStack
from datetime import datetime, timedelta, timezone
import difflib
import errno
import os
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import time
import unicodedata
from urllib.parse import unquote

from beyin_v3_companion import (LIMITS, PARKED_THREADS, STARTERS, THREAD_CHECKPOINT_MARKER, THREAD_FIELD, companion_chars,
                                 directory, headings, item_line_fence, parked_sections, read_limits, thread_section,
                                 without_parked)
from beyin_v3_note_metadata import NoteReplacementRefused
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
# Below the heading of a card its session replaced; only a person's edit kept it. Its open work and its
# decisions are the old ones, so they are not carried.
REPLACED_CARD = '<!-- beyin-checkpoint-replaced -->'
# Month names for dates written out as `12 Ekim 2026` or `12 October 2026`; `12.10.2026` is
# the same day. A day range such as `4→5 Ekim 2026` or `26-27.09.2026` dates the entry by its last day.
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
# The same section names the context extractor already treats as history.
HISTORY = {'Last-Session.md': re.compile(r'(?i)## (?:Previous|Önceki)'),
           'Threads.md': re.compile(r'(?i)## (?:Closed|Kapan(?!ma\w|aca)|Kapalı)')}
# Headings up to this level are containers, never entries: Last-Session cards sit under
# its title; in Threads every ### heading is a thread whose newest update stays.
CONTAINER = {'Last-Session.md': 1, 'Threads.md': 3}
# A dated line directly under the Active section (or the title) may be a whole thread,
# not an update of one, so in Threads only updates inside a named thread heading move.
ACTIVE = re.compile(r'(?i)#{1,2}[ \t]+(?:Active|Aktif|Açık|Acik|Open)|#[ \t]')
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
DECISION = re.compile(r'[ \t]*(?:[-*+][ \t]+(?:\[[ xX]\][ \t]+)?)?\*\*(?:Karar(?:[ \t]+\d+)?(?:[ \t]+\([^*\n)]{1,40}\))?|Decision):[ \t]*\*\*', re.I)
DECISION_KEY = re.compile(r'<!-- beyin-decision: ([0-9a-f]{64}) -->')
# A card's open-work line: `**Açık:**`, `**Açık iş:**`, `**Open:**` (colon inside or after the bold).
# The label ends at a word boundary, so `**Açıklama:**` and `**Opening:**` are not open work, and
# only these words extend it: `**Açık kaynak:**` is a license, not open work.
OPEN_WORDS = r'iş|işler|is|isler|kalan|items?|work|tasks?|görevler|gorevler|maddeler'
# A task item may carry the label: an unticked box is open work, a ticked one is finished.
OPEN_ITEM = re.compile(r'[ \t]*(?:[-*+][ \t]+(?:\[ \][ \t]+)?)?\*\*(?:A[çÇc][ıiI]k|Open)(?:[ \t]+(?:' + OPEN_WORDS + r')){0,2}'
                       r'(?![^\W\d_])'
                       r'(?::\*\*|\*\*:)[ \t]*(?:(\S[^\n]*?)[ \t]*)?$', re.I)
OPEN_HEADING = "### Last-Session'dan taşınan açık işler"
# Every break str.splitlines() makes besides LF. A carried item or card label keeps none of them:
# headings() would read a heading after one, in the middle of a Threads.md line.
LINE_BREAKS = re.compile('[\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]')
# A value that says there is nothing open (`**Açık:** yok.`, `(yok)`, `Açık iş yok!`), compared whole
# after the Turkish dotted/dotless i is folded, trailing punctuation, enclosing parentheses and a
# leading open-work label dropped; `yok şimdilik` is still carried.
OPEN_PLACEHOLDERS = {'yok', 'none', 'n/a', '-', '—', '–', 'hiç', 'kalmadi', 'nothing'}
OPEN_PLACEHOLDER_LABEL = re.compile(r'(?:açik|acik|open)(?:[ \t]+(?:' + OPEN_WORDS + r')){0,2}[ \t]+')
CHECKED_BOX = re.compile(r'\[[xX]\](?:[ \t]|$)')  # a checked task box; `[x](url)` is a link
# A list item that is a card field (`- **Dosyalar:** ...`) or a thematic break ends an open list.
CARD_FIELD = re.compile(r'\*\*[^*\n]{1,48}(?::\*\*|\*\*:)')
RULE = re.compile(r'[ \t]{0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$')
HTML_COMMENT = re.compile(r'[ \t]*<!--.*?-->')
# A line _carry_open_items wrote itself.
CARRIED = re.compile(r'(?m)^- Açık: .*; arşiv: `[^`\n]*`\)$')
# Only cards dated within this many days of the run carry their open work: a first compaction of
# a long history must not fill the opening's topics with stale items. Older cards stay verbatim
# in the archive.
OPEN_CARRY_DAYS = 14

# A record header is one line: RECORD_START, a JSON object, RECORD_HEADER_END, then \r?\n.
RECORD_START = '<!-- beyin-compact-v1: '
RECORD_HEADER_END = ' -->'
RECORD_END = '<!-- /beyin-compact-v1 -->'
RECORD_CLOSING = re.compile(r'\r?\n' + re.escape(RECORD_END))
DELTA_BACKUP = '{} karakter fark yedeği (needs_rewrite)'
# Per monthly archive, the work spent on header lines that do not verify and on text rebuilt
# from delta records may reach this many characters plus a few times the archive's own length.
# Past it a header is plain text and a delta is unresolved: one more copy, never lost text.
ARCHIVE_WORK_CHARS = 16 * 1024 * 1024
# A line diff runs under the shared note-writer lock. Beyond this many changed lines a
# complete copy is written instead; it is larger but never slow and never lossy (#596).
DELTA_MAX_LINES = 20000
_UNREAD = object()


def _hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def archive_directory(target):
    """Name of the archive folder beside the companion files: an existing one, else `Arşiv` (#1269).

    `Arşiv` wins when it exists, and two alternatives are not guessed between. The name comes back as the
    folder spells it: `archive` answers to `Archive`, and an NFD `Arşiv` from a Mac to `Arşiv`, on macOS
    and Windows only, and a Linux machine that shares the vault would open a second folder.
    """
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
    """Self-contained commit: metadata and payload share the archive's atomic write."""
    metadata = dict(kind=kind, source=source, id=identity, chars=len(payload), sha256=_hash(payload))
    return ('<!-- beyin-compact-v1: ' + json.dumps(metadata, ensure_ascii=False) + ' -->' + newline
            + payload + newline + RECORD_END + newline)


def _apply_delta(base, parts, limit=None):
    """Rebuild a version from ordered [start, end] slices of `base` and literal strings.

    With `limit`, a version longer than `limit` characters is refused before it is built:
    every part is checked first, so a refused delta copies nothing.
    """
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
            return candidate, stop, marker.group()
    return None


def _archive_headers(content):
    """(start, metadata JSON, payload start) of each record header line, in order, never overlapping.

    One pass over the archive: a line full of RECORD_START copies without a closing costs its
    length once, not once per copy, so a crafted archive line cannot stall a compaction that
    holds the note lock. A header line starts with RECORD_START, ends with RECORD_HEADER_END
    and an optional CR before its LF, and holds `{...}` of at least three characters between.
    """
    position, line_end = 0, -1
    while True:
        start = content.find(RECORD_START, position)
        if start < 0:
            return
        if start > line_end:
            line_end = content.find('\n', start)
            if line_end < 0:
                return  # A header needs its line end, and no later line has one either.
        stop = (line_end - 1 if content.startswith('\r', line_end - 1) else line_end) - len(RECORD_HEADER_END)
        first = start + len(RECORD_START)
        if (stop - first >= 3 and content.startswith(RECORD_HEADER_END, stop)
                and content[first] == '{' and content[stop - 1] == '}'):
            yield start, content[first:stop], line_end + 1
            position = line_end + 1
        else:
            position = start + 1


def _records(content, source, restore=None):
    """Verified records of ONE monthly archive for `source`: (moves, versions, latest_full, gaps).

    A record counts only when its length, closing line and SHA-256 all check out; a
    marker inside a verified payload is text, not a record. A delta resolves only
    against a full record of the same file, so every monthly archive restores on its
    own and a damaged or missing base is a cache miss, never a backup. `gaps` are the
    stretches of text between verified records, where a legacy (pre-record) backup may sit.

    Deltas are rebuilt only for the identities in `restore` (a compaction asks for the one
    backup it is about to write), or all of them with restore=None (the offline recovery tool).
    Verified records cost their own length once. Header lines that fail to verify, and the
    deltas a compaction rebuilds, each get a budget per archive (ARCHIVE_WORK_CHARS plus a few
    times the archive's length), so a crafted archive cannot stall a compaction that holds the
    note lock. Damaged real records cost about three times their own length and stay inside it.
    Once the header budget is spent, every later header is plain text, because telling a real
    record from a crafted one costs a hash; a delta refused for its size copies nothing.
    """
    moves, fulls, deltas, spans = {}, {}, [], []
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
            # Look for the closing before copying anything: a header alone never costs a slice.
            closing = next((newline + RECORD_END for newline in ('\n', '\r\n')
                            if content.startswith(newline + RECORD_END, stop)), None)
            verified = None
            if closing is not None:
                payload = content[body:stop]
                if _hash(payload) == digest:
                    verified = payload, stop, closing
                else:
                    budget -= size
            if verified is None:
                verified = _newline_equivalent_record(content, body, size, digest)
                if verified is None:
                    budget -= min(len(content) - body, 2 * size + 2 + len(RECORD_END))
                    continue
            payload, stop, closing = verified
            end = stop + len(closing)
            spans.append((header_start, end))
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
            # A written delta copies disjoint slices of its base plus literals from its own
            # payload, so it is never longer than both together; a longer one is not a backup.
            limit = len(base) + len(payload)
            restored = _apply_delta(base, delta['parts'], limit if budget is None else min(limit, budget))
            if budget is not None:
                budget -= len(restored)
            if _hash(restored) == identity:
                versions.setdefault(identity, restored)
        except (KeyError, TypeError, ValueError, RecursionError):
            continue  # A missing, damaged or other-month base cannot authorize deduplication.
    outside, cursor = [], 0
    for start, stop in spans:
        outside.append(content[cursor:start])
        cursor = stop
    outside.append(content[cursor:])
    return moves, versions, latest_full, outside


def _archive_files(target, name, vault, now=None, current=_UNREAD):
    """(path, text) of the monthly archives a lookup may read, nearest month first.

    Compaction holds the shared note-writer lock, so with `now` this is the current
    month (the file the run appends to; pass its text as `current` when already read),
    the next one (see below) and at most BACKUP_LOOKBACK_MONTHS earlier months within BACKUP_LOOKBACK_BYTES,
    the bound #460 set. Anything outside is a cache miss: the run writes one more
    copy and never loses text. now=None reads every month; only the offline,
    read-only recovery tool uses that.
    """
    archives = target / archive_directory(target)
    stem = Path(name).stem
    if now is None:
        paths = sorted(archives.glob(stem + '-????-??.md'), reverse=True)
    else:
        month_number = now.year * 12 + now.month - 1
        paths = []
        # The archive is named by the local month, `now` may be UTC: at a month's edge that is one month ahead.
        for offset in (0, -1, *range(1, BACKUP_LOOKBACK_MONTHS + 1)):
            year, month = divmod(month_number - offset, 12)
            paths.append(archives / f'{stem}-{year:04d}-{month + 1:02d}.md')
    remaining, found = BACKUP_LOOKBACK_BYTES, []
    for index, path in enumerate(paths):
        if now is not None and index == 0 and current is not _UNREAD:
            if current is not None:
                found.append((path, current))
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
            found.append((path, raw.decode('utf-8')))
        except (OSError, UnicodeError, ValueError):
            continue
    return found


def _archive_history(target, name, vault, now=None, backup=None, locations=None, current=_UNREAD):
    """Verified moves and restorable versions in the archives `_archive_files` allows.

    Returns (moves, versions): a move id maps to (payload, archive path), a SHA-256 to
    its exact text. `locations` receives the nearest archive holding each version and
    a legacy full backup equal to `backup`. Legacy backups count as copies, never as
    delta bases. No state sidecar can get ahead of the archive. With `now` (a compaction),
    versions holds the complete records and, rebuilt from a delta, only `backup` itself.
    """
    source = _source(target, name, vault)
    locations = {} if locations is None else locations
    # Built once: a gap test per verified record must not copy the backup each time.
    needles = [BACKUP.format(len(backup)) + nl + nl + backup for nl in ('\n', '\r\n')] if backup is not None else []
    # Under the lock only the backup about to be written needs its delta rebuilt.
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
        # Bind a legacy payload to its backup heading; the same text in moved
        # history, inside a record or next to a bare marker is not a snapshot.
        if needles and any(needle in gap for gap in gaps for needle in needles):
            locations.setdefault(_hash(backup), relative)
    return moves, versions


def _delta_parts(base, backup):
    """Line-level [start, end] slices of `base` and literal strings that rebuild `backup`, or None."""
    old, new = base.splitlines(keepends=True), backup.splitlines(keepends=True)
    offsets = [0]
    for line in old:
        offsets.append(offsets[-1] + len(line))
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
    # Default autojunk keeps the matcher near-linear when blank or repeated lines are
    # common; it can only make a delta larger, and the result is verified below.
    for tag, a, b, c, d in difflib.SequenceMatcher(None, old_mid, new_mid).get_opcodes():
        if tag == 'equal':
            parts.append([offsets[head + a], offsets[head + b]])
        elif tag in ('replace', 'insert'):
            parts.append(''.join(new_mid[c:d]))
    if tail:
        parts.append([offsets[len(old) - tail], len(base)])
    return parts if _apply_delta(base, parts) == backup else None


def _backup_record(backup, source, current, newline):
    """('full' or 'delta', record) for a needs_rewrite backup (#168, #596).

    The first backup of a month is complete. A later one in the same monthly file is a
    delta against that file's latest complete record of the same source, and only when
    it is at most half the text's size; otherwise it is complete again and becomes the
    next base. A delta never depends on another month or on another delta.
    """
    identity = _hash(backup)
    if current is not None:
        _, versions, base_id, _ = _records(current, source, restore=())
        parts = _delta_parts(versions[base_id], backup) if base_id is not None else None
        if parts is not None:
            # Separate the outer list brackets from numeric range brackets so
            # Markdown does not see a wikilink. JSON string contents stay intact.
            encoded_parts = json.dumps(parts, ensure_ascii=False)
            delta = '{"base": ' + json.dumps(base_id) + ', "parts": [ ' + encoded_parts[1:-1] + ' ]}'
            if 2 * len(delta) <= len(backup):
                return 'delta', _record('delta', source, identity, delta, newline)
    return 'full', _record('full', source, identity, backup, newline)


class _LockError(Exception):
    pass


def _iso(match):
    """`2026-10-12` for a DATE match, written-out dates included; None for an impossible day."""
    try:
        if not match[1]:
            return datetime.strptime(match[0], '%Y-%m-%d').strftime('%Y-%m-%d')
        month = match[2].replace('İ', 'i').lower()
        return datetime(int(match[3]), MONTHS.get(month) or int(month), int(match[1])).strftime('%Y-%m-%d')
    except (KeyError, ValueError):
        return None


def stamp(line, heading=False):
    """(ISO date, time) of an entry-opening line, or None.

    The date (ISO, or written out as in MONTHS) must be among the first 48 characters and,
    outside headings, before any colon: `**Status:** active, 2026-10-01` is a field,
    `2026-09-24 14:05: ...` and `12 Ekim 2026: ...` are entries. A dotted date also opens the
    line outside headings: `- Ada 14.03.2021 doğumlu` is a fact, not an old update. One of a
    coming day dates a plan, as in companion.stamp (a day ahead may be another time zone's today).
    """
    text = unicodedata.normalize('NFC', line.strip())
    date = iso = None
    for date in DATE.finditer(text, 0, 48):
        iso = _iso(date)
        if '.' not in date[0] or iso and (heading or LEADING.match(text)) and (
                iso <= (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')):
            break
        iso = None  # "Fatura 15.01.2027 vadeli, 2026-12-20 onaylandı": the later date is the entry's
    if not iso:
        return None
    colon = text.find(':')
    if not heading and 0 <= colon < date.start():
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
    # CommonMark forbids a backtick in a backtick fence's info string; inline code
    # like ```code``` cannot swallow the cards and markers below it (#228).
    opened = FENCE.match(line)
    if opened and not (opened[1][0] == '`' and '`' in line[opened.end():]):
        return opened[1]
    return None


def _close_fence(line, fence):
    return re.match(r' {0,3}' + re.escape(fence[0]) + '{' + str(len(fence)) + r',}[ \t]*$', line)


# #1289: the archive sits one folder deeper (Arşiv/), so a moved link that starts with '../'
# or './' gets an extra '../' and still reaches the same file. Only the plainest form is rewritten:
# a one-line inline link or image `[text](../path)` / `![alt](<./a b.md> "title")` on a plain
# line of a paragraph the whole source parses the same way in any context. Everything else keeps
# its bytes: code, comments, HTML, math, block quotes, indented or list-nested blocks, reference
# definitions, footnotes, tables, wikilinks, autolinks, bare relative targets ('x.md')
# and targets that leave the vault. One unsure construct leaves the line, its paragraph or the
# whole file as main wrote it.
_LINK_HEAD = r'(?<![\\\[\]])(!?\[[^\[\]\\`<>\r\n]*\]\([ \t]*(?![ \t]))'  # no backtracking into the spaces
_LINK_TAIL = r'((?:[ \t]+"[^"\\`$|\r\n]*")?[ \t]*\))'
_RELINK_DEST = r'(<{prefix}[^<>\\&`$|\[\]\r\n]*>|{prefix}[^\s()<>\\&"`$|\[\]\x00-\x1f\x7f]*)'
_EXPLICIT_DEST = re.compile(_RELINK_DEST.format(prefix=r'\.\.?/'))
_LEGACY_RELINK = re.compile(_LINK_HEAD + _RELINK_DEST.format(prefix=r'\.\./') + _LINK_TAIL)
_ANY_LINK = re.compile(_LINK_HEAD + r'(<[^<>\\`$|\[\]\r\n]*>|[^\s()<>\\`$|\[\]\x00-\x1f\x7f]*)' + _LINK_TAIL)
# One pass per kind, so a false opening of one kind (say in code) cannot swallow a real one of
# another. `%%` and `$$` toggle, so their pairing is unsure: from the first one to the end.
_RELINK_OPAQUE = [re.compile(p, re.S | re.I) for p in (
    r'<!--.*?(?:-->|\Z)', r'<\?.*?(?:\?>|\Z)', r'<!\[CDATA\[.*?(?:\]\]>|\Z)', r'<![A-Za-z].*?(?:>|\Z)',
    r'<(?:script|pre|style|textarea)\b.*?(?:</(?:script|pre|style|textarea)>|\Z)', r'(?:%%|\$\$).*')]
_RELINK_CONTAINER = r'(?:[ \t>]|(?:[-*+]|\d{1,9}[.)])(?=[ \t]))*'
_RELINK_FENCE = re.compile('(' + _RELINK_CONTAINER + ')(?:`{3}|~{3})')
_RELINK_HTML = re.compile(_RELINK_CONTAINER + '<')
_RELINK_QUOTE = re.compile(_RELINK_CONTAINER + '>')
_RELINK_PLAIN = re.compile(r' {0,3}(?:(?:[-*+]|\d{1,9}[.)]) {1,4}(?=[^ \t]))*(?!(?:[-*+]|\d{1,9}[.)])[ \t])[^ \t>]')
# Left after one-line inline links are blanked out, any of these makes its whole paragraph unsure.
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
    # Consume the whole link, even for destinations we leave alone. Its title can contain
    # text shaped like another link, which must not become a separate match.
    return (_LEGACY_RELINK if legacy else _ANY_LINK).sub(target, line)


def _relink_safe(source):
    """Line texts that sit, at every occurrence in `source`, on a plain paragraph line."""
    source = source.removeprefix('\ufeff')
    lines = LINE.findall(source)
    if re.search(r'\r(?!\n)', source):
        return set()  # A bare CR is a line ending this scan does not see.
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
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
            # A quoted paragraph may continue on lines with no leading '>' until a blank line.
            quoted = quoted or bool(_RELINK_QUOTE.match(bare))
            if quoted or not _RELINK_PLAIN.match(bare):
                unsafe.add(index)
    found = {}
    for index, line in enumerate(lines):
        key = line.rstrip('\r\n')
        found[key] = found.get(key, True) and index not in unsafe
    return {key for key, safe in found.items() if safe}


def relink_for_archive(text, source, folder):
    """`text` (lines moved out of `source` in vault folder `folder`) with explicit relative links rebased for Arşiv/."""
    safe = _relink_safe(source) if '](' in text else ()
    depth = len(PurePosixPath(folder).parts)
    return ''.join(_relink_line(line, depth) if '](' in line and line.rstrip('\r\n') in safe else line
                   for line in LINE.findall(text))


def _relink_variant(committed, raw, folder):
    """Match verified move records, including those written before ./ targets were rebased."""
    depth, old, new = len(PurePosixPath(folder).parts), LINE.findall(committed), LINE.findall(raw)
    return len(old) == len(new) and all(
        a == b or a == _relink_line(b, depth) or a == _relink_line(b, depth, legacy=True)
        for a, b in zip(old, new)
    )


def _comment_masked_lines(lines):
    """Lines with HTML/Obsidian comments NUL-masked in document order while keeping fenced code lines."""
    from beyin_v3_passage import visible_lines
    bares = [line.rstrip('\r\n') for line in lines]
    return [raw if shown is None else shown for raw, shown in zip(bares, visible_lines(bares))]


def _clean_masked(shown, bare):
    """Collapse NUL comment masks to spaces without altering files that already contain literal NULs."""
    return re.sub(r'\x00+', ' ', shown) if '\x00' in shown and '\x00' not in bare else shown


def _checkpoint_ranges(lines, start):
    """Pair exact, unfenced writer delimiters, without crossing the next checkpoint."""
    ranges = {}
    pending = fence = None
    masked = _comment_masked_lines(lines)
    in_item = item_line_fence(masked)
    for index in range(start, len(lines)):
        bare = lines[index].rstrip('\r\n')
        shown = masked[index]
        if fence:
            if _close_fence(shown, fence):
                fence = None
            continue
        if in_item(index):
            continue
        fence = _open_fence(shown)
        if fence or 'beyin-checkpoint:' not in bare:
            continue
        opening = CHECKPOINT_CARD_START.fullmatch(bare) if _clean_masked(shown, bare).lstrip().startswith('## ') else None
        if opening:
            pending = index, opening[1].lower(), opening[2]
        elif pending and (ending := CHECKPOINT_CARD_END.fullmatch(bare)):
            first, key, owner = pending
            if ending[1] == owner:
                # A historical raw suffix does not identify an active session, but its
                # correctly delimited body must still be kept together during rotation.
                ranges[first] = index, key if re.fullmatch(r'[0-9a-f]{8}', key) else None, owner
            pending = None
    return ranges


def _topic_fields(lines, start):
    """Lines of a topic's only `**Sonraki adım:**` or `**Durum:**`, written as a paragraph of its own.

    The opening shows that field as the topic's current card, so it is not part of the dated update
    above it. Several fields of one kind belong to their updates; then none is singled out.
    """
    masked = _comment_masked_lines(lines)
    found, topic, fence, boundary, in_item = {}, None, None, True, item_line_fence(masked)
    for index in range(start, len(lines)):
        bare = lines[index].rstrip('\r\n')
        shown = masked[index]
        if fence:
            if _close_fence(shown, fence):
                fence = None
            continue
        inside = in_item(index)
        fence = None if inside else _open_fence(shown)
        if inside or fence:
            boundary = False
            continue
        clean = _clean_masked(shown, bare)
        if '\x00' in shown and '\x00' not in bare and not clean.strip():
            continue
        heading = HEADING.match(clean)
        if heading and len(heading[1]) <= CONTAINER['Threads.md']:
            topic = index
        elif field := THREAD_FIELD.match(clean):
            kind = 'status' if field[1].lower() in ('status', 'durum') else 'next'
            own = boundary and (clean.startswith('**') or clean[0].isalpha())
            found.setdefault((topic, kind), []).append(index if own else None)
        boundary = not clean.strip() or bool(heading)
    return {rows[0] for rows in found.values() if len(rows) == 1 and rows[0] is not None}


def blocks(lines, name):
    """Split lines into contiguous static, entry and history blocks; together they cover every line."""
    top, history = CONTAINER[name], HISTORY[name]
    found = []
    container = None
    fence = None
    in_history = in_parked = False
    boundary = True
    masked = _comment_masked_lines(lines)
    in_item = item_line_fence(masked)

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
    for index in range(start, len(lines)):
        if index <= checkpoint_end:
            continue  # All body headings are content through the matching owner close.
        bare = lines[index].rstrip('\r\n')
        shown = masked[index]
        if fence:
            if _close_fence(shown, fence):
                fence = None
            continue
        inside = in_item(index)
        fence = None if inside else _open_fence(shown)
        if inside or fence:
            boundary = False
            continue
        clean = _clean_masked(shown, bare)
        if '\x00' in shown and '\x00' not in bare and not clean.strip():
            continue
        # A dated heading opens a card (#118): up to the next heading of its own or a higher
        # level, every line is that one entry, dated lines and sub-headings included, so a
        # card moves or stays whole and an older date quoted inside it never splits it.
        card = found[-1]['level'] if found[-1]['kind'] == 'entry' else None
        heading = HEADING.match(clean)
        if heading:
            level = len(heading[1])
            if (in_history or in_parked) and level > 2:
                continue
            in_history = False
            in_parked = name == 'Threads.md' and bool(PARKED_THREADS.match(clean))  # stays whole (#1284)
            if level == 2 and history.match(clean):
                in_history = True
                begin('history', index)
            elif level <= top:
                container = index
                begin('static', index)
            elif card and level > card:
                pass  # A deeper heading, dated or not, stays inside the card.
            elif key := stamp(clean, heading=True):
                begin('entry', index, key, level)
                if index in checkpoints:
                    checkpoint_end, session_key, owner_key = checkpoints[index]
                    found[-1]['checkpoint_session'] = session_key
                    found[-1]['checkpoint_owner'] = owner_key
            elif found[-1]['kind'] in ('history', 'entry'):
                # An undated heading closes a dated paragraph and a dated heading of the same
                # or a higher level: it is the file's own structure, not part of the old entry.
                begin('static', index)
            boundary = True
            continue
        if in_history or in_parked:
            continue
        key = stamp(clean) if clean.strip() and not card else None
        if index in fields and not card and (key or found[-1]['kind'] == 'entry'):
            # The topic's current field, not the end of the update above it. The blank line between
            # them stays too, or the next run would read the field as part of the update left above.
            # A field with a date of its own is still that day's entry, but plan() never moves it.
            begin('entry' if key else 'static', index - (found[-1]['kind'] == 'entry'), key)
            found[-1]['field'] = True
            boundary = False
            continue
        if key and (boundary or ITEM.match(clean) or LEADING.match(unicodedata.normalize('NFC', clean))):
            begin('entry', index, key)
        boundary = not clean.strip()
    if fence and name == 'Threads.md' and found[-1]['kind'] == 'entry':
        found[-1]['field'] = True  # a block that never closes can hide current topics: the entry stays
    found[-1]['end'] = len(lines)
    return [block for block in found if block['end'] > block['start']]


def _card_session_protected(block, lines, active_keys, owner_keys):
    if owner_keys and block.get('checkpoint_owner') in owner_keys:
        return True
    below = block['start'] + 1
    if not active_keys or below < block['end'] and lines[below].strip() == REPLACED_CARD:
        return False  # a session in progress uses its live card, not the ones that card replaced
    key = block.get('checkpoint_session')
    if key is None:
        first_line = lines[block['start']].rstrip('\r\n')
        match = CARD_SESSION_KEY.search(first_line)
        key = match[1].lower() if match else None
    return key in active_keys


def _deferred_active_cards(text, name, limit, active_sessions=None, protected_owners=None):
    """Count cards when every Last-Session entry (>1) is protected by an active/current session."""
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
    active_keys = {k.lower() for k in active_sessions} if active_sessions else set()
    owner_keys = {k.lower() for k in protected_owners} if protected_owners else set()
    if not active_keys and not owner_keys:
        return 0
    return len(entries) if all(_card_session_protected(block, lines, active_keys, owner_keys) for block in entries) else 0


def plan(text, name, limit, pointer, active_sessions=None, protected_owners=None, now=None):
    """Decide what moves. Returns None when nothing can move (the file needs a rewrite).

    `now` is the run's moment: an update of a thread dated after that local day never moves."""
    # A leading BOM belongs to the live file, never to the first card. Let the
    # checkpoint owner and any headings in its body be parsed just as in a plain file.
    prefix = '\ufeff' if text.startswith('\ufeff') else ''
    lines = LINE.findall(text[len(prefix):])
    parsed = blocks(lines, name)
    marker_lines = {i for i, line in enumerate(lines) if THREAD_CHECKPOINT_MARKER.fullmatch(line)} if name == 'Threads.md' else set()
    chars = companion_chars(name, text)
    newline = '\r\n' if '\r\n' in text else '\n'
    pointer_line = pointer + newline
    # Newest entry per container stays. Equal timestamps follow the container's own
    # direction: newest-first files keep the top one, append-ordered files the bottom one.
    groups = {}
    for position, block in enumerate(parsed):
        owner = block['container']
        if block['kind'] == 'entry' and (name != 'Threads.md' or (owner is not None and not ACTIVE.match(lines[owner]))):
            groups.setdefault(owner, []).append(position)
    order, protected = {}, set()
    active_keys = {k.lower() for k in active_sessions} if active_sessions else set()
    owner_keys = {k.lower() for k in protected_owners} if protected_owners else set()
    today = (now if now.tzinfo is None else now.astimezone()).date().isoformat() if now else None
    for positions in groups.values():
        keys = [parsed[p]['key'] for p in positions]
        rising = any(a < b for a, b in zip(keys, keys[1:]))
        falling = any(a > b for a, b in zip(keys, keys[1:]))
        # Same-day entries carry no order of their own, and neither does a mixed order such as one
        # backdated card (#220), so the file's direction decides: Last-Session cards are
        # newest-first, thread updates are appended at the bottom (#163).
        newest_first = falling if rising != falling else name == 'Last-Session.md'
        for rank, p in enumerate(positions):
            order[p] = (parsed[p]['key'], -rank if newest_first else rank, p)
            if name == 'Last-Session.md' and _card_session_protected(parsed[p], lines, active_keys, owner_keys):
                protected.add(p)
        # A topic's field stays anyway, so it takes the place of the newest update only when it is of a later day.
        protected.add(max(positions, key=lambda p: (parsed[p]['key'][0], not parsed[p].get('field'), order[p])))
        protected.update(p for p in positions if parsed[p].get('field'))
        if today and name == 'Threads.md':
            # A deadline or a planned step is not old history: the nearest one would leave first.
            protected.update(p for p in positions if parsed[p]['key'][0] > today)
    histories = [p for p, block in enumerate(parsed) if block['kind'] == 'history']
    kept_pointers = {i for p in histories for i in range(parsed[p]['start'] + 1, parsed[p]['end'])
                     if POINTER_LINE.match(lines[i])}
    has_pointer = any(lines[i].rstrip('\r\n').rstrip() == pointer for i in kept_pointers)
    # History sections are history by definition; their body moves first, blank lines
    # included. Earlier pointer lines and one closing blank line stay, so the section
    # keeps its heading and its separation from whatever follows it.
    history_moved = set()
    for p in histories:
        body = [i for i in range(parsed[p]['start'] + 1, parsed[p]['end']) if i not in kept_pointers and i not in marker_lines]
        if any(lines[i].strip() for i in body):
            if not lines[body[-1]].strip():
                body.pop()
            history_moved.update(body)
    moved_lines, moved_blocks = set(history_moved), set()

    def projected():
        moved = sum(len(lines[i]) for i in moved_lines)
        if histories:
            extra = 0 if has_pointer else len(pointer_line) + (0 if lines[parsed[histories[0]]['start']].endswith('\n') else len(newline))
        else:
            extra = (0 if not text or text.endswith('\n') or len(lines) - 1 in moved_lines else len(newline)) + len(newline + ADDED_HISTORY[name] + newline + newline + pointer_line)
        return chars - moved + extra

    for p in sorted((p for p in order if p not in protected), key=order.get):
        if projected() <= limit:
            break
        moved_blocks.add(p)
        moved_lines.update(i for i in range(parsed[p]['start'], parsed[p]['end']) if i not in marker_lines)
    if not moved_lines:
        return None
    live, archive, label = [], [], None
    for p, block in enumerate(parsed):
        span = range(block['start'], block['end'])
        if block['kind'] == 'history':
            heading = lines[block['start']] if lines[block['start']].endswith('\n') else lines[block['start']] + newline
            live.append(heading)
            if p == histories[0] and not has_pointer:
                live.append(pointer_line)
            live.extend(lines[i] for i in span if i != block['start'] and i not in moved_lines)
            body = [lines[i] for i in span if i in moved_lines]
            if body:
                archive.append(heading)
                archive.extend(body)
                label = None
        elif p in moved_blocks:
            owner = block['container']
            if owner is not None and owner != label and len(HEADING.match(lines[owner])[1]) >= 2:
                archive.append(lines[owner] if lines[owner].endswith('\n') else lines[owner] + newline)
                label = owner
            archive.extend(lines[i] for i in span if i in moved_lines)
            live.extend(lines[i] for i in span if i in marker_lines)
        else:
            live.extend(lines[i] for i in span)
    live = prefix + ''.join(live)
    if not histories:
        live = (live if not live or live.endswith('\n') else live + newline) + newline + ADDED_HISTORY[name] + newline + newline + pointer_line
    if archive and not archive[-1].endswith('\n'):
        archive[-1] += newline
    return {'live': live, 'archive': ''.join(archive), 'newline': newline,
            'moved_lines': sorted(moved_lines), 'moved_chars': sum(len(lines[i]) for i in moved_lines),
            'moved_entries': len(moved_blocks), 'moved_history': bool(history_moved)}


def _moved_card_lines(lines, moved, checkpoint_cards):
    """Yield line index, card heading and text for moved lines outside fences and comments.

    A dated card keeps its heading through deeper subsections; otherwise use the nearest
    level-2+ heading. With checkpoint_cards, a checkpoint card also keeps
    its heading through a level-2 heading in its body, as blocks() moves it whole,
    and a REPLACED_CARD yields nothing.
    """
    masked = _comment_masked_lines(lines)
    heading, fence, card_level, in_item = None, None, None, item_line_fence(masked)
    body, replaced = set(), set()
    if checkpoint_cards:
        for first, (last, _, _) in _checkpoint_ranges(lines, _frontmatter_end(lines)).items():
            body.update(range(first + 1, last + 1))
            if lines[first + 1].strip() == REPLACED_CARD:
                replaced.update(range(first, last + 1))
    for index, line in enumerate(lines):
        bare = line.rstrip('\r\n')
        shown = masked[index]
        if fence:  # same fence rule as blocks()
            if re.match(r' {0,3}' + re.escape(fence[0]) + '{' + str(len(fence)) + r',}[ \t]*$', shown):
                fence = None
            continue
        if in_item(index):
            continue
        opened = FENCE.match(shown)
        if opened and not (opened[1][0] == '`' and '`' in shown[opened.end():]):
            fence = opened[1]
            continue
        clean = _clean_masked(shown, bare)
        if '\x00' in shown and '\x00' not in bare and not clean.strip():
            continue
        level = HEADING.match(clean)
        if level and len(level[1]) >= 2:
            if index in body:
                continue
            depth = len(level[1])
            if not card_level or depth <= card_level:
                heading = line.strip()
                card_level = depth if stamp(clean.strip(), heading=True) else None
        elif index in moved and index not in replaced:
            yield index, heading, clean


def _decision_block(lines, index, line, moved, dated=False):
    """A decision with the moved lines that belong to it.

    Text on the label's own line wraps as an open item does (_open_text). Under a bare
    `**Karar:**` the list below, or indented lines, are the decision and are kept verbatim.
    With `dated` (a thread), an item that opens with a date is the thread's next update."""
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


def decisions(text, moved_lines, pattern=DECISION, checkpoint_cards=False):
    """(card heading, decision) pairs among the moved lines, in file order, each decision whole."""
    lines = LINE.findall(text.removeprefix('\ufeff'))
    moved = set(moved_lines)
    rows = _moved_card_lines(lines, moved, checkpoint_cards)
    return [(heading, _decision_block(lines, index, line, moved, dated=not checkpoint_cards))
            for index, heading, line in rows if pattern.match(lines[index])]


def _following_open_list(lines, start, moved):
    """Sibling list items below an empty open-work label, blank lines between skipped, each whole.

    A deeper-indented line belongs to the item above it, and so does one that _wraps it: a wrapped
    line joins that item's text, a nested item or code block stays with its parent in the archive, and
    the next sibling is still read, so no item is carried cut short and none after it is silently left
    behind. An open box under a checked parent joins that parent's text: a finished parent alone would
    not be carried. A boxed item with its own label (`- [ ] **Açık:** ...`) carries itself: it is stepped over."""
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
        column = _column(line)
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
        if not bullet or column > 3 or (indent is not None and indent != column) or RULE.match(line):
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


def _column(line):
    """Width of the indentation; a tab counts as four."""
    return len(line[:len(line) - len(line.lstrip(' \t'))].expandtabs(4))


def _open_box_below(parent, body):
    """The text of an open box that _following_open_list joins to the checked item `parent` above it, else None."""
    child = ITEM.match(body)
    text = body[child.end():].strip() if child else ''
    return text if text.startswith('[ ]') and CHECKED_BOX.match(parent) else None


def _wraps(above, line):
    """Whether `line` continues the open-work value, decision or list item that the line `above` it holds.

    An indented line does. A line at the margin does only after a comma: otherwise it may be
    the card's next sentence, which is not open work."""
    body = line.strip()
    return not (not above.strip() or not body or HEADING.match(body) or ITEM.match(body) or CARD_FIELD.match(body)
                or RULE.match(line) or _open_fence(body) or body.startswith(('|', '>', '<!--'))
                or not (line[0] in ' \t' or above.rstrip().endswith(',')))


def _open_text(lines, index, item, moved):
    """An open-work value or a decision line with the lines it wraps onto, so neither is copied cut short.

    A placeholder such as `yok` takes nothing."""
    if _placeholder(item):
        return item
    for following in range(index + 1, len(lines)):
        line = lines[following].rstrip('\r\n')
        if following not in moved or not _wraps(item, line):
            break
        item = item.rstrip() + ' ' + line.strip()
    return item


def _held_text(section):
    """The text of a Threads.md section that can hold an open item, read as open_items() reads a card.

    Every line outside code, then each wrapped one whole: as _open_text joins it, and as _following_open_list does."""
    lines = LINE.findall(section)
    single, values, items, indent, last = [], [], [], 0, None
    for index, _, line in _moved_card_lines(lines, range(len(lines)), False):
        line, body = line.rstrip(), line.strip()
        column = _column(line)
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
            item = match[1]
            if item is not None:
                item = _open_text(lines, index, item, moved)
                found.append((heading, item))
                if _done(item) and re.match(r' {0,3}\*\*', line):  # the list below a finished value can still be open
                    start = index + 1
                    while start < len(lines) and _wraps(lines[start - 1], lines[start].rstrip('\r\n')):
                        start += 1
                    found.extend((heading, below) for below in _following_open_list(lines, start, moved) if '[ ]' in below)
            elif re.match(r' {0,3}\*\*', line):
                found.extend((heading, item) for item in _following_open_list(lines, index + 1, moved))
    found = [(heading, _one_line(item)) for heading, item in found]
    return [(heading, item) for heading, item in found if not _placeholder(item) and not _done(item)]


def _done(item):
    """A checked box with no open one after it: `[x] a, [ ] b` still holds open work."""
    return bool(CHECKED_BOX.match(item)) and '[ ]' not in item


def _one_line(text):
    return LINE_BREAKS.sub(' ', text).strip()


def _line_starts(content, offsets):
    """headings() offsets that begin a LF line (or follow a leading BOM), as thread_section reads them.

    An offset after another splitlines() break is mid-line: inserting there would cut that line
    and turn its tail into a real heading."""
    return [pos for pos in offsets
            if pos == 0 or content[pos - 1] == '\n' or (pos == 1 and content[0] == '\ufeff')]


def _placeholder(item):
    value = item.replace('İ', 'i').replace('I', 'i').replace('ı', 'i').lower().rstrip('.!?… ')
    if value.startswith('(') and value.endswith(')'):
        value = value[1:-1].strip().rstrip('.!?… ')
    label = OPEN_PLACEHOLDER_LABEL.match(value)
    return (value[label.end():] if label else value) in OPEN_PLACEHOLDERS


def _threads_check(target, vault, *, preview_text=None):
    path = target / 'Threads.md'
    _inside(path, vault)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('Threads.md must be a real UTF-8 file inside the vault')
    text = preview_text
    if text is None:
        if not path.exists():
            return None
        text = path.read_bytes().decode('utf-8')
    # A Threads.md that sync rejects (merge markers, broken front matter) would hide the
    # carried items from search while their cards leave the live file.
    from beyin_v3_sync import parse
    parse(text)
    return text


def _carry_policy_allowed(vault, target, source_text, threads_text):
    """A local-only Last-Session never feeds a Threads.md that remote models may read.

    Local-only is either half of Jev's remote gate: the note's front matter or the vault's
    .beyin-remote.json path policy. An unusable policy carries nothing, as Jev then sends nothing.
    """
    from beyin_v3_sync import parse
    try:
        from beyin_v3_jev import policy_local_only, remote_allowed
        by_path = policy_local_only(vault)
    except (ImportError, ValueError):
        return False

    def local(name, text):
        if by_path is not None and by_path(_source(target, name, vault)):
            return True
        return text is not None and not remote_allowed(parse(text)[0])
    return not local('Last-Session.md', source_text) or local('Threads.md', threads_text)


def _known_open_item(known, item):
    """The whole item at a line, list item, label or sentence start, up to the line end or a
    carried line's `(kart:` suffix; a word inside another sentence is not the same item."""
    if item not in known:
        return False
    return re.search(r'(?m)(?:^[ \t]*(?:(?:[-*+]|\d{1,3}[.)])[ \t]+(?:\[ \][ \t]+)?)?(?:\*\*[^*\n]{1,48}\*\*:?[ \t]*)?|[.!?:][ \t]+)'
                     + re.escape(item) + r'(?=[ \t]*(?:\(kart:|$))', known) is not None


def _new_open_items(existing, found):
    """Items Threads.md does not already hold, each once: a retry or a hand-copied item adds nothing."""
    known = (existing or '').replace('\r\n', '\n')
    # Only the active section: an item closed under the same words is open again, not a duplicate.
    # A parked item is still open, so it is not carried a second time.
    parked, known = [known[a:b] for a, b in parked_sections(known)], without_parked(known)
    active, closed = thread_section(known)
    known = '\n'.join([known[active or 0:closed], *parked])
    # An example in a code block is not open work. A line carried here before counts also below a block that never closes.
    known = '\n'.join([*CARRIED.findall(known), _held_text(known)])
    fresh = []
    for heading, item in found:
        if not _known_open_item(known, item) and all(item != seen for _, seen in fresh):
            fresh.append((heading, item))
    return fresh


def _carry_open_items(target, vault, found, archive_relative):
    """Append each new open item under OPEN_HEADING at the end of the active Threads.md section."""
    existing = _threads_check(target, vault)
    fresh = _new_open_items(existing, found)
    if not fresh:
        return 0
    content = existing if existing is not None else STARTERS['Threads.md']
    newline = '\r\n' if '\r\n' in content else '\n'
    # A checkpoint card's heading ends in its writer marker; the opening needs only the card label.
    labels = [_one_line(HTML_COMMENT.sub('', heading.lstrip('#'))) for heading, _ in fresh]
    lines = ''.join(f'- Açık: {item} (kart: {label}; arşiv: `{archive_relative}`)' + newline
                    for label, (_, item) in zip(labels, fresh))
    starts = _line_starts(content, headings(content, 3))
    active, closed = thread_section(content)
    # Only the topic in the section the opening shows: one moved to the closed section stays closed.
    end_active = len(content) if closed is None else closed
    own = [start for start in starts if (active or 0) <= start < end_active
           and unicodedata.normalize('NFC', content[start:].split('\n', 1)[0].rstrip('\r \t')) == OPEN_HEADING]
    if own:
        # Append to the topic's own lines, before the next heading of its level or higher.
        start = own[0]
        boundaries = starts + _line_starts(content, headings(content, 2) + headings(content, 1))
        end = min((pos for pos in boundaries if pos > start), default=len(content))
        body = content[start:end]
        trimmed = body.rstrip('\r\n')
        content = content[:start] + trimmed + newline + lines + body[len(trimmed):][len(newline):] + content[end:]
    else:
        # A new topic at the end of the section the opening shows, as `beyin.py checkpoint` adds one.
        block = OPEN_HEADING + newline + lines
        if active is not None:
            title, lf, section = content[active:closed].partition('\n')
            if unicodedata.normalize('NFC', section.strip()) == 'Henüz açık bir konu kaydedilmedi.':
                # The starter sentence goes only as the section's whole body.
                content = content[:active] + title + lf + content[active + len(title + lf + section):]
                closed = None if closed is None else active + len(title + lf)
        if closed is not None:
            content = content[:closed].rstrip('\r\n') + newline * 2 + block + newline + content[closed:]
        else:
            content = content.rstrip('\r\n') + newline * 2 + block
    _write(target / 'Threads.md', content)
    return len(fresh)


def _decision_source_allowed(text):
    """A copied line must never broaden the source's local visibility or trust policy."""
    from beyin_v3_sync import parse
    from beyin_v3 import _rejected_inference, _untrusted
    try:
        metadata, _ = parse(text)
    except (ValueError, TypeError):
        return False
    return (metadata.get('visibility', 'internal') in ('internal', 'public')
            and not _untrusted(metadata) and not _rejected_inference(metadata))


def _decision_ledger_check(target, vault):
    path = target / DECISIONS
    _inside(path, vault)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('decision ledger must be a real UTF-8 file inside the vault')
    if path.exists():
        from beyin_v3_sync import parse
        text = path.read_bytes().decode('utf-8')
        metadata, _ = parse(text)
        if metadata.get('visibility') != 'private' and metadata.get('remote_allowed') is not False:
            raise ValueError('existing decision ledger must have remote_allowed: false or visibility: private')
        return text


def _archive_private(text):
    """True when an archive's own front matter keeps it `visibility: private`, as this command writes it.

    Moved text and full-text backups go there verbatim; an archive another tool, device or edit
    left internal or public would index them and serve them as automatic context. Only the front
    matter is read: a quoted merge example in the moved text must not block the next move.
    """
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
    """True when a merge stopped in this archive: two computers' records stand between git's markers.

    A merge example quoted in moved text holds no record, so it does not count."""
    inside = record = False
    for line in text.splitlines():
        if line.startswith('<<<<<<<'):
            inside, record = True, inside and record  # one quoted inside a record closes nothing
        elif inside and line.startswith(RECORD_START):
            record = True
        elif inside and line.startswith('>>>>>>>'):
            if record:
                return True
            inside = False
    return False


def _archive_text(vault, relative):
    path = vault / relative
    _inside(path, vault)
    if path.is_symlink() or not path.is_file():
        raise ValueError('companion archive must be a real UTF-8 file inside the vault')
    return path.read_bytes().decode('utf-8')


def _os_reason(exc):
    """Why a read or write failed, without the temporary file names the raw message carries."""
    return 'file could not be read or written: ' + (exc.strerror or str(exc))


def _current_bytes(path):
    """The file's bytes for a re-read; None when it is absent, False when another program holds it.

    False equals no text and no absent file, so the caller reports a conflict to retry."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except PermissionError:
        return False


def _undo(path, previous, written):
    """Put `previous` (bytes, or None for absent) back while `path` still holds exactly `written`.

    #193: a concurrent writer that already replaced the file is never reverted.
    """
    def ours():
        if path.read_bytes() != written.encode('utf-8'):
            raise ValueError('changed')

    if path.exists() and path.read_bytes() == written.encode('utf-8'):
        if previous is None:
            try:
                remove_file(path, recheck=ours)
            except (OSError, ValueError):
                pass
        else:
            _write(path, previous.decode('utf-8'))


def _new_decisions(existing, found, source_relative):
    known = set(DECISION_KEY.findall(existing or ''))
    fresh = []
    for heading, line in found:
        key = hashlib.sha256(json.dumps([source_relative, heading, line], ensure_ascii=False).encode('utf-8')).hexdigest()
        if key not in known:
            known.add(key)
            fresh.append((heading, line, key))
    return fresh


def _record_decisions(target, vault, found, archive_relative, newline, source_relative=None, written=None):
    """Append each source/card/line once, without losing identical decisions in other cards.

    `written`, when given, receives (path, previous bytes or None, new text) so the caller can undo the append.
    """
    path = target / DECISIONS
    _inside(path, vault)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('decision ledger must be a real UTF-8 file inside the vault')
    previous = path.read_bytes() if path.exists() else None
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
        # Preserve an existing ledger's own line endings across Windows/macOS/Linux machines.
        newline = '\r\n' if '\r\n' in existing else '\n'
        if not existing.endswith('\n'):
            existing += newline
    added, groups = [], []
    for heading, line, key in fresh:
        if not groups or groups[-1][0] != heading:
            groups.append((heading, []))
        groups[-1][1].append((line, key))
    for heading, group in groups:
        added.append(newline + ''.join('<!-- beyin-decision: ' + key + ' -->' + newline for _, key in group))
        added.append((heading if heading else '## (başlıksız)') + newline + 'Arşiv: `' + archive_relative + '`' + newline)
        added.extend(line.replace('\n', newline) + newline for line, _ in group)
    text = existing + ''.join(added)
    _write(path, text)
    if written is not None:
        written.append((path, previous, text))
    return len(fresh)


def _write(path, text):
    from beyin_v3_note_metadata import atomic_note
    atomic_note(path, text)


def _inside(path, vault):
    cursor = path
    while cursor != vault and cursor != cursor.parent:
        if cursor.is_symlink():
            raise ValueError('symlink in companion archive path')
        cursor = cursor.parent
    if not path.resolve().is_relative_to(vault):
        raise ValueError('companion archive escapes vault')


def _previous_backup(target, vault, name, now, backup, locations=None):
    """Locate an exact snapshot from the single bounded, verified archive scan (#460).

    Legacy full backups are reusable cache entries, not bases for new delta records.
    Missing, unsafe, corrupt or out-of-window history always falls back to a new copy.
    """
    if locations is None:
        locations = {}
        _archive_history(target, name, vault, now, backup, locations)
    return locations.get(_hash(backup))


@contextmanager
def _compact_lock(target, timeout=10.0, step=0.1):
    """Serialize writers that share one canonical companion directory.

    The empty file is intentionally persistent: unlinking a held advisory-lock file can
    let a later process lock a new inode while the first process still owns the old one.
    """
    lock_path = Path(target).resolve() / LOCK_NAME
    try:
        if lock_path.is_symlink():
            raise OSError('compaction lock must not be a symlink')
        handle = lock_path.open('a+b')
    except OSError as exc:
        raise _LockError(f'cannot open compaction lock {lock_path}: {exc}') from exc

    deadline = time.monotonic() + timeout
    acquired = False
    try:
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                    break
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise _LockError(f'cannot use compaction lock {lock_path}: {exc}') from exc
                if time.monotonic() >= deadline:
                    break
                time.sleep(step)
        if not acquired:
            raise TimeoutError('vault compaction lock busy; wait for completion')
        yield
    finally:
        if acquired:
            try:
                if os.name == 'nt':
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        try:
            handle.close()
        except OSError:
            pass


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
    # An uninitialized vault has nothing to compact and should not gain a companion
    # directory merely because the lock lives beside the files it protects.
    if not target.is_dir():
        return {'status': 'within_limit', 'directory': target.relative_to(vault).as_posix(), 'files': {},
                'dry_run': False, 'limits_file': 'ok', 'deleted_chars': 0, 'model_calls': False}
    with ExitStack() as guard:
        # Plan reads, archive append, decision ledger and live replacement are one
        # critical section shared with note-edit/create and note journal recovery.
        # Retain the inner lock for compatibility with already-running compactors.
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
    files = {}
    active_keys, sessions_unknown = None, False
    if state is not None:
        try:
            from beyin_v3_parallel import active_session_keys
            active_keys = active_session_keys(state, vault=vault, now=now.timestamp())
        except Exception:
            active_keys, sessions_unknown = None, True
    for name in LIMITS:
        path = target / name
        limit = configured[name]
        if dry_run and overrides and name in overrides:
            if path.is_symlink() or (path.exists() and not path.is_file()):
                continue
            _inside(path, vault)
            text = overrides[name]
        else:
            if path.is_symlink() or not path.is_file():
                continue
            _inside(path, vault)
            try:
                raw = path.read_bytes()
            except PermissionError as exc:
                # One file another program holds must not cost the report for the others.
                files[name] = {'status': 'needs_attention', 'reason': _os_reason(exc) + '; nothing moved',
                               'limit': limit}
                continue
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                files[name] = {'status': 'needs_attention', 'reason': 'not UTF-8; nothing moved', 'limit': limit}
                continue
        chars = companion_chars(name, text)
        report = {'chars': chars, 'limit': limit}
        if not limit or chars <= limit:
            files[name] = dict(report, status='within_limit' if limit else 'limit_off')
            continue
        from beyin_v3_sync import _has_conflict_markers
        if _has_conflict_markers(text):
            # Moving part of a conflicted file would carry the markers into the private archive: the
            # live file looks resolved, neither side stays live, and editing the archive record
            # breaks its checksum.
            files[name] = dict(report, status='needs_attention',
                               reason='unresolved git conflict markers; nothing moved, resolve the merge first')
            continue
        if sessions_unknown and name == 'Last-Session.md':
            # A running session's card must not move on a guess (#759).
            files[name] = dict(report, status='needs_attention',
                               reason='running sessions could not be read; nothing moved')
            continue
        archive_name = f'{Path(name).stem}-{month}.md'
        archive_relative = f'{relative}/{archive_folder}/{archive_name}'
        # Leave headroom only after crossing the configured limit.
        # Whole cards and protected sessions take precedence over the soft target.
        goal = limit * 7 // 10 if name == 'Last-Session.md' else limit
        result = plan(text, name, goal, POINTER.format(archive_relative), active_keys, protected_owners, now)
        report.update(archive=archive_relative)
        if result is None:
            deferred_cards = _deferred_active_cards(text, name, limit, active_keys, protected_owners)
            if deferred_cards:
                files[name] = dict(report, status='deferred_active_sessions', protected_cards=deferred_cards,
                                   reason='Taşınabilir içerik yok; kartlar çalışan oturumlara ait, oturumlar kapanınca arşivlenecek.')
                continue  # No move or backup, so an old archive need not even be read.
            backup = text
        else:
            report.update(chars_after=companion_chars(name, result['live']), moved_chars=result['moved_chars'],
                          moved_entries=result['moved_entries'], moved_history=result['moved_history'],
                          within_limit_after=companion_chars(name, result['live']) <= limit)
            deferred_cards = (_deferred_active_cards(result['live'], name, limit, active_keys, protected_owners)
                              if not report['within_limit_after'] else 0)
            if deferred_cards:
                report.update(protected_cards=deferred_cards)
            backup = None if (report['within_limit_after'] or deferred_cards) else result['live']
        # #168: a file that stays over the limit is rewritten by the agent next, which may
        # summarize. Its full remaining text goes to the archive first, verbatim, so the
        # rewrite can never be the only copy of anything.
        allowed = result is not None and _decision_source_allowed(text)
        # shortcut: a move an older version left between its ledger and live writes is recorded once more on
        # retry; its record named only the body heading, so skipping it could drop another card's decision.
        found = (decisions(text, result['moved_lines'], checkpoint_cards=name == 'Last-Session.md')
                 if allowed else [])
        if found:
            try:
                ledger_text = _decision_ledger_check(target, vault)
            except (ValueError, UnicodeError, OSError) as exc:
                files[name] = dict(report, status='needs_attention', reason=str(exc) + '; nothing moved')
                continue
        carried = open_items(text, result['moved_lines'], now) if allowed and name == 'Last-Session.md' else []
        if carried:
            threads_preview = overrides.get('Threads.md') if dry_run and overrides else None
            try:
                threads_text = _threads_check(target, vault, preview_text=threads_preview)
            except (ValueError, UnicodeError, OSError) as exc:
                files[name] = dict(report, status='needs_attention', reason=str(exc) + '; nothing moved')
                continue
            if not _carry_policy_allowed(vault, target, text, threads_text):
                carried = []
        if dry_run:
            if found:
                report.update(decisions_planned=len(found))
            if carried:
                report.update(open_items_planned=len(_new_open_items(threads_text, carried)))
            if backup is not None:
                report.update(backup='planned')
            if result is None:
                files[name] = dict(report, status='needs_rewrite',
                                   reason='No Previous/Closed section and no older dated entry to move; a real run backs '
                                          'up the full file to the archive first. Then rewrite the file within the limit.')
            else:
                files[name] = dict(report, status='planned')
            continue
        archive = target / archive_folder / archive_name
        _inside(archive, vault)
        try:
            previous = archive.read_bytes() if archive.exists() else None
        except PermissionError as exc:
            files[name] = dict(report, status='needs_attention', reason=_os_reason(exc) + '; nothing moved')
            continue
        try:
            existing = previous.decode('utf-8') if previous is not None else None
        except UnicodeDecodeError:
            files[name] = dict(report, status='needs_attention', reason='existing archive is not UTF-8; nothing moved')
            continue
        if existing and _archive_in_conflict(existing):
            files[name] = dict(report, status='needs_attention',
                               reason='unresolved git conflict markers in the archive; nothing moved, resolve the merge first')
            continue
        newline = result['newline'] if result else '\r\n' if '\r\n' in text else '\n'
        utc_now = now.astimezone(timezone.utc) if now.tzinfo else now
        heading = '## ' + utc_now.strftime('%Y-%m-%d %H:%M UTC') + ', ' + name + ', '
        source = _source(target, name, vault)
        locations = {}
        try:
            # One bounded scan under the shared write lock: this month's archive, already
            # read above, plus #460's 12-month/8 MiB window, for move retries as well as
            # snapshots. A commit outside it costs one more copy, never any text.
            moves, _ = _archive_history(target, name, vault, now, backup, locations, current=existing)
        except (ValueError, UnicodeError, OSError) as exc:
            files[name] = dict(report, status='needs_attention', reason=str(exc) + '; nothing moved')
            continue
        added, reused, previous_backup = [], None, None
        if result is not None:
            # Identity follows the exact moved payload, including card headings and
            # repeated occurrences. Unrelated live edits and month rollover cannot
            # turn a retry into a new archive operation; changed payloads still differ.
            identity = _hash(json.dumps([source, _hash(result['archive'])], ensure_ascii=False))
            committed = moves.get(identity)
            replanned = (plan(text, name, goal, POINTER.format(committed[1]), active_keys, protected_owners, now)
                         if committed is not None and _relink_variant(committed[0], result['archive'], relative)
                         else None)
            if replanned is not None and replanned['archive'] == result['archive']:
                # A retry in another month must point at the actual committed
                # archive, including a ledger not yet written before the crash.
                archive_relative = reused = committed[1]
                result = replanned
                report.update(archive=archive_relative, chars_after=companion_chars(name, result['live']),
                              within_limit_after=companion_chars(name, result['live']) <= limit)
                backup = None if report['within_limit_after'] or report.get('protected_cards') else result['live']
                if backup is not None and _hash(backup) not in locations:
                    # The scan above rebuilt only the pre-retry backup's delta; look up this one.
                    locations = None
            else:
                added.append(newline + heading + str(result['moved_chars']) + ' karakter taşındı' + newline + newline
                             + _record('move', source, identity, relink_for_archive(result['archive'], text, relative),
                                       newline))
        if backup is not None:
            previous_backup = _previous_backup(target, vault, name, now, backup, locations)
            if previous_backup is not None:
                report.update(backup='exists', backup_archive=previous_backup)
                if result is None:
                    report.update(archive=previous_backup)
            else:
                kind, record = _backup_record(backup, source, existing, newline)
                marker = (BACKUP if kind == 'full' else DELTA_BACKUP).format(len(backup))
                added.append(newline + heading + marker + newline + newline + record)
                report.update(backup='written', backup_format=kind, backup_archive=archive.relative_to(vault).as_posix())
        # Moved text and backups are kept only in the archive; one that is no longer private
        # (another tool, a synced device, an edit) would serve them as automatic context.
        current_relative = archive.relative_to(vault).as_posix()
        relied_on = {current_relative} if added and existing is not None else set()
        relied_on.update(other for other in (reused, previous_backup) if other is not None)
        try:
            exposed = sorted(other for other in relied_on if not _archive_private(
                existing if other == current_relative and existing is not None else _archive_text(vault, other)))
        except (ValueError, UnicodeError, OSError) as exc:
            files[name] = dict(report, status='needs_attention', reason=str(exc) + '; nothing moved')
            continue
        if exposed:
            report.pop('backup', None)
            files[name] = dict(report, status='needs_attention', reason=(
                'existing archive is not visibility: private (' + ', '.join(exposed) + '); nothing moved. '
                'Mark it private or move it out of the archive folder, then retry.'))
            continue
        if result is not None and (added or found or carried):
            # An archive or decision can publish before the live note. Check the
            # later destinations now, while no part of this move has been written.
            # The actual writer checks again in case an external editor intervenes.
            from beyin_v3_note_metadata import staged_note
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
                files[name] = {'status': 'needs_attention', 'chars': chars, 'limit': limit,
                               'reason': str(exc) + '; nothing moved'}
                continue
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
                report.pop('backup', None)
                files[name] = dict(report, status='conflict',
                                   reason='file changed during compaction; nothing moved, retry')
                continue
            try:
                _write(archive, archive_written)
            except PermissionError as exc:
                for key in ('backup', 'backup_format', 'backup_archive'):
                    report.pop(key, None)
                files[name] = dict(report, status='needs_attention', reason=_os_reason(exc) + '; nothing moved')
                continue
            # Best-effort conflict detection for writers that do not take our lock.
            # Separate reads and writes are not an atomic compare-and-swap.
            if _current_bytes(path) != raw:
                # #193: Roll back only if the archive still holds this invocation's exact write.
                # A concurrent caller that already committed its own archive is never reverted.
                _undo(archive, previous, archive_written)
                report.pop('backup', None)
                files[name] = dict(report, status='conflict', reason='file changed during compaction; nothing moved, retry')
                continue
        elif _current_bytes(path) != raw:
            # Archive reuse still needs the external-writer check.
            report.pop('backup', None)
            files[name] = dict(report, status='conflict', reason='file changed during compaction; nothing moved, retry')
            continue
        if result is None:
            files[name] = dict(report, status='needs_rewrite',
                               reason='No Previous/Closed section and no older dated entry to move; full file backed up to '
                                      'the archive. Rewrite the file within the limit.')
            continue
        ledger_written = []
        if found:
            # Store the searchable copy before removing its original live card.
            try:
                report.update(decisions_added=_record_decisions(target, vault, found, archive_relative,
                                                               result['newline'], source_relative=f'{relative}/{name}',
                                                               written=ledger_written))
            except PermissionError as exc:
                files[name] = dict(report, status='needs_attention', reason=_os_reason(exc) + '; card kept live, retry')
                continue
        if carried:
            # An open item written only on its card reaches Threads.md before the card leaves
            # (#1400). If that fails the card stays live; the next run reuses the archive copy.
            try:
                report.update(open_items_carried=_carry_open_items(target, vault, carried, archive_relative))
            except (ValueError, UnicodeError, OSError) as exc:
                files[name] = dict(report, status='needs_attention', reason=str(exc) + '; card kept live, retry')
                continue
        # The ledger and Threads.md writes above leave time for an editor, a sync client or
        # another session to save the live note. Replace it only while it still holds the
        # bytes this move was planned from; otherwise keep that save and undo this run's
        # archive and ledger appends. A carried open item stays: it is still on its live
        # card, and a retry does not carry it twice.
        changed = _current_bytes(path) != raw
        if not changed:
            try:
                _write(path, result['live'])
            except NoteReplacementRefused:
                changed = _current_bytes(path) != raw  # saved while the write waited
                if not changed:
                    raise
            except PermissionError as exc:
                # The archive copy stays: the next run finds it and does not append the text again.
                files[name] = dict(report, status='needs_attention', reason=_os_reason(exc) + '; card kept live, retry')
                continue
        if changed:
            for ledger, before, after in ledger_written:
                _undo(ledger, before, after)
            if added:
                _undo(archive, previous, archive_written)
            for key in ('backup', 'decisions_added'):
                report.pop(key, None)
            files[name] = dict(report, status='conflict', reason='file changed during compaction; nothing moved, retry')
            continue
        files[name] = dict(report, status='compacted')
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
