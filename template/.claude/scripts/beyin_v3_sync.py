"""Explicit, in-process Markdown synchronization. No services or model calls."""
from __future__ import annotations

from collections import Counter
from bisect import bisect_right
import hashlib
from contextlib import ExitStack
import codecs
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
import unicodedata

# Keep adjacent installed modules importable when this file is loaded by path.
_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

from beyin_v3 import (MAX_RECORD_DEPTH, MAX_REVISION, RECENCY_ALIASES, _check_record_depth,  # the bounds MemoryStore._validate applies
                      _stat_signature, signature_epoch, source_stat, receipt_forgotten, HARNESSES, MAX_RECEIPT_LINKS, RECEIPT_CLIENT_NAME, RECEIPT_CLIENTS, REJECTED_AT, VALID_VISIBILITIES, MemoryStore, ReceiptConflict, RevisionConflict, _fold_privacy_token, _privacy_name, _trust_denied, _unread_privacy_wish, _json, effective_visibility,
                      _near_visibility, _status_word, _untrusted, _is_open_task, unread_due_date, PRIVACY_TAG_KEYS,
                      _receipt_lf, _receipt_same_summary, inside_nested_checkout, sensitive_fold,
                      _marker, _path_redirected, _plain_link, _rejection_kind, agent_sync_warnings, normalize_privacy_metadata, normalize_trust_metadata, rejected_dependents, resolve_supersedes)
from beyin_v3_source_paths import EXCLUDED_DIRS, EXCLUDED_FILES, scan_skips_dir, scan_skips_file, stamped_copy
from beyin_v3_index import (applied_keys, dir_key, exclusions as index_exclusions, path_excluded,
                            prune as prune_excluded, root_applied_keys, root_keys)
from beyin_v3_hygiene import FRONT_LIMIT, _nfc, note_text, read_head, sensitive_excluded, sensitive_source, untitled
from beyin_v3_projections import (EXTERNAL_REASON_PREFIX, external_work_reason, render, render_receipt, review_health,
                                  is_receipt_view_source, is_receipt_view_conflict, is_actionable_sync_warning,
                                  is_informational_sync_warning,
                                  project_receipts, quarantine_receipt_view_history, archived_receipt_view_aliases,
                                  _receipt_view_contents, receipt_view_rows,
                                  _names_value, _record_excluded_dirs, _record_unreadable_sources, _stored_names,
                                  EXCLUDED_DIRS_ROW, EXCLUDED_ROOT_DIRS_ROW,
                                  LAST_SYNC_WARNINGS_ROW, RECEIPT_VIEW_SOURCES_ROW, UNREADABLE_SOURCES_ROW)
from beyin_v3_preferences import read as read_preferences
from beyin_v3_secret_health import OutsideSecretRefused, record as record_redactions, refusal
from beyin_v3_note_metadata import NoteReplacementRefused, atomic_note, staged_note
from beyin_v3_notes import (NoteConflict, locked as note_locked, _unlinked, _fsync_parent,
                            validate_source_name, refuse_unicode_alias,
                            read as note_read_source, apply as note_apply_edits,
                            decode_utf8, require_utf8_text, require_utf8_values)
try:
    from beyin_v3_files import remove_file, rename_file, replace_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from os import rename as rename_file, replace as replace_file

    def remove_file(path):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, *, before_replace, **_):
        from beyin_v3_update import atomic as write
        staged = path.with_name('.beyin-' + os.urandom(4).hex())
        try:
            write(staged, data)
            before_replace(staged)
            replace_file(staged, path)
        finally:
            remove_file(staged)
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

# One depth rule for frontmatter: the JSON decoder gives up (RecursionError) only far past
# MAX_RECORD_DEPTH, so a note it cannot decode gets the same reason as one _check_record_depth refuses.
FRONTMATTER_TOO_DEEP = 'frontmatter nested too deeply (at most %d levels)' % MAX_RECORD_DEPTH


def redact_secrets(text, state, *, preserve_status=False, late=True):
    if _MODULE_DIR not in sys.path:
        sys.path.insert(0, _MODULE_DIR)
    from beyin_v3_secrets import redact
    return redact(text, state, preserve_status=preserve_status, late=late)


def _shown_parts(given, masked):
    """(start in masked, start in given, length) of every part of a text that its masked form still shows."""
    parts, at, seek = [], 0, 0
    for piece in masked.split('[REDACTED]'):
        found = given.find(piece, seek) if piece else -1
        if found >= 0:
            parts.append((at, found, len(piece)))
            seek = found + len(piece)
        at += len(piece) + len('[REDACTED]')
    return parts


def _recovery_phrase_spans(value, prose=False):
    if _MODULE_DIR not in sys.path:
        sys.path.insert(0, _MODULE_DIR)
    from beyin_v3_secrets import recovery_phrase_spans
    # Only the containers the facts walk rebuilds, so every path can be masked in place.
    return recovery_phrase_spans(value, sequences=list, prose=prose)


