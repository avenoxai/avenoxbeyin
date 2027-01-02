"""Local, source-backed memory foundation. No model or network dependencies."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager, suppress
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


HARNESSES = ("codex", "claude", "antigravity", "hermes", "opencode", "omp", "kiro", "pi", "dsh", "openbot")

# Write these as harness: manual plus client: name so older receipt readers accept them (#385).
RECEIPT_CLIENTS = ("pi", "dsh", "openbot")
RECEIPT_CLIENT_NAME = _pattern(r"[a-z][a-z0-9_-]{0,31}", re.ASCII)

REJECTED_AT = _pattern(r"\d{4}-\d{2}-\d{2}(?:[T ](?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?)?", re.ASCII)

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

RECENCY_ALIASES = ("updated", "modified", "last_modified", "date_modified")

VALID_VISIBILITIES = ("public", "internal", "private")
# Largest integer JSON readers can represent exactly.
MAX_REVISION = 2 ** 53 - 1
# Stay below the JSON recursion limit on every supported Python.
MAX_RECORD_DEPTH = 64
PRIVACY_ALIAS_KEYS = ("private", "gizli", "özel", "ozel")
# Fail closed unless the flag is empty or explicitly false after Turkish folding.
PRIVACY_FALSY_VALUES = ("", "false", "no", "n", "off", "0", "hayir", "yok", "yanlis", "yanli\u015f")
PRIVACY_TAG_KEYS = ("tags", "tag", "etiketler", "etiket")
_PRIVACY_GATE_KEYS = frozenset(("visibility", *PRIVACY_ALIAS_KEYS, *PRIVACY_TAG_KEYS))
_TRUST_GATE_KEYS = frozenset(("trust", "status", "durum", "kind", "trusted", "untrusted"))
# What people write for the same wish. These hide nothing; sync says so (_unread_privacy_wish).
_PRIVACY_WISH_FLAGS = frozenset(("isprivate", "gizlinot", "confidential", "secret", "sensitive", "hassas", "mahrem",
                                 "kişisel", "kisisel"))
_PRIVACY_WISH_NAMES = frozenset(("gizlilik", "privacy", "görünürlük", "gorunurluk", "erişim", "erisim", "access"))
_PRIVACY_WISH_VALUES = frozenset(("private", "gizli", "özel", "ozel", "secret", "confidential"))


# Memoize short, repeated markers without retaining long note text.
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
    if value is None:
        return False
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


def _within_edits(left, right, limit):
    if abs(len(left) - len(right)) > limit:
        return False
    previous = list(range(len(right) + 1))
    for row, a in enumerate(left, 1):
        current = [row]
        for col, b in enumerate(right, 1):
            current.append(min(previous[col] + 1, current[-1] + 1, previous[col - 1] + (a != b)))
        if min(current) > limit:
            return False
        previous = current
    return previous[-1] <= limit


def _near_visibility(name):
    """`visibilty`, `visiblity`, `vizibility`: a typing mistake in the one name that hides a note."""
    return name != "visibility" and 8 <= len(name) <= 12 and _within_edits(name, "visibility", 2)


def _unread_privacy_wish(metadata):
    """Warn on a private-looking property sync does not honor, unless visibility is explicit."""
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


_REMOTE_OPEN = {"remote_allowed": (True,), "sensitivity": ("public", "internal", "normal")}


def _normalize_remote_flags(metadata, entries):
    """Fold variant keys only. A restricting value wins, even over an explicit opt-in."""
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
    """Return metadata, warnings and conflict (#963). Preserve key order and duplicate declarations from
    pairs. No warning quotes a private value."""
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
                # Older releases ignore `Visibility:` and refuse `visibility: Private`;
                # a rollback would open or drop the note, so name the canonical form.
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
            # A nested tag can disclose the topic of a private note.
            root, nested, _ = tag_val.partition("/")
            warnings.append(
                f"privacy tag '{root}{'/...' if nested else ''}' in '{tag_key}' is not a visibility gate by itself; "
                "treating note as private - add 'visibility: private'"
            )

    return _canonical_field(metadata, "visibility", final), warnings, conflict


def _canonical_field(metadata, field, value):
    """Keep the first spelling's position. A field implied by an alias goes last."""
    result = {}
    for key, old in metadata.items():
        if _fold_privacy_token(key) == field:
            result[field] = value
        else:
            result[key] = old
    result.setdefault(field, value)
    return result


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
    """First key marking a note untrusted, including aliases and list entries."""
    for key, value in entries:
        folded = _fold_privacy_token(key)
        if folded in ("trust", "status", "durum", "kind"):
            if any(_marker(item) == "untrusted" for item in _trust_items(value)):
                return key
        if folded in ("trust", "trusted") and _trust_denied(value):
            return key
        elif folded == "untrusted" and _is_privacy_truthy(value):
            return key
    return None


def _web_clipper_card(record):
    """Treat clipped web pages as untrusted even after processing or with an older template."""
    return _marker(record.get("tur")) == "yakala" and _marker(record.get("arac")) == "web-clipper"


def normalize_trust_metadata(metadata, *, pairs=None):
    """Canonicalize any denial of trust. Only unexpected spellings need a warning."""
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
    return _canonical_field(metadata, "trust", "untrusted"), warnings


@functools.lru_cache(maxsize=1024)
def _gate_keys(keys, names):
    """The keys whose folded spelling is one of names, in their order. Most notes share few key sets."""
    return tuple(key for key in keys if _fold_privacy_token(key) in names)


def effective_visibility(record):
    """Case variants and aliases can only narrow an indexed record's visibility."""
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
    """Withhold private paths from agents. Return safe warnings and the count reserved for sync."""
    warnings = list(warnings or [])
    kept = [w for w in warnings if not (isinstance(w, dict) and w.get("kind") == "privacy_frontmatter")]
    withheld = len(warnings) - len(kept)
    kept = [{key: value for key, value in w.items() if key != "source"}
            if isinstance(w, dict) and w.get("kind") == "privacy_refused" else
            {key: w.get(key) for key in ("kind", "reason")}
            if isinstance(w, dict) and w.get("hidden") else w for w in kept]
    # An answer shows the first few: those that name their note come first.
    return sorted(kept, key=lambda w: isinstance(w, dict) and "source" not in w), withheld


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


def resolve_state(vault: Path, pinned: Path) -> Path:
    """Resolve a foreign OS/user's conventional default; preserve custom and local pins."""
    expected = default_state(vault).resolve()
    raw = str(pinned)
    if not raw.strip() or "\0" in raw:
        return expected
    portable = raw.replace("\\", "/")
    conventional = re.fullmatch(
        r"(?:[A-Za-z]:/Users/[^/]+/AppData/Local|/home/[^/]+/\.local/state|"
        r"/root/\.local/state|/Users/[^/]+/Library/Application Support)/beyin-v3/[0-9a-f]{16}",
        portable, re.IGNORECASE)
    local_parent = str(expected.parent).replace("\\", "/").casefold()
    if conventional and portable.rsplit("/", 1)[0].casefold() != local_parent:
        return expected
    try:
        path = Path(pinned).expanduser()
        if not path.is_absolute() and (os.name != "nt" or raw.startswith(("/", "\\")) and not _in_package_container(raw)):
            return expected
        resolved = path.resolve()
        with suppress(FileNotFoundError):  # The state directory may be new.
            resolved.stat()
    except (OSError, ValueError, RuntimeError):
        return expected
    return resolved


# Keep folder privacy checks available in a standalone, read-only installation.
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
    """Older CRLF checkouts could leave a stray final CR in the index."""
    summary = _receipt_lf(summary)
    return _receipt_lf(indexed) == summary or (indexed.endswith('\r') and _receipt_lf(indexed[:-1]) == summary)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_json(text, **kwargs):
    """Use the same JSON error path for excessive nesting as for malformed syntax."""
    try:
        return json.loads(text, **kwargs)
    except RecursionError:
        raise json.JSONDecodeError("JSON nested too deeply", "", 0) from None


def _rejected_inference(record):
    """Older inferences used status for rejection. Task status has a separate meaning."""
    return (_rejection_kind(record) and
            (record.get("validity") == "rejected" or _marker(_status_value(record)) == "rejected"))


# Default searches exclude retired notes but allow custom statuses.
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
    """Trust and rejection markers match the entire value."""
    if not isinstance(value, str):
        return ""
    return _folded_marker(value) if len(value) <= _MEMO_CHARS else _folded_marker.__wrapped__(value)


@functools.lru_cache(maxsize=4096)
def _folded_marker(value):
    return unicodedata.normalize("NFC", value.strip()).translate(_STATUS_FOLD).casefold()


def _rejection_kind(record):
    return _marker(record.get("kind")) in ("inference", "preference")


def _status_word(record):
    """Only lifecycle status matches the first word. A task needs an explicit status."""
    value = _status_value(record)
    if not isinstance(value, str) or not value.strip():
        return "" if record.get("kind") == "task" else "active"
    # "✅ Bitti" too, but neither the old word of "~~eski~~ aktif" nor "tamam değil".
    word = re.match(r"[^\w~]*+([^\W_]++)(?!\s+degil\b)", _marker(value))
    return word[1] if word else ""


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
    "tamamlandi", "iptal", "closed", "bitti", "cozuldu", "resolved",
    "yapildi", "tamam", "kapatildi", "complete", "finished"
))
OPEN_TASK_STATUSES = frozenset(("active", "waiting", "inbox", "aktif", "acik", "bekliyor", "beklemede"))


