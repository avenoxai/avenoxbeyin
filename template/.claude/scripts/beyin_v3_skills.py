"""Shared vault skills; no third-party packages or global skill imports."""
from datetime import datetime, timezone
from pathlib import Path
import contextlib
import errno
import functools
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import unicodedata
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


def _copy(source, target, expected, vault, source_root=None, before_rename=None):
    """Copy source over target through a stage beside the root. before_rename(stage), for a new target
    only, runs once the stage is complete and returns an undo for a rename that then fails."""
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
        else:
            undo = before_rename(stage) if before_rename else None
            try: stage.rename(target)
            except BaseException:
                if undo: undo()
                raise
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
        db.execute('CREATE TABLE IF NOT EXISTS skills(name TEXT PRIMARY KEY, hash TEXT NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        if skill_import is not None:
            source,name,before_rename=skill_import
            for root,harness in zip(roots,('.agents','.claude','.kiro')):
                if _entry_identity(root/name) is not None:
                    suffix='' if harness=='.agents' else ' in '+harness
                    raise ValueError('skill name already exists'+suffix)
            _copy(source,roots[0]/name,None,vault,source_root=source,before_rename=before_rename)
            # Only an accepted import can replace the stale baseline.
            db.execute('DELETE FROM skills WHERE name=?',(name,))
        # Under the lock, so two syncs never race for the same parked folder.
        relocated=[]
        for root in roots:
            moved,refused=_relocate_parked(root,vault)
            relocated+=moved;result['conflicts']+=refused
        if relocated:result['relocated_backups']=relocated
        existing=dict(db.execute('SELECT name, hash FROM skills').fetchall())
        root_names = [{p.name for p in root.iterdir() if not p.name.startswith('.')} for root in roots]
        off = _off_keys(vault)
        if off:
            # skill-off: such a name is not the mirror's, wherever a copy of it turns up (a second machine,
            # a fresh state folder, a hand copy). Never spread, never a baseline, never a conflict.
            record_key = _imports().record_key
            skipped = sorted({n for entries in root_names for n in entries if record_key(n) in off})
            root_names = [entries - set(skipped) for entries in root_names]
            stale = [n for n in existing if record_key(n) in off]
            for n in stale:
                existing.pop(n)
            if stale:
                db.executemany('DELETE FROM skills WHERE name=?', [(n,) for n in stale])
            if skipped:
                result['off'] = skipped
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
                    if current is None and mode=='symlink' and target!=paths[0]:
                        try:target.symlink_to(os.path.relpath(source,target.parent),target_is_directory=True)
                        except OSError:_copy(source,target,None,vault)
                    else:_copy(source,target,current,vault)
                if h:
                    db.execute('INSERT OR REPLACE INTO skills VALUES (?,?)',(name,h));existing[name]=h;result['synced'].append(name)
            except (ValueError,OSError):result['conflicts'].append(name)
        db.commit()
    finally:db.close()
    return result


def _off_keys(vault):
    """Record keys of skills switched off. With no record nothing is read but one lstat; a record this
    version cannot read skips nothing, so the mirror runs as it did before skill-off existed."""
    if not os.path.lexists(vault / '.beyin-imports.json'):
        return frozenset()
    imports = _imports()
    try:
        data = imports.read_record(vault)
    except (OSError, RuntimeError, ValueError):
        return frozenset()
    # The record is synced vault content: only an entry that looks like a real import (a digest and a file
    # list) for a name Beyin does not install can take a name out of the mirror.
    return frozenset(key for key, entry in ((data or {}).get('imports') or {}).items()
                     if isinstance(entry, dict) and entry.get('state') == 'off' and not _beyin_skill(key)
                     and imports._digest_text(entry.get('tree_sha256')) and isinstance(entry.get('files'), list))


def _write_atomic(path, data):
    fd, temporary = tempfile.mkstemp(prefix='.beyin-imports-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try: os.unlink(temporary)
        except OSError: pass
        raise


def _record(vault, imports, key, entry, fits):
    """Add one import to the record, atomically; return an undo that puts the previous bytes back."""
    path = vault / imports.RECORD
    data, previous = imports.load_record(vault)  # again, under the skill lock: a damaged record stops here
    if imports.switched_off(data, fits[0]):
        raise ValueError(OFF_REFUSED)
    if imports.parked_copy(vault, fits[0]):
        raise ValueError(PARKED_REFUSED)
    if not imports.record_fits(data, *fits):
        raise ValueError('the import record ' + imports.RECORD + ' would grow past ' + imports._size_text() +
                         ' with this import; nothing was imported')
    data = data if data is not None else {'version': imports.RECORD_VERSION, 'names_are_untrusted': True, 'imports': {}}
    data['imports'][key] = entry  # a new import of a name whose skill is gone replaces its old entry
    _write_atomic(path, imports.record_bytes(data))

    def undo():
        try:
            if previous is None: path.unlink()
            else: _write_atomic(path, previous)
        except OSError as exc:
            raise ValueError('skill import failed after ' + imports.RECORD + ' was written, and restoring it '
                             'failed too; remove the entry for this skill by hand') from exc
    return undo


OFF_REFUSED = ('this skill is switched off (skill-off); run skill-on or skill-remove before importing it again; '
               'nothing was written')


PARKED_REFUSED = ('a copy of this skill is parked by skill-off in a .skill-backups folder; finish with skill-off, '
                  'or run skill-on or skill-remove, before importing it again; nothing was written')


def _imports():
    directory = str(Path(__file__).resolve().parent)
    if directory not in sys.path:  # loaded by file path: keep the adjacent modules importable
        sys.path.insert(0, directory)
    import beyin_v3_imports
    return beyin_v3_imports


def import_skill(vault, state, source, name=None, mode=None, *, expect_sha256=None, origin=None, allow_large=False):
    """Copy only an explicitly selected skill; never scan global skill stores (docs/v3/DIS-PARCALAR.md).

    Before anything is written: the pin (expect_sha256, the review's tree_sha256), the size bounds
    (lifted by allow_large) and a readable import record. The bytes copied into the vault are scanned
    again before they take the skill's place: what the record keeps, and what the pin is held to, is
    what was written, so a folder changed after the first check is refused there. The record is
    written before that rename and put back if the rename fails."""
    vault=Path(vault).resolve();state=Path(state).resolve();source=Path(source).expanduser().resolve()
    if state.is_relative_to(vault):raise ValueError('skill state must be outside vault')
    name=name or source.name
    if not name or name.startswith('.') or '/' in name or '\\' in name or name in ('.','..'):
        raise ValueError('invalid skill name')
    imports = _imports()
    expected = None if expect_sha256 is None else imports.parse_digest(expect_sha256)
    if origin is not None:
        if not isinstance(origin, str) or not origin.strip():
            raise ValueError('--origin must be nonempty text')
        from beyin_v3_secrets import secret_field
        if secret_field(origin, state, '--origin'):
            raise ValueError('--origin holds what looks like a secret; nothing was written')
        origin = imports._escape(origin)[0]
    record_now = imports.read_record(vault)  # a damaged or newer record is never overwritten
    if imports.switched_off(record_now, name):
        raise ValueError(OFF_REFUSED)
    if imports.parked_copy(vault, name):
        raise ValueError(PARKED_REFUSED)
    bounded = not allow_large
    scanned = imports.scan(source, bounded)
    if scanned['large'] and bounded:
        raise ValueError('skill folder is past the review bounds (2000 entries, 64 MiB, depth 24); '
                         'review it and pass --allow-large to import it; nothing was written')
    if expected is not None and scanned['digest'] != expected:
        raise ValueError('skill folder does not match --expect-sha256; nothing was written')
    if not imports.record_fits(record_now, name, source.name, scanned):
        raise ValueError('the import record ' + imports.RECORD + ' would grow past ' + imports._size_text() +
                         ' with this import; nothing was written')
    _tree(source,source)  # Reject all nested symlinks before importing assets.
    done = {}

    def record(stage):
        copied = imports.scan(stage, bounded)  # the bytes now in the vault, not the source
        if copied['digest'] is None or (copied['large'] and bounded) or (
                expected is not None and copied['digest'] != expected):
            raise ValueError('skill folder changed during import' +
                             (' and no longer matches --expect-sha256' if expected is not None else '') +
                             '; nothing was imported')
        when = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        entry = imports.record_entry(name, source.name, copied, origin, expected is not None, when)
        undo = _record(vault, imports, imports.record_key(name), entry, (name, source.name, copied))
        done.update(name=entry['name'], tree_sha256=entry['tree_sha256'], pinned=entry['pinned'],
                    record=imports.RECORD)
        return undo

    result = _sync_skills(vault,state,mode,skill_import=(source,name,record))
    result['imported'] = done
    return result


# skill-remove --apply (docs/v3/DIS-PARCALAR.md, "Listeleme ve kaldırma").
REMOVED = '.v3-removed-'  # a removed skill's folder in its root's backup folder, with what was kept
# Step (e) walks to each file by descriptors where the platform can (POSIX): every folder is opened
# without following a link and the file is unlinked from the very folder whose entry was checked. Windows
# has no dir_fd; there the walk goes by path, checked step by step (a known limit, DIS-PARCALAR.md).
_DIR_FD = (hasattr(os, 'O_DIRECTORY') and hasattr(os, 'O_NOFOLLOW') and os.scandir in os.supports_fd
           and all(call in os.supports_dir_fd for call in (os.open, os.stat, os.unlink, os.rmdir)))
_DIR_FLAGS = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)


def _root_state(vault, root, name, own_is_folder):
    """One skill root's entry for name: missing, a plain folder, a link to the vault's own copy, or what
    the removal refuses. Nothing is followed but a link's target, which is only compared."""
    base = vault / root
    folder = base / 'skills' / name
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return 'missing'
    except (OSError, RuntimeError, ValueError):
        return 'unreadable'
    try:  # never through a link: the root and the folder that carries it are the vault's own
        if not all(_plain_dir(step) and _inside(step, vault) for step in (base, base / 'skills')):
            return 'root_not_plain'
    except (OSError, RuntimeError, ValueError):
        return 'root_not_plain'
    try:  # a file system that folds case or Unicode form finds another name: only this exact one counts
        if name not in os.listdir(base / 'skills'):
            return 'name_differs'
    except OSError:
        return 'unreadable'
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
        target = _real(folder) if stat.S_ISLNK(info.st_mode) else None
        if target is not None and own_is_folder and target == vault / '.agents/skills' / name:
            return 'link'
        return 'link_other' if target is not None and target.is_relative_to(vault) and os.path.isdir(target) else 'link_outside'
    if not stat.S_ISDIR(info.st_mode):
        return 'not_folder'
    try:
        with os.scandir(folder):
            pass
    except OSError:
        return 'unreadable'
    return 'folder'


def _beyin_skill(name):
    """Whether name is one of the skills Beyin installs, by case and Unicode form too."""
    from beyin_v3_parts import SKILLS
    folded = unicodedata.normalize('NFC', name).casefold()
    return any(folded == unicodedata.normalize('NFC', skill).casefold() for skill in SKILLS)


def _entry_for(vault, name, does):
    """The name gates of skill-remove, skill-off and skill-on: (imports, vault, key, entry, shown name).
    ValueError, writing nothing, for an invalid name, a skill Beyin installs (by case and Unicode form too),
    a name the record does not hold (a user's own skill) and a record this version cannot read."""
    imports = _imports()
    if not isinstance(name, str) or not imports._valid_name(name) or (
            len(name) if os.name == 'nt' else len(name.encode('utf-8', 'surrogateescape'))) > imports.MAX_NAME_BYTES:
        raise ValueError('invalid skill name; nothing was written')
    if _beyin_skill(name):
        raise ValueError('Beyin installs this skill; ' + does + ' only imported skills; nothing was written')
    vault = Path(vault).resolve()
    key = imports.record_key(name)
    entry = ((imports.read_record(vault) or {}).get('imports') or {}).get(key)
    if not isinstance(entry, dict):
        raise ValueError('no imported skill by this name in ' + imports.RECORD + '; ' + does + ' only imported '
                         'skills; nothing was written')
    return imports, vault, key, entry, imports._escape(name)[0]


def _backups_plain(vault, root):
    """The rule of _backup_root for vault/root/.skill-backups, asked without creating anything."""
    backups = vault / root / BACKUP_DIR
    try:
        return not os.path.lexists(backups) or (_plain_dir(backups) and _inside(backups, vault))
    except (OSError, RuntimeError, ValueError):
        return False


def _park_path(vault, root, name):
    return vault / root / BACKUP_DIR / (_imports().PARK + _imports().name_label(name))


def _park_state(vault, root, name):
    """Where skill-off parks name beside root: missing, a plain folder, or what skill-on refuses."""
    park = _park_path(vault, root, name)
    try:
        info = park.lstat()
    except FileNotFoundError:
        return 'missing'
    except (OSError, RuntimeError, ValueError):
        return 'unreadable'
    if not _backups_plain(vault, root) or not _inside(vault / root, vault):
        return 'backup_folder'
    try:
        if park.name not in os.listdir(park.parent):
            return 'name_differs'
    except OSError:
        return 'unreadable'
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0) or not stat.S_ISDIR(info.st_mode):
        return 'park_not_plain'
    try:
        with os.scandir(park):
            pass
    except OSError:
        return 'unreadable'
    return 'folder'


