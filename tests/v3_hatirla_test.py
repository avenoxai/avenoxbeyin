"""Owner search, copy and release log. Real clipboard only on opted-in Macs and Windows."""
import contextlib
import ctypes
from datetime import datetime, timedelta, timezone
import inspect
import io
import json
import os
from pathlib import Path
import shlex
import sqlite3
import stat
import subprocess
import sys
import textwrap
import threading
import time
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_files  # noqa: E402
import beyin_v3_hatirla as hatirla  # noqa: E402
import beyin_v3_sync  # noqa: E402
import beyin_v3_yakala as yakala  # noqa: E402
from v3_file_writes_test import refusal, _Windows  # noqa: E402
from v3_in_process import as_text, beyin_here, fresh_runtime, install_here, run_here  # noqa: E402
from v3_package_helpers import ScratchDirectory, inherited_env, isolate_user_state, isolated_env  # noqa: E402
import v3_yakala_pano_test as pano  # noqa: E402  (the scripted tkinter stand-in)

isolate_user_state(yakala)

DECISION = ('Yaka kartına büyük puntoda sadece ad yazılacak. Soyadı kayıt masasında kalacak.\n\n'
            'Gerekçe: misafirler kart üstünde tam adlarını görmek istemedi.')
DECISION_NOTE = ('300-Projects/Festival/Kararlar.md', {'id': 'festival-karar', 'title': 'Festival yaka kartı'},
                 '# Festival\n\n' + DECISION)
QUERY = 'kartta soyadı'
LOCKED_FOLDERS = os.name != 'nt' and not (hasattr(os, 'geteuid') and os.geteuid() == 0)

def clipboard_opt_in():
    """Only the documented local value `1`, or a CI that says true, may replace the real clipboard."""
    return (os.environ.get('BEYIN_TEST_PANO') == '1' or
            os.environ.get('CI', '').strip().lower() in ('true', '1', 'yes'))

REAL_CLIPBOARD = clipboard_opt_in() and (sys.platform == 'darwin' or os.name == 'nt')

def note(path, meta, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\n' + json.dumps(meta, ensure_ascii=False) + '\n---\n' + body + '\n',
                    encoding='utf-8', newline='\n')

def tree(*roots):
    return {str(path): (path.stat().st_size, path.stat().st_mtime_ns)
            for root in roots for path in Path(root).rglob('*') if path.is_file()}

class IndexedVault(unittest.TestCase):
    NOTES = (
        DECISION_NOTE,
        ('300-Projects/Festival/Gizli.md',
         {'id': 'gizli-not', 'title': 'Kart soyadı gizli', 'visibility': 'private'},
         'Kartta soyadı konusunda yalnız bana ait bir not.'),
        ('Kasa/Soyadı.md', {'id': 'kasa-not', 'title': 'Kasa soyadı'}, 'Kartta soyadı kasa klasöründe.'),
    )

    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        self.copied = []
        for entry in self.NOTES:
            self.add(*entry)
        self.sync()

    def add(self, path, meta, body):
        note(self.vault / path, {'kind': 'note', 'visibility': 'internal', **meta}, body)

    def add_unsynced(self):
        self.add('notes/yeni.md', {'id': 'yeni'}, 'Zümrüt kanarya kararı yeni yazıldı.')

    def sync(self):
        self.assertEqual(hatirla.refresh(self.vault, self.state), {'status': 'guncel'})

    def cli(self, state, *args, process=False):
        script, args = ROOT / 'scripts/beyin_v3.py', ['--vault', str(self.vault), '--state', str(state), *args]
        if process:
            return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                                  encoding='utf-8', env=inherited_env(), timeout=120)
        return as_text(run_here(script, args, ROOT, inherited_env()))

    def found(self, query=QUERY):
        answer = hatirla.search(self.vault, self.state, query)
        self.assertEqual(answer['status'], 'tamam')
        return answer['sonuclar']

    def hit(self, record='festival-karar', query=QUERY):
        return next(result for result in self.found(query) if result['id'] == record)

    def edit_decision(self):
        path = self.vault / DECISION_NOTE[0]
        path.write_text(path.read_text(encoding='utf-8').replace('kayıt masasında', 'kartın arkasında'),
                        encoding='utf-8', newline='\n')

    def clipboard(self, text):
        self.copied.append(text)
        return 'test'

    def copy(self, result):
        return hatirla.copy(self.vault, self.state, result, clipboard=self.clipboard)

    def lines(self):
        return log_lines(self.state)

def log_lines(state):
    path = hatirla.log_path(state)
    return [json.loads(line) for line in path.read_text(encoding='utf-8').split('\n') if line] if path.exists() else []

