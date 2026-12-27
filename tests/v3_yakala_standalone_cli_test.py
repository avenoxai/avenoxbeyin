"""Actual single-file CLI contract; no GUI/listener or distribution-policy claim (#501)."""
import json
import unittest

from v3_package_helpers import snapshot
from v3_yakala_helpers import CopiedCliCase, yakala

class StandaloneCliTest(CopiedCliCase):
    def test_copied_cli_offline_text_capture_list_process_finish(self):
        (self.vault / 'unrelated.md').write_bytes(b'# Unrelated\r\nKeep these bytes.\r\n')
        original = snapshot(self.vault)
        text = 'Sentetik kaynak: bağımsız kopya çevrimdışı çalışır.'
        captured = self.command('ekle', '--metin', text, '--baslik', 'Tek dosya')
        ident, card = captured['id'], self.vault / captured['path']
        listing = self.command('liste')
        self.assertEqual([(r['id'], r['durum']) for r in listing['kartlar']], [(ident, 'bekliyor')])
        row, = self.command('isle', ident, '--ses-yok')['kartlar']
        raw = (self.vault / row['ham']).read_text(encoding='utf-8')
        self.assertEqual((row['id'], row['durum']), (ident, 'cikarildi'))
        self.assertIn(text, raw)
        self.assertIn('visibility: private', raw)
        finished = self.command('bitti', ident, '--ozet', 'Sentetik inceleme tamamlandı.')
        self.assertEqual((finished['status'], finished['id']), ('islendi', ident))
        done = self.command('liste', '--durum', 'islendi')
        self.assertEqual((done['kartlar'][0]['id'], done['bekleyen']), (ident, 0))
        self.assertIn('Sentetik inceleme tamamlandı.', card.read_text(encoding='utf-8'))
        self.assertIn('visibility: "private"', card.read_text(encoding='utf-8'))
        self.assertLessEqual(original.items(), snapshot(self.vault).items())

    def test_copied_cli_keeps_the_pinned_inbox_with_a_bom_runtime_file(self):
        yakala.capture(self.vault, text='Synthetic fallback inbox card', state=self.state)
        custom = self.vault / 'custom-cards'
        custom.mkdir()
        (self.state / 'yakala.json').write_text(json.dumps({'klasor': custom.name}), encoding='utf-8')
        selected = self.command('ekle', '--metin', 'Synthetic pinned inbox card')
        plain = self.command('liste')
        self.assertEqual([card['id'] for card in plain['kartlar']], [selected['id']])

        pin = self.vault / '.beyin-runtime.json'
        bom_pin = b'\xef\xbb\xbf' + pin.read_bytes()
        pin.write_bytes(bom_pin)
        self.assertEqual(self.command('liste'), plain)
        self.assertEqual(pin.read_bytes(), bom_pin)

    def test_copied_cli_help_and_empty_listing_do_not_require_available_vault(self):
        missing = self.root / 'not-mounted'
        before = snapshot(self.root)
        self.assertIn('--metin', self.run_cli('ekle', '--help'))
        self.assertNotRegex(self.run_cli('--help'), r'(?m)^    (dinle|_ajan-worker|_ajan-mcp)\b')
        result = json.loads(self.run_cli('--vault', str(missing), '--json', 'liste'))
        self.assertEqual(result, {'status': 'tamam', 'kartlar': [], 'bekleyen': 0})
        self.assertFalse(missing.exists())
        self.assertEqual(snapshot(self.root), before)

class AttachmentEncodingTest(CopiedCliCase):
    def test_mixed_then_all_invalid_then_repaired(self):
        files = [self.file('bozuk.txt', b'BOZUK-\xff-ICERIK'), self.file('duz.txt', 'Düz içerik'),
                 self.file('bom.txt', '\ufeffBOM içerik')]
        saved = self.command('ekle', *files)
        card = self.vault / saved['path']
        first, raw = self.isle(saved['id'])
        for folder in (yakala.RAW, yakala.FILES):
            self.assertEqual((card.parent / folder / '.gitignore').read_bytes(), b'*\n')
        self.assertIn('Düz içerik', raw)
        self.assertIn('BOM içerik', raw)
        for unwanted in ('\ufeff', 'BOZUK', '\ufffd'):
            self.assertNotIn(unwanted, raw)
        for path in self.vault.rglob('*.txt'):
            path.write_bytes(b'BOZUK-\xff')
        bad, _ = self.isle(saved['id'], retry=True)
        self.assertEqual((bad['durum'], bad['yontem']), ('cikarildi', 'ajan-okusun'))
        for entry in (first, bad):
            self.assertIn('bozuk.txt: okunamadı (UTF-8)', entry['not'])
        self.assertIn('bozuk.txt: okunamadı (UTF-8)', card.read_text(encoding='utf-8'))
        self.assertNotIn('ham:', card.read_text(encoding='utf-8'))
        self.assertEqual((self.vault / first['ham']).read_text(encoding='utf-8'), raw)
        for path in self.vault.rglob('*.txt'):
            path.write_text('Düzeltilmiş içerik', encoding='utf-8')
        row, raw = self.isle(saved['id'], retry=True)
        self.assertNotIn('not', row)
        self.assertNotIn('uyari:', card.read_text(encoding='utf-8'))
        self.assertIn('Düzeltilmiş içerik', raw)

if __name__ == '__main__':
    unittest.main()
