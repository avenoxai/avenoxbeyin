"""User-scoped command that opens a native client inside the selected vault."""
import errno
from contextlib import contextmanager
import hashlib
import importlib.util
import io
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

try:
    from beyin_v3_files import about, explain
except ImportError:  # not beside this module: an interrupted update, or a load by path
    from contextlib import nullcontext as about

    def explain(_exc):
        return {}

CLIENTS = ('agy', 'claude', 'codex', 'hermes', 'pi', 'opencode', 'omp', 'kiro-cli')
MODES = {'codex': {'read-only': ['--sandbox', 'read-only'], 'workspace-write': ['--sandbox', 'workspace-write']},
         'claude': {'plan': ['--permission-mode', 'plan'], 'default': ['--permission-mode', 'default']}}


def directories():
    home = Path.home()
    base = home / ('.local/bin' if os.name != 'nt' else 'AppData/Local/Beyin/bin')
    return base, base.parent / 'beyin-launcher.json'


def _norm_windows_path(entry):
    cleaned = entry.strip().strip('"').strip()
    if not cleaned:
        return ''
    return ntpath.normcase(ntpath.normpath(ntpath.expandvars(cleaned)))


def register_windows_path(registry, directory, data, config, remove=False):
    with registry.CreateKey(registry.HKEY_CURRENT_USER, 'Environment') as key:
        try:
            value, kind = registry.QueryValueEx(key, 'Path')
            existed = True
        except FileNotFoundError:
            value, kind, existed = '', registry.REG_EXPAND_SZ, False
        parts = value.split(';') if value else []
        target = _norm_windows_path(str(directory))
        if remove:
            remaining = [part for part in parts if _norm_windows_path(part) != target]
            if len(remaining) == len(parts):
                return
            parts = remaining
            if not parts and not data.get('had_registry_path', True):
                registry.DeleteValue(key, 'Path')
                return
        elif any(_norm_windows_path(part) == target for part in parts):
            return
        else:
            parts.append(str(directory))
            data['path_setup'] = 'windows'
            data.setdefault('had_registry_path', existed)
            save(config, data)
        registry.SetValueEx(key, 'Path', 0, kind, ';'.join(parts))


def update_path(directory, data, config, remove=False):
    if not remove and not data.get('path_setup'):
        if os.name == 'nt':
            target = _norm_windows_path(str(directory))
            if any(_norm_windows_path(item) == target for item in os.get_exec_path()):
                return
        elif str(directory) in os.get_exec_path():
            return
    if os.name == 'nt':
        import winreg
        register_windows_path(winreg, directory, data, config, remove)
        return
    shell = Path(os.environ.get('SHELL', 'sh')).name
    profiles = {'zsh': '.zshrc', 'bash': '.bashrc', 'fish': '.config/fish/config.fish', 'sh': '.profile'}
    profile = data.get('path_setup') or profiles.get(shell)
    if profile not in profiles.values():
        raise ValueError('PATH kurulumu için desteklenen kabuklar: bash, zsh, fish, sh')
    path = Path.home() / profile
    block = ('\n# Beyin user launcher\n' + ('fish_add_path --path --append "$HOME/.local/bin"' if
             profile == profiles['fish'] else 'export PATH="$PATH:$HOME/.local/bin"') + '\n').encode()
    current = path.read_bytes() if path.exists() else b''
    if remove:
        if current.count(block) == 1:
            # The block publishes the whole folder, which other installers (pipx, uv, native agent
            # CLIs) share and may rely on instead of adding their own line. While the folder holds
            # anything besides Beyin's command and temp files, the block (and a profile Beyin
            # created) stays and becomes the user's. An unreadable folder counts as shared.
            try:
                shared = any(name != 'beyin' and name != '.DS_Store' and not name.startswith('.beyin-launcher-')
                             for name in os.listdir(directory))
            except FileNotFoundError:
                shared = False
            except OSError:
                shared = True
            if shared:
                print('PATH kaydı korundu: ' + str(directory) + ' klasöründe başka komutlar da var. '
                      'Gerekmiyorsa ' + str(path) + ' içindeki "# Beyin user launcher" bloğunu silebilirsiniz.',
                      file=sys.stderr)
                return 'shared'
            # The block's leading newline may end the user's last line; a line added after the
            # block then needs it back. Nothing after the block: the profile returns byte for byte.
            head, tail = current.split(block)
            remaining = head + (b'\n' if head and tail and not head.endswith(b'\n') else b'') + tail
            if not remaining and data.get('created_profile'):
                _files().remove_file(path)
            else:
                # One rename: an interrupted removal leaves the profile as it was, block included,
                # and a rerun finishes it. A symlinked profile keeps its link and its mode.
                target = path.resolve()
                write_file(target, remaining, mode=target.stat().st_mode & 0o7777)
    elif block not in current:
        path.parent.mkdir(parents=True, exist_ok=True)
        data['path_setup'] = profile
        # A link whose target is missing still belongs to the user: never record it as ours.
        data.setdefault('created_profile', not os.path.lexists(path))
        save(config, data)
        with path.open('ab') as stream:
            stream.write(block)


