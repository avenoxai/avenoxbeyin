"""Local, source-backed memory foundation. No model or network dependencies."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import stat
import sys
import time
from types import SimpleNamespace
import unicodedata
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

try:
    from beyin_v3_files import about, names_file
except ImportError:  # not beside this module: an interrupted update, or a load by path
    from contextlib import nullcontext as about

    def names_file(_name):
        return lambda read: read


# Every supported client. "manual" is accepted for receipts only.
HARNESSES = ("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi", "dsh", "openbot")

# Clients newer than the receipt validator of released 3.12.0, which rejects any other
# `harness` value and degrades sync. Their receipt sources are written as `harness: manual`
# plus `client: <name>`, a field older versions ignore, so a rollback or an older device keeps
# reading them while this version still attributes the receipt to its client (#385).
RECEIPT_CLIENTS = ("pi", "dsh", "openbot")
RECEIPT_CLIENT_NAME = _pattern(r"[a-z][a-z0-9_-]{0,31}", re.ASCII)

# rejected_at grammar: a date, optionally with an RFC 3339-style time.
REJECTED_AT = _pattern(r"\d{4}-\d{2}-\d{2}(?:[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?)?", re.ASCII)

# Keep adjacent installed modules importable when this file is loaded by path.
_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

# Frontmatter keys other tools write instead of updated_at, in precedence order.
RECENCY_ALIASES = ("updated", "modified", "last_modified", "date_modified")

VALID_VISIBILITIES = ("public", "internal", "private")
# Revisions are stored as SQLite INTEGER (signed 64-bit) and every edit adds one. The bound
# leaves room for those increments and is also the largest integer JSON readers keep exact.
MAX_REVISION = 2 ** 53 - 1
# Readers decode and walk a stored record recursively, from stacks deeper than the one that
# accepted it, and the JSON decoder's own limit moves with the Python version. A fixed bound,
# far above any real frontmatter, keeps every stored record readable by every reader.
MAX_RECORD_DEPTH = 64
PRIVACY_ALIAS_KEYS = ("private", "gizli", "özel", "ozel")
# A `private`/`gizli`/`özel` flag is honored unless its value is an explicit no (fail closed):
# `private: 1`, `on`, `y` or `doğru` must not leave the note open. An empty property says nothing.
# Folded spellings: `hayır`/`HAYIR` fold to "hayir", `yanlış`/`YANLIŞ` to "yanliş".
PRIVACY_FALSY_VALUES = ("", "false", "no", "n", "off", "0", "hayir", "yok", "yanlis", "yanli\u015f")
PRIVACY_TAG_KEYS = ("tags", "tag", "etiketler", "etiket")
_PRIVACY_GATE_KEYS = frozenset(("visibility", *PRIVACY_ALIAS_KEYS, *PRIVACY_TAG_KEYS))
_TRUST_GATE_KEYS = frozenset(("trust", "status", "durum", "kind", "trusted", "untrusted"))
# What people write for the same wish. These hide nothing; sync says so (_unread_privacy_wish).
_PRIVACY_WISH_FLAGS = frozenset(("isprivate", "gizlinot", "confidential", "secret", "sensitive", "hassas", "mahrem",
                                 "kişisel", "kisisel"))
_PRIVACY_WISH_NAMES = frozenset(("gizlilik", "privacy", "görünürlük", "gorunurluk", "erişim", "erisim", "access"))
_PRIVACY_WISH_VALUES = frozenset(("private", "gizli", "özel", "ozel", "secret", "confidential"))


# Every note of a vault goes through the privacy and trust gates on every prompt, and thousands of
# notes share a few keys, markers and folders. The gates below are pure functions of one string, so
# they remember short ones; a long value (a title, a text) is folded each time, as before.
_MEMO_CHARS = 64


def _fold_privacy_token(value):
    """Fold ASCII and Turkish dotted/dotless i for case-insensitive privacy keys/values."""
    if not isinstance(value, str):
        return ""
    return _folded_token(value) if len(value) <= _MEMO_CHARS else _folded_token.__wrapped__(value)


@functools.lru_cache(maxsize=4096)
def _folded_token(value):
    stripped = value.strip()
    if stripped.isascii():
        return stripped.casefold()
    text = unicodedata.normalize("NFC", stripped).replace("\u0130", "i").replace("\u0131", "i")
    return unicodedata.normalize("NFC", text.casefold().replace("i\u0307", "i"))


def _privacy_name(key):
    """A key without its letter case and word separators: `Remote-Allowed`, `remoteAllowed` -> `remoteallowed`."""
    return re.sub(r"[\s_-]+", "", _fold_privacy_token(key))


def _is_privacy_truthy(value):
    """True unless the flag is missing or an explicit no; unknown values fail closed (#963)."""
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return _fold_privacy_token(value) not in PRIVACY_FALSY_VALUES
    return True


def _privacy_tag_match(entries):
    items_iter = entries.items() if isinstance(entries, dict) else entries
    for key, value in items_iter:
        if _fold_privacy_token(key) not in PRIVACY_TAG_KEYS:
            continue
        if isinstance(value, str):
            items = [value]
        elif isinstance(value, list):
            items = [item for item in value if isinstance(item, str)]
        else:
            continue
        items = [part.strip() for item in items for part in re.split("[,;]", item)]
        # A quoted "#ev #gizli" is two tags. Without a second # the spaces belong to the label ("özel gün").
        items += [word for item in items if "#" in item.lstrip("#") for word in item.split() if word[0] == "#"]
        for item in items:
            token = _fold_privacy_token(item.lstrip("#"))
            if token.partition("/")[0] in PRIVACY_ALIAS_KEYS:
                return key, item
    return None


def _privacy_alias_match(entries):
    items_iter = entries.items() if isinstance(entries, dict) else entries
    for key, value in items_iter:
        if _fold_privacy_token(key) in PRIVACY_ALIAS_KEYS and _is_privacy_truthy(value):
            return key
    return None


def _near_visibility(name):
    """`visibilty`, `visiblity`, `vizibility`: a typing mistake in the one name that hides a note."""
    return name != "visibility" and 8 <= len(name) <= 12 and _within_edits(name, "visibility", 2)


def _unread_privacy_wish(metadata):
    """The key of a private-looking property that hides nothing (`gizlilik: gizli`), or None.

    Only a hint for sync: reading it as private would also hide `isPrivate: true` of a repository
    export. A note that states its `visibility` has decided."""
    if any(_fold_privacy_token(key) == "visibility" for key in metadata):
        return None
    for key, value in metadata.items():
        name = _privacy_name(key)
        if (name in _PRIVACY_WISH_FLAGS and _is_privacy_truthy(value)
                or name in _PRIVACY_WISH_NAMES and _fold_privacy_token(value) in _PRIVACY_WISH_VALUES
                or _near_visibility(name) and _fold_privacy_token(value) not in ("public", "internal")
                or name in PRIVACY_TAG_KEYS and isinstance(value, str)
                and any(tag in ("gizli", "#gizli", "#özel", "#ozel", "#private") for tag in _fold_privacy_token(value).split())):
            return key
    return None


# The values that leave a note open to remote sending; anything else under the key restricts.
_REMOTE_OPEN = {"remote_allowed": (True,), "sensitivity": ("public", "internal", "normal")}


def _normalize_remote_flags(metadata, entries):
    """One lowercase `remote_allowed` / `sensitivity` from any letter case; a restricting value wins.

    `remote_allowed` counts with any word separator too (`Remote-Allowed`). `sensitivity` is one word:
    `sensi-tivity` stays a property of its own. Only the key folds: a value means what it means
    under the lowercase key.
    """
    warnings = []
    for field, allowed in _REMOTE_OPEN.items():
        fold = _privacy_name if field == "remote_allowed" else _fold_privacy_token
        name = fold(field)
        found = [(k, v) for k, v in entries if fold(k) == name]
        if not found or (len(found) == 1 and found[0][0] == field):
            continue
        # The type too: 1 == True, but `remote_allowed: 1` does not open a note.
        closed = [v for _, v in found if v not in allowed or type(v) is not type(allowed[0])]
        # Two answers that differ are a plain no: Yakala reads `remote_allowed: yes` as a yes.
        plain_no = field == "remote_allowed" and closed and len(found) > 1
        value = False if plain_no else closed[0] if closed else found[0][1]
        result = {}
        for key, old in metadata.items():
            if fold(key) != name:
                result[key] = old
            else:
                result.setdefault(field, value)
        metadata = result
        warnings.append(f"non-standard '{field}' spelling ({', '.join(str(k) for k, _ in found)}); a restricting "
                        f"value wins - keep a single lowercase '{field}' key")
    return metadata, warnings


def normalize_privacy_metadata(metadata, *, pairs=None):
    """Normalize case-variant visibility keys/values and fail-safe privacy aliases (#963).

    Case variants of the remote-sending keys `remote_allowed` and `sensitivity` are read as well.

    Returns (normalized_dict, warnings, conflict). Unrelated metadata is left untouched;
    no 'visibility' key is added unless a visibility key or privacy-intent alias is present.
    Metadata without such a key or alias, or with one canonical lowercase `visibility`
    and no alias, is returned as the same object: key order and rendered bytes stay as
    released. Every other reinterpretation carries a warning, so sync never changes the
    meaning of a note silently.
    """
    if not isinstance(metadata, dict):
        return metadata, [], False
    entries = list(pairs) if pairs is not None else list(metadata.items())
    metadata, warnings = _normalize_remote_flags(metadata, entries)
    vis_entries = [(k, v) for k, v in entries if _fold_privacy_token(k) == "visibility"]
    alias_key = _privacy_alias_match(entries)
    tag_match = _privacy_tag_match(entries)
    if not vis_entries and alias_key is None and tag_match is None:
        return metadata, warnings, False
    if (alias_key is None and tag_match is None and len(vis_entries) == 1
            and vis_entries[0][0] == "visibility" and isinstance(vis_entries[0][1], str)
            and vis_entries[0][1] in VALID_VISIBILITIES):
        return metadata, warnings, False

    # The early returns leave an explicit visibility (even null), an alias or a tag.
    conflict = False
    final = None
    has_invalid_visibility = False
    if vis_entries:
        normalized_values = [_fold_privacy_token(v) for _, v in vis_entries]
        has_invalid_visibility = any(v not in VALID_VISIBILITIES for v in normalized_values)
        if len(vis_entries) > 1:
            key_names = ", ".join(str(k) for k, _ in vis_entries)
            if has_invalid_visibility or len(set(normalized_values)) > 1:
                conflict = True
                final = "private"
                warnings.append(
                    f"conflicting visibility keys ({key_names}); treating note as private "
                    "- keep a single lowercase 'visibility: private' key"
                )
            else:
                final = normalized_values[0]
                warnings.append(
                    f"duplicate visibility keys ({key_names}); using 'visibility: {final}' "
                    "- keep a single lowercase 'visibility' key"
                )
        else:
            raw_key, raw_value = vis_entries[0]
            if not has_invalid_visibility:
                final = normalized_values[0]
                if raw_key != "visibility" or raw_value != final:
                    # Older releases ignore `Visibility:` and refuse `visibility: Private`;
                    # a rollback would open or drop the note, so name the canonical form.
                    warnings.append(
                        f"non-standard visibility spelling '{raw_key}: {raw_value}'; reading it as "
                        f"'visibility: {final}' - write the lowercase 'visibility: {final}'"
                    )
            else:
                final = raw_value

    if not has_invalid_visibility and final != "private":
        if alias_key is not None:
            final = "private"
            warnings.append(
                f"privacy frontmatter alias '{alias_key}' is non-standard; treating note as private "
                "- use 'visibility: private' instead"
            )
        elif tag_match is not None:
            tag_key, tag_val = tag_match
            final = "private"
            # Only the root of a nested tag: `private/terapi` would say what the hidden note is
            # about in sync output and hook-health.json, which agents read.
            root, nested, _ = tag_val.partition("/")
            warnings.append(
                f"privacy tag '{root}{'/...' if nested else ''}' in '{tag_key}' is not a visibility gate by itself; "
                "treating note as private - add 'visibility: private'"
            )

    # One lowercase `visibility` takes the place of the first visibility key, so a rewrite
    # (task-update, homepages) keeps the frontmatter order; an alias appends it at the end.
    result = {}
    placed = False
    for key, value in metadata.items():
        if _fold_privacy_token(key) == "visibility":
            if not placed:
                result["visibility"] = final
                placed = True
            continue
        result[key] = value
    if not placed:
        result["visibility"] = final
    return result, warnings, conflict


# A `trust`/`trusted` value that says no: `trusted: no`, `trust: false`, `Trusted: hayır`.
# An empty property says nothing, as for the privacy aliases.
TRUST_DENIED_VALUES = tuple(value for value in PRIVACY_FALSY_VALUES if value)


def _trust_items(value):
    return value if isinstance(value, (list, tuple)) else (value,)


def _trust_denied(value):
    """True for a trust flag that says no; a list says no when any item does."""
    for item in _trust_items(value):
        if item is False or (type(item) in (int, float) and item == 0):
            return True
        if isinstance(item, str) and _fold_privacy_token(item) in TRUST_DENIED_VALUES:
            return True
    return False


def _trust_variant(entries):
    """The first key that marks a note untrusted in any spelling, or None.

    Keys fold like the visibility keys (#963): `Trust: untrusted`, `trust: [untrusted]`,
    `trusted: no`, `untrusted: true` (the ingest server label), `Status: untrusted`.
    """
    for key, value in entries:
        folded = _fold_privacy_token(key)
        if folded in ("trust", "status", "durum", "kind"):
            if any(_marker(item) == "untrusted" for item in _trust_items(value)):
                return key
            if folded == "trust" and _trust_denied(value):
                return key
        elif folded == "trusted" and _trust_denied(value):
            return key
        elif folded == "untrusted" and _is_privacy_truthy(value):
            return key
    return None


def _web_clipper_card(record):
    """True for a Web Clipper card (`tur: yakala`, `arac: web-clipper`).

    The card is third-party text for its whole life: the page title, the selection and the
    clipped page, before and after `isle` (page text and the sections yakala writes later
    cannot be told apart). Cards from the current template say `trust: untrusted`; this rule
    gives cards from an older template, and rows indexed before it, the same gate.
    """
    return _marker(record.get("tur")) == "yakala" and _marker(record.get("arac")) == "web-clipper"


def normalize_trust_metadata(metadata, *, pairs=None):
    """Fail-closed trust marker: any untrusted spelling becomes a canonical `trust: untrusted`.

    Returns (metadata, warnings). Metadata the released gate already reads as untrusted, or
    with no untrusted signal, comes back as the same object. A non-standard spelling is named
    in a warning, so sync never changes the meaning of a note silently; a Web Clipper card is
    an expected state and gets no warning.
    """
    if not isinstance(metadata, dict) or _untrusted_canonical(metadata):
        return metadata, []
    entries = list(pairs) if pairs is not None else list(metadata.items())
    key = _trust_variant(entries)
    if key is None and not _web_clipper_card(metadata):
        return metadata, []
    warnings = []
    if key is not None:
        value = next((v for k, v in entries if k == key), None)
        shown = f"{key}: {value}" if isinstance(value, (str, bool, int, float)) else key
        warnings.append(f"non-standard trust marker '{shown}'; treating note as untrusted "
                        "- write 'trust: untrusted'")
    # One lowercase `trust` takes the place of the first trust key, as `visibility` does.
    result, placed = {}, False
    for k, v in metadata.items():
        if _fold_privacy_token(k) == "trust":
            if not placed:
                result["trust"] = "untrusted"
                placed = True
            continue
        result[k] = v
    if not placed:
        result["trust"] = "untrusted"
    return result, warnings


@functools.lru_cache(maxsize=1024)
def _gate_keys(keys, names):
    """The keys whose folded spelling is one of names, in their order. Most notes share few key sets."""
    return tuple(key for key in keys if _fold_privacy_token(key) in names)


def effective_visibility(record):
    """Visibility gate value for an indexed record; narrows stale pre-fix rows fail-closed.

    Never widens an invalid or non-canonical `visibility` value; only narrows a looser
    stored `visibility` to `'private'` if a case-variant visibility key or privacy-intent
    alias is also present on the record.
    """
    if not isinstance(record, dict):
        return None
    vis = record.get("visibility", "internal")
    if vis not in VALID_VISIBILITIES:
        return vis
    if vis == "private":
        return "private"
    entries = [(key, record[key]) for key in _gate_keys(tuple(record), _PRIVACY_GATE_KEYS)]
    for key, value in entries:
        if key == "visibility":
            continue
        folded = _fold_privacy_token(key)
        if folded == "visibility":
            if _fold_privacy_token(value) != vis:
                return "private"
        elif folded in PRIVACY_ALIAS_KEYS and _is_privacy_truthy(value):
            return "private"
    if _privacy_tag_match(entries) is not None:
        return "private"
    return vis


def agent_sync_warnings(warnings):
    """Sync warnings an agent may read, and how many privacy_frontmatter warnings were held back.

    A privacy_frontmatter warning names a note that only a non-standard spelling keeps private
    (`private: true`, `tags: [private]`), and in Obsidian its path is the note's title. Only
    `sync`, where the user fixes the spelling, names it (#963). Every other output that embeds
    sync warnings (context, recap, history, note/task writes, receipts, doctor) reaches agents
    and carries the count instead, as it never names a `visibility: private` note. Without such
    a warning the list is returned as it was, so those outputs stay as released.

    A privacy_refused warning names a note sync refused because its visibility or trust value
    could not be applied (`visibility: gizli`, a nested `visibility:`), or one whose unreadable
    header says private: the user most likely meant to hide it. It stays in the list, counted
    and actionable, without its path. So does the notice about a file sync copy ("Not 2.md") that
    says private.

    A warning marked `hidden` is about a private note (a copied id, a due date): it keeps only its
    kind and reason.
    """
    warnings = list(warnings or [])
    kept = [w for w in warnings if not (isinstance(w, dict) and w.get("kind") == "privacy_frontmatter")]
    withheld = len(warnings) - len(kept)
    kept = [{key: value for key, value in w.items() if key != "source"}
            if isinstance(w, dict) and w.get("kind") == "privacy_refused" else
            {key: w.get(key) for key in ("kind", "reason")}
            if isinstance(w, dict) and w.get("hidden") else w for w in kept]
    return kept, withheld


def _in_package_container(pinned: str) -> bool:
    """True when a pinned path runs through an MSIX package container."""
    parts = [part.lower() for part in pinned.replace("\\", "/").split("/") if part]
    return "packages" in parts and "localcache" in parts[parts.index("packages") + 1:]


def default_state(vault: Path) -> Path:
    """Keep mutable state outside the vault, separated by canonical vault path."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local")))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    key = hashlib.sha256(str(Path(vault).resolve()).encode()).hexdigest()[:16]
    return base / "beyin-v3" / key


def _is_absolute_cross_platform(raw: str) -> bool:
    """True if a path is absolute on any supported platform (Windows or POSIX)."""
    return bool(re.match(r"^([A-Za-z]:[/\\]|[/\\])", raw))


def _resolve_state_path(pinned: Path) -> Path:
    """Validate a pin even when non-strict realpath suppresses invalid-path errors."""
    if "\0" in str(pinned):
        raise ValueError("embedded null character in state path")
    resolved = Path(pinned).expanduser().resolve()
    try:
        resolved.stat()
    except FileNotFoundError:
        pass  # A valid state directory may not have been created yet.
    return resolved


def _relative_on_posix(pinned: Path) -> bool:
    """A saved state is absolute. On POSIX a Windows path (`E:\\...`, `\\\\server\\...`, `%LOCALAPPDATA%\\...`) is not, and
    would name a folder inside the working directory of whichever command reads it."""
    try:
        return os.name != "nt" and not Path(pinned).expanduser().is_absolute()
    except RuntimeError:  # "~name" of an unknown user
        return True


def resolve_state(vault: Path, pinned: Path) -> Path:
    """Resolve a foreign OS/user's conventional default; preserve custom and local pins."""
    expected = default_state(vault).resolve()
    raw = str(pinned)
    if not raw.strip() or _relative_on_posix(pinned):
        return expected
    if _in_package_container(raw):
        try:
            resolved = _resolve_state_path(pinned)
            if _is_absolute_cross_platform(str(resolved)):
                return resolved
        except (OSError, ValueError, RuntimeError):
            pass
        return expected
    portable = raw.replace("\\", "/")
    # Match complete standard layouts, rather than a generic /state/ or /local/ suffix.
    # A copied vault normally changes its absolute path and therefore its hash.
    conventional = re.fullmatch(
        r"(?:[A-Za-z]:/Users/[^/]+/AppData/Local|/home/[^/]+/\.local/state|"
        r"/root/\.local/state|/Users/[^/]+/Library/Application Support)/beyin-v3/[0-9a-f]{16}",
        portable, re.IGNORECASE)
    local_parent = str(expected.parent).replace("\\", "/").casefold()
    if conventional and portable.rsplit("/", 1)[0].casefold() != local_parent:
        return expected
    try:
        resolved = _resolve_state_path(pinned)
    except (OSError, ValueError, RuntimeError):
        return expected

    if not Path(pinned).expanduser().is_absolute():
        if re.match(r"^[A-Za-z]:[/\\]", raw) or (sys.platform == "win32" and raw.startswith(("/", "\\"))):
            return expected
    return resolved
# Privacy must work in the contracted standalone core/no-sync checkout too.
# Hygiene imports this same predicate instead of making retrieval depend on it.
# A vowel-final stem (kasa, şifre, fatura, müşteri) takes -m, -n, -sı, -mız, -nız for
# the possessive (Kasam, Wi-Fi Şifresi), a consonant-final one -im, -in, -i, -imiz, -iniz.
SENSITIVE_WORDS = _pattern(
    r'(?:kasa|sifre|parola|kimlik|kimlig|finans|finansal|musteri|vergi|fatura|maas|ozel|gizli|gizlilik)'
    r'(?:ler|lar)?(?:i|im|in|imiz|iniz|leri|lari|m|n|si|miz|niz)?'
    r'|(?:private|secret|password|credential)s?')
_SENSITIVE_FOLD = str.maketrans({'ş': 's', 'ğ': 'g', 'ü': 'u', 'ö': 'o', 'ç': 'c', 'ı': 'i', 'â': 'a', 'î': 'i', 'û': 'u'})

def sensitive_fold(name):
    """NFC, Turkish-aware casefold and ASCII-fold a name: 'MÜŞTERİLER' and NFD 'Şifre' both fold."""
    text = unicodedata.normalize('NFC', str(name)).replace('İ', 'i').replace('I', 'i').lower()
    return unicodedata.normalize('NFC', text.replace('̇', '')).translate(_SENSITIVE_FOLD)


# "Yazar kasa" is a cash register, not a vault (#1207); the joined "yazarkasa" already passed.
_KASA_WORD = _pattern(r'kasa(?:ler|lar)?(?:i|im|in|imiz|iniz|leri|lari|m|n|si|miz|niz)?')


def sensitive_words(words):
    """Folded name words that count for privacy: a kasa word right after "yazar" names a device."""
    return [word for i, word in enumerate(words)
            if not (i and words[i - 1] == 'yazar' and _KASA_WORD.fullmatch(word))]


def sensitive_excluded(name):
    """True when a directory name carries a kasa-class word (any position, any case/normal form)."""
    words = sensitive_words(re.findall(r'[^\W\d_]+', sensitive_fold(name)))
    return any(SENSITIVE_WORDS.fullmatch(word) for word in words)


def sensitive_source(source):
    """A vault-relative source inside a sensitive folder must not enter the memory index or context."""
    if not isinstance(source, str):
        return False
    source = source.replace("\\", "/")
    folder, _, name = source.rpartition("/")
    if name in ("", ".") or source.startswith("/") or ":" in name:
        return _sensitive_parts(Path(source).parts[:-1])  # pathlib may read another last part
    return _sensitive_folder(folder)


def _sensitive_parts(parts):
    return any(sensitive_excluded(part) for part in parts)


@functools.lru_cache(maxsize=4096)
def _sensitive_folder(folder):
    return _sensitive_parts(Path(folder).parts)


class RevisionConflict(ValueError):
    pass


class ReceiptConflict(ValueError):
    pass


MAX_RECEIPT_LINKS = 20


def _plain_link(value):
    """An http(s) URL a receipt may name as an external result: no spaces, controls or credentials."""
    if not 0 < len(value) <= 2048 or re.search(r"[\s\x00-\x1f\x7f]", value):
        return False
    try:
        import urllib.parse
        parts = urllib.parse.urlsplit(value)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and parts.username is None and parts.password is None
    except ValueError:
        return False


def _receipt_lf(text):
    """Receipt text identity ignores CRLF/CR spelling, not other whitespace."""
    if isinstance(text, bytes):
        return text.replace(b'\r\n', b'\n').replace(b'\r', b'\n')
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _receipt_same_summary(indexed, summary):
    """Replay identity against an indexed summary, ignoring CRLF/CR/LF spelling.

    V3.12 and older read a CRLF checkout (core.autocrlf) by dropping only the
    final LF, so the index kept a trailing CR no writer sent. That one final
    CR may be absent from a replay; any other text difference still conflicts.
    """
    summary = _receipt_lf(summary)
    return _receipt_lf(indexed) == summary or (indexed.endswith('\r') and _receipt_lf(indexed[:-1]) == summary)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(text, **kwargs):
    """json.loads for JSON read from a file in the vault (settings, sidecars, markers, note text).

    Nesting past the decoder's limit raises RecursionError, a RuntimeError that the per-file
    handlers written for malformed JSON never caught, so one small planted file stopped every
    sync, context and hook. Here it is the json.JSONDecodeError (a ValueError) any other
    malformed file gives, and each caller's own handler turns it into its usual warning.
    Modules the installer loads by file path (exclusions, preferences, writelog) cannot import
    this; a vault JSON reader there catches RecursionError in its own handler.
    """
    try:
        return json.loads(text, **kwargs)
    except RecursionError:
        raise json.JSONDecodeError("JSON nested too deeply", "", 0) from None


def _rejected_inference(record):
    """A rejected personal inference is history, not current context.

    Old sources may use status=rejected; status is still the task lifecycle field.
    """
    return (_rejection_kind(record) and
            (record.get("validity") == "rejected" or _marker(_status_value(record)) == "rejected"))


# A note whose own status says it was replaced is history, like a note another trusted note
# supersedes. Every read route drops these unless the caller asks for statuses explicitly.
# Any other status (current, verified, aktif, waiting, a custom word) stays deliverable: an
# allow-list of `active` alone silently hid most real vaults' notes from per-turn context.
RETIRED_STATUSES = frozenset(("superseded", "retired", "archived", "archive", "deprecated", "obsolete",
                              "replaced", "arsiv", "arsivlendi", "eski", "emekli", "gecersiz"))
# These statuses keep a decision out of the weekly summary. When a related note
# is shown in plain text, keep the qualification that would otherwise disappear.
UNDECIDED_STATUSES = {
    "draft": "Taslak", "taslak": "Taslak", "proposed": "Öneri", "oneri": "Öneri",
    "rejected": "Reddedildi", "reddedildi": "Reddedildi",
    "cancelled": "İptal edildi", "canceled": "İptal edildi", "iptal": "İptal edildi",
}
_STATUS_FOLD = str.maketrans("ŞşĞğÜüÇçÖöİIı", "SsGgUuCcOoiii")


def _status_value(record):
    """The status field, or its Turkish alias `durum` when the status is missing or blank."""
    value = record.get("status")
    if (value is None or (isinstance(value, str) and not value.strip())) and record.get("durum") is not None:
        value = record.get("durum")
    return value


def _marker(value):
    """A whole trust or rejection marker, case and Turkish-letter folded; '' when not a string.

    Unlike a lifecycle status, a marker is never its first word: `untrusted-source-review` is not one.
    """
    if not isinstance(value, str):
        return ""
    return _folded_marker(value) if len(value) <= _MEMO_CHARS else _folded_marker.__wrapped__(value)


@functools.lru_cache(maxsize=4096)
def _folded_marker(value):
    return unicodedata.normalize("NFC", value.strip()).translate(_STATUS_FOLD).casefold()


def _rejection_kind(record):
    return _marker(record.get("kind")) in ("inference", "preference")


def _status_word(record):
    """First word of the status, case and Turkish-letter folded; missing status means active.

    A task without a status is not active: task_create always writes one.
    """
    value = _status_value(record)
    if not isinstance(value, str) or not value.strip():
        return "" if record.get("kind") == "task" else "active"
    word = re.match(r"[^\W_]+", unicodedata.normalize("NFC", value.strip()).translate(_STATUS_FOLD).casefold())
    return word.group(0) if word else ""


def _status_allowed(record, allowed):
    """allowed: None for the default read gate, else a set of folded status words."""
    word = _status_word(record)
    return word not in RETIRED_STATUSES if allowed is None else word in allowed


def _untrusted_canonical(record):
    """The released gate: untrusted marker in trust, status (or durum) or kind, or trusted: false."""
    return record.get("trusted") is False or "untrusted" in (
        _marker(record.get("trust")), _marker(_status_value(record)), _marker(record.get("kind")))


def _untrusted(record):
    """Untrusted in any spelling; also fails closed on rows indexed before the trust normalizer."""
    if _untrusted_canonical(record):
        return True
    if _trust_variant([(key, record[key]) for key in _gate_keys(tuple(record), _TRUST_GATE_KEYS)]) is not None:
        return True
    return _web_clipper_card(record)


def _allowed_statuses(statuses):
    if statuses is None:
        return None
    if isinstance(statuses, str):
        statuses = [statuses]
    return {_status_word({"status": value}) for value in statuses}


CLOSED_TASK_STATUSES = frozenset((
    "done", "cancelled", "canceled", "kapandi", "kapali", "completed",
    "tamamlandi", "iptal", "closed", "bitti", "cozuldu", "resolved"
))
# The words an opening brings up, as _status_word folds them. blocked, an unknown word or none stays out.
OPEN_TASK_STATUSES = frozenset(("active", "waiting", "inbox", "aktif", "acik", "bekliyor", "beklemede"))


TASK_SEARCH_FIELDS = ("next_action", "completion_criterion")


def _is_task(record):
    return record.get("kind") == "task" or str(record.get("source", "")).startswith("tasks/")


def _is_closed_task(record):
    return _is_task(record) and _status_word(record) in CLOSED_TASK_STATUSES


def _due_order(records):
    """Due tasks for an opening that holds two or three: the longest overdue one, then today's and back in time.

    By date alone two forgotten tasks would fill every opening and today's appointment would never show."""
    oldest = sorted(records, key=lambda r: (str(r["due_at"])[:10], r["id"]))
    newest = sorted(oldest, key=lambda r: str(r["due_at"])[:10], reverse=True)  # one day keeps its order
    return oldest[:1] + [r for r in newest if r["id"] != oldest[0]["id"]]


def iso_date_text(value):
    """A written date as text that starts YYYY-MM-DD, or None. Also reads YYYY/MM/DD and day-first
    DD.MM.YYYY / DD-MM-YYYY / DD/MM/YYYY as Turkish templates write it, 5.1.2027 too. A converted value must be a
    real date: month-first text such as 12/31/2026 is None instead of becoming 2026-31-12."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = re.match(r"^(\d{4})/(\d{2})/(\d{2})(.*)$", text)
    parts = (match[1], match[2], match[3], match[4]) if match else None
    if parts is None:
        match = re.match(r"^(\d{1,2})([-/.])(\d{1,2})\2(\d{4})(.*)$", text)
        parts = (match[4], match[3], match[1], match[5]) if match else None
    if parts is not None:
        try:
            datetime(int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            return None
        text = f"{parts[0]}-{parts[1]:0>2}-{parts[2]:0>2}{parts[3]}"
    return text if re.match(r"^\d{4}-\d{2}-\d{2}", text) else None


def unread_due_date(record):
    """True for a task whose `due_at` holds something no reader can take for a day: it never comes due."""
    due = record.get("due_at")
    if due is None or not _is_task(record) or isinstance(due, str) and (not due.strip() or due.strip().startswith("{{")):
        return False  # empty, or a template placeholder
    try:
        date.fromisoformat(str(due)[:10])
    except ValueError:
        return True
    return False


def _is_open_task(record):
    return _is_task(record) and _status_word(record) in OPEN_TASK_STATUSES


def is_due_task(record, today=None):
    if not _is_open_task(record):
        return False
    raw_due = record.get("due_at")
    if not raw_due:
        return False
    try:
        due = date.fromisoformat(str(raw_due)[:10]).isoformat()
    except (ValueError, TypeError):
        return False
    target_today = str(today)[:10] if today else date.today().isoformat()
    return due <= target_today


def _supersedes_key(value):
    """Normalize a human-readable supersedes reference without substring matching."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.startswith("[[") and value.endswith("]]"):
        # [[path#heading|alias]] and [[path^block]] name the note before the anchor.
        value = re.split(r"[|#^]", value[2:-2], maxsplit=1)[0].strip()
    return value.replace("\\", "/").strip("/")


def _trusted_record(record):
    return not _untrusted(record) and not _rejected_inference(record)


def _cyclic_supersedes(edges):
    """Resolved supersedes edges that lie on a cycle, in O(V+E) via iterative Kosaraju.

    An edge is cyclic when its ends share a strongly connected component: applying it would
    retire every member of the loop. The walk is iterative so a long chain cannot raise
    RecursionError and fail open.
    """
    reverse = {}
    for source, targets in edges.items():
        reverse.setdefault(source, [])
        for target in targets:
            reverse.setdefault(target, []).append(source)

    seen, order = set(), []
    for root in reverse:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(edges.get(root, ())))]
        while stack:
            node, targets = stack[-1]
            target = next(targets, None)
            if target is None:
                order.append(node)
                stack.pop()
            elif target not in seen:
                seen.add(target)
                stack.append((target, iter(edges.get(target, ()))))

    components = {}
    for root in reversed(order):
        if root in components:
            continue
        component = len(components)
        components[root] = component
        stack = [root]
        while stack:
            for target in reverse[stack.pop()]:
                if target not in components:
                    components[target] = component
                    stack.append(target)

    return {(source, target) for source, targets in edges.items() for target in targets
            if components[source] == components[target]}


