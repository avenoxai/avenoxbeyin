#!/usr/bin/env python3
"""Hatırla: the second verb on the Yakala hotkey. Search privately, preview one passage, copy it.

Yakala brings a selection into the vault; Hatırla gives one remembered passage back to the
app in front of the person, with no agent and no plugin in between.

- Opening the window shows an empty field: no recent titles, no counts (it may be on a shared screen).
- Opening the window brings the index up to date in the background with the vault's own sync
  (the engine `beyin.py sync` and the hooks run), then runs the current query again: a person who
  uses no agent still finds what Yakala captured a minute ago. If that refresh cannot run, the
  window says so in one line and searches the index it has.
- Search is the existing read-only retrieval with its trust, sensitive-folder, rejection and
  freshness gates: no second index, no counters, no worker. The person at the window
  owns the vault, so the audience is the owner's: notes marked private, which include what
  Yakala captured from the clipboard, are found and carry an "özel" tag.
- What this promises, and what it does not: Beyin's supported doors (the `context` CLI, which
  still accepts only public and internal; the hooks; the listener's IPC) never return private
  records, and a release through this window is logged. These functions are ordinary Python in
  the vault: a program running as the same user with file access can import them, or simply
  read the private Markdown files, which are plain text. Hatırla neither adds to nor removes
  from that reach. A real boundary needs the vault outside that program's sandbox, not a hidden
  helper here.
- Kopyala is a release. It re-checks the record through the engine's current eligibility,
  reserves a durable line in a machine-local log, puts exactly the shown passage on the clipboard
  and marks the line copied: opaque record id, content hash, time, "copied to clipboard". Never the
  passage, the query or the note's path (Yakala names a card after the captured text). Beyin
  cannot know where the text is pasted and does not claim to.

Everything above the window section is plain functions, tested without a GUI.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import struct
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True  # importing the engine must not write __pycache__ into the vault

OWNER = 'private'  # the engine's widest audience; passed only from this module, never from a CLI flag
RESULT_LIMIT = 6
EXCERPT_CHARS = 700  # a passage to paste, not the note
QUERY_CHARS = 200
SEARCH_BUDGET = 16000
LOG_FOLDER = 'hatirla'
LOG_NAME = 'kopyalar.jsonl'
LOG_KEEP = 200  # lines
LOG_DAYS = 90
LOCK_SECONDS = 30  # Allow concurrent windows to finish durable log replacements on slow disks.
RESERVED, COPIED, FAILED = 'kopyalaniyor', 'panoya_kopyalandi', 'kopyalanamadi'
CLIP_TIMEOUT = 5
NO_TK = ('Hatirla penceresi icin bu Python\'da tkinter gerekli; burada pencere acilamiyor. '
         'Terminalden aramak icin: beyin.py context --no-sync "iki kelime"')
NO_TK_START = ('Hatirla penceresi acilamadi: tkinter var ama Tk baslatilamadi. '
               'Terminalden aramak icin: beyin.py context --no-sync "iki kelime"')
NO_CLIPBOARD_TOOL = 'Panoya kopyalamak icin wl-copy, xclip ya da xsel gerekli.'


class Changed(ValueError):
    """The record changed, left or became ineligible after it was found: the shown passage is stale."""


# ---------------------------------------------------------------- search

def _engine():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import beyin_v3
    return beyin_v3


def clean_query(text):
    """One line, single spaces, bounded: what the person typed, as the search reads it."""
    return re.sub(r'\s+', ' ', str(text or '')).strip()[:QUERY_CHARS]


def source_line(record):
    """`Title · folder/note.md`: where the passage lives, in words the owner recognises."""
    source = str(record.get('source') or '')
    title = str(record.get('title') or '').strip() or Path(source).stem
    return title + ' · ' + source if source and title != source else source or title


def _around(text, start, end):
    """Up to EXCERPT_CHARS of `text` around [start, end), cut at whitespace, '...' where it is cut."""
    if end - start >= EXCERPT_CHARS:
        left, right = start, start + EXCERPT_CHARS
    else:
        spare = EXCERPT_CHARS - (end - start)
        left = max(0, start - spare // 2)
        right = min(len(text), left + EXCERPT_CHARS)
        left = max(0, right - EXCERPT_CHARS)
    if left > 0 and not text[left - 1].isspace():
        space = re.search(r'\s', text[left:start])
        left = left + space.end() if space else left
    if right < len(text) and not text[right].isspace():
        space = max(text.rfind(' ', end, right), text.rfind('\n', end, right))
        right = space if space >= end else right
    body = text[left:right].strip()
    return ('...' if text[:left].strip() else '') + body + ('...' if text[right:].strip() else '')


def excerpt(engine, record, query, shown=''):
    """The passage around the snippet the engine already matched for this row.

    The row snippet is centred on the engine's own terms (typo fixes and roots included), so the
    passage widens that snippet instead of matching the raw query again. Without a usable
    snippet the passage is centred on the query, as `context --list` centres its rows.
    """
    text = str(record.get('text') or '')
    words = str(shown or '').strip()
    words = words[3:] if words.startswith('...') else words
    words = words[:-3] if words.endswith('...') else words
    words = words.split()
    if words:
        found = re.search(r'\s+'.join(re.escape(word) for word in words), text)
        if found:
            return _around(text, found.start(), found.end())
    passage, _cut = engine._list_snippet(text, query=query, max_chars=EXCERPT_CHARS)
    return passage.strip()


def search(vault, state, query, limit=RESULT_LIMIT, engine=None):
    """Read-only search over the whole vault for its owner.

    Returns {'status': 'bos' | 'dizin_yok' | 'tamam', 'sonuclar': [...]}. Each result carries
    what the window shows (title, source line, row snippet, passage, private tag) and what
    Kopyala re-checks (id, source, content hash, revision). Nothing is written anywhere.
    """
    query = clean_query(query)
    if not query:
        return {'status': 'bos', 'sonuclar': []}
    engine = engine or _engine()
    try:
        store = engine.MemoryStore(Path(state), Path(vault), read_only=True)
    except ValueError:
        # No index yet: Hatırla never builds one (that is a sync, a write).
        return {'status': 'dizin_yok', 'sonuclar': []}
    stripped = engine.strip_query_fillers(query) if hasattr(engine, 'strip_query_fillers') else query
    query = stripped.strip() or query
    packed = store.retrieve(query, audience=OWNER, explicit=True, list_mode=True,
                            limit=limit, budget_chars=SEARCH_BUDGET)
    results = []
    for item, record in zip(packed['records'], getattr(packed, 'sources', ())):
        if item['id'] != record['id']:
            continue
        results.append({'id': record['id'], 'kaynak': record['source'], 'surum': record.get('source_sha256'),
                        'revizyon': record.get('revision'), 'ozel': engine.effective_visibility(record) == 'private',
                        'baslik': item.get('title') or Path(record['source']).stem,
                        'kaynak_satiri': source_line(dict(record, title=record.get('title') or item.get('title'))),
                        'ozet': re.sub(r'\s+', ' ', item.get('text') or '').strip(),
                        'alinti': excerpt(engine, record, query, item.get('text'))})
    return {'status': 'tamam', 'sonuclar': results}


def refresh(vault, state, engine=None):
    """Bring the index up to date with the vault's own sync engine. Never raises.

    Returns {'status': 'guncel'}, {'status': 'kismen', 'neden': ...} when the sync ran but skipped
    something (a note it could not read, unresolved merge markers: `degraded`), or
    {'status': 'guncellenemedi', 'neden': ...}: a state folder that cannot be written, a sync another
    process holds past the database's busy timeout, or any other error leaves the existing index in
    place for the search.
    """
    try:
        _engine() if engine is None else engine
        from beyin_v3_sync import SyncEngine
        outcome = SyncEngine(Path(vault), Path(state)).sync()
    except Exception as exc:  # noqa: BLE001 - the window must keep working on the old index
        return {'status': 'guncellenemedi', 'neden': (type(exc).__name__ + ': ' + str(exc))[:160]}
    status = outcome.get('status') if isinstance(outcome, dict) else None
    if status == 'degraded':
        return {'status': 'kismen', 'neden': str(len(outcome.get('warnings') or [])) + ' uyari'}
    if status != 'succeeded':
        return {'status': 'guncellenemedi', 'neden': str(status)[:160]}
    return {'status': 'guncel'}


def same_results(old, new):
    """True when a refreshed search shows exactly what is on screen (ids, sources, hashes, passages)."""
    keys = ('id', 'kaynak', 'surum', 'revizyon', 'ozel', 'alinti')
    return [tuple(r.get(k) for k in keys) for r in old] == [tuple(r.get(k) for k in keys) for r in new]


def row_text(result):
    """One list row: the private tag first, so it is seen before anything is copied."""
    return ('  özel · ' if result.get('ozel') else '  ') + result['baslik'][:60] + '   ·   ' + result['ozet'][:80]


# ---------------------------------------------------------------- release

def still_current(vault, state, result, engine=None):
    """True when the engine, now, would still deliver this record with the bytes that were shown.

    Same id, source, content hash and revision, through the current eligibility gates (trust,
    sensitive folders, rejection, source freshness, homepage policy) and not superseded.
    """
    engine = engine or _engine()
    try:
        store = engine.MemoryStore(Path(state), Path(vault), read_only=True)
        records = store._records()
        same = [record for record in records if record.get('id') == result.get('id')]
        eligible, _stale = store._eligible(OWNER, records=same)
        if result.get('id') in store._superseded_ids(records):
            return False
    except (ValueError, OSError):
        return False
    return bool(result.get('surum')) and any(
        record.get('source') == result.get('kaynak') and record.get('source_sha256') == result['surum']
        and record.get('revision') == result.get('revizyon') for record in eligible)


def log_path(state):
    return Path(state) / LOG_FOLDER / LOG_NAME


@contextmanager
def _locked(path):
    """Exclusive lock beside the log for read, prune and replace; gives up after LOCK_SECONDS."""
    if not path.parent.is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        _fsync_directory(path.parent.parent)  # the new folder's entry survives a crash too
    handle = open(path.with_name(path.name + '.lock'), 'a+b')
    try:
        deadline = time.monotonic() + LOCK_SECONDS
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, PermissionError):
                if time.monotonic() > deadline:
                    raise TimeoutError('Hatirla kaydi baska bir pencerede kilitli.')
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _kept(lines, now):
    """Lines that stay: an entry older than LOG_DAYS goes, then the newest LOG_KEEP - 1 remain.

    A reservation younger than LOG_DAYS is never cut by the count limit: another window may be
    between its reservation and its settlement. A line that cannot be read is not dropped for
    being unreadable; only the count limit removes it.
    """
    oldest, kept, live = now - timedelta(days=LOG_DAYS), [], set()
    for index, line in enumerate(lines):
        try:
            entry = json.loads(line)
            when = datetime.fromisoformat(entry['zaman'])
            if when.tzinfo is not None and when < oldest:
                continue
            if entry.get('eylem') == RESERVED:
                live.add(len(kept))
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        kept.append(line)
    cut = max(0, len(kept) - (LOG_KEEP - 1))
    return [line for index, line in enumerate(kept) if index >= cut or index in live]


def _fsync_directory(folder):
    """Make a rename durable on POSIX; Windows has no directory handle to flush this way."""
    if os.name == 'nt':
        return
    descriptor = os.open(str(folder), os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _durable_replace(source, destination, kernel32=None):
    """os.replace, written through to disk on Windows (MOVEFILE_WRITE_THROUGH): the folder flush
    POSIX gets from _fsync_directory has no handle-based equivalent there."""
    if os.name != 'nt' and kernel32 is None:
        os.replace(source, destination)
        return
    import ctypes
    if kernel32 is None:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
        kernel32.MoveFileExW.restype = wintypes.BOOL
    if not kernel32.MoveFileExW(str(source), str(destination), 0x1 | 0x8):  # REPLACE_EXISTING | WRITE_THROUGH
        raise ctypes.WinError(ctypes.get_last_error())


def _read_lines(path):
    """JSONL lines split on '\\n' alone: U+2028 and friends inside a JSON string are not line ends."""
    return [line for line in path.read_bytes().decode('utf-8').split('\n') if line.strip()]


def _change_log(state, change):
    """Read, change and atomically replace the log under its lock. Only a missing log is empty."""
    path = log_path(state)
    with _locked(path):
        try:
            lines = _read_lines(path)
        except FileNotFoundError:
            lines = []
        except UnicodeDecodeError as exc:
            raise OSError('Hatirla kaydi okunamadi: ' + str(exc)) from None
        lines = change(lines)
        temporary = path.with_name('.' + path.name + '.' + str(os.getpid()) + '.tmp')
        try:
            with open(temporary, 'w', encoding='utf-8', newline='\n') as handle:
                handle.write('\n'.join(lines) + '\n')
                handle.flush()
                os.fsync(handle.fileno())  # the line survives a crash or power loss after the paste
            _durable_replace(temporary, path)
            _fsync_directory(path.parent)
        finally:
            if temporary.exists():
                temporary.unlink()


def reserve(state, result, now=None):
    """Write the pending release line before anything leaves. Returns its operation id."""
    now = now or datetime.now(timezone.utc)
    entry = {'zaman': now.isoformat(timespec='seconds'), 'eylem': RESERVED, 'kayit': result['id'],
             'surum': result['surum'], 'islem': secrets.token_hex(8)}
    _change_log(state, lambda lines: _kept(lines, now) + [json.dumps(entry, ensure_ascii=False)])
    return entry['islem']


def settle(state, operation, action):
    """Mark this operation's reserved line as copied (or failed).

    Raises OSError when the line cannot be written or is no longer there: a settlement that
    matched nothing is a failure, never a success.
    """
    matched = []

    def change(lines):
        changed = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            if isinstance(entry, dict) and entry.get('islem') == operation and entry.get('eylem') == RESERVED:
                line = json.dumps(dict(entry, eylem=action), ensure_ascii=False)
                matched.append(operation)
            changed.append(line)
        return changed
    _change_log(state, change)
    if len(matched) != 1:
        raise OSError('Hatirla kaydinda bu islemin satiri bulunamadi.')


def copy(vault, state, result, clipboard=None, now=None, engine=None):
    """Kopyala: eligibility re-check, reserved log line, clipboard, then the line marked copied.

    Raises Changed when the record moved on, OSError when the log cannot take the reservation
    (nothing is copied then) or when the clipboard refuses the text.
    """
    if not still_current(vault, state, result, engine):
        raise Changed('Not bulunduktan sonra degisti; yeniden ara.')
    operation = reserve(state, result, now)
    # The reservation can wait on another window's lock while a sync lands: ask again, last thing
    # before the text leaves, and record the refusal.
    if not still_current(vault, state, result, engine):
        try:
            settle(state, operation, FAILED)
        except OSError:
            pass
        raise Changed('Not bulunduktan sonra degisti; yeniden ara.')
    try:
        method = (clipboard or set_clipboard)(result['alinti'])
    except BaseException:
        try:
            settle(state, operation, FAILED)
        except OSError:
            pass
        raise
    done = {'status': 'kopyalandi', 'kaynak': result['kaynak'], 'yontem': method}
    try:
        settle(state, operation, COPIED)
    except OSError as exc:
        done['kayit_hatasi'] = str(exc)  # the reserved line stays: the release is still on record
    return done


# ---------------------------------------------------------------- clipboard

def _windows_formats(text, register):
    """(format, bytes) pairs: the documented opt-outs from history and cloud sync first, then the text.

    learn.microsoft.com/windows/win32/dataxchg/clipboard-formats, Cloud Clipboard and Clipboard
    History Formats. A format the system will not register is an error: the text never goes out
    without its markers.
    """
    zero = struct.pack('<I', 0)
    pairs = []
    for name, value in (('ExcludeClipboardContentFromMonitorProcessing', b'\0'),
                        ('CanIncludeInClipboardHistory', zero), ('CanUploadToCloudClipboard', zero)):
        number = register(name)
        if not number:
            raise OSError('Pano bicimi kaydedilemedi: ' + name)
        pairs.append((number, value))
    pairs.append((13, (text.replace('\r\n', '\n').replace('\n', '\r\n') + '\0').encode('utf-16-le')))  # CF_UNICODETEXT
    return pairs


def _windows_set_clipboard(text, tries=40):
    """Own the clipboard through a hidden window (EmptyClipboard without an owner makes
    SetClipboardData fail), publish the markers, then the text; all or nothing."""
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.WinDLL('user32', use_last_error=True), ctypes.WinDLL('kernel32', use_last_error=True)
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD] + \
        [ctypes.c_int] * 4 + [wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes, user32.DestroyWindow.restype = [wintypes.HWND], wintypes.BOOL
    user32.OpenClipboard.argtypes, user32.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    user32.EmptyClipboard.argtypes, user32.EmptyClipboard.restype = [], wintypes.BOOL
    user32.CloseClipboard.argtypes, user32.CloseClipboard.restype = [], wintypes.BOOL
    user32.SetClipboardData.argtypes, user32.SetClipboardData.restype = [wintypes.UINT, wintypes.HANDLE], wintypes.HANDLE
    user32.RegisterClipboardFormatW.argtypes, user32.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], wintypes.UINT
    kernel32.GlobalAlloc.argtypes, kernel32.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wintypes.HGLOBAL], wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes, kernel32.GlobalUnlock.restype = [wintypes.HGLOBAL], wintypes.BOOL
    kernel32.GlobalFree.argtypes, kernel32.GlobalFree.restype = [wintypes.HGLOBAL], wintypes.HGLOBAL
    pairs = _windows_formats(text, user32.RegisterClipboardFormatW)
    owner = user32.CreateWindowExW(0, 'STATIC', None, 0, 0, 0, 0, 0, None, None, None, None)
    if not owner:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for _ in range(tries):  # another program may hold the clipboard for a moment
            if user32.OpenClipboard(owner):
                break
            time.sleep(0.05)
        else:
            raise OSError('Pano baska bir uygulamada acik; tekrar dene.')
        try:
            if not user32.EmptyClipboard():
                raise ctypes.WinError(ctypes.get_last_error())
            for number, data in pairs:
                handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE; the system owns it once set
                pointer = kernel32.GlobalLock(handle) if handle else None
                if not pointer:
                    if handle:
                        kernel32.GlobalFree(handle)
                    raise ctypes.WinError(ctypes.get_last_error())
                ctypes.memmove(pointer, data, len(data))
                kernel32.GlobalUnlock(handle)
                if not user32.SetClipboardData(number, handle):
                    error = ctypes.get_last_error()
                    kernel32.GlobalFree(handle)
                    user32.EmptyClipboard()  # never markers without the text, or the text without markers
                    raise ctypes.WinError(error)
        finally:
            user32.CloseClipboard()
    finally:
        user32.DestroyWindow(owner)  # the data stays on the clipboard; only the owner window goes
    return 'windows'


_HELPER_ENV_ALLOW = frozenset({
    'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE',
    'HOME', 'USERPROFILE', 'TMPDIR', 'TEMP', 'TMP',
    'LANG', 'LC_ALL', 'LC_CTYPE', 'TZ',
    'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'XDG_RUNTIME_DIR',
    'DBUS_SESSION_BUS_ADDRESS', 'XDG_SESSION_TYPE', 'XDG_CURRENT_DESKTOP',
    'DESKTOP_SESSION', 'GNOME_DESKTOP_SESSION_ID', 'KDE_FULL_SESSION', 'KDE_SESSION_VERSION',
})


def _helper_env():
    """Minimal environment for clipboard/dialog helpers; never leak secrets or loaders."""
    env = {k: v for k, v in os.environ.items() if k.upper() in _HELPER_ENV_ALLOW}
    if os.name == 'nt':
        env['NoDefaultCurrentDirectoryInExePath'] = '1'
    return env


def _which(*names):
    """The first of `names` found in an absolute PATH folder, as a full path; None without one.

    Hatırla may run with the vault as its working folder, so a program planted in the current
    folder or reachable only through an empty or relative PATH entry must never be chosen.
    """
    windows = sys.platform == 'win32'
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        cwd = None
    folders = []
    for folder in os.environ.get('PATH', os.defpath).split(os.pathsep):
        folder = folder.strip().strip('"') if windows else folder
        if not folder or not os.path.isabs(folder):
            continue
        if windows and not os.path.splitdrive(folder)[0]:
            continue
        try:
            resolved = Path(folder).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if cwd is not None and resolved == cwd:
            continue
        if folder not in folders:
            folders.append(folder)
    suffixes = [ext for ext in (os.environ.get('PATHEXT') or '.COM;.EXE;.BAT;.CMD').split(os.pathsep) if ext]
    for name in names:
        if windows and not any(name.lower().endswith(ext.lower()) for ext in suffixes):
            candidates = [name + ext for ext in suffixes]  # 3.11's which() skips PATHEXT for a full path
        else:
            candidates = [name]
        for folder in folders:
            for candidate in candidates:
                full = os.path.join(folder, candidate)
                try:
                    if os.path.isfile(full) and os.access(full, os.X_OK):
                        return full
                except OSError:
                    continue
    return None


OSASCRIPT = '/usr/bin/osascript'
# The text never goes on the command line: every local account can read another process's argv on
# macOS (`ps -axww`), and the passage can come from a private note. Nor on stdin: AppleScript's
# `read` is documented for files and descriptors from `open for access`, not for osascript's own
# stdin (its man page names stdin only as a place to read the script from); on the macOS 26 CI
# runner the clipboard came back empty after `read (POSIX file "/dev/stdin")`. The script reads a
# 0600 file in a 0700 folder of its own, named by path in argv (only the path is visible), and
# refuses an empty read, so text lost on the way is a failed copy, never a reported one.
# Not pbcopy either: see _clipboard_command.
_MAC_COPY = ['-e', 'on run argv',
             '-e', 'set copied to (read (POSIX file (item 1 of argv)) as «class utf8»)',
             '-e', 'if (length of copied) is 0 then error "Hatirla: okunan metin bos" number 1',
             '-e', 'set the clipboard to copied',
             '-e', 'end run', '--']
_MAC_CLEAR = ['-e', 'set the clipboard to ""']  # reading an empty file is an end-of-file error


def _private_text_file(data):
    """A fresh 0700 folder holding one 0600 file with `data`: (folder, file). The caller removes both."""
    import tempfile
    folder = os.path.realpath(tempfile.mkdtemp(prefix='hatirla-pano-'))
    path = os.path.join(folder, 'metin.txt')
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write(data)
    except BaseException:
        _remove_private_text_file(folder, path)
        raise
    return folder, path


def _remove_private_text_file(folder, path):
    for remove, target in ((os.unlink, path), (os.rmdir, folder)):
        try:
            remove(target)
        except OSError:
            pass


def _clipboard_command():
    """(argv, environment) for the platform's own copy tool, or None."""
    if sys.platform == 'darwin':
        # Not pbcopy: it publishes input that starts with an RTF or EPS header as that format, so a
        # rich-text app would paste a formatted document instead of the shown text. AppleScript's
        # `set the clipboard to` with a string publishes plain text only.
        return [OSASCRIPT] + _MAC_COPY, None
    if os.environ.get('WAYLAND_DISPLAY') and _which('wl-copy'):
        return [_which('wl-copy')], None
    if _which('xclip'):
        return [_which('xclip'), '-selection', 'clipboard'], None
    if _which('xsel'):
        return [_which('xsel'), '--clipboard', '--input'], None
    return None


