"""List verified backup hashes, or recover one exact UTF-8 version to a new file.

py -3 scripts/restore_v3_compact_backup.py --vault /path/to/vault --name Threads.md
Add --sha256 HASH --output /path/outside/vault/recovered-Threads.md to recover a version.
A delta backup is rebuilt from the complete backup in the same monthly archive file and
checked against its SHA-256 before it is listed. This utility reads every monthly archive,
never takes the compaction lock and never changes archives, live notes, or state.
"""
import argparse
import json
import os
from pathlib import Path
import stat
import sys


def _is_reparse(path: Path) -> bool:
    try:
        if os.path.islink(path):
            return True
        if hasattr(os.path, 'isjunction') and os.path.isjunction(path):
            return True
        info = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    if getattr(info, 'st_reparse_tag', 0):
        return True
    attrs = getattr(info, 'st_file_attributes', 0)
    return bool(attrs & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def _verified_regular_script(root: Path, path: Path) -> Path | None:
    if _is_reparse(path):
        return None
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        return None
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root.resolve(strict=True)):
            return None
    except (OSError, RuntimeError):
        return None
    return resolved


def _load_vault_compact_modules(vault: Path):
    dot_claude = vault / '.claude'
    scripts = dot_claude / 'scripts'
    if not dot_claude.exists() or not scripts.exists():
        raise ImportError('missing scripts directory')
    if _is_reparse(dot_claude) or _is_reparse(scripts):
        raise ImportError('refusing linked scripts directory')
    try:
        resolved_scripts = scripts.resolve(strict=True)
        if not resolved_scripts.is_relative_to(vault):
            raise ImportError('scripts directory escapes vault')
    except (OSError, RuntimeError) as exc:
        raise ImportError('unresolvable scripts directory') from exc
    guard_path = _verified_regular_script(resolved_scripts, scripts / 'beyin_v3_import_guard.py')
    compact_path = _verified_regular_script(resolved_scripts, scripts / 'beyin_v3_compact.py')
    companion_path = _verified_regular_script(resolved_scripts, scripts / 'beyin_v3_companion.py')
    if guard_path is None or compact_path is None or companion_path is None:
        raise ImportError('missing or unsafe vault runtime module')
    guard = type(sys)('beyin_v3_import_guard')
    guard.__file__ = str(guard_path)
    exec(compile(guard_path.read_bytes(), guard.__file__, 'exec', dont_inherit=True), guard.__dict__)
    folder = str(resolved_scripts)
    if guard.protect(folder) is not True:
        raise ImportError('import guard could not protect scripts directory')
    sys.modules['beyin_v3_import_guard'] = guard
    sys.path.insert(0, folder)
    try:
        from beyin_v3_compact import _archive_history
        from beyin_v3_companion import directory
    finally:
        if folder in sys.path:
            sys.path.remove(folder)
    return _archive_history, directory


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--vault', type=Path, required=True)
    p.add_argument('--name', choices=['Threads.md', 'Last-Session.md'], required=True)
    p.add_argument('--sha256')
    p.add_argument('--output', type=Path)
    args = p.parse_args()
    vault = args.vault.resolve()
    try:
        _archive_history, directory = _load_vault_compact_modules(vault)
    except ImportError:
        p.error('the vault has no safe Beyin V3 runtime with compact backup records')
    target = directory(vault)
    if target is None:
        p.error('multiple companion directories; nothing read')
    locations = {}
    _, versions = _archive_history(target, args.name, vault, locations=locations)
    if args.sha256:
        if args.output is None or args.sha256 not in versions:
            p.error('provide --output and a verified hash from the list')
        if args.output.resolve().is_relative_to(vault):
            p.error('recovery output must be outside the vault')
        with args.output.open('xb') as output:
            output.write(versions[args.sha256].encode('utf-8'))
    else:
        print(json.dumps([dict(sha256=k, chars=len(v), bytes=len(v.encode('utf-8')), archive=locations.get(k))
                          for k, v in versions.items()], ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
