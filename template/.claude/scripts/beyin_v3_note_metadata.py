"""Stage Markdown rewrites on the destination filesystem and validate metadata before rename."""
from contextlib import contextmanager, ExitStack, suppress
import errno
import os
from pathlib import Path
import stat
import sys
import tempfile
import uuid
try:
    from beyin_v3_files import remove_file, rename_file, replace_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from os import rename as rename_file

    def replace_file(source, destination, **_):
        os.replace(source, destination)

    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)


class NoteReplacementRefused(OSError):
    """The final metadata check refused publication before os.replace was called."""


def publish_new(staged, path):
    """Give a complete file in the same folder its final name, or raise FileExistsError.

    Yakala, editors and sync clients do not take the note writer's lock. A name one of them
    used after the last check is never replaced, and a reader sees nothing or the whole file.
    """
    if os.name == 'nt':
        rename_file(staged, path)  # Windows refuses every existing destination.
        return
    try:
        if not hasattr(os, 'link'):  # Termux
            raise OSError(errno.ENOSYS, 'hard links are not available on this platform')
        os.link(staged, path)
    except OSError:
        # A taken name, or a volume without hard links: reserve the name, which fails when it is
        # taken, then replace only that reservation.
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        try:
            replace_file(staged, path)
        except BaseException:
            remove_file(path)
            raise
    else:
        with suppress(OSError):  # published; the caller's cleanup tries this name again
            remove_file(staged)


def create_note(path, text, *, newline=''):
    """Create a note with the mode an ordinary new file gets; FileExistsError when it exists."""
    staged = path.with_name(f'.beyin-note-{uuid.uuid4().hex[:8]}.tmp')
    try:
        with staged.open('x', encoding='utf-8', newline=newline) as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        publish_new(staged, path)
    finally:
        remove_file(staged)


def _staging_is_private(directory_mode, note_mode):
    """True when the staging directory is no more open than the note it holds.

    A filesystem that cannot express POSIX permissions (WSL's drvfs mount without
    the metadata option, #1124) reports every entry as 0777 and ignores chmod.
    The staging directory is then as open as the note itself, which is no more
    exposure than the note already carries. A directory that is more open than the
    note is still refused.
    """
    return not (directory_mode & 0o077 & ~note_mode)


def _single_link(info):
    """True unless another name points at the same file.

    Google Drive for desktop serves every file through a virtual filesystem that
    reports no link count at all (st_nlink == 0): os.lstat, os.fstat and the Win32
    handle all report 0, for new files as well (#1163). A count of 0 is not a second
    link, so Windows accepts it. A POSIX count of 0 means the file was unlinked
    while open, which stays refused.
    """
    if info.st_nlink == 1:
        return True
    return os.name == 'nt' and info.st_nlink == 0


def _snapshot(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or not _single_link(info) or getattr(info, 'st_reparse_tag', 0):
        raise OSError('note replacement requires a single-link regular file')
    return info


# OneDrive and its like set and clear these by themselves, some seconds after a write as well: sparse, reparse,
# offline, recall on open, pinned ("Always keep on this device"), unpinned, recall on data access.
_CLOUD_ATTRIBUTES = 0x5C1600


def _file_attributes(info):
    return getattr(info, 'st_file_attributes', 0) & ~_CLOUD_ATTRIBUTES


def _stamp(info):
    if info is None:
        return None
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_uid, info.st_gid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns, getattr(info, 'st_flags', 0),
            _file_attributes(info))


class _LibcAttributes:
    """Bounded reads through libc; Darwin's calls take extra trailing arguments."""

    def _size(self, function, args, tail=()):
        import ctypes
        size = function(*args, None, 0, *tail)
        if size < 0:
            raise OSError(ctypes.get_errno(), 'cannot read note extended attributes')
        if size > 1024 * 1024:
            raise OSError('note extended attribute exceeds the supported copy size')
        return size

    def _read(self, function, args, tail=()):
        import ctypes
        size = self._size(function, args, tail)
        buffer = ctypes.create_string_buffer(size)
        count = function(*args, buffer, size, *tail)
        if count != size:
            raise OSError('note extended attributes changed or could not be read')
        return buffer.raw


