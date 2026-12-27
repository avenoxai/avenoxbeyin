"""Yakala on each desktop: clipboard, hotkey, listener, desktop entry, dialogs and the Windows command line.

Every external tool is a stand-in and nothing reaches the network. The macOS and Linux branches run on any
system; one test per system starts the installed entry for real.
"""
import ast
from contextlib import ExitStack, contextmanager
import ctypes
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

from v3_package_helpers import ScratchDirectory, inherited_env, isolate_user_state, run_installer
from v3_yakala_defuddle_consent_test import approved_test_state

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
INBOX = '📥 000-Inbox/Yakala'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)  # card locks stay out of the real user state root


def public_dns_fixture(test):
    patcher = patch.object(socket, 'getaddrinfo', return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))])
    patcher.start()
    test.addCleanup(patcher.stop)


def desktop_exec_argv(text):
    """Arguments of the Exec line, read by the letter of the Desktop Entry spec (written apart from the module).

    Three layers: the string escapes of a key file, the double-quote rules of Exec, then field codes.
    A sequence the spec does not allow fails here instead of being guessed at.
    """
    line = next(item for item in text.split('\n') if item.startswith('Exec='))[5:]
    value, index = '', 0
    while index < len(line):
        if line[index] == '\\':
            value += {'s': ' ', 'n': '\n', 't': '\t', 'r': '\r', '\\': '\\'}[line[index + 1]]
            index += 2
        else:
            value += line[index]
            index += 1
    args, current, quoted, open_arg, index = [], '', False, False, 0
    while index < len(value):
        char = value[index]
        if quoted:
            if char == '\\':
                assert value[index + 1] in '"`$\\', 'only " ` $ and \\ may follow a backslash: ' + value
                current += value[index + 1]
                index += 1
            elif char == '"':
                quoted = False
            else:
                assert char not in '`$', 'unescaped ' + char + ' inside quotes: ' + value
                current += char
        elif char == '"':
            assert not open_arg, 'an argument is quoted in whole: ' + value
            quoted = open_arg = True
        elif char == ' ':
            if open_arg:
                args.append(current)
            current, open_arg = '', False
        else:
            assert not re.match(r'[\s"\'\\><~|&;$*?#()`]', char), 'reserved character outside quotes: ' + value
            current += char
            open_arg = True
        index += 1
    assert not quoted, 'unterminated quote: ' + value
    if open_arg:
        args.append(current)
    for arg in args:
        assert '%' not in arg.replace('%%', ''), 'a lone % is a field code: ' + arg
    return [arg.replace('%%', '%') for arg in args]


