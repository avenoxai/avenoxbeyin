"""Kapı grants project folders access through the global bridge. Only the local registry changes on link."""
import argparse
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import re
import secrets
import stat
import unicodedata
try:
    from beyin_v3_files import explain, names_file, remove_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

    def explain(_exc):
        return {}

    def names_file(_name):
        return lambda read: read

REGISTRY = 'kapi.json'
LOCK = 'kapi.lock'
RECORD = 'kapi-kur.json'
SCHEMA = 1
NAME_LIMIT = 80
_ID = re.compile(r'prj_[0-9a-f]{24}')
SUMMARY_CHARS = 700
SKILL = 'beyin-bagla'
SKILL_MARKER = '<!-- beyin-v3-kapi: beyin.py kapi kur yazdı, beyin.py kapi kaldir siler -->'
HARNESSES = ('claude', 'codex', 'antigravity', 'opencode')
LABELS = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity', 'opencode': 'OpenCode'}


class KapiError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _registry_error(state, code, text):
    error = KapiError(code, text)
    if code in ('unreadable', 'too_new'):
        error.beyin_file = os.path.join(os.fspath(state), REGISTRY)
    return error


_real = os.path.realpath
_I_FOLD = str.maketrans({'İ': 'i', 'I': 'i', 'ı': 'i'})


def _nfc(text):
    return unicodedata.normalize('NFC', text)


def _key(text):
    return _nfc(text).casefold()


def _name_key(text):
    """Project names compare without case, Turkish dotted and dotless i included (İZMİR = izmir)."""
    return _nfc(text).translate(_I_FOLD).casefold()


def _same_place(left, right):
    """Case and normalization only narrow candidates. Distinct folders can share a lookup key."""
    if left == right:
        return True
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        return False


_VOLUME_CACHE = {}


def _windows_stable_ids(path):  # pragma: no cover - Windows only
    """Trust only local NTFS and ReFS volumes. FAT, exFAT and shares can recycle IDs on move."""
    try:
        import ctypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        buffer = ctypes.create_unicode_buffer(1024)
        if not kernel32.GetVolumePathNameW(ctypes.c_wchar_p(os.fspath(path)), buffer, 1024):
            return False
        root = buffer.value
        if root not in _VOLUME_CACHE:
            stable = False
            if not root.startswith('\\\\') and kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)) in (2, 3):
                name = ctypes.create_unicode_buffer(64)
                if kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), None, 0, None, None, None, name, 64):
                    stable = name.value.upper() in ('NTFS', 'REFS')
            _VOLUME_CACHE[root] = stable
        return _VOLUME_CACHE[root]
    except (OSError, AttributeError, ValueError):
        return False


def fs_id(path):
    """Return [device, inode] for a stable folder identity, otherwise None."""
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    if type(st.st_ino) is not int or st.st_ino <= 0 or type(st.st_dev) is not int:
        return None
    if os.name == 'nt' and not _windows_stable_ids(path):
        return None
    return [st.st_dev, st.st_ino]


def _darwin_volume_uuid(path, identity):
    """Read ATTR_VOL_UUID from the same directory whose device and inode we just sampled."""
    if sys.platform != 'darwin' or identity is None:
        return None
    import ctypes
    import struct
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            if [st.st_dev, st.st_ino] != identity:
                return None
            # Darwin sys/attr.h: five bitmaps with ATTR_VOL_INFO | ATTR_VOL_UUID.
            attrs = struct.pack('=HHIIIII', 5, 0, 0, 0x80040000, 0, 0, 0)
            result = ctypes.create_string_buffer(20)  # uint32 length, 16 UUID bytes
            if ctypes.CDLL(None).fgetattrlist(fd, attrs, result, len(result), 0) != 0:
                return None
            size, uuid = struct.unpack('=I16s', result.raw)
            return uuid.hex() if size == len(result) and any(uuid) else None
        finally:
            os.close(fd)
    except (OSError, AttributeError, ValueError):
        return None


def _linux_fsid(path):
    """ext4 and Btrfs derive it from the disk's UUID: it outlives the device number of one boot or one plug."""
    try:
        return os.statvfs(path).f_fsid if sys.platform.startswith('linux') else 0
    except (OSError, ValueError):
        return 0


def _same_identity(path, entry, current):
    if current is None or entry['fs_id'][1] != current[1]:
        return False
    if 'volume_uuid' in entry:
        return _darwin_volume_uuid(path, current) == entry['volume_uuid']
    if os.name == 'nt':  # Python 3.11 gives the low 32 bits of the volume serial, 3.12 and later all 64
        short, full = sorted((current[0], entry['fs_id'][0]))
        return short in (full, full & 0xffffffff)
    return current == entry['fs_id'] or entry.get('volume_fsid', 0) == _linux_fsid(path) != 0


def _valid_fs_id(value):
    return isinstance(value, list) and len(value) == 2 and all(type(part) is int for part in value) and value[1] > 0


def _ancestors(path):
    current = _real(path)
    while True:
        yield current
        parent = os.path.dirname(current)
        if parent == current:
            return
        current = parent


def _has_git(folder):
    return os.path.lexists(os.path.join(folder, '.git'))


def _git_line(path):
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return ''
        with open(path, 'rb') as source:
            lines = os.fsdecode(source.read(8192)).splitlines()
    except (OSError, ValueError):
        return ''
    line = lines[0] if len(lines) == 1 else ''
    # Git writes no doubled separator. On Windows one starts a network path: looking it up would contact
    # the host a downloaded folder names, and a linked folder never lies on a share (fs_id).
    return '' if '\0' in line or '\\\\' in line.replace('/', '\\') else line


def _worktree_main(checkout):
    """Follow only two-way worktree pointers. A checkout alone cannot grant access to another repository."""
    marker = os.path.join(checkout, '.git')
    line = _git_line(marker)
    if not line.startswith('gitdir: '):
        return None
    entry = _real(os.path.join(checkout, line[len('gitdir: '):]))
    common = os.path.dirname(os.path.dirname(entry))
    back, up = _git_line(os.path.join(entry, 'gitdir')), _git_line(os.path.join(entry, 'commondir'))
    if (os.path.basename(os.path.dirname(entry)) != 'worktrees' or os.path.basename(common) != '.git' or
            not back or not up or not _same_place(_real(os.path.join(entry, up)), common)):
        return None
    folder, name = os.path.split(os.path.join(entry, back))
    return os.path.dirname(common) if name == '.git' and _same_place(_real(folder), checkout) else None


def _name(text):
    # Composed first: Finder stores ğ as g and a separate mark, which is not alphanumeric and would be dropped.
    clean = ''.join(c for c in _nfc(str(text)) if c.isalnum() or c in ' ._-').strip()[:NAME_LIMIT].strip()
    return clean or 'proje'


def _clean_link(value):
    """The grant includes only what the user approved. Older grants omit worktrees."""
    if not isinstance(value, dict):
        return None
    root, project, identity, minted = value.get('root'), value.get('project'), value.get('fs_id'), value.get('id')
    if (not isinstance(root, str) or not os.path.isabs(root) or any(c in root for c in '\r\n\x00') or
            not isinstance(project, str) or not project.strip() or len(project) > NAME_LIMIT or
            not _valid_fs_id(identity) or not isinstance(minted, str) or not _ID.fullmatch(minted)):
        return None
    link = {'root': root, 'project': project, 'fs_id': identity, 'id': minted,
            'summary': value.get('summary') is True, 'worktrees': value.get('worktrees') is True,
            'linked_at': value.get('linked_at')}
    if 'volume_uuid' in value:
        uuid = value['volume_uuid']
        if not isinstance(uuid, str) or not re.fullmatch(r'[0-9a-f]{32}', uuid) or uuid == '0' * 32:
            return None
        link['volume_uuid'] = uuid
    if type(value.get('volume_fsid')) is int and value['volume_fsid'] > 0:
        link['volume_fsid'] = value['volume_fsid']
    return link


