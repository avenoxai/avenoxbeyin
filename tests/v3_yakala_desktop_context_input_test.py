"""Desktop context readers hand the capture only what the OS really selected.

- Linux: a file list comes only from a file manager's clipboard target, never from plain text
  shaped like `file://` lines (any web page can write plain text to the clipboard).
- macOS: the Finder selection is parsed so a line separator inside a path cannot split it into a
  different, relative path.
- capture() refuses relative file paths, so no caller depends on the process working directory.
- A lone UTF-16 surrogate (a window title on Windows) never makes the card write fail.

Offline; no clipboard tool, osascript or Win32 call runs.
"""
import contextlib
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import quote

from v3_package_helpers import isolate_user_state

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)

PLAIN_TYPES = ['TIMESTAMP', 'TARGETS', 'MULTIPLE', 'UTF8_STRING', 'COMPOUND_TEXT', 'TEXT', 'STRING',
               'text/plain;charset=utf-8', 'text/plain']


class _Cwd:
    def __init__(self, path):
        self.path, self.old = path, None

    def __enter__(self):
        self.old = os.getcwd()
        os.chdir(self.path)

    def __exit__(self, *exc):
        os.chdir(self.old)


class LinuxClipboardFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-ctx-linux-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.secret = self.root / 'environ'
        self.secret.write_text('API_KEY_CANARY=abc', encoding='utf-8')

    @staticmethod
    def linux_path(path):
        """`path` as a Linux file manager names it: POSIX separators, no drive letter.

        On Windows the drive-less path is rooted on the current drive, and context() runs from the
        temporary folder, so the reader's own existence check finds the same file on every host.
        """
        return path.as_posix()[len(path.drive):]

    def uri(self, path):
        """The file:// URI a Linux file manager writes. Path.as_uri() on Windows gives
        file:///C:/..., which no Linux desktop produces and the reader rightly does not resolve."""
        return 'file://' + quote(self.linux_path(path))

    def context(self, offers, wayland, browser=None):
        """gather_context() on Linux. `offers`: clipboard target -> bytes. -> (context, commands run)."""
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            args = command[1:]
            if '--list-types' in args or args[-2:] == ['-t', 'TARGETS']:
                body = '\n'.join(PLAIN_TYPES + [kind for kind in offers if kind not in PLAIN_TYPES])
                return subprocess.CompletedProcess(command, 0, body.encode('utf-8'), b'')
            kind = args[args.index('--type') + 1] if '--type' in args else \
                args[args.index('-t') + 1] if '-t' in args else 'text'
            kind = 'text/plain' if kind == 'text' else kind
            if kind not in offers:
                return subprocess.CompletedProcess(command, 1, b'', b'not available')
            return subprocess.CompletedProcess(command, 0, offers[kind], b'')
        env = {'WAYLAND_DISPLAY': 'wayland-0'} if wayland else {}
        with _Cwd(self.root), patch.object(yakala.sys, 'platform', 'linux'), patch.dict(yakala.os.environ, env), \
                patch.object(yakala, 'linux_browser_context', return_value=dict(browser or {})), \
                patch.object(yakala, '_which', lambda *names: '/usr/bin/' + names[0]), \
                patch.object(yakala.subprocess, 'run', run):
            if not wayland:
                yakala.os.environ.pop('WAYLAND_DISPLAY', None)
            return yakala.gather_context(), commands

    def test_plain_text_that_looks_like_a_file_list_stays_text(self):
        # What a page writes with navigator.clipboard.writeText() or a copy handler: plain text only.
        page_text = self.uri(self.secret)
        page = {'uygulama': 'Mozilla Firefox', 'url': 'https://example.com/article', 'baslik': 'Article',
                'url_yontem': 'linux-atspi-x11'}
        for wayland in (True, False):
            with self.subTest(wayland=wayland):
                context, _ = self.context({'text/plain': page_text.encode()}, wayland)
                self.assertNotIn('dosyalar', context)
                self.assertEqual(context, {'metin': page_text})
                context, _ = self.context({'text/plain': page_text.encode()}, wayland, page)
                self.assertNotIn('dosyalar', context)
                self.assertEqual(context['url'], page['url'])  # the attested page is not replaced

    def test_file_manager_list_is_read_from_its_own_target(self):
        other = self.root / 'Şifre ığ %50.pdf'
        other.write_text('x', encoding='utf-8')
        listing = '# kopyalanan\r\n' + self.uri(self.secret) + '\r\n' + self.uri(other) + '\r\n'
        for wayland in (True, False):
            for offers in ({'text/uri-list': listing.encode(), 'text/plain': listing.encode()},
                           {'x-special/gnome-copied-files': ('copy\n' + self.uri(self.secret) + '\n' +
                                                             self.uri(other)).encode(),
                            'text/plain': (self.linux_path(self.secret) + '\n' + self.linux_path(other)).encode()}):
                with self.subTest(wayland=wayland, offers=list(offers)):
                    context, _ = self.context(offers, wayland)
                    self.assertEqual(context, {'dosyalar': [self.linux_path(self.secret), self.linux_path(other)]})

    def test_folder_or_missing_file_list_is_not_text(self):
        listing = (self.uri(self.root) + '\n' + self.uri(self.root / 'yok.txt')).encode()
        context, _ = self.context({'text/uri-list': listing, 'text/plain': listing}, wayland=False)
        self.assertEqual(context, {})

    def test_list_split_only_on_line_ends(self):
        # A URI is percent-encoded; a raw Unicode line separator inside one makes the list not a file list.
        # Split on U+2028 (str.splitlines), the tail would be a URI of its own naming the secret file.
        broken = (self.uri(self.root / 'a') + ' ' + self.uri(self.secret)).encode()
        context, _ = self.context({'text/uri-list': broken, 'text/plain': b'x'}, wayland=True)
        self.assertNotIn('dosyalar', context)