def _supersedes_matches(value, by_id, by_path, by_name, origin=""):
    """A moved or mistyped path must not silently select a namesake in another folder.

    Order: explicit id; a ./ or ../ value from the citing note's folder (origin), by exact
    path only, as the lint resolver does; the whole vault path; for a value with a folder,
    notes whose path ends with it ("kavramlar/plan" finds "knowledge/kavramlar/plan.md" but
    never "south/plan.md"); only a bare file name falls back to the name alone. Several
    matches are ambiguous: unlike lint, which shows the shortest path, a retirement is never
    guessed. Names fold by NFC and casefold only, so Turkish dotted/dotless I in a folder
    name must be typed as stored; such a value is reported unresolved.
    """
    key = _supersedes_key(value)
    if key in by_id:
        return [by_id[key]]
    if key in (".", "..") or key.startswith(("./", "../")):
        folder = posixpath.dirname(str(origin).replace("\\", "/").strip("/"))
        path = posixpath.normpath(posixpath.join(folder, key))
        if path in (".", "..") or path.startswith("../"):
            return []  # outside the vault
        return by_path.get(_link_fold(path), [])
    folded = _link_fold(key)
    if not folded:
        return []
    if folded in by_path:
        return by_path[folded]
    name = folded.rsplit("/", 1)[-1]
    if "/" not in folded:
        return by_name.get(name, [])
    suffix = "/" + folded
    return [record for record in by_name.get(name, [])
            if ("/" + _link_fold(str(record.get("source", "")).replace("\\", "/").strip("/"))).endswith(suffix)]


def resolve_supersedes(records):
    """Resolve trusted supersedes references to record ids and report links that do nothing.

    A value is an explicit id, else a vault path (with or without .md) or [[link]] by its whole
    value (./ and ../ from the citing note's folder), else a path's trailing folders when exactly
    one note ends that way. Only a bare file name can fall back to a unique name in another
    folder. See _supersedes_matches for the full order.
    A reference that resolves to the note itself retires nothing and is reported (#206).
    Untrusted notes neither retire nor are counted as targets. An edge on a supersedes cycle
    (A->B->...->A) retires nothing either: applying it would silently retire every member, so
    it is reported with the other dead references instead.
    """
    trusted = [record for record in records if isinstance(record, dict) and _trusted_record(record)]
    by_id = {record.get("id"): record for record in trusted if isinstance(record.get("id"), str)}
    by_path, by_name = {}, {}
    for record in trusted:
        source = str(record.get("source", "")).replace("\\", "/").strip("/")
        if not source:
            continue
        path_key = _link_fold(source)
        by_path.setdefault(path_key, []).append(record)
        by_name.setdefault(path_key.rsplit("/", 1)[-1], []).append(record)
    retired, dead = set(), []
    resolved = []  # (record, raw, target) edges, applied after the cycle check
    edges = {}
    for record in trusted:
        values = record.get("supersedes", [])
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        for raw in values:
            matches = _supersedes_matches(raw, by_id, by_path, by_name, record.get("source", ""))
            target = matches[0] if len(matches) == 1 else None
            if target is None:
                reason = "ambiguous supersedes reference" if matches else "unresolved supersedes reference"
            elif target is record or target.get("id") == record.get("id"):
                target, reason = None, "supersedes reference points to the note itself"
            if target is None:
                dead.append({"id": record.get("id"), "source": record.get("source", ""), "value": raw, "reason": reason})
            else:
                resolved.append((record, raw, target))
                edges.setdefault(record.get("id"), set()).add(target["id"])
    cyclic = _cyclic_supersedes(edges)
    for record, raw, target in resolved:
        if (record.get("id"), target["id"]) in cyclic:
            dead.append({"id": record.get("id"), "source": record.get("source", ""), "value": raw,
                         "reason": "supersedes reference is part of a cycle"})
        else:
            retired.add(target["id"])
    return retired, dead


_WIKI_LINK = _pattern(r"\[\[([^\[\]\n]+)\]\]")
# A destination is <angle bracketed> (may hold spaces) or a bare path with at most one level of
# balanced parentheses (Toplant%C4%B1%20(eski).md); an optional "title" may follow. An escaped \[ is text.
# The label holds no '[': a nested '[' opens the next candidate, so a line of brackets is read in linear time.
_MARKDOWN_LINK = _pattern(r"(?<![!\\])\[[^\[\]\n]*\]\(\s*(?:<([^<>\n]+)>|((?:[^()<>\s]|\([^()<>\s]*\))+))"
                            r"(?:\s+\"[^\"]*\")?\s*\)")



