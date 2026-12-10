"""Hatırla Kopyala on macOS: the passage reaches osascript on stdin, never on its command line.

A process's argument vector is visible to every local account on macOS (`ps -axww`), so a private
passage in argv leaves the user boundary for as long as osascript runs. The copy goes through the
real `copy()` the Kopyala button calls, with `subprocess.run` recorded instead of executed: no real
clipboard tool runs here, on any platform.
"""
import os
from pathlib import Path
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

    def mac_run(self, action):
        calls = []

        def run(argv, **options):
            calls.append((list(argv), options))
            return types.SimpleNamespace(returncode=0)
        system = types.SimpleNamespace(**{**vars(os), 'name': 'posix', 'environ': {'PATH': '/usr/bin'}})
        with patch.object(hatirla, 'os', system), patch.object(hatirla.sys, 'platform', 'darwin'), \
                patch.object(hatirla, '_which', side_effect=lambda name: None), \
                patch.object(hatirla.subprocess, 'run', run):
            value = action()
        return value, calls

    def test_kopyala_keeps_a_private_passage_off_the_osascript_command_line(self):
        found = hatirla.search(self.vault, self.state, 'banka kasa')['sonuclar']
        self.assertTrue(found and found[0]['ozel'], found)
        result = found[0]
        self.assertIn(MARK, result['alinti'])
        done, calls = self.mac_run(lambda: hatirla.copy(self.vault, self.state, result))
        self.assertEqual(done['yontem'], 'osascript')
        self.assertEqual(len(calls), 1)
        argv, options = calls[0]
        self.assertFalse([part for part in argv if MARK in part], argv)  # nothing for `ps` to read
        self.assertEqual(argv[0], '/usr/bin/osascript')  # absolute, like every other osascript call
        self.assertEqual(options['input'], result['alinti'].encode('utf-8'))
        self.assertTrue(any('/dev/stdin' in part and 'utf8' in part for part in argv), argv)
        self.assertTrue(any('set the clipboard to' in part for part in argv), argv)  # plain text, not pbcopy
        self.assertEqual((options['stdout'], options['stderr']), (subprocess.DEVNULL, subprocess.DEVNULL))

    def test_a_nul_is_dropped_and_empty_text_needs_no_stdin(self):
        _method, calls = self.mac_run(lambda: hatirla.set_clipboard('a\0b'))
        self.assertEqual(calls[0][1]['input'], b'ab')
        _method, calls = self.mac_run(lambda: hatirla.set_clipboard(''))
        argv, options = calls[0]
        self.assertEqual(argv[0], '/usr/bin/osascript')
        self.assertFalse(options['input'])  # reading an empty stdin is an AppleScript end-of-file error
        self.assertFalse(any('/dev/stdin' in part for part in argv), argv)

    def test_the_dialog_runs_osascript_by_absolute_path(self):
        _value, calls = self.mac_run(lambda: hatirla.tell('Hatirla burada acilamiyor.'))
        self.assertEqual(calls[0][0][0], '/usr/bin/osascript')


if __name__ == '__main__':
    unittest.main()