@unittest.skipUnless(os.name == 'posix', 'Finder paths are POSIX paths')
class FinderSelectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-ctx-finder-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.private = self.root / 'Users/victim/Documents/private.txt'
        self.private.parent.mkdir(parents=True)
        self.private.write_text('not selected', encoding='utf-8')
        self.front = {'bundle': 'com.apple.finder', 'uygulama': 'Finder', 'pid': 1}

    def finder(self, *selected, output=None):
        """mac_context() for a Finder selection; the stub prints what the Finder script prints."""
        if output is None:
            output = str(len(selected)) + ''.join('\n' + item for item in selected) + '\n'
        with _Cwd(self.root), patch.object(yakala, '_osascript', return_value=output):
            return yakala.mac_context(front=dict(self.front))

    def test_line_separator_in_a_selected_path_is_not_a_record_break(self):
        for separator in (' ', ' ', '\r', '\x85', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e'):
            with self.subTest(separator=ascii(separator)):
                folder = self.root / ('Rapor' + separator + 'Users') / 'victim' / 'Documents'
                folder.mkdir(parents=True, exist_ok=True)
                decoy = folder / 'private.txt'
                decoy.write_text('selected', encoding='utf-8')
                self.assertEqual(self.finder(str(decoy)).get('dosyalar'), [str(decoy)])

    def test_linefeed_in_a_selected_path_drops_the_selection(self):
        folder = self.root / 'Rapor\n' / self.private.parent.relative_to('/')
        folder.mkdir(parents=True)
        decoy = folder / 'private.txt'
        decoy.write_text('selected', encoding='utf-8')
        self.assertTrue(Path(str(decoy).split('\n', 1)[1]).is_file())  # the tail names a real file
        self.assertNotIn('dosyalar', self.finder(str(decoy)))

    def test_malformed_output_drops_the_selection(self):
        good = self.root / 'a.txt'
        good.write_text('x', encoding='utf-8')
        for output in ('', str(good) + '\n', '2\n' + str(good) + '\n', 'x\n' + str(good) + '\n',
                       '1\nUsers/victim/Documents/private.txt\n', '٣\n' + str(good) + '\n'):
            with self.subTest(output=output):
                self.assertNotIn('dosyalar', self.finder(output=output))
        with _Cwd(self.root), patch.object(yakala, '_osascript', return_value=None):
            self.assertNotIn('dosyalar', yakala.mac_context(front=dict(self.front)))

    def test_selection_keeps_files_and_skips_folders(self):
        first, second = self.root / 'a b.txt', self.root / 'Şifre ığ.pdf'
        for item in (first, second):
            item.write_text('x', encoding='utf-8')
        self.assertEqual(self.finder(str(first), str(self.root) + '/', str(second)).get('dosyalar'),
                         [str(first), str(second)])
        self.assertNotIn('dosyalar', self.finder())


class CaptureFilePathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-ctx-capture-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        (self.root / 'rel.txt').write_text('relative', encoding='utf-8')

    def test_relative_file_path_is_refused(self):
        with _Cwd(self.root):
            with self.assertRaises(ValueError):
                yakala.capture(self.vault, files=['rel.txt'], state=self.state)
        self.assertEqual(yakala.cards(self.vault, self.state), [])
        self.assertEqual(list(self.vault.rglob('rel.txt')), [])

    def test_cli_still_takes_a_path_relative_to_where_it_runs(self):
        out = io.StringIO()
        with _Cwd(self.root), contextlib.redirect_stdout(out):
            code = yakala.main(['--json', 'ekle', 'rel.txt'], vault=self.vault, state=self.state)
        self.assertIn(code, (0, None))
        result = json.loads(out.getvalue())
        self.assertEqual(result['status'], 'yakalandi')
        stored = [p for p in self.vault.rglob('rel.txt')]
        self.assertEqual([p.read_text(encoding='utf-8') for p in stored], ['relative'])


class LoneSurrogateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='yakala-ctx-surrogate-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()

    def test_capture_writes_a_card_for_a_title_with_a_lone_surrogate(self):
        result = yakala.capture(self.vault, url='https://example.com/haber', why='okunacak \udc80',
                                app='chrome\ud800', title='Haber \ud83d basligi 😀', state=self.state)
        self.assertEqual(result['status'], 'yakalandi')
        text = (self.vault / result['path']).read_text(encoding='utf-8')
        self.assertIn('Haber � basligi \U0001F600', text)
        self.assertIn('okunacak �', text)
        self.assertEqual(list(self.vault.rglob('.yakala-*')), [])
        again = yakala.capture(self.vault, text='Secim \udfff', title='T \udbff', state=self.state)
        self.assertEqual(again['status'], 'yakalandi')
        self.assertIn('Secim �', (self.vault / again['path']).read_text(encoding='utf-8'))

    def test_windows_context_cleans_the_window_title(self):
        title = 'Haber \ud83d basligi - Google Chrome'
        user32, kernel32 = MagicMock(), MagicMock()
        user32.GetForegroundWindow.return_value = 1234
        user32.GetWindowTextLengthW.return_value = len(title) + 4
        user32.GetPhysicalCursorPos.return_value = 0
        kernel32.OpenProcess.return_value = 0

        def text(window, buffer, size):
            buffer.value = title
            return len(title)
        user32.GetWindowTextW.side_effect = text
        try:
            probe = ctypes.create_unicode_buffer(8)
            probe.value = '\ud83d'
        except (TypeError, ValueError):
            self.skipTest('this ctypes cannot hold a lone surrogate')
        with patch.object(ctypes, 'windll', MagicMock(user32=user32, kernel32=kernel32), create=True), \
                patch.object(yakala, '_clipboard_sequence', return_value=None):
            context = yakala.windows_context(read_url=False)
        self.assertEqual(context.get('pencere'), 'Haber � basligi - Google Chrome')
        json.dumps(context, ensure_ascii=False).encode('utf-8')


if __name__ == '__main__':
    unittest.main()