class _DarwinAttributes(_LibcAttributes):
    """Python does not expose Darwin's descriptor-based extended attribute API."""

    # macOS stamps this on a file for the application that created it and does
    # not let another writer copy, add or remove it, so a staged note can differ
    # here: another value, or the stamp on one side only (launchd and git write none).
    system_managed = frozenset({b'com.apple.provenance'})
    # macOS also manages the access label. A staged note may lack the original's
    # label or carry another value; macOS may reapply it after replacement,
    # depending on the destination. A staged note may not gain one.
    # Google Drive for desktop adds its item id a few seconds after a file appears,
    # along with the last-used date (#1411). Never copy the id to the staged note:
    # Drive could then see the staged file as the note itself, and once moved such
    # a note to the trash. Without it, Drive normally keeps the same item for the path.
    system_restamped = frozenset({b'com.apple.macl', b'com.apple.lastuseddate#PS',
                                  b'com.google.drivefs.item-id#S'})
    # A staging file that lived long enough to get its own id would replace the
    # note's Drive item with a new one.
    provider_identity = frozenset({b'com.google.drivefs.item-id#S'})
    # Plain facts about the file that macOS apps leave on a note: the text encoding of a
    # Cocoa save, Finder info and tags, the download address. The staged note gets the same
    # values. com.apple.quarantine is a security decision and stays refused.
    copied = frozenset({b'com.apple.TextEncoding', b'com.apple.FinderInfo',
                        b'com.apple.metadata:_kMDItemUserTags', b'com.apple.metadata:kMDItemWhereFroms'})

    def __init__(self):
        import ctypes
        self.lib = ctypes.CDLL(None, use_errno=True)
        pointer, size = ctypes.c_void_p, ctypes.c_size_t
        self.lib.flistxattr.argtypes = [ctypes.c_int, pointer, size, ctypes.c_int]
        self.lib.fgetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, pointer, size, ctypes.c_uint32, ctypes.c_int]
        self.lib.fsetxattr.argtypes = self.lib.fgetxattr.argtypes
        self.lib.acl_free.argtypes = [pointer]
        self.lib.acl_get_fd.restype = ctypes.c_void_p
        self.lib.flistxattr.restype = self.lib.fgetxattr.restype = ctypes.c_ssize_t

    def check_acl(self, fd):
        import ctypes
        acl = self.lib.acl_get_fd(fd)
        if acl:
            self.lib.acl_free(ctypes.c_void_p(acl))
            raise OSError('cannot safely replace a note with an extended ACL')
        error = ctypes.get_errno()
        if error != errno.ENOENT:  # Darwin reports no ACL on this open inode.
            raise OSError(error, 'cannot inspect note ACL')

    def names(self, fd):
        names = self._read(self.lib.flistxattr, (fd,), (0,))
        names = set(filter(None, names.split(b'\0')))
        # The access-label exception still enforces the size limit.
        for name in names & self.system_restamped:
            self._size(self.lib.fgetxattr, (fd, name), (0, 0))
        return names

    def get(self, fd, name):
        return self._read(self.lib.fgetxattr, (fd, name), (0, 0))

    def set(self, fd, name, value):
        import ctypes
        if self.lib.fsetxattr(fd, name, value, len(value), 0, 0) != 0:
            raise OSError(ctypes.get_errno(), 'cannot preserve note extended attribute')


class _LinuxAttributes:
    # The ntfs3 driver stamps WSL-style owner, group, mode and device attributes on
    # every file Linux creates, and a note written on Windows has none (#1601).
    # They only mirror st_uid, st_gid and st_mode, which _prepare_posix checks itself.
    system_managed = frozenset({b'$LXUID', b'$LXGID', b'$LXMOD', b'$LXDEV'})

    @staticmethod
    def names(fd):
        return {os.fsencode(name) for name in os.listxattr(fd)}

    @staticmethod
    def get(fd, name):
        return os.getxattr(fd, name)

    @staticmethod
    def set(fd, name, value):
        os.setxattr(fd, name, value)


class _BionicAttributes(_LibcAttributes):
    """Android's bionic libc has the descriptor-based xattr calls Python lacks.

    Termux runs CPython without os.listxattr/os.getxattr/os.setxattr, but bionic
    exports flistxattr/fgetxattr/fsetxattr, so the same checks Darwin performs
    are possible through ctypes.
    """

    # The SELinux label is managed by the kernel and cannot be set by an
    # unprivileged writer, so it is never transferred and never compared.
    system_managed = frozenset({b'security.selinux'})

    def __init__(self):
        import ctypes
        # bionic exports the calls from libc.so; the running process also links
        # libc, so its global scope is the fallback for a build that hides them.
        self.lib = None
        for candidate in ('libc.so', None):
            try:
                lib = ctypes.CDLL(candidate, use_errno=True)
            except (OSError, TypeError):
                # The global scope is not a library name on every platform (Windows
                # rejects it), so a refused candidate only means the next one.
                continue
            if all(hasattr(lib, name) for name in ('flistxattr', 'fgetxattr', 'fsetxattr')):
                self.lib = lib
                break
        if self.lib is None:
            raise OSError('cannot verify note access metadata on this platform')
        pointer, size = ctypes.c_void_p, ctypes.c_size_t
        self.lib.flistxattr.argtypes = [ctypes.c_int, pointer, size]
        self.lib.fgetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, pointer, size]
        self.lib.fsetxattr.argtypes = [ctypes.c_int, ctypes.c_char_p, pointer, size, ctypes.c_int]
        self.lib.flistxattr.restype = self.lib.fgetxattr.restype = ctypes.c_ssize_t

    def names(self, fd):
        names = self._read(self.lib.flistxattr, (fd,))
        return set(filter(None, names.split(b'\0')))

    def get(self, fd, name):
        return self._read(self.lib.fgetxattr, (fd, name))

    def set(self, fd, name, value):
        import ctypes
        if self.lib.fsetxattr(fd, name, value, len(value), 0) != 0:
            raise OSError(ctypes.get_errno(), 'cannot preserve note extended attribute')


