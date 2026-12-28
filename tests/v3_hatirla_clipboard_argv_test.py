import os
import subprocess
import unittest

from v3_hatirla_test import IndexedVault, clipboard_of, hatirla

class MacClipboardArgvTest(IndexedVault):
    MARK = 'KASAPRIVATEMARKER7781'
    NOTES = (('notes/banka.md', {'title': 'Banka notu', 'visibility': 'private'},
              f'# Banka notu\n\nKasa ipucu {MARK} ve -yedek anahtar- şurada: "çekmece".'),)

    def on_mac(self, action, returncode=0):
        """The one recorded call: command line, options and the file it was handed."""
        calls = []
        with clipboard_of('darwin', {'PATH': '/usr/bin'}, calls, returncode=returncode):
            action()
        call, = calls
        self.assertEqual(call[0][0], '/usr/bin/osascript')  # absolute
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
        self.assertFalse([part for part in argv if self.MARK in part], argv)  # nothing for `ps` to read
        self.assertNotIn('input', options)
        self.assertEqual({options[name] for name in ('stdin', 'stdout', 'stderr')}, {subprocess.DEVNULL})
        self.assertFalse(any('/dev/stdin' in part for part in argv), argv)
        self.assertEqual(seen.get('bytes'), result['alinti'].encode('utf-8'), argv)
        self.assertEqual(argv[-2], '--')
        self.assertTrue(any('item 1 of argv' in part and 'utf8' in part and 'read' in part for part in argv), argv)
        self.assertIn('set the clipboard to copied', argv)  # plain text: pbcopy would turn an RTF header into RTF
        self.assertTrue(any('length of' in part and 'error' in part for part in argv), argv)  # empty read fails
        if os.name != 'nt':  # Windows has no POSIX modes; the product path runs on macOS only
            self.assertEqual((seen['file_mode'], seen['folder_mode']), (0o600, 0o700))
        self.assertFalse(seen['path'].exists() or seen['path'].parent.exists())  # gone once osascript is done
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
            self.assertEqual(argv[:-1], [hatirla.OSASCRIPT] + hatirla._MAC_COPY)  # only the path varies

    def test_a_nul_is_dropped_and_empty_text_needs_no_file(self):
        self.assertEqual(self.on_mac(lambda: hatirla.set_clipboard('a\0b'))[2]['bytes'], b'ab')
        for empty in ('', '\0'):
            argv, options, seen = self.on_mac(lambda: hatirla.set_clipboard(empty))
            self.assertEqual(seen, {})  # reading an empty file is an AppleScript end-of-file error
            self.assertNotIn('input', options)
            self.assertIn('set the clipboard to ""', argv)

    def test_the_dialog_runs_osascript_by_absolute_path(self):
        self.on_mac(lambda: hatirla.tell('Hatirla burada acilamiyor.'))

if __name__ == "__main__":
    unittest.main()
