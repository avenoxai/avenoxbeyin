#!/usr/bin/env python3
"""Hatırla: the second verb on the Yakala hotkey. Search privately, preview one passage, copy it.

Yakala brings a selection into the vault; Hatırla gives one remembered passage back to the
app in front of the person, with no agent and no plugin in between.

- Opening the window shows an empty field: no recent titles, no counts (it may be on a shared screen).
- Search is the existing read-only retrieval (`beyin.py context --no-sync`): the same visibility,
  trust and freshness gates, no second index, no sync, no counters, no worker. Private records
  stay out, exactly as they do for agents.
- Kopyala is a release. It checks that the note has not changed since it was found, puts the
  passage on the clipboard and writes one line to a machine-local log: record id, source, content
  hash, time and "copied to clipboard". Never the passage, never the query. Beyin cannot know
  where the text is pasted and does not claim to.

Everything above the window section is plain functions, tested without a GUI.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

sys.dont_write_bytecode = True  # importing the engine must not write __pycache__ into the vault

RESULT_LIMIT = 6
EXCERPT_CHARS = 700  # a passage to paste, not the note
QUERY_CHARS = 200
SEARCH_BUDGET = 16000
LOG_FOLDER = 'hatirla'
LOG_NAME = 'kopyalar.jsonl'
LOG_KEEP = 200  # lines
LOG_DAYS = 90
COPIED = 'panoya_kopyalandi'
CLIP_TIMEOUT = 5
NO_TK = ('Hatirla penceresi icin bu Python\'da tkinter gerekli; burada pencere acilamiyor. '
         'Terminalden aramak icin: beyin.py context --no-sync "iki kelime"')
NO_CLIPBOARD_TOOL = 'Panoya kopyalamak icin wl-copy, xclip ya da xsel gerekli.'


class Changed(ValueError):
    """The note changed (or left) after it was found: the shown passage is no longer its text."""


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


def excerpt(engine, record, query):
    """The matched passage of one record, centred on the query words, at most EXCERPT_CHARS."""
    text, _cut = engine._list_snippet(str(record.get('text') or ''), query=query, max_chars=EXCERPT_CHARS)
    return text.strip()


def search(vault, state, query, limit=RESULT_LIMIT, engine=None):
    """Read-only search over the whole vault for its owner.

    Returns {'status': 'bos' | 'dizin_yok' | 'tamam', 'sonuclar': [...]}. Each result carries
    what the window shows (title, source line, short snippet, passage) and what Kopyala needs
    to check freshness (id, source, content hash). Nothing is written anywhere.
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
    packed = store.retrieve(query, audience='internal', explicit=True, list_mode=True,
                            limit=limit, budget_chars=SEARCH_BUDGET)
    results = []
    for item, record in zip(packed['records'], getattr(packed, 'sources', ())):
        if item['id'] != record['id']:
            continue
        results.append({'id': record['id'], 'kaynak': record['source'], 'surum': record.get('source_sha256'),
                        'baslik': item.get('title') or Path(record['source']).stem,
                        'kaynak_satiri': source_line(record),
                        'ozet': re.sub(r'\s+', ' ', item.get('text') or '').strip(),
                        'alinti': excerpt(engine, record, query)})
    return {'status': 'tamam', 'sonuclar': results}


# ---------------------------------------------------------------- release

def _note_path(vault, source):
    vault = Path(vault).resolve()
    if not isinstance(source, str) or not source or Path(source).is_absolute() or '..' in Path(source).parts:
        raise Changed('Kaynak gecersiz.')
    path = (vault / source).resolve()
    if vault not in path.parents:
        raise Changed('Kaynak vault disinda.')
    return path


def still_current(vault, result):
    """True when the note's bytes still hash to what the index held when it was found."""
    try:
        data = _note_path(vault, result.get('kaynak')).read_bytes()
    except (OSError, Changed):
        return False
    return bool(result.get('surum')) and hashlib.sha256(data).hexdigest() == result['surum']


def log_path(state):
    return Path(state) / LOG_FOLDER / LOG_NAME