def set_clipboard(text):
    """Put `text` on the system clipboard and return the method used. Raises on failure."""
    if os.name == 'nt' and sys.platform == 'win32':
        return _windows_set_clipboard(text)
    found = _clipboard_command()
    if not found:
        raise OSError(NO_CLIPBOARD_TOOL)
    argv, env = found
    data, private = None, None
    if argv[0] == OSASCRIPT:
        text = text.replace('\0', '')
        if not text:
            argv = [OSASCRIPT] + _MAC_CLEAR
        else:
            private = _private_text_file(text.encode('utf-8'))
            argv = argv + [private[1]]
    else:
        data = text.encode('utf-8')
    # osascript reads nothing from stdin: it gets none rather than the caller's terminal.
    feed = {'input': data} if data is not None else {'stdin': subprocess.DEVNULL}
    try:
        # The X11 and Wayland tools leave a child behind that serves the selection; it must not hold a pipe.
        done = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=env if env is not None else _helper_env(),
                              timeout=CLIP_TIMEOUT, **feed)
    finally:
        if private:
            _remove_private_text_file(*private)
    if done.returncode:
        raise OSError('Panoya kopyalanamadi (' + Path(argv[0]).name + ' cikis ' + str(done.returncode) + ').')
    return Path(argv[0]).name


