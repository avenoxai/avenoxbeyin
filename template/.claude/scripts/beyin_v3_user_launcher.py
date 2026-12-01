"""User-scoped command that opens a native client inside the selected vault."""
import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import ntpath
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import zipfile

CLIENTS = ('agy', 'claude', 'codex', 'hermes', 'pi', 'opencode', 'omp', 'kiro-cli')
MODES = {'codex': {'read-only': ['--sandbox', 'read-only'], 'workspace-write': ['--sandbox', 'workspace-write']},
         'claude': {'plan': ['--permission-mode', 'plan'], 'default': ['--permission-mode', 'default']}}


def directories():
    home = Path.home()
    base = home / ('.local/bin' if os.name != 'nt' else 'AppData/Local/Beyin/bin')
    return base, base.parent / 'beyin-launcher.json'


def register_windows_path(registry, directory, data, config, remove=False):
    with registry.CreateKey(registry.HKEY_CURRENT_USER, 'Environment') as key:
        try:
            value, kind = registry.QueryValueEx(key, 'Path')
            existed = True
        except FileNotFoundError:
            value, kind, existed = '', registry.REG_EXPAND_SZ, False
        parts = value.split(';') if value else []
        if remove:
            if str(directory) not in parts:
                return
            parts.remove(str(directory))
            if not parts and not data.get('had_registry_path', True):
                registry.DeleteValue(key, 'Path')
                return
        elif any(ntpath.normcase(ntpath.expandvars(part)) == ntpath.normcase(str(directory)) for part in parts):
            return
        else:
            parts.append(str(directory))
            data['path_setup'] = 'windows'
            data.setdefault('had_registry_path', existed)
            save(config, data)
        registry.SetValueEx(key, 'Path', 0, kind, ';'.join(parts))


def update_path(directory, data, config, remove=False):
    if not remove and not data.get('path_setup') and str(directory) in os.get_exec_path():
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
            remaining = current.replace(block, b'', 1)
            if not remaining and data.get('created_profile'):
                path.unlink()
            else:
                path.write_bytes(remaining)
    elif block not in current:
        path.parent.mkdir(parents=True, exist_ok=True)
        data['path_setup'] = profile
        data.setdefault('created_profile', not path.exists())
        save(config, data)
        with path.open('ab') as stream:
            stream.write(block)


def native(client):
    # Only absolute PATH entries. On Windows shutil.which may implicitly search cwd.
    for item in os.get_exec_path():
        folder = Path(item)
        if not folder.is_absolute() or folder == Path.cwd():
            continue
        for suffix in (('.exe', '.cmd', '.bat') if os.name == 'nt' else ('',)):
            path = folder / (client + suffix)
            if path.is_file() and os.access(path, os.X_OK):
                return path
    raise ValueError(f'{client} PATH üzerinde bulunamadı')


def wrapper(vault):
    args = [sys.executable, '-I', str(vault / 'beyin.py'), 'user-launch']
    if os.name != 'nt':
        return ('#!/bin/sh\nexec ' + shlex.join(args) + ' "$@"\n').encode()
    # The console stub shipped with CPython's bundled pip accepts argv without cmd.exe.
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


def write_file(path, content, create=False):
    descriptor, name = tempfile.mkstemp(dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if create:
            tmp.chmod(0o700)
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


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


def uninstall_bound(vault):
    _, config = directories()
    if config.is_file() and not config.is_symlink():
        try:
            data = json.loads(config.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and data.get('vault') == str(vault):
            manage(vault, ['uninstall'])


def manage(vault, argv, report=True):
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
    data = json.loads(config.read_text(encoding='utf-8')) if exists else {}
    if exists and (not isinstance(data, dict) or data.get('vault') != str(vault)):
        raise ValueError('Mevcut kullanıcı ayarı başka bir kasaya ait: ' + str(config))
    if opt.action == 'status':
        print(json.dumps({'installed': exists and command.is_file(), 'command': str(command), **data}, ensure_ascii=False))
        return 0
    if opt.action != 'install' and not exists:
        raise ValueError('Önce launcher install --default ile kurun')
    if opt.action == 'install' and not (opt.default or data.get('default')):
        raise ValueError('--default gerekli')
    if command.is_symlink() or (command.exists() and (not exists or
            hashlib.sha256(command.read_bytes()).hexdigest() != data.get('sha256'))):
        raise ValueError('Mevcut komut korundu: ' + str(command))
    if opt.action == 'uninstall':
        try:
            command.unlink(missing_ok=True)
        except PermissionError as exc:
            raise ValueError('Kasada çalıştırın: py -3 beyin.py launcher uninstall') from exc
        if data.get('path_setup'):
            update_path(directory, data, config, remove=True)
        config.unlink()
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
    if not command.exists():
        other = shutil.which('beyin')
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
    if opt.add_path or (opt.action == 'repair' and data.get('add_path')):
        update_path(directory, data, config)
    if not report:
        return {'command': str(command), 'default': data['default'], 'path_setup': data.get('path_setup')}
    print(str(command))
    if data.get('path_setup'):
        print('Yeni oturumda beyin komutunu kullanabilirsiniz.')
    elif str(directory) not in os.get_exec_path():
        print('Kullanıcı PATH değişkenine bu klasörü ekleyin: ' + str(directory))
    return 0


def entry(vault, argv):
    try:
        if argv[:1] == ['launcher']:
            return manage(vault, argv[1:])
        _, config = directories()
        data = json.loads(config.read_text(encoding='utf-8'))
        if data['vault'] != str(vault):
            raise ValueError('Komut başka kasaya bağlı')
        if argv and argv[0] not in CLIENTS:
            # Project binding and external-write privacy are derived from the caller's cwd.
            return subprocess.call([sys.executable, '-I', str(vault / 'beyin.py'), *argv])
        client = argv[0] if argv else data['default']
        if client not in CLIENTS:
            raise ValueError('Geçersiz istemci')
        mode = data.get('permissions', {}).get(client, 'inherit')
        flags = [] if mode == 'inherit' else MODES[client][mode]
        executable = native(client)
        args = [*flags, *argv[1:]]
        if executable.suffix.lower() in ('.bat', '.cmd') and (
                any(ch in str(executable) for ch in '%!&|<>^()') or
                any(not re.fullmatch(r'[A-Za-z0-9_./:=+-]+', x) for x in args)):
            raise ValueError('Windows .cmd istemcisi için bu argüman desteklenmiyor')
        return subprocess.call([str(executable), *args], cwd=vault)
    except (OSError, KeyError, ValueError, StopIteration) as exc:
        print(f'Beyin launcher: {exc}', file=sys.stderr)
        return 1