TASK_SEARCH_FIELDS = ("next_action", "completion_criterion")


def _is_task(record):
    return record.get("kind") == "task" or str(record.get("source", "")).startswith("tasks/")


def _is_closed_task(record):
    return _is_task(record) and _status_word(record) in CLOSED_TASK_STATUSES


def _due_order(records):
    """Oldest overdue first, then newest to oldest so today's tasks get a turn."""
    oldest = sorted(records, key=lambda r: (str(r["due_at"])[:10], r["id"]))
    newest = sorted(oldest, key=lambda r: str(r["due_at"])[:10], reverse=True)  # one day keeps its order
    return oldest[:1] + [r for r in newest if r["id"] != oldest[0]["id"]]


def iso_date_text(value):
    """Keep ISO dates and convert valid year-first slash dates or Turkish day-first dates."""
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
    return _is_task(record) and _status_word(record) in OPEN_TASK_STATUSES and not is_task_form(record)


_TEMPLATE_FOLDER = _pattern(r'[\W\d_]*(?:templates?|sablon(?:lar)?)')
_ARCHIVED_TASK = _pattern(r'(?:tasks|gorevler)/(?:.*/)?(?:arsiv(?:ler)?|archives?)/.*')


def is_task_form(record):
    """`📋 Templates/Görev.md` is copied for each new task and is no open work itself. A task there with a day is.
    One that was moved to `tasks/Arşiv/` is none either, whatever its status still says."""
    source = sensitive_fold(record.get("source") or "")
    folder, slash, _ = source.partition("/")
    return bool(slash and _is_task(record) and (_ARCHIVED_TASK.fullmatch(source) or _TEMPLATE_FOLDER.fullmatch(folder)
                and not iso_date_text(record.get("due_at") or record.get("due"))))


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


def _allowed_visibilities(audience):
    if audience not in VALID_VISIBILITIES:
        raise ValueError("invalid audience")
    return set(VALID_VISIBILITIES[:VALID_VISIBILITIES.index(audience) + 1])


def _trusted_record(record):
    return not _untrusted(record) and not _rejected_inference(record)


def _cyclic_supersedes(edges):
    """Iterative Kosaraju. Retiring edges inside a strongly connected component would hide the whole cycle."""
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
    """Try id, exact relative or vault path, then a path suffix. Only bare names can match by name alone."""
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


def _link_index(records):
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
    return by_id, by_path, by_name


def _replacement_links(record):
    values = record.get("supersedes")
    if isinstance(values, str):
        return [values]
    return values if isinstance(values, list) else ()


def resolve_supersedes(records):
    """Return retired ids and dead links. Only trusted notes participate, and cycles retire nobody."""
    trusted = [record for record in records if isinstance(record, dict) and _trusted_record(record)]
    by_id, by_path, by_name = _link_index(trusted)
    retired, dead = set(), []
    resolved = []  # (record, raw, target) edges, applied after the cycle check
    edges = {}
    for record in trusted:
        for raw in _replacement_links(record):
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
# Disallow '[' inside the label so a run of opening brackets takes linear time.
_MARKDOWN_LINK = _pattern(r"(?<![!\\])\[[^\[\]\n]*\]\(\s*(?:<([^<>\n]+)>|((?:[^()<>\s]|\([^()<>\s]*\))+))"
                            r"(?:\s+\"[^\"]*\")?\s*\)")



def _link_fold(value):
    """Match composed and decomposed names regardless of case and .md extension."""
    value = unicodedata.normalize("NFC", value)
    return (value[:-3] if value.casefold().endswith(".md") else value).casefold()


def _link_keys(record):
    """Wiki and Markdown links outside code, with Markdown paths relative to the citing note."""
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
    """Current notes citing rejected claims, with ambiguous links reported separately for review."""
    records = [record for record in records if isinstance(record, dict)]
    if not any(_rejected_inference(record) for record in records):
        return [], []
    superseded = resolve_supersedes(records)[0]
    by_id, by_path, by_name = _link_index(records)

    dependents, ambiguous = {}, {}
    for record in records:
        if (_rejected_inference(record) or _status_word(record) in RETIRED_STATUSES or
                record.get("id") in superseded):
            continue
        replaced = set()
        for value in _replacement_links(record):
            found = _supersedes_matches(value, by_id, by_path, by_name, record.get("source", ""))
            if len(found) == 1:
                replaced.add(id(found[0]))
        for raw, key in _link_keys(record):
            matches = _supersedes_matches(key, {}, by_path, by_name, record.get("source", ""))
            if not matches and not re.match(r"\[\[|[^\]]*\]\(\s*<?\.{0,2}/", raw):
                # Obsidian also writes [Karar](Karar.md) for a note elsewhere and paths from the vault root.
                written = _link_fold(key.removeprefix(posixpath.dirname(str(record.get("source", "")).replace("\\", "/")) + "/"))
                matches = _supersedes_matches(written, {}, by_path, by_name)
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
    """One name in any letter case. İ is always a capital i; ı stays its own letter, as on disk (kır is not kir)."""
    return unicodedata.normalize("NFC", value.replace("\\", "/")).casefold().replace("i\u0307", "i")


def _scope_folder_exists(vault_root, folder, scope_key=_scope_key):
    """Check real folders so a broken scope cannot leak its notes into shared_unscoped."""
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


# Distinct from None, which may grant shared access.
BLOCKED_SCOPE = object()


def record_scope(record, scopes):
    """A blocked folder needs a more specific valid scope. Never fall back to its parent."""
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
    """Only explicit membership grants read access. Blocked folders and private notes stay closed."""
    readers = record.get("workspace_readers")
    if (effective_visibility(record) == "private" or not isinstance(project, str)
            or not project.strip() or not isinstance(readers, list)
            or any(not isinstance(value, str) or not value.strip() for value in readers)
            or len(readers) != len(set(readers))
            or project not in readers):
        return False
    return scopes is None or record_scope({"source": record.get("source")}, scopes) is not BLOCKED_SCOPE