def _read_registry(state, vault=None):
    try:
        data = json.loads((Path(state) / REGISTRY).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return [], None
    except (OSError, ValueError):
        return [], 'unreadable'
    if not isinstance(data, dict) or type(data.get('schema')) is not int:
        return [], 'unreadable'
    if data['schema'] > SCHEMA:
        return [], 'too_new'
    if vault is not None and _other_installed_vault(data.get('vault'), vault):
        return [], 'other_vault'
    links = data.get('links')
    if not isinstance(links, list):
        return [], 'unreadable'
    return [link for link in map(_clean_link, links) if link], None


def read_links(state, vault=None, harness=None):
    """The links the bridge may serve; never raises (hook path)."""
    try:
        links, _ = _read_registry(state, vault)
        if links and vault is not None:
            record = _read_record(state)
            if _other_installed_vault(record.get('vault'), vault):
                return []
            profile = record.get('profiles', {}).get(harness)
            if profile:
                from beyin_v3_bridge import global_hook_path
                if str(global_hook_path(harness)) != profile:
                    return []
        return links
    except Exception:
        return []


def _atomic_write(path, value):
    _write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


def _write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_file(path, data)


@contextmanager
def _locked(state):
    """One exclusive advisory lock per registry change: flock on POSIX, msvcrt on Windows. Separate
    opens conflict even inside one process, so threads exclude each other too. The lock file is
    never deleted: a waiter could otherwise lock a file nobody else sees."""
    path = os.path.join(os.fspath(state), LOCK)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a+b') as handle:
        if os.name == 'nt':  # pragma: no cover - Windows only
            import msvcrt
            take, free = msvcrt.LK_NBLCK, msvcrt.LK_UNLCK

            def switch(mode):
                handle.seek(0)
                msvcrt.locking(handle.fileno(), mode, 1)
        else:
            import fcntl
            take, free = fcntl.LOCK_EX | fcntl.LOCK_NB, fcntl.LOCK_UN

            def switch(mode):
                fcntl.flock(handle.fileno(), mode)
        deadline = time.monotonic() + 10.0
        while True:
            try:
                switch(take)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise KapiError('busy', 'Kapı kaydı başka bir işlemde açık; biraz sonra yeniden dene.')
                time.sleep(0.02)
        try:
            yield
        finally:
            try:
                switch(free)
            except OSError:
                pass


def _stored_vault(state, name):
    try:
        value = json.loads((Path(state) / name).read_text(encoding='utf-8')).get('vault')
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def owner_guard(vault, state):
    """A moved vault retains its grants. A copy cannot take them from an installed vault."""
    for name in (REGISTRY, RECORD):
        other = _stored_vault(state, name)
        if _other_installed_vault(other, Path(_real(vault))):
            raise KapiError('other_vault', 'Bu durum klasörünün Kapı kaydı başka bir kasaya ait: ' + other +
                            '. Kasayı kopyaladıysan kopyayı install_v3.py ile kendi durum klasörüyle kur.')


def _change_links(state, change, vault=None):
    with _locked(state):
        if vault is not None:
            owner_guard(vault, state)
        links, problem = _read_registry(state)
        if problem == 'too_new':
            raise _registry_error(state, 'too_new', 'Kapı kaydı daha yeni bir Beyin sürümünden; önce kasayı güncelle.')
        if problem == 'unreadable':
            raise _registry_error(state, 'unreadable',
                                  'Kapı kaydı okunamadı: ' + os.path.join(os.fspath(state), REGISTRY))
        updated, value = change(links)
        if updated == links:
            return value
        data = {'schema': SCHEMA, 'links': updated}
        if vault is not None:
            data['vault'] = str(Path(_real(vault)))
        elif previous := _stored_vault(state, REGISTRY):
            data['vault'] = previous
        _atomic_write(os.path.join(os.fspath(state), REGISTRY), data)
    return value


def match(folder, links):
    """The deepest grant decides, even when stale. Only approved worktrees cross a checkout boundary."""
    if not links:
        return None, 'none'
    by_key = {}
    for link in links:
        by_key.setdefault(_key(link['root']), []).append(link)
    nested = False
    for current in _ancestors(folder):
        for link in by_key.get(_key(current), ()):
            if not _same_place(current, link['root']):
                continue
            if not _same_identity(current, link, fs_id(current)):
                return None, 'stale'
            return (None, 'nested_git') if nested else (link, 'linked')
        if nested or not _has_git(current):
            continue
        nested = True
        main = _worktree_main(current)
        for link in by_key.get(_key(main), ()) if main else ():
            if _same_place(main, link['root']):
                if not _same_identity(main, link, fs_id(main)):
                    return None, 'stale'
                return (link, 'linked') if link.get('worktrees') else (None, 'worktree')
    return None, 'none'


def _stale_grant(folder, links):
    by_key = {}
    for link in links:
        by_key.setdefault(_key(link['root']), []).append(link)
    nested = False
    for current in _ancestors(folder):
        for link in by_key.get(_key(current), ()):
            if _same_place(current, link['root']):
                return None if nested else link
        if nested or not _has_git(current):
            continue
        nested = True
        main = _worktree_main(current)
        for link in by_key.get(_key(main), ()) if main else ():
            if _same_place(main, link['root']):
                return link if link.get('worktrees') else None
    return None


def linked_root(folders, vault, links, home=None):
    """All the folders a client sends for one session must resolve to the same grant."""
    from beyin_v3_bridge import refused_root, vault_owned
    if not links or not folders:
        return None
    found = None
    vault = Path(_real(vault))
    for folder in folders:
        if folder is None:
            return None
        folder = _real(folder)
        if vault_owned(Path(folder), vault):
            return None
        link, _ = match(folder, links)
        if link is None or (found is not None and found['root'] != link['root']):
            return None
        found = link
    # A worktree lies outside the approved root, so its own top has to be narrow enough too.
    tops = {found['root'], *(_project_root(folder) for folder in folders if not _covers(found['root'], _real(folder)))}
    if any(refused_root(Path(top), vault, home) for top in tops):
        return None
    return found


def project_block(vault, state, link):
    """Only the latest receipt of the grant, and only with both sharing settings on."""
    import beyin_v3_bridge as bridge
    if not link.get('summary') or not bridge.read_project_context(state):
        return ''
    try:
        return bridge.project_context(vault, state, link['id'], link['project'], budget=SUMMARY_CHARS,
                                      other_count=False, tasks=False)
    except Exception:
        return ''


def folder_context(vault, state, target=None):
    folder = _real(target if target is not None else os.getcwd())
    owner_guard(vault, state)
    links, problem = _read_registry(state, vault)
    if problem:
        raise _registry_error(state, problem, 'Kapı kaydı okunamadı. Kaydı beyin.py durum ile denetle.')
    if not os.path.isdir(folder):
        raise KapiError('missing', 'Klasör bulunamadı: ' + folder)
    chosen = linked_root([folder], vault, links)
    if chosen is None:
        raise KapiError('not_linked', 'Bu klasörde geçerli bir Kapı bağı yok. beyin.py durum ile denetle.')
    import beyin_v3_bridge as bridge
    enabled = chosen['summary'] and bridge.read_project_context(state)
    block = project_block(vault, state, chosen) if enabled else ''
    return {'status': 'ready' if block else ('empty' if enabled else 'disabled'),
            'project': chosen['project'], 'context': block}


_MAC_DIALOG = ('on run argv\n'
               'activate\n'
               'set r to display dialog (item 1 of argv) with title (item 2 of argv) '
               'buttons {item 3 of argv, item 4 of argv} default button 1 cancel button 1 '
               'giving up after 590 with icon caution\n'
               'if gave up of r then return "VAZGEC"\n'
               'if button returned of r is (item 4 of argv) then return "BAGLA"\n'
               'return "VAZGEC"\n'
               'end run')

# Runs in a child process: a Tk that cannot start (a sandbox, no display) may abort the process.
_TK_DIALOG = r'''
import sys
try:
    import tkinter as tk
except ImportError:
    sys.exit(3)
body, title, no, yes = sys.argv[1:5]
answer = []
root = tk.Tk()
root.title(title)
root.resizable(False, False)
try:
    root.attributes('-topmost', True)
except Exception:
    pass
frame = tk.Frame(root, padx=18, pady=14)
frame.pack()
tk.Label(frame, text=body, justify='left', anchor='w', wraplength=620).pack(anchor='w')
buttons = tk.Frame(frame, pady=10)
buttons.pack(anchor='e')
def done(value):
    answer.append(value)
    root.destroy()
decline = tk.Button(buttons, text=no, width=12, default='active', command=lambda: done(False))
decline.pack(side='right', padx=4)
decline.bind('<Return>', lambda event: done(False))
tk.Button(buttons, text=yes, width=12, command=lambda: done(True)).pack(side='right')
root.protocol('WM_DELETE_WINDOW', lambda: done(False))
root.bind('<Escape>', lambda event: done(False))
root.after(50, lambda: (root.lift(), decline.focus_force()))
root.after(590000, lambda: done(False))
root.mainloop()
sys.stdout.write('BAGLA' if answer == [True] else 'VAZGEC')
'''

WINDOW_TITLE = 'Beyin: klasörü bağla'
NO, YES = 'Vazgeç', 'Bağla'


def _run(argv, **options):
    if os.name == 'nt':  # pragma: no cover - Windows only
        options['creationflags'] = 0x08000000  # CREATE_NO_WINDOW: no console flash, Tk still shows
    return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=600, **options)


