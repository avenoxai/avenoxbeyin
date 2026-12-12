"""Hatırla Kopyala on macOS: the passage never reaches osascript's command line.

A process's argument vector is visible to every local account on macOS (`ps -axww`), so a private
passage in argv leaves the user boundary for as long as osascript runs. Nor may it go on stdin:
AppleScript's `read` does not read osascript's stdin (on the macOS 26 runner the clipboard came
back empty). The text goes in a private file whose path is the script's only argument.

The copy goes through the real `copy()` the Kopyala button calls, with `subprocess.run` recorded
instead of executed: no real clipboard tool runs here, on any platform. Only the clipboard step is
played as macOS; the log, its lock and the eligibility checks run as the host really is, so the
module means the same on Linux, macOS and Windows runners.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_hatirla as hatirla  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

MARK = 'KASAPRIVATEMARKER7781'


class MacClipboardArgvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-hatirla-argv-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'Örnek Beyin', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/banka.md').write_text(
            '---\ntitle: Banka notu\nvisibility: private\n---\n# Banka notu\n\n'
            f'Kasa ipucu {MARK} ve -yedek anahtar- şurada: "çekmece".\n', encoding='utf-8', newline='\n')
        self.assertEqual(SyncEngine(self.vault, self.state).sync().get('status'), 'succeeded')

    @contextmanager
    def as_mac(self, calls, returncode=0):
        """The clipboard code sees macOS; each recorded osascript call keeps the file it was handed."""
        def run(argv, **options):
            handed = Path(argv[-1]) if Path(argv[-1]).is_absolute() else None
            seen = {}
            if handed and handed.is_file():
                seen = {'bytes': handed.read_bytes(), 'file_mode': stat.S_IMODE(handed.stat().st_mode),
                        'folder_mode': stat.S_IMODE(handed.parent.stat().st_mode), 'path': handed}
            calls.append((list(argv), options, seen))
            return types.SimpleNamespace(returncode=returncode)
        system = types.SimpleNamespace(**{**vars(os), 'name': 'posix', 'environ': {'PATH': '/usr/bin'}})
        with patch.object(hatirla, 'os', system), patch.object(hatirla.sys, 'platform', 'darwin'), \
                patch.object(hatirla, '_which', side_effect=lambda name: None), \
                patch.object(hatirla.subprocess, 'run', run):
            yield

    def mac_run(self, action, returncode=0):
        calls = []
        with self.as_mac(calls, returncode):
            value = action()
        return value, calls

    def mac_copy(self, result, returncode=0):
        """The real copy(): only its clipboard step runs as macOS."""
        calls, real = [], hatirla.set_clipboard

        def clipboard_on_mac(text):
            with self.as_mac(calls, returncode):
                return real(text)
        with patch.object(hatirla, 'set_clipboard', clipboard_on_mac):
            done = hatirla.copy(self.vault, self.state, result)
        return done, calls

    def private_result(self):
        found = hatirla.search(self.vault, self.state, 'banka kasa')['sonuclar']
        self.assertTrue(found and found[0]['ozel'], found)
        self.assertIn(MARK, found[0]['alinti'])
        return found[0]

    def log(self):
        return [json.loads(line) for line in hatirla.log_path(self.state).read_text(encoding='utf-8').splitlines()]

    def test_kopyala_keeps_a_private_passage_off_the_osascript_command_line(self):
        result = self.private_result()
        done, calls = self.mac_copy(result)
        self.assertEqual(done['yontem'], 'osascript')
        self.assertEqual(len(calls), 1)
        argv, options, seen = calls[0]
        self.assertFalse([part for part in argv if MARK in part], argv)  # nothing for `ps` to read
        self.assertEqual(argv[0], '/usr/bin/osascript')  # absolute, like every other osascript call
        # Not on stdin either: the script cannot read osascript's stdin.
        self.assertNotIn('input', options)
        self.assertEqual(options['stdin'], subprocess.DEVNULL)
        self.assertFalse(any('/dev/stdin' in part for part in argv), argv)
        # The script reads exactly the shown passage from the file named by its one argument.
        self.assertEqual(seen.get('bytes'), result['alinti'].encode('utf-8'), argv)
        self.assertEqual(argv[-2], '--')
        self.assertTrue(any('item 1 of argv' in part and 'utf8' in part and 'read' in part for part in argv), argv)
        self.assertTrue(any('set the clipboard to' in part for part in argv), argv)  # plain text, not pbcopy
        self.assertTrue(any('length of' in part and 'error' in part for part in argv), argv)  # empty read fails
        if os.name != 'nt':  # Windows has no POSIX modes; the product path runs on macOS only
            self.assertEqual((seen['file_mode'], seen['folder_mode']), (0o600, 0o700))
        self.assertFalse(seen['path'].exists() or seen['path'].parent.exists())  # gone once osascript is done
        self.assertEqual((options['stdout'], options['stderr']), (subprocess.DEVNULL, subprocess.DEVNULL))
        self.assertEqual([entry['eylem'] for entry in self.log()], [hatirla.COPIED])

    def test_a_refused_copy_is_reported_and_logged_as_failed(self):
        # osascript exits non-zero (the script's own empty-read check, or any AppleScript error):
        # Kopyala says so and the log line is settled as failed, never as copied.
        result = self.private_result()
        with self.assertRaises(OSError) as raised:
            self.mac_copy(result, returncode=1)
        self.assertIn('osascript', str(raised.exception))
        self.assertEqual([entry['eylem'] for entry in self.log()], [hatirla.FAILED])

    def test_text_shapes_reach_the_file_unchanged(self):
        for text in ('Iğdır şöyle: İı ğĞ üÜ şŞ öÖ çÇ', 'emoji 🙂‍↔️ 👩🏽‍💻', '-n leading dash', '--', 'tek\nsatır\r\nsonu\n'):
            _method, calls = self.mac_run(lambda: hatirla.set_clipboard(text))
            argv, _options, seen = calls[0]
            self.assertEqual(seen.get('bytes'), text.encode('utf-8'), text)
            self.assertEqual(argv[:-1], [hatirla.OSASCRIPT] + hatirla._MAC_COPY)  # only the path varies

    def test_a_nul_is_dropped_and_empty_text_needs_no_file(self):
        _method, calls = self.mac_run(lambda: hatirla.set_clipboard('a\0b'))
        self.assertEqual(calls[0][2]['bytes'], b'ab')
        for empty in ('', '\0'):
            _method, calls = self.mac_run(lambda: hatirla.set_clipboard(empty))
            argv, options, seen = calls[0]
            self.assertEqual(argv[0], '/usr/bin/osascript')
            self.assertEqual(seen, {})  # reading an empty file is an AppleScript end-of-file error
            self.assertNotIn('input', options)
            self.assertIn('set the clipboard to ""', argv)

    def test_the_dialog_runs_osascript_by_absolute_path(self):
        _value, calls = self.mac_run(lambda: hatirla.tell('Hatirla burada acilamiyor.'))
        self.assertEqual(calls[0][0][0], '/usr/bin/osascript')


if __name__ == '__main__':
    unittest.main()
