"""Verified stable-release updates with local journal recovery. Standard library only."""
from contextlib import contextmanager
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

MAX_PACKAGE = 32 * 1024 * 1024
# Managed hook definitions whose change asks the client for a trust review (beyin_entry.TRUST_REVIEW).
HOOK_FILES = ('.claude/settings.local.json', '.codex/hooks.json', '.agents/hooks.json', '.kiro/hooks/beyin-v3.json')
# The installer mirrors each starter skill into all client roots. Mirrors
# install_v3.MANAGED_SKILL_PATHS.
MANAGED_SKILL_PATHS = frozenset(root + '/skills/' + name + '/SKILL.md' for root in ('.agents', '.claude', '.kiro')
                                for name in ('beyin', 'beyin-doktor', 'beyin-guncelle'))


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


def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.beyin-update-')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _safe_replace(temporary, path)
        try:
            fd = os.open(path.parent, os.O_RDONLY)
            try: os.fsync(fd)
            finally: os.close(fd)
        except OSError:
            pass
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def encode(data):
    return base64.b64encode(data).decode() if data is not None else None


def decode(data):
    return base64.b64decode(data) if data is not None else None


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


def current_version(vault):
    path = vault / '.beyin-version'
    value = path.read_text(encoding='utf-8').strip() if path.exists() else '0.0.0'
    version(value)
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

def _filter_after_update_steps(steps, vault, state, result):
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


def _download(directory, with_metadata=False):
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
    if with_metadata:
        return path, metadata['version'], metadata, tag
    return path, metadata['version']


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
    except sqlite3.OperationalError as exc:
        raise ValueError('runtime/updater busy; retry after active work finishes') from exc
    finally:
        for connection in reversed(connections): connection.close()


def _is_link(path):
    """A symlink, junction or other reparse point: a name that can lead out of its directory."""
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0))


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


def _homepage_rollback_guard(vault, operations):
    """Do not restore readers that forget copied facts' dependency policies.

    This preflight reads only this vault, never linked/granted directories. Unknown
    or unreadable Markdown fails closed; it does not rewrite or detach user notes.
    """
    name = '.claude/scripts/beyin_v3_homepages.py'
    target = next((decode(item['new']) for item in operations
                   if item.get('scope') == 'vault' and item['name'] == name), None)
    if target is not None and b'HOMEPAGE_ROLLBACK_POLICY = 1' in target:
        return
    def failed(error):
        raise ValueError('cannot verify homepage safety before rollback') from error
    for directory, folders, files in os.walk(vault, followlinks=False, onerror=failed):
        # Linked trees are not indexed by this runtime and must not expand scope.
        folders[:] = [folder for folder in folders if not _is_link(Path(directory) / folder)]
        for filename in files:
            if not filename.lower().endswith('.md'):
                continue
            path = Path(directory) / filename
            if _is_link(path):
                continue
            try:
                with path.open('rb') as source:
                    tail = b''
                    while chunk := source.read(65536):
                        data = tail + chunk
                        if (b'<!-- beyin-field:' in data or
                                b'<!-- beyin-homepage-create:' in data or
                                re.search(rb'["\']?workspace_homepage["\']?\s*:\s*(?:true|True)', data)):
                            raise ValueError('rollback blocked: bound homepage remains; the target runtime '
                                             'cannot preserve source privacy. Keep the current runtime or '
                                             'remove the derived copies from this vault before retrying.')
                        tail = data[-256:]
            except OSError as exc:
                failed(exc)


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


def _planned_mode(new_mode, old_mode):
    """Mode for a planned file: the plan's owner bits, group and other bits only where it had them.

    Install and update merge into files the user owns (client configs that may hold credentials,
    AGENTS.md). A file kept at 0600 stays private; a new file gets the planned mode as it is, and a
    launcher still gets its execute bit back for its owner.
    """
    if new_mode is None or old_mode is None:
        return new_mode
    return (new_mode & ~0o077) | (new_mode & old_mode & 0o077)