# ---------------------------------------------------------------- hand-off from the capture window

def command(vault):
    """The Hatırla command for this vault: the installed entry when there is one, so the window
    resolves its state exactly as `beyin.py` does; the module itself in a standalone vault."""
    vault = Path(vault)
    entry = vault / 'beyin.py'
    if entry.is_file():
        return [sys.executable, str(entry), 'yakala', 'hatirla', '--grafik']
    script = vault / '.claude/scripts/beyin_v3_yakala.py'
    if script.is_file():
        return [sys.executable, str(script), 'hatirla', '--grafik', '--vault', str(vault)]
    return None


def launch(vault, state, popen=None, env=None, return_process=False):
    """Start the Hatırla window as its own process; by default the capture window closes as on Esc.

    A process of its own keeps the Windows warm-window protocol untouched: the capture window
    finishes exactly as a cancel. On Windows the foreground capture window first lets any process
    take the foreground, and the new process leaves the capture window's kill-on-close job.
    """
    argv = command(vault)
    if not argv:
        return None if return_process else False
    options = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL,
               'close_fds': True}
    # The user's home, never the vault (a process standing there blocks moves and renames) and never
    # the state pin: a synced pin can name another user's folder this user cannot enter. The
    # installed entry resolves the state itself.
    options['cwd'] = str(Path.home())
    if env:
        child_env = dict(os.environ)
        child_env.update(env)
        options['env'] = child_env
    if os.name == 'nt' and sys.platform == 'win32':
        try:
            import ctypes
            ctypes.WinDLL('user32').AllowSetForegroundWindow(-1)  # ASFW_ANY
        except Exception:
            pass
        options['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000) | 0x01000000  # BREAKAWAY_FROM_JOB
    else:
        options['start_new_session'] = True
    try:
        proc = (popen or subprocess.Popen)(argv, **options)
    except OSError:
        return None if return_process else False
    return (proc if proc is not None else True) if return_process else True


def tell(message):
    """The 'not available here' line for a launch with no terminal: a native dialog where one exists."""
    try:
        if os.name == 'nt' and sys.platform == 'win32':
            import ctypes
            ctypes.WinDLL('user32').MessageBoxW(None, message, 'Hatırla', 0x40)  # MB_ICONINFORMATION
        elif sys.platform == 'darwin':
            subprocess.run([OSASCRIPT, '-e', 'on run argv', '-e',
                            'display dialog (item 1 of argv) with title "Hatırla" buttons {"Tamam"} default button 1',
                            '-e', 'end run', message], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env=_helper_env(), timeout=300)
        elif _which('kdialog'):
            subprocess.run([_which('kdialog'), '--title', 'Hatırla', '--sorry', message],
                           env=_helper_env(), timeout=300)
        elif _which('zenity'):
            subprocess.run([_which('zenity'), '--info', '--title', 'Hatırla', '--text', message],
                           env=_helper_env(), timeout=300)
    except (OSError, subprocess.SubprocessError):
        pass


# ---------------------------------------------------------------- window (thin; logic above)

def _parse_side_anchor(raw):
    """Parse `x,y,width,height` passed via BEYIN_HATIRLA_YANINDA, or None if invalid."""
    if not raw:
        return None
    parts = str(raw).split(',')
    if len(parts) != 4:
        return None
    try:
        x, y, width, height = (int(part) for part in parts)
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return x, y, width, height


def _parse_owner_hwnd(raw):
    """Parse a positive Windows HWND passed via BEYIN_HATIRLA_YAKALA_HWND, or None."""
    if not raw:
        return None
    try:
        hwnd = int(str(raw).strip())
    except ValueError:
        return None
    return hwnd if hwnd > 0 else None


def _side_position(anchor, work, width, height=460, gap=16):
    """Place Hatırla to the right of Yakala, else to its left, else None (keep default)."""
    left, top, right, bottom = work
    ax, ay, aw, _ah = anchor
    y = max(top, min(ay, max(top, bottom - height)))
    right_x = ax + aw + gap
    if right_x + width <= right and right_x >= left:
        return right_x, y
    left_x = ax - gap - width
    if left_x >= left and left_x + width <= right:
        return left_x, y
    return None


def _focus_window_if_visible(hwnd, ui, owner_pid=None):
    """Return foreground focus to a still-visible Yakala window owned by `owner_pid` on Windows."""
    if not hwnd or type(owner_pid) is not int or owner_pid <= 0:
        return False
    try:
        import ctypes
        user32 = ctypes.WinDLL('user32')
        handle = ctypes.c_void_p
        user32.IsWindow.argtypes, user32.IsWindow.restype = [handle], ctypes.c_int
        user32.IsWindowVisible.argtypes, user32.IsWindowVisible.restype = [handle], ctypes.c_int
        user32.IsIconic.argtypes, user32.IsIconic.restype = [handle], ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [handle, ctypes.POINTER(ctypes.c_uint32)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        user32.GetClassNameW.argtypes, user32.GetClassNameW.restype = [handle, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int
        if not (user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd)) or user32.IsIconic(hwnd):
            return False
        actual_pid = ctypes.c_uint32()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(actual_pid))
        if actual_pid.value != owner_pid:
            return False
        class_buf = ctypes.create_unicode_buffer(64)
        if not user32.GetClassNameW(hwnd, class_buf, len(class_buf)) or class_buf.value != 'TkTopLevel':
            return False
        return bool(ui._win_focus(hwnd))
    except (AttributeError, OSError, TypeError, ValueError):
        return False


def unavailable(message, graphical):
    """No window here: say so on the terminal, and in a native dialog for a launch from a window."""
    if graphical:
        tell(message)
    return {'status': 'kullanilamaz', 'neden': message}


def window(vault, state, ui, graphical=False):
    """The Hatırla window. `ui` is the capture module: its palette, fonts and platform helpers."""
    try:
        import tkinter as tk
    except ImportError:
        return unavailable(NO_TK, graphical)
    windows = os.name == 'nt'
    if windows:
        ui._win_dpi()
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # tkinter imports, but Tcl/Tk cannot start (no init.tcl, no display)
        return unavailable(NO_TK_START + ' (' + str(exc).splitlines()[0][:120] + ')', graphical)
    root.withdraw()
    root.title('Hatırla')
    P = ui.PALETTE
    root.configure(bg=P['bg'])
    root.resizable(False, False)
    side_anchor = _parse_side_anchor(os.environ.pop('BEYIN_HATIRLA_YANINDA', '')) if windows else None
    owner_hwnd = _parse_owner_hwnd(os.environ.pop('BEYIN_HATIRLA_YAKALA_HWND', '')) if windows else None
    owner_pid = _parse_owner_hwnd(os.environ.pop('BEYIN_HATIRLA_YAKALA_PID', '')) if windows else None
    side_mode = bool(windows and (side_anchor or owner_hwnd))
    work = None
    if windows and owner_hwnd and hasattr(ui, '_win_monitor'):
        try:
            candidate = ui._win_monitor(owner_hwnd)
            if isinstance(candidate, tuple) and len(candidate) == 4 and all(type(v) is int for v in candidate):
                work = candidate
        except Exception:
            work = None
    if not work:
        work = (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
    W, _height = ui._popup_bounds(work)
    pad = 24
    frame = tk.Frame(root, bg=P['bg'], highlightthickness=1, highlightbackground=P['line'])
    frame.pack(fill='both', expand=True)
    if windows:
        # Match Yakala on Windows: custom title row with drag and close; native frame is stripped below.
        header = tk.Frame(frame, bg=P['bg'], cursor='fleur')
        header.pack(fill='x', padx=pad, pady=(18, 10))
        title = tk.Label(header, text='✻  Hatırla', bg=P['bg'], fg=P['text'], font=ui._serif(17), anchor='w',
                         cursor='fleur')
        title.pack(side='left')
        close = tk.Label(header, text='×', bg=P['bg'], fg=P['muted'], font=ui._font(20), cursor='hand2')
        close.pack(side='right')
        close.bind('<Button-1>', lambda _e: close_escape())
        close.bind('<Enter>', lambda _e: close.configure(fg=P['text']))
        close.bind('<Leave>', lambda _e: close.configure(fg=P['muted']))
        drag = {}

        def drag_start(event):
            drag.update(x=event.x_root - root.winfo_x(), y=event.y_root - root.winfo_y())

        def drag_move(event):
            if drag:
                ui._win_place(root, event.x_root - drag['x'], event.y_root - drag['y'])

        def drag_end(_event=None):
            drag.clear()

        for part in (header, title):
            part.bind('<ButtonPress-1>', drag_start)
            part.bind('<B1-Motion>', drag_move)
            part.bind('<ButtonRelease-1>', drag_end)
    else:
        tk.Label(frame, text='✻  Hatırla', bg=P['bg'], fg=P['text'], font=ui._serif(17), anchor='w').pack(
            fill='x', padx=pad, pady=(18, 10))
    entry = tk.Entry(frame, font=ui._font(15), fg=P['text'], bg=P['field'], insertbackground=P['accent'],
                     relief='flat', bd=8, highlightthickness=1, highlightbackground=P['card_line'],
                     highlightcolor=P['accent'], selectbackground=P['selected'], selectforeground=P['text'],
                     exportselection=False)  # a selected query never reaches X11 PRIMARY
    smooth = windows and hasattr(ui, '_aa_round_rect') and hasattr(tk, 'Canvas')
    if smooth:  # a smoothed rounded field, as in the capture window
        field_w, field_h = W - 2 * pad, 48
        field = tk.Canvas(frame, width=field_w, height=field_h, bg=P['bg'], highlightthickness=0, bd=0)
        field_on = ui._aa_round_rect(field, field_w, field_h, 12, P['field'], P['accent'], 1.5, P['bg'])
        field_off = ui._aa_round_rect(field, field_w, field_h, 12, P['field'], P['card_line'], 1.5, P['bg'])
        smooth = field_on is not None and field_off is not None
    if smooth:
        field_bg = field.create_image(0, 0, image=field_on, anchor='nw')
        entry.configure(bd=0, highlightthickness=0)
        field.create_window(14, field_h // 2, window=entry, anchor='w', width=field_w - 28)
        field.pack(fill='x', padx=pad)
        entry.lift(field)
        entry.bind('<FocusIn>', lambda _e: field.itemconfigure(field_bg, image=field_on), add='+')
        entry.bind('<FocusOut>', lambda _e: field.itemconfigure(field_bg, image=field_off), add='+')
        # A placeholder label over the field, never text in it: it cannot reach the query.
        hint = tk.Label(entry, text='Neyi hatırlamak istersin?', bg=P['field'], fg=P['faint'],
                        font=ui._font(15), anchor='w', bd=0, padx=0, cursor='xterm')
        typed = tk.StringVar(master=root)
        entry.configure(textvariable=typed)

        def show_hint(*_args):
            if typed.get():
                hint.place_forget()
            else:
                hint.place(x=3, y=0, relheight=1, relwidth=1)  # x=3 keeps the caret visible
        typed.trace_add('write', show_hint)
        hint.bind('<Button-1>', lambda _e: (entry.focus_set(), 'break')[-1])
        show_hint()
    else:
        entry.pack(fill='x', padx=pad)
    listing = tk.Listbox(frame, height=RESULT_LIMIT, width=1, activestyle='none', exportselection=False, relief='flat',
                         bd=0, highlightthickness=0, font=ui._font(12), bg=P['bg'], fg=P['soft'],
                         selectbackground=P['selected'], selectforeground=P['text'])
    # A Label, not a Text: the passage cannot be selected, so Kopyala is the only way out (no native
    # copy without the log, no X11 PRIMARY selection).
    preview = tk.Label(frame, bg=P['card'], fg=P['text'], font=ui._font(13), anchor='nw', justify='left',
                       wraplength=W - 2 * pad - 24, padx=12, pady=10, text='')
    where = tk.Label(frame, bg=P['bg'], fg=P['muted'], font=ui._font(11), anchor='w', justify='left',
                     wraplength=W - 2 * pad)
    preview_box = None
    if smooth:  # the passage sits on a smoothed card
        preview_w = W - 2 * pad
        preview_box = tk.Canvas(frame, width=preview_w, height=40, bg=P['bg'], highlightthickness=0, bd=0)
        preview.configure(wraplength=preview_w - 16 - 24)
        preview_card = preview_box.create_image(0, 0, anchor='nw')
        preview_box.create_window(8, 4, window=preview, anchor='nw', width=preview_w - 16)
        preview.lift(preview_box)
        drawn = {'height': None}

        def redraw_card(_event=None):
            height = preview.winfo_reqheight() + 8
            if drawn['height'] != height:
                drawn['height'] = height
                preview_box.configure(height=height)
                preview_box.itemconfigure(preview_card, image=ui._aa_round_rect(
                    preview_box, preview_w, height, 12, P['card'], P['card_line'], 1, P['bg']))
        preview.bind('<Configure>', redraw_card)
    footer = tk.Frame(frame, bg=P['bg'])
    footer.pack(fill='x', side='bottom', padx=pad, pady=(10, 14))
    status = tk.Label(footer, bg=P['bg'], fg=P['muted'], font=ui._font(11), anchor='w',
                      text='Yaz, Enter ile ara.')
    status.pack(side='left')
    freshness = tk.Label(footer, bg=P['bg'], fg=P['faint'], font=ui._font(10), anchor='w', text='Dizin güncelleniyor…')
    freshness.pack(side='left', padx=(12, 0))
    button = tk.Label(footer, text='Kopyala', bg=P['key'], fg=P['faint'], font=ui._font(12, 'bold'), padx=12, pady=4,
                      cursor='hand2')
    pill_image = ui._aa_round_rect(footer, 1, 1, 0, P['key'], P['key_line'], 1, P['bg']) if smooth else None
    if pill_image is not None:  # a smoothed pill behind the copy button
        import tkinter.font as tkfont
        pill_w = tkfont.Font(root=root, font=ui._font(12, 'bold')).measure('Kopyala') + 28
        pill_h = 32
        pill = tk.Canvas(footer, width=pill_w, height=pill_h, bg=P['bg'], highlightthickness=0, bd=0, cursor='hand2')
        pill.create_image(0, 0, anchor='nw', image=ui._aa_round_rect(pill, pill_w, pill_h, 8, P['key'], P['key_line'], 1, P['bg']))
        button.configure(padx=0, pady=0)
        pill.create_window(pill_w // 2, pill_h // 2, window=button)
        pill.pack(side='right')
        button.lift(pill)
        pill.bind('<Button-1>', lambda event: do_copy(event))
    else:
        button.pack(side='right')
    found = {'query': None, 'results': [], 'shown': False}

    def say(text, colour=None):
        status.configure(text=text, fg=colour or P['muted'])

    def selected():
        chosen = listing.curselection()
        return found['results'][chosen[0]] if chosen and found['results'] else None

    def show(_event=None):
        result = selected()
        preview.configure(text=result['alinti'] if result else '')
        where.configure(text=('Kaynak: ' + result['kaynak_satiri'] + (' · özel' if result['ozel'] else ''))
                        if result else '')
        button.configure(fg=P['text'] if result else P['faint'])

    def reveal():
        if not found['shown']:
            listing.pack(fill='x', padx=pad, pady=(12, 6))
            (preview_box or preview).pack(fill='x', padx=pad)
            where.pack(fill='x', padx=pad, pady=(6, 0))
            found['shown'] = True  # no fixed height: the window grows to the list and the preview

    def clear(message, colour=None):
        listing.delete(0, 'end')
        found['results'] = []
        show()
        say(message, colour)

    # Retrieval runs off the Tk thread (a sync can hold the database for seconds); only the answer
    # to the latest submitted query is applied, on the Tk thread.
    asked = {'number': 0}

    def run_search(query=None):
        again = query is not None  # the refresh finished: the same query, on the fresh index
        query = clean_query(entry.get()) if query is None else query
        if not again:
            found['query'] = query
        if not query:
            if not again:
                clear('Önce bir şey yaz', P['accent'])
            return
        if not again:
            say('Aranıyor…')
        asked['number'] += 1
        number, box = asked['number'], {}

        def work():
            try:
                box['answer'] = search(vault, state, query)
            except Exception as exc:  # a broken index is reported, never a crash on a shared screen
                box['error'] = exc
        thread = threading.Thread(target=work, name='hatirla-ara', daemon=True)
        thread.start()

        def arrived():
            if thread.is_alive():
                root.after(30, arrived)
            elif number == asked['number']:  # an older answer never replaces a newer question
                apply(query, again, box)
        root.after(30, arrived)

    def apply(query, again, box):
        if 'error' in box:
            if not again:
                clear('Aranamadı: ' + str(box['error'])[:80], P['accent'])
            return
        answer = box['answer']
        if answer['status'] == 'dizin_yok':
            clear('Dizin hazırlanıyor; biraz sonra sonuçlar kendiliğinden gelir.' if refreshing['on'] else
                  'Dizin henüz yok: beyin.py sync çalıştır.', P['accent'])
            return
        new = answer['sonuclar']
        if again and same_results(found['results'], new):
            # Nothing changed on screen; only a status left from before the index existed moves on.
            if not new:
                say('Eşleşen not yok. Başka kelimeler dene.')
            return
        before, shown_before = selected(), bool(found['results'])
        found['results'] = new
        listing.delete(0, 'end')
        reveal()
        listing.configure(height=max(1, len(new)))
        for result in new:
            listing.insert('end', row_text(result))
        if not new:
            say('Eşleşen not yok. Başka kelimeler dene.')
        elif not again or before is None and not shown_before:
            # A first answer, or the first results after an empty screen: no passage was shown yet,
            # so selecting the top row replaces nothing the person was looking at.
            listing.selection_set(0)
            listing.activate(0)
            say('↑↓ seç · Enter ya da Kopyala')
        else:
            # A refresh never moves the selection to another record: the same id and revision stay
            # selected, anything else waits for the person to choose again.
            kept = [index for index, result in enumerate(new) if before and result['id'] == before['id']
                    and result.get('revizyon') == before.get('revizyon') and result['surum'] == before['surum']]
            if kept:
                listing.selection_set(kept[0])
                listing.activate(kept[0])
                say('↑↓ seç · Enter ya da Kopyala')
            else:
                say('Liste güncellendi; bir sonuç seç.', P['accent'])
        show()

    # The index catches up in the background; typing and searching never wait for it.
    refreshing = {'on': True, 'answer': None}

    def background():
        refreshing['answer'] = refresh(vault, state)

    # Not a daemon: closing the window lets a running sync finish and commit instead of cutting it.
    worker = threading.Thread(target=background, name='hatirla-dizin')

    def refreshed():
        if worker.is_alive():
            root.after(150, refreshed)
            return
        refreshing['on'] = False
        answer = refreshing['answer'] or {'status': 'guncellenemedi'}
        if answer['status'] == 'guncel':
            freshness.configure(text='')
        elif answer['status'] == 'kismen':
            freshness.configure(text='Dizin kısmen güncellendi; bazı notlar atlandı (beyin.py sync ayrıntıyı gösterir).',
                                fg=P['accent'])
        else:
            freshness.configure(text='Dizin güncellenemedi; eldeki dizinle aranıyor.', fg=P['accent'])
        if found['query']:
            run_search(found['query'])

    def do_copy(_event=None):
        result = selected()
        if not result:
            return 'break'
        try:
            done = copy(vault, state, result)
        except Changed:
            say('Not bulunduktan sonra değişti; yeniden ara.', P['accent'])
            return 'break'
        except Exception as exc:
            say('Kopyalanmadı: ' + str(exc)[:90], P['accent'])
            return 'break'
        if done.get('kayit_hatasi'):
            say('Panoda · kayıt tamamlanamadı', P['accent'])
        else:
            say('✓  Panoya kopyalandı', P['ok'])
        root.after(700, close_escape)  # as on Esc: beside Yakala, focus returns to its note field
        return 'break'

    def on_enter(_event=None):
        if found['results'] and clean_query(entry.get()) == found['query']:
            if not selected():
                say('Önce bir sonuç seç.', P['accent'])
                return 'break'
            return do_copy()
        run_search()
        return 'break'

    def move(step):
        def handler(_event=None):
            if found['results']:
                current = listing.curselection()
                index = max(0, min(len(found['results']) - 1, (current[0] if current else -1) + step))
                listing.selection_clear(0, 'end')
                listing.selection_set(index)
                listing.activate(index)  # a later arrow in the list itself starts from here
                listing.see(index)
                show()
            return 'break'
        return handler

    def on_key(event):
        typed = ui._typed_char(event.char, getattr(event, 'keysym_num', None))
        if typed:
            entry.insert('insert', typed)
            return 'break'

    entry.bind('<KeyPress>', on_key)
    # The query never leaves through the platform Copy or Cut either; paste stays.
    entry.bind('<<Copy>>', lambda _e: 'break')
    entry.bind('<<Cut>>', lambda _e: 'break')
    root.bind('<Return>', on_enter)
    root.bind('<KP_Enter>', on_enter)
    # Arrows on the search field only: a focused list moves itself (Tk's Listbox bindings, which
    # fire <<ListboxSelect>>), so one press never moves two rows.
    entry.bind('<Down>', move(1))
    entry.bind('<Up>', move(-1))
    def close_escape(_event=None):
        if windows and owner_hwnd and owner_pid:
            _focus_window_if_visible(owner_hwnd, ui, owner_pid)
        root.destroy()
    root.bind('<Escape>', close_escape)
    if side_mode:
        def focus_search(event):
            if getattr(event, 'widget', None) is root:
                try:
                    entry.focus_set()
                except tk.TclError:
                    pass
        root.bind('<Activate>', focus_search, add='+')
    listing.bind('<<ListboxSelect>>', show)
    listing.bind('<Double-Button-1>', do_copy)
    button.bind('<Button-1>', do_copy)
    # Beside Yakala every way out returns to its note field: Esc, Kopyala, the drawn × and Alt+F4.
    root.protocol('WM_DELETE_WINDOW', close_escape if side_mode else root.destroy)
    root.minsize(W, 1)
    x, top = ui._popup_position(work, W, 460)
    if side_anchor:
        placed = _side_position(side_anchor, work, W, 460)
        if placed is not None:
            x, top = placed
    if windows and (x < 0 or top < 0):
        root.geometry('+0+0')
    else:
        root.geometry('+%d+%d' % (x, top))
    try:
        root.attributes('-topmost', True)
    except tk.TclError:
        pass
    root.deiconify()
    if windows:
        try:
            if x < 0 or top < 0:
                ui._win_place(root, x, top)
            ui._win_managed_chrome(root)  # managed borderless frame (keeps WS_SYSMENU/Alt+F4) and DWM rounded corners
        except Exception:
            pass
    if sys.platform == 'darwin':
        ui._style_mac(focus=True)
    root.lift()
    root.focus_force()
    entry.focus_set()
    worker.start()
    root.after(150, refreshed)
    root.mainloop()
    # A sync must not be cut in the middle because the window closed: the process, with no window
    # left, waits for it to commit. It is usually done long before the window closes.
    worker.join()
    return {'status': 'kapandi'}