def removal_plan(vault, name):
    """The plan of `skill-remove --name <name>`; reads only, writes nothing anywhere.

    ValueError when name is no outside skill this vault records (an invalid name, a skill Beyin installs,
    a user's own skill, an unreadable record). Otherwise every root's state, the files the apply deletes
    (recorded path, size and sha256 all equal), the files it keeps and why, and plan_sha256: the digest
    of those actions and of the record entry, which --apply must name."""
    imports, vault, key, entry, shown = _entry_for(vault, name, 'skill-remove removes')
    recorded = imports._recorded_files(entry)
    roots, delete, keep, refused = {}, [], [], []
    own_state = _root_state(vault, imports.SKILL_ROOTS[0], name, False)
    for root in imports.SKILL_ROOTS:
        label = root + '/skills'
        state = own_state if root == imports.SKILL_ROOTS[0] else _root_state(vault, root, name, own_state == 'folder')
        moved_to = None
        if state == 'folder':
            found_delete, found_keep = imports._classify(vault / label / name, recorded, label)
            delete += found_delete
            keep += found_keep
            moved_to = root + '/' + BACKUP_DIR + '/'
            if not _backups_plain(vault, root):
                refused.append({'code': 'backup_folder', 'path': moved_to})
        if state not in imports.REMOVABLE_STATES:
            refused.append({'code': state, 'path': label + '/' + shown})
        roots[label] = {'state': state, 'path': label + '/' + shown, 'moved_to': moved_to}
    parked = {}  # a skill switched off: its parked copies, on this machine, are what is removed
    if entry.get('state') == 'off':
        for root in imports.SKILL_ROOTS:
            label = root + '/' + BACKUP_DIR + '/' + imports._escape(imports.PARK + imports.name_label(name))[0]
            state = _park_state(vault, root, name)
            if state == 'folder':
                found_delete, found_keep = imports._classify(_park_path(vault, root, name), recorded, label)
                delete += found_delete
                keep += found_keep
            elif state != 'missing':
                refused.append({'code': state, 'path': label})
            parked[label] = {'state': state, 'path': label,
                             'moved_to': root + '/' + BACKUP_DIR + '/' if state == 'folder' else None}
    plan = {'id': 'external/' + key, 'name': shown, 'roots': roots, 'delete': delete, 'keep': keep,
            'links': [item['path'] for item in roots.values() if item['state'] == 'link'],
            'record_only': all(item['state'] == 'missing' for item in (*roots.values(), *parked.values())),
            'removable': not refused, 'refused': refused, 'record': imports.RECORD, 'state_writes': ['skills.sqlite3'],
            'plan_sha256': imports.plan_digest(key, entry, {**roots, **parked}, delete, keep),
            'names_are_untrusted': True}
    if parked:
        plan['parked'] = parked
    return plan


