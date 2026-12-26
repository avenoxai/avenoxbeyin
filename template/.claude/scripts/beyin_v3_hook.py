#!/usr/bin/env python3
"""Project-local lifecycle adapter; persists metadata, never transcript text."""
import sys
if __name__ == "__main__":
    # A hook lives for a fraction of a second. Looking through its objects for cycles, four more
    # times while it exits, took a sixth of that; the memory goes back with the process. Both modules are built in.
    __import__("gc").disable()
    __import__("atexit").register(__import__("gc").freeze)
if __name__ == "__main__" and sys.path and not getattr(sys.flags, "safe_path", False):
    # Python put this script's folder first on sys.path. It sits in the vault, where a stray
    # json.py or msvcrt.py must not replace the standard library: the import guard makes the
    # folder serve only Beyin's own modules. The guard is read from this folder by path, so a
    # copy elsewhere on sys.path cannot stand in for it. Guarded, the folder stays first and this
    # vault's runtime wins over a Beyin copy on PYTHONPATH; without the guard it goes last.
    def _guarded(folder):
        guard = type(sys)("beyin_v3_import_guard")
        guard.__file__ = __import__("os").path.join(folder, "beyin_v3_import_guard.py")
        with open(guard.__file__, "rb") as source:  # no bytecode cache in the vault
            exec(compile(source.read(), guard.__file__, "exec", dont_inherit=True), guard.__dict__)
        if guard.protect(folder) is not True:
            return False
        try:  # reuse compiled modules between prompts, from a folder next to the default state root
            path = __import__("os").path
            options = {name: sys.argv[sys.argv.index(name) + 1] for name in ("--state", "--vault")}
            guard.cache_in(options["--state"], options["--vault"], path.dirname(path.dirname(folder)))
        except Exception:
            pass  # without the cache every process compiles its modules, as before
        sys.modules["beyin_v3_import_guard"] = guard
        return True
    _folder = sys.path.pop(0)
    try:
        _first = _guarded(_folder)
    except Exception:  # run alone, outside the installed folder, or a folder from before the guard
        _first = False
    if _first:
        sys.path.insert(0, _folder)
    else:
        sys.path.append(_folder)
    del _guarded, _folder, _first


def _main_code():
    """The compiled beyin_v3_hook_main.py, which runs below as this module, with this __file__.

    Python compiles the file a client starts before it runs a line of it: on every event, and again in
    every worker. This file is therefore only the start. The adapter itself is some 200 KB, and like every
    other Beyin module it comes compiled from the cache when there is one. It stays one module
    (`beyin_v3_hook`, or __main__ for a client), so nothing that imports, patches or starts it changes."""
    path = __import__("os").path
    source = path.join(path.dirname(path.realpath(__file__)), "beyin_v3_hook_main.py")
    guard = sys.modules.get("beyin_v3_import_guard")
    if hasattr(guard, "code_of"):
        return guard.code_of(source)
    with open(source, "rb") as stream:
        return compile(stream.read(), source, "exec", dont_inherit=True)


try:
    _code = _main_code()
except FileNotFoundError as _missing:
    # An update or rollback replaces the runtime one file at a time. Until it is finished this gives the
    # answer that changes nothing, as run_installed does for any other missing part; without a pending
    # journal the missing file is an error.
    if __name__ != "__main__":  # callers go on without the hook on an ImportError
        raise ImportError(f"Beyin file missing: {_missing.filename}", name=__name__) from _missing
    _named = dict(zip(sys.argv[1:], sys.argv[2:]))
    if not __import__("os").path.lexists(_named.get("--state", "") + "/update-journal.json"):
        raise
    print('{"decision":"stop"}' if (_named.get("--harness"), _named.get("--event")) == ("antigravity", "Stop") else "{}")
    sys.exit(0)
exec(_code, globals())
del _code, _main_code
