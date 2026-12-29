"""Local folder exclusions at any depth (index.json) or at the root (index-root.json).
Keep every readable exclusion and the last sync's coverage when a list is damaged.
Folder exclusions do not replace note visibility checks. The root list has its own file, so a release
before it still finds index.json valid after a rollback.
"""
from collections import Counter
from contextlib import closing
from functools import partial
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

try:
    from beyin_v3_files import sqlite_uri, write_file
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode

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
# Writers and session startup read these folders back through the index.
PROTECTED_DIRS = ('knowledge', 'notes', 'tasks')
# Never pruned by name: "Vendor" can hold supplier notes. Doctor asks only where upstream documents lie too.
VENDORED_HINT_DIRS = frozenset({'3rdparty', 'third_party', 'third-party', 'thirdparty', 'vendor', 'vendored', 'external'})
UPSTREAM_DOCS = frozenset({'readme.md', 'security.md', 'code_of_conduct.md', 'contributing.md', 'changelog.md', 'license.md'})
ARCHIVE_HINT_DIRS = frozenset({
    '📦 900-archive', '900-archive', 'archive', 'archives',
    '📦 900-arsiv', '900-arsiv', 'arsiv', 'arsivler',
    '📦 900-arşiv', '900-arşiv', 'arşiv', 'arşivler',
})
# Review whole words only. A match suggests a folder for review and never prunes it. Left out because
# ordinary folders carry them: key, bank (Memory Bank), personal, accounts, tokens, anahtar.
REVIEW_WORDS = (
    r'(?:vault|wallet|finance|passport|invoice|keychain)s?|financial|banking|tax(?:es)?|salary|salaries|payroll'
    r'|passwd|keys|confidential|sensitive'
    r'|(?:patient|client|clinic|therapist)s?|clinical|therap(?:y|ies)|health(?:care)?'
    r'|(?:cuzdan|banka|pasaport|hassas|mahrem|danisan|hasta|terapi|terapist|seans|klini[kg]|sagli[kg])(?:lar|ler)?(?:i|im|in|imiz|iniz|leri|lari|m|n|si|miz|niz)?'
    r'|anahtarlar(?:i|im|in|imiz|iniz|m|n|miz|niz)?')
REVIEW_LIMIT = 20


def dir_key(name):
    """Compare NFC names with all four Turkish forms of i folded together."""
    if name.isascii():
        return name.casefold()
    text = unicodedata.normalize('NFC', name).replace('\u0130', 'i').replace('\u0131', 'i')
    return unicodedata.normalize('NFC', text.casefold().replace('i\u0307', 'i'))


_ALPHABET = {letter: (1, rank) for rank, letter in enumerate('abcçdefgğhıijklmnoöpqrsştuüvwxyz')}
_ALPHABET.update({'â': _ALPHABET['a'], 'î': _ALPHABET['i'], 'û': _ALPHABET['u']})


def turkish_order(text):
    """Display order distinguishes dotted and dotless i, unlike dir_key."""
    folded = unicodedata.normalize('NFC', text).replace('I', 'ı').casefold().replace('i\u0307', 'i')
    return [_ALPHABET.get(char, (0 if char < 'a' else 2, ord(char))) for char in folded]


_PROTECTED_KEYS = frozenset(dir_key(name) for name in PROTECTED_DIRS + (DEFAULT_DIRECTORY,))


def companion_key(vault, keys):
    """Resolve the companion only if a top-level entry could match."""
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
    return isinstance(name, str) and bool(name) and name == name.strip() and len(name) <= MAX_NAME_CHARS


def listable(name):
    return (_spacing_ok(name) and name not in ('.', '..')
            and not re.search(r'[/\\\x00-\x1f\x7f]', name))


def _parse(value, vault=None, field='excluded_dirs', where='at any depth'):
    """Keep the first spelling of each bare name even if another entry is invalid."""
    only = ('' if field == 'excluded_dirs' else 'root ') + 'index settings accept only ' + field
    if not isinstance(value, dict):
        raise ValueError(only)
    problems = []
    if set(value) - {'schema', field} or value.get('schema', 1) != 1:
        problems.append(only)
    names = value.get(field, [])
    limit = f'{field} must be a list of at most {MAX_EXCLUDED_DIRS} directory names'
    if not isinstance(names, list):
        raise ValueError(limit)
    if len(names) > MAX_EXCLUDED_DIRS:
        problems.append(limit)
    seen = {}
    for name in names:
        if listable(name):
            seen.setdefault(dir_key(name), name)
        elif _spacing_ok(name):
            problems.append(f'{field} takes bare directory names, matched {where}, not paths: ' + repr(name)[:80])
        else:
            problems.append(field + ' entries must be directory names without surrounding spaces: ' + repr(name)[:80])
    refused = next((key for key in seen if key in _PROTECTED_KEYS), None) or companion_key(vault, seen)
    if refused is not None:
        problems.append(READ_BACK + repr(seen[refused])[:80])
    return list(seen.values()), problems