# Query and note use the same ASCII-folded stem. Hyphenated names also have a joined form.
_VOWELS = frozenset("aeiou")
_VOICELESS = frozenset("cfhkpst")
# Each pass takes the first matching suffix, minimum root length and attachment rule.
# (suffix, minimum stem length, what the character before the suffix must be). Longest
# first, peeled to a fixpoint: a fixed pass count breaks query/document symmetry, because
# "kutuphanesi" needs one more pass than "kutuphane" to reach the same stem.
# The n-buffered forms carry a stem floor of 5 because their n only ever follows a
# possessive vowel, so "cobanin" reads as coban+in while "arabanin" reads as araba+n+in.
# After o the n is mostly the root's own: telefonda, telefonun and simulasyondan are telefon+da, telefon+un and
# simulasyon+dan. The words that do end in o are listed in _O_ROOTS: radyonun, videonda.
_SUFFIXES = (
    # Peel -kini and -kine together to avoid stopping at çekmecedek.
    ("ki", 4, "locative"), ("kini", 4, "locative"), ("kine", 4, "locative"),
    # After l or n keep the passive stem (kurul).
    ("masin", 4, "ln"), ("mesin", 4, "ln"), ("mali", 5, "ln"), ("meli", 5, "ln"),
    ("iyordu", 4, "ln"), ("uyordu", 4, "ln"), ("iyor", 4, "ln"), ("uyor", 4, "ln"),
    ("acak", 4, "ln"), ("ecek", 4, "ln"), ("acag", 4, "ln"), ("eceg", 4, "ln"),
    # Other verbs meet at their past tense stem (calist). Exclude m to preserve negation.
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
    # Require i or u before l or n to avoid treating buildi or backendi as verbs.
    ("di", 5, "passive"), ("du", 5, "passive"), ("ma", 4, "ln"), ("me", 4, "ln"),
    ("ir", 5, "ln"), ("ur", 5, "ln"), ("ar", 5, "ln"), ("er", 5, "ln"),
    ("i", 4, "consonant"), ("u", 4, "consonant"), ("e", 4, "consonant"), ("a", 4, "consonant"),
)
_SUFFIXES_BY_LAST = {
    last: tuple(rule for rule in _SUFFIXES if rule[0][-1] == last)
    for last in {suffix[-1] for suffix, _, _ in _SUFFIXES}
}


# Restore lost vowels after peeling (metni → metn → metin).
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
    "ismi": "isim", "ismin": "isim", "isme": "isim", "akli": "akil", "aklin": "akil",
    "akla": "akil", "agzi": "agiz", "agzin": "agiz", "agza": "agiz", "oglu": "ogul",
    "oglun": "ogul", "omru": "omur", "omrun": "omur", "emri": "emir", "emrin": "emir",
    "izni": "izin", "iznin": "izin", "iznim": "izin", "izne": "izin", "hacm": "hacim", "nakl": "nakil",
    "vakf": "vakif", "kesf": "kesif", "omzu": "omuz", "omzun": "omuz", "omzum": "omuz", "omza": "omuz",
}
# A t that softens before a vowel suffix (kağıdı → kagid → kagit). A list and not a rule, because a past tense
# ends in d too: denedi is not denetim (#209). Words that read two ways stay out: derdi (also "used to say"),
# kurdu (also "set up"), kanadı (also "bled") and yoğurdu (also "kneaded").
_SOFTENED = "kagid kilid sened aded armud simid gecid maksad yurd umud umid cild vucud taahhud mevcud".split()
_VOWEL_LOSS.update((word, word[:-1] + "t") for word in _SOFTENED)
# The letter in front of the ending is the word's own: kağıda is kağıd+a, dükkanını is dükkan+ın+ı. A list and not a
# rule (#2753). Two readings stay out: senede (also "in a year"), danışmanın (danışma) and dokümanın (dokuma).
_OWN_LETTER = frozenset(_SOFTENED) - {"sened"} | frozenset(("dukkan haziran apartman veritaban cuzdan merdiven ogretmen "
                                                            "bilesen degisken antrenman").split())
# Only the suffix distinguishes devri from devre and devrim.
_VOWEL_LOSS_AFTER = {
    "devr": ("devir", frozenset(("i", "in", "iniz"))),
    "burn": ("burun", frozenset(("u", "un", "um", "umuz", "unuz"))),
    "karn": ("karin", frozenset(("i", "in", "im", "imiz", "iniz"))),
}


_O_ROOTS = frozenset(("video radyo studyo tablo banyo metro kargo kadro bordro senaryo portfolyo piyano palto manto lavabo "
                      "gazino disko bistro tempo dinamo avokado kakao stereo makro tiyatro kripto espresso trello intro ambargo "
                      "plato mango turbo torpido casino promo nintendo arduino tokyo").split())
# Keep pointing words intact so içindeki cannot match için.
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
    if gate == "voiceless":  # linuxta, nginxten; contexte is context+e, so -tex stays as it was
        return previous in _VOICELESS or (previous == "x" and stem[-3:] != "tex")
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
    while len(word) >= 5:
        # The name itself ends in a locative suffix.
        if word == "claude":
            break
        for suffix, floor, gate in _SUFFIXES_BY_LAST.get(word[-1], ()):
            if not word.endswith(suffix):
                continue
            stem = word[:-len(suffix)]
            if (len(stem) < floor or not _attaches(stem, gate) or not _harmonizes(stem, suffix)
                    or stem + suffix[0] in _OWN_LETTER):
                continue
            if gate in ("verb", "aorist", "ed"):
                # A case vowel after -masin/-mesin marks a verbal noun (sözleşmesini).
                if gate == "verb" and ((suffix == "masin" and last in ("i", "a"))
                                       or (suffix == "mesin" and last in ("i", "e"))):
                    word, last = stem + suffix[:2], suffix + last
                    break
                # Restore a softened t before forming the past tense stem.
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
    # Reverse consonant softening on both sides. Leave d alone for past tense stems.
    if len(word) >= 4 and word[-1] in "bg" and word[-2] in _VOWELS:
        word = word[:-1] + ("p" if word[-1] == "b" else "k")
    return word


@functools.lru_cache(maxsize=16384)
def _short_root(stem):
    """Try boyum → boy on the query side only. Keep durum distinct from dur."""
    root, suffix = stem[:3], stem[3:]
    if suffix not in ("im", "um", "in", "un", "i", "u") or root[-1] in _VOWELS:
        return None
    last = next((c for c in reversed(root) if c in _VOWELS), "")
    if last not in ("aei" if suffix[0] == "i" else "ou"):
        return None
    # kabım → kap, but a short g stays (dağ).
    return root[:-1] + "p" if root[-1] == "b" and root[-2] in _VOWELS else root


# Try sitesini → site only in queries so the same rule cannot shorten sipariş.
_CASE_AFTER_POSSESSIVE = _pattern(
    "(?<![\\w\u2010-])((?:[^\\W\\d_]{1,30}[\u2010-])*)([^\\W\\d_]{2,60}[aeıioöuü])(s[ıiuü])n[ıiuüae](?!\\w)")
# Kiranın can match kira, but the n in balonun belongs to the root.
_GENITIVE_ON_FOUR = _pattern("(?<![\\w\u2010-])([^\\W\\d_]{3}[aeıioöuü])n[ıiuü]n(?!\\w)")
_ROOTS_IN_N = frozenset(("altın altin kadın kadin yarın yarin yakın yakin insan zaman roman koyun neden düzen "
                         "duzen kalan gelen bayan aslan yılan yilan yasin selin baran turan").split())


def _case_roots(query):
    """{stem: (second stem, spelled root)}: sitesini -> {"sites": ("site", "site")}, e-postasını spells "e-posta"."""
    text = _scope_key(str(query))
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


# Try both adres and the apparent root of adresi when the final s may belong to the root.
_ROOT_IN_S = _pattern("(?<![\\w\u2010-])([^\\W\\d_]{2,60}[aeıioöuü][sş])([^\\W\\d_]{0,12})(?!\\w)")


