"""Explicit, in-process Markdown synchronization. No services or model calls."""
from __future__ import annotations

import hashlib
from contextlib import ExitStack
import codecs
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import sys
import time
import unicodedata

# Keep adjacent installed modules importable when this file is loaded by path.
_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

from beyin_v3 import (receipt_forgotten, HARNESSES, MAX_RECEIPT_LINKS, RECEIPT_CLIENT_NAME, RECEIPT_CLIENTS, REJECTED_AT, RETIRED_STATUSES, VALID_VISIBILITIES, MemoryStore, ReceiptConflict, RevisionConflict, _fold_privacy_token, _json,
                      _receipt_lf, _receipt_same_summary, inside_nested_checkout,
                      _marker, _path_redirected, _plain_link, _rejected_inference, _rejection_kind, _status_word, agent_sync_warnings, normalize_privacy_metadata, normalize_trust_metadata, rejected_dependents, resolve_supersedes)
from beyin_v3_source_paths import EXCLUDED_DIRS, EXCLUDED_FILES, scan_skips_dir, scan_skips_file, stamped_copy
from beyin_v3_index import applied_keys, dir_key, exclusions as index_exclusions, prune as prune_excluded
from beyin_v3_hygiene import sensitive_excluded, sensitive_source
from beyin_v3_projections import (EXTERNAL_REASON_PREFIX, _receipt_harness, external_work_reason, render, render_receipt, review_health,
                                  is_receipt_view_source, is_receipt_view_conflict, is_actionable_sync_warning,
                                  is_informational_sync_warning,
                                  project_receipts, quarantine_receipt_view_history, archived_receipt_view_aliases,
                                  _receipt_view_contents, receipt_view_rows,
                                  _record_excluded_dirs, _record_unreadable_sources, _stored_names,
                                  LAST_SYNC_WARNINGS_ROW, RECEIPT_VIEW_SOURCES_ROW, UNREADABLE_SOURCES_ROW)
from beyin_v3_preferences import read as read_preferences
from beyin_v3_secret_health import OutsideSecretRefused, record as record_redactions, refusal
from beyin_v3_note_metadata import NoteReplacementRefused, atomic_note, staged_note
from beyin_v3_notes import (NoteConflict, locked as note_locked, _unlinked, _fsync_parent,
                            validate_source_name, refuse_unicode_alias,
                            read as note_read_source, apply as note_apply_edits,
                            decode_utf8, require_utf8_text, require_utf8_values)

_OS_WALK = os.walk


def _check_scan_directory(root, rel_prefix):
    """Recheck from the root down before listing a queued directory."""
    from beyin_v3_record_meta import is_name_surrogate_stat

    path = root
    # The trailing slash gives one check per component plus the root.
    for component in rel_prefix.split('/'):
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or is_name_surrogate_stat(info):
            raise NotADirectoryError(path)
        if component:
            path = os.path.join(path, component)


class _WalkEntry:
    __slots__ = ('name', 'path')

    def __init__(self, name, path):
        self.name = name
        self.path = path


def redact_secrets(text, state, *, preserve_status=False):
    if _MODULE_DIR not in sys.path:
        sys.path.insert(0, _MODULE_DIR)
    from beyin_v3_secrets import redact
    return redact(text, state, preserve_status=preserve_status)