def runnable(path):
    """True for an executable file; a candidate the user cannot look at is simply not one.

    Python 3.11's pathlib raises PermissionError for a file inside an untraversable PATH entry
    (another user's bin folder, a folder macOS privacy settings deny); shutil.which skips it."""
    try:
        return os.path.isfile(path) and os.access(path, os.X_OK)
    except (OSError, ValueError):
        return False


def native(client, suffixes=None):
    # Only absolute PATH entries. On Windows shutil.which may implicitly search cwd.
    for item in os.get_exec_path():
        folder = Path(item.strip().strip('"'))
        if not folder.is_absolute() or folder == Path.cwd():
            continue
        for suffix in suffixes or (('.exe', '.cmd', '.bat') if os.name == 'nt' else ('',)):
            path = folder / (client + suffix)
            if runnable(path):
                return path
    raise ValueError(f'{client} PATH üzerinde bulunamadı')


def path_command(name):
    """A `name` command a shell would run from an absolute PATH entry, or None.

    shutil.which also looks in the current folder on Windows, and launcher install runs from
    the vault, whose own beyin.py would count as a command when PATHEXT lists .PY."""
    suffixes = ('',)
    if os.name == 'nt':
        pathext = [ext.strip() for ext in (os.environ.get('PATHEXT') or '.COM;.EXE;.BAT;.CMD').split(';')]
        suffixes = tuple(dict.fromkeys([ext for ext in pathext if ext] + ['.ps1']))
    for item in os.get_exec_path():
        folder = Path(item.strip().strip('"'))
        if not folder.is_absolute():
            continue
        for suffix in suffixes:
            path = folder / (name + suffix)
            if runnable(path):
                return path
    return None


def client_environment():
    """The client's environment: on Windows no bare command name resolves from the vault.

    The client runs with the vault as current folder. cmd.exe running a .cmd shim, and Windows
    process lookups in the client's own children, would otherwise try that folder first."""
    if os.name != 'nt':
        return None
    env = {key: value for key, value in os.environ.items() if key.upper() != 'NODEFAULTCURRENTDIRECTORYINEXEPATH'}
    env['NoDefaultCurrentDirectoryInExePath'] = '1'
    return env


# npm's cmd-shim emits these fixed commands for unmodified global Windows shims.
# Match the entire program so a hand-edited shim keeps its own behavior.
_NPM_HEADER = ['@echo off', 'goto start', ':find_dp0', 'set dp0=%~dp0', 'exit /b',
               ':start', 'setlocal', 'call :find_dp0']
_NPM_NODE = [r'if exist "%dp0%\node.exe" (', r'set "_prog=%dp0%\node.exe"', ') else (',
             'set "_prog=node"', 'set pathext=%pathext:;.js;=;%', ')']
_NPM_NODE_EXEC = 'endlocal & goto #_undefined_# 2>nul || title %comspec% & "%_prog%"'