class SearchTest(IndexedVault):
    def test_search_shows_the_source_and_marks_private_results(self):
        result = self.hit()
        self.assertEqual(result['kaynak'], DECISION_NOTE[0])
        self.assertIn('Soyadı kayıt masasında kalacak.', result['alinti'])
        self.assertIn('Gerekçe', result['alinti'])
        self.assertFalse(result['ozel'])
        self.assertFalse(hatirla.row_text(result).strip().startswith('özel'))

        result = self.hit('gizli-not', 'soyadı gizli not')
        self.assertTrue(result['ozel'])
        self.assertTrue(hatirla.row_text(result).strip().startswith('özel · Kart soyadı gizli'))

        self.assertNotIn('kasa-not', [r['id'] for r in self.found('kasa soyadı')])

    def test_agents_cannot_ask_for_the_owner_audience(self):
        refused = self.cli(self.state, 'context', QUERY, '--audience', 'private', '--no-sync', process=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertNotIn('gizli-not', refused.stdout)
        delivered = self.cli(self.state, 'context', 'soyadı gizli not', '--no-sync')
        self.assertEqual(delivered.returncode, 0, delivered.stderr)
        self.assertNotIn('gizli-not', delivered.stdout)

    def test_search_writes_nothing_and_does_not_sync(self):
        self.add_unsynced()
        before = tree(self.vault, self.state)
        self.assertEqual(hatirla.search(self.vault, self.state, 'zümrüt kanarya')['sonuclar'], [])
        self.found()
        self.assertEqual(tree(self.vault, self.state), before)
        self.sync()
        self.assertEqual([r['id'] for r in self.found('zümrüt kanarya')], ['yeni'])

    def test_a_note_changed_since_the_index_is_not_offered(self):
        self.edit_decision()
        self.assertNotIn('festival-karar', [r['id'] for r in self.found()])

    def test_terminal_advice_works_before_the_first_sync(self):
        for i, message in enumerate((hatirla.NO_TK, hatirla.NO_TK_START)):
            *args, example = shlex.split(message.split('beyin.py ')[1])
            self.assertEqual(example, 'iki kelime')
            answer = self.cli(self.state.with_name(f'fresh{i}'), *args, QUERY)
            self.assertEqual(answer.returncode, 0, answer.stderr)
            self.assertIn('festival-karar', answer.stdout)

    def test_query_and_passage_without_a_matched_row_are_bounded(self):
        self.assertEqual(len(hatirla.clean_query('a' * 1000)), hatirla.QUERY_CHARS)
        pad = 'Rutin bir paragraf. ' * 80
        text = hatirla.excerpt(hatirla._engine(), {'text': pad + DECISION + pad}, QUERY)
        self.assertIn('Soyadı kayıt masasında', text)
        self.assertLessEqual(len(text), hatirla.EXCERPT_CHARS)

    def test_empty_query_and_missing_index(self):
        self.assertEqual(hatirla.search(self.vault, self.state, '   \n '), {'status': 'bos', 'sonuclar': []})
        missing = self.vault.parent / 'no-state'
        self.assertEqual(hatirla.search(self.vault, missing, QUERY), {'status': 'dizin_yok', 'sonuclar': []})
        self.assertFalse(missing.exists())

    def test_the_passage_ends_at_tabs_and_unicode_whitespace(self):
        for separator in ('\t', '\u00a0', '\u202f'):
            with self.subTest(separator=separator):
                text = ('kelime' + separator) * 200
                passage = hatirla._around(text, 700, 706)
                self.assertEqual(passage, '...' + separator.join(['kelime'] * 99) + '...')

    def test_the_passage_widens_the_row_the_engine_matched(self):
        # A typo the engine corrects ("zmaan"): the row shows the decision, so must the passage.
        filler = 'Giriş bölümü, rutin bilgiler ve genel açıklamalar burada yer alıyor. ' * 60
        self.add('notes/uzun.md', {'id': 'uzun', 'title': 'Uzun not'},
                 filler + '\n\nZaman kararı burada: toplantı perşembe 10:00.')
        self.sync()
        result = self.hit('uzun', 'zmaan')
        self.assertIn('Zaman kararı', result['ozet'])
        self.assertIn('Zaman kararı burada', result['alinti'])
        self.assertLessEqual(len(result['alinti']), hatirla.EXCERPT_CHARS + 6)

class CapturedCardTest(IndexedVault):
    NOTES = ()

    def test_a_yakala_card_is_found_after_sync_and_tagged_private(self):
        card = yakala.capture(self.vault, text='Rozet üstünde yalnız ad olacak, soyadı masada kalacak.',
                              why='festival rozet kararı', state=self.state)
        self.assertEqual(yakala.find_card(self.vault, card['id'])['meta']['visibility'], 'private')
        self.sync()
        result, = self.found('rozet soyadı')
        self.assertTrue(result['ozel'])
        self.assertIn('soyadı masada kalacak', result['alinti'])
        self.copy(result)
        self.assertEqual(self.copied, [result['alinti']])

    def test_a_card_named_after_its_text_keeps_the_text_out_of_the_log(self):
        card = yakala.capture(self.vault, text='mavikutu47', state=self.state)
        self.assertIn('mavikutu47', card['path'])  # the filename carries the captured text
        self.sync()
        self.copy(self.found('mavikutu47')[0])
        self.assertNotIn('mavikutu47', hatirla.log_path(self.state).read_text(encoding='utf-8'))

class RefreshTest(IndexedVault):
    def test_a_refresh_that_cannot_run_keeps_the_old_index(self):
        for error in (PermissionError('salt okunur durum klasoru'), sqlite3.OperationalError('database is locked')):
            with patch.object(beyin_v3_sync, 'SyncEngine', side_effect=error):
                answer = hatirla.refresh(self.vault, self.state)
            self.assertEqual(answer['status'], 'guncellenemedi')
            self.assertIn(str(error), answer['neden'])
        self.assertIn('festival-karar', [r['id'] for r in self.found()])

    @unittest.skipUnless(LOCKED_FOLDERS, 'folder permissions do not bind here')
    def test_an_unwritable_state_folder_is_a_short_line_not_a_crash(self):
        self.add_unsynced()
        database = self.state / 'memory.sqlite3'
        for path, locked in ((self.state, 0o500), (database, 0o400)):
            self.addCleanup(path.chmod, path.stat().st_mode)
            path.chmod(locked)
        self.assertEqual(hatirla.refresh(self.vault, self.state)['status'], 'guncellenemedi')
        self.assertIn('festival-karar', [r['id'] for r in self.found()])

    def test_a_degraded_sync_is_a_partial_refresh(self):
        self.add('notes/catisma.md', {'id': 'catisma'},
                 'Mor kanarya kararı\n<<<<<<< HEAD\nbir\n=======\niki\n>>>>>>> dal\n')
        answer = hatirla.refresh(self.vault, self.state)
        self.assertEqual(answer['status'], 'kismen', answer)
        self.assertIn('festival-karar', [r['id'] for r in self.found()])  # the usable index still answers

    def test_a_refresh_between_preview_and_copy(self):
        result = self.hit()
        self.sync()
        self.copy(result)
        self.assertEqual(self.copied, [result['alinti']])
        self.edit_decision()
        self.sync()
        with self.assertRaises(hatirla.Changed):
            self.copy(result)
        self.assertEqual(len(self.copied), 1)

class CopyTest(IndexedVault):
    def setUp(self):
        super().setUp()
        self.result = self.hit()

    def assert_refused(self, error=hatirla.Changed):
        with self.assertRaises(error):
            self.copy(self.result)
        self.assertEqual(self.copied, [])

    def test_copy_puts_the_shown_passage_on_the_clipboard_and_logs_only_the_release(self):
        self.assertEqual((self.copy(self.result)['status'], self.copied), ('kopyalandi', [self.result['alinti']]))
        raw = hatirla.log_path(self.state).read_text(encoding='utf-8')
        entry = json.loads(raw)
        self.assertEqual(set(entry), {'zaman', 'eylem', 'kayit', 'surum', 'islem'})
        self.assertEqual((entry['eylem'], entry['kayit'], entry['surum']),
                         ('panoya_kopyalandi', 'festival-karar', self.result['surum']))
        self.assertIsNotNone(datetime.fromisoformat(entry['zaman']).tzinfo)
        for word in ('Soyadı', 'masasında', 'Gerekçe', 'kartta', 'Kararlar'):  # no passage, query or path
            self.assertNotIn(word, raw)
        self.assertFalse(hatirla.log_path(self.state).is_relative_to(self.vault))

    def test_a_sync_that_lands_while_the_reservation_waits_stops_the_release(self):
        real = hatirla.reserve
        def reserve_then_sync(state, result, now=None):
            operation = real(state, result, now)
            # Another window held the log lock; meanwhile a sync indexed a new version of the note.
            self.edit_decision()
            self.sync()
            return operation
        with patch.object(hatirla, 'reserve', reserve_then_sync):
            self.assert_refused()
        self.assertEqual([e['eylem'] for e in self.lines()], ['kopyalanamadi'])

    def test_a_note_changed_after_it_was_found_is_not_copied(self):
        self.edit_decision()
        self.assert_refused()
        self.assertEqual(self.lines(), [])

    def test_the_release_check_asks_the_engine_not_only_the_file(self):
        # Changed, synced, then changed back: the bytes hash as shown, but the index moved on.
        path = self.vault / self.result['kaynak']
        original = path.read_bytes()
        path.write_text(original.decode('utf-8') + '\nAra sürüm.\n', encoding='utf-8', newline='\n')
        self.sync()
        path.write_bytes(original)
        self.assert_refused()
        self.sync()
        self.assertTrue(hatirla.still_current(self.vault, self.state,
                                              dict(self.result, revizyon=self.hit()['revizyon'])))
        path.unlink()
        self.sync()
        self.assert_refused()

    def test_a_record_the_engine_now_withholds_is_not_copied(self):
        with patch.object(hatirla._engine().MemoryStore, '_eligible', lambda *_args, **_options: ([], 0)):
            self.assert_refused()

    def test_no_reservation_no_copy(self):
        with patch.object(hatirla, '_change_log', side_effect=PermissionError('salt okunur')):
            self.assert_refused(PermissionError)

    def test_a_reserved_line_stays_when_it_cannot_be_marked(self):
        with patch.object(hatirla, 'settle', side_effect=PermissionError('salt okunur')):
            done = self.copy(self.result)
        self.assertEqual(self.copied, [self.result['alinti']])
        self.assertIn('salt okunur', done['kayit_hatasi'])
        self.assertEqual([e['eylem'] for e in self.lines()], ['kopyalaniyor'])

    def test_a_refused_clipboard_is_marked_failed(self):
        def refuse(_text):
            raise OSError('pano kilitli')
        with self.assertRaises(OSError):
            hatirla.copy(self.vault, self.state, self.result, clipboard=refuse)
        self.assertEqual([e['eylem'] for e in self.lines()], ['kopyalanamadi'])

    def test_an_unreadable_log_is_not_treated_as_empty(self):
        path = hatirla.log_path(self.state)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"zaman": "\xff\xfe"}\n')
        self.assert_refused(OSError)
        self.assertEqual(path.read_bytes(), b'{"zaman": "\xff\xfe"}\n')

    def test_the_reservation_is_on_disk_before_the_clipboard(self):
        def clipboard(text):
            self.assertGreaterEqual(synced.call_count, 1 if os.name == 'nt' else 2)  # the file, then its folder
            self.assertEqual([e['eylem'] for e in self.lines()], ['kopyalaniyor'])
            return 'test'
        with patch.object(hatirla.os, 'fsync', wraps=os.fsync) as synced:
            hatirla.copy(self.vault, self.state, self.result, clipboard=clipboard)

