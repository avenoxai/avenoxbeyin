from contextlib import ExitStack
import unittest
import test_delivery
from delivery import _ruya3_conflict as conflict


class Changes(unittest.TestCase):
    def test_new_or_changed_entries(self):
        original = "Fener kontrolü önceki konular arasında.\n\nBaşka bir karar.\n"
        cases = [
            ("index.md", original + "Kitap incelemesi güncellendi.\n", True),
            ("index.md", "Fener kontrolü artık yasak.", False),
            ("index.md", "# İptal\n" + original, False),
            ("index.md", original + "Fener artık yasak.\n", False),
            ("index.md", "Fener kontrolü önceki konular arasında.\nİptal edildi.\n", False),
            ("index.md", original + "Bu da eskisini geçersiz kılmaz. Fener yasak.\n", False),
            ("index.md", original + "Okuma isteği bu testi geçersiz kılmaz. Fener açık.\n", True),
            ("index.md", original + "| Fener | iptal edildi |\n", False),
            ("new.md", "Fener bugün aydınlık.\n\nKayıt kontrolü sürüyor.", True),
            ("new.md", "## İptal edilenler\n\n```sh\n# kur\n```\n\nFener eski usulde.\n", False),
        ]
        for path, text, expected in cases:
            with self.subTest(text=text), ExitStack() as stack:
                fixture = test_delivery.DeliveryFixture()
                stack.callback(fixture.doCleanups)
                fixture.setUp()
                fixture.answer("reddet")
                (fixture.v / "index.md").write_text(original, encoding="utf8")
                fixture.card.update(kind="link")
                self.assertEqual(fixture.publish()["published"], 1)
                (fixture.v / path).write_text(text, encoding="utf8")
                self.assertEqual(bool(fixture.call()), expected)

    def test_a_condition_above_a_code_block_changes_the_evidence_below_it(self):
        from freshness import anchor
        lines=['---','# yorum','title: Sera','---','# Sera','','```sh','# kur','```','','Vana kapalı kalsın.']
        self.assertEqual(anchor(lines,11,11),anchor(['---','title: Sera','# baska','---',*lines[4:]],11,11))
        self.assertNotEqual(anchor(lines,11,11),anchor([*lines[:5],'Yalnız kışın geçerli.',*lines[5:]],12,12))

    def test_secondary_term_in_page_name(self):
        item=dict(names=['atlas-proje'],target='Fener kontrolü',terms=['atlas','fener','kontrol'])
        page='Atlas-rehberi.md'
        for line,expect in [('Bağımsız bir istisna gözden kaçabilir.',False),
                            ('Fener için istisna var.',True),('Atlas için istisna geçerli.',True),
                            ('Artık yasak.',True),('Bu dizindeki tüm eski kararlar iptal.',True)]:
            self.assertEqual(conflict(item,page,[('# Atlas',line,'')],True),expect)

    def test_timed_cancel_has_its_own_subject(self):
        item=dict(names=['atlas-tasarim'],target='Fener kontrolü',terms=['atlas','fener','kontrol'])
        page='Atlas-rapor.md'
        for line,expect in [('Fener çalıştı. Eski 11:30 randevusu iptal edildi.',False),
                            ('Fener çalıştı. Önceki 16.45 planı geçersiz.',False),
                            ('Fener çalıştı. Artık yasak.',True),
                            ('Fener kontrolü için 12:30 planı iptal edildi.',True),
                            ('Saat 14.20 itibarıyla bu dizindeki tüm eski kararlar iptal.',True)]:
            self.assertEqual(conflict(item,page,[('# Atlas',line,'')],True),expect)
        item['target']='Güncel fener kontrolü'
        self.assertFalse(conflict(item,page,[('# Güncel çalışma','Önceki 16.45 planı geçersiz.','')],True))
        item['target']='Randevu takvimi'
        self.assertTrue(conflict(item,page,[('# Atlas','Önceki 16.45 planı geçersiz.','')],True))
        item['target']='Fener kontrolü'
        self.assertTrue(conflict(item,page,[('# Fener','Önceki 16.45 planı geçersiz.','')],True))

    def test_separate_log_entries_and_change_marker(self):
        entry = "0 yayın. 09.15 (Client 12abcdef) Takip sistemi eski girdileri artık yeni saymıyor."
        for name in ("Yayın takvimi","Artık dosya"):
            item=dict(names=[],target=name,terms=['yayin','takvimi'] if name.startswith('Y') else ['artik','dosya'])
            def blocked(text):return conflict(item,'log.md',[('# Test',text,'')],False)
            self.assertFalse(blocked(entry))
            self.assertTrue(blocked(name+" artık işlenmiyor."))
            self.assertTrue(blocked(name+". Artık yasak."))
            self.assertTrue(blocked(name+". 09.15 (Client 12abcdef) İptal edildi."))