def npm_program(shim):
    """Return the executable argv prefix for a recognized npm shim and matching package bin."""
    if shim.suffix.lower() != '.cmd' or shim.stat().st_size > 8192:
        return None
    try:
        body = shim.read_bytes().decode('utf-8-sig')
    except UnicodeDecodeError:
        return None
    lines = [line.strip().lower() for line in body.splitlines() if line.strip()]
    if lines[:-1] not in (_NPM_HEADER, _NPM_HEADER + _NPM_NODE):
        return None
    uses_node = lines[:-1] != _NPM_HEADER
    last = [line.strip() for line in body.splitlines() if line.strip()][-1]
    prefix = re.escape(_NPM_NODE_EXEC) + r'\s+' if uses_node else ''
    target = re.fullmatch(prefix + r'"%dp0%\\(node_modules\\[^"]+)"\s+%\*', last, re.I)
    if not target:
        return None
    parts = PureWindowsPath(target[1]).parts
    if len(parts) < 3:
        return None
    package_end = 3 if parts[1].startswith('@') else 2
    if len(parts) <= package_end or '..' in parts:
        return None
    package = shim.parent.joinpath(*parts[:package_end])
    script = shim.parent.joinpath(*parts)
    try:
        manifest = json.loads((package / 'package.json').read_text(encoding='utf-8-sig'))
        bins = manifest['bin']
        # npm accepts a string for a package's single command, named after the package.
        if isinstance(bins, str):
            bins = {manifest['name'].split('/')[-1]: bins}
        relative = PureWindowsPath(bins[shim.stem])
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if relative != PureWindowsPath(*parts[package_end:]) or not script.is_file():
        return None
    if not uses_node:
        return [str(script)] if script.suffix.lower() == '.exe' else None
    node = shim.parent / 'node.exe'
    return [str(node if node.is_file() else native('node', ('.exe',))), str(script)]


def wrapper(vault):
    args = [sys.executable, '-I', str(vault / 'beyin.py'), 'user-launch']
    if os.name != 'nt':
        import shlex
        return ('#!/bin/sh\nexec ' + shlex.join(args) + ' "$@"\n').encode()
    # The console stub shipped with CPython's bundled pip accepts argv without cmd.exe.
    import platform
    import sysconfig
    import zipfile
    arch = '64-arm' if platform.machine().upper() == 'ARM64' else ('64' if sys.maxsize > 2**32 else '32')
    relative = f'pip/_vendor/distlib/t{arch}.exe'
    bundled = Path(sysconfig.get_path('stdlib')) / 'ensurepip/_bundled'
    for wheel in bundled.glob('pip-*.whl'):
        with zipfile.ZipFile(wheel) as bundle:
            if relative in bundle.namelist():
                stub = bundle.read(relative)
                break
    else:
        installed = Path(sysconfig.get_path('purelib')) / relative
        if not installed.is_file():
            raise ValueError('Windows komutu için Python kurulumunda pip/ensurepip konsol başlatıcısı gerekli. '
                             'Python kurucusunda pip seçeneğini etkinleştirip launcher install komutunu yineleyin.')
        stub = installed.read_bytes()
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        source = 'import runpy, sys\nsys.argv = ' + repr([str(vault / 'beyin.py'), 'user-launch']) + \
                 ' + sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name="__main__")\n'
        archive.writestr(zipfile.ZipInfo('__main__.py'), source)
    return stub + ('#!"' + sys.executable + '" -I\n').encode() + data.getvalue()


def _files():
    """beyin_v3_files, also where this module was loaded by its path, without its folder on sys.path."""
    def load(name):
        try:
            return importlib.import_module(name)
        except ImportError:
            spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    try:
        return load('beyin_v3_files')
    except FileNotFoundError:  # interrupted update, rollback
        return SimpleNamespace(write_file=lambda path, data, **_: load('beyin_v3_update').atomic(path, data),
                               remove_file=lambda path: Path(path).unlink(missing_ok=True))


def write_file(path, content, create=False, mode=0o600):
    if not create:
        _files().write_file(path, content, mode=mode)
        return
    import tempfile
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix='.beyin-launcher-')
    tmp = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.chmod(0o700)
        if not hasattr(os, 'link'):  # Termux CPython has no os.link; same as a volume without hard links
            raise OSError(errno.ENOSYS, 'hard links are not available on this platform')
        os.link(tmp, path)  # never replaces a command that is already there
    finally:
        _files().remove_file(tmp)


def save(path, data):
    write_file(path, (json.dumps(data, ensure_ascii=False) + '\n').encode())


