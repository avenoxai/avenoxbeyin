"""Shared vault skills; no third-party packages or global skill imports."""
from contextlib import suppress
from pathlib import Path
import hashlib
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import uuid
try:
    from beyin_v3_files import rename_file, sqlite_uri
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    from os import rename as rename_file
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode


def _real(path):
    """Where path really leads, or None when that cannot be proven.

    Vault content decides the links here. Every existing component is looked up (strict), so a
    lookup the OS refuses (a name past the path limit, a loop) fails closed instead of being joined
    as a plain name, which can read as inside the vault while the OS follows the link out of it.
    Only a missing component, which nothing can be reached through, is judged by its name.
    """
    try:
        with suppress(FileNotFoundError):
            return Path(os.path.realpath(path, strict=True))
        return Path(os.path.realpath(path))
    except (OSError, RuntimeError):
        return None


def _inside(path, vault):
    real = _real(path)
    return real is not None and real.is_relative_to(vault)


# Mirroring compares skills by content on every hook event, and vault content decides what a skill
# folder holds. A skill past these limits is left as it is and reported, never read or copied.
MAX_SKILL_BYTES = 512 * 1024 * 1024
MAX_SKILL_FILES = 20000
_CHUNK = 1 << 20
# A file whose timestamps lie within this window of now can change again in the same tick
# of a coarse file system clock and still look unchanged, so its hash is not remembered yet.
_RACY_NS = 2 * 10**9


class SkillTooLarge(ValueError):
    """A skill over the mirroring bounds."""


def _files(path, vault):
    """Regular files of a skill in hash order with their lstat. Every entry counts while its folder is
    still being listed, so a folder with a huge number of names stops at the bound."""
    if not _inside(path, vault):
        raise ValueError('skill escapes vault')
    if not path.is_dir() or not (path / 'SKILL.md').is_file():
        raise ValueError('skill must contain SKILL.md')
    pending, files = [path], []
    count = total = 0
    while pending:
        try:
            listing = os.scandir(pending.pop())
        except PermissionError:
            continue  # An unreadable folder adds nothing.
        with listing:
            for entry in listing:
                count += 1
                if count > MAX_SKILL_FILES:
                    raise SkillTooLarge('skill has too many files to mirror')
                child = Path(entry.path)
                info = child.lstat()
                # Reject symlinks and name-surrogate reparse points (Windows NTFS junctions),
                # without blocking non-surrogate cloud placeholders (OneDrive/iCloud).
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0) & 0x20000000:
                    raise ValueError('nested skill symlink requires manual review')
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    if total > MAX_SKILL_BYTES:
                        raise SkillTooLarge('skill is too large to mirror')
                    files.append((child, info))
                if entry.is_dir(follow_symlinks=False):
                    pending.append(child)
    files.sort(key=lambda item: item[0])
    return files


def _signature(path, files):
    digest = hashlib.sha256()
    for p, info in files:
        digest.update(repr((p.relative_to(path).as_posix(), info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                            info.st_ino, info.st_dev)).encode())
    return digest.hexdigest()


