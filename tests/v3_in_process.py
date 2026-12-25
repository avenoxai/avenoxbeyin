"""Run the installer and an installed beyin.py in the test process, for tests about files and messages.

A Windows runner needs a third of a second and more for each new Python. What a test says about the process
itself (exit code, encoding, environment, hooks as a client starts them) stays with run_python().
"""
import contextlib
import gc
import importlib
import importlib.machinery
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import traceback
import types
from unittest import mock

from v3_package_helpers import INSTALLER, ROOT, run_installer, run_python

_COMPILED = {}  # compiled code only; every call still runs it in new modules
_CHECKOUT = os.path.normcase(str(ROOT))
# Before any test adds a scripts folder: the import path a new process has without this checkout.
_IMPORT_PATH = [entry for entry in sys.path
                if entry and not os.path.normcase(os.path.abspath(entry)).startswith(_CHECKOUT)]
_PREFLIGHTED = set()  # releases whose full update has passed in a process of its own


def _compiled(compile_source, source, path):
    key = bytes(source), str(path)
    if key not in _COMPILED:
        _COMPILED[key] = compile_source()
    return _COMPILED[key]


@contextlib.contextmanager
def fresh_runtime(cwd, env, folder=None):
    """What a new Python process gives a Beyin script: its environment and folder, no Beyin module
    loaded, no import path into this checkout. Everything is put back afterwards."""
    def beyin(name):
        return name.startswith('beyin') or name == '__main__'

    modules = {name: module for name, module in sys.modules.items() if beyin(name)}
    kept = {name: getattr(sys, name) for name in ('argv', 'path', 'path_hooks', 'dont_write_bytecode', 'pycache_prefix')}
    finders, folder_before, temporary, umask = dict(sys.path_importer_cache), os.getcwd(), tempfile.tempdir, os.umask(0)
    os.umask(umask)
    loader = importlib.machinery.SourceFileLoader
    compile_source = loader.source_to_code
    running = set(threading.enumerate())

    def source_to_code(self, data, path, *args, **options):
        return _compiled(lambda: compile_source(self, data, path, *args, **options), data, path)
    try:
        for name in modules:
            del sys.modules[name]
        sys.path, sys.path_hooks = ([str(folder)] if folder else []) + _IMPORT_PATH, list(sys.path_hooks)
        sys.dont_write_bytecode = bool(env.get('PYTHONDONTWRITEBYTECODE'))
        tempfile.tempdir = None
        importlib.invalidate_caches()  # files changed within one tick of the folder's clock
        os.chdir(cwd)
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(loader, 'source_to_code', source_to_code):
            yield
            for thread in set(threading.enumerate()) - running:  # a process ends its own late readers
                thread.join(60)
    finally:
        os.chdir(folder_before)
        os.umask(umask)
        tempfile.tempdir = temporary
        for name, value in kept.items():
            setattr(sys, name, value)
        for name in [name for name in sys.modules if beyin(name)]:
            del sys.modules[name]
        sys.modules.update(modules)
        sys.path_importer_cache.clear()
        sys.path_importer_cache.update(finders)
        gc.collect()  # Windows cannot delete a file that a dropped module still holds open


def run_here(script, args, cwd, env, payload=None, prepare=None, timeout=None):
    """run_python() without the process, for a test about files and messages: the script runs as
    __main__ in a fresh_runtime() with streams of its own and answers with the same kind of result."""
    script = Path(script)
    source = script.read_bytes()
    main = types.ModuleType('__main__')
    main.__file__ = str(script)
    data = json.dumps(payload).encode('utf-8') if payload is not None else b''
    # As in a child under PYTHONIOENCODING=utf-8, with the line ends of this system.
    stdin, stdout, stderr = (io.TextIOWrapper(io.BytesIO(raw), 'utf-8', errors, write_through=True)
                             for raw, errors in ((data, 'strict'), (b'', 'strict'), (b'', 'backslashreplace')))
    code = 0
    with fresh_runtime(cwd, env, script.parent), mock.patch.multiple(sys, stdin=stdin, stdout=stdout, stderr=stderr):
        sys.argv = [str(script), *map(str, args)]
        sys.modules['__main__'] = main
        try:
            if prepare:
                prepare()
            exec(_compiled(lambda: compile(source, str(script), 'exec', dont_inherit=True), source, script), main.__dict__)
        except SystemExit as stop:
            code = stop.code
            if code is not None and not isinstance(code, int):
                print(code, file=stderr)
                code = 1
        except Exception:
            traceback.print_exc(file=stderr)
            code = 1
        main.__dict__.clear()
    return subprocess.CompletedProcess([sys.executable, str(script), *map(str, args)], code or 0,
                                       stdout.buffer.getvalue(), stderr.buffer.getvalue())


def install_here(vault, state, env, *options, cwd=ROOT, text=False, repeated=True):
    """run_installer() with only its first installation (a process, or a copy of what one made); every
    other run happens here. Without compiled modules, as nothing starts the installed scripts often.
    repeated=False: no other test installs over these files, so a first installation runs here too."""
    if not repeated or (Path(state) / 'v3-install.json').exists() or {'--plan', '--uninstall'}.intersection(options):
        return as_text(run_here(INSTALLER, ['--vault', vault, '--state', state, *options], cwd, env), text)
    return run_installer(vault, state, env, *options, cwd=cwd, bytecode=False, text=text)


def as_text(result, wanted=True):
    if wanted:
        result.stdout, result.stderr = (data.decode('utf-8').replace('\r\n', '\n')
                                        for data in (result.stdout, result.stderr))
    return result


def beyin_here(vault, env, *args):
    """The installed beyin.py in this process. The first update to a release is a real process; the
    next ones unpack it without compiling it and starting its four synthetic commands once more."""
    vault, prepare = Path(vault), None
    if 'update' in args and '--package' in args:
        release = Path(args[args.index('--package') + 1]).read_bytes()
        if release not in _PREFLIGHTED:
            done = run_python(vault / 'beyin.py', args, vault, env)
            if not done.returncode and json.loads(done.stdout)['status'] != 'noop':
                _PREFLIGHTED.add(release)
            return done

        def prepare():
            scripts = str(vault / '.claude/scripts')
            sys.path.insert(0, scripts)
            import beyin_v3_update as updater
            sys.path.remove(scripts)
            updater._preflight = unpack

    def unpack(stage, files):
        for name, data in files.items():
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            (stage / name).write_bytes(data)
    return run_here(vault / 'beyin.py', args, vault, env, prepare=prepare)