@contextmanager
def settings_lock(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / 'beyin-launcher.lock').open('a+b') as lock:
        lock.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def vault_gone(path):
    """True only when nothing is at the recorded vault path any more: it was renamed, moved or deleted.
    A path that cannot be checked (another disk, no permission) proves nothing."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError, TypeError):
        return False
    return False


def same_vault(path, vault):
    """The recorded path is this folder: spelled the same, in another letter case or Unicode form on a
    volume that does not tell them apart, or through a link left at the old name."""
    try:
        return path == str(vault) or os.path.samefile(path, vault)
    except (OSError, ValueError, TypeError):
        return False


def bound_vault():
    """The vault path the user command opens; None without one or with settings that cannot be read."""
    _, config = directories()
    if not config.is_file() or config.is_symlink():
        return None
    try:
        data = json.loads(config.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None
    return data.get('vault') if isinstance(data, dict) else None


def uninstall_bound(vault, moved_from=None):
    """moved_from: the path this vault had when it was installed, once nothing is there any more."""
    bound = bound_vault()
    if same_vault(bound, vault) or (moved_from is not None and bound == moved_from and vault_gone(bound)):
        manage(vault, ['uninstall'])


def renew_bound(vault, moved_from):
    """Point the command of a vault that moved at its new path; None when it opens another vault."""
    if bound_vault() != moved_from or not vault_gone(moved_from):
        return None
    return manage(vault, ['repair'], report=False)


def manage(vault, argv, report=True):
    import argparse
    parser = argparse.ArgumentParser(prog='beyin launcher')
    parser.add_argument('action', choices=('install', 'status', 'configure', 'repair', 'uninstall'), nargs='?', default='status')
    parser.add_argument('--default', choices=CLIENTS)
    parser.add_argument('--add-path', action='store_true', help='Kullanıcının kabuk PATH ayarına ekle')
    parser.add_argument('--client', choices=CLIENTS)
    parser.add_argument('--permission', help='inherit, codex: read-only/workspace-write, claude: default/plan')
    opt = parser.parse_args(argv)
    directory, config = directories()
    if opt.action == 'status':
        return manage_locked(vault, opt, directory, config, report)
    with settings_lock(config.parent):
        return manage_locked(vault, opt, directory, config, report)


def manage_locked(vault, opt, directory, config, report):
    command = directory / ('beyin.exe' if os.name == 'nt' else 'beyin')
    if config.is_symlink():
        raise ValueError('Mevcut ayar dosyası korundu: ' + str(config))
    exists = config.is_file()
    with about(config):
        data = json.loads(config.read_text(encoding='utf-8-sig')) if exists else {}
        if not isinstance(data, dict):
            raise ValueError('Kullanıcı ayarı okunamadı: ' + str(config))
    # A vault that is gone from its recorded path cannot be opened by the command any more, so the
    # settings are free for the vault the user stands in: the same one renamed, or another one.
    moved = exists and not same_vault(data.get('vault'), vault)
    if moved and not vault_gone(data.get('vault')):
        raise ValueError('Mevcut kullanıcı ayarı başka bir kasaya ait: ' + str(data.get('vault')) + ' (' + str(config) + ')')
    if opt.action == 'status':
        report = {'installed': exists and command.is_file(), 'command': str(command), **data}
        if moved:
            report.update(vault_missing=True, hint='Kayıtlı kasa artık bu yolda değil. Komutu bu kasaya bağlamak için: '
                          'beyin.py launcher repair')
        print(json.dumps(report, ensure_ascii=False))
        return 0
    if moved and opt.action == 'configure':
        raise ValueError('Kayıtlı kasa artık yerinde değil: ' + str(data.get('vault')) + '. Önce beyin.py launcher repair çalıştırın.')
    if opt.action != 'install' and not exists:
        raise ValueError('Önce launcher install --default ile kurun')
    if opt.action == 'install' and not (opt.default or data.get('default')):
        raise ValueError('--default gerekli')
    # An interrupted takeover leaves the new command beside the old settings: that one is Beyin's too.
    if command.is_symlink() or (command.exists() and (not exists or
            hashlib.sha256(command.read_bytes()).hexdigest() != data.get('sha256')) and
            not (moved and command.read_bytes() == wrapper(vault))):
        raise ValueError('Mevcut komut korundu: ' + str(command) + '. Bu dosyayı başka yere taşıyıp yeniden deneyin.')
    if opt.action == 'uninstall':
        try:
            _files().remove_file(command)
        except PermissionError as exc:
            raise ValueError('Kasada çalıştırın: py -3 beyin.py launcher uninstall') from exc
        if data.get('path_setup'):
            update_path(directory, data, config, remove=True)
        _files().remove_file(config)
        return 0
    data['vault'] = str(vault)
    data['default'] = opt.default or data['default']
    if opt.permission:
        client = opt.client or data['default']
        if opt.permission != 'inherit' and opt.permission not in MODES.get(client, {}):
            raise ValueError(f'{client} bu izin seçimini desteklemiyor')
        data.setdefault('permissions', {})[client] = opt.permission
    if opt.add_path:
        data['add_path'] = True
    if moved and command.exists():
        content = wrapper(vault)
        try:
            write_file(command, content, mode=0o700)
        except PermissionError as exc:
            raise ValueError('Kasada çalıştırın: py -3 beyin.py launcher repair') from exc
        data['sha256'] = hashlib.sha256(content).hexdigest()
        save(config, data)
    elif not command.exists():
        other = path_command('beyin')
        if not other and os.name == 'nt':
            # A dormant .cmd/.ps1 in this directory would acquire a new competitor on PATH.
            other = next((directory / ('beyin' + ext) for ext in ('.cmd', '.bat', '.com', '.ps1')
                          if os.path.lexists(directory / ('beyin' + ext))), None)
        if other:
            raise ValueError('Mevcut komut korundu: ' + str(other))
        content = wrapper(vault)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        data['sha256'] = hashlib.sha256(content).hexdigest()
        # Record ownership before publishing the complete file. Repair can resume either step.
        save(config, data)
        write_file(command, content, create=True)
    else:
        save(config, data)
    missing = None
    try:
        native(data['default'])
    except ValueError:
        # Said before the shell profile changes, so the user can still stop and pick another client.
        missing = (data['default'] + ' bu terminalin PATH ayarında bulunamadı. beyin komutu, bu istemci kurulup yeni bir '
                   'terminal açılınca çalışır. Başka istemci seçmek için: beyin.py launcher configure --default <istemci>')
        print(missing, file=sys.stderr, flush=True)
    if opt.add_path or (opt.action == 'repair' and data.get('add_path')):
        update_path(directory, data, config)
    if not report:
        return {'command': str(command), 'default': data['default'], 'path_setup': data.get('path_setup'),
                **({'client_missing': missing} if missing else {})}
    print(str(command))
    if data.get('path_setup'):
        print('Yeni oturumda beyin komutunu kullanabilirsiniz.')
    elif str(directory) not in os.get_exec_path():
        print('Kullanıcı PATH değişkenine bu klasörü ekleyin: ' + str(directory))
    return 0


def entry(vault, argv):
    # Windows' isolated Python ignores PYTHONIOENCODING and pipes otherwise use the ANSI code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure') and not stream.isatty():
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    try:
        if argv[:1] == ['launcher']:
            return manage(vault, argv[1:])
        _, config = directories()
        with about(config):
            data = json.loads(config.read_text(encoding='utf-8-sig'))
            bound = data['vault']
        if bound != str(vault):
            raise ValueError('Komut başka kasaya bağlı')
        if argv and argv[0] not in CLIENTS:
            # Project binding and external-write privacy are derived from the caller's cwd.
            return subprocess.call([sys.executable, '-I', '-X', 'utf8', str(vault / 'beyin.py'), *argv])
        with about(config):
            client = argv[0] if argv else data['default']
        if client not in CLIENTS:
            raise ValueError('Geçersiz istemci')
        mode = data.get('permissions', {}).get(client, 'inherit')
        flags = [] if mode == 'inherit' else MODES[client][mode]
        executable = native(client)
        args = [*flags, *argv[1:]]
        program = [str(executable)]
        if executable.suffix.lower() in ('.bat', '.cmd'):
            prefix = npm_program(executable)
            if prefix:
                program = prefix
            elif (any(ch in str(executable) for ch in '%!&|<>^()') or
                  any(not re.fullmatch(r'[\w ./\\:=+@,\-]*', x) for x in args)):
                raise ValueError('Özel .cmd istemcisi için bu argüman desteklenmiyor. '
                                 'İstemcinin .exe veya standart npm kurulumunu kullanın.')
        return subprocess.call([*program, *args], cwd=vault, env=client_environment())
    except (OSError, KeyError, ValueError, StopIteration) as exc:
        found = explain(exc)
        print(f'Beyin launcher: {exc}' + ('\n' + found['hint'] + '\nDosya: ' + found['file'] if found else ''), file=sys.stderr)
        return 1
