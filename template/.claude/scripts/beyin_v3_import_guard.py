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
_CACHE = [None]  # folder outside the vault that keeps this process's compiled Beyin modules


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
        spec = self._finder.find_spec(fullname, target)
        if _CACHE[0] is not None and spec is not None:
            _use_cache(spec)
        return spec

    def invalidate_caches(self):
        invalidate = getattr(self._finder, 'invalidate_caches', None)
        if invalidate is not None:
            invalidate()


def _use_cache(spec):
    """Fetch this module's code through the cache folder outside the vault.

    Python's own .pyc is not used: it checks only the source's time and size, and a file cut short
    by a full disk would fail every later import. Here the source and the stored code are both
    compared by hash; whatever does not match is compiled again and replaced."""
    plain = type(spec.loader)
    if plain.__name__ != 'SourceFileLoader':
        return

    class Cached(plain):
        def get_code(self, fullname):
            source = self.get_data(self.path)
            try:
                import hashlib
                import marshal
                key = hashlib.sha256(repr((sys.version, sys.flags.optimize, self.path)).encode('utf-8', 'replace'))
                path = os.path.join(_CACHE[0], fullname + '.' + key.hexdigest()[:16] + '.bin')
                key.update(source)
                key = key.digest()
            except Exception:
                return self.source_to_code(source, self.path)
            try:
                with open(path, 'rb') as stored:
                    data = stored.read()
                if data[:32] == key and data[32:64] == hashlib.sha256(data[64:]).digest():
                    return marshal.loads(data[64:])
            except Exception:
                pass  # missing or unreadable: compile and try to replace it
            code = self.source_to_code(source, self.path)
            _store(path, key, hashlib, marshal, code)
            return code

    spec.loader = Cached(spec.loader.name, spec.loader.path)


def _store(path, key, hashlib, marshal, code):
    """Replace one cache file atomically; a failure only means compiling again next time."""
    part = path + '.' + str(os.getpid()) + '.tmp'
    try:
        body = marshal.dumps(code)
        with open(part, 'wb') as out:
            out.write(key + hashlib.sha256(body).digest() + body)
        os.replace(part, path)
    except Exception:
        try:
            os.unlink(part)
        except OSError:
            pass


def _own_folder(path):
    """A real folder of this user that no other account can write to (Windows: only a real folder)."""
    info = os.lstat(path)
    if info.st_mode & 0o170000 != 0o040000:
        return False
    return not hasattr(os, 'getuid') or (info.st_uid == os.getuid() and not info.st_mode & 0o022)


def cache_in(state, *vaults):
    """Keep compiled modules in a folder next to the runtime state; returns whether it applies.

    Every prompt starts a new process and the vault gets no bytecode, so without this each one
    compiles the same modules again. Cached code runs, so the folder must be the user's own and
    outside the vault, which other devices and tools write to. It is also outside the state folder:
    a sandboxed client may be allowed to write there (docs/v3/DIS-ICERIK-GUVENLIGI.md), and hooks
    run outside that sandbox. Otherwise nothing changes."""
    _CACHE[0] = None
    if not state or sys.flags.dont_write_bytecode:  # python -B or PYTHONDONTWRITEBYTECODE
        return False
    try:
        if not os.path.isabs(state) or not _own_folder(state):
            return False
        base = os.path.realpath(state)
        if os.path.basename(os.path.dirname(base)) == 'beyin-v3':  # default <base>/beyin-v3/<vault key>
            base = os.path.dirname(base)
        folder = base + '-modules'
        for vault in vaults:
            root = os.path.normcase(os.path.realpath(vault))
            try:
                if os.path.normcase(os.path.commonpath((folder, root))) == root:
                    return False
            except ValueError:  # another drive on Windows
                continue
        try:
            os.mkdir(folder, 0o700)
        except FileExistsError:
            pass
        if not _own_folder(folder):
            return False
    except (OSError, ValueError):
        return False
    _CACHE[0] = folder
    return True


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