def ask_window(body, title=WINDOW_TITLE):
    """'yes', 'no' or 'unavailable'. Never answers for the person: no window means no link."""
    try:
        if sys.platform.startswith('linux') and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
            return 'unavailable'
        mac = sys.platform == 'darwin'
        command = ['/usr/bin/osascript', '-e', _MAC_DIALOG, '--'] if mac else [sys.executable, '-I', '-c', _TK_DIALOG]
        result = _run([*command, body, title, NO, YES])
        if result.returncode == 0:
            return 'yes' if result.stdout.decode('utf-8', 'replace').strip() == 'BAGLA' else 'no'
        if mac:
            return 'no' if b'(-128)' in result.stderr else 'unavailable'
        if os.name == 'nt' or result.returncode != 3:
            return 'unavailable'
        shown = body.replace('\\', '\\\\')
        # Only the system copies: a helper found through the caller's PATH could be anyone's.
        for tool, argv in (('zenity', ['--question', '--default-cancel', '--no-markup', '--title', title, '--text', shown,
                                       '--ok-label', YES, '--cancel-label', NO]),
                           ('kdialog', ['--title', title, '--default', NO, '--menu', shown, 'no', NO, 'yes', YES])):
            path = os.path.join('/usr/bin', tool)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                result = _run([path, *argv])
                if result.returncode != 0:
                    return 'no' if result.returncode == 1 else 'unavailable'
                # KDialog --menu selects a display label by default and prints the selected tag.
                if tool == 'kdialog' and result.stdout.strip() != b'yes':
                    return 'no'
                return 'yes'
        return 'unavailable'
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 'unavailable'


def command_hint(vault, *arguments):
    argv = [sys.executable, str(Path(vault) / 'beyin.py'), *arguments]
    if os.name != 'nt':
        return shlex.join(argv)
    from beyin_v3_bridge import _powershell_literal
    return '& ' + ' '.join(_powershell_literal(value) for value in argv)


def _project_root(folder):
    for current in _ancestors(folder):
        if _has_git(current):
            return current
    return _real(folder)


def _refusal(root, vault, state):
    from beyin_v3_bridge import refused_root, vault_owned
    vault = Path(_real(vault))
    path = Path(root)
    if vault_owned(path, vault):
        return 'Bu klasör bir Beyin kasasının içinde; kasanın kendi kancaları orada zaten çalışır.'
    broad = refused_root(path, vault)
    if broad or Path(_real(state)).is_relative_to(path):
        return ('Bu klasör proje klasörü olamayacak kadar geniş (' + (broad or 'Beyin durum klasörünü içeriyor') +
                '). Projenin kendi klasöründe yeniden dene.')
    if fs_id(path) is None:
        return ('Bu klasörün diskteki kalıcı kimliği okunamıyor (ağ sürücüsü ya da exFAT olabilir). '
                'Bu sürüm onu güvenle tanıyamaz; projeyi yerel bir diskten bağla.')
    return None


def _state_writable(state):
    try:
        os.makedirs(os.fspath(state), exist_ok=True)
        with (open(os.path.join(os.fspath(state), LOCK), 'a+b'),
              tempfile.NamedTemporaryFile(dir=os.fspath(state), prefix='.kapi-yazma-')):
            return True
    except OSError:
        return False


def window_text(candidate, notes=()):
    summary = ('- Bu bağ altında bırakılan son oturum özeti (şimdilik yok; yalnız bu bağın kendi özeti, '
               'başka proje ya da görev gelmez)' if candidate['summary'] else
               '- Proje özeti gelmez (bu bağda yok; sonradan açılırsa yeniden bağlamak gerekir)')
    return '\n'.join(['Bu klasör Beyin\'e bağlanacak:', candidate['root'], 'Beyin\'deki proje adı: ' + candidate['project'],
                      'Alt klasörleri de, bu deponun başka yerde duran git worktree\'leri de bu projeye sayılır; '
                      'kendi git deposu olan alt klasörler hariç.', '',
                      'Bu klasörde açılan yeni oturumlar Beyin\'den şunları alır:',
                      '- Beyin komutu (Beyin\'in bu bilgisayardaki yeriyle) ve oturum sonunda kısa kayıt bırakma talimatı',
                      '- Tarihi gelmiş gözden geçirmelerin sayısı ve en eskisinin tarihi',
                      '- Bu projenin Beyin\'de Kurallar.md dosyası varsa yolu', summary,
                      'Beyin komutuyla ajan bütün Beyin\'de arama yapabilir, yalnız bu projede değil '
                      '(özel notlar aramada çıkmaz), yolunu bildiği notu da okuyabilir.',
                      'Bu klasörde şu an açık olan konuşmalar da bundan sonra Beyin\'e kayıt bırakabilir.', '',
                      'Beyin\'e yazılanlar: oturum özetleri ve ajanın kaydettiği notlar.',
                      'Proje klasörüne ve git deposuna hiçbir dosya yazılmaz.',
                      *notes,
                      'Geri almak için o klasörde: beyin.py ayir. Bu, Beyin\'in kendiliğinden gönderdiğini durdurur; '
                      'ajanın öğrendiği Beyin komutuyla elle okuma açık kalır.'])


