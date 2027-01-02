"""Git transport for ciphertext only. No vault index, checkout, filters or tracking remotes."""
from functools import wraps
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from beyin_v3_devices import find_git
from beyin_v3_yedek_files import write_file

REF = 'refs/heads/beyin-yedek'
PENDING = 'refs/beyin/pending'
HEADER = b'age-encryption.org/v1\n'
MAX_FILE = 64 << 20
MAX_TOTAL = 2 << 30
NAME = re.compile(r'(?:head|[0-9a-f]{32})\.age')
SHA = re.compile(r'[0-9a-f]{40}')
GITHUB = re.compile(r'(?:https://github\.com/|git@github\.com:)[A-Za-z0-9][A-Za-z0-9-]{0,38}/[\w.-]{1,104}', re.ASCII)
INVALID = 'Yedekte beklenmeyen dosya, boyut veya içerik var.'
FAILED = 'Git işlemi başarısız. Depo, erişim izni, bağlantı ve Git kurulumunu kontrol edin.'


def _private_errors(operation):
    @wraps(operation)
    def run(*args, **kwargs):
        try:
            return operation(*args, **kwargs)
        except (OSError, RuntimeError, UnicodeError):
            raise ValueError(FAILED) from None
    return run


@_private_errors
def validate_remote(remote: str) -> str:
    """Only credential-free GitHub addresses and existing, trusted local bare repositories."""
    if isinstance(remote, str) and GITHUB.fullmatch(remote) and remote.rsplit('/', 1)[1] not in ('.', '..'):
        return remote
    if isinstance(remote, str) and not re.search(r'[\x00-\x1f\x7f]', remote):
        path = Path(remote)
        if path.is_absolute() and not remote.startswith(('//', '\\\\')):
            path = path.resolve()
            if ((path / 'HEAD').is_file() and (path / 'objects').is_dir() and (path / 'refs').is_dir()
                    and _git(path, 'rev-parse', '--is-bare-repository').strip() == b'true'):
                # Local Git also launches a server process. Accept only a plain backup target.
                keys = _git(path, 'config', '--local', '--no-includes', '--name-only', '--list')
                if (all(k.startswith(b'core.') and k not in (b'core.hookspath', b'core.fsmonitor')
                        for k in keys.splitlines())
                        and not any(not hook.name.endswith('.sample') for hook in (path / 'hooks').glob('*'))):
                    return str(path)
    raise ValueError('Kimlik bilgisi içermeyen bir GitHub adresi veya yerel yalın Git deposu gerekli.')