@contextlib.contextmanager
def clipboard_of(platform, environ, calls, tools=(), returncode=0):
    """The clipboard code sees this POSIX system; each tool call is recorded with the file it was handed."""
    def run(argv, **options):
        handed, seen = Path(argv[-1]), {}
        if handed.is_absolute() and handed.is_file():
            seen = {'bytes': handed.read_bytes(), 'file_mode': stat.S_IMODE(handed.stat().st_mode),
                    'folder_mode': stat.S_IMODE(handed.parent.stat().st_mode), 'path': handed}
        calls.append((list(argv), options, seen))
        return types.SimpleNamespace(returncode=returncode)
    system = types.SimpleNamespace(**{**vars(os), 'name': 'posix', 'environ': environ})
    with patch.object(hatirla, 'os', system), patch.object(hatirla.sys, 'platform', platform), \
            patch.object(hatirla, '_which', dict(tools).get), patch.object(hatirla.subprocess, 'run', run):
        yield

class ClipboardTest(unittest.TestCase):
    def test_windows_markers_go_before_the_text(self):
        names = []

        def register(name):
            names.append(name)
            return 0xC000 + len(names)
        pairs = hatirla._windows_formats('Satır bir\nŞimdi iki', register)
        self.assertEqual([number for number, _data in pairs], [0xC001, 0xC002, 0xC003, 13])
        self.assertEqual(names, ['ExcludeClipboardContentFromMonitorProcessing', 'CanIncludeInClipboardHistory',
                                 'CanUploadToCloudClipboard'])
        self.assertEqual((pairs[1][1], pairs[2][1]), (b'\0\0\0\0', b'\0\0\0\0'))
        self.assertEqual(pairs[3][1], 'Satır bir\r\nŞimdi iki\0'.encode('utf-16-le'))
        with self.assertRaises(OSError):  # no marker, no text
            hatirla._windows_formats('x', lambda _name: 0)

    def test_linux_prefers_the_wayland_tool_then_x11(self):
        def copy_with(environ, tools):
            calls = []
            with clipboard_of('linux', environ, calls, tools):
                return hatirla.set_clipboard('Soyadı kayıt masasında'), calls
        tools = {'wl-copy': '/usr/bin/wl-copy', 'xclip': '/usr/bin/xclip'}
        self.assertEqual(copy_with({'WAYLAND_DISPLAY': 'wayland-0'}, tools)[0], 'wl-copy')
        _method, ((argv, options, _seen),) = copy_with({}, tools)
        self.assertEqual(argv, ['/usr/bin/xclip', '-selection', 'clipboard'])
        self.assertEqual((options['stdout'], options['stderr']), (subprocess.DEVNULL, subprocess.DEVNULL))
        with self.assertRaises(OSError) as raised:
            copy_with({}, {})
        self.assertIn('xclip', str(raised.exception))

    def test_which_ignores_relative_path_and_cwd(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        cwd, trusted = root / 'vault', root / 'trusted-bin'
        exe_name = 'xclip.exe' if os.name == 'nt' else 'xclip'
        for folder in (cwd, cwd / 'relbin', trusted):
            folder.mkdir()
            (folder / exe_name).write_text('stub', encoding='utf-8')
            (folder / exe_name).chmod(0o755)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd)
        relative = ['', '.', 'relbin']
        with patch.dict(os.environ, {'PATH': os.pathsep.join(relative)}):
            self.assertIsNone(hatirla._which('xclip'))
        with patch.dict(os.environ, {'PATH': os.pathsep.join([*relative, str(trusted)])}):
            self.assertEqual(Path(hatirla._which('xclip')).resolve(), (trusted / exe_name).resolve())

def windows_clipboard_read():
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.WinDLL('user32'), ctypes.WinDLL('kernel32')
    user32.OpenClipboard.argtypes, user32.OpenClipboard.restype = [wintypes.HWND], wintypes.BOOL
    user32.GetClipboardData.argtypes, user32.GetClipboardData.restype = [wintypes.UINT], wintypes.HANDLE
    user32.EnumClipboardFormats.argtypes, user32.EnumClipboardFormats.restype = [wintypes.UINT], wintypes.UINT
    user32.GetClipboardFormatNameW.argtypes = [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wintypes.HGLOBAL], wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    for _ in range(40):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise unittest.SkipTest('pano acilamadi')
    try:
        names, number = [], 0
        while True:
            number = user32.EnumClipboardFormats(number)
            if not number:
                break
            buffer = ctypes.create_unicode_buffer(256)
            if user32.GetClipboardFormatNameW(number, buffer, 256):
                names.append(buffer.value)
        handle = user32.GetClipboardData(13)
        pointer = kernel32.GlobalLock(handle) if handle else None
        text = ctypes.wstring_at(pointer) if pointer else None
        if pointer:
            kernel32.GlobalUnlock(handle)
        return text, names
    finally:
        user32.CloseClipboard()

@unittest.skipUnless(os.name == 'nt' and clipboard_opt_in(),
                     'replaces the real Windows clipboard: CI runners, or BEYIN_TEST_PANO=1')
class WindowsNativeClipboardTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(pano.set_clipboard, {})

    def test_text_and_markers_reach_the_real_clipboard(self):
        self.assertEqual(hatirla.set_clipboard('Soyadı kayıt masasında\nkalacak.'), 'windows')
        text, names = windows_clipboard_read()
        self.assertEqual(text, 'Soyadı kayıt masasında\r\nkalacak.')
        for name in ('ExcludeClipboardContentFromMonitorProcessing', 'CanIncludeInClipboardHistory',
                     'CanUploadToCloudClipboard'):
            self.assertIn(name, names)