def _digest(path, files):
    """The content hash, read in chunks; also whether every file stayed as it was listed."""
    digest, stable = hashlib.sha256(), True
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    for p, info in files:
        digest.update(p.relative_to(path).as_posix().encode());digest.update(b'\0')
        with open(os.open(p, flags), 'rb', buffering=0) as handle:
            opened = os.fstat(handle.fileno())
            # Swapped for another file or a pipe since the listing. Windows fills st_ino
            # differently for a path and a descriptor, so there only the kind is compared.
            if not stat.S_ISREG(opened.st_mode) or (os.name != 'nt' and not os.path.samestat(opened, info)):
                raise ValueError('skill changed while it was hashed')
            left = info.st_size + 1  # One byte past the listed size shows growth without reading it all.
            while left > 0 and (block := handle.read(min(_CHUNK, left))):
                digest.update(block);left -= len(block)
            if left <= 0:
                raise ValueError('skill changed while it was hashed')
            after = os.fstat(handle.fileno())
            if (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                stable = False
    return digest.hexdigest(), stable


def _racy(files, started, finished):
    """Whether a timestamp is too close to now to tell a same-tick change apart. A date far in the past
    or future changes on any later write. On POSIX the kernel's own change time counts as well."""
    low, high = started - _RACY_NS, finished + _RACY_NS
    return any(low <= info.st_mtime_ns <= high or os.name != 'nt' and low <= info.st_ctime_ns <= high
               for _, info in files)


def _key(path):
    """The cache key of a skill folder: its real path as bytes, so any folder name fits."""
    real = _real(path)
    try:
        return None if real is None else os.fsencode(real)
    except ValueError:
        return None


def _tree(path, vault, cache=None, fresh=False):
    if cache is not None:
        return cache.tree(path, vault, fresh)
    return _digest(path, _files(path, vault))[0]


class _TreeCache:
    """Skill hashes remembered by real folder and a stat signature of every file in it.

    `rows` maps a folder to (signature, hash, settled). A hash that is not settled yet (_racy) is
    reused in this sync only, so nothing is read twice while the write lock is held. The table is
    separate, so a release that only knows the skills table still uses the same database.
    """

    def __init__(self, db):
        self.db, self.rows, self.dirty, self.seen, self.fresh = db, {}, {}, set(), {}
        try:
            db.execute('CREATE TABLE IF NOT EXISTS skill_trees(path BLOB PRIMARY KEY, signature TEXT NOT NULL, hash TEXT NOT NULL)')
            self.rows = {key: (sig, value, True) for key, sig, value in
                         db.execute('SELECT path, signature, hash FROM skill_trees')}
        except sqlite3.Error:
            self.db = None

    def tree(self, path, vault, fresh=False):
        key = _key(path)
        if key is None:
            return _tree(path, vault)
        if not fresh and key in self.fresh and _inside(path, vault):
            if isinstance(self.fresh[key], SkillTooLarge):
                raise self.fresh[key]
            return self.fresh[key]  # Already walked in this pass.
        started = time.time_ns()
        try:
            files = _files(path, vault)
        except SkillTooLarge as exc:
            self.fresh[key] = exc
            raise
        signature = _signature(path, files)
        self.seen.add(key)
        # The concurrency recheck before a copy (fresh) trusts only a settled hash.
        known, value, settled = self.rows.get(key, (None, None, False))
        if signature != known or (fresh and not settled):
            value, stable = _digest(path, files)
            settled = stable and not _racy(files, started, time.time_ns())
            if stable:
                self.rows[key] = (signature, value, settled)
            else:
                self.rows.pop(key, None)
            if settled:
                self.dirty[key] = (signature, value)
            else:
                self.dirty.pop(key, None)
        self.fresh[key] = value
        return value

    def forget(self, path):
        key = _key(path)
        for known in (self.fresh, self.rows, self.dirty):
            known.pop(key, None)

    def save(self):
        if self.db is None:
            return
        with suppress(sqlite3.Error, ValueError):  # Only a cache. Still commit the skills table.
            self.db.executemany('INSERT OR REPLACE INTO skill_trees VALUES (?,?,?)',
                                [(key, *row) for key, row in self.dirty.items()])
            stale = [row for row in self.db.execute('SELECT path FROM skill_trees') if row[0] not in self.seen]
            self.db.executemany('DELETE FROM skill_trees WHERE path=?', stale)


SIDES = ('.agents', '.claude', '.kiro')
# Harnesses load every folder under a skills root that holds a SKILL.md, dot-named or
# not, so staging and reversible backups live in a sibling of the root (#157).
BACKUP_DIR = '.skill-backups'
PARKED = ('.v3-backup-', '.v3-skill-')


def _backup_root(skills_root, vault):
    """The backup folder beside a skills root, proven to be a real folder inside the vault. A link here
    would carry parked skills and staged copies out of the vault, so it is refused, never followed."""
    root = Path(skills_root).parent / BACKUP_DIR
    refused = ValueError('skill backup folder must be a plain folder inside the vault')
    # The skills root can link back into the vault while its parent sits outside.
    if not _inside(root.parent, vault):
        raise refused
    try:
        info = root.lstat()
    except FileNotFoundError:
        root.mkdir(exist_ok=True)
        info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_reparse_tag', 0) or not _inside(root, vault):
        raise refused
    # Backups pile up with every mirrored edit; keep them out of a versioned vault. Created only,
    # never through an existing name. A Windows text-mode descriptor would write CR CR LF, which
    # git no longer reads as `*`.
    ignore = root / '.gitignore'
    if not os.path.lexists(ignore):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        with suppress(OSError), os.fdopen(os.open(ignore, flags, 0o644), 'wb') as handle:
            handle.write(b'*\n')
    return root


def _relocate_parked(skills_root, vault):
    """Move backups and stale stages older releases left inside a skills root. Renamed, never deleted: a
    backup is the user's reversible original. Returns the moved names and the names left in place."""
    moved, refused = [], []
    try: entries = [p for p in skills_root.iterdir() if p.name.startswith(PARKED)]
    except OSError: return moved, refused
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        try:
            destination = _backup_root(skills_root, vault) / entry.name
            if destination.exists() or destination.is_symlink():
                continue
            rename_file(entry, destination)
            moved.append(entry.name)
        except ValueError:
            refused.append(entry.name)
        except OSError:
            continue
    return moved, refused


def _copy(source, target, expected, vault, source_root=None, cache=None, report=None):
    # Rechecked by a fresh walk: an edit since the first look must still stop the copy.
    if target.exists() and _tree(target, vault, cache, True) != expected:
        raise ValueError('skill changed concurrently')
    backup_root = _backup_root(target.parent, vault)
    stage = Path(tempfile.mkdtemp(prefix='.v3-skill-', dir=backup_root))
    try:
        shutil.copytree(source, stage, dirs_exist_ok=True)
        if _tree(stage, vault) != _tree(source, source_root or vault, None if source_root else cache, True):
            raise ValueError('source changed during copy')
        if target.exists():
            if target.is_symlink() or _tree(target, vault, cache, True) != expected:
                raise ValueError('skill changed concurrently')
            backup = backup_root / ('.v3-backup-' + target.name + '-' + uuid.uuid4().hex)
            rename_file(target, backup)  # Preserved reversible original, never discarded.
            try: rename_file(stage, target)
            except BaseException:
                rename_file(backup, target);raise
            if report is not None:
                # Only this copy's backup belongs to the caller, even if another agent also ran.
                report.setdefault('overwritten', []).append({
                    'skill': target.name, 'copy': target.relative_to(vault).as_posix(),
                    'source': str(source) if source_root else source.relative_to(vault).as_posix(),
                    'backup': backup.relative_to(vault).as_posix()})
        else: rename_file(stage, target)
    finally:
        if cache is not None:cache.forget(target)
        if stage.exists():shutil.rmtree(stage)


def _entry_identity(path):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    return entry.st_dev, entry.st_ino


def _reconcile_case_aliases(pairs, recorded):
    """Reconcile case aliases against their recorded baseline without following symlinks."""
    names = set().union(*(entries for _, entries in pairs)) if pairs else set()
    present = names.copy()
    disk_names = {}
    for root, entries in pairs:
        candidates = {}
        for name in sorted(recorded.keys() - entries):
            if (identity := _entry_identity(root / name)) is not None:
                candidates.setdefault(identity, name)
                present.add(name)
        if candidates:
            aliases = {}
            for name in entries - recorded.keys():
                if (identity := _entry_identity(root / name)) in candidates:
                    recorded_name = candidates[identity]
                    aliases[name] = recorded_name
                    disk_names[root, recorded_name] = name
            names = {aliases.get(name, name) for name in names}
    return sorted(names), present, disk_names


def _drop_dead_links(roots, names):
    """Unlink the mirrors sync wrote for a recorded skill whose folder is gone.

    Counted as a copy, such a link kept a skill deleted everywhere else in conflict and its name taken.
    It holds no content; a link of any other form, or one whose target cannot be looked up, stays."""
    for link in (root / name for root in roots[1:] for name in names):
        with suppress(OSError, ValueError):
            target = os.readlink(link).replace('\\', '/')
            if target in ['../../' + side + '/skills/' + link.name for side in SIDES]:
                try:
                    link.stat()
                except FileNotFoundError:
                    link.unlink()


def _versions(paths, vault, previous, cache):
    """(hash the skill should have, hash of each copy), or None for a folder this vault does not manage.

    A ValueError is a conflict that needs review. An external project skill is never traversed, copied or
    mirrored: matching links and one-sided links stay usable by their host."""
    present = [p.exists() or p.is_symlink() for p in paths]
    external = [p for p, here in zip(paths, present) if here and not _inside(p, vault)]
    if external:
        if len(external) == sum(present) and len({_real(p) for p in external}) == 1:
            return None
        raise ValueError('external skill collides with managed skill')
    if not previous and not any(p.is_dir() and (p / 'SKILL.md').is_file() for p in paths):
        # Licenses, helper folders and caches beside skills. A skill that lost its SKILL.md still has
        # a row and stays a conflict.
        return None
    hashes = [_tree(p, vault, cache) if here else None for p, here in zip(paths, present)]
    if previous and None in hashes[:2]:
        raise ValueError('one-sided removal requires review')  # Kiro is a derived mirror, recreated below.
    changed = {h for h in hashes if h and h != previous}
    if len(changed) > 1:
        raise ValueError('multiple skill versions changed')
    return next(iter(changed), previous), hashes


def _state_in_vault(state, vault):
    """By file identity too: another letter case or Unicode form of the vault folder is the vault."""
    try:
        from beyin_v3_managed import within
    except ImportError:  # an older beyin_v3_managed left beside this module by an interrupted update
        return state.is_relative_to(vault)
    return within(state, vault)


def sync_skills(vault, state, mode=None):
    return _sync_skills(vault, state, mode)


def _sync_skills(vault, state, mode, *, skill_import=None):
    vault=Path(vault).resolve();state=Path(state).resolve()
    if _state_in_vault(state,vault):raise ValueError('skill state must be outside vault')
    mode=mode or ('copy' if os.name=='nt' else 'symlink')
    if mode not in ('copy','symlink'):raise ValueError('invalid skill mode')
    db_path=state/'skills.sqlite3'
    if db_path.is_symlink():raise ValueError('skill state database must not be a symlink')
    state.mkdir(parents=True,exist_ok=True)
    roots = [vault / side / 'skills' for side in SIDES]
    for p in roots:
        if not _inside(p,vault):raise ValueError('skill root escapes vault')
        p.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(db_path,timeout=10)
    result={'synced':[],'conflicts':[],'unmanaged':[],'mode':mode}
    try:
        db.execute('CREATE TABLE IF NOT EXISTS skills(name TEXT PRIMARY KEY, hash TEXT NOT NULL)')
        # Read and hash before taking the write lock; under the lock every skill is only
        # walked again, so a concurrent worker never waits on a long read.
        cache=_TreeCache(db)
        for root in roots:
            try:entries=[p for p in root.iterdir() if not p.name.startswith('.')]
            except OSError:continue
            for entry in entries:
                try:cache.tree(entry,vault)
                except (ValueError,OSError):pass
        db.execute('BEGIN IMMEDIATE')
        cache.fresh.clear()
        existing = dict(db.execute('SELECT name, hash FROM skills'))
        _drop_dead_links(roots, existing)
        if skill_import is not None:
            source,name=skill_import
            for root,harness in zip(roots, SIDES):
                if _entry_identity(root/name) is not None:
                    suffix='' if harness=='.agents' else ' in '+harness
                    raise ValueError('skill name already exists'+suffix)
            _copy(source,roots[0]/name,None,vault,source_root=source,cache=cache,report=result)
            # Only an accepted import can replace the stale baseline (including case aliases on case-insensitive disks).
            imported = _entry_identity(roots[0] / name)
            stale = [
                old for old in existing
                if old == name or (imported is not None and _entry_identity(roots[0] / old) == imported)
            ]
            if stale:
                db.executemany('DELETE FROM skills WHERE name=?', [(old,) for old in stale])
                for old in stale:
                    existing.pop(old, None)
        # Under the lock, so two syncs never race for the same parked folder.
        relocated=[]
        for root in roots:
            moved,refused=_relocate_parked(root,vault)
            relocated+=moved;result['conflicts']+=refused
        if relocated:result['relocated_backups']=relocated
        root_names = [{p.name for p in root.iterdir() if not p.name.startswith('.')} for root in roots]
        names, present, disk_names = _reconcile_case_aliases(list(zip(roots, root_names)), existing)
        gone = sorted(existing.keys() - present)
        if gone:
            # Drop state only after a skill is gone from every root; one-sided removal stays a conflict.
            db.executemany('DELETE FROM skills WHERE name=?',[(n,) for n in gone])
        for name in names:
            paths=[root / disk_names.get((root, name), name) for root in roots]
            try:
                previous = existing.get(name)
                versions = _versions(paths, vault, previous, cache)
                if versions is None:
                    result['unmanaged'].append(name)
                    continue
                h, hashes = versions
                if not h:
                    raise ValueError('skill source missing')
                source=next(p for p,value in zip(paths,hashes) if value==h)
                # Claude can link to Kiro. Update real folders first, including on resume.
                targets = sorted(paths, key=Path.is_symlink) if previous and h != previous else paths
                for target in targets:
                    current=_tree(target,vault,cache) if target.exists() or target.is_symlink() else None
                    if current==h:continue
                    if current is None and mode=='symlink' and target!=paths[0]:
                        try:target.symlink_to(os.path.relpath(source,target.parent),target_is_directory=True)
                        except OSError:_copy(source,target,None,vault,cache=cache)
                    else:_copy(source,target,current,vault,cache=cache,report=result)
                if h!=previous:  # an unchanged row would cost every sync a commit and its disk flushes
                    db.execute('INSERT OR REPLACE INTO skills VALUES (?,?)', (name, h))
                result['synced'].append(name)
            except SkillTooLarge:
                result['unmanaged'].append(name);result.setdefault('too_large',[]).append(name)
            except (ValueError,OSError):result['conflicts'].append(name)
        cache.save()
        db.commit()
    finally:db.close()
    return result


def copies_behind(vault, state):
    """Names of skills the next mirroring pass would copy, without writing anything. What that pass
    would refuse (a conflict, a skill outside the vault or past the bounds) is left to its own report."""
    vault = Path(vault).resolve()
    db_path = Path(state).resolve() / 'skills.sqlite3'
    recorded, cache = {}, None
    db = None
    try:
        if db_path.is_file() and not db_path.is_symlink():
            db = sqlite3.connect(sqlite_uri(db_path), uri=True, timeout=1)
            recorded = dict(db.execute('SELECT name, hash FROM skills'))
            cache = _TreeCache(db)  # Remembered hashes only; save() is never called here.
        roots = [vault / side / 'skills' for side in SIDES]
        pairs = []
        for root in roots:
            with suppress(OSError):
                if _inside(root, vault):
                    entries = {p.name for p in root.iterdir() if not p.name.startswith('.')}
                    pairs.append((root, entries))
        names, _, disk_names = _reconcile_case_aliases(pairs, recorded)
        behind = []
        for name in names:
            paths = [root / disk_names.get((root, name), name) for root in roots]
            with suppress(ValueError, OSError):
                versions = _versions(paths, vault, recorded.get(name), cache)
                if versions and len(set(versions[1])) > 1:
                    behind.append(name)
        return behind
    finally:
        if db is not None:
            db.close()


def import_skill(vault, state, source, name=None, mode=None):
    """Copy only an explicitly selected skill; never scan global skill stores."""
    vault=Path(vault).resolve();state=Path(state).resolve();source=Path(source).expanduser().resolve()
    if _state_in_vault(state,vault):raise ValueError('skill state must be outside vault')
    name=name or source.name
    if not name or name.startswith('.') or '/' in name or '\\' in name:
        raise ValueError('invalid skill name')
    _tree(source,source)  # Reject all nested symlinks before importing assets.
    return _sync_skills(vault,state,mode,skill_import=(source,name))
