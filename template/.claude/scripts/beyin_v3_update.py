"""Verified stable-release updates with local journal recovery. Standard library only."""
from contextlib import contextmanager
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import py_compile
import re
import shlex
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile

try:
    from beyin_v3_files import about, names_file
except ImportError:  # not beside this module: an interrupted update, or a load by path
    from contextlib import nullcontext as about

    def names_file(_name):
        return lambda read: read

MAX_PACKAGE = 32 * 1024 * 1024
# Managed hook definitions whose change asks the client for a trust review (beyin_entry.TRUST_REVIEW).
HOOK_FILES = ('.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json', '.kiro/hooks/beyin-v3.json')
# The installer mirrors each starter skill into all client roots. Mirrors
# install_v3.MANAGED_SKILL_PATHS.
MANAGED_SKILL_PATHS = frozenset(root + '/skills/' + name + '/SKILL.md' for root in ('.agents', '.claude', '.kiro')
                                for name in ('beyin', 'beyin-doktor', 'beyin-guncelle'))


# beyin_entry.update_conflict_text knows this text by its first words.
STATE_NOT_WRITABLE = ('cannot write to the state folder: the disk is full or this account may not write there; '
                      'free some space or correct the permission of that folder, then run this again')


def transaction_hook(phase, index=None):
    """Fault-injection seam; no behavior in normal use."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)', value):
        raise ValueError('stable semantic version required')
    return tuple(map(int, value.split('.')))


def allowed(name):
    return name in ('scripts/install_v3.py', 'scripts/beyin_v3.py', 'scripts/beyin_entry.py', 'after-update.json') or bool(re.fullmatch(r'template/\.claude/scripts/beyin_v3(?:_[a-z]+)*\.py', name)) or bool(re.fullmatch(r'template/\.agents/skills/(beyin|beyin-doktor|beyin-guncelle)/SKILL\.md', name))


# The same as in beyin_v3_files.py: recover and rollback must also run where that file is missing.
WAITS = (0.015, 0.03, 0.06, 0.12, 0.24, 0.48)  # seconds between the attempts; under one second in all


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _patiently(operation, *paths, waits=WAITS, recheck=None):
    """Run a rename or a removal; wait only while Windows says that another program holds the file.

    A POSIX PermissionError is a real refusal and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230). A caller that looked at the file
    before it asked passes `recheck`: it looks again after each wait and raises when somebody saved meanwhile.
    """
    for attempt, wait in enumerate((*waits, None)):
        looking = attempt > 0 and recheck is not None
        try:
            if looking:
                recheck()
                looking = False
            return operation(*paths)
        except PermissionError as exc:  # while looking: the file cannot even be read yet
            if os.name != 'nt' or not looking and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            read_only = _read_only(paths[-1])
            if read_only or wait is None:
                exc.strerror = ('Dosya salt okunur; bu işareti kaldırıp yeniden deneyin' if read_only else
                                'Dosyayı başka bir program kullanıyor olabilir (virüs tarayıcı, OneDrive, açık '
                                'bir düzenleyici); biraz sonra yeniden deneyin')
                raise
        time.sleep(wait)


def remove_file(path, waits=WAITS, recheck=None):
    def look():
        if os.path.lexists(path):  # gone meanwhile: what the caller wanted
            recheck()
    try:
        _patiently(os.unlink, path, waits=waits, recheck=recheck and look)
    except FileNotFoundError:
        pass


def _forget(path):
    try:
        remove_file(path)
    except OSError:
        pass


def atomic(path, data, recheck=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.beyin-update-')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _patiently(os.replace, temporary, path, recheck=recheck)
        try:
            fd = os.open(path.parent, os.O_RDONLY)
            try: os.fsync(fd)
            finally: os.close(fd)
        except OSError:
            pass
    finally:
        _forget(temporary)


def encode(data):
    return base64.b64encode(data).decode() if data is not None else None


def decode(data):
    # Strict: the lenient decoder drops what it does not know, so a damaged value became an empty file.
    return base64.b64decode(data, validate=True) if data is not None else None


def jbytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()


def unchanged(actual, *expected):
    """Managed files are UTF-8 text, so a CRLF rewrite by git autocrlf or an editor is not an edit."""
    return any(actual == value or (actual is not None and value is not None and
                                   actual.replace(b'\r\n', b'\n') == value.replace(b'\r\n', b'\n'))
               for value in expected)


def roots(vault, state):
    vault, state = Path(vault).resolve(), Path(state).resolve()
    if not vault.is_dir() or state.is_relative_to(vault):
        raise ValueError('existing vault and dedicated external state required')
    return vault, state


def _this_vault(recorded, vault):
    """Whether a journal or backup is this vault's: the same path, or the same folder spelled with
    another letter case or Unicode form (the index's same_vault_spelling rule, which this module
    cannot import: recover and rollback also run beside a half-replaced runtime)."""
    if recorded == str(vault):
        return True
    def key(text):
        return unicodedata.normalize('NFD', unicodedata.normalize('NFD', text).casefold())
    try:
        return isinstance(recorded, str) and key(recorded) == key(str(vault)) and os.path.samefile(recorded, vault)
    except (OSError, ValueError):
        return False


def _read_journal(path):
    """A journal or backup from the state folder. A damaged one is named: the decoder's message
    ("Expecting value: line 1") says neither which file nor what to do."""
    with about(path):
        return _parse_journal(path)


def _parse_journal(path):
    try:
        journal = json.loads(path.read_bytes())  # as bytes: a file saved with a BOM is not damaged
        if not isinstance(journal, dict) or not isinstance(journal.get('operations'), list):
            raise ValueError('not a journal')
        # Every stored file is checked here, before any of them is written back.
        for operation in journal['operations']:
            decode(operation['old']), decode(operation['new'])
        decode(journal.get('migration_backup')), decode(journal.get('migration_result'))
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ValueError(path.name + ' in the state folder is damaged; restore it from a backup of that folder. ' +
                         ('Without one, move it out of the folder and run the installer of the release that the '
                          'stopped update or rollback was going to'
                          if path.name == 'update-journal.json' else
                          'Without one there is no earlier version to return to')) from exc
    return journal


@names_file('.beyin-version')
def current_version(vault):
    path = vault / '.beyin-version'
    try:
        value = path.read_text(encoding='utf-8-sig').strip() if path.exists() else '0.0.0'
        version(value)
    except ValueError as exc:
        raise ValueError('.beyin-version is damaged; delete it, then run scripts/install_v3.py from the release '
                         'package with this --vault and --state') from exc
    return value




def _evaluate_condition(condition, vault, state, result):
    if not isinstance(condition, str):
        return False
    if condition == 'always':
        return True
    if condition == 'yakala_installed':
        return (state / 'yakala.json').is_file()
    if condition == 'bridge_installed' or condition.startswith('bridge_installed:'):
        # From the installed vault: a caller that loaded this module by path has no scripts folder
        # on sys.path (the offline tests, an embedding tool).
        scripts = str(Path(vault) / '.claude/scripts')
        if scripts not in sys.path:
            sys.path.append(scripts)
        from beyin_v3_bridge import global_bridge_paths
        harness = condition.partition(':')[2] or None
        if harness not in (None, 'claude', 'codex', 'antigravity', 'opencode'):
            return False
        return bool(global_bridge_paths(vault, state, only_harness=harness))
    if condition == 'vault_in_git':
        return (vault / '.git').exists()
    if condition == 'trust_review_required':
        return bool(result.get('trust_review_required'))
    # Check other marker files safely
    if condition.startswith('file_exists:'):
        rel = condition.split(':', 1)[1]
        p = PurePosixPath(rel)
        if not rel or p.is_absolute() or '..' in p.parts or '\\' in rel or ':' in rel:
            return False
        for root in (vault, state):
            target = root / rel
            try:
                if target.resolve().is_relative_to(root) and target.exists():
                    return True
            except (OSError, RuntimeError):
                continue
        return False
    return False

def _filter_after_update_steps(steps, vault, state, result, excluded=()):
    if not isinstance(steps, list):
        return []
    filtered = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        step_id = step.get('id')
        text = step.get('text') or step.get('summary')
        if not step_id or not isinstance(step_id, str) or not text or not isinstance(text, str):
            continue
        # A step about one component is moot when that component or its group is excluded.
        # A key, not a condition: older updaters ignore it and keep showing the step.
        component = step.get('component')
        if isinstance(component, str) and any(component == name or component.startswith(name + '/')
                                               for name in excluded if isinstance(name, str)):
            continue
        cond = step.get('condition')
        try:
            if cond is None:
                conds = step.get('conditions', ['always'])
                matched = isinstance(conds, list) and bool(conds) and all(
                    _evaluate_condition(c, vault, state, result) for c in conds)
            else:
                matched = _evaluate_condition(cond, vault, state, result)
        except Exception:
            # Runs after the journal is applied: an optional notice never turns an update into a failure.
            matched = False

        if matched:
            clean_step = {'id': step_id, 'text': text}
            if 'command' in step and isinstance(step['command'], str):
                clean_step['command'] = step['command']
            if 'requires_user' in step:
                clean_step['requires_user'] = bool(step['requires_user'])
            filtered.append(clean_step)
    return filtered


def validate_package(package):
    with about(package):
        return _validate_package(package)


def _validate_package(package):
    with zipfile.ZipFile(package) as archive:
        infos = archive.infolist()
        names = [entry.filename for entry in infos]
        if len(names) != len(set(names)) or sum(i.file_size for i in infos) > MAX_PACKAGE:
            raise ValueError('duplicate or oversized package')
        for entry in infos:
            name = entry.filename
            if name != 'manifest.json' and not allowed(name):
                raise ValueError('package path outside allowlist')
            if PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts or '\\' in name or stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError('unsafe archive entry')
        manifest = json.loads(archive.read('manifest.json'))
        if not isinstance(manifest, dict) or manifest.get('schema') != 1 or manifest.get('runtime_schema', 1) != 1 or not isinstance(manifest.get('files'), dict):
            raise ValueError('unsupported package schema')
        version(manifest.get('version'))
        if manifest.get('migrations', []) not in ([], ['v2-cutover']):
            raise ValueError('unsupported migration')
        legacy_skill_hashes = manifest.get('legacy_skill_hashes', {})
        if not isinstance(legacy_skill_hashes, dict) or any(
                name not in MANAGED_SKILL_PATHS or not isinstance(values, list) or
                not all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) for value in values)
                for name, values in legacy_skill_hashes.items()):
            raise ValueError('invalid legacy skill hashes')
        minimum = manifest.get('min_python', '3.11')
        if not isinstance(minimum, str) or not re.fullmatch(r'\d+\.\d+', minimum) or tuple(map(int, minimum.split('.'))) > sys.version_info[:2]:
            raise ValueError('unsupported Python runtime')
        if set(names) != set(manifest['files']) | {'manifest.json'}:
            raise ValueError('manifest/archive file mismatch')
        files = {}
        for name, expected in manifest['files'].items():
            data = archive.read(name)
            if not isinstance(expected, str) or digest(data) != expected:
                raise ValueError('package checksum mismatch')
            files[name] = data
        after_update_steps = None
        if 'after-update.json' in names:
            try:
                raw_au = json.loads(archive.read('after-update.json'))
                if isinstance(raw_au, list):
                    after_update_steps = raw_au
                elif isinstance(raw_au, dict) and isinstance(raw_au.get('steps'), list):
                    after_update_steps = raw_au.get('steps')
                else:
                    raise ValueError('invalid after-update schema')
            except (json.JSONDecodeError, TypeError) as exc:
                raise ValueError('invalid after-update json') from exc
        elif manifest.get('after_update_steps') is not None:
            steps_val = manifest.get('after_update_steps')
            if not isinstance(steps_val, list):
                raise ValueError('invalid after-update schema')
            after_update_steps = steps_val

        if after_update_steps is not None:
            validated_steps = []
            for step in after_update_steps:
                if not isinstance(step, dict):
                    raise ValueError('invalid after-update step schema')
                step_id = step.get('id')
                text = step.get('text') or step.get('summary')
                if not step_id or not isinstance(step_id, str) or not text or not isinstance(text, str):
                    raise ValueError('invalid after-update step schema')
                validated_steps.append(step)
            manifest['after_update_steps'] = validated_steps

        required = {'scripts/install_v3.py', 'scripts/beyin_entry.py', 'scripts/beyin_v3.py', 'template/.claude/scripts/beyin_v3.py', 'template/.claude/scripts/beyin_v3_update.py'}
        if not required <= files.keys():
            raise ValueError('incomplete release package')
        return manifest, files


def _download(directory):
    import beyin_v3_releases as releases
    metadata, tag = releases.fetch_metadata()
    if metadata is None: raise ValueError('release metadata missing')
    data, _ = releases.request_bytes(metadata['asset_url'], MAX_PACKAGE)
    if data is None or len(data) != metadata['asset_size']:
        raise ValueError('release asset size mismatch')
    actual = digest(data)
    expected = metadata['asset_sha256']
    if expected and actual != expected:
        raise ValueError('release asset checksum mismatch')
    if metadata['checksum_url']:
        checksum, _ = releases.request_bytes(metadata['checksum_url'], 1024)
        try:
            line = checksum.decode('ascii').strip()
        except (AttributeError, UnicodeError):
            raise ValueError('invalid release checksum file') from None
        match = re.fullmatch(r'([a-f0-9]{64})  ' + re.escape(metadata['asset_name']), line)
        if not match or match[1] != actual:
            raise ValueError('release checksum file mismatch')
    elif not expected:
        raise ValueError('release package has no external checksum')
    path = Path(directory) / metadata['asset_name']
    path.write_bytes(data)
    return path, metadata['version'], metadata, tag


@contextmanager
def locked(vault, state):
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    connections = []
    try:
        # Use the same SQLite writer lock as participating runtime operations.
        for path in (state / 'update-lock.sqlite3', state / 'memory.sqlite3'):
            if path.name == 'memory.sqlite3':
                # The runtime creates its index on first sync; locking must not leave an empty
                # one behind. mode=rw never creates the file, and as_uri() escapes '#', '?' and
                # '%' in the state path: an unescaped URI opened another path, and a skipped
                # lock let runtime writers run during apply.
                if not path.is_file():
                    continue
                connection = sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True, timeout=5)
            else:
                # Another updater may still be journaling and replacing the release files.
                connection = sqlite3.connect(path, timeout=30)
            connections.append(connection)
            connection.execute('BEGIN IMMEDIATE')
        yield
    except sqlite3.DatabaseError as exc:
        code = (getattr(exc, 'sqlite_errorcode', None) or 0) & 0xff
        if code in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
            # "file is not a database" names no file.
            with about(path):
                raise ValueError(path.name + ' in the state folder is damaged; ' +
                                 ('it holds no data: move it out of that folder and run this again'
                                  if path.name == 'update-lock.sqlite3' else
                                  'run beyin.py doctor for its repair step, then run this again')) from exc
        if code == sqlite3.SQLITE_CANTOPEN and path.exists() and (path.is_dir() or not os.access(path, os.R_OK)):
            with about(path):
                raise ValueError(path.name + ' in the state folder cannot be opened') from exc
        if code in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_IOERR):
            # A full disk seldom answers FULL: the lock's own journal cannot be created (CANTOPEN).
            raise ValueError(STATE_NOT_WRITABLE) from exc
        if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        raise ValueError('runtime/updater busy; retry after active work finishes') from exc
    finally:
        for connection in reversed(connections): connection.close()


def _is_link(path):
    """A symlink or junction: a name that can lead out of its directory (not a file OneDrive manages)."""
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_reparse_tag', 0))


def _contained(root, path):
    """Whether root/name stays inside root. update, recover and rollback all ask here.

    Resolve both sides at write time: a root resolved before it existed gains a Windows
    redirect (MSIX-virtualised AppData, junction) once created (#97). An MSIX package can
    also see AppData through a merged view that redirects the children but not the root:
    a directory that exists outside the package keeps its spelling, while files the package
    wrote resolve under Packages\\<id>\\LocalCache (#139). That redirect is not a link in the
    tree, so a diverging resolution is still accepted when the name is lexically below the
    root and nothing between the root and the target is a link. Links that leave still fail.
    """
    if path.resolve().is_relative_to(root.resolve()):
        return True
    try:
        relative = path.relative_to(root)
    except ValueError:
        return False  # a drive or rooted name replaced the root while joining
    current = root
    for part in relative.parts:
        current = current / part
        try:
            if _is_link(current): return False
        except FileNotFoundError:
            return True  # nothing below a missing component exists, so nothing can lead away
        except OSError:
            return False
    return True


def _destination(vault, state, operation):
    root = vault if operation['scope'] == 'vault' else state
    name = operation['name']
    if name == '.beyin-version' and 'stamp_target' in operation:
        # Keep the logical name for final verification and rollback ordering. Replace the
        # planned file, never its symlink, and reject a redirected link on recovery too.
        name = operation['stamp_target']
        if (root / '.beyin-version').resolve() != root / name:
            raise ValueError('update conflict: version stamp target changed')
    if Path(name).is_absolute() or '..' in Path(name).parts:
        raise ValueError('unsafe transaction path')
    path = root / name
    if not _contained(root, path):
        raise ValueError('transaction target escapes root')
    return path


SKILL_FILE = re.compile(r'(?:\.agents|\.claude|\.kiro)/skills/[^/]+/SKILL\.md')


def _prune_emptied_skill_folders(vault, state, journal):
    """Remove the skill folders this journal left empty by removing their SKILL.md.

    Skill sync reads every folder under a skills root, and a folder without SKILL.md whose name
    it recorded earlier is a conflict. A rollback past a release that added a skill (#589), or an
    excluded starter skill, would otherwise leave doctor asking for attention. Only a folder that
    holds nothing at all is removed; anything the user put there keeps it."""
    for operation in journal['operations']:
        if operation.get('scope') != 'vault' or operation.get('new') is not None:
            continue
        if not SKILL_FILE.fullmatch(operation['name']):
            continue
        folder = _destination(vault, state, operation).parent
        try:
            if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass


def _runtime_health(state):
    path = state / 'memory.sqlite3'
    if not path.exists(): return
    connection = sqlite3.connect(path)
    try:
        if connection.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('installed runtime database integrity check failed')
        required_tables = {'records': {'id','payload'}, 'receipts': {'id','payload'}, 'events': {'sequence','event_type','record_id','revision','record'}}
        rows = connection.execute(
            "SELECT m.name, p.name FROM sqlite_master m JOIN pragma_table_info(m.name) p "
            "WHERE m.type='table' AND m.name IN ('records', 'receipts', 'events')"
        ).fetchall()
        table_cols = {}
        for tname, cname in rows:
            table_cols.setdefault(tname, set()).add(cname)
        for name, required in required_tables.items():
            if name in table_cols:
                if not required <= table_cols[name]:
                    raise ValueError('installed runtime schema unsupported: ' + name)
    finally:
        connection.close()


# No runtime has ever indexed these trees: the sync walk skips dot folders and node_modules.
HOMEPAGE_GUARD_SKIPPED_DIRS = frozenset({'.git', '.ham', 'node_modules'})
HOMEPAGE_GUARD_HEAD = 1024 * 1024
HOMEPAGE_GUARD_MARKERS = (b'<!-- beyin-field:', b'<!-- beyin-homepage-create:')
_HOMEPAGE_FLAG_KEY = re.compile(r'[ \t]*["\']?workspace_homepage["\']?[ \t]*:[ \t]*(?:true|True)')
_HOMEPAGE_FLAG_ANY = re.compile(r'["\']?workspace_homepage["\']?\s*:\s*(?:true|True)')


def _bound_homepage(source):
    """Whether one open note is a bound homepage as the runtime reads it.

    Mirrors beyin_v3_homepages.is_projection: `workspace_homepage: true` counts only as a
    frontmatter key, a binding or creation marker only in the body, so a note that merely
    quotes them does not count. A header the runtime cannot parse is searched whole, which
    keeps a damaged homepage failing closed.
    """
    head = source.read(HOMEPAGE_GUARD_HEAD)
    # surrogateescape keeps every byte, so the body offset below is exact.
    lines = head.decode('utf-8', 'surrogateescape').splitlines(keepends=True)
    body = head
    if lines and lines[0].lstrip('\ufeff').strip() == '---':
        # A line cut at the head boundary is not a delimiter.
        last = len(lines) - (1 if len(head) == HOMEPAGE_GUARD_HEAD else 0)
        end = next((index for index in range(1, last) if lines[index].strip() == '---'), None)
        if end is None:
            if _HOMEPAGE_FLAG_ANY.search(''.join(lines)):
                return True
        else:
            header = ''.join(lines[1:end])
            if header.strip().startswith('{'):
                found = []
                def pairs(items):
                    found.extend(value is True for key, value in items if key == 'workspace_homepage')
                    return dict(items)
                try:
                    json.loads(header, object_pairs_hook=pairs)
                    flag = any(found)
                except (ValueError, RecursionError):
                    flag = _HOMEPAGE_FLAG_ANY.search(header) is not None
            else:
                flag = any(_HOMEPAGE_FLAG_KEY.match(line) for line in header.splitlines())
            if flag:
                return True
            body = head[len(''.join(lines[:end + 1]).encode('utf-8', 'surrogateescape')):]
    tail, data = b'', body
    while True:
        window = tail + data
        if any(marker in window for marker in HOMEPAGE_GUARD_MARKERS):
            return True
        data = source.read(65536)
        if not data:
            return False
        tail = window[-32:]


def _homepage_rollback_guard(vault, operations):
    """Do not restore readers that forget copied facts' dependency policies.

    This preflight reads only this vault, never linked/granted directories. Unknown
    or unreadable Markdown fails closed; it does not rewrite or detach user notes.
    Only regular files are read, opened without blocking, so a pipe or device named
    `*.md` cannot stall it. A block names the pages so the user can act on them.
    """
    name = '.claude/scripts/beyin_v3_homepages.py'
    target = next((decode(item['new']) for item in operations
                   if item.get('scope') == 'vault' and item['name'] == name), None)
    if target is not None and b'HOMEPAGE_ROLLBACK_POLICY = 1' in target:
        return
    def shown(path):
        try:
            relative = Path(path).relative_to(vault).as_posix()
        except (TypeError, ValueError):
            relative = os.path.basename(str(path))
        return ''.join(char if char.isprintable() else '?' for char in relative)
    def failed(error, path=None):
        where = path if path is not None else getattr(error, 'filename', None)
        raise ValueError('cannot verify homepage safety before rollback' +
                         (': ' + shown(where) if where else '')) from error
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0) |
             getattr(os, 'O_NOFOLLOW', 0))
    bound = []
    for directory, folders, files in os.walk(vault, followlinks=False, onerror=failed):
        # Linked trees are not indexed by this runtime and must not expand scope.
        folders[:] = [folder for folder in folders
                      if folder.casefold() not in HOMEPAGE_GUARD_SKIPPED_DIRS
                      and not _is_link(Path(directory) / folder)]
        for filename in files:
            if not filename.lower().endswith('.md'):
                continue
            path = Path(directory) / filename
            try:
                if _is_link(path) or not stat.S_ISREG(os.lstat(path).st_mode):
                    continue
                with os.fdopen(os.open(path, flags), 'rb') as source:
                    if stat.S_ISREG(os.fstat(source.fileno()).st_mode) and _bound_homepage(source):
                        bound.append(shown(path))
            except FileNotFoundError:
                continue  # removed during the walk: nothing left for an older reader
            except OSError as exc:
                failed(exc, path)
    if bound:
        bound.sort()
        more = f' (+{len(bound) - 5} more)' if len(bound) > 5 else ''
        raise ValueError('rollback blocked: bound homepage remains: ' + ', '.join(bound[:5]) + more +
                         '; the target runtime cannot preserve source privacy. Keep the current runtime or '
                         'remove the derived copies from this vault before retrying.')


def _unlink_skill_mirrors(vault, journal):
    """Replay only the uninstall's verified links, preserving any replacement the user made."""
    managed = {op['name'] for op in journal['operations'] if op['scope'] == 'vault'}
    for name in journal.get('skill_mirrors', []):
        parts = PurePosixPath(name).parts
        if (len(parts) not in (3, 4) or parts[0] not in ('.claude', '.kiro')
                or parts[1] != 'skills' or (len(parts) == 4 and parts[3] != 'SKILL.md')):
            raise ValueError('invalid uninstall skill mirror')
        expected = PurePosixPath('.agents', 'skills', parts[2])
        canonical = (expected / 'SKILL.md').as_posix()
        if canonical not in managed or canonical not in MANAGED_SKILL_PATHS:
            raise ValueError('unrecognized uninstall skill mirror')
        link = vault.joinpath(*parts)
        if link.parent.resolve() != link.parent:
            raise ValueError('uninstall skill mirror parent changed: ' + name)
        try:
            info = link.lstat()
        except FileNotFoundError:
            continue  # already removed by an interrupted uninstall
        target = vault / (canonical if len(parts) == 4 else expected)
        if target.resolve() != target or link.resolve() != target:
            raise ValueError('uninstall skill mirror target changed: ' + name)
        if stat.S_ISLNK(info.st_mode):
            link.unlink()
        elif os.name == 'nt' and getattr(info, 'st_reparse_tag', None) == stat.IO_REPARSE_TAG_MOUNT_POINT:
            link.rmdir()
        else:
            raise ValueError('uninstall skill mirror is no longer a link: ' + name)


# atomic()'s temp name: tempfile.mkstemp's 8 characters of [a-z0-9_] after the prefix.
UPDATE_TEMP = re.compile(r'\.beyin-update-[a-z0-9_]{8}')


def _sweep_update_temps(vault, state, journal):
    """Remove the temp copies a killed writer left beside this journal's vault targets.

    atomic() removes its temp file only in-process, so a kill between writing it and the
    replace leaves a full copy of the managed file in the vault. Only the updater writes this
    prefix into the vault and the caller holds the updater lock, so none of them is in use.
    Links and anything not shaped like that name stay. The state root has its own sweep
    (beyin_v3_retention), where other writers share the prefix outside this lock.
    """
    folders = set()
    for operation in journal.get('operations', []):
        if not isinstance(operation, dict) or operation.get('scope') != 'vault':
            continue
        try:
            folders.add(_destination(vault, state, operation).parent)
        except (ValueError, OSError, KeyError, TypeError):
            continue
    for folder in folders:
        try:
            if _is_link(folder):
                continue
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if not UPDATE_TEMP.fullmatch(entry.name):
                continue
            try:
                if entry.is_file(follow_symlinks=False) and not _is_link(entry.path):
                    os.unlink(entry.path)
            except OSError:
                pass


def _writable(path):
    """os.access answers True to root for every file, so a user's read-only lock is read from the mode."""
    return os.access(path, os.W_OK) and bool(path.stat().st_mode & stat.S_IWUSR)


def _planned_mode(new_mode, old_mode):
    """Mode for a planned file: the plan's owner bits, group and other bits only where it had them.

    Install and update merge into files the user owns (client configs that may hold credentials,
    AGENTS.md). A file kept at 0600 stays private; a new file gets the planned mode as it is, and a
    launcher still gets its execute bit back for its owner. A file the user locked read-only stays
    locked, also when recover finishes a replacement that stopped before its mode was put back.
    """
    if new_mode is None or old_mode is None:
        return new_mode
    mode = (new_mode & ~0o077) | (new_mode & old_mode & 0o077)
    return mode if old_mode & stat.S_IWUSR else mode & ~0o222


def previous_release(vault, state, installed, target):
    """Only carry a real upgrade forward, never a fresh install or another vault's paths."""
    path = state / 'last-update.json'
    if installed != target or not path.exists():
        return None
    try:
        record = _read_journal(path)
    except ValueError:
        return None  # a damaged backup restores nothing; it must not stop a reinstall
    if (record.get('direction') == 'update' and _this_vault(record.get('vault'), vault)
            and record.get('to_version') == target and record.get('from_version') not in (None, '0.0.0', target)):
        return record


def _reinstall_backup(record, journal):
    # Keep the original preimages, modes and timestamps. Only advance a baseline
    # we still own: adopting user edits here would let rollback silently erase them.
    changes = {(op['scope'], op['name']): op for op in journal['operations']}
    for item in record['operations']:
        change = changes.pop((item['scope'], item['name']), None)
        if change and unchanged(decode(change['old']), decode(item['new'])):
            item['new'] = change['new']
            if 'new_mode' in change:
                item['new_mode'] = change['new_mode']
    # A newly included component also needs undoing. Keep verification last.
    record['operations'][-1:-1] = changes.values()
    if 'migration_result' in journal and journal['migration_backup'] == record.get('migration_result'):
        record['migration_result'] = journal['migration_result']
    # Record which reinstall journal was merged so rollback() recognises a stop before
    # update-journal.json is removed, matching _same_backup() for ordinary upgrades.
    record['merged_reinstall_digest'] = digest(jbytes(journal))
    return record


def _apply(vault, state, journal, migration=None):
    finalized_bytes = None
    previous = None
    if journal['direction'] == 'update':
        previous = previous_release(vault, state, journal['from_version'], journal['to_version'])
    _sweep_update_temps(vault, state, journal)
    if journal['direction'] == 'uninstall':
        _unlink_skill_mirrors(vault, journal)
    left = []
    if journal['direction'] == 'rollback':
        _homepage_rollback_guard(vault, journal['operations'])
        if any(_writes_index(item) and item['new'] is None for item in journal['operations']):
            # Before anything is replaced: the updater that comes back does not know the index, and it is the
            # one that finishes a rollback stopped after this. The module that writes the index goes next (see
            # rollback), so no prompt between a stop and its recovery builds another.
            left = _remove_search_index(state)
    for index, operation in enumerate(journal['operations']):
        path = _destination(vault, state, operation)
        if operation['name'] == '.beyin-version':
            if journal['direction'] != 'uninstall':  # an uninstall never needs a readable index
                _runtime_health(state)
            for prior in journal['operations'][:index]:
                target = _destination(vault, state, prior)
                actual_prior = target.read_bytes() if target.exists() else None
                if actual_prior != decode(prior['new']):
                    raise ValueError('managed file changed before version verification')
            if migration is not None and journal['direction'] == 'update':
                migration[0].finalize_migration(vault, state, migration[1])
                marker = state / 'v2-migration.json'
                journal['migration_result'] = encode(marker.read_bytes()) if marker.exists() else None
                finalized_bytes = jbytes(journal)
                atomic(state / 'update-journal.json', finalized_bytes)
        before, after = decode(operation['old']), decode(operation['new'])
        new_mode = operation.get('new_mode')
        if journal['direction'] == 'update':
            # The recorded old mode, not the one on disk: a recovery after the replacement sees the
            # temporary file's mode and must still land on the same result.
            new_mode = _planned_mode(new_mode, operation.get('old_mode'))
        elif journal['direction'] == 'uninstall' and new_mode is not None:
            # The file is the user's again: the mode it has now counts, also when they changed it after a stop.
            # The plan gives a V2 shell runner its execute bit back, where the file can be read.
            mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
            new_mode = None if mode is None else mode | (mode & 0o444) >> 2 & new_mode
        # A rollback restores the mode recorded before the update, as it restores the bytes.
        actual = path.read_bytes() if path.exists() else None
        if actual != after:
            def unchanged():
                if (path.read_bytes() if path.exists() else None) != before:
                    # rollback can still cancel this journal: it leaves the changed file as it is.
                    raise ValueError('update conflict: managed target changed ' + operation['name'] +
                                     ('; to finish the stopped uninstall, run install_v3.py --uninstall again'
                                      if journal['direction'] == 'uninstall' else
                                      '; to cancel the stopped operation and keep this file, run beyin.py rollback'))
            unchanged()
            # Windows refuses to replace or delete a read-only file (WinError 5); POSIX does not.
            # Lift the flag for the replacement only and put it back below: a user who locked a
            # managed file keeps the lock, and rollback restores the recorded old mode anyway.
            read_only = path.exists() and not _writable(path)
            if read_only:
                try:
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
            if after is None:
                remove_file(path, recheck=unchanged)
            else:
                atomic(path, after, unchanged)
                if new_mode is not None: path.chmod(new_mode)
                if read_only:
                    path.chmod(stat.S_IMODE(path.stat().st_mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        if path.exists() and new_mode is not None and _writable(path):
            path.chmod(new_mode)
        if path.exists() and operation.get('new_mtime') is not None:
            os.utime(path, (operation['new_mtime'], operation['new_mtime']))
        transaction_hook('after_replace', index)
    _prune_emptied_skill_folders(vault, state, journal)
    if journal['direction'] == 'update':
        # Keep the pending journal separate so a stopped reinstall can still be cancelled.
        if previous is not None:
            if previous.get('merged_reinstall_digest') != digest(jbytes(journal)):
                atomic(state / 'last-update.json', jbytes(_reinstall_backup(previous, journal)))
        else:
            if journal['from_version'] == journal['to_version'] and (state / 'last-update.json').exists():
                try:
                    _read_journal(state / 'last-update.json')
                except ValueError:
                    # A reinstall is no newer release: the damaged backup may still be repaired by hand.
                    _set_aside(state, state / 'last-update.json')
            atomic(state / 'last-update.json', finalized_bytes if finalized_bytes is not None else jbytes(journal))
    elif journal.get('source') != 'pending':
        # A rollback that cancelled a stopped update never used last-update.json: that is still
        # the backup of the previous successful update and stays.
        remove_file(state / 'last-update.json')
    if left:
        left = _remove_search_index(state, 0)
    remove_file(state / 'update-journal.json')
    return left


INDEX_WAIT = 5.0  # seconds a rollback gives the prompt that is reading the index: longer than a hook may live
INDEX_LEFT = 'arama-dizini-silinemedi.txt'  # beyin_v3_retention sweeps it


def _writes_index(item):
    """Whether an operation installs or removes the module that writes the index, under the lock of locked().
    By its file name: a linked .claude/scripts is recorded under the folder it leads to."""
    return item['scope'] == 'vault' and Path(item['name']).name == 'beyin_v3_passage_store.py'


def _remove_search_index(state, wait=None):
    """Delete the passage index of the release that is undone; the files that stay with their contents.

    It holds words of the notes, and a release that does not know the file would never take a deleted
    note out of it. One that does know it keeps it: it checks the format itself. Windows refuses to
    delete a file another process has open; an empty one is as harmless. What stays all the same is also
    named in a file beside it: the message of this command is gone with the terminal.
    """
    left, until = [], time.monotonic() + (INDEX_WAIT if wait is None else wait)
    for path in (state / ('passages.sqlite3' + end) for end in ('', '-journal', '-wal', '-shm')):
        while True:
            try:
                remove_file(path, waits=())
                break
            except OSError:
                if time.monotonic() < until:
                    time.sleep(0.1)
                    continue
            try:
                os.truncate(path, 0)
            except OSError:
                left.append(str(path))
            break
    try:
        if left:
            atomic(state / INDEX_LEFT, (
                'Eski sürüme dönülürken bu arama dizini silinemedi, başka bir program onu açık tutuyordu. İçinde\n'
                'notlarının kelimeleri var ve bu sürüm onu temizlemez. Açık istemcileri kapatıp dosyayı elle sil,\n'
                'sonra bu notu da silebilirsin:\n\n' + '\n'.join(left) + '\n').encode('utf-8'))
        else:
            remove_file(state / INDEX_LEFT)
    except OSError:
        pass
    return left


def _own_cutover_receipt(receipt, plan):
    """Whether receipt is the success receipt this plan's own cutover already wrote."""
    return (isinstance(receipt, dict) and isinstance(plan, dict) and not plan.get('previous')
            and receipt.get('status') == 'succeeded' and isinstance(plan.get('cutover_at'), str)
            and receipt.get('cutover_at') == plan['cutover_at'] and receipt.get('migration') == plan.get('migration'))


def _resumed_plan(original, current):
    """The journal's plan, with the receipt its own cutover wrote before the stop as previous.

    The cutover is then done: finalize has nothing left to prove, and the plan's source digests,
    taken before the stop, must not fail on a note edited since. A plan without such a receipt
    is returned as it is and still proves its sources (the first cutover keeps its check).
    """
    receipt = current.get('previous') if isinstance(current, dict) else None
    if _own_cutover_receipt(receipt, original):
        return dict(original, previous=receipt)
    return original


@contextmanager
def _migration_guard(vault, state, directory, original=None):
    module_path = directory / 'beyin_v3_migrate.py'
    if not module_path.exists():
        yield None
        return
    sys.path.insert(0, str(directory))
    try:
        spec = importlib.util.spec_from_file_location('beyin_update_migration', module_path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        with module.migration_guard(vault, state) as current:
            yield module, _resumed_plan(original, current) if original else current
    finally:
        sys.path.remove(str(directory))


def hook_ownership(vault):
    """({part: state} for the hook registrations not left `on`, {part: paths}) from this release's
    reader next to this module; None when it cannot be loaded (a half-applied older runtime)."""
    directory = Path(__file__).resolve().parent
    sys.path.insert(0, str(directory))
    try:
        spec = importlib.util.spec_from_file_location('beyin_update_parts', directory / 'beyin_v3_parts.py')
        parts = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(parts)
        return parts.hook_states(parts.read_switches(vault)), parts.HOOK_PARTS
    except Exception:
        return None
    finally:
        sys.path.remove(str(directory))


def _without_moved_hooks(vault, state, journal):
    """A stopped journal without the hook-file writes its own decision no longer allows.

    The journal records the registration decision it was planned under (`hook_ownership`; a
    journal without it comes from a release that registered every client). When another machine
    synced a different decision since, the hook files of that client are not written: one already
    at its planned bytes stays, one still at its old bytes keeps them, and the install record keeps
    the entry the record on disk has for it, so record and file agree for the next run. An uninstall
    still takes its registration out of a client now `on` or `off`: the runner it starts is going."""
    found = hook_ownership(vault)
    if found is None:
        return journal
    now, paths = found
    planned = journal.get('hook_ownership') or {}
    moved = set()
    for part, names in paths.items():
        before, after = planned.get(part, 'on'), now.get(part, 'on')
        if before != after and not (journal['direction'] == 'uninstall' and after in ('on', 'off')):
            moved.update(names)
    operations, dropped = [], []
    for operation in journal['operations']:
        if operation['scope'] == 'vault' and operation['name'] in moved:
            path = _destination(vault, state, operation)
            if (path.read_bytes() if path.exists() else None) != decode(operation['new']):
                dropped.append(operation['name'])
                continue
        operations.append(operation)
    if not dropped:
        return journal
    for index, operation in enumerate(operations):
        if operation['scope'] == 'state' and operation['name'] == 'v3-install.json' and operation['new'] is not None:
            record = json.loads(decode(operation['new']))
            on_disk = json.loads(decode(operation['old'])) if operation['old'] is not None else {}
            for name in dropped:
                if name in on_disk.get('files', {}):
                    record['files'][name] = on_disk['files'][name]
                    record['commands'] = list(dict.fromkeys(record.get('commands', []) + on_disk.get('commands', [])))
                else:
                    record['files'].pop(name, None)
            operations[index] = dict(operation, new=encode(jbytes(record)))
    return dict(journal, operations=operations, hook_ownership=now)


def _recover_locked(vault, state):
    path = state / 'update-journal.json'
    try:
        return _resume(vault, state, path)
    except KeyError:  # a field the journal has to hold
        with about(path):
            raise


def _resume(vault, state, path):
    if not path.exists(): return {'status': 'noop', 'version': current_version(vault)}
    journal = _read_journal(path)
    if not _this_vault(journal.get('vault'), vault):
        stopped, command = (('uninstall', 'install_v3.py --uninstall') if journal.get('direction') == 'uninstall' else
                            ('update', 'beyin.py recover'))
        raise ValueError('journal belongs to another vault: ' + str(journal.get('vault')) + '. If this vault was moved from '
                         f'there while an {stopped} was unfinished, move it back, run {command}, then move it again')
    resumed = _without_moved_hooks(vault, state, journal)
    if resumed is not journal:
        journal = resumed
        atomic(path, jbytes(journal))  # a second stop resumes the same reduced journal
    with tempfile.TemporaryDirectory(prefix='beyin-recover-') as temporary:
        directory = Path(temporary)
        for operation in journal['operations']:
            if operation['scope'] == 'vault' and operation['name'].startswith('.claude/scripts/') and operation['name'].endswith('.py') and operation['new']:
                (directory / Path(operation['name']).name).write_bytes(decode(operation['new']))
        with _migration_guard(vault, state, directory, journal.get('migration_plan')) as migration:
            left = _apply(vault, state, journal, migration)
            _forget(state / 'release-cache.json')
    result = {'status': 'recovered', 'version': current_version(vault)}
    return dict(result, search_index_left=left) if left else result


def recover(vault, state):
    vault, state = roots(vault, state)
    with locked(vault, state): return _recover_locked(vault, state)


# Seconds per command, only to stop a hung release: healthy ones have needed more than 30 on Windows.
PREFLIGHT_TIMEOUT = 120


def _preflight(stage, files):
    for name, data in files.items():
        destination = stage / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        if name.endswith('.py'):
            # The syntax check of every module, kept in this temporary stage: the probes below would
            # otherwise compile the runtime again, once per command. Never in a vault.
            try:
                py_compile.compile(str(destination), dfile=name, doraise=True,
                                   invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
            except py_compile.PyCompileError as exc:
                raise exc.exc_value from None
            except OSError:
                pass  # checked, but not saved (a full disk, a too long Windows path): only slower
    test_vault, test_state = stage.parent / 'probe-vault', stage.parent / 'probe-state'
    test_vault.mkdir()
    (test_vault / 'proof.md').write_text('---\n{"id":"release-probe","kind":"fact","status":"active"}\n---\nsynthetic checksum verification\n', encoding='utf-8')
    receipt = stage.parent / 'probe-receipt.json'
    receipt.write_text(json.dumps({'event_id':'release-probe','summary':'Synthetic release validation','refs':['proof.md']}), encoding='utf-8')
    environment = os.environ.copy()
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    for command in (['init'], ['sync'], ['context','checksum'], ['receipt','--file',str(receipt)]):
        result = subprocess.run([sys.executable,str(stage/'scripts/beyin_v3.py'),'--vault',str(test_vault),'--state',str(test_state)]+command,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=PREFLIGHT_TIMEOUT, env=environment)
        if result.returncode:
            raise ValueError('release synthetic runtime preflight failed: ' + command[0])
        try: payload = json.loads(result.stdout)
        except ValueError as exc: raise ValueError('release preflight returned invalid result') from exc
        if command[0] == 'context' and not payload.get('records'):
            raise ValueError('release preflight could not retrieve source')
        if command[0] in ('sync','receipt') and payload.get('status') != 'succeeded':
            raise ValueError('release preflight did not succeed')


def _load_beside(name):
    """A module of this release from the folder of this one; callers also load this module by path."""
    spec = importlib.util.spec_from_file_location('beyin_update_' + name, Path(__file__).resolve().parent / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _managed_helpers():
    return _load_beside('beyin_v3_managed')


def _require_bound_vault(vault, state):
    """Stop in a renamed or moved vault, whatever the versions say: its hooks and index still name the
    old folder, and "already up to date" would hide that. The CLI adds the way out to this message."""
    try:
        managed = _managed_helpers()
    except FileNotFoundError:
        return  # deleted by hand: the incoming installer names that, and has its own check for a moved vault
    bound = managed.installed_vault(state, vault)
    if bound is not None and bound != str(vault) and not managed.same_spelling(bound, vault):
        raise ValueError('runtime belongs to another vault')


def _release_install(stage, vault, state, manifest, **options):
    """The downloaded package's own installer, asked for a plan or a full install."""
    spec = importlib.util.spec_from_file_location('beyin_release_installer', stage / 'scripts/install_v3.py')
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer.install(vault, state, version=manifest["version"],
                             legacy_hashes=manifest.get('legacy_hashes', {}),
                             legacy_skill_hashes=manifest.get('legacy_skill_hashes', {}), **options)


def _installation_plan(stage, vault, state, manifest, **options):
    plan = _release_install(stage, vault, state, manifest, plan_only=True, **options)
    trust_review = []
    for name in HOOK_FILES:
        if name in plan['planned']:
            path = vault / name
            before = json.loads(path.read_bytes()) if path.exists() else {}
            planned = plan['planned'][name]
            after = json.loads(planned) if planned is not None else {}
            key = 'beyin-v3' if name == '.agents/hooks.json' else 'hooks'
            if before.get(key) != after.get(key):
                trust_review.append(name)
    return plan, trust_review


def _planned_preimage(vault, name, preimage_hashes):
    """Bind the journal preimage to the bytes accepted by the incoming installer."""
    path = vault / name
    previous = path.read_bytes() if path.exists() else None
    if preimage_hashes is not None:  # Older release installers expose no checked hashes.
        actual_hash = digest(previous) if previous is not None else None
        if name not in preimage_hashes or actual_hash != preimage_hashes[name]:
            raise ValueError('update conflict: managed target changed after planning ' + name)
    return previous


def _explicit_update(stage, vault, state, manifest, options):
    """`update` with a choice the user made for this run (rebind_state, restore_changed), also at the
    installed version.

    The package's installer does the whole step, with its own refusals, backup and journal."""
    old, new = current_version(vault), manifest['version']  # before recover: a stopped run said nothing of its steps
    recover(vault, state)
    if version(new) < version(current_version(vault)): raise ValueError('downgrade requires rollback')
    _plan, trust_review = _installation_plan(stage, vault, state, manifest, **options)
    installed = _release_install(stage, vault, state, manifest, **options)
    result = {'status': 'updated', 'from_version': old, 'version': new, 'trust_review_required': bool(trust_review)}
    if trust_review:
        result['trust_review_files'] = trust_review
    steps = _filter_after_update_steps(manifest.get('after_update_steps') if new != old else None, vault, state,
                                       result, installed.get('excluded_components') or ())
    if steps:
        result['after_update_steps'] = steps
    for key in ('rebound', 'rebound_next', 'rebind_repaired', 'restored_changed', 'launcher', 'removed', 'preserved_excluded', 'excluded_components',
                'orphaned_legacy_state', 'stale_legacy_locks'):
        if installed.get(key):
            result[key] = installed[key]
    if installed.get('restored_deleted'):
        result.setdefault('restored_changed', {'files': []})['put_back'] = installed['restored_deleted']
    return result


def update(vault, state, package=None, check=False, *, preview=False, rebind_state=False, restore_changed=False):
    """rebind_state: this vault was moved or renamed; bind its state to the new path (#593).
    restore_changed: put the installed text back where the user changed Beyin's own, after keeping a copy
    of their version in the state folder, and write deleted managed files again. Both also work when the installed version is the newest."""
    vault, state = roots(vault, state)
    options = {key: True for key, chosen in (('rebind_state', rebind_state), ('restore_changed', restore_changed),
                                             ('restore_deleted', restore_changed)) if chosen}
    if check and preview:
        raise ValueError('--plan and --check are mutually exclusive')
    if check or preview:
        import beyin_v3_releases as releases
        if releases.pending_transaction(state):
            return releases.recovery_status()
    if not rebind_state:
        _require_bound_vault(vault, state)  # before the download: the answer needs no network
    with tempfile.TemporaryDirectory(prefix='beyin-release-') as temporary:
        expected = None
        release_meta = None
        release_tag = None
        if package is None: package, expected, release_meta, release_tag = _download(temporary)
        manifest, files = validate_package(package)
        if expected and manifest['version'] != expected: raise ValueError('release tag/package mismatch')
        stage = Path(temporary) / 'package'
        _preflight(stage, files)
        old, new = current_version(vault), manifest['version']
        if version(new) < version(old): raise ValueError('downgrade requires rollback')
        if preview:
            report = {'status': 'plan', 'current_version': old, 'version': new,
                      'files': {}, 'trust_review_files': [], 'trust_review_required': False,
                      'runtime_schema': manifest.get('runtime_schema', 1),
                      'package_migrations': manifest.get('migrations', [])}
            if old == new and not options:
                return dict(report, status='noop')
            plan, trust_review = _installation_plan(stage, vault, state, manifest, **options)
            report.update({key: plan[key] for key in ('rebind', 'restore_changed', 'restored_deleted') if plan.get(key)})
            if 'hook_ownership' in plan:
                report['hook_ownership'] = plan['hook_ownership']
            for name, content in sorted(plan['planned'].items()):
                path = vault / name
                previous = path.read_bytes() if path.exists() else None
                current_mode = stat.S_IMODE(path.stat().st_mode) if previous is not None else None
                mode_changed = (os.name != 'nt' and previous is not None and content is not None
                                and name != '.beyin-version' and _writable(path)
                                and current_mode != _planned_mode(plan.get('modes', {}).get(name, 0o644), current_mode))
                if previous == content and not mode_changed:
                    action = 'unchanged'
                elif previous is None:
                    action = 'added'
                elif content is None:
                    action = 'removed'
                else:
                    action = 'updated'
                report['files'][name] = action
            return dict(report, trust_review_files=trust_review, trust_review_required=bool(trust_review),
                        excluded_components=plan['manifest'].get('excluded_components', []),
                        preserved_excluded=plan.get('preserved_excluded', []))
        if check: return {'status': 'noop' if new == old else 'available', 'current_version': old, 'version': new}
        if options:
            return _explicit_update(stage, vault, state, manifest, options)
        with locked(vault, state):
            _recover_locked(vault, state)
            old = current_version(vault)
            if version(new) <= version(old):
                if new == old: return {'status': 'noop', 'version': old}
                raise ValueError('downgrade requires rollback')
            with _migration_guard(vault, state, stage / 'template/.claude/scripts') as migration:
                # The installer keys in-vault links by the target it actually plans.
                stamp = vault / '.beyin-version'
                stamp_name = stamp.resolve().relative_to(vault).as_posix()
                plan, trust_review = _installation_plan(stage, vault, state, manifest)
                preimage_hashes = plan.get('preimage_hashes')
                operations = []
                for name, data in plan['planned'].items():
                    if name == stamp_name: continue
                    path = vault / name
                    previous = _planned_preimage(vault, name, preimage_hashes)
                    operations.append({'scope': 'vault', 'name': name, 'old': encode(previous), 'new': encode(data), 'old_mode': stat.S_IMODE(path.stat().st_mode) if path.exists() else None, 'old_mtime': path.stat().st_mtime if path.exists() else None, 'new_mode': plan.get('modes', {}).get(name, 0o644)})
                path = state / 'v3-install.json'
                operations.append({'scope': 'state', 'name': 'v3-install.json', 'old': encode(path.read_bytes() if path.exists() else None), 'new': encode(jbytes(plan['manifest']))})
                if stamp.resolve() != vault / stamp_name:
                    raise ValueError('update conflict: managed target changed after planning .beyin-version')
                previous_stamp = _planned_preimage(vault, stamp_name, preimage_hashes)
                stamp_op = {'scope': 'vault', 'name': '.beyin-version', 'old': encode(previous_stamp),
                            'new': encode((new + '\n').encode())}
                if stamp_name != '.beyin-version':
                    stamp_op['stamp_target'] = stamp_name
                    if previous_stamp is not None:
                        info = stamp.stat()
                        stamp_op.update(old_mode=stat.S_IMODE(info.st_mode), old_mtime=info.st_mtime,
                                        new_mode=plan.get('modes', {}).get(stamp_name, 0o644))
                operations.append(stamp_op)
                journal = {'schema': 1, 'vault': str(vault), 'direction': 'update', 'from_version': old, 'to_version': new, 'operations': operations, 'migration_plan': migration[1] if migration else None, 'migration_backup': encode((state/'v2-migration.json').read_bytes() if (state/'v2-migration.json').exists() else None)}
                if 'hook_ownership' in plan:
                    # The decision this plan honoured: a resumed journal must not write past a newer one.
                    journal['hook_ownership'] = {part: entry['state'] for part, entry in plan['hook_ownership'].items()
                                                 if entry['state'] != 'on'}
                atomic(state / 'update-journal.json', jbytes(journal))
                _apply(vault, state, journal, migration)
                try:
                    import beyin_v3_releases as releases
                    if release_meta is not None:
                        now = time.time()
                        releases.atomic_json(state / 'release-cache.json', {
                            'schema': 1,
                            'checked_at': now,
                            'attempted_at': now,
                            'next_check_at': now + 86400,
                            'etag': release_tag,
                            'release': release_meta,
                            'failures': 0,
                        })
                    else:
                        (state / 'release-cache.json').unlink(missing_ok=True)
                except Exception:
                    pass
        result = {'status': 'updated', 'from_version': old, 'version': new, 'trust_review_required': bool(trust_review)}
        raw_steps = manifest.get('after_update_steps')
        if raw_steps:
            matching_steps = _filter_after_update_steps(raw_steps, vault, state, result,
                                                        plan.get('manifest', {}).get('excluded_components') or ())
            if matching_steps:
                result['after_update_steps'] = matching_steps
        if trust_review:
            # Which client's hook definitions changed, so the message names only the review it needs.
            result['trust_review_files'] = trust_review
        if plan.get('removed'):
            result['removed'] = plan['removed']
        if plan.get('preserved_excluded'):
            result['preserved_excluded'] = plan['preserved_excluded']
        if plan.get('manifest', {}).get('excluded_components'):
            result['excluded_components'] = plan['manifest']['excluded_components']
        # A kept V2 flush that died mid-summary: the guard let its sentinel through on proof,
        # but nothing else would ever tell the user that session's summary is missing. Sentinels
        # the cutover receipt already lists were reported by that install and never change again
        # once the flush is retired, so repeating them here would follow every update forever.
        # The same goes for a prompt-counter lock directory the guard read as stale.
        for key in ('orphaned_legacy_state', 'stale_legacy_locks'):
            if migration and migration[1].get(key):
                receipt = migration[1].get('previous')
                reported = set(receipt.get(key) or []) if isinstance(receipt, dict) else set()
                later = [name for name in migration[1][key] if name not in reported]
                if later:
                    result[key] = later
        return result


def _with_old_commands(base, current, target):
    """base and current with the hook commands an update rewrote as the target has them. A hook event merges
    as one value, so a hook of the user beside a rewritten command would stop the rollback as an overlap."""
    def handlers(data):
        hooks = data.get('hooks') if isinstance(data, dict) else None
        return [(event, handler) for event, groups in (hooks.items() if isinstance(hooks, dict) else ()) if isinstance(groups, list)
                for group in groups if isinstance(group, dict) and isinstance(group.get('hooks'), list)
                for handler in group['hooks'] if isinstance(handler, dict) and isinstance(handler.get('command'), str)]
    data, edited = json.loads(base), json.loads(current)
    new = sorted(((event, handler['command']) for event, handler in handlers(data)), key=lambda place: place[0])
    old = sorted(((event, handler['command']) for event, handler in handlers(json.loads(target))), key=lambda place: place[0])
    kept = {command for _, command in new} & {command for _, command in old}
    back = dict(zip(new, old))
    if ([event for event, _ in new] != [event for event, _ in old]  # more than the commands changed
            or any(back[place] != then for place, then in zip(new, old))):
        return base, current
    for event, handler in handlers(data) + handlers(edited):
        if handler['command'] not in kept:
            handler['command'] = back.get((event, handler['command']), (event, handler['command']))[1]
    return jbytes(data), jbytes(edited)


CHANGED_HINT = ('{} son guncellemeden sonra degismis; geri alma durdu, hicbir dosya degismedi. '
                'Dosyayi guncellemenin yazdigi haline dondurup komutu yeniden calistirin.')


def _names_another_vault(managed, vault, state):
    """The vault path in the recorded hook commands when it is another folder; None otherwise."""
    other = None
    try:
        for command in json.loads((state / 'v3-install.json').read_text(encoding='utf-8')).get('commands', []):
            words = managed._command_words(command)
            for flag, value in zip(words, words[1:]):
                if flag == '--vault':
                    if value == str(vault).replace('\\', '/') or managed.same_spelling(value, vault):
                        return None
                    other = value
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return other


def _own_choice_removed(group):
    """A hook group without the settings the user may tune on Beyin's handlers (timeout, Codex's opening limit)."""
    def plain(handler):
        if not isinstance(handler, dict): return handler
        return {key: value for key, value in handler.items()
                if not (key in ('timeout', 'additionalContextLimit') and type(value) is int and value > 0)}
    if not isinstance(group, dict) or not isinstance(group.get('hooks'), list): return group
    return dict(group, hooks=[plain(handler) for handler in group['hooks']])


def _merge_groups(base, current, target):
    """The hook groups of one event: those of `base` go back to `target`, groups added since stay."""
    added, result = list(current), list(target)
    for group in base:
        same = [item for item in added if item == group] or \
               [item for item in added if group not in target and _own_choice_removed(item) == _own_choice_removed(group)]
        if same:
            added.remove(same[0])
        elif group in result:
            result.remove(group)  # the user changed or removed their own group after the update
        else:
            raise ValueError('overlapping configuration edit')
    return result + added


def _merge_json(base, current, target):
    absent = object()
    def merge(b, c, t, path=()):
        if c == b: return t
        if t == b: return c
        if c == t: return c
        if path[:1] == ('hooks',) and len(path) < 3 and t is absent:
            merged = merge(b, c, [] if isinstance(b, list) else {}, path)  # the update brought this section
            return merged if merged else absent
        if all(isinstance(v, dict) for v in (b, c, t)):
            result = {}
            for key in dict.fromkeys([*c, *b, *t]):  # the order of the file as it is now
                value = merge(b.get(key, absent), c.get(key, absent), t.get(key, absent), path + (key,))
                if value is not absent: result[key] = value
            return result
        if path[:1] == ('hooks',) and len(path) == 2 and all(isinstance(v, list) for v in (b, c, t)):
            return _merge_groups(b, c, t)
        raise ValueError('overlapping configuration edit')
    return jbytes(merge(json.loads(base), json.loads(current), json.loads(target)))


def _router_restore(before, after, actual):
    """The pre-update AGENTS.md or CLAUDE.md with what the user wrote since outside the Beyin block.

    None when the change since the update reaches the block, or the update changed more than the
    block: rollback then treats the file like any other changed managed file."""
    managed = _managed_helpers()
    AGENTS_BLOCK, AGENTS_IMPORT, unpaired_marker_line = managed.AGENTS_BLOCK, managed.AGENTS_IMPORT, managed.unpaired_marker_line
    if before is None or after is None or actual is None:
        return None
    try:
        old, new, now = (data.replace(b'\r\n', b'\n').decode('utf-8') for data in (before, after, actual))
    except UnicodeError:
        return None
    if (unpaired_marker_line(now) is not None or AGENTS_BLOCK.findall(now) != AGENTS_BLOCK.findall(new)
            or AGENTS_BLOCK.sub('\0', old) != AGENTS_BLOCK.sub('\0', new)):
        return None
    # Beyin's part must be there to keep: the block, or the @AGENTS.md import of a CLAUDE.md without one.
    if not AGENTS_BLOCK.search(new) and not (AGENTS_IMPORT.search(new) and AGENTS_IMPORT.search(now)):
        return None
    if AGENTS_BLOCK.findall(old) == AGENTS_BLOCK.findall(new):
        return actual
    blocks = iter(AGENTS_BLOCK.findall(old))
    text = AGENTS_BLOCK.sub(lambda _: next(blocks), now)
    return (text.replace('\n', '\r\n') if b'\r\n' in actual else text).encode('utf-8')


def _keep_user_additions(name, installed, current, target):
    """What a rollback leaves at a file the user edited after the update: Beyin's part as it was before,
    the user's own additions kept, by the rule uninstall uses. ValueError when they cannot be told apart."""
    managed = _managed_helpers()
    if current is None or name not in managed.USER_REGION_FILES:
        raise ValueError('not a file with a part of the user')
    if name in ('AGENTS.md', 'CLAUDE.md'):
        restore = _router_restore(target, installed, current)
        if restore is not None:
            return restore
    if name in ('AGENTS.md', 'CLAUDE.md', '.codex/config.toml'):
        return managed.reverted_text(name, installed, current, target)
    installed, current_as_before = _with_old_commands(installed, current, target) if target is not None else (installed, current)
    merged = _merge_json(installed, current_as_before, target if target is not None else b'{}')
    if json.loads(merged) == json.loads(current):
        return current  # nothing of Beyin's to take back: the user's formatting stays too
    return None if target is None and not json.loads(merged) else merged


def _set_aside(state, pending):
    """Keep a pending journal that is cancelled only in part, or a damaged backup, beside the state.

    It holds the only copy of the bytes it recorded for the files it could not touch."""
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    target, number = state / (pending.stem + '.abandoned-' + stamp + '.json'), 1
    while target.exists():
        target, number = state / (pending.stem + '.abandoned-' + stamp + '-' + str(number) + '.json'), number + 1
    atomic(target, pending.read_bytes())
    return target.name


def _rolled_back(vault, state, kept, aside, left=()):
    stamped = (vault / '.beyin-version').exists()
    result = {'status': 'rolled_back' if stamped else 'uninstalled', 'version': current_version(vault) if stamped else None}
    if kept:
        # Left as they are: each was changed after the stopped operation, by the user or a sync.
        result.update(kept_conflicts=sorted(kept), abandoned_journal=aside)
    if left:
        result['search_index_left'] = left
    try:
        pinned = Path(json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'])
        if pinned != state and not os.path.lexists(pinned / 'v3-install.json'):
            # A cancelled move: the vault names the folder its memory has already left.
            result['memory_left_in'] = str(state)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return result


def _moved_from(operations, vault, state):
    """The other vault or state folder a backup leads back to; None when it was made for these two.

    The commands in the install record it restores name both folders, as .beyin-runtime.json and every
    hook file of that time do."""
    def same(recorded, folder):
        try:
            return Path(recorded) == folder or os.path.samefile(recorded, folder)
        except (OSError, ValueError):
            return False
    moved = None
    for item in operations:
        if item['scope'] != 'state' or item['name'] != 'v3-install.json' or item['old'] is None:
            continue
        try:
            commands = json.loads(decode(item['old'])).get('commands') or []
        except (ValueError, AttributeError):
            continue
        for command in commands:
            try:
                words = shlex.split(command)
            except ValueError:
                continue
            named = dict(zip(words, words[1:]))
            if '--vault' not in named or '--state' not in named:
                continue
            other = next((named[flag] for flag, folder in (('--state', state), ('--vault', vault))
                          if not same(named[flag], folder)), None)
            if other is None:
                return None
            moved = moved or other
    return moved


def _lost_state(operations, vault, state):
    """The state folder that cancelling a stopped move would pin again, when it is gone and recover can
    finish the move instead: recover takes every target only at its recorded old or new bytes."""
    try:
        pin = next(item for item in operations if item['scope'] == 'vault' and item['name'] == '.beyin-runtime.json')
        old = Path(json.loads(decode(pin['old']))['state'])
        if not old.is_absolute() or old == state or os.path.lexists(old / 'v3-install.json'):
            return None  # a command run meanwhile makes the folder again, without the install record
    except (StopIteration, ValueError, KeyError, TypeError, OSError):
        return None
    for item in operations:
        path = _destination(vault, state, item)
        if (path.read_bytes() if path.exists() else None) not in (decode(item['old']), decode(item['new'])):
            return None
    return old


def rollback(vault, state):
    vault, state = roots(vault, state)
    with locked(vault, state):
        pending = state / 'update-journal.json'
        from_pending = pending.exists()
        backup = pending if from_pending else state / 'last-update.json'
        if not backup.exists(): raise ValueError('no update backup available')
        original = _read_journal(backup)
        if not _this_vault(original.get('vault'), vault):
            raise ValueError('backup belongs to another vault: ' + str(original.get('vault')))
        if from_pending and original.get('direction') == 'uninstall':
            raise ValueError('an uninstall stopped part way; finish it with install_v3.py --uninstall, '
                             'or run the installer to finish it and install again')
        committed_backup = (
            _committed_backup(state, original, vault)
            if from_pending and original.get('direction') == 'update'
            else None
        )
        if committed_backup is not None:
            # A reinstall stopped after merging its changes into last-update.json and before
            # removing update-journal.json: roll back the merged backup instead of undoing only
            # the reinstall and leaving last-update.json describing bytes no longer on disk.
            original = committed_backup
        # Undoing the first install takes Beyin out of the vault, as an uninstall does: what it put into
        # the clients' own folders goes first, or the hooks and shortcut would outlive what they start.
        removes = not from_pending and any(item['name'] == '.beyin-version' and item['old'] is None
                                           for item in original['operations'])
        if removes and (state / 'yakala.json').is_file():
            raise ValueError("Bu geri alma Beyin'i kasadan kaldırır, Yakala ise hala kurulu. Hiçbir şey değiştirilmedi. "
                             'Önce beyin.py yakala kaldir çalıştır, sonra rollback komutunu yinele.')
        # A stopped operation has no other exit when one of its targets changed since: recover
        # refuses to overwrite it and every later update starts with recover. So rollback of a
        # pending journal restores what it can, leaves each changed target as it is and lists it.
        # A finished update is not stuck that way and still stops on the first conflict.
        kept = []
        # A pending rollback already contains the intended restore direction.
        # Reversing it again would restore the upgrade instead of finishing rollback.
        if from_pending and original.get('direction') == 'rollback':
            operations = []
            for item in original['operations']:
                path = _destination(vault, state, item)
                actual = path.read_bytes() if path.exists() else None
                before, after = decode(item['old']), decode(item['new'])
                if actual in (before, after):
                    operations.append(item)
                elif unchanged(actual, before, after):
                    operations.append(dict(item, old=encode(actual)))  # a line-ending rewrite is no edit
                else:
                    kept.append(item['name'])
            aside = _set_aside(state, pending) if kept else None
            # A line-ending rewrite alone also changes the list: _apply refuses any target
            # that differs from its recorded bytes, so the journal must name what is there now.
            if operations != original['operations']:
                original = dict(original, operations=operations)
                atomic(pending, jbytes(original))
            resumed = _without_moved_hooks(vault, state, original)
            if resumed is not original:
                original = resumed
                atomic(pending, jbytes(original))
            return _rolled_back(vault, state, kept, aside, _apply(vault, state, original))
        # Cancelling a stopped install is a way back to what was there; a finished move is not undone:
        # the old .beyin-runtime.json would start an empty memory in the folder the state left.
        moved = None if from_pending else _moved_from(original['operations'], vault, state)
        if moved:
            raise ValueError('rollback refused: this backup is from before the vault or its state folder was moved and '
                             'leads back to ' + moved + '. Nothing was changed. The next update makes a new backup')
        lost = _lost_state(original['operations'], vault, state) if from_pending else None
        if lost:
            here = 'beyin.py --state "' + str(state) + '" recover'
            raise ValueError('rollback refused: it would lead back to the state folder ' + str(lost) + ', which is no '
                             'longer there. Nothing was changed. To finish the stopped move, run ' + here + '. To cancel '
                             'it, move the state folder back first, then run rollback with --state and that path')
        # Registration ownership follows the vault, even across an older backup.
        # Offline callers also load this module directly by file path.
        directory = str(Path(__file__).resolve().parent)
        sys.path.insert(0, directory)
        try:
            from beyin_v3_parts import unmanaged_hooks
            skipped = unmanaged_hooks(vault)
        finally:
            sys.path.remove(directory)
        operations, merged = [], []
        for item in original['operations']:
            if item['scope'] == 'vault' and item['name'] in skipped:
                continue
            path = _destination(vault, state, item)
            actual = path.read_bytes() if path.exists() else None
            restore = decode(item['old'])
            # Optional note templates become user data as soon as they are seeded.
            # Preserve edits (and deletions) through rollback just like companion notes.
            if item.get('scope') == 'vault' and item['name'] == '📋 Templates/Kisi.md':
                restore = actual
            # The update left Codex's config as it was: nothing to put back, and what the user added
            # since (an MCP server) is theirs to keep.
            if item['scope'] == 'vault' and item['name'] == '.codex/config.toml' and unchanged(
                    decode(item['old']), decode(item['new'])) and not unchanged(actual, decode(item['new'])):
                continue
            if not unchanged(actual, decode(item['new']), restore):
                try:
                    if item['scope'] != 'vault': raise ValueError(item['name'])
                    if item['name'].endswith('.json') and actual is not None:
                        with about(path):
                            json.loads(actual)
                    restore = _keep_user_additions(item['name'], decode(item['new']), actual, restore)
                    if restore is not None and restore != decode(item['old']):
                        merged.append(item['name'])
                except (ValueError, TypeError, AttributeError) as exc:
                    if not from_pending:
                        if getattr(exc, 'beyin_file', None) is not None:
                            raise  # a settings file that is no JSON names itself
                        conflict = ValueError('rollback conflict: changed managed file ' + item['name'] +
                                              (' (deleted)' if actual is None else ' (content differs)'))
                        conflict.beyin_hint = CHANGED_HINT.format(item['name'])
                        raise conflict from None
                    kept.append(item['name'])
                    continue
            if skipped and restore and item['scope'] == 'state' and item['name'] == 'v3-install.json':
                # A pre-parts uninstall must not claim the registrations we left to the user. The
                # evidence a later `off` needs moves aside (retained_hooks, which an older release
                # ignores), taken from the record that describes the file as rollback leaves it.
                record, now = json.loads(restore), json.loads(actual) if actual else {}
                changed = bool(skipped.intersection(record['files']))
                for name in sorted(skipped):
                    record['files'].pop(name, None)
                    evidence = now.get('files', {}).get(name) or (now.get('retained_hooks') or {}).get(name)
                    if evidence is not None and (record.get('retained_hooks') or {}).get(name) != evidence:
                        record.setdefault('retained_hooks', {})[name] = evidence
                        changed = True
                if changed:
                    if record.get('retained_hooks'):
                        record['commands'] = list(dict.fromkeys(record.get('commands', []) + now.get('commands', [])))
                    restore = jbytes(record)
            operations.append(dict(item, old=encode(actual), new=encode(restore), old_mode=item.get('new_mode'), new_mode=item.get('old_mode'),
                                   # A merged settings file holds edits made after the update: keep its new mtime.
                                   new_mtime=item.get('old_mtime') if restore == decode(item['old']) else None))
        marker = state / 'v2-migration.json'
        migration_result = original.get('migration_result')
        recorded = 'migration_result' in original
        if not recorded and from_pending and marker.exists():
            # Stopped after its cutover wrote the receipt but before the journal recorded it:
            # that receipt is this operation's and goes with it.
            try:
                receipt = json.loads(marker.read_text(encoding='utf-8'))
            except (OSError, ValueError, UnicodeError):
                receipt = None
            if _own_cutover_receipt(receipt, original.get('migration_plan')):
                recorded, migration_result = True, encode(marker.read_bytes())
        if recorded:
            actual = marker.read_bytes() if marker.exists() else None
            if actual != decode(migration_result):
                error = ValueError('migration marker changed; rollback conflict')
                error.beyin_hint = CHANGED_HINT.format(marker.name)
                raise error
            operations.append({'scope':'state','name':'v2-migration.json','old':encode(actual),'new':original.get('migration_backup')})
        # The module that writes the search index goes first (see _apply). Any other module the older release does
        # not have goes after the modules that import it are back; the version is last.
        operations.sort(key=lambda item: 3 if item['name'] == '.beyin-version' else 0 if _writes_index(item) else
                        2 if item['new'] is None and item['name'].startswith('.claude/scripts/') else 1)
        journal = {'schema': 1, 'vault': str(vault), 'direction': 'rollback', 'operations': operations,
                   'source': 'pending' if from_pending and committed_backup is None else 'last-update'}
        found = hook_ownership(vault)
        if found is not None:
            journal['hook_ownership'] = found[0]
        _homepage_rollback_guard(vault, operations)
        if removes:
            _load_beside('beyin_v3_user_launcher').uninstall_bound(vault)  # the `beyin` command opens this vault
        managed = _managed_helpers()  # before the files go back: the older release may have none, or another one
        kapi = managed.remove_kapi(vault, state) if removes else None
        aside = _set_aside(state, pending) if kept else None
        atomic(pending, jbytes(journal))
        left = _apply(vault, state, journal)
        _forget(state / 'release-cache.json')
        result = _rolled_back(vault, state, kept, aside, left)
        if kapi is not None:
            result['kapi'] = kapi
        moved = None if removes else _names_another_vault(managed, vault, state)
        if moved is not None:
            # The step taken back was the one after a move: the older files name the folder that is gone,
            # and their hooks end quietly there.
            result['notice'] = ('Geri dönülen kancalar kasanın eski yolunu gösteriyor: ' + moved + '. Yeni yolda çalışmaları '
                                'için: ' + ('py -3' if os.name == 'nt' else 'python3') + ' beyin.py hook-reconcile')
        if merged:
            result['kept_user_text'] = sorted(merged)  # the user's own additions in these files stayed
        return result


def _committed_backup(state, journal, vault=None):
    """The last-update.json record if it already commits this stopped update or reinstall journal."""
    try:
        stored = json.loads((state / 'last-update.json').read_bytes())
    except (OSError, ValueError, UnicodeError):
        return None
    if stored == journal:
        return stored
    if (isinstance(stored, dict) and stored.get('direction') == 'update'
            and (stored.get('vault') == journal.get('vault')
                 if vault is None else _this_vault(stored.get('vault'), vault))
            and journal.get('from_version') == journal.get('to_version')
            and stored.get('merged_reinstall_digest') == digest(jbytes(journal))):
        return stored
    return None


def _same_backup(state, journal):
    """Whether last-update.json already is this stopped update's own backup.

    An update stopped after writing it but before removing its journal: cancelling the update
    consumes that backup, as a rollback of the finished update would."""
    return _committed_backup(state, journal) is not None
