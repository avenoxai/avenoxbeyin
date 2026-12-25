"""The installer's paragraph in Kurallar.md is not a rule: agents add rules below it and leave it there."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_companion import STARTERS, excerpt

STARTER = STARTERS['Kurallar.md']
RULE = '- 2026-12-26 (kullanıcı): Commit mesajlarını her projede Türkçe yaz.\n'


class RulesGuideTest(unittest.TestCase):
    def test_the_opening_shows_the_rules_without_no_rule_recorded_yet(self):
        for text in (STARTER + '\n' + RULE, (STARTER + '\n' + RULE).replace('\n', '\r\n')):
            with self.subTest(crlf='\r' in text):
                shown = excerpt('Kurallar.md', text)
                self.assertIn(RULE.strip(), shown)
                self.assertIn('# Kullanıcının düzeltmeleri', shown)
                self.assertNotIn('Henüz kaydedilmiş bir düzeltme yok', shown)

    def test_the_paragraph_stays_while_there_is_no_rule(self):
        self.assertEqual(excerpt('Kurallar.md', STARTER), STARTER)

    def test_a_rule_typed_on_the_same_line_is_kept(self):
        text = STARTER.rstrip('\n') + ' Ayrıca fiyatları KDV dahil yaz.\n' + RULE
        self.assertIn('Ayrıca fiyatları KDV dahil yaz.', excerpt('Kurallar.md', text))

    def test_the_line_goes_alone_and_only_for_a_real_rule(self):
        above = '- [kapsam: baska] X\n' + STARTER.split('\n')[2] + '\n\nGenel: kısa yaz.\n'
        self.assertIn('Genel: kısa yaz.', excerpt('Kurallar.md', above, project='bizim'))
        for text in ('<!-- beyin:rules-order=latest -->\n' + STARTER, STARTER + '\n---\n'):
            self.assertIn('Henüz kaydedilmiş bir düzeltme yok', excerpt('Kurallar.md', text))

    def test_a_users_own_sentence_is_kept(self):
        own = '# Kurallar\n\nHenüz kaydedilmiş bir düzeltme yok. Ayşe ile konuşunca yazacağım.\n\n' + RULE
        self.assertEqual(excerpt('Kurallar.md', own), own)


if __name__ == '__main__':
    unittest.main()