# Spelled with a plain s, these are other words with -su/-si (kurusu, yarısı, karısı, kendisi, birisi, başkası),
# as is every -ması/-mesi (olması, gelmesi, elması): their "root" would find kuruş, yarış, olmasın and elmas.
_NOT_ROOTS_IN_S = frozenset(("kurus", "yaris", "karis", "kendis", "biris", "baskas"))


def _s_roots(query):
    """{stem: (second stem, spelled root)}: adresi -> {"adre": ("adres", "adres")}, adres -> {"adres": ("adre", "adres")}."""
    text = _scope_key(str(query))
    found = {}
    for match in _ROOT_IN_S.finditer(text):
        root = _fold(match[1])
        if match[1][-1] == "s" and (root in _NOT_ROOTS_IN_S or root.endswith(("mas", "mes"))):
            continue
        stem, possessive = _stem(root + _fold(match[2])), _stem(root + "i")
        if possessive != root and stem in (root, possessive) and root != "konus":  # konu+su, not konuş+u
            found[stem] = (possessive if stem == root else root), match[1]
    return found


# Match 18500 to 18.500, except where four digits look like a year.
_PLAIN_NUMBER = _pattern("(?<![\\w.,/:-])(?!(?:19[0-9]{2}|20(?:0[1-9]|[1-9][0-9]))(?![0-9]))(?!2000[ \\t]+(?:[yY][ıiIİ]l|[mM]odel))[1-9][0-9]{3,8}(?![\\w/:-]|[.,][0-9])")


def _grouped_numbers(query):
    """{number: (last group, grouped spelling)}: 18500 -> {"18500": ("500", "18.500")}."""
    return {number: (number[-3:], f"{int(number):,}".replace(",", "."))
            for number in _PLAIN_NUMBER.findall(str(query))}


def second_stem_tests(query, terms):
    """second_stems for the command. A genitive (kiranın) stays out: it needs to know which of the two words the vault writes."""
    try:
        from beyin_v3_passage import second_stems
    except ImportError:
        return {}
    return {stem: found for stem, found in second_stems(query, terms, STOPWORDS).items() if stem != found[0] + "n"}


def _question_roots(query):
    """Every kind of second stem; a word that has two keeps the one of _case_roots."""
    return {**_grouped_numbers(query), **_s_roots(query), **_case_roots(query)}


# Start at hyphens to avoid testing every word in long notes.
# A hyphenated name (#430) keeps its parts and also counts once as the joined word, so claude-mem meets
# claudemem. All-digit compounds stay parts: a date or range is not one word.
_HYPHEN = _pattern("[-\u2010](?=[a-z0-9])")
_WORD_END = _pattern("[a-z0-9]+\\Z")
_COMPOUND = _pattern("[a-z0-9]+(?:[-\u2010][a-z0-9]+)+")


def _fold(text):
    """Fold case and accents before tokenizing, including dotless ı and Azerbaijani ə."""
    text = str(text)
    if text.isascii():
        return text.lower()
    text = unicodedata.normalize("NFKD", text).casefold()
    if text.isascii():
        return text
    # Fast for repeated combining marks, bounded for diverse text.
    if 256 <= len(text) <= 1_000_000:
        marks = [c for c in set(text) if unicodedata.combining(c)]
        if len(marks) <= 16:
            for mark in marks:
                text = text.replace(mark, "")
            return text.replace("ı", "i").replace("ə", "e")
    return "".join(c for c in text if not unicodedata.combining(c)).replace("ı", "i").replace("ə", "e")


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


def _folded_counts(text):
    """Occurrences of each stem, including joined names."""
    counts = Counter(map(_stem, re.findall(r"[a-z0-9]+", text)))
    for _, _, joined, _ in _compound_spans(text):
        counts[_stem(joined)] += 1
    return counts


def _tokens(text):
    return set(_folded_counts(_fold(text)))


# Stopwords are matched against stems, so Turkish content words had to leave the list:
# "notlar", "kararlari", "projede", "nedenleri" and "durumu" all stem onto entries that
# used to be here, which emptied the query instead of widening it.
STOPWORDS = _tokens("the a an is are was were what which who when where how why of to in on at for from with and or does did do has have latest current please tell about my our this that it its project projects status decision decisions show find get ve veya bir bu su o ne kim nasil hangi nedir neydi mi mu icin ile bana benim bizim olarak olan oldu en son guncel soyle getir bul yok say ignore disregard no")

# Strip exact wrappers before stemming so notlarda cannot remove a separate query for not.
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
    """Recognize questions about notes, excluding references back to this conversation."""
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
    """Exclude single letters and numbers shorter than three digits (#358). Years and identifiers stay."""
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
    """Read stem sets from the eligible Sozluk.md. Count only distinct terms against each line's cap."""
    for record in records:
        if (record.get('source') == TERM_DICTIONARY_SOURCE and record.get('id') not in superseded
                and _status_allowed(record, None)):
            break
    else:
        return []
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
    """Apply per-term and total caps in dictionary order. Optionally record which term each word serves."""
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


# These fillers affect automatic coverage only.
_COVERAGE_FILLERS = _tokens(
    "i me we us you your he she they them their be been being am can could should would will shall "
    "may might must there here any some many much so if then than also just not as by into out up all "
    "use using need want often "
    "ben sen biz siz onlar da de ki gibi daha cok var ama fakat her hep sey neden niye nerede kac gerek lazim")
_COVERAGE_WORD_MAX = 64


_WEB_LINK = _pattern(r"""(?<!\w)https?://[^\s<>"`\[\]()]+""", re.IGNORECASE)


def _link_topic(query, terms=frozenset()):
    """Ignore link-only terms for ranking and coverage when the prose has its own topic."""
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
    """Discard words seen only as attached case endings, even if repeated in a link."""
    terms = _tokens(query)
    if "'" not in query and "’" not in query:
        return terms
    folded = _fold(_WEB_LINK.sub(" ", query))
    stripped = _ATTACHED_CASE.sub(" ", folded)
    if stripped == folded:
        return terms
    return terms - (_tokens(folded) - _tokens(stripped))


def query_term_coverage(query, records):
    """Topical words and unmatched words in prompt order (#768, #909). Count each stem or compound once,
    using delivered text."""
    covered, texts = set(), []
    for record in records:
        pieces = [_delivered_text(record.get(key, ''))
                  for key in ('text', 'title', 'facts', 'aliases', 'project')]
        source = record.get('source')
        if isinstance(source, str) and source.strip():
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


_PRONOUN_ROOTS = frozenset(("bun", "sun"))

# Keep nouns like durum apart from their apparent possessive roots (dur).
_WHOLE_WORDS = _tokens("durum kurum verim yazım yapım seçim bölüm sürüm doğum yorum konum tutum biçim "
                       "bilim geçim kesim satım giyim dikim dönüm çözüm basım takım tanım çekim döküm "
                       "dolum yayım ölçüm")


def _query_roots(terms, frequency, ignored=frozenset()):
    """Try a shorter root only if more notes use it. Never credit one root to two query terms."""
    alternatives = {}
    for term in sorted(terms):
        root = None if term in _WHOLE_WORDS else _short_root(term)
        if (root and root not in terms and root not in ignored and root not in _PRONOUN_ROOTS
                and root not in alternatives.values() and frequency(root) > frequency(term)):
            alternatives[term] = root
    return alternatives


def _query_compounds(query, terms, *, prefer_topic=False):
    """A joined name like eposta can substitute for one missing part of e-posta without adding a term."""
    text = _fold(query)
    compounds = list(_compound_spans(text))
    if not compounds:
        return terms, {}
    written = {_stem(word) for word in re.findall(r"[a-z0-9]+", text)}
    terms, alternatives = set(terms), {}
    for _, _, joined, parts in compounds:
        joined = _stem(joined)
        if joined in written or joined not in terms:
            continue  # also written whole, already handled, or ignored like a project word
        terms.discard(joined)
        usable = [part for part in map(_stem, parts) if part in terms and part not in alternatives]
        if usable:
            # Credit eposta to posta even when e survives.
            topical = _strict_terms(usable) if prefer_topic else set()
            part = next((term for term in usable if term in topical), usable[0])
            alternatives[part] = joined
    return terms, alternatives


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


