"""Shared vault skills; no third-party packages or global skill imports."""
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
    from beyin_v3_files import rename_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from os import rename as rename_file


def _real(path):
    """Where path really leads, or None when that cannot be proven.

    Vault content decides the links here. Every existing component is looked up (strict),
    so a lookup the OS refuses (a name past the path limit, a loop, a link chain too long
    for Python 3.11's recursion) fails closed instead of being joined as a plain name,
    which can read as inside the vault while the OS follows the link out of it. Only a
    missing component, which nothing can be reached through, is judged by its name.
    """
    try:
        return Path(os.path.realpath(path, strict=True))
    except FileNotFoundError:
        pass
    except (OSError, RuntimeError):
        return None
    try:
        return Path(os.path.realpath(path))
    except (OSError, RuntimeError):
        return None


def _inside(path, vault):
    real = _real(path)
    return real is not None and real.is_relative_to(vault)


# Mirroring compares skills by content on every hook event. Vault content decides what a
# skill folder holds, so the walk and the read are bounded: a skill past these limits is
# left as it is and reported, never read or copied.
MAX_SKILL_BYTES = 512 * 1024 * 1024
MAX_SKILL_FILES = 20000
_CHUNK = 1 << 20
# A file whose timestamps lie within this window of now can change again in the same tick
# of a coarse file system clock and still look unchanged, so its hash is not remembered yet.
_RACY_NS = 2 * 10**9


class SkillTooLarge(ValueError):
    """A skill over the mirroring bounds."""


def _entries(path):
    """Every entry below path, links not followed, yielded while each folder is still being
    listed: a folder with a huge number of names stops at the bound instead of being listed whole."""
    pending = [path]
    while pending:
        try:
            listing = os.scandir(pending.pop())
        except PermissionError:
            continue  # As rglob did: an unreadable folder adds nothing.
        with listing:
            for entry in listing:
                child = Path(entry.path)
                yield child
                if entry.is_dir(follow_symlinks=False):
                    pending.append(child)