def _hash(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _safe_replace(source, destination):
    """os.replace, retried briefly only for a Windows sharing violation.

    An antivirus scan, the search indexer or an editor can hold the target open for a few
    milliseconds there (WinError 5/32/33): four retries, 225 ms in all. A POSIX
    PermissionError is a real EACCES/EPERM and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230).
    """
    attempts = 5 if os.name == 'nt' else 1
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if (attempt == attempts - 1 or getattr(exc, 'winerror', None) not in (5, 32, 33)
                    or _read_only(destination)):
                raise
            time.sleep(0.015 * (2 ** attempt))


def atomic(path, text, *, prepare_replace=None, before_replace=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.beyin-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(text)
            handle.flush()
            if prepare_replace is not None:
                prepare_replace(Path(name))
            os.fsync(handle.fileno())
        if before_replace is not None:
            before_replace()
        _safe_replace(name, path)
        try:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            # Windows does not expose directory fsync through this API.
            pass
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _yaml_scalar(value):
    """Decode a bounded YAML string; plain list items are never coerced."""
    value = value.strip()
    if value.startswith('"'):
        result = json.loads(value)
        if isinstance(result, str):
            return result
    elif re.fullmatch(r"'(?:[^']|'')*'", value):
        return value[1:-1].replace("''", "'")
    elif (value and value[0] not in '|>&*!#[]{}"\'`@%'
          and not re.match(r'[-?:](?:\s|$)', value)
          and not re.search(r':(?:\s|$)|\s#', value)):
        return value
    raise ValueError('unsupported YAML metadata; use JSON frontmatter')


def _quoted_scalar(value):
    """A quoted scalar ends at its closing quote; only a comment may follow it."""
    match = re.match(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'', value)
    if not match or not re.fullmatch(r'\s+#.*', value[match.end():]):
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    return _yaml_scalar(match[0])


def _plain_scalar(value):
    """A plain scalar ends at an unquoted `#` that follows whitespace or opens the value."""
    scalar = re.split(r'(?:^|\s)#', value, maxsplit=1)[0].rstrip()
    if not scalar:
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    if scalar != value.rstrip():
        # A trailing comment must not change the type: `priority: 2 # high` stays a number.
        try:
            return json.loads(scalar)
        except json.JSONDecodeError:
            pass
    return scalar


def _yaml_sequence(value):
    if not value.endswith(']'):
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    remaining, items = value[1:-1].strip(), []
    while remaining:
        match = re.match(r'''"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,]+''', remaining)
        if not match:
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        item = match[0].strip()
        if item[0] not in '"\'' and any(char in item for char in '[]{}'):
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        items.append(_yaml_scalar(item))
        remaining = remaining[match.end():].strip()
        if remaining:
            if not remaining.startswith(',') or not remaining[1:].strip():
                raise ValueError('unsupported YAML metadata; use JSON frontmatter')
            remaining = remaining[1:].strip()
    return items


def _parse_yaml_value(value):
    if not value.strip():
        return None
    if value[0] in '|>&*!':
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        if value.startswith("'") and value.endswith("'"):
            return value[1:-1].replace("''", "'")
        elif value.startswith('['):
            return _yaml_sequence(value.rstrip())
        elif re.fullmatch(r'\{\{[^{}\n]*\}\}', value.rstrip()):
            # A Templater placeholder is literal text until Obsidian expands it.
            return value.rstrip()
        elif value[0] == '{':
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        elif value[0] in '"\'':
            return _quoted_scalar(value)
        else:
            return _plain_scalar(value)


# Keys that narrow what context may show. Nested under another key they would be
# silently ignored (only top-level metadata reaches the gates), so such a source
# stays excluded with a warning, as before nested mappings were read (#179).
# Exact spelling only: the privacy aliases and case variants of #963 are read at the top
# level. Nested under another key, `private: true` (a GitHub repo, an account) says nothing
# about the note, so a nested mapping reads exactly as in 3.18.0.
GATE_KEYS = ('visibility', 'trust', 'trusted', 'remote_allowed')
COMMA_LIST_KEYS = ('tags', 'aliases')


def _mapping_value(sub_key, value):
    """One `key: value` line of a single-level nested mapping."""
    parsed = _parse_yaml_value(value)
    if isinstance(parsed, dict):
        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
    if _nested_gate(sub_key, parsed):
        raise ValueError(f'nested {sub_key} is not applied; move it to top-level frontmatter')
    return parsed


def _nested_gate(sub_key, value):
    return sub_key in GATE_KEYS or (sub_key in ('status', 'kind') and _marker(value) == 'untrusted')


def _json_nested_gate_key(metadata):
    """The first exact gate key below the top level of JSON frontmatter, or None (#179 for JSON)."""
    stack = [value for value in metadata.values() if isinstance(value, (dict, list))]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for sub_key, value in item.items():
                if _nested_gate(sub_key, value):
                    return sub_key
                if isinstance(value, (dict, list)):
                    stack.append(value)
        else:
            stack.extend(value for value in item if isinstance(value, (dict, list)))
    return None


def _parse_frontmatter(text):
    """Parse source text and normalize privacy frontmatter, returning (metadata, body, warnings, conflict)."""
    if _has_conflict_markers(text):
        raise ValueError('unresolved git conflict markers; resolve the merge before sync')
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].lstrip('\ufeff').strip() != '---':
        return {}, text, [], False
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
    if end is None:
        raise ValueError('unterminated frontmatter')
    header = ''.join(lines[1:end]).strip()
    body = ''.join(lines[end + 1:])
    if header.startswith('{'):
        top_pairs = None
        def _capture_pairs(pairs):
            nonlocal top_pairs
            top_pairs = pairs
            return dict(pairs)
        metadata = json.loads(header, object_pairs_hook=_capture_pairs)
        if not isinstance(metadata, dict):
            raise ValueError('frontmatter must be an object')
        nested = _json_nested_gate_key(metadata)
        if nested is not None:
            raise ValueError(f'nested {nested} is not applied; move it to top-level frontmatter')
        normalized, warnings, conflict = normalize_privacy_metadata(metadata, pairs=top_pairs)
        normalized, trust_warnings = normalize_trust_metadata(normalized, pairs=top_pairs)
        return normalized, body, warnings + trust_warnings, conflict
    metadata = {}
    header_lines = header.splitlines()
    index = 0
    while index < len(header_lines):
        line = header_lines[index]
        index += 1
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        # Python's Unicode-aware word class lets localized Obsidian property
        # names start with a letter while still rejecting digits/punctuation.
        match = re.fullmatch(r'([^\W\d][\w-]*):[ \t]*(.*)', line)
        if not match or match[1] in metadata:
            raise ValueError('unsupported YAML metadata; use JSON frontmatter')
        key, value = match.groups()
        if not value.strip():
            # Obsidian writes empty properties as `key:` and lists as indented `- item` blocks.
            # Single-level nested mapping (e.g. Claude Code auto-memory `metadata:`) writes indented `key: val` lines.
            items, mapping = [], {}
            indent, mode = None, None
            while index < len(header_lines) and header_lines[index].startswith((' ', '\t')):
                cur = header_lines[index]
                if cur.startswith('\t'):
                    raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                if mode is None:
                    list_match = re.fullmatch(r'( +)-[ ]+(.+)', cur)
                    map_match = re.fullmatch(r'( +)([^\W\d][\w-]*):[ \t]*(.*)', cur)
                    if list_match:
                        mode = 'list'
                        indent = list_match[1]
                        items.append(_yaml_scalar(list_match[2]))
                    elif map_match:
                        mode = 'mapping'
                        indent = map_match[1]
                        mapping[map_match[2]] = _mapping_value(map_match[2], map_match[3])
                    else:
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                elif mode == 'list':
                    list_match = re.fullmatch(r'( +)-[ ]+(.+)', cur)
                    if not list_match or list_match[1] != indent:
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                    items.append(_yaml_scalar(list_match[2]))
                elif mode == 'mapping':
                    if not cur.startswith(indent) or cur.startswith(indent + ' ') or cur.startswith(indent + '\t'):
                        # Mismatched, deeper or tabbed indentation is rejected.
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                    map_match = re.fullmatch(r'([^\W\d][\w-]*):[ \t]*(.*)', cur[len(indent):])
                    if not map_match or map_match[1] in mapping:
                        raise ValueError('unsupported YAML metadata; use JSON frontmatter')
                    mapping[map_match[1]] = _mapping_value(*map_match.groups())
                index += 1
            if mode == 'list':
                metadata[key] = items
            elif mode == 'mapping':
                metadata[key] = mapping
            else:
                metadata[key] = None
            continue
        parsed = _parse_yaml_value(value)
        # Obsidian reads an unquoted `tags: a, b` or `aliases: a, b` as a list. Other keys keep
        # their text: `title: Merhaba, dunya` or `project: Acme, Inc` stay one string, and a
        # task update renders the parsed metadata back into the note.
        if key in COMMA_LIST_KEYS and isinstance(parsed, str) and value[:1] not in '"\'' and ',' in parsed:
            items = [part.strip() for part in parsed.split(',') if part.strip()]
            if len(items) > 1:
                parsed = items
        metadata[key] = parsed
    normalized, warnings, conflict = normalize_privacy_metadata(metadata)
    normalized, trust_warnings = normalize_trust_metadata(normalized)
    return normalized, body, warnings + trust_warnings, conflict


def parse(text):
    """Parse source text, rejecting an unresolved Git merge before ingest."""
    metadata, body, _, _ = _parse_frontmatter(text)
    return metadata, body


NOTE_CREATE_RESERVED_ROOTS = frozenset({'tasks', 'receipts', 'daily', 'raw'})
WORKSPACE_CONFIG_MAX_BYTES = 1024 * 1024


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


# iCloud ("Note 2.md") and Google Drive or Windows ("Note (1).md") number the copy instead. A
# person names notes like that too ("Sezon 2.md"), so such a file is indexed as usual and only
# listed, with its sibling and whether the two hold the same bytes.
_NUMBERED_COPY = re.compile(r'(.+?)(?: (?:[2-9]|[1-9][0-9])| \((?:[1-9]|[1-9][0-9])\))\.md', re.IGNORECASE)


def numbered_copy_of(name, siblings):
    """The sibling this file may be a numbered copy of, or None. `siblings` maps casefolded names
    in the same directory to their spelling, so a case-insensitive volume finds it too."""
    match = _NUMBERED_COPY.fullmatch(name)
    return siblings.get((match[1] + '.md').casefold()) if match else None


# Warm syncs skip reading a source whose bytes were already indexed (#233). The signature is
# size, mtime, ctime and file id: on POSIX ctime moves with every content or utime change, on
# Windows st_ctime is the creation time and st_ino the file index, so an atomic save (a new
# file) changes both. FAT and exFAT have no change time (st_ctime follows mtime there) and
# FAT keeps 2 s timestamps, HFS+ and some cloud drives 1 s: a second write in the same tick
# can leave the whole signature as it was. So, as in git's racy-clean rule, a signature is trusted
# only for bytes read RACY_WINDOW_NS after the source last changed, and that is established
# twice: by the file's own timestamps against this machine's clock, and by a second read of
# the same signature RACY_WINDOW_NS after it was first seen. The second proof compares this
# clock only with itself, so it also holds where another clock stamps the files (a file
# server, a VM shared folder) and runs behind this one.
SIGNATURE_SCHEMA = 'source-signatures/4'
RACY_WINDOW_NS = 2_000_000_000


def _stat_signature(st):
    # File ids can exceed SQLite's 64-bit INTEGER (ReFS); they are stored as text.
    return (st.st_size, st.st_mtime_ns, st.st_ctime_ns, str(st.st_ino))


def _signature_epoch():
    """Identify the code that turns bytes into a record; an install, update or rollback rewrites it."""
    parts = [SIGNATURE_SCHEMA]
    for module in (__file__, sys.modules[MemoryStore.__module__].__file__):
        st = os.stat(module)
        parts.append(f'{st.st_size}:{st.st_mtime_ns}:{st.st_ino}')
    return '|'.join(parts)


_UNSET = object()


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
    """

    COLUMNS = 'source, id, size, mtime_ns, ctime_ns, ino, payload_sha256, seen_ns'

    def __init__(self, db, sources, payloads=None, full=False, trust_gen=False, stored_epoch=_UNSET):
        self.db, self.sources, self.payloads = db, sources, payloads
        self.trust_gen = bool(trust_gen and payloads is None)
        self.started = time.time_ns()
        self.rows, self.kept, self.pending = {}, {}, {}
        self.full = full
        try:
            epoch = _signature_epoch()
        except (OSError, AttributeError, KeyError, TypeError):
            epoch = None
        self.epoch = epoch
        self.enabled = epoch is not None
        self.all_settled = False
        if stored_epoch is _UNSET:
            row = db.execute("SELECT value FROM metadata WHERE key='source_signature_epoch'").fetchone()
            stored_val = row[0] if row is not None else None
        else:
            stored_val = stored_epoch
        if epoch is not None and stored_val is not None and stored_val == epoch:
            try:
                self.rows = {row[0]: tuple(row[1:]) for row in db.execute(f'SELECT {self.COLUMNS} FROM source_signatures')}
                return
            except sqlite3.OperationalError:
                pass
        # New or unknown code, or no table yet: no stored signature is trusted.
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
        id = row[0]
        if self.sources.get(id) != relative:
            return None
        if not self.trust_gen:
            payload = self.payloads.get(id) if self.payloads is not None else None
            if payload is None or _hash(payload) != row[5]:
                return None
        self.kept[relative] = row
        return id

    def read(self, relative, st, id):
        """Note a source that was just read into a record; `st` was taken before its bytes."""
        if not self.enabled:
            return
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
        if not self.pending and len(self.kept) == len(self.rows):
            self.all_settled = bool(self.enabled and len(self.kept) > 0)
            return
        rows = dict(self.kept)
        all_pending_settled = True
        for source, (id, signature, seen, settled) in self.pending.items():
            if id in indexed:
                if not settled:
                    all_pending_settled = False
                rows[source] = (id, *signature, _hash(indexed[id]) if settled else '', seen)
            else:
                all_pending_settled = False
        self.all_settled = bool(self.enabled and all_pending_settled and len(rows) > 0)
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


class SyncEngine:
    # What the last scan skipped on the user's word; None while no index.json exists.
    index_exclusions = None
    # Folded names that scan took out of the index; None until a scan has run on this engine.
    excluded_dir_keys = None
    # Sources that scan could not read or parse, so it indexed no record and no visibility for
    # them; None until a scan has run on this engine.
    unreadable_sources = None
    unreadable_dirs = ()
    # None: the secret_filter preference decides at each write (base). A CLI write run outside
    # the vault sets 'mask' or 'refuse' from one preference snapshot for that invocation; 'refuse'
    # runs the same detector on the same text and raises instead of masking (PREFERENCES.md).
    secret_policy = None
    _source_ids = None
    # Bound the IN (...) check against record_meta when deciding whether supersedes_cache_gen
    # can be fast-forwarded without recomputing supersedes over the full index.
    SUPERSEDES_FAST_FORWARD_LIMIT = 1000

    @property
    def source_ids(self):
        if self._source_ids is None:
            with self.store._connect() as db:
                self._source_ids = {row[0]: row[1] for row in db.execute('SELECT source, id FROM markdown_sources')}
        return self._source_ids

    @source_ids.setter
    def source_ids(self, value):
        self._source_ids = value

    def projection_helpers(self):
        return _hash, atomic, render

    def __init__(self, vault_root, state_dir):
        self.store = MemoryStore(state_dir, vault_root)
        self.root = self.store.vault_root
        self.state = self.store.state_dir
        self.journal = self.state / 'markdown-journal'
        self.journal.mkdir(exist_ok=True, mode=0o700)
        # (source, sha256 before, sha256 written, refresh) of each source this engine replaced, in order;
        # refresh is True for a homepage refresh write, not the write the caller asked for (#771 item 4).
        self.writes = None  # enabled only for the lifetime of an attributed CLI command
        with self.store._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS markdown_sources(id TEXT PRIMARY KEY, source TEXT NOT NULL)')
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
        return read_preferences(self.root)['secret_filter'] if self.secret_policy is None else True

    def _refuse_or(self, original, protected, count):
        if self.secret_policy != 'refuse':
            return protected, count
        if count:
            raise OutsideSecretRefused(refusal('the text being written'))
        return original, 0

    def _protect(self, text):
        if not self._screens():
            return text, 0
        return self._refuse_or(text, *redact_secrets(text, self.state, preserve_status=True))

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

        if 'facts' in protected and isinstance(protected['facts'], dict):
            def _walk_facts(facts_dict):
                nonlocal total_redacted
                result = {}

                def _redact_scalar(value, key):
                    redacted, count = redact_secrets(value, self.state)
                    if count > 0:
                        return redacted, count
                    _, fallback = redact_secrets(f'{key}: {json.dumps(value, ensure_ascii=False)}', self.state)
                    if fallback > 0:
                        return '[REDACTED]', fallback
                    return value, 0

                for k, v in facts_dict.items():
                    if isinstance(v, str):
                        result[k], count = _redact_scalar(v, k)
                        total_redacted += count
                    elif isinstance(v, dict):
                        result[k] = _walk_facts(v)
                    elif isinstance(v, list):
                        new_list = []
                        for item in v:
                            if isinstance(item, str):
                                item_redacted, count = _redact_scalar(item, k)
                                new_list.append(item_redacted)
                                total_redacted += count
                            elif isinstance(item, dict):
                                new_list.append(_walk_facts(item))
                            elif isinstance(item, list):
                                new_list.append(_walk_facts({k: item})[k])
                            else:
                                new_list.append(item)
                        result[k] = new_list
                    else:
                        result[k] = v
                return result

            protected['facts'] = _walk_facts(protected['facts'])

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
        from beyin_v3_projections import is_receipt_view_conflict
        return [item for item in result.get('conflicts', [])
                if not (item.get('kind') == 'receipt_divergence' and item.get('source') != source)
                and not (source is not None and item.get('id') is not None and item['id'] not in record_ids)
                and not is_receipt_view_conflict(item)]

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
        if not isinstance(relative, str) or Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('relative source required')
        path = self.root / relative
        if not path.is_relative_to(self.root):
            raise ValueError('source outside vault')
        cursor, boundary = str(path), str(self.root.parent)
        while cursor != boundary:
            if _path_redirected(cursor):
                # Preserve the original outside-vault vs symlink rejection reason.
                checked = self._path(relative, existing=True)
                return checked, checked.resolve()
            cursor = os.path.dirname(cursor)
        # Without symlinks or traversal, joining a resolved root is its realpath.
        if not path.is_file():
            raise ValueError('source missing')
        return path, path

    @staticmethod
    def _source_identity(path):
        """One file under another spelling (case-insensitive volume) is one source."""
        try:
            stat = path.stat()
        except (OSError, ValueError):
            stat = None
        if stat is not None and stat.st_ino:
            return stat.st_dev, stat.st_ino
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
        return {'strict_issue_count': len(strict_issues), 'strict_issues': strict_issues[:20],
                'legacy_done_count': len(legacy_done), 'legacy_done': legacy_done[:20],
                'truncated': len(strict_issues) > 20 or len(legacy_done) > 20}

    def validity_health(self):
        """Report `validity: rejected` that has no effect because the record is not an inference or preference,
        and, for review only, current notes that link to a rejected inference or preference."""
        with self.store._connect() as db:
            records = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records ORDER BY id')]
        ignored = [{'id': record.get('id'), 'source': record.get('source'), 'kind': record.get('kind')}
                   for record in records
                   if record.get('validity') == 'rejected' and not _rejection_kind(record)]
        dependents, ambiguous = rejected_dependents(records)
        return {'ignored_rejection_count': len(ignored), 'ignored_rejections': ignored[:20],
                'rejected_dependent_count': len(dependents), 'rejected_dependents': dependents[:20],
                'ambiguous_rejected_link_count': len(ambiguous), 'ambiguous_rejected_links': ambiguous[:20],
                'truncated': len(ignored) > 20 or len(dependents) > 20 or len(ambiguous) > 20}

    def review_health(self, today=None, source_verified=False):
        return review_health(self.store, today, source_verified)

    def supersedes_health(self):
        """Report supersedes values that retire nothing: unresolved, ambiguous, the note itself or a cycle."""
        with self.store._connect() as db:
            records = [json.loads(row[0]) for row in db.execute('SELECT payload FROM records ORDER BY id')]
        dead = resolve_supersedes(records)[1]
        return {'dead_count': len(dead), 'dead': dead[:20], 'truncated': len(dead) > 20}

    def _walk_vault(self, sensitive_excluded, excluded, onerror):
        """Iterative os.scandir walk yielding (directory, rel_prefix, file_entries).

        Avoids pathlib allocation overhead while preserving nested-.git, cloud-reparse,
        onerror (#1367), and os.walk directory-symlink semantics. Falls back to os.walk
        when os.walk has been monkeypatched (e.g. by tests).
        """
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        from beyin_v3_record_meta import is_name_surrogate_stat

        if os.walk is not _OS_WALK:
            root_path = self.root
            for directory, dirs, files in os.walk(root_path, followlinks=False, onerror=onerror):
                dir_path = Path(directory)
                if dir_path != root_path and ('.git' in dirs or '.git' in files):
                    dirs.clear()
                    continue
                kept_dirs = []
                for d in sorted(dirs):
                    if scan_skips_dir(d, sensitive_excluded):
                        continue
                    try:
                        dst = os.lstat(os.path.join(directory, d))
                    except OSError as exc:
                        onerror(exc, os.path.join(directory, d))
                        continue
                    if stat.S_ISLNK(dst.st_mode) or is_name_surrogate_stat(dst):
                        continue
                    kept_dirs.append(d)
                dirs[:] = kept_dirs
                if excluded and dirs:
                    dirs[:] = prune_excluded(root_path, directory, dirs, excluded, self.index_exclusions)
                rel_prefix = '' if dir_path == root_path else dir_path.relative_to(root_path).as_posix() + '/'
                file_entries = []
                for name in sorted(files):
                    full = os.path.join(directory, name)
                    try:
                        est = os.lstat(full)
                    except OSError as exc:
                        if not scan_skips_file(name) or not scan_skips_dir(name, sensitive_excluded):
                            onerror(exc, full)
                        continue
                    file_entries.append((name, _WalkEntry(name, full), est))
                yield directory, rel_prefix, file_entries
            return

        _s_ifmt = 0o170000
        _s_ifdir = stat.S_IFDIR
        _s_iflnk = stat.S_IFLNK
        root_str = str(self.root)
        stack = [(root_str, '')]
        while stack:
            directory, rel_prefix = stack.pop()
            try:
                _check_scan_directory(root_str, rel_prefix)
            except OSError as exc:
                onerror(exc, directory)
                continue
            try:
                with os.scandir(directory) as listing:
                    entries = list(listing)
            except OSError as exc:
                exc.filename = directory
                onerror(exc)
                continue
            if directory != root_str and any(e.name == '.git' for e in entries):
                continue
            sub_dirs = []
            file_entries = []
            for entry in entries:
                name = entry.name
                try:
                    est = entry.stat(follow_symlinks=False)
                except OSError as exc:
                    # An unclassified entry may hide a whole subtree, even without a .md suffix.
                    if not scan_skips_file(name) or not scan_skips_dir(name, sensitive_excluded):
                        onerror(exc, entry.path)
                    continue
                mode = est.st_mode & _s_ifmt
                if mode == _s_ifdir:
                    if not scan_skips_dir(name, sensitive_excluded) and not is_name_surrogate_stat(est):
                        sub_dirs.append(name)
                elif mode == _s_iflnk:
                    # Match os.walk(followlinks=False): symlinks to directories are skipped silently;
                    # broken symlinks and file symlinks reach file_entries and report rejection.
                    try:
                        if entry.is_dir():
                            continue
                    except OSError:
                        pass
                    file_entries.append((name, entry, est))
                else:
                    file_entries.append((name, entry, est))
            sub_dirs.sort()
            if excluded and sub_dirs:
                # Pruned here, so an excluded tree is never listed, read or hashed.
                sub_dirs = prune_excluded(self.root, directory, sub_dirs, excluded, self.index_exclusions)
            for d in reversed(sub_dirs):
                stack.append((os.path.join(directory, d), rel_prefix + d + '/'))
            file_entries.sort(key=lambda item: item[0])
            yield directory, rel_prefix, file_entries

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
        self.skipped_generated_sigs = {}
        view_paths_folded = {unicodedata.normalize('NFC', p).casefold() for p in view_paths}
        view_basenames_folded = {p.rsplit('/', 1)[-1].casefold() for p in view_paths}
        view_identities = set(alias_identities)
        hardlink_view_identities = set(alias_identities)
        for relative in view_paths:
            try:
                _, resolved = self._scan_path(relative)
                ident = self._source_identity(resolved)
                view_identities.add(ident)
                try:
                    if os.stat(resolved).st_nlink > 1:
                        hardlink_view_identities.add(ident)
                except OSError:
                    hardlink_view_identities.add(ident)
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
        # os.scandir/os.walk passes over a directory it cannot list; sync decides what that means (#1367).
        unreadable_dirs = self.unreadable_dirs = []

        def unlisted(error, entry_path=None):
            try:
                relative = Path(entry_path or error.filename).relative_to(self.root).as_posix()
            except (TypeError, ValueError):
                return
            unreadable_dirs.append(('' if relative == '.' else relative, type(error).__name__, entry_path is not None))

        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        from beyin_v3_record_meta import has_any_reparse_attr
        _s_ifmt = 0o170000
        _s_ifreg = stat.S_IFREG
        root_str = str(self.root)
        root_redirected = _path_redirected(root_str)
        cache_fast = cache is not None and not cache.full and cache.trust_gen
        cache_rows = cache.rows if cache_fast else None
        cache_sources = cache.sources if cache_fast else None
        cache_kept = cache.kept if cache_fast else None
        is_nt = os.name == 'nt'

        for directory, rel_prefix, file_entries in self._walk_vault(sensitive_excluded, excluded, onerror=unlisted):
            siblings = None
            for name, entry, est in file_entries:
                if scan_skips_file(name):
                    continue
                folded_name = name.lower() if name.isascii() else name.casefold()
                relative = rel_prefix + name
                if ('(' in name or 'conflict' in folded_name) and stamped_copy(name):
                    warnings.append({'source': relative, 'reason': 'file sync conflict copy; compare it with the original, '
                                                                   'keep the right side and delete the other'})
                    continue
                if len(name) > 5 and ' ' in name and name[-4] in '0123456789)' and _NUMBERED_COPY.fullmatch(name):
                    if siblings is None:
                        siblings = {n.casefold(): n for n, _, _ in file_entries}
                    original = numbered_copy_of(name, siblings)
                    if original is not None:
                        self.copy_candidates.append(self._copy_candidate(Path(directory), name, original))
                        warnings.append({'source': relative, 'reason': 'possible file sync copy; compare it with the original, '
                                                                       'keep the right side and delete the other'})
                try:
                    # Path proof first: redirected or non-regular entries use _scan_path so rejection reasons stay exact.
                    if (
                        root_redirected
                        or (est.st_mode & _s_ifmt) != _s_ifreg
                        or has_any_reparse_attr(est)
                    ):
                        path, resolved = self._scan_path(relative)
                        st = os.stat(resolved)
                    else:
                        path = resolved = None
                        st = os.stat(entry.path, follow_symlinks=False) if (is_nt and est.st_ino == 0) else est
                    if relative in view_paths:
                        continue
                    if hardlink_view_identities or (
                        view_basenames_folded and folded_name in view_basenames_folded
                        and unicodedata.normalize('NFC', relative).casefold() in view_paths_folded
                    ):
                        if resolved is None:
                            path = resolved = Path(entry.path)
                        if self._source_identity(resolved) in view_identities:
                            view_paths.add(relative)  # retain proven aliases for historical cleanup
                            continue
                    if cache_fast:
                        row = cache_rows.get(relative)
                        if (
                            row is not None
                            and row[5]
                            and row[1:5] == _stat_signature(st)
                            and cache_sources.get(row[0]) == relative
                        ):
                            id = row[0]
                            cache_kept[relative] = row
                            if id in records:
                                duplicate.add(id)
                            source_ids[relative] = id
                            records[id] = None
                            continue
                    elif cache is not None:
                        id = cache.lookup(relative, st)
                        if id is not None:
                            # Not decoded: sync leaves an unchanged indexed record as it is.
                            if id in records:
                                duplicate.add(id)
                            source_ids[relative] = id
                            records[id] = None
                            continue
                    if path is None:
                        path = resolved = Path(entry.path)
                    raw = path.read_bytes()
                    text = decode_utf8(raw)  # Names CESU-8 and lone surrogates in the warning.
                    if _has_conflict_markers(text):
                        raise ValueError('unresolved git conflict markers; resolve the merge before sync')
                    metadata, body, privacy_warnings, _ = _parse_frontmatter(text)
                    if metadata.get('kind') == 'task' and body.lstrip().startswith('---'):
                        raise ValueError('task has embedded frontmatter; reconcile metadata and body explicitly')
                    if metadata.get('kind') == 'receipt' or metadata.get('generated') is True:
                        if (metadata.get('generated') is True and metadata.get('kind') == 'receipt-index' and
                                is_receipt_view_source(relative, proven=True)):
                            view_paths.add(relative)
                            view_paths_folded.add(unicodedata.normalize('NFC', relative).casefold())
                            view_basenames_folded.add(folded_name)
                            self.discovered_receipt_views[relative] = _hash(raw)
                        elif (cache is not None
                              and max(st.st_mtime_ns, st.st_ctime_ns) < cache.started - RACY_WINDOW_NS):
                            self.skipped_generated_sigs[relative] = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, str(st.st_ino))
                        continue
                    record = dict(metadata, source=relative, text=body)
                    record.setdefault('id', 'md-' + _hash(relative)[:24])
                    record.setdefault('kind', 'note')
                    record = self.store._validate(record, _resolved_source=resolved)
                    if record['source_sha256'] != _hash(raw):
                        raise ValueError('source changed while scanning')
                    for reason in privacy_warnings:
                        warnings.append({'source': relative, 'kind': 'privacy_frontmatter', 'reason': reason})
                    if record['id'] in records:
                        duplicate.add(record['id'])
                    source_ids[relative] = record['id']
                    records[record['id']] = record
                    if cache is not None and not privacy_warnings:
                        cache.read(relative, st, record['id'])
                except (ValueError, OSError, UnicodeError) as exc:
                    warnings.append({'source': relative, 'reason': str(exc)})
                    unreadable.add(relative)
        self.source_ids = source_ids
        for id in sorted(duplicate):
            records.pop(id, None)
            conflicts.append({'id': id, 'reason': 'duplicate source id; all copies quarantined'})
        return records, warnings, conflicts

    def _fast_unchanged_scan(self, db, cur_igen, view_paths, sync_meta=None):
        """Fast unchanged-vault verification over settled source_signatures without pathlib allocations.

        Verifies every non-excluded Markdown file on disk against its settled (size, mtime_ns,
        ctime_ns, ino) signature via os.scandir. Returns verified indexed count when nothing
        changed, or None to fall back to the full _scan path.
        """
        if os.walk is not _OS_WALK:
            return None
        try:
            epoch = _signature_epoch()
        except (OSError, AttributeError, KeyError, TypeError):
            return None
        if epoch is None:
            return None
        meta = sync_meta if sync_meta is not None else dict(db.execute(
            "SELECT key, value FROM metadata WHERE key IN ('source_signature_epoch', 'scan_clean_sig', 'scan_skipped_sigs')"
        ))
        if meta.get('source_signature_epoch') != epoch:
            return None
        raw_clean = meta.get('scan_clean_sig')
        prefix = f'{cur_igen}|{epoch}|'
        if not raw_clean or not raw_clean.startswith(prefix):
            return None
        total_sources = db.execute('SELECT COUNT(*) FROM markdown_sources').fetchone()[0]
        if total_sources <= 0 or raw_clean != f'{prefix}{total_sources}':
            return None
        skipped_sigs = {}
        raw_skipped = meta.get('scan_skipped_sigs')
        if raw_skipped:
            try:
                skipped_sigs = {k: tuple(v) for k, v in json.loads(raw_skipped).items()}
            except (ValueError, TypeError):
                return None
        root_str = str(self.root)
        if _path_redirected(root_str):
            return None
        for relative in view_paths:
            try:
                _, resolved = self._scan_path(relative)
                if os.stat(resolved).st_nlink > 1:
                    return None
            except (ValueError, OSError):
                continue
        excluded, idx_exclusions = index_exclusions(self.state, self.root)
        excluded_keys = applied_keys(excluded, EXCLUDED_DIRS)
        try:
            settled_sigs = {
                r[0]: (r[1], r[2], r[3], str(r[4]))
                for r in db.execute(
                    "SELECT source, size, mtime_ns, ctime_ns, ino FROM source_signatures WHERE payload_sha256 != ''"
                )
            }
        except (sqlite3.OperationalError, ValueError):
            return None
        if len(settled_sigs) != total_sources:
            return None
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        from beyin_v3_record_meta import has_any_reparse_attr, is_name_surrogate_stat
        _s_ifmt = 0o170000
        _s_ifdir = stat.S_IFDIR
        _s_iflnk = stat.S_IFLNK
        _s_ifreg = stat.S_IFREG
        is_nt = os.name == 'nt'
        get_sig = settled_sigs.get
        get_skip = skipped_sigs.get if skipped_sigs else None
        seen = 0
        stack = [(root_str, '')]
        while stack:
            directory, rel_prefix = stack.pop()
            try:
                _check_scan_directory(root_str, rel_prefix)
                with os.scandir(directory) as listing:
                    entries = list(listing)
            except OSError:
                return None
            if directory != root_str and any(e.name == '.git' for e in entries):
                continue
            sub_dirs = []
            for entry in entries:
                name = entry.name
                try:
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    return None
                mode = est.st_mode & _s_ifmt
                if mode == _s_ifdir:
                    if not scan_skips_dir(name, sensitive_excluded) and not is_name_surrogate_stat(est):
                        sub_dirs.append(name)
                    continue
                if mode == _s_iflnk:
                    try:
                        if entry.is_dir():
                            continue
                    except OSError:
                        pass
                if scan_skips_file(name):
                    continue
                if mode != _s_ifreg or has_any_reparse_attr(est):
                    return None
                rel = rel_prefix + name
                if view_paths and rel in view_paths:
                    continue
                try:
                    st_for_sig = os.stat(entry.path, follow_symlinks=False) if (is_nt and est.st_ino == 0) else est
                except OSError:
                    return None
                cur_sig = _stat_signature(st_for_sig)
                sig = get_sig(rel)
                if sig is not None and sig == cur_sig:
                    seen += 1
                    continue
                if get_skip is not None:
                    ssig = get_skip(rel)
                    if ssig is not None and ssig == cur_sig:
                        continue
                return None
            if sub_dirs:
                if excluded_keys:
                    sub_dirs.sort()
                    sub_dirs = prune_excluded(self.root, directory, sub_dirs, excluded_keys, idx_exclusions)
                for d in reversed(sub_dirs):
                    stack.append((os.path.join(directory, d), rel_prefix + d + '/'))
        if seen != total_sources:
            return None
        self.index_exclusions = idx_exclusions
        self.excluded_dir_keys = excluded_keys
        self.copy_candidates = []
        self.unreadable_sources = set()
        self.unreadable_dirs = ()
        self.discovered_receipt_views = {}
        self.receipt_view_sources = set(view_paths)
        self._source_ids = None
        self._has_projections = False
        return total_sources

    def _copy_candidate(self, directory, name, original):
        """A numbered file beside its possible original, for the report; reads both only here."""
        candidate = {'source': (directory / name).relative_to(self.root).as_posix(),
                     'original': (directory / original).relative_to(self.root).as_posix()}
        try:
            # Reporting must obey the same source boundary as indexing. In particular,
            # never follow an external sibling symlink merely to compare its contents.
            copy_path, _ = self._scan_path(candidate['source'])
            original_path, _ = self._scan_path(candidate['original'])
            candidate['same_content'] = copy_path.read_bytes() == original_path.read_bytes()
        except (OSError, ValueError):
            candidate['same_content'] = None
        return candidate

    def _recover(self, db, note_locks=None):
        completed, conflicts = [], []
        for entry in sorted(self.journal.glob('*.json')):
            try:
                intent = json.loads(entry.read_text(encoding='utf-8'))
                if intent.get('kind') == 'receipt':
                    if receipt_forgotten(self.root, _hash(intent['event']['event_id'])):
                        completed.append(entry)
                        continue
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
                        # Preserve its private journal for inspection outside the replay glob.
                        from uuid import uuid4
                        saved = entry.with_suffix('.' + uuid4().hex + '.diverged')
                        entry.rename(saved)
                        conflicts.append({'source': intent['source'], 'journal': saved.name,
                                          'reason': 'recovery conflict; manual edit preserved; review the diverged journal'})
                        continue
                    if note_locks is not None:
                        # Reserve replayed notes until commit AND journal cleanup.
                        note_locks.enter_context(guard.pop_all())
                if intent['kind'] == 'receipt':
                    event = intent['event']
                    for ref in event['refs']:
                        self.store._source(ref)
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
        return completed, conflicts

    def _receipt_event(self, relative, expected_summary=None, *, raw=None):
        """Rebuild a receipts row from its immutable source; ValueError when the file is not a valid receipt."""
        path = self._path(relative, existing=raw is None)
        # Forgetting can validate the originally captured bytes after an interrupted rename.
        text = (path.read_bytes() if raw is None else raw).decode('utf-8')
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
        # Refs were validated when the receipt was written; a later rename must not block recovery.
        if not isinstance(refs, list) or not refs or any(
                not isinstance(ref, str) or not ref or Path(ref).is_absolute() or '..' in Path(ref).parts for ref in refs):
            raise ValueError('missing or invalid refs')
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
            self._links(links)  # Synced/restored receipts obey the same unconditional secret gate.
            event['links'] = links
        created_at, session = metadata.get('created_at'), metadata.get('session')
        if created_at is not None:
            # The stamp stays as written (UTC); projections name daily/v3 by its local day (#149).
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
        try:
            receipts_dir = self._path('receipts')
            if not receipts_dir.is_dir():
                return [], []
            # Every new source, local or synced from another device, is a new directory entry and
            # changes this signature; a fresh state has none stored. Warm syncs stop at one stat,
            # while --full rescans every file even when an in-place change left the directory mtime intact.
            dir_stat = receipts_dir.stat()
            signature = f'{dir_stat.st_dev}:{dir_stat.st_ino}:{dir_stat.st_mtime_ns}'
            if not full and db.execute("SELECT 1 FROM metadata WHERE key='receipt_scan_signature' AND value=?", (signature,)).fetchone():
                return [], []
            entries = []
            with os.scandir(receipts_dir) as listing:
                for entry in listing:
                    try:
                        est = entry.stat(follow_symlinks=False)
                    except OSError:
                        est = None
                    entries.append((entry.name, entry.path, est))
            entries.sort(key=lambda item: item[0])
        except (ValueError, OSError) as exc:
            return [{'source': 'receipts', 'reason': str(exc)}], []
        warnings, conflicts = [], []
        known_ids = {_hash(row[0]) + '.md': row[0] for row in db.execute('SELECT id FROM receipts')}
        known_payloads = None
        forgotten = set()
        for name, _entry_path, _est in entries:
            marker = re.fullmatch(r'([0-9a-f]{64})\.forgotten', name)
            if not marker:
                continue
            digest = marker.group(1)
            try:
                if receipt_forgotten(self.root, digest):
                    forgotten.add(digest)
            except (ValueError, OSError):
                warnings.append({'source': 'receipts/' + name, 'reason': 'invalid receipt deletion marker'})
        for filename, event_id in list(known_ids.items()):
            if filename[:-3] in forgotten:
                # As on the forgetting device: zero the row's bytes rather than leave free space.
                db.execute('PRAGMA secure_delete=ON')
                db.execute('DELETE FROM receipts WHERE id=?', (event_id,))
                del known_ids[filename]
        # Per-file settled signature cache (with inode) so a cleared receipt_scan_signature does not
        # re-read every unchanged historical receipt while --full still re-verifies all files.
        reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        sig_table_exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_file_sigs'").fetchone() is not None
        file_sigs = (
            {
                r[0]: r[1:]
                for r in db.execute('SELECT name, size, mtime_ns, ctime_ns, ino, seen_ns, settled FROM receipt_file_sigs')
            }
            if sig_table_exists
            else {}
        )
        now_ns = time.time_ns()
        kept_sigs = {}
        changed_sigs = []
        for name, entry_path, est in entries:
            if not re.fullmatch(r'[0-9a-f]{64}\.md', name):
                # receipt() writes only <hash>.md; that name with anything more is a sync service's
                # copy of an append-only receipt, never indexed, always shown. Other names were
                # never written by receipt().
                if re.fullmatch(r'[0-9a-f]{64}.+\.md', name, re.IGNORECASE):
                    warnings.append({'source': 'receipts/' + name, 'reason': 'file sync copy of a receipt; '
                                     'receipts are append-only, compare it with the original and delete the copy'})
                continue
            if name[:-3] in forgotten:
                continue
            redirected = (
                est is None
                or stat.S_ISLNK(est.st_mode)
                or bool(getattr(est, 'st_reparse_tag', 0))
                or bool(reparse and (getattr(est, 'st_file_attributes', 0) & reparse))
            )
            sig_st = None
            if not redirected and stat.S_ISREG(est.st_mode):
                if est.st_ino == 0 and os.name == 'nt':
                    try:
                        sig_st = os.stat(entry_path, follow_symlinks=False)
                    except OSError:
                        sig_st = None
                else:
                    sig_st = est
            if not full and name in known_ids and sig_st is not None:
                prev_sig = file_sigs.get(name)
                if prev_sig is not None and prev_sig[5] == 1 and prev_sig[:4] == (sig_st.st_size, sig_st.st_mtime_ns, sig_st.st_ctime_ns, str(sig_st.st_ino)):
                    kept_sigs[name] = prev_sig
                    continue
            rel = 'receipts/' + name
            try:
                if known_payloads is None:
                    known_payloads = {_hash(row[0]) + '.md': json.loads(row[1]) for row in db.execute('SELECT id, payload FROM receipts')}
                event = self._receipt_event(rel, known_payloads.get(name, {}).get('summary'))
                if name in known_payloads:
                    # Indexed receipts stay authoritative, but a source that no longer matches them means
                    # another device wrote the same event_id and a merge kept its file (#205).
                    old = known_payloads[name]
                    if (_receipt_lf(old['summary']), old['refs'], old.get('links')) != (_receipt_lf(event['summary']), event['refs'], event.get('links')):
                        conflicts.append({'source': rel, 'kind': 'receipt_divergence',
                                          'reason': 'receipt source differs from indexed receipt; event_id reused on another device'})
                        continue
                else:
                    db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (event['event_id'], _json(event)))
                    known_ids[name] = event['event_id']
                if sig_st is not None:
                    prev_sig = file_sigs.get(name)
                    sig_tuple = (sig_st.st_size, sig_st.st_mtime_ns, sig_st.st_ctime_ns, str(sig_st.st_ino))
                    seen_ns = prev_sig[4] if (prev_sig is not None and prev_sig[:4] == sig_tuple and prev_sig[4] <= now_ns) else now_ns
                    settled = 1 if (seen_ns <= now_ns - RACY_WINDOW_NS and max(sig_st.st_mtime_ns, sig_st.st_ctime_ns) < now_ns - RACY_WINDOW_NS) else 0
                    new_row = (*sig_tuple, seen_ns, settled)
                    kept_sigs[name] = new_row
                    if prev_sig != new_row:
                        changed_sigs.append((name, *new_row))
            except (ValueError, OSError, UnicodeError) as exc:
                warnings.append({'source': rel, 'reason': str(exc)})
        stale_sigs = [n for n in file_sigs if n not in kept_sigs]
        if changed_sigs or stale_sigs:
            if not sig_table_exists:
                db.execute('CREATE TABLE IF NOT EXISTS receipt_file_sigs(name TEXT PRIMARY KEY, size INTEGER NOT NULL, '
                           'mtime_ns INTEGER NOT NULL, ctime_ns INTEGER NOT NULL, ino TEXT NOT NULL, '
                           'seen_ns INTEGER NOT NULL, settled INTEGER NOT NULL)')
            if stale_sigs:
                db.executemany('DELETE FROM receipt_file_sigs WHERE name=?', [(n,) for n in stale_sigs])
            if changed_sigs:
                db.executemany('INSERT OR REPLACE INTO receipt_file_sigs VALUES (?,?,?,?,?,?,?)', changed_sigs)
        # Rescan while a source is invalid, and while an entry added in the same timestamp tick
        # (up to 2 s on FAT, 1 s on HFS+) could still hide behind an unchanged mtime.
        if not warnings and time.time_ns() - dir_stat.st_mtime_ns > 2_000_000_000:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('receipt_scan_signature',?)", (signature,))
        return warnings, conflicts

    def sync(self, full=False, recover_views=False, *, index_only=False):
        """Refresh the state index. Full scans ignore cached signatures.

        An index-only scan leaves journal replay and vault writes to an explicit sync.
        """
        with ExitStack() as note_locks:
            result = self._sync(full, recover_views, note_locks, index_only)
        if not index_only and not getattr(self, '_homepage_busy', False) and getattr(self, '_has_projections', True):
            self._refresh_homepages(result)
        return result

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
            except (OSError, ValueError, NoteConflict, sqlite3.Error) as exc:
                # Source writes have already succeeded; refresh issues must not undo that result.
                outcome = {'updated': 0, 'conflicts': [], 'warnings': [{'reason': str(exc)}]}
            if outcome['updated'] or outcome['conflicts'] or outcome['warnings']:
                result['workspace_homepages'] = outcome
                if outcome['conflicts'] or outcome['warnings']:
                    if result.get('status') == 'succeeded':
                        result['status'] = 'degraded'
        finally:
            self._homepage_busy = self._refreshing = False

    def _sync(self, full, recover_views, note_locks, index_only=False):
        # Serialize recovery, source scan and projection across local processes.
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        from beyin_v3_record_meta import (
            ensure_record_meta, ensure_records_triggers, get_index_gen,
            has_homepage_projections, record_meta_ready, resolve_supersedes_cached,
            update_record_meta_incremental,
        )
        with self.store._connect() as db:
            # Install triggers BEFORE BEGIN IMMEDIATE (individual statements, zero executescript).
            ensure_records_triggers(db)
            db.commit()
            db.execute('BEGIN IMMEDIATE')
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
            completed, recovery_conflicts = ([], []) if index_only else self._recover(db, note_locks)
            receipt_warnings, receipt_conflicts = self._scan_receipts(db, full=full)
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
            desired_views = {} if layout_issue else _receipt_view_contents(self, db, receipt_warnings)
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
            cur_igen = get_index_gen(db)
            was_meta_ready = record_meta_ready(db)
            sync_meta = dict(db.execute(
                "SELECT key, value FROM metadata WHERE key IN "
                "('sync_records_gen', 'source_signature_epoch', 'scan_clean_sig', 'scan_skipped_sigs')"
            ))
            sync_gen_val = sync_meta.get('sync_records_gen')
            trust_gen = (not full and sync_gen_val is not None and sync_gen_val == cur_igen and was_meta_ready)
            has_proj = has_homepage_projections(db)
            records_mutated = False
            deleted_ids = []
            upserted_records = []
            src_batch = []
            fast_count = (
                self._fast_unchanged_scan(db, cur_igen, view_paths, sync_meta=sync_meta)
                if (trust_gen and not has_proj and not alias_identities)
                else None
            )
            if fast_count is not None:
                indexed_count = fast_count
                deleted = 0
                warnings = []
                conflicts = []
                warnings.extend(state_regression_warnings)
                warnings.extend(issue for issue in receipt_warnings if issue not in warnings)
                conflicts.extend(recovery_conflicts + receipt_conflicts)
            else:
                old_sources = dict(db.execute('SELECT id, source FROM markdown_sources ORDER BY id'))
                # Match the old covering-ID scan's set construction and deletion event order.
                old_owned = {id for id in old_sources}
                old_payloads = None if trust_gen else dict(db.execute('SELECT id, payload FROM records'))
                cache = _SignatureCache(
                    db, old_sources, old_payloads, full=full, trust_gen=trust_gen,
                    stored_epoch=sync_meta.get('source_signature_epoch'),
                )
                records, warnings, conflicts = self._scan(cache, view_paths, alias_identities)
                if self.unreadable_dirs:
                    # A directory that cannot be listed hides its notes from the walk, so their records
                    # are removed below as if the files were deleted (#1367). Say so, and keep them on
                    # the unreadable list (carried over while the directory stays closed): otherwise a
                    # private note there would stop withholding the receipts that describe it.
                    known = set(old_sources.values()) | _stored_names(db, UNREADABLE_SOURCES_ROW)
                    for directory, error, stat_failed in self.unreadable_dirs:
                        prefix = directory + '/' if directory else ''
                        lost = {source for source in known if source.startswith(prefix)}
                        if stat_failed and not lost:
                            # No known descendants. The entry may itself be a note, or a new directory.
                            if not scan_skips_file(directory.rsplit('/', 1)[-1]):
                                self.unreadable_sources.add(directory)
                            warnings.append({'source': directory or '.', 'reason': f'entry metadata unavailable ({error})'})
                        elif lost:
                            self.unreadable_sources.update(lost)
                            warnings.append({'source': directory or '.', 'reason': (
                                f'directory could not be read ({error}); its indexed notes are out of the '
                                'index until it is readable again')})
                scan_clean = (
                    not warnings
                    and not conflicts
                    and not self.copy_candidates
                    and not self.unreadable_sources
                    and not self.discovered_receipt_views
                )
                # A page's own signature cannot authorize copies from changed sources.
                # Recompute its effective policy even when its Markdown was a cache hit.
                changed_recs = [record for record in records.values() if record is not None]
                if not has_proj and changed_recs:
                    if _MODULE_DIR not in sys.path:
                        sys.path.insert(0, _MODULE_DIR)
                    from beyin_v3_homepages import is_projection
                    has_proj = any(is_projection(record) for record in changed_recs)
                self._has_projections = has_proj
                if has_proj:
                    if _MODULE_DIR not in sys.path:
                        sys.path.insert(0, _MODULE_DIR)
                    from beyin_v3_homepages import is_projection, project_records
                    if old_payloads is None:
                        old_payloads = dict(db.execute('SELECT id, payload FROM records'))
                    hydrated = [record if record is not None else json.loads(old_payloads[id])
                                for id, record in records.items()]
                    for record in project_records(self.store, hydrated):
                        if is_projection(record):
                            records[record['id']] = record
                canonical_view_paths.update(self.discovered_receipt_views)
                warnings.extend(state_regression_warnings)
                warnings.extend(issue for issue in receipt_warnings if issue not in warnings)
                conflicts.extend(recovery_conflicts + receipt_conflicts)
                deleted = 0
                deleted_ids = list(old_owned - records.keys())
                changed_ids = [id for id, record in records.items() if record is not None]
                if old_payloads is None and (deleted_ids or changed_ids):
                    need = list(set(deleted_ids) | set(changed_ids))
                    old_payloads = {}
                    for start in range(0, len(need), 500):
                        chunk = need[start:start + 500]
                        ph = ','.join('?' * len(chunk))
                        old_payloads.update(db.execute(f'SELECT id, payload FROM records WHERE id IN ({ph})', chunk).fetchall())
                elif old_payloads is None:
                    old_payloads = {}
                # Guard incremental record_meta update against any unexpected records write
                # between the start of _sync and the deletion/upsert loop.
                post_scan_igen = get_index_gen(db)
                if was_meta_ready and post_scan_igen != cur_igen:
                    was_meta_ready = False
                for id in deleted_ids:
                    previous_payload = old_payloads.get(id)
                    if previous_payload is not None:
                        old = json.loads(previous_payload)
                        db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('delete',?,?,?)", (id, old['revision'], previous_payload))
                        if old.get('kind') == 'task':
                            db.execute('INSERT INTO markdown_task_revisions VALUES (?,?) ON CONFLICT(id_hash) '
                                       'DO UPDATE SET revision=max(revision,excluded.revision)', (_hash(id), old['revision']))
                        db.execute('DELETE FROM records WHERE id=?', (id,))
                        deleted += 1
                        records_mutated = True
                    db.execute('DELETE FROM markdown_sources WHERE id=?', (id,))
                indexed = {}
                rec_batch, ev_batch, src_batch = [], [], []
                for id in changed_ids:
                    record = records[id]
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
                        continue
                    if previous_payload != payload:
                        event_type = 'update' if previous_payload is not None else 'ingest'
                        rec_batch.append((id, payload))
                        ev_batch.append((event_type, id, record['revision'], payload))
                        upserted_records.append(record)
                        records_mutated = True
                    if old_sources.get(id) != record['source']:
                        src_batch.append((id, record['source']))
                    indexed[id] = payload
                if rec_batch:
                    db.executemany('INSERT OR REPLACE INTO records VALUES (?,?)', rec_batch)
                    db.executemany('INSERT INTO events(event_type,record_id,revision,record) VALUES (?,?,?,?)', ev_batch)
                if src_batch:
                    db.executemany('INSERT OR REPLACE INTO markdown_sources VALUES (?,?)', src_batch)
                if not was_meta_ready:
                    ensure_record_meta(db)
                elif deleted_ids or upserted_records:
                    # Fast-forward supersedes_cache_gen in O(delta) when no records were deleted and no
                    # upserted record added/changed supersedes, source, or trust/rejection status.
                    can_keep_sup = not deleted_ids and len(upserted_records) <= self.SUPERSEDES_FAST_FORWARD_LIMIT
                    if can_keep_sup:
                        sup_gen_row = db.execute("SELECT value FROM metadata WHERE key='supersedes_cache_gen'").fetchone()
                        if sup_gen_row is None or sup_gen_row[0] != cur_igen:
                            can_keep_sup = False
                    if can_keep_sup:
                        from beyin_v3 import _untrusted
                        old_sup_rows = {}
                        ids_chk = [r['id'] for r in upserted_records]
                        for s_i in range(0, len(ids_chk), 500):
                            chunk = ids_chk[s_i:s_i + 500]
                            ph = ','.join('?' * len(chunk))
                            for row in db.execute(
                                f'SELECT id, source, untrusted, rejected, supersedes_json FROM record_meta WHERE id IN ({ph})',
                                chunk,
                            ):
                                old_sup_rows[row[0]] = row[1:]
                        for r in upserted_records:
                            prev_row = old_sup_rows.get(r['id'])
                            sup_val = r.get('supersedes', [])
                            if isinstance(sup_val, str):
                                sup_val = [sup_val]
                            elif not isinstance(sup_val, list):
                                sup_val = []
                            cur_row = (
                                str(r.get('source', '')),
                                1 if _untrusted(r) else 0,
                                1 if _rejected_inference(r) else 0,
                                _json(sup_val),
                            )
                            # New records with empty supersedes can still be targets of previously dead supersedes!
                            if prev_row is None or prev_row != cur_row:
                                can_keep_sup = False
                                break
                    update_record_meta_incremental(db, deleted_ids, upserted_records, assume_ready=True)
                    if can_keep_sup:
                        db.execute("INSERT OR REPLACE INTO metadata VALUES ('supersedes_cache_gen', ?)", (get_index_gen(db),))
                new_igen = get_index_gen(db) if records_mutated else post_scan_igen
                if sync_gen_val != new_igen:
                    db.execute("INSERT OR REPLACE INTO metadata VALUES ('sync_records_gen',?)", (new_igen,))
                cache.save(indexed)
                indexed_count = len(records)
                clean_sig = (
                    f'{new_igen}|{cache.epoch}|{indexed_count}'
                    if (scan_clean and not has_proj and not conflicts and cache.all_settled and indexed_count > 0)
                    else None
                )
                stored_clean = sync_meta.get('scan_clean_sig')
                if clean_sig is None:
                    if stored_clean is not None:
                        db.execute("DELETE FROM metadata WHERE key='scan_clean_sig'")
                        db.execute("DELETE FROM metadata WHERE key='scan_skipped_sigs'")
                else:
                    if stored_clean != clean_sig:
                        db.execute("INSERT OR REPLACE INTO metadata VALUES ('scan_clean_sig',?)", (clean_sig,))
                    skip_json = _json({k: list(v) for k, v in self.skipped_generated_sigs.items()}) if self.skipped_generated_sigs else ''
                    stored_skip = sync_meta.get('scan_skipped_sigs') or ''
                    if stored_skip != skip_json:
                        db.execute("INSERT OR REPLACE INTO metadata VALUES ('scan_skipped_sigs',?)", (skip_json,))
            # Rebind surviving aliases after a rename and retire a path once
            # it points at a genuinely different file. The canonical path is
            # governed by desired/tracked projection ownership instead.
            new_alias_sources = sorted(self.receipt_view_sources - canonical_view_paths)
            if previous_aliases or new_alias_sources:
                db.execute('DELETE FROM receipt_view_aliases')
                for source in new_alias_sources:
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
            rv_json = _json(sorted(self.receipt_view_sources))
            stored_rv = db.execute('SELECT value FROM metadata WHERE key=?', (RECEIPT_VIEW_SOURCES_ROW,)).fetchone()
            rv_changed = stored_rv is None or stored_rv[0] != rv_json
            if rv_changed:
                db.execute('INSERT OR REPLACE INTO metadata VALUES (?,?)', (RECEIPT_VIEW_SOURCES_ROW, rv_json))
            recovered_views = [] if recover_views else None
            # The scan can remove a formerly private record. Record its current
            # exclusion/unreadable evidence before rendering from the new index.
            excl_changed = bool(_record_excluded_dirs(self, db))
            unreadable_changed = bool(_record_unreadable_sources(self, db))
            if not index_only and not layout_issue and (
                records_mutated or src_batch or completed or receipt_warnings or receipt_conflicts
                or rv_changed or excl_changed or unreadable_changed or recover_views
                or previous_aliases or new_alias_sources
            ):
                # Render again from the records this scan indexed, for the same paths: whether a
                # summary refers to a private source is decided by this sync, not the previous one.
                rendered = _receipt_view_contents(self, db)
                desired_views = {path: rendered.get(path, content) for path, content in desired_views.items()}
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
            dead_supersedes = resolve_supersedes_cached(db, write=True)[1]
            if conflicts or view_issues:
                # A receipt hidden by a directory mtime that did not move surfaces as a view
                # conflict; the next sync then rescans receipts/ in full.
                if db.execute("SELECT 1 FROM metadata WHERE key='receipt_scan_signature'").fetchone():
                    db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
            # Numbered copy, missing-receipt-source, and privacy-frontmatter normalization warnings are
            # informational (the source is safely indexed as private); they don't degrade the sync status.
            degraded_warnings = [w for w in warnings if not is_informational_sync_warning(w)]
            sync_status = 'conflict' if conflicts else 'degraded' if degraded_warnings else 'succeeded'
            actionable_warnings = [w for w in degraded_warnings if is_actionable_sync_warning(w)]
            sync_health = {
                'at': time.time(),
                'status': sync_status,
                'count': len(actionable_warnings),
                'warnings': [{'source': w.get('source'), 'reason': w.get('reason')}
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
        for entry in completed:
            entry.unlink(missing_ok=True)
        result = {'status': sync_status, 'indexed': indexed_count, 'deleted': deleted, 'warnings': warnings, 'conflicts': conflicts}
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
        excluded = index_exclusions(self.state, self.root)[0]
        if excluded and any(dir_key(part) in excluded for part in Path(source).parts[:-1]):
            raise ValueError('source is under a directory excluded from the index (excluded_dirs in index.json)')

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

    def _intent(self, relative, old_hash, content, kind, event=None):
        path = self._path(relative)
        entry = self.journal / (_hash(relative) + '.json')
        if entry.exists():
            raise RevisionConflict('pending source operation; sync and resolve first')
        intent = {'source': relative, 'old_hash': old_hash, 'content': content, 'kind': kind}
        if event:
            intent['event'] = event
        # A metadata refusal must not leave an unperformed edit queued for a later sync.
        with staged_note(path, content.encode('utf-8')) as publish:
            actual = _hash(path.read_bytes()) if path.exists() else None
            if actual != old_hash:
                raise RevisionConflict('source changed before replace')
            atomic(entry, _json(intent))
            try:
                publish()
            except NoteReplacementRefused:
                # The destination changed after staging, but no rename was attempted.
                # A later sync must never revive this refused operation.
                entry.unlink()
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

    def update_task(self, id, expected_revision, changes):
        allowed = {'title', 'status', 'project', 'visibility', 'facts', 'next_action', 'owner', 'priority', 'due_at', 'updated_at', 'supersedes', 'completion_contract', 'completion_criterion', 'evidence_refs'}
        if not isinstance(changes, dict) or set(changes) - allowed:
            raise ValueError('unsupported task metadata changes')
        if 'status' in changes and changes['status'] not in TASK_STATUSES:
            raise ValueError('valid explicit task status required')
        if 'visibility' in changes and isinstance(changes['visibility'], str):
            folded = _fold_privacy_token(changes['visibility'])
            if folded in VALID_VISIBILITIES:
                changes = dict(changes, visibility=folded)
        _check_task_dates(changes)
        changes, redacted = self._protect_metadata(changes)
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()
            if not row:
                raise KeyError(id)
            record = json.loads(row[0])
            if record.get('kind') != 'task':
                raise ValueError('explicit task source required')
            if type(expected_revision) is not int or record['revision'] != expected_revision:
                raise RevisionConflict('revision conflict')
            if record.get('completion_contract') == 'strict' and changes.get('completion_contract', 'strict') != 'strict':
                raise ValueError('strict completion_contract cannot be removed by task-update')
            path = self._path(record['source'], existing=True)
            raw = path.read_bytes()
            if _hash(raw) != record['source_sha256']:
                raise RevisionConflict('source changed; sync and reread')
            metadata, body = parse(raw.decode('utf-8'))
            if metadata.get('id') != id or type(metadata.get('revision')) is not int or metadata['revision'] > expected_revision:
                raise RevisionConflict('source revision conflict')
            before = {field: metadata.get(field) for field in ('status', 'completion_contract', 'completion_criterion', 'evidence_refs')}
            # Evidence is judged when it is linked: every ref when this update closes a strict task
            # (or opts a closed one in), only added refs on a strict task that was already done.
            # Refs a closed task already had stay accepted, so no upgrade invalidates its completion.
            linked = set()
            if before['status'] == 'done' and before['completion_contract'] == 'strict':
                linked = self._ref_identities(before['evidence_refs']) if 'evidence_refs' in changes else None
            metadata.update(changes)
            metadata['revision'] = expected_revision + 1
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
                issue = self._completion_issue(metadata, record['source'], linked)
                if issue:
                    raise ValueError(issue)
                self._canonical_refs(metadata)
            self.store._validate(dict(metadata, source=record['source'], text=body))
            intended = render(metadata, body)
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
        if (folded[-1] in EXCLUDED_FILES or folded[-1].startswith('setup-') or
                any(part in EXCLUDED_DIRS for part in folded[:-1])):
            raise ValueError('configuration or excluded source rejected')
        if len(parts) >= 2 and folded[0] not in NOTE_CREATE_RESERVED_ROOTS:
            if parts[0] in ('notes', 'knowledge'):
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

    def note_create(self, source, text, metadata=None, idempotency_key=None, evidence_refs=None):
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
        from beyin_v3_notes import check_idempotency_key, evidence_refs as note_evidence_refs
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
        if 'revision' in metadata and (type(metadata['revision']) is not int or metadata['revision'] < 1):
            raise ValueError('positive revision required')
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
        text, redacted = self._protect(text)
        metadata, meta_redacted = self._protect_metadata(metadata)
        redacted += meta_redacted
        intended = render(metadata, text+'\n')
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
                if idempotency_file:
                    _journal_idempotency(idempotency_file, journal, fingerprint, 'pending')
                self._intent(source, None, intended, 'note')
            result = self.sync()
            record_id = metadata.get('id', 'md-' + _hash(source)[:24])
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
            warnings, withheld = agent_sync_warnings(result['warnings'])
            created_details = {'status': 'succeeded', 'source': source, 'sha256': _hash(intended),
                               'redacted': redacted, 'secrets_redacted': redacted,
                               'warnings': warnings, 'conflicts': result['conflicts'],
                               'source_sync': {'status': result['status'], 'warnings': warnings,
                                               'conflicts': result['conflicts']}}
            if withheld:
                created_details['source_sync']['privacy_frontmatter_count'] = withheld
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
        self._refuse_excluded(source)
        allowed = {'id', 'title', 'kind', 'revision', 'status', 'owner', 'project', 'project_id', 'visibility', 'facts', 'next_action', 'priority', 'due_at', 'updated_at', 'created_at', 'completion_contract', 'completion_criterion', 'evidence_refs'}
        if set(metadata) - allowed:
            raise ValueError('unsupported task metadata')
        metadata = dict(metadata)
        now_date = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        if 'updated_at' not in metadata:
            metadata['updated_at'] = now_date
        if 'created_at' not in metadata:
            metadata['created_at'] = metadata['updated_at']
        text, redacted = self._protect(text)
        if not isinstance(metadata.get('id'), str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}', metadata['id']):
            raise ValueError('stable task id required')
        if not isinstance(metadata.get('owner'), str) or not metadata['owner'].strip():
            raise ValueError('explicit task owner required')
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
        for field in ('title', 'project', 'next_action', 'updated_at', 'created_at'):
            if field in metadata and not isinstance(metadata[field], str):
                raise ValueError('task metadata text fields must be strings')
        metadata, meta_redacted = self._protect_metadata(metadata)
        redacted += meta_redacted
        metadata.update(kind='task', revision=1)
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
        warnings, withheld = agent_sync_warnings(result['warnings'])
        source_sync = {'status': result['status'], 'warnings': warnings, 'conflicts': result['conflicts']}
        if withheld:
            source_sync['privacy_frontmatter_count'] = withheld
        return dict(record, redacted=redacted, secrets_redacted=redacted,
                    warnings=warnings, conflicts=result['conflicts'], source_sync=source_sync)

    def _links(self, links):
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
            if redact_secrets(urllib.parse.unquote(link), self.state)[1]:
                raise ValueError('link contains a secret')
            if link not in kept:
                kept.append(link)
        return kept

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
        summary, redacted = self._protect(_receipt_lf(summary))
        links = self._links(links)
        created = datetime.now(timezone.utc)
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
                except (ValueError, OSError, UnicodeError) as exc:
                    raise ReceiptConflict('receipt source manually changed') from exc
                db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?)', (event_id, _json(old)))
                row = (_json(old),)
            if row:
                old = json.loads(row[0])
                if not _receipt_same_summary(old['summary'], summary) or old['refs'] != refs or old.get('links', []) != links:
                    raise ReceiptConflict('event id collision')
                event = old
                summary = old['summary']  # Preserve legacy source bytes and first-writer attribution.
            content = render_receipt(event)
            path = self._path(source)
            if path.exists():
                # Only line endings may differ; metadata, spacing and actual edits still conflict.
                if _receipt_lf(path.read_bytes()) != _receipt_lf(content.encode('utf-8')):
                    raise ReceiptConflict('receipt source manually changed')
            else:
                self._intent(source, None, content, 'receipt', event)
        result = self.sync()
        referenced_ids = {self.source_ids.get(ref) for ref in refs}
        if None in referenced_ids:
            # An unindexed ref can alias a quarantined source. Keep the old
            # conservative result when this scan cannot establish its ownership.
            referenced_ids.update(item.get('id') for item in result.get('conflicts', []))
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
                                                    target_status="distilled", sources=refs)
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
        return receipt_res
