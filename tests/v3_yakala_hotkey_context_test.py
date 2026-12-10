"""The macOS hotkey hands the page context to the capture window without putting it on argv.

Any local account reads every process's arguments with `ps`, and the window process lives as
long as the user is typing. The page URL (with tokens in its query), title and Finder paths
must reach the window over a pipe. Carbon, the AX reader and the window are stubbed: no hotkey is
registered and no window opens.
"""
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from v3_package_helpers import isolate_user_state

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402
isolate_user_state(yakala)

SECRET = 'HOTKEYCANARY7731'
CONTEXT = {'uygulama': 'Safari', 'bundle': 'com.apple.Safari', 'schema': 2,
           'url': 'https://accounts.example.com/reset?token=' + SECRET,
           'baslik': 'Sifre sifirla ' + SECRET, 'dosyalar': ['/Users/kisi/Gizli/' + SECRET + '.pdf']}


class FakeProcess:
    def __init__(self):
        read, write = os.pipe()
        self.output, self.stdin = os.fdopen(read, 'rb'), os.fdopen(write, 'wb')

    def received(self):
        return self.output.read()

    def close(self):
        for stream in (self.stdin, self.output):
            stream.close()


class HotkeyContextTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.tmp.name) / 'state'

    def press(self):
        """Runs the real listener once: the stubbed Carbon loop fires the hotkey callback."""
        carbon, spawned = MagicMock(), []
        carbon.InstallEventHandler.return_value = carbon.RegisterEventHotKey.return_value = 0
        carbon.InstallEventHandler.side_effect = lambda target, callback, *rest: setattr(carbon, 'callback', callback) or 0
        carbon.RunApplicationEventLoop.side_effect = lambda: carbon.callback(None, None, None)

        def popen(argv, **options):
            process = FakeProcess()
            self.addCleanup(process.close)
            spawned.append((list(argv), options, process))
            return process
        threads = set(threading.enumerate())
        with patch.object(yakala, '_objc', side_effect=OSError('no AppKit in tests')), \
                patch.object(ctypes, 'CDLL', return_value=carbon), \
                patch.object(yakala, 'mac_context', return_value=dict(CONTEXT)), \
                patch.object(yakala.subprocess, 'Popen', side_effect=popen):
            yakala.listen_mac(self.vault, SCRIPTS / 'beyin_v3_yakala.py')
        for thread in set(threading.enumerate()) - threads:
            thread.join(10)
        self.assertEqual(len(spawned), 1, 'the hotkey did not start the window')
        return spawned[0]

    def open_window(self, argv, environ, stdin):
        seen = []
        with patch.dict(os.environ, environ), \
                patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(stdin))), \
                patch.object(yakala, 'popup', side_effect=lambda vault, context, state: seen.append(context) or {'ok': True}), \
                patch.object(yakala, 'gather_context', return_value={'okundu': 'pencerede'}), \
                patch.object(sys, 'stdout', io.StringIO()):
            yakala.main(argv, vault=self.vault, state=self.state)
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_context_never_reaches_the_window_argv(self):
        argv, options, process = self.press()
        self.assertEqual(argv[2:4], ['pencere', '--vault'])
        for part in argv:
            self.assertNotIn(SECRET, str(part))
        self.assertNotIn('--baglam', argv)
        self.assertIs(options.get('stdin'), subprocess.PIPE)
        sent = process.received()
        self.assertLessEqual(len(sent), yakala.WIN_MESSAGE_LIMIT)
        self.assertEqual(json.loads(sent), CONTEXT)
        # The window started exactly as the listener starts it receives the same context.
        environ = {key: value for key, value in (options.get('env') or {}).items() if key not in os.environ}
        self.assertEqual(self.open_window(argv[2:], environ, sent), CONTEXT)

    def test_window_still_accepts_a_listener_from_before_the_pipe(self):
        # The listener runs its own copy until the next `kur`; after an update it still sends --baglam.
        legacy = ['pencere', '--vault', str(self.vault), '--baglam', json.dumps(CONTEXT)]
        self.assertEqual(self.open_window(legacy, {}, b''), CONTEXT)

    def test_window_without_handed_context_reads_it_itself(self):
        plain = ['pencere', '--vault', str(self.vault)]
        self.assertEqual(self.open_window(plain, {}, json.dumps(CONTEXT).encode()), {'okundu': 'pencerede'})

    def test_bad_pipe_falls_back_to_reading_the_context(self):
        argv, options, _process = self.press()
        environ = {key: value for key, value in (options.get('env') or {}).items() if key not in os.environ}
        self.assertTrue(environ, 'the listener must mark the pipe for the window')
        for payload in (b'', b'not json', b'[1, 2]', b'{"url": "' + b'a' * (yakala.WIN_MESSAGE_LIMIT + 1) + b'"}'):
            with self.subTest(size=len(payload)):
                self.assertEqual(self.open_window(argv[2:], environ, payload), {'okundu': 'pencerede'})


if __name__ == '__main__':
    unittest.main()
