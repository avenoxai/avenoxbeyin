"""Turkish possessive buffer-n and instrumental case endings in single-name passage requests."""
import unicodedata
import unittest

from tests import v3_passage_test

passage = v3_passage_test.passage


class NamedRequestTurkishCasesTest(v3_passage_test.Vault):
    def seed(self, key, name, body=None, **fields):
        text = body if body is not None else f'{name} hakkında alınan kararlar burada tutulur.'
        return self.ingest(key, text, f'notes/{key}.md', title=f'{name} özeti', **fields)

    def test_possessive_buffer_n_and_instrumental_suffixes_return_the_named_note(self):
        cases = (
            ('plan_acc', 'İstanbulPlanı', "İstanbulPlanı'nı kısaca açıkla"),
            ('ozet_acc', 'KasaÖzeti', "KasaÖzeti'ni göster"),
            ('rapor_loc', 'YılRaporu', "YılRaporu'nda neler var"),
            ('ozet_loc', 'BütçeÖzeti', "BütçeÖzeti'nde ne var"),
            ('plan_dat', 'AnkaraPlanı', "AnkaraPlanı'na geçelim"),
            ('rapor_abl', 'AnkaraRaporu', "AnkaraRaporu'ndan bilgi ver"),
            ('ozet_abl', 'HaftaÖzeti', "HaftaÖzeti'nden bilgi ver"),
            ('plan_ins', 'AtlasPlanı', "AtlasPlanı'yla devam edelim"),
            ('kasa_ins', 'KasaDefteri', "KasaDefteri'yle ilgili bilgi ver"),
            ('menu_acc', 'HesapMenüsü', "HesapMenüsü'nü açıklar mısın?"),
            ('dosya_dat', 'GörevListesi', "GörevListesi'ne bak"),
            ('pano_acc', 'ProjePanosu', "ProjePanosu'nu anlat"),
        )
        for key, name, query in cases:
            with self.subTest(query=query):
                self.seed(key, name)
                context = self.strict(query)
                self.assertEqual([r['id'] for r in context['records']], [key])
                self.assertIn(name, context['records'][0]['text'])

    def test_inflected_possessive_name_inside_note_body_matches_plain_and_nfd_query(self):
        examples = (
            ('loc_a', 'ProjePlanı', "ProjePlanı'nda"),
            ('loc_e', 'OturumÖzeti', "OturumÖzeti’nde."),
            ('abl_a', 'GörevTablosu', "GörevTablosu'ndan"),
            ('abl_e', 'KararListesi', "KararListesi’nden"),
            ('acc_i', 'BütçeKalemi', "BütçeKalemi'ni"),
            ('dat_a', 'HedefKlasörü', "HedefKlasörü'ne"),
            ('ins_a', 'SistemHaritası', "SistemHaritası'yla"),
        )
        for key, name, surface in examples:
            with self.subTest(surface=surface):
                self.seed(key, name, body=f'Güncel kayıt {surface} yer alıyor.')
                context = self.strict(unicodedata.normalize('NFD', f'{name} kısaca açıkla'))
                self.assertEqual([r['id'] for r in context['records']], [key])

    def test_uppercase_and_mixed_case_suffix_on_acronym_matches(self):
        self.seed('bus', 'İETT', body="Rota bilgisi İETT'YE göre güncellendi.")
        self.assertEqual(self.sources("İETT'YE kısaca açıkla"), ['notes/bus.md'])
        self.assertEqual(self.sources("İETT'NİN kısaca açıkla"), ['notes/bus.md'])
        self.assertEqual(self.sources("İETT'NDEN bilgi ver"), ['notes/bus.md'])

    def test_unrecognized_and_compound_suffixes_still_rejected(self):
        self.assertIsNone(passage._requested_name("KasaÖzeti'ndenmiş kısaca açıkla"))
        self.assertIsNone(passage._requested_name("KasaÖzeti'ndeki kısaca açıkla"))
        self.assertIsNone(passage._requested_name("KasaÖzeti'unknown kısaca açıkla"))
        self.assertIsNone(passage._requested_name("API'nin-değeri kısaca açıkla"))


if __name__ == '__main__':
    unittest.main()
