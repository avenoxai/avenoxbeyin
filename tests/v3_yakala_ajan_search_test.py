from v3_yakala_helpers import YakalaCase, yakala

class AgentTurkishSearchTest(YakalaCase):
    def test_dotted_and_dotless_i_and_snippet_offsets(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge' / 'şehir.md').write_text(
            '# Şehir\n\nİstanbul toplantısında KALDIK; Müşteri Arşiv notu ıhlamur.\n', encoding='utf-8')
        for query in ('istanbul', 'İSTANBUL', 'kaldık', 'IHLAMUR', 'ŞEHİR', 'MÜŞTERİ ARŞİV'):
            with self.subTest(query=query):
                result = yakala._agent_note_search(self.vault, query, self.state)
                self.assertEqual([m['path'] for m in result['matches']], ['knowledge/şehir.md'])
        (self.vault / 'knowledge' / 'uzun.md').write_text('İ' * 200 + ' hedefkelime sonu\n', encoding='utf-8')
        match = yakala._agent_note_search(self.vault, 'hedefkelime', self.state)['matches'][0]
        self.assertEqual(match['path'], 'knowledge/uzun.md')
        self.assertIn('hedefkelime', match['snippet'])