def _apply(vault, state, journal, migration=None):
    finalized_bytes = None
    if journal['direction'] == 'uninstall':
        _unlink_skill_mirrors(vault, journal)
    if journal['direction'] == 'rollback':
        _homepage_rollback_guard(vault, journal['operations'])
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
            if migration is not None and journal['direction'] == 'update' and 'reapply' not in journal:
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
        # A rollback restores the mode recorded before the update, as it restores the bytes.
        actual = path.read_bytes() if path.exists() else None
        if actual != after:
            if actual != before:
                raise ValueError('update conflict: managed target changed ' + operation['name'])
            # Windows refuses to replace or delete a read-only file (WinError 5); POSIX does not.
            # Lift the flag for the replacement only and put it back below: a user who locked a
            # managed file keeps the lock, and rollback restores the recorded old mode anyway.
            read_only = path.exists() and not os.access(path, os.W_OK)
            if read_only:
                try:
                    path.chmod(stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
            if after is None:
                path.unlink(missing_ok=True)
            else:
                atomic(path, after)
                if new_mode is not None: path.chmod(new_mode)
                if read_only:
                    path.chmod(stat.S_IMODE(path.stat().st_mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        if path.exists() and new_mode is not None and os.access(path, os.W_OK):
            path.chmod(new_mode)
        if path.exists() and operation.get('new_mtime') is not None:
            os.utime(path, (operation['new_mtime'], operation['new_mtime']))
        transaction_hook('after_replace', index)
    _prune_emptied_skill_folders(vault, state, journal)
    if journal['direction'] == 'update' and 'reapply' in journal:
        # A reapply keeps the way back to the release before the last update: its record is that
        # update's record with this reapply folded in. With no record there is nothing to keep.
        if journal['reapply'].get('backup') is not None:
            atomic(state / 'last-update.json', jbytes(journal['reapply']['backup']))
    elif journal['direction'] == 'update':
        atomic(state / 'last-update.json', finalized_bytes if finalized_bytes is not None else jbytes(journal))
    else:
        (state / 'last-update.json').unlink(missing_ok=True)
    (state / 'update-journal.json').unlink(missing_ok=True)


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
            yield module, original or current
    finally:
        sys.path.remove(str(directory))


def _recover_locked(vault, state):
    path = state / 'update-journal.json'
    if not path.exists(): return {'status': 'noop', 'version': current_version(vault)}
    journal = json.loads(path.read_text(encoding='utf-8'))
    if journal.get('vault') != str(vault): raise ValueError('journal belongs to another vault')
    with tempfile.TemporaryDirectory(prefix='beyin-recover-') as temporary:
        directory = Path(temporary)
        for operation in journal['operations']:
            if operation['scope'] == 'vault' and operation['name'].startswith('.claude/scripts/') and operation['name'].endswith('.py') and operation['new']:
                (directory / Path(operation['name']).name).write_bytes(decode(operation['new']))
        with _migration_guard(vault, state, directory, journal.get('migration_plan')) as migration:
            _apply(vault, state, journal, migration)
            try:
                (state / 'release-cache.json').unlink(missing_ok=True)
            except Exception:
                pass
    return {'status': 'recovered', 'version': current_version(vault)}


def recover(vault, state):
    vault, state = roots(vault, state)
    with locked(vault, state): return _recover_locked(vault, state)


def _preflight(stage, files):
    for name, data in files.items():
        if name.endswith('.py'):
            compile(data, name, 'exec')
        destination = stage / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    test_vault, test_state = stage.parent / 'probe-vault', stage.parent / 'probe-state'
    test_vault.mkdir()
    (test_vault / 'proof.md').write_text('---\n{"id":"release-probe","kind":"fact","status":"active"}\n---\nsynthetic checksum verification\n', encoding='utf-8')
    receipt = stage.parent / 'probe-receipt.json'
    receipt.write_text(json.dumps({'event_id':'release-probe','summary':'Synthetic release validation','refs':['proof.md']}), encoding='utf-8')
    environment = os.environ.copy()
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    for command in (['init'], ['sync'], ['context','checksum'], ['receipt','--file',str(receipt)]):
        result = subprocess.run([sys.executable,str(stage/'scripts/beyin_v3.py'),'--vault',str(test_vault),'--state',str(test_state)]+command,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, env=environment)
        if result.returncode:
            raise ValueError('release synthetic runtime preflight failed: ' + command[0])
        try: payload = json.loads(result.stdout)
        except ValueError as exc: raise ValueError('release preflight returned invalid result') from exc
        if command[0] == 'context' and not payload.get('records'):
            raise ValueError('release preflight could not retrieve source')
        if command[0] in ('sync','receipt') and payload.get('status') != 'succeeded':
            raise ValueError('release preflight did not succeed')


def _installation_plan(stage, vault, state, manifest):
    spec = importlib.util.spec_from_file_location('beyin_release_installer', stage / 'scripts/install_v3.py')
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    plan = installer.install(vault, state, plan_only=True, version=manifest["version"],
                             legacy_hashes=manifest.get('legacy_hashes', {}),
                             legacy_skill_hashes=manifest.get('legacy_skill_hashes', {}))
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


def _file_action(vault, name, content, plan):
    """What applying a planned file does to the vault: added, updated, removed or unchanged."""
    path = vault / name
    previous = path.read_bytes() if path.exists() else None
    current_mode = stat.S_IMODE(path.stat().st_mode) if previous is not None else None
    mode_changed = (os.name != 'nt' and previous is not None and content is not None
                    and name != '.beyin-version' and os.access(path, os.W_OK)
                    and current_mode != _planned_mode(plan.get('modes', {}).get(name, 0o644), current_mode))
    if previous == content and not mode_changed:
        return 'unchanged'
    if previous is None:
        return 'added'
    if content is None:
        return 'removed'
    return 'updated'


def _vault_operation(vault, name, data, plan):
    path = vault / name
    previous = path.read_bytes() if path.exists() else None
    return {'scope': 'vault', 'name': name, 'old': encode(previous), 'new': encode(data),
            'old_mode': stat.S_IMODE(path.stat().st_mode) if path.exists() else None,
            'old_mtime': path.stat().st_mtime if path.exists() else None,
            'new_mode': plan.get('modes', {}).get(name, 0o644)}


REAPPLY_MISMATCH = ('reapply needs the installed release: installed {installed}, package {package}; '
                    'run update first, or pass the {installed} package with --package')


def _reapply_changes(stage, vault, state, manifest):
    """The installer's plan for the installed release, cut down to what differs on disk.

    One list serves the plan and the apply, so both name the same files. The version stamp is
    not among them: the release stays the same."""
    plan, trust_review = _installation_plan(stage, vault, state, manifest)
    files, operations = {}, []
    for name, content in sorted(plan['planned'].items()):
        if name == '.beyin-version':
            continue
        action = _file_action(vault, name, content, plan)
        if action != 'unchanged':
            files[name] = action
            operations.append(_vault_operation(vault, name, content, plan))
    record = state / 'v3-install.json'
    current = record.read_bytes() if record.is_file() else None
    try:
        record_changed = current is None or json.loads(current) != plan['manifest']
    except ValueError:
        record_changed = True
    if record_changed:
        operations.append({'scope': 'state', 'name': 'v3-install.json', 'old': encode(current),
                           'new': encode(jbytes(plan['manifest']))})
    return plan, trust_review, files, operations, record_changed


def _update_record(vault, state, installed):
    """The record rollback reads, if any; one written for another vault or release is refused."""
    path = state / 'last-update.json'
    if not path.exists():
        return None
    record = json.loads(path.read_text(encoding='utf-8'))
    if (record.get('vault') != str(vault) or record.get('direction') != 'update'
            or record.get('to_version', installed) != installed):
        raise ValueError('the last update record does not belong to this installation; '
                         'run rollback or update before a reapply')
    return record


def _reapply_backup(vault, state, record, operations):
    """The last update record with this reapply folded in, so rollback still lands on the release
    before that update, and the paths whose rollback will stop on a conflict.

    A path the record holds keeps its old side and takes the new content; any other path takes its
    content before the reapply as its old side. A recorded file the user changed after the update
    takes, as its old side, what rollback would have restored at this moment (the user's edits
    merged into a settings file). When rollback would have stopped on it instead, its line stays
    as it is, so rollback still stops there and overwrites nothing. The conflicts named are every
    recorded path rollback would stop on after this reapply, edited ones it leaves alone included."""
    if record is None:
        return None, []
    changes = {(item['scope'], item['name']): item for item in operations}
    merged, conflicts = [], []
    for item in record['operations']:
        change = changes.pop((item['scope'], item['name']), None)
        if change is None:
            merged.append(item)
            path = _destination(vault, state, item)
            try:
                _rollback_restore(item, path.read_bytes() if path.exists() else None)
            except ValueError:
                conflicts.append(item['name'])
            continue
        before = decode(change['old'])
        update = dict(item, new=change['new'], new_mode=change.get('new_mode', item.get('new_mode')))
        if not unchanged(before, decode(item['new'])):
            try:
                restore = _rollback_restore(item, before)
            except ValueError:
                merged.append(item)
                conflicts.append(item['name'])
                continue
            if restore != decode(item['old']):
                update.update(old=encode(restore), old_mtime=None)
        merged.append(update)
    stamp = [item for item in merged if item['scope'] == 'vault' and item['name'] == '.beyin-version']
    merged = [item for item in merged if item not in stamp] + list(changes.values()) + stamp
    return dict(record, operations=merged), sorted(conflicts)


def _reapply_report(status, version_name, plan, trust_review, files, record_changed, record, conflicts):
    report = {'status': status, 'reapply': True, 'current_version': version_name, 'version': version_name,
              'files': files, 'install_record_changed': record_changed,
              'trust_review_files': trust_review, 'trust_review_required': bool(trust_review),
              'excluded_components': plan['manifest'].get('excluded_components', []),
              'preserved_excluded': plan.get('preserved_excluded', []),
              'rollback': 'previous' if record is not None else 'none', 'rollback_conflicts': conflicts}
    if record is not None:
        report['rollback_version'] = record.get('from_version')
    if plan.get('removed'):
        report['removed'] = plan['removed']
    return report


def _reapply(vault, state, stage, manifest, preview):
    installed = current_version(vault)
    if preview:
        plan, trust_review, files, operations, record_changed = _reapply_changes(stage, vault, state, manifest)
        record = _update_record(vault, state, installed)
        conflicts = _reapply_backup(vault, state, record, operations)[1]
        report = _reapply_report('plan' if operations else 'noop', installed, plan, trust_review, files,
                                 record_changed, record, conflicts)
        return dict(report, runtime_schema=manifest.get('runtime_schema', 1),
                    package_migrations=manifest.get('migrations', []))
    with locked(vault, state):
        pending = state / 'update-journal.json'
        finished = json.loads(pending.read_text(encoding='utf-8')).get('direction') if pending.exists() else None
        _recover_locked(vault, state)
        installed = current_version(vault)
        if manifest['version'] != installed:
            message = REAPPLY_MISMATCH.format(installed=installed, package=manifest['version'])
            if finished is not None:
                # The recovery above did write: say so instead of a bare refusal.
                message += '; an interrupted ' + str(finished) + ' was finished first'
            raise ValueError(message)
        plan, trust_review, files, operations, record_changed = _reapply_changes(stage, vault, state, manifest)
        record = _update_record(vault, state, installed)
        backup, conflicts = _reapply_backup(vault, state, record, operations)
        if not operations:
            return _reapply_report('noop', installed, plan, trust_review, files, record_changed, record, conflicts)
        stamp = vault / '.beyin-version'
        # Verified, never rewritten: the journal keeps an update's shape, stamp last.
        operations.append({'scope': 'vault', 'name': '.beyin-version', 'old': encode(stamp.read_bytes()),
                           'new': encode(stamp.read_bytes())})
        marker = state / 'v2-migration.json'
        journal = {'schema': 1, 'vault': str(vault), 'direction': 'update', 'from_version': installed,
                   'to_version': installed, 'operations': operations, 'migration_plan': None,
                   'migration_backup': encode(marker.read_bytes() if marker.exists() else None),
                   'reapply': {'backup': backup}}
        atomic(state / 'update-journal.json', jbytes(journal))
        _apply(vault, state, journal)
    return _reapply_report('reapplied', installed, plan, trust_review, files, record_changed, record, conflicts)


def update(vault, state, package=None, check=False, *, preview=False, reapply=False):
    vault, state = roots(vault, state)
    if check and preview:
        raise ValueError('--plan and --check are mutually exclusive')
    if check and reapply:
        raise ValueError('--reapply and --check are mutually exclusive')
    if check or preview:
        import beyin_v3_releases as releases
        if releases.pending_transaction(state):
            return releases.recovery_status()
    with tempfile.TemporaryDirectory(prefix='beyin-release-') as temporary:
        expected = None
        release_meta = None
        release_tag = None
        if package is None: package, expected, release_meta, release_tag = _download(temporary, with_metadata=True)
        manifest, files = validate_package(package)
        if expected and manifest['version'] != expected: raise ValueError('release tag/package mismatch')
        if reapply and manifest['version'] != current_version(vault):
            raise ValueError(REAPPLY_MISMATCH.format(installed=current_version(vault), package=manifest['version']))
        stage = Path(temporary) / 'package'
        _preflight(stage, files)
        if reapply:
            return _reapply(vault, state, stage, manifest, preview)
        old, new = current_version(vault), manifest['version']
        if version(new) < version(old): raise ValueError('downgrade requires rollback')
        if preview:
            report = {'status': 'plan', 'current_version': old, 'version': new,
                      'files': {}, 'trust_review_files': [], 'trust_review_required': False,
                      'runtime_schema': manifest.get('runtime_schema', 1),
                      'package_migrations': manifest.get('migrations', [])}
            if old == new:
                return dict(report, status='noop')
            plan, trust_review = _installation_plan(stage, vault, state, manifest)
            for name, content in sorted(plan['planned'].items()):
                report['files'][name] = _file_action(vault, name, content, plan)
            return dict(report, trust_review_files=trust_review, trust_review_required=bool(trust_review),
                        excluded_components=plan['manifest'].get('excluded_components', []),
                        preserved_excluded=plan.get('preserved_excluded', []))
        if check: return {'status': 'noop' if new == old else 'available', 'current_version': old, 'version': new}
        with locked(vault, state):
            _recover_locked(vault, state)
            old = current_version(vault)
            if version(new) <= version(old):
                if new == old: return {'status': 'noop', 'version': old}
                raise ValueError('downgrade requires rollback')
            with _migration_guard(vault, state, stage / 'template/.claude/scripts') as migration:
                plan, trust_review = _installation_plan(stage, vault, state, manifest)
                operations = []
                for name, data in plan['planned'].items():
                    if name == '.beyin-version': continue
                    operations.append(_vault_operation(vault, name, data, plan))
                path = state / 'v3-install.json'
                operations.append({'scope': 'state', 'name': 'v3-install.json', 'old': encode(path.read_bytes() if path.exists() else None), 'new': encode(jbytes(plan['manifest']))})
                path = vault / '.beyin-version'
                operations.append({'scope': 'vault', 'name': '.beyin-version', 'old': encode(path.read_bytes() if path.exists() else None), 'new': encode((new + '\n').encode())})
                journal = {'schema': 1, 'vault': str(vault), 'direction': 'update', 'from_version': old, 'to_version': new, 'operations': operations, 'migration_plan': migration[1] if migration else None, 'migration_backup': encode((state/'v2-migration.json').read_bytes() if (state/'v2-migration.json').exists() else None)}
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
            matching_steps = _filter_after_update_steps(raw_steps, vault, state, result)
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


def _merge_json(base, current, target):
    absent = object()
    def merge(b, c, t):
        if c == b: return t
        if t == b: return c
        if c == t: return c
        if all(isinstance(v, dict) for v in (b, c, t)):
            result = {}
            for key in b.keys() | c.keys() | t.keys():
                value = merge(b.get(key, absent), c.get(key, absent), t.get(key, absent))
                if value is not absent: result[key] = value
            return result
        raise ValueError('overlapping configuration edit')
    return jbytes(merge(json.loads(base), json.loads(current), json.loads(target)))


def _rollback_restore(item, actual):
    """What rollback writes back for one record line, given the file's bytes now.

    The recorded old bytes, or for a supported settings file the user's later edits merged onto
    them; any other later edit is a conflict. Raises before anything is written."""
    restore = decode(item['old'])
    # Optional note templates become user data as soon as they are seeded.
    # Preserve edits (and deletions) through rollback just like companion notes.
    if item.get('scope') == 'vault' and item['name'] == '📋 Templates/Kisi.md':
        restore = actual
    if not unchanged(actual, decode(item['new']), restore):
        if actual is not None and restore is not None and item['name'] in ('.claude/settings.local.json', '.claude/settings.json', '.codex/hooks.json', '.agents/hooks.json'):
            restore = _merge_json(decode(item['new']), actual, restore)
        else:
            raise ValueError('rollback conflict: changed managed file ' + item['name'] +
                             (' (deleted)' if actual is None else ' (content differs)'))
    return restore


def rollback(vault, state):
    vault, state = roots(vault, state)
    with locked(vault, state):
        pending = state / 'update-journal.json'
        if pending.exists() and 'reapply' in json.loads(pending.read_text(encoding='utf-8')):
            # An interrupted reapply is finished first: the record it leaves is the way back to
            # the release before the last update, which reversing the reapply alone would lose.
            _recover_locked(vault, state)
        backup = pending if pending.exists() else state / 'last-update.json'
        if not backup.exists(): raise ValueError('no update backup available')
        original = json.loads(backup.read_text(encoding='utf-8'))
        if original.get('vault') != str(vault): raise ValueError('backup belongs to another vault')
        if pending.exists() and original.get('direction') == 'uninstall':
            raise ValueError('an uninstall stopped part way; finish it with install_v3.py --uninstall, '
                             'or run the installer to finish it and install again')
        # A pending rollback already contains the intended restore direction.
        # Reversing it again would restore the upgrade instead of finishing rollback.
        if pending.exists() and original.get('direction') == 'rollback':
            _apply(vault, state, original)
            return {'status': 'rolled_back' if (vault/'.beyin-version').exists() else 'uninstalled', 'version': current_version(vault) if (vault/'.beyin-version').exists() else None}
        operations = []
        for item in original['operations']:
            path = _destination(vault, state, item)
            actual = path.read_bytes() if path.exists() else None
            restore = _rollback_restore(item, actual)
            operations.append(dict(item, old=encode(actual), new=encode(restore), old_mode=item.get('new_mode'), new_mode=item.get('old_mode'),
                                   # A merged settings file holds edits made after the update: keep its new mtime.
                                   new_mtime=item.get('old_mtime') if restore == decode(item['old']) else None))
        if 'migration_result' in original:
            marker = state / 'v2-migration.json'
            actual = marker.read_bytes() if marker.exists() else None
            if actual != decode(original['migration_result']):
                raise ValueError('migration marker changed; rollback conflict')
            operations.append({'scope':'state','name':'v2-migration.json','old':encode(actual),'new':original.get('migration_backup')})
        operations.sort(key=lambda item: item['name'] == '.beyin-version')
        journal = {'schema': 1, 'vault': str(vault), 'direction': 'rollback', 'operations': operations}
        _homepage_rollback_guard(vault, operations)
        atomic(pending, jbytes(journal))
        _apply(vault, state, journal)
        try:
            (state / 'release-cache.json').unlink(missing_ok=True)
        except Exception:
            pass
        return {'status': 'rolled_back' if (vault/'.beyin-version').exists() else 'uninstalled', 'version': current_version(vault) if (vault/'.beyin-version').exists() else None}