class Scripted:
    """A tkinter that records widgets; a test drives the window's own callbacks. FAKE_TK runs this class in
    the installed process too, so it uses nothing but types and time."""

    def __init__(self, script):
        self.script, self.made, self.timers, self.alive = script, [], [], True
        module = types.ModuleType('tkinter')
        owner = self

        class Widget:
            def __init__(self, master=None, **options):
                self.master, self.options, self.handlers = master, dict(options), {}
                self.first_text = options.get('text')
                owner.made.append(self)

            def configure(self, **options):
                self.options.update(options)

            def bind(self, sequence, handler, add=None):
                self.handlers[sequence] = handler

            def __getattr__(self, name):
                if name.startswith('__'):
                    raise AttributeError(name)
                return lambda *args, **options: None

        class Entry(Widget):
            text = ''

            def get(self): return self.text
            def insert(self, _index, text): self.text += text

        class Listbox(Widget):
            def __init__(self, master=None, **options):
                super().__init__(master, **options)
                self.delete()

            def insert(self, _index, text): self.items.append(text)
            def delete(self, *_args): self.items, self.chosen = [], ()
            def curselection(self): return self.chosen
            def selection_set(self, index): self.chosen = (index,)
            def selection_clear(self, *_args): self.chosen = ()

        class Tk(Widget):
            def __init__(self, master=None, **options):
                super().__init__(master, **options)
                self.protocols, self.pos = {}, (100, 80)

            def winfo_screenwidth(self): return 1440
            def winfo_screenheight(self): return 900
            def winfo_x(self): return self.pos[0]
            def winfo_y(self): return self.pos[1]
            def protocol(self, name, handler): self.protocols[name] = handler
            def after(self, _delay, handler, *args): owner.timers.append((handler, args))
            def destroy(self): owner.alive = False

            def mainloop(self):
                owner.root = self
                owner.script(owner)

        Frame = type('Frame', (Widget,), {})
        module.TclError, module.Tk, module.Frame, module.Label = RuntimeError, Tk, Frame, type('Label', (Widget,), {})
        module.Entry, module.Listbox = Entry, Listbox
        self.module, self.Frame, self.Entry, self.Listbox, self.Label = module, Frame, Entry, Listbox, module.Label

    def widget(self, kind):
        return next(w for w in self.made if isinstance(w, kind))

    def label(self, first_text):
        return next(w for w in self.made if isinstance(w, self.Label) and w.first_text == first_text)

    def type(self, text):
        self.widget(self.Entry).text = text

    def key(self, sequence):
        return self.root.handlers[sequence](None)

    def idle(self, until, limit=5.0):
        deadline = time.monotonic() + limit
        while self.timers and not until() and time.monotonic() < deadline:
            handler, args = self.timers.pop(0)
            handler(*args)
            time.sleep(0.005)
        return until()

class WindowCase(unittest.TestCase):
    """The window's own callbacks with a recording tkinter; search, refresh and copy are stand-ins."""
    windows = os.name == 'nt'

    def setUp(self):
        self.vault = self.state = Path(self.enterContext(ScratchDirectory()))
        self.copied, self.asked, self.answers = [], [], {}
        self.pending = pending = []

        class Worker:
            def __init__(self, *, target, **_options):
                self.run = target

            def start(self):
                pending.append(self)

            def is_alive(self):
                return self in pending

            def join(self):
                if self.is_alive():
                    pending.remove(self)
                    self.run()
        self.enterContext(patch.object(hatirla, 'threading', types.SimpleNamespace(Thread=Worker)))

    def result(self, record):
        return {'id': record, 'kaynak': record + '.md', 'surum': 'h' * 64, 'revizyon': 1, 'ozel': False,
                'baslik': record, 'kaynak_satiri': record, 'ozet': record, 'alinti': 'metin ' + record}

    def search(self, _vault, _state, query):
        self.asked.append(query)
        records = self.answers.get(query, [query])
        return {'status': 'dizin_yok' if records is None else 'tamam',
                'sonuclar': [self.result(record) for record in records or []]}

    def finish(self, w):
        self.pending[-1].join()
        timers, w.timers = w.timers, []
        for handler, args in timers:
            handler(*args)

    def copy(self, _vault, _state, result):
        self.copied.append(result and result['id'])
        return {'status': 'kopyalandi'}

    def run_window(self, script, refresh_status='guncel'):
        def play(w):
            self.listing = w.widget(w.Listbox)
            script(w)
            w.root.destroy()
        scripted = Scripted(play)
        system = types.SimpleNamespace(**{**vars(os), 'name': 'nt' if self.windows else 'posix'})
        with patch.dict(sys.modules, {'tkinter': scripted.module}), patch.object(hatirla, 'os', system), \
                patch.multiple(hatirla, search=self.search, refresh=lambda *_: {'status': refresh_status}, copy=self.copy), \
                patch.object(yakala, '_style_mac'), patch.object(yakala, '_win_dpi'), \
                patch.object(yakala, '_win_managed_chrome') as self.chrome, patch.object(yakala, '_win_dwm'), \
                patch.object(yakala, '_win_place') as self.place:
            self.assertEqual(hatirla.window(self.vault, self.state, yakala)['status'], 'kapandi')
        return scripted

    def status(self, w):
        return w.label('Yaz, Enter ile ara.').options['text']

    def ask(self, w, query):
        w.type(query)
        w.key('<Return>')

class WindowCallbackTest(WindowCase):
    def test_refresh_keeps_the_selection_only_if_the_record_remains(self):
        def script(w):
            self.answers['karar'] = ['a', 'b']
            self.ask(w, 'karar')
            self.finish(w)  # search
            self.assertEqual(self.listing.chosen, (0,))
            self.answers['karar'] = after
            self.finish(w)  # sync
            self.finish(w)  # same query on the fresh index
            self.assertEqual(self.listing.chosen, selection)
            if not selection:
                self.assertIn('bir sonuç seç', self.status(w))
            w.key('<Return>')
            if not selection:
                self.assertFalse(any(label.options.get('text') == 'metin a' for label in w.made))
        for after, selection, copied in ((['b'], (), []), (['c', 'a', 'b'], (1,), ['a'])):
            with self.subTest(after=after):
                self.copied.clear()
                self.run_window(script)
                self.assertEqual(self.copied, copied)

    def test_an_empty_first_index_does_not_say_preparing_forever(self):
        def script(w):
            self.answers['karar'] = None
            self.ask(w, 'karar')
            self.finish(w)
            self.assertIn('hazırlanıyor', self.status(w))
            self.answers['karar'] = []
            self.finish(w)
            self.finish(w)
            self.assertIn('not yok', self.status(w))
        self.run_window(script)

    def test_partial_refresh_warns_about_skipped_notes(self):
        w = self.run_window(self.finish, refresh_status='kismen')
        self.assertIn('kısmen', w.label('Dizin güncelleniyor…').options['text'])

    def test_the_latest_query_wins_even_when_the_first_finishes_last(self):
        def script(w):
            self.finish(w)  # sync
            self.ask(w, 'eski')
            self.ask(w, 'yeni')
            self.assertEqual(self.asked, [])
            self.finish(w)
            self.finish(w)
            self.assertEqual(self.asked, ['yeni', 'eski'])
            self.assertEqual(self.listing.items, [hatirla.row_text(self.result('yeni'))])
        self.run_window(script)

    def test_the_query_cannot_leave_through_copy_or_cut(self):
        def script(w):
            entry = w.widget(w.Entry)
            self.assertEqual((entry.handlers['<<Copy>>'](None), entry.handlers['<<Cut>>'](None)), ('break', 'break'))
            self.assertNotIn('<<Paste>>', entry.handlers)
        self.run_window(script)

    def test_exit_by_click_or_escape(self):
        def close(w):
            if self.windows:
                w.label('×').handlers['<Button-1>'](None)
            else:
                w.key('<Escape>')
            self.assertFalse(w.alive)
        for self.windows in (True, False):
            self.run_window(close)
            self.assertEqual(self.pending, [])  # closing joined the running sync

    def test_drag_windows_title_or_header(self):
        self.windows = True
        def drag(w):
            self.chrome.assert_called_once_with(w.root)
            title = w.label('✻  Hatırla')
            for part in (title, title.master):
                part.handlers['<ButtonPress-1>'](types.SimpleNamespace(x_root=110, y_root=90))
                part.handlers['<B1-Motion>'](types.SimpleNamespace(x_root=230, y_root=170))
                self.place.assert_called_once_with(w.root, 220, 160)
                self.place.reset_mock()
                part.handlers['<ButtonRelease-1>'](None)
        self.run_window(drag)

    def test_windows_frame_keeps_alt_f4(self):
        user = unittest.mock.Mock()
        user.GetWindowLongW = user.GetWindowLongPtrW
        user.SetWindowLongW = user.SetWindowLongPtrW
        user.GetWindowLongW.return_value = 0x00CF0000
        with patch.object(ctypes, 'WinDLL', return_value=user, create=True), \
                patch.object(yakala, '_win_hwnd', return_value=42), patch.object(yakala, '_win_dwm'):
            yakala._win_managed_chrome(object())
        styles = {index: bits for (_, index, bits), _ in user.SetWindowLongW.call_args_list}
        self.assertTrue(styles[-16] & 0x00080000)  # WS_SYSMENU

class LaunchTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        (self.vault / '.claude/scripts').mkdir(parents=True)
        self.state.mkdir()
        self.popen = unittest.mock.Mock()

    def test_the_installed_entry_resolves_the_state_like_beyin_py(self):
        self.assertFalse(hatirla.launch(self.vault, self.state, popen=self.popen))  # nothing to start
        script = self.vault / '.claude/scripts/beyin_v3_yakala.py'
        script.write_text('', encoding='utf-8')
        self.assertTrue(hatirla.launch(self.vault, self.state, popen=self.popen))  # standalone module
        self.assertEqual(self.popen.call_args.args[0][1:], [str(script), 'hatirla', '--grafik', '--vault', str(self.vault)])
        (self.vault / 'beyin.py').write_text('', encoding='utf-8')
        self.assertTrue(hatirla.launch(self.vault, self.state, popen=self.popen))  # installed vault
        argv, options = self.popen.call_args.args[0], self.popen.call_args.kwargs
        self.assertEqual(argv[1:], [str(self.vault / 'beyin.py'), 'yakala', 'hatirla', '--grafik'])
        self.assertEqual(Path(options['cwd']), Path.home())  # never the (possibly foreign) state pin
        self.assertEqual((options['stdin'], options['stdout'], options['stderr']), (subprocess.DEVNULL,) * 3)

    def test_windows_leaves_the_capture_window_job(self):
        (self.vault / 'beyin.py').write_text('', encoding='utf-8')
        system = types.SimpleNamespace(**{**vars(os), 'name': 'nt'})
        with patch.object(hatirla, 'os', system), patch.object(hatirla.sys, 'platform', 'win32'):
            self.assertTrue(hatirla.launch(self.vault, self.state, popen=self.popen))
        flags = self.popen.call_args.kwargs['creationflags']
        self.assertTrue(flags & 0x01000000 and flags & 0x08000000)  # BREAKAWAY_FROM_JOB, NO_WINDOW
        self.assertNotIn('start_new_session', self.popen.call_args.kwargs)

    def test_gui_reports_missing_or_unusable_tk(self):
        broken = types.SimpleNamespace(Tk=unittest.mock.Mock(side_effect=RuntimeError("init.tcl")), TclError=RuntimeError)
        for tk in (None, broken):
            with self.subTest(tk=tk), patch.dict(sys.modules, tkinter=tk), patch.object(hatirla, 'tell') as tell, \
                    patch.object(yakala, '_win_dpi'):
                for gui in (True, False):
                    answer = hatirla.window(self.vault, self.state, yakala, graphical=gui)
                    self.assertEqual(answer['status'], 'kullanilamaz')
                    tell.assert_called_once()