def _metadata_api():
    """The extended-attribute backend this platform can use, or None when it has none.

    Termux reports 'android' since Python 3.13 and older Termux builds report
    'linux' without os.listxattr; bionic's libc carries the same descriptor-based
    calls Darwin uses, so the metadata checks stay possible there (#1297).
    """
    if sys.platform == 'darwin':
        return _DarwinAttributes()
    if sys.platform.startswith('linux') and hasattr(os, 'listxattr'):
        return _LinuxAttributes()
    if sys.platform == 'android' or sys.platform.startswith('linux'):
        return _BionicAttributes()
    return None


def _check_provider_identity(api, staged):
    if getattr(api, 'provider_identity', frozenset()) & api.names(staged):
        raise OSError('staged note already has its own Google Drive item id; retry the edit')


def copy_attributes(source, path):
    """Give the file at `path` the attributes of the open file `source` that a note edit keeps: user.* and, on
    macOS, Finder tags, text encoding and download address. A file system without them stops no write."""
    with suppress(OSError):
        api = _metadata_api()
        names = api.names(source) if api is not None else ()
        kept = [name for name in names if name.startswith(b'user.') or name in getattr(api, 'copied', ())]
        if kept:
            target = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
            try:
                for name in kept:
                    with suppress(OSError):  # one that is too large does not cost the others
                        api.set(target, name, api.get(source, name))
            finally:
                os.close(target)


def _apply_permissions_and_attributes(api, source, staged, mode):
    system_managed = getattr(api, 'system_managed', frozenset())
    names, inherited = api.names(source) - system_managed, api.names(staged) - system_managed
    if b'system.posix_acl_access' in names | inherited:
        raise OSError('cannot safely replace a note with an extended ACL')
    if inherited - names:
        raise OSError('staged note inherited different extended attributes')
    _check_provider_identity(api, staged)
    if b'com.apple.decmpfs' in names - inherited:
        # Compression metadata can describe the old contents; never transplant it.
        raise OSError('cannot safely transfer a non-user note extended attribute: com.apple.decmpfs')
    restamped = names & getattr(api, 'system_restamped', frozenset())
    copied = getattr(api, 'copied', frozenset())
    for name in sorted(names):
        if name.startswith(b'user.') or name in copied:
            api.set(staged, name, api.get(source, name))
        elif name not in inherited and name not in restamped:
            raise OSError(f'cannot safely transfer a non-user note extended attribute: {os.fsdecode(name)}')
    # Some filesystems require write permission to set user xattrs on a read-only note.
    os.fchmod(staged, mode)
    if (api.names(staged) - system_managed) | restamped != names:
        raise OSError('could not verify note extended attributes after applying permissions')
    changed = sorted(n for n in names - restamped if api.get(source, n) != api.get(staged, n))
    if changed:
        listed = ', '.join(os.fsdecode(n) for n in changed)
        raise OSError(f'could not verify note extended attributes after applying permissions: {listed}')


# iCloud puts UF_TRACKED (rename/delete tracking) on every synced file and re-adds it after replace (#1068).
_IGNORED_FLAGS = getattr(stat, 'UF_TRACKED', 0x40) if sys.platform == 'darwin' else 0


def _prepare_posix(source, staged, info, api):
    flags = getattr(info, 'st_flags', 0) & ~_IGNORED_FLAGS
    if info.st_mode & 0o7000 or flags:
        raise OSError('cannot safely replace a note with special permission bits or file flags')
    target = os.fstat(staged)
    if target.st_uid != info.st_uid:
        raise OSError('cannot preserve note owner')
    if target.st_gid != info.st_gid:
        os.fchown(staged, -1, info.st_gid)
    _apply_permissions_and_attributes(api, source, staged, stat.S_IMODE(info.st_mode))
    target = os.fstat(staged)
    if (target.st_uid, target.st_gid, target.st_mode) != (info.st_uid, info.st_gid, info.st_mode):
        raise OSError('could not verify note owner, group and permissions')
    if getattr(target, 'st_flags', 0) & ~_IGNORED_FLAGS != flags:
        raise OSError('staged note has different file flags')


