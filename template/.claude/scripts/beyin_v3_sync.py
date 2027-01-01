"""Explicit, in-process Markdown synchronization. No services or model calls."""
from __future__ import annotations

from collections import Counter
from bisect import bisect_right
import functools
import hashlib
from contextlib import ExitStack, suppress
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

_MODULE_DIR = str(Path(__file__).resolve().parent)


def _find_siblings():
    """Path-based callers may remove this directory before a later lazy import."""
    if _MODULE_DIR not in sys.path:
        sys.path.insert(0, _MODULE_DIR)


_find_siblings()

from beyin_v3 import (MAX_RECORD_DEPTH, _check_record_depth,  # the bound MemoryStore._validate applies
                      _has_change_time, _stat_signature, signature_epoch, source_stat, receipt_forgotten, HARNESSES, MAX_RECEIPT_LINKS, RECEIPT_CLIENT_NAME, RECEIPT_CLIENTS, REJECTED_AT, VALID_VISIBILITIES, MemoryStore, ReceiptConflict, RevisionConflict, _fold_privacy_token, _privacy_name, _privacy_tag_match, _trust_denied, _unread_privacy_wish, _json, effective_visibility,
                      _near_visibility, _status_word, _untrusted, unread_due_date, PRIVACY_TAG_KEYS,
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
                                  _record_excluded_dirs, _record_unreadable_sources, _stored_names,
                                  LAST_SYNC_WARNINGS_ROW, RECEIPT_VIEW_SOURCES_ROW, UNREADABLE_SOURCES_ROW)
from beyin_v3_preferences import read as read_preferences
from beyin_v3_secret_health import OutsideSecretRefused, record as record_redactions, refusal
from beyin_v3_note_metadata import NoteReplacementRefused, staged_note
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

FRONTMATTER_TOO_DEEP = 'frontmatter nested too deeply (at most %d levels)' % MAX_RECORD_DEPTH


def redact_secrets(text, state, *, preserve_status=False, late=True):
    _find_siblings()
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


