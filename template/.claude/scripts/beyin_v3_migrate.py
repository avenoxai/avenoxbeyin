"""Read-preserving V2 cutover guards and receipts; no legacy replay/model calls."""
from contextlib import contextmanager, ExitStack, suppress
from datetime import datetime, timezone
import errno
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import time
try:
    from beyin_v3_files import about, remove_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from contextlib import nullcontext as about

    def remove_file(path):
        Path(path).unlink(missing_ok=True)

LEGACY_RUNNERS = ['.claude/scripts/flush.py', '.claude/scripts/compile.py'] + ['.claude/hooks/'+name+suffix for name in ('session-start', 'session-end', 'pre-compact', 'prompt-counter') for suffix in ('.sh', '.ps1')]

# A stock V2 flush ends within about ten minutes, and V2 sweeps its hook input after this same hour.
ORPHANED_FLUSH_SECONDS = 3600
RECONCILE_HINT = ' with no V2 writer running, set its status to a terminal value such as "fail" and rerun'
# Only empty prompt counter directories this old would be swept by V2.
STALE_LOCK_DIRECTORY_SECONDS = 8 * 86400
FOREIGN_HINT = '; review it locally and move it out of the V2 state directory, then rerun'
# Leave room for installer files while holding one descriptor per V2 lock: V2 leaves one behind for
# every session, and macOS starts a process with a soft limit of 256 open files.
OPEN_FILE_HEADROOM = 128


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_link_info(info):
    """A symlink, or on Windows any name-surrogate reparse point (junction); cloud placeholders are not links."""
    return stat.S_ISLNK(info.st_mode) or bool((getattr(info, 'st_reparse_tag', 0) or 0) & 0x20000000)


def _is_link(path):
    try:
        return _is_link_info(os.lstat(path))
    except OSError:
        return False


def _legacy_root(vault):
    path = vault
    for part in ('.claude', 'scripts', '.state'):
        path = path / part
        if _is_link(path):
            raise RuntimeError('legacy state symlink or junction requires explicit reconciliation')
    return path


def _inventory(vault):
    from beyin_v3_source_paths import EXCLUDED_FILES
    sources = {}
    for directory, dirs, files in os.walk(vault, followlinks=False):
        if Path(directory) != vault and ('.git' in dirs or '.git' in files):
            dirs.clear()
            continue
        dirs[:] = [name for name in dirs if not name.startswith('.') and name != 'node_modules' and not _is_link(Path(directory)/name)]
        for name in files:
            p = Path(directory)/name
            if name.lower().endswith('.md') and name.casefold() not in EXCLUDED_FILES and not _is_link(p):
                sources[p.relative_to(vault).as_posix()] = _hash(p)
    legacy = _legacy_root(vault)
    # Windows mandatory locks also block our own reads for hashing.
    states = {}
    if legacy.exists():
        for directory, dirs, files in os.walk(legacy, followlinks=False):
            dirs[:] = [name for name in dirs if not _is_link(Path(directory)/name)]
            for name in files:
                p = Path(directory)/name
                if p.suffix.casefold() != '.lock' and not _is_link(p) and p.is_file():
                    states[p.relative_to(vault).as_posix()] = _hash(p)
    return sources, states


@contextmanager
def _legacy_lock(path):
    with path.open('r+b') as handle:
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('legacy writer lock is active; wait for completion') from exc
        try:
            yield
        finally:
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _make_room_for_locks(stack, count):
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        wanted = count + OPEN_FILE_HEADROOM
        if hard != resource.RLIM_INFINITY:
            wanted = min(wanted, hard)
        if soft == resource.RLIM_INFINITY or soft >= wanted:
            return
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    except (ImportError, ValueError, OSError):
        return  # Windows lacks resource. The actual open reports any failure.

    def restore():
        with suppress(ValueError, OSError):
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    stack.callback(restore)  # pushed before any lock, so it runs after the last release