def _forget_baseline(db, name):
    """Step (d): the mirror's baseline row goes with the skill, committed with the removal; so does the row
    skill-off kept aside for it."""
    db.execute('DELETE FROM skills WHERE name=?', (name,))
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skills_off'").fetchone():
        db.execute('DELETE FROM skills_off WHERE name=?', (name,))
    db.commit()


def _held(plan, expected, command='skill-remove'):
    if not plan['removable' if 'removable' in plan else 'applicable']:
        codes = ', '.join(sorted({item['code'] for item in plan['refused']}))
        raise ValueError(command + ' refuses this skill while a root is ' + codes + '; fix that root, then plan again; '
                         'nothing was written' if command == 'skill-remove' else
                         command + ' refuses this skill (' + codes + '); see its plan; nothing was written')
    if plan['plan_sha256'] != expected:
        raise ValueError('the skill or its record is not what the plan showed (plan_sha256 differs); '
                         'run ' + command + ' --plan again; nothing was written')


def _relink(link, text):
    """Undo of a link removal: put it back only if it is gone."""
    if not os.path.lexists(link):
        os.symlink(text, link, target_is_directory=True)


def _move_back(destination, folder):
    """Undo of a move aside: only if the copy is there and its place is free."""
    if os.path.lexists(destination) and not os.path.lexists(folder):
        destination.rename(folder)