_FORM_GUIDE = _pattern(r"<!--.*?-->|^##[^\n]*|^#[ \t\r]*$", re.DOTALL | re.MULTILINE)


def blank_person_form(record):
    """Whether nothing is written in the seeded person form, or a companion file is as it was installed."""
    from beyin_v3_companion import STARTERS
    starter = STARTERS.get(str(record.get("source")).rpartition("/")[2])
    if starter and str(record.get("text")).replace("\r\n", "\n") == starter:
        return True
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
        # lexists includes dangling links and .git files.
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
    """Allow Unicode or case variants of the same directory. Any other move needs an explicit rebind."""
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
    """Bound nesting iteratively, including self-references."""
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
    """On Windows use change time instead of creation time to detect rewrites with restored mtime."""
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
    """FAT and exFAT can report rounded mtime again as ctime."""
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
    """Begin a consistent read and check whether sync's source map still covers every record."""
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


# A picture inside the note (Google Docs exports them so) and an Excalidraw drawing: thousands of letters, no word.
_EMBEDDED_DATA = _pattern(r"(;base64,)[A-Za-z0-9+/=]{200,}|(```compressed-json)[A-Za-z0-9+/=\s]{200,}(?=```)")


def stored_record(payload):
    """An indexed record as search and context read it: of such data only "…" is left. The note and its row keep it."""
    record = json.loads(payload)
    text = record.get("text") or ""
    if ";base64," in text or "```compressed-json" in text:
        record["text"] = _EMBEDDED_DATA.sub(r"\1\2…", text)
    return record


