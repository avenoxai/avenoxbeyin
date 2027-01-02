"""The same data-only boundary on both sides of an encrypted backup."""
import os
from pathlib import Path
import re
import stat
import unicodedata

try:
    from beyin_v3_files import remove_file, rename_file, replace_file, write_file
except ImportError:
    # These commands need a complete installation, never fall back to in-place writes.
    raise ImportError('Yedek için eksik kurulumu önce beyin.py recover ile tamamla.') from None

from beyin_v3_notes import MAX_SOURCE_BYTES, validate_source_name
from beyin_v3_source_paths import EXCLUDED_FILES

_WINDOWS = os.name == 'nt'
MAX_BYTES = 48 << 20
EXTENSIONS = ('.md', '.markdown', '.txt', '.csv', '.pdf', '.docx', '.xlsx', '.pptx',
              '.png', '.jpg', '.jpeg', '.gif', '.webp', '.heic', '.avif',
              '.mp3', '.m4a', '.wav', '.ogg', '.flac', '.mp4', '.mov', '.webm')
# A receipt without its privacy markers can disclose private note summaries on a fresh install.
_RECEIPT = re.compile(r'receipts/[0-9a-f]{64}\.md(?:\.(?:view-provenance|private-[0-9]{1,10})\.json)?')
_SKIP_DIRS = {'node_modules', '__pycache__', 'scripts', 'runtime', 'venv'}
_SKIP_FILES = EXCLUDED_FILES | {'hermes.md', 'copilot-instructions.md', 'agents.local.md'}
_CREDENTIAL = re.compile(r'credentials?|secrets?|auth|tokens?|passwords?|passphrases?|api[-_ ]?keys?|'
                         r'private[-_ ]?keys?|id_rsa|id_ed25519|parola(?:lar)?|şifre(?:ler)?|sifre(?:ler)?')
_INVALID = 'Yedek için geçersiz veya taşınamayan dosya yolu.'
BLOCKED = ("Yedeği durduran dosya var: adı her sistemde açılamaz ya da bir başkasıyla çakışır, veya 48 MiB'den büyük. "
           'Adını değiştir ya da onu kasadan çıkar.')
_CHANGED = 'Yedek alınırken dosya okunamadı veya değişti. Yazma bitince tekrar dene.'


def _key(part):
    return unicodedata.normalize('NFC', part.casefold()).replace('ı', 'i').replace('\u0307', '')


def _data(name, leaf):
    key = _key(leaf)
    if leaf.lower().endswith(EXTENSIONS):
        return key not in _SKIP_FILES and not _CREDENTIAL.fullmatch(key.rpartition('.')[0])
    return bool(_RECEIPT.fullmatch(name))


def validate(name: str) -> None:
    """Reject invalid components as written, before pathlib can collapse them."""
    if not isinstance(name, str) or len(name) > MAX_SOURCE_BYTES:
        raise ValueError(_INVALID)
    try:
        validate_source_name(name)  # visible, portable, relative, including Windows devices and streams
    except ValueError:
        raise ValueError(_INVALID) from None
    parts = name.split('/')
    if (any(re.search(r'~[0-9]', part) for part in parts)
            or any(_key(part) in _SKIP_DIRS for part in parts[:-1])
            or not _data(name, parts[-1])):
        raise ValueError(_INVALID)


def validate_names(names: list[str]) -> None:
    """Two directory spellings may alias even if none of their children do."""
    for name in names:
        validate(name)
    # Sort by components so every shared prefix forms a contiguous range.
    previous = []
    for parts in sorted((name.split('/') for name in names), key=lambda path: tuple(map(_key, path))):
        if previous:
            for left, right in zip(previous, parts):
                if _key(left) != _key(right):
                    break
                if left != right:
                    raise ValueError('Yedekte çakışan klasör adları var.')
            else:  # identical paths, or one is both a file and a directory
                raise ValueError('Yedekte çakışan dosya adları var.')
        previous = parts


def _link(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _fingerprint(info):
    if _link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(_CHANGED)
    if info.st_size > MAX_BYTES:
        raise ValueError('Yedekte dosya başına en fazla 48 MiB destekleniyor.')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def scan(vault: Path, state: Path, *, skipped=None, blocking=None) -> dict[str, tuple]:
    """Return eligible files only. Missing permissions are errors, never an empty subtree.

    A file that no backup can hold stops it; only the local preview asks for the names, in `blocking`."""
    files, stops, seen = {}, [] if blocking is None else blocking, {}

    def skip(path):
        name = path.relative_to(root).as_posix()
        if _RECEIPT.fullmatch(name):
            raise ValueError('Oturum kayıtları ve gizlilik işaretleri normal dosya olmalı.')
        if skipped is not None:  # local scope preview only
            skipped.append(name)

    try:
        root, local = vault.resolve(strict=True), state.resolve()
        if _link(vault.lstat()) or root.is_relative_to(local):
            raise ValueError(_INVALID)
        pending = [root]
        while pending:
            directory = pending.pop()
            if _link(directory.lstat()):
                raise ValueError(_CHANGED)
            entries = list(directory.iterdir())
            if directory != root and any(p.name.casefold() == '.git' for p in entries):
                skip(directory)  # a separate checkout is not part of this vault
                continue
            for path in entries:
                if path.name.startswith('.') or path == local:
                    skip(path)
                    continue
                info = path.lstat()  # DirEntry.stat can return zero inode and link count on Windows
                if _link(info) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_HIDDEN:
                    skip(path)
                    continue
                if stat.S_ISDIR(info.st_mode) and _key(path.name) not in _SKIP_DIRS:
                    pending.append(path)
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    name = path.relative_to(root).as_posix()
                    if _data(name, path.name):
                        try:
                            validate(name)
                            files[name] = _fingerprint(info)
                        except ValueError:
                            stops.append(name)
                        continue
                skip(path)
    except (OSError, RuntimeError):
        raise ValueError(_CHANGED) from None
    for path in {'/'.join(parts[:count]) for parts in (name.split('/') for name in files)
                 for count in range(1, len(parts) + 1)}:
        if (other := seen.setdefault(_key(path), path)) != path:  # as validate_names refuses on the other side
            stops += [other, path]
    if stops and blocking is None:
        raise ValueError(BLOCKED + ' Adları yerelde yedek kapsam --liste gösterir.')
    return files


def read(vault: Path, name: str, fingerprint: tuple) -> bytes:
    """Never read a replacement file, even when swapped in between the scan and the open."""
    validate(name)
    try:
        path = vault / name
        if (any(_link(parent.lstat()) for parent in path.parents if parent.is_relative_to(vault))
                or _fingerprint(path.lstat()) != fingerprint):
            raise ValueError(_CHANGED)
        flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
                 | getattr(os, 'O_NONBLOCK', 0))
        with os.fdopen(os.open(path, flags), 'rb') as source:
            # On Windows CPython can report creation time in lstat's ctime
            # and change time in fstat's. Compare each clock only with itself.
            opened = _fingerprint(os.fstat(source.fileno()))
            if opened != fingerprint and not (_WINDOWS and opened[:4] == fingerprint[:4]):
                raise ValueError(_CHANGED)
            data = source.read(fingerprint[2] + 1)
            if len(data) != fingerprint[2] or _fingerprint(os.fstat(source.fileno())) != opened:
                raise ValueError(_CHANGED)
            if _WINDOWS and _fingerprint(path.lstat()) != fingerprint:
                raise ValueError(_CHANGED)
            return data
    except OSError:
        raise ValueError(_CHANGED) from None
