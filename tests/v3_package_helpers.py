"""Offline product fixture helpers. Never downloads a release or reads user state."""
import contextlib
from functools import cache
import hashlib
import importlib.util
import io
from itertools import chain, count
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import weakref
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / 'scripts/install_v3.py'
BUILDER = ROOT / 'scripts/build_v3_release.py'


def windows_runtime_env():
    """Variables Windows needs even in a cleared test environment. Without SYSTEMROOT,
    ssl.SSLContext() fails on Python 3.14 (OpenSSL 3.5): '[SSL] unknown error (0xa080024)'.
    Without SystemDrive and ProgramData, Windows COM/Shell runtimes leak literal '%SystemDrive%'
    directories into cwd when resolving shell caches."""
    keys = ('SYSTEMROOT', 'WINDIR', 'SystemDrive', 'ProgramData', 'SYSTEMDRIVE', 'PROGRAMDATA')
    return {key: os.environ[key] for key in keys if key in os.environ}


# Every BEYIN_* variable is a user setting or a hook flag (BEYIN_V3_SKIP, BEYIN_JEV_DISABLE,
# BEYIN_V3_FILTER_HARNESS_TURNS, BEYIN_V3_NO_RECEIPT_REMINDER, BEYIN_UPDATES_OFF, ...). A suite run
# from a configured shell or an agent session must not inherit them. Only the values the suite
# itself inherited are dropped: one a test sets in os.environ (BEYIN_PYTHON for a missing
# interpreter) still reaches its child, as does one passed explicitly.
# CLAUDE_CODE_SESSION_ID / ANTIGRAVITY_CONVERSATION_ID / PI_SESSION_ID / CODEX_THREAD_ID / OPENCODE_SESSION_ID
# name the agent running the suite; a CLI write in a fixture must not open that session's receipt-reminder window (#212).
# CLAUDE_CODE_ENTRYPOINT / CLAUDE_CODE_SESSION_ATTENDED tell the hook which client runs it; T3 Code's defer the reminder (#4286).
USER_ENV_PREFIX = 'BEYIN_'
_INHERITED = {key: value for key, value in os.environ.items()
              if key.upper().startswith(USER_ENV_PREFIX)
              or key.upper() in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID', 'CODEX_THREAD_ID',
                                 'OPENCODE_SESSION_ID', 'CLAUDE_CODE_ENTRYPOINT', 'CLAUDE_CODE_SESSION_ATTENDED')}


def inherited_env(**extra):
    """The current environment without the user Beyin settings the suite inherited, plus extra."""
    env = {key: value for key, value in os.environ.items() if _INHERITED.get(key) != value}
    env.update(extra)
    return env


def clean_environ(**extra):
    """In-process counterpart of inherited_env: a patch.dict for os.environ (start/stop or with)."""
    return patch.dict(os.environ, inherited_env(**extra), clear=True)


_PY_LAUNCHER = None  # the folder py_launcher() puts on every PATH


def isolated_path(*first):
    """PATH for a cleared test environment: the given folders, then os.defpath. Windows adds
    its own folders because cmd.exe resolves AutoRun commands (doskey) through PATH alone;
    never the PowerShell folder, which installed commands must name by absolute path."""
    entries = [str(folder) for folder in first]
    if sys.platform == 'win32':
        win = os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or r'C:\Windows'
        entries.extend([os.path.join(win, 'System32'), win])
        if _PY_LAUNCHER:
            entries.append(_PY_LAUNCHER)
    return os.pathsep.join(entries + [os.defpath])


@contextlib.contextmanager
def py_launcher():
    """A machine with the Windows py launcher, for this process and for every isolated_path. The real one
    is in C:\\Windows only when Python was installed for all users; a per-user one is in a folder that also
    holds other tools, and Conda, uv and Scoop bring none. The stand-in is found, never run."""
    global _PY_LAUNCHER
    with tempfile.TemporaryDirectory(prefix='v3-py-launcher-') as folder:
        Path(folder, 'py.exe').touch()
        with patch.dict(os.environ, PATH=folder + os.pathsep + os.environ.get('PATH', '')):
            _PY_LAUNCHER = folder
            try:
                yield
            finally:
                _PY_LAUNCHER = None


