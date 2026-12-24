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
_MARKER = '.beyin-v3-modules'  # only a folder carrying this file is ever used as the cache
_MARK = b'Compiled Beyin modules, written by beyin_v3_import_guard.py. Safe to delete.\n'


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
    """Fetch this module's code through the cache folder outside the vault (_cached_code)."""
    plain = type(spec.loader)
    if plain.__name__ != 'SourceFileLoader':
        return

    class Cached(plain):
        def get_code(self, fullname):
            return _cached_code(self.path, self.get_data(self.path), self.source_to_code)

    spec.loader = Cached(spec.loader.name, spec.loader.path)


def code_of(path):
    """The code of one Beyin file that is run rather than imported, from the cache when it is on."""
    with open(path, 'rb') as stream:
        source = stream.read()

    def compiled(data, filename):
        return compile(data, filename, 'exec', dont_inherit=True)
    return _cached_code(path, source, compiled) if _CACHE[0] is not None else compiled(source, path)


def _cached_code(source_path, source, source_to_code):
    """The compiled source, read from the cache folder or compiled and stored there.

    Python's own .pyc is not used: it checks only the source's time and size, and a file cut short
    by a full disk would fail every later import. Here one hash covers the source and the stored code
    together, so an old body under a new header fails too; whatever does not match is compiled again
    and replaced."""
    try:
        import hashlib
        import marshal
        key = hashlib.sha256(repr((sys.version, sys.flags.optimize, source_path)).encode('utf-8', 'replace'))
        module = os.path.basename(source_path).removesuffix('.py')
        path = os.path.join(_CACHE[0], module + '.' + key.hexdigest()[:16] + '.bin')
        key.update(source)
        key = hashlib.sha256(key.digest())  # fixed length, so source and body cannot run together
    except Exception:
        return source_to_code(source, source_path)
    try:
        with open(path, 'rb') as stored:
            data = stored.read()
        if data[:32] == _seal(key, data[32:]):
            return marshal.loads(data[32:])
    except Exception:
        pass  # missing or unreadable: compile and try to replace it
    code = source_to_code(source, source_path)
    _store(path, key, marshal, code)
    return code


def _seal(key, body):
    """The one digest a cache file starts with: which source, and exactly which compiled body."""
    seal = key.copy()
    seal.update(body)
    return seal.digest()


def _store(path, key, marshal, code):
    """Replace one cache file atomically; a failure only means compiling again next time."""
    part = path + '.' + str(os.getpid()) + '.tmp'
    try:
        body = marshal.dumps(code)
        with open(part, 'wb') as out:
            out.write(_seal(key, body) + body)
        os.replace(part, path)
    except Exception:
        try:
            os.unlink(part)
        except OSError:
            pass


def _own_folder(path):
    """A real folder of this user that no other account can write to (Windows: only a real folder)."""
    info = os.lstat(path)
    # A Windows junction is a directory to lstat; only its reparse tag tells it apart.
    if info.st_mode & 0o170000 != 0o040000 or getattr(info, 'st_reparse_tag', 0):
        return False
    return not hasattr(os, 'getuid') or (info.st_uid == os.getuid() and not info.st_mode & 0o022)


def _marked(folder):
    """Whether this module made `folder`; a user's folder that happens to have the name did not."""
    path = os.path.join(folder, _MARKER)
    info = os.lstat(path)
    if info.st_mode & 0o170000 != 0o100000 or getattr(info, 'st_reparse_tag', 0):
        return False
    with open(path, 'rb') as marker:
        return marker.read(len(_MARK) + 1) == _MARK


def _make_folder(folder):
    """Create `folder` with its marker already inside, so no other process sees it without one."""
    part = folder + '.' + os.urandom(8).hex() + '.tmp'  # a killed process's leftover never blocks a later one
    marker = os.path.join(part, _MARKER)
    os.mkdir(part, 0o700)
    try:
        with open(marker, 'wb') as out:
            out.write(_MARK)
        os.rename(part, folder)
    except OSError:  # another hook was first, or the disk is full: the caller looks at what is there
        for remove, path in ((os.unlink, marker), (os.rmdir, part)):
            try:
                remove(path)
            except OSError:
                pass


def _default_base():
    """The folder that holds `beyin-v3/<vault key>` for this user: default_state in beyin_v3.py, without its imports."""
    if sys.platform == 'win32':
        return os.environ.get('LOCALAPPDATA', os.path.expanduser('~/AppData/Local'))
    if sys.platform == 'darwin':
        return os.path.expanduser('~/Library/Application Support')
    return os.environ.get('XDG_STATE_HOME', os.path.expanduser('~/.local/state'))


def cache_in(state, *vaults):
    """Keep compiled modules in `beyin-v3-modules`, next to the default state root; returns whether it applies.

    Nothing a client may write to can decide where compiled code is read from. A sandboxed client may
    write to the state (docs/v3/DIS-ICERIK-GUVENLIGI.md) while hooks run outside that sandbox: it could
    move `beyin-v3` to a folder it owns and leave a link, and a reinstall or the hook's own worker then
    names the state by its new, resolved path. So the state path only switches the cache on, when it is
    written as <default base>/beyin-v3/<vault key>; the folder is always the same one. For any other state
    (a custom --state, a deeper path) every process compiles its modules, as before.

    Every prompt starts a new process and the vault gets no bytecode, so without this each one
    compiles the same modules again. Cached code runs, so the folder must be the user's own and
    outside the vault, which other devices and tools write to. A folder of that name that this
    module did not make is left alone."""
    _CACHE[0] = None
    if not state or sys.flags.dont_write_bytecode:  # python -B or PYTHONDONTWRITEBYTECODE
        return False
    try:
        if not os.path.isabs(state) or not _own_folder(state):
            return False
        base = _default_base()
        root = os.path.dirname(os.path.normpath(state))
        # The installer resolves links above `beyin-v3` (a moved home folder); `beyin-v3` itself is never followed.
        if not os.path.isabs(base) or os.path.normcase(root) not in [
                os.path.normcase(os.path.join(path, 'beyin-v3')) for path in (os.path.normpath(base), os.path.realpath(base))]:
            return False
        folder = root + '-modules'
        resolved = os.path.realpath(folder)
        for vault in vaults:
            root = os.path.normcase(os.path.realpath(vault))
            try:
                if os.path.normcase(os.path.commonpath((resolved, root))) == root:
                    return False
            except ValueError:  # another drive on Windows
                continue
        if not os.path.lexists(folder):
            _make_folder(folder)
        if not _own_folder(folder) or not _marked(folder):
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