def _unmake(backups, made_folder, made_ignore):
    """Undo of what _backup_root made for this removal: its .gitignore, then the folder if it is empty."""
    ignore = backups / '.gitignore'
    if made_ignore and not ignore.is_symlink() and ignore.is_file() and ignore.read_bytes() == b'*\n':
        ignore.unlink()
    if made_folder and os.path.lexists(backups):
        backups.rmdir()


def _restore(path, previous):
    """Undo of the record write: the previous bytes, only if the file no longer holds them."""
    try:
        with open(path, 'rb') as handle:
            if handle.read(len(previous) + 1) == previous:
                return
    except FileNotFoundError:
        pass
    _write_atomic(path, previous)


def _changed(command):
    return ValueError('a skill root changed during ' + command + '; nothing was ' +
                      ('removed' if command == 'skill-remove' else 'changed'))


def _unlink_links(vault, name, plan, undo, command):
    """Links to the vault's own copy go, and links that lead nowhere (link_broken, skill-off only), each
    checked again first; each undo listed before its unlink. Returns [(root, link text)] of what went."""
    own = vault / '.agents/skills' / name
    gone = []
    for label, item in plan['roots'].items():
        if item['state'] in ('link', 'link_broken'):
            link = vault / label / name
            if item['state'] == 'link_broken':
                still = link.is_symlink() and not os.path.exists(link)
            else:
                still = link.is_symlink() and _real(link) == own and _plain_dir(own)
            if not still:
                raise _changed(command)
            text = os.readlink(link)
            undo.append(functools.partial(_relink, link, text))
            link.unlink()
            gone.append((label, text))
    return gone


def _move_aside(vault, folder, new_name, undo, command):
    """One plain copy, by one rename, into the backup folder beside it (made if needed); undo listed first,
    so a step cut short (an interrupt included) is still put back. Returns where it went."""
    backups = folder.parent.parent / BACKUP_DIR
    undo.append(functools.partial(_unmake, backups, not os.path.lexists(backups),
                                  not os.path.lexists(backups / '.gitignore')))
    backup_root = _backup_root(folder.parent, vault)
    if not _plain_dir(folder) or not _inside(folder, vault):
        raise _changed(command)
    destination = backup_root / new_name
    if os.path.lexists(destination):
        raise _changed(command)
    _rename(vault, folder, destination, undo, command)
    return destination