def isolated_env(home):
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    env = {'HOME': str(home), 'USERPROFILE': str(home), 'APPDATA': str(home / 'appdata'),
           'LOCALAPPDATA': str(home / 'localappdata'), 'TEMP': str(home), 'TMP': str(home),
           'PATH': isolated_path(Path(sys.executable).parent),
           'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONIOENCODING': 'utf-8', 'BEYIN_V3_NO_SPAWN': '1'}
    env.update(windows_runtime_env())
    return env


def _user_state_roots(original):
    """Every machine-local Beyin state root default_state can name for this user (any OS branch)."""
    home, roots = Path.home(), []
    for base in (home / 'Library/Application Support', home / 'AppData/Local', home / '.local/state',
                 os.environ.get('LOCALAPPDATA'), os.environ.get('XDG_STATE_HOME')):
        if base:
            roots.append(Path(base) / 'beyin-v3')
    roots.append(Path(original(Path('probe-vault'))).parent)
    spelled = []
    for root in roots:
        for form in (root, root.resolve()):
            text = os.path.normcase(os.path.abspath(form))
            if text not in spelled:
                spelled.append(text)
    return spelled


_TEST_STATE_HOME = None


def isolate_user_state(module):
    """Point module.default_state's user state root at one temporary root for this process.

    Yakala card locks live beside the per-vault state folders, in the parent of default_state,
    even when a caller passes another --state (aliases of one vault must share one lock). Every
    temporary test vault has a new inode, so without this each run left zero-byte
    yakala-card-locks/vault-<dev>-<ino>.lock files in the user's real state root. Only paths under
    the roots captured at install time move; a test that sets HOME, LOCALAPPDATA or XDG_STATE_HOME
    to its own folder still gets that folder. The per-vault basename is kept, so different
    spellings of one vault still share a lock. Idempotent; patch.object over it still works.
    """
    global _TEST_STATE_HOME
    current = module.default_state
    if getattr(current, '_beyin_test_isolated', False):
        return current
    if _TEST_STATE_HOME is None:
        _TEST_STATE_HOME = tempfile.TemporaryDirectory(prefix='beyin-v3-test-state-')
    target = Path(_TEST_STATE_HOME.name).resolve() / 'beyin-v3'
    roots = _user_state_roots(current)

    def default_state(vault):
        path = Path(current(vault))
        for form in (path, path.resolve()):
            text = os.path.normcase(os.path.abspath(form))
            for root in roots:
                if text == root or text.startswith(root.rstrip(os.sep) + os.sep):
                    return target / os.path.relpath(text, root)
        return path

    default_state.__wrapped__ = current
    default_state._beyin_test_isolated = True
    default_state._beyin_test_root = target
    module.default_state = default_state
    return default_state


# Seconds before a child process counts as hung. This is a guard, never a measurement: Windows CI
# runners have stalled a healthy installer past 60 s, so a test that measures time sets its own limit.
HANG_GUARD = 300


def run_python(script, args, cwd, env, payload=None, timeout=HANG_GUARD):
    return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=cwd, env=env,
                          input=json.dumps(payload).encode('utf-8') if payload is not None else None,
                          capture_output=True, timeout=timeout)


# Runs a script while sys.executable names another file, as when a Python that is removed later runs it.
_AS_PYTHON = ('import runpy, sys; sys.executable = sys.argv[1]; del sys.argv[:2]; '
              'runpy.run_path(sys.argv[0], run_name="__main__")')


def run_as_python(python, script, args, cwd, env):
    """The result of `script` run by an interpreter that will be gone: what it writes names `python`."""
    return subprocess.run([sys.executable, '-c', _AS_PYTHON, str(python), str(script), *map(str, args)],
                          cwd=cwd, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=HANG_GUARD)