class DesktopCase(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-yakala-desktop-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.vault.mkdir()


class ClipboardTest(DesktopCase):
    class _Tk:
        """Stands in for the Tk root: the X11 path that must still run when wl-paste gives nothing."""
        def clipboard_get(self):
            return 'tk panosu: Şifre'

    @contextmanager
    def wayland(self, run):
        with patch.dict('os.environ', {'WAYLAND_DISPLAY': 'wayland-1'}), \
                patch.object(yakala, '_which', return_value='/usr/bin/wl-paste'), \
                patch.object(yakala.subprocess, 'run', run):
            yield

    def test_clipboard_falls_back_to_tk_when_wl_paste_gives_nothing(self):
        def exits(code, out=b'', err=b''):
            return Mock(return_value=subprocess.CompletedProcess([], code, out, err))
        failures = {'nothing copied': exits(1, err=b'Nothing is copied\n'),
                    'image only': exits(1, err=b'Clipboard content is not available as requested type "text"\n'),
                    'empty text': exits(0),
                    'stuck owner': Mock(side_effect=subprocess.TimeoutExpired(['wl-paste'], 2)),
                    'cannot start': Mock(side_effect=PermissionError(13, 'denied'))}
        for name, run in failures.items():
            with self.subTest(name), self.wayland(run):
                self.assertEqual(yakala._clipboard(self._Tk()), 'tk panosu: Şifre')
                blind = Mock(clipboard_get=Mock(side_effect=RuntimeError('XWayland cannot see the clipboard')))
                self.assertEqual(yakala._clipboard(blind), '')

    def test_clipboard_runs_wl_paste_only_on_wayland(self):
        with patch.dict('os.environ'), patch.object(yakala.subprocess, 'run') as run:
            os.environ.pop('WAYLAND_DISPLAY', None)
            installed = {'wl-paste': '/usr/bin/wl-paste'}  # present, but this is not a Wayland session
            with patch.object(yakala, '_which', side_effect=installed.get) as which:
                self.assertEqual(yakala._clipboard(self._Tk()), 'tk panosu: Şifre')
            # macOS, Windows and X11 never look for wl-paste. Linux X11 may look for xclip, to see a
            # password manager's marker; without it Tk lists the targets and no tool is run.
            self.assertLessEqual({found.args[0] for found in which.call_args_list}, {'xclip'})
            os.environ['WAYLAND_DISPLAY'] = 'wayland-1'
            with patch.object(yakala, '_which', return_value=None):  # wl-clipboard is not installed
                self.assertIsNone(yakala._wl_paste())
                self.assertEqual(yakala._clipboard(self._Tk()), 'tk panosu: Şifre')
        run.assert_not_called()

    def test_clipboard_wl_paste_call_and_decoding(self):
        seen = []
        out = {}

        def run(command, **kwargs):
            seen.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, out['bytes'], b'')
        with self.wayland(run):
            out['bytes'] = 'Müşteri Şifre Arşiv ığ İI\nikinci satır'.encode('utf-8')
            self.assertEqual(yakala._clipboard(self._Tk()), 'Müşteri Şifre Arşiv ığ İI\nikinci satır')
            out['bytes'] = b'caf\xe9 \xff\xfe son'  # Latin-1 text and stray bytes: replaced, never an exception
            self.assertEqual(yakala._clipboard(self._Tk()), 'caf\ufffd \ufffd\ufffd son')
            out['bytes'] = 'ş'.encode('utf-8') * yakala.CLIP_LIMIT  # twice the cap, cut in the middle of a letter
            with patch.object(yakala, 'CLIP_LIMIT', yakala.CLIP_LIMIT + 1):
                capped = yakala._wl_paste()
            self.assertEqual(capped, 'ş' * (yakala.CLIP_LIMIT // 2) + yakala.CLIP_CUT)
            out['bytes'] = b'a' * yakala.CLIP_LIMIT  # exactly at the cap: untouched
            self.assertEqual(yakala._wl_paste(), 'a' * yakala.CLIP_LIMIT)
        # Linux first asks which types are offered, to see a password manager's marker; the text is
        # always read with the same command, and every call is bounded and takes bytes.
        listing = ['/usr/bin/wl-paste', '--list-types']
        self.assertEqual([command for command, _ in seen if command != listing],
                         [['/usr/bin/wl-paste', '--no-newline', '--type', 'text']] * 4)
        for command, kwargs in seen:
            self.assertEqual(kwargs.get('timeout'), yakala.CLIP_TIMEOUT)
            self.assertFalse(kwargs.get('shell'))
            self.assertFalse(kwargs.get('text') or kwargs.get('encoding') or kwargs.get('universal_newlines'))

    @unittest.skipUnless(os.name == 'posix', 'the stand-in wl-paste is a shell script')
    def test_clipboard_with_a_real_wl_paste_process(self):
        tool = self.root / 'bin/wl-paste'
        tool.parent.mkdir()
        tool.write_text('#!/bin/sh\ncase "$FAKE_WL" in\n'
                        '  args) printf "%s|" "$@" ;;\n'
                        "  latin) printf 'caf\\351 \\377' ;;\n"
                        '  empty) echo "Nothing is copied" >&2; exit 1 ;;\n'
                        '  stuck) sleep 5 & wait ;;\n'  # like wl-paste: a child (cat) holds the pipe
                        "  *) printf 'https://ornek.com/%%C5%%9F?a=1&b=2' ;;\nesac\n", encoding='utf-8', newline='\n')
        tool.chmod(0o755)

        def read(mode, timeout=60):
            path = str(tool.parent) + os.pathsep + os.environ.get('PATH', '')
            with patch.dict('os.environ', {'PATH': path, 'WAYLAND_DISPLAY': 'wayland-1', 'FAKE_WL': mode}), \
                    patch.object(yakala, 'CLIP_TIMEOUT', timeout):
                return yakala._clipboard(self._Tk())
        self.assertEqual(read('text'), 'https://ornek.com/%C5%9F?a=1&b=2')
        self.assertEqual(read('args'), '--no-newline|--type|text|')
        self.assertEqual(read('latin'), 'caf\ufffd \ufffd')
        self.assertEqual(read('empty'), 'tk panosu: Şifre')
        self.assertEqual(read('stuck', timeout=0.5), 'tk panosu: Şifre')

    def test_wayland_clipboard_warning_is_not_a_false_capture_failure(self):
        for display, helper, warns in (('wayland-0', '/usr/bin/wl-paste', False), ('wayland-0', None, True),
                                       ('', None, False)):  # Tk still reads the X11 clipboard
            with self.subTest(display=display, helper=helper), patch.object(yakala.sys, 'platform', 'linux'), \
                    patch.dict(os.environ, {'WAYLAND_DISPLAY': display}), \
                    patch.object(yakala, '_which', return_value=helper):
                self.assertEqual('wl-paste' in (yakala._clipboard_warning() or ''), warns)

    def _linux_context(self, clip, code=0, wayland=True, missing=(), targets=None):
        """gather_context() on Linux; `clip` is what the clipboard helper prints. -> (context, commands run).

        `targets`: what the helper lists as offered clipboard targets (by default the same `clip`).
        """
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            out = targets if targets is not None and ('--list-types' in command or command[-1] == 'TARGETS') else clip
            return subprocess.CompletedProcess(command, code, out if isinstance(out, bytes) else out.encode('utf-8'), b'')
        with patch.object(yakala.sys, 'platform', 'linux'), patch.dict(yakala.os.environ, {'WAYLAND_DISPLAY': 'wayland-0'}), \
                patch.object(yakala, 'linux_browser_context', return_value={}), \
                patch.object(yakala, '_which', lambda *names: next(('/usr/bin/' + n for n in names if n not in missing), None)), \
                patch.object(yakala.subprocess, 'run', run):
            if not wayland:
                del yakala.os.environ['WAYLAND_DISPLAY']
            return yakala.gather_context(), commands


    def test_linux_context_classifies_like_the_window(self):
        # A link with more lines is text, as in the window on macOS and Windows; the second line is not dropped.
        for clip, kind in (('https://ornek.com/a\n', 'url'), (' https://ornek.com/a?x=1&y=2#z \n', 'url'),
                           ('http://x', 'url'),
                           ('https://ornek.com/a\nikinci', 'metin'), ('https://a.com\nhttps://b.com', 'metin'),
                           ('https://ornek.com/a b', 'metin'), ('bak: https://ornek.com', 'metin'),
                           ('ftp://x/y', 'metin'),
                           ('Şifre: İstanbul ığ', 'metin'), ('  \n', None)):
            with self.subTest(clip=clip):
                self.assertEqual(self._linux_context(clip)[0], {kind: clip.strip()} if kind else {})

    def test_linux_context_reads_through_one_helper(self):
        # The offered targets are listed first (a file list is only read from its own target), then the text.
        text = ['-o', '-selection', 'clipboard']
        wayland = [['/usr/bin/wl-paste', '--list-types'], ['/usr/bin/wl-paste', '--no-newline', '--type', 'text']]
        x11 = [['/usr/bin/xclip'] + text + ['-t', 'TARGETS'], ['/usr/bin/xclip'] + text]
        self.assertEqual(self._linux_context('duz')[1], wayland)
        # Only an image copied: wl-paste --type text exits 1. Nothing is taken; image bytes never become a note.
        self.assertEqual(self._linux_context(b'\x89PNG\r\n\x1a\n\x00\x00', code=1)[0], {})
        self.assertEqual(self._linux_context('duz', wayland=False)[1], x11)
        self.assertEqual(self._linux_context('duz', missing=('wl-paste',))[1], x11)
        self.assertEqual(self._linux_context('duz', wayland=False, missing=('xclip',))[1], [['/usr/bin/xsel', '-ob']])
        self.assertEqual(self._linux_context('duz', wayland=False, missing=('xclip', 'xsel')), ({}, []))
        self.assertEqual(self._linux_context(b'caf\xe9 \xff')[0], {'metin': 'caf\ufffd \ufffd'})
        capped = self._linux_context(b'a' * (yakala.CLIP_LIMIT + 10))[0]['metin']
        self.assertEqual(capped, 'a' * yakala.CLIP_LIMIT + yakala.CLIP_CUT)

    def test_file_uri_paths(self):
        path = yakala._file_uri_path
        self.assertEqual(path('file:///home/a/not.txt'), '/home/a/not.txt')
        self.assertEqual(path('file:///home/a/a%20b/%C5%9Eifre%20%C4%B1%C4%9F%20%C4%B0.pdf'), '/home/a/a b/Şifre ığ İ.pdf')
        self.assertEqual(path('file:///tmp/%2550%23x%3Fy'), '/tmp/%50#x?y')  # decoded once, not twice
        self.assertEqual(path('file://localhost/tmp/x'), '/tmp/x')
        self.assertEqual(path('file:///tmp/a#b?c'), '/tmp/a#b?c')
        for other in ('file://baska-makine/etc/hosts', 'file:/tmp/x', 'file://', 'https://ornek.com/x', '/tmp/x',
                      'bak file:///tmp/x', ''):
            self.assertIsNone(path(other), other)

    @unittest.skipUnless(os.name == 'posix', 'a Linux file manager copies POSIX paths')
    def test_linux_context_copied_files(self):
        def context(clip):  # a file manager offers its copy as a text/uri-list target
            return self._linux_context(clip, targets='text/plain\nUTF8_STRING\ntext/uri-list')[0]
        folder = self.root.resolve()
        first, second = folder / 'a b.txt', folder / 'Şifre ığ %50.pdf'
        for item in (first, second):
            item.write_text('x', encoding='utf-8')
        gone = (folder / 'yok.txt').as_uri()
        self.assertEqual(context(first.as_uri() + '\n'), {'dosyalar': [str(first)]})
        # A text/uri-list as file managers write it: CRLF lines, a comment, one file that no longer exists.
        listing = '# kopyalanan dosyalar\r\n' + '\r\n'.join((first.as_uri(), gone, second.as_uri())) + '\r\n'
        self.assertEqual(context(listing), {'dosyalar': [str(first), str(second)]})
        self.assertEqual(context(gone), {})
        self.assertEqual(context(folder.as_uri()), {})  # a folder is not a file to copy into the vault
        self.assertEqual(context('file:///tmp/a%00b'), {})
        self.assertEqual(len(context('\n'.join([first.as_uri()] * 30))['dosyalar']), 20)
        # Not a list of local files: a URI of another machine, files mixed with text, a comment alone.
        remote = 'file://baska-makine' + first.as_uri()[7:]
        self.assertEqual(context(remote), {'metin': remote})
        mixed = first.as_uri() + '\nbir not'
        self.assertEqual(context(mixed), {'metin': mixed})
        self.assertEqual(context('# yalniz yorum'), {'metin': '# yalniz yorum'})


class HotkeyTest(DesktopCase):
    def test_hotkey_specs(self):
        self.assertEqual(yakala.parse_hotkey('ctrl+alt+b'), (['ctrl', 'alt'], 'b'))
        self.assertEqual(yakala.parse_hotkey('Option+Command+K'), (['alt', 'cmd'], 'K'))
        self.assertEqual(yakala.parse_hotkey('⌘⇧space'), (['shift', 'cmd'], 'space'))
        self.assertEqual(yakala.parse_hotkey('cmd++'), (['cmd'], '+'))
        self.assertEqual(yakala.parse_hotkey('cmd+"'), (['cmd'], '"'))
        self.assertEqual(yakala.parse_hotkey('f9'), ([], 'f9'))
        for bad in ('', 'b', 'hyper+b', 'cmd+', 'cmd+pageup'):
            with self.assertRaises(ValueError):
                yakala.parse_hotkey(bad)
        self.assertEqual(yakala.windows_hotkey('ctrl+alt+b'), ('CTRL+ALT+B', 'Ctrl+Alt+B'))
        self.assertEqual(yakala.windows_hotkey('alt+shift+f2')[0], 'ALT+SHIFT+F2')
        self.assertEqual(yakala._windows_hotkey_vk('ctrl+alt+b'), (0x4003, ord('B')))
        self.assertEqual(yakala._windows_hotkey_vk('alt+shift+f2'), (0x4005, 0x71))
        self.assertEqual(yakala._windows_hotkey_vk('ctrl+alt+1'), (0x4003, ord('1')))
        for bad in ('cmd+b', 'shift+b', 'ctrl+"'):
            with self.assertRaises(ValueError):
                yakala.windows_hotkey(bad)
        for bad in ('cmd+b', 'ctrl+alt+f25', 'ctrl+alt+#'):
            with self.assertRaises(ValueError):
                yakala._windows_hotkey_vk(bad)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS key codes')
    def test_mac_hotkey_codes(self):
        self.assertEqual(yakala.mac_hotkey('ctrl+alt+b')[:2], (11, 0x1800))
        self.assertEqual(yakala.mac_hotkey('cmd+shift+space'), (49, 0x300, '⇧⌘Space'))
        self.assertEqual(yakala.mac_hotkey('alt+f5')[:2], (96, 0x800))

    def test_linux_hotkey_specs(self):
        self.assertEqual(yakala.linux_hotkey('ctrl+alt+b'), ('Ctrl+Alt+B', 201326658, '<Control><Alt>b', 'Ctrl+Alt+B'))
        self.assertEqual(yakala.linux_hotkey('ctrl+shift+f5'), ('Ctrl+Shift+F5', 0x04000000 + 0x02000000 + 0x01000034,
                                                                '<Control><Shift>F5', 'Ctrl+Shift+F5'))
        self.assertEqual(yakala.linux_hotkey('super+space'), ('Meta+Space', 0x10000020, '<Super>space', 'Super+Space'))
        for bad in ('shift+b', 'ctrl+f13', 'ctrl+"', 'ctrl+enter', 'f5'):
            with self.assertRaises(ValueError):
                yakala.linux_hotkey(bad)

    def test_the_suggested_hotkey_command_is_valid_on_every_system(self):
        shown = yakala.human({'status': 'kisayol', 'kurulu': True, 'kisayol': 'Ctrl+Alt+B'}, 'kisayol')
        suggested = shlex.split(shown.split('yakala kisayol ', 1)[1])
        self.assertEqual(len(suggested), 1)
        for accept in (yakala.linux_hotkey, yakala.windows_hotkey, yakala.mac_hotkey):
            with self.subTest(accept.__name__):
                accept(suggested[0])

    def test_bad_hotkey_writes_nothing(self):
        # The spec is parsed before any platform call, so the macOS branch rejects it on every OS.
        with patch.object(yakala.sys, 'platform', 'darwin'), self.assertRaises(ValueError):
            yakala.install(self.vault, self.state, spec='hyper+b')
        self.assertFalse((self.vault / INBOX).exists() or self.state.exists())


class LinuxShortcutTest(DesktopCase):
    def _linux_env(self, desktop, gnome_list="@as []"):
        """Patched Linux session: records every external call, answers the few the code reads.

        `self.linux_faults` maps a tool name to an exception to raise or an exit code; names in
        `self.linux_missing` are not on PATH. The stand-in `gsettings set` follows gsettings-tool.c:
        the value is GVariant text, and only a string that does not start with a quote may be bare.
        """
        home = self.root / 'home'
        calls = []
        self.linux_options, self.linux_faults, self.linux_missing, self.gnome_keys = [], {}, set(), {}
        self.kde_key_owner = "([(['beyne-at.desktop', '_launch'], [201326658])],)"

        def fake_run(command, **kwargs):
            command = [str(part) for part in command]
            calls.append(command)
            self.linux_options.append(kwargs)
            fault = self.linux_faults.get(Path(command[0]).name)
            if isinstance(fault, BaseException):
                raise fault
            out, code = '', fault or 0
            if code:
                pass
            elif command[:3] == ['gsettings', 'get', yakala.GNOME_KEYS]:
                out = self.gnome_list
            elif command[:2] == ['gsettings', 'set']:
                try:
                    value = ast.literal_eval(command[4])
                except (ValueError, SyntaxError):
                    value = None if command[3] == 'custom-keybindings' or command[4][:1] in ('"', "'") else command[4]
                if value is None:
                    code = 1
                elif command[3] == 'custom-keybindings':
                    self.gnome_list = repr(value) if value else '@as []'
                else:
                    self.gnome_keys[command[3]] = value
            elif command[-1] == 'org.kde.kglobalaccel.Component.isActive':
                out = '(true,)'
            elif command[-1] == '201326658':
                out = self.kde_key_owner
            return subprocess.CompletedProcess(command, code, out.encode(), b'')
        self.gnome_list = gnome_list
        patches = [patch.object(yakala.sys, 'platform', 'linux'), patch.object(yakala.subprocess, 'run', fake_run),
                   patch.object(yakala, '_which', lambda *names: next(('/usr/bin/' + name for name in names
                                                                       if name not in self.linux_missing), None)),
                   patch.dict(yakala.os.environ, {'HOME': str(home), 'XDG_DATA_HOME': str(home / 'data'),
                                                  'XDG_CURRENT_DESKTOP': desktop})]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return home / 'data/applications/beyne-at.desktop', calls

    def _linux_argv(self):
        """The command `kur` binds on Linux: this Python, the state copy, the window, this vault."""
        return [sys.executable, str(self.state.resolve() / 'yakala' / 'beyin_v3_yakala.py'), 'pencere',
                '--vault', str(self.vault.resolve())]

    def install(self, **options):
        return yakala.install(self.vault, self.state, **options)

    def assert_calls_are_bounded(self):
        """No call can hang the command or reach a shell."""
        self.assertTrue(all(options.get('timeout') and not options.get('shell') for options in self.linux_options))

    def test_wayland_without_wl_paste_warns_even_when_hotkey_works(self):
        self._linux_env('KDE')
        self.linux_missing.add('wl-paste')
        with patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-0'}):
            done, health = self.install(), yakala.status(self.vault, self.state)
            self.assertTrue(done['kisayol_calisiyor'] and health['dinleyici_calisiyor'])
            for result, command in ((done, 'kur'), (health, 'durum')):
                self.assertIn('wl-paste', result['pano_uyarisi'])
                self.assertIn('wl-clipboard', yakala.human(result, command))
            self.assertIn('wl-paste', yakala._empty_capture_hint(self.vault, self.state))

    def test_linux_install_kde_and_uninstall(self):
        entry, calls = self._linux_env('KDE')
        runner = Path(self._linux_argv()[1])
        runner.parent.mkdir(parents=True)
        runner.write_text('# the copy of an older release\n', encoding='utf-8')
        done = self.install(spec='ctrl+alt+b')
        self.assertEqual((done['kisayol'], done['kisayol_calisiyor']), ('Ctrl+Alt+B', True))
        # Read back through the spec instead of searching the escaped text: holds for any path, Windows ones too.
        self.assertEqual(desktop_exec_argv(entry.read_text(encoding='utf-8')), self._linux_argv())
        self.assertEqual(yakala._desktop_owner(entry), str(self.vault.resolve()))
        self.assertEqual(runner.read_bytes(), Path(yakala.__file__).read_bytes())
        write = next(c for c in calls if 'kwriteconfig' in c[0])
        for part in ('services', 'beyne-at.desktop', '_launch', 'Ctrl+Alt+B'):
            self.assertIn(part, write)
        keys = next(c for c in calls if 'org.kde.KGlobalAccel.setShortcutKeys' in c)
        self.assertEqual(keys[-2:], ['[([201326658, 0, 0, 0],)]', '6'])
        self.assertTrue(yakala.status(self.vault, self.state)['dinleyici_calisiyor'])
        self.assertIn('beyne-at.desktop', yakala.uninstall(self.vault, self.state)['kaldirilan'])
        self.assertTrue(any('--delete' in c for c in calls))
        self.assertTrue(any('org.kde.KGlobalAccel.unregister' in c for c in calls))
        self.assertFalse(entry.exists() or runner.exists())
        self.assert_calls_are_bounded()

    def test_linux_install_gnome_keeps_existing_bindings(self):
        entry, calls = self._linux_env('ubuntu:GNOME', "['/org/other/custom0/']")
        for _ in range(2):
            self.assertEqual(self.install()['kisayol'], 'Ctrl+Alt+B')
        self.assertEqual(yakala._gnome_list(), ['/org/other/custom0/', yakala.GNOME_PATH])
        self.assertEqual((self.gnome_keys['name'], self.gnome_keys['binding']), ('Beyne at', '<Control><Alt>b'))
        self.assertEqual(shlex.split(self.gnome_keys['command']), self._linux_argv())
        self.assertEqual(len([c for c in calls if c[:2] == ['gsettings', 'set'] and c[3] == 'custom-keybindings']), 1)
        yakala.uninstall(self.vault, self.state)
        self.assertEqual(yakala._gnome_list(), ['/org/other/custom0/'])
        self.assertFalse(entry.exists())

    def test_linux_gnome_first_and_only_binding(self):
        _, calls = self._linux_env('GNOME')  # "@as []": gsettings prints an empty list with its type
        self.assertIs(self.install()['kisayol_calisiyor'], True)
        self.assertEqual(self.gnome_list, repr([yakala.GNOME_PATH]))
        self.assertIs(yakala.status(self.vault, self.state)['dinleyici_calisiyor'], True)
        yakala.uninstall(self.vault, self.state)
        self.assertEqual(self.gnome_list, '@as []')
        self.assertIn(['gsettings', 'reset-recursively', yakala._gnome_schema()], calls)
        self.assertIsNone(yakala.status(self.vault, self.state)['dinleyici_calisiyor'])
        self.assert_calls_are_bounded()

    def test_linux_gnome_unreadable_list_changes_nothing(self):
        _, calls = self._linux_env('GNOME', "['/org/other/custom0/', 7]")
        done = self.install()
        self.assertIs(done['kisayol_calisiyor'], False)
        self.assertIn('pencere --vault', done['ipucu'])
        self.assertFalse([c for c in calls if c[:2] == ['gsettings', 'set']])
        self.assertEqual(self.gnome_list, "['/org/other/custom0/', 7]")

    def test_linux_gnome_command_survives_a_python_path_with_quotes(self):
        entry, _ = self._linux_env('GNOME', "['/org/other/custom0/']")
        with patch.object(yakala.sys, 'executable', "/opt/my py's/100% \"python\""):
            done, argv = self.install(), self._linux_argv()
        self.assertIs(done['kisayol_calisiyor'], True)
        self.assertEqual(shlex.split(self.gnome_keys['command']), argv)
        self.assertEqual(desktop_exec_argv(entry.read_text(encoding='utf-8')), argv)

    def test_gnome_list_parsing(self):
        cases = {'@as []': [], '[]': [], "['/a/', '/b/']": ['/a/', '/b/'], '["/it\'s/"]': ["/it's/"],
                 "['/ş/']": ['/ş/'], '': None, 'bozuk': None, "'/a/'": None, '[1, 2]': None, "['/a/', 2]": None,
                 "{'a': 1}": None, "('/a/',)": None, '[' * 300: None}
        for text, expected in cases.items():
            with patch.object(yakala, '_try', return_value=(0, text + '\n')):
                self.assertEqual(yakala._gnome_list(), expected, text[:20])
        for answer in ((1, ''), (None, '')):
            with patch.object(yakala, '_try', return_value=answer):
                self.assertIsNone(yakala._gnome_list())
        self.assertEqual(yakala._gvariant("it's a \\ path"), "'it\\'s a \\\\ path'")
        self.assertEqual(ast.literal_eval(yakala._gvariant('/opt/my py\'s/"x" \\ Ş')), '/opt/my py\'s/"x" \\ Ş')

    def test_linux_install_other_desktop_gives_hint(self):
        entry, _ = self._linux_env('XFCE')
        done = self.install()
        self.assertIsNone(done['kisayol'])
        self.assertEqual(shlex.split(done['ipucu'].split(': ', 1)[1]), self._linux_argv())
        self.assertNotIn('kisayol_calisiyor', done)
        self.assertTrue(entry.is_file())
        self.assertIn(done['ipucu'], yakala.human(done, 'kur'))

    def test_linux_kde_failures_degrade_to_the_hint(self):
        entry, calls = self._linux_env('KDE')

        def failed():
            done = self.install()
            self.assertIs(done['kisayol_calisiyor'], False)  # never reported as working when the check did not pass
            self.assertEqual(shlex.split(done['ipucu'].split(': ', 1)[1]), self._linux_argv())
            self.assertIn(done['ipucu'], yakala.human(done, 'kur'))
            self.assertIn('UYARI', yakala.human(done, 'kur'))
            self.assertTrue(entry.is_file())
        for fault in (FileNotFoundError(2, 'gdbus yok'), subprocess.TimeoutExpired(['gdbus'], 5), 1):
            self.linux_faults = {'gdbus': fault}
            failed()
            self.assertIs(yakala.status(self.vault, self.state)['dinleyici_calisiyor'], False)
        self.linux_faults = {'kwriteconfig6': 1}
        failed()
        self.linux_faults, self.linux_missing = {}, {'kwriteconfig6', 'kwriteconfig5'}
        failed()
        self.linux_missing = {'kwriteconfig6'}  # Plasma 5 name
        self.assertIs(self.install()['kisayol_calisiyor'], True)
        self.assertIn('/usr/bin/kwriteconfig5', [c[0] for c in calls])
        # The key answers, but for another program: registered is not the same as ours.
        self.linux_missing, self.kde_key_owner = set(), "([('kwin', 'KWin', 'kwin', 'KWin', 'x', 'X', [201326658], [0])],)"
        failed()
        self.assert_calls_are_bounded()

    def test_linux_entry_of_another_vault_is_left_alone(self):
        entry, calls = self._linux_env('KDE')
        other = '/home/baska/Diğer Beyin'
        entry.parent.mkdir(parents=True)
        entry.write_text(yakala._desktop_entry(['python3', 'x.py', 'pencere', '--vault', other], other),
                         encoding='utf-8', newline='\n')
        before = entry.read_bytes()
        self.assertIsNone(yakala.status(self.vault, self.state)['dinleyici_calisiyor'])
        self.assertNotIn('beyne-at.desktop', yakala.uninstall(self.vault, self.state)['kaldirilan'])
        self.assertEqual((entry.read_bytes(), calls), (before, []))
        done = self.install()  # like macOS: the one hotkey moves to this vault and says so
        self.assertEqual(done['onceki_vault'], other)
        self.assertEqual(yakala._desktop_owner(entry), str(self.vault.resolve()))
        mine = entry.read_bytes()
        again = self.install()
        self.assertNotIn('onceki_vault', again)
        self.assertEqual((entry.read_bytes(), again['kisayol_calisiyor']), (mine, True))
        self.assertNotIn(b'\r', mine)

    def test_linux_install_warns_when_no_window_can_open(self):
        self._linux_env('KDE')
        with patch.dict(sys.modules, {'tkinter': None}):  # import tkinter fails, as on Arch without the tk package
            for missing in (set(), {'kdialog'}):  # kdialog, then zenity is there
                self.linux_missing = missing
                self.assertNotIn('uyari', self.install())
            self.linux_missing = {'kdialog', 'zenity'}
            done = self.install()
        self.assertEqual(done['uyari'], yakala.LINUX_NO_WINDOW)
        self.assertIn('UYARI: ' + yakala.LINUX_NO_WINDOW, yakala.human(done, 'kur'))

    def test_desktop_entry_round_trips_any_vault_path(self):
        vaults = ['/home/ayşe/İkinci Beyin', '/home/u/📥 Beyin', '/home/u/100% Beyin %U %%f', '/home/u/$HOME `id` $(id)',
                  '/home/u/"çift" \'tek\' tırnak', '/home/u/ters\\bölü\\', '/home/u/satır\nsonu\tsekme\rdönüş',
                  '/home/u/a\u2028b\x85c', 'C:\\Users\\Ayşe\\İkinci Beyin', '/home/u/sade',
                  '/home/u/Ş ğ ü ç ö ı İ 📥 100% $x "q" \\ `b` ~ * ? # ( ) < > | & ; =']
        entry = self.root / 'beyne-at.desktop'
        for vault in vaults:
            argv = ['/usr/bin/python3', vault + '/durum/beyin_v3_yakala.py', 'pencere', '--vault', vault]
            text = yakala._desktop_entry(argv, vault)
            self.assertEqual(desktop_exec_argv(text), argv, vault)
            lines = text.split('\n')  # a path cannot add a line, so it cannot add a key
            self.assertEqual([line.split('=')[0] for line in lines], ['[Desktop Entry]', 'Type', 'Name', 'Comment', 'Exec',
                                                                     'Terminal', 'Categories', 'X-Beyin-Vault', ''], vault)
            entry.write_text(text, encoding='utf-8', newline='\n')
            self.assertEqual(yakala._desktop_owner(entry), vault)
        self.assertEqual(yakala._desktop_quote(''), '""')
        self.assertEqual(yakala._desktop_quote('100%'), '"100%%"')
        self.assertEqual(yakala._desktop_quote('a$b\\c'), '"a\\\\$b\\\\\\\\c"')  # \$ and \\ per Exec, then each backslash doubled

    def test_desktop_owner_of_a_missing_or_foreign_file(self):
        entry = self.root / 'beyne-at.desktop'
        self.assertIsNone(yakala._desktop_owner(entry))
        entry.write_bytes(b'[Desktop Entry]\nName=caf\xe9\nX-Beyin-Vault=/x\n')  # not UTF-8: not written by kur
        self.assertIsNone(yakala._desktop_owner(entry))
        entry.write_text('[Desktop Entry]\nName=Baska\n', encoding='utf-8')
        self.assertIsNone(yakala._desktop_owner(entry))

    def test_desktop_file_ignores_a_relative_xdg_data_home(self):
        home = self.root / 'home'
        default = home / '.local/share/applications/beyne-at.desktop'
        absolute = self.root.resolve() / 'veri'
        with patch.object(yakala.Path, 'home', return_value=home), patch.dict(yakala.os.environ):
            for value in ('goreli/veri', '.', ''):
                yakala.os.environ['XDG_DATA_HOME'] = value
                self.assertEqual(yakala._desktop_file(), default, value)
            del yakala.os.environ['XDG_DATA_HOME']
            self.assertEqual(yakala._desktop_file(), default)
            yakala.os.environ['XDG_DATA_HOME'] = str(absolute)
            self.assertEqual(yakala._desktop_file(), absolute / 'applications/beyne-at.desktop')

    def test_linux_state_copy_hands_over_to_the_vault_module(self):
        runner = self.state / 'yakala' / 'beyin_v3_yakala.py'
        current = self.vault / '.claude/scripts/beyin_v3_yakala.py'
        runner.parent.mkdir(parents=True)
        runner.write_text('# kopya\n', encoding='utf-8')
        argv = ['x', 'pencere', '--vault', str(self.vault)]
        with patch.object(yakala.os, 'execv') as execv, patch.object(yakala.sys, 'argv', argv), \
                patch.object(yakala, '_linux_tk_python', return_value='/usr/bin/python3'):  # one whose Tk has fonts
            with patch.object(yakala, '__file__', str(runner)):
                yakala._hand_over(self.vault, self.state)  # the vault has no module of its own: the copy keeps running
                execv.assert_not_called()
                current.parent.mkdir(parents=True)
                current.write_text('# guncel\n', encoding='utf-8')
                yakala._hand_over(self.vault, self.state)
                execv.assert_called_once_with('/usr/bin/python3', ['/usr/bin/python3', str(current)] + argv[1:])
                execv.side_effect = OSError('exec')
                yakala._hand_over(self.vault, self.state)  # cannot start it: the copy still opens the window
            execv.reset_mock(side_effect=True)
            with patch.object(yakala, '__file__', str(current)):
                yakala._hand_over(self.vault, self.state)  # already the vault module
            yakala._hand_over(self.vault, self.state)  # run from the package, as these tests do
            execv.assert_not_called()

    def test_hand_over_only_for_the_linux_hotkey_process(self):
        argv = ['x', 'pencere', '--vault', str(self.vault)]
        with patch.object(yakala, '_hand_over') as hand, patch.object(yakala, 'gather_context', return_value={}), \
                patch.object(yakala, 'popup', return_value={'status': 'vazgecildi'}), \
                patch.object(yakala.sys, 'argv', argv), patch('sys.stdout', new_callable=io.StringIO):
            for platform in ('darwin', 'win32'):
                with patch.object(yakala.sys, 'platform', platform):
                    yakala.main()
            with patch.object(yakala.sys, 'platform', 'linux'):
                yakala.main(argv[1:])  # through beyin.py: already the vault module
                yakala.main(['liste', '--vault', str(self.vault)])
                hand.assert_not_called()
                yakala.main()
        hand.assert_called_once()
        self.assertEqual(hand.call_args[0][0], self.vault.resolve())

    @contextmanager
    def tk_probe(self, *results, system_python=True):
        """A conda Python on Linux; `results` answer its probes (an exit code or an exception)."""
        answers = [result if isinstance(result, Exception) else subprocess.CompletedProcess([], result)
                   for result in results]
        with patch.object(yakala.sys, 'platform', 'linux'), \
                patch.object(yakala.sys, 'executable', '/conda/bin/python3'), \
                patch.object(yakala.Path, 'is_file', return_value=system_python), \
                patch.object(yakala.subprocess, 'run', side_effect=answers) as probe:
            yield probe
        self.assertEqual(probe.call_count, len(results))

    def test_linux_tk_python_selects_font_capable_runtime_only(self):
        with self.tk_probe(1, 0, 0, subprocess.TimeoutExpired([], 3), 1):
            self.assertEqual([yakala._linux_tk_python() for _ in range(3)],
                             ['/usr/bin/python3', '/conda/bin/python3', '/conda/bin/python3'])
        with self.tk_probe(1, system_python=False):  # no attempt to run an absent system Python
            self.assertEqual(yakala._linux_tk_python(), '/conda/bin/python3')
        with patch.object(yakala.sys, 'platform', 'darwin'), patch.object(yakala.subprocess, 'run') as probe:
            self.assertEqual(yakala._linux_tk_python(), sys.executable)
            probe.assert_not_called()

    def test_linux_tk_probe_is_isolated_and_rejects_an_older_python(self):
        with self.tk_probe(1, 1) as probe:
            yakala._linux_tk_python()
        command = probe.call_args_list[-1].args[0]
        self.assertEqual(command[:3], ['/usr/bin/python3', '-I', '-c'])
        guard = command[3].split('import tkinter')[0]  # the version check runs before any Tk import
        with patch.object(sys, 'version_info', (3, 10, 12)), self.assertRaises(SystemExit) as stopped:
            exec(guard, {})
        self.assertEqual(stopped.exception.code, 1)
        exec(guard, {})  # this interpreter (3.11+) passes


class FallbackDialogTest(DesktopCase):
    """The window for a Python without tkinter."""

    def _linux_fallback(self, context, answer=(0, 'neden\n'), tools=('kdialog', 'zenity')):
        """The no-tkinter window on Linux. -> (result, dialog command or None)."""
        with patch.object(yakala.sys, 'platform', 'linux'), patch.object(yakala, '_try', return_value=answer) as ask, \
                patch.object(yakala, '_which', lambda *names: next(('/usr/bin/' + n for n in names if n in tools), None)):
            result = yakala._popup_fallback(self.vault, context)
        return result, (ask.call_args[0][0] if ask.called else None)

    def test_fit_keeps_the_longest_prefix_that_fits(self):
        # A fake font: every character is 10 px, so the answer is known without a display.
        class Font:
            def __init__(self, root=None, font=None):
                pass

            def measure(self, text):
                return 10 * len(text)
        class Canvas:  # stands in for a Tk canvas: the cache lives on it
            pass
        first, second = Canvas(), Canvas()
        tkfont = Mock(Font=Font)
        with patch.dict(sys.modules, {'tkinter': Mock(font=tkfont), 'tkinter.font': tkfont}):
            self.assertEqual(yakala._fit(first, 'kisa', ('f', 12), 100), 'kisa')
            self.assertEqual(yakala._fit(first, 'abcdefghijkl', ('f', 12), 60), 'abcde…')
            self.assertEqual(yakala._fit(first, 'ab   cdefgh', ('f', 12), 60), 'ab…')
            self.assertEqual(yakala._fit(first, 'abc', ('f', 12), 5), '…')
            self.assertEqual(list(first._fit_fonts), [('f', 12)])
            # Another window's canvas, even in the same process, builds its own font.
            yakala._fit(second, 'kisa', ('f', 12), 100)
            self.assertIsNot(second._fit_fonts[('f', 12)], first._fit_fonts[('f', 12)])

    def test_linux_fallback_saves_clipboard_text_with_reason(self):
        result, command = self._linux_fallback({'metin': 'kopyalanan paragraf'}, (0, 'tek satir neden\n'))
        self.assertEqual(command[0], '/usr/bin/kdialog')
        self.assertEqual(result['status'], 'yakalandi')
        card = yakala.cards(self.vault)[0]
        self.assertIn('kopyalanan paragraf', card['body'])
        self.assertIn('tek satir neden', card['body'])

    def test_linux_dialog_never_takes_clipboard_text_as_an_option(self):
        hostile = '--password\x00 <b>kalin</b> a_b C:\\new\\tab\n--geticon ' + 'x' * 300
        # The clipboard never reaches argv (other accounts read it): only its kind and length are shown.
        shown = 'Panodaki metin (%d karakter)' % len(hostile)
        _, kdialog = self._linux_fallback({'metin': hostile})
        self.assertEqual(kdialog, ['/usr/bin/kdialog', '--title', 'Beyne at', '--inputbox', 'Neden kaydediyorsun?\n' + shown, ''])
        _, zenity = self._linux_fallback({'metin': hostile}, tools=('zenity',))
        self.assertEqual(zenity, ['/usr/bin/zenity', '--entry', '--title', 'Beyne at', '--text',
                                  'Neden kaydediyorsun?\n' + shown.replace('_', '__')])
        for command, ours in ((kdialog, ['--title', '--inputbox']), (zenity, ['--entry', '--title', '--text'])):
            self.assertEqual([part for part in command if part.startswith('-')], ours)
            # One fixed first line, then the clipboard on one line: it cannot add an argument, a line or markup of its own.
            self.assertEqual(command[4 if command is kdialog else 5].split('\n')[0], 'Neden kaydediyorsun?')
            self.assertEqual(sum(part.count('\n') for part in command), 1)
            self.assertFalse(any('\x00' in part for part in command))
        # The whole clipboard text is what gets saved, not the shortened line the dialog shows.
        self.assertIn('x' * 300, yakala.cards(self.vault)[0]['body'])
        self.assertEqual(self._linux_fallback({})[1][4], 'Neden kaydediyorsun?')

    def test_linux_dialog_cancel_empty_answer_and_typed_note(self):
        for answer in ((1, ''), (5, ''), (None, '')):  # Cancel, zenity timeout, the tool hung or vanished
            self.assertEqual(self._linux_fallback({'url': 'https://ornek.com/a'}, answer)[0], {'status': 'vazgecildi'})
        self.assertEqual(self._linux_fallback({}, (0, '\n'))[0], {'status': 'vazgecildi'})  # nothing copied, nothing typed
        self.assertEqual(yakala.cards(self.vault), [])
        self.assertEqual(self._linux_fallback({'url': 'https://ornek.com/a'}, (0, '\n'))[0]['status'], 'yakalandi')
        typed = self._linux_fallback({}, (0, 'yalnız yazılan not\n'))[0]
        self.assertEqual(typed['kaynak_turu'], 'metin')
        self.assertIn('yalnız yazılan not', yakala.find_card(self.vault, typed['id'])['body'])

    def test_linux_without_any_window_nothing_is_saved_unseen(self):
        with self.assertRaises(ValueError) as error:
            self._linux_fallback({'metin': 'panodaki gizli metin'}, tools=())
        self.assertEqual(str(error.exception), yakala.LINUX_NO_WINDOW)
        for word in ('tkinter', 'kdialog', 'zenity'):
            self.assertIn(word, yakala.LINUX_NO_WINDOW)
        self.assertEqual(yakala.cards(self.vault), [])
        self.assertFalse((self.vault / INBOX).exists())

    def test_fallback_on_other_systems_never_opens_a_linux_dialog(self):
        with patch.object(yakala, '_linux_ask', side_effect=AssertionError('Linux dialog')), \
                patch.object(yakala, '_osascript', return_value='mac nedeni') as mac, \
                patch.object(yakala, 'default_state', return_value=self.root / 'capture-state'):
            with patch.object(yakala.sys, 'platform', 'darwin'):
                saved = yakala._popup_fallback(self.vault, {'url': 'https://ornek.com/mac', 'baslik': 'Başlık', 'uygulama': 'Safari'})
            with patch.object(yakala.sys, 'platform', 'win32'):
                self.assertEqual(yakala._popup_fallback(self.vault, {'uygulama': 'notepad'}), {'status': 'vazgecildi'})
        mac.assert_called_once()
        card = yakala.find_card(self.vault, saved['id'])
        self.assertEqual((card['meta']['url'], card['meta']['baslik'], card['meta']['uygulama']),
                         ('https://ornek.com/mac', 'Başlık', 'Safari'))
        self.assertIn('mac nedeni', card['body'])

    def test_windows_fallback_never_saves_a_found_source_unasked(self):
        context = {'url': 'https://ornek.com/sayfa', 'baslik': 'Sayfa', 'uygulama': 'opera', 'metin': 'pano'}
        with patch.object(yakala.os, 'name', 'nt'), patch.object(yakala.sys, 'platform', 'win32'):
            self.assertEqual(yakala._popup_fallback(self.vault, context), {'status': 'vazgecildi'})
        self.assertEqual(yakala.cards(self.vault), [])


class MacListenerTest(DesktopCase):
    def setUp(self):
        super().setUp()
        self.agent, self.runner = self.root / 'agent.plist', self.state / 'yakala/beyin_v3_yakala.py'
        self.launchd = []  # (command, was the agent file there, was the listener's copy there)

    def mac(self, answer=None):
        """The macOS branches on any OS: a temp LaunchAgent path; `launchctl` answers every subprocess.run."""
        def launchctl(command, **_options):
            self.launchd.append((command[1:], self.agent.exists(), self.runner.exists()))
            code, out = answer(command) if answer else (0, b'\tstate = running\n')
            return subprocess.CompletedProcess(command, code, out, b'')
        stack = ExitStack()
        for item in (patch.object(yakala, '_launch_agent', return_value=self.agent),
                     patch.object(yakala.sys, 'platform', 'darwin'),
                     patch.object(yakala.Path, 'home', return_value=self.root / 'home'),
                     patch.object(yakala.os, 'getuid', return_value=501, create=True), patch('time.sleep'),
                     patch.object(yakala.subprocess, 'run', side_effect=launchctl)):
            stack.enter_context(item)
        return stack

    def test_uninstall_leaves_another_vaults_listener(self):
        other = ['python3', 'x.py', 'dinle', '--vault', '/baska/vault']
        self.agent.write_bytes(plistlib.dumps({'ProgramArguments': other}))
        with self.mac():
            result = yakala.uninstall(self.vault, self.state)
        self.assertEqual(self.launchd, [])
        self.assertTrue(self.agent.exists())
        self.assertNotIn('LaunchAgent', result['kaldirilan'])

    def test_mac_plist_keeps_the_listener_alive_with_a_clean_path_and_its_log_outside_the_state(self):
        with patch.dict(os.environ, {'PATH': '/var/folders/zz/tmp_session_shim/bin:/usr/bin:/bin'}), self.mac():
            yakala.install(self.vault, self.state)
        plist = plistlib.loads(self.agent.read_bytes())
        self.assertIs(plist['KeepAlive'], True)
        log = Path(plist['StandardErrorPath'])
        self.assertEqual(log, self.root / 'home/Library/Logs/beyin-yakala.log')
        self.assertTrue(log.parent.is_dir())
        saved_path = plist['EnvironmentVariables']['PATH']
        self.assertNotIn('/var/folders/zz/tmp_session_shim/bin', saved_path)
        for folder in ('/usr/bin', '/opt/homebrew/bin', str(Path(sys.executable).parent)):
            self.assertIn(folder, saved_path)

    def test_listener_leaves_the_dock_before_the_event_loop(self):
        order = []

        def send(target, selector, *rest):
            order.append((target, selector, [value.value for value in rest[1:]]))
            return 'app' if selector == b'sharedApplication' else None
        objc, carbon = MagicMock(), MagicMock()
        objc.objc_getClass.side_effect = lambda name: name
        carbon.InstallEventHandler.return_value = carbon.RegisterEventHotKey.return_value = 0
        carbon.RunApplicationEventLoop.side_effect = lambda: order.append('loop')
        script = SCRIPTS / 'beyin_v3_yakala.py'
        with patch.object(yakala, '_objc', return_value=(objc, send)), patch.object(ctypes, 'CDLL', return_value=carbon):
            yakala.listen_mac(self.vault, script, 103, 0x1A00)
        # NSApplicationActivationPolicyProhibited (2) on the shared application, and only then the loop.
        self.assertEqual(order, [(b'NSApplication', b'sharedApplication', []), ('app', b'setActivationPolicy:', [2]), 'loop'])
        self.assertEqual(carbon.RegisterEventHotKey.call_args.args[:2], (103, 0x1A00))
        # AppKit that cannot be loaded costs the hidden Dock icon, never the hotkey.
        with patch.object(yakala, '_objc', side_effect=OSError('AppKit')), patch.object(ctypes, 'CDLL', return_value=carbon):
            yakala.listen_mac(self.vault, script, 103, 0x1A00)
        self.assertEqual(order[-2:], ['loop', 'loop'])

    def test_mac_install_replaces_the_running_listener(self):
        script = SCRIPTS / 'beyin_v3_yakala.py'
        for installed in (False, True):
            with self.mac():
                self.assertIs(yakala.install(self.vault, self.state)['kisayol_calisiyor'], True)
            # The old job leaves launchd before the new plist is loaded; KeepAlive would restart it otherwise.
            self.assertEqual([(command[0], agent) for command, agent, _ in self.launchd],
                             [('bootout', installed), ('bootstrap', True), ('print', True)])
            arguments = plistlib.loads(self.agent.read_bytes())['ProgramArguments']
            self.assertEqual(arguments[1:5], [
                str(self.runner.resolve()), 'dinle', '--vault', str(self.vault.resolve())])
            self.assertEqual(self.runner.read_bytes(), script.read_bytes())
            # An update replaces only the vault script; the listener keeps its own copy until `kur` runs again.
            self.runner.write_text('# the release this listener was installed from\n', encoding='utf-8')
            self.launchd.clear()

    def test_mac_bootstrap_retries_only_eio_without_final_sleep(self):
        for code, attempts in ((5, 3), (1, 1), (64, 1)):
            with self.subTest(code=code):
                result = subprocess.CompletedProcess(['launchctl', 'bootstrap'], code, b'', b'failure')
                with patch.object(yakala.subprocess, 'run', return_value=result) as run, patch('time.sleep') as sleep:
                    with self.assertRaises(subprocess.CalledProcessError) as raised:
                        yakala._bootstrap_with_retry('gui/501', Path('test.plist'), retries=3)
                self.assertEqual(raised.exception.returncode, code)
                self.assertEqual(run.call_count, attempts)
                self.assertEqual(sleep.call_count, attempts - 1)

    def test_mac_install_retries_bootstrap_on_eio(self):
        codes = iter((5, 0))  # the first attempt meets the old job still leaving launchd

        def answer(command):
            return next(codes) if command[1] == 'bootstrap' else 0, b'\tstate = running\n'
        with self.mac(answer):
            self.assertIs(yakala.install(self.vault, self.state)['kisayol_calisiyor'], True)
        self.assertEqual([command[0] for command, _, _ in self.launchd].count('bootstrap'), 2)

    def test_uninstall_boots_the_listener_out_before_its_files_go(self):
        with self.mac():
            yakala.install(self.vault, self.state)
            self.launchd.clear()
            result = yakala.uninstall(self.vault, self.state)
        # A job that is still loaded would be restarted every ten seconds with its script gone.
        self.assertEqual(self.launchd, [(['bootout', 'gui/501/' + yakala.LAUNCH_LABEL], True, True)])
        self.assertIn('LaunchAgent', result['kaldirilan'])
        self.assertFalse(self.agent.exists() or self.runner.exists() or (self.state / 'yakala.json').exists())

    def test_status_tells_a_loaded_but_stopped_listener(self):
        with self.mac():
            yakala.install(self.vault, self.state)
            self.assertIs(yakala.status(self.vault, self.state)['dinleyici_calisiyor'], True)
        # What `launchctl print` says after Dock > Quit: exit status 0, job still loaded.
        with self.mac(lambda command: (0, b'\tstate = not running\n\tlast exit code = 0\n')):
            stopped = yakala.status(self.vault, self.state)
        self.assertIs(stopped['dinleyici_calisiyor'], False)
        self.assertIn('durmus (baslatmak icin: beyin.py yakala kur)', yakala.human(stopped, 'durum'))


# A captured URL (clipboard, Web Clipper card, shared link) is content the user did not write.
# On Windows a helper resolved to a .cmd/.bat shim is launched through cmd.exe, which acts on
# & | < > ^ ( ) " % in the arguments. The URL used below carries those characters plus a tail
# that, if cmd.exe ran it, would create a marker file inside the test's own temp folder (and
# nothing else). The command-building logic runs on every OS; the execution checks are Windows only.
META_URL = 'https://example.test/watch?v=1&break>MARKER.txt&a|b(c)^d%TEMP%'
MARKER = 'MARKER.txt'


class YakalaWindowsCommandUnitTest(unittest.TestCase):
    """Pure command-building rules in _windows_safe_command; no child process is spawned."""

    def setUp(self):
        public_dns_fixture(self)

    def test_real_executable_is_left_untouched(self):
        command = ['C:/Tools/yt-dlp.exe', '-x', META_URL, '--no-playlist']
        self.assertEqual(yakala._windows_safe_command(command), command)

    def test_npm_shim_is_rewritten_to_direct_node_call(self):
        with ScratchDirectory(prefix='v3-winshim-') as tmp:
            node = Path(tmp) / 'node.exe'
            script = Path(tmp) / 'node_modules' / 'npm' / 'bin' / 'npx-cli.js'
            npx = Path(tmp) / 'npx.cmd'
            script.parent.mkdir(parents=True)
            for path in (node, script, npx):
                path.write_text('', encoding='utf-8')
            command = [str(npx), '-y', yakala.DEFUDDLE, 'parse', META_URL, '--json', '--markdown']
            rewritten = yakala._windows_safe_command(command)
        # node.exe takes its arguments through CreateProcess, so cmd.exe is never involved and the
        # URL survives as a single argument next to the trailing flags.
        self.assertEqual(rewritten, [str(node), str(script), '-y', yakala.DEFUDDLE, 'parse',
                                     META_URL, '--json', '--markdown'])
        self.assertTrue(rewritten[0].lower().endswith('node.exe'))

    def test_npm_shim_without_node_layout_is_declined(self):
        with ScratchDirectory(prefix='v3-winshim-') as tmp:
            npx = Path(tmp) / 'npx.cmd'
            npx.write_text('', encoding='utf-8')
            with self.assertRaises(yakala._UnsafeBatchArgument):
                yakala._windows_safe_command([str(npx), '-y', yakala.DEFUDDLE, 'parse', META_URL])

    def test_other_batch_helper_with_metacharacter_is_declined(self):
        for arg in (META_URL, 'https://e.test/%41', 'a&b', 'a|b', 'a>b', 'a"b', 'a(b)', 'a^b',
                    'line\nbreak'):
            with self.assertRaises(yakala._UnsafeBatchArgument):
                yakala._windows_safe_command(['C:/tools/tool.bat', arg])

    def test_batch_helper_with_plain_arguments_is_allowed(self):
        command = ['C:/tools/tool.bat', 'parse', 'https://example.test/plain-path']
        self.assertEqual(yakala._windows_safe_command(command), command)

    def test_via_defuddle_falls_back_when_run_declines(self):
        # os.name is not patched here: pathlib picks its flavour from it.
        state = approved_test_state(self)
        with patch.object(yakala, '_run', side_effect=yakala._UnsafeBatchArgument('npx.cmd')) as run:
            result = yakala.via_defuddle('https://example.test/x?a=1&b=2', {'npx': 'npx.cmd'}, state=state)
        run.assert_called_once()
        self.assertIsNone(result)


def _cleanup_windows_fixture(directory, timeout=5.0):
    # Windows can briefly retain a handle to the runner image or its working
    # directory during shutdown. A persistent sharing violation must still fail.
    deadline = time.monotonic() + timeout
    while True:
        try:
            directory.cleanup()
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) != 32:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.05, remaining))