def _hash(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


RECEIPT_FORGET_RECORD = 'receipt-forget-local.json'


def _forgotten_here(state):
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
    """Use only fixed guidance. Quoting the value could reveal a private note."""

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
    value = value.strip()
    if value.startswith('"'):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            raise UnsupportedYaml(CLOSE_QUOTE) from None
    elif re.fullmatch(r"'(?:[^']|'')*'", value):
        return value[1:-1].replace("''", "'")
    elif (value and value[0] not in '|>&*!#[]{}"\'`@%'
          and not re.match(r'[-?:](?:\s|$)', value)
          and not re.search(r':(?:\s|$)|\s#', value)):
        return value
    raise UnsupportedYaml(QUOTE_ITEM)


_LINK = r'\[\[[^\[\]\n]+\]\]'
_QUOTED = r'''(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*')'''
_FLOW_ITEM = _pattern(_QUOTED + '|' + _LINK + '|[^,]+')
_SPACES = _pattern(r'\s*')
_BARE_ITEM = _pattern(_LINK + r'|#[^\s#,\[\]{}"\']+')


def _yaml_sequence(value, bare=False):
    """An inline `[a, "b", 'c']` list, in linear time. `bare` also takes the items of _BARE_ITEM."""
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


# NaN, Infinity and 1e999 stay the text the note holds: JSON output could not hold them as numbers.
_FINITE_NUMBERS = {'parse_constant': str, 'parse_float': _finite_float}
_JSON_VALUE = json.JSONDecoder(**_FINITE_NUMBERS)


def _json_value(text):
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
        # A comment may end in a quote too: `status: 'done'  # was 'waiting'`. So may `tags: 'private', 'ev'`.
        if re.fullmatch(r"'(?:.*')?\s*", value) and not re.match(r"'(?:[^']|'')*'(?:\s+[#']|\s*[,;])", value):
            return value.rstrip()[1:-1].replace("''", "'")
        if value.startswith('['):
            return _yaml_sequence(value.rstrip())
        if value.startswith('{'):
            if re.fullmatch(r'\{\{[^{}\n]*\}\}', value.rstrip()):
                return value.rstrip()
            raise UnsupportedYaml(MAP_LINES)
        if value[0] in '"\'':
            quoted = re.match(_QUOTED, value)
            if not quoted or not re.fullmatch(r'\s+#.*', value[quoted.end():]):
                raise UnsupportedYaml(CLOSE_QUOTE)
            return _yaml_scalar(quoted[0])
        scalar = re.split(r'(?:^|\s)#', value, maxsplit=1)[0].rstrip()
        if not scalar:
            raise UnsupportedYaml(QUOTE_VALUE)
        if scalar != value.rstrip():  # A trailing comment must not turn a number into a string.
            with suppress(json.JSONDecodeError):
                return _json_value(scalar)
        return scalar


_LINKS = _pattern(_LINK + r'(?:[ \t]*,[ \t]*' + _LINK + ')*')
_TITLE_KEYS = frozenset(('title', 'baslik', 'name', 'isim', 'ad'))
_BLOCK_START = _pattern(r'[|>][-+]?')


def _header_value(key, value):
    """Return the parsed value and whether it required an Obsidian extension."""
    text = value.strip()
    if re.fullmatch(r'\[\[[^\[\],"\']+\]\]', text):
        return text, not text[2:-2].strip().isdigit()
    if _fold_privacy_token(key) in PRIVACY_TAG_KEYS and text[0] not in '"\'[':
        tags = re.split(r'(?:^|\s)#(?=\s|$)', text, maxsplit=1)[0]
        if re.search(r'(?:^|[\s,])#[^\s#]', tags):
            words = [word for word in re.split(r'[\s,]+', tags) if word]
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
    """Return block text, its lines without trailing blanks, and the next index."""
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


# Only top-level gates take effect. Refuse a nested gate instead of opening its note.
# Exact spelling only: a nested `private: true` (a GitHub repo, an account) says nothing about the note.
GATE_KEYS = ('visibility', 'trust', 'trusted', 'remote_allowed')
COMMA_LIST_KEYS = ('tags', 'aliases')
# `\w` does not match the combining marks of a decomposed (NFD) `görev`, as macOS file names and PDFs hold it.
_KEY = r'[^\W\d][\w\u0300-\u036f-]*'
_MARK = _pattern(r'[\u0300-\u036f]')
_SPACED_PROPERTY = _pattern(r'(%s(?: +[\w\u0300-\u036f-]+)+):(?=[ \t]|$)[ \t]*(.*)' % _KEY)
_PROPERTY = _pattern(r'[ \t]*(%s(?: +[\w\u0300-\u036f-]+)*):(?=[ \t]|$)[ \t]*(.*)' % _KEY)
_NESTED = _pattern(r'( +)(%s(?:(?: +[\w\u0300-\u036f-]+)+(?=:(?:[ \t]|$)))?):[ \t]*(.*)' % _KEY)
_ITEM = _pattern(r'[ \t]*-[ \t]+(.*)')
_ODD_PROPERTY = _pattern(r'([^\s:](?:[^:\t]*[^\s:])?):(?=[ \t]|$)[ \t]*(.*)')
_ODD_MARKS = ('So', 'Sk', 'Mn', 'Me')  # emoji, its skin tone and its joined marks; also a decomposed letter


def _spaced_property(line):
    """A name with a privacy or trust word, or such a value, is no gate: _unclear_lines keeps its note
    refused rather than opened."""
    return _SPACED_PROPERTY.fullmatch(line)


def _odd_property(line):
    match = _ODD_PROPERTY.fullmatch(line)
    if match:
        name = match[1]
        kinds = [unicodedata.category(char) for char in name]
        if ((name[0].isalpha() or kinds[0] == 'So') and any(char.isalpha() for char in name)
                and all(char.isalnum() or char in ' _-()[]/\u200d' or kind in _ODD_MARKS
                        for char, kind in zip(name, kinds))):
            return match
    return None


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


_PRIVATE_WORD = _pattern(r'\b(?:private|gizli(?:dir)?|mahrem|sir|sakli|hidden|confidential|secret|hassas|untrusted|guvensiz|guvenilmez'
                         r'|ozeldir|(?:yalniz|sadece) ben|only me|kimseyle|restricted)\b')


def _names_private(items):
    texts = [_plain_name(item) for item in (items if isinstance(items, list) else [items]) if not isinstance(item, dict)]
    return any(len(text) <= 60 and _PRIVATE_WORD.search(text) for text in texts)


def _plain_name(name):
    return re.sub(r'[ _-]+', ' ', _plain(name))


def _plain(text):
    text = unicodedata.normalize('NFKC', str(text))
    return sensitive_fold(''.join(char for char in text if unicodedata.category(char) != 'Cf'))


def _says_private(name, value):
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
    """Beside a decomposed letter a name that speaks of privacy or access is enough, whatever its value
    (`özel: çok gizli`)."""
    names = [_plain_name(key) for key in (name, *(value if isinstance(value, dict) else ()))]
    return (any(pattern.search(key) for key in names
                for pattern in (_PRIVATE_NAME, _OPENNESS_NAME, _ACCESS_NAME, _VISIBILITY_NAME)) or
            _says_private(name, value))


def _applied_gate(key):
    return not _MARK.search(key) and _privacy_name(key) in ('visibility', 'trust', 'trusted', 'remoteallowed',
                                                            'private', 'gizli', 'untrusted')


_READ_NAMES = frozenset(('visibility', 'private', 'gizli', 'özel', 'ozel', 'trust', 'trusted', 'untrusted',
                         'remoteallowed', 'sensitivity'))
_CATEGORY = frozenset(('personal', 'kisisel'))  # as a tag or a kind these sort a note, they do not hide it
_PRIVATE_SIGN = _pattern('[🔒🔐🔏🗝🙈🤫🤐㊙🚫⛔]')
_PRIVATE_SIGN_VALUE = _pattern(r'\W*[🔒🔐🔏🙈🤫🤐㊙]\W*')  # `durum: 🔒`; `durum: ⛔` is a status
_TRUST_WORD = _pattern(r'trust|guven')
_NAMED_LINE = _pattern(r'\s*(?:[-*+>]\s+)?([^:]{1,60}):(?:\s+(.*))?')


def _unclear_mark(key, value, fresh, block=()):
    """Check a newly readable header for privacy marks before letting it into the index."""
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


def _refuse_unclear(normalized, metadata, properties, changed):
    # When a previously unreadable form becomes valid, check the whole header before indexing it.
    stated = normalized.get('visibility')
    decomposed = any(_MARK.search(name) for key, value in metadata.items()
                     for name in (key, *(value if isinstance(value, dict) else ())))
    review_all = decomposed or changed or any(fresh for _, _, fresh, _, _ in properties)
    for key, spaced, fresh, block, number in properties:
        value = metadata[key]
        if (spaced and _says_private(key, value) or
                decomposed and (isinstance(value, dict) or not _applied_gate(key)) and _may_say_private(key, value)):
            final = True
        elif review_all and _unclear_mark(key, value, fresh or key in changed, block):
            final = bool(_TRUST_WORD.search(_plain(f'{key} {value}')))
        else:
            continue
        if stated != 'private' and (final or stated not in VALID_VISIBILITIES):
            where = f'line {number}' if number else 'a field'
            raise ValueError(f'unsupported YAML metadata: {where} ' + (MAY_HIDE_NAME if final else MAY_HIDE))


def _check_nested_gate(key, value):
    if key not in GATE_KEYS and _privacy_name(key) == 'remoteallowed' and _trust_denied(value):
        key = 'remote_allowed'
    if key in GATE_KEYS or (key in ('status', 'kind') and _marker(value) == 'untrusted'):
        raise ValueError(f'nested {key} is not applied; move it to top-level frontmatter')


def _check_nested_json(metadata):
    stack = [value for value in metadata.values() if isinstance(value, (dict, list))]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                _check_nested_gate(key, value)
            item = item.values()
        stack.extend(value for value in item if isinstance(value, (dict, list)))


_ONE_VALUE_FIELDS = ('project', 'kind', 'status', 'updated_at')


def _typed_fields(metadata):
    """Coerce numeric ids and single-item text fields. Track changes for the privacy check."""
    changes = {key: str(metadata[key]) for key in ('id', 'supersedes') if type(metadata.get(key)) is int}
    old = metadata.get('supersedes')
    if isinstance(old, list) and any(type(item) is int for item in old):
        changes['supersedes'] = [str(item) if type(item) is int else item for item in old]
    for field in _ONE_VALUE_FIELDS:
        value = metadata.get(field)
        if value == [] or isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
            changes[field] = value[0] if value else None
    return (dict(metadata, **changes) if changes else metadata), changes.keys()


MAY_HIDE = ("may mean that this note is private; write 'visibility: private' to hide it or "
            "'visibility: internal' to keep it in memory")
MAY_HIDE_NAME = "may mean that this note is private or untrusted; write 'visibility: private' to hide it or rename the property"


_VISIBILITY_LINE = _pattern(r'^[ \t]*(?:[-*+>][ \t]+)?[*_"\']*([vV]\w{7,11})[*_"\']*[ \t]*:[ \t*_"\']*(\w+)', re.M)


def _hides(line):
    named = _NAMED_LINE.fullmatch(line.rstrip())
    if not named:
        return False
    metadata = {named[1].strip(' "\''): (named[2] or '').strip(' "\'')}
    return normalize_privacy_metadata(metadata)[0].get('visibility') == 'private' or bool(_unread_privacy_wish(metadata))


def header_hides(text, allowed=('public', 'internal'), trust=False):
    """Check visibility and optional trust even if the header is malformed."""
    def hides(text):
        try:
            metadata = parse(text)[0]
            return effective_visibility(metadata) not in allowed or trust and _untrusted(metadata)
        except (ValueError, RecursionError) as exc:
            return True if _PRIVACY_REFUSAL.match(str(exc)) and 'private' not in allowed else None  # None: not readable
    found = hides(text)
    if found is not None or ('private' in allowed and not trust):
        return bool(found)
    if any(header_hides(side, allowed, trust) for side in _conflict_sides(text)):
        return True
    lines = text.lstrip('\ufeff').splitlines()[1:]
    # Without a closing --- the rest of the note would count as header: a thousand lines of it are enough.
    lines = lines[:next((i for i, line in enumerate(lines) if line.rstrip() == '---'), 1000)]
    # Each property on its own, with its list: `tags:` and `- gizli` say it together.
    if any(hides(f'---\n{part}\n---\n') for part in re.split(r'\n(?=[^\s-])', '\n'.join(lines))):
        return True
    if 'private' not in allowed and _header_says_private(text):
        return True
    pieces = [piece for line in lines for piece in (line, *re.split(r'[,{}]', line))]  # YAML lines and JSON pairs
    return any(('private' not in allowed and _hides(piece))
               or trust and re.fullmatch(r'\W*trust\W+untrusted\W*', _plain(piece)) for piece in pieces)


def raw_header_hides(raw, allowed=('public', 'internal'), trust=False):
    return header_hides(note_text(raw), allowed, trust)


def _outside_wish(text, body):
    """Warn when a leading blank line or a misplaced property defeats a privacy mark."""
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
        # An indented separator can be literal text above another privacy field.
        real = next((i for i in range(end + 1, len(lines)) if lines[i].rstrip() == '---'), end)
        between = [line for line in lines[end + 1:real] if line.strip() and line[0] not in ' \t\xa0#-']
        if between and all(re.match(r'[^:]+:(?:\s|$)', line) for line in between):
            raise ValueError(f'unsupported YAML metadata: line {end + 1}; write the closing --- at the start of its line')
    header = ''.join(lines[1:end]).strip()
    body = ''.join(lines[end + 1:])
    top_pairs = properties = None
    if header.startswith('{'):
        def _capture_pairs(pairs):
            nonlocal top_pairs
            top_pairs = pairs
            return dict(pairs)
        metadata = json.loads(header, object_pairs_hook=_capture_pairs, **_FINITE_NUMBERS)
    else:
        offset = 1 + next((i for i in range(1, end) if lines[i].strip()), 1)
        metadata, properties = _yaml_header(header.splitlines(), offset)
    _check_nested_json(metadata)
    metadata, changed = _typed_fields(metadata)
    normalized, warnings, conflict = normalize_privacy_metadata(metadata, pairs=top_pairs)
    normalized, trust_warnings = normalize_trust_metadata(normalized, pairs=top_pairs)
    if wish := _unread_privacy_wish(normalized) or _status_wish(normalized):
        warnings = [*warnings, f"'{wish}' does not keep this note private - write 'visibility: private' for that"]
    if properties is None and changed:
        properties = [(key, False, False, (), None) for key in metadata]
    if properties:
        _refuse_unclear(normalized, metadata, properties, changed)
    return normalized, body, warnings + trust_warnings, conflict


def _status_wish(metadata):
    """A status that only says private. For the warning alone: a status hides nothing and refuses no note."""
    if any(_fold_privacy_token(key) == 'visibility' for key in metadata):
        return None
    return next((key for key, value in metadata.items() if _privacy_name(key) in ('status', 'durum')
                 and _fold_privacy_token(value) in ('private', 'gizli', 'özel', 'ozel', 'secret', 'confidential')), None)


def _captured_files(directory):
    """Yakala's `dosyalar/`: the copy of a captured file is as private as its card. An inbox with another name has
    the .gitignore that Yakala writes there, and its raw text or a card beside it: the person may ignore a folder too."""
    parent, name = os.path.split(directory)
    if name.casefold() != 'dosyalar':
        return False
    if os.path.basename(parent).casefold() == 'yakala':
        return True
    try:
        with open(os.path.join(directory, '.gitignore'), 'rb') as mark:
            if mark.read(16).strip() != b'*':
                return False
    except OSError:
        return False
    if os.path.isdir(os.path.join(parent, '.ham')):
        return True
    for card in Path(parent).glob('*.md'):
        with suppress(OSError), open(card, 'rb') as stream:
            head = stream.read(4096).removeprefix(b'\xef\xbb\xbf').partition(b'\n---')[0]
            if head.startswith(b'---') and re.search(rb'(?m)^tur:[ \t]*(["\']?)yakala\1[ \t]*\r?$', head):
                return True
    return False


def _past_gap(lines, index):
    return next((i for i in range(index, len(lines))
                 if lines[i].strip() and not lines[i].lstrip().startswith('#')), len(lines))


def _yaml_header(header_lines, offset):
    """Collect values and the source locations and forms needed for privacy checks."""
    metadata, properties, seen = {}, [], {}
    index = at = 0  # the next line, and the one being read
    try:
        while index < len(header_lines):
            at = index
            line = header_lines[index]
            index += 1
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            match = re.fullmatch(r'(%s):[ \t]*(.*)' % _KEY, line)
            spaced = None if match else _spaced_property(line)
            fresh = not match and not spaced
            match = match or spaced or _odd_property(line)
            if not match:
                raise UnsupportedYaml(ONE_LINE if line[0] in ' \t' else PROPERTY_LINE)
            key, value = match.groups()
            number = at + offset
            first = seen.setdefault(_nfc(key), number)
            if first != number:
                # Neither value may win silently: one `visibility` could hide the note and the other show it.
                raise ValueError(f'unsupported YAML metadata: line {number} repeats the field of line '
                                 f'{first}; keep the right one')
            block = ()
            if not value.strip():
                items, mapping, names = [], {}, set()
                indent, top = None, index
                while (after := _past_gap(header_lines, index)) < len(header_lines) and (
                        header_lines[after].startswith((' ', '\t'))
                        or not indent and re.match(r'-(?:\s|$)', header_lines[after])):
                    fresh = fresh or after > index
                    at = index = after
                    cur = header_lines[index]
                    if cur.startswith('\t'):
                        raise UnsupportedYaml(SAME_INDENT)
                    listed = re.fullmatch(r'( *)-[ ]+(.+)', cur)
                    mapped = _NESTED.fullmatch(cur)
                    if indent is None:
                        if not listed and not mapped:
                            raise UnsupportedYaml(LIST_LINES if cur.lstrip().startswith('-') else ONE_LINE)
                        indent = (listed or mapped)[1]
                        fresh = fresh or not indent
                    found = listed or mapped
                    if not found or (items and mapped) or (mapping and listed):
                        raise UnsupportedYaml(LIST_LINES if items else MAP_LINES)
                    if found[1] != indent:
                        raise UnsupportedYaml(SAME_INDENT)
                    if mapped:
                        fresh = fresh or ' ' in mapped[2]
                        name = _nfc(mapped[2])
                        if name in names:
                            raise UnsupportedYaml(MAP_LINES)
                        names.add(name)
                        parsed = _parse_yaml_value(mapped[3])
                        if isinstance(parsed, dict):
                            raise UnsupportedYaml(MAP_LINES)
                        _check_nested_gate(mapped[2], parsed)
                        mapping[mapped[2]] = parsed
                    elif _BARE_ITEM.fullmatch(found[2].strip()):
                        items.append(found[2].strip())
                        fresh = True
                    else:
                        items.append(_yaml_scalar(found[2]))
                    index += 1
                # At the margin, only a line of tags that hides the note counts: `#title: x` there is a comment.
                hidden = any(re.fullmatch(r'(?:#[^\s#]+[ \t]*)+', line) and _privacy_tag_match({key: line})
                             for line in header_lines[index:after])
                fresh = fresh or hidden or any(line.startswith((' ', '\t')) for line in header_lines[index:after])
                # `#gizli` without a dash is a comment to YAML and a tag to the person who wrote it.
                block = [part for i, line in enumerate(header_lines[top:after], top)
                         if re.match(r'[ \t]*#[^\s#]', line) and (i < index or hidden or line[0] in ' \t')
                         for part in (line.strip(' \t#'), *(re.findall(r'#\S+', line) if line.count('#') > 1 else ()))
                         if _plain(part).strip(' #') not in _CATEGORY]
                metadata[key] = items or mapping or None
            elif _BLOCK_START.fullmatch(value.strip()):
                metadata[key], block, index = _block_text(header_lines, index, value[0] == '>')
                fresh = True
            else:
                parsed, bare = _header_value(key, value)
                fresh = fresh or bare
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
    """(metadata, body), or the ValueError sync refuses the note with, whatever the caller's stack depth or
    Python version, so every reader of notes skips the same ones."""
    try:
        metadata, body, _, _ = _parse_frontmatter(text)
    except RecursionError:
        raise ValueError(FRONTMATTER_TOO_DEEP) from None
    _check_record_depth(metadata, 'frontmatter')
    return metadata, body


def _with_value(line, value):
    name, colon, old = line.partition(':')
    text = old.rstrip('\r\n')
    quoted = re.match(r'\s*' + _QUOTED + r'(?=\s+#)', text)
    comment = quoted.end() if quoted else None
    if not quoted and text.lstrip()[:1] not in tuple('"\'[{') and (found := re.search(r'\s#', text)):
        comment = len(text[:found.start()].rstrip())
    kept = text[comment:] if comment is not None else ''
    return name + colon + ' ' + json.dumps(value, ensure_ascii=False) + kept + old[len(text):]


def _header_comments(text):
    rows = text.splitlines()
    rows = rows[1:next((i for i, row in enumerate(rows) if i and row.strip() == '---'), 1)]
    if ''.join(rows).lstrip().startswith('{'):
        return []
    found, block = [], None
    for row in rows:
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
        quoted = re.match(_QUOTED, value)
        comment = re.search(r'\s#.*', value[quoted.end():] if quoted else value)
        if comment:
            found.append(comment[0].strip())
    return found


def rewrite_header(text, body, wanted):
    """Preserve YAML edits only if they round-trip as intended and keep every comment."""
    lines = text[:len(text) - len(body)].splitlines(keepends=True)
    end = next((i for i, line in enumerate(lines) if i and line.strip() == '---'), None)
    newline = '\r\n' if '\r\n' in (lines[0] if end else text) else '\n'
    whole = ('\ufeff' if text.startswith('\ufeff') else '') + render(wanted, '').replace('\n', newline)
    header = ''.join(lines[1:end or 1]).strip()
    if not end or header.startswith('{'):
        def once(pairs):  # a merge that kept both sides: the reader takes the last value, and the other would be gone
            fields = dict(pairs)
            if any(fields[key] != value for key, value in pairs):
                raise ValueError('Notun üst bilgisinde aynı alan iki ayrı değerle yazılı. Doğru olanı bırakıp yeniden deneyin.')
            return fields
        json.loads(header or '{}', object_pairs_hook=once)
        return whole
    current, _, warnings, conflict = _parse_frontmatter(text)
    comments = Counter(_header_comments(text))
    for key, value in {**current, **wanted}.items():
        if key in wanted and key in current and _json(current[key]) == _json(value):
            continue
        end = next(i for i, line in enumerate(lines) if i and line.strip() == '---')
        at = next((i for i in range(1, end) if lines[i].startswith(key + ':')), None)
        if at is None:
            if key in wanted:
                lines.insert(end, key + ': ' + json.dumps(value, ensure_ascii=False) + newline)
            continue
        inside = lambda i: i < end and re.match(r'[ \t]|-(?:\s|$)', lines[i])
        stop = at + 1
        if _BLOCK_START.fullmatch(lines[at].partition(':')[2].strip()):
            stop += len(_block_text(lines[:end], stop, False)[1])  # as the reader takes it: a # or a blank line is text
        else:
            while inside(after := _past_gap(lines, stop)):
                stop = after + 1
        if key not in wanted:
            del lines[at:stop]
            continue
        old, block = current.get(key), lines[at + 1:stop]
        if value and isinstance(value, dict) and isinstance(old, dict) and block:
            gap = [_past_gap([line], 0) for line in block]  # comments and blank lines stay where they are
            names = [None if skip else line.partition(':')[0].strip() for skip, line in zip(gap, block)]
            first = block[gap.index(0)]
            indent = first[:len(first) - len(first.lstrip())]
            lines[at + 1:stop] = [
                line if name is None or name in old and _json(old[name]) == _json(value[name])
                else _with_value(line, value[name])
                for name, line in zip(names, block) if name is None or name in value
            ] + [indent + name + ': ' + json.dumps(value[name], ensure_ascii=False) + newline
                 for name in value if name not in names]
        else:
            kept = [] if _BLOCK_START.fullmatch(lines[at].partition(':')[2].strip()) else [  # a text block holds no comment
                line for line in block if line.lstrip().startswith('#')]
            lines[at:stop] = [_with_value(lines[at], value), *kept]
    header = ''.join(lines)
    with suppress(ValueError, RecursionError):
        read, rest, said, clash = _parse_frontmatter(header + body)
        meant, _, whole_said, _ = _parse_frontmatter(whole + body)
        if (_json(read) == _json(meant) and rest == body and clash <= conflict
                and set(said) <= {*warnings, *whole_said}
                and not comments - Counter(_header_comments(header + body))):
            return header
    if comments:
        raise ValueError('the header of this note has # comments and this change would delete them; '
                         'move them into the text below the header, run sync and try again')
    return whole


NOTE_CREATE_RESERVED_ROOTS = frozenset({'tasks', 'receipts', 'daily', 'raw'})
WORKSPACE_CONFIG_MAX_BYTES = 1024 * 1024
# A larger source stays out of the index with a warning: read whole, it could exhaust memory or pass
# SQLite's value limit and fail every other source's sync.
SOURCE_MAX_BYTES = 16 * 1024 * 1024
SOURCE_TOO_LARGE = 'source too large to index (over 16 MiB); split it or move it out of the vault'
# Hide paths from agents when a malformed privacy gate may have been intended to hide the note.
_PRIVACY_REFUSAL = _pattern(r'invalid visibility\b|nested \w+ is not applied\b'
                              r'|unsupported YAML metadata: (?:line \d+|a field) may mean that this note is ')
_PRIVACY_WORD = _pattern(r'(?<!\w)(?:private|gizli)(?!\w)|'
                           r'(?<!\w)visibility["\']?\s*:\W{0,8}(?!(?:public|internal)(?!\w))\w')


def _header_says_private(text):
    if any(map(_marks_private, _conflict_sides(text))):
        return True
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
        value = re.split(r'[ \t]#', value, maxsplit=1)[0]
        if ((' ' in name or ' ' in parent) and _says_private(name, value) or
                decomposed and not _applied_gate(name) and _may_say_private(name, value)):
            return True
    return False


def _marks_private(text, metadata=None):
    """Whether the header of a note outside the index speaks of privacy, also in a property that hides
    nothing by itself (`gizlilik: gizli`): what sync refused must not come out by its name or old text."""
    try:
        if metadata is None:
            metadata = parse(text)[0]
        return any(_unclear_mark(key, value, False) for key, value in metadata.items())
    except (ValueError, RecursionError):
        return _header_says_private(text)


DUE_DATE_REASON = 'due_at is not a date, so this task is never shown as due; write it as 2026-12-31 or 31.12.2026'
DUPLICATE_ID = 'duplicate_id'
DUPLICATE_ID_REASON = ('duplicate source id; every note that has it is out of the index - delete the extra copy '
                       'or give it an id of its own')


def _note_says_private(path, refused=False):
    """Check the decoded header, including Windows encodings, before naming an unindexed file."""
    with open(path, 'rb') as handle:
        utf16 = handle.read(2) in (b'\xff\xfe', b'\xfe\xff')
    heads = {(code := 'utf-16' if utf16 else 'utf-8-sig'): read_head(path, code)}
    if '\ufffd' in heads[code]:
        heads['cp1254'] = read_head(path, 'cp1254')
    for code, head in heads.items():
        if '<<<<<<<' in head:  # the other side of a git conflict can start far below
            head = read_head(path, code, SOURCE_MAX_BYTES)
        try:
            metadata = parse(head)[0]
            private = effective_visibility(metadata) not in ('public', 'internal') or _marks_private(head, metadata)
        except ValueError:
            private, refused = header_hides(head), True
        if private or refused and len(head) >= FRONT_LIMIT:
            return True
    return False


def _source_warning(source, reason, path, refused=False):
    try:
        private = _PRIVACY_REFUSAL.match(reason) or (
            _is_regular_local_file(path, float('inf')) and _note_says_private(path, refused))
    except (OSError, UnicodeError):
        private = not refused  # a copy another program holds open may be private; the scan names what it cannot read itself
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
    try:
        return name.encode('utf-8', 'surrogateescape').decode('utf-8', 'backslashreplace')
    except UnicodeEncodeError:
        return name.encode('utf-8', 'backslashreplace').decode('utf-8')


def _printable_source(relative_directory, name):
    # Avoid Path here. On Windows a backslash in the escaped name would start a new component.
    folder = relative_directory.as_posix()
    shown = _printable_name(name)
    return shown if folder == '.' else folder + '/' + shown


def _is_regular_local_file(path, max_bytes=WORKSPACE_CONFIG_MAX_BYTES):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return _regular(info) and info.st_size <= max_bytes


def _regular(info):
    return stat.S_ISREG(info.st_mode) and not getattr(info, 'st_reparse_tag', 0)


COMPLETION_FIELDS = {'completion_contract', 'completion_criterion', 'evidence_refs'}
TASK_STATUSES = ('inbox', 'active', 'waiting', 'blocked', 'done', 'cancelled')
EVIDENCE_SCAN_BYTES = 1024 * 1024
# Allow for local FAT timestamps, time zones, DST and clock drift.
EVIDENCE_FUTURE_SLACK_SECONDS = 48 * 3600


def _refuse_configuration_source(source):
    """Refuse a new note or task under a name the scan skips: it would be a file the index cannot see."""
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
    """Validate dates supplied by task writers. A null due_at clears the date."""
    for field in ('due_at', 'updated_at', 'created_at'):
        if field not in fields or (field != 'updated_at' and fields[field] is None):
            continue
        value = fields[field]
        try:
            if not isinstance(value, str) or not REJECTED_AT.fullmatch(value):
                raise ValueError(field)
            datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(field + ' must be an ISO date or timestamp') from exc


def _date_completion(metadata, old_status):
    from beyin_v3_journey import COMPLETED_TASK_STATUSES, _TASK_DATE_KEYS
    was_completed = _status_word(dict(metadata, status=old_status)) in COMPLETED_TASK_STATUSES
    if metadata['status'] != 'done':
        if was_completed:
            metadata.pop('completed_at', None)
    elif not was_completed and not any(isinstance(metadata.get(key), str) and metadata[key].strip()
                                       for key in _TASK_DATE_KEYS):
        metadata['completed_at'] = datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d')


def _check_stored_receipt_refs(refs):
    # Historical refs survive moves. Never follow them during recovery.
    if not isinstance(refs, list) or not refs or any(
            not isinstance(ref, str) or not ref or Path(ref).is_absolute() or '..' in Path(ref).parts for ref in refs):
        raise ValueError('missing or invalid refs')


def _receipt_session(event, session):
    if session is not None:
        if not isinstance(session, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', session):
            raise ValueError('invalid receipt session')
        event['session'] = session


def _has_conflict_markers(text):
    """Code fences are not skipped: a real conflict inside one must not reach context, and a quoted example
    costs only a visible warning."""
    lines = iter(text.lstrip('\ufeff').splitlines())
    return (any(line.startswith('<<<<<<<') for line in lines)
            and any(line.rstrip() == '=======' for line in lines)
            and any(line.startswith('>>>>>>>') for line in lines))


def _conflict_sides(text):
    """The note as each side of its git conflicts has it, the common ancestor in the middle; none without a conflict."""
    marks = {'<<<<<<<': (0,), '|||||||': (1,), '=======': (2,), '>>>>>>>': (0, 1, 2)}
    sides, held = ([], [], []), (0, 1, 2)
    for line in text.lstrip('\ufeff').splitlines(keepends=True) if _has_conflict_markers(text) else ():
        mark = line.rstrip() if line[0] == '=' else line[:7]
        held = marks.get(mark, held)
        for side in held if mark not in marks else ():
            sides[side].append(line)
    return [''.join(side) for side in sides if side]


_NOTE_LINK_TARGET = _pattern(r'(?<=\[\[)[^\[\]\r\n|]+(?=\||\]\])|(?<=\]\()(?![a-zA-Z][\w+.-]*:)(?:[^()\r\n]|\([^()\r\n]*\))+(?=\))')


def _without_link_targets(summary):
    # The final LF folds a trailing CR of a CRLF checkout, as in _receipt_event.
    return _NOTE_LINK_TARGET.sub('', _receipt_lf(summary + '\n'))


# Copies as iCloud ("Note 2.md"), Google Drive and Windows ("Note (1).md") and OneDrive
# ("Threads-DESKTOP-4F7K2QX.md") name them. A person names notes like that too ("Sezon 2.md"), so such
# a file is indexed as usual and only listed.
_NUMBERED_COPY = _pattern(r'(.+?)(?: (?:[2-9]|[1-9][0-9])| \((?:[1-9]|[1-9][0-9])\)'
                          r'|-(?-i:DESKTOP|LAPTOP)-(?-i:[0-9A-Z]{7,8})(?:-[1-9][0-9]?)?)\.md', re.IGNORECASE)


def _original_of(name, siblings):
    """The note a copy was made of, from {folded name: name}: in its own letters, else with any Turkish i ("Kır", "Kir")."""
    keys = (*(unicodedata.normalize(form, name + '.md').casefold() for form in ('NFC', 'NFD')), dir_key(name + '.md'))
    return next((siblings[key] for key in keys if key in siblings), None)


def numbered_copy_of(name, siblings):
    match = _NUMBERED_COPY.fullmatch(name)
    return _original_of(match[1], siblings) if match else None


# Two reads a tick apart protect against same-size edits on coarse or remote clocks.
RACY_WINDOW_NS = 2_000_000_000


def _signature_epoch():
    return signature_epoch(__file__, sys.modules[MemoryStore.__module__].__file__)


def _map_kind(db):
    with suppress(ImportError, sqlite3.Error):
        from beyin_v3_learning import _verified_map
        return _verified_map(db)


class _SignatureCache:
    """A hit needs a settled signature, unchanged owner and matching indexed payload.

    An empty payload hash only records the first sighting. Save drops unseen sources
    and keeps the warnings of unchanged notes. All of this runs in the sync transaction.
    """

    COLUMNS = 'source, id, size, mtime_ns, ctime_ns, ino, payload_sha256, seen_ns'
    REASONS = 'source_signature_reasons'  # metadata key: {source: [reason, ...]}

    def __init__(self, db, sources, payloads, full=False):
        self.db, self.sources, self.payloads = db, sources, payloads
        self.started = time.time_ns()
        self.map_kind = None
        self.rows, self.kept, self.pending = {}, set(), {}
        self.reasons = {}
        self.full = full
        try:
            epoch = _signature_epoch()
        except (OSError, AttributeError, KeyError, TypeError):
            epoch = None
        self.enabled = epoch is not None
        stored = dict(db.execute("SELECT key, value FROM metadata WHERE key IN ('source_signature_epoch',?)",
                                 (self.REASONS,)))
        if epoch is not None and stored.get('source_signature_epoch') == epoch:
            try:
                self.reasons = json.loads(stored.get(self.REASONS, '{}'))
                self.rows = {row[0]: tuple(row[1:]) for row in db.execute(f'SELECT {self.COLUMNS} FROM source_signatures')}
                if not full:
                    self.map_kind = _map_kind(db)
                return
            except (sqlite3.OperationalError, ValueError):
                self.reasons = {}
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
        row = self.rows.get(relative)
        # Without change time nothing reveals a same-size edit whose mtime was restored.
        if self.full or row is None or not row[5] or not _has_change_time(st) or row[1:5] != _stat_signature(st):
            return None
        id, payload = row[0], self.payloads.get(row[0])
        if payload is None or self.sources.get(id) != relative or _hash(payload) != row[5]:
            return None
        self.kept.add(relative)
        return id

    def lookup_file(self, relative, path, view_identities):
        try:
            st = source_stat(path, follow_symlinks=False)
        except OSError:
            return None
        if not _regular(st):
            return None
        if view_identities and (not st.st_ino or not hasattr(st, 'st_dev')
                                or (st.st_dev, st.st_ino) in view_identities):
            return None  # ambiguous aliases need a full path check
        return self.lookup(relative, st)

    def read(self, relative, st, id, reasons=()):
        if not self.enabled:
            return
        signature, now, row = _stat_signature(st), time.time_ns(), self.rows.get(relative)
        seen = row[6] if row is not None and row[1:5] == signature and row[6] <= now else now
        settled = (seen <= self.started - RACY_WINDOW_NS
                   and max(st.st_mtime_ns, st.st_ctime_ns) < self.started - RACY_WINDOW_NS)
        self.pending[relative] = (id, signature, seen, settled, reasons)

    def save(self, indexed):
        reasons = {source: said for source, said in self.reasons.items() if source in self.kept}
        changed = []
        for source, (id, signature, seen, settled, said) in self.pending.items():
            if id not in indexed:
                continue
            self.kept.add(source)
            if said:
                reasons[source] = list(said)
            row = (id, *signature, _hash(indexed[id]) if settled else '', seen)
            if self.rows.get(source) != row:
                changed.append([source, *row])
        if reasons != self.reasons:
            self.db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                            (self.REASONS, json.dumps(reasons, ensure_ascii=False, sort_keys=True)))
        stale = sorted(self.rows.keys() - self.kept)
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


# Masking an identifier, a link or a policy field would change its meaning.
STRUCTURAL_FIELDS = frozenset((
    'id', 'kind', 'status', 'project', 'project_id', 'priority', 'revision', 'supersedes', 'evidence_refs', 'refs', 'source_sha256',
    'workspace_readers', 'completion_contract', 'visibility', 'private', 'trust', 'sensitivity', 'remote_allowed', 'kaynak_guveni',
    'created_at', 'updated_at', 'due_at', 'due', 'generated', 'event_id', 'session', 'harness'))


class SyncEngine:
    index_exclusions = None
    excluded_dir_keys = None
    excluded_root_dir_keys = None
    unreadable_sources = None
    unreadable_dirs = ()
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

    def _screens(self):
        if self.secret_policy is None:
            with suppress(ValueError, OSError):
                return read_preferences(self.root)['secret_filter']
        return True  # an unreadable setting must never disable screening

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

    def _repeats_secret(self, original, replacement):
        """Mask new secrets, but never silently erase one the author kept in a full-body edit."""
        if not self._screens():
            return False
        _find_siblings()
        from beyin_v3_secrets import repeats_secret
        return repeats_secret(original, replacement, self.state)

    def _task_update_body(self, text, sample):
        """The replacement as stored, also used to recognize an interrupted queue replay."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError('text must be a nonempty string')
        if re.match(r'[\ufeff\s]*---', text):
            raise ValueError('text must be body only; put frontmatter fields in changes')
        text = text.replace('\r\n', '\n').replace('\r', '\n')
        text, count = self._protect(text)
        newline = '\r\n' if '\r\n' in sample else '\n'
        if not text.endswith('\n'):
            text += '\n'
        return text.replace('\n', newline), count

    def _protect_metadata(self, metadata):
        if not self._screens() or not metadata:
            return metadata, 0
        total_redacted = 0
        protected = dict(metadata)

        text_fields = ('title', 'next_action', 'completion_criterion')
        for field in text_fields:
            if isinstance(protected.get(field), str):
                protected[field], count = redact_secrets(protected[field], self.state, preserve_status=True)
                total_redacted += count

        fields = [field for field in protected if field not in STRUCTURAL_FIELDS
                  and field not in text_fields
                  and (field != 'facts' or isinstance(protected[field], dict))]
        if fields:
            _find_siblings()
            import beyin_v3_secrets
            from beyin_v3_secrets import recovery_phrase_spans
            by_itself = {}
            # An older one beside this file (interrupted update) reads every field under its own name.
            name_below = getattr(beyin_v3_secrets, '_name_below', lambda name, above, value: name)

            def _redact_scalar(value, key, prose):
                if not isinstance(value, str):  # `modem_sifre: 12345678`; under `token` a number is a count
                    probe = f'{key}: {json.dumps(value)}'
                    count = 0 if 'token' in probe.casefold() else redact_secrets(probe, self.state, preserve_status=prose)[1]
                    return '[REDACTED]' if count else value, count
                redacted, count = redact_secrets(value, self.state, preserve_status=prose)
                # A late match may mask only part of a secret. Also check its field name.
                by_itself[value] = redacted
                late = count == 0
                if count > 0 and redact_secrets(value, self.state, preserve_status=prose, late=False)[1]:
                    return redacted, count
                quoted = json.dumps(value, ensure_ascii=False)
                _, fallback = redact_secrets(f'{key}: {quoted}', self.state, preserve_status=prose, late=late)
                # In prose ignore a match introduced by quoting unless the name contributed.
                if fallback > 0 and (not prose or redact_secrets(f'{key}: "Zq7Xw9Kt2Lm4"', self.state)[1]
                                     or not redact_secrets(f'x: {quoted}', self.state, late=late)[1]):
                    return '[REDACTED]', fallback
                return redacted, count

            def _walk(value, key, prose):
                nonlocal total_redacted
                if isinstance(value, dict):
                    return {name: _walk(item, name_below(name, key, item), prose) for name, item in value.items()}
                if isinstance(value, list):
                    return [_walk(item, key, prose) for item in value]
                if prose is None:  # replay the mask without the field name
                    return by_itself.get(value, value) if isinstance(value, str) else value
                value, count = _redact_scalar(value, key, prose)
                total_redacted += count
                return value

            for field in fields:
                protected[field] = _walk(protected[field], field, prose=field != 'facts')
            # Check phrases split across fields, keeping structured facts separate from prose.
            standalone = _walk(metadata, None, None)
            for group in ([key for key in fields if key != 'facts'], [key for key in fields if key == 'facts']):
                prose = 'facts' not in group
                covered, readings, seen = {}, [], set()
                # A mask on one word can break a phrase. Check the original and both masked forms.
                for source in (protected, metadata, standalone):
                    reading = {field: source[field] for field in group}  # `seed: [...]` keeps its label
                    if reading in readings:
                        continue
                    readings.append(reading)
                    shows = {}  # many phrases can stand in one string: read what its mask shows once
                    for run in recovery_phrase_spans(reading, sequences=list, prose=prose):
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
    def _write_diagnostics(output, result, *, created=False):
        if not created and result.get('status') not in ('degraded', 'conflict'):
            return output
        warnings, withheld = agent_sync_warnings(result.get('warnings', []))
        conflicts, source = result.get('conflicts', []), output.get('source', '')  # a hidden warning has none
        # A replacement that names no note leaves the old one in search: say it in the answer of the write.
        dead = result.get('supersedes_issues', ()) if created else ()
        own = [w for w in (*warnings, *dead) if w.get('source') == source]
        rest = [w for w in warnings if w.get('source') != source]
        if created:
            output.update(warnings=own, conflicts=[])
        report = {'status': result['status'], 'warnings': own + rest[:5], 'warning_count': len(own + rest),
                  'truncated': len(rest) > 5 or len(conflicts) > 5}
        if created or conflicts:
            report.update(conflicts=conflicts[:5], conflict_count=len(conflicts))
        if withheld:
            report['privacy_frontmatter_count'] = withheld
        output['source_sync'] = report
        return output

    @staticmethod
    def _source_issues(result, source, record_id=None):
        return [item for key in ('warnings', 'conflicts') for item in result.get(key, [])
                if isinstance(item, dict)
                and not (key == 'warnings' and is_informational_sync_warning(item))
                and (item.get('source') == source or
                     (record_id is not None and item.get('id') == record_id))]

    @staticmethod
    def _write_blockers(result, source=None, record_ids=()):
        return [item for item in result.get('conflicts', [])
                if not (item.get('kind') == 'receipt_divergence' and item.get('source') != source)
                and not (source is not None and item.get('id') is not None and item['id'] not in record_ids)
                and not is_receipt_view_conflict(item)] + [
                    item for item in result.get('warnings', [])
                    if item.get('kind') == DUPLICATE_ID and item['id'] in record_ids]

    def _relative_path(self, relative):
        if not isinstance(relative, str):
            raise ValueError('relative source required')
        parsed = Path(relative)
        if parsed.is_absolute() or '..' in parsed.parts:
            raise ValueError('relative source required')
        return self.root / parsed

    def _path(self, relative, existing=False):
        path = self._relative_path(relative)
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

    def _scan_path(self, relative, redirected=None):
        path = self._relative_path(relative)
        if os.name != 'posix' and not path.is_relative_to(self.root):
            raise ValueError('source outside vault')
        # All parents, also those above the vault: a link put there changes the real path.
        parent = os.path.dirname(path)
        while (above := os.path.dirname(parent)) != parent:
            if (redirected or _path_redirected)(parent):
                break
            parent = above
        else:
            with suppress(OSError):
                if _regular(path.stat(follow_symlinks=False)):
                    return path, path
        checked = self._path(relative, existing=True)
        return checked, checked.resolve()

    @staticmethod
    def _source_identity(path):
        with suppress(OSError, ValueError):
            info = os.stat(path)
            if info.st_ino:
                return info.st_dev, info.st_ino
        return unicodedata.normalize('NFC', os.path.normcase(str(path)))

    def _canonical_refs(self, metadata):
        refs = metadata.get('evidence_refs')
        if isinstance(refs, list):
            metadata['evidence_refs'] = [self._path(ref).relative_to(self.root).as_posix() for ref in refs]

    @staticmethod
    def _evidence_identity_issue(path, task_id):
        try:
            if path.stat().st_mtime > time.time() + EVIDENCE_FUTURE_SLACK_SECONDS:
                return 'evidence file has an invalid future modification time'
            with path.open('rb') as handle:
                head = handle.read(EVIDENCE_SCAN_BYTES)
                truncated = bool(handle.read(1))
        except OSError:
            return 'evidence file must contain the matching task identifier'
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        text = unicodedata.normalize('NFC', decoder.decode(head, final=not truncated))
        if truncated:
            # Drop any partial identifier. Matching from the right keeps long runs linear.
            text = text[:len(text) - re.match(r'[\w.-]*', text[::-1]).end()]
        task_id = unicodedata.normalize('NFC', str(task_id))
        if not re.search(r'(?<![\w.-])' + re.escape(task_id) + r'(?![.-]*\w)', text):
            return 'evidence file must contain the matching task identifier'
        return None

    def _ref_identities(self, refs):
        identities = set()
        for ref in refs if isinstance(refs, list) else ():
            with suppress(ValueError):
                identities.add(self._source_identity(self._path(ref)))
        return identities

    def _completion_issue(self, metadata, task_source=None, linked=None):
        """Only newly linked evidence must name the task. With linked=None (doctor) check the contract alone,
        so an upgrade cannot turn a completed task invalid."""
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

    def _record(self, id):
        with self.store._connect() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
        return json.loads(row[0]) if row else None

    def completion_health(self):
        records = self.store._records()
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
        records = self.store._records()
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
        records = self.store._records()
        from beyin_v3_projections import bounded_rows
        return bounded_rows(records, dead=('dead', resolve_supersedes(records)[1]))

    @staticmethod
    def _check_text_fields(text, metadata):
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
        _check_source_size(st.st_size)
        raw = path.read_bytes()
        _check_source_size(len(raw))  # grew after the stat
        text = decode_utf8(raw)  # Names CESU-8 and lone surrogates in the warning.
        metadata, body, privacy_warnings, _ = _parse_frontmatter(text)
        _check_record_depth(metadata, 'frontmatter')  # what is stored, every reader decodes
        SyncEngine._check_text_fields(text, metadata)
        if _marker(metadata.get('kind')) == 'task':
            if not body.lstrip().startswith('---'):
                metadata['kind'] = 'task'  # `kind: Task`: every reader asks for the lowercase word
            elif metadata['kind'] == 'task':  # one that says Task stays the note it always was, and in search
                raise ValueError('task has embedded frontmatter; reconcile metadata and body explicitly')
        return raw, metadata, body, privacy_warnings

    def _index_record(self, relative, resolved, raw, metadata, body):
        record = dict(metadata, source=relative, text=body)
        record.setdefault('id', 'md-' + _hash(relative)[:24])
        if record.get('kind') is None:
            record['kind'] = 'note'
        if isinstance(record.get('aliases'), str):
            record['aliases'] = [record['aliases']]  # `aliases: Ali`: search reads a list only
        record = self.store._validate(record, _resolved_source=resolved)
        if record['source_sha256'] != _hash(raw):
            raise ValueError('source changed while scanning')
        try:
            _json(record).encode('utf-8')
        except UnicodeEncodeError:
            raise ValueError('frontmatter holds a lone surrogate escape (such as \\ud800); '
                             'write the intended character instead') from None
        return record

    def _scan(self, cache=None, receipt_views=(), alias_identities=()):
        """Scan sources. None in records preserves the existing payload of a cache hit."""
        records, warnings, conflicts = {}, [], []
        duplicate = set()
        source_ids = {}
        unreadable = self.unreadable_sources = set()
        # Recognize edited views by proven path or file identity, never by their editable header.
        view_paths = self.receipt_view_sources = set(receipt_views)
        self.discovered_receipt_views = {}
        view_identities = set(alias_identities)
        # One look per folder and scan, only where no file is read. Before a read _scan_path looks again:
        # the folder can have become a link out of the vault since.
        redirected = functools.cache(_path_redirected)
        for relative in view_paths:
            with suppress(ValueError, OSError):
                _, resolved = self._scan_path(relative, redirected)
                view_identities.add(self._source_identity(resolved))
        self.copy_candidates = []
        excluded, self.index_exclusions = index_exclusions(self.state, self.root)
        # One set prunes below and is stored by project_receipts in this sync's transaction, so the
        # receipt readers withhold exactly what the list took out of the index.
        excluded = self.excluded_dir_keys = applied_keys(excluded, EXCLUDED_DIRS)
        root_excluded = self.excluded_root_dir_keys = root_applied_keys(
            root_keys(self.index_exclusions), EXCLUDED_DIRS)
        unreadable_dirs = self.unreadable_dirs = []

        def unlisted(error):
            try:
                relative = Path(error.filename).relative_to(self.root).as_posix()
            except (TypeError, ValueError):
                return
            unreadable_dirs.append(('' if relative == '.' else relative, type(error).__name__))

        for directory, dirs, files in os.walk(self.root, followlinks=False, onerror=unlisted):
            if Path(directory) != self.root and ('.git' in dirs or '.git' in files or _captured_files(directory)):
                dirs.clear()
                continue
            dirs[:] = sorted(d for d in dirs if not scan_skips_dir(d, sensitive_excluded) and not (Path(directory) / d).is_symlink())
            for name in [d for d in dirs if not _utf8_name(d)]:
                dirs.remove(name)
                warnings.append({'source': _printable_source(Path(directory).relative_to(self.root), name),
                                 'reason': NAME_NOT_UTF8})
            if excluded or root_excluded:
                dirs[:] = prune_excluded(self.root, directory, dirs, excluded, self.index_exclusions, root_excluded)
            siblings = {key(name): name for key in (dir_key, str.casefold) for name in files}
            relative_directory = None
            plain_folder = files and cache is not None and not cache.full and not any(
                redirected(str(parent)) for parent in (Path(directory), *Path(directory).parents))
            for name in sorted(files):
                if scan_skips_file(name):
                    continue
                if relative_directory is None:
                    relative_directory = Path(directory).relative_to(self.root)
                    prefix = relative_directory.as_posix() + '/' if relative_directory.parts else ''
                if stamped_copy(name):
                    warning = _source_warning(_printable_source(relative_directory, name),
                                              'file sync conflict copy; merge both versions into the original, '
                                              'then move the copy out of the vault', Path(directory) / name)
                    # The copy can be older than the private mark: also ask the note whose name it carries.
                    stems = [name[:mark.start()] for mark in re.finditer(r' ?\(|\.sync-|_conflict-', name, re.IGNORECASE)]
                    if any((note := _original_of(stem, siblings)) and self._name_hidden(Path(directory), note) for stem in stems):
                        warning['hidden'] = True
                    warnings.append(warning)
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
                        warning = _source_warning(relative, 'possible file sync copy; compare it with the original and '
                                                            'bring over what only the copy holds', Path(directory) / name)
                        if self._name_hidden(Path(directory), original):
                            warning['hidden'] = True  # the copy's name is the private note's name
                        warnings.append(warning)
                try:
                    id = None
                    if plain_folder and relative not in view_paths:
                        row = cache.rows.get(relative)
                        if row and row[5]:
                            id = cache.lookup_file(relative, os.path.join(directory, name), view_identities)
                    if id is None:
                        if relative in view_paths:
                            self._scan_path(relative, redirected)
                            continue
                        path, resolved = self._scan_path(relative)
                        if view_identities and self._source_identity(resolved) in view_identities:
                            view_paths.add(relative)  # retain proven aliases for historical cleanup
                            continue
                        # Only a fresh stat after the alias check can authorize a cache hit.
                        st = source_stat(resolved, follow_symlinks=False)
                        if not _regular(st):
                            raise ValueError('source changed while scanning')
                        if cache is not None:
                            id = cache.lookup(relative, st)
                    if id is not None:
                        record = None
                        privacy_warnings = cache.reasons.get(relative, ())
                    else:
                        raw, metadata, body, privacy_warnings = self._read_source(path, st)
                        if metadata.get('kind') == 'receipt' or metadata.get('generated') is True:
                            if metadata.get('kind') == 'receipt-index' and is_receipt_view_source(relative, proven=True):
                                view_paths.add(relative)
                                self.discovered_receipt_views[relative] = _hash(raw)
                            continue
                        record = self._index_record(relative, resolved, raw, metadata, body)
                        id = record['id']
                    warnings.extend({'source': relative, 'kind': 'privacy_frontmatter', 'reason': reason}
                                    for reason in privacy_warnings)
                    undated = record is not None and unread_due_date(record)
                    if undated:
                        warning = {'source': relative, 'kind': 'task_date', 'reason': DUE_DATE_REASON}
                        if effective_visibility(record) not in ('public', 'internal'):
                            warning['hidden'] = True
                        warnings.append(warning)
                    # Not decoded: sync leaves an unchanged indexed record as it is.
                    if id in records:
                        duplicate.add(id)
                    source_ids[relative] = id
                    records[id] = record
                    if cache is not None and record is not None and not undated:
                        cache.read(relative, st, id, privacy_warnings)
                except (ValueError, OSError, UnicodeError, RecursionError) as exc:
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
            # Withhold receipts for every copy, even if only one copy is private.
            unreadable.update(sources)
            private = {source for source in sources if self._private_source(source)}
            # `Terapi 1.md`, a copy of the private `Terapi.md` without its mark, still carries its name.
            stem = lambda source: dir_key(source.rpartition('/')[2].removesuffix('.md'))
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

    def _name_hidden(self, directory, name):
        """Whether a copy, or the note it was made of, is private: its name then stays out of the agents'
        warnings. A file that cannot be read may be."""
        path = directory / name
        try:
            if path.is_symlink():
                return False
            _check_source_size(path.stat().st_size)
            return raw_header_hides(path.read_bytes())
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            return True

    def _copy_candidate(self, directory, name, original):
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

    @staticmethod
    def _published(entry, intent, digest):
        # Recording the published bytes as old_hash keeps an undo safe even after rollback.
        intent.update(old_hash=digest, replaced_hash=intent['old_hash'], published=True)
        with suppress(OSError):  # recovery also recognizes the exact published bytes
            atomic(entry, _json(intent))

    def _recover(self, db, note_locks, warnings):
        completed, conflicts = [], []
        for entry in sorted(self.journal.glob('*.json')):
            try:
                intent = json.loads(entry.read_text(encoding='utf-8'))
                if intent.get('kind') == 'receipt':
                    event = intent['event']
                    if receipt_forgotten(self.root, _hash(event['event_id'])):
                        completed.append(entry)
                        continue
                    _check_stored_receipt_refs(event['refs'])
                    try:
                        metadata, _ = parse(intent['content'])
                    except ValueError as exc:
                        # Earlier versions accepted a summary that quotes merge markers. It never reads
                        # back, and a pending journal blocks every other receipt.
                        warnings.append({'source': intent['source'], 'kind': 'receipt_journal_unreadable',
                                         'journal': self._set_aside(entry),
                                         'reason': 'interrupted receipt of an earlier version cannot be read back '
                                                   f'({exc}); its journal is kept as *.diverged in the state folder'})
                        continue
                    if metadata.get('refs') != event['refs']:
                        raise ReceiptConflict('receipt journal refs differ from source')
                # Never wait for a note lock inside the DB transaction. Its owner may need this DB.
                with ExitStack() as guard:
                    if intent.get('kind') == 'note':
                        try:
                            guard.enter_context(note_locked(self, timeout=0))
                        except NoteConflict:
                            continue
                    path = self._path(intent['source'])
                    actual = _hash(path.read_bytes()) if path.exists() else None
                    desired = _hash(intent['content'])
                    if actual == intent['old_hash'] and intent.get('published') is not True:
                        with staged_note(path, intent['content'].encode('utf-8'),
                                         expected_exists=actual is not None) as publish:
                            if actual is not None and _hash(path.read_bytes()) != actual:
                                raise RevisionConflict('source changed before replace')  # the entry stays
                            publish()
                        _fsync_parent(path)
                        self._published(entry, intent, desired)
                    elif actual != desired:
                        # A later edit restoring old bytes must never revive this abandoned write.
                        # A published write that no longer matches was undone after the rename.
                        conflicts.append({'source': intent['source'], 'journal': self._set_aside(entry),
                                          'reason': 'recovery conflict; manual edit preserved; review the diverged journal'})
                        continue
                    note_locks.enter_context(guard.pop_all())  # hold until commit and journal cleanup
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
            with suppress(ValueError, OSError, KeyError, TypeError, AttributeError):
                intent = json.loads(entry.read_text(encoding='utf-8'))
                if intent.get('kind') == 'receipt' and receipt_forgotten(self.root, _hash(intent['event']['event_id'])):
                    completed.append(entry)
        return completed, conflicts

    def _receipt_event(self, relative, expected_summary=None, *, raw=None, header=None):
        path = self._path(relative, existing=raw is None)
        if raw is None:
            _check_source_size(path.stat().st_size)
            raw = path.read_bytes()
        _check_source_size(len(raw))
        metadata, body = parse(raw.decode('utf-8'))  # refuses merge markers too
        if header is not None:
            header.update(metadata)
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
        # Drop only the writer's final LF. A CRLF checkout (core.autocrlf) keeps a trailing CR here, as in
        # rows of V3.12 and older; replays tolerate that one CR.
        summary = body[:-1] if body.endswith('\n') else body
        # A legacy summary ending in CR fused with the writer's final LF: the existing row decides.
        if expected_summary is not None and _receipt_lf(body) == _receipt_lf(expected_summary + '\n'):
            summary = expected_summary
        if not summary.strip():
            raise ValueError('empty receipt summary')
        event = {'event_id': event_id, 'summary': summary, 'refs': [Path(ref).as_posix() for ref in refs], 'harness': harness}
        if client is not None and client != harness:
            event['client'] = client
        links = metadata.get('links')
        if links is not None:
            if not isinstance(links, list) or not links:
                raise ValueError('invalid receipt links')
            # Historical links must pass the rules in force when receipts became immutable.
            self._links(links, stored=True)
            event['links'] = links
        created_at, session = metadata.get('created_at'), metadata.get('session')
        if created_at is not None:
            # As written: UTC up to 3.29.0, the writer's local time and offset since. daily/v3 is named by
            # its local day.
            if not isinstance(created_at, str) or datetime.fromisoformat(created_at).date().isoformat() != created_at[:10]:
                raise ValueError('invalid receipt created_at')
            event['created_at'] = created_at
        _receipt_session(event, session)
        return event

    def _scan_receipts(self, db, *, full=False):
        self._receipts_unchanged = self._receipts_scanned = False
        try:
            receipts_dir = self._path('receipts')
            if not receipts_dir.is_dir():
                return [], []
            # A warm sync stops at one listing. An editor saves in place, which leaves the directory's own mtime:
            # without the files' sizes and times a receipt made private stayed in the views until --full.
            stat = receipts_dir.stat()
            with os.scandir(receipts_dir) as listing:
                files = {entry.name: entry.stat(follow_symlinks=False) if entry.name.endswith('.md') else None
                         for entry in listing}
            names = sorted(files)
            saved = [(name, files[name].st_size, files[name].st_mtime_ns) for name in names if files[name]]
            signature = f'{stat.st_dev}:{stat.st_ino}:{stat.st_mtime_ns}:{_hash(repr(saved))}'
            if not full and db.execute("SELECT 1 FROM metadata WHERE key='receipt_scan_signature' AND value=?", (signature,)).fetchone():
                self._receipts_unchanged = True
                return [], []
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
                db.execute('PRAGMA secure_delete=ON')
                # A row holds no header and feeds the views and recap, so a private or untrusted receipt has none.
                db.execute('DELETE FROM receipts WHERE id=?', (event['event_id'],))
                if filename[:-3] not in local:
                    # Never silent: nobody may have meant to create this marker. Reported once, by hash.
                    warnings.append({'source': 'receipts/' + filename[:-3] + '.forgotten',
                                     'kind': 'receipt_forgotten_by_marker',
                                     'reason': 'a deletion marker this device did not create removed this receipt '
                                               'from the local index; if nobody forgot it, delete the marker and '
                                               'keep or restore its source'})
        if forgotten:
            for table in ('receipt_private_refs', 'receipt_ref_origins'):  # prepare_receipt_privacy made both
                db.executemany(f'DELETE FROM {table} WHERE digest=?', ((digest,) for digest in forgotten))
        if forgotten and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                    "AND name='receipt_view_receipts'").fetchone():
            # The view quarantine keeps exact event ids; a forgotten one must not stay behind there.
            for ident, in db.execute('SELECT id FROM receipt_view_receipts').fetchall():
                if isinstance(ident, str) and _hash(ident) in forgotten:
                    db.execute('PRAGMA secure_delete=ON')
                    db.execute('DELETE FROM receipt_view_receipts WHERE id=?', (ident,))
        for name in names:
            if not re.fullmatch(r'[0-9a-f]{64}\.md', name):
                if re.fullmatch(r'[0-9a-f]{64}.+\.md', name, re.IGNORECASE):
                    warnings.append({'source': 'receipts/' + _printable_name(name), 'reason': 'file sync copy of a receipt; '
                                     'receipts are append-only, compare it with the original and delete the copy'})
                continue
            if name[:-3] in forgotten:
                continue
            rel = 'receipts/' + name
            try:
                row = known.get(name)
                if (row and not full and 'links' not in row  # the rules for links can change, so those are parsed
                        and self._scan_path(rel)[0].read_bytes() == render_receipt(row).encode('utf-8')):
                    continue  # still what receipt() writes for this row
                header = {}
                event = self._receipt_event(rel, known.get(name, {}).get('summary'), header=header)
                if effective_visibility(header) not in ('public', 'internal') or _untrusted(header):
                    db.execute('DELETE FROM receipts WHERE id=?', (event['event_id'],))
                    continue
                if name in known:
                    # Indexed receipts stay authoritative, but a source that no longer matches them means
                    # another device wrote the same event_id and a merge kept its file (#205).
                    old = known[name]
                    if ((_without_link_targets(old['summary']), old['refs'], old.get('links')) !=
                            (_without_link_targets(event['summary']), event['refs'], event.get('links'))):
                        conflicts.append({'source': rel, 'kind': 'receipt_divergence',
                                          'reason': 'receipt source differs from indexed receipt; event_id reused on another device'})
                    elif event['summary'] != old['summary']:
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
        # Rescan while a warning persists or a new entry could share the same timestamp.
        if warnings or time.time_ns() - stat.st_mtime_ns <= 2_000_000_000:
            db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
        else:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('receipt_scan_signature',?)", (signature,))
        self._receipts_scanned = True
        return warnings, conflicts

    def sync(self, full=False, recover_views=False, *, index_only=False, receipt_gate=None):
        """Refresh the index. An index-only scan skips journal replay and vault writes."""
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
        _find_siblings()
        try:
            from beyin_v3_homepages import adopt_existing
        except ImportError:
            return None  # An interrupted update left the older module, which keeps no selections.
        try:
            return adopt_existing(self)
        except (OSError, ValueError) as exc:  # Nothing in the old index may block the scan.
            return 'existing homepages not adopted: ' + str(exc)

    def _refresh_homepages(self, result, *, on_write=None):
        self._homepage_busy = self._refreshing = True  # _refreshing marks refresh writes (#771 item 4)
        try:
            from beyin_v3_homepages import reconcile
            try:
                outcome = reconcile(self, on_write=on_write)
            except (OSError, ValueError, NoteConflict, sqlite3.Error, RecursionError) as exc:
                # Source writes have already succeeded; refresh issues must not undo that result.
                # RecursionError: a stored value nested deeper than this stack can decode.
                reason = 'homepage data nested too deeply' if isinstance(exc, RecursionError) else str(exc)
                outcome = {'updated': 0, 'conflicts': [], 'warnings': [{'reason': reason}]}
            with suppress(ImportError, ValueError, sqlite3.Error):
                from beyin_v3_homepages import remember_open
                remember_open(self.store, outcome)
            if outcome['updated'] or outcome['conflicts'] or outcome['warnings']:
                result['workspace_homepages'] = outcome
                if (outcome['conflicts'] or outcome['warnings']) and result.get('status') == 'succeeded':
                    result['status'] = 'degraded'
        finally:
            self._homepage_busy = self._refreshing = False

    def _settle_receipt_scan(self, db, conflicts, view_issues):
        """Rescan receipts on new view conflicts, not on a manual edit already checked."""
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
        try:
            return _hash(_json(sorted([issue['source'], issue['reason'], _hash(self._path(issue['source'], existing=True).read_bytes())]
                                      for issue in view_issues)))
        except (ValueError, OSError):
            return None

    @staticmethod
    def _supersedes_issues(db):
        if _map_kind(db) == 'independent':
            return [], True
        rows, aligned = [], True
        for key, payload in db.execute('SELECT id,payload FROM records ORDER BY id'):
            row = json.loads(payload)
            rows.append(row)
            aligned = aligned and isinstance(row, dict) and row.get('id') == key
        if not any(isinstance(row, dict) and 'supersedes' in row and row['supersedes'] != [] for row in rows):
            return [], aligned
        return resolve_supersedes(rows)[1], False

    def _sync(self, full, recover_views, note_locks, index_only=False, gate=None):
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS learning_map_epoch('
                       'singleton INTEGER PRIMARY KEY CHECK(singleton=1), nonce BLOB NOT NULL, entries INTEGER NOT NULL)')
            import beyin_v3_projections as projections
            self._receipt_origins = projections.prepare_receipt_privacy(db)
            recovery_warnings = []
            now_sec = int(time.time())
            stored_sync = db.execute("SELECT value FROM metadata WHERE key='last_sync_time'").fetchone()
            with suppress(ValueError, TypeError):
                if stored_sync and int(stored_sync[0]) > now_sec + 180:
                    recovery_warnings.append({'source': 'state',
                                              'reason': 'state regression detected (stored sync timestamp is in the future); '
                                                        'run sync --full to re-verify state consistency'})
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('last_sync_time', ?)", (str(now_sec),))
            if index_only and any(self.journal.glob('*.json')):
                raise ValueError('pending source operation; run sync first')
            completed, recovery_conflicts = ([], []) if index_only else self._recover(db, note_locks, recovery_warnings)
            # Recovery replaces the views, the only trace of a receipt the directory mtime hides.
            receipt_warnings, receipt_conflicts = self._scan_receipts(db, full=full or recover_views)
            unconfirmed = {issue['source'] for issue in receipt_warnings + receipt_conflicts}
            layout_issue = None
            try:
                from beyin_v3_preferences import read_daily_layout
                read_daily_layout(self.root)
            except (ValueError, OSError) as exc:
                layout_issue = {'source': '.beyin-daily-layout.json',
                                'reason': 'invalid daily layout; receipt views left unchanged: ' + str(exc)}
            else:
                try:
                    projections.historical_receipts(self.state)
                except ValueError as exc:
                    layout_issue = {'source': 'v2-migration.json', 'reason': str(exc)}
            if gate is None:  # A worker already has the switches for this drain.
                from beyin_v3_preferences import receipt_gate_enabled
                gate = receipt_gate_enabled(self.root)
            desired_views = {} if not gate or layout_issue else projections.receipt_view_plan(self, db, receipt_warnings)
            view_paths = set(desired_views)
            # Edited stale views stay excluded even when no receipt produces them now; an unexpected
            # tracking path is never authority to hide an ordinary note.
            view_paths.update(path for path, _ in receipt_view_rows(db)
                              if is_receipt_view_source(path, proven=True))
            canonical_view_paths = set(view_paths)
            # A hard link can survive view replacement. Require both identity and bytes against inode reuse.
            db.execute('CREATE TABLE IF NOT EXISTS receipt_view_aliases('
                       'source TEXT PRIMARY KEY, identity TEXT NOT NULL)')
            alias_identities = set()
            for source, encoded in db.execute('SELECT source,identity FROM receipt_view_aliases'):
                with suppress(ValueError, OSError, TypeError):
                    evidence = json.loads(encoded)
                    if not isinstance(evidence, dict):
                        continue  # a legacy inode-only row is no proof after inode reuse
                    identity = evidence.get('identity')
                    _, resolved = self._scan_path(source)
                    if (_json(self._source_identity(resolved)) == _json(identity) and
                            _hash(resolved.read_bytes()) == evidence.get('sha256')):
                        alias_identities.add(tuple(identity) if isinstance(identity, list) else identity)
                        view_paths.add(source)
            view_paths.update(archived_receipt_view_aliases(self, receipt_warnings))
            old_sources = dict(db.execute('SELECT id, source FROM markdown_sources ORDER BY id'))
            old_payloads = dict(db.execute('SELECT id, payload FROM records'))
            cache = _SignatureCache(db, old_sources, old_payloads, full=full)
            db.execute("""CREATE INDEX IF NOT EXISTS records_dates ON records(id)
                          WHERE instr(payload, '"due_at"') > 0 OR instr(payload, '"review_at":') > 0""")
            db.execute(r"""CREATE INDEX IF NOT EXISTS records_homepages ON records(id)
                           WHERE typeof(payload) != 'text' OR instr(payload, '"workspace_homepage"')
                              OR instr(payload, '\u00')""")
            records, warnings, conflicts = self._scan(cache, view_paths, alias_identities)
            self.unreadable_sources.update(unconfirmed)  # their rows stay, but no reader shows them
            if self.unreadable_dirs:
                # Keep withholding receipts that mention notes lost to an unreadable directory.
                known = set(old_sources.values()) | _stored_names(db, UNREADABLE_SOURCES_ROW)
                for directory, error in self.unreadable_dirs:
                    lost = {source for source in known if source.startswith(directory + '/' if directory else '')}
                    if lost:
                        self.unreadable_sources.update(lost)
                        warnings.append({'source': directory or '.', 'reason': (
                            f'directory could not be read ({error}); its indexed notes are out of the '
                            'index until it is readable again')})
            # A homepage copies from other sources: recompute its policy even when it was a cache hit itself.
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
            warnings.extend(recovery_warnings)
            warnings.extend(issue for issue in receipt_warnings if issue not in warnings)
            conflicts.extend(recovery_conflicts + receipt_conflicts)

            def retire(id, failed=None):
                # A failed insert may already have replaced the row. Only a committed revision counts.
                payload = old_payloads.get(id)
                if failed is not None:
                    db.execute('DELETE FROM records WHERE id=?', (id,))
                if payload is not None:
                    old = json.loads(payload)
                    db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('delete',?,?,?)",
                               (id, old['revision'], payload))
                else:
                    old = None
                task = old or failed
                if task and task.get('kind') == 'task':
                    floor = old['revision'] if old is not None else failed['revision'] - 1
                    db.execute('INSERT INTO markdown_task_revisions VALUES (?,?) ON CONFLICT(id_hash) '
                               'DO UPDATE SET revision=max(revision,excluded.revision)', (_hash(id), floor))
                if failed is None and payload is not None:
                    db.execute('DELETE FROM records WHERE id=?', (id,))
                db.execute('DELETE FROM markdown_sources WHERE id=?', (id,))
                return payload is not None

            deleted = 0
            for id in {id for id in old_sources} - records.keys():
                deleted += retire(id)
            indexed = {}
            for id, record in records.items():
                if record is None:
                    continue
                previous_payload = old_payloads.get(id)
                if previous_payload is not None and id in old_sources:
                    previous = json.loads(previous_payload)
                    changed = previous['source_sha256'] != record['source_sha256']
                    record['revision'] = max(record['revision'], previous['revision'] + changed)
                elif previous_payload is None and record.get('kind') == 'task':
                    # A temporarily unreadable or duplicate source lost its index row; its revision goes on.
                    key = _hash(id)
                    high = db.execute('SELECT revision FROM markdown_task_revisions WHERE id_hash=?', (key,)).fetchone()
                    if high is None:
                        high = db.execute('SELECT MAX(revision) FROM events WHERE record_id=?', (id,)).fetchone()
                    if high[0] is not None:
                        record['revision'] = max(record['revision'], high[0] + 1)
                        db.execute('DELETE FROM markdown_task_revisions WHERE id_hash=?', (key,))
                payload = _json(record)
                if previous_payload is not None and id not in old_sources and previous_payload != payload:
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
                        # An oversized update must also retire the old, possibly less private record.
                        retire(id, record)
                        warnings.append({'source': record['source'],
                                         'reason': 'record too large to store; split the note or move it out of the vault'})
                        self.unreadable_sources.add(record['source'])
                        continue
                if old_sources.get(id) != record['source']:
                    db.execute('INSERT OR REPLACE INTO markdown_sources VALUES (?,?)', (id, record['source']))
                indexed[id] = payload
            cache.save(indexed)
            db.execute('DELETE FROM receipt_view_aliases')
            for source in sorted(self.receipt_view_sources - canonical_view_paths):
                with suppress(ValueError, OSError):
                    _, resolved = self._scan_path(source)
                    db.execute('INSERT INTO receipt_view_aliases VALUES (?,?)',
                               (source, _json({'identity': self._source_identity(resolved),
                                               'sha256': _hash(resolved.read_bytes())})))
            provenance_durable = quarantine_receipt_view_history(self, db, self.receipt_view_sources, warnings, persist=not index_only)
            if layout_issue:
                warnings.append(layout_issue)
            db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)',
                       (RECEIPT_VIEW_SOURCES_ROW, _json(sorted(self.receipt_view_sources))))
            recovered_views = [] if recover_views else None
            # Before rendering: the scan can have removed a formerly private record from the index.
            _record_excluded_dirs(self, db)
            _record_unreadable_sources(self, db)
            if gate and not index_only and not layout_issue:
                # Use this scan’s privacy decisions when rendering the planned views.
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
            # A supersedes value that retires nothing is reported, not a degraded scan: the hook must not
            # warn on every turn about it. In this transaction the certified rows can only have got a
            # supersedes edge through a record just indexed.
            if cache.map_kind == 'independent' and all(
                    records[key].get('id') == key and records[key].get('supersedes', []) == [] for key in indexed):
                dead_supersedes, independent = [], True
            else:
                dead_supersedes, independent = self._supersedes_issues(db)
            self._settle_receipt_scan(db, conflicts, view_issues)
            degraded_warnings = [w for w in warnings if not is_informational_sync_warning(w)]
            sync_status = 'conflict' if conflicts else 'degraded' if degraded_warnings else 'succeeded'
            actionable_warnings = [w for w in degraded_warnings if is_actionable_sync_warning(w)]
            sync_health = {
                'at': time.time(),
                'status': sync_status,
                'count': len(actionable_warnings),
                'warnings': [{'source': w.get('source'), 'reason': w.get('reason')}
                             for w in agent_sync_warnings(actionable_warnings[:100])[0]],
                'truncated': len(actionable_warnings) > 100,
            }
            if not index_only and provenance_durable and not layout_issue:
                sync_health['receipt_view_conflicts'] = [w for w in warnings if is_receipt_view_conflict(w)]
            else:
                # The view files were not checked: carry the last known diagnosis forward.
                row = db.execute('SELECT value FROM metadata WHERE key = ?', (LAST_SYNC_WARNINGS_ROW,)).fetchone()
                with suppress(ValueError, TypeError):
                    previous = json.loads(row[0]) if row else None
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
        _find_siblings()
        from beyin_v3_search import fill
        fill(self.store, 3.0, rebuild=full)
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
        """Log each operation and ordinal once. Its own database, so it can never fail, lock or corrupt the
        memory index."""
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

    def _intent(self, relative, old_hash, content, kind, event=None):
        path = self._path(relative)
        entry = self.journal / (_hash(relative) + '.json')
        if entry.exists():
            raise RevisionConflict('pending source operation; sync and resolve first')
        intent = {'source': relative, 'old_hash': old_hash, 'content': content, 'kind': kind}
        if event:
            intent['event'] = event
        # A metadata refusal must not leave an unperformed edit queued for a later sync.
        encoded = content.encode('utf-8')
        if kind == 'task':  # Both task-create and task-update use this path.
            _check_source_size(len(encoded))
            parse(content)
        with staged_note(path, encoded) as publish:
            actual = _hash(path.read_bytes()) if path.exists() else None
            if actual != old_hash:
                raise RevisionConflict('source changed before replace')
            atomic(entry, _json(intent))
            try:
                publish()
            except NoteReplacementRefused:
                # No rename was attempted, and a later sync must never revive this refused operation.
                remove_file(entry)
                _fsync_parent(entry)
                raise
            digest = _hash(encoded)
            if self.writes is not None:
                self.writes.append((relative, old_hash, digest, bool(getattr(self, '_refreshing', False))))
            self._published(entry, intent, digest)
        _fsync_parent(path)
        return entry

    def _unsupported_fields(self, message, names):
        """The refusal with the field names, never a value. A name that does not look like a field, or that
        the secret filter matches, may be a value in the wrong place: only counted."""
        shown = [name for name in sorted(map(str, names)) if re.fullmatch(r'[^\W\d][\w-]{0,39}', name)
                 and not redact_secrets(name, self.state)[1]][:10]
        if len(names) > len(shown):
            shown.append(f'{len(names) - len(shown)} more')
        return ValueError(message + (': ' + ', '.join(shown) if shown else ''))

    def _revision_conflict(self, record):
        """The refusal of a stale expected_revision, with the one to use. A hand edit leaves `revision` in
        the file as it was while the index counts it, so the file alone cannot tell the number."""
        message = f"revision conflict: the current revision is {record['revision']}"
        with suppress(ValueError, OSError):
            written = parse(self._path(record['source'], existing=True).read_bytes().decode('utf-8'))[0].get('revision')
            if type(written) is int and written < record['revision']:
                message += f'; the file still says {written} because it was edited by hand'
        return message + '. Reread the task, then use the current revision as expected_revision'

    def update_task(self, id, expected_revision, changes):
        allowed = {'title', 'status', 'project', 'visibility', 'facts', 'next_action', 'owner', 'priority', 'due_at', 'updated_at', 'supersedes', 'completion_contract', 'completion_criterion', 'evidence_refs'}
        requested = changes
        if isinstance(changes, dict) and 'text' in changes:
            changes = {key: value for key, value in changes.items() if key != 'text'}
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
            revision = metadata.get('revision', 1)
            if metadata.get('id', record['id']) != id or type(revision) is not int or revision > expected_revision:
                raise RevisionConflict('source revision conflict')
            before = {field: metadata.get(field) for field in ('status', 'completion_contract', 'completion_criterion', 'evidence_refs')}
            # When closing, check all evidence. On an already closed strict task, check new refs only.
            linked = set()
            if before['status'] == 'done' and before['completion_contract'] == 'strict':
                linked = self._ref_identities(before['evidence_refs']) if 'evidence_refs' in changes else None
            metadata.update(changes)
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
            new_body = body
            if 'text' in requested:
                new_body, count = self._task_update_body(requested['text'], body if '\n' in body else text)
                if count and self._repeats_secret(body, requested['text']):
                    raise ValueError('secret_filter rejected task-update text; remove secrets before retrying')
                redacted += count
            self.store._validate(dict(metadata, id=id, source=record['source'], text=new_body))
            if 'visibility' in changes and normalize_privacy_metadata(metadata)[0].get('visibility') != changes['visibility']:
                raise ValueError('cannot change visibility while another privacy field or tag keeps this task private; edit the frontmatter directly')
            header = rewrite_header(text, body, metadata)
            if 'text' in requested and not header.endswith('\n'):  # an empty task may end at the closing ---
                header += '\r\n' if '\r\n' in new_body else '\n'
            intended = header + new_body
            self._intent(record['source'], record['source_sha256'], intended, 'task')
        result = self.sync()
        if self._write_blockers(result, record['source'], (id,)):
            raise RevisionConflict('source projection conflict')
        result_record = self._record(id)
        if result_record is None:
            raise RevisionConflict('task projection missing')
        if result_record['revision'] != expected_revision + 1 or result_record['source_sha256'] != _hash(intended):
            raise RevisionConflict('task source changed before projection readback')
        self._record_redactions(redacted)
        return self._write_diagnostics(dict(result_record, redacted=redacted, secrets_redacted=redacted), result)

    def note_read(self, source):
        _find_siblings()
        return note_read_source(self, source)

    def note_edit(self, request):
        _find_siblings()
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
                    with suppress(Exception):  # optional advice after a verified write
                        from beyin_v3_companion import note_edit_limit_notice
                        notice = note_edit_limit_notice(self.root, self.state, snapshot['source'], snapshot['content'])
            finally:
                self._homepage_busy = True
        self._homepage_busy = True
        try:
            result = note_apply_edits(self, request, finalize=finish if not previous else None)
        finally:
            self._homepage_busy = previous
        if notice:
            result['hygiene_notice'] = notice
        return result

    def _check_note_create_path(self, source):
        cursor = self._relative_path(source)
        while cursor != self.root and cursor != cursor.parent:
            _unlinked(cursor)
            cursor = cursor.parent
        return self._path(source)

    def _refuse_note_create_alias(self, source):
        """Keep project paths unambiguous even on case-sensitive volumes."""
        from beyin_v3_projects import _scope_key
        # Links first: the listing below must never read a folder outside the vault.
        self._check_note_create_path(source)
        cursor, parts = self.root, source.split('/')
        for index, part in enumerate(parts):
            try:
                names = os.listdir(cursor)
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
        """A linked, oversized or malformed registry cannot authorize a folder."""
        from beyin_v3_projects import PROJECT_SCOPES_FILE, _scope_key, _scope_path, check_project_scopes
        from beyin_v3_workspaces import WORKSPACES_FILE, _read_registry

        files, folders = [], []
        if _is_regular_local_file(self.root / WORKSPACES_FILE):
            with suppress(ValueError, OSError):
                for entry in _read_registry(self.root)[0]['workspaces'].values():
                    files.append(entry.get('rules_file', ''))
                    folders += entry.get('note_roots', ())
        if _is_regular_local_file(self.root / PROJECT_SCOPES_FILE):
            with suppress(ValueError, OSError):
                folders += check_project_scopes(self.root)['folders']

        def key(path):
            with suppress(ValueError):
                return _scope_key(_scope_path(path))
        above = _scope_key('/'.join(parts[:-1])).split('/')
        above = {'/'.join(above[:count]) for count in range(1, len(above) + 1)}
        return _scope_key(source) in map(key, files) or any(key(folder) in above for folder in folders)

    def _check_note_create_source(self, source):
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
            if folded[0] in ('notes', 'knowledge') and (
                    parts[0] == folded[0] or parts[0] in os.listdir(self.root)):
                return
            from beyin_v3_projects import candidate_project_folders
            candidates = candidate_project_folders(self.root)
            in_project = len(parts) >= 3 and parts[0] in candidates
            registered = self._workspace_allows_note_create(source, parts)
            if in_project or registered:
                self._refuse_note_create_alias(source)
                present = set()
                with suppress(OSError):
                    present = set(os.listdir(self.root))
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
        if row and (row[0] is None or (row[0] != source and (self.root / row[0]).is_file())):
            raise ValueError('record id already in use; edit that note or choose another id '
                             '(run sync first if its id was just changed)')

    def note_create(self, source, text, metadata=None, idempotency_key=None, evidence_refs=None):
        _find_siblings()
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
        refuse_unicode_alias(self.root, source)
        source = source_path(self, source).relative_to(self.root).as_posix()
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
        for field in _ONE_VALUE_FIELDS:
            if metadata.get(field) is None:
                metadata.pop(field, None)
            elif not isinstance(metadata[field], str):
                raise ValueError(field + ' must be a string')
        if 'id' in metadata and (not isinstance(metadata['id'], str) or not metadata['id'].strip()):
            raise ValueError('record id must be nonempty text')
        # Refused before the file is written: sync would not index it.
        _check_record_depth(metadata, 'frontmatter')
        metadata, _, privacy_conflict = normalize_privacy_metadata(metadata)
        if privacy_conflict or metadata.get('visibility', 'internal') not in VALID_VISIBILITIES:
            raise ValueError('invalid visibility')
        if _marker(metadata.get('kind')) == 'task':
            raise ValueError('use task-create for new tasks')
        if metadata.get('generated') or _marker(metadata.get('kind')) in ('receipt', 'receipt-index'):
            raise ValueError('managed note kinds require their dedicated command')
        from beyin_v3_notes import (_idempotency_path, _journal_idempotency, _replay_idempotency,
                                    _request_digest, _seal_idempotency)
        fingerprint = _request_digest({'operation': 'note-create', 'source': source,
                                       'text': text, 'metadata': metadata})
        text, redacted = self._protect(text)
        metadata, meta_redacted = self._protect_metadata(metadata)
        redacted += meta_redacted
        intended = render(metadata, text+'\n')
        _check_source_size(len(intended.encode('utf-8')))
        # So are fields sync would refuse: the file would stay out of the index and the key would be used up.
        record_id = metadata.get('id', 'md-' + _hash(source)[:24])
        fields, body = parse(intended)
        self.store._validate({'id': record_id, **fields, 'text': body}, _written=False)
        # Every note writer shares this vault-local lock; it comes before the DB transaction.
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
                self._refuse_id_in_use(db, source, record_id)
                if idempotency_file:
                    _journal_idempotency(idempotency_file, journal, fingerprint, 'pending')
                self._intent(source, None, intended, 'note')
            result = self.sync()
            if self._source_issues(result, source, record_id):
                raise RevisionConflict('note requires projection review')
            record = self._record(record_id)
            if record is None:
                raise RevisionConflict('created note missing from projection')
            if (record.get('source') != source or record.get('source_sha256') != journal['sha256']
                    or path.read_bytes() != intended.encode('utf-8')):
                raise RevisionConflict('created note source readback mismatch')
            self._record_redactions(redacted)
            created_details = dict(journal, redacted=redacted, secrets_redacted=redacted)
            self._write_diagnostics(created_details, result, created=True)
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
        metadata.setdefault('updated_at', now_date)
        metadata.setdefault('created_at', metadata['updated_at'])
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
        record = self._record(metadata['id'])
        if record is None:
            raise RevisionConflict('created task missing from projection')
        if any(record.get(key) != value for key, value in metadata.items()) or record['source_sha256'] != _hash(intended) or path.read_bytes() != intended.encode('utf-8'):
            raise RevisionConflict('created task metadata or source readback mismatch')
        self._record_redactions(redacted)
        record.update(redacted=redacted, secrets_redacted=redacted)
        return self._write_diagnostics(record, result, created=True)

    def _links(self, links, stored=False):
        """Never fetch links. Reject credentials and secrets even with the secret filter off."""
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
        """Pin privacy before journaling. The index may be stale, and excluded trees are off limits."""
        import beyin_v3_projections as projections
        excluded_raw, report = index_exclusions(self.state, self.root)
        excluded = applied_keys(excluded_raw, EXCLUDED_DIRS)
        root_excluded = root_applied_keys(root_keys(report), EXCLUDED_DIRS)
        origins = {}
        refs = () if external_work_reason(event) else event['refs']
        for index, ref in enumerate(refs):
            if (path_excluded(ref, excluded, root_excluded)
                    or projections.unindexed_receipt_note(ref)):
                # Reading this tree was forbidden: a future owner of the path cannot authorize the summary.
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

    def receipt(self, event_id, summary, refs, harness, session=None, links=None, *, write_session=..., evidence=None, reason=None):
        if not isinstance(event_id, str) or not event_id.strip() or not isinstance(summary, str) or not summary.strip():
            raise ValueError('event id and summary required')
        source = 'receipts/' + _hash(event_id) + '.md'
        if evidence == 'none':
            if refs or not isinstance(reason, str) or not reason.strip() or len(reason) > 500 or len(reason.splitlines()) != 1:
                raise ValueError('outside-vault work requires one short reason and no note refs')
            # Earlier releases require existing paths when adopting a receipt: it cites itself.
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
        created = datetime.now(timezone.utc).astimezone()
        event = {'event_id': event_id, 'summary': summary, 'refs': refs, 'harness': harness, 'created_at': created.isoformat()}
        if links:
            event['links'] = links
        _receipt_session(event, session)
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if receipt_forgotten(self.root, _hash(event_id)):
                raise ReceiptConflict('Receipt was explicitly forgotten')
            row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
            if not row and self._path(source).exists():
                # Local state was reset: adopt the on-disk receipt instead of reporting a false conflict.
                try:
                    old = self._receipt_event(source)
                except (ValueError, OSError, RecursionError) as exc:
                    raise ReceiptConflict('receipt source manually changed') from exc
                row = (_json(old),)
                db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (event_id, row[0]))
            if row:
                old = json.loads(row[0])
                same = _receipt_same_summary(old['summary'], summary)
                if not self._path(source).exists():
                    self._links(given_links)  # this writes the file anew, so today's rules count
                elif not same:  # retry a receipt written before the late rules
                    earlier, redacted = self._protect(given, late=False)
                    same = _receipt_same_summary(old['summary'], earlier)
                if not same or old['refs'] != refs or old.get('links', []) != links:
                    raise ReceiptConflict('event id collision')
                event, summary = old, old['summary']
            else:
                self._links(given_links)
            content = render_receipt(event)
            path = self._path(source)
            if path.exists():
                if _receipt_lf(path.read_bytes()) != _receipt_lf(content.encode('utf-8')):
                    raise ReceiptConflict('receipt source manually changed')
            else:
                self._receipt_event(source, expected_summary=summary, raw=content.encode('utf-8'))
                if not row:
                    # Only new refs must be portable. Windows drive-relative paths have an anchor.
                    if (any(Path(ref).anchor for ref in refs)
                            and not (self.journal / (_hash(source) + '.json')).exists()):
                        raise ValueError('receipt ref must be relative to the vault folder, '
                                         'without a drive letter or a leading slash')
                    self._protect_receipt_refs(db, event)
                self._intent(source, None, content, 'receipt', event)
        result = self.sync()
        referenced_ids = {self.source_ids.get(ref) for ref in refs}
        if None in referenced_ids:
            # An unindexed ref can alias a quarantined source: without its owner every conflict counts.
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
        # A failed project lookup passes None. Never fall back to another project’s session.
        log_session = session if write_session is ... else write_session
        if not row and log_session and harness != 'manual':
            with suppress(Exception):  # optional evidence after a durable receipt
                from beyin_v3_writelog import remember_receipt
                remember_receipt(self.store, event, log_session, created.timestamp())
        self._record_redactions(redacted)
        receipt_res = {'id': event_id, 'event_id': event_id, 'status': 'succeeded', 'source': source,
                       'redacted': redacted, 'secrets_redacted': redacted}
        # A replay must not consume candidates staged after the original receipt.
        if not row and event.get('session'):
            with suppress(Exception):
                from beyin_v3_learning import resolve_candidates
                resolved_count = resolve_candidates(self.state, session=event['session'],
                                                    target_status="distilled", sources=refs, vault=self.root)
                if resolved_count:
                    receipt_res['candidates_resolved'] = resolved_count
        receipt_res = self._write_diagnostics(receipt_res, result)
        with suppress(Exception):
            from beyin_v3_usage import record_cited
            record_cited(self.state, event_id, refs, self)
        return receipt_res