@unittest.skipUnless(os.environ.get('BEYIN_TEST_PENCERE') == '1', 'opens a real window')
class NativeWindowTest(IndexedVault):
    def test_maps_searches_and_moves_one_row_per_arrow(self):
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception as error:
            self.skipTest(str(error))
        for number in (1, 2):
            self.add('notes/kart-%d.md' % number, {'id': 'kart-%d' % number, 'title': 'Kart notu %d' % number},
                     'Kartta soyadı kuralı, %d. not.' % number)
        self.sync()
        real, seen = tk.Tk, {}

        def descendants(widget):
            for child in widget.winfo_children():
                yield child
                yield from descendants(child)

        def scripted():
            root = real()

            def search():
                root.update()
                seen['mapped'] = root.winfo_ismapped()
                entry = next(child for child in descendants(root) if isinstance(child, tk.Entry))
                entry.focus_force()
                entry.insert(0, QUERY)
                entry.event_generate('<Return>')
                root.after(400, navigate)

            def navigate(waited=0):
                listing = next(child for child in descendants(root) if isinstance(child, tk.Listbox))
                if listing.size() < 3 and waited < 50:  # the search answers from its own thread
                    root.after(100, navigate, waited + 1)
                    return
                seen['rows'] = listing.size()
                listing.focus_force()
                root.update()
                x, y, _w, h = listing.bbox(0)
                listing.event_generate('<Button-1>', x=x + 5, y=y + h // 2)
                listing.event_generate('<ButtonRelease-1>', x=x + 5, y=y + h // 2)
                root.update()
                seen['clicked'] = listing.curselection()
                listing.event_generate('<Down>')
                root.update()
                seen['after_down'] = listing.curselection()
                root.destroy()
            root.after(300, search)
            root.after(10000, root.destroy)  # never hang the suite
            return root
        with patch.object(tk, 'Tk', scripted), patch.object(yakala, '_style_mac'):
            self.assertEqual(hatirla.window(self.vault, self.state, yakala)['status'], 'kapandi')
        self.assertTrue(seen.get('mapped'))
        self.assertGreaterEqual(seen.get('rows', 0), 3)
        self.assertEqual((seen.get('clicked'), seen.get('after_down')), ((0,), (1,)))

class CaptureWindowKeyTest(pano.ScreenshotFiles, unittest.TestCase):

    popup = pano.PopupWiringTest.popup

    def setUp(self):
        self.make_store('v3-hatirla-pencere-')
        self.vault = Path(self.tmp.name) / 'Örnek Beyin'
        self.vault.mkdir()

    def test_ctrl_f_opens_recall_and_closes_capture_without_a_card(self):
        for windows in (False, True):
            with self.subTest(windows=windows), patch.object(hatirla, 'launch', return_value=True) as launch:
                result, root, _ = self.popup('panodaki metin', None, [('look', None), ('key', '<Control-f>')],
                                             windows=windows)
                self.assertEqual(result, {'status': 'hatirla'})
                launch.assert_called_once()
                self.assertIn('Hatırla', root.seen[0][1])
                self.assertFalse((self.vault / pano.INBOX).exists())

    def test_capture_still_saves_and_a_failed_hand_off_says_so(self):
        with patch.object(hatirla, 'launch', return_value=False):
            result, root, _ = self.popup('', None, [('key', '<Control-f>'), ('look', None), ('type', 'not'),
                                                    ('key', '<Return>')])
        self.assertIn('Hatırla açılamadı', root.seen[0][1])
        self.assertEqual(result['status'], 'yakalandi')

FAKE_TK = 'import json, os, sys, time, types\n\n\n' + inspect.getsource(Scripted) + textwrap.dedent('''

    def play(w):
        w.type(os.environ['HATIRLA_TEST_QUERY'])
        w.key('<Return>')
        w.idle(lambda: not w.alive, limit=60)
        seen = {'rows': w.widget(w.Listbox).items,
                'labels': [x.options.get('text') for x in w.made if isinstance(x, w.Label)]}
        w.key('<Return>')
        w.idle(lambda: not w.alive, limit=60)
        with open(os.environ['HATIRLA_TEST_REPORT'], 'w', encoding='utf-8') as handle:
            json.dump(seen, handle, ensure_ascii=False)

    def fake_clipboard(text):
        with open(os.environ['HATIRLA_TEST_CLIPBOARD'], 'w', encoding='utf-8') as handle:
            handle.write(text)
        return 'test'

    if 'beyin_v3_yakala' in sys.modules:
        sys.modules['beyin_v3_yakala']._style_mac = lambda **_options: None
    if not os.environ.get('HATIRLA_TEST_REAL_CLIPBOARD'):
        sys.modules['beyin_v3_hatirla'].set_clipboard = fake_clipboard
    sys.modules['tkinter'] = Scripted(play).module
''')

def read_clipboard():
    if os.name == 'nt':
        return windows_clipboard_read()[0].replace('\r\n', '\n')
    done = subprocess.run(['pbpaste'], capture_output=True, env=dict(os.environ, LANG='en_US.UTF-8', LC_ALL='en_US.UTF-8'),
                          timeout=30)
    return done.stdout.decode('utf-8')

class InstalledEntryTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.root, self.vault, self.state, self.stub = root, root / 'Örnek Beyin', root / 'state', root / 'stub'
        self.vault.mkdir()
        (self.stub / 'tkinter').mkdir(parents=True)
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(root / 'home'), APPDATA=str(root / 'appdata'))
        installed = install_here(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def entry(self, *args, **extra):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args], capture_output=True, text=True,
                              encoding='utf-8', cwd=self.root, timeout=120, env=dict(self.env, **extra))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    def recall(self, query):
        (self.stub / 'tkinter/__init__.py').write_text(FAKE_TK, encoding='utf-8')
        report, clipboard = self.root / 'report.json', self.root / 'clipboard.txt'
        if REAL_CLIPBOARD and os.name == 'nt':
            self.addCleanup(pano.set_clipboard, {})
        self.entry('yakala', '--json', 'hatirla', PYTHONPATH=str(self.stub),
                   HATIRLA_TEST_QUERY=query,
                   HATIRLA_TEST_REPORT=str(report), HATIRLA_TEST_CLIPBOARD=str(clipboard),
                   **({'HATIRLA_TEST_REAL_CLIPBOARD': '1'} if REAL_CLIPBOARD else {}))
        seen = json.loads(report.read_text(encoding='utf-8'))
        pasted = read_clipboard() if REAL_CLIPBOARD else clipboard.read_text(encoding='utf-8')
        self.assertIn(pasted, seen['labels'])  # exactly the passage that was shown
        self.assertEqual([e['eylem'] for e in log_lines(self.state)], ['panoya_kopyalandi'])
        return seen, pasted

    def test_a_synced_decision_is_found_selected_copied_and_logged(self):
        path, meta, body = DECISION_NOTE
        note(self.vault / path, {'kind': 'note', 'visibility': 'internal', **meta}, body)
        sync_done = beyin_here(self.vault, self.env, 'sync')
        self.assertEqual(sync_done.returncode, 0, sync_done.stderr)
        seen, pasted = self.recall(QUERY)
        self.assertTrue(seen['rows'][0].startswith('  Festival yaka kartı'))
        self.assertIn('Kaynak: Festival yaka kartı · 300-Projects/Festival/Kararlar.md', seen['labels'])
        self.assertIn('Soyadı kayıt masasında kalacak.', pasted)
        self.assertEqual([e['kayit'] for e in log_lines(self.state)], ['festival-karar'])

    def test_yakala_then_hatirla_without_any_sync(self):
        added = as_text(beyin_here(self.vault, self.env, 'yakala', '--json', 'ekle', '--metin',
                                   'Bahçe kapısı kodu değil, teslim saati: cuma 17:00.', '--neden', 'teslim kararı'))
        self.assertEqual(added.returncode, 0, added.stderr)
        database = self.state / 'memory.sqlite3'
        self.assertFalse(database.exists() and b'teslim' in database.read_bytes())
        seen, pasted = self.recall('teslim saati')
        self.assertTrue(seen['rows'][0].startswith('  özel · '), seen['rows'])
        self.assertIn('teslim saati: cuma 17:00', pasted)

    def test_without_tkinter_the_entry_says_so_and_writes_nothing(self):
        (self.stub / 'tkinter/__init__.py').write_text('raise ImportError("no tk here")\n', encoding='utf-8')
        before = tree(self.vault, self.state)
        answer = json.loads(self.entry('yakala', '--json', 'hatirla', PYTHONPATH=str(self.stub)).stdout)
        self.assertEqual(answer['status'], 'kullanilamaz')
        self.assertIn('tkinter', answer['neden'])
        self.assertEqual(tree(self.vault, self.state), before)