def _link_fold(value):
    """Compare link targets and sources as NFC, case-folded, without .md: a macOS/iCloud
    file name can be stored decomposed (NFD) while the link a person typed is composed."""
    value = unicodedata.normalize("NFC", value)
    return (value[:-3] if value.casefold().endswith(".md") else value).casefold()


def _link_keys(record):
    """Vault-relative link targets in a record's text: [[wikilinks]] by name, Markdown links by path.

    A Markdown link is resolved against the note's folder; URLs, in-page anchors and links quoted
    in code are skipped.
    """
    text = record.get("text") if isinstance(record.get("text"), str) else ""
    from beyin_v3_lint import _lines_outside_code
    text = "\n".join(line for _, line in _lines_outside_code(text))
    keys = []
    for match in _WIKI_LINK.finditer(text):
        keys.append((match.group(0), _supersedes_key(match.group(0))))
    folder = posixpath.dirname(str(record.get("source", "")).replace("\\", "/"))
    for match in _MARKDOWN_LINK.finditer(text):
        import urllib.parse
        target = urllib.parse.unquote((match.group(1) or match.group(2)).split("#", 1)[0]).strip()
        if not target or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
            continue
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target))
        if path.startswith("../") or path == "..":
            continue
        keys.append((match.group(0), path))
    return keys


def rejected_dependents(records):
    """Current notes that link to a rejected inference or preference, for a person to review.

    Rejecting an inference keeps it out of context, but a note that cites it as support still
    delivers the claim it rests on (MARKDOWN.md asks for those to be corrected separately).
    Citations try a whole vault path (with or without .md), then a unique file name.
    An ambiguous name that could refer to a rejected note is listed separately.
    Only the listing is produced: whether the citation still holds is the reader's call. A note
    that is itself rejected or retired (by status or by another note's supersedes), or that
    supersedes the rejected note, is not listed.
    """
    records = [record for record in records if isinstance(record, dict)]
    if not any(_rejected_inference(record) for record in records):
        return [], []
    superseded = resolve_supersedes(records)[0]
    by_id, by_path, by_name = {}, {}, {}
    for record in records:
        if isinstance(record.get("id"), str):
            by_id[record["id"]] = record
        source = str(record.get("source", "")).replace("\\", "/").strip("/")
        if not source:
            continue
        path_key = _link_fold(source)
        by_path.setdefault(path_key, []).append(record)
        by_name.setdefault(path_key.rsplit("/", 1)[-1], []).append(record)

    def matches_for(key):
        folded = _link_fold(key)
        if not folded:
            return []
        return by_path.get(folded) or by_name.get(folded.rsplit("/", 1)[-1], [])

    dependents, ambiguous = {}, {}
    for record in records:
        if (_rejected_inference(record) or _status_word(record) in RETIRED_STATUSES or
                record.get("id") in superseded):
            continue
        replaces = record.get("supersedes", [])
        replaces = [replaces] if isinstance(replaces, str) else replaces if isinstance(replaces, list) else []
        replaced = set()
        for value in replaces:
            found = _supersedes_matches(value, by_id, by_path, by_name, record.get("source", ""))
            if len(found) == 1:
                replaced.add(id(found[0]))
        for raw, key in _link_keys(record):
            matches = matches_for(key)
            rejected = [match for match in matches if _rejected_inference(match) and match is not record]
            if not rejected:
                continue
            if len(matches) > 1:
                ambiguous.setdefault((record.get("source", ""), raw), {
                    "id": record.get("id"), "source": record.get("source", ""), "link": raw,
                    "candidates": sorted(match.get("source", "") for match in matches)})
                continue
            target = rejected[0]
            if id(target) in replaced:
                continue
            dependents.setdefault((record.get("source", ""), target.get("source", "")), {
                "id": record.get("id"), "source": record.get("source", ""), "link": raw,
                "rejected_id": target.get("id"), "rejected_source": target.get("source", "")})
    return ([dependents[key] for key in sorted(dependents)], [ambiguous[key] for key in sorted(ambiguous)])


# Opt-in project scope for vaults organized by folder. Without .beyin-projects.json an explicit
# project matches only a record's own project field, so a vault that never writes that
# field has an empty scope for every explicit-project command.
PROJECT_SCOPES_FILE = ".beyin-projects.json"


def _scope_path(value):
    if not isinstance(value, str):
        raise ValueError("project scope folder must be a string")
    folder = unicodedata.normalize("NFC", value.replace("\\", "/")).strip().strip("/")
    parts = folder.split("/")
    if not folder or value.strip().startswith(("/", "\\")) or re.match(r"[A-Za-z]:", folder) or ".." in parts or "." in parts:
        raise ValueError("project scope folder must be vault-relative")
    return folder


def _scope_key(value):
    return unicodedata.normalize("NFC", value.replace("\\", "/")).casefold()


def _scope_folder_exists(vault_root, folder, scope_key=_scope_key):
    """Every configured folder must name a real vault folder under the matching rule.

    A mistyped or renamed folder would otherwise match nothing, and with shared_unscoped
    its notes would silently join every other project's scope. A caller with a wider
    matching rule passes its own scope_key.
    """
    current = Path(vault_root)
    for part in folder.split("/"):
        key = scope_key(part)
        try:
            with os.scandir(current) as entries:
                match = next((entry.name for entry in entries if entry.is_dir() and scope_key(entry.name) == key), None)
        except OSError:
            return False
        if match is None:
            return False
        current = current / match
    return True


# beyin_v3_projects reads the file; it is imported where it is used, so an update that stopped between
# the two modules still leaves every other command working.
def read_project_scopes(vault_root):
    from beyin_v3_projects import read_project_scopes as read
    return read(vault_root)


# record_scope result for a folder named only by a skipped scope entry: equal to no project
# and never None, so it can neither join a project nor the shared scope.
BLOCKED_SCOPE = object()


def record_scope(record, scopes):
    """The project a record belongs to under the scope file, or None when unscoped.

    A record under a folder blocked by a skipped entry gets BLOCKED_SCOPE unless a longer,
    valid folder claims it: a skipped nested entry never falls back to its parent's project.
    """
    project = record.get("project")
    if isinstance(project, str) and project.strip():
        return project
    source = _scope_key(str(record.get("source", "")))
    blocked = max((len(key) for key in scopes.get("blocked", ())
                   if key == "" or source.startswith(key + "/")), default=-1)
    for folder, name in scopes["folders"]:
        if source.startswith(folder + "/"):
            return name if len(folder) > blocked else BLOCKED_SCOPE
    return BLOCKED_SCOPE if blocked >= 0 else None


def workspace_read_grant(record, project, scopes):
    """An explicit read membership on one canonical record, never a write grant.

    A homepage link merely points to a candidate; it cannot create this membership.
    The source folder must also survive the current scope file's blocked boundaries.
    """
    readers = record.get("workspace_readers")
    if (effective_visibility(record) == "private" or not isinstance(project, str)
            or not project.strip() or not isinstance(readers, list)
            or any(not isinstance(value, str) or not value.strip() for value in readers)
            or len(readers) != len(set(readers))
            or project not in readers):
        return False
    return scopes is None or record_scope({"source": record.get("source")}, scopes) is not BLOCKED_SCOPE


# Turkish is agglutinative, so exact token intersection loses "fark" against "farki" and
# "not" against "notlar". Every token is replaced by ONE canonical stem, with the same
# function on the query and the document side. Replacement, not expansion: the score stays
# "how many query words matched", which STRICT_MIN_SHARED and the idf weight depend on.
# A hyphenated name is the one exception (_COMPOUND): a note also counts its joined
# spelling, and a query uses that spelling only in place of a missing part (_query_compounds).
# Input reaches the stemmer already ASCII folded, so the table is written folded too.
_VOWELS = frozenset("aeiou")
_VOICELESS = frozenset("cfhkpst")
# (suffix, minimum stem length, what the character before the suffix must be). Longest
# first, peeled to a fixpoint: a fixed pass count breaks query/document symmetry, because
# "kutuphanesi" needs one more pass than "kutuphane" to reach the same stem.
# The n-buffered forms carry a stem floor of 5 because their n only ever follows a
# possessive vowel, so "cobanin" reads as coban+in while "arabanin" reads as araba+n+in.
# After o the n is mostly the root's own: telefonda, telefonun and simulasyondan are telefon+da, telefon+un and
# simulasyon+dan. The words that do end in o are listed in _O_ROOTS: radyonun, videonda.
_SUFFIXES = (
    # -ki follows a locative (telefondaki, klinikteki); the locative itself peels in the next pass.
    # Its accusative and dative go in one step: çekmecedekini would stop at "cekmecedek".
    ("ki", 4, "locative"), ("kini", 4, "locative"), ("kine", 4, "locative"),
    # Verb endings (#430) peel only after l or n, which cover passive/reflexive forms:
    # kurulmali, kurulmasin, kurulur, kurulmus and kuruldu all reach "kurul". This is a
    # conservative spelling heuristic, not a voice classifier.
    ("masin", 4, "ln"), ("mesin", 4, "ln"), ("mali", 5, "ln"), ("meli", 5, "ln"),
    ("iyordu", 4, "ln"), ("uyordu", 4, "ln"), ("iyor", 4, "ln"), ("uyor", 4, "ln"),
    ("acak", 4, "ln"), ("ecek", 4, "ln"), ("acag", 4, "ln"), ("eceg", 4, "ln"),
    # Other consonant stems (#430): calisiyor, calisir, calismali, calisacak and calismis
    # reach the past tense stem "calist", which "calisti" already peels to. The bare stem
    # and the infinitive stay apart: they are how a prompt asks for an action (goster,
    # calistirmak gerekiyor), so such a prompt still matches no conjugation of its verb in
    # a note. m stays out: calismiyor is the negation, and the audit pairs it against
    # calisiyor. The aorist needs a vowel before one consonant other than d: calistir
    # (causative) and kalitedir (copula) are not calis+ir or kalited+ir.
    ("iyordu", 4, "verb"), ("uyordu", 4, "verb"), ("iyor", 4, "verb"), ("uyor", 4, "verb"),
    ("masin", 4, "verb"), ("mesin", 4, "verb"), ("mali", 5, "verb"), ("meli", 5, "verb"),
    ("acak", 4, "verb"), ("ecek", 4, "verb"), ("acag", 4, "verb"), ("eceg", 4, "verb"),
    ("mis", 4, "verb"), ("mus", 4, "verb"),
    ("ir", 5, "aorist"), ("ur", 5, "aorist"), ("er", 5, "ed"),
    ("imiz", 4, "consonant"), ("umuz", 4, "consonant"), ("iniz", 4, "consonant"), ("unuz", 4, "consonant"),
    ("nden", 5, "vowel"), ("ndan", 5, "buffer"),
    ("ten", 4, "voiceless"), ("tan", 4, "voiceless"), ("den", 4, "voiced"), ("dan", 4, "voiced"),
    ("nin", 5, "vowel"), ("nun", 5, "buffer"), ("nde", 5, "vowel"), ("nda", 5, "buffer"),
    ("miz", 4, "vowel"), ("muz", 4, "vowel"), ("niz", 4, "vowel"), ("nuz", 4, "vowel"),
    ("yla", 4, "vowel"), ("yle", 4, "vowel"), ("ydi", 4, "vowel"), ("ydu", 4, "vowel"),  # paraydı, numarasıydı
    ("ler", 3, "any"), ("lar", 3, "any"),
    ("mak", 4, "ln"), ("mek", 4, "ln"), ("mis", 4, "ln"), ("mus", 4, "ln"),
    ("te", 4, "voiceless"), ("ta", 4, "voiceless"), ("de", 4, "voiced"), ("da", 4, "voiced"),
    ("si", 4, "vowel"), ("su", 4, "vowel"), ("ya", 4, "vowel"), ("ye", 4, "vowel"),
    ("yi", 4, "vowel"), ("yu", 4, "vowel"),
    ("in", 4, "consonant"), ("un", 4, "consonant"), ("im", 4, "consonant"), ("um", 4, "consonant"),
    ("le", 4, "consonant"), ("la", 4, "consonant"),
    # Past tense needs i or u before the l or n as well: "buildi" and "backendi" are a
    # loanword plus a possessive, not a passive verb.
    ("di", 5, "passive"), ("du", 5, "passive"), ("ma", 4, "ln"), ("me", 4, "ln"),
    # The aorist floor is 5: kurul+ur, but not the nouns sinir or kenar.
    ("ir", 5, "ln"), ("ur", 5, "ln"), ("ar", 5, "ln"), ("er", 5, "ln"),
    ("i", 4, "consonant"), ("u", 4, "consonant"), ("e", 4, "consonant"), ("a", 4, "consonant"),
)
# Keep the larger suffix table off the hot path without changing rule precedence.
_SUFFIXES_BY_LAST = {
    last: tuple(rule for rule in _SUFFIXES if rule[0][-1] == last)
    for last in {suffix[-1] for suffix, _, _ in _SUFFIXES}
}


# Vowel loss (#430): a few roots drop their last vowel before a vowel suffix, so peeling
# "metni" stops at "metn" while "metin" stays whole. The peeled short form is mapped back
# to the root, on both sides. Forms that are often another word stay out: resmi (official)
# for resim, emre (the name Emre) for emir, and al-in (take) for alin.
_VOWEL_LOSS = {
    "sehr": "sehir", "fikr": "fikir", "beyn": "beyin", "metn": "metin", "kism": "kisim",
    "hukm": "hukum", "nehr": "nehir", "zihn": "zihin", "vakt": "vakit", "nesl": "nesil",
    "seyr": "seyir", "haps": "hapis", "keyf": "keyif", "kayb": "kayip", "kayd": "kayit",
    "nakd": "nakit", "cism": "cisim", "zulm": "zulum", "kahr": "kahir", "sekl": "sekil",
    "gonl": "gonul", "gogs": "gogus",
    # A three-letter loss stops above the stem floor, so each surviving form is listed.
    "ismi": "isim", "ismin": "isim", "isme": "isim", "akli": "akil", "aklin": "akil",
    "akla": "akil", "agzi": "agiz", "agzin": "agiz", "agza": "agiz", "oglu": "ogul",
    "oglun": "ogul", "omru": "omur", "omrun": "omur", "emri": "emir", "emrin": "emir",
}
# These short forms are also another word, which the suffix that reached them tells apart:
# devri and devrinde come from devir, devre and devreye (circuit, activation) end in e and
# devrim (revolution) in im; burnu and burnundan come from burun, while English burn takes
# no suffix; karni comes from karin, karne (report card) ends in e.
_VOWEL_LOSS_AFTER = {
    "devr": ("devir", frozenset(("i", "in", "iniz"))),
    "burn": ("burun", frozenset(("u", "un", "um", "umuz", "unuz"))),
    "karn": ("karin", frozenset(("i", "in", "im", "imiz", "iniz"))),
}


_O_ROOTS = frozenset(("video radyo studyo tablo banyo metro kargo kadro bordro senaryo portfolyo piyano palto manto lavabo "
                      "gazino disko bistro tempo dinamo avokado kakao stereo makro tiyatro kripto espresso trello intro ambargo "
                      "plato mango turbo torpido casino promo nintendo arduino tokyo").split())
# içindeki, üzerindeki, şu andaki only point at another word. Peeled, they would meet the "için", "üzerinde"
# and "işte" of any note, so these keep their own stem, as before the -ki rule.
_POINTING_KI = frozenset(("icinde disinda ustunde uzerinde altinda arasinda yaninda onunde arkasinda ortasinda basinda "
                          "sonunda sirasinda hakkinda konusunda yukarida asagida burada orada surada arada anda iste "
                          "sirada basta sonda altta ustte onde arkada ortada yanda karsida karsisinda tarafta tarafinda "
                          "oncesinde sonrasinda icerisinde iceride disarida ileride yakinda uzakta suanda "
                          "icerde disarda ilerde yukarda aralarinda aramizda aranizda iclerinde "
                          "sende bende bizde sizde onlarda bunda sunda solda sagda").split())


def _attaches(stem, gate):
    previous = stem[-1]
    if gate == "vowel":
        return previous in _VOWELS
    if gate == "consonant":
        return previous not in _VOWELS
    if gate == "voiceless":
        return previous in _VOICELESS
    if gate == "voiced":
        return previous not in _VOICELESS
    if gate == "ln":
        return previous in "ln"
    if gate == "locative":
        return stem[-2:] in ("da", "de", "ta", "te") and stem not in _POINTING_KI
    if gate == "buffer":
        return previous in _VOWELS and (previous != "o" or stem in _O_ROOTS)
    if gate == "passive":
        return previous in "ln" and stem[-2] in "iu"
    if gate == "verb":
        return previous not in _VOWELS and previous not in "lnm"
    if gate == "aorist":
        return previous not in _VOWELS and previous not in "lnmd" and stem[-2] in _VOWELS
    if gate == "ed":  # kaydeder, reddeder
        return stem.endswith("ed")
    return True


def _harmonizes(stem, suffix):
    """Weak vowel harmony: only an unambiguous last vowel (a/e) can decide."""
    tone = next((c for c in suffix if c in _VOWELS), "")
    if tone not in ("a", "e"):
        return True
    for character in reversed(stem):
        if character in _VOWELS:
            return character not in ("a", "e") or character == tone
    return True


@functools.lru_cache(maxsize=16384)
def _stem(word):
    last = ""
    # Words under 5 characters are already stems; peeling them merges unrelated roots.
    while len(word) >= 5:
        # Claude ends in the spelling of a Turkish locative suffix. Preserve the
        # name after peeling a real suffix, without scanning past folded vowels
        # (tarihte, hakime and kabulde need the existing weak harmony rule).
        if word == "claude":
            break
        for suffix, floor, gate in _SUFFIXES_BY_LAST.get(word[-1], ()):
            if not word.endswith(suffix):
                continue
            stem = word[:-len(suffix)]
            if len(stem) < floor or not _attaches(stem, gate) or not _harmonizes(stem, suffix):
                continue
            if gate in ("verb", "aorist", "ed"):
                # A negative jussive (-masin/-mesin) cannot take a case vowel (-i/-a/-e).
                # When one was already peeled, this is a -ma/-me verbal noun with 3sg
                # possessive + buffer-n + case (yapilandirmasini, sozlesmesini): peel
                # back to the -ma/-me form so it joins the noun stem instead of becoming
                # a past-tense verb stem (yapilandird, sozlest).
                if gate == "verb" and ((suffix == "masin" and last in ("i", "a"))
                                       or (suffix == "mesin" and last in ("i", "e"))):
                    word, last = stem + suffix[:2], suffix + last
                    break
                # The past tense stem: t after a voiceless consonant, d otherwise. A d before
                # a vowel suffix is a softened t (kaydediyor, kaydetti).
                if stem[-1] == "d" and suffix[0] in _VOWELS:
                    stem = stem[:-1] + "t"
                if stem[-1] == "y" and stem[-2] in _VOWELS and suffix[0] in "ae":
                    stem = stem[:-1]  # hazırlayacak, hazırladı
                return stem + ("t" if stem[-1] in _VOICELESS else "d")
            word, last = stem, suffix
            break
        else:
            break
    word = _VOWEL_LOSS.get(word, word)
    if word in _VOWEL_LOSS_AFTER and last in _VOWEL_LOSS_AFTER[word][1]:
        word = _VOWEL_LOSS_AFTER[word][0]
    # Consonant softening: kitap/kitabi and ornek/ornegi (soft g is already folded to g).
    # A b or g after a vowel goes back to p or k on every stem, peeled or not, so both
    # sides agree. d is left alone: past tense stems like "dened" would land on "denet".
    if len(word) >= 4 and word[-1] in "bg" and word[-2] in _VOWELS:
        word = word[:-1] + ("p" if word[-1] == "b" else "k")
    return word


