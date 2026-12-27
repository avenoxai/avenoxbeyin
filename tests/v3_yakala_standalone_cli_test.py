"""Actual single-file CLI contract; no GUI/listener or distribution-policy claim (#501)."""
import json
import unittest

from v3_yakala_helpers import SCRIPTS, CopiedCliCase


class StandaloneCliTest(CopiedCliCase):
    def setUp(self):
        super().setUp()
        (self.vault / 'unrelated.md').write_bytes(b'# Unrelated\r\nKeep these bytes.\r\n')
        self.original = self.snapshot(self.vault)

    @staticmethod
    def snapshot(root):
        return {p.relative_to(root).as_posix(): p.read_bytes()
                for p in root.rglob('*') if p.is_file()}

    def reread(self, captured, *options):
        """`isle` for this card -> its entry, the card's text and the `.ham/` text."""
        row, = self.command('isle', captured['id'], *options, '--ses-yok')['kartlar']
        return (row, *((self.vault / path).read_text(encoding='utf-8') if path else ''
                       for path in (captured['path'], row.get('ham'))))

    def test_copied_cli_offline_text_capture_list_process_finish(self):
        text = 'Sentetik kaynak: bağımsız kopya çevrimdışı çalışır.'
        captured = self.command('ekle', '--metin', text, '--baslik', 'Tek dosya')
        self.assertEqual(captured['status'], 'yakalandi')
        ident = captured['id']
        card = self.vault / captured['path']
        listing = self.command('liste')
        self.assertEqual([(r['id'], r['durum']) for r in listing['kartlar']], [(ident, 'bekliyor')])
        self.assertEqual(listing['bekleyen'], 1)
        processed = self.command('isle', ident, '--ses-yok')
        self.assertEqual(processed['islenen'], 1)
        row = processed['kartlar'][0]
        self.assertEqual((row['id'], row['durum']), (ident, 'cikarildi'))
        raw = self.vault / row['ham']
        self.assertIn(text, raw.read_text(encoding='utf-8'))
        self.assertIn('visibility: private', raw.read_text(encoding='utf-8'))
        finished = self.command('bitti', ident, '--ozet', 'Sentetik inceleme tamamlandı.')
        self.assertEqual((finished['status'], finished['id']), ('islendi', ident))
        self.assertEqual(self.command('liste', '--durum', 'islendi')['kartlar'][0]['id'], ident)
        self.assertEqual(self.command('liste')['bekleyen'], 0)
        self.assertIn('Sentetik inceleme tamamlandı.', card.read_text(encoding='utf-8'))
        self.assertIn('visibility: "private"', card.read_text(encoding='utf-8'))
        for name, content in self.original.items():
            self.assertEqual((self.vault / name).read_bytes(), content)
        self.assertEqual(list(self.runner.parent.glob('*.py')), [self.runner])
        self.assertEqual(self.runner.read_bytes(), (SCRIPTS / 'beyin_v3_yakala.py').read_bytes())

    def test_file_card_keeps_valid_utf8_and_warns_about_invalid_attachment(self):
        captured = self.command('ekle', self.file('bozuk.txt', b'GIZLI-BOZUK-\xff-ICERIK'),
                                self.file('duz.txt', 'Düz geçerli içerik'),
                                self.file('bom.txt', '\ufeffBOM geçerli içerik'))
        row, card, raw = self.reread(captured)
        self.assertEqual(row['durum'], 'cikarildi')
        self.assertIn('bozuk.txt: okunamadı (UTF-8)', row['not'])
        self.assertIn('bozuk.txt: okunamadı (UTF-8)', card)
        self.assertIn('Düz geçerli içerik', raw)
        self.assertIn('BOM geçerli içerik', raw)
        for unwanted in ('\ufeff', 'GIZLI-BOZUK', '\ufffd'):
            self.assertNotIn(unwanted, raw)

        next(self.vault.rglob('bozuk.txt')).write_text('Düzeltilmiş içerik', encoding='utf-8')
        row, card, raw = self.reread(captured, '--tekrar')
        self.assertNotIn('not', row)
        self.assertNotIn('uyari:', card)
        self.assertIn('Düzeltilmiş içerik', raw)

    def test_copied_cli_keeps_the_pinned_inbox_with_a_bom_runtime_file(self):
        self.command('ekle', '--metin', 'Synthetic fallback inbox card')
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

    def test_file_card_with_only_invalid_utf8_warns_without_stale_raw_reference(self):
        captured = self.command('ekle', self.file('tek.txt', 'İlk geçerli içerik'))
        first, _, _ = self.reread(captured)
        self.assertIn('ham', first)

        next(self.vault.rglob('tek.txt')).write_bytes(b'BOZUK-\xff-ICERIK')
        row, card, _ = self.reread(captured, '--tekrar')
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'ajan-okusun'))
        self.assertIn('tek.txt: okunamadı (UTF-8)', row['not'])
        self.assertIn('tek.txt: okunamadı (UTF-8)', card)
        self.assertNotIn('ham:', card)
        self.assertNotIn('BOZUK', (self.vault / first['ham']).read_text(encoding='utf-8'))

        next(self.vault.rglob('tek.txt')).write_text('Tekrar geçerli içerik', encoding='utf-8')
        row, card, raw = self.reread(captured, '--tekrar')
        self.assertNotIn('not', row)
        self.assertNotIn('uyari:', card)
        self.assertIn('Tekrar geçerli içerik', raw)

    def test_copied_cli_help_and_empty_listing_do_not_require_available_vault(self):
        missing = self.root / 'not-mounted'
        before = self.snapshot(self.root)
        self.assertIn('ekle', self.run_cli('--help'))
        self.assertIn('--metin', self.run_cli('ekle', '--help'))
        result = json.loads(self.run_cli('--vault', str(missing), '--json', 'liste'))
        self.assertEqual(result, {'status': 'tamam', 'kartlar': [], 'bekleyen': 0})
        self.assertFalse(missing.exists())
        self.assertEqual(self.snapshot(self.root), before)


if __name__ == '__main__':
    unittest.main()
