"""Notes of one series differ only by a small number: Lab 3 and Lab 4, 3. hafta and 4. hafta."""
import unittest
from unittest import mock

from v3_strict_context_test import SearchCase

BODY = {
    'lab': '# Lab {n}\n\nLab {n} teslim tarihi ve devre raporu. Ölçümler osiloskopla alındı, sonuç tablosu {word} masasında.',
    'hafta': '# {n}. hafta\n\n{n}. hafta toplantısı: bütçe ve sevkiyat planı {word} ile konuşuldu.',
    'sprint': '# Sprint {n}\n\nSprint {n} scope and review notes, the {word} team demo.',
}
WORDS = ('lale', 'mercan', 'poyraz', 'kuvars', 'vadi', 'zeytin')


class NumberedLabelTest(SearchCase):
    def setUp(self):
        super().setUp()
        for kind, body in BODY.items():
            for n, word in enumerate(WORDS, 1):
                self.ingest(f'{kind}{n}', body.format(n=n, word=word), f'notes/{kind}-{n}.md')
        for n in range(12):
            self.ingest(f'dolgu{n}', f'Sentetik dolgu notu {n}: fatura tahsilat iade kargo palet stok sayım.')

    def test_the_note_with_the_number_asked_for_comes_first(self):
        for ask, kind in (('lab {} teslim tarihi neydi', 'lab'), ("Lab {}'ün devre raporu nerede", 'lab'),
                          ('lab-{} ölçümleri', 'lab'), ('{}. hafta toplantısında bütçe için ne dedik', 'hafta'),
                          ('hafta {} sevkiyat planı', 'hafta'), ('peki {}. hafta sevkiyat planı neydi', 'hafta'),
                          ('{}. haftada ne konuştuk', 'hafta'), ('lab {}', 'lab'), ('what is the scope of sprint {}', 'sprint')):
            for n in range(1, len(WORDS) + 1):
                prompt = ask.format(n)
                with self.subTest(prompt=prompt):
                    self.assertEqual(self.ids(prompt)[:1], [f'{kind}{n}'])

    def test_a_label_typed_as_one_word_finds_the_same_note(self):
        for n in range(1, len(WORDS) + 1):
            with self.subTest(n=n):
                self.assertEqual(self.store.retrieve(f'lab{n} teslim tarihi')['records'][0]['id'], f'lab{n}')
                self.assertEqual(self.ids(f'lab{n} teslim tarihi neydi')[:1], [f'lab{n}'])

    def test_a_number_that_no_note_has_changes_nothing(self):
        self.assertEqual(self.ids('lab 40 teslim tarihi neydi'), self.ids('lab teslim tarihi neydi'))

    def test_the_section_with_the_number_is_the_one_shown(self):
        self.ingest('ders', '# Ders planı\n\n' + '\n\n'.join(
            f'## Bölüm {n}\n\nBölüm {n} ödevi {word} konusunu işler. ' + f'Okuma parçası ve alıştırma {word}. ' * 25
            for n, word in enumerate(WORDS, 1)))
        for n, word in enumerate(WORDS, 1):
            with self.subTest(n=n):
                found = self.store.context_for('claude', f'bölüm {n} ödevi neydi', strict=True)['records']
                self.assertEqual(found[0]['id'], 'ders')
                self.assertIn(f'{word} konusunu', found[0]['text'])

    def test_a_number_alone_brings_no_note(self):
        self.ingest('liste', '# Liste\n\n1. madde: fiyat. 2. madde: teslim. 3. madde: garanti.')
        for prompt in ('1-2-3', '2', 'tamam 2', 'ok 3', 'evet 4 olsun', '1 ve 3'):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), [])

    def test_a_number_from_the_list_above_makes_no_note_certain(self):
        """Many notes speak of a "deneme", one of them of a second: "2. denemeyi sil" is still about the list on the screen."""
        for n in range(26):
            self.ingest('tabak' + chr(97 + n), f'Seramik deneme {WORDS[n % 6]} sır renk ölçü fırın raf {n + 100} tabak kase.')
        self.ingest('liste', 'İkinci fırın. 2. deneme: çatladı, raf eğrilmiş, sır akmış.')
        for prompt in ('2. denemeyi sil', '2. deneme olsun', 'deneme 2'):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), [])
        self.assertEqual(self.ids('fırında 2. deneme nasıl çatladı')[:1], ['liste'])

    def test_a_code_stays_certain_in_a_vault_that_is_full_of_it(self):
        for n in range(40):
            self.ingest('kart' + chr(97 + n % 26) + chr(97 + n // 26), f'HATA-12 kaydı {WORDS[n % 6]} rafında bekliyor, koli {n + 100}.')
        self.assertEqual([ident[:4] for ident in self.ids('HATA-12 devre raporu teslim tarihi neydi')], ['kart'] * 3)

    def test_the_section_asked_for_is_shown_though_another_one_holds_more_of_the_question(self):
        self.ingest('kitap', '# Alışkanlık kitabı\n\n' + '\n\n'.join(
            f'## Bölüm {n}\n\n{topic} anlatılıyor. ' + f'Yazar {topic} üzerine örnek veriyor, günlük hayattan hikayeler ekliyor. ' * 12
            for n, topic in enumerate(('Alışkanlık', 'Kimlik', 'İpucu', 'Çevre', 'İstek', 'Aile'), 1)))
        found = self.store.context_for('claude', 'alışkanlık kitabı bölüm 4 neydi', strict=True)['records']
        self.assertIn('Çevre anlatılıyor', found[0]['text'])

    def test_a_long_prompt_with_numbered_steps_still_finds_its_note(self):
        self.ingest('adimlar', ' '.join(f'{n}. adım: kutu.' for n in range(1, 21)))
        self.ingest('sera', 'Serada domates fidesi, damla sulama hortumu, gübre dozu ve havalandırma penceresi için karar.')
        prompt = ' '.join(f'{n}. adım: ekrandaki sonucu gözden geçir ve kısaca bildir, sonra sıradaki işe başla.' for n in range(1, 21))
        self.assertEqual(self.ids('Seradaki domates fidesi, sulama hortumu, gübre dozu ve havalandırma penceresi için ne karar vermiştik? ' + prompt), ['sera'])

    def test_the_numbered_steps_of_a_long_prompt_bring_no_other_list(self):
        self.ingest('kurulum', '# Kurulum\n\n' + ' '.join(f'{n}. adım: {word} kutusu.' for n, word in enumerate(WORDS, 1)))
        steps = ('README dosyasındaki yazım hatalarını düzelt, başlıkları sadeleştir', 'düğmenin rengini lacivert yap',
                 'hata mesajını Türkçeye çevir ve kısalt', 'testleri çalıştır, kırmızı kalanın nedenini yaz')
        prompt = 'Sırayla yap. ' + ' '.join(f'{n}. adım: {step}, sonra ekrandaki sonucu gözden geçir.' for n, step in enumerate(steps * 5, 1))
        self.assertGreater(len(prompt), 1500)
        self.assertEqual(self.ids(prompt), [])

    def test_which_numbers_belong_to_a_word(self):
        from beyin_v3_passage import _folded_identifiers
        for text, labels in (('lab 4', {'lab:4'}), ('lab-04 ve lab #5', {'lab:4', 'lab:5'}), ('lab4', {'lab:4'}),
                             ('4. hafta', {'hafta:4'}), ('peki 4. hafta', {'peki:4', 'hafta:4'}), ("hafta 12'de", {'hafta:12'}),
                             ('4 hafta surdu', set()), ('bolum 3.2', set()), ('madde 4/5', set()), ('hafta 12:30', set()),
                             ('14.30 toplanti', set()), ('1-2-3', set()), ('2026 plani', set()), ('lab 412', set())):
            with self.subTest(text=text):
                found = {(word[:3], number) for word, number in (label.split(':') for label in _folded_identifiers(text) if ':' in label)}
                self.assertEqual(found, {(word[:3], number) for word, number in (label.split(':') for label in labels)})

    def test_only_the_lines_that_hold_a_digit_are_searched_for_numbers(self):
        import beyin_v3_passage as passage
        lines = ['c++ ile yazilan sera', 'lab 4 teslim 3 ocakta, butce 18.500', 'uzun bir duz yazi satiri', 'D-68 ve 2026/481'.lower(),
                 'yine rakamsiz satir', 'plan-2026-12-03']
        with mock.patch.object(passage, '_NUMBERED', wraps=passage._NUMBERED) as numbered:
            found = passage._folded_identifiers('\n'.join(lines))
            passage._folded_identifiers('sayisiz not\nc# ornegi')
        self.assertEqual([call.args[0].split('\n') for call in numbered.findall.call_args_list], [[lines[1], lines[3], lines[5]]])
        self.assertEqual(found, {'c++', 'd68', '18.500', '2026/481', '3.oca', '3.ara', 'plan20261203'} | {label for label in found if ':' in label})
        self.assertEqual(found, set().union(*map(passage._folded_identifiers, lines)))


if __name__ == '__main__':
    unittest.main()