@unittest.skipUnless(os.name == 'nt', 'Windows cmd.exe argument handling')
class YakalaWindowsRunTest(unittest.TestCase):
    """Real child processes on Windows. On 3.9.0 these fail: the marker command runs and the URL
    is truncated at the first metacharacter; with the fix cmd.exe is never reached."""

    def setUp(self):
        public_dns_fixture(self)
        self.tmp = ScratchDirectory(prefix='v3-winrun-')
        self.addCleanup(_cleanup_windows_fixture, self.tmp)
        self.work = Path(self.tmp.name)
        self.marker = self.work / MARKER
        old = os.getcwd()
        os.chdir(self.work)  # so a relative MARKER.txt can only land inside the temp folder
        self.addCleanup(os.chdir, old)

    def _batch(self, name):
        path = self.work / name
        path.write_text('@echo off\r\nexit /b 0\r\n', encoding='ascii')
        return path

    def _node_layout(self):
        real = shutil.which('node')
        if not real:
            self.skipTest('node.exe not on PATH')
        node = self.work / 'node.exe'
        shutil.copy(real, node)
        recorder = self.work / 'node_modules' / 'npm' / 'bin' / 'npx-cli.js'
        recorder.parent.mkdir(parents=True)
        recorder.write_text("const fs=require('fs'),path=require('path');\n"
                            "fs.writeFileSync(path.join(__dirname,'received.json'),"
                            "JSON.stringify(process.argv.slice(2)));\n"
                            "process.stdout.write(JSON.stringify({content:'x'.repeat(120)}));\n",
                            encoding='ascii')
        self._batch('npx.cmd')  # what 3.9.0 would run instead
        return self.work / 'npx.cmd', recorder

    def test_npm_shim_runs_through_node_with_url_intact(self):
        npx, recorder = self._node_layout()
        command = [str(npx), '-y', 'parse', META_URL, '--json', '--markdown']
        yakala._run(command, timeout=60, cwd=self.work)
        self.assertFalse(self.marker.exists())  # cmd.exe never executed the injected tail
        received = json.loads((recorder.parent / 'received.json').read_text(encoding='utf-8'))
        self.assertEqual(received, ['-y', 'parse', META_URL, '--json', '--markdown'])

    def test_via_defuddle_bypasses_cmd(self):
        npx, _ = self._node_layout()
        result = yakala.via_defuddle(META_URL, {'npx': str(npx)}, state=approved_test_state(self))
        self.assertFalse(self.marker.exists())
        self.assertEqual(result, 'x' * 120)

    def test_npx_without_node_layout_is_declined(self):
        npx = self._batch('npx.cmd')  # no sibling node.exe / npx-cli.js
        with self.assertRaises(OSError):
            yakala._run([str(npx), '-y', 'parse', META_URL, '--json'], timeout=60, cwd=self.work)
        self.assertFalse(self.marker.exists())

    def test_other_batch_helper_is_declined(self):
        tool = self._batch('tool.bat')
        with self.assertRaises(OSError):
            yakala._run([str(tool), META_URL], timeout=60, cwd=self.work)
        self.assertFalse(self.marker.exists())