def patient_hook(folder, hook):
    """A launcher in `folder` for the script `hook` whose waits outlast a stalled runner.

    The hook answers within HOOK_BUDGET (3.8 s) by leaving context out. A test about what it says
    must not depend on how fast the runner started Python; a test about the budget runs `hook`."""
    hook = Path(hook)
    launcher = Path(folder) / 'patient_hook.py'
    launcher.write_text(f'''import sys
sys.path.insert(0, {str(hook.parent)!r})
import beyin_v3_hook as hook
import beyin_v3_jev as advisor
hook.HOOK_BUDGET = hook.SYNC_WAIT = 60
auto_context = advisor.auto_context
advisor.auto_context = lambda *args, **kwargs: auto_context(*args, **dict(kwargs, timeout_cap=60))
# The provider's own limit (8 s for Laya) also runs while the hook checks its sources, before anything is sent.
load_config = advisor.client.load_config
advisor.client.load_config = lambda *args, **kwargs: dict(load_config(*args, **kwargs), timeout=60.0)
sys.argv[0] = {str(hook)!r}
hook.run_installed()
''', encoding='utf-8')
    return launcher


def patient_install(vault):
    """patient_hook for a disposable installation whose hook runs behind a client adapter or the CLI."""
    hook = Path(vault) / '.claude/scripts/beyin_v3_hook_main.py'
    source, changed = re.subn(rb'(?m)^(HOOK_BUDGET|SYNC_WAIT) = [0-9.]+', rb'\1 = 60', hook.read_bytes())
    if changed != 2:
        raise AssertionError('The hook no longer defines HOOK_BUDGET and SYNC_WAIT as expected')
    hook.write_bytes(source)


def unhurried_advisor(test, advisor):
    """Let auto_context decide on a stalled runner; a test about its time limit passes timeout_cap."""
    for limits, values in ((advisor.auto_context.__kwdefaults__, dict(timeout_cap=60.0)),
                           (advisor.client.DEFAULTS, dict(timeout=10))):  # 10 s: the longest allowed
        patcher = patch.dict(limits, values)
        patcher.start()
        test.addCleanup(patcher.stop)


# Read before any test points tempfile.tempdir at its own folder.
_TEMP = tempfile.gettempdir()


class ScratchDirectory(tempfile.TemporaryDirectory):
    """TemporaryDirectory whose path comes back for the next test of this process.

    An installation names its vault and state by absolute path in hooks, launchers, manifests and
    checksums, so a copy of one is valid only where it was made. A test class that asks for the same
    path in every setUp lets run_installer() copy the first installation instead of repeating it.
    The folder itself is new and empty each time. A path still in use (two folders at once, or
    Windows has not finished deleting it) is passed over, for another known one or a new one.
    """
    _names = {}

    def __init__(self, suffix=None, prefix=None, dir=None, **options):
        super().__init__(suffix, prefix, dir, **options)
        known = self._names.setdefault((suffix, prefix, str(dir or tempfile.gettempdir())), [])
        for name in known:
            try:
                os.mkdir(name, 0o700)
            except OSError:
                continue
            os.rmdir(self.name)
            self.name = name
            self._finalizer.detach()  # it holds the first name
            self._finalizer = weakref.finalize(self, shutil.rmtree, name, ignore_errors=True)
            return
        known.append(self.name)

    def cleanup(self):
        """Delete the folder; one that holds a repeatable installation is kept for the next one."""
        key = _INSTALLED_IN.pop(os.path.realpath(self.name), None)
        if key is not None and key not in _USED:
            used = os.path.join(_STASH.name, f'used-{next(_NUMBERS)}')
            try:
                os.rename(self.name, used)
            except OSError:
                pass  # Windows: a file in it is still open, which the usual deletion below reports
            else:
                self._finalizer.detach()
                _USED[key] = used
                return
        for wait in (0.1, 0.4, 1.5, None):
            try:
                return super().cleanup()
            except OSError as exc:
                # Windows can still report a nonempty directory while a child file's deletion is pending.
                transient = isinstance(exc, PermissionError) or getattr(exc, 'winerror', None) == 145
                if os.name != 'nt' or wait is None or not transient:
                    raise
            time.sleep(wait)


_INSTALLED = {}
_STASH = None
_NUMBERS = count()
_INSTALLED_IN = {}  # the installation a ScratchDirectory in use holds
_USED = {}  # what the last finished test with this installation left of it