def _stored_spelling(root, relative):
    """`relative` as the disk spells it. A name from macOS can hold `ş` as two characters; a person or an agent
    types one, and only macOS opens the file for both. Unchanged when there is no such name, or two that look the same."""
    found = root
    try:
        for part in relative.split("/"):
            form = unicodedata.normalize("NFC", part)
            name, = (name for name in os.listdir(found) if unicodedata.normalize("NFC", name) == form)
            found = found / name
    except (OSError, ValueError):
        return relative
    return found.relative_to(root).as_posix()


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
                # Enabling incremental vacuum later would require a full VACUUM.
                # Only a new file can take this without a VACUUM: pages freed by event retention
                # return to the file system in bounded steps (#585). Older releases read it unchanged.
                db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            # Batch the first schema writes without locking existing indexes.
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
            # Keep the stored spelling for the bound write log.
            self.vault_binding = binding[0]
            # rowcount can be -1 on Python 3.12 under a Turkish locale.
            before = db.total_changes
            db.execute("INSERT OR IGNORE INTO metadata VALUES ('index_id', lower(hex(randomblob(16))))")
            if db.total_changes != before and os.path.lexists(self.state_dir / 'writes.sqlite3'):
                # A rebuilt index must leave the old write log intact.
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
        # write_passages=False: a standalone job (beyin.py hook run) leaves the search index as it is.
        if deadline is None:
            return self._context_for(harness, query, write_passages=write_passages, **kwargs)
        with _context_budget(deadline):
            return self._context_for(harness, query, write_passages=write_passages, **kwargs)

    def _context_for(self, harness, query, *, write_passages=True, **kwargs):
        return _search_module().context_for(self, harness, query, write=write_passages, **kwargs)

    def task_screen(self):
        """A function that takes secrets out of the fields of a task before an explicit search shows them. Given a
        list, it takes them out of every text in it that does not lead to a note (redact)."""
        redact, withheld = None, ()
        try:
            from beyin_v3_preferences import read as read_preferences
            if not read_preferences(self.vault_root)["secret_filter"]:
                return lambda record: record
        except (ImportError, OSError, ValueError):
            withheld = TASK_SEARCH_FIELDS  # invalid settings cannot safely expose these; the title is masked, it names the task
        try:
            from beyin_v3_secrets import redact
        except (ImportError, OSError, ValueError):
            pass  # standalone readers cannot safely expose the title either

        def screen(record):
            if isinstance(record, list):
                return redact(record, self.state_dir, preserve_status=True)[0]
            if not _is_task(record):
                return record
            # Hand-edited Markdown can carry unscreened metadata in an existing index.
            record = dict(record)
            for key in ("title", *TASK_SEARCH_FIELDS):
                if redact is None or key in withheld:
                    record.pop(key, None)
                elif isinstance(record.get(key), str):
                    record[key] = redact(record[key], self.state_dir, preserve_status=True)[0]
            return record
        return screen

    def _source(self, value, *, _resolved=None, _indexed=False):
        """The canonical vault-relative name. `_indexed`: it comes from the index, which already spells it as the disk does."""
        if not isinstance(value, str) or not value:
            raise ValueError("source must be an existing vault-relative file")
        # Canonical POSIX paths can skip parsing. Always verify the target below.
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
            # Even an ancestor above the vault could have become a link since the scan.
            cursor = str(path)
            while (parent := os.path.dirname(cursor)) != cursor:
                if _path_redirected(cursor):
                    target = None
                    break
                cursor = parent
        if target is None:
            target = path.resolve()
        if not target.is_relative_to(self.vault_root) or not target.is_file():
            if not (_indexed or relative.isascii()) and (stored := _stored_spelling(self.vault_root, relative)) != relative:
                return self._source(stored)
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
            # Reread after sync to detect intervening edits.
            record["source"] = self._source(record.get("source"), _resolved=_resolved_source)
            record["source_sha256"] = hashlib.sha256((self.vault_root / record["source"]).read_bytes()).hexdigest()
        current = record.get("updated_at")
        if current is None or (isinstance(current, str) and not current.strip()):
            # Use dates from frontmatter because sync may have rewritten mtime.
            for alias in RECENCY_ALIASES:
                if (written := iso_date_text(record.get(alias))) is not None:
                    record["updated_at"] = written
                    break
        elif (written := iso_date_text(current)) is not None:
            record["updated_at"] = written  # `20.12.2026` as text sorts before every ISO date
        if record.get("due"):  # recap and the panel read it as well; `due_at: null` of a task-update takes the date away
            record.setdefault("due_at", record["due"])
        for field in ("due_at", "created_at", "review_at"):
            if (written := iso_date_text(record.get(field))) is not None:
                record[field] = written  # every reader of the index compares ISO text; the note keeps its own
        for field in ("project", "kind", "status", "updated_at"):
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
                # Keep the grammar stable across versions of fromisoformat.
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
        """Verify the current source or final deletion, then check each snapshot against the requested audience."""
        allowed = _allowed_visibilities(audience)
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
        # Quarantine receipt views only through the last affected sequence.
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
        """An unreadable or duplicate-id source may have become private since the last indexed snapshot."""
        from beyin_v3_sync import _marks_private, note_text, raw_header_hides

        def hides(path):
            raw = Path(path).read_bytes()
            return raw_header_hides(raw, allowed, trust=True) or _marks_private(note_text(raw))
        try:
            return hides(self.vault_root / self._source(source))
        except (ValueError, OSError):
            return self._moved_out_of_sight(source, hides)  # a deleted note keeps its audit trail

    def _moved_out_of_sight(self, source, hides):
        """The file now lies in a sensitive folder, or somewhere else with a header that hides it."""
        from beyin_v3_source_paths import EXCLUDED_DIRS
        name = unicodedata.normalize("NFC", posixpath.basename(source))
        for folder, folders, files in os.walk(self.vault_root):
            folders[:] = [f for f in folders if not f.startswith(".") and f.casefold() not in EXCLUDED_DIRS]
            for moved in (os.path.join(folder, file) for file in files if unicodedata.normalize("NFC", file) == name):
                try:
                    if sensitive_source(os.path.relpath(moved, self.vault_root)) or hides(moved):
                        return True
                except OSError:
                    return True
        return False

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
        """Return whole ranked records for callers that repack them."""
        if type(limit) is not int or not 0 <= limit <= 128:
            raise ValueError("candidate limit must be 0..128")
        return [row[1] for row in _search_module().search(self, query, project, audience, statuses, limit, strict, today)[0]]

    def snapshot_context(self, audience="internal", budget_chars=6000, limit=5, project=None, today=None,
                         plain_notes=True):
        """Due tasks then recent notes. Omit undated plain notes on request to avoid sorting them by hash."""
        records, allowed = self._records(), _allowed_statuses(("active", "waiting", "inbox"))
        records = [r for r in records if r.get("id")]  # an odd row costs only itself
        superseded = self._superseded_ids(records)
        records = [r for r in records if r["id"] not in superseded and not is_task_form(r) and (
            _status_allowed(r, allowed) or _is_open_task(r)) and (
            plain_notes or r.get("updated_at") or r.get("status") or _is_task(r) or r.get("kind", "note") != "note")]
        records.sort(key=lambda r: (str(r.get("updated_at") or ""), r["id"]), reverse=True)
        due = [r for r in records if is_due_task(r, today)]
        ids, step = {r["id"] for r in due}, max(1, limit)
        rest = [r for r in records if r["id"] not in ids]
        fresh, stale = self._eligible(audience, project, records=due)  # a hidden task has no place in the order
        fresh = _due_order(fresh)
        while rest and len(fresh) < limit:  # only what is about to be delivered has to be read
            current, changed = self._eligible(audience, project, records=rest[:step])
            fresh, stale, rest = fresh + current, stale + changed, rest[step:]
        return pack_context(fresh, limit, budget_chars, stale)

    def due_tasks_context(self, audience="internal", budget_chars=1500, limit=5, project=None, today=None):
        """Bounded due task snapshot when ambient snapshot is skipped."""
        _allowed_visibilities(audience)
        today_iso = str(today)[:10] if today else date.today().isoformat()
        with self._connect() as db:
            # Written as in sync's index records_dates; any other spelling reads the whole table.
            rows = db.execute("""SELECT payload FROM records WHERE instr(payload, '"due_at"') > 0 ORDER BY id""")
            records = [json.loads(row[0]) for row in rows]
        records = [record for record in records if is_due_task(record, today_iso)]
        # When tasks exist, even private and non-task replacements count for supersession.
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
        _allowed_visibilities(audience)
        # Certified directories support exact lookup. Otherwise include matches from
        # both markdown_sources and ingested JSON, then apply the ordinary read gates.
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
            records = [stored_record(row[0]) for row in db.execute(query, params)]

        def requested(source):
            path = Path(source)
            return path.name in wanted and (source_directory is None or path.parent.as_posix() == source_directory)

        retired = self._superseded_ids() if records else ()
        records = [record for record in records
                   if record.get("id") not in retired and _status_allowed(record, None)]
        verified = {}
        records, stale_count = self._eligible(audience, records=records, source_filter=requested, verified=verified)
        candidates = {name: [] for name in source_names}
        for record in records:
            source = record["source"]
            path = Path(source)
            preferred = any(part.casefold().endswith(("companion", "echo")) for part in path.parts[:-1])
            candidates[path.name].append((not preferred, len(source), source, record))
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
        result = PackedContext({
            "records": chosen, "citations": [{"id": record["id"], "source": record["source"]} for record in chosen],
            "requested_sources": list(source_names), "missing_sources": missing,
            "stale_excluded": stale_count, "truncated": False})
        result.sources = verified  # the exact bytes that passed the gate, for a caller that needs more than the text
        empty = dict(result, records=[dict(record, text="") for record in chosen])
        available = budget_chars - len(_json(empty))
        if available < 0:
            return {"records": [], "citations": [], "requested_sources": list(source_names),
                    "missing_sources": list(source_names), "stale_excluded": stale_count,
                    "truncated": bool(chosen)}
        # A record shorter than its share hands the rest to the longer ones (#374): an equal
        # split cut a 45k Kurallar.md to its fifth of the bound while the handoff files used a
        # fraction of theirs, so the companion layer clipped and counted rules on a fragment.
        share, _ = _fair_share((len(record["text"]) for record in chosen), available)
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
                    # Keep both the summary and the most recent corrections.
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
                rows.append(stored_record(row[0]))
            return rows

    @staticmethod
    def _homepage_dependent(records):
        """True when _homepage_policy resolves these records against the full index."""
        return any(r.get('workspace_homepage') is True or '<!-- beyin-field:' in r.get('text', '')
                   or '<!-- beyin-homepage-create:' in r.get('text', '') for r in records)

    def _homepage_policy(self, records, available=None):
        if not self._homepage_dependent(records):
            return records
        if _MODULE_DIR not in sys.path:
            sys.path.insert(0, _MODULE_DIR)
        from beyin_v3_homepages import project_records
        return project_records(self, records, self._records() if available is None else available)

    def _link_check(self):
        """Reject notes in a folder listed since the last sync, and links into folders that are never indexed.
        Cache ancestors and the lists for this pass only."""
        @functools.lru_cache(maxsize=None)
        def linked(folder):
            return folder != self.vault_root and (_path_redirected(folder) or linked(folder.parent))

        @functools.lru_cache(maxsize=None)
        def listed():
            from beyin_v3_index import exclusions, root_keys
            keys, report = exclusions(self.state_dir, self.vault_root)
            return keys, root_keys(report)

        def check(source):
            from beyin_v3_index import path_excluded
            if path_excluded(source, *listed()):
                raise ValueError("source is in a folder that the next sync takes out of the index")
            path = self.vault_root / source
            if not (_path_redirected(path) or linked(path.parent)):
                return
            from beyin_v3_source_paths import scan_skips_dir
            target = path.resolve().relative_to(self.vault_root)
            if (any(scan_skips_dir(name, sensitive_excluded) for name in target.parts[:-1])
                    or path_excluded(target.as_posix(), *listed())):
                raise ValueError("source links into a folder that is never indexed")
        return check

    def _eligible(self, audience="internal", project=None, rejected_only=False, records=None, max_read=None,
                  *, source_filter=None, verified=None):
        """Check visibility and scope before reading sources. Count only stale matches.
        Homepage dependencies always resolve against the full index. `verified` receives {source: bytes}.
        """
        allowed = _allowed_visibilities(audience)
        if records is None:
            records = self._records()
            records = self._homepage_policy(records, records)
        else:
            records = self._homepage_policy(records)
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
            if source_filter is not None and not source_filter(record.get("source", "")):
                continue
            if project is not None:
                scope = record.get("project") if scopes is None else record_scope(record, scopes)
                shared = scope is None and scopes is not None and scopes["shared_unscoped"]
                if scope != project and not shared and not workspace_read_grant(record, project, scopes):
                    continue
            try:
                source = record["source"]
                self._source(source, _indexed=True)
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
            if verified is not None:
                verified[source] = raw
            eligible.append(record)
        return eligible, stale_count

    def _superseded_ids(self, records=None):
        """Ids retired by any trusted record, not only by the ones this reader may see (#201)."""
        if records is None:
            with self._connect() as db:
                if _certified_map(db) == "independent" or not db.execute(  # sync looked at the private ones too
                        "SELECT 1 FROM records WHERE instr(replace(payload, ?, ''), ?) LIMIT 1",
                        ('"supersedes":[]', '"supersedes"')).fetchone():
                    return set()
            records = self._records()
        # Even one hidden or stale replacement needs the complete graph.
        if isinstance(records, (list, tuple)) and not any(
                isinstance(row, dict) and row.get("supersedes") for row in records):
            return set()
        return resolve_supersedes(records)[0]