class LogTest(unittest.TestCase):
    RESULT = {'id': 'festival-karar', 'surum': 'h' * 64}

    def setUp(self):
        self.state = Path(self.enterContext(ScratchDirectory())).resolve() / 'state'
        self.state.mkdir()
        self.path = hatirla.log_path(self.state)

    def release(self, result=RESULT):
        hatirla.settle(self.state, hatirla.reserve(self.state, result), hatirla.COPIED)

    def lines(self):
        return log_lines(self.state)

    def test_an_id_with_a_unicode_line_separator_keeps_one_line(self):
        self.release(dict(self.RESULT, id='kart\u2028iki'))
        self.assertEqual([(e['kayit'], e['eylem']) for e in self.lines()], [('kart\u2028iki', 'panoya_kopyalandi')])

    def test_the_first_copy_makes_its_folder_entry_durable(self):
        flushed, real = [], hatirla._fsync_directory
        with patch.object(hatirla, '_fsync_directory', lambda folder: flushed.append(folder) or real(folder)):
            hatirla.reserve(self.state, self.RESULT)
        self.assertEqual(flushed[0], self.state)
        self.assertIn(self.path.parent, flushed)

    def test_copy_waits_for_a_slow_log_writer(self):
        slow, clock = contextlib.ExitStack(), [0.0]
        slow.enter_context(hatirla._locked(self.path))
        self.addCleanup(slow.close)

        def sleep(seconds):
            clock[0] += seconds
            if clock[0] >= 6:
                slow.close()
        with patch.object(hatirla, 'time', types.SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)):
            self.release()
        self.assertGreaterEqual(clock[0], 6)
        self.assertEqual([entry['eylem'] for entry in self.lines()], ['panoya_kopyalandi'])

    def test_two_windows_keep_each_others_lines(self):
        errors = []

        def many():
            try:
                for _ in range(15):
                    self.release()
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)
        threads = [threading.Thread(target=many) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        entries = self.lines()
        self.assertEqual((len(entries), {e['eylem'] for e in entries}), (45, {'panoya_kopyalandi'}))
        self.assertEqual(len({e['islem'] for e in entries}), 45)

    def test_log_retention_on_the_next_copy(self):
        self.path.parent.mkdir()
        now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        old = {'zaman': (now - timedelta(days=hatirla.LOG_DAYS + 1)).isoformat(), 'eylem': 'panoya_kopyalandi'}
        fresh = [json.dumps({'zaman': (now - timedelta(minutes=i)).isoformat(), 'eylem': 'panoya_kopyalandi', 'n': i})
                 for i in range(hatirla.LOG_KEEP + 30, 0, -1)]
        self.path.write_text('\n'.join([json.dumps(old)] + fresh) + '\n', encoding='utf-8')
        hatirla.reserve(self.state, self.RESULT, now=now)
        lines = self.path.read_text(encoding='utf-8').splitlines()
        self.assertEqual(json.loads(lines[-1])['kayit'], 'festival-karar')
        self.assertEqual(json.loads(lines[0])['n'], hatirla.LOG_KEEP - 1)
        self.assertNotIn(json.dumps(old), lines)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [self.path.name, self.path.name + '.lock'])

    def test_a_live_reservation_outlasts_later_copies_and_settles_only_itself(self):
        waiting = hatirla.reserve(self.state, self.RESULT)
        with patch.object(hatirla, 'LOG_KEEP', 20):
            for _ in range(30):
                self.release()
        self.assertIn(waiting, [e['islem'] for e in self.lines()])
        hatirla.settle(self.state, waiting, hatirla.COPIED)
        self.assertEqual(next(e for e in self.lines() if e['islem'] == waiting)['eylem'], 'panoya_kopyalandi')
        self.assertLessEqual(len(self.lines()), 21)
        for operation in ('bilinmeyen', waiting):
            with self.assertRaises(OSError):
                hatirla.settle(self.state, operation, hatirla.COPIED)

    def test_a_first_line_after_a_utf8_bom_is_settled_and_expires(self):
        now = datetime(2026, 12, 25, 10, tzinfo=timezone.utc)
        self.path.parent.mkdir()

        def write(when, action):
            entry = {'zaman': when.isoformat(), 'eylem': action, 'kayit': 'rec-1', 'surum': 'abc', 'islem': 'op1'}
            self.path.write_bytes(('\ufeff' + json.dumps(entry) + '\n').encode('utf-8'))
        write(now, hatirla.RESERVED)
        hatirla.settle(self.state, 'op1', hatirla.COPIED)
        self.assertEqual([entry['eylem'] for entry in self.lines()], [hatirla.COPIED])
        write(now - timedelta(days=hatirla.LOG_DAYS + 5), hatirla.COPIED)
        hatirla.reserve(self.state, {'id': 'rec-new', 'surum': 'newhash'}, now=now)
        self.assertEqual([entry['kayit'] for entry in self.lines()], ['rec-new'])


class MacClipboardArgvTest(IndexedVault):
    MARK = 'KASAPRIVATEMARKER7781'
    NOTES = (('notes/banka.md', {'title': 'Banka notu', 'visibility': 'private'},
              f'# Banka notu\n\nKasa ipucu {MARK} ve -yedek anahtar- şurada: "çekmece".'),)

    def on_mac(self, action, returncode=0):
        calls = []
        with clipboard_of('darwin', {'PATH': '/usr/bin'}, calls, returncode=returncode):
            action()
        call, = calls
        self.assertEqual(call[0][0], '/usr/bin/osascript')
        return call

    def mac_copy(self, returncode=0):
        result, calls = self.found('banka kasa')[0], []
        self.assertTrue(result['ozel'])
        self.assertIn(self.MARK, result['alinti'])
        def clipboard(text):
            with clipboard_of('darwin', {'PATH': '/usr/bin'}, calls, returncode=returncode):
                return hatirla.set_clipboard(text)
        return result, hatirla.copy(self.vault, self.state, result, clipboard=clipboard), calls

    def test_kopyala_keeps_a_private_passage_off_the_osascript_command_line(self):
        result, done, ((argv, options, seen),) = self.mac_copy()
        self.assertEqual((done['yontem'], argv[0]), ('osascript', '/usr/bin/osascript'))
        self.assertFalse([part for part in argv if self.MARK in part], argv)
        self.assertNotIn('input', options)
        self.assertEqual({options[name] for name in ('stdin', 'stdout', 'stderr')}, {subprocess.DEVNULL})
        self.assertFalse(any('/dev/stdin' in part for part in argv), argv)
        self.assertEqual(seen.get('bytes'), result['alinti'].encode('utf-8'), argv)
        self.assertEqual(argv[-2], '--')
        self.assertTrue(any('item 1 of argv' in part and 'utf8' in part and 'read' in part for part in argv), argv)
        self.assertIn('set the clipboard to copied', argv)
        self.assertTrue(any('length of' in part and 'error' in part for part in argv), argv)
        if os.name != 'nt':
            self.assertEqual((seen['file_mode'], seen['folder_mode']), (0o600, 0o700))
        self.assertFalse(seen['path'].exists() or seen['path'].parent.exists())
        self.assertEqual([entry['eylem'] for entry in self.lines()], [hatirla.COPIED])

    def test_a_refused_copy_is_reported_and_logged_as_failed(self):
        with self.assertRaises(OSError) as raised:
            self.mac_copy(returncode=1)
        self.assertIn('osascript', str(raised.exception))
        self.assertEqual([entry['eylem'] for entry in self.lines()], [hatirla.FAILED])

    def test_text_shapes_reach_the_file_unchanged(self):
        for text in ('Iğdır şöyle: İı ğĞ üÜ şŞ öÖ çÇ', 'emoji 🙂‍↔️ 👩🏽‍💻', '-n leading dash', '--',
                     'tek\nsatır\r\nsonu\n'):
            argv, _options, seen = self.on_mac(lambda: hatirla.set_clipboard(text))
            self.assertEqual(seen.get('bytes'), text.encode('utf-8'), text)
            self.assertEqual(argv[:-1], [hatirla.OSASCRIPT] + hatirla._MAC_COPY)

    def test_a_nul_is_dropped_and_empty_text_needs_no_file(self):
        self.assertEqual(self.on_mac(lambda: hatirla.set_clipboard('a\0b'))[2]['bytes'], b'ab')
        for empty in ('', '\0'):
            argv, options, seen = self.on_mac(lambda: hatirla.set_clipboard(empty))
            self.assertEqual(seen, {})
            self.assertNotIn('input', options)
            self.assertIn('set the clipboard to ""', argv)

    def test_the_dialog_runs_osascript_by_absolute_path(self):
        self.on_mac(lambda: hatirla.tell('Hatirla burada acilamiyor.'))


class ChangedResultTest(WindowCase):
    def copy(self, vault, state, result):
        if result['id'] == 'eski':
            raise hatirla.Changed()
        return super().copy(vault, state, result)

    def test_enter_after_changed_warning_can_search_again_without_editing(self):
        def script(w):
            self.finish(w)
            self.answers['karar'] = ['eski']
            self.ask(w, 'karar')
            self.finish(w)
            self.answers['karar'] = ['yeni']
            w.key('<Return>')
            self.assertIn('yeniden ara', self.status(w))
            w.key('<Return>')
            self.assertEqual(len(self.pending), 1)
            self.finish(w)
            self.assertEqual(self.asked, ['karar', 'karar'])
            self.assertEqual(self.copied, [])
            w.key('<Return>')
            self.assertEqual(self.copied, ['yeni'])
        self.run_window(script)


