"""Directory names the user keeps out of the source index. Machine-local, no models.

`<state>/index.json` holds `{"excluded_dirs": ["3rdparty", "target"]}`: bare directory names
that the sync walk never descends into, at any depth. `<state>/index-root.json` holds
`{"root_excluded_dirs": ["tmp"]}`: bare directory names kept out of the index at the vault root
only, kept in its own file so rolling back to a release before root-only exclusions never makes
`index.json` invalid. The engine prunes nothing by name on its own beyond beyin_v3_sync.EXCLUDED_DIRS:
"Vendor" or "External" is a vendored code tree in one vault and a folder of supplier notes in
another, so the user decides and every active name is shown by `sync` and `doctor`. This is an
index setting, not a privacy boundary: a release before these files ignores them and indexes
everything again; `visibility: private` is what keeps a source out of context. Within a release
that reads them, a file that stops being fully valid never widens the index on its own: see
exclusions().
"""
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
from beyin_v3_companion import DEFAULT_DIRECTORY, directory as companion_directory

CONFIG_NAME = 'index.json'
ROOT_CONFIG_NAME = 'index-root.json'
MAX_CONFIG_BYTES = 65536
MAX_EXCLUDED_DIRS = 64
MAX_NAME_CHARS = 255
REPORT_LIMIT = 20
# Folders the engine reads back through the index: note-create and task-create verify the new
# source in it, and the session opening reads the companion files from it. A name-only list
# cannot tell the top-level folder from a nested one, so these names are refused outright.
PROTECTED_DIRS = ('knowledge', 'notes', 'tasks')
# Names that usually mean a copy of someone else's code. Never pruned on their own; doctor
# points at them only when the tree also carries upstream documents, which a notes folder
# that merely shares the name (supplier notes under "Vendor") does not.
VENDORED_HINT_DIRS = frozenset({'3rdparty', 'third_party', 'third-party', 'thirdparty', 'vendor', 'vendored', 'external'})
UPSTREAM_DOCS = frozenset({'readme.md', 'security.md', 'code_of_conduct.md', 'contributing.md', 'changelog.md', 'license.md'})
ARCHIVE_HINT_DIRS = frozenset({
    '📦 900-archive', '900-archive', 'archive', 'archives',
    '📦 900-arsiv', '900-arsiv', 'arsiv', 'arsivler',
    '📦 900-arşiv', '900-arşiv', 'arşiv', 'arşivler',
})
# Words that often name a private top-level folder but that the built-in filter
# (beyin_v3.sensitive_excluded) does not skip: "🔐 400-Vault", "Personal-Finance", "Wallet".
# Matched against whole folded words, so "Vaultwarden Notes" or "Keyboard" are not named. Only a
# review list: the user decides, and a release that adds a word here leaves the index as it was.
# Left out on purpose because ordinary notes folders carry them: key (Key Ideas), bank (Memory
# Bank), personal, accounts, tokens, anahtar (Anahtar Kelimeler). A pattern string, not a
# compiled one: sync imports this module on the hook path and never needs it.
REVIEW_WORDS = (
    r'(?:vault|wallet|finance|passport|invoice|keychain)s?|financial|banking|tax(?:es)?|salary|salaries|payroll'
    r'|passwd|keys|confidential|sensitive'
    r'|(?:patient|client|clinic|therapist)s?|clinical|therap(?:y|ies)|health(?:care)?'
    r'|(?:cuzdan|banka|pasaport|hassas|mahrem|danisan|hasta|terapi|terapist|seans|klini[kg]|sagli[kg])(?:lar|ler)?(?:i|im|in|imiz|iniz|leri|lari|m|n|si|miz|niz)?'
    r'|anahtarlar(?:i|im|in|imiz|iniz|m|n|miz|niz)?')
REVIEW_LIMIT = 20


def dir_key(name):
    """One comparison key per directory name, whatever case or Unicode form it arrives in.

    macOS may hand out NFD names and the common volumes are case-insensitive. Turkish dotted
    and dotless i fold together (U+0130, I, U+0131 and i are one letter here), so a name typed
    in any case matches the folder; str.casefold() alone keeps U+0130 and U+0131 apart from i.
    """
    if name.isascii():
        return name.casefold()
    text = unicodedata.normalize('NFC', name).replace('\u0130', 'i').replace('\u0131', 'i')
    return unicodedata.normalize('NFC', text.casefold().replace('i\u0307', 'i'))