def _rename(vault, source, destination, undo, command):
    """One folder renamed inside the vault; its undo listed first. On POSIX both parent folders are opened
    from the vault without following a link, and on those very descriptors the source is checked to be a
    folder and the destination to be free before the rename: a folder on the way that turns into a link is
    never followed. Where there is no dir_fd (Windows) the rename goes by path (DIS-PARCALAR.md)."""
    undo.append(functools.partial(_move_back_at, vault, destination, source))
    if not _DIR_FD:
        source.rename(destination)
        return
    src = _open_folder(vault, source.parent.relative_to(vault).parts)
    try:
        dst = _open_folder(vault, destination.parent.relative_to(vault).parts)
        try:
            if not stat.S_ISDIR(os.stat(source.name, dir_fd=src, follow_symlinks=False).st_mode):
                raise _changed(command)
            try:
                os.stat(destination.name, dir_fd=dst, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise _changed(command)
            os.rename(source.name, destination.name, src_dir_fd=src, dst_dir_fd=dst)
        finally:
            os.close(dst)
    finally:
        os.close(src)


def _move_back_at(vault, destination, source):
    """Undo of _rename: only if the source is gone and the destination is there, by the same descriptors."""
    if not _DIR_FD:
        _move_back(destination, source)
        return
    src = _open_folder(vault, source.parent.relative_to(vault).parts)
    try:
        try:
            os.stat(source.name, dir_fd=src, follow_symlinks=False)
            return  # still in its place: nothing was moved
        except FileNotFoundError:
            pass
        dst = _open_folder(vault, destination.parent.relative_to(vault).parts)
        try:
            os.rename(destination.name, source.name, src_dir_fd=dst, dst_dir_fd=src)
        finally:
            os.close(dst)
    finally:
        os.close(src)


def _set_aside(vault, name, plan, undo):
    """Step (b): links to the vault's own copy go; each plain copy, and each parked copy of a skill that is
    off, moves whole into its backup folder. Returns label -> moved folder."""
    _unlink_links(vault, name, plan, undo, 'skill-remove')
    moved = {}
    for label, item in plan['roots'].items():
        if item['state'] == 'folder':
            moved[label] = _move_aside(vault, vault / label / name, REMOVED + _imports().name_label(name) + '-' +
                                       uuid.uuid4().hex, undo, 'skill-remove')
    for label, item in (plan.get('parked') or {}).items():
        if item['state'] == 'folder':
            moved[label] = _move_aside(vault, _park_path(vault, label.split('/')[0], name), REMOVED +
                                       _imports().name_label(name) + '-' + uuid.uuid4().hex, undo, 'skill-remove')
    return moved


def _rewrite_record(vault, imports, key, change, undo, command):
    """The record with change(imports) applied to its entries, atomically; the undo (the previous bytes)
    is listed before the write."""
    path = vault / imports.RECORD
    data, previous = imports.load_record(vault)
    if data is None or not isinstance(data['imports'].get(key), dict):
        raise ValueError('the import record changed during ' + command + '; nothing was ' +
                         ('removed' if command == 'skill-remove' else 'changed'))
    change(data['imports'])
    undo.append(functools.partial(_restore, path, previous))
    _write_atomic(path, imports.record_bytes(data))


def _drop_entry(vault, imports, key, undo):
    """Step (c): the record without this entry."""
    _rewrite_record(vault, imports, key, lambda entries: entries.pop(key), undo, 'skill-remove')


def _put_back(undo, exc, command='skill-remove'):
    failed = False
    for step in reversed(undo):  # every step is tried, even past a second interrupt: none is skipped
        try:
            step()
        except BaseException:
            failed = True
    if failed:
        raise ValueError(command + ' failed and putting it back failed too: check the skill roots, the ' +
                         REMOVED + '* and ' + _imports().PARK + '* folders in their ' + BACKUP_DIR +
                         ' folders and .beyin-imports.json by hand') from exc


def _open_folder(vault, parts):
    """A descriptor for vault/parts, each folder opened from the one before without following a link."""
    fd = os.open(vault, _DIR_FLAGS)
    try:
        for part in parts:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _delete_by_descriptor(vault, destination, item):
    """Step (e) on POSIX: the file is opened, hashed and unlinked inside the folder descriptor reached
    from the vault without following links, and only while that entry is still the file that was read."""
    rel = item['path'].split('/')
    try:
        folder = _open_folder(vault, destination.relative_to(vault).parts + tuple(rel[:-1]))
    except (OSError, ValueError):
        return 'changed_after_plan'  # gone, renamed or turned into a link: never entered, never deleted
    try:
        try:
            fd = os.open(rel[-1], os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0) |
                         getattr(os, 'O_CLOEXEC', 0), dir_fd=folder)
        except OSError:
            return 'changed_after_plan'
        with open(fd, 'rb') as handle:
            info = os.fstat(handle.fileno())
            own, size = hashlib.sha256(), 0
            if stat.S_ISREG(info.st_mode):
                while chunk := handle.read(1024 * 1024):
                    own.update(chunk)
                    size += len(chunk)
        if not stat.S_ISREG(info.st_mode) or (size, own.hexdigest()) != (item['size'], item['sha256']):
            return 'changed_after_plan'
        try:
            entry = os.stat(rel[-1], dir_fd=folder, follow_symlinks=False)
        except OSError:
            return 'changed_after_plan'
        if (entry.st_dev, entry.st_ino) != (info.st_dev, info.st_ino):
            return 'changed_after_plan'
        try:
            os.unlink(rel[-1], dir_fd=folder)
        except FileNotFoundError:
            return 'changed_after_plan'
        except OSError:
            return 'delete_failed'
        return None
    except OSError:
        return 'changed_after_plan'
    finally:
        os.close(folder)


def _delete_by_path(vault, destination, item, imports):
    """Step (e) where there is no dir_fd (Windows): by path, each folder on the way checked, the bytes
    read again with the link not followed, the entry's identity checked right before the unlink."""
    rel = item['path'].split('/')
    target = destination.joinpath(*rel)
    try:
        steps = [destination.joinpath(*rel[:depth]) for depth in range(len(rel))]
        if not all(_plain_dir(step) for step in steps) or not _inside(target.parent, vault):
            return 'changed_after_plan'
        info = target.lstat()
        own = hashlib.sha256()
        size, _ = imports._read(target, (own,), float('inf'), info)
        if (size, own.hexdigest()) != (item['size'], item['sha256']) or _entry_identity(target) != (
                info.st_dev, info.st_ino):
            return 'changed_after_plan'
    except (OSError, RuntimeError):  # a file or folder that is gone is not one this removal deleted
        return 'changed_after_plan'
    try:
        target.unlink()
    except FileNotFoundError:
        return 'changed_after_plan'
    except OSError:
        return 'delete_failed'
    return None


def _prune_at(fd):
    """Remove the empty folders under the folder descriptor fd, never entering a link."""
    with os.scandir(fd) as entries:
        names = [entry.name for entry in entries if entry.is_dir(follow_symlinks=False)]
    for name in names:
        try:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
        except OSError:
            continue
        try:
            _prune_at(child)
        except (OSError, RecursionError):
            pass
        finally:
            os.close(child)
        with contextlib.suppress(OSError):
            os.rmdir(name, dir_fd=fd)