def _tree(root):
    """Every path below root: its kind, its time and its mode, then a link's target or a file's size."""
    found = {}
    for folder, names, files in os.walk(root):
        for name in names + files:
            path = os.path.join(folder, name)
            try:
                info = os.lstat(path)
            except FileNotFoundError:  # Git's background maintenance removed its lock since the listing
                continue
            kind = 'link' if stat.S_ISLNK(info.st_mode) else 'folder' if stat.S_ISDIR(info.st_mode) else 'file'
            found[path] = (kind, info.st_mtime_ns, info.st_mode,
                           os.readlink(path) if kind == 'link' else info.st_size if kind == 'file' else None)
    return found


def run_installer(vault, state, env, *options, cwd=ROOT, bytecode=True, timeout=HANG_GUARD, text=False,
                  errors='strict'):
    """Run the source installer; repeat an identical first installation as a copy of its result.

    A copy stands in only where the installer would do the very same work: the same command,
    environment, paths and day, below the same ScratchDirectory, over files of the same names, modes
    and bytes, and only after a real run in this process that succeeded, left all those files alone
    and wrote nowhere but in vault and state. Everything else runs the installer. A copy adds only
    what that run added; its files have an identity of their own and the times of the first
    installation. warm_installed_runtime() follows only under an environment that forbids writing
    bytecode, where no test can see an entry point write it; bytecode=False leaves it out for a test
    about the exact files of an installation.
    """
    env = dict(os.environ if env is None else env)
    args = ['--vault', str(vault), '--state', str(state), *map(str, options)]
    bytecode = bytecode and bool(env.get('PYTHONDONTWRITEBYTECODE')) and not {'--plan', '--uninstall'}.intersection(args)
    result = _run_installer(vault, state, args, env, cwd, bytecode, timeout)
    if text:
        result.stdout, result.stderr = (io.TextIOWrapper(io.BytesIO(data), 'utf-8', errors).read()
                                        for data in (result.stdout, result.stderr))
    return result


def _run_installer(vault, state, args, env, cwd, bytecode, timeout):
    global _STASH
    # macOS and Windows name the temporary folder through a link or a short name.
    vault, state = os.path.realpath(vault), os.path.realpath(state)
    root = next((name for name in map(os.path.realpath, chain.from_iterable(ScratchDirectory._names.values()))
                 if all(path.startswith(name + os.sep) for path in (vault, state))), None)
    before = _tree(root) if root else {}
    inside = {path: entry for path, entry in before.items() if (path + os.sep).startswith((vault + os.sep, state + os.sep))}
    key = None
    if root is not None and os.path.join(state, 'v3-install.json') not in before:
        now = time.time_ns()
        # An installer asks how old a leftover lock is: what the test just made is new, any other
        # time counts exactly.
        key = (tuple(args), str(cwd), bytecode, tuple(sorted(env.items())), time.strftime('%Y-%m-%d'),
               tuple(sorted((path, *entry[:1], *entry[2:], 0 <= now - entry[1] < 10 ** 10 or entry[1],
                             hashlib.sha256(Path(path).read_bytes()).hexdigest() if entry[0] == 'file' else '')
                            for path, entry in inside.items())))
    if key in _INSTALLED:
        saved, added, result = _INSTALLED[key]
        used = _USED.pop(key, None)
        _copy_paths(added if used is None else _take_back(added, saved, used, root), saved, root)
        _INSTALLED_IN[root] = key
    else:
        result = run_python(INSTALLER, args, cwd, env, timeout=timeout)
        if result.returncode:
            return result
        after = _tree(root) if key else {}
        if bytecode:
            warm_installed_runtime(vault, compile_missing=False)
        added = sorted(os.path.relpath(path, root) for path in _tree(root).keys() - before.keys()) if key else []
        if key and all(after.get(path) == entry or entry[0] == 'folder' and after.get(path, ' ')[0] == 'folder'
                       for path, entry in before.items()) and all(
                os.path.join(root, name, '').startswith((vault + os.sep, state + os.sep)) for name in added):
            if _STASH is None:
                _STASH = tempfile.TemporaryDirectory(prefix='v3-stash-', dir=_TEMP)
            saved = os.path.join(_STASH.name, str(len(_INSTALLED)))
            _copy_paths(added, root, saved)
            _INSTALLED[key] = saved, added, result
            _INSTALLED_IN[root] = key
    return subprocess.CompletedProcess(result.args, result.returncode, result.stdout, result.stderr)