def check(value, vault=None, parse=_parse):
    """Refuse the whole edit on the first error."""
    names, problems = parse(value, vault)
    if problems:
        raise ValueError(problems[0])
    return names


def _read(filename, parse, state, vault=None):
    """Return names, first error and file presence. Even damaged lists exclude readable names."""
    path = Path(state) / filename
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
        value = json.loads(path.read_text(encoding='utf-8-sig'))  # PowerShell 5.1 and Notepad write a BOM
    except OSError as exc:
        return [], 'unreadable: ' + type(exc).__name__, True
    except ValueError:  # json.JSONDecodeError and UnicodeDecodeError
        return [], 'not valid JSON', True
    try:
        names, problems = parse(value, vault)
    except ValueError as exc:
        return [], str(exc), True
    return names, (problems[0] if problems else None), True


_parse_root = partial(_parse, field='root_excluded_dirs', where='at the vault root')
check_root = partial(check, parse=_parse_root)
read = partial(_read, CONFIG_NAME, _parse)
read_root = partial(_read, ROOT_CONFIG_NAME, _parse_root)


def _last_applied_rows(state):
    empty = frozenset(), frozenset()
    database = Path(state) / 'memory.sqlite3'
    if not database.is_file() or database.is_symlink():
        return empty
    import sqlite3
    rows = 'index_excluded_dirs', 'index_root_excluded_dirs'
    try:
        with closing(sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=2)) as db:
            stored = dict(db.execute('SELECT key, value FROM metadata WHERE key IN (?,?)', rows))
    except (OSError, sqlite3.Error):
        return empty

    def names(text):
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return frozenset()
        return frozenset(name for name in value if isinstance(name, str)) if isinstance(value, list) else frozenset()

    return tuple(names(stored.get(row)) for row in rows)


def _scope(state, vault, *, diagnostic):
    """Use identical active and recovered exclusions for sync and doctor."""
    names, error, present = read(state, vault)
    root_names, root_error, root_present = read_root(state, vault)
    if diagnostic:
        status = 'active' if names or root_names else 'none'
        report = {'file': CONFIG_NAME, 'excluded_dirs': names,
                  'status': 'invalid' if error is not None or root_error is not None else status}
    elif present or root_present:
        report = {'excluded_dirs': names, 'pruned': 0, 'pruned_dirs': []}
    else:
        return frozenset(), frozenset(), None
    keys = frozenset(map(dir_key, names))
    roots = frozenset(map(dir_key, root_names))
    if root_names:
        report['root_excluded_dirs'] = root_names
    if diagnostic and root_present:
        report['root_file'] = ROOT_CONFIG_NAME
    if error is None and root_error is None:
        return keys, roots, report
    if error is not None:
        report['error'] = error
    if root_error is not None:
        report['root_error'] = root_error
        if error is None:
            report['error'] = f'{ROOT_CONFIG_NAME}: {root_error}'
    # A name may have moved between lists. Either error must preserve both lists at the root.
    applied, applied_root = _last_applied_rows(state)
    kept = applied - keys if error is not None else frozenset()
    if kept:
        report['kept'] = sorted(kept)
        keys |= kept
    root_kept = (applied | applied_root) - roots - keys
    if root_kept:
        report['root_kept'] = sorted(root_kept)
    return keys, roots | root_kept, report


def exclusions(state, vault=None):
    keys, _, report = _scope(state, vault, diagnostic=False)
    return keys, report


def root_keys(report):
    report = report or {}
    fields = ('root_excluded_dirs', 'root_kept')
    return frozenset(dir_key(name) for field in fields for name in report.get(field, ()))


def path_excluded(source, keys, root_dir_keys=frozenset()):
    parts = [part for part in os.fspath(source).replace('\\', '/').split('/')[:-1] if part and part != '.']
    if not parts:
        return False
    return bool(keys and any(dir_key(part) in keys for part in parts)
                or root_dir_keys and dir_key(parts[0]) in root_dir_keys)


def index_excluded_predicate(state, vault, *, by_parts=False):
    """Predicate for excluded folder parts (by_parts=True) or vault-relative file paths."""
    if state is not None:
        try:
            keys, report = exclusions(state, vault)
            rkeys = root_keys(report)
            if by_parts:
                def excluded(parts):
                    names = [dir_key(part) for part in parts]
                    return any(name in keys for name in names) or bool(names) and names[0] in rkeys
                return excluded
            return lambda source: path_excluded(source, keys, rkeys)
        except Exception:
            pass
    return lambda _arg: False


def applied_keys(keys, walk_skips=()):
    """Ignore already-skipped names so listing receipts cannot hide every receipt."""
    return frozenset(key for key in keys if not key.startswith('.') and key not in walk_skips)


root_applied_keys = applied_keys


