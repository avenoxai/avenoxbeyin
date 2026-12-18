"""Keep the installed scripts folder from acting as a general import location.

The entry points live in the vault, a folder that other tools, synced devices and shared vaults
can write to. Python searches a script's own folder for every import, so a stray `msvcrt.py` or
`json.py` there would run inside every hook and CLI call: the standard library itself tries names
that the running OS or Python build does not provide (subprocess tries msvcrt on POSIX and fcntl
on Windows). `protect` keeps the folder on sys.path, so sibling Beyin modules still import by name,
but the folder then serves only `beyin_v3` and `beyin_v3_*` modules; every other name skips it.

An entry point first moves its folder to the end of sys.path, then imports this module and calls
`protect`, before any other import. This module may therefore use only `sys` and `os`.
"""
import os
import sys

_PROTECTED = {}  # directory identity -> the path it was protected under


def _protected(path):
    """Whether `path` is a protected folder, under any spelling. A protected folder that was
    deleted no longer counts, so a new folder that reuses its inode is left alone."""
    key = _key(path) if _PROTECTED else None
    return key is not None and key in _PROTECTED and _key(_PROTECTED[key]) == key


def _own(fullname):
    return fullname == 'beyin_v3' or fullname.startswith('beyin_v3_')


def _key(path):
    """Directory identity: (device, inode) when the file system has one, else the real path."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if info.st_ino:
        return ('id', info.st_dev, info.st_ino)
    try:
        return ('path', os.path.normcase(os.path.realpath(path)))
    except (OSError, ValueError):
        return None


class _OwnModulesOnly:
    """Path-entry finder: Beyin's own modules from this folder, nothing else."""

    def __init__(self, finder):
        self._finder = finder

    def find_spec(self, fullname, target=None):
        if not _own(fullname):
            return None
        return self._finder.find_spec(fullname, target)

    def invalidate_caches(self):
        invalidate = getattr(self._finder, 'invalidate_caches', None)
        if invalidate is not None:
            invalidate()


def _guard_hooks():
    """This module's path hooks, including one left by an earlier copy of the module (a test that
    restores sys.modules imports it again in the same process)."""
    return [hook for hook in sys.path_hooks if getattr(hook, 'beyin_v3_protected', None) is not None]


def _plain_finder(path):
    for hook in sys.path_hooks:
        if getattr(hook, 'beyin_v3_protected', None) is not None:
            continue
        try:
            return hook(path)
        except ImportError:
            continue
    return None


def _path_hook(path):
    """Also covers the folder added again later under another spelling (a symlink, index 0)."""
    if not _protected(path):
        raise ImportError('not a protected Beyin folder')
    finder = _plain_finder(path)
    if finder is None:
        raise ImportError('no finder for ' + path)
    return _OwnModulesOnly(finder)


_path_hook.beyin_v3_protected = _PROTECTED


def protect(directory):
    """Serve only Beyin modules from `directory` in this process; returns whether it applied."""
    key = _key(directory)
    if key is None:
        return False
    for hook in _guard_hooks():
        if hook is not _path_hook:  # one hook per process: take over what an earlier copy protected
            _PROTECTED.update(hook.beyin_v3_protected)
            sys.path_hooks.remove(hook)
    _PROTECTED[key] = directory
    if _path_hook not in sys.path_hooks:
        sys.path_hooks.insert(0, _path_hook)
    for entry, finder in list(sys.path_importer_cache.items()):
        if isinstance(finder, _OwnModulesOnly) or not isinstance(entry, str) or not _protected(entry):
            continue
        plain = _plain_finder(entry)
        sys.path_importer_cache[entry] = _OwnModulesOnly(plain) if plain is not None else None
    if directory not in sys.path_importer_cache:
        plain = _plain_finder(directory)
        if plain is not None:
            sys.path_importer_cache[directory] = _OwnModulesOnly(plain)
    return True
