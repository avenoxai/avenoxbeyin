"""Shared vault skills; no third-party packages or global skill imports."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import uuid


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


def _skills_manifest(roots, vault):
    """Fast stat+inode fingerprint of all entries under the three skill roots, or None if unsafe/unsettled."""
    reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    now_ns = time.time_ns()
    primary_root = _real(roots[0])
    if primary_root is None:
        return None
    parts = []
    for root_idx, root in enumerate(roots):
        stack = [(str(root), '')]
        while stack:
            cur, prefix = stack.pop()
            try:
                with os.scandir(cur) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                return None
            for e in entries:
                if not prefix and e.name.startswith('.'):
                    if e.name.startswith(PARKED):
                        return None
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    return None
                is_symlink = stat.S_ISLNK(st.st_mode)
                if is_symlink:
                    # Default POSIX symlink mode places top-level symlinks in secondary roots
                    # (.claude/skills, .kiro/skills) pointing at a direct skill under .agents/skills.
                    # Fingerprint those by link target + resolved name; fall back on any other symlink.
                    if root_idx == 0 or prefix:
                        return None
                    try:
                        link_target = os.readlink(e.path)
                    except OSError:
                        return None
                    resolved = _real(e.path)
                    if resolved is None or resolved.parent != primary_root or not resolved.is_dir() or resolved.is_symlink():
                        return None
                    if max(st.st_mtime_ns, st.st_ctime_ns) >= now_ns - 2_000_000_000:
                        return None
                    parts.append(('L', root_idx, e.name, link_target, resolved.name))
                    continue
                if getattr(st, 'st_reparse_tag', 0) or (reparse and (getattr(st, 'st_file_attributes', 0) & reparse)):
                    return None
                if st.st_ino == 0 and os.name == 'nt':
                    try:
                        st = os.stat(e.path, follow_symlinks=False)
                    except OSError:
                        return None
                    if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_reparse_tag', 0) or (reparse and (getattr(st, 'st_file_attributes', 0) & reparse)):
                        return None
                if max(st.st_mtime_ns, st.st_ctime_ns) >= now_ns - 2_000_000_000:
                    return None
                rel = prefix + e.name
                if stat.S_ISDIR(st.st_mode):
                    parts.append(('D', root_idx, rel))
                    stack.append((e.path, rel + '/'))
                else:
                    parts.append(('F', root_idx, rel, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
    return hashlib.sha256(repr(parts).encode('utf-8')).hexdigest()


def _tree(path, vault):
    if not _inside(path, vault):
        raise ValueError('skill escapes vault')
    if not path.is_dir() or not (path / 'SKILL.md').is_file():
        raise ValueError('skill must contain SKILL.md')
    digest = hashlib.sha256()
    for p in sorted(path.rglob('*')):
        if p.is_symlink():
            raise ValueError('nested skill symlink requires manual review')
        if p.is_file():
            digest.update(p.relative_to(path).as_posix().encode());digest.update(b'\0');digest.update(p.read_bytes())
    return digest.hexdigest()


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
            entry.rename(destination)
            moved.append(entry.name)
        except ValueError:
            refused.append(entry.name)
        except OSError:
            continue
    return moved, refused


def _copy(source, target, expected, vault, source_root=None):
    if target.exists() and _tree(target, vault) != expected:
        raise ValueError('skill changed concurrently')
    backup_root = _backup_root(target.parent, vault)
    stage = Path(tempfile.mkdtemp(prefix='.v3-skill-', dir=backup_root))
    try:
        shutil.copytree(source, stage, dirs_exist_ok=True)
        if _tree(stage, vault) != _tree(source, source_root or vault):
            raise ValueError('source changed during copy')
        if target.exists():
            if target.is_symlink() or _tree(target, vault) != expected:
                raise ValueError('skill changed concurrently')
            backup = backup_root / ('.v3-backup-' + target.name + '-' + uuid.uuid4().hex)
            target.rename(backup)  # Preserved reversible original, never discarded.
            try: stage.rename(target)
            except BaseException:
                backup.rename(target);raise
        else: stage.rename(target)
    finally:
        if stage.exists():shutil.rmtree(stage)


def _entry_identity(path):
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return None
    return entry.st_dev, entry.st_ino


def sync_skills(vault, state, mode=None):
    return _sync_skills(vault, state, mode)


def _sync_skills(vault, state, mode, *, skill_import=None):
    vault=Path(vault).resolve();state=Path(state).resolve()
    if state.is_relative_to(vault):raise ValueError('skill state must be outside vault')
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
        manifest=None if skill_import is not None else _skills_manifest(roots,vault)
        if manifest is not None:
            try:
                row=db.execute("SELECT value FROM skills_meta WHERE key='manifest'").fetchone()
                if row and row[0]==manifest:
                    res_row=db.execute("SELECT value FROM skills_meta WHERE key='last_result'").fetchone()
                    if res_row:
                        cached=json.loads(res_row[0])
                        if cached.get('mode')==mode:
                            return cached
            except (sqlite3.OperationalError,ValueError):
                pass
        db.execute('CREATE TABLE IF NOT EXISTS skills(name TEXT PRIMARY KEY, hash TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS skills_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        if skill_import is not None:
            source,name=skill_import
            for root,harness in zip(roots,('.agents','.claude','.kiro')):
                if _entry_identity(root/name) is not None:
                    suffix='' if harness=='.agents' else ' in '+harness
                    raise ValueError('skill name already exists'+suffix)
            _copy(source,roots[0]/name,None,vault,source_root=source)
            # Only an accepted import can replace the stale baseline.
            db.execute('DELETE FROM skills WHERE name=?',(name,))
        # Under the lock, so two syncs never race for the same parked folder.
        relocated=[]
        for root in roots:
            moved,refused=_relocate_parked(root,vault)
            relocated+=moved;result['conflicts']+=refused
        if relocated:result['relocated_backups']=relocated
        mutated=bool(skill_import is not None or relocated)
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
            mutated=True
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
                hashes=[_tree(p,vault) if exists else None for p,exists in zip(paths,present)]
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
                for target in paths:
                    current=_tree(target,vault) if target.exists() or target.is_symlink() else None
                    if current==h:continue
                    mutated=True
                    if current is None and mode=='symlink' and target!=paths[0]:
                        try:target.symlink_to(os.path.relpath(source,target.parent),target_is_directory=True)
                        except OSError:_copy(source,target,None,vault)
                    else:_copy(source,target,current,vault)
                if h:
                    if existing.get(name)!=h:
                        db.execute('INSERT OR REPLACE INTO skills VALUES (?,?)',(name,h))
                        existing[name]=h
                        mutated=True
                    result['synced'].append(name)
            except (ValueError,OSError):result['conflicts'].append(name)
        if manifest is not None and not mutated and not result['conflicts'] and not result.get('relocated_backups'):
            db.execute("INSERT OR REPLACE INTO skills_meta VALUES ('manifest',?)",(manifest,))
            db.execute("INSERT OR REPLACE INTO skills_meta VALUES ('last_result',?)",(json.dumps(result),))
        else:
            db.execute("DELETE FROM skills_meta WHERE key='manifest'")
        db.commit()
    finally:db.close()
    return result


def import_skill(vault, state, source, name=None, mode=None):
    """Copy only an explicitly selected skill; never scan global skill stores."""
    vault=Path(vault).resolve();state=Path(state).resolve();source=Path(source).expanduser().resolve()
    if state.is_relative_to(vault):raise ValueError('skill state must be outside vault')
    name=name or source.name
    if not name or name.startswith('.') or '/' in name or '\\' in name or name in ('.','..'):
        raise ValueError('invalid skill name')
    _tree(source,source)  # Reject all nested symlinks before importing assets.
    return _sync_skills(vault,state,mode,skill_import=(source,name))
