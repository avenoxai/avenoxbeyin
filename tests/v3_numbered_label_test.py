"""Notes of one series differ only by a small number: Lab 3 and Lab 4, 3. hafta and 4. hafta."""
import random
import unittest
from unittest import mock

from v3_strict_context_test import SearchCase
import beyin_v3_passage
import beyin_v3_search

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
                          ('{}. hafta toplantısında ne karar almıştık', 'hafta'),
                          ('hafta {} sevkiyat planı', 'hafta'), ('what is the scope of sprint {}', 'sprint')):
            for n in range(1, len(WORDS) + 1):
                prompt = ask.format(n)
                with self.subTest(prompt=prompt):
                    self.assertEqual(self.ids(prompt)[:1], [f'{kind}{n}'])

    def test_a_label_typed_as_one_word_finds_the_same_note(self):
        for n in range(1, len(WORDS) + 1):
            with self.subTest(n=n):
                self.assertEqual(self.store.retrieve(f'lab{n} teslim tarihi')['records'][0]['id'], f'lab{n}')

    def test_a_number_that_no_note_has_changes_nothing(self):
        self.assertEqual(self.ids('lab 40 teslim tarihi neydi'), self.ids('lab teslim tarihi neydi'))

    def test_beside_the_name_of_a_project_the_number_picks_the_note(self):
        for word, last in (('faz', 8), ('tur', 4)):  # up to five notes are asked for by a word of their name
            for n in range(1, last + 1):
                self.ingest(f'{word}{n}', f'# {word.title()} {n}\n\n{word.title()} {n} kapsamı ve teslim takvimi.',
                            f'projects/defne/{word}-{n}.md', project='defne')
        self.ingest('fatura', 'Kalemler ve tutarlar.', 'projects/defne/fatura.md', project='defne')
        for prompt, first in (('defne faz 2', ['faz2']), ('faz 7 kapsamı', ['faz7']), ('defne tur 4', ['tur4']),
                              ('defne fatura 3', ['fatura'])):  # asked for by its name, with a number it does not have
            with self.subTest(prompt=prompt):
                found = self.store.context_for('claude', prompt, project='defne', strict=True)['records']
                self.assertEqual([r['id'] for r in found[:1]], first)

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
        self.ingest('kutu', 'Tamam 2 kutu geldi, evet 4 tane daha var.')
        for prompt in ('1-2-3', '2', 'tamam 2', 'ok 3', 'evet 4 olsun', '1 ve 3', 'tamam 2 demiştik'):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), [])
        self.assertEqual(beyin_v3_search._question('evet 2', None, True)[0], {})  # a yes needs no search
        self.ingest('defne', 'Defne 2 için ekip kuruldu.', 'projects/defne/ekip.md', project='defne')
        self.assertEqual(self.store.context_for('claude', 'defne 2', project='defne', strict=True)['records'], [])

    def test_the_number_in_a_command_brings_no_note(self):
        parts = ('madde', 'adım', 'bölüm', 'faz')
        for part in parts:
            self.ingest(part, '\n'.join(f'{part.title()} {n}: ' + f'{word} sevkiyat bütçe. ' * 6
                                        for n, word in enumerate(WORDS, 1)))
        for ask in ('{}{} yap', '{}{} kısalt', '{}{} hata verdi', 'tamam {}{} geçelim'):
            for part in parts:
                with self.subTest(ask=ask, part=part):
                    self.assertEqual(self.ids(ask.format('3. ', part)), self.ids(ask.format('', part)))

    def test_a_number_loses_no_note_and_a_command_gains_none(self):
        """The same questions with and without the labels, in a vault of random words."""
        rng = random.Random(4)
        words = 'sensör kablo ölçüm devre motor pil ekran dosya tablo grafik akım direnç modül sunum toplantı ekip kira palet'.split()
        text = lambda least, most: ' '.join(rng.choice(words) for _ in range(rng.randint(least, most)))
        labels = ('deney', 'madde', 'ünite', 'kat')
        notes = {f'{label}{n}': f'# {label.title()} {n}\n\n{label.title()} {n} {text(5, 60)}'
                 for label in labels[:2] for n in range(1, 8)}
        notes |= {f'{label}ler': '# Liste\n\n' + '\n\n'.join(f'{n}. {label}: {text(5, 60)}' for n in range(1, 10))
                  for label in labels[2:]}
        notes |= {f'not{n}': f'Not {text(10, 60)}' for n in range(20)}
        commands = ('{} {} yap', '{} {} kısmını düzelt', '{} {} {} ekle', '{1} {0} sil', '{} ile {} {} için {} yaz')
        questions = ('{} {} neydi', '{} için {} konusunda ne karar almıştık', '{} {} {} ne zamandı')
        asked = [(form in commands, form.format(rng.choice(('{0} {1}', '{1}. {0}')).format(rng.choice(labels), rng.randint(1, 9)),
                                                *(rng.choice(words) for _ in range(3)))) for form in (commands + questions) * 25]

        def answers(state):
            self.store = type(self.store)(self.state / state, self.vault)
            self.addCleanup(self.store.close)
            for ident, body in notes.items():
                self.ingest(ident, body)
            return [bool(self.ids(prompt)) for _, prompt in asked]
        with (mock.patch.object(beyin_v3_passage, 'numbered_labels', lambda folded: set()),
              mock.patch.object(beyin_v3_search, 'numbered_labels', lambda folded: set())):
            before = answers('before')
        for (command, prompt), without, found in zip(asked, before, answers('after')):
            with self.subTest(prompt=prompt):
                self.assertIn((without, found), {(found, found), (False, not command)})

    def test_the_numbered_steps_of_a_long_prompt_bring_no_other_list(self):
        self.ingest('kurulum', '# Kurulum\n\n' + ' '.join(f'{n}. adım: {word} kutusu.' for n, word in enumerate(WORDS, 1)))
        steps = ('README dosyasındaki yazım hatalarını düzelt, başlıkları sadeleştir', 'düğmenin rengini lacivert yap',
                 'hata mesajını Türkçeye çevir ve kısalt', 'testleri çalıştır, kırmızı kalanın nedenini yaz')
        prompt = 'Sırayla yap. ' + ' '.join(f'{n}. adım: {step}, sonra ekrandaki sonucu gözden geçir.' for n, step in enumerate(steps * 5, 1))
        self.assertGreater(len(prompt), 1500)
        for prompt in (prompt, prompt + ' Dün böyle konuşmuştuk.'):
            self.assertEqual(self.ids(prompt), [])

    def test_which_numbers_belong_to_a_word(self):
        from beyin_v3_passage import numbered_labels
        for text, labels in (('lab 4', {'lab:4'}), ('lab-04 ve lab #5', {'lab:4', 'lab:5'}), ('lab4', {'lab:4'}),
                             ('4. hafta', {'hafta:4'}), ("hafta 12'de", {'hafta:12'}),
                             ('4 hafta surdu', set()), ('bolum 3.2', set()), ('madde 4/5', set()), ('hafta 12:30', set()),
                             ('14.30 toplanti', set()), ('1-2-3', set()), ('2026 plani', set()), ('lab 412', set())):
            with self.subTest(text=text):
                found = {(word[:3], number) for word, number in (label.split(':') for label in numbered_labels(text))}
                self.assertEqual(found, {(word[:3], number) for word, number in (label.split(':') for label in labels)})


if __name__ == '__main__':
    unittest.main()
