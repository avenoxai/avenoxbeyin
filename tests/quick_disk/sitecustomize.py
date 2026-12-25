"""Windows test runs only: a flush no longer waits until the physical disk has the data.

run_v3_tests.py names this folder in PYTHONPATH, so every Python that a test module starts loads this
file first. A Windows runner needs tens of milliseconds for one flush, the suite asks for more than a
hundred thousand, and what a flush adds is visible only after a power cut, which no test makes: any
process reads the same bytes with and without it. Everything else stays: each call of os.fsync is
still made, a test that replaces os.fsync still sees it, and a flush that Windows would refuse (a
closed file, one opened only for reading) still fails. Linux and macOS runs always flush.
"""
import os
import sys


def _writable(descriptor):
    """Whether Windows would flush this file: only a handle with write or append access."""
    import ctypes
    import msvcrt

    query = ctypes.WinDLL('ntdll').NtQueryObject
    query.argtypes = ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p
    # OBJECT_BASIC_INFORMATION: 14 ULONG, the second one is the granted access.
    basic = (ctypes.c_ulong * 14)()
    status = query(msvcrt.get_osfhandle(descriptor), 0, basic, ctypes.sizeof(basic), None)
    return status == 0 and bool(basic[1] & 0b110)


def _quick_fsync(fd, _flush=os.fsync):
    try:
        if _writable(fd):
            return None
    except Exception:
        pass  # the real call decides what is wrong
    return _flush(fd)


def _quick_sqlite():
    """SQLite lets a test replace a system call it uses (sqlite3_vfs.xSetSystemCall)."""
    import _sqlite3
    import ctypes

    class Vfs(ctypes.Structure):
        _fields_ = [('version', ctypes.c_int), ('file_size', ctypes.c_int), ('longest_path', ctypes.c_int),
                    ('next', ctypes.c_void_p), ('name', ctypes.c_char_p), ('data', ctypes.c_void_p),
                    ('methods', ctypes.c_void_p * 13),
                    ('set_system_call', ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_char_p,
                                                         ctypes.c_void_p))]

    library = ctypes.CDLL(os.path.join(os.path.dirname(_sqlite3.__file__), 'sqlite3.dll'))
    library.sqlite3_vfs_find.restype = ctypes.POINTER(Vfs)
    vfs = library.sqlite3_vfs_find(None)
    if vfs and vfs.contents.version >= 3:
        # Same signature as FlushFileBuffers, no effect, and not zero for a file on disk.
        no_flush = ctypes.cast(ctypes.WinDLL('kernel32').GetFileType, ctypes.c_void_p)
        vfs.contents.set_system_call(vfs, b'FlushFileBuffers', no_flush)


def _on_first_connection(event, _arguments, _done=[]):
    if event == 'sqlite3.connect' and not _done:
        _done.append(True)
        try:
            _quick_sqlite()
        except Exception:
            pass  # only slower


if sys.platform == 'win32':
    os.fsync = _quick_fsync
    sys.addaudithook(_on_first_connection)