def _copy_paths(names, source, target):
    """Copy these relative paths, folders before their content, with modes and times."""
    folders = []
    for name in names:
        old, new = os.path.join(source, name), os.path.join(target, name)
        if os.path.isdir(old) and not os.path.islink(old):
            os.makedirs(new, exist_ok=True)
            folders.append((old, new))
        else:
            os.makedirs(os.path.dirname(new), exist_ok=True)
            shutil.copy2(old, new, follow_symlinks=False)
    for old, new in reversed(folders):
        shutil.copystat(old, new)


def _take_back(names, saved, used, root):
    """Move what the last test left of an installation back in place; return the paths still to copy.

    To create and delete the same 170 files and folders for each test costs a Windows runner more than a
    second. Every file is compared with the saved installation (bytes, time, mode, no second name); what
    differs is copied again and what a test added is dropped, so the next test finds what a new copy gives.
    """
    missing, wanted, base = [], set(names), os.path.realpath(used)
    for top in names:
        if os.path.dirname(top) in wanted:
            continue  # moves with its folder
        below = [name for name in names if name == top or name.startswith(top + os.sep)]
        old, new = os.path.join(base, top), os.path.join(root, top)
        try:
            if os.path.realpath(os.path.dirname(old)) != os.path.dirname(old) or os.path.lexists(new):
                raise OSError('a link on the way, or the place is taken')
            left = _entries(base, top)
            right = {name for name in below if name in left and left[name] == _saved_entry(os.path.join(saved, name))}
            for name in sorted(left.keys() - right):
                path = os.path.join(base, name)
                if os.path.isdir(path) and left[name] is not None:
                    shutil.rmtree(path)
                elif os.path.lexists(path):
                    os.unlink(path)
            _copy_paths([name for name in below if not os.path.lexists(os.path.join(base, name))], saved, base)
            os.makedirs(os.path.dirname(new), exist_ok=True)
            os.rename(old, new)
            for name in reversed(below):
                if os.path.isdir(os.path.join(saved, name)):
                    shutil.copystat(os.path.join(saved, name), os.path.join(root, name))
        except OSError:
            missing += below
    shutil.rmtree(used, ignore_errors=True)
    return sorted(missing)


def _entries(base, top):
    """_entry of top and of every path below it, by the path relative to base; never through a link."""
    found, names = {}, [top] if os.path.lexists(os.path.join(base, top)) else []
    while names:
        name = names.pop()
        found[name] = entry = _entry(os.path.join(base, name))
        if isinstance(entry, int):
            names += (os.path.join(name, child) for child in os.listdir(os.path.join(base, name)))
    return found


def _entry(path):
    """What a copy of this path has to match: a folder's mode, all of a file, None for any kind of link."""
    info = os.lstat(path)
    attributes = getattr(info, 'st_file_attributes', 0)
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)) or attributes & 0x400:  # a reparse point
        return None
    if stat.S_ISDIR(info.st_mode):
        return info.st_mode
    return (info.st_mode, info.st_mtime_ns, info.st_nlink, attributes,
            hashlib.sha256(Path(path).read_bytes()).digest())


@cache
def _saved_entry(path):
    return _entry(path) or 'a link is always copied'


def install(vault, state, env):
    # Update scenarios deliberately begin from a fixed synthetic release. Source installs
    # without this helper still use VERSION, which is covered by the installer tests.
    return run_installer(vault, state, env, '--version', '3.0.0')


@cache
def _checkout_bytecode():
    """The checkout's compiled modules (run_v3_tests.py writes them) by the hash of their source."""
    found = {}
    for folder in (ROOT / 'template/.claude/scripts', ROOT / 'scripts'):
        for path in (folder / '__pycache__').glob(f'*.{sys.implementation.cache_tag}.pyc'):
            data = path.read_bytes()
            # Flags 0b11: valid only while the source file still has the hash in bytes 8 to 16.
            if data[:4] == importlib.util.MAGIC_NUMBER and data[4:8] == b'\x03\0\0\0':
                found[data[8:16]] = data
    return found