class InstalledShortcutTest(unittest.TestCase):
    """The installed entry sets up and removes the shortcut of this system."""

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-yakala-')
        self.addCleanup(_cleanup_windows_fixture, self.tmp)
        root = Path(self.tmp.name)
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(root / 'home'), APPDATA=str(root / 'appdata'))
        result = run_installer(self.vault, self.state, self.env, timeout=120, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def entry(self, *args):
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'yakala', *args], capture_output=True,
                                text=True, encoding='utf-8', env=self.env, cwd=self.vault, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


    @unittest.skipUnless(sys.platform == 'win32', 'Windows Start menu and Send To shortcuts')
    def test_windows_shortcuts(self):
        appdata = Path(self.env['APPDATA'])

        def stop():  # a failed assertion must not leave the listener behind
            with patch.dict(yakala.os.environ, {'APPDATA': self.env['APPDATA']}):
                yakala._windows_stop_listener()
        self.addCleanup(stop)
        installed = self.entry('kur')
        self.assertEqual(installed['kisayol'], 'Ctrl+Alt+B')
        start = appdata / 'Microsoft/Windows/Start Menu/Programs/Beyne At.lnk'
        sendto = appdata / 'Microsoft/Windows/SendTo/Beyne At.lnk'
        # One startup entry per vault; the hash keeps another vault's `kaldir` away from it.
        startup = appdata / ('Microsoft/Windows/Start Menu/Programs/Startup/Beyne At Dinleyici ' +
                             yakala._windows_digest(self.vault)[:8] + '.lnk')
        self.assertTrue(start.is_file() and sendto.is_file())
        self.assertTrue(startup.is_file())
        self.assertIsInstance(yakala.windows_context(), dict)
        st = self.entry('durum')
        self.assertTrue(st['kurulu'])
        self.assertIn(st['dinleyici_calisiyor'], (True, False))
        self.entry('kaldir')
        self.assertFalse(start.exists() or sendto.exists() or startup.exists())


    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux desktop entry and the command to bind')
    def test_linux_desktop_entry_and_hint(self):
        # A desktop that is neither KDE nor GNOME: nothing is registered, so no session is touched.
        data = Path(self.tmp.name) / 'veri'
        self.env = dict(self.env, XDG_DATA_HOME=str(data), XDG_CURRENT_DESKTOP='yakala-test')
        installed = self.entry('kur')
        self.assertIsNone(installed['kisayol'])
        entry = data / 'applications/beyne-at.desktop'
        argv = desktop_exec_argv(entry.read_text(encoding='utf-8'))
        self.assertEqual(argv[2:], ['pencere', '--vault', str(self.vault.resolve())])
        self.assertEqual(shlex.split(installed['ipucu'].split(': ', 1)[1]), argv)
        runner = Path(argv[1])
        self.assertEqual((runner.parent.name, runner.is_file()), ('yakala', True))
        self.assertIn(self.state.resolve(), runner.resolve().parents)
        # The entry names a Python and a module that start: same command, a read-only subcommand in place of the window.
        listed = subprocess.run(argv[:2] + ['liste', '--json'] + argv[3:], capture_output=True, text=True, encoding='utf-8',
                                env=self.env, timeout=60)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIsNone(self.entry('durum')['dinleyici_calisiyor'])
        self.assertIn('beyne-at.desktop', self.entry('kaldir')['kaldirilan'])
        self.assertFalse(entry.exists() or runner.exists())


if __name__ == '__main__':
    unittest.main()