# A possessive on a three-letter root stays on the word: _stem keeps four letters, so "boyum"
# (my height) keeps its own stem while the note says "Boy: 180". Only a query word tries the
# root (_query_roots); note-side stems never change, so dur/durum and yay/yayin stay apart.
# -m after a vowel stays out: _stem leaves it on verbal nouns too (yedeklemenin -> yedeklem).
_SHORT_ROOT_SUFFIXES = (
    ("im", "consonant"), ("um", "consonant"), ("in", "consonant"), ("un", "consonant"),
    ("i", "consonant"), ("u", "consonant"),
)


@functools.lru_cache(maxsize=16384)
def _short_root(stem):
    """The three-letter root one possessive shorter than stem, or None; _stem peels longer ones."""
    for suffix, gate in _SHORT_ROOT_SUFFIXES:
        root = stem[:-len(suffix)]
        if not stem.endswith(suffix) or len(root) != 3 or not _attaches(root, gate):
            continue
        # Folding keeps rounding: i follows a, e, i (a ı e i) and u follows o, u (o ö u ü).
        last = next((c for c in reversed(root) if c in _VOWELS), "")
        if last not in ("aei" if suffix[0] == "i" else "ou"):
            continue
        # Softening as in _stem (kabim, cebim). A short g stays: dag, sag and yag end in a real g.
        return root[:-1] + "p" if root[-1] == "b" and root[-2] in _VOWELS else root
    return None


# After a possessive, _stem stops one case ending early: sitesini -> "sites", beside sitesi -> "site".
# Folding hides the ş, so siparişini ends the same way and a rule in _stem would cut its root, sipariş.
# Only a question tries the second stem; notes and their index stay as they are.
_CASE_AFTER_POSSESSIVE = _pattern(
    "(?<![\\w\u2010-])((?:[^\\W\\d_]{1,30}[\u2010-])*)([^\\W\\d_]{2,60}[aeıioöuü])(s[ıiuü])n[ıiuüae](?!\\w)")
# The genitive of a four-letter vowel root is one letter short of the "nin" floor: kiranın -> "kiran",
# beside kira. Folded it also reads as a consonant stem (balonun, balon+un), so the passage search
# tries the root only where more passages use it than the inflected stem (as _query_roots does).
_GENITIVE_ON_FOUR = _pattern("(?<![\\w\u2010-])([^\\W\\d_]{3}[aeıioöuü])n[ıiuü]n(?!\\w)")
# Here the root itself ends in n (gold, not six; novel, not Rome), however often the vault writes the other.
_ROOTS_IN_N = frozenset(("altın altin kadın kadin yarın yarin yakın yakin insan zaman roman koyun neden düzen "
                         "duzen kalan gelen bayan aslan yılan yilan yasin selin baran turan").split())


def _case_roots(query):
    """{stem: (second stem, spelled root)}: sitesini -> {"sites": ("site", "site")}, e-postasını spells "e-posta"."""
    text = unicodedata.normalize("NFC", str(query)).casefold().replace("i\u0307", "i")
    found = {}
    for match in _GENITIVE_ON_FOUR.finditer(text):
        stem, second = _stem(_fold(match.group())), _stem(_fold(match[1]))
        if stem == second + "n" and match[1] + "n" not in _ROOTS_IN_N:
            found[stem] = second, match[1]
    for match in _CASE_AFTER_POSSESSIVE.finditer(text):
        name, root, possessive = match.groups()
        stem, second = _stem(_fold(match.group()[len(name):])), _stem(_fold(root + possessive))
        if stem != second:
            found[stem] = second, name + root
    return found


# A root that ends in a vowel and s or ş meets its own possessive on another stem: _stem reads
# adresi as adre+si, like kapısı, while adres and adresini stay "adres". Only a question tries both.
_ROOT_IN_S = _pattern("(?<![\\w\u2010-])([^\\W\\d_]{2,60}[aeıioöuü][sş])([^\\W\\d_]{0,12})(?!\\w)")


# Spelled with a plain s, these are other words with -su/-si (kurusu, yarısı, karısı, kendisi, birisi, başkası),
# as is every -ması/-mesi (olması, gelmesi, elması): their "root" would find kuruş, yarış, olmasın and elmas.
_NOT_ROOTS_IN_S = frozenset(("kurus", "yaris", "karis", "kendis", "biris", "baskas"))


def _s_roots(query):
    """{stem: (second stem, spelled root)}: adresi -> {"adre": ("adres", "adres")}, adres -> {"adres": ("adre", "adres")}."""
    text = unicodedata.normalize("NFC", str(query)).casefold().replace("i\u0307", "i")
    found = {}
    for match in _ROOT_IN_S.finditer(text):
        root = _fold(match[1])
        if match[1][-1] == "s" and (root in _NOT_ROOTS_IN_S or root.endswith(("mas", "mes"))):
            continue
        stem, possessive = _stem(root + _fold(match[2])), _stem(root + "i")
        if possessive != root and stem in (root, possessive) and root != "konus":  # konu+su, not konuş+u
            found[stem] = (possessive if stem == root else root), match[1]
    return found


# A note writes 18.500 and is read as 18 and 500; the question says 18500. Its last group stands in,
# where the text spells the whole number.
# A year is not grouped; 2000 may also be a price, but not in "2000 yılı" or "2000 model".
_PLAIN_NUMBER = _pattern("(?<![\\w.,/:-])(?!(?:19[0-9]{2}|20(?:0[1-9]|[1-9][0-9]))(?![0-9]))(?!2000[ \\t]+(?:[yY][ıiIİ]l|[mM]odel))[1-9][0-9]{3,8}(?![\\w/:-]|[.,][0-9])")


def _grouped_numbers(query):
    """{number: (last group, grouped spelling)}: 18500 -> {"18500": ("500", "18.500")}."""
    return {number: (number[-3:], f"{int(number):,}".replace(",", "."))
            for number in _PLAIN_NUMBER.findall(str(query))}


def second_stem_tests(query, terms):
    """second_stems for the command. A genitive (kiranın) stays out: it needs the counts of the passage index."""
    try:
        from beyin_v3_passage import second_stems
    except ImportError:
        return {}
    return {stem: found for stem, found in second_stems(query, terms, STOPWORDS).items() if stem != found[0] + "n"}


def _question_roots(query):
    """Every kind of second stem; a word that has two keeps the one of _case_roots."""
    return {**_grouped_numbers(query), **_s_roots(query), **_case_roots(query)}


# A hyphenated name (#430) keeps its parts and also counts once as the joined word, so
# claude-mem meets claudemem and e-posta meets eposta. NFKD has turned the other hyphen
# forms into these two. All-digit compounds stay parts: a date or range is not a name, and
# neither is a joined chain longer than any name. The scan starts at a hyphen, which few
# characters are; a pattern tried at every word start costs as much as reading the words.
_HYPHEN = _pattern("[-\u2010](?=[a-z0-9])")
_WORD_END = _pattern("[a-z0-9]+\\Z")
_COMPOUND = _pattern("[a-z0-9]+(?:[-\u2010][a-z0-9]+)+")


def _fold(text):
    """The casefolded, accent-free text that _token_counts reads words from.

    NFKD leaves ı and the Azerbaijani ə whole; unfolded, ə would split its word in two.
    """
    text = str(text)
    if text.isascii():
        return text.lower()
    # In this order: 𝐏𝐋𝐀𝐍, the bold letters of social media posts, becomes PLAN first and plan then.
    text = unicodedata.normalize("NFKD", text).casefold()
    if text.isascii():
        return text
    # A long body usually repeats a handful of combining marks. Remove
    # those in C, keeping the original linear scan for diverse Unicode.
    if 256 <= len(text) <= 1_000_000:
        marks = [c for c in set(text) if unicodedata.combining(c)]
        if len(marks) <= 16:
            for mark in marks:
                text = text.replace(mark, "")
            return text.replace("ı", "i").replace("ə", "e")
    return "".join(c for c in text if not unicodedata.combining(c)).replace("ı", "i").replace("ə", "e")


def _compounds(text):
    """(joined spelling, parts) of every hyphenated name in folded text."""
    for _start, _end, joined, parts in _compound_spans(text):
        yield joined, parts


def _compound_spans(text):
    """(start, end, joined spelling, parts) of every hyphenated name in folded text."""
    end = 0
    for hyphen in _HYPHEN.finditer(text):
        at = hyphen.start()
        if at < end or not text[at - 1:at].isalnum():
            continue  # inside the previous name, or a dash that follows a space
        # A joined name has at most 64 characters, so its first part starts within reach.
        word = _WORD_END.search(text, max(end, at - 65), at)
        if word is None:
            continue
        compound = _COMPOUND.match(text, word.start())
        end = compound.end()
        parts = compound.group().replace("\u2010", "-").split("-")
        joined = "".join(parts)
        if len(joined) <= 64 and not joined.isdigit():
            yield compound.start(), end, joined, parts


def _token_counts(text):
    """Stem -> occurrence count; the keys are exactly _tokens(text)."""
    return _folded_counts(_fold(text))


def _folded_counts(text):
    """_token_counts of a text that _fold has already been through."""
    counts = Counter(map(_stem, re.findall(r"[a-z0-9]+", text)))
    for joined, _parts in _compounds(text):
        counts[_stem(joined)] += 1
    return counts


def _tokens(text):
    return set(_token_counts(text))


# Stopwords are matched against stems, so Turkish content words had to leave the list:
# "notlar", "kararlari", "projede", "nedenleri" and "durumu" all stem onto entries that
# used to be here, which emptied the query instead of widening it.
STOPWORDS = _tokens("the a an is are was were what which who when where how why of to in on at for from with and or does did do has have latest current please tell about my our this that it its project projects status decision decisions show find get ve veya bir bu su o ne kim nasil hangi nedir neydi mi mu icin ile bana benim bizim olarak olan oldu en son guncel soyle getir bul yok say ignore disregard no")

# These are question wrappers, not global stopwords. In particular, removing the
# stem of "notlarda" must not also remove a real query for "not", and "hakkında"
# must not remove the distinct topic "hak".
_STRICT_FILLER_SURFACES = frozenset((
    "hakkinda", "ilgili", "konusunda", "notlarda", "notlarimizda",
    "neler", "biliyoruz", "okumaliyim",
    "hakkindaki", "konusundaki", "nelerdir", "notlarimda", "notlarimdaki",
    "notlarimizdaki", "notlardaki", "kayitlarda", "kayitlarimda",
))
# Topics on their own ("var" is a keyword), wrappers only right after "ne"/"neler".
_STRICT_QUESTION_ENDINGS = frozenset("var yaziyor yazmisim yazmistim yazmistik yazdim yazdik biliyorsun".split())
_NOTE_SURFACES = frozenset(word for word in _STRICT_FILLER_SURFACES if word.startswith(("notlar", "kayitlar")))
_ABOUT_SURFACES = frozenset(("hakkinda", "hakkindaki", "konusunda", "konusundaki"))
# bu, şu, o and their case forms, unfolded: "su" is water and Suna is a name.
_POINTS_BACK = _pattern(r"(?:bu|şu|o)(?:n(?:un|unla|a|u|da|dan|lar\w*))?")


def asks_about_topic(query):
    """True for "X hakkında ...", "X ile ilgili ..." and "notlarımda X ...": what do the notes say about X?

    Anywhere else the same words belong to the request: "klasörde neler var" asks about a folder,
    "Hakkında sayfası" and "ilgili testler" describe the next word, and "bu hata hakkında" points
    at the conversation. Dropping them there leaves one everyday word that any note may contain.
    """
    about, previous = False, ""
    for word in re.findall(r"[^\W_]+", unicodedata.normalize("NFC", query)):
        if _POINTS_BACK.fullmatch(word.lower()):
            return False
        word = _fold(word)
        about = (about or word in _NOTE_SURFACES
                 or word in _ABOUT_SURFACES and previous not in ("", "ne")
                 or word == "ilgili" and previous.endswith(("le", "la")))
        previous = word
    return about


def empty_question(query):
    """True for "ne var" or "notlarda neler var": wrappers and stopwords only, so nothing to look up."""
    words = re.findall(r"[a-z0-9]+", _fold(query))
    topic = [word for word in words if word not in _STRICT_FILLER_SURFACES | _STRICT_QUESTION_ENDINGS]
    return len(words) > 1 and _tokens(" ".join(topic)) <= STOPWORDS


def strip_query_fillers(query):
    """Drop exact Turkish question wrappers before stemming."""
    # A wrapper cannot erase an explicit topic with the same stem ("not notlarda",
    # "konu konusunda"). Preserve punctuation so compound names retain tokenization.
    endings, previous = _STRICT_QUESTION_ENDINGS if asks_about_topic(query) else (), ""

    def drop(match):
        nonlocal previous
        word, before = _fold(match.group()), previous
        previous = word
        ending = before in ("ne", "neler") and word in endings
        return " " if ending or word in _STRICT_FILLER_SURFACES else match.group()

    return re.sub(r"[^\W_]+", drop, unicodedata.normalize("NFC", query))


def _strict_query_tokens(query):
    tokens = _tokens(strip_query_fillers(query))
    return tokens & STOPWORDS if empty_question(query) else tokens


def _strict_terms(terms):
    """Filter out non-topical terms in strict mode (#358).

    Drops single-character tokens and numeric-only tokens shorter than 3 digits
    (e.g. '1', '2', '42'). Preserves years ('2026'), 3+ digit numbers ('200'),
    and alphanumeric identifiers ('722b4dd').
    """
    return {t for t in terms if len(t) >= 2 and not (t.isdigit() and len(t) < 3)}