def warm_installed_runtime(vault, compile_missing=True):
    """Compiled modules for a disposable installation, so that its calls do not compile them again.

    Beyin itself never writes bytecode into a vault. Python checks each of these files against the
    hash of its source, so an edited, updated or damaged module is still compiled from its source.
    """
    for source in (Path(vault) / '.claude/scripts').glob('*.py'):
        data = _checkout_bytecode().get(importlib.util.source_hash(source.read_bytes()))
        target = Path(importlib.util.cache_from_source(str(source)))
        if data is not None:
            try:
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(data)
            except OSError:
                pass  # a too long Windows path: only slower
        elif compile_missing:
            py_compile.compile(str(source), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)


_PACKAGES = {}


def build_package(path, version, env):
    """A release of this checkout; the builder runs once per version, later calls write its bytes."""
    path = Path(path)
    if version in _PACKAGES:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _PACKAGES[version]
        path.write_bytes(data)
        path.with_name(path.name + '.sha256').write_text(f'{hashlib.sha256(data).hexdigest()}  {path.name}\n',
                                                         encoding='utf-8')
        return path
    if not BUILDER.is_file():
        raise AssertionError('Versioned release builder not implemented')
    result = run_python(BUILDER, ['--output', path, '--version', version], ROOT, env)
    if result.returncode:
        raise AssertionError('Offline package build failed: ' + result.stderr.decode('utf-8', errors='replace'))
    _PACKAGES[version] = path.read_bytes()
    return path


def released_skills():
    """{name: text} of the skills that ride inside the installer of a built release package."""
    with ScratchDirectory() as folder:
        package = build_package(Path(folder) / 'release.zip', '3.99.0', inherited_env())
        with zipfile.ZipFile(package) as archive:
            archive.extractall(Path(folder) / 'release')
        script = Path(folder) / 'release/scripts/install_v3.py'
        spec = importlib.util.spec_from_file_location('beyin_released_installer', script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return dict(module.EMBEDDED_SKILLS)


def snapshot(root):
    root = Path(root)
    return {p.relative_to(root).as_posix(): ('symlink:' + os.readlink(p) if p.is_symlink()
            else hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(root.rglob('*')) if p.is_file() or p.is_symlink()}


def rewrite_zip(source, target, mutate):
    with zipfile.ZipFile(source) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    mutate(files)
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return Path(target)


@cache
def changed_runtime_release():
    """Build the shared update fixture once. Each test writes its own copy of these bytes."""
    def change_runtime(files):
        name = 'template/.claude/scripts/beyin_v3.py'
        files[name] += b'\n# Synthetic offline release change.\n'
        metadata = json.loads(files['manifest.json'])
        metadata['files'][name] = hashlib.sha256(files[name]).hexdigest()
        files['manifest.json'] = json.dumps(metadata).encode()

    with tempfile.TemporaryDirectory(prefix='v3-update-release-') as directory:
        base = Path(directory)
        package = build_package(base / 'release.zip', '3.0.1', isolated_env(base / 'home'))
        rewrite_zip(package, package, change_runtime)
        return package.read_bytes()


def without_hook_clock(text):
    """Compare hook content across calls without treating a minute rollover as a change."""
    return re.sub(r'(?m)^(Receipt session=[0-9a-f]{24};) now=\d{4}-\d{2}-\d{2} '
                  r'\d{2}:\d{2} [+-]\d{4}; ', r'\1 ', text, count=1)


def without_hook_client(text):
    """Compare hook content across clients: the header's `--harness` name may differ, and with it
    `budget_chars`, by exactly the difference in the name's length. Everything else must match."""
    header = re.search(r'(?m)^Receipt session=[0-9a-f]{24}; [^\n]*?--harness ([a-z]+)\.$', text)
    if not header:
        return text
    delta = len(header[1]) - len('CLIENT')
    text = text[:header.start(1)] + 'CLIENT' + text[header.end(1):]
    return re.sub(r'"budget_chars": (\d+)', lambda found: f'"budget_chars": {int(found[1]) + delta}', text)


def temp_has_change_time():
    """Whether the temporary folder's filesystem keeps a change time, asked without the code under test."""
    if os.name != 'nt':
        return True
    import ctypes
    name = ctypes.create_unicode_buffer(64)
    root = os.path.splitdrive(os.path.abspath(tempfile.gettempdir()))[0] + '\\'
    ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, len(name))
    return bool(ok) and name.value in ('NTFS', 'ReFS')