def _files(path, vault):
    """Regular files of a skill in hash order with their lstat, within the bounds."""
    if not _inside(path, vault):
        raise ValueError('skill escapes vault')
    if not path.is_dir() or not (path / 'SKILL.md').is_file():
        raise ValueError('skill must contain SKILL.md')
    files, total = [], 0
    for count, p in enumerate(_entries(path), 1):
        if count > MAX_SKILL_FILES:
            raise SkillTooLarge('skill has too many files to mirror')
        info = p.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('nested skill symlink requires manual review')
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
            if total > MAX_SKILL_BYTES:
                raise SkillTooLarge('skill is too large to mirror')
            files.append((p, info))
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
            if not stat.S_ISREG(opened.st_mode) or (os.name != 'nt' and (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)):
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
    """Whether a timestamp is too close to now to tell a same-tick change apart.

    Only a window around now counts: a date far in the past or the future (archives, copies
    that keep dates, a device with a fast clock) changes to the current time on any later
    write. On POSIX the change time, which only the kernel sets, is checked as well.
    """
    low, high = started - _RACY_NS, finished + _RACY_NS
    for _, info in files:
        stamps = (info.st_mtime_ns,) if os.name == 'nt' else (info.st_mtime_ns, info.st_ctime_ns)
        if any(low <= value <= high for value in stamps):
            return True
    return False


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

    An unchanged skill costs a stat walk instead of a full read. The rows live in their own
    table, so a release that only knows the skills table still uses the same database.
    """

    def __init__(self, db):
        self.db, self.rows, self.dirty, self.seen, self.fresh, self.walked = db, {}, {}, set(), {}, {}
        try:
            db.execute('CREATE TABLE IF NOT EXISTS skill_trees(path BLOB PRIMARY KEY, signature TEXT NOT NULL, hash TEXT NOT NULL)')
            self.rows = {key: (signature, value) for key, signature, value in
                         db.execute('SELECT path, signature, hash FROM skill_trees')}
        except sqlite3.Error:
            self.db = None

    def begin(self):
        """The write lock is taken: walk every skill again, but keep what was read before it."""
        self.fresh.clear()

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
        # A hash read earlier in this sync is reused while the walk finds every file as it
        # was, so nothing is read under the write lock unless it changed in between. The
        # concurrency rechecks before a copy (fresh) trust only settled, remembered hashes.
        for known in (self.rows.get(key), None if fresh else self.walked.get(key)):
            if known and known[0] == signature:
                value = known[1]
                break
        else:
            value, stable = _digest(path, files)
            if stable:
                self.walked[key] = (signature, value)
            else:
                self.walked.pop(key, None)
            if stable and not _racy(files, started, time.time_ns()):
                self.rows[key] = self.dirty[key] = (signature, value)
            else:
                self.rows.pop(key, None)
        self.fresh[key] = value
        return value

    def forget(self, path):
        key = _key(path)
        for known in (self.fresh, self.rows, self.dirty, self.walked):
            known.pop(key, None)

    def save(self):
        if self.db is None:
            return
        try:
            self.db.executemany('INSERT OR REPLACE INTO skill_trees VALUES (?,?,?)',
                                [(key, *row) for key, row in self.dirty.items() if key in self.rows])
            stale = [row for row in self.db.execute('SELECT path FROM skill_trees') if row[0] not in self.seen]
            self.db.executemany('DELETE FROM skill_trees WHERE path=?', stale)
        except (sqlite3.Error, ValueError):
            pass  # Only a cache: the skills table is committed either way.


# Harnesses load every folder under a skills root that holds a SKILL.md, dot-named or
# not, so staging and reversible backups live in a sibling of the root (#157).
BACKUP_DIR = '.skill-backups'
PARKED = ('.v3-backup-', '.v3-skill-')


def _plain_dir(path):
    """A real folder, not a symlink or junction (Python 3.11 has no Path.is_junction())."""
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and not getattr(info, 'st_reparse_tag', 0)


def _backup_root(skills_root, vault):
    """The backup folder beside a skills root, proven to be a real folder inside the vault.

    It sits in vault content, which a shared or synced vault can shape. A link here would
    carry parked skills and staged copies out of the vault, so it is refused, never followed.
    """
    root = Path(skills_root).parent / BACKUP_DIR
    refused = ValueError('skill backup folder must be a plain folder inside the vault')
    # The skills root can link back into the vault while its parent sits outside;
    # nothing, not even an empty folder, is created there.
    if not _inside(root.parent, vault):
        raise refused
    try:
        root.lstat()
    except FileNotFoundError:
        root.mkdir(exist_ok=True)
    if not _plain_dir(root) or not _inside(root, vault):
        raise refused
    # Backups pile up with every mirrored edit; keep them out of a versioned vault.
    # Created only, never through an existing name: a planted link stays unwritten.
    # Bytes through a binary descriptor: a Windows text-mode one would turn the line
    # ending into CR CR LF, which git no longer reads as `*`.
    ignore = root / '.gitignore'
    if not os.path.lexists(ignore):
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        try:
            with os.fdopen(os.open(ignore, flags, 0o644), 'wb') as handle:
                handle.write(b'*\n')
        except OSError:
            pass
    return root


def _relocate_parked(skills_root, vault):
    """Move backups and stale stages older releases left inside a skills root.

    Renamed, never deleted: a backup is the user's reversible original. Returns the moved
    names and the names left in place because the backup folder is not safe to use.
    """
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


def _dead(link):
    try:
        link.stat()
    except FileNotFoundError:
        return True
    return False


def _drop_dead_links(roots, names):
    """Unlink the mirrors sync wrote for a recorded skill whose folder is gone.

    Counted as a copy, such a link kept a skill deleted everywhere else in conflict and its name taken.
    It holds no content; a link of any other form, or one whose target cannot be looked up, stays."""
    for link in (root / name for root in roots[1:] for name in names):
        try:
            target = os.readlink(link).replace('\\', '/')
            if target in ['../../' + side + '/skills/' + link.name for side in ('.agents', '.claude', '.kiro')] and _dead(link):
                link.unlink()
        except (OSError, ValueError):
            continue  # most often there is no link here


def _state_in_vault(state, vault):
    """By file identity too: another letter case or Unicode form of the vault folder is the vault."""
    try:
        from beyin_v3_managed import within
    except ImportError:  # an older beyin_v3_managed left beside this module by an interrupted update
        return state.is_relative_to(vault)
    return within(state, vault)


def _replaceable(roots, name, vault):
    """The hash the installed copies of one outside skill share. Refuses anything a replacement would guess about."""
    from beyin_v3_parts import SKILLS
    if name.casefold() in SKILLS:
        raise ValueError("Bu skill Beyin'in parçası; onu beyin.py update günceller.")
    # A plan sees missing roots before sync creates them. Kiro is a derived copy.
    listed=[{p.name for p in root.iterdir()} if root.exists() else set() for root in roots]
    if not any(name in names for names in listed):
        near=sorted(n for n in set().union(*listed) if n.casefold()==name.casefold())
        raise ValueError('Bu adla kurulu bir skill yok. '+('Kurulu olanın adı '+near[0]+'; onu --name ile yazın.' if near
                         else 'İlk kurulum için --replace yazmayın.'))
    # Sync also opens a Kiro copy spelled differently on a case-insensitive disk.
    found=[root/name for root in roots[:2]]
    kiro=roots[2]/name
    if _entry_identity(kiro) is not None:found.append(kiro)
    if (any(name not in names for names in listed[:2]) or not all(_inside(p,vault) for p in found)
            or len(hashes:={_tree(p,vault) for p in found})!=1):
        raise ValueError('Kurulu kopyalar eksik ya da birbirinden farklı; hiçbir şey değişmedi. Önce beyin.py skill-sync '
                         "çalıştırın. O da çakışma bildirirse skill'in .agents, .claude ve .kiro altındaki klasörlerini "
                         'kasanın dışına taşıyın, sonra --replace yazmadan kurun.')
    return hashes.pop()


def check_replace(vault, name):
    """Raise what `skill-import --replace` would refuse about the installed skill. Reads only."""
    vault=Path(vault).resolve()
    _replaceable([vault/side/'skills' for side in ('.agents','.claude','.kiro')],name,vault)


def sync_skills(vault, state, mode=None):
    return _sync_skills(vault, state, mode)


def _sync_skills(vault, state, mode, *, skill_import=None, replace=False):
    vault=Path(vault).resolve();state=Path(state).resolve()
    if _state_in_vault(state,vault):raise ValueError('skill state must be outside vault')
    mode=mode or ('copy' if os.name=='nt' else 'symlink')
    if mode not in ('copy','symlink'):raise ValueError('invalid skill mode')
    db_path=state/'skills.sqlite3'
    if db_path.is_symlink():raise ValueError('skill state database must not be a symlink')
    state.mkdir(parents=True,exist_ok=True)
    roots=(vault/'.agents/skills',vault/'.claude/skills',vault/'.kiro/skills')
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
        cache.begin()
        _drop_dead_links(roots,[name for name, in db.execute('SELECT name FROM skills')])
        if skill_import is not None:
            source,name=skill_import
            current=_replaceable(roots,name,vault) if replace else None
            for root,harness in zip(roots,('.agents','.claude','.kiro')):
                if not replace and _entry_identity(root/name) is not None:
                    suffix='' if harness=='.agents' else ' in '+harness
                    taken=ValueError('skill name already exists'+suffix)
                    taken.beyin_hint='Bu adla bir skill kurulu. Bu klasörle güncellemek için komutun sonuna --replace ekleyin; eski hali saklanır.'
                    raise taken
            if current is None or current!=_tree(source,source):
                _copy(source,roots[0]/name,current,vault,source_root=source,cache=cache,report=result)
            # Only an accepted import can replace the stale baseline.
            db.execute('DELETE FROM skills WHERE name=?',(name,))
            if replace:  # the other copies still hold this version, so the pass below brings them along
                db.execute('INSERT INTO skills VALUES (?,?)',(name,current))
        # Under the lock, so two syncs never race for the same parked folder.
        relocated=[]
        for root in roots:
            moved,refused=_relocate_parked(root,vault)
            relocated+=moved;result['conflicts']+=refused
        if relocated:result['relocated_backups']=relocated
        existing=dict(db.execute('SELECT name, hash FROM skills').fetchall())
        root_names = [{p.name for p in root.iterdir() if not p.name.startswith('.')} for root in roots]
        names = set().union(*root_names)
        present = names.copy()
        aliases = {}
        disk_names = {}
        # Reconcile case aliases against their recorded baseline without following symlinks.
        for root, entries in zip(roots, root_names):
            candidates = {}
            for name in sorted(existing.keys() - entries):
                if (identity := _entry_identity(root / name)) is not None:
                    candidates.setdefault(identity, name)
                    present.add(name)
            if candidates:
                for name in entries - existing.keys():
                    if (identity := _entry_identity(root / name)) in candidates:
                        recorded_name = candidates[identity]
                        aliases[name] = recorded_name
                        disk_names[root, recorded_name] = name
        names = sorted({aliases.get(name, name) for name in names})
        gone = sorted(existing.keys() - present)
        if gone:
            # Drop state only after a skill is gone from every root; one-sided removal stays a conflict.
            db.executemany('DELETE FROM skills WHERE name=?',[(n,) for n in gone])
        for name in names:
            paths=[root / disk_names.get((root, name), name) for root in roots]
            try:
                present=[p.exists() or p.is_symlink() for p in paths]
                external=[exists and not _inside(p,vault) for p,exists in zip(paths,present)]
                if any(external):
                    # External project skills are intentionally outside this
                    # vault's ownership. Never traverse, copy, or mirror them.
                    # Matching links and one-sided links remain usable by
                    # their host without wedging the V3 source queue.
                    if (not any(exists and not outside for exists,outside in zip(present,external)) and
                            len({_real(p) for p,outside in zip(paths,external) if outside}) == 1):
                        result['unmanaged'].append(name)
                        continue
                    raise ValueError('external skill collides with managed skill')
                previous=existing.get(name)
                if not previous and not any((p.is_dir() and (p/'SKILL.md').is_file()) for p in paths):
                    # Licenses, shared helper folders and caches live beside skills.
                    # Never owned, so never a conflict; a skill that LOST its
                    # SKILL.md still has a row and stays a conflict below.
                    result['unmanaged'].append(name)
                    continue
                hashes=[_tree(p,vault,cache) if exists else None for p,exists in zip(paths,present)]
                if previous and any(h is None for h in hashes[:2]):
                    raise ValueError('one-sided removal requires review')
                # Kiro is a derived mirror. Recreate a missing copy from a reviewed
                # shared source, including after rollback from a Kiro-aware release.
                changed={h for h in hashes if h and h!=previous}
                if len(changed)>1:
                    raise ValueError('multiple skill versions changed')
                h=next(iter(changed), previous)
                if not h:
                    raise ValueError('skill source missing')
                source=next(p for p,value in zip(paths,hashes) if value==h)
                # Claude can link to Kiro. Update real folders first, including on resume.
                targets = sorted(paths, key=Path.is_symlink) if previous and changed else paths
                for target in targets:
                    current=_tree(target,vault,cache) if target.exists() or target.is_symlink() else None
                    if current==h:continue
                    if current is None and mode=='symlink' and target!=paths[0]:
                        try:target.symlink_to(os.path.relpath(source,target.parent),target_is_directory=True)
                        except OSError:_copy(source,target,None,vault,cache=cache)
                    else:_copy(source,target,current,vault,cache=cache,report=result)
                if h!=previous:  # an unchanged row would cost every sync a commit and its disk flushes
                    db.execute('INSERT OR REPLACE INTO skills VALUES (?,?)',(name,h));existing[name]=h
                result['synced'].append(name)
            except SkillTooLarge:
                # Left as it is, never read whole or copied; the reason stays visible.
                result['unmanaged'].append(name);result.setdefault('too_large',[]).append(name)
            except (ValueError,OSError):result['conflicts'].append(name)
        cache.save()
        db.commit()
    finally:db.close()
    return result


def copies_behind(vault, state):
    """Names of skills the next mirroring pass would copy, without writing anything.

    One edited side, or a skill that is new in one root, is waiting for that pass. Everything
    the pass itself would refuse (a conflict, a skill outside the vault, one past the bounds)
    is left to its own report.
    """
    vault = Path(vault).resolve()
    db_path = Path(state).resolve() / 'skills.sqlite3'
    recorded, cache = {}, None
    db = None
    try:
        if db_path.is_file() and not db_path.is_symlink():
            db = sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True, timeout=1)
            recorded = dict(db.execute('SELECT name, hash FROM skills'))
            cache = _TreeCache(db)  # Remembered hashes only; save() is never called here.
        roots = [vault / side / 'skills' for side in ('.agents', '.claude', '.kiro')]
        names = set()
        for root in roots:
            try:
                if _inside(root, vault):
                    names.update(p.name for p in root.iterdir() if not p.name.startswith('.'))
            except OSError:
                continue
        behind = []
        for name in sorted(names):
            paths = [root / name for root in roots]
            try:
                present = [p.exists() or p.is_symlink() for p in paths]
                if any(here and not _inside(p, vault) for p, here in zip(paths, present)):
                    continue
                previous = recorded.get(name)
                if not previous and not any((p / 'SKILL.md').is_file() for p in paths):
                    continue
                hashes = [_tree(p, vault, cache) if here else None for p, here in zip(paths, present)]
            except (ValueError, OSError):
                continue
            if previous and None in hashes[:2]:
                continue  # A one-sided removal needs review.
            changed = {value for value in hashes if value and value != previous}
            if len(changed) <= 1 and len(set(hashes)) > 1:
                behind.append(name)
        return behind
    finally:
        if db is not None:
            db.close()


def import_skill(vault, state, source, name=None, mode=None, replace=False):
    """Copy only an explicitly selected skill; never scan global skill stores.

    replace: put it in the place of the installed skill of that name. Each old copy stays in .skill-backups."""
    vault=Path(vault).resolve();state=Path(state).resolve();source=Path(source).expanduser().resolve()
    if _state_in_vault(state,vault):raise ValueError('skill state must be outside vault')
    name=name or source.name
    if not name or name.startswith('.') or '/' in name or '\\' in name or name in ('.','..'):
        raise ValueError('invalid skill name')
    _tree(source,source)  # Reject all nested symlinks before importing assets.
    return _sync_skills(vault,state,mode,skill_import=(source,name),replace=replace)