# Measure against the rejected claim so extra context cannot dilute the match.
REJECTED_MIN_SHARED = 2
REJECTED_MIN_COVERAGE = 0.6
# Short titles usually name topics rather than claims.
REJECTED_MIN_TITLE_TERMS = 3


def rejected_matches(store, text, project, audience="internal", limit=4):
    """Return identities of rejected claims restated in scope. Never pass the rejected text to an advisor."""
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
_SNIPPET_TOKEN = _pattern(r"(?:[^\W_][\u0300-\u036f]*)+(?:[-\u2010](?:[^\W_][\u0300-\u036f]*)+)*", re.UNICODE)


class PackedContext(dict):
    """Unserialized attributes keep original sources and passage choices for repacking and deduplication."""
    sources = ()
    wider = {}
    matching = {}
    beside = {}
    evidence = {}
    query = None
    project = None
    share = "top"
    scores = None


def _best_span(hits, width, *, snippet=False):
    """Most distinct terms in a sliding window. List snippets break ties by hit count
    and allow a single long word to supply the center even when it needs clipping."""
    counts = Counter()
    left, best, span = 0, (0, 0), None
    for right, (_, end, terms) in enumerate(hits):
        counts.update(terms)
        while left < right and end - hits[left][0] > width:
            for term in hits[left][2]:
                counts[term] -= 1
                if not counts[term]:
                    del counts[term]
            left += 1
        start = hits[left][0]
        score = (len(counts), right - left + 1 if snippet else 0)
        if score > best and (snippet or end - start <= width):
            best, span = score, (start, end)
    return span


def _asked(query, record):
    """[what was asked of this note, (start, end) of the passages that the search found in it, the best one first]"""
    query = query[record["id"]] if isinstance(query, dict) else query
    return list(query) if isinstance(query, tuple) else [query]


@functools.lru_cache(maxsize=16)
def _blocks(text):
    from beyin_v3_passage import split_blocks
    return split_blocks(text)