_ALPHABET = {letter: (1, rank) for rank, letter in enumerate('abcçdefgğhıijklmnoöpqrsştuüvwxyz')}
_ALPHABET.update({'â': _ALPHABET['a'], 'î': _ALPHABET['i'], 'û': _ALPHABET['u']})


def turkish_order(text):
    """Sort key for a list a person reads: the Turkish alphabet, letter case ignored.

    Code points put Ç, Ö, Ü, İ and Ş after Z. Digits and signs stay before the letters, every
    other character after them. A key for order only, never for a comparison.
    """
    folded = unicodedata.normalize('NFC', text).replace('I', 'ı').casefold().replace('i\u0307', 'i')
    return [_ALPHABET.get(char, (0 if char < 'a' else 2, ord(char))) for char in folded]


_PROTECTED_KEYS = frozenset(dir_key(name) for name in PROTECTED_DIRS + (DEFAULT_DIRECTORY,))


def companion_key(vault, keys):
    """The key of this vault's companion folder when the list names it, else None.

    The folder is resolved only when a top-level entry carries a listed name. A vault with
    thousands of files at its root then pays one directory listing per sync for this check,
    not a stat per entry.
    """
    if vault is None or not keys:
        return None
    try:
        with os.scandir(vault) as entries:
            if not any(dir_key(entry.name) in keys for entry in entries):
                return None
        target = companion_directory(vault)
    except OSError:
        return None  # an unreadable vault fails in the walk itself
    key = dir_key(target.name) if target is not None else None
    return key if key in keys else None


READ_BACK = 'this folder is read back through the index and cannot be excluded: '


def _spacing_ok(name):
    return isinstance(name, str) and bool(name.strip()) and name == name.strip() and len(name) <= MAX_NAME_CHARS


def _bare(name):
    return not ('/' in name or '\\' in name or name in ('.', '..') or any(ord(char) < 32 or ord(char) == 127 for char in name))


def listable(name):
    """True when index.json can hold this as a directory name (protected names aside)."""
    return _spacing_ok(name) and _bare(name)