def _prune(vault, folder):
    """Remove the empty plain folders under folder, folder included; nothing behind a link is entered,
    and nothing at all when folder itself is no longer a plain folder."""
    if _DIR_FD:
        parts = folder.relative_to(vault).parts
        try:
            fd = _open_folder(vault, parts)
        except (OSError, ValueError):
            return
        try:
            _prune_at(fd)
        except (OSError, RecursionError):
            pass
        finally:
            os.close(fd)
        with contextlib.suppress(OSError, ValueError):
            parent = _open_folder(vault, parts[:-1])
            try:
                os.rmdir(parts[-1], dir_fd=parent)
            finally:
                os.close(parent)
        return
    try:
        if not _plain_dir(folder):
            return
    except OSError:
        return
    order, stack = [], [folder]
    while stack:
        here = stack.pop()
        order.append(here)
        try:
            with os.scandir(here) as entries:
                children = [Path(entry.path) for entry in entries]
        except OSError:
            continue
        for child in children:
            with contextlib.suppress(OSError):
                if _plain_dir(child):
                    stack.append(child)
    for here in reversed(order):
        with contextlib.suppress(OSError):
            here.rmdir()


def _locked(vault, state, name, plan_sha256, make_plan, steps, command):
    """What skill-remove, skill-off and skill-on share: the digest checked against a plan made before the
    lock (a stale or refused plan opens nothing, not even the state folder), the plan made again under the
    skill lock and held to it, then steps(db, plan, undo). A failure there undoes every listed step in
    reverse, and an OSError, whose message carries local paths, is told by kind only. (plan, steps' value)."""
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    if state.is_relative_to(vault):
        raise ValueError('skill state must be outside vault')
    imports = _imports()
    if not isinstance(plan_sha256, str) or len(plan_sha256) != 64 or not set(plan_sha256.lower()) <= imports.HEX:
        raise ValueError('--apply must be the 64 hexadecimal characters of plan_sha256 from ' + command +
                         ' --plan; nothing was written')
    expected = plan_sha256.lower()
    _held(make_plan(vault, name), expected, command)
    db_path = state / 'skills.sqlite3'
    if db_path.is_symlink():
        raise ValueError('skill state database must not be a symlink')
    state.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path, timeout=10)
    try:
        db.execute('CREATE TABLE IF NOT EXISTS skills(name TEXT PRIMARY KEY, hash TEXT NOT NULL)')
        db.execute('BEGIN IMMEDIATE')
        plan = make_plan(vault, name)  # (a) again, under the lock
        _held(plan, expected, command)
        undo = []
        try:
            done = steps(db, plan, undo)
        except BaseException as exc:
            with contextlib.suppress(sqlite3.Error):
                db.rollback()
            _put_back(undo, exc, command)
            if isinstance(exc, OSError):  # its message carries full local paths; say what failed, not where
                raise ValueError(command + ' failed (' + type(exc).__name__ + ', ' +
                                 errno.errorcode.get(exc.errno, 'no errno') + ') and every step was put back; '
                                 'nothing was ' + ('removed' if command == 'skill-remove' else 'changed')) from None
            raise
    finally:
        db.close()
    return plan, done


def remove_skill(vault, state, name, plan_sha256):
    """Remove one imported outside skill as removal_plan showed it (skill-remove --apply).

    Nothing is written unless the plan is removable and plan_sha256 names it. Under the skill lock the
    plan is made again and held to the digest; then (b) links go and copies move aside, (c) the record
    loses the entry, (d) the baseline row goes and the transaction commits. A failure in (b) to (d) undoes
    every step in reverse. Only then (e) deletes, inside the moved folders, the files still equal to the
    record; whatever stays is reported with its place, never left in a skill root."""
    def steps(db, plan, undo):
        moved = _set_aside(vault, name, plan, undo)  # (b)
        _drop_entry(vault, _imports(), _imports().record_key(name), undo)  # (c)
        _forget_baseline(db, name)  # (d)
        return moved

    imports = _imports()
    vault = Path(vault).resolve()
    plan, moved = _locked(vault, state, name, plan_sha256, removal_plan, steps, 'skill-remove')
    deleted, kept = [], [{'root': item['root'], 'path': item['path'], 'reason': item['reason']} for item in plan['keep']]
    for item in plan['delete']:  # (e) after the commit: a failure here leaves files aside, never lost
        reason = (_delete_by_descriptor(vault, moved[item['root']], item) if _DIR_FD else
                  _delete_by_path(vault, moved[item['root']], item, imports))
        if reason:
            kept.append({'root': item['root'], 'path': item['path'], 'reason': reason})
        else:
            deleted.append({'root': item['root'], 'path': item['path']})
    for destination in moved.values():
        _prune(vault, destination)
    shown = {label: imports._escape(destination.relative_to(vault).as_posix())[0] for label, destination in moved.items()}
    return {'removed': plan['id'], 'name': plan['name'],
            'roots': {label: item['state'] for label, item in plan['roots'].items()}, 'moved': shown,
            'left_in': [shown[label] for label, destination in moved.items() if os.path.lexists(destination)],
            'unlinked': plan['links'], 'deleted': deleted, 'kept': kept, 'record_only': plan['record_only'],
            'record': imports.RECORD, 'plan_sha256': plan['plan_sha256'], 'names_are_untrusted': True,
            **({'parked': {label: item['state'] for label, item in plan['parked'].items()}} if 'parked' in plan else {})}


# skill-off and skill-on (docs/v3/DIS-PARCALAR.md, "Kapatma ve açma"): nothing is deleted. Off, each copy
# waits in its root's backup folder under .v3-off-<name> and the record says "state": "off"; the mirror
# skips the name. The baseline row is kept aside in skills_off, so on gives the mirror back its verdict.
TURNS = ('off', 'on')