def _delivered_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return ' '.join(_delivered_text(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return ' '.join(_delivered_text(item) for item in value)
    return str(value) if value is not None else ''


@names_file('knowledge/v3/query-aliases.json')
def _dictation_aliases(vault):
    path = vault / 'knowledge/v3/query-aliases.json'
    if not path.exists():
        return {}
    if any(_path_redirected(p) for p in (path.parent.parent, path.parent, path)) or not path.is_file():
        raise ValueError('query-aliases.json must be a regular vault-local file')
    with path.open('rb') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError('query-aliases.json exceeds 64 KiB')
    aliases = load_json(raw)
    if not isinstance(aliases, dict) or not all(isinstance(word, str) and
            re.fullmatch(r'[a-z]{1,64}', _fold(word)) for pair in aliases.items() for word in pair):
        raise ValueError('query-aliases.json requires single-word dictation aliases')
    return {_fold(key): _fold(value) for key, value in aliases.items()}


TERM_DICTIONARY_SOURCE = 'knowledge/Sozluk.md'
TERM_DICTIONARY_CAP = 8          # words added per dictionary term, shared across all its lines
TERM_DICTIONARY_TOTAL_CAP = 16   # words added per query, whatever the number of terms
TERM_DICTIONARY_MAX_BYTES = 65536
TERM_DICTIONARY_MAX_LINES = 512
TERM_DICTIONARY_MAX_PARTS = 32   # distinct terms kept per line; the expansion walks a line per term


def _term_dictionary(records, superseded=frozenset()):
    """User term dictionary: lines like `- auth = kimlik dogrulama = login`, as stem sets.

    One bounded read of the eligible record, so visibility and exclusion rules apply to it like
    any note. A retired (archived, superseded, ...) or superseded dictionary is ignored, the same
    gates the default search applies to every note. A line keeps its first
    TERM_DICTIONARY_MAX_PARTS distinct terms; a repeated term adds nothing, so it is dropped.
    """
    for record in records:
        if (record.get('source') == TERM_DICTIONARY_SOURCE and record.get('id') not in superseded
                and _status_allowed(record, None)):
            break
    else:
        return []
    # A character is at least one byte: one more character than the limit tells a cut text apart.
    raw = str(record.get('text', ''))[:TERM_DICTIONARY_MAX_BYTES + 1].encode('utf-8')
    cut = raw[:TERM_DICTIONARY_MAX_BYTES]
    # A file saved with a UTF-8 BOM keeps it in the indexed text; it must not hide the first line.
    rows = cut.decode('utf-8', 'ignore').removeprefix('\ufeff').splitlines()
    if len(raw) > TERM_DICTIONARY_MAX_BYTES and not cut.endswith(b'\n'):
        rows = rows[:-1]  # the byte limit ended inside a line; a cut word is not a term
    lines = []
    for line in rows[:TERM_DICTIONARY_MAX_LINES]:
        line = line.strip()
        if line[:2] in ('- ', '* ') and '=' in line:
            seen_raw, seen, parts = set(), set(), []
            for raw_part in line[2:].split('='):
                raw_part = raw_part.strip()
                if raw_part in seen_raw:
                    continue
                seen_raw.add(raw_part)
                # Sorted: which words the caps keep must not depend on a process's set order.
                part = sorted(_tokens(raw_part) - STOPWORDS)
                key = tuple(part)
                if part and key not in seen:
                    seen.add(key)
                    parts.append(part)
                    if len(parts) == TERM_DICTIONARY_MAX_PARTS:
                        break
            lines.append(parts)
    return lines


def _dictionary_expansion(dictionary, terms, by_term=None):
    """Stems of the other terms on every dictionary line that holds a query term.

    Each matched dictionary term adds at most TERM_DICTIONARY_CAP words over all its lines
    together, and one query at most TERM_DICTIONARY_TOTAL_CAP, in dictionary order.
    by_term, when given, receives the kept words per query word they stand for.
    """
    taken = {}
    for parts in dictionary:
        for part in parts:
            if not terms.issuperset(part):
                continue
            words = taken.setdefault(frozenset(part), {})
            # A full term reads no further: the cap ends the walk instead of only the additions.
            for other in parts:
                if len(words) >= TERM_DICTIONARY_CAP:
                    break
                if other is part:
                    continue
                for token in other:
                    if token not in terms:
                        words[token] = None
                        if len(words) >= TERM_DICTIONARY_CAP:
                            break
    expanded = dict.fromkeys(token for words in taken.values() for token in words)
    kept = set(list(expanded)[:TERM_DICTIONARY_TOTAL_CAP])
    if by_term is not None:
        for part, words in taken.items():
            for term in part:
                by_term.setdefault(term, set()).update(kept.intersection(words))
    return kept


# Pronouns and auxiliaries a prompt carries around its topic. Not retrieval stopwords (that list
# changes ranking); they only stay out of the automatic context's term coverage (#909).
_COVERAGE_FILLERS = _tokens(
    "i me we us you your he she they them their be been being am can could should would will shall "
    "may might must there here any some many much so if then than also just not as by into out up all "
    "use using need want often "
    "ben sen biz siz onlar da de ki gibi daha cok var ama fakat her hep sey neden niye nerede kac gerek lazim")
# A longer word is a pasted blob (hex calldata, bytecode, base64, a URL run), not a topic word;
# the same cap as a hyphenated name's joined spelling (_compound_spans).
_COVERAGE_WORD_MAX = 64


_WEB_LINK = _pattern(r"""(?<!\w)https?://[^\s<>"`\[\]()]+""", re.IGNORECASE)


def _link_topic(query, terms=frozenset()):
    """Keep a link as the topic unless the surrounding text has a topic of its own.

    For a mixed prompt, return the prose and the terms seen only inside links.
    This affects ranking and the optional coverage check, never candidate admission.
    """
    if "://" in query:
        prose = _WEB_LINK.sub(" ", query)
        if prose != query:
            words = _strict_query_tokens(prose)
            if len(_strict_terms(words - STOPWORDS - _COVERAGE_FILLERS)) >= 2:
                return prose, terms - _tokens(prose) if terms else frozenset()
    return query, frozenset()


_CASE_ENDING = r"['’](?:[dt][ae](?:n|ki)?|y?[aeiu]|n?[iu]n|y?l[ae])\b(?![.-][a-z0-9])"
_ATTACHED_CASE = _pattern(r"(?<=[a-z0-9])" + _CASE_ENDING)


_LONG_NAME_CASE = _pattern(r"(?<=[a-z0-9]{3})" + _CASE_ENDING)  # not A'la, Ta'un


def drop_name_endings(folded):
    """A folded prompt without the case ending of "Mustafa'nın": "nin" would match any other name's."""
    return _LONG_NAME_CASE.sub(" ", folded)


def _explicit_query_tokens(query):
    """Do not count an attached case ending as a second word, even for min_shared.

    A standalone duplicate in prose still counts. A pasted link that happens
    to repeat the ending cannot restore it as its own topic.
    """
    terms = _tokens(query)
    if "'" not in query and "’" not in query:
        return terms
    folded = _fold(_WEB_LINK.sub(" ", query))
    stripped = _ATTACHED_CASE.sub(" ", folded)
    if stripped == folded:
        return terms
    return terms - (_tokens(folded) - _tokens(stripped))


def query_term_coverage(query, records):
    """(terms, unmatched): a prompt's topical words and, in prompt order, those no record contains.

    The explicit context command's unmatched_terms rule (#768) for automatic context (#909):
    a word matches by its stem in the records' text, title, fact values and aliases as given
    (a clipped text counts only as far as it was clipped). The record's own project and its
    source's file name also count, without folders or extension (#930): retrieval matches the
    file name too, and both stand in the delivered record. Question wrappers, stopwords,
    pronouns and auxiliaries, single letters, short numbers and words over 64 characters (a
    pasted hex or base64 blob) are not terms, and one stem counts once. A hyphenated name (claude-mem, e-posta) is one term, as retrieval reads it
    (#430): a record holds it by its joined spelling or by every part that is a term itself.
    A possessive also counts as held by its short Turkish root (boyum by Boy, _query_roots),
    and two words on one root are one term ("boyum boyun").
    This is lexical coverage only: a synonym, a clipped tail or a scope filter also leaves a
    word unmatched.
    """
    covered, texts = set(), []
    for record in records:
        pieces = [_delivered_text(record.get(key, ''))
                  for key in ('text', 'title', 'facts', 'aliases', 'project')]
        source = record.get('source')
        if isinstance(source, str) and source.strip():
            # Match retrieval's filename-stem salience without counting generic folders or .md.
            stem = Path(source).stem.strip()
            if stem:
                pieces.append(stem)
        texts.append(' '.join(pieces))
        covered.update(_tokens(texts[-1]))

    folded = _fold(query or '')
    endings = _tokens(folded) - _tokens(drop_name_endings(folded))

    def is_term(stem):
        return stem not in STOPWORDS and stem not in _COVERAGE_FILLERS | endings and _strict_terms({stem})

    # Repeated host/path words on unrelated links must not satisfy a topical question.
    prose, _ = _link_topic(query or '')
    text = _fold(strip_query_fillers(prose))
    # As in retrieval, a second stem counts only where the delivered text writes the question's own word.
    try:
        from beyin_v3_passage import second_stems
    except ImportError:
        cases = {}  # a core without the passage search tries no second stem
    else:
        delivered = '\n'.join(texts)
        wanted = {stem for stem, (second, _) in _question_roots(prose).items() if stem not in covered and second in covered}
        cases = {stem: second for stem, (second, test) in second_stems(prose, wanted, frozenset()).items()
                 if test(delivered)} if wanted else {}
    same = {stem: second for stem, (second, _) in _case_roots(prose).items()}  # sitesi and sitesini are one term
    spans = list(_compound_spans(text))
    terms, unmatched, seen, at = [], [], set(), 0
    for match in re.finditer(r'[a-z0-9]+', text):
        while at < len(spans) and spans[at][1] <= match.start():
            at += 1
        if at < len(spans) and spans[at][0] < match.end():
            start, end, joined, parts = spans[at]
            if match.start() > start:
                continue  # a later part of a name already counted
            word, stem = text[start:end].replace('\u2010', '-'), _stem(joined)
            needed = [part for part in map(_stem, parts) if is_term(part)]
            if not needed:
                continue  # every part is a wrapper, a single letter or a short number
            found = stem in covered or all(part in covered or cases.get(part) in covered for part in needed)
            keys, own = {stem, *needed}, {stem}
        else:
            word, stem = match.group(), _stem(match.group())
            if len(word) > _COVERAGE_WORD_MAX or not is_term(stem):
                continue
            # A possessive meets its short root as in _query_roots (boyum -> Boy); the
            # delivered records stand in for the frequency check retrieval already passed.
            root = None if stem in _WHOLE_WORDS else _short_root(stem)
            if root in _PRONOUN_ROOTS or root in STOPWORDS:
                root = None
            keys = own = {stem, root, same.get(stem)} - {None}
            found = not covered.isdisjoint((stem, root, cases.get(stem)))
        if not own.isdisjoint(seen):
            continue
        seen.update(keys)
        terms.append(word)
        if not found:
            unmatched.append(word)
    return terms, unmatched


# bu and su are stopwords; their oblique stem (bunu, sunun, bunlar -> bun) is not a topic either.
_PRONOUN_ROOTS = frozenset(("bun", "sun"))

# Nouns made from a verb with -Im/-Um look like a possessive on the verb (durum, dur + um).
# Note frequency cannot tell them apart: a vault may say dur or ver in more notes than durum
# or verim, so these never fall back to the verb.
_WHOLE_WORDS = _tokens("durum kurum verim yazım yapım seçim bölüm sürüm doğum yorum konum tutum biçim "
                       "bilim geçim kesim satım giyim dikim dönüm çözüm basım takım tanım çekim döküm "
                       "dolum yayım ölçüm")


def _query_roots(terms, frequency, ignored=frozenset()):
    """Query term -> the shorter root (_short_root) it also matches.

    A root joins only where more notes use it than the inflected word: boyum is rare beside
    boy. A noun of its own (_WHOLE_WORDS) keeps matching itself only, however common its verb.
    frequency(stem) is the number of notes that use the stem. A term still counts once, and a
    root serves one term only: "boyum boyun" must not pass the two-word gate on one "Boy".
    """
    alternatives = {}
    for term in sorted(terms):
        root = None if term in _WHOLE_WORDS else _short_root(term)
        if (root and root not in terms and root not in ignored and root not in _PRONOUN_ROOTS
                and root not in alternatives.values() and frequency(root) > frequency(term)):
            alternatives[term] = root
    return alternatives


def _query_compounds(query, terms, *, prefer_topic=False):
    """(terms, {term: joined stem}): a query's hyphenated names as alternatives (#430).

    A note counts a hyphenated name joined as well (_token_counts). In a query the joined
    stem is no term of its own: it stands in for the name's first part that is still a term,
    in a note without that part, so claude-mem still meets claudemem. A hyphenated word then
    never counts for more terms than its remaining parts: "e-posta" shares one term with a
    note about an e-posta, not posta and eposta, and one word cannot pass the two-term gate.
    Parts that were all dropped (stopwords, single letters, short numbers) leave nothing.
    """
    text = _fold(query)
    compounds = list(_compounds(text))
    if not compounds:
        return terms, {}
    written = {_stem(word) for word in re.findall(r"[a-z0-9]+", text)}
    terms, alternatives = set(terms), {}
    for joined, parts in compounds:
        joined = _stem(joined)
        if joined in written or joined not in terms:
            continue  # also written whole, already handled, or ignored like a project word
        terms.discard(joined)
        usable = [part for part in map(_stem, parts) if part in terms and part not in alternatives]
        if usable:
            # In explicit search "e" survives. Credit "eposta" to "posta"
            # just as in strict search, not to the single-letter prefix.
            topical = _strict_terms(usable) if prefer_topic else set()
            part = next((term for term in usable if term in topical), usable[0])
            alternatives[part] = joined
    return terms, alternatives


# Conventional Unicode hyphens/dashes and compatibility forms of ASCII hyphen.
# Keep this filename-only: mathematical minus and arbitrary punctuation are not prefixes.
_NAME_SEPARATORS = str.maketrans({c: " " for c in "-_\u2010\u2011\u2012\u2013\u2014\u2015\ufe63\uff0d"})


def _name_candidates(record):
    """Candidate names for title-salience matching (#354): title, stem, stripped stem, aliases."""
    candidates = []
    title = str(record.get("title", "")).strip()
    if title:
        candidates.append(title[:160])
    source = str(record.get("source", "")).strip()
    if source:
        stem = Path(source).stem.translate(_NAME_SEPARATORS).strip()
        if stem:
            candidates.append(stem[:160])
            stripped = re.sub(r"^[0-9]+[ \t\-_]+", "", stem).strip()
            if stripped and stripped != stem:
                candidates.append(stripped[:160])
    aliases = record.get("aliases", [])
    if isinstance(aliases, list):
        for a in aliases[:32]:
            if isinstance(a, str) and a.strip():
                candidates.append(a.strip()[:160])
    return candidates


# Hints, section headings and the empty title line of the seeded person form.
_FORM_GUIDE = _pattern(r"<!--.*?-->|^##[^\n]*|^#[ \t\r]*$", re.DOTALL | re.MULTILINE)


def blank_person_form(record):
    """True for the seeded person form while nothing is written in it.

    A user who fills in the form itself instead of a copy still finds what they wrote."""
    if record.get("source") != MemoryStore.PERSON_TEMPLATE or record.get("title") or record.get("aliases"):
        return False
    text, facts = str(record.get("text") or ""), record.get("facts")
    return (len(text) < 4096 and not _FORM_GUIDE.sub("", text).strip()
            and not (any(facts.values()) if isinstance(facts, dict) else facts))


def receipt_forgotten(vault, digest):
    """Read the identity-only marker without depending on the optional receipt CLI."""
    folder = vault / 'receipts'
    try:
        parent = folder.lstat()
        if not stat.S_ISDIR(parent.st_mode) or getattr(parent, 'st_reparse_tag', 0):
            raise ValueError('Redirected or non-directory receipts path')
        marker = (folder / (digest + '.forgotten')).lstat()
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(marker.st_mode) or getattr(marker, 'st_reparse_tag', 0)
            or marker.st_size or marker.st_nlink > 1):
        raise ValueError('Invalid receipt deletion marker')
    return True


def inside_nested_checkout(root, target):
    """Check a resolved target already proven inside root for an intervening checkout."""
    if os.name == "posix":
        # Both arguments are canonical. Walk exactly the components beneath
        # the vault, including a .git file, directory or dangling symlink.
        name, boundary = os.fspath(target), len(os.fspath(root))
        cut = name.rfind("/")
        while cut > boundary:
            if os.path.lexists(name[:cut] + "/.git"):
                return True
            cut = name.rfind("/", 0, cut)
        return False
    if target == root:
        return False
    for folder in target.parents:
        if folder == root:
            break
        if os.path.lexists(folder / '.git'):
            return True
    return False


def _path_redirected(path):
    """Symlinks and Windows reparse points require a fresh realpath check."""
    try:
        info = os.lstat(path)
    except OSError:
        # Let the original resolver/type check decide missing or inaccessible paths.
        return True
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0))


class ContextDeadlineExceeded(Exception):
    """The hook ran out of time before it could verify and rank a complete pool."""


_context_deadline = ContextVar("context_deadline", default=None)


def _check_deadline():
    deadline = _context_deadline.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise ContextDeadlineExceeded


@contextmanager
def _context_budget(deadline):
    """Bound blocking reads too, without taking over another caller's alarm."""
    import signal
    import threading

    def expired(*_):
        raise ContextDeadlineExceeded

    token = _context_deadline.set(deadline)
    armed = False
    try:
        _check_deadline()
        if (hasattr(signal, "setitimer") and threading.current_thread() is threading.main_thread()
                and signal.getsignal(signal.SIGALRM) == signal.SIG_DFL
                and not any(signal.getitimer(signal.ITIMER_REAL))):
            signal.signal(signal.SIGALRM, expired)
            armed = True
            signal.setitimer(signal.ITIMER_REAL, max(0.001, deadline - time.monotonic()))
        yield
        _check_deadline()
    finally:
        if armed:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
        _context_deadline.reset(token)


class ReadBudgetExceeded(Exception):
    """A bounded read (MemoryStore._eligible max_read) would pass its budget."""


def _spelling_key(text):
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", text).casefold())


def same_vault_spelling(bound, root):
    """True when a recorded vault path and this one are the same folder spelled differently.

    A case-insensitive or normalization-insensitive volume (APFS, NTFS) answers to `Kasa` and
    `kasa`, or to the NFC and NFD forms of one name, and Path.resolve() keeps whichever spelling
    it was given. Only letter case and Unicode form may differ, and the file system must agree
    that both name one directory: a moved vault, or one reached through a link under another
    name, still needs the installer's explicit --rebind-state."""
    if bound == root:
        return True
    if not isinstance(bound, str) or not isinstance(root, str) or "\0" in bound:
        return False
    if _spelling_key(bound) != _spelling_key(root):
        return False
    try:
        return os.path.samefile(bound, root)
    except (OSError, ValueError):
        return False


def _check_record_depth(record, label="record"):
    """ValueError when objects and lists nest deeper than MAX_RECORD_DEPTH (the record is level 1).

    Iterative, so the answer does not depend on the caller's stack, and a self-referencing
    value ends at the bound instead of looping.
    """
    stack = [(record, 1)]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_RECORD_DEPTH:
            raise ValueError("%s nested too deeply (at most %d levels)" % (label, MAX_RECORD_DEPTH))
        children = value.values() if isinstance(value, dict) else value
        stack.extend((child, depth + 1) for child in children if isinstance(child, (dict, list, tuple)))


SIGNATURE_SCHEMA = 'source-signatures/4'


@functools.lru_cache(maxsize=1)
def _windows_change_time():
    """A function that gives a path's NTFS/ReFS change time in ns, 0 where the filesystem has none."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]

    def read(path, follow_symlinks=True):
        # FILE_READ_ATTRIBUTES, share all, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS: no data is read.
        flags = 0x02000000 if follow_symlinks else 0x02200000  # FILE_FLAG_OPEN_REPARSE_POINT
        handle = kernel.CreateFileW(str(path), 0x80, 7, None, 3, flags, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            return time.time_ns()  # unknown: a time that never matches or settles, so the source is read
        try:
            info = (ctypes.c_longlong * 5)()  # FILE_BASIC_INFO: creation, access, write, change, attributes
            if not kernel.GetFileInformationByHandleEx(handle, 0, info, ctypes.sizeof(info)) or info[3] <= 0:
                return 0
            return (info[3] - 116444736000000000) * 100  # 1601 to 1970, in 100 ns ticks
        finally:
            kernel.CloseHandle(handle)
    return read


def source_stat(path, follow_symlinks=True):
    """os.stat for a signature. Windows reports the creation time as st_ctime; here it is the
    change time, which also moves when an edit puts size and mtime back."""
    st = os.stat(path, follow_symlinks=follow_symlinks)
    if os.name != 'nt':
        return st
    try:
        changed = _windows_change_time()(path, follow_symlinks)
    except (ImportError, OSError, AttributeError, ValueError):
        changed = 0
    return SimpleNamespace(st_mode=st.st_mode, st_size=st.st_size, st_mtime_ns=st.st_mtime_ns, st_ino=st.st_ino, st_dev=st.st_dev,
                           st_ctime_ns=changed or st.st_ctime_ns, st_reparse_tag=getattr(st, 'st_reparse_tag', 0),
                           change_time=bool(changed))


def _has_change_time(st):
    """False where a rewrite that puts size and mtime back can leave the signature as it was: FAT and
    exFAT keep no change time. st_ctime is then mtime again, in steps of 10 ms or more."""
    return getattr(st, 'change_time', True) and (st.st_ctime_ns != st.st_mtime_ns or st.st_ctime_ns % 10_000_000 != 0)


def _stat_signature(st):
    # File ids can exceed SQLite's 64-bit INTEGER (ReFS); they are stored as text.
    return (st.st_size, st.st_mtime_ns, st.st_ctime_ns, str(st.st_ino))


def signature_epoch(*modules):
    """Identify the code that wrote source_signatures (beyin_v3_sync._SignatureCache)."""
    parts = [SIGNATURE_SCHEMA]
    for module in modules:
        st = os.stat(module)
        parts.append(f'{st.st_size}:{st.st_mtime_ns}:{st.st_ino}')
    return '|'.join(parts)


def _certified_map(db):
    """What the last sync certified about the index, or None once anything wrote to it since.

    'directory': markdown_sources names every record. 'independent': also no record supersedes another.
    Opens the read transaction, so the caller's next statement sees the state that was certified."""
    db.execute("BEGIN")
    try:
        from beyin_v3_learning import _verified_map
        return _verified_map(db)
    except (ImportError, sqlite3.Error):
        return None  # an older index or a mixed installation: read every record, as before


def _search_module():
    if _MODULE_DIR not in sys.path:
        sys.path.insert(0, _MODULE_DIR)
    import beyin_v3_search
    return beyin_v3_search