def _git(repo, *args, data=b'', cwd=None):
    executable = find_git(Path(__file__).resolve().parents[2])
    if not executable:
        raise ValueError(FAILED)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0',
               GIT_ALLOW_PROTOCOL='https:ssh:file', GIT_NO_REPLACE_OBJECTS='1',
               GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=yes',
               NoDefaultCurrentDirectoryInExePath='1')
    command = [executable, '--git-dir=' + str(repo), '-c', 'core.hooksPath=' + os.devnull,
               '-c', 'core.fsmonitor=false', '-c', 'credential.helper=!gh auth git-credential',
               '-c', 'user.name=Beyin', '-c', 'user.email=backup@example.invalid',
               '-c', 'fetch.fsckObjects=true', '-c', 'http.followRedirects=false', *args]
    try:
        return subprocess.run(command, cwd=cwd or repo, input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env, timeout=600, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise ValueError(FAILED) from None


def _serve(remote, side):
    """Git asks who owns a repository on a disk, and a FAT or exFAT disk cannot tell. The address was checked above."""
    return [f'--{side}-pack=git -c safe.directory=* {side}-pack'] if Path(remote).is_absolute() else []


def _init(repo):
    repo.mkdir(mode=0o700, exist_ok=True)
    if repo.is_symlink():
        raise ValueError(INVALID)
    if not any(repo.iterdir()):
        _git(repo, 'init', '--bare', '--template=', '--initial-branch=beyin-yedek')
    if _git(repo, 'rev-parse', '--is-bare-repository').strip() != b'true':
        raise ValueError(INVALID)


def _objects(store, expected):
    if store.is_symlink() or 'head.age' not in expected or {p.name for p in store.iterdir()} != set(expected):
        raise ValueError(INVALID)
    objects, total = {}, 0
    for name in sorted(expected):
        if not NAME.fullmatch(name):
            raise ValueError(INVALID)
        path = store / name
        info = path.lstat()
        total += info.st_size
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE or total > MAX_TOTAL:
            raise ValueError(INVALID)
        with path.open('rb') as src:
            content = src.read(info.st_size + 1)
        if (len(content) != info.st_size or not content.startswith(HEADER)
                or hashlib.sha256(content).hexdigest() != expected[name]):
            raise ValueError(INVALID)
        # Match the exact bytes verified above against Git's object IDs even if a writer races us.
        oid = hashlib.sha1(f'blob {len(content)}\0'.encode(), usedforsecurity=False)
        oid.update(content)
        objects[name] = oid.hexdigest()
    return objects


@_private_errors
def push(store: Path, remote: str, *, expected: dict[str, str]) -> str:
    """Publish a single validated tree. Only the local writer can advance this branch."""
    remote = validate_remote(remote)
    objects = _objects(store, expected)
    repo = store.absolute().parent / 'history.git'
    _init(repo)
    target = repo / 'target.sha256'
    digest = hashlib.sha256(remote.encode()).digest()
    if target.exists() and target.read_bytes() != digest:
        raise ValueError('Yedek hedefi değişmiş. Ayrı bir yedek alanı kullanın.')
    refs = _git(repo, 'for-each-ref', '--format=%(refname) %(objectname)').decode('ascii').splitlines()
    tracked = dict(line.split(' ', 1) for line in refs)
    if (tracked and not target.exists() or tracked.keys() - {REF, PENDING}
            or not all(SHA.fullmatch(value) for value in tracked.values())):
        raise ValueError(INVALID)
    refs = _git(repo, 'ls-remote', '--refs', *_serve(remote, 'upload'), remote).splitlines()
    if refs and (len(refs) != 1 or not re.fullmatch(rb'[0-9a-f]{40}\t' + REF.encode(), refs[0])):
        raise ValueError('Yedek için boş, ayrı bir depo gerekli.')
    tip = refs[0][:40].decode('ascii') if refs else None
    local = tracked.get(REF)
    if tip != local:
        # The server may have accepted a push just before the response was lost.
        if not tip or tip != tracked.get(PENDING):
            raise ValueError('Depo boş değil veya başka bir yerde değişmiş. Gönderim durduruldu.')
        _git(repo, 'update-ref', REF, tip, local or '0' * 40)
        local = tip
    if not target.exists():
        write_file(target, digest)
    previous = _tree(repo, local) if local else {}
    changed = [name for name, oid in objects.items() if name not in previous or oid != previous[name][0]]
    if changed or len(previous) != len(objects):
        if changed:
            ids = _git(repo, 'hash-object', '-w', '--no-filters', '--stdin-paths',
                       cwd=store, data=('\n'.join(changed) + '\n').encode()).splitlines()
            if ids != [objects[name].encode() for name in changed]:
                raise ValueError(INVALID)
        entries = ''.join(f'100644 blob {oid}\t{name}\n' for name, oid in objects.items())
        tree = _git(repo, 'mktree', data=entries.encode()).strip().decode('ascii')
        parent = ['-p', local] if local else []
        new = _git(repo, 'commit-tree', tree, *parent, data=b'Beyin backup\n').strip().decode('ascii')
        # A failed attempt never becomes a parent of a later snapshot unless published.
        _git(repo, 'update-ref', PENDING, new)
        _git(repo, 'push', '--no-verify', *_serve(remote, 'receive'), remote, f'{new}:{REF}')
        _git(repo, 'update-ref', REF, new, local or '0' * 40)
        local = new
    if PENDING in tracked or local != tip:
        _git(repo, 'update-ref', '-d', PENDING)
    return local


def _tree(repo, commit):
    result, total = {}, 0
    for entry in _git(repo, 'ls-tree', '-lz', commit).split(b'\0'):
        if not entry:
            continue
        match = re.fullmatch(rb'100644 blob ([a-f0-9]{40}) +([0-9]{1,10})\t([a-z0-9.]+)', entry)
        if not match:
            raise ValueError(INVALID)
        oid, size, name = match[1].decode(), int(match[2]), match[3].decode()
        total += size
        if not NAME.fullmatch(name) or name in result or size > MAX_FILE or total > MAX_TOTAL:
            raise ValueError(INVALID)
        result[name] = oid, size
    if 'head.age' not in result:
        raise ValueError(INVALID)
    return result


def _extract(repo, dest, batch):
    lines = ''.join(oid + '\n' for oid, _ in batch.values())
    output = _git(repo, 'cat-file', '--batch', data=lines.encode())
    start = 0
    for name, (oid, size) in batch.items():
        prefix = f'{oid} blob {size}\n'.encode()
        if not output.startswith(prefix + HEADER, start) or size < len(HEADER):
            raise ValueError(INVALID)
        start += len(prefix)
        end = start + size
        if output[end:end + 1] != b'\n':
            raise ValueError(INVALID)
        with (dest / name).open('xb') as out:
            out.write(memoryview(output)[start:end])
        start = end + 1


@_private_errors
def fetch(dest: Path, remote: str, revision: str | None = None) -> str:
    """Fetch a snapshot without checking out even a single filename from the remote."""
    remote = validate_remote(remote)
    if revision is not None and not SHA.fullmatch(revision):
        raise ValueError('Tam yedek kimliği gerekli.')
    dest.mkdir(mode=0o700, exist_ok=True)
    if dest.is_symlink() or any(dest.iterdir()):
        raise ValueError('İndirme klasörü boş olmalı.')
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        repo = Path(temp).resolve()
        _init(repo)
        _git(repo, 'fetch', '--no-tags', '--depth=1', '--no-recurse-submodules',
             *_serve(remote, 'upload'), remote, revision or REF)
        commit = _git(repo, 'rev-parse', '--verify', 'FETCH_HEAD^{commit}').strip().decode('ascii')
        if not SHA.fullmatch(commit) or (revision is not None and revision != commit):
            raise ValueError(INVALID)
        batch, total = {}, 0
        for name, (oid, size) in _tree(repo, commit).items():
            if batch and total + size > 8 << 20:
                _extract(repo, dest, batch)
                batch, total = {}, 0
            batch[name] = oid, size
            total += size
        _extract(repo, dest, batch)
    return commit