def switch_plan(vault, name, turn):
    """The plan of `skill-off` (turn 'off') or `skill-on` (turn 'on') for name; reads only, writes nothing.

    The name gates are skill-remove's. Every root's state and its park's, the folders that would move and
    where, the links that would go, whether the record is rewritten, and plan_sha256: the digest of the
    record entry, those states and every file of every folder that would move."""
    if turn not in TURNS:
        raise ValueError('turn must be off or on; nothing was written')
    command = 'skill-' + turn
    imports, vault, key, entry, shown = _entry_for(vault, name, command + ' works on')
    off_now = entry.get('state') == 'off'
    park_shown = imports._escape(imports.PARK + imports.name_label(name))[0]
    own_state = _root_state(vault, imports.SKILL_ROOTS[0], name, False)
    roots, moves, refused, hashed = {}, [], [], []
    for root in imports.SKILL_ROOTS:
        label = root + '/skills'
        state = own_state if root == imports.SKILL_ROOTS[0] else _root_state(vault, root, name, own_state == 'folder')
        park_state = _park_state(vault, root, name)
        path, park = label + '/' + shown, root + '/' + BACKUP_DIR + '/' + park_shown
        roots[label] = {'state': state, 'path': path, 'park': park, 'park_state': park_state}
        try:  # a root or its skills folder that is there but no plain folder of the vault: never through it
            plain = all(not os.path.lexists(step) or (_plain_dir(step) and _inside(step, vault))
                        for step in (vault / root, vault / label))
        except (OSError, RuntimeError, ValueError):
            plain = False
        if not plain and state != 'root_not_plain':
            refused.append({'code': 'root_not_plain', 'path': label})
        if turn == 'off' and state == 'link_outside' and not os.path.exists(vault / label / name):
            state = roots[label]['state'] = 'link_broken'  # leads nowhere: it goes, nothing is followed
        if turn == 'off':
            if state not in imports.REMOVABLE_STATES and state != 'link_broken':
                refused.append({'code': state, 'path': path})
            elif state == 'folder':
                if not _backups_plain(vault, root):
                    refused.append({'code': 'backup_folder', 'path': root + '/' + BACKUP_DIR + '/'})
                elif park_state != 'missing':
                    refused.append({'code': 'park_taken', 'path': park})
                moves.append({'root': label, 'from': path, 'to': park})
                hashed += imports._classify(vault / label / name, {}, label)[1]
        elif off_now:
            if state != 'missing':
                refused.append({'code': 'root_taken', 'path': path})
            if park_state == 'folder':
                if not (vault / label).is_dir():
                    refused.append({'code': 'root_not_plain', 'path': label})
                moves.append({'root': label, 'from': park, 'to': path})
                hashed += imports._classify(_park_path(vault, root, name), {}, park)[1]
            elif park_state != 'missing':
                refused.append({'code': park_state, 'path': park})
    primary = roots[imports.SKILL_ROOTS[0] + '/skills']
    if turn == 'off':
        if off_now and all(item['state'] == 'missing' for item in roots.values()):
            refused = [{'code': 'already_off', 'path': None}]
        elif not off_now and own_state in ('missing', 'link') and primary['park_state'] != 'folder':
            # Record off already (a second machine): whatever copy is here is parked, the shared one or not.
            # Record on with the shared copy parked: an interrupted skill-off, finished by this plan.
            refused.append({'code': 'primary_missing', 'path': primary['path']})
    elif not off_now:
        refused = [{'code': 'not_off', 'path': None}]
    elif roots[imports.SKILL_ROOTS[0] + '/skills']['park_state'] == 'missing':
        refused.append({'code': 'park_missing', 'path': roots[imports.SKILL_ROOTS[0] + '/skills']['park']})
    if 'state' in entry and entry['state'] != 'off':  # a value this version does not know: never written over
        refused = [{'code': 'unknown_state', 'path': None}]
    digest = imports.plan_digest(turn + '\0' + key, entry, {label: {'state': item['state'] + '\0' + item['park_state']}
                                                             for label, item in roots.items()}, [], hashed)
    return {'id': 'external/' + key, 'name': shown, 'turn': turn, 'state': 'off' if off_now else 'on', 'roots': roots,
            'moves': [{'from': item['from'], 'to': item['to']} for item in moves],
            'links': [item['path'] for item in roots.values() if item['state'] in ('link', 'link_broken')]
            if turn == 'off' else [],
            'files': len(hashed), 'record_write': turn == 'on' or not off_now, 'applicable': not refused,
            'refused': refused, 'record': imports.RECORD, 'state_writes': ['skills.sqlite3'],
            'plan_sha256': digest, 'names_are_untrusted': True}


def _off_table(db):
    """skills_off, made or brought up to date: (name, hash, links). A row from before the links column reads
    with no links; hash is '' when the mirror had no baseline for the name."""
    db.execute('CREATE TABLE IF NOT EXISTS skills_off(name TEXT PRIMARY KEY, hash TEXT NOT NULL, links TEXT)')
    if 'links' not in [row[1] for row in db.execute('PRAGMA table_info(skills_off)')]:
        db.execute('ALTER TABLE skills_off ADD COLUMN links TEXT')