def _entries(path, now):
    """Kept lines of the log: parseable, younger than LOG_DAYS, newest LOG_KEEP - 1."""
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    kept, oldest = [], now - timedelta(days=LOG_DAYS)
    for line in lines:
        try:
            entry = json.loads(line)
            when = datetime.fromisoformat(entry['zaman'])
        except (ValueError, KeyError, TypeError):
            continue
        if when.tzinfo is not None and when >= oldest:
            kept.append(line)
    return kept[-(LOG_KEEP - 1):]


def record_release(state, result, now=None):
    """Append one release line, trimming the log. Never the passage, never the query."""
    now = now or datetime.now(timezone.utc)
    entry = {'zaman': now.isoformat(timespec='seconds'), 'eylem': COPIED, 'kayit': result['id'],
             'kaynak': result['kaynak'], 'surum': result['surum']}
    path = log_path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = _entries(path, now) + [json.dumps(entry, ensure_ascii=False)]
    temporary = path.with_name('.' + path.name + '.' + str(os.getpid()) + '.tmp')
    try:
        temporary.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='\n')
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return entry


def copy(vault, state, result, clipboard=None, now=None):
    """Kopyala: freshness check, clipboard, log line. Raises Changed when the note moved on."""
    if not still_current(vault, result):
        raise Changed('Not bulunduktan sonra degisti; yeniden ara.')
    method = (clipboard or set_clipboard)(result['alinti'])
    done = {'status': 'kopyalandi', 'kaynak': result['kaynak'], 'yontem': method}
    try:
        record_release(state, result, now)
    except OSError as exc:
        done['kayit_hatasi'] = str(exc)  # the text is on the clipboard: say the log line is missing
    return done


# ---------------------------------------------------------------- clipboard

def _windows_formats(text, register):
    """(format, bytes) pairs: the text, then the documented opt-outs from history and cloud sync."""
    pairs = [(13, (text.replace('\r\n', '\n').replace('\n', '\r\n') + '\0').encode('utf-16-le'))]  # CF_UNICODETEXT
    zero = struct.pack('<I', 0)
    # learn.microsoft.com/windows/win32/dataxchg/clipboard-formats: Cloud Clipboard and Clipboard History Formats.
    for name, value in (('ExcludeClipboardContentFromMonitorProcessing', b'\0'),
                        ('CanIncludeInClipboardHistory', zero), ('CanUploadToCloudClipboard', zero)):
        number = register(name)
        if number:
            pairs.append((number, value))
    return pairs


def _windows_set_clipboard(text, tries=20):
    import ctypes
    from ctypes import wintypes
    import time
    user32, kernel32 = ctypes.WinDLL('user32', use_last_error=True), ctypes.WinDLL('kernel32', use_last_error=True)
    user32.OpenClipboard.argtypes, user32.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    user32.EmptyClipboard.restype = user32.CloseClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes, user32.SetClipboardData.restype = [wintypes.UINT, wintypes.HANDLE], wintypes.HANDLE
    user32.RegisterClipboardFormatW.argtypes, user32.RegisterClipboardFormatW.restype = [wintypes.LPCWSTR], wintypes.UINT
    kernel32.GlobalAlloc.argtypes, kernel32.GlobalAlloc.restype = [wintypes.UINT, ctypes.c_size_t], wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wintypes.HGLOBAL], ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    pairs = _windows_formats(text, user32.RegisterClipboardFormatW)
    for _ in range(tries):  # another program may hold the clipboard for a moment
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise OSError('Pano baska bir uygulamada acik; tekrar dene.')
    try:
        if not user32.EmptyClipboard():
            raise ctypes.WinError(ctypes.get_last_error())
        for number, data in pairs:
            handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE: the clipboard owns it after SetClipboardData
            pointer = kernel32.GlobalLock(handle) if handle else None
            if not pointer:
                if handle:
                    kernel32.GlobalFree(handle)
                raise ctypes.WinError(ctypes.get_last_error())
            ctypes.memmove(pointer, data, len(data))
            kernel32.GlobalUnlock(handle)
            if not user32.SetClipboardData(number, handle):
                kernel32.GlobalFree(handle)
                if number == 13:
                    raise ctypes.WinError(ctypes.get_last_error())
    finally:
        user32.CloseClipboard()
    return 'windows'