@contextmanager
def migration_guard(vault_root, state_dir):
    vault, state = Path(vault_root).resolve(), Path(state_dir).resolve()
    if not vault.is_dir():
        raise ValueError('existing vault required')
    if state.is_relative_to(vault):
        raise ValueError('migration state must be outside vault')
    legacy = _legacy_root(vault)
    orphaned, stale = [], []
    with ExitStack() as stack:
        if legacy.exists():
            now = time.time()
            if legacy.is_dir():
                # glob suppresses permission errors, which could hide a writer.
                try:
                    os.listdir(legacy)
                    searchable = os.access(legacy, os.X_OK)
                except OSError:
                    searchable = False
                if not searchable:
                    raise RuntimeError('legacy writer state directory ' + legacy.relative_to(vault).as_posix() +
                                       ' cannot be read; make it readable for this user, then rerun')
            held = set()
            # macOS keeps ._<name> AppleDouble shadows on exFAT/FAT volumes; they are metadata, not writer locks (#1084).
            locks = sorted(p for p in legacy.glob('*.lock') if not p.name.startswith('._'))
            _make_room_for_locks(stack, len(locks))
            for path in locks:
                relative = path.relative_to(vault).as_posix()
                try:
                    info = os.lstat(path)
                except FileNotFoundError:
                    continue  # a prompt counter released its directory between the listing and now
                except OSError as exc:
                    raise RuntimeError('legacy writer lock in ' + relative + ' cannot be examined (' +
                                       (exc.strerror or type(exc).__name__) + '); make it readable for this user, then rerun') from exc
                if _is_link_info(info):
                    raise RuntimeError('legacy writer lock in ' + relative + ' is a symlink or junction' + FOREIGN_HINT)
                if stat.S_ISDIR(info.st_mode):
                    try:
                        swept_by_v2 = fnmatch.fnmatchcase(path.name, 'prompt_count.*.lock') and not any(path.iterdir())
                    except FileNotFoundError:
                        continue  # released while it was being looked at
                    except OSError:
                        swept_by_v2 = False
                    if not swept_by_v2:
                        raise RuntimeError('legacy writer lock in ' + relative +
                                           ' is a directory that is not an empty V2 prompt-counter lock' + FOREIGN_HINT)
                    if not 0 <= info.st_mtime <= now - STALE_LOCK_DIRECTORY_SECONDS:
                        raise RuntimeError('legacy writer lock directory in ' + relative + ' is less than ' +
                                           str(STALE_LOCK_DIRECTORY_SECONDS // 86400) + ' days old; a V2 prompt counter holds'
                                           ' it only for an instant, so rerun. If it is still there and no V2 session is'
                                           ' running, it is a leftover: remove that empty directory and rerun')
                    stale.append(relative)
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise RuntimeError('legacy writer lock in ' + relative + ' is not a regular file' + FOREIGN_HINT)
                try:
                    stack.enter_context(_legacy_lock(path))
                except OSError as exc:
                    if exc.errno in (errno.EMFILE, errno.ENFILE):
                        raise RuntimeError('legacy writer lock in ' + relative + ' cannot be opened: the open-file limit'
                                           ' is too low for the ' + str(len(locks)) + ' legacy writer locks the cutover'
                                           ' holds open together; raise it (for example ulimit -n ' +
                                           str(len(locks) + 256) + ') and rerun') from exc
                    raise RuntimeError('legacy writer lock in ' + relative + ' cannot be opened (' +
                                       (exc.strerror or type(exc).__name__) +
                                       '); make it readable and writable for this user, then rerun') from exc
                held.add(path.name)
            for path in legacy.glob('*.json'):
                if not path.name.startswith(('flush-', 'compile', 'antigravity-')):
                    continue
                try:
                    item = json.loads(path.read_text(encoding='utf-8'))
                except ValueError:
                    raise RuntimeError('legacy writer state unreadable in ' + path.relative_to(vault).as_posix() + '; review locally')
                except OSError as exc:
                    raise RuntimeError('legacy writer state in ' + path.relative_to(vault).as_posix() + ' cannot be read (' +
                                       (exc.strerror or type(exc).__name__) +
                                       '); make it a readable file for this user or review it locally, then rerun') from exc
                if isinstance(item, dict) and any(item.get(key) in ('inflight', 'running', 'pending') for key in ('status', 'state')):
                    relative = path.relative_to(vault).as_posix()
                    # Only stock flush holds the matching lock until terminal status.
                    # Also require age: a synced copy cannot prove a remote lock is free.
                    if (path.name.startswith('flush-') and item.get('status') == 'inflight'
                            and item.get('state') not in ('inflight', 'running', 'pending')
                            and path.with_suffix('.lock').name in held):
                        started = item.get('ts')
                        if (type(started) in (int, float)
                                and 0 <= started <= now - ORPHANED_FLUSH_SECONDS):
                            orphaned.append(relative)
                            continue
                        raise RuntimeError('legacy writer inflight sentinel in ' + relative +
                                           '; its lock is free here, but its start time (ts) is missing or less than '
                                           + str(ORPHANED_FLUSH_SECONDS // 60) + ' minutes old, so a flush on another'
                                           ' machine that syncs this vault is not ruled out. Rerun once it is older,'
                                           ' or reconcile that record before migration:' + RECONCILE_HINT)
                    raise RuntimeError('legacy writer inflight sentinel in ' + relative +
                                       '; verify the prior write completed, then reconcile that record before migration:'
                                       + RECONCILE_HINT)
        sources, states = _inventory(vault)
        prior = state/'v2-migration.json'
        plan = {'migration': 'v2-to-v3-source-cutover-1', 'cutover_at': datetime.now(timezone.utc).isoformat(),
                'sources': sources, 'legacy_state': states,
                'historical_receipts': sorted(p.relative_to(vault).as_posix() for p in (vault/'receipts').glob('*.md'))}
        if orphaned:
            plan['orphaned_legacy_state'] = sorted(orphaned)
        if stale:
            plan['stale_legacy_locks'] = sorted(stale)
        if prior.exists():
            try:
                plan['previous'] = json.loads(prior.read_text(encoding='utf-8'))
            except ValueError as exc:
                with about(prior):
                    raise RuntimeError('invalid v2-migration.json in the state folder; '
                                       'run beyin.py doctor for its repair step') from exc
        # Runners the user kept at install time stay theirs on every later update.
        manifest = state/'v3-install.json'
        if manifest.exists():
            with about(manifest):
                try:
                    manifest_data = json.loads(manifest.read_text(encoding='utf-8'))
                except (OSError, ValueError) as exc:
                    raise RuntimeError('invalid v3-install.json; reconcile the install manifest before migration') from exc
                if not isinstance(manifest_data, dict):
                    raise RuntimeError('invalid v3-install.json; expected an object')
            kept = manifest_data.get('kept_legacy', [])
            if not isinstance(kept, list) or any(not isinstance(name, str) for name in kept):
                raise RuntimeError('invalid v3-install.json kept_legacy; expected a list of runner paths')
            if kept:
                plan['kept_legacy'] = sorted(kept)
        yield plan


def finalize_migration(vault_root, state_dir, plan):
    vault, state = Path(vault_root).resolve(), Path(state_dir).resolve()
    kept = set(plan.get('kept_legacy', []))
    for name in LEGACY_RUNNERS:
        current = vault
        for part in Path(name).parts:
            current = current/part
            if _is_link(current):
                raise RuntimeError('legacy runner symlink or junction requires explicit reconciliation')
        path = vault/name
        if name in kept:
            continue
        if path.exists() and ('BEYIN_V3_LEGACY_RETIRED' not in path.read_text(encoding='utf-8')):
            raise RuntimeError('legacy runner not retired; use supported installer cutover')
    if plan.get('previous'):
        # A retry may follow later edits. The first receipt already proves success.
        return plan['previous']
    sources, states = _inventory(vault)
    if any(sources.get(name) != digest for name, digest in plan['sources'].items()) or states != plan['legacy_state']:
        # The pending journal keeps this plan: a rerun or recover meets the same difference every time.
        raise RuntimeError('source or legacy state changed during migration; no success receipt. Kurulum bitmeden bir '
                           'not değişti; yinelemek bunu çözmez. Önce not klasöründe beyin.py rollback çalıştır (yalnız '
                           'yarım kurulumu geri alır, notların kalır), sonra kurucuyu yeniden çalıştır.')
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    written = []
    try:
        for name in plan['legacy_state']:
            destination = state/'v2-preserved-state'/name
            destination.parent.mkdir(parents=True, exist_ok=True)
            # Recorded before the copy: a copy that fails half way leaves a partial file too.
            written.append(destination)
            shutil.copyfile(vault/name, destination)
            destination.chmod(0o600)
        result = dict(plan, status='succeeded', historical_replay=False,
                      compiler_policy='New outcomes use explicit semantic receipts and knowledge notes; no automatic model compiler. External schedules require operator review.')
        from beyin_v3_update import atomic
        atomic(state/'v2-migration.json', json.dumps(result, ensure_ascii=False, indent=2).encode('utf-8'))
        return result
    except Exception:
        for path in written:
            remove_file(path)
        raise
