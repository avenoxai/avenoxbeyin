"""Directory names the user keeps out of the source index. Machine-local, no models.

`<state>/index.json` holds `{"excluded_dirs": ["3rdparty", "target"]}`: bare directory names
that the sync walk never descends into, at any depth. The engine prunes nothing by name on
its own beyond beyin_v3_sync.EXCLUDED_DIRS: "Vendor" or "External" is a vendored code tree
in one vault and a folder of supplier notes in another, so the user decides and every active
name is shown by `sync` and `doctor`. This is an index setting, not a privacy boundary: a
release before this file ignores it and indexes everything again; `visibility: private`
is what keeps a source out of context. Within a release that reads it, a file that stops
being fully valid never widens the index on its own: see exclusions().
"""
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata

from beyin_v3_companion import DEFAULT_DIRECTORY, directory as companion_directory

CONFIG_NAME = 'index.json'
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
# Bank), personal, health, accounts, tokens, anahtar (Anahtar Kelimeler). A pattern string, not a
# compiled one: sync imports this module on the hook path and never needs it.
REVIEW_WORDS = (
    r'(?:vault|wallet|finance|passport|invoice|keychain)s?|financial|banking|tax(?:es)?|salary|salaries|payroll'
    r'|passwd|keys|confidential|sensitive'
    r'|(?:cuzdan|banka|pasaport|hassas|mahrem)(?:lar|ler)?(?:i|im|in|imiz|iniz|leri|lari|m|n|si|miz|niz)?'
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
    """(names, root_names, problems): every entry that is a bare directory name, first spelling of
    each kept, the names that only the vault root carries, and what else is wrong with the file, in
    the order check() reports it. A value with no name list at all raises ValueError."""
    if not isinstance(value, dict):
        raise ValueError('index settings accept only excluded_dirs and root_excluded_dirs')
    problems = []
    if set(value) - {'schema', 'excluded_dirs', 'root_excluded_dirs'} or value.get('schema', 1) != 1:
        problems.append('index settings accept only excluded_dirs and root_excluded_dirs')
    names = value.get('excluded_dirs', [])
    if not isinstance(names, list):
        raise ValueError(f'excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
    if len(names) > MAX_EXCLUDED_DIRS:
        problems.append(f'excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
    root_names = value.get('root_excluded_dirs', [])
    if not isinstance(root_names, list):
        raise ValueError(f'root_excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
    if len(root_names) > MAX_EXCLUDED_DIRS:
        problems.append(f'root_excluded_dirs must be a list of at most {MAX_EXCLUDED_DIRS} directory names')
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
    root_result, root_seen = [], {}
    for name in root_names:
        if not _spacing_ok(name):
            problems.append('root_excluded_dirs entries must be directory names without surrounding spaces: ' + repr(name)[:80])
            continue
        if not _bare(name):
            problems.append('root_excluded_dirs takes bare directory names, matched at the vault root, not paths: ' + repr(name)[:80])
            continue
        key = dir_key(name)
        if key not in root_seen:
            root_seen[key] = name
            root_result.append(name)
    refused = next((key for key in seen if key in _PROTECTED_KEYS), None) or companion_key(vault, seen)
    if refused is not None:
        problems.append(READ_BACK + repr(seen[refused])[:80])
    root_refused = next((key for key in root_seen if key in _PROTECTED_KEYS), None) or companion_key(vault, root_seen)
    if root_refused is not None:
        problems.append(READ_BACK + repr(root_seen[root_refused])[:80])
    return result, root_result, problems


def check(value, vault=None):
    """The validated name list, first spelling of each name kept; ValueError says what is wrong.

    All or nothing, for a list about to be written: one bad entry refuses the change, so a typo
    is reported instead of half applied. Reading an existing file is not all or nothing: see read().
    """
    names, root_names, problems = _parse(value, vault)
    if problems:
        raise ValueError(problems[0])
    return names


def _document(state, vault=None):
    """(names, root_names, error, present): the two lists in index.json and what is wrong with it.

    The file is read once: a caller that needs both lists never sees two versions of it, and a
    sync reads the setting once per run.
    """
    path = Path(state) / CONFIG_NAME
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return [], [], None, False
    except OSError as exc:
        return [], [], 'unreadable: ' + type(exc).__name__, True
    if not stat.S_ISREG(status.st_mode):
        return [], [], 'must be a regular file, not a link or a directory', True
    if status.st_size > MAX_CONFIG_BYTES:
        return [], [], f'larger than {MAX_CONFIG_BYTES} bytes', True
    try:
        # utf-8-sig: Windows PowerShell 5.1 and Notepad write a BOM.
        value = json.loads(path.read_text(encoding='utf-8-sig'))
    except OSError as exc:
        return [], [], 'unreadable: ' + type(exc).__name__, True
    except ValueError:  # json.JSONDecodeError and UnicodeDecodeError
        return [], [], 'not valid JSON', True
    try:
        names, root_names, problems = _parse(value, vault)
    except ValueError as exc:
        return [], [], str(exc), True
    return names, root_names, (problems[0] if problems else None), True


def read(state, vault=None):
    """(names, error, present). No file: no names, no error.

    A file that is not fully valid still yields every entry that is a bare directory name, with
    the first problem as the error: one bad entry must not put the others back into the index.
    A name the engine reads back (a protected name, the companion folder once the companion is
    on again) stays among them, so the folder stays out until the user takes it off the list.
    Only a file with no readable name list yields no names; exclusions() then keeps what the
    last sync kept out."""
    names, _root_names, error, present = _document(state, vault)
    return names, error, present


def read_root(state, vault=None):
    """(root_names, error, present) for the root-only list. No file: no names, no error."""
    _names, root_names, error, present = _document(state, vault)
    return root_names, error, present


def last_applied(state):
    """Directory keys the last committed sync kept out of the index (the projections row), or none.

    Read-only and best effort: a missing or busy database gives an empty set."""
    database = Path(state) / 'memory.sqlite3'
    if not database.is_file() or database.is_symlink():
        return frozenset()
    import sqlite3
    try:
        db = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
        try:
            row = db.execute("SELECT value FROM metadata WHERE key='index_excluded_dirs'").fetchone()
        finally:
            db.close()
        value = json.loads(row[0]) if row else []
    except (OSError, ValueError, sqlite3.Error):
        return frozenset()
    return frozenset(name for name in value if isinstance(name, str)) if isinstance(value, list) else frozenset()


def exclusions(state, vault=None):
    """(keys, report) for one sync. The report is None while no index.json exists, so a vault
    that never set this keeps its exact sync output.

    A privacy scope never widens on its own: while the file is not fully valid, every name it
    still lists and every directory the last sync kept out stay out (`kept` names the latter),
    until the user fixes or removes the file."""
    names, root_names, error, present = _document(state, vault)
    if not present:
        return frozenset(), None
    keys = frozenset(dir_key(name) for name in names)
    report = {'excluded_dirs': names, 'pruned': 0, 'pruned_dirs': []}
    if root_names:
        report['root_excluded_dirs'] = root_names
    if error is not None:
        report['error'] = error
        kept = last_applied(state) - keys
        if kept:
            keys |= kept
            report['kept'] = sorted(kept)
    return keys, report


def root_keys(report):
    """The comparison keys of the root-only names a report carries; none when it carries none.

    The root-only list is read from the report, not from the file again: one sync reads
    index.json once, and a caller that needs both lists never sees two versions of it.
    """
    names = (report or {}).get('root_excluded_dirs', ())
    return frozenset(dir_key(name) for name in names)


def applied_keys(keys, walk_skips=()):
    """The listed names that take something out of the index.

    The walk skips dot directories and its own names (walk_skips) with or without the list, so
    listing one of those changes nothing in the index. It must change nothing for the readers
    that withhold a path under an excluded directory either: `receipts` in the list would hide
    every receipt.
    """
    return frozenset(key for key in keys if not key.startswith('.') and key not in walk_skips)


def root_applied_keys(keys, walk_skips=()):
    """The listed names that take a top-level directory out of the index.

    Same rules as applied_keys(): a dot directory or a name the walk skips anyway changes
    nothing here either.
    """
    return frozenset(key for key in keys if not key.startswith('.') and key not in walk_skips)


def prune(root, directory, dirs, keys, report, root_dir_keys=frozenset()):
    """Drop the excluded names from one os.walk level and note what was skipped.

    `root_dir_keys` are the names the user listed for the vault root only: they are dropped
    from the top level and kept everywhere below it.
    """
    kept = []
    for name in dirs:
        key = dir_key(name)
        if key in keys:
            pass
        elif key in root_dir_keys and Path(directory) == Path(root):
            pass
        else:
            kept.append(name)
            continue
        report['pruned'] += 1
        if len(report['pruned_dirs']) < REPORT_LIMIT:
            report['pruned_dirs'].append((Path(directory) / name).relative_to(root).as_posix())
    return kept


def plan_lists(state, vault, add=(), remove=(), root_add=(), root_remove=()):
    """(names, root_names): the two lists after removing and adding names, validated as a whole;
    writes nothing.

    Both lists come from one read of index.json, so a caller that shows what a change would
    leave in place never sees two versions of the file.
    """
    names, root_names, error, _present = _document(state, vault)
    # A name that became one the engine reads back is the only problem a change may fix: taking it
    # off the list. Anything else is the user's to repair; a rewrite would drop what it cannot read.
    if error is not None and not error.startswith(READ_BACK):
        raise ValueError(CONFIG_NAME + ' in the runtime state is invalid (' + error + '); fix or remove it first')
    dropped = {dir_key(name) for name in remove}
    names = [name for name in names if dir_key(name) not in dropped]
    names += [unicodedata.normalize('NFC', name) for name in add]
    root_dropped = {dir_key(name) for name in root_remove}
    root_names = [name for name in root_names if dir_key(name) not in root_dropped]
    root_names += [unicodedata.normalize('NFC', name) for name in root_add]
    return _check_both(names, root_names, vault)


def plan(state, vault, add=(), remove=(), root_add=(), root_remove=()):
    """The list after removing and adding names, validated as a whole; writes nothing."""
    return plan_lists(state, vault, add, remove, root_add, root_remove)[0]


def _check_both(names, root_names, vault=None):
    """Both lists validated as a whole: one bad entry refuses the change."""
    parsed_names, parsed_root, problems = _parse(
        {'excluded_dirs': names, 'root_excluded_dirs': root_names}, vault)
    if problems:
        raise ValueError(problems[0])
    # The parsed lists keep the first spelling of each name.
    return parsed_names, parsed_root


def save(state, vault, add=(), remove=(), root_add=(), root_remove=()):
    """Write the lists. Returns the depth list; the root-only list is written beside it.

    The root-only list is written only when it holds a name: a vault that never used it
    keeps the file it had.
    """
    names, root_names, error, _present = _document(state, vault)
    if error is not None and not error.startswith(READ_BACK):
        raise ValueError(CONFIG_NAME + ' in the runtime state is invalid (' + error + '); fix or remove it first')
    dropped = {dir_key(name) for name in remove}
    result = [name for name in names if dir_key(name) not in dropped]
    result += [unicodedata.normalize('NFC', name) for name in add]
    root_dropped = {dir_key(name) for name in root_remove}
    root_result = [name for name in root_names if dir_key(name) not in root_dropped]
    root_result += [unicodedata.normalize('NFC', name) for name in root_add]
    result, root_result = _check_both(result, root_result, vault)
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.index-', dir=state)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as out:
            document = {'schema': 1, 'excluded_dirs': result}
            if root_result:
                document['root_excluded_dirs'] = root_result
            json.dump(document, out, ensure_ascii=False, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, state / CONFIG_NAME)
        if os.name != 'nt':  # the rename itself survives a crash; Windows has no directory fsync here
            directory = os.open(state, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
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
    """Read-only report: the active list, a file that is not applied, and vendored & archive hints.

    `sources` are the indexed source paths. Notes under an already listed name are left out of
    the hints: they leave the index with the next sync."""
    names, root_names, error, _present = _document(state, vault)
    report = {'file': CONFIG_NAME, 'excluded_dirs': names,
              'status': 'invalid' if error is not None else 'active' if names or root_names else 'none'}
    if root_names:
        report['root_excluded_dirs'] = root_names
    keys = {dir_key(name) for name in names}
    root_dir_keys = {dir_key(name) for name in root_names}
    if error is not None:
        report['error'] = error
        kept = last_applied(state) - keys
        if kept:
            report['kept'] = sorted(kept)
            keys |= kept
    active_sources = [source for source in sources
                      if not any(dir_key(part) in keys for part in source.split('/')[:-1])
                      and not (source.count('/') > 0 and dir_key(source.split('/')[0]) in root_dir_keys)]
    hint = vendored_hint(active_sources)
    if hint:
        report['vendored_hint'] = hint
    if records is not None:
        active_records = [r for r in records
                          if not any(dir_key(part) in keys for part in _record_source(r).split('/')[:-1])]
    else:
        active_records = active_sources
    arch_hint = archive_hint(active_sources, records=active_records)
    if arch_hint:
        report['archive_hint'] = arch_hint
    if vault is not None:
        # Top-level folders whose name looks private and that sync indexes; reads one directory.
        try:
            found = sensitive_folders(vault, names)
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