class MemoryStore:
    def __init__(self, state_dir, vault_root, read_only=False, busy_timeout=10):
        self.read_only = bool(read_only)
        # Seconds a connection waits for another process's write lock. A hook reading
        # while the sync worker commits passes its remaining budget instead of the default.
        self.busy_timeout = float(busy_timeout)
        self.vault_root = Path(vault_root).expanduser().resolve()
        if not self.vault_root.is_dir():
            raise ValueError("vault_root must be an existing directory")
        self.state_dir = Path(state_dir).expanduser().resolve()
        if self.state_dir.is_relative_to(self.vault_root):
            raise ValueError("runtime must be outside vault")
        self.database = self.state_dir / "memory.sqlite3"
        if self.database.is_symlink():
            with about(self.database):
                raise ValueError("database must not be a symlink")
        if self.read_only:
            if not self.state_dir.is_dir() or not self.database.is_file():
                raise ValueError("read-only runtime is not initialized")
            try:
                with self._connect() as db:
                    binding = db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
                    self._read_write_log_binding(db)
            except sqlite3.Error as exc:
                raise ValueError("read-only runtime is not initialized") from exc
            if not binding:
                raise ValueError("read-only runtime is not bound to a vault")
            if not same_vault_spelling(binding[0], str(self.vault_root)):
                raise ValueError("runtime belongs to another vault")
            self.vault_binding = binding[0]
            return
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir.chmod(0o700)
        with self._connect() as db:
            new = not db.execute("PRAGMA page_count").fetchone()[0]
            if new:
                # Only a new file can take this without a VACUUM: pages freed by event retention
                # return to the file system in bounded steps (#585). Older releases read it unchanged.
                db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            # A new index gets its tables in one transaction: each statement on its own would flush the
            # disk four times. An existing index takes no write lock here.
            db.executescript(("BEGIN IMMEDIATE;" if new else "") + """
                CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    record TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_record_sequence ON events(record_id,sequence);
            """ + ("COMMIT;" if new else ""))
            root = str(self.vault_root)
            binding = db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
            if binding and not same_vault_spelling(binding[0], root):
                raise ValueError("runtime belongs to another vault")
            if not binding and db.execute("SELECT COUNT(*) FROM records").fetchone()[0]:
                raise ValueError("unbound existing runtime requires explicit migration")
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('vault_root',?)", (root,))
            # Another vault can have claimed this new index since the look above.
            binding = binding or db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()
            if not same_vault_spelling(binding[0], root):
                raise ValueError("runtime belongs to another vault")
            # The recorded spelling stays as it is: the bound logs and the installer's rebind
            # carry that exact text, and a rewrite would flip it on every open from the other side.
            self.vault_binding = binding[0]
            # Stable across a supported vault move, distinct for a new index at the same path.
            # total_changes, not rowcount: Python 3.12 under a Turkish locale reports -1 for an ignored INSERT.
            before = db.total_changes
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('index_id', lower(hex(randomblob(16))))")
            if db.total_changes != before and os.path.lexists(self.state_dir / 'writes.sqlite3'):
                # A rebuilt index may sit beside a previous index's log. Keep that log intact,
                # even if locked, and persist the new log choice before any writer can use it.
                db.execute("INSERT OR REPLACE INTO metadata SELECT 'write_log_generation', value FROM metadata "
                           "WHERE key='index_id'")
            self._read_write_log_binding(db)
        self.database.chmod(0o600)

    def _read_write_log_binding(self, db):
        metadata = dict(db.execute("SELECT key, value FROM metadata WHERE key IN ('index_id', 'write_log_generation')"))
        self.index_id = metadata.get('index_id')
        self.write_log_generation = metadata.get('write_log_generation')

    @contextmanager
    def _connect(self):
        timeout = self.busy_timeout
        deadline = _context_deadline.get()
        if deadline is not None:
            timeout = min(timeout, max(0, deadline - time.monotonic()))
        if self.read_only:
            try:
                from beyin_v3_files import sqlite_uri
            except ImportError:  # an older one or none beside this file (interrupted update, rollback)
                sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode
            db = sqlite3.connect(sqlite_uri(self.database.resolve()), uri=True, timeout=timeout)
            db.execute("PRAGMA query_only=ON")
        else:
            db = sqlite3.connect(self.database, timeout=timeout)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _require_writable(self):
        if self.read_only:
            raise ValueError("read-only runtime does not permit writes")

    def close(self):
        """Connections are scoped to each operation; provided for callers."""

    def context_for(self, harness, query, *, deadline=None, write_passages=True, **kwargs):
        # write_passages=False: a standalone job (beyin.py hook run) leaves the passage index as it is.
        if deadline is None:
            return self._context_for(harness, query, write_passages=write_passages, **kwargs)
        with _context_budget(deadline):
            return self._context_for(harness, query, write_passages=write_passages, **kwargs)

    def _context_for(self, harness, query, *, write_passages=True, **kwargs):
        return _search_module().context_for(self, harness, query, write=write_passages, **kwargs)

    def task_screen(self):
        """A function that takes secrets out of the fields of a task before an explicit search shows them."""
        redact = None
        try:
            from beyin_v3_preferences import read as read_preferences
            if not read_preferences(self.vault_root)["secret_filter"]:
                return lambda record: record
            from beyin_v3_secrets import redact
        except (ImportError, OSError, ValueError):
            pass  # standalone readers and invalid settings cannot safely expose these fields

        def screen(record):
            if not _is_task(record):
                return record
            # Hand-edited Markdown can carry unscreened metadata in an existing index.
            record = dict(record)
            for key in TASK_SEARCH_FIELDS:
                if redact is None:
                    record.pop(key, None)
                elif isinstance(record.get(key), str):
                    record[key] = redact(record[key], self.state_dir, preserve_status=True)[0]
            return record
        return screen

    def _source(self, value, *, _resolved=None):
        """The canonical vault-relative name."""
        if not isinstance(value, str) or not value:
            raise ValueError("source must be an existing vault-relative file")
        # Canonical POSIX names need no extra Path just to parse and return
        # the same spelling. Both paths below use the original fresh resolver,
        # containment, file and checkout checks, even on consecutive reads.
        if os.name == "posix" and not {"", ".", ".."}.intersection(value.split("/")):
            relative = value
        else:
            parsed = Path(value)
            if parsed.is_absolute():
                raise ValueError("source must be an existing vault-relative file")
            if ".." in parsed.parts:
                raise ValueError("source traversal rejected")
            relative = parsed.as_posix()
        path = self.vault_root / value
        target = _resolved if _resolved is not None and path.is_relative_to(self.vault_root) else None
        if target is not None:
            # A file or directory can become a symlink after the scan's first read.
            # Check ancestors above the vault too. Moving a parent and replacing
            # it with a symlink can preserve the root's inode and change its realpath.
            cursor = str(path)
            while (parent := os.path.dirname(cursor)) != cursor:
                if _path_redirected(cursor):
                    target = None
                    break
                cursor = parent
        if target is None:
            target = path.resolve()
        if not target.is_relative_to(self.vault_root) or not target.is_file():
            raise ValueError("source missing or outside vault")
        if inside_nested_checkout(self.vault_root, target):
            raise ValueError("source belongs to a nested Git repository")
        resolved_relative = target.relative_to(self.vault_root).as_posix()
        if resolved_relative != relative and sensitive_source(resolved_relative):
            raise ValueError("source is under a sensitive directory excluded from the memory index")
        return relative

    def _validate(self, record, *, _resolved_source=None, _written=True):
        if not isinstance(record, dict):
            raise ValueError("record must be an object")
        _check_record_depth(record)
        record = json.loads(_json(record))
        if not isinstance(record.get("id"), str) or not record["id"].strip():
            raise ValueError("record id required")
        if not isinstance(record.get("text"), str):
            raise ValueError("record text required")
        if _written:  # note_create checks its fields before there is a file
            # Sync shares its checked realpath; still recheck existence/type and reread
            # the source here so edits during the scan cannot validate stale bytes.
            record["source"] = self._source(record.get("source"), _resolved=_resolved_source)
            record["source_sha256"] = hashlib.sha256((self.vault_root / record["source"]).read_bytes()).hexdigest()
        current = record.get("updated_at")
        if current is None or (isinstance(current, str) and not current.strip()):
            # Obsidian templates date notes as updated/modified, so without these the
            # recency tie-break is empty for every note. Non-ISO text would sort as ancient,
            # and file mtime is not a date: synced vaults rewrite it.
            for alias in RECENCY_ALIASES:
                if (written := iso_date_text(record.get(alias))) is not None:
                    record["updated_at"] = written
                    break
        elif (written := iso_date_text(current)) is not None:
            record["updated_at"] = written  # `20.12.2026` as text sorts before every ISO date
        for field in ("due_at", "created_at", "review_at"):
            if (written := iso_date_text(record.get(field))) is not None:
                record[field] = written  # every reader of the index compares ISO text; the note keeps its own
        for field in ("project", "kind", "status", "updated_at"):
            # Obsidian writes a property nobody filled in as "project:": unset, not a wrong type.
            if field in record and record[field] is None:
                del record[field]
            if field in record and not isinstance(record[field], str):
                raise ValueError(field + " must be a string")
        if _rejection_kind(record):
            if record.get("validity", "current") not in ("current", "rejected"):
                raise ValueError("inference validity must be current or rejected")
            for field in ("rejected_reason", "rejected_at"):
                if field in record and not isinstance(record[field], str):
                    raise ValueError(field + " must be a string")
            if record.get("validity") == "rejected":
                if not isinstance(record.get("rejected_reason"), str) or not record["rejected_reason"].strip():
                    raise ValueError("rejected_reason required for rejected validity")
                # A date or an RFC 3339-style timestamp. The explicit grammar keeps acceptance
                # identical across Python versions (3.14 fromisoformat also takes T24:00).
                rejected_at = record.get("rejected_at")
                if not isinstance(rejected_at, str) or not REJECTED_AT.fullmatch(rejected_at):
                    raise ValueError("rejected_at must be an ISO date or timestamp for rejected validity")
                try:
                    datetime.fromisoformat(rejected_at)
                except ValueError as exc:
                    raise ValueError("rejected_at must be an ISO date or timestamp for rejected validity") from exc
        record.setdefault("facts", {})
        if not isinstance(record["facts"], dict):
            raise ValueError("facts must be an object")
        record.setdefault("revision", 1)
        if type(record["revision"]) is not int or not 1 <= record["revision"] <= MAX_REVISION:
            raise ValueError("positive revision required (at most %d)" % MAX_REVISION)
        record, _, _ = normalize_privacy_metadata(record)
        record, _ = normalize_trust_metadata(record)
        record.setdefault("visibility", "internal")
        if record["visibility"] not in VALID_VISIBILITIES:
            raise ValueError("invalid visibility (expected public, internal, or private)")
        if "workspace_readers" in record:
            readers = record["workspace_readers"]
            if (not isinstance(readers, list) or any(not isinstance(value, str) or not value.strip()
                                                     for value in readers) or len(set(readers)) != len(readers)):
                raise ValueError("workspace_readers must be distinct nonempty workspace ids")
        supersedes = record.get("supersedes", [])
        if isinstance(supersedes, str):
            supersedes = [supersedes]
        if not isinstance(supersedes, list) or not all(isinstance(v, str) for v in supersedes):
            raise ValueError("supersedes must contain record ids")
        if record["id"] in supersedes:
            raise ValueError("record cannot supersede itself")
        record["supersedes"] = supersedes
        return record

    def ingest(self, record):
        self._require_writable()
        record = self._validate(record)
        payload = _json(record)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT payload FROM records WHERE id=?", (record["id"],)).fetchone()
            if old:
                if old[0] != payload:
                    raise RevisionConflict("existing id; use update_task with expected revision")
            else:
                db.execute("INSERT INTO records VALUES (?,?)", (record["id"], payload))
                db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('ingest',?,?,?)", (record["id"], record["revision"], payload))
        return record

    def update_task(self, id, expected_revision, changes):
        self._require_writable()
        if not isinstance(changes, dict) or {"id", "revision"} & changes.keys():
            raise ValueError("id and revision cannot be changed")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM records WHERE id=?", (id,)).fetchone()
            if not row:
                raise KeyError(id)
            record = json.loads(row[0])
            if type(expected_revision) is not int or record["revision"] != expected_revision:
                raise RevisionConflict("revision conflict; reread source")
            record.update(changes)
            record["revision"] = expected_revision + 1
            record = self._validate(record)
            db.execute("UPDATE records SET payload=? WHERE id=?", (_json(record), id))
            db.execute("INSERT INTO events(event_type,record_id,revision,record) VALUES ('update',?,?,?)", (id, record["revision"], _json(record)))
        return record

    def history(self, record_id, audience="internal"):
        """Source-verified immutable snapshots, ordered by global event sequence.

        Databases created before events were added have no invented prehistory.
        A verified current source authorizes historical revisions of that record;
        each event still has to pass the requested visibility boundary. A record
        that synchronization deleted (source removed or no longer valid) keeps its
        audit trail: the snapshot stored in its final delete event sets the
        boundary instead, because there is no current source left to verify.
        When the file still stands and its unreadable header says private, the
        trail is withheld: its last snapshot is from before the note was hidden.
        Old snapshots expire under beyin_v3_retention.py; the newest event of a
        current record is always kept (#585).
        """
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        allowed = {"public"} if audience == "public" else {"public", "internal"} if audience == "internal" else {"public", "internal", "private"}
        with self._connect() as db:
            current = db.execute("SELECT payload FROM records WHERE id=?", (record_id,)).fetchone()
            rows = db.execute("SELECT sequence,event_type,record_id,revision,record FROM events WHERE record_id=? ORDER BY sequence", (record_id,)).fetchall()
            quarantined = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_view_history'").fetchone():
                quarantined = dict(db.execute("SELECT source,through_sequence FROM receipt_view_history"))
        if not rows or (not current and rows[-1][1] != "delete"):
            return []
        boundary = json.loads(current[0] if current else rows[-1][4])
        boundary = self._homepage_policy([boundary])[0]
        # A formerly indexed receipt view cannot authorize its own leaked audit
        # trail. Later clean notes at a retired path have sequences past the cutoff.
        if rows[-1][0] <= quarantined.get(boundary.get("source"), 0):
            return []
        # Old indexes or delete events can still carry sensitive folders. Never expose them.
        if sensitive_source(boundary.get("source")):
            return []
        if effective_visibility(boundary) not in allowed or _untrusted(boundary):
            return []
        if current:
            try:
                source = self._source(boundary.get("source"))
                actual = hashlib.sha256((self.vault_root / source).read_bytes()).hexdigest()
                if actual != boundary.get("source_sha256"):
                    return []
            except (ValueError, OSError, TypeError):
                return []
        elif self._hidden_since(boundary.get("source"), allowed):
            return []
        # A deleted record's last snapshot can predate the folding of `Remote_allowed`.
        local_only = normalize_privacy_metadata(boundary)[0].get('remote_allowed') is False
        return [{"sequence": row[0], "event_type": row[1], "record_id": row[2], "revision": row[3],
                 "record": dict(record, remote_allowed=False) if local_only else record}
                for row in rows if not sensitive_source((record := json.loads(row[4])).get("source")) and
                effective_visibility(record) in allowed and
                row[0] > quarantined.get(record.get("source"), 0) and not _untrusted(record)]

    def _hidden_since(self, source, allowed):
        """Whether the note of a record that left the index is still there and now hides itself. A copied
        id or an unreadable header drops the record with its last open snapshot, so the note is asked."""
        from beyin_v3_sync import _marks_private, note_text, raw_header_hides
        try:
            raw = (self.vault_root / self._source(source)).read_bytes()
        except (ValueError, OSError):
            return False  # deleted: the audit trail stays
        return raw_header_hides(raw, allowed, trust=True) or _marks_private(note_text(raw))

    def submit_receipt(self, event_id, summary, refs, harness, links=None):
        self._require_writable()
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id required")
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("summary required")
        if harness not in HARNESSES + ("manual",):
            raise ValueError("unsupported harness")
        if not isinstance(refs, list) or not refs:
            raise ValueError("source refs required")
        summary = _receipt_lf(summary)
        event = {"event_id": event_id, "summary": summary, "refs": [self._source(ref) for ref in refs], "harness": harness}
        if links:
            if not isinstance(links, list) or len(links) > MAX_RECEIPT_LINKS or not all(
                    isinstance(link, str) and _plain_link(link) for link in links):
                raise ValueError("links must be http(s) URLs without spaces or credentials")
            event["links"] = list(links)
        payload = _json(event)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if receipt_forgotten(self.vault_root, hashlib.sha256(event_id.encode('utf-8')).hexdigest()):
                raise ReceiptConflict('Receipt was explicitly forgotten')
            old = db.execute("SELECT payload FROM receipts WHERE id=?", (event_id,)).fetchone()
            if old:
                previous = json.loads(old[0])
                if (not _receipt_same_summary(previous["summary"], summary) or
                        (previous["refs"], previous.get("links")) != (event["refs"], event.get("links"))):
                    raise ReceiptConflict("event_id reused with different payload")
                event = previous
            db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)", (event_id, payload))
        return dict(event, id=event_id, status="succeeded")

    def retrieve(self, query, **kwargs):
        """The search without a client: explicit=True is what `beyin.py context` asks, strict=True what an automatic turn asks."""
        return self._context_for("codex", query, **kwargs)

    def candidates(self, query, project=None, audience="internal", statuses=None, limit=32, strict=False, today=None):
        """The whole records that answer, best first, before anything is packed: a long first note must not hide the
        others from a caller that ranks them again. Such callers build bounded cards and pack what they deliver."""
        if type(limit) is not int or not 0 <= limit <= 128:
            raise ValueError("candidate limit must be 0..128")
        return [row[1] for row in _search_module().search(self, query, project, audience, statuses, limit, strict, today)[0]]

    def snapshot_context(self, audience="internal", budget_chars=6000, limit=5, project=None, today=None,
                         plain_notes=True):
        """Explicit bounded current-state snapshot: tasks that are due, then the notes last changed.

        plain_notes=False leaves out notes with neither a date, a status nor a kind. Nothing orders
        those but their id, the hash of the path: every session would open with the same few old ones.
        """
        records, allowed = self._records(), _allowed_statuses(("active", "waiting", "inbox"))
        superseded = self._superseded_ids(records)
        # The Turkish words open a task only: a waiting Yakala card (durum: bekliyor) has its own notice.
        records = [r for r in records if r["id"] not in superseded and (_status_allowed(r, allowed) or _is_open_task(r)) and (
            plain_notes or r.get("updated_at") or r.get("status") or _is_task(r) or r.get("kind", "note") != "note")]
        records.sort(key=lambda r: (str(r.get("updated_at") or ""), r["id"]), reverse=True)
        due = _due_order([r for r in records if is_due_task(r, today)])
        ids, fresh, stale = {r["id"] for r in due}, [], 0
        records = due + [r for r in records if r["id"] not in ids]
        for at in range(0, len(records), 16):  # only what is about to be delivered has to be read
            current, changed = self._eligible(audience, project, records=records[at:at + 16])
            fresh, stale = fresh + current, stale + changed
            if len(fresh) >= 2 * limit:
                break
        return pack_context(fresh, limit, budget_chars, stale)

    def due_tasks_context(self, audience="internal", budget_chars=1500, limit=5, project=None, today=None):
        """Bounded due task snapshot when ambient snapshot is skipped."""
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        today_iso = str(today)[:10] if today else date.today().isoformat()
        with self._connect() as db:
            # Written as in sync's index records_dates; any other spelling reads the whole table.
            rows = db.execute("""SELECT payload FROM records WHERE instr(payload, '"due_at"') > 0 ORDER BY id""")
            records = [json.loads(row[0]) for row in rows]
        records = [record for record in records if is_due_task(record, today_iso)]
        # Most openings have no due task: do not decode the whole index on that path.
        # When tasks exist, supersession must still see every trusted record, including
        # non-task and private replacements that the delivery audience cannot see.
        if not records:
            return pack_context([], limit, budget_chars)
        superseded = self._superseded_ids()
        eligible, stale_count = self._eligible(audience=audience, project=project, records=records)
        due_records = _due_order([r for r in eligible if r["id"] not in superseded])
        return pack_context(due_records, limit, budget_chars, stale_count)

    def source_snapshot(self, source_names, audience="internal", budget_chars=3000, source_directory=None, text_transform=None):
        """Return a bounded, source-verified continuity set in requested order."""
        if (not isinstance(source_names, (list, tuple)) or
                not all(isinstance(name, str) and name and "/" not in name and "\\" not in name
                        for name in source_names) or
                type(budget_chars) is not int or budget_chars < 0):
            raise ValueError("invalid source snapshot request")
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        allowed = {"public"} if audience == "public" else {"public", "internal"} if audience == "internal" else {"public", "internal", "private"}
        # Decode only rows that can match; the full Python gates below still decide.
        # Markdown-owned records: sync writes markdown_sources(id, source) in the same
        # transaction as the payload, so their basenames are read from that small table.
        # Other records (ingest): every writer stores _json() payloads, so a matching
        # source contains the name exactly as _json() serializes it (Unicode, escapes).
        # Both are supersets of the matches; anything unusual keeps the full scan.
        # A named folder in a certified index needs neither: its paths are looked up as they are.
        needles = list(dict.fromkeys(_json(name)[1:-1] for name in source_names))
        wanted = set(source_names)
        with self._connect() as db:
            exact = source_directory is not None and len(wanted) <= 128 and _certified_map(db)
            try:
                owned = [] if exact else db.execute("SELECT id, source FROM markdown_sources").fetchall()
            except sqlite3.OperationalError:
                owned = None  # a store that never synced Markdown has no ownership table
            ids = None if owned is None else sorted(id for id, source in owned if Path(source).name in wanted)
            if exact:
                prefix = "" if source_directory == "." else source_directory + "/"
                query = ("SELECT payload FROM records WHERE id IN (SELECT id FROM markdown_sources WHERE source IN ("
                         + ",".join("?" * len(wanted)) + ")) ORDER BY id")
                params = [prefix + name for name in wanted]
            elif ids is None or len(needles) > 128 or len(ids) > 512:
                query, params = "SELECT payload FROM records ORDER BY id", ()
            else:
                other = "id NOT IN (SELECT id FROM markdown_sources) AND (" + (
                    " OR ".join("instr(payload, ?) > 0" for _ in needles) or "0") + ")"
                clause = ("id IN (" + ",".join("?" * len(ids)) + ") OR (" + other + ")") if ids else other
                query, params = "SELECT payload FROM records WHERE " + clause + " ORDER BY id", ids + needles
            records = [json.loads(row[0]) for row in db.execute(query, params)]
        records = self._homepage_policy(records)
        candidates = {name: [] for name in source_names}
        check_link = self._link_check()
        stale_count = 0
        for record in records:
            if sensitive_source(record.get("source")):
                continue
            if effective_visibility(record) not in allowed or _untrusted(record) or _rejected_inference(record):
                continue
            source = record.get("source", "")
            if source_directory is not None and Path(source).parent.as_posix() != source_directory:
                continue
            name = Path(source).name
            if name not in candidates:
                continue
            try:
                self._source(source)
                check_link(source)
                actual = hashlib.sha256((self.vault_root / source).read_bytes()).hexdigest()
                if actual != record.get("source_sha256"):
                    stale_count += 1
                    continue
            except (ValueError, OSError):
                stale_count += 1
                continue
            preferred = 0 if any(part.casefold().endswith(("companion", "echo")) for part in Path(source).parts[:-1]) else 1
            candidates[name].append((preferred, len(source), source, record))
        chosen = []
        missing = []
        for name in source_names:
            if not candidates[name]:
                missing.append(name)
                continue
            record = min(candidates[name], key=lambda item: item[:3])[3]
            chosen.append({key: record[key] for key in ("id", "source", "title", "kind", "status", "updated_at") if key in record})
            text = record.get("text", "")
            chosen[-1]["text"] = text_transform(name, text) if text_transform else text
        result = {"records": chosen, "citations": [{"id": record["id"], "source": record["source"]} for record in chosen],
                  "requested_sources": list(source_names), "missing_sources": missing,
                  "stale_excluded": stale_count, "truncated": False}
        empty = json.loads(json.dumps(result))
        for record in empty["records"]:
            record["text"] = ""
        available = budget_chars - len(_json(empty))
        if available < 0:
            return {"records": [], "citations": [], "requested_sources": list(source_names),
                    "missing_sources": list(source_names), "stale_excluded": stale_count,
                    "truncated": bool(chosen)}
        share = available // max(1, len(chosen))
        # A record shorter than its share hands the rest to the longer ones (#374): an equal
        # split cut a 45k Kurallar.md to its fifth of the bound while the handoff files used a
        # fraction of theirs, so the companion layer clipped and counted rules on a fragment.
        lengths, left = sorted(len(record["text"]) for record in chosen), available
        for index, length in enumerate(lengths[:-1]):
            if length > share:
                break
            left -= length
            share = left // (len(lengths) - index - 1)
        marker = "[truncated]"
        for record in chosen:
            text = record["text"]
            if len(text) > share:
                keep = max(0, share - len(marker) - 1)
                name = Path(record["source"]).name
                if not keep:
                    record["text"] = marker
                elif name == "Journal.md":
                    record["text"] = marker + "\n" + text[-keep:]
                elif name == "Kurallar.md" and keep > 1:
                    # Head and tail, as the companion layer shows a rule set: the head holds
                    # the summary and the oldest rules, the tail the newest corrections (#374).
                    keep -= 1
                    record["text"] = text[:keep - keep // 2] + "\n" + marker + "\n" + text[len(text) - keep // 2:]
                else:
                    record["text"] = text[:keep] + "\n" + marker
                result["truncated"] = True
        prefix, suffix, middle = marker + "\n", "\n" + marker, "\n" + marker + "\n"
        while any(record["text"] for record in chosen):
            # JSON escapes can still overflow; cut the whole excess at once. One character
            # per pass re-serialized the result for every newline of a long record (#374).
            over = len(_json(result)) - budget_chars
            if over <= 0:
                break
            record = max(chosen, key=lambda item: len(item["text"]))
            text = record["text"]
            if text.startswith(prefix) and len(text) > len(prefix):
                record["text"] = prefix + text[len(prefix) + over:]
            elif text.endswith(suffix) and len(text) > len(suffix):
                record["text"] = text[:max(0, len(text) - len(suffix) - over)] + suffix
            elif Path(record["source"]).name == "Kurallar.md" and text.find(middle) > 0:
                head, tail = text.split(middle, 1)
                record["text"] = head[:max(0, len(head) - over)] + middle + tail
            else:
                record["text"] = text[:max(0, len(text) - over)]
            result["truncated"] = True
        return result

    STRICT_EXCLUDE = ("daily/",)  # session logs are records, not knowledge; they match everything
    PERSON_TEMPLATE = "📋 Templates/Kisi.md"  # blank form seeded by the installer

    def _records(self):
        with self._connect() as db:
            rows = []
            for row in db.execute("SELECT payload FROM records ORDER BY id"):
                _check_deadline()
                rows.append(json.loads(row[0]))
            return rows

    @staticmethod
    def _homepage_dependent(records):
        """True when _homepage_policy resolves these records against the full index."""
        return any(r.get('workspace_homepage') is True or '<!-- beyin-field:' in r.get('text', '')
                   or '<!-- beyin-homepage-create:' in r.get('text', '') for r in records)

    def _homepage_policy(self, records, available=None):
        # Import only for this opt-in format; ordinary vault retrieval stays unchanged.
        if not self._homepage_dependent(records):
            return records
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        from beyin_v3_homepages import project_records
        return project_records(self, records, self._records() if available is None else available)

    def _link_check(self):
        """check(source) raises ValueError when the path is a link, or lies in a linked folder, that ends
        in a folder sync never indexes: private, skipped or listed in index.json. A note moved there with
        a link left at its old path keeps the indexed path and bytes until the next sync. Links to other
        folders pass. One check serves one pass: it looks at each folder once, and reads the lists only
        when it meets a link."""
        @functools.lru_cache(maxsize=None)
        def linked(folder):
            return folder != self.vault_root and (_path_redirected(folder) or linked(folder.parent))

        @functools.lru_cache(maxsize=None)
        def listed():
            from beyin_v3_index import exclusions, root_keys
            keys, report = exclusions(self.state_dir, self.vault_root)
            return keys, root_keys(report)

        def check(source):
            path = self.vault_root / source
            if not (_path_redirected(path) or linked(path.parent)):
                return
            from beyin_v3_index import path_excluded
            from beyin_v3_source_paths import scan_skips_dir
            target = path.resolve().relative_to(self.vault_root)
            if (any(scan_skips_dir(name, sensitive_excluded) for name in target.parts[:-1])
                    or path_excluded(target.as_posix(), *listed())):
                raise ValueError("source links into a folder that is never indexed")
        return check

    def _eligible(self, audience="internal", project=None, rejected_only=False, records=None, max_read=None):
        """Visibility, trust, project and source-freshness gates shared by every retrieval path.

        rejected_only inverts the rejection gate alone, for rejected_matches: the same
        scope applies to history that is looked up but never delivered. records lets a
        caller narrow the returned set. Homepage dependencies are resolved against
        the full index, never just that subset. Ordinary subsets need no table scan.
        max_read bounds the bytes the freshness gate reads in total; past it the gate
        raises ReadBudgetExceeded instead of returning a partial answer.
        """
        if audience not in ("public", "internal", "private"):
            raise ValueError("invalid audience")
        if records is None:
            records = self._records()
            records = self._homepage_policy(records, records)
        else:
            records = self._homepage_policy(records)
        allowed = {"public"} if audience == "public" else {"public", "internal"} if audience == "internal" else {"public", "internal", "private"}
        # Read only for an explicit project: the per-turn hook path passes none.
        scopes = read_project_scopes(self.vault_root) if project is not None else None
        eligible = []
        stale_count = 0
        remaining = max_read
        check_link = self._link_check()
        for record in records:
            _check_deadline()
            # Old indexes can still hold these notes until the next sync. Never deliver them.
            if sensitive_source(record.get("source")):
                continue
            if effective_visibility(record) not in allowed or _untrusted(record) or _rejected_inference(record) != rejected_only:
                continue
            if project is not None:
                if scopes is None:
                    if record.get("project") != project and not workspace_read_grant(record, project, scopes):
                        continue
                else:
                    scope = record_scope(record, scopes)
                    if (scope != project and not (scope is None and scopes["shared_unscoped"])
                            and not workspace_read_grant(record, project, scopes)):
                        continue
            try:
                source = record["source"]
                self._source(source)
                check_link(source)
                path = self.vault_root / source
                if remaining is None:
                    raw = path.read_bytes()
                else:
                    with open(path, "rb") as handle:
                        raw = handle.read(remaining + 1)
                    remaining -= len(raw)
                    if remaining < 0:
                        raise ReadBudgetExceeded
                actual = hashlib.sha256(raw).hexdigest()
                if actual != record.get("source_sha256"):
                    stale_count += 1
                    continue
            except (ValueError, OSError):
                stale_count += 1
                continue
            eligible.append(record)
        return eligible, stale_count

    def _superseded_ids(self, records=None):
        """Ids retired by any trusted record, not only by the ones this reader may see (#201)."""
        if records is None:
            with self._connect() as db:
                if _certified_map(db) == "independent":
                    return set()  # sync looked at every record, the private ones too
            records = self._records()
        # Common case: there is no edge to resolve. Avoid constructing path/name
        # maps or rechecking trust for the entire vault. Even one hidden or stale
        # replacement needs the complete graph, including all ambiguity checks.
        if isinstance(records, (list, tuple)) and not any(
                isinstance(row, dict) and row.get("supersedes") for row in records):
            return set()
        return resolve_supersedes(records)[0]

# A rejected claim is proposed again when the new text restates most of it. Coverage is
# measured on the rejected statement, not on the new text, so a proposal that wraps the
# old claim in extra context is still caught. Both constants are pinned by tests.
REJECTED_MIN_SHARED = 2
REJECTED_MIN_COVERAGE = 0.6
# A title is a topic label more often than a claim: "Kahve tercihi" would otherwise match
# any new claim that names the same topic, including the user's own correction.
REJECTED_MIN_TITLE_TERMS = 3


def rejected_matches(store, text, project, audience="internal", limit=4):
    """Rejected inference/preference records in scope that the text restates.

    Lexical and local: no model call, no write. The comparison uses _tokens, so casing,
    Unicode form and Turkish suffixes normalize the same way on both sides. A record is
    compared by its title and by its text separately, and the better coverage counts.
    Only identities are returned; the rejected text and reason never leave this function,
    so they cannot reach context or an advisor request.
    """
    if (not isinstance(text, str) or not isinstance(project, str) or not project.strip() or
            type(limit) is not int or limit < 0):
        raise ValueError("invalid rejected match query")
    ignored = STOPWORDS | _tokens(project)
    claim = _tokens(text) - ignored
    if not claim:
        return []
    records, _ = store._eligible(audience, project, rejected_only=True)
    matches = []
    for record in records:
        coverage = 0.0
        for statement, minimum in ((str(record.get("title", "")), REJECTED_MIN_TITLE_TERMS), (record["text"], 0)):
            terms = _tokens(statement) - ignored
            if len(terms) < minimum:
                continue
            shared = len(claim & terms)
            if shared >= REJECTED_MIN_SHARED:
                coverage = max(coverage, shared / len(terms))
        if coverage >= REJECTED_MIN_COVERAGE:
            matches.append((coverage, record))
    matches.sort(key=lambda item: (-item[0], item[1]["id"]))
    return [{"record_id": record["id"], "source": record["source"],
             "rejected_at": record.get("rejected_at"), "coverage": round(coverage, 3)}
            for coverage, record in matches[:limit]]

CONTEXT_MARKER = " [truncated]"
CONTEXT_SHARE_MODES = ("top", "balanced")
MIN_CONTEXT_TEXT = 150     # smallest excerpt of a source that is worth a slot
LIST_SNIPPET_CHARS = 150   # compact candidate snippet cap for `context --list` (#974)
SHORT_CONTEXT_TEXT = 500   # a short source is reserved whole when it fits, else like a long one
TOP_CONTEXT_TEXT = 1100    # the best source keeps at least this much: one passage window (#83)
TOP_CONTEXT_SHARE = 0.4    # ... or this share of the budget, whichever is larger
BALANCED_MIN_TEXT = 1000   # balanced sharing (#975) only while every clipped source keeps this much
# Combining marks belong to their word: a decomposed (NFD) "küpe" is one word, not "ku" and "pe".
_SNIPPET_TOKEN = _pattern(r"(?:[^\W_][\u0300-\u036f]*)+(?:[-\u2010](?:[^\W_][\u0300-\u036f]*)+)*", re.UNICODE)


class PackedContext(dict):
    """Packed context that remembers its unclipped sources in rank order.

    The attribute is never serialized (json sees a plain dict), so render_context can
    re-pack for the hook envelope from the originals instead of clipping a clip, and a
    source dropped there returns its share to the better sources. `wider` holds the wider
    version of a record (see pack_widened) that a later pack may use if its budget has room.
    `seconds` holds that second passage on its own, for a session that was already given the
    other one (beyin_v3_dedupe.drop_delivered).
    """
    sources = ()
    wider = {}
    seconds = {}
    extensions = {}
    evidence = {}
    query = None
    project = None
    share = "top"
    scores = None


def _locate_matching_passage(text, query, project=None, reach=0):
    """(start, end, hit) of the block matching query terms best, or None.

    hit is where the query words sit closest together inside the block: a slice shorter than
    the block is cut around it, since the block's middle may hold none of them. reach is about how
    many characters that slice will hold: words farther apart than that cannot arrive together.
    """
    if not query or not isinstance(query, str) or not text:
        return None
    try:
        from beyin_v3_passage import split_blocks
        ignored = STOPWORDS | _tokens(project or '')
        terms = _strict_terms(_tokens(query) - ignored)
        if not terms:
            terms = _tokens(query) - ignored
        if not terms:
            return None
        blocks = split_blocks(text)
        if not blocks:
            return None
        vocabulary = _tokens(text)
        roots = _query_roots(terms, lambda token: int(token in vocabulary), ignored)

        def overlap(value):
            tokens = _tokens(value)
            return sum(term in tokens or roots.get(term) in tokens for term in terms)

        best_score = 0
        best_span = None
        for head, start, end in blocks:
            score = overlap(head + ' ' + text[start:end] if head else text[start:end])
            if score > best_score:
                best_score = score
                best_span = (start, end)
        if best_score > 0:
            start, end = best_span
            wanted = terms | set(roots.values())
            found = [(start + word.start(), start + word.end(), matched)
                     for word in re.finditer(r'\S+', text[start:end])
                     if (matched := _tokens(word.group()) & wanted)]
            hit, best_count = (start + end) // 2, 0
            reach = max(reach, MIN_CONTEXT_TEXT // 2)
            counts = Counter()
            left = 0
            for right, (_rlow, rhigh, rmatched) in enumerate(found):
                counts.update(rmatched)
                while left < right and rhigh - found[left][0] > reach:
                    for term in found[left][2]:
                        counts[term] -= 1
                        if counts[term] == 0:
                            del counts[term]
                    left += 1
                if rhigh - found[left][0] <= reach and len(counts) > best_count:
                    hit, best_count = (found[left][0] + rhigh) // 2, len(counts)
            return start, end, hit
    except Exception:
        pass
    return None


def _clip_to(record, citation, room, query=None, project=None):
    """Text slice whose serialized record+citation fits in room, centered on match or prefix."""
    text, best = record["text"], None
    span = None
    if query:
        empty = len(_json(dict(record, text=CONTEXT_MARKER, text_truncated=True))) + len(_json(citation))
        span = _locate_matching_passage(text, query, project, reach=(room - empty) * 9 // 10)  # escapes take the rest
    center = (span[0] + span[1]) // 2 if span else 0
    low, high = 0, len(text)
    while low <= high:  # JSON escaping only grows with the slice length, so bisection is exact
        middle = (low + high) // 2
        if span is None:
            candidate_text = text[:middle] + CONTEXT_MARKER
        else:
            half = middle // 2
            low_bound, high_bound, hit = span
            if middle >= high_bound - low_bound:
                start = max(0, min(center - half, len(text) - middle))
            else:
                start = max(low_bound, min(hit - half, high_bound - middle))
            end = start + middle
            candidate_text = text[start:end] + CONTEXT_MARKER
        candidate = dict(record, text=candidate_text, text_truncated=True)
        if len(_json(candidate)) + len(_json(citation)) <= room:
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    return best


def _clipped_size(record, citation, chars):
    """Serialized size of record+citation with the first `chars` characters, or whole if shorter."""
    full = len(_json(record)) + len(_json(citation))
    if len(record["text"]) <= chars:
        return full
    return min(full, len(_json(dict(record, text=record["text"][:chars] + CONTEXT_MARKER, text_truncated=True)))
               + len(_json(citation)))


def _dominant_top_score(s0, s1):
    """True when rank 1 clearly dominates rank 2, so balanced sharing falls back to top."""
    if (isinstance(s0, bool) or isinstance(s1, bool)
            or not isinstance(s0, (int, float)) or not isinstance(s1, (int, float))):
        return False
    if not (math.isfinite(s0) and math.isfinite(s1)):
        return False
    return (s1 > 0 and s0 >= 2.0 * s1) or (s0 > 0 and s1 <= 0)


# A line of Obsidian tags (#gorev #acil) is not a heading, which has a space after its #s.
_TAG_LINE = _pattern(r"#[^\s#]+(?:\s+#[^\s#]+)*")


def _naming_lines(text):
    """Stripped lines of a note body that can name it: not blank, not only tags."""
    for line in text.splitlines():
        line = line.strip()
        if line and not _TAG_LINE.fullmatch(line):
            yield line


def _list_title(record):
    """Readable candidate title: explicit frontmatter title, first H1 heading, or filename stem."""
    title = record.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    text = record.get("text")
    if isinstance(text, str):
        from beyin_v3_passage import _heading
        heading = _heading(next(_naming_lines(text), ""))
        if heading and heading[0] == 1 and heading[1]:
            return heading[1][:160]
    source = record.get("source")
    if isinstance(source, str) and source:
        return Path(source).stem
    return ""


def _list_snippet(text, query=None, max_chars=LIST_SNIPPET_CHARS, project=None, terms=None):
    """Return (snippet, truncated) centered on the densest matched query span, bounded to max_chars."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    if len(text) <= max_chars:
        return text, False
    ignored = STOPWORDS | _tokens(project or "")
    if terms is None:
        match_terms = _tokens(query) - ignored if isinstance(query, str) and query else set()
    else:
        match_terms = set(terms) - ignored
    best_span = None
    inner = max(1, max_chars - 6)
    if match_terms:
        vocab = _tokens(text)
        roots = _query_roots(match_terms, lambda token: int(token in vocab), ignored)
        match_stems = match_terms | set(roots.values())
        hits = []
        for match in _SNIPPET_TOKEN.finditer(text):
            folded = _fold(match.group())
            parts = re.findall(r"[a-z0-9]+", folded)
            matched_any = False
            for part in parts:
                stem = _stem(part)
                if stem in match_stems:
                    hits.append((match.start(), match.end(), stem))
                    matched_any = True
            if not matched_any and len(parts) > 1:
                joined = "".join(parts)
                if len(joined) <= 64 and not joined.isdigit():
                    stem = _stem(joined)
                    if stem in match_stems:
                        hits.append((match.start(), match.end(), stem))
        if hits:
            counts = Counter()
            left = 0
            best_score = (0, 0)
            for right, (_rstart, rend, rstem) in enumerate(hits):
                counts[rstem] += 1
                while left < right and rend - hits[left][0] > inner:
                    lstem = hits[left][2]
                    counts[lstem] -= 1
                    if counts[lstem] == 0:
                        del counts[lstem]
                    left += 1
                score = (len(counts), right - left + 1)
                if score > best_score:
                    best_score = score
                    best_span = (hits[left][0], rend)
    if best_span is None:
        win_start = 0
        win_end = min(len(text), max(1, max_chars - 3))
        if win_end < len(text) and not text[win_end].isspace():
            space = max(text.rfind(" ", win_start, win_end), text.rfind("\n", win_start, win_end),
                        text.rfind("\t", win_start, win_end))
            if space > win_start + (win_end - win_start) // 2:
                win_end = space
    else:
        span_start, span_end = best_span
        center = (span_start + span_end) // 2
        win_start = max(0, min(center - inner // 2, len(text) - inner))
        win_end = min(len(text), win_start + inner)
        if win_start == 0:
            win_end = min(len(text), max(1, max_chars - 3))
        elif win_end == len(text):
            win_start = max(0, len(text) - max(1, max_chars - 3))
        if win_start > 0 and not text[win_start - 1].isspace() and not text[win_start].isspace():
            space = win_start
            while space < span_start and not text[space].isspace():
                space += 1
            if space < span_start:
                while space < span_start and text[space].isspace():
                    space += 1
                win_start = space
        if win_end < len(text) and not text[win_end - 1].isspace() and not text[win_end].isspace():
            space = max(text.rfind(" ", span_end, win_end), text.rfind("\n", span_end, win_end),
                        text.rfind("\t", span_end, win_end))
            if space >= span_end:
                win_end = space
    body = " ".join(text[win_start:win_end].split())
    if not body:
        body = " ".join(text.split())
        win_start = 0
        win_end = len(text) - 1
    prefix = "..." if text[:win_start].strip() else ""
    suffix = "..." if text[win_end:].strip() else ""
    room = max(0, max_chars - len(prefix) - len(suffix))
    if len(body) > room:
        body = body[:room].rstrip()
    return prefix + body + suffix, True


def pack_list_context(records, limit=20, budget_chars=8000, stale_count=0, query=None, project=None,
                      *, snippet_chars=LIST_SNIPPET_CHARS, terms=None):
    """Pack compact candidate records up to `limit` independently of full-text `budget_chars` (#974).

    Heavy index bookkeeping and redundant top-level citations are omitted because every record
    already carries its own `id`, `source`, `title`, `score`, short centered `text` snippet,
    and `text_truncated` flag.
    """
    if type(limit) is not int or limit < 0 or type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid budget")
    if type(snippet_chars) is not int or snippet_chars <= 0:
        raise ValueError("invalid snippet budget")
    selected, sources = [], []
    used, clipped_any = 0, False
    for record in records[:limit]:
        raw_text = record.get("text", "")
        match_terms = terms[record["id"]] if isinstance(terms, dict) else terms
        snippet, snippet_clipped = _list_snippet(raw_text, query=query, max_chars=snippet_chars,
                                                 project=project, terms=match_terms)
        is_truncated = bool(snippet_clipped or record.get("text_truncated"))
        score_raw = record.get("score")
        score = round(float(score_raw), 3) if isinstance(score_raw, (int, float)) and type(score_raw) is not bool else 0.0
        item = {
            "id": record["id"],
            "source": record["source"],
            "title": _list_title(record),
            "score": score,
            "text": snippet,
            "text_truncated": is_truncated,
        }
        kind = record.get("kind")
        if kind and kind != "note":
            item["kind"] = kind
        if record.get("status"):
            item["status"] = record["status"]
        if record.get("project"):
            item["project"] = record["project"]
        selected.append(item)
        sources.append(record)
        clipped_any = clipped_any or is_truncated
        used += len(_json(item))
    omitted = len(records) - len(selected)
    packed = PackedContext({
        "records": selected,
        "abstained": not selected,
        "truncated": bool(omitted) or clipped_any,
        "omitted_count": omitted,
        "used_chars": used,
        "budget_chars": budget_chars,
        "stale_count": stale_count,
        "list_mode": True,
    })
    packed.sources = tuple(sources)
    packed.query = query
    packed.project = project
    return packed


def pack_context(records, limit=5, budget_chars=8000, stale_count=0, query=None, project=None,
                 share="top", scores=None, list_mode=False):
    """Pack successfully delivered sources, not a prefix of attempted candidates.

    An oversized metadata record cannot consume a source slot. Text may be clipped,
    never identity/citation fields. used_chars measures compact record+citation JSON;
    render_context additionally accounts for the complete hook envelope.

    Budget is reserved before it is spent (#79). In default `top` mode, the best source
    first keeps the larger of TOP_CONTEXT_TEXT characters and TOP_CONTEXT_SHARE of the
    budget, so a passage (#83) reaches a small prompt whole and a long note keeps a real
    excerpt. Every further source in rank order then reserves its floor (its first
    MIN_CONTEXT_TEXT characters, or all of a short text when that fits); a source whose
    floor does not fit is skipped without consuming a slot. What is left goes back in
    rank order.

    In `balanced` mode (#975), unless rank 1 clearly dominates rank 2 (falling back to
    `top`), each admitted source reserves its floor first and remaining text budget is
    distributed evenly via iterative water-filling so short notes redistribute unused
    characters to longer notes without ever exceeding budget_chars. When an even share
    would leave a clipped source fewer than BALANCED_MIN_TEXT characters, it falls back
    to `top` as well.
    Reservations are exact serialized sizes, JSON escaping included, so an admitted
    source is never dropped later and one long note can no longer starve the rest.
    """
    if type(limit) is not int or limit < 0 or type(budget_chars) is not int or budget_chars < 0 or type(list_mode) is not bool:
        raise ValueError("invalid budget")
    if list_mode:
        return pack_list_context(records, limit=limit, budget_chars=budget_chars, stale_count=stale_count,
                                 query=query, project=project)
    if share not in CONTEXT_SHARE_MODES:
        raise ValueError("share must be 'top' or 'balanced'")
    if scores is not None and len(scores) != len(records):
        raise ValueError("scores must match records length")
    if share == "balanced":
        admitted, reserved = [], 0
        for idx, record in enumerate(records):
            if len(admitted) >= limit:
                break
            citation = {"id": record["id"], "source": record["source"]}
            full = len(_json(record)) + len(_json(citation))
            floor = _clipped_size(record, citation, MIN_CONTEXT_TEXT)
            if reserved + floor > budget_chars:
                continue
            score = scores[idx] if scores is not None else None
            admitted.append([record, citation, full, floor, score])
            reserved += floor
        if (scores is not None and len(admitted) >= 2
                and (not isinstance(query, dict) or query[admitted[0][0]["id"]] == query[admitted[1][0]["id"]])
                and _dominant_top_score(admitted[0][4], admitted[1][4])):
            return pack_context(records, limit, budget_chars, stale_count,
                                query=query, project=project, share="top")
        spare = budget_chars - reserved
        # Iterative water-filling over remaining text room above each record's floor:
        # short notes saturate cleanly and redistribute unused characters to longer notes.
        active = [item for item in admitted if item[3] < item[2]]
        while spare > 0 and active:
            even = spare // len(active)
            rem = spare % len(active)
            if even == 0:
                for item in active[:rem]:
                    item[3] += 1
                break
            saturated = False
            next_active = []
            for item in active:
                need = item[2] - item[3]
                if need <= even:
                    item[3] = item[2]
                    spare -= need
                    saturated = True
                else:
                    next_active.append(item)
            if not saturated:
                for pos, item in enumerate(active):
                    item[3] += even + (1 if pos < rem else 0)
                break
            active = next_active
        # An even share is only worth it while every clipped source still keeps a real excerpt.
        # Below that, a narrow budget or a wide --limit cuts every source to a stub and the best
        # one loses the window top mode keeps for it, so balanced behaves as top instead.
        if any(item[3] < item[2] and item[3] < _clipped_size(item[0], item[1], BALANCED_MIN_TEXT)
               for item in admitted):
            return pack_context(records, limit, budget_chars, stale_count,
                                query=query, project=project, share="top")
    else:
        admitted, reserved, protected = [], 0, 0
        for idx, record in enumerate(records):
            if len(admitted) >= limit:
                break
            citation = {"id": record["id"], "source": record["source"]}
            full = len(_json(record)) + len(_json(citation))
            floor = _clipped_size(record, citation, MIN_CONTEXT_TEXT)
            claim = full if len(record["text"]) <= SHORT_CONTEXT_TEXT else floor
            if reserved + claim > budget_chars - protected:
                claim = floor
            if reserved + claim > budget_chars - protected:
                continue
            score = scores[idx] if scores is not None else None
            admitted.append([record, citation, full, claim, score])
            reserved += claim
            if len(admitted) == 1:
                keep = max(_clipped_size(record, citation, TOP_CONTEXT_TEXT), int(budget_chars * TOP_CONTEXT_SHARE))
                protected = max(0, min(full, keep, budget_chars) - claim)
        spare = budget_chars - reserved
        for item in admitted:
            extra = min(spare, item[2] - item[3])
            item[3] += extra
            spare -= extra
    selected, citations, sources, selected_scores = [], [], [], []
    used, carry, clipped_any = 0, 0, False
    for record, citation, full, allocation, score in admitted:
        room = allocation + carry
        source = record
        if full > room:
            wording = query[record["id"]] if isinstance(query, dict) else query
            record = _clip_to(record, citation, room, query=wording, project=project)
            if record is None:  # unreachable while room >= floor; never overspend
                carry = room
                continue
        size = len(_json(record)) + len(_json(citation))
        carry = room - size
        selected.append(record)
        sources.append(source)
        citations.append(citation)
        selected_scores.append(score)
        clipped_any = clipped_any or bool(record.get("text_truncated"))
        used += size
    omitted = len(records) - len(selected)
    packed = PackedContext({"records": selected, "citations": citations, "abstained": not selected,
                            "truncated": bool(omitted) or clipped_any, "omitted_count": omitted,
                            "used_chars": used, "budget_chars": budget_chars, "stale_count": stale_count})
    packed.sources = tuple(sources)
    packed.query = query
    packed.project = project
    packed.share = share
    packed.scores = tuple(selected_scores) if scores is not None else None
    return packed


def pack_widened(records, wider, limit=5, budget_chars=8000, stale_count=0, *, extensions=None,
                 query=None, project=None, share="top", scores=None, list_mode=False):
    """pack_context, then each wholly delivered record may take its wider version (id -> record)
    from the room every record left over, in rank order.

    A wider version (a second passage of the same note) never cuts another record short: it is
    used whole or not at all, and only once each record's own text fits. A value may also be
    a list of alternatives, in preference order; only the first whole one that fits is used.
    The result's sources stay the narrow originals and .wider is kept, so every later pack
    (the advisor's or the final envelope's) decides again at its own budget.
    """
    if type(list_mode) is not bool:
        raise ValueError("invalid budget")
    if list_mode:
        return pack_list_context(records, limit=limit, budget_chars=budget_chars, stale_count=stale_count,
                                 query=query, project=project)
    packed = pack_context(records, limit, budget_chars, stale_count, query=query, project=project,
                          share=share, scores=scores)
    widened, spare, chosen = False, budget_chars - packed["used_chars"], list(records)
    whole = {r["id"] for r, s in zip(packed["records"], packed.sources) if r["text"] == s["text"]}
    for position, record in enumerate(records):
        broader = wider.get(record["id"])
        if broader is None or record["id"] not in whole:
            continue
        alternatives = broader if isinstance(broader, (list, tuple)) else [broader]
        for alternative in alternatives:
            extra = len(_json(alternative)) - len(_json(record))
            if extra <= spare:
                chosen[position], spare, widened = alternative, spare - extra, True
                break
    if widened:
        packed = pack_context(chosen, limit, budget_chars, stale_count, query=query, project=project,
                              share=share, scores=scores)
    # Optional source/section context spends only what the existing passage
    # policy left over. Reserve every source's original second passage first;
    # a rich first source must not displace a later source's answering passage.
    if extensions:
        spare = budget_chars - packed['used_chars']
        chosen = list(packed['records'])
        extended = False
        for position, record in enumerate(chosen):
            for alternative in extensions.get(record['id'], ()):
                extra = len(_json(alternative)) - len(_json(record))
                if extra <= spare:
                    chosen[position], spare = alternative, spare - extra
                    extended = True
                    break
        if extended:
            prior = packed
            packed = pack_context(chosen, len(chosen), budget_chars, stale_count, query=query, project=project,
                                  share=prior.share, scores=prior.scores)
            packed['omitted_count'] = prior['omitted_count']
            packed['truncated'] = packed['truncated'] or bool(prior['omitted_count'])
    by_id = {r["id"]: r for r in records}
    packed.sources = tuple(by_id[s["id"]] for s in packed.sources)
    packed.wider = dict(wider)
    packed.extensions = dict(extensions or {})
    return packed


def context_workspaces(vault, query):
    """Resolve implicit Workspace scoping for a natural-language context query.

    Returns (project, named_workspaces): one active Workspace scopes to it;
    multiple active Workspaces stay unscoped (project=None) and return every
    matched ID so callers can report them without failing the query (#956).
    """
    vault = Path(vault)
    files = (vault / ".beyin-workspaces.json", vault / ".beyin-projects.json")
    if not any(path.exists() or path.is_symlink() for path in files):
        return None, []
    from beyin_v3_workspaces import matching_workspace_ids
    named = matching_workspace_ids(vault, query)
    if len(named) == 1:
        return named[0], named
    return None, named


def context_project(vault, query):
    return context_workspaces(vault, query)[0]


# Index bookkeeping the reader does not need: source hashes and revisions verify freshness,
# created/modified are file dates beside updated_at, and the rest are defaults. Each costs every
# delivered record its share of the budget, so the envelope leaves them out and the note text
# keeps that room. A reader that needs a revision (task-update) reads it with `beyin.py context`.
# local_feedback is reserved for local votes and can never come from a note.
_BOOKKEEPING = ("source_sha256", "revision", "created", "modified", "visibility", "supersedes", "workspace_readers",
                "local_feedback")
_DEFAULTS = {"kind": "note", "facts": {}, "project": None}


def _delivery_view(record):
    """The part of a record the reader is shown; identity, citation and text stay whole."""
    return {k: v for k, v in record.items()
            if k not in _BOOKKEEPING and not (k in _DEFAULTS and v == _DEFAULTS[k])}


def render_context(context, budget_chars, prefix="", suffix=""):
    """Serialize a complete context within the delivery budget; never slice JSON.

    Return the delivered projection as well so continuity cannot remember an omitted
    source. Auxiliary receipt text yields to complete source identities and citations.
    The envelope carries _delivery_view records, each with its own source, and names a cut,
    omitted or stale source only when there is one. The projection keeps the full records
    (clipped like the envelope), since continuity and dedupe identify sources by revision.
    """
    if type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid budget")
    records = context.get("records", [])
    sources = getattr(context, "sources", ())
    if len(sources) == len(records) and all(s["id"] == r["id"] for s, r in zip(sources, records)):
        records = list(sources)  # re-clip the envelope from the originals, not from a clip
    full = {r["id"]: r for r in records}
    wider = getattr(context, "wider", {})
    extensions = getattr(context, "extensions", {})

    local_feedback = getattr(context, "local_feedback", {})

    def delivery(record):
        # Annotate before packing, so a warning is inseparable from the visible source.
        view = _delivery_view(record)
        verdict = local_feedback.get(record["id"])
        if verdict in ("wrong", "stale"):
            view["local_feedback"] = verdict
        return view

    records = [delivery(r) for r in records]
    wider_views = {key: ([delivery(r) for r in record] if isinstance(record, (list, tuple))
                         else delivery(record)) for key, record in wider.items()}
    extension_views = {key: [delivery(r) for r in choices] for key, choices in extensions.items()}
    extra = {k: v for k, v in context.items() if k not in
             {"records", "citations", "used_chars", "budget_chars", "omitted_count", "truncated", "abstained", "stale_count"}}
    ctx_share = getattr(context, "share", "top")
    if ctx_share not in CONTEXT_SHARE_MODES:
        ctx_share = "top"
    ctx_scores = getattr(context, "scores", None)
    if ctx_scores is not None and len(ctx_scores) != len(records):
        ctx_scores = None
    available = max(0, budget_chars - len(prefix))
    payload_budget = available
    while True:
        packed = pack_widened(records, wider_views, len(records), payload_budget, context.get("stale_count", 0),
                              extensions=extension_views, query=getattr(context, "query", None),
                              project=getattr(context, "project", None), share=ctx_share, scores=ctx_scores)
        packed["omitted_count"] += context.get("omitted_count", 0)
        packed["truncated"] = packed["truncated"] or bool(context.get("truncated"))
        packed.update(extra)
        envelope = {"records": [{k: v for k, v in r.items() if k != "text_truncated" or v} for r in packed["records"]],
                    "abstained": packed["abstained"]}
        envelope.update({k: packed[k] for k in ("truncated", "omitted_count", "stale_count") if packed[k]})
        envelope.update(extra)
        text = json.dumps(envelope, ensure_ascii=False)
        overflow = len(text) - available
        if overflow <= 0:
            tail = suffix if len(prefix) + len(text) + len(suffix) <= budget_chars else ""
            delivered = PackedContext(packed, records=[
                dict(full[r["id"]], **{k: r[k] for k in ("text", "text_truncated") if k in r})
                for r in packed["records"]])
            delivered.sources = tuple(full[s["id"]] for s in packed.sources)  # a re-render keeps identities
            delivered.wider = dict(wider)
            delivered.extensions = dict(extensions)
            delivered.query = getattr(context, "query", None)
            delivered.project = getattr(context, "project", None)
            delivered.share = packed.share
            delivered.scores = packed.scores
            delivered.evidence = {r['id']: getattr(context, 'evidence', {})[r['id']]
                                  for r in delivered['records'] if r['id'] in getattr(context, 'evidence', {})}
            if local_feedback:
                kept_ids = {r['id'] for r in delivered['records']}
                delivered.local_feedback = {key: verdict for key, verdict in local_feedback.items()
                                            if key in kept_ids}
            return prefix + text + tail, delivered
        if payload_budget == 0:
            # A nonsensically small budget cannot carry even an empty envelope.
            return "", dict(packed, records=[], citations=[], abstained=True, used_chars=0)
        payload_budget = max(0, payload_budget - overflow - 8)