def _covers(outer, inner):
    return any(_same_place(current, outer) for current in _ancestors(inner)) or Path(inner).is_relative_to(outer)


def link(vault, state, target=None, name=None, confirm=ask_window):
    """Confirm a new grant locally. A path cannot inherit the previous project’s history."""
    vault, state = Path(vault), Path(state)
    folder = _real(target if target is not None else os.getcwd())
    if not os.path.isdir(folder):
        raise KapiError('missing', 'Klasör bulunamadı: ' + folder)
    root = _project_root(folder)
    reason = _refusal(root, vault, state)
    if root != folder and reason:
        from beyin_v3_bridge import refused_root
        holds = Path(_real(vault)).is_relative_to(root) or Path(_real(state)).is_relative_to(root)
        if holds or refused_root(Path(root), Path(_real(vault))) not in ('filesystem root or mount point',
                                                                           'home directory or one of its parents'):
            # Refused as a whole: linking a subfolder would still put Beyin's writes into that repository.
            raise KapiError('refused', reason)
        root = folder  # a dotfiles checkout as wide as home or a disk
        reason = _refusal(root, vault, state)
    if reason:
        raise KapiError('refused', reason)
    identity = fs_id(root)
    owner_guard(vault, state)
    links, problem = _read_registry(state)
    if problem:
        raise _registry_error(state, problem, 'Kapı kaydı okunamadı ya da daha yeni bir sürümden: ' + str(state / REGISTRY))
    for existing in links:
        if _same_place(existing['root'], root) and _same_identity(root, existing, identity):
            return {'status': 'already', 'root': root, 'project': existing['project']}
    # A worktree the grant already serves is that project: a second grant would split its memory.
    served, resolution = match(root, links)
    main = _worktree_main(root)
    if served and main and _same_place(main, served['root']):
        return {'status': 'already', 'root': served['root'], 'project': served['project'], 'worktree': root}
    for other in links:
        if _same_place(other['root'], root):
            continue
        # An older grant does not serve its worktree outside the folder, but a second grant would split the project.
        if _covers(other['root'], root) or resolution == 'worktree' and main and _same_place(main, other['root']):
            unlink_first = command_hint(vault, 'ayir', other['root'])
            unserved = ''
            if not _same_identity(other['root'], other, fs_id(other['root'])):
                unserved = ('içinde, ama o yolda artık başka bir klasör var; bu bağdan bir şey almaz. Önce eski bağı '
                            'kaldır:\n  ')
            elif main and _same_place(main, other['root']):
                unserved = ('git worktree\'si, ama bağ onaylanırken worktree\'ler yoktu; bu bağdan bir şey almaz. '
                            'Onları da kapsaması için projeyi ayır, sonra projenin klasöründe bagla çalıştır:\n  ')
            elif resolution != 'linked':
                unserved = ('içinde ama ayrı bir git deposu; o projeye sayılmaz, bu bağdan bir şey almaz. Bağlar iç '
                            'içe olmaz: bunu bağlamak için önce üst klasörü ayır:\n  ')
            if unserved:
                raise KapiError('nested', 'Bu klasör "' + other['project'] + '" projesinin (' + other['root'] + ') ' +
                                unserved + unlink_first)
            raise KapiError('nested', 'Bu klasör zaten bağlı "' + other['project'] + '" projesinin içinde (' +
                            other['root'] + '); alt klasörleri de o projeye sayılır.')
        if _covers(root, other['root']):
            raise KapiError('nested', 'Bu klasörün içinde bağlı bir klasör var: "' + other['project'] + '" (' +
                            other['root'] + '). Önce onu ayır ya da onu kullan.')
    by_hand = command_hint(vault, 'bagla', folder, *(('--ad', name) if name else ()))
    if not _state_writable(state):
        raise KapiError('unavailable', 'Beyin bu oturumdan kendi durum klasörüne yazamıyor (ajan sandbox\'ı olabilir). '
                        'Kendi terminalinde çalıştır:\n  ' + by_hand)
    import beyin_v3_bridge as bridge
    taken = {_name_key(other['project']) for other in links if not _same_place(other['root'], root)}
    project = base = _name(name if name else os.path.basename(root))
    number = 2
    while _name_key(project) in taken:
        suffix = ' ' + str(number)
        project = base[:NAME_LIMIT - len(suffix)] + suffix
        number += 1
    candidate = {'root': root, 'project': project, 'fs_id': identity, 'id': 'prj_' + secrets.token_hex(12),
                 'summary': bridge.read_project_context(state), 'worktrees': True}
    volume = _darwin_volume_uuid(root, identity)
    if volume is not None:
        candidate['volume_uuid'] = volume
    fsid = _linux_fsid(root)
    if fsid:
        candidate['volume_fsid'] = fsid
    notes = []
    if any(_same_place(other['root'], root) for other in links):
        notes.append('Bu yol daha önce başka bir klasöre bağlıydı; o bağ bu klasörle değiştirilir.')
    answer = confirm(window_text(candidate, notes))
    if answer == 'unavailable':
        raise KapiError('unavailable', 'Onay penceresi açılamadı (ajan sandbox\'ı, uzak bağlantı ya da tkinter yok). '
                        'Kendi terminalinde çalıştır:\n  ' + by_hand)
    if answer != 'yes':
        return {'status': 'declined', 'root': root, 'project': project}
    seen = sorted(other['id'] for other in links if _same_place(other['root'], root))

    def change(current):
        if not _same_identity(root, candidate, fs_id(root)):
            raise KapiError('changed', 'Klasör pencere açıkken değişti; hiçbir şey kaydedilmedi. Yeniden dene.')
        here = sorted(other['id'] for other in current if _same_place(other['root'], root))
        kept = [other for other in current if not _same_place(other['root'], root)]
        # Another window may have linked this folder meanwhile: never overwrite its grant silently.
        if here != seen or any(_name_key(other['project']) == _name_key(project) or _covers(other['root'], root) or
                               _covers(root, other['root']) for other in kept):
            raise KapiError('changed', 'Kayıt pencere açıkken değişti; hiçbir şey kaydedilmedi. Yeniden dene.')
        entry = dict(candidate, linked_at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
        return kept + [entry], entry
    entry = _change_links(state, change, vault)
    return {'status': 'linked', 'root': entry['root'], 'project': entry['project'], 'summary': entry['summary']}


def unlink(state, target=None, vault=None):
    """Remove the covering grant. For a missing folder accept only the exact recorded path."""
    raw = os.fspath(target) if target is not None else os.getcwd()
    folder = _real(raw)

    def change(current):
        chosen, reason = match(folder, current) if os.path.isdir(folder) else (None, 'none')
        if chosen is None and reason == 'stale':
            chosen = _stale_grant(folder, current)
        if chosen is None:
            # Without the folder its identity cannot be checked: only the recorded spelling counts.
            spellings = {folder, os.path.abspath(raw)}
            chosen = next((other for other in current if other['root'] in spellings), None)
        if chosen is None:
            return current, None
        return [other for other in current if other is not chosen], chosen
    removed = _change_links(state, change, vault)
    still, checked = legacy_roots_covering(state, folder)
    result = {'status': 'unlinked' if removed else 'not_linked', 'folder': folder,
              'still_served_by': still, 'checked': checked}
    if removed:
        result.update(root=removed['root'], project=removed['project'])
    return result


def legacy_roots_covering(state, folder, *, clients=None):
    """Return the legacy roots still serving this folder, and which clients were readable."""
    found, checked = [], []
    for harness in HARNESSES:
        _, info = clients[harness] if clients is not None else _client(harness, state)
        if info == 'unreadable':
            continue
        checked.append(harness)
        for root in (info or {}).get('roots', ()):
            if os.path.isdir(root) and _covers(_real(root), folder):
                found.append([harness, root])
    return found, checked


def _client(harness, state, vault=None):
    """Read ownership and this state's project roots from the same settings snapshot."""
    import beyin_v3_bridge as bridge
    try:
        _, settings = bridge._settings_snapshot(
            bridge.global_opencode_settings_path() if harness == 'opencode' else bridge.global_hook_path(harness))
        if harness == 'opencode':
            commands = [settings.get('command')] if settings.get('managed_by') == bridge.OPENCODE_MANAGED else []
        else:
            events = settings.get('beyin-v3-bridge' if harness == 'antigravity' else 'hooks')
            groups = [group for entries in events.values() if isinstance(entries, list)
                      for group in entries if isinstance(group, dict)] if isinstance(events, dict) else []
            nested = [group.get('hooks', [group]) for group in groups]
            handlers = [handler for hooks in nested if isinstance(hooks, list)
                        for handler in hooks if isinstance(handler, dict)]
            commands = []
            for handler in handlers:
                for field in ('command', 'commandWindows'):
                    command = handler.get(field)
                    if 'beyin_v3_bridge.py' in bridge._decoded_command(command):
                        commands.append(bridge.hook_arguments(command))
        found = bridge._bridge_owner(harness, state, settings, vault)
        owner, here = found['state'], Path(state).resolve()
        # The state folder itself can have moved: the hooks still name the one before.
        bound = Path(found['owner_state']) if owner == 'mine' else here
    except (OSError, ValueError):
        return 'unreadable', 'unreadable'
    roots, scripts, mine, python_gone = [], [], False, False
    for arguments in commands:
        if not isinstance(arguments, list) or not all(isinstance(arg, str) for arg in arguments):
            continue
        if arguments.count('--state') != 1 or arguments[-1] == '--state':
            continue
        try:
            if Path(arguments[arguments.index('--state') + 1]).resolve() != bound:
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        mine = True
        roots.extend(arguments[i + 1] for i, value in enumerate(arguments[:-1]) if value == '--project-root')
        scripts.extend(value for value in arguments if value.replace('\\', '/').endswith('/beyin_v3_bridge.py'))
        # OpenCode's settings keep the interpreter beside the command, the others start with it.
        python_gone = python_gone or bridge.python_gone(settings.get('python') if harness == 'opencode' else arguments[0])
    if not mine:
        return owner, None
    return owner, {'roots': list(dict.fromkeys(roots)), 'scripts': list(dict.fromkeys(scripts)),
                   'python_gone': python_gone, 'state_moved': bound != here}


def _bridge_problem(info, vault):
    if not isinstance(info, dict):
        return 'unreadable'
    expected = Path(_real(vault)) / '.claude' / 'scripts' / 'beyin_v3_bridge.py'
    if info['state_moved'] or not info['scripts'] or any(
            not _same_place(_real(script), str(expected)) for script in info['scripts']):
        return 'other_script'
    if info['python_gone']:
        return 'python_missing'


def status(vault, state, target=None, everything=False):
    import beyin_v3_bridge as bridge
    record = _read_record(state)
    links, problem = _read_registry(state, vault)
    if _other_installed_vault(record.get('vault'), vault):
        links, problem = [], 'other_vault'
    folder = _real(target if target is not None else os.getcwd())
    rows = []
    for entry in links if everything else ():
        current = fs_id(entry['root'])
        rows.append(dict(entry, state='ok' if _same_identity(entry['root'], entry, current) else
                         ('missing' if not os.path.isdir(entry['root']) else 'changed')))
    snapshots = {h: _client(h, state, vault) for h in HARNESSES}
    here = {'folder': folder}
    if bridge.vault_owned(Path(folder), Path(_real(vault))):
        here['state'] = 'vault'
    else:
        chosen, reason = match(folder, links)
        here['state'] = reason
        if chosen:
            here.update(root=chosen['root'], project=chosen['project'], summary=chosen['summary'])
        else:
            here['still_served_by'], here['checked'] = legacy_roots_covering(state, folder, clients=snapshots)
    clients = {}
    for harness, (owner, info) in snapshots.items():
        if owner == 'mine':
            profile = record.get('profiles', {}).get(harness)
            if profile and str(bridge.global_hook_path(harness)) != profile:
                owner = 'other_profile'  # e.g. installed from a source checkout: it never reads Kapı links
            else:
                owner = _bridge_problem(info, vault) or owner
        clients[harness] = owner
    return {'status': 'ok' if not problem else problem, 'count': len(links), 'links': rows, 'here': here,
            'clients': clients, 'skills': sorted(record.get('skills', {})), 'delivery': 'unknown'}


def _config_home(harness):
    home = Path.home().resolve()
    if harness == 'opencode':
        return Path(os.environ.get('XDG_CONFIG_HOME') or (home / '.config')).resolve() / 'opencode'
    custom = {'claude': os.environ.get('CLAUDE_CONFIG_DIR'), 'codex': os.environ.get('CODEX_HOME')}.get(harness)
    return Path(custom).resolve() if custom else home / {'claude': '.claude', 'codex': '.codex', 'antigravity': '.gemini'}[harness]


def skill_path(harness):
    home = Path.home().resolve()
    own = {'codex': home / '.agents', 'antigravity': home / '.gemini' / 'config'}
    return (own.get(harness) or _config_home(harness)) / 'skills' / SKILL / 'SKILL.md'


def _own_skills(skills):
    """Older records keep the config folder as the user spelled it (a link, ".."): key them by today's path."""
    here = {_real(path.parent): str(path) for path in map(skill_path, HARNESSES)}
    return {here.get(_real(os.path.dirname(key)), key): digest for key, digest in skills.items()}


def skill_text(vault):
    """Only the body of the skill, loaded on demand, may name the vault."""
    cli = command_hint(vault)
    shell_note = ' Bu komutlar PowerShell içindir.' if os.name == 'nt' else ''
    return ('---\n'
            'name: ' + SKILL + '\n'
            'description: Kullanıcı bulunduğu klasörde Beyin hafızasını kullanmak, klasörü ya da projeyi '
            'Beyin\'e bağlamak, bağı kaldırmak, bağlı klasörleri veya bu projenin son oturum özetini görmek istediğinde kullan '
            '("hafızamı burada kullan", "beyni bağla", "bu projeyi beynime bağla", "Beyin\'den ayır").\n'
            '---\n' + SKILL_MARKER + '\n\n'
            '# Beyin: bu klasörü bağla\n\n'
            'Komutları kullanıcının bulunduğu klasörde çalıştır.' + shell_note + '\n\n'
            '- Bağla: `' + cli + ' bagla`\n'
            '  Bilgisayarda bir onay penceresi açılır: klasörü ve neyin paylaşılacağını gösterir, kullanıcı onaylar. '
            'Onayı kullanıcı verir; pencereyi sen tıklama, başka yoldan geçmeye ya da kayıt dosyasını elle '
            'düzenlemeye çalışma. Komut pencere açılamadığını söylerse çıktıdaki komutu kullanıcıya ver; '
            'kendi terminalinde çalıştırsın.\n'
            '- Kullanıcı bu projenin son özetini istediğinde: `' + cli + ' kapi baglam`\n'
            '  Özet yoksa bunu söyle; başka projelerde arama yapma.\n'
            '- Bu klasörün durumu: `' + cli + ' durum`\n'
            '- Bağı kaldır: `' + cli + ' ayir` (Beyin\'in kendiliğinden gönderdiğini durdurur)\n\n'
            'Bu skill kasanın komutunu gösterir, yazma izni vermez. Klasör bağlı değilse ya da sohbetin klasörü '
            'yoksa kasaya not, devir kartı veya receipt yazmadan önce kullanıcıya sor. Özet ya da devir notu '
            'istemek kaydetme isteği değildir; metni sohbette ver. Kullanıcı açıkça "Beyin\'e kaydet" derse yaz.\n\n'
            'Açılış notunu almak için bu klasörde yeni bir oturum aç. Onaydan sonra zaten açık olan '
            'oturumlar da Beyin’e kayıt bırakabilir. '
            'Beyin proje klasörüne hiçbir dosya yazmaz; sen de bu iş için proje dosyası oluşturma.\n')


@names_file(RECORD)
def _read_record(state):
    path = Path(state) / RECORD
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise KapiError('unreadable', 'Kapı kurulum kaydı okunamadı: ' + str(path)) from exc
    if isinstance(data, dict) and type(data.get('schema')) is int and data['schema'] > SCHEMA:
        raise KapiError('too_new', 'Kapı kurulum kaydı daha yeni bir Beyin sürümünden; önce kasayı güncelle.')
    if (not isinstance(data, dict) or not isinstance(data.get('hooks'), dict)
            or not isinstance(data.get('skills'), dict) or not isinstance(data.get('profiles', {}), dict)):
        raise KapiError('unreadable', 'Kapı kurulum kaydı okunamadı: ' + str(path))
    hooks, profiles, skills = data['hooks'], data.get('profiles', {}), data['skills']
    return {'vault': data.get('vault') if isinstance(data.get('vault'), str) else None,
            # harness -> the client settings file the hooks went into (CLAUDE_CONFIG_DIR, CODEX_HOME...)
            'hooks': {h: f for h, f in hooks.items() if h in HARNESSES and isinstance(f, str)},
            # Reused bridges pin a profile too, without giving Kapı ownership of their hooks.
            'profiles': {h: f for h, f in (profiles | hooks).items() if h in HARNESSES and isinstance(f, str)},
            'skills': {k: v for k, v in skills.items() if isinstance(k, str) and isinstance(v, str)}}


def _other_installed_vault(path, vault):
    return (isinstance(path, str) and not _same_place(path, str(vault)) and
            os.path.isfile(os.path.join(path, '.beyin-runtime.json')))


def _write_record(state, record):
    _atomic_write(os.path.join(os.fspath(state), RECORD), dict(record, schema=SCHEMA))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def install(vault, state, harnesses=None):
    """Record each file before writing it so uninstall can recover an interrupted install."""
    import beyin_v3_bridge as bridge
    vault, state = Path(_real(vault)), Path(state)
    chosen = list(dict.fromkeys(harnesses or [h for h in HARNESSES if _config_home(h).is_dir()]))
    if not chosen:
        raise KapiError('no_client', 'Desteklenen istemci bulunamadı (Claude Code, Codex, Antigravity, OpenCode). '
                        '--istemci ile seç.')
    results = []
    with _locked(state):
        owner_guard(vault, state)  # a copied vault must not take over the original's Kapı
        record = _read_record(state) or {'hooks': {}, 'profiles': {}, 'skills': {}}
        record['vault'] = str(vault)
        record['skills'] = _own_skills(record['skills'])
        for harness in chosen:
            row = {'harness': harness}
            results.append(row)
            owner, info = _client(harness, state, vault)
            here = str(bridge.global_hook_path(harness))
            if record['profiles'].get(harness, here) != here:
                # One client settings folder per client in this release (a second profile is refused).
                row['hooks'], row['file'] = 'other_profile', record['profiles'][harness]
                continue
            if owner not in ('absent', 'mine'):
                row['hooks'] = owner  # other, unidentified, mixed or unreadable: nothing written
                continue
            if owner == 'mine' and not isinstance(info, dict):
                row['hooks'] = 'unreadable'
                continue
            if owner == 'absent' and harness not in record['hooks']:
                record['hooks'][harness] = here
                _write_record(state, record)
            if harness in record['hooks'] and (owner == 'absent' or not info['roots']):
                try:  # new, or its own Kapı hooks again: a moved vault or another Python
                    bridge.install_bridge(vault, state, harness, [], kapi=True)
                except (OSError, ValueError) as exc:
                    row['hooks'], row['error'] = 'error', str(exc)[:200]
                    continue
            # Another script (a source checkout, an older layout) never reads Kapı links: no skill that would
            # promise it.
            elif problem := _bridge_problem(info, vault):
                row['hooks'] = problem
                continue
            row['hooks'] = 'installed' if owner == 'absent' else 'kept'
            record['profiles'][harness] = here
            path = skill_path(harness)
            text = skill_text(vault).encode('utf-8')
            key = str(path)
            try:
                current = path.read_bytes() if path.is_file() and not path.is_symlink() else None
            except OSError:
                current = None
            if (path.exists() or path.is_symlink()) and (current is None or record['skills'].get(key) != _sha(current)):
                row['skill'] = 'foreign'  # someone else's file at this path stays as it is
                continue
            if current == text:
                row['skill'] = 'kept'
                continue
            previous = record['skills']
            record['skills'] = {**previous, key: _sha(text)}
            _write_record(state, record)
            try:
                _write_bytes(path, text)
            except OSError:
                record['skills'] = previous  # retain the old digest for a retry
                _write_record(state, record)
                row['skill'] = 'error'
                continue
            row['skill'] = 'written'
        ready = sum(row.get('skill') in ('written', 'kept') for row in results)
        if any(row['hooks'] in ('installed', 'kept') for row in results):
            _write_record(state, record)
    status_ = 'installed' if ready == len(results) else ('partial' if ready else 'unavailable')
    return {'status': status_, 'clients': results}


def uninstall(state, vault=None):
    """Keep edited skills and bridges with their own project roots. Record anything that needs a retry."""
    import beyin_v3_bridge as bridge
    results = {'hooks': [], 'skills': [], 'kept': []}
    with _locked(state):
        if vault is not None:
            owner_guard(vault, state)
        record = _read_record(state)
        links, problem = _read_registry(state)
        if problem:
            raise _registry_error(state, problem,
                                  'Kapı kaydı okunamadı ya da daha yeni bir sürümden: ' + str(Path(state) / REGISTRY))
        hooks = record.get('hooks', {})
        profiles = record.get('profiles', {})
        pending_hooks, pending_profiles, pending_skills = {}, {}, {}
        active_skills = {str(skill_path(h)): h for h in HARNESSES}
        for harness, written in profiles.items():
            if str(bridge.global_hook_path(harness)) != written:
                # kur ran with another CLAUDE_CONFIG_DIR / CODEX_HOME / XDG_CONFIG_HOME: never guess.
                results['kept'].append({'harness': harness, 'reason': 'other_config', 'file': written})
                pending_profiles[harness] = written
                active_skills.pop(str(skill_path(harness)), None)
                if harness in hooks:
                    pending_hooks[harness] = written
                continue
            if harness not in hooks:
                continue  # this profile used a pre-existing bridge
            _, info = _client(harness, state, vault)
            if info == 'unreadable':
                results['kept'].append({'harness': harness, 'reason': 'unreadable', 'file': written})
                pending_hooks[harness] = written
                continue
            if info is None:
                continue  # verified absent
            if info['roots']:
                results['kept'].append({'harness': harness, 'reason': 'project_roots'})
                continue
            bridge.uninstall_bridge(harness, state=state, vault=vault)
            results['hooks'].append(harness)
        for key, digest in _own_skills(record.get('skills', {})).items():
            if key not in active_skills:
                pending_skills[key] = digest
                results['kept'].append({'skill': key, 'reason': 'other_config', 'file': key})
                continue
            path = Path(key)
            try:
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
                def unedited():
                    if _sha(path.read_bytes()) != digest:
                        raise ValueError('edited')
                unedited()
                remove_file(path, recheck=unedited)
                with suppress(OSError):
                    path.parent.rmdir()  # only an empty skill folder
                results['skills'].append(key)
            except ValueError:
                results['kept'].append({'skill': key, 'reason': 'edited'})
            except FileNotFoundError:
                continue  # already gone
            except OSError:
                results['kept'].append({'skill': key, 'reason': 'unreadable'})
                pending_skills[key] = digest
                harness = active_skills[key]
                if harness in profiles:
                    pending_profiles[harness] = profiles[harness]
        remove_file(Path(state) / REGISTRY)
        retry_needed = bool(pending_profiles or pending_hooks or pending_skills)
        if retry_needed:
            _write_record(state, {'vault': record.get('vault'), 'hooks': pending_hooks,
                                  'profiles': pending_profiles, 'skills': pending_skills})
        else:
            remove_file(Path(state) / RECORD)
        results['links'] = len(links)
    return dict(results, status='partial' if retry_needed else 'uninstalled')


def _lines(command, result):
    status_ = result.get('status')
    if command == 'baglam':
        detail = {'disabled': 'Bu bağ için oturum özeti paylaşımı kapalı.',
                  'empty': 'Bu bağ için kullanılabilir bir oturum özeti yok.'}
        return ['Proje: ' + result['project'], result['context'] or detail[status_]]
    if command == 'bagla':
        if status_ == 'linked':
            return ['Bağlandı: ' + result['root'], 'Beyin\'deki proje adı: ' + result['project'],
                    'Bu klasörde yeni bir oturum aç; Beyin orada etkin olur. Geri almak için: beyin.py ayir']
        if status_ == 'already' and result.get('worktree'):
            return ['Bu klasör, bağlı "' + result['project'] + '" projesinin (' + result['root'] + ') git worktree\'si; '
                    'zaten o projeye sayılır, yeni bağ ya da ad almaz. Hiçbir şey değişmedi.']
        if status_ == 'already':
            return ['Bu klasör zaten bağlı (proje: ' + result['project'] + ').']
        return ['Vazgeçildi; hiçbir şey değişmedi.']
    if command == 'ayir':
        if status_ == 'unlinked':
            lines = ['Kapı bağı kaldırıldı: ' + result['root'] + ' (proje: ' + result['project'] + '). '
                     'Beyin\'e yazılmış kayıtlar yerinde kalır.']
        else:
            lines = ['Bu klasörün Kapı bağı yok; hiçbir şey değişmedi.']
        return lines + _coverage_lines(result)
    if command == 'durum':
        words = {'ok': 'yerinde', 'missing': 'klasör yok', 'changed': 'aynı yolda başka klasör var, yeniden bağla'}
        if result['links']:
            lines = ['Bağlı klasörler (' + str(len(result['links'])) + '):']
            lines += ['- ' + row['project'] + ': ' + row['root'] + ' (' + words[row['state']] + ')' for row in result['links']]
        else:
            lines = ['Bu bilgisayarda ' + str(result.get('count', 0)) + ' bağlı klasör var (liste için: beyin.py durum --hepsi).']
        here = result['here']
        lines.append({'linked': 'Bu klasör: bağlı, proje "' + str(here.get('project')) + '" (' + str(here.get('root')) + ').',
                      'vault': 'Bu klasör: Beyin kasasının kendisi.',
                      'stale': 'Bu klasör: bağlıydı ama aynı yolda artık başka bir klasör var; bir şey almaz. Yeniden bağla ya da ayir.',
                      'nested_git': 'Bu klasör: bağlı bir projenin içindeki ayrı bir git deposu; bir şey almaz.',
                      'worktree': 'Bu klasör: bağlı bir projenin git worktree\'si, ama bağ onaylanırken worktree\'ler '
                                  'yoktu; bir şey almaz. Onları da kapsaması için projenin klasöründe ayir, sonra bagla.',
                      }.get(here['state'], 'Bu klasör: bağlı değil.'))
        if here['state'] == 'linked':
            lines.append('Proje özeti bu bağda ' + ('var.' if here.get('summary') else 'yok.'))
        else:
            lines.extend(_coverage_lines(here))
        installed = [LABELS[h] for h, owner in result['clients'].items() if owner == 'mine']
        lines.append('Köprü kurulu istemciler: ' + (', '.join(installed) if installed else 'yok (beyin.py kapi kur)'))
        others = [LABELS[h] for h, owner in result['clients'].items() if owner in ('other', 'unidentified', 'mixed')]
        if others:
            lines.append('Başka bir kasaya ya da tanınmayan bir kuruluma ait: ' + ', '.join(others))
        stale = [LABELS[h] for h, owner in result['clients'].items() if owner == 'other_script']
        if stale:
            lines.append('Bağlı klasörleri okumayan eski bir köprü komutu: ' + ', '.join(stale) +
                         '. Kapı orada çalışmaz. Kapı ile kurduysan beyin.py kapi kur, proje köküyle kurduysan önceki '
                         'seçimlerle bridge --install çalıştır.')
        gone = [LABELS[h] for h, owner in result['clients'].items() if owner == 'python_missing']
        if gone:
            lines.append('Köprü komutundaki Python artık yok: ' + ', '.join(gone) + '. Beyin orada çalışmaz. Kapı ile '
                         'kurduysan beyin.py kapi kur, proje köküyle kurduysan önceki seçimlerle bridge --install çalıştır.')
        lines.append('Kapı bu sürümde Pi\'de, ikinci bir istemci profilinde ve Hermes\'te çalışmaz.')
        lines.append('Teslim: Kapı istemcinin metni modele ulaştırdığını göremez. Yeni oturumda ajan '
                     '"Beyin bridge active" notunu görüyorsa çalışıyor.')
        if result['status'] in ('too_new', 'unreadable'):
            lines.append('Kapı kaydı okunamadı ya da daha yeni bir sürümden: ' + REGISTRY + ' (durum klasöründe).')
        if result['status'] == 'other_vault':
            lines.append('Kapı kaydı başka bir kasaya ait. Bu kopyayı kendi durum klasörüyle kur.')
        return lines
    if command == 'kur':
        words = {'installed': 'kancalar kuruldu', 'kept': 'kancalar zaten bu kasanın',
                 'other': 'başka bir kasanın köprüsü var, dokunulmadı', 'unidentified': 'tanınmayan köprü, dokunulmadı',
                 'mixed': 'karışık köprü kaydı, dokunulmadı', 'unreadable': 'ayar dosyası okunamadı, dokunulmadı',
                 'error': 'kancalar yazılamadı, ayar dosyası olduğu gibi kaldı',
                 'other_profile': 'Kapı bu istemcinin başka bir ayar klasörüne kurulu, ikinci profil desteklenmiyor',
                 'other_script': 'bu kasanın eski bir köprü komutu var ve bağlı klasörleri okumuyor; '
                                 'önce beyin.py bridge --install ile yeniden kur',
                 'python_missing': 'proje köküyle kurulmuş köprünün komutundaki Python artık yok; '
                                   'önceki seçimlerle beyin.py bridge --install ile yeniden kur'}
        skills = {'written': 'skill yazıldı', 'kept': 'skill güncel', 'foreign': 'aynı yerde başka bir skill var, dokunulmadı',
                  'error': 'skill yazılamadı, kurulumu yeniden dene'}
        lines = ['Kapı kurulum sonucu:']
        for row in result['clients']:
            lines.append('- ' + LABELS[row['harness']] + ': ' + words.get(row['hooks'], row['hooks']) +
                         ('; ' + skills[row['skill']] if row.get('skill') else ''))
            if row['hooks'] == 'error' and 'different owner' in str(row.get('error', '')):
                lines.append('  Neden: ayar dosyasının sahibi bu kullanıcıdan farklı (örneğin yönetici yetkisiyle oluşturulmuş). '
                             'Sahibi değiştirip yeniden dene: icacls "<dosya>" /setowner <kullanıcı>')
        if any(row['harness'] == 'codex' and row['hooks'] == 'installed' for row in result['clients']):
            lines.append('Codex: kanca özelliği açık olmalı; yeni kancaları /hooks ile onayla.')
        if any(row.get('skill') in ('written', 'kept') for row in result['clients']):
            lines.append('Skill kurulan istemciyi yeniden başlat. Proje klasöründe ajana "hafızamı burada kullan" de.')
        return lines
    # kaldir
    heading = 'Kapı kısmen kaldırıldı: ' if result['status'] == 'partial' else 'Kapı kaldırıldı: '
    lines = [heading + str(len(result['hooks'])) + ' istemcinin kancaları, ' +
             str(len(result['skills'])) + ' skill dosyası, ' + str(result['links']) + ' bağlı klasör kaydı.']
    for row in result['kept']:
        lines.append('Bırakıldı: ' + (LABELS.get(row.get('harness'), '') or row.get('skill', '')) + ' (' +
                     {'project_roots': 'kendi proje kökleriyle kurulmuş köprü; beyin.py bridge --uninstall ile kaldır',
                      'edited': 'elle değiştirilmiş', 'unreadable': 'okunamadı, kayıtta tutuldu',
                      'other_config': 'kur başka bir ayar klasörüyle yapıldı (' + str(row.get('file')) +
                                      '); aynı CLAUDE_CONFIG_DIR / CODEX_HOME / XDG_CONFIG_HOME ile yeniden çalıştır'
                      }[row['reason']] + ')')
    return lines


def _coverage_lines(result):
    lines = []
    for harness, root in result.get('still_served_by') or ():
        lines.append('Dikkat: ' + LABELS[harness] + ' köprüsünün kendi proje kökü bu klasörü kapsıyor (' + root +
                     '); Beyin orada çalışmaya devam eder. Kaldırmak için: beyin.py bridge --harness ' + harness +
                     ' --uninstall')
    checked = [LABELS[h] for h in result.get('checked') or ()]
    if checked:
        lines.append('Denetlenen genel köprüler: ' + ', '.join(checked) + '. Pi\'nin kendi kökleri ve başka bir '
                     'ayar klasöründeki istemciler denetlenmedi. Ajanın daha önce öğrendiği Beyin komutu elle '
                     'kullanılabilir kalır.')
    return lines


def _print(text, stream):
    try:
        print(text, file=stream)
    except UnicodeEncodeError:  # a legacy console code page: keep the line, lose the letters
        encoding = getattr(stream, 'encoding', None) or 'ascii'
        print(text.encode(encoding, 'replace').decode(encoding), file=stream)


def main(argv, vault, state, as_json=False):
    # Redirected output is UTF-8 (#594). beyin.py does this too, but during a stopped update it can be an older one.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure') and not stream.isatty():
            stream.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(prog='beyin.py', description='Kapı: proje klasörünü Beyin\'e bağla')
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('bagla', help='Bu klasörü (ya da içinde olduğu git deposunu) bağla; onay penceresi açar')
    add.add_argument('klasor', nargs='?', help='Bağlanacak klasör (varsayılan: bulunduğun klasör)')
    add.add_argument('--ad', help='Beyin\'deki proje adı (varsayılan: klasör adı)')
    remove = sub.add_parser('ayir', help='Bu klasörün bağını kaldır')
    remove.add_argument('klasor', nargs='?')
    show = sub.add_parser('durum', help='Bu klasör ve köprü kurulu istemciler; --hepsi bütün bağları listeler')
    show.add_argument('klasor', nargs='?')
    show.add_argument('--hepsi', action='store_true', help='Bütün bağlı klasörleri yollarıyla listele')
    kapi = sub.add_parser('kapi', help='Kapı kurulumu: kur ya da kaldir')
    actions = kapi.add_subparsers(dest='islem', required=True)
    context = actions.add_parser('baglam', help='Seçilen klasörün onaylanmış son proje özetini göster')
    context.add_argument('klasor', nargs='?', help='Proje ya da alt klasörü (varsayılan: bulunduğun klasör)')
    setup = actions.add_parser('kur', help='Köprü kancalarını ve beyin-bagla skill\'ini istemcilere yaz')
    setup.add_argument('--istemci', action='append', choices=HARNESSES, help='Yalnız bu istemci (tekrarlanabilir)')
    teardown = actions.add_parser('kaldir', help='kur\'un yazdıklarını ve bütün bağları kaldır')
    for each in (add, remove, show, context, setup, teardown):
        each.add_argument('--json', action='store_true', help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    as_json = as_json or args.json
    command = args.islem if args.command == 'kapi' else args.command
    try:
        if command == 'bagla':
            result = link(vault, state, args.klasor, args.ad)
        elif command == 'ayir':
            result = unlink(state, args.klasor, vault)
        elif command == 'durum':
            result = status(vault, state, args.klasor, args.hepsi)
        elif command == 'baglam':
            result = folder_context(vault, state, args.klasor)
        elif command == 'kur':
            result = install(vault, state, args.istemci)
        else:
            result = uninstall(state, vault)
    except KapiError as exc:
        found = explain(exc)
        if as_json:
            print(json.dumps({'error': exc.code, 'message': str(exc), **found}, ensure_ascii=True))
        else:
            _print(str(exc) + ('\n' + found['hint'] if found else ''), sys.stderr)
        return 1
    if as_json:
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        _print('\n'.join(_lines(command, result)), sys.stdout)
    return 1 if result.get('status') in ('declined', 'partial', 'unavailable') else 0
