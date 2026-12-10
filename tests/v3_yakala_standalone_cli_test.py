"""Actual single-file CLI contract; no GUI/listener or distribution-policy claim (#501)."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'template/.claude/scripts/beyin_v3_yakala.py'


class StandaloneCliTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='yakala-standalone-cli-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.cwd = self.root / 'neutral'
        self.home = self.root / 'home'
        for folder in (self.vault, self.state / 'yakala', self.cwd, self.home):
            folder.mkdir(parents=True)
        self.runner = self.state / 'yakala/beyin_v3_yakala.py'
        self.runner.write_bytes(SOURCE.read_bytes())
        (self.vault / '.beyin-runtime.json').write_text(
            json.dumps({'state': str(self.state)}), encoding='utf-8')
        (self.vault / 'unrelated.md').write_bytes(b'# Unrelated\r\nKeep these bytes.\r\n')
        self.original = self.snapshot(self.vault)
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 XDG_STATE_HOME=str(self.root / 'xdg'),
                                 LOCALAPPDATA=str(self.home / 'local'), APPDATA=str(self.home / 'roaming'),
                                 PATH='', BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        self.env.pop('PYTHONPATH', None)
        self.env.pop('PYTHONHOME', None)

    @staticmethod
    def snapshot(root):
        return {p.relative_to(root).as_posix(): p.read_bytes()
                for p in root.rglob('*') if p.is_file()}

    def run_cli(self, *args):
        # -I -S excludes cwd, script directory, PYTHONPATH and installed site packages.
        result = subprocess.run([sys.executable, '-I', '-S', str(self.runner), *args],
                                cwd=self.cwd, env=self.env, capture_output=True,
                                text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def command(self, *args):
        return json.loads(self.run_cli('--vault', str(self.vault), '--json', *args))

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
        self.assertEqual(self.runner.read_bytes(), SOURCE.read_bytes())

    def test_file_card_keeps_valid_utf8_and_warns_about_invalid_attachment(self):
        bad = self.root / 'bozuk.txt'
        plain = self.root / 'duz.txt'
        bom = self.root / 'bom.txt'
        bad.write_bytes(b'GIZLI-BOZUK-\xff-ICERIK')
        plain.write_bytes('Düz geçerli içerik'.encode('utf-8'))
        bom.write_bytes(b'\xef\xbb\xbf' + 'BOM geçerli içerik'.encode('utf-8'))

        captured = self.command('ekle', str(bad), str(plain), str(bom))
        row = self.command('isle', captured['id'], '--ses-yok')['kartlar'][0]
        card = (self.vault / captured['path']).read_text(encoding='utf-8')
        raw = (self.vault / row['ham']).read_text(encoding='utf-8')

        self.assertEqual(row['durum'], 'cikarildi')
        self.assertIn('bozuk.txt: okunamadı (UTF-8)', row['not'])
        self.assertIn('bozuk.txt: okunamadı (UTF-8)', card)
        self.assertIn('Düz geçerli içerik', raw)
        self.assertIn('BOM geçerli içerik', raw)
        self.assertNotIn('\ufeff', raw)
        self.assertNotIn('GIZLI-BOZUK', raw)
        self.assertNotIn('\ufffd', raw)

        copied_bad = next(self.vault.rglob('bozuk.txt'))
        copied_bad.write_text('Düzeltilmiş içerik', encoding='utf-8')
        retried = self.command('isle', captured['id'], '--tekrar', '--ses-yok')['kartlar'][0]
        self.assertNotIn('not', retried)
        self.assertNotIn('uyari:', (self.vault / captured['path']).read_text(encoding='utf-8'))
        self.assertIn('Düzeltilmiş içerik', (self.vault / retried['ham']).read_text(encoding='utf-8'))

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
        source = self.root / 'tek.txt'
        source.write_text('İlk geçerli içerik', encoding='utf-8')
        captured = self.command('ekle', str(source))
        first = self.command('isle', captured['id'], '--ses-yok')['kartlar'][0]
        self.assertIn('ham', first)

        copied = next(self.vault.rglob('tek.txt'))
        copied.write_bytes(b'BOZUK-\xff-ICERIK')
        row = self.command('isle', captured['id'], '--tekrar', '--ses-yok')['kartlar'][0]
        card = (self.vault / captured['path']).read_text(encoding='utf-8')
        self.assertEqual((row['durum'], row['yontem']), ('cikarildi', 'ajan-okusun'))
        self.assertIn('tek.txt: okunamadı (UTF-8)', row['not'])
        self.assertIn('tek.txt: okunamadı (UTF-8)', card)
        self.assertNotIn('ham:', card)
        self.assertNotIn('BOZUK', (self.vault / first['ham']).read_text(encoding='utf-8'))

        copied.write_text('Tekrar geçerli içerik', encoding='utf-8')
        retried = self.command('isle', captured['id'], '--tekrar', '--ses-yok')['kartlar'][0]
        self.assertNotIn('not', retried)
        self.assertNotIn('uyari:', (self.vault / captured['path']).read_text(encoding='utf-8'))
        self.assertIn('Tekrar geçerli içerik', (self.vault / retried['ham']).read_text(encoding='utf-8'))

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
