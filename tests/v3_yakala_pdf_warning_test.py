"""A mixed file card keeps extracted text and names a PDF with no text layer."""
import os
import shutil
import subprocess
import unittest
import zlib

from v3_yakala_helpers import YakalaCase, yakala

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
class PdfWarningTest(YakalaCase):
    @classmethod
    def setUpClass(cls):
        if os.name == 'nt':
            version = subprocess.run([shutil.which('pdftotext'), '-v'], capture_output=True, text=True,
                                     encoding='utf-8', errors='replace', timeout=30)
            banner = version.stdout + version.stderr
            if 'Glyph & Cog' in banner and 'Poppler' not in banner:
                raise unittest.SkipTest('Xpdf pdftotext crashes under an isolated USERPROFILE on Windows; '
                                        'put Poppler first on PATH')

    def reread(self, card_id, retry=False):
        entry, raw = self.isle(card_id, dict(pdftotext=shutil.which('pdftotext')), retry=retry)
        return entry, (self.vault / entry['kart']).read_text(encoding='utf-8'), raw

    def captured(self, name):
        return self.vault / '📥 000-Inbox/Yakala/dosyalar' / name

    def test_mixed_pdf_warning_clears_after_repair_without_losing_other_text(self):
        full = 'Birinci satır.\nİkinci satır: tam metin korunur.\n'
        pdf = self.file('taranmış not.pdf', pdf_bytes())
        added = yakala.capture(self.vault, files=[self.file('ders.txt', full), self.file('archive.bin', b'abc'), pdf])
        for repaired in (False, True):
            if repaired:
                self.captured(pdf.name).write_bytes(pdf_bytes(True))
            entry, card, raw = self.reread(added['id'], retry=repaired)
            self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya'))
            self.assertIn(full, raw)
            self.assertEqual(pdf.name in entry.get('not', ''), not repaired)
            warning = yakala.read_card(self.vault / entry['kart'])[0].get('uyari', '')
            self.assertEqual(pdf.name in warning, not repaired)
            self.assertIn('okunmayan 1 dosya', warning)  # archive.bin stays unread, with the PDF repaired or not
            self.assertEqual('Searchable PDF words' in raw, repaired)

    def test_pdf_only_warning_and_retry_do_not_keep_old_raw_reference(self):
        added = yakala.capture(self.vault, files=[self.file('sayfa.pdf', pdf_bytes())])
        for readable, retry in ((False, False), (True, True), (False, True)):
            with self.subTest(readable=readable, retry=retry):
                self.captured('sayfa.pdf').write_bytes(pdf_bytes(readable))
                entry, card, _ = self.reread(added['id'], retry)
                self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'dosya' if readable else 'ajan-okusun'))
                self.assertEqual('sayfa.pdf' in entry.get('not', ''), not readable)
                self.assertEqual(('uyari:' in card, 'ham:' in card), (not readable, readable))

if __name__ == '__main__':
    unittest.main()
