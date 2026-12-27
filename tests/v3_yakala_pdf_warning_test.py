"""A mixed file card keeps extracted text and names a PDF with no text layer."""
import os
import shutil
import subprocess
import unittest
import zlib

from v3_yakala_helpers import InstalledCase


def pdf_bytes(text=False):
    """A valid one page raster PDF or one with a real text layer."""
    if text:
        content = b'BT /F1 12 Tf 10 50 Td (Searchable PDF words) Tj ET'
        resources = b'<< /Font << /F1 4 0 R >> >>'
        embedded = b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'
    else:
        pixels = zlib.compress(b'\0\0\0' * 4)
        content = b'q 100 0 0 100 0 0 cm /Im0 Do Q'
        resources = b'<< /XObject << /Im0 4 0 R >> >>'
        embedded = (b'<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceRGB '
                    b'/BitsPerComponent 8 /Filter /FlateDecode /Length ' + str(len(pixels)).encode() +
                    b' >>\nstream\n' + pixels + b'\nendstream')
    objects = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 100] /Resources ' + resources + b' /Contents 5 0 R >>',
        embedded,
        b'<< /Length ' + str(len(content)).encode() + b' >>\nstream\n' + content + b'\nendstream',
    ]
    data = bytearray(b'%PDF-1.4\n')
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f'{index} 0 obj\n'.encode() + obj + b'\nendobj\n')
    xref = len(data)
    data.extend(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode())
    for offset in offsets[1:]:
        data.extend(f'{offset:010d} 00000 n \n'.encode())
    data.extend(f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
    return bytes(data)


@unittest.skipUnless(shutil.which('pdftotext'), 'pdftotext required for a real PDF extraction check')
class PdfWarningCliTest(InstalledCase):
    @classmethod
    def setUpClass(cls):
        # Git for Windows bundles Xpdf; it crashes (0xC0000374) on most calls once USERPROFILE
        # points at the isolated profile below. CI puts Poppler first (scripts/setup_v3_poppler.ps1).
        if os.name == 'nt':
            version = subprocess.run([shutil.which('pdftotext'), '-v'], capture_output=True, text=True,
                                     encoding='utf-8', errors='replace', timeout=30)
            banner = version.stdout + version.stderr
            if 'Glyph & Cog' in banner and 'Poppler' not in banner:
                raise unittest.SkipTest('Xpdf pdftotext crashes under an isolated USERPROFILE on Windows; '
                                        'put Poppler first on PATH')

    def environment(self):
        home = str(self.root / 'home')
        return dict(super().environment(), USERPROFILE=home, LOCALAPPDATA=str(self.root / 'localappdata'),
                    XDG_STATE_HOME=str(self.root / 'xdg'))

    def reread(self, card_id, *options):
        """`isle` for one card -> its entry, the card's text and the `.ham/` text."""
        entry, = self.entry('isle', card_id, *options)['kartlar']
        return (entry, *((self.vault / entry[key]).read_text(encoding='utf-8') if key in entry else ''
                         for key in ('kart', 'ham')))

    def captured(self, name):
        return self.vault / '📥 000-Inbox/Yakala/dosyalar' / name

    def test_mixed_text_and_image_pdf_reports_pdf_in_result_and_card(self):
        full_text = 'Birinci satır.\nİkinci satır: tam metin korunur.\n'
        pdf = self.file('taranmış not.pdf', pdf_bytes())
        extracted = subprocess.run(['pdftotext', '-layout', str(pdf), '-'], capture_output=True, text=True)
        self.assertEqual(extracted.returncode, 0, extracted.stderr)
        self.assertFalse(extracted.stdout.strip())
        added = self.entry('ekle', self.file('ders.txt', full_text), pdf)
        entry, card, raw = self.reread(added['id'])
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'))
        self.assertIn(pdf.name, entry['not'])
        self.assertIn('uyari:', card.split('---', 2)[1])
        self.assertIn(pdf.name, card.split('---', 2)[1])
        self.assertIn(full_text, raw)
        self.assertNotIn('## ' + pdf.name, raw)

        # A later retry can extract a repaired text layer and clears the old warning.
        self.captured(pdf.name).write_bytes(pdf_bytes(text=True))
        entry, card, raw = self.reread(added['id'], '--tekrar')
        self.assertNotIn('not', entry)
        self.assertNotIn('uyari:', card)
        self.assertIn('Searchable PDF words', raw)

    def test_successful_pdf_and_other_file_types_keep_previous_behavior(self):
        added = self.entry('ekle', self.file('searchable.pdf', pdf_bytes(text=True)), self.file('archive.bin', b'\0\1\2'))
        entry, card, raw = self.reread(added['id'])
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'))
        self.assertNotIn('not', entry)
        self.assertNotIn('uyari:', card)
        self.assertIn('Searchable PDF words', raw)

    def test_pdf_only_warning_and_retry_do_not_keep_old_raw_reference(self):
        added = self.entry('ekle', self.file('sayfa.pdf', pdf_bytes()))
        for readable, options in (False, []), (True, ['--tekrar']), (False, ['--tekrar']):
            with self.subTest(readable=readable, options=options):
                self.captured('sayfa.pdf').write_bytes(pdf_bytes(readable))
                entry, card, _ = self.reread(added['id'], *options)
                self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya' if readable else 'ajan-okusun'))
                self.assertEqual('sayfa.pdf' in entry.get('not', ''), not readable)
                self.assertEqual(('uyari:' in card, 'ham:' in card), (not readable, readable))


if __name__ == '__main__':
    unittest.main()