def _which(name):
    import shutil
    return shutil.which(name)


def _clipboard_command():
    """(argv, environment) for the platform's own copy tool, or None."""
    if sys.platform == 'darwin':
        # pbcopy decodes its input through the locale; without a UTF-8 one Turkish letters break.
        return ['pbcopy'], dict(os.environ, LANG='en_US.UTF-8', LC_ALL='en_US.UTF-8')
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
    # The X11 and Wayland tools leave a child behind that serves the selection; it must not hold a pipe.
    done = subprocess.run(argv, input=text.encode('utf-8'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          env=env, timeout=CLIP_TIMEOUT)
    if done.returncode:
        raise OSError('Panoya kopyalanamadi (' + Path(argv[0]).name + ' cikis ' + str(done.returncode) + ').')
    return Path(argv[0]).name


# ---------------------------------------------------------------- hand-off from the capture window

def command(vault):
    """The Hatırla command for this vault, from the vault's own module (an update reaches it)."""
    script = Path(vault) / '.claude/scripts/beyin_v3_yakala.py'
    if not script.is_file():
        return None
    return [sys.executable, str(script), 'hatirla', '--vault', str(vault)]


def launch(vault, state, popen=None):
    """Start the Hatırla window as its own process; the capture window closes as on Esc.

    A process of its own keeps the Windows warm-window protocol untouched: the capture window
    finishes exactly as a cancel. On Windows the foreground capture window first lets any process
    take the foreground, and the new process leaves the capture window's kill-on-close job.
    """
    argv = command(vault)
    if not argv:
        return False
    options = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL,
               'close_fds': True}
    home = Path(state) if Path(state).is_dir() else Path.home()
    options['cwd'] = str(home)  # never inside the vault: a process standing there blocks moves and renames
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
        (popen or subprocess.Popen)(argv, **options)
    except OSError:
        return False
    return True


# ---------------------------------------------------------------- window (thin; logic above)

