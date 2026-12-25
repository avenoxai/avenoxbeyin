"""One reader for files that a person or another program saved (byte order mark, UTF-16, Windows-1254)."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_textfile import decode_text, read_text

TEXT = 'Toplantı özeti\r\nŞİŞLİ ığüçö\n'
SAVED = {'utf-8': TEXT.encode('utf-8'), 'utf-8 mark': TEXT.encode('utf-8-sig'),
         'utf-16 le': b'\xff\xfe' + TEXT.encode('utf-16-le'), 'utf-16 be': b'\xfe\xff' + TEXT.encode('utf-16-be'),
         'windows-1254': TEXT.encode('cp1254')}


class DecodeTest(unittest.TestCase):
    def test_every_way_windows_saves_a_file_gives_the_same_text_and_line_ends(self):
        for name, raw in SAVED.items():
            with self.subTest(name):
                self.assertEqual(decode_text(raw), TEXT)

    def test_read_text_gives_plain_line_ends_and_leaves_the_file_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, raw in SAVED.items():
                with self.subTest(name):
                    path = Path(folder) / 'not.md'
                    path.write_bytes(raw)
                    self.assertEqual(read_text(path), TEXT.replace('\r\n', '\n'))
                    self.assertEqual(path.read_bytes(), raw)

    def test_a_file_with_both_encodings_keeps_every_word(self):
        self.assertEqual(decode_text('Çığ\n'.encode('utf-8') + 'Yağış\n'.encode('cp1254')), 'Çığ\nYağış\n')

    def test_one_mark_is_dropped_and_a_second_one_stays(self):
        self.assertEqual(decode_text(b'\xef\xbb\xbf' * 2 + b'{}'), '\ufeff{}')
        self.assertEqual(decode_text(b''), '')

    def test_binary_data_and_encoded_surrogates_are_refused_or_replaced_not_guessed(self):
        for raw in (b'PK\x03\x04\x00\xff\x80', b'\xff\xfe{', b'\xff\xfe\0\0a\0\0\0', b'a \xed\xa0\xbd\xed\xb8\x80 b'):
            with self.subTest(raw):
                self.assertRaises(UnicodeDecodeError, decode_text, raw)
                self.assertIn('\ufffd', decode_text(raw, 'replace'))

    def test_the_start_of_a_longer_file_may_end_inside_a_character(self):
        for name, raw in SAVED.items():
            for size in range(4, len(raw)):
                with self.subTest(name, size=size):
                    self.assertTrue(TEXT.startswith(decode_text(raw[:size], partial=True)))


if __name__ == '__main__':
    unittest.main()