def prune(root, directory, dirs, keys, report, root_dir_keys=frozenset()):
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
    """Validate both edits before writing. Only a newly protected name can be repaired by removal."""
    def edit(current, filename, field, check_names, added, removed):
        names, error, _ = current
        if error is not None and not error.startswith(READ_BACK):
            raise ValueError(f'{filename} in the runtime state is invalid ({error}); fix or remove it first')
        dropped = set(map(dir_key, removed))
        kept = [name for name in names if dir_key(name) not in dropped]
        kept.extend(unicodedata.normalize('NFC', name) for name in added)
        return check_names({field: kept}, vault)

    depth = read(state, vault)
    root = read_root(state, vault)
    names, root_names = depth[0], root[0]
    if add or remove or not (root_add or root_remove):
        names = edit(depth, CONFIG_NAME, 'excluded_dirs', check, add, remove)
    if root_add or root_remove:
        root_names = edit(root, ROOT_CONFIG_NAME, 'root_excluded_dirs', check_root, root_add, root_remove)
    return names, root_names


def _write_json(state, filename, document):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    write_file(state / filename, (json.dumps(document, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def save(state, vault, add=(), remove=(), root_add=(), root_remove=()):
    result, root_result = plan_lists(state, vault, add, remove, root_add, root_remove)
    write_root = bool(root_add or root_remove)
    first = result
    if remove and write_root:
        # Publish additions before removals so a partial write never exposes a moved folder.
        listed = {dir_key(name) for name in result}
        first = result + [name for name in read(state, vault)[0] if dir_key(name) not in listed]
    if add or remove or not write_root:
        _write_json(state, CONFIG_NAME, {'schema': 1, 'excluded_dirs': first})
    if write_root:
        _write_json(state, ROOT_CONFIG_NAME, {'schema': 1, 'root_excluded_dirs': root_result})
    if first != result:
        _write_json(state, CONFIG_NAME, {'schema': 1, 'excluded_dirs': result})
    return result


def review_name(name):
    from beyin_v3 import sensitive_fold
    spaced = re.sub(r'(?<=[a-zçğıöşü])(?=[A-ZÇĞİÖŞÜ])', ' ', unicodedata.normalize('NFC', name))
    return any(re.fullmatch(REVIEW_WORDS, word) for word in re.findall(r'[^\W\d_]+', sensitive_fold(spaced)))


def sensitive_folders(vault, names=()):
    """Top-level names already skipped by sync or worth reviewing before the next sync."""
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


def _dir_report(sources, folders, limit, *, require_upstream=False):
    """Count each note under its first matching folder, keeping the spelling on disk."""
    counts, upstream = Counter(), set()
    for source in sources:
        parts = source.split('/')
        for depth, part in enumerate(parts[:-1]):
            if dir_key(part) in folders:
                path = '/'.join(parts[:depth + 1])
                counts[path] += 1
                if require_upstream and parts[-1].casefold() in UPSTREAM_DOCS:
                    upstream.add(path)
                break
    paths = sorted(upstream if require_upstream else counts, key=lambda p: (-counts[p], p))
    if not paths:
        return None
    names = {}
    for path in paths:
        name = path.rsplit('/', 1)[-1]
        names.setdefault(dir_key(name), name)
    return {'notes': sum(counts[p] for p in paths),
            'dirs': [{'dir': p, 'notes': counts[p]} for p in paths[:limit]],
            'names': sorted(names.values(), key=dir_key), 'truncated': len(paths) > limit}


def vendored_hint(sources, limit=5):
    return _dir_report(sources, VENDORED_HINT_DIRS, limit, require_upstream=True)


def _record_source(item):
    if isinstance(item, dict):
        item = item.get("source")
    return item if isinstance(item, str) else ""


def archive_hint(sources, records=None, limit=5):
    """Count only visible, unretired archive notes, including older records with privacy tags."""
    from beyin_v3 import RETIRED_STATUSES, _status_word, effective_visibility
    pool = sources if records is None else records
    visible = (_record_source(r) for r in pool if not isinstance(r, dict) or (
        _status_word(r) not in RETIRED_STATUSES and effective_visibility(r) in ('public', 'internal')))
    return _dir_report(visible, ARCHIVE_HINT_DIRS, limit)


def doctor(state, vault, sources=(), records=None):
    keys, root_dir_keys, report = _scope(state, vault, diagnostic=True)
    active_sources = [source for source in sources if not path_excluded(source, keys, root_dir_keys)]
    if records is not None:
        records = (r for r in records if not path_excluded(_record_source(r), keys, root_dir_keys))
    for key, hint in [('vendored_hint', vendored_hint(active_sources)),
                      ('archive_hint', archive_hint(active_sources, records))]:
        if hint:
            report[key] = hint
    if vault is not None:
        try:
            found = sensitive_folders(vault, keys | root_dir_keys)
        except OSError:
            return report
        if found['review']:
            review = set(map(dir_key, found['review']))
            roots = (dir_key(source.split('/', 1)[0]) for source in sources if '/' in source)
            counts = Counter(root for root in roots if root in review)
            report['sensitive_review'] = {
                'dirs': [{'dir': name, 'notes': counts[dir_key(name)]} for name in found['review']],
                **({'truncated': True} if found.get('truncated') else {})}
    return report