def window(vault, state, ui):
    """The Hatırla window. `ui` is the capture module: its palette, fonts and platform helpers."""
    try:
        import tkinter as tk
    except ImportError:
        return {'status': 'kullanilamaz', 'neden': NO_TK}
    windows = os.name == 'nt'
    if windows:
        ui._win_dpi()
    root = tk.Tk()
    root.withdraw()
    root.title('Hatırla')
    P = ui.PALETTE
    root.configure(bg=P['bg'])
    root.resizable(False, False)
    work = (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
    W, _height = ui._popup_bounds(work)
    pad = 24
    frame = tk.Frame(root, bg=P['bg'], highlightthickness=1, highlightbackground=P['line'])
    frame.pack(fill='both', expand=True)
    tk.Label(frame, text='✻  Hatırla', bg=P['bg'], fg=P['text'], font=ui._serif(17), anchor='w').pack(
        fill='x', padx=pad, pady=(18, 10))
    entry = tk.Entry(frame, font=ui._font(15), fg=P['text'], bg=P['field'], insertbackground=P['accent'],
                     relief='flat', bd=8, highlightthickness=1, highlightbackground=P['card_line'],
                     highlightcolor=P['accent'], selectbackground=P['selected'], selectforeground=P['text'])
    entry.pack(fill='x', padx=pad)
    listing = tk.Listbox(frame, height=RESULT_LIMIT, width=1, activestyle='none', exportselection=False, relief='flat', bd=0,
                         highlightthickness=0, font=ui._font(12), bg=P['bg'], fg=P['soft'],
                         selectbackground=P['selected'], selectforeground=P['text'])
    preview = tk.Text(frame, height=8, width=1, wrap='word', relief='flat', bd=10, highlightthickness=0, font=ui._font(13),
                      bg=P['card'], fg=P['text'], state='disabled', cursor='arrow')
    where = tk.Label(frame, bg=P['bg'], fg=P['muted'], font=ui._font(11), anchor='w', justify='left',
                     wraplength=W - 2 * pad)
    footer = tk.Frame(frame, bg=P['bg'])
    footer.pack(fill='x', side='bottom', padx=pad, pady=(10, 14))
    status = tk.Label(footer, bg=P['bg'], fg=P['muted'], font=ui._font(11), anchor='w',
                      text='Yaz, Enter ile ara. Gizli notlar aranmaz.')
    status.pack(side='left')
    button = tk.Label(footer, text='Kopyala', bg=P['key'], fg=P['faint'], font=ui._font(12, 'bold'), padx=12, pady=4,
                      cursor='hand2')
    button.pack(side='right')
    found = {'query': None, 'results': [], 'shown': False}

    def say(text, colour=None):
        status.configure(text=text, fg=colour or P['muted'])

    def selected():
        chosen = listing.curselection()
        return found['results'][chosen[0]] if chosen and found['results'] else None

    def show(_event=None):
        result = selected()
        preview.configure(state='normal')
        preview.delete('1.0', 'end')
        if result:
            preview.insert('1.0', result['alinti'])
        preview.configure(state='disabled')
        where.configure(text=('Kaynak: ' + result['kaynak_satiri']) if result else '')
        button.configure(fg=P['text'] if result else P['faint'])

    def reveal():
        if not found['shown']:
            listing.pack(fill='x', padx=pad, pady=(12, 6))
            preview.pack(fill='x', padx=pad)
            where.pack(fill='x', padx=pad, pady=(6, 0))
            found['shown'] = True  # no fixed height: the window grows to the list and the preview

    def run_search():
        query = clean_query(entry.get())
        found['query'] = query
        listing.delete(0, 'end')
        found['results'] = []
        if not query:
            show()
            return say('Önce bir şey yaz', P['accent'])
        say('Aranıyor…')
        root.update_idletasks()
        try:
            answer = search(vault, state, query)
        except Exception as exc:  # a broken index is reported, never a crash on a shared screen
            show()
            return say('Aranamadı: ' + str(exc)[:80], P['accent'])
        if answer['status'] == 'dizin_yok':
            show()
            return say('Dizin henüz yok: önce beyin.py sync çalıştır.', P['accent'])
        found['results'] = answer['sonuclar']
        reveal()
        listing.configure(height=max(1, len(found['results'])))
        for result in found['results']:
            listing.insert('end', '  ' + result['baslik'][:60] + '   ·   ' + result['ozet'][:80])
        if found['results']:
            listing.selection_set(0)
            say('↑↓ seç · Enter ya da Kopyala')
        else:
            say('Eşleşen not yok. Başka kelimeler dene.')
        show()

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
            say('Kopyalanamadı: ' + str(exc)[:90], P['accent'])
            return 'break'
        if done.get('kayit_hatasi'):
            say('Panoda · kayıt yazılamadı', P['accent'])
        else:
            say('✓  Panoya kopyalandı', P['ok'])
        root.after(700, root.destroy)
        return 'break'

    def on_enter(_event=None):
        if found['results'] and clean_query(entry.get()) == found['query']:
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
    root.bind('<Return>', on_enter)
    root.bind('<KP_Enter>', on_enter)
    root.bind('<Down>', move(1))
    root.bind('<Up>', move(-1))
    root.bind('<Escape>', lambda _e: root.destroy())
    listing.bind('<<ListboxSelect>>', show)
    listing.bind('<Double-Button-1>', do_copy)
    button.bind('<Button-1>', do_copy)
    root.protocol('WM_DELETE_WINDOW', root.destroy)
    root.minsize(W, 1)
    x, top = ui._popup_position(work, W, 460)
    root.geometry('+%d+%d' % (x, top))
    try:
        root.attributes('-topmost', True)
    except tk.TclError:
        pass
    root.deiconify()
    if sys.platform == 'darwin':
        ui._style_mac(focus=True)
    root.lift()
    root.focus_force()
    entry.focus_set()

    root.mainloop()
    return {'status': 'kapandi'}
