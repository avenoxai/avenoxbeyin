"""The one way to write, rename and remove a file that another program may be using.

An antivirus scan, OneDrive, the search indexer or an editor can hold a file for a moment. Windows then
refuses to replace, rename or remove it (WinError 5, 32 or 33), although the same call works a moment
later. A write also must never leave half a file behind when the disk is full or the process is killed.

    write_file(path, data)            the old file stays until the whole new one takes its place
    replace_file(source, destination) os.replace
    rename_file(source, destination)  os.rename; on Windows it refuses an existing destination
    remove_file(path)                 a file that is already gone is fine

An update can stop half way and leave a new module without this file, so import these names with a
fallback, as the modules beside this one do. beyin_v3_update.py (it must run alone in that state),
beyin_v3_yakala.py and some extras (each can be copied and run alone) carry the same _read_only and
_patiently; tests/v3_file_writes_test.py fails when a copy differs or code replaces a file another way.
"""
import errno
import os
import stat
import time

WAITS = (0.015, 0.03, 0.06, 0.12, 0.24, 0.48)  # seconds between the attempts; under one second in all


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _patiently(operation, *paths, waits=WAITS, recheck=None):
    """Run a rename or a removal; wait only while Windows says that another program holds the file.

    A POSIX PermissionError is a real refusal and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230). A caller that looked at the file
    before it asked passes `recheck`: it looks again after each wait and raises when somebody saved meanwhile.
    """
    for attempt, wait in enumerate((*waits, None)):
        looking = attempt > 0 and recheck is not None
        try:
            if looking:
                recheck()
                looking = False
            return operation(*paths)
        except PermissionError as exc:  # while looking: the file cannot even be read yet
            if os.name != 'nt' or not looking and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            read_only = _read_only(paths[-1])
            if read_only or wait is None:
                exc.strerror = ('Dosya salt okunur; bu işareti kaldırıp yeniden deneyin' if read_only else
                                'Dosyayı başka bir program kullanıyor olabilir (virüs tarayıcı, OneDrive, açık '
                                'bir düzenleyici); biraz sonra yeniden deneyin')
                raise
        time.sleep(wait)


def replace_file(source, destination, waits=WAITS, recheck=None):
    _patiently(os.replace, source, destination, waits=waits, recheck=recheck)


def rename_file(source, destination):
    _patiently(os.rename, source, destination)


def remove_file(path, waits=WAITS, recheck=None):
    def look():
        if os.path.lexists(path):  # gone meanwhile: what the caller wanted
            recheck()
    try:
        _patiently(os.unlink, path, waits=waits, recheck=recheck and look)
    except FileNotFoundError:
        pass


def write_file(path, data, *, mode=None, durable=True, waits=WAITS, before_replace=None):
    """Give `path` exactly the bytes `data`: a reader, a full disk or a kill sees the old file or the new one.

    The bytes go to a temporary file in the same folder, which then takes the name. The file keeps its
    permissions; a new one is private. `mode` sets them instead. A link at `path` is replaced, not
    followed: resolve the path first to keep it. durable=False skips the disk flush, for a cache or
    marker that can be made again; waits=() gives up at once, where a prompt is waiting.
    before_replace(temporary) is the caller's last look, repeated after each wait; it may raise.
    """
    path = os.fspath(path)
    folder = os.path.dirname(path) or os.curdir
    # The retention sweep removes this exact name when a killed process left it behind.
    temporary = os.path.join(folder, '.beyin-' + os.urandom(4).hex())
    if mode is None:
        try:
            info = os.lstat(path)
            mode = stat.S_IMODE(info.st_mode) & 0o777 if stat.S_ISREG(info.st_mode) else 0o600
        except OSError:
            mode = 0o600
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    created = False
    try:
        descriptor = os.open(temporary, flags, 0o600)
        created = True
        try:
            opened = os.fdopen(descriptor, 'wb')
        except BaseException:
            os.close(descriptor)
            raise
        with opened as out:
            out.write(data)
            if durable:
                out.flush()
                try:
                    os.fsync(out.fileno())
                except OSError as exc:  # a volume that has no flush; a full disk is still an error
                    if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                        raise
        if os.name != 'nt' and mode != 0o600:  # Windows would only mark the temporary file read-only
            try:
                os.chmod(temporary, mode)
            except OSError:
                pass  # a volume without permissions; the file is private there or as open as every other
        if before_replace is not None:
            before_replace(temporary)
        replace_file(temporary, path, waits, before_replace and (lambda: before_replace(temporary)))
    except BaseException as exc:
        if created:
            try:
                remove_file(temporary)
            except OSError:
                pass  # held open as well; the retention sweep takes it
        if isinstance(exc, OSError) and exc.errno is not None and exc.filename in (None, temporary):
            exc.filename = path  # the person knows this file, not the temporary one
            if exc.filename2 is not None:
                del exc.filename2
        raise
    if durable and os.name != 'nt':  # the new name itself survives a power loss; Windows has no such call
        try:
            descriptor = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            pass