def _parse(value, vault=None):
    """(names, problems): every entry that is a bare directory name, first spelling of each kept,
    and what else is wrong with the file, in the order check() reports it. A value with no name
    list at all raises ValueError."""
    if not isinstance(value, dict):
        raise ValueError('index settings accept only excluded_dirs')
    problems = []
    if set(value) - {'schema', 'excluded_dirs'} or value.get('schema', 1) != 1:
        problems.append('index settings accept only excluded_dirs')
    names = value.get('excluded_dirs', [])
    if not isinstance(names, list):
        raise ValueError(f'excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
    if len(names) > MAX_EXCLUDED_DIRS:
        problems.append(f'excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
    result, seen = [], {}
    for name in names:
        if not _spacing_ok(name):
            problems.append('excluded_dirs entries must be directory names without surrounding spaces: ' + repr(name)[:80])
            continue
        if not _bare(name):
            problems.append('excluded_dirs takes bare directory names, matched at any depth, not paths: ' + repr(name)[:80])
            continue
        key = dir_key(name)
        if key not in seen:
            seen[key] = name
            result.append(name)
    refused = next((key for key in seen if key in _PROTECTED_KEYS), None) or companion_key(vault, seen)
    if refused is not None:
        problems.append(READ_BACK + repr(seen[refused])[:80])
    return result, problems


def check(value, vault=None):
    """The validated name list, first spelling of each name kept; ValueError says what is wrong.

    All or nothing, for a list about to be written: one bad entry refuses the change, so a typo
    is reported instead of half applied. Reading an existing file is not all or nothing: see read().
    """
    names, problems = _parse(value, vault)
    if problems:
        raise ValueError(problems[0])
    return names


def _parse_root(value, vault=None):
    """(root_names, problems) for index-root.json, matching _parse()'s resilience rules."""
    if not isinstance(value, dict):
        raise ValueError('root index settings accept only root_excluded_dirs')
    problems = []
    if set(value) - {'schema', 'root_excluded_dirs'} or value.get('schema', 1) != 1:
        problems.append('root index settings accept only root_excluded_dirs')
    names = value.get('root_excluded_dirs', [])
    if not isinstance(names, list):
        raise ValueError(f'root_excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
    if len(names) > MAX_EXCLUDED_DIRS:
        problems.append(f'root_excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
    result, seen = [], {}
    for name in names:
        if not _spacing_ok(name):
            problems.append('root_excluded_dirs entries must be directory names without surrounding spaces: ' + repr(name)[:80])
            continue
        if not _bare(name):
            problems.append('root_excluded_dirs takes bare directory names, matched at the vault root, not paths: ' + repr(name)[:80])
            continue
        key = dir_key(name)
        if key not in seen:
            seen[key] = name
            result.append(name)
    refused = next((key for key in seen if key in _PROTECTED_KEYS), None) or companion_key(vault, seen)
    if refused is not None:
        problems.append(READ_BACK + repr(seen[refused])[:80])
    return result, problems


def check_root(value, vault=None):
    """Validated root-only name list; ValueError on the first problem."""
    names, problems = _parse_root(value, vault)
    if problems:
        raise ValueError(problems[0])
    return names


def _read_config(path, parser_fn, vault=None):
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return [], None, False
    except OSError as exc:
        return [], 'unreadable: ' + type(exc).__name__, True
    if not stat.S_ISREG(status.st_mode):
        return [], 'must be a regular file, not a link or a directory', True
    if status.st_size > MAX_CONFIG_BYTES:
        return [], f'larger than {MAX_CONFIG_BYTES} bytes', True
    try:
        # utf-8-sig: Windows PowerShell 5.1 and Notepad write a BOM.
        value = json.loads(path.read_text(encoding='utf-8-sig'))
    except OSError as exc:
        return [], 'unreadable: ' + type(exc).__name__, True
    except ValueError:  # json.JSONDecodeError and UnicodeDecodeError
        return [], 'not valid JSON', True
    try:
        names, problems = parser_fn(value, vault)
    except ValueError as exc:
        return [], str(exc), True
    return names, (problems[0] if problems else None), True


def read(state, vault=None):
    """(names, error, present). No file: no names, no error.

    A file that is not fully valid still yields every entry that is a bare directory name, with
    the first problem as the error: one bad entry must not put the others back into the index.
    A name the engine reads back (a protected name, the companion folder once the companion is
    on again) stays among them, so the folder stays out until the user takes it off the list.
    Only a file with no readable name list yields no names; exclusions() then keeps what the
    last sync kept out."""
    return _read_config(Path(state) / CONFIG_NAME, _parse, vault)


def read_root(state, vault=None):
    """(root_names, error, present) for `<state>/index-root.json`. No file: no names, no error."""
    return _read_config(Path(state) / ROOT_CONFIG_NAME, _parse_root, vault)


def _last_applied_rows(state):
    """(depth keys, root keys) the last committed sync kept out of the index: the two metadata rows.

    Read-only, one connection and best effort: a missing or busy database gives empty sets."""
    empty = frozenset(), frozenset()
    database = Path(state) / 'memory.sqlite3'
    if not database.is_file() or database.is_symlink():
        return empty
    import sqlite3
    rows = 'index_excluded_dirs', 'index_root_excluded_dirs'
    try:
        db = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
        try:
            stored = dict(db.execute('SELECT key, value FROM metadata WHERE key IN (?,?)', rows))
        finally:
            db.close()
    except (OSError, sqlite3.Error):
        return empty

    def names(text):
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return frozenset()
        return frozenset(name for name in value if isinstance(name, str)) if isinstance(value, list) else frozenset()

    return tuple(names(stored.get(row)) for row in rows)


def last_applied(state):
    """Directory keys the last committed sync kept out of the index at any depth, or none."""
    return _last_applied_rows(state)[0]


def _kept(state, keys, root_dir_keys, error, root_error):
    """(kept, root_kept): the names the last sync kept out that a damaged file may no longer list.

    A name can have moved between the two lists since that sync, and a damaged file cannot say so.
    While either file is damaged, the top-level folder of every name the last sync applied, from
    either list, therefore stays out; at any depth only those of index.json, while it is the damaged one."""
    if error is None and root_error is None:
        return frozenset(), frozenset()
    applied, applied_root = _last_applied_rows(state)
    kept = applied - keys if error is not None else frozenset()
    return kept, (applied | applied_root) - root_dir_keys - keys - kept


def exclusions(state, vault=None):
    """(keys, report) for one sync. The report is None while neither index.json nor index-root.json
    exists, so a vault that never set either keeps its exact sync output.

    A privacy scope never widens on its own: while either file is not fully valid, every name it
    still lists and every directory the last sync kept out stay out (`kept` / `root_kept` name the
    latter), until the user fixes or removes the file. Each file fails independently: a broken
    index-root.json never drops excluded_dirs from index.json and vice versa."""
    names, error, present = read(state, vault)
    root_names, root_error, root_present = read_root(state, vault)
    if not present and not root_present:
        return frozenset(), None
    keys = frozenset(dir_key(name) for name in names)
    rkeys = frozenset(dir_key(name) for name in root_names)
    report = {'excluded_dirs': names, 'pruned': 0, 'pruned_dirs': []}
    if root_names:
        report['root_excluded_dirs'] = root_names
    if error is not None:
        report['error'] = error
    if root_error is not None:
        report['root_error'] = root_error
        if error is None:
            report['error'] = f'{ROOT_CONFIG_NAME}: {root_error}'
    kept, root_kept = _kept(state, keys, rkeys, error, root_error)
    if kept:
        keys |= kept
        report['kept'] = sorted(kept)
    if root_kept:
        report['root_kept'] = sorted(root_kept)
    return keys, report


def root_keys(report):
    """Effective comparison keys of the root-only list (active + fallback root_kept)."""
    if not report:
        return frozenset()
    names = report.get('root_excluded_dirs', ())
    kept = report.get('root_kept', ())
    return frozenset(dir_key(name) for name in names) | frozenset(dir_key(name) for name in kept)


def path_excluded(source, keys, root_dir_keys=frozenset()):
    """True when `source` sits under an excluded directory (any depth) or root-excluded directory."""
    parts = [part for part in os.fspath(source).replace('\\', '/').split('/')[:-1] if part and part != '.']
    if not parts:
        return False
    if keys and any(dir_key(part) in keys for part in parts):
        return True
    return bool(root_dir_keys and dir_key(parts[0]) in root_dir_keys)


def applied_keys(keys, walk_skips=()):
    """The listed names that take something out of the index.

    The walk skips dot directories and its own names (walk_skips) with or without the list, so
    listing one of those changes nothing in the index. It must change nothing for the readers
    that withhold a path under an excluded directory either: `receipts` in the list would hide
    every receipt.
    """
    return frozenset(key for key in keys if not key.startswith('.') and key not in walk_skips)


def root_applied_keys(keys, walk_skips=()):
    """The root-only names that take a top-level directory out of the index."""
    return applied_keys(keys, walk_skips)


def prune(root, directory, dirs, keys, report, root_dir_keys=frozenset()):
    """Drop the excluded names from one os.walk level and note what was skipped.

    `root_dir_keys` are matched only when `directory` is the vault root.
    """
    at_root = bool(root_dir_keys) and Path(directory) == Path(root)
    kept = []
    for name in dirs:
        key = dir_key(name)
        if key in keys or (at_root and key in root_dir_keys):
            report['pruned'] += 1
            if len(report['pruned_dirs']) < REPORT_LIMIT:
                report['pruned_dirs'].append((Path(directory) / name).relative_to(root).as_posix())
            continue
        kept.append(name)
    return kept


def plan_lists(state, vault, add=(), remove=(), root_add=(), root_remove=()):
    """(names, root_names): both lists after applying edits, validated before writing anything.

    Each file is checked for editability only when it is being modified, so a damaged
    index-root.json does not block editing index.json and vice versa."""
    names, error, _present = read(state, vault)
    root_names, root_error, _root_present = read_root(state, vault)
    if add or remove or not (root_add or root_remove):
        # A name that became one the engine reads back is the only problem a change may fix: taking it
        # off the list. Anything else is the user's to repair; a rewrite would drop what it cannot read.
        if error is not None and not error.startswith(READ_BACK):
            raise ValueError(CONFIG_NAME + ' in the runtime state is invalid (' + error + '); fix or remove it first')
        dropped = {dir_key(name) for name in remove}
        names = [name for name in names if dir_key(name) not in dropped]
        names += [unicodedata.normalize('NFC', name) for name in add]
        names = check({'excluded_dirs': names}, vault)
    if root_add or root_remove:
        if root_error is not None and not root_error.startswith(READ_BACK):
            raise ValueError(ROOT_CONFIG_NAME + ' in the runtime state is invalid (' + root_error + '); fix or remove it first')
        root_dropped = {dir_key(name) for name in root_remove}
        root_names = [name for name in root_names if dir_key(name) not in root_dropped]
        root_names += [unicodedata.normalize('NFC', name) for name in root_add]
        root_names = check_root({'root_excluded_dirs': root_names}, vault)
    return names, root_names


def plan(state, vault, add=(), remove=(), root_add=(), root_remove=()):
    """The depth list after removing and adding names, validated as a whole; writes nothing."""
    return plan_lists(state, vault, add, remove, root_add, root_remove)[0]


def _write_json(state, filename, document):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    write_file(state / filename, (json.dumps(document, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def save(state, vault, add=(), remove=(), root_add=(), root_remove=()):
    """Write the modified exclusion file(s). Returns the depth list (`excluded_dirs`).

    `index.json` is written only when `add`/`remove` are given (or when no root options were given,
    preserving legacy `save(state, vault)` callers). `index-root.json` is written only when
    `root_add`/`root_remove` are given so older releases never see an unknown key in `index.json`.
    """
    result, root_result = plan_lists(state, vault, add, remove, root_add, root_remove)
    write_depth = bool(add or remove or not (root_add or root_remove))
    write_root = bool(root_add or root_remove)
    result_keys = {dir_key(name) for name in result}
    root_keys_out = {dir_key(name) for name in root_result}
    moving_to_root = (
        [name for name in read(state, vault)[0]
         if dir_key(name) not in result_keys and dir_key(name) in root_keys_out]
        if (remove and write_root) else []
    )
    moving_to_depth = (
        [name for name in read_root(state, vault)[0]
         if dir_key(name) not in root_keys_out and dir_key(name) in result_keys]
        if (root_remove and write_depth) else []
    )
    # Two files cannot change in one step: never drop a name moving between lists until its
    # destination file is on disk, and never stage more than MAX_EXCLUDED_DIRS in either file.
    if moving_to_root and len(result) + len(moving_to_root) <= MAX_EXCLUDED_DIRS:
        first_depth = result + moving_to_root
        if write_depth:
            _write_json(state, CONFIG_NAME, {'schema': 1, 'excluded_dirs': first_depth})
        if write_root:
            _write_json(state, ROOT_CONFIG_NAME, {'schema': 1, 'root_excluded_dirs': root_result})
        if first_depth != result:
            _write_json(state, CONFIG_NAME, {'schema': 1, 'excluded_dirs': result})
    elif moving_to_root:
        keep_root = moving_to_depth and len(root_result) + len(moving_to_depth) <= MAX_EXCLUDED_DIRS
        first_root = root_result + moving_to_depth if keep_root else root_result
        if write_root:
            _write_json(state, ROOT_CONFIG_NAME, {'schema': 1, 'root_excluded_dirs': first_root})
        if write_depth:
            _write_json(state, CONFIG_NAME, {'schema': 1, 'excluded_dirs': result})
        if first_root != root_result:
            _write_json(state, ROOT_CONFIG_NAME, {'schema': 1, 'root_excluded_dirs': root_result})
    else:
        if write_depth:
            _write_json(state, CONFIG_NAME, {'schema': 1, 'excluded_dirs': result})
        if write_root:
            _write_json(state, ROOT_CONFIG_NAME, {'schema': 1, 'root_excluded_dirs': root_result})
    return result


def review_name(name):
    """True when a folder name carries a REVIEW_WORDS word once emoji, digits, punctuation, case
    and camelCase are set aside: "🔐 400-Vault", "Personal-Finance", "MyWallet", "Cüzdanım"."""
    from beyin_v3 import sensitive_fold
    spaced = re.sub(r'(?<=[a-zçğıöşü])(?=[A-ZÇĞİÖŞÜ])', ' ', unicodedata.normalize('NFC', name))
    return any(re.fullmatch(REVIEW_WORDS, word) for word in re.findall(r'[^\W\d_]+', sensitive_fold(spaced)))


def sensitive_folders(vault, names=()):
    """Top-level folders of the vault by how their name reads for privacy. Reads one directory.

    `skipped`: the built-in filter already keeps them out of sync and automatic context.
    `review`: the name looks private, but the next sync indexes the folder because neither the
    built-in filter nor the user's list (`names`) covers it. Dot folders and links are left out:
    sync never enters them. Each list stops at REVIEW_LIMIT; `truncated` says `review` did.
    """
    from beyin_v3 import sensitive_excluded
    keys = {dir_key(name) for name in names}
    skipped, review = [], []
    with os.scandir(vault) as entries:
        for entry in entries:
            name = entry.name
            if name.startswith('.') or not entry.is_dir(follow_symlinks=False) or dir_key(name) in keys:
                continue
            if sensitive_excluded(name):
                skipped.append(name)
            elif review_name(name):
                review.append(name)
    skipped.sort(key=dir_key)
    review.sort(key=dir_key)
    report = {'skipped': skipped[:REVIEW_LIMIT], 'review': review[:REVIEW_LIMIT]}
    if len(review) > REVIEW_LIMIT:
        report['truncated'] = True
    return report


def vendored_hint(sources, limit=5):
    """Indexed notes under a vendored-looking directory that also holds upstream documents
    (README, SECURITY, CONTRIBUTING ...). Information for doctor; None when there is none."""
    found = {}
    for source in sources:
        parts = source.split('/')
        for depth, part in enumerate(parts[:-1]):
            if dir_key(part) in VENDORED_HINT_DIRS:
                entry = found.setdefault('/'.join(parts[:depth + 1]), [0, False, part])
                entry[0] += 1
                entry[1] = entry[1] or parts[-1].casefold() in UPSTREAM_DOCS
                break
    rows = sorted(((path, count, name) for path, (count, upstream, name) in found.items() if upstream),
                  key=lambda row: (-row[1], row[0]))
    if not rows:
        return None
    names = {}
    for _path, _count, name in rows:
        names.setdefault(dir_key(name), name)
    return {'notes': sum(count for _path, count, _name in rows),
            'dirs': [{'dir': path, 'notes': count} for path, count, _name in rows[:limit]],
            'names': sorted(names.values(), key=dir_key), 'truncated': len(rows) > limit}


def _record_source(item):
    if isinstance(item, dict):
        source = item.get("source")
        return source if isinstance(source, str) else ""
    if isinstance(item, (list, tuple)):
        return item[0] if item and isinstance(item[0], str) else ""
    return str(item)


def archive_hint(sources, records=None, limit=5):
    """Indexed notes under an archive-looking directory that lack a retired status.
    Information for doctor; None when there is none.

    A record whose effective visibility is not public or internal is left out: it never reaches
    automatic context, so retiring or excluding it fixes nothing. companion-compact writes its
    monthly `Arşiv/` files this way. The engine's classifier is used, so an older index row that
    still stores `visibility: internal` next to a privacy flag or tag counts as private too."""
    try:
        from beyin_v3 import RETIRED_STATUSES, _status_word, effective_visibility
    except ImportError:
        def effective_visibility(record):
            return record.get("visibility", "internal") if isinstance(record, dict) else None

        RETIRED_STATUSES = frozenset(("superseded", "retired", "archived", "archive", "deprecated", "obsolete",
                                      "replaced", "arsiv", "arsivlendi", "eski", "emekli", "gecersiz"))
        def _status_word(record):
            value = record.get("status") if isinstance(record, dict) else None
            if not isinstance(value, str) or not value.strip():
                return "" if isinstance(record, dict) and record.get("kind") == "task" else "active"
            import re
            fold = str.maketrans("ŞşĞğÜüÇçÖöİIı", "SsGgUuCcOoiii")
            word = re.match(r"[^\W_]+", unicodedata.normalize("NFC", value.strip()).translate(fold).casefold())
            return word.group(0) if word else ""

    pool = records if records is not None else sources
    found = {}
    for item in pool:
        source = _record_source(item)
        if isinstance(item, dict):
            is_retired = (_status_word(item) in RETIRED_STATUSES
                          or effective_visibility(item) not in ("public", "internal"))
        elif isinstance(item, (list, tuple)):
            is_retired = bool(item[1]) if len(item) > 1 else False
        else:
            is_retired = False
        if not source or is_retired:
            continue
        parts = source.split('/')
        for depth, part in enumerate(parts[:-1]):
            if dir_key(part) in ARCHIVE_HINT_DIRS:
                entry = found.setdefault('/'.join(parts[:depth + 1]), [0, part])
                entry[0] += 1
                break
    rows = sorted(((path, count, name) for path, (count, name) in found.items() if count > 0),
                  key=lambda row: (-row[1], row[0]))
    if not rows:
        return None
    names = {}
    for _path, _count, name in rows:
        names.setdefault(dir_key(name), name)
    return {'notes': sum(count for _path, count, _name in rows),
            'dirs': [{'dir': path, 'notes': count} for path, count, _name in rows[:limit]],
            'names': sorted(names.values(), key=dir_key), 'truncated': len(rows) > limit}


def doctor(state, vault, sources=(), records=None):
    """Read-only report: the active lists, any file that is not applied, and vendored & archive hints.

    `sources` are the indexed source paths. Notes under an already listed name are left out of
    the hints: they leave the index with the next sync."""
    names, error, _present = read(state, vault)
    root_names, root_error, root_present = read_root(state, vault)
    has_error = error is not None or root_error is not None
    report = {'file': CONFIG_NAME, 'excluded_dirs': names,
              'status': 'invalid' if has_error else 'active' if (names or root_names) else 'none'}
    if root_names:
        report['root_excluded_dirs'] = root_names
    if root_present:
        report['root_file'] = ROOT_CONFIG_NAME
    keys = {dir_key(name) for name in names}
    root_dir_keys = {dir_key(name) for name in root_names}
    if error is not None:
        report['error'] = error
    if root_error is not None:
        report['root_error'] = root_error
        if error is None:
            report['error'] = f'{ROOT_CONFIG_NAME}: {root_error}'
    kept, root_kept = _kept(state, keys, root_dir_keys, error, root_error)
    if kept:
        report['kept'] = sorted(kept)
        keys |= kept
    if root_kept:
        report['root_kept'] = sorted(root_kept)
        root_dir_keys |= root_kept
    active_sources = [source for source in sources if not path_excluded(source, keys, root_dir_keys)]
    hint = vendored_hint(active_sources)
    if hint:
        report['vendored_hint'] = hint
    if records is not None:
        active_records = [r for r in records if not path_excluded(_record_source(r), keys, root_dir_keys)]
    else:
        active_records = active_sources
    arch_hint = archive_hint(active_sources, records=active_records)
    if arch_hint:
        report['archive_hint'] = arch_hint
    if vault is not None:
        # Top-level folders whose name looks private and that sync indexes; reads one directory.
        try:
            found = sensitive_folders(vault, keys | root_dir_keys)
        except OSError:  # an unreadable vault root fails in sync and boundary on its own
            found = {'review': []}
        if found['review']:
            counts = {dir_key(name): 0 for name in found['review']}
            for source in sources:
                key = dir_key(source.split('/', 1)[0]) if '/' in source else None
                if key in counts:
                    counts[key] += 1
            report['sensitive_review'] = {
                'dirs': [{'dir': name, 'notes': counts[dir_key(name)]} for name in found['review']],
                **({'truncated': True} if found.get('truncated') else {})}
    return report
