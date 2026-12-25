import unittest
import test_delivery
class Changes(unittest.TestCase):
    def setUp(self):
        self.f=f=test_delivery.Delivery()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.answer('reddet')
        self.idx=f.v/'index.md'
        self.idx.write_text('Fener kontrolü önceki konular arasında.\n\nBaşka bir karar.\n',encoding='utf8')
        f.card.update(kind='link')
        self.assertEqual(f.publish()['published'],1)
    def test_other_row(self):
        with self.idx.open('a',encoding='utf8') as w:w.write('Kitap incelemesi güncellendi.\n')
        self.assertTrue(self.f.call())
    def test_changed_line(self):
        self.idx.write_text('Fener kontrolü artık yasak.',encoding='utf8')
        self.assertFalse(self.f.call())
    def test_changed_heading(self):
        self.idx.write_text('# İptal\nFener kontrolü önceki konular arasında.\n\nBaşka bir karar.\n',encoding='utf8')
        self.assertFalse(self.f.call())
    def test_single_word(self):
        with self.idx.open('a',encoding='utf8') as w:w.write('Fener artık yasak.\n')
        self.assertFalse(self.f.call())
    def test_multiline(self):
        self.idx.write_text('Fener kontrolü önceki konular arasında.\nİptal edildi.\n',encoding='utf8')
        self.assertFalse(self.f.call())
    def test_nonadjacent(self):
        (self.f.v/'new.md').write_text('Fener bugün aydınlık.\n\nKayıt kontrolü sürüyor.',encoding='utf8')
        self.assertTrue(self.f.call())


    def test_a_comment_in_code_does_not_hide_the_heading_above_it(self):
        (self.f.v/'new.md').write_text('## İptal edilenler\n\n```sh\n# kur\n```\n\nFener eski usulde.\n',encoding='utf8')
        self.assertFalse(self.f.call())
    def test_a_condition_above_a_code_block_changes_the_evidence_below_it(self):
        from freshness import anchor
        lines=['---','# yorum','title: Sera','---','# Sera','','```sh','# kur','```','','Vana kapalı kalsın.']
        self.assertEqual(anchor(lines,11,11),anchor(['---','title: Sera','# baska','---',*lines[4:]],11,11))
        self.assertNotEqual(anchor(lines,11,11),anchor([*lines[:5],'Yalnız kışın geçerli.',*lines[5:]],12,12))
    def test_direct_rule_after_disclaimer(self):
        with self.idx.open('a',encoding='utf8') as w:w.write('Bu da eskisini geçersiz kılmaz. Fener yasak.\n')
        self.assertFalse(self.f.call())
    def test_exception_in_other_room(self):
        with self.idx.open('a',encoding='utf8') as w:w.write('Okuma isteği bu testi geçersiz kılmaz. Fener açık.\n')
        self.assertTrue(self.f.call())
    def test_table_revoked(self):
        with self.idx.open('a',encoding='utf8') as w:w.write('| Fener | iptal edildi |\n')
        self.assertFalse(self.f.call())

    def test_secondary_term_in_page_name(self):
        from delivery import _ruya3_conflict as conflict
        item=dict(names=['atlas-proje'],target='Fener kontrolü',terms=['atlas','fener','kontrol'])
        page='Atlas-rehberi.md'
        for line,expect in [('Bağımsız bir istisna gözden kaçabilir.',False),
                            ('Fener için istisna var.',True),('Atlas için istisna geçerli.',True),
                            ('Artık yasak.',True),('Bu dizindeki tüm eski kararlar iptal.',True)]:
            self.assertEqual(conflict(item,page,[('# Atlas',line,'')],True),expect)

    def test_timed_cancel_has_its_own_subject(self):
        from delivery import _ruya3_conflict as conflict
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
        from delivery import _ruya3_conflict as conflict
        entry = "0 yayın. 09.15 (Client 12abcdef) Takip sistemi eski girdileri artık yeni saymıyor."
        for name in ("Yayın takvimi","Artık dosya"):
            item=dict(names=[],target=name,terms=['yayin','takvimi'] if name.startswith('Y') else ['artik','dosya'])
            def blocked(text):return conflict(item,'log.md',[('# Test',text,'')],False)
            self.assertFalse(blocked(entry))
            self.assertTrue(blocked(name+" artık işlenmiyor."))
            self.assertTrue(blocked(name+". Artık yasak."))
            self.assertTrue(blocked(name+". 09.15 (Client 12abcdef) İptal edildi."))
