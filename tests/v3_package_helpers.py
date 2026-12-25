"""Offline product fixture helpers. Never downloads a release or reads user state."""
import compileall
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import py_compile
import re
import subprocess
import sys
import tempfile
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
USER_ENV_PREFIX = 'BEYIN_'
_INHERITED = {key: value for key, value in os.environ.items()
              if key.upper().startswith(USER_ENV_PREFIX)
              or key.upper() in ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID', 'CODEX_THREAD_ID',
                                 'OPENCODE_SESSION_ID')}


def inherited_env(**extra):
    """The current environment without the user Beyin settings the suite inherited, plus extra."""
    env = {key: value for key, value in os.environ.items() if _INHERITED.get(key) != value}
    env.update(extra)
    return env


def clean_environ(**extra):
    """In-process counterpart of inherited_env: a patch.dict for os.environ (start/stop or with)."""
    return patch.dict(os.environ, inherited_env(**extra), clear=True)


def isolated_path(*first):
    """PATH for a cleared test environment: the given folders, then os.defpath. Windows adds
    its own folders because cmd.exe resolves AutoRun commands (doskey) through PATH alone;
    never the PowerShell folder, which installed commands must name by absolute path."""
    entries = [str(folder) for folder in first]
    if sys.platform == 'win32':
        win = os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or r'C:\Windows'
        entries.extend([os.path.join(win, 'System32'), win])
    return os.pathsep.join(entries + [os.defpath])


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


def run_python(script, args, cwd, env, payload=None):
    return subprocess.run([sys.executable, str(script), *map(str, args)], cwd=cwd, env=env,
                          input=json.dumps(payload).encode('utf-8') if payload is not None else None,
                          capture_output=True, timeout=HANG_GUARD)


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


def install(vault, state, env):
    # Update scenarios deliberately begin from a fixed synthetic release. Source installs
    # without this helper still use VERSION, which is covered by the installer tests.
    return run_python(INSTALLER, ['--vault', vault, '--state', state, '--version', '3.0.0'], ROOT, env)


def warm_installed_runtime(vault):
    """Compile once for a matrix of subprocess calls against this disposable installation."""
    if not compileall.compile_dir(Path(vault) / '.claude/scripts', maxlevels=0, quiet=1,
                                  invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH):
        raise AssertionError('Could not compile the installed test runtime')


def build_package(path, version, env):
    if not BUILDER.is_file():
        raise AssertionError('Versioned release builder not implemented')
    result = run_python(BUILDER, ['--output', path, '--version', version], ROOT, env)
    if result.returncode:
        raise AssertionError('Offline package build failed: ' + result.stderr.decode('utf-8', errors='replace'))
    return Path(path)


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
