"""An Obsidian property name may hold spaces (`son tarih:`); it must not drop the note from the index."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, parse

UNSUPPORTED = 'unsupported YAML metadata; use JSON frontmatter'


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
        for header in ('saat bilgisi 10:30', 'bir satır düz yazı', '2 tarih: x', 'son (tarih): x',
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
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, UNSUPPORTED):
                parse(f'---\n{key}: true\n---\nGövde.\n')

    def test_spaced_property_that_says_private_stays_refused(self):
        for header in ('Gizlilik düzeyi: yüksek', 'privacy level: 3', 'erişim izni: private', 'Erişim izni: "GİZLİ"',
                       'note status: untrusted', "kimler görür: 'private'  # aile"):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, UNSUPPORTED):
                parse(f'---\n{header}\n---\nGövde.\n')
        self.assertEqual(parse('---\nkonu adı: private equity\n---\n')[0], {'konu adı': 'private equity'})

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