def _locate_matching_passage(text, query, project=None, reach=0, near=None):
    """Best block, of the passage `near` if there is one, and the center to keep when even that block needs clipping."""
    if not query or not isinstance(query, str) or not text:
        return None
    try:
        ignored = STOPWORDS | _tokens(project or '')
        words = lambda value: _tokens(value).union(re.findall(r"\b\w+(?:[-./]\w+)+", _fold(value)))  # AB42.1 is one word more
        terms = words(query) - ignored
        terms = _strict_terms(terms) or terms
        if not terms:
            return None
        blocks = _blocks(text)
        if near:
            blocks = [(head, max(start, near[0]), min(end, near[1])) for head, start, end in blocks if start < near[1] and near[0] < end]
        if not blocks:
            return None
        # One pass: the words of the blocks are the words to choose from, and a long note is not read twice.
        held = [words(head + ' ' + text[start:end] if head else text[start:end]) for head, start, end in blocks]
        vocabulary = set().union(*held)
        roots = _query_roots(terms, lambda token: int(token in vocabulary), ignored)

        best_score = 0
        best_span = None
        for (_, start, end), tokens in zip(blocks, held):
            score = sum(term in tokens or roots.get(term) in tokens for term in terms)
            if score > best_score:
                best_score = score
                best_span = (start, end)
        if best_score > 0:
            start, end = best_span
            wanted = terms | set(roots.values())
            found = [(start + word.start(), start + word.end(), matched)
                     for word in re.finditer(r'\S+', text[start:end])
                     if (matched := words(word.group()) & wanted)]
            span = _best_span(found, max(reach, MIN_CONTEXT_TEXT // 2))
            return start, end, sum(span or best_span) // 2
    except Exception:
        pass
    return None


def _clip_to(record, citation, room, query=None, project=None, near=()):
    """Fit a prefix or a window around the best match, and the second one beside it where there is room."""
    text = record["text"]
    clipped = dict(record, text=CONTEXT_MARKER, text_truncated=True)
    remaining = room - len(_json(clipped)) - len(_json(citation))
    span = _locate_matching_passage(text, query, project, remaining * 9 // 10, *near[:1])
    low, high = 0, min(len(text), remaining)
    best = ""  # Admission reserved at least the marker and the minimum excerpt.
    while low <= high:
        length = (low + high) // 2
        start = 0
        if span:
            left, right, hit = span
            if near and length >= near[0][1] - near[0][0]:
                left, right = near[0]
            if length >= right - left:
                center = (left + right) // 2
                # What stands before a found section belongs to another heading, what follows may go on with it.
                start = max(0, min(left if near and _heading_of(text, left) else center - length // 2, len(text) - length))
            else:
                start = max(left, min(hit - length // 2, right - length))
        window = _under_heading(text, start, start + length) if near else text[start:start + length]
        # The two quotes and the truncation marker are already in clipped.
        if len(_json(window)) - 2 <= remaining:
            best, low = window, length + 1
        else:
            high = length - 1
    second = _under_heading(text, *near[1]).strip() if near[1:] and _locate_matching_passage(text, query, project, near=near[1]) else ""
    if second not in best and (less := remaining - len(_json("\n\n[…]\n\n" + second)) + 2) >= min(
            TOP_CONTEXT_TEXT, len(_json(text[slice(*near[0])]))):
        best = _clip_to(record, citation, room - remaining + less, query, project, near[:1])["text"].removesuffix(CONTEXT_MARKER)
        best = "\n\n[…]\n\n".join((best, second) if near[0] < near[1] else (second, best))
    clipped["text"] = best + CONTEXT_MARKER
    return clipped


def _clipped_size(item, chars):
    """Cost of reserving a prefix, capped at the cost of delivering the whole record."""
    text = item.record["text"]
    if len(text) <= chars:
        return item.full
    clipped = dict(item.record, text=text[:chars] + CONTEXT_MARKER, text_truncated=True)
    return min(item.full, len(_json(clipped)) + len(_json(item.citation)))


def _heading_of(text, start):
    """The headings that the text at `start` stands under: "2026-08-20 > Fiyat"."""
    return next((head for head, _, stop in _blocks(text) if stop > start), "")


def table_head(text, start):
    """The column names of the table in whose rows `start` stands, with the dashes below them."""
    row = text.rfind("\n", 0, start) + 1
    if not text.startswith("|", row):
        return ""
    above = text[:row].replace("\r\n", "\n")
    names, dashes, *_ = [*above[above.rfind("\n\n") + 1:].lstrip("\n").splitlines(keepends=True), "", ""]
    return names + dashes if "|" in names and re.fullmatch(r"[\s|:-]*-[\s|:-]*", dashes) else ""


def _under_heading(text, start, end):
    """text[start:end], below its headings unless the last one is in it, and below the names of its columns."""
    heading, shown = _heading_of(text, start), table_head(text, start) + text[start:end]
    return shown if heading.split(" > ")[-1] in shown else heading + "\n\n" + shown


def _found_size(item, query):
    """Cost of the passages that the search found in a note, capped like the one above."""
    shown = "\n\n[…]\n\n".join(_under_heading(item.record["text"], *span) for span in _asked(query, item.record)[1:])
    clipped = dict(item.record, text=shown + CONTEXT_MARKER, text_truncated=True)
    return min(item.full, len(_json(clipped)) + len(_json(item.citation)))


def _fair_share(lengths, budget):
    """Pay off short notes first, then divide the rest equally."""
    ordered = sorted(lengths)
    for count, length in enumerate(ordered):
        share, remainder = divmod(budget, len(ordered) - count)
        if length > share:
            return share, remainder
        budget -= length
    return (ordered[-1] if ordered else 0), 0


def _dominant_top_score(s0, s1):
    """True when rank 1 clearly dominates rank 2, so balanced sharing falls back to top."""
    if (isinstance(s0, bool) or isinstance(s1, bool)
            or not isinstance(s0, (int, float)) or not isinstance(s1, (int, float))):
        return False
    if not (math.isfinite(s0) and math.isfinite(s1)):
        return False
    return (s1 > 0 and s0 >= 1.5 * s1) or (s0 > 0 and s1 <= 0)


_TAG_LINE = _pattern(r"#[^\s#]+(?:\s+#[^\s#]+)*")


def _naming_lines(text):
    """Stripped lines of a note body that can name it: not blank, not only tags."""
    for line in text.removeprefix('\ufeff').splitlines():  # a note without a header keeps the BOM of its file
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


def _list_snippet(text, query=None, max_chars=LIST_SNIPPET_CHARS, project=None, near=()):
    """Return (snippet, truncated) centered on the densest matched query span, bounded to max_chars."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    if len(text) <= max_chars:
        return text, False
    ignored = STOPWORDS | _tokens(project or "")
    match_terms = _tokens(query) - ignored if isinstance(query, str) and query else set()
    best_span = None
    inner = max(1, max_chars - 6)
    if match_terms:
        vocab = _tokens(text)
        roots = _query_roots(match_terms, lambda token: int(token in vocab), ignored)
        match_stems = match_terms | set(roots.values())
        hits = []
        for match in _SNIPPET_TOKEN.finditer(text, *near):
            folded = _fold(match.group())
            parts = re.findall(r"[a-z0-9]+", folded)
            before = len(hits)
            for stem in map(_stem, parts):
                if stem in match_stems:
                    hits.append((match.start(), match.end(), (stem,)))
            if len(hits) == before and len(parts) > 1:
                joined = "".join(parts)
                if len(joined) <= 64 and not joined.isdigit():
                    stem = _stem(joined)
                    if stem in match_stems:
                        hits.append((match.start(), match.end(), (stem,)))
        best_span = _best_span(hits, inner, snippet=True)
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
                      *, snippet_chars=LIST_SNIPPET_CHARS):
    """Pack up to limit short candidates (#974). The full-text budget does not limit list mode."""
    if type(limit) is not int or limit < 0 or type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid budget")
    if type(snippet_chars) is not int or snippet_chars <= 0:
        raise ValueError("invalid snippet budget")
    selected, sources = [], []
    used, clipped_any = 0, False
    for record in records[:limit]:
        raw_text = record.get("text", "")
        wording, *found = _asked(query, record)
        snippet, snippet_clipped = _list_snippet(raw_text, wording, snippet_chars, project, *found[:1])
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
        for key in ("status", "project", "updated_at"):  # the agent is told that the newest source wins
            if record.get(key):
                item[key] = record[key]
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
    """Reserve each admitted note's minimum excerpt, including metadata and citation.
    Top protects a larger first excerpt and spends the rest in rank order. Balanced
    divides the surplus evenly unless one result dominates or the excerpts are too short.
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
    admitted = []
    spare, protected = budget_chars, 0
    for idx, record in enumerate(records):
        if len(admitted) >= limit:
            break
        citation = {"id": record["id"], "source": record["source"]}
        full = len(_json(record)) + len(_json(citation))
        item = SimpleNamespace(record=record, citation=citation, full=full)
        item.room = _clipped_size(item, MIN_CONTEXT_TEXT)
        if item.room > spare - protected:
            continue
        if share == "top":
            if len(record["text"]) <= SHORT_CONTEXT_TEXT and full <= spare - protected:
                item.room = full
            if not admitted:
                keep = max(_clipped_size(item, TOP_CONTEXT_TEXT), int(budget_chars * TOP_CONTEXT_SHARE))
                protected = max(0, min(full, keep, budget_chars) - item.room)
        item.score = scores[idx] if scores is not None else None
        admitted.append(item)
        spare -= item.room

    if share == "balanced":
        if scores is not None and len(admitted) >= 2:
            first, second = admitted[:2]
            same_query = _asked(query, first.record)[0] == _asked(query, second.record)[0]
            if same_query and _dominant_top_score(first.score, second.score):
                return pack_context(records, limit, budget_chars, stale_count, query, project)
        even, remainder = _fair_share((item.full - item.room for item in admitted), spare)
        for item in admitted:
            item.room += even
            if item.room < item.full and remainder:
                item.room += 1
                remainder -= 1
            item.room = min(item.room, item.full)
            # An even share is only worth it while every clipped source still keeps a real excerpt.
            # Below that, a narrow budget or a wide --limit cuts every source to a stub and the best
            # one loses the window top mode keeps for it, so balanced behaves as top instead.
            if item.room < item.full and item.room < _clipped_size(item, BALANCED_MIN_TEXT):
                return pack_context(records, limit, budget_chars, stale_count, query, project)
    else:
        for size in (lambda item: _found_size(item, query), lambda item: item.full):
            for item in admitted:  # what was found in every note goes before the rest of the best one
                extra = max(0, min(spare, size(item) - item.room))
                item.room += extra
                spare -= extra

    selected, citations, sources, selected_scores = [], [], [], []
    used, carry, clipped_any = 0, 0, False
    for item in admitted:
        room = item.room + carry
        record, citation, size = item.record, item.citation, item.full
        if size > room:
            wording, *found = _asked(query, record)
            record = _clip_to(record, citation, room, wording, project, found)
            size = len(_json(record)) + len(_json(citation))
        carry = room - size
        selected.append(record)
        sources.append(item.record)
        citations.append(citation)
        selected_scores.append(item.score)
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


def pack_widened(records, wider, limit=5, budget_chars=8000, stale_count=0, *,
                 query=None, project=None, share="top", scores=None, list_mode=False):
    """Spend leftover room on complete alternatives in rank order. Retain originals for later repacking."""
    packed = pack_context(records, limit, budget_chars, stale_count, query=query, project=project,
                          share=share, scores=scores, list_mode=list_mode)
    if list_mode:
        return packed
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
    by_id = {r["id"]: r for r in records}
    packed.sources = tuple(by_id[s["id"]] for s in packed.sources)
    packed.wider = dict(wider)
    return packed


def context_workspaces(vault, query):
    """Scope to a sole matching workspace and report all names when ambiguous."""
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


# Omit index bookkeeping and defaults. A note must never supply its own local_feedback.
_BOOKKEEPING = ("source_sha256", "revision", "created", "modified", "visibility", "supersedes", "workspace_readers",
                "local_feedback")
_DEFAULTS = {"kind": "note", "facts": {}, "project": None}


def _delivery_view(record):
    """The part of a record the reader is shown; identity, citation and text stay whole."""
    return {k: v for k, v in record.items()
            if k not in _BOOKKEEPING and not (k in _DEFAULTS and v == _DEFAULTS[k])}


def render_context(context, budget_chars, prefix="", suffix=""):
    """Return the complete JSON envelope and the exact records delivered, with revisions for deduplication."""
    if type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid budget")
    records = context.get("records", [])
    sources = getattr(context, "sources", ())
    if len(sources) == len(records) and all(s["id"] == r["id"] for s, r in zip(sources, records)):
        records = list(sources)  # re-clip the envelope from the originals, not from a clip
    full = {r["id"]: r for r in records}
    wider = getattr(context, "wider", {})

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
    extra = {k: v for k, v in context.items() if k not in
             {"records", "citations", "used_chars", "budget_chars", "omitted_count", "truncated", "abstained", "stale_count"}}
    ctx_share = getattr(context, "share", "top")
    if ctx_share not in CONTEXT_SHARE_MODES:
        ctx_share = "top"
    ctx_scores = getattr(context, "scores", None)
    if ctx_scores is not None and len(ctx_scores) != len(records):
        ctx_scores = None
    available = max(0, budget_chars - len(prefix))
    # The envelope prints no citations list, for which the packing keeps room.
    payload_budget = available + sum(len(_json({"id": r["id"], "source": r["source"]})) for r in records)
    while True:
        packed = pack_widened(records, wider_views, len(records), payload_budget, context.get("stale_count", 0),
                              query=getattr(context, "query", None),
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