def _attribute_refusal(path, attributes):
    if attributes & stat.FILE_ATTRIBUTE_READONLY:
        # An agent reads this: the lock can be the user's own choice, so it is not told to remove it.
        return OSError(f'note is read-only and was not changed: {path}; '
                       'ask the user before clearing its read-only attribute')
    return OSError(f'staged note has different Windows file attributes: {path}')


@contextmanager
def staged_note(path, data, *, expected_exists=None):
    """Yield the rename so note-edit can journal before it and record success before cleanup."""
    path.parent.mkdir(parents=True, exist_ok=True)
    info = _snapshot(path)
    if expected_exists is not None and expected_exists != (info is not None):
        raise OSError('note existence changed before replacement')
    with ExitStack() as stack:
        directory = path.parent
        source = None
        if info is not None and os.name != 'nt':
            api = _metadata_api()
            if api is None:
                raise OSError('cannot verify note access metadata on this platform')
            source = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stack.callback(os.close, source)
            if _stamp(os.fstat(source)) != _stamp(info):
                raise OSError('note changed before staging')
            # A writable or readable final mode must never expose a pending rewrite.
            directory = Path(tempfile.mkdtemp(prefix='.beyin-note-', dir=path.parent))
            stack.callback(directory.rmdir)
            directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, directory_fd)
            private = os.fstat(directory_fd)
            if (private.st_uid != os.geteuid() or
                    not _staging_is_private(private.st_mode, info.st_mode)):
                raise OSError('filesystem cannot provide a private staging directory for this note')
            if sys.platform == 'darwin':
                api.check_acl(source)
                api.check_acl(directory_fd)
        # Darwin exFAT can persist the hidden flag of a dot-named file across rename.
        # For replacements the private, dot-named directory already hides the temp
        # contents; do not give the file a hidden basename or ignore the flag check.
        prefix = 'beyin-note-' if source is not None and sys.platform == 'darwin' else '.beyin-note-'
        fd, name = tempfile.mkstemp(prefix=prefix, suffix='.tmp', dir=directory)
        try:
            with os.fdopen(fd, 'wb') as handle:
                if source is not None and sys.platform == 'darwin':
                    api.check_acl(fd)
                if info is not None and os.name == 'nt':
                    from beyin_v3_bridge import _copy_windows_security_metadata, _check_windows_replacement_metadata
                    # The staged file carries this session's group and DACL; a note another session
                    # wrote carries that session's. The staged file adopts the note's own access
                    # metadata before the comparison (#1518).
                    _copy_windows_security_metadata(path, name)
                    _check_windows_replacement_metadata(path, name)
                    # Keep encryption, compression and other file attributes inherited on the stage.
                    ignored = stat.FILE_ATTRIBUTE_ARCHIVE | stat.FILE_ATTRIBUTE_NORMAL
                    if (_file_attributes(info) ^ _file_attributes(os.stat(name))) & ~ignored:
                        raise _attribute_refusal(path, info.st_file_attributes)
                handle.write(data)
                handle.flush()
                if source is not None:
                    _prepare_posix(source, fd, info, api)
                os.fsync(fd)

            def look(waiting=False):
                try:
                    if _stamp(_snapshot(path)) != _stamp(info):
                        raise OSError('note or permissions changed before replacement')
                    if info is not None and os.name == 'nt':
                        # Windows ctime can be the creation time, even after an ACL change.
                        _check_windows_replacement_metadata(path, name)
                    if source is not None:
                        # The caller may journal between staging and this rename.
                        staged = os.open(name, os.O_RDONLY | os.O_NOFOLLOW)
                        try:
                            _check_provider_identity(api, staged)
                        finally:
                            os.close(staged)
                except OSError as exc:
                    if waiting and isinstance(exc, PermissionError):
                        raise  # still held: replace_file goes on waiting
                    raise NoteReplacementRefused(str(exc)) from exc

            def publish():
                look()
                if info is not None:
                    replace_file(name, path, recheck=lambda: look(waiting=True))
                    return
                try:
                    publish_new(name, path)
                except FileExistsError as exc:
                    raise NoteReplacementRefused('note existence changed before replacement') from exc

            yield publish
        finally:
            remove_file(name)


def atomic_note(path, text, *, expected_exists=None):
    from beyin_v3_notes import _fsync_parent
    with staged_note(path, text.encode('utf-8'), expected_exists=expected_exists) as publish:
        publish()
    _fsync_parent(path)
