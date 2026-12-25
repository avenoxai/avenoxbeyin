"""An Obsidian property name may hold spaces (`son tarih:`); it must not drop the note from the index."""

import json
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, parse

UNSUPPORTED = r'unsupported YAML metadata: line \d+; write it as `name: value`'
UNCLEAR = r'unsupported YAML metadata: line \d+ may mean that this note is private or untrusted; write .visibility: private.'


class SpacedPropertyTest(unittest.TestCase):
    def test_spaced_names_read_like_the_same_json_key(self):
        for header, expected in (
                ('son tarih: 2027-01-15', {'son tarih': '2027-01-15'}),
                ('Ödeme günü 2: 5', {'Ödeme günü 2': 5}),
                ('due date:', {'due date': None}),
                ('ilgili kişiler:\n  - Ayşe\n  - "Can"', {'ilgili kişiler': ['Ayşe', 'Can']}),
                ('ek bilgi:\n  oda: 3', {'ek bilgi': {'oda': 3}}),
                ('toplantı notu: saat 10: salon', {'toplantı notu': 'saat 10: salon'})):
            with self.subTest(header=header):
                metadata, body = parse(f'---\n{header}\n---\nGövde.\n')
                self.assertEqual((metadata, body), (expected, 'Gövde.\n'))
                self.assertEqual(parse(f'---\n{json.dumps(expected)}\n---\nGövde.\n')[0], expected)

    def test_text_that_is_not_a_property_stays_refused(self):
        for header in ('saat bilgisi 10:30', 'bir satır düz yazı', '2 tarih: x', 'son, tarih: x',
                       'son tarih : x', 'son\ttarih: x'):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, UNSUPPORTED):
                parse(f'---\n{header}\n---\nGövde.\n')
        with self.assertRaisesRegex(ValueError, 'unsupported YAML metadata: line 3 repeats the field of line 2;'):
            parse('---\nson tarih: a\nson tarih: b\n---\nGövde.\n')

    def test_spaced_name_with_a_privacy_or_trust_word_stays_refused(self):
        # Such a key is no gate, and the note was never indexed: an update must not open it.
        for key in ('is private', 'Gizli not', 'GİZLİ NOT', 'note visibility', 'trust level', 'not trusted',
                    'untrusted source', 'remote allowed', 'Remote  Allowed', 'is-private note',
                    'my remote_allowed flag'):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, UNCLEAR):
                parse(f'---\n{key}: true\n---\nGövde.\n')

    def test_spaced_property_that_says_private_stays_refused(self):
        for header in ('Gizlilik düzeyi: yüksek', 'privacy level: 3', 'erişim izni: private', 'Erişim izni: "GİZLİ"',
                       'note status: untrusted', "kimler görür: 'private'  # aile"):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, UNCLEAR):
                parse(f'---\n{header}\n---\nGövde.\n')
        self.assertEqual(parse('---\nkonu adı: private equity\n---\n')[0], {'konu adı': 'private equity'})

    def test_no_other_way_to_say_private_or_untrusted_opens_a_note(self):
        # Every one of these notes was refused before spaced names were read.
        for header in ('erişim izni:\n  - private', 'erişim izni: [internal, "GİZLİ"]', 'etiket listesi: ["#private", ev]',
                       'etiket listesi:\n  - gizli/aile', 'not durumu: [untrusted]', 'erişim izni: private, aile',
                       'erişim izni: Private.', 'erişim izni: "#gizli"', 'erişim izni: {{private}}',
                       'erişim izni: "\\u0070rivate"', 'erişim izni: priv\u200bate', 'erişim izni: ｐrivate', 'erişim izni: özel',
                       'ek bilgi:\n  gizli: true', 'ek bilgi:\n  durum: private', 'ek bilgi:\n  kimler: [private]',
                       'ek bilgi:\n  private:', 'ｐrivate note: true', 'gizlidir bu: evet', 'güvenilmez kaynak: evet',
                       'trustworthy source: no', 'remoteallowed bu: false', 'confidential note: 1', 'hassas bilgi: var',
                       'Özel not: evet', 'kişisel not: true', 'not public: true', 'public mi: hayır', 'paylaşım izni: yok',
                       'access level: none', 'sensitivity level: high', 'Uzak gönderim: hayır', 'web e gönderme: yok',
                       'remote upload: false', 'erişim izni: kişiye özel', 'erişim izni: ["Kişiye  Özel"]',
                       'son tarih: x\nerişim izni: [private]'):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, 'unsupported YAML metadata'):
                parse(f'---\n{header}\n---\nGövde.\n')
        for header in ('özel gün: 2027-05-01', 'kişisel gelişim: kitap listesi', 'güvenlik kodu yeri: çekmece',
                       'erişim izni: herkes', 'public url: https://example.com', 'konu listesi: [private equity, ev]',
                       'konu adı: private equity', 'özel gün: 5 Mayıs', 'proje adı: Özel Okul Sitesi', 'Uzak gönderim: evet',
                       'web e gönderme: var', 'gönderim tarihi: 2027-01-15', 'remote work: Salı', 'upload date: 2027-01-15',
                       'hediye türü: kişiye özel kupa'):
            with self.subTest(header=header):
                self.assertEqual(len(parse(f'---\n{header}\n---\nGövde.\n')[0]), 1)

    def assert_kept_out(self, note):
        try:
            self.assertEqual(parse(note)[0].get('visibility'), 'private')
        except ValueError as exc:
            self.assertRegex(str(exc), 'unsupported YAML metadata')

    def test_decomposed_names_read_like_the_composed_ones(self):
        nfd = lambda text: unicodedata.normalize('NFD', text)
        header = 'görev: rapor\nbütçe: 4.5\nson görüşme: 2027-01-15\nkişiler:\n  - Ayşe\nölçü:\n  ağırlık: 3'
        expected = {'görev': 'rapor', 'bütçe': 4.5, 'son görüşme': '2027-01-15', 'kişiler': ['Ayşe'], 'ölçü': {'ağırlık': 3}}
        metadata, body = parse(nfd(f'---\n{header}\n---\nGövde.\n'))
        self.assertEqual((metadata, body), ({nfd(key): [nfd('Ayşe')] if key == 'kişiler' else {nfd('ağırlık'): 3}
                                             if key == 'ölçü' else value for key, value in expected.items()}, nfd('Gövde.\n')))
        # Refused before, so what says "private" stays out: private, or still refused.
        for header in ('özel not: evet', 'özel: evet', 'görünürlük: gizli', 'GİZLİ: true', 'erişim: private'):
            with self.subTest(header=header):
                self.assert_kept_out(nfd(f'---\n{header}\n---\nGövde.\n'))

    def test_no_decomposed_way_to_say_private_opens_a_note(self):
        nfd = lambda text: unicodedata.normalize('NFD', text)
        for header in (  # `KİŞİSEL`.lower() leaves an i with a dot that has no composed form
                'KİŞİSEL: evet'.lower(), 'ERİŞİM: private'.lower(), 'İZİN: yok'.lower(),
                'meta:\n  ' + 'GİZLİ: evet'.lower(), 'meta:\n  ' + 'VİSİBİLİTY: private'.lower(),
                'izinler:\n  ' + nfd('özel: evet'), 'paylasim:\n  ' + nfd('görünürlük: gizli'),
                'x:\n  a: b\n  ' + nfd('güvenilir: hayır'), nfd('görev: x') + '\nözel: evet',
                nfd('görev: x') + '\nrepo:\n  private: true'):
            with self.subTest(header=ascii(header)):
                self.assert_kept_out(f'---\n{header}\n---\nGövde.\n')
        for header in ('visibility: internal\ntrust: verified\ngörev: x', 'private: false\nölçü:\n  ağırlık: 3'):
            with self.subTest(header=header):
                self.assertNotEqual(parse(nfd(f'---\n{header}\n---\nGövde.\n'))[0].get('visibility'), 'private')
        self.assertEqual(parse(nfd('---\ngörev: x\ngizli: evet\n---\nGövde.\n'))[0]['visibility'], 'private')

    def test_a_decomposed_name_about_privacy_keeps_the_note_out_whatever_its_value(self):
        # 3.33.0 and 3.34.0 refused every decomposed name, so these notes were never in the context.
        for row in ('özel: çok gizli', 'görünürlük: hidden', 'kişiye özel: high', 'erişim: engellendi', 'erişim izni:',
                    'görünürlük:\n  - no', 'görev:\n  erişim: low', 'sır: evet\ngörev: x', 'kimler görebilir: yalnız ben',
                    'saklı: evet\ngörev: x', 'şahsi: evet', 'yalnız ben: evet\ngörev: x', 'kimler görür: yalnız ben',
                    'görünmesin: evet', 'iç kullanım: evet', 'kısıtlı: evet\ngörev: x', 'ifşa: hayır'):
            with self.subTest(row):
                self.assert_kept_out(unicodedata.normalize('NFD', f'---\ntitle: Bir\n{row}\n---\n') + 'Gövde.\n')
        self.assertEqual(len(parse(unicodedata.normalize('NFD', '---\ngörev: ev\nbaşlık: çok gizli\n---\n'))[0]), 2)

    def test_a_value_that_speaks_of_privacy_keeps_a_newly_readable_note_out(self):
        for row in ('isPrivate: true', 'herkese açık: yalnız ben', 'kişisel: sadece ben', 'paylaşım: kimseyle',
                    'özel not: restricted', 'not: bu not özeldir'):
            for beside in ('tags: #ev', 'up: [[Ana]]', 'id: 2024', 'Fiyat (TL): 3'):
                with self.subTest(row=row, beside=beside):
                    self.assert_kept_out(f'---\n{row}\n{beside}\n---\nGövde.\n')
        for row in ('durum: çok gizli', 'not: Bu not gizli.', 'tags: gizli-not', 'sınıf: mahrem', 'durum: 🔒', 'isPrivate: true'):
            with self.subTest(decomposed=row):
                self.assert_kept_out(unicodedata.normalize('NFD', f'---\ngörev: a\n{row}\n---\n') + 'Gövde.\n')

    def test_the_same_name_composed_and_decomposed_is_one_repeated_field(self):
        decomposed = unicodedata.normalize('NFD', 'görev: 2')
        for rows in (['görev: 1', 'a: b', decomposed], [decomposed, 'a: b', 'görev: 1']):
            with self.subTest(rows=ascii(rows)), self.assertRaisesRegex(ValueError, 'line 4 repeats the field of line 2'):
                parse('---\n' + '\n'.join(rows) + '\n---\nGövde.\n')
        with self.assertRaisesRegex(ValueError, 'unsupported YAML metadata'):
            parse(f'---\nm:\n  görev: 1\n  {decomposed}\n---\nGövde.\n')

    def test_a_note_refused_before_is_read_after_the_update_without_an_edit(self):
        import beyin_v3_sync as sync
        with tempfile.TemporaryDirectory() as root:
            vault, state = Path(root).resolve() / 'vault', Path(root).resolve() / 'state'
            vault.mkdir()
            note = vault / 'kira.md'
            note.write_text('---\nson tarih: 2027-01-15\n---\nKira sözleşmesi uzatıldı.\n', encoding='utf-8')
            before = note.stat()
            with patch.object(sync, '_spaced_property', return_value=None), \
                    patch.object(sync, '_odd_property', return_value=None):  # what 3.31.0 reads
                for _ in range(2):  # twice, so that anything a sync remembers is settled
                    result = SyncEngine(vault, state).sync()
                    self.assertEqual((result['status'], result['indexed']), ('degraded', 0))
            result = SyncEngine(vault, state).sync()
            self.assertEqual((result['status'], result['indexed'], result['warnings']), ('succeeded', 1, []))
            self.assertEqual((note.stat().st_mtime_ns, note.stat().st_size), (before.st_mtime_ns, before.st_size))

    def test_note_with_a_spaced_property_is_indexed(self):
        with tempfile.TemporaryDirectory() as root:
            vault = Path(root) / 'vault'
            vault.mkdir()
            (vault / 'kira.md').write_text(
                '---\nson tarih: 2027-01-15\n---\n# Kira\n\nKira sözleşmesi iki yıl uzatıldı.\n', encoding='utf-8')
            engine = SyncEngine(vault, Path(root) / 'state')
            result = engine.sync()
            self.assertEqual((result['status'], result['indexed'], result['warnings']), ('succeeded', 1, []))


if __name__ == '__main__':
    unittest.main()