def _hash(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


# Receipt hashes this device forgot itself (receipt-forget --apply). Written by
# beyin_v3_receipt_forget under the same name; machine-local state, never a preference.
RECEIPT_FORGET_RECORD = 'receipt-forget-local.json'


def _forgotten_here(state):
    """Hashes in the local forget record; a missing or damaged record reads as empty."""
    try:
        path = Path(state) / RECEIPT_FORGET_RECORD
        _unlinked(path)
        with path.open('rb') as handle:
            data = json.loads(handle.read(1 << 20))
        digests = data.get('digests') if isinstance(data, dict) else None
        return {item for item in digests if isinstance(item, str)} if isinstance(digests, list) else set()
    except (OSError, ValueError, RecursionError):
        return set()


# A module of an older release beside this file still imports these two names (interrupted update, rollback).
_safe_replace = replace_file


def _retry_sharing(operation, source, destination):
    (rename_file if operation is os.rename else replace_file)(source, destination)


def atomic(path, text, *, prepare_replace=None, before_replace=None):
    """Replace a file that only this user may read, whatever its mode was."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    def last_look(temporary):
        if prepare_replace is not None:
            prepare_replace(Path(temporary))
        if before_replace is not None:
            before_replace()
    write_file(path, text.encode('utf-8'), mode=0o600, before_replace=last_look)


class UnsupportedYaml(ValueError):
    """A header value sync does not read, with the form to write instead. The header reader adds the
    line number. `fix` is fixed text: the note may be private, so nothing of it is ever quoted."""

    def __init__(self, fix):
        super().__init__('unsupported YAML metadata; ' + fix)
        self.fix = fix


QUOTE_VALUE = 'put the value in double quotes, as in `name: "value"`'
QUOTE_ITEM = 'put the list item in double quotes, as in `- "value"`'
CLOSE_QUOTE = 'close the quotes, as in `name: "value"`, with nothing after them'
LIST_LINES = 'write one `- value` line for each item below the name'
MAP_LINES = 'write each `key: value` on its own line below the name, all indented by two spaces'
SAME_INDENT = 'indent every line below the name by the same number of spaces, without tabs'
PROPERTY_LINE = ('write it as `name: value` on one line; the name starts with a letter or an emoji and holds only letters, '
                 'numbers, spaces and - _ / ( ) [ ]')
ONE_LINE = 'keep the whole value on the line of its name, or start it with `name: |`'


def _yaml_scalar(value):
    """Decode a bounded YAML string; plain list items are never coerced."""
    value = value.strip()
    if value.startswith('"'):
        try:
            result = json.loads(value)
        except json.JSONDecodeError:
            raise UnsupportedYaml(CLOSE_QUOTE) from None
        if isinstance(result, str):
            return result
    elif re.fullmatch(r"'(?:[^']|'')*'", value):
        return value[1:-1].replace("''", "'")
    elif (value and value[0] not in '|>&*!#[]{}"\'`@%'
          and not re.match(r'[-?:](?:\s|$)', value)
          and not re.search(r':(?:\s|$)|\s#', value)):
        return value
    raise UnsupportedYaml(QUOTE_ITEM)


def _quoted_scalar(value):
    """A quoted scalar ends at its closing quote; only a comment may follow it."""
    match = re.match(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'', value)
    if not match or not re.fullmatch(r'\s+#.*', value[match.end():]):
        raise UnsupportedYaml(CLOSE_QUOTE)
    return _yaml_scalar(match[0])


def _plain_scalar(value):
    """A plain scalar ends at an unquoted `#` that follows whitespace or opens the value."""
    scalar = re.split(r'(?:^|\s)#', value, maxsplit=1)[0].rstrip()
    if not scalar:
        raise UnsupportedYaml(QUOTE_VALUE)
    if scalar != value.rstrip():
        # A trailing comment must not change the type: `priority: 2 # high` stays a number.
        try:
            return _json_value(scalar)
        except json.JSONDecodeError:
            pass
    return scalar


_LINK = r'\[\[[^\[\]\n]+\]\]'
_FLOW_ITEM = _pattern(r'''"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|''' + _LINK + '|[^,]+')
_SPACES = _pattern(r'\s*')
# What an Obsidian user writes without quotes: a link, and a tag with its #. YAML reads the first as a
# list in a list and the second as a comment.
_BARE_ITEM = _pattern(_LINK + r'|#[^\s#,\[\]{}"\']+')


def _yaml_sequence(value, bare=False):
    """An inline `[a, "b", 'c']` list, walked by index so a long list costs linear time. `bare` also
    takes the items of _BARE_ITEM."""
    if not value.endswith(']'):
        raise UnsupportedYaml(LIST_LINES)
    text, items = value[1:-1].strip(), []
    pos, end = 0, len(text)
    while pos < end:
        match = _FLOW_ITEM.match(text, pos)
        if not match:
            raise UnsupportedYaml(LIST_LINES)
        item = match[0].strip()
        if bare and _BARE_ITEM.fullmatch(item):
            items.append(item)
        elif item and item[0] not in '"\'' and any(char in item for char in '[]{}'):
            raise UnsupportedYaml(LIST_LINES)
        else:
            items.append(_yaml_scalar(item))
        pos = _SPACES.match(text, match.end()).end()
        if pos < end:
            if text[pos] != ',':
                raise UnsupportedYaml(LIST_LINES)
            pos = _SPACES.match(text, pos + 1).end()
            if pos == end:
                raise UnsupportedYaml(LIST_LINES)
    return items


def _finite_float(text):
    value = float(text)
    return value if math.isfinite(value) else text


# NaN, Infinity and 1e999 stay the text the note holds, at any depth: JSON output could not hold
# them as numbers. One decoder for every value; json.loads would build a new one per call.
_FINITE_NUMBERS = {'parse_constant': str, 'parse_float': _finite_float}
_JSON_VALUE = json.JSONDecoder(**_FINITE_NUMBERS)


def _json_value(text):
    """JSON decoding where nesting too deep for the parser is an ordinary per-note ValueError."""
    try:
        return _JSON_VALUE.decode(text)
    except RecursionError:
        raise ValueError(FRONTMATTER_TOO_DEEP) from None


def _parse_yaml_value(value):
    if not value.strip():
        return None
    if value[0] in '|>&*!':
        raise UnsupportedYaml(QUOTE_VALUE)
    try:
        return _json_value(value)
    except json.JSONDecodeError:
        # A comment may end in a quote too: `status: 'done'  # was 'waiting'`.
        if re.fullmatch(r"'(?:.*')?\s*", value) and not re.match(r"'(?:[^']|'')*'\s+#", value):
            return value.rstrip()[1:-1].replace("''", "'")
        elif value.startswith('['):
            return _yaml_sequence(value.rstrip())
        elif re.fullmatch(r'\{\{[^{}\n]*\}\}', value.rstrip()):
            # A Templater placeholder is literal text until Obsidian expands it.
            return value.rstrip()
        elif value[0] == '{':
            raise UnsupportedYaml(MAP_LINES)
        elif value[0] in '"\'':
            return _quoted_scalar(value)
        else:
            return _plain_scalar(value)


_LINKS = re.compile(_LINK + r'(?:[ \t]*,[ \t]*' + _LINK + ')*')
_TITLE_KEYS = frozenset(('title', 'baslik', 'name', 'isim', 'ad'))
_BLOCK_START = re.compile(r'[|>][-+]?')


def _tag_words(value):
    """The tags of an unquoted `tags: #ev #iş` line, or None when no word on it opens with `#`.
    `# yorum` (a # with a space after it) is still a comment."""
    tags = re.split(r'(?:^|\s)#(?=\s|$)', value, maxsplit=1)[0]
    if not re.search(r'(?:^|[\s,])#[^\s#]', tags):
        return None
    return [word for word in re.split(r'[\s,]+', tags) if word]


def _header_value(key, value):
    """(value, True when YAML itself refuses this form) of a one-line property.

    `up: [[Not]]`, `tags: #proje`, `tags: [#a]` and `title: !Dikkat` have one clear reading for the
    person who wrote them. Everything else keeps YAML's reading or its refusal."""
    text = value.strip()
    if re.fullmatch(r'\[\[[^\[\],"\']+\]\]', text):
        # Also `[[2024]]`, which JSON would read as a number in two lists.
        return text, not text[2:-2].strip().isdigit()
    if _fold_privacy_token(key) in PRIVACY_TAG_KEYS and text[0] not in '"\'[':
        words = _tag_words(text)
        if words is not None:
            return words if len(words) > 1 else words[0], text[0] == '#'
    try:
        return _parse_yaml_value(value), False
    except UnsupportedYaml:
        if _LINKS.fullmatch(text):
            links = re.findall(_LINK, text)
            return links if len(links) > 1 else links[0], True
        if text.startswith('['):
            return _yaml_sequence(text, bare=True), True
        if text[0] in '!&*' and _marker(key) in (*_TITLE_KEYS, 'description', 'aciklama', 'summary', 'ozet'):
            return text, True
        raise


def _block_text(header_lines, index, folded):
    """(text, its lines, next index) of a `name: |` or `name: >-` block. A line break at the end says
    nothing in a property, so it is dropped whatever the chomping sign says."""
    lines, indent = [], None
    while index < len(header_lines):
        line = header_lines[index]
        if line.strip():
            own = len(line) - len(line.lstrip(' '))
            if not own or indent and own < indent:
                break
            indent = indent or own
        lines.append(line[indent:] if line.strip() else '')
        index += 1
    while lines and not lines[-1]:
        lines.pop()
    text = '\n'.join(lines)
    if folded:  # one line break is a space, a blank line is a line break
        text = re.sub(r'(?<!\n)(\n+)(?![\n ])', lambda run: run[1][1:] or ' ', text)
    return text or None, lines, index


# Keys that narrow what context may show. Nested under another key they would be
# silently ignored (only top-level metadata reaches the gates), so such a source
# stays excluded with a warning, as before nested mappings were read (#179).
# Exact spelling only: the privacy aliases and case variants of #963 are read at the top
# level. Nested under another key, `private: true` (a GitHub repo, an account) says nothing
# about the note, so a nested mapping reads exactly as in 3.18.0.
GATE_KEYS = ('visibility', 'trust', 'trusted', 'remote_allowed')
COMMA_LIST_KEYS = ('tags', 'aliases')
# A property name starts with a letter. `\w` does not match the combining marks of a decomposed
# (NFD) `görev`, as text pasted from a macOS file name or a PDF holds it.
_KEY = r'[^\W\d][\w\u0300-\u036f-]*'
_MARK = re.compile(r'[\u0300-\u036f]')
# An Obsidian property name may hold spaces (`son tarih: 2027-01-15`). The colon must then end the
# line or precede whitespace, so prose such as `saat bilgisi 10:30` is not read as a property.
_SPACED_PROPERTY = _pattern(r'(%s(?: +[\w\u0300-\u036f-]+)+):(?=[ \t]|$)[ \t]*(.*)' % _KEY)
# The same rows, at any depth, where the header as a whole cannot be read.
_PROPERTY = _pattern(r'[ \t]*(%s(?: +[\w\u0300-\u036f-]+)*):(?=[ \t]|$)[ \t]*(.*)' % _KEY)
_ITEM = _pattern(r'[ \t]*-[ \t]+(.*)')
# The same with an emoji, brackets or a slash in the name (`📅 tarih`, `Fiyat (TL)`, `km/saat`).
_ODD_PROPERTY = _pattern(r'([^\s:](?:[^:\t]*[^\s:])?):(?=[ \t]|$)[ \t]*(.*)')
_ODD_MARKS = ('So', 'Sk', 'Mn', 'Me')  # emoji, its skin tone and its joined marks; also a decomposed letter


def _uncommented(value):
    return re.split(r'[ \t]#', value, maxsplit=1)[0]


def _spaced_property(line):
    """Match a property whose name holds spaces, or None. A name with a privacy or trust word
    (`is private`, `remote allowed`) or such a value (`erişim izni: private`) is no gate:
    _unclear_lines keeps its note refused rather than opened."""
    return _SPACED_PROPERTY.fullmatch(line)


def _odd_property(line):
    """Match a property whose name also holds an emoji, brackets or a slash, or None. What the name or
    the value says about privacy is judged with the rest of the header (_unclear_mark)."""
    match = _ODD_PROPERTY.fullmatch(line)
    if match:
        name = match[1]
        kinds = [unicodedata.category(char) for char in name]
        if ((name[0].isalpha() or kinds[0] == 'So') and any(char.isalpha() for char in name)
                and all(char.isalnum() or char in ' _-()[]/\u200d' or kind in _ODD_MARKS
                        for char, kind in zip(name, kinds))):
            return match
    return None


# The same caution for the rest of the line and the lines below it. A folded name that starts a word
# with one of these speaks of privacy or trust, in any Turkish or English ending.
_PRIVATE_NAME = _pattern(r'\b(?:privat|privac|gizl|visib|trust|untrust|confidential|secrets?\b|sensitiv|hassas'
                           r'|guven(?:il|siz|\b)|remote ?allow)')
# These name many ordinary things (`özel gün: 2027-05-01`); only a yes or no makes them a mark.
_OPENNESS_NAME = _pattern(r'\b(?:ozel|kisisel|personal|public|herkes)')
# Here the no is the private side: `paylaşım izni: yok`, `uzak gönderim: hayır`. A yes opens nothing.
_ACCESS_NAME = _pattern(r'\b(?:erisim|izin|izn|paylas|gonder|access|shar(?:e|ing)|permission|remote|upload)')
_VISIBILITY_NAME = _pattern(r'\b(?:gorun(?:ur|me)|gormes|gorebil|gorur\b|mahrem|sir\b|sakli\b|sahsi|hususi|kilitli\b|ic kullanim'
                              r'|(?:yalniz|sadece) ben\b|dahili\b|kisitli\b|ifsa|yasak|kimlere acik)')
_NO = frozenset(('false', 'no', 'off', 'none', 'never', 'hayir', 'yok', 'yanlis', 'asla'))
_YES_NO = _NO | frozenset(('true', 'yes', 'y', 'n', 'on', '0', '1', 'evet', 'var', 'dogru'))
_PRIVATE_VALUE = _pattern(r'(?:private|gizli|untrusted|confidential|secret|sensitive|personal|(?:kisiye[\W_]+)?ozel|kisisel|hassas)(?:/.*)?')


# One of these anywhere in a short value: `çok gizli`, `#gizli-not`, `Bu not gizli.`
_PRIVATE_WORD = _pattern(r'\b(?:private|gizli(?:dir)?|mahrem|sir|sakli|hidden|confidential|secret|hassas|untrusted|guvensiz|guvenilmez'
                         r'|ozeldir|(?:yalniz|sadece) ben|only me|kimseyle|restricted)\b')


def _names_private(items):
    texts = [_plain_name(item) for item in (items if isinstance(items, list) else [items]) if not isinstance(item, dict)]
    return any(len(text) <= 60 and _PRIVATE_WORD.search(text) for text in texts)


def _plain_name(name):
    return re.sub(r'[ _-]+', ' ', _plain(name))


def _plain(text):
    """Folded letters without invisible characters and compatibility forms: `ｐriv\u200bate` is `private`."""
    text = unicodedata.normalize('NFKC', str(text))
    return sensitive_fold(''.join(char for char in text if unicodedata.category(char) != 'Cf'))


def _says_private(name, value):
    """Whether a property, read whole, marks its note as private or untrusted without being a gate."""
    name = _plain_name(name)
    if _PRIVATE_NAME.search(name):
        return True
    if isinstance(value, dict):
        return any(_says_private(key, item) for key, item in value.items())
    # Each part without the quotes, braces or # around it; one greedy step keeps a long value linear.
    words = [found[0] for item in (value if isinstance(value, list) else [value])
             for part in re.split(r'[,;|]', _plain(item)) if (found := re.search(r'\w(?:.*\w)?', part, re.S))]
    return any(_PRIVATE_VALUE.fullmatch(word) or _OPENNESS_NAME.search(name) and word in _YES_NO
               or _ACCESS_NAME.search(name) and word in _NO for word in words)


def _may_say_private(name, value):
    """The same beside a decomposed letter, which kept the whole note out until 3.34.0: a name that speaks
    of privacy or access is enough, whatever its value (`özel: çok gizli`, `görünürlük: hidden`)."""
    names = [_plain_name(key) for key in (name, *(value if isinstance(value, dict) else ()))]
    return (any(pattern.search(key) for key in names
                for pattern in (_PRIVATE_NAME, _OPENNESS_NAME, _ACCESS_NAME, _VISIBILITY_NAME)) or
            _says_private(name, value))


def _applied_gate(key):
    """Whether sync itself applies a top-level key of this name, so its value needs no second reading."""
    return not _MARK.search(key) and _privacy_name(key) in ('visibility', 'trust', 'trusted', 'remoteallowed',
                                                            'private', 'gizli', 'untrusted')


# Names the header reader applies itself: only a value that says private is left to judge.
_READ_NAMES = frozenset(('visibility', 'private', 'gizli', 'özel', 'ozel', 'trust', 'trusted', 'untrusted',
                         'remoteallowed', 'sensitivity'))
_CATEGORY = frozenset(('personal', 'kisisel'))  # as a tag or a kind these sort a note, they do not hide it
_PRIVATE_SIGN = _pattern('[🔒🔐🔏🗝🙈🤫🤐㊙🚫⛔]')
_PRIVATE_SIGN_VALUE = _pattern(r'\W*[🔒🔐🔏🙈🤫🤐㊙]\W*')  # `durum: 🔒`; `durum: ⛔` is a status
_TRUST_WORD = _pattern(r'trust|guven')
_NAMED_LINE = _pattern(r'\s*(?:[-*+>]\s+)?([^:]{1,60}):(?:\s+(.*))?')


def _unclear_mark(key, value, fresh, block=()):
    """Whether a property of a header sync could not read before may be the user's way to hide the note.

    That note was out of the index, so an update must not open it over such a line. `fresh` is a
    property whose own form is new: it is judged like a spaced name (_says_private), and each line of
    its text block on its own too. The other lines could always be read; there a category
    (`tür: kişisel`), a title and `public: true` say nothing about privacy."""
    name = _privacy_name(key)
    folded = _plain(key)
    items = value if isinstance(value, dict) or _ACCESS_NAME.search(folded) else [
        item for item in (value if isinstance(value, list) else [value]) if _plain(item).strip(' #') not in _CATEGORY]
    if any(_says_private('', line) or _names_private(line) or (named := _NAMED_LINE.fullmatch(line)) and _says_private(named[1], named[2] or '')
           for line in block) or _unread_privacy_wish({key: value}):
        return True
    if name in ('tags', 'tag'):
        return _says_private('', items) or _names_private(items)
    if _VISIBILITY_NAME.search(folded) or _ACCESS_NAME.search(folded) and _VISIBILITY_NAME.search(_plain(value)):
        return True
    if name != 'aliases' and _marker(key) not in _TITLE_KEYS and _names_private(items):
        return True
    if _marker(key) not in _TITLE_KEYS and any(
            _PRIVATE_SIGN_VALUE.fullmatch(str(item)) for item in (value if isinstance(value, list) else [value])):
        return True
    if fresh:
        return bool(_PRIVATE_SIGN.search(key)) or _says_private(key, value)
    if name in _READ_NAMES:
        return _says_private('', items)
    if (name == 'aliases' or _marker(key) in _TITLE_KEYS or name == 'public' and _plain(value) in ('true', 'yes', 'evet')
            or _PRIVATE_NAME.search(folded) and not _TRUST_WORD.search(folded) and _plain(value) in _NO):  # `gizlilik: yok`
        return False
    return _says_private(key, items)


def _unclear_lines(metadata, properties):
    """(line number, whether only `visibility: private` settles it) of each property that may hide the
    note without being a gate. Asked of spaced names, and of a whole header with a newly read form."""
    # A header with a decomposed letter in any name, nested ones included, was refused before it was read at all.
    decomposed = any(_MARK.search(name) for key, value in metadata.items()
                     for name in (key, *(value if isinstance(value, dict) else ())))
    changed = decomposed or any(fresh for _, _, fresh, _, _ in properties)
    for key, spaced, fresh, block, number in properties:
        value = metadata[key]
        if (spaced and _says_private(key, value) or
                decomposed and (isinstance(value, dict) or not _applied_gate(key)) and _may_say_private(key, value)):
            yield number, True
        elif (fresh or changed) and _unclear_mark(key, value, fresh, block):
            yield number, bool(_TRUST_WORD.search(_plain(f'{key} {value}')))


def _mapping_value(sub_key, value):
    """One `key: value` line of a single-level nested mapping."""
    parsed = _parse_yaml_value(value)
    if isinstance(parsed, dict):
        raise UnsupportedYaml(MAP_LINES)
    gate = _nested_gate(sub_key, parsed)
    if gate:
        raise ValueError(f'nested {gate} is not applied; move it to top-level frontmatter')
    return parsed


def _nested_gate(sub_key, value):
    """The gate a nested key names, or None. Only `remote_allowed` counts in another spelling as well
    (`Remote-allowed: false`): unlike a repo's `Visibility`, that name can only speak of this note."""
    if sub_key in GATE_KEYS or (sub_key in ('status', 'kind') and _marker(value) == 'untrusted'):
        return sub_key
    if _privacy_name(sub_key) == 'remoteallowed' and _trust_denied(value):
        return 'remote_allowed'
    return None


def _json_nested_gate_key(metadata):
    """The first exact gate key below the top level of JSON frontmatter, or None (#179 for JSON)."""
    stack = [value for value in metadata.values() if isinstance(value, (dict, list))]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for sub_key, value in item.items():
                if gate := _nested_gate(sub_key, value):
                    return gate
                if isinstance(value, (dict, list)):
                    stack.append(value)
        else:
            stack.extend(value for value in item if isinstance(value, (dict, list)))
    return None


# Text fields Obsidian may hold as a list property: `status: [aktif]` says `aktif`, `project: []` nothing.
_ONE_VALUE_FIELDS = ('project', 'kind', 'status', 'updated_at')


def _typed_fields(metadata):
    """(metadata, keys read anew): ids as text, and a one-item list in a text field as its item.

    `id: 202300005` is a number to YAML and JSON and a name to the person who numbers notes. It is read
    as its digits, in `supersedes` too, so the number and its quoted form name one note."""
    changes = {}
    if type(metadata.get('id')) is int:
        changes['id'] = str(metadata['id'])
    old = metadata.get('supersedes')
    if type(old) is int:
        changes['supersedes'] = str(old)
    elif isinstance(old, list) and any(type(item) is int for item in old):
        changes['supersedes'] = [str(item) if type(item) is int else item for item in old]
    for field in _ONE_VALUE_FIELDS:
        value = metadata.get(field)
        if value == [] or isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
            changes[field] = value[0] if value else None
    return (dict(metadata, **changes) if changes else metadata), changes.keys()


# What the refusal of an unclear line says. Fixed text and a line number: nothing of the note.
MAY_HIDE = ("may mean that this note is private; write 'visibility: private' to hide it or "
            "'visibility: internal' to keep it in memory")
MAY_HIDE_NAME = "may mean that this note is private or untrusted; write 'visibility: private' to hide it or rename the property"


def _refuse_unclear(normalized, metadata, properties):
    """`visibility` states the choice; a word about trust and a spaced name need more than `internal`."""
    stated = normalized.get('visibility')
    for number, final in _unclear_lines(metadata, properties):
        if stated != 'private' and (final or stated not in VALID_VISIBILITIES):
            raise ValueError(f'unsupported YAML metadata: {f"line {number}" if number else "a field"} '
                             + (MAY_HIDE_NAME if final else MAY_HIDE))


def _normalized_privacy(metadata, pairs=None):
    """The privacy and trust reading of a YAML or JSON header, with everything sync says about it."""
    normalized, warnings, conflict = normalize_privacy_metadata(metadata, pairs=pairs)
    normalized, trust_warnings = normalize_trust_metadata(normalized, pairs=pairs)
    if wish := _unread_privacy_wish(normalized):  # normalized: `private: true` has set `visibility` already
        warnings = [*warnings, f"'{wish}' does not keep this note private - write 'visibility: private' for that"]
    return normalized, warnings + trust_warnings, conflict


_VISIBILITY_LINE = re.compile(r'^[ \t]*(?:[-*+>][ \t]+)?[*_"\']*([vV]\w{7,11})[*_"\']*[ \t]*:[ \t*_"\']*(\w+)', re.M)


def _hides(line):
    """Whether one `name: value` line would hide the note, or asks for it, in a header."""
    named = _NAMED_LINE.fullmatch(line.rstrip())
    if not named:
        return False
    metadata = {named[1].strip(' "\''): (named[2] or '').strip(' "\'')}
    return normalize_privacy_metadata(metadata)[0].get('visibility') == 'private' or bool(_unread_privacy_wish(metadata))


def header_hides(text, allowed=('public', 'internal'), trust=False):
    """Whether a note's header keeps it from this audience or asks for that, also when another line of
    the header cannot be read. With `trust`, a source the header calls untrusted counts as well."""
    def hides(text):
        try:
            metadata = parse(text)[0]
            return effective_visibility(metadata) not in allowed or trust and _untrusted(metadata)
        except (ValueError, RecursionError) as exc:
            return True if _PRIVACY_REFUSAL.match(str(exc)) and 'private' not in allowed else None  # None: not readable
    found = hides(text)
    if found is not None or 'private' in allowed:
        return bool(found)
    lines = text.lstrip('\ufeff').splitlines()[1:]
    # Without a closing --- the rest of the note would count as header: a thousand lines of it are enough.
    lines = lines[:next((i for i, line in enumerate(lines) if line.rstrip() == '---'), 1000)]
    # Each property on its own, with its list: `tags:` and `- gizli` say it together.
    if any(hides(f'---\n{part}\n---\n') for part in re.split(r'\n(?=[^\s-])', '\n'.join(lines))):
        return True
    if _header_says_private(text):
        return True
    pieces = [piece for line in lines for piece in (line, *re.split(r'[,{}]', line))]  # YAML lines and JSON pairs
    return any(_hides(piece) or trust and re.fullmatch(r'\W*trust\W+untrusted\W*', _plain(piece)) for piece in pieces)


def raw_header_hides(raw, allowed=('public', 'internal'), trust=False):
    """header_hides for the bytes of a note that may not be UTF-8."""
    return header_hides(note_text(raw), allowed, trust)


def _outside_wish(text, body):
    """What sync says about a privacy line that stands outside the header, where it hides nothing, or None.

    A header counts only from the first line. An empty line above it makes all of it plain text, in
    Obsidian too, and the note is open although it says `private: true`."""
    head = text.lstrip('\ufeff')
    if body is text and head[:1].isspace():
        lines = head.splitlines()
        start = next((i for i, line in enumerate(lines) if line.strip()), 0)
        if start and lines[start].strip() == '---':
            late = lines[start:]
            end = next((i for i, line in enumerate(late) if i and line.strip() == '---'), 0)
            try:
                metadata, _, warnings, _ = _parse_frontmatter('\n'.join(late[:end + 1])) if end else ({}, '', [], False)
                hides = (effective_visibility(metadata) not in ('public', 'internal') or metadata.get('trust') == 'untrusted'
                         or metadata.get('remote_allowed', True) is not True
                         or any('does not keep this note private' in warning for warning in warnings))
            except (ValueError, RecursionError) as exc:
                hides = bool(_PRIVACY_REFUSAL.match(str(exc)))
            if hides or any(_hides(line) for line in late[1:end]):
                return ('the header starts below an empty line, so it does not keep this note private - '
                        'delete the empty lines above the first ---')
    if any(_wishes(*found) for found in set(_VISIBILITY_LINE.findall(body))):
        from beyin_v3_lint import _lines_outside_code
        plain = '\n'.join(line for _, line in _lines_outside_code(body))  # an example in a code block says nothing
        if any(_wishes(*found) for found in set(_VISIBILITY_LINE.findall(plain))):
            return ("a visibility line outside the header does not keep this note private - write 'visibility: private' "
                    'between two --- lines at the very top of the note')
    return None


def _wishes(name, value):
    name = _fold_privacy_token(name)
    return (name == 'visibility' or _near_visibility(name)) and bool(_PRIVATE_VALUE.fullmatch(_plain(value)))


def _parse_frontmatter(text):
    """Parse source text and normalize privacy frontmatter, returning (metadata, body, warnings, conflict)."""
    metadata, body, warnings, conflict = _parse_header(text)
    if 'visibility' not in metadata and (outside := _outside_wish(text, body)):
        warnings = [*warnings, outside]
    return metadata, body, warnings, conflict


def _parse_header(text):
    if _has_conflict_markers(text):
        raise ValueError('unresolved git conflict markers; resolve the merge before sync')
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].lstrip('\ufeff').strip() != '---':
        return {}, text, [], False
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        raise ValueError('unterminated frontmatter')
    if not lines[end].startswith('---'):
        # To Obsidian an indented one is text of the field above: a `visibility: private` below it must count.
        # So when nothing but more header stands between it and a real one, it does not end the header.
        real = next((i for i in range(end + 1, len(lines)) if lines[i].rstrip() == '---'), end)
        between = [line for line in lines[end + 1:real] if line.strip() and line[0] not in ' \t\xa0#-']
        if between and all(re.match(r'[^:]+:(?:\s|$)', line) for line in between):
            raise ValueError(f'unsupported YAML metadata: line {end + 1}; write the closing --- at the start of its line')
    header = ''.join(lines[1:end]).strip()
    body = ''.join(lines[end + 1:])
    if header.startswith('{'):
        top_pairs = None
        def _capture_pairs(pairs):
            nonlocal top_pairs
            top_pairs = pairs
            return dict(pairs)
        metadata = json.loads(header, object_pairs_hook=_capture_pairs, **_FINITE_NUMBERS)
        if not isinstance(metadata, dict):
            raise ValueError('frontmatter must be an object')
        nested = _json_nested_gate_key(metadata)
        if nested is not None:
            raise ValueError(f'nested {nested} is not applied; move it to top-level frontmatter')
        metadata, changed = _typed_fields(metadata)
        normalized, warnings, conflict = _normalized_privacy(metadata, top_pairs)
        if changed:
            _refuse_unclear(normalized, metadata, [(key, False, key in changed, (), None) for key in metadata])
        return normalized, body, warnings, conflict
    header_lines = header.splitlines()
    offset = 1 + next((i for i in range(1, end) if lines[i].strip()), 1)  # blank lines were stripped
    metadata, properties = _yaml_header(header_lines, offset)
    metadata, changed = _typed_fields(metadata)
    if changed:
        properties = [(key, spaced, fresh or key in changed, block, number)
                      for key, spaced, fresh, block, number in properties]
    normalized, warnings, conflict = _normalized_privacy(metadata)
    _refuse_unclear(normalized, metadata, properties)
    return normalized, body, warnings, conflict


def _yaml_header(header_lines, offset):
    """(metadata, [(key, spaced name, newly read form, lines of its text block, line number)]) of a flat
    YAML header. A line that cannot be read is refused with its number and the form to write."""
    metadata, properties, seen = {}, [], set()
    index = at = 0  # the next line, and the one being read
    try:
        while index < len(header_lines):
            at = index
            line = header_lines[index]
            index += 1
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            # Python's Unicode-aware word class lets localized Obsidian property
            # names start with a letter while still rejecting digits/punctuation.
            match = re.fullmatch(r'(%s):[ \t]*(.*)' % _KEY, line)
            spaced = None if match else _spaced_property(line)
            fresh = not match and not spaced
            match = match or spaced or _odd_property(line)
            if not match:
                raise UnsupportedYaml(ONE_LINE if line[0] in ' \t' else PROPERTY_LINE)
            key, value = match.groups()
            number = at + offset
            if _nfc(key) in seen:
                # Neither value may win silently: one `visibility` could hide the note and the other show it.
                first = next(i for i, other in enumerate(header_lines) if _nfc(other).startswith(_nfc(key) + ':'))
                raise ValueError(f'unsupported YAML metadata: line {number} repeats the field of line '
                                 f'{first + offset}; keep the right one')
            seen.add(_nfc(key))
            block = ()
            if not value.strip():
                # Obsidian writes empty properties as `key:` and lists as indented `- item` blocks; other
                # editors leave the list unindented, which YAML allows. A single-level nested mapping
                # (e.g. Claude Code auto-memory `metadata:`) holds indented `key: val` lines.
                items, mapping = [], {}
                indent, mode = None, None
                while index < len(header_lines) and (
                        header_lines[index].startswith((' ', '\t'))
                        or mode != 'mapping' and not indent and re.match(r'-(?:\s|$)', header_lines[index])):
                    at = index
                    cur = header_lines[index]
                    if cur.startswith('\t'):
                        raise UnsupportedYaml(SAME_INDENT)
                    listed = re.fullmatch(r'( *)-[ ]+(.+)', cur)
                    mapped = re.fullmatch(r'( +)(%s):[ \t]*(.*)' % _KEY, cur)
                    if mode is None:
                        if not listed and not mapped:
                            raise UnsupportedYaml(LIST_LINES if cur.lstrip().startswith('-') else ONE_LINE)
                        mode, indent = ('list', listed[1]) if listed else ('mapping', mapped[1])
                        fresh = fresh or not indent
                    found = listed if mode == 'list' else mapped
                    if not found or found[1] != indent:  # mismatched, deeper or tabbed indentation too
                        raise UnsupportedYaml(SAME_INDENT if found else LIST_LINES if mode == 'list' else MAP_LINES)
                    if mode == 'mapping':
                        if _nfc(found[2]) in map(_nfc, mapping):
                            raise UnsupportedYaml(MAP_LINES)
                        mapping[found[2]] = _mapping_value(found[2], found[3])
                    elif _BARE_ITEM.fullmatch(found[2].strip()):
                        items.append(found[2].strip())
                        fresh = True
                    else:
                        items.append(_yaml_scalar(found[2]))
                    index += 1
                metadata[key] = {'list': items, 'mapping': mapping, None: None}[mode]
            elif _BLOCK_START.fullmatch(value.strip()):
                metadata[key], block, index = _block_text(header_lines, index, value[0] == '>')
                fresh = True
            else:
                parsed, bare = _header_value(key, value)
                fresh = fresh or bare
                # Obsidian reads an unquoted `tags: a, b` or `aliases: a, b` as a list. Other keys keep
                # their text: `title: Merhaba, dunya` or `project: Acme, Inc` stay one string, and a
                # task update renders the parsed metadata back into the note.
                if key in COMMA_LIST_KEYS and isinstance(parsed, str) and value[:1] not in '"\'[' and ',' in parsed:
                    items = [part.strip() for part in parsed.split(',') if part.strip()]
                    if len(items) > 1:
                        parsed = items
                metadata[key] = parsed
            properties.append((key, bool(spaced), fresh, block, number))
    except UnsupportedYaml as exc:
        raise ValueError(f'unsupported YAML metadata: line {at + offset}; {exc.fix}') from None
    return metadata, properties


def parse(text):
    """Parse source text, rejecting an unresolved Git merge before ingest.

    Frontmatter sync would refuse as nested too deeply is a ValueError here too, so every reader
    that parses notes itself (audit, lint, recap, note read, ...) skips the same notes, whatever
    its own stack depth or Python version.
    """
    try:
        metadata, body, _, _ = _parse_frontmatter(text)
    except RecursionError:
        raise ValueError(FRONTMATTER_TOO_DEEP) from None
    _check_record_depth(metadata, 'frontmatter')
    return metadata, body


def _with_value(line, value):
    """A `name: value` line with another value; the person's comment behind it stays."""
    name, colon, old = line.partition(':')
    text = old.rstrip('\r\n')
    quoted = re.match(r'\s*(?:"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\')(?=\s+#)', text)
    comment = quoted.end() if quoted else None
    if not quoted and text.lstrip()[:1] not in tuple('"\'[{') and (found := re.search(r'\s#', text)):
        comment = len(text[:found.start()].rstrip())
    kept = text[comment:] if comment is not None else ''
    return name + colon + ' ' + json.dumps(value, ensure_ascii=False) + kept + old[len(text):]


def _header_comments(text):
    """The # comments of a note's YAML header, in order. A # in a list, a quoted value or a text block is text."""
    lines = text.splitlines()
    end = next((i for i, line in enumerate(lines) if i and line.strip() == '---'), 0)
    if not lines or lines[0].lstrip('\ufeff').strip() != '---' or ''.join(lines[1:end]).lstrip().startswith('{'):
        return []
    found, block = [], None
    for row in lines[1:end]:
        line, indent = row.strip(), len(row) - len(row.lstrip())
        if block is not None and (not line or indent > block):
            continue
        block = None
        if line.startswith('#'):
            found.append(line)
            continue
        value = line.partition(':')[2].strip(' \t')  # as the reader does: a no-break space starts plain text
        if _BLOCK_START.fullmatch(value):
            block = indent
        if line.startswith('- ') or value.startswith(('[', '{')):
            continue  # a comment is refused there, so a # is text
        quoted = re.match(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'', value)
        comment = re.search(r'\s#.*', value[quoted.end():] if quoted else value)
        if comment:
            found.append(comment[0].strip())
    return found


def rewrite_header(text, body, wanted):
    """The front matter of `text` holding the fields `wanted`; `body` is what parse() returned for it.

    In a YAML header only the lines of changed and new fields move, so the person's comments, quotes
    and order stay. It is used only if sync reads it exactly as the whole JSON header, with no warning
    or conflict the note did not have; otherwise, and for a JSON header, that JSON is written. A change that
    would delete a comment, also the one of a field that goes, is refused."""
    lines = text[:len(text) - len(body)].splitlines(keepends=True)
    end = next((i for i, line in enumerate(lines) if i and line.strip() == '---'), None)
    newline = '\r\n' if '\r\n' in (lines[0] if end else text) else '\n'
    whole = ('\ufeff' if text.startswith('\ufeff') else '') + render(wanted, '').replace('\n', newline)
    if not end or ''.join(lines[1:end]).lstrip().startswith('{'):
        return whole
    current, _, warnings, conflict = _parse_frontmatter(text)
    comments = Counter(_header_comments(text))
    for key, value in wanted.items():
        if key in current and _json(current[key]) == _json(value):
            continue
        end = next(i for i, line in enumerate(lines) if i and line.strip() == '---')
        at = next((i for i in range(1, end) if lines[i].startswith(key + ':')), None)
        if at is None:
            lines.insert(end, key + ': ' + json.dumps(value, ensure_ascii=False) + newline)
            continue
        # A list may stand without indentation: `tags:`, then `- a`.
        stop = next(i for i in range(at + 1, end + 1) if i == end or not re.match(r'[ \t]|-(?:\s|$)', lines[i]))
        old, block = current.get(key), lines[at + 1:stop]
        if value and isinstance(value, dict) and isinstance(old, dict) and block:
            names = [line.partition(':')[0].strip() for line in block]
            indent = block[0][:len(block[0]) - len(block[0].lstrip())]
            lines[at + 1:stop] = [
                line if name in old and _json(old[name]) == _json(value[name]) else _with_value(line, value[name])
                for name, line in zip(names, block) if name in value
            ] + [indent + name + ': ' + json.dumps(value[name], ensure_ascii=False) + newline
                 for name in value if name not in names]
        else:
            kept = [] if _BLOCK_START.fullmatch(lines[at].partition(':')[2].strip()) else [  # a text block holds no comment
                line for line in block if line.lstrip().startswith('#')]
            lines[at:stop] = [_with_value(lines[at], value), *kept]
    header = ''.join(lines)
    try:
        read, rest, said, clash = _parse_frontmatter(header + body)
        meant, _, whole_said, _ = _parse_frontmatter(whole + body)
        if (_json(read) == _json(meant) and rest == body and clash <= conflict
                and set(said) <= {*warnings, *whole_said}
                and not comments - Counter(_header_comments(header + body))):
            return header
    except (ValueError, RecursionError):
        pass
    if comments:
        raise ValueError('the header of this note has # comments and this change would delete them; '
                         'move them into the text below the header, run sync and try again')
    return whole


NOTE_CREATE_RESERVED_ROOTS = frozenset({'tasks', 'receipts', 'daily', 'raw'})
WORKSPACE_CONFIG_MAX_BYTES = 1024 * 1024
# A vault source above this size stays out of the index with a warning that names it, decided
# from its size before it is read. Read whole and escaped into a record, such a file could pass
# SQLite's value limit and fail every other source's sync, or exhaust memory. Far above any
# written note.
SOURCE_MAX_BYTES = 16 * 1024 * 1024
SOURCE_TOO_LARGE = 'source too large to index (over 16 MiB); split it or move it out of the vault'
# Scan refusals of a value meant to gate visibility or trust (`visibility: gizli`, a nested
# `visibility:`). The user most likely wanted the note hidden, and in Obsidian its path is its
# title: agent_sync_warnings keeps such a warning without its path, only `sync` names it. The same
# holds for a header that hides the note beside a line sync cannot read (header_hides).
_PRIVACY_REFUSAL = _pattern(r'invalid visibility\b|nested \w+ is not applied\b'
                              r'|unsupported YAML metadata: (?:line \d+|a field) may mean that this note is ')
# The word itself in a header sync cannot read, or a visibility that is neither public nor internal
# (`visibility: hidden`).
_PRIVACY_WORD = _pattern(r'(?<!\w)(?:private|gizli)(?!\w)|'
                           r'(?<!\w)visibility["\']?\s*:\W{0,8}(?!(?:public|internal)(?!\w))\w')


def _header_says_private(text):
    """True when a refused note's header holds the word itself: `visibility: private` above a line
    sync cannot read, or `tags:` with an unindented `- gizli`; or a visibility that is neither
    public nor internal (`visibility: hidden`); or a property sync refuses because it says so: a name
    with a space (`özel not: evet`) or any name beside a decomposed letter. Its path is withheld the same way."""
    lines = text.splitlines()
    if not lines or lines[0].lstrip('\ufeff').strip() != '---':
        return False
    end = next((i for i, line in enumerate(lines) if i and line.strip() == '---'), len(lines))
    parent, decomposed = '', _MARK.search('\n'.join(lines[1:end]))
    for line in lines[1:end]:
        if _PRIVACY_WORD.search(_fold_privacy_token(line)):
            return True
        if item := _ITEM.fullmatch(line):
            name, value = parent, item[1]
        elif row := _PROPERTY.fullmatch(line):
            name, value = row.groups()
            if line[0] not in ' \t':
                parent = name
        else:
            continue
        if ((' ' in name or ' ' in parent) and _says_private(name, _uncommented(value)) or
                decomposed and not _applied_gate(name) and _may_say_private(name, _uncommented(value))):
            return True
    return False


def _marks_private(text):
    """Whether the header of a note outside the index speaks of privacy, also in a property that hides
    nothing by itself (`gizlilik: gizli`): what sync refused must not come out by its name or old text."""
    try:
        return any(_unclear_mark(key, value, False) for key, value in parse(text)[0].items())
    except (ValueError, RecursionError):
        return _header_says_private(text)


# Two notes with one id (Obsidian's "Make a copy" keeps the frontmatter): no copy is picked, so all
# of them leave the index and the rest of the vault stays usable. One warning per copy.
DUE_DATE_REASON = 'due_at is not a date, so this task is never shown as due; write it as 2026-12-31 or 31.12.2026'
DUPLICATE_ID = 'duplicate_id'
DUPLICATE_ID_REASON = ('duplicate source id; every note that has it is out of the index - delete the extra copy '
                       'or give it an id of its own')


def _note_says_private(path, refused=False):
    """Whether a file outside the index says private. What its header parses to decides; the words in it
    count when it cannot be parsed or sync refused the note for anything else in it (`id: 2024`).
    A file that is not UTF-8 is read as Windows wrote it."""
    with open(path, 'rb') as handle:
        utf16 = handle.read(2) in (b'\xff\xfe', b'\xfe\xff')
    heads = [read_head(path, 'utf-16' if utf16 else 'utf-8-sig')]
    if '\ufffd' in heads[0]:
        heads.append(read_head(path, 'cp1254'))
    for head in heads:
        try:
            private = effective_visibility(parse(head)[0]) not in ('public', 'internal') or _marks_private(head)
        except ValueError:
            private, refused = False, True
        if private or refused and (header_hides(head) or len(head) >= FRONT_LIMIT):  # not read to its end
            return True
    return False


def _source_warning(source, reason, path, refused=False):
    """A warning about a file the scan does not index as it stands; see _PRIVACY_REFUSAL."""
    try:
        private = _PRIVACY_REFUSAL.match(reason) or (
            _is_regular_local_file(path, float('inf')) and _note_says_private(path, refused))
    except (OSError, UnicodeError):
        private = False
    return {'source': source, **({'kind': 'privacy_refused'} if private else {}), 'reason': reason}


def _check_source_size(size):
    if size > SOURCE_MAX_BYTES:
        raise ValueError(SOURCE_TOO_LARGE)


NAME_NOT_UTF8 = 'file name is not valid UTF-8; rename it'


def _utf8_name(name):
    """False for a name SQLite and the reports cannot hold: surrogate escapes of non-UTF-8 bytes
    (POSIX) or an unpaired surrogate (Windows)."""
    try:
        name.encode('utf-8')
        return True
    except UnicodeEncodeError:
        return False


def _printable_name(name):
    """The name for a warning: the original bytes as \\xNN, an unpaired surrogate as \\uNNNN."""
    try:
        return name.encode('utf-8', 'surrogateescape').decode('utf-8', 'backslashreplace')
    except UnicodeEncodeError:
        return name.encode('utf-8', 'backslashreplace').decode('utf-8')


def _printable_source(relative_directory, name):
    """Vault-relative POSIX source for a warning about a name. Joined as text after escaping: a
    Path would read the escape's backslash as a separator on Windows ('caf\\xe9.md' became
    'caf/xe9.md', and a name starting with one dropped its folder)."""
    folder = relative_directory.as_posix()
    shown = _printable_name(name)
    return shown if folder == '.' else folder + '/' + shown


def _is_regular_local_file(path, max_bytes=WORKSPACE_CONFIG_MAX_BYTES):
    """True when path is an existing regular vault-local file (no symlink/junction) within size bound."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and
            not getattr(info, 'st_reparse_tag', 0) and
            info.st_size <= max_bytes)


COMPLETION_FIELDS = {'completion_contract', 'completion_criterion', 'evidence_refs'}
TASK_STATUSES = ('inbox', 'active', 'waiting', 'blocked', 'done', 'cancelled')
# Evidence newly linked to a strict done task must name the task within this many bytes.
EVIDENCE_SCAN_BYTES = 1024 * 1024
# A FAT/exFAT stamp is local wall time and a synced or shared copy keeps the writer's clock.
# UTC offsets span 26 hours (UTC-12 to UTC+14); the rest is margin for DST and clock drift.
EVIDENCE_FUTURE_SLACK_SECONDS = 48 * 3600


def _refuse_configuration_source(source):
    """A new note or task never takes a name the scan skips as configuration: an agent instruction
    file, a setup file, or a path under a built-in excluded directory. Refused before anything is
    written, so the caller never gets a file on disk that the index cannot see."""
    folded = [part.casefold() for part in source.split('/')]
    if (folded[-1] in EXCLUDED_FILES or folded[-1].startswith('setup-') or
            any(part in EXCLUDED_DIRS for part in folded[:-1])):
        raise ValueError('configuration or excluded source rejected')


def _check_task_text_fields(fields, *, require_owner=False):
    if require_owner or 'owner' in fields:
        owner = fields.get('owner')
        if not isinstance(owner, str) or not owner.strip():
            raise ValueError('explicit task owner required')
    for field in ('title', 'project', 'next_action', 'updated_at', 'created_at'):
        if field in fields and not isinstance(fields[field], str):
            raise ValueError('task metadata text fields must be strings: ' + field)


def _check_task_dates(fields):
    """Write-path check for due_at/updated_at/created_at given to task-create or task-update.

    Sync does not apply it, so task files written before this check, or edited by
    hand, stay indexed. The explicit grammar (the one rejected_at uses) keeps
    acceptance the same on every Python version; a null due_at clears the date.
    """
    for field in ('due_at', 'updated_at', 'created_at'):
        if field not in fields or ((field == 'due_at' or field == 'created_at') and fields[field] is None):
            continue
        value = fields[field]
        try:
            if not isinstance(value, str) or not REJECTED_AT.fullmatch(value):
                raise ValueError(field)
            datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(field + ' must be an ISO date or timestamp') from exc


def _date_completion(metadata, old_status):
    """Keep `completed_at`, the day journey counts a finished task under, in step with a status change.

    A date already there under any name journey reads stays. A task that was finished before, by hand
    or by an older version, gets none: nobody can say when that was.
    """
    from beyin_v3_journey import COMPLETED_TASK_STATUSES, _TASK_DATE_KEYS
    was_completed = _status_word(dict(metadata, status=old_status)) in COMPLETED_TASK_STATUSES
    if metadata['status'] != 'done':
        if was_completed:
            metadata.pop('completed_at', None)
    elif not was_completed and not any(isinstance(metadata.get(key), str) and metadata[key].strip()
                                       for key in _TASK_DATE_KEYS):
        metadata['completed_at'] = datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d')


def _check_stored_receipt_refs(refs):
    # receipt() checks existence before journaling. Both recovery and a fresh scan
    # must accept historical paths after a move, without following them.
    if not isinstance(refs, list) or not refs or any(
            not isinstance(ref, str) or not ref or Path(ref).is_absolute() or '..' in Path(ref).parts for ref in refs):
        raise ValueError('missing or invalid refs')


def _has_conflict_markers(text):
    """True when a merge left <<<<<<< / ======= / >>>>>>> in order (#205).

    Code fences are not skipped: a real conflict inside a note's code block must not reach context,
    and a quoted example costs only a visible warning.
    """
    stage = 0
    for line in text.splitlines():
        if stage == 0 and line.startswith('<<<<<<<'):
            stage = 1
        elif stage == 1 and line.rstrip() == '=======':
            stage = 2
        elif stage == 2 and line.startswith('>>>>>>>'):
            return True
    return False


# [[target]] up to its |alias, and [text](target) without a URL scheme.
_NOTE_LINK_TARGET = re.compile(r'(?<=\[\[)[^\[\]\r\n|]+(?=\||\]\])|(?<=\]\()(?![a-zA-Z][\w+.-]*:)(?:[^()\r\n]|\([^()\r\n]*\))+(?=\))')


def _without_link_targets(summary):
    """Receipt text without the part an editor rewrites in every note when a linked note moves."""
    # The final LF folds a trailing CR of a CRLF checkout, as in _receipt_event.
    return _NOTE_LINK_TARGET.sub('', _receipt_lf(summary + '\n'))


# iCloud ("Note 2.md") and Google Drive or Windows ("Note (1).md") number the copy instead. A
# person names notes like that too ("Sezon 2.md"), so such a file is indexed as usual and only
# listed, with its sibling and whether the two hold the same bytes. OneDrive adds the name of the
# computer ("Threads-DESKTOP-4F7K2QX.md"); only the names Windows gives by itself are known here.
_NUMBERED_COPY = _pattern(r'(.+?)(?: (?:[2-9]|[1-9][0-9])| \((?:[1-9]|[1-9][0-9])\)'
                          r'|-(?-i:DESKTOP|LAPTOP)-(?-i:[0-9A-Z]{7,8})(?:-[1-9][0-9]?)?)\.md', re.IGNORECASE)


def numbered_copy_of(name, siblings):
    """The sibling this file may be a numbered copy of, or None. `siblings` maps casefolded names
    in the same directory to their spelling, so a case-insensitive volume finds it too."""
    match = _NUMBERED_COPY.fullmatch(name)
    return siblings.get((match[1] + '.md').casefold()) if match else None


# Warm syncs skip reading a source whose bytes were already indexed (#233). The signature is
# size, mtime, change time and file id: the change time moves with every content or utime
# change (on Windows source_stat reads it, as st_ctime is the creation time there). FAT and exFAT have no change time (st_ctime follows mtime there) and
# FAT keeps 2 s timestamps, HFS+ and some cloud drives 1 s: a second write in the same tick
# can leave the whole signature as it was. So, as in git's racy-clean rule, a signature is trusted
# only for bytes read RACY_WINDOW_NS after the source last changed, and that is established
# twice: by the file's own timestamps against this machine's clock, and by a second read of
# the same signature RACY_WINDOW_NS after it was first seen. The second proof compares this
# clock only with itself, so it also holds where another clock stamps the files (a file
# server, a VM shared folder) and runs behind this one.
RACY_WINDOW_NS = 2_000_000_000


def _signature_epoch():
    """Identify the code that turns bytes into a record; an install, update or rollback rewrites it."""
    return signature_epoch(__file__, sys.modules[MemoryStore.__module__].__file__)


class _SignatureCache:
    """Per-sync view of source_signatures, inside the sync's BEGIN IMMEDIATE transaction.

    A hit stands for the indexed payload itself, so it must be the record a full read would
    build: the stat signature matches the one taken before those bytes were read,
    markdown_sources still assigns the id to this source, and the payload is byte for byte
    the one written (or confirmed) from that read. The payload hash also catches any other
    writer of the row, e.g. a rolled back version without this table re-indexing the source.

    A row with an empty payload_sha256 is a signature seen once (at seen_ns): it is never a
    hit, it only lets a later read of the same signature settle it. Rows of sources the walk
    did not reach (deleted, renamed, in a directory that became excluded) are removed, so a
    source that comes back is read.

    What sync says about the frontmatter of an indexed source (`isPrivate: true` hides nothing) is
    kept beside its row, so a hit still says it: one such note must not make every sync read it
    again, and with it walk the whole vault the slow way.
    """

    COLUMNS = 'source, id, size, mtime_ns, ctime_ns, ino, payload_sha256, seen_ns'
    REASONS = 'source_signature_reasons'  # metadata key: {source: [reason, ...]}

    def __init__(self, db, sources, payloads, full=False):
        self.db, self.sources, self.payloads = db, sources, payloads
        self.started = time.time_ns()
        self.rows, self.kept, self.pending = {}, {}, {}
        self.reasons, self.found = {}, {}  # as stored, and of the sources read now
        self.full = full
        try:
            epoch = _signature_epoch()
        except (OSError, AttributeError, KeyError, TypeError):
            epoch = None
        self.enabled = epoch is not None
        stored = dict(db.execute("SELECT key, value FROM metadata WHERE key IN ('source_signature_epoch',?,?,?)",
                                 (EXCLUDED_DIRS_ROW, EXCLUDED_ROOT_DIRS_ROW, self.REASONS)))
        # What the last sync kept out of the index, read with the epoch so that the fast
        # walk compares it without a statement of its own.
        self.excluded = stored.get(EXCLUDED_DIRS_ROW), stored.get(EXCLUDED_ROOT_DIRS_ROW)
        if epoch is not None and stored.get('source_signature_epoch') == epoch:
            try:
                self.reasons = json.loads(stored.get(self.REASONS, '{}'))
                self.rows = {row[0]: tuple(row[1:]) for row in db.execute(f'SELECT {self.COLUMNS} FROM source_signatures')}
                return
            except (sqlite3.OperationalError, ValueError):
                self.reasons = {}
        # New or unknown code, or no table yet: no stored signature is trusted.
        db.execute('DELETE FROM metadata WHERE key=?', (self.REASONS,))
        db.execute('DROP TABLE IF EXISTS source_signatures')
        db.execute('CREATE TABLE source_signatures(source TEXT PRIMARY KEY, id TEXT NOT NULL, size INTEGER NOT NULL, '
                   'mtime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL, ino TEXT NOT NULL, payload_sha256 TEXT NOT NULL, '
                   'seen_ns INTEGER NOT NULL)')
        if epoch is None:
            db.execute("DELETE FROM metadata WHERE key='source_signature_epoch'")
        else:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('source_signature_epoch',?)", (epoch,))

    def lookup(self, relative, st):
        """The indexed id when the source need not be read, else None."""
        row = self.rows.get(relative)
        if self.full or row is None or not row[5] or row[1:5] != _stat_signature(st):
            return None
        id, payload = row[0], self.payloads.get(row[0])
        if payload is None or self.sources.get(id) != relative or _hash(payload) != row[5]:
            return None
        self.kept[relative] = row
        return id

    def read(self, relative, st, id, reasons=()):
        """Note a source that was just read into a record; `st` was taken before its bytes."""
        if not self.enabled:
            return
        if reasons:
            self.found[relative] = list(reasons)
        signature, now, row = _stat_signature(st), time.time_ns(), self.rows.get(relative)
        # When this signature was first seen. A time ahead of the clock (it was set back) starts over.
        seen = row[6] if row is not None and row[1:5] == signature and row[6] <= now else now
        # Settled: both proofs put this read RACY_WINDOW_NS after the last change. Otherwise the
        # row only remembers the sighting and the source is read again next time.
        settled = (seen <= self.started - RACY_WINDOW_NS
                   and max(st.st_mtime_ns, st.st_ctime_ns) < self.started - RACY_WINDOW_NS)
        self.pending[relative] = (id, signature, seen, settled)

    def save(self, indexed):
        """Record a signature for each read source whose payload is now indexed and owned by it.

        One statement per kind of change, so the SQL of a sync does not grow with the vault.
        """
        rows = dict(self.kept)
        for source, (id, signature, seen, settled) in self.pending.items():
            if id in indexed:
                rows[source] = (id, *signature, _hash(indexed[id]) if settled else '', seen)
        reasons = {source: said for source, said in {**{source: self.reasons[source] for source in self.kept
                                                        if source in self.reasons}, **self.found}.items() if source in rows}
        if reasons != self.reasons:
            self.db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                            (self.REASONS, json.dumps(reasons, ensure_ascii=False, sort_keys=True)))
        stale = sorted(self.rows.keys() - rows.keys())
        changed = [[source, *row] for source, row in sorted(rows.items()) if self.rows.get(source) != row]
        try:
            if stale:
                self.db.execute('DELETE FROM source_signatures WHERE source IN (SELECT value FROM json_each(?))',
                                (json.dumps(stale),))
            if changed:
                self.db.execute(f'INSERT OR REPLACE INTO source_signatures({self.COLUMNS}) SELECT '
                                + ', '.join(f"json_extract(value, '$[{index}]')" for index in range(8))
                                + ' FROM json_each(?)', (json.dumps(changed, ensure_ascii=False),))
        except sqlite3.OperationalError:
            # SQLite built without JSON functions.
            self.db.executemany('DELETE FROM source_signatures WHERE source=?', [(source,) for source in stale])
            self.db.executemany(f'INSERT OR REPLACE INTO source_signatures({self.COLUMNS}) VALUES (?,?,?,?,?,?,?,?)', changed)


# Frontmatter that names a record, links it or sets its policy. The secret filter leaves these as
# written: a masked id, project or reference would point somewhere else. A note's own `source` is
# not one of them: the index stores the file's path there, so the field holds text, often a URL.
STRUCTURAL_FIELDS = frozenset((
    'id', 'kind', 'status', 'project', 'project_id', 'priority', 'revision', 'supersedes', 'evidence_refs', 'refs', 'source_sha256',
    'workspace_readers', 'completion_contract', 'visibility', 'private', 'trust', 'sensitivity', 'remote_allowed', 'kaynak_guveni',
    'created_at', 'updated_at', 'due_at', 'due', 'generated', 'event_id', 'session', 'harness'))


def _names_a_day(metadata):
    keys = {str(key).casefold() for key, value in metadata.items() if value}
    return not keys.isdisjoint(('created_at', 'created', 'date_created', 'date', 'tarih', 'updated_at', *RECENCY_ALIASES))


class SyncEngine:
    # What the last scan skipped on the user's word; None while no index.json exists.
    index_exclusions = None
    # Folded names that scan took out of the index; None until a scan has run on this engine.
    excluded_dir_keys = None
    excluded_root_dir_keys = None
    # Sources that scan could not read or parse, so it indexed no record and no visibility for
    # them; None until a scan has run on this engine.
    unreadable_sources = None
    unreadable_dirs = ()
    # None: the secret_filter preference decides at each write (base). A CLI write run outside
    # the vault sets 'mask' or 'refuse' from one preference snapshot for that invocation; 'refuse'
    # runs the same detector on the same text and raises instead of masking (PREFERENCES.md).
    secret_policy = None

    def projection_helpers(self):
        return _hash, atomic, render

    def __init__(self, vault_root, state_dir, *, busy_timeout=None):
        options = {} if busy_timeout is None else {"busy_timeout": busy_timeout}
        self.store = MemoryStore(state_dir, vault_root, **options)
        self.root = self.store.vault_root
        self.state = self.store.state_dir
        self.journal = self.state / 'markdown-journal'
        self.journal.mkdir(exist_ok=True, mode=0o700)
        # (source, sha256 before, sha256 written, refresh) of each source this engine replaced, in order;
        # refresh is True for a homepage refresh write, not the write the caller asked for (#771 item 4).
        self.writes = None  # enabled only for the lifetime of an attributed CLI command
        with self.store._connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='markdown_task_revisions'").fetchone():
                db.execute('BEGIN IMMEDIATE')  # a new index: one commit for the three statements
            db.execute('CREATE TABLE IF NOT EXISTS markdown_sources(id TEXT PRIMARY KEY, source TEXT NOT NULL)')
            db.execute('CREATE INDEX IF NOT EXISTS markdown_source_lookup ON markdown_sources(source)')
            db.execute('CREATE TABLE IF NOT EXISTS markdown_task_revisions(id_hash TEXT PRIMARY KEY, revision INTEGER NOT NULL)')

    @classmethod
    def reader(cls, store):
        """Read-only view over an open MemoryStore for doctor: no journal directory, no schema write."""
        engine = cls.__new__(cls)
        engine.store = store
        engine.root = store.vault_root
        engine.state = store.state_dir
        engine.journal = engine.state / 'markdown-journal'
        engine.writes = None
        return engine

    def snapshot_context(self, **kwargs):
        return self.store.snapshot_context(**kwargs)

    def _screens(self):
        if self.secret_policy is not None:
            return True
        try:
            return read_preferences(self.root)['secret_filter']
        except (ValueError, OSError):
            # A damaged settings file must not stop receipts and note writes (doctor names it);
            # an unknown choice is read as on, the side that never stores an unscreened secret.
            return True

    def _refuse_or(self, original, protected, count):
        if self.secret_policy != 'refuse':
            return protected, count
        if count:
            raise OutsideSecretRefused(refusal('the text being written'))
        return original, 0

    def _protect(self, text, late=True):
        if not self._screens():
            return text, 0
        return self._refuse_or(text, *redact_secrets(text, self.state, preserve_status=True, late=late))

    def _protect_metadata(self, metadata):
        if not self._screens() or not metadata:
            return metadata, 0
        total_redacted = 0
        protected = dict(metadata)

        for field in ('title', 'next_action', 'completion_criterion'):
            if field in protected and isinstance(protected[field], str):
                redacted_text, count = redact_secrets(protected[field], self.state, preserve_status=True)
                total_redacted += count
                protected[field] = redacted_text

        # Every other field a writer fills (summary, tags, aliases, owner, a key of their own) is read
        # like facts. A structural field keeps its value: masking it would change which record it is.
        fields = [field for field in protected if field not in STRUCTURAL_FIELDS
                  and field not in ('title', 'next_action', 'completion_criterion')
                  and (field != 'facts' or isinstance(protected[field], dict))]
        if fields:
            by_itself = {}

            def _as_masked_by_itself(value):
                if isinstance(value, dict):
                    return {key: _as_masked_by_itself(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [_as_masked_by_itself(item) for item in value]
                return by_itself.get(value, value) if isinstance(value, str) else value

            def _walk_facts(facts_dict, prose=False):
                nonlocal total_redacted
                result = {}

                def _redact_scalar(value, key):
                    redacted, count = redact_secrets(value, self.state, preserve_status=prose)
                    # A rule that runs last masks its own part only (`_authToken=...`, `sqlcmd -P ...`). Alone it does
                    # not settle the value: under a secret's name the whole value goes, as it did without that rule.
                    by_itself[value] = redacted
                    late = count == 0
                    if count > 0 and redact_secrets(value, self.state, preserve_status=prose, late=False)[1]:
                        return redacted, count
                    quoted = json.dumps(value, ensure_ascii=False)
                    _, fallback = redact_secrets(f'{key}: {quoted}', self.state, preserve_status=prose, late=late)
                    # `description: "Parola: gerekli"` is a status sentence quoted by this probe, not a value
                    # under a secret's name: in prose the name has to take part in the match, as a label or
                    # as the header of `Authorization: "Token ..."`, which means nothing under another name.
                    if fallback > 0 and (not prose or redact_secrets(f'{key}: "Zq7Xw9Kt2Lm4"', self.state)[1]
                                         or not redact_secrets(f'x: {quoted}', self.state, late=late)[1]):
                        return '[REDACTED]', fallback
                    return redacted, count

                for k, v in facts_dict.items():
                    if isinstance(v, str):
                        result[k], count = _redact_scalar(v, k)
                        total_redacted += count
                    elif isinstance(v, dict):
                        result[k] = _walk_facts(v, prose)
                    elif isinstance(v, list):
                        new_list = []
                        for item in v:
                            if isinstance(item, str):
                                item_redacted, count = _redact_scalar(item, k)
                                new_list.append(item_redacted)
                                total_redacted += count
                            elif isinstance(item, dict):
                                new_list.append(_walk_facts(item, prose))
                            elif isinstance(item, list):
                                new_list.append(_walk_facts({k: item}, prose)[k])
                            else:
                                new_list.append(item)
                        result[k] = new_list
                    else:
                        result[k] = v
                return result

            for field in fields:
                protected[field] = (_walk_facts(protected[field]) if field == 'facts'
                                    else _walk_facts({field: protected[field]}, prose=True)[field])
            # A recovery phrase split over the values (a list, a numbered map, one key per
            # word) is in no single string: the masked facts are read together once more, and
            # the part of every string a phrase covers is masked; the rest of a string stays.
            # The other fields are one map too (`kelime1: ...`, `kelime2: ...`); facts stay their own.
            for group in ([field for field in fields if field != 'facts'], [field for field in fields if field == 'facts']):
                covered, readings, seen = {}, [], set()
                # One word of a list can pass for a secret of its own (`mnemonic: [..., acoustic, ...]`: eight letters
                # under a secret's name). Its mask breaks the run, so the phrase is looked for in the values as given
                # and as masked without their names too. A note without a secret reads the same all three times.
                for source in (protected, metadata, _as_masked_by_itself(metadata)):
                    reading = {field: source[field] for field in group}  # `seed: [...]` keeps its label
                    if reading in readings:
                        continue
                    readings.append(reading)
                    shows = {}  # many phrases can stand in one string: read what its mask shows once
                    for run in _recovery_phrase_spans(reading, prose='facts' not in group):
                        fresh = False
                        for path, start, end in run:
                            if path not in shows:
                                given, text = reading, protected
                                for part in path:
                                    given, text = given[part], text[part]
                                parts = _shown_parts(given, text)
                                shows[path] = text, parts, [at for _shown, at, _length in parts]
                            text, parts, starts = shows[path]
                            for shown, at, length in parts[max(0, bisect_right(starts, start) - 1):bisect_right(starts, end)]:
                                low, high = max(start, at), min(end, at + length)
                                span = (shown + low - at, shown + high - at)
                                if low < high and text[slice(*span)].strip() and (path, span) not in seen:
                                    seen.add((path, span))
                                    covered.setdefault(path, []).append(span)
                                    fresh = True
                        total_redacted += fresh
                for path, spans in covered.items():
                    node = protected
                    for part in path[:-1]:
                        node = node[part]
                    text, merged = node[path[-1]], []
                    for start, end in sorted(spans):
                        if merged and start < merged[-1][1]:
                            merged[-1][1] = max(end, merged[-1][1])
                        else:
                            merged.append([start, end])
                    for start, end in reversed(merged):
                        text = text[:start] + '[REDACTED]' + text[end:]
                    node[path[-1]] = text

        return self._refuse_or(metadata, protected, total_redacted)

    def _record_redactions(self, count):
        if count:
            record_redactions(self.state, count)

    @staticmethod
    def _write_diagnostics(output, result):
        if result.get('status') in ('degraded', 'conflict'):
            warnings, withheld = agent_sync_warnings(result.get('warnings', []))
            conflicts = result.get('conflicts', [])
            output['source_sync'] = {'status': result['status'], 'warnings': warnings[:20],
                                     'warning_count': len(warnings), 'truncated': len(warnings) > 20}
            if conflicts:
                output['source_sync'].update(conflicts=conflicts[:20], conflict_count=len(conflicts),
                                             truncated=len(warnings) > 20 or len(conflicts) > 20)
            if withheld:
                output['source_sync']['privacy_frontmatter_count'] = withheld
        return output

    @staticmethod
    def _created_report(result, source):
        """What a new note or task says of the sync that indexed it: the warnings about itself, and the
        count and first few of the rest. In a vault with many old warnings the whole list was tens of
        kilobytes in answer to one small note; `sync` names every one."""
        warnings, withheld = agent_sync_warnings(result['warnings'])
        own = [warning for warning in warnings if warning.get('source') == source]
        rest = [warning for warning in warnings if warning.get('source') != source]
        conflicts = result['conflicts']
        report = {'status': result['status'], 'warnings': own + rest[:5], 'warning_count': len(warnings),
                  'conflicts': conflicts[:5], 'conflict_count': len(conflicts),
                  'truncated': len(rest) > 5 or len(conflicts) > 5}
        if withheld:
            report['privacy_frontmatter_count'] = withheld
        return {'warnings': own, 'conflicts': [], 'source_sync': report}  # a conflict here refused the write

    @staticmethod
    def _source_issues(result, source, record_id=None):
        return [item for key in ('warnings', 'conflicts') for item in result.get(key, [])
                if isinstance(item, dict)
                and not (key == 'warnings' and is_informational_sync_warning(item))
                and (item.get('source') == source or
                     (record_id is not None and item.get('id') == record_id))]

    @staticmethod
    def _write_blockers(result, source=None, record_ids=()):
        # Another receipt's divergence leaves this write's projection intact; it stays in every sync report (#210).
        # Receipt view conflicts preserve edited or untracked generated views without blocking source writes (#323).
        # A duplicate id is a warning that costs its own copies only; a write that touches one still stops.
        from beyin_v3_projections import is_receipt_view_conflict
        return [item for item in result.get('conflicts', [])
                if not (item.get('kind') == 'receipt_divergence' and item.get('source') != source)
                and not (source is not None and item.get('id') is not None and item['id'] not in record_ids)
                and not is_receipt_view_conflict(item)] + [
                    item for item in result.get('warnings', [])
                    if item.get('kind') == DUPLICATE_ID and item['id'] in record_ids]

    def _path(self, relative, existing=False):
        if not isinstance(relative, str) or Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('relative source required')
        path = self.root / relative
        try:
            resolved = path.resolve()
        except (RuntimeError, OSError):
            raise ValueError('symlink source rejected')
        if not resolved.is_relative_to(self.root):
            raise ValueError('source outside vault')
        cursor = path
        while cursor != self.root:
            if cursor.is_symlink():
                raise ValueError('symlink source rejected')
            cursor = cursor.parent
        if inside_nested_checkout(self.root, resolved):
            raise ValueError('source belongs to a nested Git repository')
        if existing and not path.is_file():
            raise ValueError('source missing')
        return path

    def _scan_path(self, relative):
        """Prove a walk entry's realpath using the already resolved vault root."""
        if not isinstance(relative, str):
            raise ValueError('relative source required')
        if os.name == 'posix':
            if relative.startswith('/') or '..' in relative.split('/'):
                raise ValueError('relative source required')
        else:
            parsed = Path(relative)
            if parsed.is_absolute() or '..' in parsed.parts:
                raise ValueError('relative source required')
        path = self.root / relative
        if os.name != 'posix' and not path.is_relative_to(self.root):
            raise ValueError('source outside vault')
        # Check all parents. A rename followed by a symlink above the vault
        # may preserve the vault inode even though its real path has changed.
        cursor = str(path)
        while True:
            if os.name == 'posix':
                cut = cursor.rfind('/')
                if cut <= 0:
                    break
                cursor = cursor[:cut]
            else:
                parent = os.path.dirname(cursor)
                if parent == os.path.dirname(parent):
                    break
                cursor = parent
            if _path_redirected(cursor):
                checked = self._path(relative, existing=True)
                return checked, checked.resolve()
        try:
            info = path.stat(follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_reparse_tag', 0):
                return path, path
        except OSError:
            pass
        # Preserve normal errors for missing, symlinked and outside sources.
        checked = self._path(relative, existing=True)
        return checked, checked.resolve()

    def _settled_id(self, cache, relative, view_paths, view_identities):
        """The indexed id of an unchanged plain note in a folder just proven to hold no link, else None.

        None sends the note through the full path proof, which every note that is read still gets.
        """
        path, row = self.root / relative, cache.rows.get(relative)
        if row is None or not row[5]:
            return None  # new or not settled yet: it is read anyway
        if relative in view_paths or (view_identities and self._source_identity(path) in view_identities):
            return None
        try:
            st = source_stat(path, follow_symlinks=False)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
            return None
        return cache.lookup(relative, st)

    @staticmethod
    def _source_identity(path):
        """One file under another spelling (case-insensitive volume) is one source."""
        try:
            info = os.stat(path)
        except (OSError, ValueError):
            info = None
        if info is not None and info.st_ino:
            return info.st_dev, info.st_ino
        return unicodedata.normalize('NFC', os.path.normcase(str(path)))

    def _canonical_refs(self, metadata):
        """Store validated refs as vault-relative POSIX paths, like receipt refs."""
        refs = metadata.get('evidence_refs')
        if isinstance(refs, list):
            metadata['evidence_refs'] = [self._path(ref).relative_to(self.root).as_posix() for ref in refs]

    @staticmethod
    def _evidence_identity_issue(path, task_id):
        """Newly linked strict evidence must name its task and carry a plausible timestamp."""
        try:
            if path.stat().st_mtime > time.time() + EVIDENCE_FUTURE_SLACK_SECONDS:
                return 'evidence file has an invalid future modification time'
            with path.open('rb') as handle:
                head = handle.read(EVIDENCE_SCAN_BYTES)
                # One lookahead byte distinguishes real EOF from a truncated scan.
                truncated = bool(handle.read(1))
        except OSError:
            return 'evidence file must contain the matching task identifier'
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        text = unicodedata.normalize('NFC', decoder.decode(head, final=not truncated))
        if truncated:
            # The limit may cut an identifier (or a UTF-8 tail), so a trailing run cannot end a match.
            # Matched on the reversed text: `[\w.-]+$` backtracks quadratically over a long run.
            text = text[:len(text) - re.match(r'[\w.-]*', text[::-1]).end()]
        task_id = unicodedata.normalize('NFC', str(task_id))
        # A dot or hyphen continues the identifier only before another word character (T-1.2,
        # T-1-b); at a sentence end ("Done: T-1.") it is punctuation.
        if not re.search(r'(?<![\w.-])' + re.escape(task_id) + r'(?![.-]*\w)', text):
            return 'evidence file must contain the matching task identifier'
        return None

    def _ref_identities(self, refs):
        """Source identities of stored evidence refs; refs that no longer resolve are skipped."""
        identities = set()
        for ref in refs if isinstance(refs, list) else ():
            try:
                identities.add(self._source_identity(self._path(ref)))
            except ValueError:
                continue
        return identities

    def _completion_issue(self, metadata, task_source=None, linked=None):
        """Validate an opt-in task contract without changing its evidence sources.

        `linked` holds the identities of evidence a strict done task already had before this
        write; each other ref is newly linked and must name the task. None (doctor, or a write
        that links no evidence) skips that check, so evidence accepted when a task was closed
        is never re-judged and an upgrade cannot turn a completed task invalid."""
        contract = metadata.get('completion_contract')
        if contract is not None and contract != 'strict':
            return 'completion_contract must be strict when set'
        criterion = metadata.get('completion_criterion')
        if criterion is not None and (not isinstance(criterion, str) or not criterion.strip()):
            return 'completion_criterion must be nonempty text'
        refs = metadata.get('evidence_refs', [])
        if not isinstance(refs, list) or not all(isinstance(ref, str) and ref.strip() for ref in refs):
            return 'evidence_refs must be a list of source paths'
        if contract == 'strict' and not criterion:
            return 'strict task requires completion_criterion'
        if contract == 'strict' and metadata.get('status') == 'done' and not refs:
            return 'strict done task requires evidence_refs'
        task_identity = None
        if task_source is not None and refs:
            try:
                task_identity = self._source_identity(self._path(task_source))
            except ValueError:
                return 'task source is unavailable or outside vault'
        verify = (linked is not None and contract == 'strict' and metadata.get('status') == 'done'
                  and metadata.get('id'))
        seen = set()
        for ref in refs:
            try:
                path = self._path(ref, existing=metadata.get('status') != 'cancelled')
            except ValueError:
                return 'evidence ref must be an existing vault source'
            identity = self._source_identity(path)
            if identity in seen:
                return 'evidence_refs must not repeat a source'
            seen.add(identity)
            if task_identity is not None and identity == task_identity:
                return 'evidence ref cannot be the task source itself'
            if verify and identity not in linked:
                issue = self._evidence_identity_issue(path, metadata['id'])
                if issue:
                    return issue
        return None

    def completion_health(self):
        """Report legacy done tasks and invalid strict contracts without editing sources."""
        with self.store._connect() as db:
            records = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records ORDER BY id')]
        legacy_done, strict_issues = [], []
        for record in records:
            if record.get('kind') != 'task':
                continue
            if record.get('completion_contract') is not None:
                issue = self._completion_issue(record, record.get('source'))
                if issue:
                    strict_issues.append({'id': record.get('id'), 'source': record.get('source'), 'reason': issue})
            elif record.get('status') == 'done':
                legacy_done.append({'id': record.get('id'), 'source': record.get('source')})
        from beyin_v3_projections import bounded_rows
        return bounded_rows(records, strict_issue=('strict_issues', strict_issues), legacy_done=('legacy_done', legacy_done))

    def validity_health(self):
        """Report `validity: rejected` that has no effect because the record is not an inference or preference,
        and, for review only, current notes that link to a rejected inference or preference."""
        with self.store._connect() as db:
            records = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records ORDER BY id')]
        ignored = [{'id': record.get('id'), 'source': record.get('source'), 'kind': record.get('kind')}
                   for record in records
                   if record.get('validity') == 'rejected' and not _rejection_kind(record)]
        dependents, ambiguous = rejected_dependents(records)
        from beyin_v3_projections import bounded_rows, private_sources
        hidden = private_sources(records)
        # `link` is the citing note's own text; where it leads is not named when that note is private.
        dependents = [{key: value for key, value in row.items() if not key.startswith('rejected_')}
                      if row['rejected_source'] in hidden else row for row in dependents]
        ambiguous = [dict(row, candidates=[source for source in row['candidates'] if source not in hidden]) for row in ambiguous]
        return bounded_rows(records, ignored_rejection=('ignored_rejections', ignored),
                            rejected_dependent=('rejected_dependents', dependents),
                            ambiguous_rejected_link=('ambiguous_rejected_links', ambiguous))

    def review_health(self, today=None, source_verified=False):
        return review_health(self.store, today, source_verified)

    def supersedes_health(self):
        """Report supersedes values that retire nothing: unresolved, ambiguous, the note itself or a cycle."""
        with self.store._connect() as db:
            records = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records ORDER BY id')]
        from beyin_v3_projections import bounded_rows
        return bounded_rows(records, dead=('dead', resolve_supersedes(records)[1]))

    @staticmethod
    def _check_text_fields(text, metadata):
        """A list or a number where one text belongs, and an empty `id:`, are refused with their line."""
        for field in ('id', *_ONE_VALUE_FIELDS):
            value = metadata.get(field)
            if isinstance(value, str) or value is None and (field != 'id' or field not in metadata):
                continue
            for number, line in enumerate(text.splitlines()[1:], 2):
                if line.strip() == '---' or line.lstrip().startswith('{'):
                    break  # JSON: the record check names the field
                if line.startswith(field + ':'):
                    raise ValueError(f'unsupported YAML metadata: line {number}; write one value as text, as in `{field}: "value"`')

    @staticmethod
    def _read_source(path, st):
        """Bytes and frontmatter of one source, with the checks every source gets before indexing."""
        _check_source_size(st.st_size)
        raw = path.read_bytes()
        _check_source_size(len(raw))  # grew after the stat
        text = decode_utf8(raw)  # Names CESU-8 and lone surrogates in the warning.
        metadata, body, privacy_warnings, _ = _parse_frontmatter(text)
        _check_record_depth(metadata, 'frontmatter')  # what is stored, every reader decodes
        SyncEngine._check_text_fields(text, metadata)
        if metadata.get('kind') == 'task' and body.lstrip().startswith('---'):
            raise ValueError('task has embedded frontmatter; reconcile metadata and body explicitly')
        return raw, metadata, body, privacy_warnings

    def _skipped_unindexed(self, path, relative, st):
        """True when the ordinary scan reads this source and leaves it out without a warning."""
        try:
            _raw, metadata, _body, _warnings = self._read_source(path, st)
        except (ValueError, OSError, UnicodeError, RecursionError):
            return False
        if metadata.get('kind') != 'receipt' and metadata.get('generated') is not True:
            return False
        # A receipt view found for the first time is registered by the ordinary scan.
        return not (metadata.get('generated') is True and metadata.get('kind') == 'receipt-index'
                    and is_receipt_view_source(relative, proven=True))

    def _fast_unchanged_scan(self, cache, view_paths, view_identities):
        """Prove every indexed source is still present and settled, or request a normal scan.

        One os.scandir walk replaces the per-file realpath proof of the ordinary scan: each
        directory is checked once for a symlink or reparse point, every source must be a plain
        file whose stat signature and payload hash match its settled row, and the source map
        must carry sync's current learning_map_epoch generation. Anything else returns None.
        """
        if cache is None or cache.full or not cache.rows or len(cache.rows) != len(cache.sources):
            return None
        if any(not row[5] for row in cache.rows.values()):
            return None
        try:
            from beyin_v3_learning import _verified_map
            if not _verified_map(cache.db):
                return None
        except (ImportError, sqlite3.Error):
            return None

        # The map only certifies ownership. Keep the usual payload hash and stat
        # checks, and leave all visibility decisions to the normal readers.
        if any(_path_redirected(path) for path in (self.root, *self.root.parents)):
            return None
        excluded = self.excluded_dir_keys
        root_excluded = self.excluded_root_dir_keys
        if cache.excluded != (_names_value(excluded), _names_value(root_excluded)):
            return None  # a list changed since the last sync
        report = dict(self.index_exclusions, pruned_dirs=[]) if (excluded or root_excluded) else self.index_exclusions
        sources = {}
        stack = [(str(self.root), '')]
        try:
            while stack:
                directory, prefix = stack.pop()
                if _path_redirected(directory):
                    return None
                with os.scandir(directory) as listing:
                    entries = sorted(listing, key=lambda entry: entry.name)
                if prefix and any(entry.name == '.git' for entry in entries):
                    continue
                dirs = []
                siblings = {entry.name.casefold(): entry.name for entry in entries if not entry.is_dir()}
                for entry in entries:
                    name = entry.name
                    if entry.is_dir(follow_symlinks=False):
                        if not scan_skips_dir(name, sensitive_excluded):
                            if not _utf8_name(name):
                                return None
                            dirs.append(name)
                        continue
                    if scan_skips_file(name):
                        continue
                    # Names the ordinary scan warns about or lists as a possible copy.
                    if not _utf8_name(name) or stamped_copy(name) or numbered_copy_of(name, siblings) is not None:
                        return None
                    relative = prefix + name
                    if entry.is_symlink():
                        return None
                    if relative in view_paths:
                        st = os.stat(entry.path, follow_symlinks=False)
                        if not stat.S_ISREG(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
                            return None
                        continue
                    # Same order as the ordinary scan: the alias check first, then the stat
                    # whose signature is looked up, so a replacement during the alias check
                    # shows up as a changed signature.
                    if view_identities and self._source_identity(entry.path) in view_identities:
                        return None
                    st = source_stat(entry.path, follow_symlinks=False)
                    if not stat.S_ISREG(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
                        return None
                    key = cache.lookup(relative, st)
                    if key is None:
                        # Generated notes and receipts are read and left out on every
                        # ordinary scan, so they never have a signature row. Read them
                        # the same way here; anything else is a change.
                        if not self._skipped_unindexed(Path(entry.path), relative, st):
                            return None
                        continue
                    sources[relative] = key
                if excluded or root_excluded:
                    dirs = prune_excluded(self.root, directory, dirs, excluded, report, root_excluded)
                for name in reversed(dirs):
                    stack.append((os.path.join(directory, name), prefix + name + '/'))
        except OSError:
            return None
        if len(sources) != len(cache.sources):
            return None
        self.index_exclusions = report
        self.source_ids = sources
        return dict.fromkeys(sources.values()), [self._frontmatter_warning(relative, reason) for relative in sources
                                                 for reason in cache.reasons.get(relative, ())], []

    @staticmethod
    def _frontmatter_warning(relative, reason):
        return {'source': relative, 'kind': 'privacy_frontmatter', 'reason': reason}

    def _scan(self, cache=None, receipt_views=(), alias_identities=()):
        """Read every source. With sync's signature cache, an unchanged indexed source is not read
        and its value in the returned records is None: sync keeps that record as indexed."""
        records, warnings, conflicts = {}, [], []
        duplicate = set()
        source_ids = {}
        # Stored by project_receipts with this sync's record deletions, like excluded_dir_keys.
        unreadable = self.unreadable_sources = set()
        # Provenance is independent of editable frontmatter. Prove paths before
        # taking their identities so aliases on case-insensitive volumes are also
        # excluded, without treating distinct case-sensitive files as the same note.
        view_paths = self.receipt_view_sources = set(receipt_views)
        self.discovered_receipt_views = {}
        view_identities = set(alias_identities)
        for relative in view_paths:
            try:
                _, resolved = self._scan_path(relative)
                view_identities.add(self._source_identity(resolved))
            except (ValueError, OSError):
                # The walk/projection still reports an unsafe or unreadable path.
                pass
        self.copy_candidates = []
        # Read once per sync, not per directory: the config cannot change mid-walk.
        excluded, self.index_exclusions = index_exclusions(self.state, self.root)
        # A listed name the walk skips anyway is a no-op. One set prunes below and is stored by
        # project_receipts in this sync's transaction, so the receipt readers withhold exactly
        # what the list took out of the index.
        excluded = self.excluded_dir_keys = applied_keys(excluded, EXCLUDED_DIRS)
        root_excluded = self.excluded_root_dir_keys = root_applied_keys(
            root_keys(self.index_exclusions), EXCLUDED_DIRS)
        # os.walk passes over a directory it cannot list; sync decides what that means (#1367).
        unreadable_dirs = self.unreadable_dirs = []

        fast = self._fast_unchanged_scan(cache, view_paths, view_identities)
        if fast is not None:
            return fast
        if cache is not None:
            cache.kept.clear()  # discard partial hits before the normal scan

        def unlisted(error):
            try:
                relative = Path(error.filename).relative_to(self.root).as_posix()
            except (TypeError, ValueError):
                return
            unreadable_dirs.append(('' if relative == '.' else relative, type(error).__name__))

        for directory, dirs, files in os.walk(self.root, followlinks=False, onerror=unlisted):
            if Path(directory) != self.root and ('.git' in dirs or '.git' in files):
                dirs.clear()
                continue
            dirs[:] = sorted(d for d in dirs if not scan_skips_dir(d, sensitive_excluded) and not (Path(directory) / d).is_symlink())
            # A name that is not UTF-8 can be neither stored nor cited by a receipt: one warning,
            # under a printable name, and nothing below it is read.
            for name in [d for d in dirs if not _utf8_name(d)]:
                dirs.remove(name)
                warnings.append({'source': _printable_source(Path(directory).relative_to(self.root), name),
                                 'reason': NAME_NOT_UTF8})
            if excluded or root_excluded:
                # Pruned here, so an excluded tree is never listed, read or hashed.
                dirs[:] = prune_excluded(self.root, directory, dirs, excluded, self.index_exclusions, root_excluded)
            siblings = {name.casefold(): name for name in files}
            relative_directory = None
            # The parents are looked at once per folder, not once per note: one edited note brings the
            # whole vault through here while the prompt waits, and on Windows each look opens a folder (#1534).
            plain_folder = files and cache is not None and not cache.full and not any(
                _path_redirected(parent) for parent in (Path(directory), *Path(directory).parents))
            for name in sorted(files):
                if scan_skips_file(name):
                    continue
                if relative_directory is None:
                    relative_directory = Path(directory).relative_to(self.root)
                    prefix = relative_directory.as_posix() + '/' if relative_directory.parts else ''
                if stamped_copy(name):
                    # Never indexed; a name that is not UTF-8 is shown printable, as below.
                    warnings.append(_source_warning(_printable_source(relative_directory, name),
                                                    'file sync conflict copy; compare it with the original, '
                                                    'keep the right side and delete the other', Path(directory) / name))
                    continue
                if not _utf8_name(name):
                    warnings.append({'source': _printable_source(relative_directory, name),
                                     'reason': NAME_NOT_UTF8})
                    continue
                relative = prefix + name
                original = numbered_copy_of(name, siblings)
                if original is not None:
                    candidate = self._copy_candidate(Path(directory), name, original)
                    if candidate['same_content'] is not False or not untitled(original[:-3]):
                        self.copy_candidates.append(candidate)
                        warning = _source_warning(relative, 'possible file sync copy; compare it with the original, '
                                                            'keep the right side and delete the other', Path(directory) / name)
                        if self._name_hidden(Path(directory), original):
                            warning['hidden'] = True  # the copy's name is the private note's name
                        warnings.append(warning)
                try:
                    id = self._settled_id(cache, relative, view_paths, view_identities) if plain_folder else None
                    if id is None:
                        # Path proof first: an outside-vault or symlinked source keeps its rejection reason.
                        path, resolved = self._scan_path(relative)
                        if (relative in view_paths or
                                (view_identities and self._source_identity(resolved) in view_identities)):
                            view_paths.add(relative)  # retain proven aliases for historical cleanup
                            # Before cache lookup: prior versions may have indexed an
                            # edited view. Omitting it also retires its owned record and
                            # signature through sync's normal stale-source cleanup.
                            continue
                        # A note can change during the view identity check. Only a
                        # fresh stat after that check may authorize a cache hit.
                        st = source_stat(resolved, follow_symlinks=False)
                        if not stat.S_ISREG(st.st_mode) or getattr(st, 'st_reparse_tag', 0):
                            raise ValueError('source changed while scanning')
                        if cache is not None:
                            id = cache.lookup(relative, st)
                    if id is not None:
                        # Not decoded: sync leaves an unchanged indexed record as it is.
                        if id in records:
                            duplicate.add(id)
                        source_ids[relative] = id
                        records[id] = None
                        warnings.extend(self._frontmatter_warning(relative, reason)
                                        for reason in cache.reasons.get(relative, ()))
                        continue
                    raw, metadata, body, privacy_warnings = self._read_source(path, st)
                    if metadata.get('kind') == 'receipt' or metadata.get('generated') is True:
                        if (metadata.get('generated') is True and metadata.get('kind') == 'receipt-index' and
                                is_receipt_view_source(relative, proven=True)):
                            view_paths.add(relative)
                            self.discovered_receipt_views[relative] = _hash(raw)
                        continue
                    record = dict(metadata, source=relative, text=body)
                    record.setdefault('id', 'md-' + _hash(relative)[:24])
                    if record.get('kind') is None:
                        record['kind'] = 'note'
                    if isinstance(record.get('aliases'), str):
                        record['aliases'] = [record['aliases']]  # `aliases: Ali`: search reads a list only
                    record = self.store._validate(record, _resolved_source=resolved)
                    if record['source_sha256'] != _hash(raw):
                        raise ValueError('source changed while scanning')
                    # The raw bytes are valid UTF-8, but a JSON escape such as "\ud800" decodes to
                    # text SQLite cannot bind: checked here, where the warning names this source.
                    try:
                        _json(record).encode('utf-8')
                    except UnicodeEncodeError:
                        raise ValueError('frontmatter holds a lone surrogate escape (such as \\ud800); '
                                         'write the intended character instead') from None
                    warnings.extend(self._frontmatter_warning(relative, reason) for reason in privacy_warnings)
                    undated = unread_due_date(record)
                    if undated:
                        warnings.append({'source': relative, 'kind': 'task_date', 'reason': DUE_DATE_REASON,
                                         **({} if effective_visibility(record) in ('public', 'internal') else {'hidden': True})})
                    if record['id'] in records:
                        duplicate.add(record['id'])
                    source_ids[relative] = record['id']
                    records[record['id']] = record
                    if cache is not None and not undated:
                        cache.read(relative, st, record['id'], privacy_warnings)
                except (ValueError, OSError, UnicodeError, RecursionError) as exc:
                    # Whatever this source's bytes cause stays this source's warning; deeply
                    # nested frontmatter JSON raises RecursionError, not ValueError.
                    reason = FRONTMATTER_TOO_DEEP if isinstance(exc, RecursionError) else str(exc)
                    warnings.append(_source_warning(relative, reason, Path(directory) / name, refused=True))
                    unreadable.add(relative)
        self.source_ids = source_ids
        copies = {}
        if duplicate:
            for source, id in source_ids.items():
                if id in duplicate:
                    copies.setdefault(id, []).append(source)
        for id, sources in sorted(copies.items()):
            records.pop(id, None)
            # Every copy leaves the index, so none has a known visibility any more: like an
            # unreadable source, each keeps the receipts that cite it withheld. Otherwise a note
            # that copies a private note's id would open that note's receipts.
            unreadable.update(sources)
            private = {source for source in sources if self._private_source(source)}
            # `Terapi 1.md`, a copy of the private `Terapi.md` without its mark, still carries its name.
            stem = lambda source: source.rpartition('/')[2].removesuffix('.md').casefold()
            private_names = tuple(map(stem, private))
            private.update(source for source in sources if stem(source).startswith(private_names))
            open_copies = [source for source in sources if source not in private]
            for source in sources:
                # A template that carries an id can give it to hundreds of notes: the list stays short.
                # Only the warning of a private copy, which agents read without any path, names private ones.
                shown = sources if source in private else open_copies
                warnings.append({'source': source, 'kind': DUPLICATE_ID, 'id': id, 'sources': shown[:10],
                                 **({'source_count': len(sources)} if len(sources) > len(shown[:10]) else {}),
                                 'reason': DUPLICATE_ID_REASON, **({'hidden': True} if source in private else {})})
        return records, warnings, conflicts

    def _private_source(self, relative):
        """True unless the file provably does not ask to stay private: its path is then not listed."""
        try:
            path, _ = self._scan_path(relative)
            _, metadata, _, privacy = self._read_source(path, path.stat())
        except (ValueError, OSError, UnicodeError, RecursionError):
            return True
        return bool(privacy) or metadata.get('visibility') not in (None, 'public', 'internal')

    def _name_hidden(self, directory, *names):
        """Whether a copy, or the note it was made of, is private: its name then stays out of the agents'
        warnings. A file that cannot be read may be."""
        try:
            for name in names:
                path = directory / name
                if path.is_symlink():
                    continue  # it is read nowhere; its target is not this vault's to look at
                _check_source_size(path.stat().st_size)
                if raw_header_hides(path.read_bytes()):
                    return True
        except FileNotFoundError:
            return False  # gone since the folder was listed
        except (OSError, ValueError):
            return True
        return False

    def _copy_candidate(self, directory, name, original):
        """A numbered file beside its possible original, for the report; reads both only here."""
        candidate = {'source': (directory / name).relative_to(self.root).as_posix(),
                     'original': (directory / original).relative_to(self.root).as_posix()}
        try:
            # Reporting must obey the same source boundary as indexing. In particular,
            # never follow an external sibling symlink merely to compare its contents.
            copy_path, _ = self._scan_path(candidate['source'])
            original_path, _ = self._scan_path(candidate['original'])
            _check_source_size(copy_path.stat().st_size)  # never read an oversized file whole
            _check_source_size(original_path.stat().st_size)
            candidate['same_content'] = copy_path.read_bytes() == original_path.read_bytes()
        except (OSError, ValueError):
            candidate['same_content'] = None
        return candidate

    @staticmethod
    def _set_aside(entry):
        """Keep a journal that must not be replayed for inspection: same bytes, outside the replay glob."""
        from uuid import uuid4
        saved = entry.with_suffix('.' + uuid4().hex + '.diverged')
        rename_file(entry, saved)
        return saved.name

    def _recover(self, db, note_locks=None, warnings=None):
        completed, conflicts = [], []
        warnings = [] if warnings is None else warnings
        for entry in sorted(self.journal.glob('*.json')):
            try:
                intent = json.loads(entry.read_text(encoding='utf-8'))
                if intent.get('kind') == 'receipt':
                    event = intent['event']
                    if receipt_forgotten(self.root, _hash(event['event_id'])):
                        completed.append(entry)
                        continue
                    # The journal carries both the index row and the exact bytes to publish.
                    # Check their refs before replay, even when the old note has since moved.
                    _check_stored_receipt_refs(event['refs'])
                    try:
                        metadata, _ = parse(intent['content'])
                    except ValueError as exc:
                        # Earlier versions accepted a summary that quotes merge markers. These bytes never
                        # read back, and a pending journal is a conflict that blocks every other receipt.
                        warnings.append({'source': intent['source'], 'kind': 'receipt_journal_unreadable',
                                         'journal': self._set_aside(entry),
                                         'reason': 'interrupted receipt of an earlier version cannot be read back '
                                                   f'({exc}); its journal is kept as *.diverged in the state folder'})
                        continue
                    if metadata.get('refs') != event['refs']:
                        raise ReceiptConflict('receipt journal refs differ from source')
                # Failed note-create operations can leave an intent behind. Its
                # replay is a note writer too. Never wait here while holding a DB
                # transaction: another writer may hold the note lock and need it.
                with ExitStack() as guard:
                    if intent.get('kind') == 'note':
                        try:
                            guard.enter_context(note_locked(self, timeout=0))
                        except NoteConflict:
                            # A live writer holds the lock (the OS releases it when a
                            # process dies). Its own sync, or a later one, replays this
                            # journal; a concurrent hook sync is not a source conflict.
                            continue
                    path = self._path(intent['source'])
                    actual = _hash(path.read_bytes()) if path.exists() else None
                    desired = _hash(intent['content'])
                    if actual == intent['old_hash'] and intent.get('published') is not True:
                        atomic_note(path, intent['content'], expected_exists=actual is not None)
                        # The replay is a publication too: an undo before this sync commits stays.
                        # replaced_hash is diagnostic only; nothing reads it.
                        intent.update(old_hash=desired, replaced_hash=actual, published=True)
                        try:
                            atomic(entry, _json(intent))
                        except OSError:
                            pass  # Unmarked, the entry still completes when a later sync finds these bytes.
                    elif actual != desired:
                        # A later edit restoring old bytes must never revive this abandoned write.
                        # A published write that no longer matches was undone after the rename.
                        conflicts.append({'source': intent['source'], 'journal': self._set_aside(entry),
                                          'reason': 'recovery conflict; manual edit preserved; review the diverged journal'})
                        continue
                    if note_locks is not None:
                        # Reserve replayed notes until commit AND journal cleanup.
                        note_locks.enter_context(guard.pop_all())
                if intent['kind'] == 'receipt':
                    row = db.execute('SELECT payload FROM receipts WHERE id=?', (event['event_id'],)).fetchone()
                    if row:
                        previous = json.loads(row[0])
                        if (not _receipt_same_summary(previous['summary'], event['summary']) or
                                (previous['refs'], previous.get('links')) != (event['refs'], event.get('links'))):
                            raise ReceiptConflict('event id collision during recovery')
                    db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (event['event_id'], _json(event)))
                completed.append(entry)
            except (ValueError, OSError, KeyError, NoteConflict) as exc:
                conflicts.append({'journal': entry.name, 'reason': str(exc)})
        for entry in self.journal.glob('*.diverged'):
            try:  # a receipt's kept journal holds its whole summary: it goes with the receipt
                intent = json.loads(entry.read_text(encoding='utf-8'))
                if intent.get('kind') == 'receipt' and receipt_forgotten(self.root, _hash(intent['event']['event_id'])):
                    completed.append(entry)
            except (ValueError, OSError, KeyError, TypeError, AttributeError):
                continue  # kept for inspection
        return completed, conflicts

    def _receipt_event(self, relative, expected_summary=None, *, raw=None):
        """Rebuild a receipts row from its immutable source; ValueError when the file is not a valid receipt."""
        path = self._path(relative, existing=raw is None)
        if raw is None:
            _check_source_size(path.stat().st_size)
            # Keep legacy bytes available for exact reconstruction of old generated views.
            raw = path.read_bytes()
        # Forgetting can validate the originally captured bytes after an interrupted rename;
        # those bytes obey the same cap as a file read here.
        _check_source_size(len(raw))
        text = raw.decode('utf-8')
        if _has_conflict_markers(text):
            raise ValueError('unresolved git conflict markers; resolve the merge before sync')
        metadata, body = parse(text)
        event_id, harness, refs = metadata.get('event_id'), metadata.get('harness', 'manual'), metadata.get('refs')
        if metadata.get('kind') != 'receipt' or not isinstance(event_id, str) or not event_id.strip():
            raise ValueError('missing kind receipt or event_id')
        if path.name != _hash(event_id) + '.md':
            raise ValueError('filename does not match event_id hash')
        if harness not in HARNESSES + ('manual',):
            raise ValueError(f'invalid harness: {harness}')
        client = metadata.get('client')
        if client is not None and (not isinstance(client, str) or not RECEIPT_CLIENT_NAME.fullmatch(client)):
            raise ValueError('invalid receipt client')
        if harness == 'manual' and client in RECEIPT_CLIENTS:
            harness = client  # the backward-readable form _receipt_harness writes (#385)
        _check_stored_receipt_refs(refs)
        # The released reading, byte for byte: drop only the writer's final LF.
        # A CRLF checkout (core.autocrlf) keeps a trailing CR here, exactly as
        # V3.12 and older index it, so a row indexed by this engine still matches
        # their exact comparison after a rollback; replays tolerate that one CR.
        summary = body[:-1] if body.endswith('\n') else body
        # A legacy summary ending in CR fused with the writer's final LF. An
        # existing row disambiguates it; never rewrite that immutable payload.
        if expected_summary is not None and _receipt_lf(body) == _receipt_lf(expected_summary + '\n'):
            summary = expected_summary
        if not summary.strip():
            raise ValueError('empty receipt summary')
        event = {'event_id': event_id, 'summary': summary, 'refs': [Path(ref).as_posix() for ref in refs], 'harness': harness}
        if client is not None and client != harness:
            # A client this version does not know (a newer writer) stays manual like on older
            # versions; keeping the name lets an idempotent replay render the same bytes.
            event['client'] = client
        links = metadata.get('links')
        if links is not None:
            if not isinstance(links, list) or not links:
                raise ValueError('invalid receipt links')
            # Synced/restored receipts obey the same unconditional secret gate, as far as 3.33.0 knew it: a receipt
            # is never edited, so one accepted with `?_csrfToken=...` would be refused at every sync from now on.
            self._links(links, stored=True)
            event['links'] = links
        created_at, session = metadata.get('created_at'), metadata.get('session')
        if created_at is not None:
            # The stamp stays as written: UTC up to 3.29.0, the writer's local time and offset since (#1546).
            # Projections name daily/v3 by its local day (#149).
            if not isinstance(created_at, str) or datetime.fromisoformat(created_at).date().isoformat() != created_at[:10]:
                raise ValueError('invalid receipt created_at')
            event['created_at'] = created_at
        if session is not None:
            if not isinstance(session, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', session):
                raise ValueError('invalid receipt session')
            event['session'] = session
        return event

    def _scan_receipts(self, db, *, full=False):
        """Re-index receipt sources missing from local state, e.g. after a state reset or on a new device."""
        self._receipts_unchanged = self._receipts_scanned = False
        try:
            receipts_dir = self._path('receipts')
            if not receipts_dir.is_dir():
                return [], []
            # Every new source, local or synced from another device, is a new directory entry and
            # changes this signature; a fresh state has none stored. Warm syncs stop at one stat,
            # while --full rescans every file even when an in-place change left the directory mtime intact.
            stat = receipts_dir.stat()
            signature = f'{stat.st_dev}:{stat.st_ino}:{stat.st_mtime_ns}'
            if not full and db.execute("SELECT 1 FROM metadata WHERE key='receipt_scan_signature' AND value=?", (signature,)).fetchone():
                self._receipts_unchanged = True
                return [], []
            names = sorted(os.listdir(receipts_dir))
        except (ValueError, OSError) as exc:
            return [{'source': 'receipts', 'reason': str(exc)}], []
        warnings, conflicts, relinked = [], [], {}
        known = {_hash(row[0]) + '.md': json.loads(row[1]) for row in db.execute('SELECT id, payload FROM receipts')}
        forgotten = set()
        for name in names:
            marker = re.fullmatch(r'([0-9a-f]{64})\.forgotten', name)
            if not marker:
                continue
            digest = marker.group(1)
            try:
                if receipt_forgotten(self.root, digest):
                    forgotten.add(digest)
            except (ValueError, OSError):
                warnings.append({'source': 'receipts/' + name, 'reason': 'invalid receipt deletion marker'})
        local = _forgotten_here(self.state) if any(name[:-3] in forgotten for name in known) else set()
        for filename, event in known.items():
            if filename[:-3] in forgotten:
                # As on the forgetting device: zero the row's bytes rather than leave free space.
                db.execute('PRAGMA secure_delete=ON')
                db.execute('DELETE FROM receipts WHERE id=?', (event['event_id'],))
                if filename[:-3] not in local:
                    # Never silent: the marker came from another device, another tool or a file nobody
                    # meant to create. Reported once, by hash, in the sync that removes the row.
                    warnings.append({'source': 'receipts/' + filename[:-3] + '.forgotten',
                                     'kind': 'receipt_forgotten_by_marker',
                                     'reason': 'a deletion marker this device did not create removed this receipt '
                                               'from the local index; if nobody forgot it, delete the marker and '
                                               'keep or restore its source'})
        if forgotten and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                    "AND name='receipt_private_refs'").fetchone():
            db.executemany('DELETE FROM receipt_private_refs WHERE digest=?', ((digest,) for digest in forgotten))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_ref_origins'").fetchone():
                db.executemany('DELETE FROM receipt_ref_origins WHERE digest=?', ((digest,) for digest in forgotten))
        if forgotten and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                    "AND name='receipt_view_receipts'").fetchone():
            # The view quarantine keeps exact event ids; a forgotten one must not stay behind there.
            for ident, in db.execute('SELECT id FROM receipt_view_receipts').fetchall():
                if isinstance(ident, str) and _hash(ident) in forgotten:
                    db.execute('PRAGMA secure_delete=ON')
                    db.execute('DELETE FROM receipt_view_receipts WHERE id=?', (ident,))
        for name in names:
            if not re.fullmatch(r'[0-9a-f]{64}\.md', name):
                # receipt() writes only <hash>.md; that name with anything more is a sync service's
                # copy of an append-only receipt, never indexed, always shown. Other names were
                # never written by receipt().
                if re.fullmatch(r'[0-9a-f]{64}.+\.md', name, re.IGNORECASE):
                    warnings.append({'source': 'receipts/' + _printable_name(name), 'reason': 'file sync copy of a receipt; '
                                     'receipts are append-only, compare it with the original and delete the copy'})
                continue
            if name[:-3] in forgotten:
                continue
            rel = 'receipts/' + name
            try:
                event = self._receipt_event(rel, known.get(name, {}).get('summary'))
                if name in known:
                    # Indexed receipts stay authoritative, but a source that no longer matches them means
                    # another device wrote the same event_id and a merge kept its file (#205).
                    old = known[name]
                    if ((_without_link_targets(old['summary']), old['refs'], old.get('links')) !=
                            (_without_link_targets(event['summary']), event['refs'], event.get('links'))):
                        conflicts.append({'source': rel, 'kind': 'receipt_divergence',
                                          'reason': 'receipt source differs from indexed receipt; event_id reused on another device'})
                    elif event['summary'] != old['summary']:
                        # Obsidian updated a link here after its note was renamed or moved: the row follows the source.
                        db.execute('UPDATE receipts SET payload=? WHERE id=?',
                                   (_json(dict(old, summary=event['summary'])), old['event_id']))
                        relinked[rel] = (old['summary'], event['summary'])
                    continue
                db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (event['event_id'], _json(event)))
            except (ValueError, OSError, UnicodeError, RecursionError, sqlite3.DataError) as exc:
                # One statement, so a refused INSERT wrote nothing; nested JSON raises RecursionError.
                warnings.append({'source': rel, 'reason': 'frontmatter nested too deeply'
                                 if isinstance(exc, RecursionError) else str(exc)})
        import beyin_v3_projections as projections
        if relinked and hasattr(projections, 'follow_relinked_views'):  # interrupted upgrade
            projections.follow_relinked_views(self, db, relinked)
        # Rescan while a source is invalid, and while an entry added in the same timestamp tick
        # (up to 2 s on FAT, 1 s on HFS+) could still hide behind an unchanged mtime.
        if warnings or time.time_ns() - stat.st_mtime_ns <= 2_000_000_000:
            # Drop the stored one too: a source broken in place keeps the directory mtime, and a copy tool
            # can put back the mtime an earlier signature was stored for.
            db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
        else:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('receipt_scan_signature',?)", (signature,))
        self._receipts_scanned = True
        return warnings, conflicts

    def sync(self, full=False, recover_views=False, *, index_only=False, receipt_gate=None):
        """Refresh the state index. Full scans ignore cached signatures.

        An index-only scan leaves journal replay and vault writes to an explicit sync.
        """
        adoption = self._adopt_homepages()
        with ExitStack() as note_locks:
            result = self._sync(full, recover_views, note_locks, index_only, receipt_gate)
        if adoption:
            result.setdefault('warnings', []).append({'source': 'state', 'reason': adoption})
            if result.get('status') == 'succeeded':
                result['status'] = 'degraded'
        if not index_only and not getattr(self, '_homepage_busy', False):
            self._refresh_homepages(result)
        return result

    def _adopt_homepages(self):
        """Before any scan: once per state, the homepages already indexed keep write-back."""
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        try:
            from beyin_v3_homepages import adopt_existing
        except ImportError:
            return None  # An interrupted update left the older module, which keeps no selections.
        try:
            return adopt_existing(self)
        except (OSError, ValueError) as exc:  # Nothing in the old index may block the scan.
            return 'existing homepages not adopted: ' + str(exc)

    def _refresh_homepages(self, result, *, on_write=None):
        if getattr(self, '_homepage_busy', False):
            return
        self._homepage_busy = self._refreshing = True  # _refreshing marks refresh writes (#771 item 4)
        try:
            if _MODULE_DIR not in sys.path:
                sys.path.insert(0, _MODULE_DIR)
            from beyin_v3_homepages import reconcile
            try:
                outcome = reconcile(self, on_write=on_write)
            except (OSError, ValueError, NoteConflict, sqlite3.Error, RecursionError) as exc:
                # Source writes have already succeeded; refresh issues must not undo that result.
                # RecursionError: a stored value nested deeper than this stack can decode.
                reason = 'homepage data nested too deeply' if isinstance(exc, RecursionError) else str(exc)
                outcome = {'updated': 0, 'conflicts': [], 'warnings': [{'reason': reason}]}
            try:
                from beyin_v3_homepages import remember_open
                remember_open(self.store, outcome)
            except (ImportError, ValueError, sqlite3.Error):
                pass  # only doctor reads it; the result below still says it
            if outcome['updated'] or outcome['conflicts'] or outcome['warnings']:
                result['workspace_homepages'] = outcome
                if outcome['conflicts'] or outcome['warnings']:
                    if result.get('status') == 'succeeded':
                        result['status'] = 'degraded'
        finally:
            self._homepage_busy = self._refreshing = False

    def _settle_receipt_scan(self, db, conflicts, view_issues):
        """Decide whether the next sync has to rescan receipts/ in full.

        A receipt hidden by a directory mtime that did not move surfaces as a view conflict, so a
        new one asks for a rescan. A conflict that a full rescan already left in place, with the
        same bytes on disk, asks for no other: one kept manual edit would otherwise make every
        later sync read every receipt again. Receipt conflicts are only seen by the full scan
        and keep asking for it.
        """
        seen = self._view_issue_state(view_issues) if view_issues and not conflicts else None
        if seen is not None:
            if self._receipts_scanned:  # a missing or unreadable receipts/ is neither unchanged nor scanned
                db.execute("INSERT OR REPLACE INTO metadata VALUES ('receipt_scan_view_issues',?)", (seen,))
                return
            if db.execute("SELECT 1 FROM metadata WHERE key='receipt_scan_view_issues' AND value=?", (seen,)).fetchone():
                return
        db.execute("DELETE FROM metadata WHERE key='receipt_scan_view_issues'")
        if conflicts or view_issues:
            db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")

    def _view_issue_state(self, view_issues):
        """Fingerprint of the conflicting views, or None when one cannot be read."""
        try:
            return _hash(_json(sorted([issue['source'], issue['reason'], _hash(self._path(issue['source'], existing=True).read_bytes())]
                                      for issue in view_issues)))
        except (ValueError, OSError):
            return None

    @staticmethod
    def _supersedes_issues(db):
        """Return diagnostics and whether exact ids suffice for topic lookup."""
        try:
            # An earlier sync certified aligned ids and no edge, and triggers end the certificate with
            # any later write to either table: then every payload would be decoded to find that again.
            from beyin_v3_learning import _verified_map
            if _verified_map(db) == 'independent':
                return [], True
        except (ImportError, sqlite3.Error):
            pass
        # Preserve full decoding and diagnostic order. An empty string is
        # itself a broken reference in legacy data, unlike an empty list.
        rows, aligned = [], True
        for key, payload in db.execute('SELECT id,payload FROM records ORDER BY id'):
            row = json.loads(payload)
            rows.append(row)
            aligned = aligned and isinstance(row, dict) and row.get('id') == key
        if not any(isinstance(row, dict) and 'supersedes' in row and row['supersedes'] != [] for row in rows):
            return [], aligned
        return resolve_supersedes(rows)[1], False

    def _sync(self, full, recover_views, note_locks, index_only=False, gate=None):
        # Serialize recovery, source scan and projection across local processes.
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS learning_map_epoch('
                       'singleton INTEGER PRIMARY KEY CHECK(singleton=1), nonce BLOB NOT NULL, entries INTEGER NOT NULL)')
            import beyin_v3_projections as projections
            self._receipt_origins = projections.prepare_receipt_privacy(db)
            state_regression_warnings = []
            now_sec = int(time.time())
            stored_sync = db.execute("SELECT value FROM metadata WHERE key='last_sync_time'").fetchone()
            if stored_sync and stored_sync[0]:
                try:
                    prev_sync = int(stored_sync[0])
                    if prev_sync > now_sec + 180:
                        state_regression_warnings.append({
                            'source': 'state',
                            'reason': 'state regression detected (stored sync timestamp is in the future); '
                                      'run sync --full to re-verify state consistency'
                        })
                except (ValueError, TypeError):
                    pass
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('last_sync_time', ?)", (str(now_sec),))
            if index_only and any(self.journal.glob('*.json')):
                raise ValueError('pending source operation; run sync first')
            recovery_warnings = []
            completed, recovery_conflicts = ([], []) if index_only else self._recover(db, note_locks, recovery_warnings)
            # Recovery replaces the views, the only trace of a receipt the directory mtime hides.
            receipt_warnings, receipt_conflicts = self._scan_receipts(db, full=full or recover_views)
            # The layout file is shared through git and can arrive malformed (for
            # example with merge markers). Indexing, receipts and hooks keep working;
            # receipt views stay exactly as they are until the file is valid again.
            layout_issue = None
            try:
                from beyin_v3_preferences import read_daily_layout
                read_daily_layout(self.root)
            except (ValueError, OSError) as exc:
                layout_issue = {'source': '.beyin-daily-layout.json',
                                'reason': 'invalid daily layout; receipt views left unchanged: ' + str(exc)}
            if layout_issue is None:
                # The same for the migration marker in the runtime state: only receipt views need it.
                try:
                    projections.historical_receipts(self.state)
                except ValueError as exc:
                    layout_issue = {'source': 'v2-migration.json', 'reason': str(exc)}
            if gate is None:  # A worker already has the switches for this drain.
                from beyin_v3_preferences import receipt_gate_enabled
                gate = receipt_gate_enabled(self.root)
            desired_views = {} if not gate or layout_issue else projections.receipt_view_plan(self, db, receipt_warnings)
            view_paths = set(desired_views)
            # First sync has no tracking table. Keep edited stale views excluded
            # even when no receipt currently produces them; unexpected tracking
            # paths are source conflicts, never authority to hide ordinary notes.
            view_paths.update(path for path, _ in receipt_view_rows(db)
                              if is_receipt_view_source(path, proven=True))
            canonical_view_paths = set(view_paths)
            # A hard link to an edited view keeps the old inode when recovery
            # atomically replaces the canonical path. Retain only identities
            # previously proved while that canonical view still existed.
            db.execute('CREATE TABLE IF NOT EXISTS receipt_view_aliases('
                       'source TEXT PRIMARY KEY, identity TEXT NOT NULL)')
            previous_aliases = dict(db.execute('SELECT source,identity FROM receipt_view_aliases'))
            alias_identities = set()
            for source, encoded in previous_aliases.items():
                try:
                    evidence = json.loads(encoded)
                    if not isinstance(evidence, dict):
                        # Legacy inode-only rows are not proof after inode reuse;
                        # live canonical paths and validated archives still apply.
                        continue
                    identity = evidence.get('identity')
                    _, resolved = self._scan_path(source)
                    if (_json(self._source_identity(resolved)) == _json(identity) and
                            _hash(resolved.read_bytes()) == evidence.get('sha256')):
                        alias_identities.add(tuple(identity) if isinstance(identity, list) else identity)
                        view_paths.add(source)
                except (ValueError, OSError, TypeError):
                    continue
            view_paths.update(archived_receipt_view_aliases(self, receipt_warnings))
            old_sources = dict(db.execute('SELECT id, source FROM markdown_sources ORDER BY id'))
            # Match the old covering-ID scan's set construction and deletion event order.
            old_owned = {id for id in old_sources}
            old_payloads = dict(db.execute('SELECT id, payload FROM records'))
            cache = _SignatureCache(db, old_sources, old_payloads, full=full)
            records, warnings, conflicts = self._scan(cache, view_paths, alias_identities)
            if self.unreadable_dirs:
                # A directory that cannot be listed hides its notes from the walk, so their records
                # are removed below as if the files were deleted (#1367). Say so, and keep them on
                # the unreadable list (carried over while the directory stays closed): otherwise a
                # private note there would stop withholding the receipts that describe it.
                known = set(old_sources.values()) | _stored_names(db, UNREADABLE_SOURCES_ROW)
                for directory, error in self.unreadable_dirs:
                    lost = {source for source in known if source.startswith(directory + '/' if directory else '')}
                    if lost:
                        self.unreadable_sources.update(lost)
                        warnings.append({'source': directory or '.', 'reason': (
                            f'directory could not be read ({error}); its indexed notes are out of the '
                            'index until it is readable again')})
            # A page's own signature cannot authorize copies from changed sources.
            # Recompute its effective policy even when its Markdown was a cache hit.
            if _MODULE_DIR not in sys.path:
                sys.path.insert(0, _MODULE_DIR)
            from beyin_v3_homepages import is_projection, project_records
            if any(is_projection(record) if record is not None else
                   ('"workspace_homepage"' in old_payloads[id] or 'beyin-field:' in old_payloads[id]
                    or 'beyin-homepage-create:' in old_payloads[id]) for id, record in records.items()):
                hydrated = [record if record is not None else json.loads(old_payloads[id])
                            for id, record in records.items()]
                for record in project_records(self.store, hydrated):
                    if is_projection(record):
                        records[record['id']] = record
            canonical_view_paths.update(self.discovered_receipt_views)
            warnings.extend(state_regression_warnings + recovery_warnings)
            warnings.extend(issue for issue in receipt_warnings if issue not in warnings)
            conflicts.extend(recovery_conflicts + receipt_conflicts)
            deleted = 0
            for id in old_owned - records.keys():
                previous_payload = old_payloads.get(id)
                if previous_payload is not None:
                    old = json.loads(previous_payload)
                    db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('delete',?,?,?)", (id, old['revision'], previous_payload))
                    if old.get('kind') == 'task':
                        db.execute('INSERT INTO markdown_task_revisions VALUES (?,?) ON CONFLICT(id_hash) '
                                   'DO UPDATE SET revision=max(revision,excluded.revision)', (_hash(id), old['revision']))
                    db.execute('DELETE FROM records WHERE id=?', (id,))
                    deleted += 1
                db.execute('DELETE FROM markdown_sources WHERE id=?', (id,))
            indexed = {}
            for id, record in records.items():
                if record is None:
                    # A signature cache hit: the indexed payload itself, owned by this source.
                    continue
                previous_payload = old_payloads.get(id)
                if previous_payload is not None and id in old_owned:
                    previous = json.loads(previous_payload)
                    if previous['source_sha256'] != record['source_sha256']:
                        record['revision'] = max(record['revision'], previous['revision'] + 1)
                    else:
                        record['revision'] = max(record['revision'], previous['revision'])
                elif previous_payload is None and record.get('kind') == 'task':
                    # A temporarily unreadable or duplicate source loses its index row.
                    # Preserve optimistic concurrency even after maintenance prunes events.
                    key = _hash(id)
                    high = db.execute('SELECT revision FROM markdown_task_revisions WHERE id_hash=?', (key,)).fetchone()
                    if high is None:
                        # Older releases left only the event history.
                        high = db.execute('SELECT MAX(revision) FROM events WHERE record_id=?', (id,)).fetchone()
                    if high[0] is not None:
                        record['revision'] = max(record['revision'], high[0] + 1)
                        db.execute('DELETE FROM markdown_task_revisions WHERE id_hash=?', (key,))
                payload = _json(record)
                if previous_payload is not None and id not in old_owned and previous_payload != payload:
                    conflicts.append({'id': id, 'reason': 'id already owned by another record'})
                    # Not indexed, so its visibility is unknown: its receipts stay withheld.
                    self.unreadable_sources.add(record['source'])
                    continue
                if previous_payload != payload:
                    event_type = 'update' if previous_payload is not None else 'ingest'
                    try:
                        db.execute('INSERT OR REPLACE INTO records VALUES (?,?)', (id, payload))
                        db.execute('INSERT INTO events(event_type,record_id,revision,record) VALUES (?,?,?,?)', (event_type, id, record['revision'], payload))
                    except (sqlite3.DataError, OverflowError):
                        # SQLite refused one value of this record (its length or integer limit); a
                        # failed statement writes nothing. Retire the source like an unreadable one,
                        # including an older indexed copy whose privacy may have changed since, so
                        # it costs only itself instead of every source's sync.
                        db.execute('DELETE FROM records WHERE id=?', (id,))
                        old = json.loads(previous_payload) if previous_payload is not None else None
                        if old is not None:
                            db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('delete',?,?,?)", (id, old['revision'], previous_payload))
                        if (old or record).get('kind') == 'task':
                            # Keep the task's high-water revision, read above, for when it returns.
                            floor = old['revision'] if old is not None else record['revision'] - 1
                            db.execute('INSERT INTO markdown_task_revisions VALUES (?,?) ON CONFLICT(id_hash) '
                                       'DO UPDATE SET revision=max(revision,excluded.revision)', (_hash(id), floor))
                        db.execute('DELETE FROM markdown_sources WHERE id=?', (id,))
                        warnings.append({'source': record['source'],
                                         'reason': 'record too large to store; split the note or move it out of the vault'})
                        self.unreadable_sources.add(record['source'])
                        continue
                if old_sources.get(id) != record['source']:
                    db.execute('INSERT OR REPLACE INTO markdown_sources VALUES (?,?)', (id, record['source']))
                indexed[id] = payload
            cache.save(indexed)
            # Rebind surviving aliases after a rename and retire a path once
            # it points at a genuinely different file. The canonical path is
            # governed by desired/tracked projection ownership instead.
            db.execute('DELETE FROM receipt_view_aliases')
            for source in sorted(self.receipt_view_sources - canonical_view_paths):
                try:
                    _, resolved = self._scan_path(source)
                    db.execute('INSERT INTO receipt_view_aliases VALUES (?,?)',
                               (source, _json({'identity': self._source_identity(resolved),
                                               'sha256': _hash(resolved.read_bytes())})))
                except (ValueError, OSError):
                    continue
            # Include the deletion event just written, and already-deleted snapshots
            # at these proven paths. Audit payloads remain immutable.
            provenance_durable = quarantine_receipt_view_history(self, db, self.receipt_view_sources, warnings, persist=not index_only)
            if layout_issue:
                warnings.append(layout_issue)
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       (RECEIPT_VIEW_SOURCES_ROW, _json(sorted(self.receipt_view_sources))))
            recovered_views = [] if recover_views else None
            # The scan can remove a formerly private record. Record its current
            # exclusion/unreadable evidence before rendering from the new index.
            _record_excluded_dirs(self, db)
            _record_unreadable_sources(self, db)
            if gate and not index_only and not layout_issue:
                # Render again from the records this scan indexed, for the same paths: whether a
                # summary refers to a private source is decided by this sync, not the previous one.
                rendered = _receipt_view_contents(self, db)
                desired_views = {path: rendered.get(path, content) for path, content in desired_views.items()}
            view_issues = []
            if gate:
                view_issues = project_receipts(self, db, warnings, recover_views=recover_views,
                                               recovered=recovered_views, desired=desired_views,
                                               allow_view_writes=not index_only and provenance_durable and not layout_issue)
            for issue in view_issues:
                if is_receipt_view_conflict(issue):
                    warnings.append(dict(issue, kind='receipt_view'))
                else:
                    conflicts.append(issue)
            # A supersedes value that retires nothing is reported, not a degraded scan: no
            # source was excluded and the hook must not warn on every turn about it.
            dead_supersedes, independent = self._supersedes_issues(db)
            self._settle_receipt_scan(db, conflicts, view_issues)
            # Numbered copy, missing-receipt-source, and privacy-frontmatter normalization warnings are
            # informational (the source is safely indexed as private); they don't degrade the sync status.
            degraded_warnings = [w for w in warnings if not is_informational_sync_warning(w)]
            sync_status = 'conflict' if conflicts else 'degraded' if degraded_warnings else 'succeeded'
            actionable_warnings = [w for w in degraded_warnings if is_actionable_sync_warning(w)]
            sync_health = {
                'at': time.time(),
                'status': sync_status,
                'count': len(actionable_warnings),
                'warnings': [{'source': None if w.get('hidden') else w.get('source'), 'reason': w.get('reason')}
                             for w in actionable_warnings[:100]],
                'truncated': len(actionable_warnings) > 100,
            }
            if not index_only and provenance_durable and not layout_issue:
                sync_health['receipt_view_conflicts'] = [w for w in warnings if is_receipt_view_conflict(w)]
            else:
                # An index-only scan (or a deferred projection) did not check
                # the view files. Carry forward the last known view diagnosis.
                row = db.execute('SELECT value FROM metadata WHERE key = ?', (LAST_SYNC_WARNINGS_ROW,)).fetchone()
                try:
                    previous = json.loads(row[0]) if row else None
                except (ValueError, TypeError):
                    previous = None
                if isinstance(previous, dict) and isinstance(previous.get('receipt_view_conflicts'), list):
                    sync_health['receipt_view_conflicts'] = previous['receipt_view_conflicts']
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       (LAST_SYNC_WARNINGS_ROW, json.dumps(sync_health)))  # ASCII escapes even for lone surrogates
            try:
                from beyin_v3_learning import remember_verified_map
            except ImportError:
                pass  # Mixed versions use the full scan.
            else:
                remember_verified_map(db, records, indexed, independent=independent)
        for entry in completed:
            remove_file(entry)
        result = {'status': sync_status, 'indexed': len(records), 'deleted': deleted, 'warnings': warnings, 'conflicts': conflicts}
        if recover_views:
            result['recovered_views'] = recovered_views or []
        if dead_supersedes:
            result['supersedes_issues'] = dead_supersedes[:20]
            result['supersedes_issue_count'] = len(dead_supersedes)
        if self.copy_candidates:
            # Reported, not a degraded scan: both files are notes in the index until the user says otherwise.
            result['sync_copy_candidates'] = self.copy_candidates[:20]
            result['sync_copy_candidate_count'] = len(self.copy_candidates)
        if self.index_exclusions is not None:
            # Reported, not a degraded scan: the user chose these names, or the file is not applied.
            result['index_exclusions'] = self.index_exclusions
        return result

    def _refuse_excluded(self, source):
        """A new source under a directory the user keeps out of the index would be written and
        then fail its read-back; refuse it before anything is written, naming the setting."""
        if sensitive_source(source):
            raise ValueError('source is under a sensitive directory excluded from the memory index')
        excluded, report = index_exclusions(self.state, self.root)
        root_excluded = root_keys(report)
        if excluded and any(dir_key(part) in excluded for part in Path(source).parts[:-1]):
            raise ValueError('source is under a directory excluded from the index (excluded_dirs in index.json)')
        if root_excluded and len(Path(source).parts) > 1 and dir_key(Path(source).parts[0]) in root_excluded:
            raise ValueError('source is under a directory excluded from the index (root_excluded_dirs in index-root.json)')

    def log_writes(self, rows):
        """Add (operation, ordinal, session, harness, at, kind, source, before_sha256, after_sha256) rows to `write_log`.

        `operation` and `ordinal` name one write of one delivery, so a repeated delivery adds no
        second row (#771 item 4). The log is its own database (`writes.sqlite3`), created on first
        use, so it can never fail, lock or corrupt the memory index; a vault without session writes
        has none. Each append also prunes one bounded batch of expired rows, so a vault whose writes
        come only from the CLI, with no hook worker to run maintenance, still ages its rows out.
        """
        from beyin_v3_retention import PRUNE_BATCH, prune_write_log
        from beyin_v3_writelog import connect_log
        with connect_log(self.store, write=True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS write_log(operation TEXT NOT NULL, ordinal INTEGER NOT NULL, '
                       'session TEXT NOT NULL, harness TEXT NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, '
                       'source TEXT NOT NULL, before_sha256 TEXT, after_sha256 TEXT NOT NULL, '
                       'PRIMARY KEY(operation, ordinal))')
            db.execute('CREATE INDEX IF NOT EXISTS write_log_at ON write_log(at)')
            db.executemany('INSERT OR IGNORE INTO write_log VALUES (?,?,?,?,?,?,?,?,?)', rows)
            prune_write_log(db, time.time(), PRUNE_BATCH)

    def _refuse_pending(self, relative):
        entry = self.journal / (_hash(relative) + '.json')
        if entry.exists():
            raise RevisionConflict('pending source operation; sync and resolve first')
        return entry

    def _intent(self, relative, old_hash, content, kind, event=None):
        path = self._path(relative)
        entry = self._refuse_pending(relative)
        intent = {'source': relative, 'old_hash': old_hash, 'content': content, 'kind': kind}
        if event:
            intent['event'] = event
        # A metadata refusal must not leave an unperformed edit queued for a later sync.
        encoded = content.encode('utf-8')
        if kind == 'task':  # Both task-create and task-update use this path.
            _check_source_size(len(encoded))
            # Refuse Markdown that sync cannot parse before journaling or replacing a readable task.
            parse(content)
        with staged_note(path, encoded) as publish:
            actual = _hash(path.read_bytes()) if path.exists() else None
            if actual != old_hash:
                raise RevisionConflict('source changed before replace')
            atomic(entry, _json(intent))
            try:
                publish()
            except NoteReplacementRefused:
                # The destination changed after staging, but no rename was attempted.
                # A later sync must never revive this refused operation.
                remove_file(entry)
                _fsync_parent(entry)
                raise
            if self.writes is not None:
                # The rename is visible even if stage cleanup or directory fsync subsequently fails.
                self.writes.append((relative, old_hash, _hash(content), bool(getattr(self, '_refreshing', False))))
            # Published: from now on the old bytes mean a later undo, never an unfinished write.
            # Naming the published bytes as old_hash keeps a rolled-back engine from reviving it.
            intent.update(old_hash=_hash(content), replaced_hash=old_hash, published=True)
            try:
                atomic(entry, _json(intent))
            except OSError:
                pass  # The unmarked entry still completes when the next sync finds these bytes.
        _fsync_parent(path)
        return entry

    def _unsupported_fields(self, message, names):
        """The refusal with the field names, never a value (#1741). A name that does not look like a
        field, or that the secret filter matches, may be a value in the wrong place: only counted."""
        shown = [name for name in sorted(map(str, names)) if re.fullmatch(r'[^\W\d][\w-]{0,39}', name)
                 and not redact_secrets(name, self.state)[1]][:10]
        if len(names) > len(shown):
            shown.append(f'{len(names) - len(shown)} more')
        return ValueError(message + (': ' + ', '.join(shown) if shown else ''))

    def _revision_conflict(self, record):
        """The refusal of a stale expected_revision, with the one to use. A hand edit leaves `revision` in
        the file as it was while the index counts it, so the file alone cannot tell the number."""
        message = f"revision conflict: the current revision is {record['revision']}"
        try:
            written = parse(self._path(record['source'], existing=True).read_bytes().decode('utf-8'))[0].get('revision')
        except (ValueError, OSError):
            written = None
        if type(written) is int and written < record['revision']:
            message += f'; the file still says {written} because it was edited by hand'
        return message + '. Reread the task, then use the current revision as expected_revision'

    def update_task(self, id, expected_revision, changes):
        allowed = {'title', 'status', 'project', 'visibility', 'facts', 'next_action', 'owner', 'priority', 'due_at', 'updated_at', 'supersedes', 'completion_contract', 'completion_criterion', 'evidence_refs'}
        if not isinstance(changes, dict) or set(changes) - allowed:
            raise self._unsupported_fields('unsupported task metadata changes',
                                           set(changes) - allowed if isinstance(changes, dict) else ())
        if 'status' in changes and changes['status'] not in TASK_STATUSES:
            raise ValueError('valid explicit task status required')
        if 'visibility' in changes and isinstance(changes['visibility'], str):
            folded = _fold_privacy_token(changes['visibility'])
            if folded in VALID_VISIBILITIES:
                changes = dict(changes, visibility=folded)
        for field in ('project', 'updated_at'):
            if field in changes and changes[field] is None:
                raise ValueError(field + ' must be a string')
        _check_task_dates(changes)
        # A null next_action clears it, as a null due_at does: a finished task has no next step.
        _check_task_text_fields({key: value for key, value in changes.items()
                                 if key != 'next_action' or value is not None})
        changes, redacted = self._protect_metadata(changes)
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
            if not row:
                # A new file, or one sync could not read, has no record. The stored list of unreadable
                # sources also holds private notes, so no name from it is shown here; sync says what it may.
                raise ValueError('task not found: ' + repr(id) + '; check the id, then run sync: '
                                 'it indexes new files and reports the ones it cannot read')
            record = json.loads(row[0])
            if record.get('kind') != 'task':
                raise ValueError('explicit task source required')
            if type(expected_revision) is not int or record['revision'] != expected_revision:
                raise RevisionConflict(self._revision_conflict(record))
            if record.get('completion_contract') == 'strict' and changes.get('completion_contract', 'strict') != 'strict':
                raise ValueError('strict completion_contract cannot be removed by task-update')
            path = self._path(record['source'], existing=True)
            raw = path.read_bytes()
            if _hash(raw) != record['source_sha256']:
                raise RevisionConflict('source changed; sync and reread: the file was edited after the last sync')
            text = raw.decode('utf-8')
            metadata, body = parse(text)
            # A hand-written note may leave out both: sync indexes it with an id made from its path and revision 1.
            revision = metadata.get('revision', 1)
            if metadata.get('id', record['id']) != id or type(revision) is not int or revision > expected_revision:
                raise RevisionConflict('source revision conflict')
            before = {field: metadata.get(field) for field in ('status', 'completion_contract', 'completion_criterion', 'evidence_refs')}
            # Evidence is judged when it is linked: every ref when this update closes a strict task
            # (or opts a closed one in), only added refs on a strict task that was already done.
            # Refs a closed task already had stay accepted, so no upgrade invalidates its completion.
            linked = set()
            if before['status'] == 'done' and before['completion_contract'] == 'strict':
                linked = self._ref_identities(before['evidence_refs']) if 'evidence_refs' in changes else None
            metadata.update(changes)
            # Triage and recency read this stamp, so a task that carries it must not keep its creation
            # day. A task without the key (hand-written, or dated by an Obsidian alias) gets none.
            if 'updated_at' in metadata and 'updated_at' not in changes:
                today = datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d')
                try:
                    # A timestamp of today says more than the day, and recency would rank the bare day below it.
                    _check_task_dates({'updated_at': metadata['updated_at']})
                    current = metadata['updated_at'][:10] >= today
                except ValueError:
                    current = False
                if not current:
                    metadata['updated_at'] = today
            metadata['revision'] = expected_revision + 1
            if 'status' in changes:
                _date_completion(metadata, before['status'])
            # The criterion is judged as it stood before completion, so neither it nor the
            # opt-in can arrive with the closing update. Compared exactly, as stored.
            if (metadata.get('completion_contract') == 'strict' and metadata.get('status') == 'done'
                    and before['status'] != 'done'):
                if before['completion_contract'] != 'strict':
                    raise ValueError('completion_contract cannot be set in the update that marks a strict task done; '
                                     'opt in with a separate update before closing it')
                if metadata.get('completion_criterion') != before['completion_criterion']:
                    raise ValueError('completion_criterion cannot change in the update that marks a strict task done; '
                                     'omit it or pass the stored value, or change it in a separate update first')
            # A task that never opted in keeps unrelated updates, even with a same-named legacy field.
            if metadata.get('completion_contract') is not None or COMPLETION_FIELDS & set(changes):
                issue = self._completion_issue(dict(metadata, id=id), record['source'], linked)
                if issue:
                    raise ValueError(issue)
                self._canonical_refs(metadata)
            self.store._validate(dict(metadata, id=id, source=record['source'], text=body))
            intended = rewrite_header(text, body, metadata) + body
            self._intent(record['source'], record['source_sha256'], intended, 'task')
        result = self.sync()
        if self._write_blockers(result, record['source'], (id,)):
            raise RevisionConflict('source projection conflict')
        with self.store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
        if not row:
            raise RevisionConflict('task projection missing')
        result_record = json.loads(row[0])
        if result_record['revision'] != expected_revision + 1 or result_record['source_sha256'] != _hash(intended):
            raise RevisionConflict('task source changed before projection readback')
        self._record_redactions(redacted)
        return self._write_diagnostics(dict(result_record, redacted=redacted, secrets_redacted=redacted), result)

    # The notes writer also imports this module when it validates human sources.
    def note_read(self, source):
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        return note_read_source(self, source)

    def note_edit(self, request):
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        previous = getattr(self, '_homepage_busy', False)
        notice = ''
        def finish(result, checkpoint):
            nonlocal notice
            self._homepage_busy = False
            try:
                self._refresh_homepages(result, on_write=checkpoint)
                snapshot = self.note_read(request['source'])
                if result['sha256'] != snapshot['sha256']:
                    raise NoteConflict('external edit detected during homepage refresh; reread source')
                if result['status'] == 'written':
                    try:
                        from beyin_v3_companion import note_edit_limit_notice
                        notice = note_edit_limit_notice(self.root, self.state, snapshot['source'], snapshot['content'])
                    except Exception:
                        pass  # An optional diagnostic cannot invalidate a verified write.
            finally:
                self._homepage_busy = True
        self._homepage_busy = True
        try:
            result = note_apply_edits(self, request, finalize=finish if not previous else None)
        finally:
            self._homepage_busy = previous
        if notice:
            # Keep advice tied to current limits, outside the idempotency journal.
            result['hygiene_notice'] = notice
        return result

    def _check_note_create_path(self, source):
        """Reject any symlink or Windows junction along the unresolved source, then resolve within vault."""
        if not isinstance(source, str) or Path(source).is_absolute() or '..' in Path(source).parts:
            raise ValueError('relative source required')
        cursor = self.root / source
        while cursor != self.root and cursor != cursor.parent:
            _unlinked(cursor)
            cursor = cursor.parent
        return self._path(source)

    def _refuse_note_create_alias(self, source):
        """A project or workspace path must use the spelling already on disk (#958).

        Those rules match folders regardless of letter case and Unicode form. On macOS and Windows
        a differently cased name writes into the existing folder under a spelling the index
        readback does not know (the note lands, then the command reports it missing); on Linux it
        opens a second folder for the same project. Refuse before writing, naming the entry.
        """
        from beyin_v3_projects import _scope_key
        # Links first: the listing below must never read a folder outside the vault.
        self._check_note_create_path(source)
        cursor, parts = self.root, source.split('/')
        for index, part in enumerate(parts):
            try:
                with os.scandir(cursor) as entries:
                    names = [entry.name for entry in entries]
            except OSError:
                return  # nothing below exists yet
            if part in names:
                cursor = cursor / part
                continue
            existing = next((name for name in names if _scope_key(name) == _scope_key(part)), None)
            if existing is not None:
                raise ValueError('%r already exists with another spelling (letter case or Unicode form); '
                                 'use the existing spelling' % '/'.join(parts[:index] + [existing]))
            return

    def _workspace_allows_note_create(self, source, parts):
        """True when a registered workspace or valid project scope owns source's folder (#958).

        Fails closed on symlinks, junctions, oversized files, or malformed/invalid config.
        """
        from beyin_v3_projects import PROJECT_SCOPES_FILE, _scope_key, _scope_path, check_project_scopes
        from beyin_v3_workspaces import WORKSPACES_FILE, _read_registry

        parent_key = _scope_key('/'.join(parts[:-1]))
        source_key = _scope_key(source)

        ws_path = self.root / WORKSPACES_FILE
        if _is_regular_local_file(ws_path):
            try:
                registry, present = _read_registry(self.root)
            except (ValueError, OSError):
                registry, present = None, False
            if present and isinstance(registry, dict):
                for entry in registry.get('workspaces', {}).values():
                    if not isinstance(entry, dict):
                        continue
                    rules_file = entry.get('rules_file')
                    if isinstance(rules_file, str) and rules_file.strip():
                        try:
                            if source_key == _scope_key(_scope_path(rules_file)):
                                return True
                        except ValueError:
                            pass
                    for root_dir in entry.get('note_roots', ()):
                        try:
                            folder_key = _scope_key(_scope_path(root_dir))
                        except ValueError:
                            continue
                        if parent_key == folder_key or parent_key.startswith(folder_key + '/'):
                            return True

        scopes_path = self.root / PROJECT_SCOPES_FILE
        if _is_regular_local_file(scopes_path):
            try:
                report = check_project_scopes(self.root)
            except (ValueError, OSError):
                report = None
            if isinstance(report, dict):
                for folder in report.get('folders', ()):
                    try:
                        folder_key = _scope_key(_scope_path(folder))
                    except ValueError:
                        continue
                    if parent_key == folder_key or parent_key.startswith(folder_key + '/'):
                        return True
        return False

    def _check_note_create_source(self, source):
        """Allow notes/, knowledge/, <project_parent>/<project>/..., or registered workspace folders (#958)."""
        parts = source.split('/')
        folded = [part.casefold() for part in parts]
        if not source.endswith('.md'):
            raise ValueError('new semantic notes belong under notes/, knowledge/, or a project folder and must end with .md')
        if folded[0] in ('tasks', 'receipts') or folded[:2] in (['daily', 'v3'], ['knowledge', 'v3']):
            raise ValueError(
                'new semantic notes belong under notes/, knowledge/, or a project folder; '
                'managed paths under tasks/, receipts/, daily/v3/, and knowledge/v3/ require their dedicated V3 command'
            )
        _refuse_configuration_source(source)
        if len(parts) >= 2 and folded[0] not in NOTE_CREATE_RESERVED_ROOTS:
            # A vault whose own folder is spelled Notes/ keeps it; note_create resolves notes/ to it.
            if folded[0] in ('notes', 'knowledge') and (
                    parts[0] == folded[0] or parts[0] in os.listdir(self.root)):
                return
            from beyin_v3_projects import candidate_project_folders
            candidates = candidate_project_folders(self.root)
            in_project = len(parts) >= 3 and parts[0] in candidates
            registered = self._workspace_allows_note_create(source, parts)
            if in_project or registered:
                self._refuse_note_create_alias(source)
                try:
                    present = set(os.listdir(self.root))
                except OSError:
                    present = set()
                # A registered folder is opened as configured. A project parent must already be in
                # the vault, spelled as on disk: one project, one folder (managed AGENTS block).
                if registered or parts[0] in present:
                    return
                existing = [name for name in candidates if name in present]
                raise ValueError(
                    'project parent folder %r does not exist in this vault; ' % parts[0] +
                    ('use the existing project parent (%s), or ' % ', '.join(existing) if existing else '') +
                    'create this file with note-edit (expected_sha256: null and content)'
                )
        raise ValueError(
            'new semantic notes belong under notes/, knowledge/, or a project folder (<projects>/<project>/...); '
            'for other Markdown files use note-edit with expected_sha256: null and content'
        )

    def _refuse_id_in_use(self, db, source, record_id):
        """A new note must not take another record's id: sync quarantines every copy of an id."""
        row = db.execute('SELECT m.source FROM records r LEFT JOIN markdown_sources m ON m.id=r.id '
                         'WHERE r.id=?', (record_id,)).fetchone()
        # A row whose file is gone since the last sync does not hold its id.
        # shortcut: only the index is read, so an id in a file sync has not indexed (moved or added
        # outside) is not seen; look at the sources too if that comes up.
        if row and (row[0] is None or (row[0] != source and (self.root / row[0]).is_file())):
            raise ValueError('record id already in use; edit that note or choose another id '
                             '(run sync first if its id was just changed)')

    def note_create(self, source, text, metadata=None, idempotency_key=None, evidence_refs=None, *, dated=False):
        """dated: a note whose metadata names no day gets today's, as task_create does."""
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        if not isinstance(text, str) or not text.strip() or (metadata is not None and not isinstance(metadata, dict)):
            raise ValueError('note text and metadata required')
        # Before the note lock and journal intent: invalid text writes nothing (#543).
        require_utf8_text(source, 'source')
        require_utf8_text(text, 'text')
        require_utf8_values(metadata, 'metadata')
        require_utf8_values(evidence_refs, 'evidence_refs')
        if text.lstrip().startswith('---'):
            raise ValueError('text must be body only; put frontmatter fields in metadata')
        validate_source_name(source)
        self._refuse_excluded(source)
        self._check_note_create_source(source)
        self._check_note_create_path(source)
        metadata = dict(metadata or {})
        from beyin_v3_notes import check_idempotency_key, evidence_refs as note_evidence_refs, source_path
        # On macOS and Windows another letter case of an existing folder opens that folder. Write and
        # read back under its stored spelling, as note-edit does; the index knows no other.
        refuse_unicode_alias(self.root, source)
        source = source_path(self, source).relative_to(self.root).as_posix()
        # Still another case after that: this disk keeps the two apart. A registered folder gets no second one.
        if self._workspace_allows_note_create(source, source.split('/')):
            self._refuse_note_create_alias(source)
        # The key and refs may also arrive in metadata; the key never reaches frontmatter.
        for field, value in (('idempotency_key', idempotency_key), ('evidence_refs', evidence_refs)):
            if value is not None and metadata.get(field, value) != value:
                raise ValueError(field + ' given twice with different values')
        idempotency_key = check_idempotency_key(metadata.pop('idempotency_key', idempotency_key))
        refs = note_evidence_refs(self, metadata.pop('evidence_refs', evidence_refs), existing=False)
        if refs:
            metadata['evidence_refs'] = refs
        for field in ('project', 'kind', 'status', 'updated_at'):
            if metadata.get(field) is None:
                metadata.pop(field, None)
            elif field in metadata and not isinstance(metadata[field], str):
                raise ValueError(field + ' must be a string')
        if 'id' in metadata and (not isinstance(metadata['id'], str) or not metadata['id'].strip()):
            raise ValueError('record id must be nonempty text')
        if 'facts' in metadata and not isinstance(metadata['facts'], dict):
            raise ValueError('facts must be an object')
        if 'revision' in metadata and (type(metadata['revision']) is not int or
                                       not 1 <= metadata['revision'] <= MAX_REVISION):
            raise ValueError('positive revision required (at most %d)' % MAX_REVISION)
        # Refused before the file is written: sync would not index it.
        _check_record_depth(metadata, 'frontmatter')
        metadata, _, privacy_conflict = normalize_privacy_metadata(metadata)
        if privacy_conflict or metadata.get('visibility', 'internal') not in VALID_VISIBILITIES:
            raise ValueError('invalid visibility')
        supersedes = metadata.get('supersedes', [])
        if isinstance(supersedes, str):
            supersedes = [supersedes]
        if not isinstance(supersedes, list) or not all(isinstance(value, str) for value in supersedes):
            raise ValueError('supersedes must contain record ids')
        if metadata.get('id') in supersedes:
            raise ValueError('record cannot supersede itself')
        if metadata.get('kind') == 'task':
            raise ValueError('use task-create for new tasks')
        if metadata.get('generated') or metadata.get('kind') == 'receipt':
            raise ValueError('managed note kinds require their dedicated command')
        from beyin_v3_notes import (_idempotency_path, _journal_idempotency, _replay_idempotency,
                                    _request_digest, _seal_idempotency)
        fingerprint = _request_digest({'operation': 'note-create', 'source': source,
                                       'text': text, 'metadata': metadata})
        # After the fingerprint: a retry on the next day is still the same request.
        if dated and not _names_a_day(metadata):
            metadata['created_at'] = datetime.now().strftime('%Y-%m-%d')
        text, redacted = self._protect(text)
        metadata, meta_redacted = self._protect_metadata(metadata)
        redacted += meta_redacted
        intended = render(metadata, text+'\n')
        # Scan measures the final bytes, including frontmatter, redaction and
        # the terminating newline. Refuse before creating an idempotency record.
        _check_source_size(len(intended.encode('utf-8')))
        # All participating note writers share this vault-local lock, even when
        # clients use different state roots. Acquire it before the DB transaction.
        with note_locked(self) as folder:
            self._refuse_excluded(source)
            self._check_note_create_source(source)
            refuse_unicode_alias(self.root, source)
            path = self._check_note_create_path(source)
            idempotency_file = None
            journal = {'status': 'succeeded', 'source': source, 'sha256': _hash(intended)}
            if idempotency_key is not None:
                idempotency_file = _idempotency_path(folder, idempotency_key)
                replay = _replay_idempotency(self, idempotency_file, source, fingerprint, path, refs)
                if replay is not None:
                    return replay
            note_evidence_refs(self, refs, source)
            with self.store._connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if path.exists():
                    raise ValueError('source exists; preserve and edit deliberately')
                record_id = metadata.get('id', 'md-' + _hash(source)[:24])
                self._refuse_id_in_use(db, source, record_id)
                if idempotency_file:
                    # An unfinished write of an earlier day keeps its own hash under this key, or no retry could match it.
                    self._refuse_pending(source)
                    _journal_idempotency(idempotency_file, journal, fingerprint, 'pending')
                self._intent(source, None, intended, 'note')
            result = self.sync()
            if self._source_issues(result, source, record_id):
                raise RevisionConflict('note requires projection review')
            with self.store._connect() as db:
                row = db.execute('SELECT payload FROM records WHERE id=?', (record_id,)).fetchone()
            if not row:
                raise RevisionConflict('created note missing from projection')
            record = json.loads(row[0])
            if record.get('source') != source or record.get('source_sha256') != _hash(intended) or path.read_bytes() != intended.encode('utf-8'):
                raise RevisionConflict('created note source readback mismatch')
            self._record_redactions(redacted)
            created_details = {'status': 'succeeded', 'source': source, 'sha256': _hash(intended),
                               'redacted': redacted, 'secrets_redacted': redacted,
                               **self._created_report(result, source)}
            if idempotency_file:
                _seal_idempotency(idempotency_file, journal, fingerprint, created_details)
            if refs:
                created_details['evidence_refs'] = refs
            return created_details

    def task_create(self, source, text, metadata):
        if not isinstance(source, str) or not source.startswith('tasks/') or not source.endswith('.md'):
            raise ValueError('task-create source must be a tasks/ Markdown path')
        validate_source_name(source)
        if not isinstance(text, str) or not text.strip() or not isinstance(metadata, dict):
            raise ValueError('task body and metadata required')
        if text.lstrip().startswith('---'):
            raise ValueError('text must be body only; put frontmatter fields in metadata')
        _refuse_configuration_source(source)
        self._refuse_excluded(source)
        allowed = {'id', 'title', 'kind', 'revision', 'status', 'owner', 'project', 'project_id', 'visibility', 'facts', 'next_action', 'priority', 'due_at', 'updated_at', 'created_at', 'completion_contract', 'completion_criterion', 'evidence_refs'}
        if set(metadata) - allowed:
            raise self._unsupported_fields('unsupported task metadata', set(metadata) - allowed)
        metadata = dict(metadata)
        now_date = datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d')  # a person reads it: the local day, as in daily/v3
        if 'updated_at' not in metadata:
            metadata['updated_at'] = now_date
        if 'created_at' not in metadata:
            metadata['created_at'] = metadata['updated_at']
        text, redacted = self._protect(text)
        if not isinstance(metadata.get('id'), str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}', metadata['id']):
            raise ValueError('stable task id required')
        if metadata.get('status') not in TASK_STATUSES:
            raise ValueError('valid explicit task status required')
        _check_task_dates(metadata)
        if type(metadata.get('revision', 1)) is not int or metadata.get('revision', 1) != 1:
            raise ValueError('new task revision must be 1')
        if metadata.get('kind', 'task') != 'task':
            raise ValueError('task kind required')
        if 'visibility' in metadata and isinstance(metadata['visibility'], str):
            folded = _fold_privacy_token(metadata['visibility'])
            if folded in VALID_VISIBILITIES:
                metadata['visibility'] = folded
        if not isinstance(metadata.get('facts', {}), dict) or metadata.get('visibility', 'internal') not in VALID_VISIBILITIES:
            raise ValueError('invalid task facts or visibility')
        _check_task_text_fields(metadata, require_owner=True)
        metadata, meta_redacted = self._protect_metadata(metadata)
        redacted += meta_redacted
        metadata.update(kind='task', revision=1)
        if metadata['status'] == 'done' and metadata['created_at'][:10] == now_date:
            metadata['completed_at'] = now_date  # an older created_at does not say when it was finished
        issue = self._completion_issue(metadata, source, linked=set())
        if issue:
            raise ValueError(issue)
        self._canonical_refs(metadata)
        path = self._path(source)
        intended = render(metadata, text+'\n')
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            refuse_unicode_alias(self.root, source)
            if path.exists() or db.execute('SELECT 1 FROM records WHERE id=?', (metadata['id'],)).fetchone():
                raise ValueError('task source or id exists; use task-update')
            if (db.execute('SELECT 1 FROM markdown_task_revisions WHERE id_hash=?', (_hash(metadata['id']),)).fetchone()
                    or db.execute('SELECT 1 FROM events WHERE record_id=? LIMIT 1', (metadata['id'],)).fetchone()):
                raise ValueError('task id was previously used; choose a new task id')
            self._intent(source, None, intended, 'task')
        result = self.sync()
        if self._source_issues(result, source, metadata['id']):
            raise RevisionConflict('task-create projection requires review')
        with self.store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', (metadata['id'],)).fetchone()
        if not row:
            raise RevisionConflict('created task missing from projection')
        record = json.loads(row[0])
        if any(record.get(key) != value for key, value in metadata.items()) or record['source_sha256'] != _hash(intended) or path.read_bytes() != intended.encode('utf-8'):
            raise RevisionConflict('created task metadata or source readback mismatch')
        self._record_redactions(redacted)
        return dict(record, redacted=redacted, secrets_redacted=redacted, **self._created_report(result, source))

    def _links(self, links, stored=False):
        """External results (a pull request, a published page) as plain http(s) URLs.

        Unlike refs they are not vault sources: nothing checks that they exist and they are never
        read. A URL with a user name, a password or a known secret pattern is refused, not rewritten,
        so the receipt never stores a half-hidden address. Unlike summaries this check does not wait
        for the opt-in secret filter: a token in a query string is the usual way a link leaks one.
        """
        if links is None:
            return []
        if not isinstance(links, list) or len(links) > MAX_RECEIPT_LINKS:
            raise ValueError(f'links must be a list of at most {MAX_RECEIPT_LINKS} URLs')
        kept = []
        for link in links:
            if not isinstance(link, str) or not _plain_link(link):
                raise ValueError('link must be an http(s) URL without spaces or credentials')
            import urllib.parse
            if redact_secrets(urllib.parse.unquote(link), self.state, late=not stored)[1]:
                raise ValueError('link contains a secret')
            if link not in kept:
                kept.append(link)
        return kept

    def _protect_receipt_refs(self, db, event):
        """Persist privacy before the receipt can be published or queued for recovery.

        The last index may be stale, or absent at the very first submission. Inspect
        only scan-eligible notes cited by this event, never an excluded subtree.
        """
        import beyin_v3_projections as projections
        from beyin_v3 import _untrusted, effective_visibility
        excluded_raw, report = index_exclusions(self.state, self.root)
        excluded = applied_keys(excluded_raw, EXCLUDED_DIRS)
        root_excluded = root_applied_keys(root_keys(report), EXCLUDED_DIRS)
        origins = {}
        refs = () if external_work_reason(event) else event['refs']
        for index, ref in enumerate(refs):
            if (path_excluded(ref, excluded, root_excluded)
                    or projections.unindexed_receipt_note(ref)):
                # This receipt was submitted while reading this tree was forbidden.
                # A future owner of the path cannot authorize the old summary.
                projections.private_ref_marker(self, _hash(event['event_id']), index, '-')
                continue
            if not ref.casefold().endswith('.md'):
                continue
            try:
                path = self._path(ref, existing=True)
                size = path.stat().st_size
                _check_source_size(size)
                with path.open('rb') as stream:
                    raw = stream.read(size + 1)
                if len(raw) != size:
                    raise ValueError('source changed while reading receipt evidence')
                metadata, body, _, _ = _parse_frontmatter(decode_utf8(raw))
                record = dict(metadata, source=ref, text=body)
                visible = effective_visibility(record) in ('public', 'internal') and not _untrusted(record)
                if record.get('kind') is None:
                    record['kind'] = 'note'
                proof = projections._publication_identity(self.store._validate(record)) if record.get('id') else '-'
                if visible:
                    if proof != '-':
                        origins[index] = proof
                    continue
            except (ValueError, OSError, RecursionError):
                proof = '-'  # A malformed or unreadable note cannot prove publication.
            saved = projections.private_ref_marker(self, _hash(event['event_id']), index, proof)
            if saved not in (proof, '-'):
                raise ReceiptConflict('receipt privacy marker conflict')
        # The empty mapping also records that this writer checked the refs.
        projections._origin_table(db)
        db.execute('INSERT OR IGNORE INTO receipt_ref_origins VALUES (?,?)',
                   (_hash(event['event_id']), _json(origins)))

    def _open_tasks(self, refs):
        """The tasks among these refs that are still open, with the revision task-update asks for.

        Only a fact for the agent that just finished some work: nothing here guesses whether a task is done."""
        with self.store._connect() as db:
            rows = [db.execute('SELECT payload FROM records WHERE id=?', (self.source_ids.get(ref),)).fetchone()
                    for ref in dict.fromkeys(refs)]
        tasks = [record for record in (json.loads(row[0]) for row in rows if row) if record.get('kind') == 'task'
                 and _is_open_task(record) and effective_visibility(record) != 'private' and not _untrusted(record)]
        retired = self.store._superseded_ids() if tasks else ()
        return [{key: task[key] for key in ('id', 'revision', 'source')} for task in tasks if task['id'] not in retired]

    def receipt(self, event_id, summary, refs, harness, session=None, links=None, *, write_session=..., evidence=None, reason=None):
        if not isinstance(event_id, str) or not event_id.strip() or not isinstance(summary, str) or not summary.strip():
            raise ValueError('event id and summary required')
        source = 'receipts/' + _hash(event_id) + '.md'
        if evidence == 'none':
            if refs or not isinstance(reason, str) or not reason.strip() or len(reason) > 500 or len(reason.splitlines()) != 1:
                raise ValueError('outside-vault work requires one short reason and no note refs')
            # Earlier releases require a nonempty list of existing paths when adopting receipts.
            # The self-link points to the declaration itself. It never attests to a changed note.
            refs = [source]
            summary = EXTERNAL_REASON_PREFIX + reason.strip() + '\n\n' + summary
        elif evidence is not None or reason is not None:
            raise ValueError('use evidence none and a reason together')
        else:
            if not isinstance(refs, list) or not refs:
                raise ValueError('harness and refs required')
            refs = [self.store._source(ref) for ref in refs]
        if harness not in HARNESSES + ('manual',):
            raise ValueError('harness and refs required')
        given, given_links = _receipt_lf(summary), links
        summary, redacted = self._protect(given)
        links = self._links(links, stored=True)
        # Local wall time with its own offset (#1546): still one exact instant, and daily/v3 keeps showing
        # the hour it was where the work happened, whichever zone the vault is opened in later.
        created = datetime.now(timezone.utc).astimezone()
        event = {'event_id': event_id, 'summary': summary, 'refs': refs, 'harness': harness, 'created_at': created.isoformat()}
        if links:
            event['links'] = links
        if session is not None:
            if not isinstance(session, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', session):
                raise ValueError('invalid receipt session')
            event['session'] = session
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if receipt_forgotten(self.root, _hash(event_id)):
                raise ReceiptConflict('Receipt was explicitly forgotten')
            row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
            if not row and self._path(source).exists():
                # Local state was reset: adopt the on-disk receipt instead of reporting a false conflict.
                try:
                    old = self._receipt_event(source)
                except (ValueError, OSError, UnicodeError, RecursionError) as exc:
                    raise ReceiptConflict('receipt source manually changed') from exc
                db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (event_id, _json(old)))
                row = (_json(old),)
            if row:
                old = json.loads(row[0])
                same = _receipt_same_summary(old['summary'], summary)
                if self._path(source).exists():
                    # An earlier release masked less: a retry of what it stored is still the same receipt.
                    if not same:
                        earlier, redacted = self._protect(given, late=False)
                        same = _receipt_same_summary(old['summary'], earlier)
                else:
                    self._links(given_links)  # this writes the file anew, so today's rules count
                if not same or old['refs'] != refs or old.get('links', []) != links:
                    raise ReceiptConflict('event id collision')
                event = old
                summary = old['summary']  # Preserve legacy source bytes and first-writer attribution.
            else:
                self._links(given_links)
            content = render_receipt(event)
            path = self._path(source)
            if path.exists():
                # Only line endings may differ; metadata, spacing and actual edits still conflict.
                if _receipt_lf(path.read_bytes()) != _receipt_lf(content.encode('utf-8')):
                    raise ReceiptConflict('receipt source manually changed')
            else:
                self._receipt_event(source, expected_summary=summary, raw=content.encode('utf-8'))
                if not row:
                    # Only a new receipt: a stored or pending one keeps such a ref and still syncs, recovers and replays.
                    # On Windows pathlib does not call `C:note.md` or `\folder\note.md` absolute, yet both need this machine.
                    if (any(Path(ref).anchor for ref in refs)
                            and not (self.journal / (_hash(source) + '.json')).exists()):
                        raise ValueError('receipt ref must be relative to the vault folder, '
                                         'without a drive letter or a leading slash')
                    self._protect_receipt_refs(db, event)
                self._intent(source, None, content, 'receipt', event)
        result = self.sync()
        referenced_ids = {self.source_ids.get(ref) for ref in refs}
        if None in referenced_ids:
            # An unindexed ref can alias a quarantined source. Keep the old
            # conservative result when this scan cannot establish its ownership.
            referenced_ids.update(item.get('id') for item in result.get('conflicts', []))
            # Copies of a duplicate id are known by path: only a ref that opens one of them counts.
            cited = self._ref_identities(refs)
            referenced_ids.update(item['id'] for item in result.get('warnings', []) if item.get('kind') == DUPLICATE_ID
                                  and cited & self._ref_identities([item['source']]))
        if self._write_blockers(result, source, referenced_ids):
            raise ReceiptConflict('receipt projection conflict')
        if _receipt_lf(self._path(source, existing=True).read_bytes()) != _receipt_lf(content.encode('utf-8')):
            raise ReceiptConflict('receipt source changed before readback')
        self.store.submit_receipt(event_id, summary, refs, event['harness'], links=links)
        # The write-log key of the submitting session: a caller that knows the project passes it, and
        # None means the lookup failed, so no context is kept and evidence stays unknown. It never
        # falls back to the raw receipt session, which names another project's writes outside the vault.
        log_session = session if write_session is ... else write_session
        if not row and log_session and harness != 'manual':
            # Only the original local submission can attest to a cutoff and project.
            # An adopted file, older receipt or interrupted submission has no witness.
            try:
                from beyin_v3_writelog import remember_receipt
                remember_receipt(self.store, event, log_session, created.timestamp())
            except Exception:
                pass  # optional evidence never costs the receipt that was just accepted
        self._record_redactions(redacted)
        receipt_res = {'id': event_id, 'event_id': event_id, 'status': 'succeeded', 'source': source,
                       'redacted': redacted, 'secrets_redacted': redacted}
        # A replay must not consume candidates staged after the original receipt.
        # An unrelated receipt is not evidence that every candidate was distilled.
        if not row and event.get('session'):
            try:
                from beyin_v3_learning import resolve_candidates
                resolved_count = resolve_candidates(self.state, session=event['session'],
                                                    target_status="distilled", sources=refs, vault=self.root)
                if resolved_count:
                    receipt_res['candidates_resolved'] = resolved_count
            except Exception:
                pass
        receipt_res = self._write_diagnostics(receipt_res, result)
        # Only a verified, committed receipt counts. Retry best-effort bookkeeping
        # on replay too: the usage transaction deduplicates by the receipt event ID.
        try:
            from beyin_v3_usage import record_cited
            record_cited(self.state, event_id, refs, self)
        except Exception:
            pass  # The durable receipt does not depend on machine-local counters.
        try:
            if tasks := self._open_tasks(refs):
                receipt_res['open_tasks'] = tasks
        except (sqlite3.Error, ValueError, KeyError):
            pass  # a hint, never the price of the receipt
        return receipt_res