class InFlightQueryTest(WindowCase):
    def change_query(self, w):
        self.finish(w)
        self.ask(w, 'alpha')
        self.finish(w)
        self.assertEqual((self.listing.items, self.listing.chosen), ([hatirla.row_text(self.result('alpha'))], (0,)))
        self.ask(w, 'beta')

    def test_double_enter_while_new_query_is_searching_never_copies_previous_results(self):
        def script(w):
            self.change_query(w)
            w.key('<Return>')
            self.assertEqual((self.copied, self.listing.items), ([], []))
            self.assertEqual(self.status(w), 'Aranıyor…')
            self.assertEqual(len(self.pending), 1)
            self.finish(w)
            self.assertEqual(self.listing.items, [hatirla.row_text(self.result('beta'))])
            w.key('<Return>')
            self.assertEqual(self.copied, ['beta'])
        self.run_window(script)

    def test_copy_button_while_new_query_is_searching_never_copies_previous_results(self):
        def script(w):
            self.change_query(w)
            w.label('Kopyala').handlers['<Button-1>'](None)
            self.listing.handlers['<Double-Button-1>'](None)
            self.assertEqual(self.copied, [])
            self.ask(w, '')
            self.finish(w)
            self.assertEqual(self.listing.items, [])
        self.run_window(script)

    def test_refresh_search_keeps_current_results_visible_until_answer_arrives(self):
        def script(w):
            self.ask(w, 'alpha')
            for _ in range(3):
                self.finish(w)
                self.assertEqual((self.listing.items, self.listing.chosen),
                                 ([hatirla.row_text(self.result('alpha'))], (0,)))
            self.assertEqual(self.asked, ['alpha', 'alpha'])
        self.run_window(script)


class ReplaceTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(ScratchDirectory())).resolve()
        self.path = hatirla.log_path(self.state)

    def test_a_windows_sharing_violation_is_retried(self):
        self.path.parent.mkdir()
        self.path.write_text('old\n', encoding='utf-8')
        calls, waits, real = [], [], hatirla._durable_replace

        def move(source, target, flags):
            self.assertEqual(flags, 0x1 | 0x8)
            calls.append(source)
            if len(calls) > 2:
                Path(source).replace(target)
            return len(calls) > 2

        kernel32 = types.SimpleNamespace(MoveFileExW=move)
        with patch.object(ctypes, 'get_last_error', return_value=32, create=True), \
                patch.object(ctypes, 'WinError', refusal, create=True), \
                patch.object(beyin_v3_files, 'os', _Windows()), \
                patch.object(beyin_v3_files.time, 'sleep', waits.append), \
                patch.object(hatirla, '_durable_replace', lambda src, dst: real(src, dst, kernel32=kernel32)):
            hatirla._change_log(self.state, lambda lines: lines + ['new'])
        self.assertEqual((len(calls), waits), (3, list(beyin_v3_files.WAITS[:2])))
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'old\nnew\n')

    @unittest.skipUnless(os.name == 'nt', 'the real MoveFileExW call')
    def test_the_real_windows_replacement(self):
        source, target = self.state / 'yeni.tmp', self.state / 'kopyalar.jsonl'
        target.write_bytes(b'eski')
        source.write_bytes(b'yeni')
        hatirla._durable_replace(source, target)
        self.assertEqual((target.read_bytes(), source.exists()), (b'yeni', False))


class BackgroundWindowTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_V3_NO_SPAWN='0')

    def capture(self, kind, platform):
        vault, state = self.root / (kind + platform), self.root / (kind + platform + '-state')
        vault.mkdir()
        if platform == 'nt':
            install = install_here(vault, state, self.env, '--version', '3.0.0', repeated=False)
            self.assertEqual(install.returncode, 0, install.stderr)
            folder = vault / '.claude/scripts'
        else:
            (vault / '.beyin-version').write_text('3.0.0', encoding='utf-8')
            folder = ROOT / 'template/.claude/scripts'
        with fresh_runtime(self.root, self.env, folder):
            import beyin_v3_hook as hook
            import beyin_v3_releases as releases
            module = hook if kind == 'hook' else releases
            flags = dict(CREATE_NEW_PROCESS_GROUP=0x200, DETACHED_PROCESS=8, CREATE_NO_WINDOW=0x08000000)
            with (patch.object(module, 'os', types.SimpleNamespace(**dict(vars(os), name=platform))),
                  patch.multiple(subprocess, create=True, **flags), patch.object(subprocess, 'Popen') as spawn,
                  contextlib.redirect_stdout(io.StringIO())):
                if kind == 'hook':
                    args = ['hook', '--vault', str(vault), '--state', str(state), '--harness', 'claude', '--metadata-only']
                    event = json.dumps(dict(hook_event_name='SessionEnd', session_id='window-test'))
                    with patch.object(sys, 'argv', args), patch.object(sys, 'stdin', io.StringIO(event)):
                        hook.main()
                else:
                    releases.session_start(vault, state)
            spawn.assert_called_once()
            self.assertIn('--worker', spawn.call_args.args[0])
            return spawn.call_args.kwargs

    def test_workers_detach_and_silence_standard_streams(self):
        for kind in ('hook', 'release'):
            with self.subTest(kind=kind):
                options = self.capture(kind, 'nt')
                self.assertEqual(options['creationflags'], 0x08000200)
                self.assertNotIn('start_new_session', options)
                self.assertTrue(options['close_fds'])
                for stream in ('stdin', 'stdout', 'stderr'):
                    self.assertEqual(options[stream], subprocess.DEVNULL)
                options = self.capture(kind, 'posix')
                self.assertTrue(options['start_new_session'])
                self.assertNotIn('creationflags', options)

    @unittest.skipUnless(os.name == 'nt', 'native Windows console API required')
    def test_windows_worker_and_descendant_have_no_visible_console(self):
        console_api = ('from ctypes import wintypes\n'
                       'ctypes.windll.kernel32.GetConsoleWindow.restype = wintypes.HWND\n'
                       'ctypes.windll.user32.IsWindowVisible.argtypes = [wintypes.HWND]\n'
                       'ctypes.windll.user32.IsWindowVisible.restype = wintypes.BOOL\n')
        probe = self.root / 'probe.py'
        probe.write_text('import ctypes, json, sys\n' + console_api +
                         'hwnd = ctypes.windll.kernel32.GetConsoleWindow()\n'
                         'visible = bool(hwnd and ctypes.windll.user32.IsWindowVisible(hwnd))\n'
                         'open(sys.argv[1], "w").write(json.dumps(visible))\n', encoding='utf-8')
        worker = self.root / 'worker.py'
        worker.write_text('import subprocess, sys, ctypes, json\n' + console_api +
                          'hwnd = ctypes.windll.kernel32.GetConsoleWindow()\n'
                          'open(sys.argv[2] + ".worker", "w").write(json.dumps(bool(hwnd and ctypes.windll.user32.IsWindowVisible(hwnd))))\n'
                          'subprocess.run([sys.executable, sys.argv[1], sys.argv[2]], check=True)\n', encoding='utf-8')
        for kind in ('hook', 'release'):
            with self.subTest(kind=kind):
                options = self.capture(kind, 'nt')
                output = self.root / (kind + '.json')
                process = subprocess.Popen([sys.executable, str(worker), str(probe), str(output)], env=self.env, **options)
                self.assertEqual(process.wait(timeout=20), 0)
                self.assertFalse(json.loads(output.read_text()))
                self.assertFalse(json.loads(Path(str(output) + '.worker').read_text()))


if __name__ == "__main__":
    unittest.main()
