"""Files of a folder as Python on Windows can report them when a cloud service manages it.

OneDrive, Dropbox and iCloud (mode 'onedrive'): FILE_ATTRIBUTE_REPARSE_POINT on every file and
folder. os.stat and os.lstat give no st_reparse_tag for it, because the tag names no link; an
os.scandir entry comes straight from FindNextFileW and does give the cloud tag, and no link count.
Google Drive's virtual disk (mode 'drive'): st_nlink is 0 (#1163), no attribute.
Real links keep their tag in both; a link whose name starts with "junction-" is reported as one.

cloud_python() makes an interpreter that starts this way, so its child processes do as well, also
with -I and a cleared environment. Only for POSIX, where the real calls know nothing of all this.
"""
import json
import os
from pathlib import Path
import stat
import sys

ATTRIBUTE, CLOUD_TAG = 0x400, 0x9000601A
SYMLINK_TAG, JUNCTION_TAG = 0xA000000C, 0xA0000003


class Info:
    def __init__(self, info, **fields):
        self.__dict__.update(fields, _info=info)

    def __getattr__(self, name):
        return getattr(self._info, name)

    def __getitem__(self, index):
        return self._info[index]

    def __eq__(self, other):
        return self._info == getattr(other, '_info', other)

    def __dir__(self):
        return {*dir(self._info), *vars(self)}


class Entry:
    def __init__(self, entry, report):
        self._entry, self._report = entry, report
        self.name, self.path = entry.name, entry.path

    def __getattr__(self, name):
        return getattr(self._entry, name)

    def __fspath__(self):
        return self.path

    def is_junction(self):
        return self.stat(follow_symlinks=False).st_reparse_tag == JUNCTION_TAG

    def is_symlink(self):
        return self._entry.is_symlink() and not self.is_junction()

    def is_dir(self, *, follow_symlinks=True):
        return self._entry.is_dir(follow_symlinks=follow_symlinks) or self.is_junction()

    def stat(self, *, follow_symlinks=True):
        info = self._entry.stat(follow_symlinks=follow_symlinks)
        return self._report(self.path, info, follow_symlinks, listed=True)


class Listing:
    def __init__(self, entries, report):
        self._entries, self._report = entries, report

    def __iter__(self):
        return self

    def __next__(self):
        return Entry(next(self._entries), self._report)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self._entries.close()


def install(folder, mode):
    """Report everything in `folder` this way for the rest of this process."""
    real_stat, real_lstat, real_fstat, real_scandir = os.stat, os.lstat, os.fstat, os.scandir
    roots = {os.path.realpath(folder), os.path.abspath(folder)}

    def report(path, info, follow, listed=False):
        path = os.path.abspath(os.fsdecode(path))
        if not any(path == root or path.startswith(root + os.sep) for root in roots):
            return Info(info, st_file_attributes=0, st_reparse_tag=0)
        attributes, tag, fields = stat.FILE_ATTRIBUTE_ARCHIVE, 0, {}
        if mode == 'drive' or listed:
            fields['st_nlink'] = 0
        if listed:
            fields.update(st_ino=0, st_dev=0)
        if stat.S_ISLNK(info.st_mode):
            attributes, tag = attributes | ATTRIBUTE, SYMLINK_TAG
            if os.path.basename(path).startswith('junction-'):
                tag, fields['st_mode'] = JUNCTION_TAG, stat.S_IFDIR | 0o755
        elif mode == 'onedrive':
            attributes, tag = attributes | ATTRIBUTE, CLOUD_TAG if listed else 0
        if stat.S_ISDIR(fields.get('st_mode', info.st_mode)):
            attributes |= stat.FILE_ATTRIBUTE_DIRECTORY
        return Info(info, st_file_attributes=attributes, st_reparse_tag=tag, **fields)

    def opened(descriptor):
        try:
            return os.readlink(f'/proc/self/fd/{descriptor}')
        except OSError:
            return os.sep

    def named(path, dir_fd):
        if isinstance(path, int):
            return opened(path)
        return path if dir_fd is None else os.path.join(opened(dir_fd), os.fsdecode(path))

    def cloud_stat(path, *, dir_fd=None, follow_symlinks=True):
        info = real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        return report(named(path, dir_fd), info, follow_symlinks)

    def cloud_lstat(path, *, dir_fd=None):
        return report(named(path, dir_fd), real_lstat(path, dir_fd=dir_fd), False)

    def cloud_scandir(path='.'):
        # shutil lists an open folder and then compares inodes, which no Windows call does.
        return real_scandir(path) if isinstance(path, int) else Listing(real_scandir(path), report)

    os.stat, os.lstat, os.scandir = cloud_stat, cloud_lstat, cloud_scandir
    os.fstat = lambda descriptor: report(opened(descriptor), real_fstat(descriptor), True)
    for replaced, real in ((cloud_stat, real_stat), (cloud_lstat, real_lstat), (cloud_scandir, real_scandir)):
        for supported in (os.supports_dir_fd, os.supports_fd, os.supports_follow_symlinks):
            if real in supported:
                supported.add(replaced)
    if mode == 'drive':
        sys.meta_path.insert(0, WindowsLinkCount())


class WindowsLinkCount:
    """note_metadata takes a link count of 0 on Windows only, by os.name; this process is POSIX."""

    def find_spec(self, name, path=None, target=None):
        if name != 'beyin_v3_note_metadata':
            return None
        from importlib.machinery import PathFinder
        spec = PathFinder.find_spec(name, path)
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            module._single_link = lambda info: info.st_nlink in (0, 1)
        spec.loader.exec_module = exec_module
        return spec


def cloud_python(base, folder, mode):
    """The path of an interpreter, made in `base`, for which a cloud service manages `folder`."""
    import venv
    venv.create(base, symlinks=True)
    packages = next(Path(base).glob('lib/python*/site-packages'))
    (packages / 'cloud_folder.py').write_bytes(Path(__file__).read_bytes())
    settings = json.dumps([str(folder), mode])
    (packages / 'cloud_start.py').write_text(f'import cloud_folder\ncloud_folder.install(*{settings})\n', encoding='utf-8')
    (packages / 'cloud.pth').write_text('import cloud_start\n', encoding='utf-8')
    return Path(base) / 'bin/python'