def _off_row(db, name):
    """(baseline hash or None, [(root, link text)]) that skill-off kept for name; read only."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skills_off'").fetchone():
        return None, []
    columns = [row[1] for row in db.execute('PRAGMA table_info(skills_off)')]
    row = db.execute('SELECT hash' + (', links' if 'links' in columns else '') + ' FROM skills_off WHERE name=?',
                     (name,)).fetchone()
    if not row:
        return None, []
    try:
        links = [(str(label), str(text)) for label, text in json.loads(row[1])] if len(row) > 1 and row[1] else []
    except (ValueError, TypeError):
        links = []
    return row[0] or None, links


def _switch_baseline(db, name, turn, restore, links=()):
    """The mirror's baseline row: off moves it, with the links it removed, into skills_off; on moves it back
    when the copies it was taken from are back (restore), so the mirror's next verdict is the one it had."""
    if turn == 'off':
        _off_table(db)
        row = db.execute('SELECT hash FROM skills WHERE name=?', (name,)).fetchone()
        db.execute('DELETE FROM skills_off WHERE name=?', (name,))
        if row or links:
            db.execute('INSERT INTO skills_off(name, hash, links) VALUES (?,?,?)',
                       (name, row[0] if row else '', json.dumps([list(item) for item in links])))
        db.execute('DELETE FROM skills WHERE name=?', (name,))
    elif db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='skills_off'").fetchone():
        saved, _ = _off_row(db, name)
        db.execute('DELETE FROM skills_off WHERE name=?', (name,))
        if saved and restore:
            db.execute('INSERT OR REPLACE INTO skills VALUES (?,?)', (name, saved))
    db.commit()


def _drop_link(vault, label, name):
    """Undo of a link skill-on made: it goes only if it is still a link to the vault's own copy."""
    link = vault / label / name
    if link.is_symlink() and _real(link) == vault / '.agents/skills' / name:
        link.unlink()


def _link_back(vault, label, name, text, undo):
    """skill-on puts back a link skill-off removed, only to the vault's own copy and only into a free name of
    a plain skills folder; on POSIX made from that folder's descriptor. True when it was made."""
    own = vault / '.agents/skills' / name
    folder = vault / label
    link = folder / name
    try:
        if (os.path.isabs(text) or Path(os.path.normpath(os.path.join(folder, text))) != own or not _plain_dir(own)
                or not (_plain_dir(folder) and _inside(folder, vault)) or os.path.lexists(link)):
            return False
    except OSError:
        return False
    undo.append(functools.partial(_drop_link, vault, label, name))
    if not _DIR_FD:
        os.symlink(text, link, target_is_directory=True)
        return True
    fd = _open_folder(vault, folder.relative_to(vault).parts)
    try:
        os.symlink(text, name, target_is_directory=True, dir_fd=fd)
    finally:
        os.close(fd)
    return True


def _move_in(vault, label, name, undo, command):
    """skill-on for one root: its parked copy back into the root by one rename; undo listed first."""
    park, skills_root = _park_path(vault, label.split('/')[0], name), vault / label
    destination = skills_root / name
    if (not all(_plain_dir(step) and _inside(step, vault) for step in (park.parent, park, skills_root))
            or os.path.lexists(destination)):
        raise _changed(command)
    _rename(vault, park, destination, undo, command)


def switch_skill(vault, state, name, turn, plan_sha256):
    """Switch one imported outside skill off or on as switch_plan showed it (skill-off/skill-on --apply).

    Under the skill lock, held to the plan's digest. Off: links to the vault's own copy go, every plain copy
    moves to its root's .skill-backups/.v3-off-<name>, the record entry gets "state": "off", the baseline
    row is kept aside. On: every parked copy moves back, "state" leaves the entry, the baseline row comes
    back. Nothing is deleted; a failure puts every step back in reverse."""
    if turn not in TURNS:
        raise ValueError('turn must be off or on; nothing was written')
    command = 'skill-' + turn

    relinked = []

    def steps(db, plan, undo):
        imports = _imports()
        key = imports.record_key(name)
        moved = []
        if turn == 'off':
            gone = _unlink_links(vault, name, plan, undo, command)
            for label, item in plan['roots'].items():
                if item['state'] == 'folder':
                    _move_aside(vault, vault / label / name, imports.PARK + imports.name_label(name), undo, command)
                    moved.append({'from': item['path'], 'to': item['park']})
            if plan['record_write']:
                _rewrite_record(vault, imports, key, lambda entries: entries[key].__setitem__('state', 'off'),
                                undo, command)
            _switch_baseline(db, name, 'off', False, gone)
        else:
            _, links = _off_row(db, name)
            back = set()
            for label, item in plan['roots'].items():
                if item['park_state'] == 'folder':
                    _move_in(vault, label, name, undo, command)
                    moved.append({'from': item['park'], 'to': item['path']})
                    back.add(label)
            if imports.SKILL_ROOTS[0] + '/skills' in back:  # the links skill-off removed, to the copy now back
                for label, text in links:
                    if label in plan['roots'] and label not in back and _link_back(vault, label, name, text, undo):
                        relinked.append(plan['roots'][label]['path'])
                        back.add(label)
            _rewrite_record(vault, imports, key, lambda entries: entries[key].pop('state', None), undo, command)
            # The baseline comes back only where the mirror can take it: with the shared copy and the Claude
            # copy both back, as copies or as links. A copy still missing is made again by the mirror.
            restore = all(root + '/skills' in back for root in imports.SKILL_ROOTS[:2])
            _switch_baseline(db, name, 'on', restore)
        return moved

    vault = Path(vault).resolve()
    plan, moved = _locked(vault, state, name, plan_sha256, lambda folder, skill: switch_plan(folder, skill, turn),
                          steps, command)
    return {'turned': turn, 'id': plan['id'], 'name': plan['name'], 'state': turn, 'moved': moved,
            'unlinked': plan['links'], 'record': plan['record'], 'plan_sha256': plan['plan_sha256'],
            'names_are_untrusted': True, **({'relinked': relinked} if turn == 'on' else {})}
