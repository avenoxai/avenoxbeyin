#!/usr/bin/env python3
"""Turkish suffix folding in retrieval: synthetic local vaults only, no network."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_passage as passage
import beyin_v3_passage_store as passage_store

# (root as a note writes it, inflected form as a user types it). Both directions must retrieve.
PAIRS = (
    ('fark', 'farkı'), ('not', 'notlar'), ('rapor', 'raporlardan'), ('proje', 'projede'),
    ('kütüphane', 'kütüphanesi'), ('toplantı', 'toplantıda'), ('dükkan', 'dükkanında'),
    ('çoban', 'çobanın'), ('yayın', 'yayında'), ('kartal', 'kartalların'),
    ('berber', 'berberlerin'), ('köşe', 'köşelerde'), ('şişe', 'şişeden'),
    ('çatal', 'çatallarda'), ('kitap', 'kitaplar'), ('karar', 'kararı'),
    ('durum', 'durumu'), ('sunucu', 'sunucularda'), ('araba', 'arabanın'),
    ('neden', 'nedenleri'), ('kapı', 'kapısında'), ('orman', 'ormanda'),
    # Consonant softening: p/b and k/ğ alternate before a vowel suffix.
    ('cevap', 'cevabı'), ('hesap', 'hesabından'), ('örnek', 'örneği'),
    ('temizlik', 'temizliği'), ('çocuk', 'çocuğu'), ('istek', 'isteğini'),
)

# -ki after a locative, and a root that ends in -on before the locative's own d.
LOCATIVES = (
    ('rapor', 'rapordaki'), ('klinik', 'klinikteki'), ('sayfa', 'sayfasındaki'), ('site', 'sitedekiler'),
    ('telefon', 'telefonda'), ('telefon', 'telefondaki'), ('simülasyon', 'simülasyondan'),
    ('video', 'videosunda'), ('hafıza', 'hafızanda'),
    # The genitive ends in the same n, and a few roots do end in o.
    ('telefon', 'telefonun'), ('televizyon', 'televizyonun'), ('balkon', 'balkonunda'),
    ('video', 'videonun'), ('video', 'videonda'), ('radyo', 'radyonun'), ('kargo', 'kargonun'), ('tiyatro', 'tiyatronun'), ('tablo', 'tablonda'),
)

# Pairs that must stay apart: a stemmer that merges these turns recall into noise.
NEGATIVES = (
    ('not', 'nota'), ('kar', 'karar'), ('kara', 'karar'), ('sinem', 'sinema'),
    ('bir', 'birim'), ('kod', 'kodla'), ('gol', 'golden'), ('tab', 'table'),
    ('hand', 'handle'), ('gar', 'garden'), ('sta', 'state'), ('list', 'listen'),
    ('dur', 'durum'), ('sür', 'sürüm'), ('yay', 'yayın'), ('haf', 'hafta'),
    ('denedi', 'denetim'), ('kod', 'kot'), ('card', 'cart'), ('bulgu', 'bulk'),
    # #430 vowel loss stays out where the short form is usually another word.
    ('devir', 'devreye'), ('resim', 'resmi'), ('emir', 'emre'), ('karın', 'karne'),
    ('burun', 'burn'), ('tren', 'trendi'), ('açık', 'açıklamasını'),
    # #430 these imperative stems stay distinct: a command in a prompt is not a topic.
    ('göster', 'göstermek'), ('çalıştır', 'çalıştırıyor'), ('değiştir', 'değiştirir'),
    ('çalış', 'çalışıyor'), ('göster', 'gösterdi'), ('çalıştır', 'çalışır'),
    # #430 review: so does the infinitive, how a prompt asks for an action ("değiştirmek gerekiyor").
    ('çalıştı', 'çalışmak'), ('gönderdi', 'göndermek'), ('değiştirdi', 'değiştirmek'),
    # #430 a negation keeps its own stem (the audit pairs the two), and so does the noun.
    ('çalışıyor', 'çalışmıyor'), ('çalışıyor', 'çalışma'),
    # #430 the suffix that reaches a short vowel-loss form decides: devrim, karne and Emre stay.
    ('devri', 'devrim'), ('karnı', 'karne'), ('emri', 'Emre'),
    # -ki without a locative before it is part of the word.
    ('tepe', 'tepki'), ('bitki', 'biten'), ('etki', 'eten'),
    ('clau', 'claude'),
)

# One verb, one stem: each group must fold onto a single token (#430).
VERB_GROUPS = (
    ('kurulum', 'kurulmalı', 'kurulmasın', 'kurulur', 'kurulmuş', 'kuruldu', 'kurulacak',
     'kurulacağı', 'kurulması', 'kurulmak', 'kuruluyor'),
    ('yapılmalı', 'yapılır', 'yapıldı', 'yapılmış', 'yapılacak', 'yapılması'),
    ('kullanılır', 'kullanılmalı', 'kullanıldı', 'kullanılması', 'kullanılıyor'),
    ('kuruluyor', 'kuruluyordu', 'kurulur'),
    # Active verbs on other consonants fold onto the past tense stem.
    ('çalışır', 'çalıştı', 'çalışıyor', 'çalışıyorlar', 'çalışıyordu', 'çalışmalı',
     'çalışmasın', 'çalışacak', 'çalışacağı', 'çalışmış', 'ÇALIŞIYOR'),
    ('gönderir', 'gönderdi', 'gönderiyor', 'göndermeli', 'gönderecek'),
    ('değişir', 'değişti', 'değişiyor', 'değişmeli', 'değişecek'),
    ('anlatır', 'anlattı', 'anlatıyor', 'anlatmalı'),
    ('kaydediyor', 'kaydetti', 'kaydetmeli', 'kaydedecek'),
    # A negative jussive is still the verb.
    ('yapılandırdı', 'yapılandırmasın'), ('sözleşti', 'sözleşmesin', 'sözleşmesinler'), ('düzeltti', 'düzeltmesin'),
    ('görüştü', 'görüşmesin'), ('çalışıyor', 'çalışmasın', 'çalışmasınlar'), ('kaydetti', 'kaydetmesin'),
    # A verbal noun keeps its own stem under a case ending ("sözleşmesini" is no "sözleşmesin").
    ('yapılandırma', 'yapılandırmasını', 'yapılandırmasına', 'yapılandırması', 'yapılandırmasında'),
    ('sözleşme', 'sözleşmesini', 'sözleşmesine', 'sözleşmesi', 'sözleşmesinde'),
    ('görüşme', 'görüşmesini', 'görüşmesine', 'görüşmesi', 'görüşmesinde'),
    ('çalışma', 'çalışmasını', 'çalışmasına', 'çalışması', 'çalışmasında'),
    ('araştırma', 'araştırmasını', 'araştırmasına', 'araştırması', 'araştırmasında'),
    ('düzeltme', 'düzeltmesini', 'düzeltmesine', 'düzeltmesi', 'düzeltmesinde'),
    ('gelişme', 'gelişmesini', 'gelişmesine', 'gelişmesi', 'gelişmesinde'),
    ('konuşma', 'konuşmasını', 'konuşmasına', 'konuşması', 'konuşmasında'),
    ('değişme', 'değişmesini', 'değişmesine', 'değişmesi', 'değişmesinde'),
    ('tartışma', 'tartışmasını', 'tartışmasına', 'tartışması', 'tartışmasında'),
    ('üretme', 'üretmesini', 'üretmesine', 'üretmesi', 'üretmesinde'),
    ('gösterme', 'göstermesini', 'göstermesine', 'göstermesi', 'göstermesinde'),
)

# Issue #430: roots that lose their last vowel before a vowel suffix.
VOWEL_LOSS = (
    ('şehir', 'şehri'), ('fikir', 'fikri'), ('beyin', 'beyni'), ('metin', 'metninde'),
    ('isim', 'ismini'), ('akıl', 'aklına'), ('kayıt', 'kaydı'), ('kısım', 'kısmı'),
    ('vakit', 'vakti'), ('ağız', 'ağzı'), ('oğul', 'oğlu'), ('ömür', 'ömrü'),
    ('devir', 'devri'), ('devir', 'devrinde'), ('devir', 'devrine'), ('burun', 'burnu'),
    ('burun', 'burnundan'), ('karın', 'karnı'), ('karın', 'karnını'), ('emir', 'emri'),
    ('emir', 'emrini'),
)

# The verb rules must not reach these: m-final nouns take -a/-e, and loanwords ending in
# a consonant cluster take a possessive vowel. Each pair must keep sharing one stem.
GUARDS = (
    ('sistem', 'sisteme'), ('durum', 'duruma'), ('platform', 'platforma'), ('alarm', 'alarma'),
    ('prompt', 'promptu'), ('backend', 'backendi'), ('trend', 'trendi'), ('build', 'buildi'),
    ('minimal', 'minimali'), ('anahtar', 'anahtarı'), ('sınır', 'sınırı'),
    # A folded i/u cannot reveal fronting, so older vowels must not veto suffixes.
    ('tarih', 'tarihte'), ('hakim', 'hakime'), ('kalori', 'kaloriler'), ('kabul', 'kabulde'),
    ('claude', 'claudenin'), ('claude', 'claudeye'), ('claude', 'claudede'),
    # #430 active verb rules: loanwords, nouns, copulas and causatives keep their stem.
    ('analist', 'analisti'), ('checklist', 'checklisti'), ('anormal', 'anormali'),
    ('teşekkür', 'teşekkürler'), ('çalıştır', 'çalıştırın'),
    # Folded, the ş of these roots looks like the possessive of sitesini: no stem rule may cut it.
    ('sipariş', 'siparişini'), ('giriş', 'girişine'), ('satış', 'satışını'), ('arkadaş', 'arkadaşını'),
    ('polis', 'polisini'), ('adres', 'adresini'),
)

# A possessive on a three-letter root stays on the word, because _stem keeps four letters.
# (note word, question word): the question must still find the root. Upper case questions run
# Turkish I/ı and İ/i folding through the same path.
SHORT_ROOTS = (
    ('boy', 'boyum'), ('yaş', 'yaşını'), ('göz', 'gözümün'), ('kol', 'kolumda'),
    ('baş', 'başı'), ('kız', 'KIZIM'), ('diş', 'DİŞİM'), ('ses', 'sesimi'), ('cep', 'cebimi'),
)

FILLER = 'Bu sentetik test kaydıdır.'


class VaultTestCase(unittest.TestCase):
    NOTES = {}  # id: text of the notes every test of the class starts with

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-turkish-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.root / 'runtime', self.vault)
        self.addCleanup(self.store.close)
        self.ingest_all(self.NOTES)

    def ingest(self, id, text, source, updated_at='2026-09-18T10:00:00Z', **extra):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                           'text': text, 'facts': {}, 'source': source, 'updated_at': updated_at, **extra})

    def ingest_all(self, notes):
        for id, text in notes.items():
            self.ingest(id, text, f'knowledge/{id}.md')

    def ids(self, query, **kwargs):
        return [record['id'] for record in self.store.retrieve(query, **kwargs)['records']]

    def context(self, query, **kwargs):
        """What a prompt hook delivers."""
        return [record['id'] for record in self.store.context_for('claude', query, strict=True, **kwargs)['records']]

    def assert_context(self, *cases):
        """Each (question, note ids) through the passage search and through the note-level search."""
        for passages in (True, False):
            self.store.STRICT_PASSAGES = passages
            for query, expected in cases:
                with self.subTest(query=query, passages=passages):
                    self.assertCountEqual(self.context(query), expected)


class TurkishStemTest(unittest.TestCase):
    """Token level: one canonical stem per word, identical on both sides of the query."""

    def stem(self, word):
        tokens = runtime._tokens(word)
        self.assertEqual(len(tokens), 1, word)
        return tokens.pop()

    def test_forms_of_one_word_fold_onto_the_same_stem(self):
        for group in PAIRS + LOCATIVES + VERB_GROUPS + VOWEL_LOSS + GUARDS:
            for form in group[1:]:
                with self.subTest(root=group[0], form=form):
                    self.assertEqual(self.stem(form), self.stem(group[0]))

    def test_unrelated_words_stay_apart(self):
        for left, right in NEGATIVES:
            with self.subTest(pair=(left, right)):
                self.assertNotEqual(self.stem(left), self.stem(right))

    def test_verb_rules_leave_copulas_and_bare_stems_spelled_as_written(self):
        # A copula (-dir) and a causative imperative end like an aorist but are not one.
        for word, stem in (('kalitedir', 'kalitedir'), ('önemlidir', 'onemlidir'),
                           ('çalıştır', 'calistir'), ('değiştir', 'degistir'), ('çalış', 'calis'),
                           ('claude', 'claude')):
            with self.subTest(word=word):
                self.assertEqual(self.stem(word), stem)

    def test_azerbaijani_schwa_stays_inside_its_word(self):
        tokens = runtime._tokens
        padding = ' kısa kayıt' * 30  # past 256 characters _fold strips marks another way
        for schwa, ascii_form in (('qiymət', 'qiymet'), ('müştəri', 'musteri'), ('məktəb', 'mekteb'),
                                  ('ƏLAQƏ', 'elaqe')):
            with self.subTest(word=schwa):
                self.assertEqual(tokens(schwa), tokens(ascii_form))
                self.assertEqual(len(tokens(schwa)), 1)
                self.assertEqual(tokens(schwa + padding), tokens(ascii_form + padding))

    def test_hyphenated_name_keeps_its_parts_and_its_joined_spelling(self):
        tokens = runtime._tokens
        self.assertEqual(tokens('claude-mem'), {'claude', 'mem'} | tokens('claudemem'))
        self.assertLessEqual(tokens('eposta'), tokens('e-posta'))
        self.assertLessEqual(tokens('eposta'), tokens('E\u2011POSTA'))  # non-breaking hyphen
        self.assertLessEqual(tokens('claudemem'), tokens("Claude-Mem'i"))
        # A date or numeric range is not a name, and a dash between spaces joins nothing.
        self.assertEqual(tokens('2026-10-19'), {'2026', '10', '19'})
        self.assertEqual(tokens('kurulum - claude'), {'kurul', 'claude'})
        # Nor does a dash at a line start (a list item), or one that ends a line.
        self.assertEqual(tokens('kurulum\n-claude'), {'kurul', 'claude'})
        self.assertEqual(tokens('kurulum-\nclaude'), {'kurul', 'claude'})

    def test_hyphen_in_a_note_keeps_tokenizing_linear(self):
        # A name is read once from its first part: neither a long unhyphenated run nor a long
        # chain may be rescanned from every position (minutes for this note).
        text = ('claude-mem ' + 'a' * 60000 + ' ' + '-'.join(['ab'] * 20000) + ' ' +
                ('x' * 100 + '-') * 2000 + 'x' + ' -ab' * 20000)
        started = time.monotonic()
        tokens = runtime._tokens(text)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(tokens, {'claude', 'mem', 'claudemem', 'a' * 60000, 'ab', 'x' * 100, 'x'})

    def test_a_hyphenated_query_word_counts_no_more_terms_than_its_parts(self):
        # #430 review: in a query the joined stem stands in for a missing part. As a term of
        # its own it gave one hyphenated word two shared terms with any note that names it.
        def query(text):
            return runtime._query_compounds(text, runtime._strict_terms(runtime._tokens(text) - runtime.STOPWORDS))

        note = runtime._tokens('E-posta bülteni ve UTF-8 ayarı')
        for text, part, joined in (('Bu e-postayı kısa yaz', 'e-postayı', 'epostayı'),
                                   ('dosyayı utf-8 olarak kaydet', 'utf', 'utf8'),
                                   ('claude-mem kurulmalı mı', 'claude', 'claudemem')):
            with self.subTest(text=text):
                terms, alternatives = query(text)
                stem = next(iter(runtime._tokens(joined)))
                self.assertNotIn(stem, terms)
                self.assertEqual(alternatives, {next(iter(runtime._tokens(part) & terms)): stem})
        self.assertEqual(len(query('Bu e-postayı kısa yaz')[0] & note), 1)
        # Parts that are all stopwords or single letters leave nothing, as before.
        self.assertEqual(query('to-do')[0], set())
        self.assertEqual(query('a-b-c'), (set(), {}))
        # Written whole elsewhere in the query, the joined word is an ordinary term.
        self.assertEqual(query('claudemem ve claude-mem'), (runtime._tokens('claude mem claudemem'), {}))

    def test_the_joined_spelling_fills_in_for_a_missing_part_only(self):
        terms, compounds = runtime._query_compounds('claude-mem', runtime._tokens('claude-mem'))
        notes = [runtime._token_counts(text) for text in ('Claude-mem eklentisi', 'Claudemem eklentisi', 'Claude Code')]
        runtime._fold_query_roots(notes, terms, runtime.STOPWORDS, compounds)
        self.assertEqual([len(terms & set(counts)) for counts in notes], [2, 1, 1])

    def test_hyphenated_title_still_matches_a_query_without_the_hyphen(self):
        record = {'title': 'claude-mem kurulumu', 'source': 'notes/x.md'}
        terms = runtime._tokens('claude mem kurulumu')
        self.assertEqual(runtime._name_match_score(record, terms), 3)
        self.assertEqual(runtime._name_match_score(record, runtime._tokens('claude-mem kurulumu')), 3)

    def test_stemming_replaces_rather_than_expands(self):
        # The strict gate counts matched query words, so a word may never become two tokens.
        self.assertEqual(len(runtime._tokens('kararlarında toplantıların notları')), 3)

    def test_turkish_content_words_are_no_longer_stopwords(self):
        for word in ('not', 'karar', 'proje', 'durum', 'neden'):
            with self.subTest(word=word):
                self.assertNotIn(self.stem(word), runtime.STOPWORDS)


class TurkishRetrievalMatrixTest(VaultTestCase):
    def matrix(self, pairs):
        """Each pair: the word a note writes, the word a question asks with."""
        for index, (written, _) in enumerate(pairs):
            self.ingest('rec-%02d' % index, written + ' hakkında kısa kayıt. ' + FILLER, 'notes/rec-%02d.md' % index)
        for index, (_, asked) in enumerate(pairs):
            with self.subTest(query=asked):
                self.assertEqual(self.ids(asked), ['rec-%02d' % index])

    def test_inflected_query_finds_the_root_bearing_note(self):
        self.matrix(PAIRS)

    def test_root_query_finds_the_inflected_note(self):
        self.matrix([(inflected, root) for root, inflected in PAIRS])

    def test_each_possessive_reaches_its_short_root(self):
        self.matrix(SHORT_ROOTS)

    def test_a_question_finds_its_note_before_a_newer_irrelevant_report(self):
        self.ingest('kisa-not', 'Ahmet ile Mehmet arasında 5 yaş fark var.', 'notes/kisa_not.md',
                    updated_at='2026-09-10')
        self.ingest('uzun-rapor', 'Şirket faaliyet raporu. Personel yaş ortalaması ve '
                    'departman dağılımı ayrıntılı olarak incelendi. ' + FILLER * 20,
                    'notes/uzun_rapor.md', updated_at='2026-09-18')
        self.ingest('toplanti-notu', 'Toplantı için kısa bir not aldım.', 'notes/toplanti.md')
        self.assertEqual(self.ids('yaş farkı')[0], 'kisa-not')
        self.assertEqual(self.ids('arasında kaç yaş fark var')[0], 'kisa-not')
        self.assertEqual(self.ids('notlar'), ['toplanti-notu'])

    def test_azerbaijani_schwa_and_its_ascii_spelling_find_the_note(self):
        self.ingest('gezinti', 'Məktəb gəzintisi üçün şənbə günü seçildi.', 'notes/gezinti.md')
        self.ingest('bag', 'Alma ağacı payızda əkiləcək.', 'notes/bag.md')
        for query in ('məktəb gəzintisi', 'mekteb gezintisi'):
            for strict in (False, True):
                with self.subTest(query=query, strict=strict):
                    found = self.store.context_for('claude', query, strict=strict, explicit=not strict)['records']
                    self.assertEqual({item['source'] for item in found}, {'notes/gezinti.md'})

    def test_strict_search_accepts_one_or_two_inflected_words(self):
        self.ingest_all({'yedekleme': 'Kütüphane sunucusunda gece yedeklemesi çalışıyor.',
                         'mutfak': 'Mutfak alışverişi: elma, ekmek, zeytinyağı.'})
        self.ingest('gunluk', 'Gün sonu kaydı. ' + FILLER * 30, 'daily/2026-09-18.md')
        self.assertEqual(self.ids('kütüphanesi', strict=False), ['yedekleme'])
        self.assertEqual(self.ids('kütüphanesi', strict=True), ['yedekleme'])
        self.assertEqual(self.ids('kütüphanenin yedeklemeleri', strict=True), ['yedekleme'])

    def test_a_verbal_noun_and_the_verb_find_their_own_notes(self):
        self.ingest_all({'sozlesme': 'Müşteri sözleşmesini dün imzaladık.',
                         'yapilandirma': 'Sunucu yapılandırmasını geçen hafta yeniledik.',
                         'calisma': 'Ekibin çalışmasını toplantıda inceledik.',
                         'ekip': 'Ekip gece geç saate kadar çalıştı.'})
        for query, note in (('müşteri sözleşmesi', 'sozlesme'), ('sunucu yapılandırması', 'yapilandirma'),
                            ('ekip çalıştı', 'ekip')):
            with self.subTest(query=query):
                self.assertEqual(self.context(query), [note])
        self.assertIn('sozlesme', self.ids('müşteri sözleşmesi', explicit=True))


class TurkishLocativeKiTest(VaultTestCase):
    """"depodaki anahtar" and "telefonda" find the notes that say depo and telefon."""
    NOTES = {'depo': 'Depo anahtarı mavi çekmecede duruyor.', 'telefon': 'Telefon yedeği her pazar alınır.',
             'bahce': 'Bahçe çiti salı günü boyanacak.'}

    def test_a_locative_finds_the_root_note(self):
        self.assert_context(('depodaki anahtar nerede', ['depo']), ('telefondaki yedek ne zaman alınıyor', ['telefon']),
                            ('telefonda yedek var mı', ['telefon']))

    def test_a_pointing_word_does_not_bring_notes_that_only_say_in_or_on(self):
        # "içindeki" became "için" and "üzerindeki" became "üzer": one more everyday word brought any note.
        self.ingest('masa', 'Metin masanın üzerinde kaldı, işte o kadar; kontrol yarın. Aynı anda iki iş var. '
                    'Sıra bizde, bastı, önce orta boy, dışarıda rüzgar.', 'knowledge/masa.md')
        self.assert_context(*((query, []) for query in (
            'şu üzerindeki yorumu kontrol et', 'bunun içindeki metni düzelt', 'şu andaki metni düzelt',
            'işteki kontrol listesi', 'sıradaki metni düzelt', 'baştaki metni düzelt',
            'öncesindeki metni düzelt', 'ortadaki metni düzelt', 'dışardaki masa rengi')))

    def test_a_word_for_a_person_or_a_side_meets_no_other_root(self):
        # "aralarındaki" met "ara", "sendeki" the English "send" and "soldaki" "sold".
        for word, root in (('aralarındaki', 'ara'), ('aramızdaki', 'aramız'), ('aranızdaki', 'aranız'),
                           ('içlerindeki', 'içler'), ('dışardaki', 'dışarı'), ('yukardaki', 'yukarı'),
                           ('içerdeki', 'içeri'), ('ilerdeki', 'ileri'), ('sendeki', 'send'), ('bendeki', 'bend'),
                           ('soldaki', 'sold'), ('bundaki', 'bund')):
            with self.subTest(word=word):
                self.assertFalse(runtime._tokens(word) & runtime._tokens(root))

    def test_a_case_ending_after_ki_reaches_the_same_root(self):
        # "çekmecedeki" lost its ending and "çekmecedekini" did not, so the two met no more.
        for word in ('çekmecedeki', 'mutfaktaki', 'telefondaki', 'buzdolabındaki'):
            for ending in ('ni', 'ne', 'nin', 'nde', 'nden', 'ler', 'leri'):
                with self.subTest(word=word + ending):
                    self.assertEqual(runtime._tokens(word + ending), runtime._tokens(word))
        self.assertFalse(runtime._tokens('sendekini') & runtime._tokens('send'))


class TurkishCaseAfterPossessiveTest(VaultTestCase):
    """What a prompt gets for "sitesini": the note that says "sitesi", not one that only shares its stem."""

    def test_the_genitive_of_a_four_letter_root_finds_the_note(self):
        # "kiranın" stems to "kiran": the automatic context found nothing beside a note that says "kira".
        self.ingest('kira', 'Ofis kira bedeli aylık 18.500 lira.', 'knowledge/ofis.md')
        self.ingest('vade', 'Vergi vade tarihi ayın sonu.', 'knowledge/vergi.md')
        for question, note in (('kiranın bedeli ne', 'kira'), ('KİRANIN BEDELİ', 'kira'), ('vadenin tarihi', 'vade')):
            with self.subTest(question):
                self.assertEqual(self.context(question), [note])
        self.assertEqual(runtime.query_term_coverage('kiranın bedeli', [{'text': 'Ofis kira bedeli'}])[1], [])
        # balonun is also balo+nun: where the vault says balon at least as often, balo stays out.
        self.ingest('balo', 'Mezuniyet balo salonu tutuldu.', 'knowledge/okul.md')
        self.ingest('balon', 'Sıcak hava balon turu iptal.', 'knowledge/gezi.md')
        self.assertEqual(self.context('balonun turu'), ['balon'])
        self.assertEqual(self.context('balonun salonu'), [])

    def test_a_root_that_itself_ends_in_n_does_not_find_the_shorter_word(self):
        notes = {'paket': 'Altı aylık paket fiyatı 900 lira.', 'gezi': 'Roma gezisinin özeti burada.',
                 'kapi': 'Kapı bakımı asla ertelenmez.', 'kira': 'Ofis kira bedeli aylık 18.500 lira.'}
        for id, text in notes.items():
            self.ingest(id, text, f'knowledge/{id}.md')
        for question in ('altının fiyatı ne', 'ALTININ FİYATI', 'romanın özeti', 'aslanın bakımı'):
            with self.subTest(question):
                self.assertEqual(self.context(question), [])
        # The spelled word decides: köyünün is not koyunun, yaşının is not Yasin'in.
        self.ingest('koy', 'Şirince köyü nüfusu 600 kişi.', 'knowledge/koy.md')
        self.ingest('yas', 'Elif yaşı kaydı yenilendi.', 'knowledge/yas.md')
        for question, note in (('kiranın bedeli ne', 'kira'), ('köyünün nüfusu kaç', 'koy'), ('yaşının kaydı', 'yas')):
            with self.subTest(question):
                self.assertEqual(self.context(question), [note])
        self.assertEqual(runtime.query_term_coverage('altının fiyatı', [{'text': notes['paket']}])[1], ['altinin'])

    def test_a_case_ending_after_the_possessive_finds_the_newer_note_too(self):
        # "sitesini" stems to "sites": only the old plan, which repeats that very form, was delivered.
        self.ingest('plan', 'Kestane kafenin sitesini Ghost üzerine kuruyoruz.', 'projects/kestane/plan.md')
        self.ingest('karar', 'Karar değişti: Kestane sitesi Eleventy ile statik yayınlanıyor.', 'projects/kestane/karar.md')
        self.assertEqual(set(self.context("Kestane'nin sitesini hangi altyapıyla yayınlıyoruz?")), {'plan', 'karar'})
        self.assertEqual(set(self.context("KESTANE'NİN SİTESİNİ TAŞI")), {'plan', 'karar'})

    def test_a_root_that_ends_in_sh_keeps_its_note(self):
        self.ingest('siparis', 'Toptancı sipariş takvimi: her salı.', 'knowledge/siparis.md')
        self.ingest('arka', 'Arka kapı salı boyanacak.', 'knowledge/arka.md')
        self.assertEqual(self.context('toptancı siparişini ne zaman veriyoruz'), ['siparis'])
        self.assertEqual(self.context('arkadaşını salı ara'), [])

    def test_a_hyphenated_name_keeps_its_joined_spelling(self):
        self.ingest('bitisik', 'Müşterinin epostasını karta yazdık.', 'knowledge/kart.md')
        self.ingest('tireli', 'Kargonun e-postası destek kutusuna düşüyor.', 'knowledge/kargo.md')
        self.ingest('kutu', 'Posta kutusu müşteri tarafında, kargo zili çalmıyor.', 'knowledge/kapi.md')
        self.assertEqual(self.context('Müşterinin e-postasını bulur musun?'), ['bitisik'])
        self.assertEqual(self.context('Kargonun e-postasını nerede arayayım?'), ['tireli'])

    def test_the_second_stem_needs_the_word_itself(self):
        # One stem holds kulübe and kulüp, yasa and yaşa: the note has to write the question's word.
        self.ingest('kulube', 'Köpek kulübesi yağmurda su alıyor.', 'knowledge/bahce.md')
        self.ingest('kulup', 'Satranç kulübü çatıda, köpek giremez.', 'knowledge/satranc.md')
        self.ingest('yasa', 'Dernekler yasası defteri altı yıl saklatıyor.', 'knowledge/defter.md')
        self.ingest('yas', 'Yaşa bakmadan herkes dernekler gününe gelebilir.', 'knowledge/gun.md')
        self.assertEqual(self.context('Köpek kulübesini nereye koyduk?'), ['kulube'])
        self.assertEqual(self.context('Dernekler yasasını okudun mu?'), ['yasa'])
        # Letters typed without their marks still meet marked ones.
        self.assertEqual(self.context('kopek kulubesini nereye koyduk'), ['kulube'])
        self.ingest('sapka', 'Kaptanin sapkasi depoda.', 'knowledge/depo.md')
        self.assertEqual(self.context('Kaptanın şapkasını nereye koyduk?'), ['sapka'])

    def test_an_everyday_root_is_not_a_second_stem(self):
        # "konusunu" would also try "konu": every note with "sunucu" and the plain word "konu" was delivered.
        self.ingest('toplanti', 'Sunucu ekibi pazartesi toplanır. Her toplantıda en çok üç konu konuşulur.', 'knowledge/toplanti.md')
        self.ingest('oda', 'Sunucu kendi odasında durur. Aynı oda yazın geri verilir.', 'knowledge/oda.md')
        for question in ('Sunucu soğutması konusunu özetle', 'Sunucu soğutması kendisini göster',
                         'Sunucu soğutması aynısını göster', 'Sunucu soğutması gerisini göster'):
            with self.subTest(question):
                self.assertEqual(self.context(question), [])
        self.assertEqual(self.context('Sunucu ekibi konusunu özetle'), ['toplanti'])
        # Without its marks "konuşulur" begins with "konusu"; it is still not the possessive.
        self.assertEqual(self.context('Sunucu sogutmasi konusunu ozetle'), [])
        self.ingest('isaretsiz', 'Sunucu ekibiyle iki konu konusuldu.', 'knowledge/isaretsiz.md')
        self.assertEqual(self.context('Sunucu soğutması konusunu özetle'), [])
        # "konum" is a place, and "konular" nobody's topic.
        self.ingest('konum', 'Sunucunun konumu Ankara, yeni konum için üç konu açık.', 'knowledge/konum.md')
        self.ingest('konular', 'Sunucu ekibinde konular bitti, konulardan biri kaldı.', 'knowledge/konular.md')
        for question in ('Sunucu soğutması konusunu özetle', 'Sunucu sogutmasi konusunu ozetle'):
            self.assertEqual(self.context(question), [])
        self.ingest('park', 'Sunucu taşınırken başka araç bulundu, burada park zor.', 'knowledge/park.md')
        for question in ('Sunucu soğutması başkasını göster', 'Sunucu soğutması burasını göster'):
            with self.subTest(question):
                self.assertEqual(self.context(question), [])

    def test_an_everyday_root_still_finds_the_note_that_writes_its_possessive(self):
        self.ingest('tez', 'TEZ KONUSU: kahvehaneler, danışman Aylin.', 'knowledge/tez.md')
        self.ingest('plan', 'Tez üç konu başlığına bölündü.', 'knowledge/plan.md')
        self.ingest('anahtar', 'Anahtarın aynısı komşuda duruyor.', 'knowledge/anahtar.md')
        self.ingest('baski', 'Kitabın baskı sayısı iki bin.', 'knowledge/baski.md')
        self.assertEqual(self.context('Tezimin konusunu ne seçmiştim?'), ['tez'])
        self.assertEqual(self.context('tezimin konusunu ne secmistim'), ['tez'])
        self.assertEqual(self.context('Anahtarın aynısını kime verdik?'), ['anahtar'])
        for number, form in enumerate(('konusunda', 'konusuna', 'konusunun', 'konusuyla')):
            self.ingest(f'proje{number}', f'Sergi{number} {form} karar Aylin Hocanın.', f'projects/{number}.md')
            with self.subTest(form):
                self.assertEqual(self.context(f'Sergi{number} konusunu ne yaptık?'), [f'proje{number}'])
        for number, form in enumerate(('konumuz', 'konumuzu', 'konunuz', 'konuları', 'konularımız', 'KONUMUZ')):
            self.ingest(f'bizim{number}', f'Fuar{number} {form} Aylin Hocada.', f'projects/bizim{number}.md')
            for question in (f'Fuar{number} konusunu hatırlat', f'fuar{number} konusunu hatirlat'):
                with self.subTest(question, form=form):
                    self.assertEqual(self.context(question), [f'bizim{number}'])
        # başka and baskı share a stem; only the first is an everyday word.
        self.assertEqual(self.context('Kitabın baskısını ne yaptık?'), ['baski'])

    def test_konu_as_a_label_names_the_topic(self):
        forms = ('Konu: kahvehaneler.', '- **Konu:** kahvehaneler.', '**KONU**: kahvehaneler.', '## Konu\nKahvehaneler.',
                 '| Konu | kahvehaneler |\n|---|---|', '1. Konu: kahvehaneler.', '## Konu\r\nKahvehaneler.')
        for number, form in enumerate(forms):
            self.ingest(f'tez{number}', form, f'notes/Tez{number}.md')
            for question in (f'tez{number} konusunu hatırlat', f'Tez{number} konusuna bakalım', f'tez{number} konusunu ne secmistim'):
                with self.subTest(form, question=question):
                    self.assertEqual(self.context(question), [f'tez{number}'])
        self.ingest('gundem', 'Sunucu ekibi: üç konu: fiyat, yer, tarih.\nBu konu: açık kaldı.', 'knowledge/gundem.md')
        self.assertEqual(self.context('Sunucu soğutması konusunu özetle'), [])

    def test_the_second_stem_never_counts_as_a_second_word(self):
        self.ingest('site', 'Site bakımı bitti.', 'knowledge/bakim.md')
        self.assertEqual(self.context('site sitesini'), [])
        self.assertEqual(runtime._case_roots('sitesini, e-postasına ve siparişini'),
                         {'sites': ('site', 'site'), 'postas': ('post', 'e-posta')})
        self.assertEqual(runtime.query_term_coverage('sitesini taşı', [{'text': 'Kestane sitesi'}])[1], ['tasi'])
        self.assertEqual(runtime.query_term_coverage('e-postasını taşı', [{'text': 'e-postası'}])[1], ['tasi'])


class TurkishRootInSTest(VaultTestCase):
    """adresi reads as adre+si, like kapısı: "adresi" and "adres" have to find each other's notes."""

    def test_the_possessive_and_the_bare_root_find_each_other(self):
        self.ingest_all({'yalin': 'Depo adres: Rıhtım Caddesi 4.', 'ekli': 'Şantiye adresi: Çınar Sokak 9.',
                         'siparis': 'Toptancı sipariş takvimi: her salı.'})
        for query, note in (('depo adresi neydi', 'yalin'), ('depo adresinde kim var', 'yalin'),
                            ('şantiye adres', 'ekli'),
                            ('şantiye adresimiz', 'ekli'), ('toptancı siparişi ne zaman', 'siparis'),
                            ('toptanci siparisi ne zaman', 'siparis')):
            with self.subTest(query):
                self.assertEqual(self.context(query), [note])

    def test_a_note_without_the_word_stays_out(self):
        # The second stem of konusu is another word's, konuş.
        self.ingest('cit', 'Bahçe ekibiyle konuş, çit yarım kaldı.', 'knowledge/cit.md')
        self.assertEqual(self.context('Bahçe çiçeği konusu ne oldu'), [])
        self.assertEqual(self.context('bahçe konusu neydi'), [])

    def test_another_word_with_the_same_ending_brings_no_note(self):
        for ident, text in (('salon', 'Düğün bizde olmasın, salon tutulsun.'), ('kapi', 'Kapı kartını başkasına verme.'),
                            ('pazar', 'Elma 50 kuruş oldu, pazar pahalı.'), ('gezi', 'Amasya gezisi: annem elmas yüzük baktı.'),
                            ('tarla', 'Ali tarlada iki karış toprak kazdı.'), ('kosu', 'Koşu yarış takvimi asıldı.')):
            self.ingest(ident, text, f'knowledge/{ident}.md')
        for query in ('salonun geniş olması lazım mı', 'kapıyı başkası mı açtı', 'elma kurusu nerede',
                      'Amasya elması ne zaman toplanır', 'Ali karisi kim'):
            with self.subTest(query):
                self.assertEqual(self.context(query), [])
        self.assertEqual(self.context('koşu yarışı ne zaman'), ['kosu'])  # spelled with ş it is the word itself

    def test_coverage_counts_the_word_as_found(self):
        self.assertEqual(runtime.query_term_coverage('depo adresi', [{'text': 'Depo adres: Rıhtım'}])[1], [])
        # Two forms of one word in a question: both are found, or the word is missing once.
        for query, text, missing in (('Elif bütçesi ne, bütçesini kim onayladı', 'Elif bütçesi 3 bin.', ['onayladi']),
                                     ('depo adresi neydi, adresini yaz', 'Depo adresi: Rıhtım', ['yaz']),
                                     ('Elif bütçesi ne, bütçesini yaz', 'Elif geldi.', ['butcesi', 'yaz'])):
            with self.subTest(query):
                self.assertEqual(runtime.query_term_coverage(query, [{'text': text}])[1], missing)
        # A stem alone holds other words too: kuru beside kuruş, elma beside elmas.
        for query, text, missing in (('depo kuruş hesabı', 'Depo kuru temizleme hesabı', ['kurus']),
                                     ('elmas yüzük', 'Elma ve yüzük masada', ['elmas'])):
            self.assertEqual(runtime.query_term_coverage(query, [{'text': text}])[1], missing)
        self.assertEqual(runtime._s_roots('adresi, siparişler, sitesi, istasyonu ve telefonu'),
                         {'adre': ('adres', 'adres'), 'siparis': ('sipar', 'sipariş'), 'site': ('sites', 'sites')})


class GroupedNumberTest(VaultTestCase):
    """The question says 18500, the note 18.500."""

    def test_a_plain_number_finds_its_grouped_spelling(self):
        self.ingest('kombi', 'Kombi teklifi 18.500 TL, montaj dahil.', 'knowledge/kombi.md')
        self.ingest('cati', 'Çatı teklifi 18.500.000 TL geldi, 500 kiremit var.', 'knowledge/cati.md')
        self.ingest('boya', 'Boya teklifi 500 TL.', 'knowledge/boya.md')
        self.assertEqual(self.context('teklif 18500 müydü'), ['kombi'])
        self.assertEqual(self.context('teklif 18500000 müydü'), ['cati'])
        self.assertEqual(self.context('teklif 28500 müydü'), [])
        self.ingest('klima', 'Klima teklifi 24.750,00 TL.', 'knowledge/klima.md')
        self.assertEqual(self.context('teklif 24750 müydü'), ['klima'])

    def test_the_year_2000_is_no_price(self):
        self.ingest('kaporta', 'Arabaya 2.000 TL kaporta masrafı.', 'knowledge/kaporta.md')
        self.ingest('aidat', 'Site aidatı 2.000 TL.', 'knowledge/aidat.md')
        self.ingest('kart', 'Üyelik kartı 15.000 yıldız verdi.', 'knowledge/kart.md')
        self.assertEqual(self.context('2000 model araba'), [])
        self.assertEqual(self.context('site 2000 yılında mı yapıldı'), [])
        self.assertEqual(self.context('aidat 2000 miydi'), ['aidat'])
        self.assertEqual(self.context('kartta 15000 yıldız var mı'), ['kart'])

    def test_coverage_needs_the_whole_number(self):
        for text, missing in (('Kombi teklifi 18.500 TL', []), ('Kombi teklifi 18.500,00 TL', []),
                              ('Kombi teklifi 500 TL', ['18500']), ('Kombi teklifi 118.500 TL', ['18500']),
                              ('Kombi teklifi 18.500.000 TL', ['18500'])):
            with self.subTest(text=text):
                self.assertEqual(runtime.query_term_coverage('kombi teklifi 18500', [{'text': text}])[1], missing)

    def test_dates_codes_and_phone_numbers_have_no_grouped_spelling(self):
        self.assertEqual(runtime._grouped_numbers('05321234567, 2026-12-25, 2024 raporu, D-1234, 18500, a1234, 12.5000 ve 1500.'),
                         {'18500': ('500', '18.500'), '1500': ('500', '1.500')})


class TurkishVerbIssueTest(VaultTestCase):
    """The question and the note conjugate the same verb, or a root that loses its vowel, differently (#430)."""
    NOTES = {
        'mem0': 'Mem0 kurulmasın; yerel hafıza yeterli, bulut bağımlılığı istenmiyor.',
        'tarih': 'Kaydın tarihi frontmatter alanında saklanır, dosya adında değil.',
        'docker': 'Docker imajı her sürümde yeniden derlenir.',
        'claude': 'Claude Code rehberi: araç çalıştırma ve bellek ayarları burada saklanır.',
        'mutfak': 'Mutfak alışverişi: elma, ekmek, zeytinyağı.',
        'zirkon': 'Zirkon yedekleme servisi her gece çalışır.',
        'kobalt': 'Kobalt kuyruğu dün gece çalıştı, sonra kapatıldı.',
        'devir': 'Nikel deposunun devri 12 Mart tarihinde tamamlandı.',
        'devre': 'Lehim istasyonu: devre kartı ve havya ayarları.',
    }

    def test_strict_context_matches_another_form_of_the_same_word(self):
        self.assert_context(
            ('Mem0 kurulmalı mı?', ['mem0']), ('kayıt tarihi nerede', ['tarih']),
            ('Claude ayarları nerede', ['claude']),
            ("Claude'da bellek ayarları", ['claude']), ("Claude'un ayarları", ['claude']),
            ('Zirkon çalışıyor mu?', ['zirkon']), ('zirkon çalıştı mı', ['zirkon']), ('Kobalt çalışır mı?', ['kobalt']),
            ('kobalt çalışmalı', ['kobalt']), ('nikel devir', ['devir']), ('lehim devir', []),
            ('clau', []), ('Claude', ['claude']))

    def test_ambiguous_last_vowels_keep_real_note_matches(self):
        for id, written in (('weak-0', 'tarihte'), ('weak-1', 'hakime'), ('weak-2', 'kaloriler'),
                            ('weak-3', 'kabulde')):
            self.ingest(id, written + ' hakkında sentetik kayıt.', f'knowledge/{id}.md')
        self.assert_context(('tarih', ['weak-0', 'tarih', 'devir']), ('hakim', ['weak-1']), ('kalori', ['weak-2']),
                            ('kabul', ['weak-3']))

    def test_a_request_in_the_imperative_or_infinitive_stays_silent(self):
        self.ingest_all({'derleme': 'Derleme betiği kodu yeniden çalıştırdı; testler geçti.',
                         'rapor': 'Rapor sonucu dün akşam ekibe gönderdi.'})
        self.assert_context(('çalış', []), ('kodu çalıştırmak için ne lazım', []), ('sonucu göndermek gerekir mi', []),
                            ('derleme betiği kodu çalıştırdı mı', ['derleme']))

    def test_an_imperative_prompt_stays_silent(self):
        self.assert_context(('şu testleri çalıştır ve sonucu göster', []))


class TurkishHyphenTest(VaultTestCase):
    """A hyphenated name meets its joined spelling, but one such word is not two shared terms (#430)."""
    NOTES = {
        'bulten': 'E-posta bülteni: haftalık Mailchimp gönderimi ve abone listesi temizliği.',
        'nginx': 'Sunucuda UTF-8 karakter sorunu yaşandı; Nginx ayarı düzeltildi.',
        'maliyet': 'GPT-4 maliyet karşılaştırması: Claude ve Gemini fiyatları.',
        'imza': 'E-mail imzası: ad soyad ve şirket logosu.',
        'eklenti': 'Claudemem eklentisi kurulmasın; yerel hafıza yeterli.',
        'f0': 'Mutfak alışverişi: elma, ekmek, zeytinyağı.', 'f1': 'Kitap listesi: roman, deneme, şiir.',
        'f2': 'Spor programı: koşu, yüzme, bisiklet.', 'f3': 'Tatil planı: Ege kıyısı, ağustos.',
    }

    def test_a_hyphenated_word_needs_its_topic(self):
        self.assert_context(
            ('Bu e-postayı daha kısa ve net yaz', []), ('e-posta adresimi nereye yazdım', []),
            ('şu e-maili İngilizceye çevir', []), ('dosyayı utf-8 olarak kaydet', []),
            ('gpt-4 ile bu fonksiyonu yeniden yaz', []), ('e-posta bülteni ne zaman gidiyor', ['bulten']),
            ('utf-8 karakter sorunu', ['nginx']), ('claude-mem kurulmalı mı', ['eklenti']))

    def test_a_name_meets_its_other_spelling(self):
        self.ingest('mem', 'claude-mem kurulmasın; yerel hafıza yeterli.', 'projects/hafiza-eklentisi.md')
        self.ingest('eposta', 'Eposta ayarları: giden sunucu ve imza.', 'projects/smtp.md')
        self.assert_context(('claudemem kurulmalı mı?', ['mem', 'eklenti']), ('e-posta ayarları', ['eposta']))
        for passages in (True, False):
            self.store.STRICT_PASSAGES = passages
            self.assertEqual(self.context('claude-mem kurulmalı mı?')[0], 'mem')


class TurkishShortRootTest(VaultTestCase):
    """A possessive question word finds the short root a note writes ("boyum" -> "Boy: 180")."""
    NOTES = {'saglik': 'Boy: 180 cm. Kilo: 75 kg.', 'pano': 'Pano ölçüsü 120 cm x 80 cm, parçalar 20 cm.',
             'kamera': 'Kamera odak mesafesi 30 cm.'}

    def test_possessive_question_finds_the_root_note(self):
        self.assertEqual(self.ids('benim boyum kaç cm?')[0], 'saglik')
        # A single "Boy" in the note must not pass the two-word gate for boyum and boyun.
        self.assert_context(('benim boyum kaç cm?', ['saglik']), ('BOYUM KAÇ CM', ['saglik']), ('boyum boyun', []))

    def test_a_word_the_vault_uses_does_not_fall_back(self):
        # durum is its own word, not dur plus a possessive: notes that say durum keep it apart.
        self.ingest_all({'durum-1': 'Proje durumu: test aşamasında.', 'durum-2': 'Sunucu durum raporu hazır.',
                         'dur': 'Kırmızı ışıkta dur.'})
        self.assertCountEqual(self.ids('durum'), ['durum-1', 'durum-2'])
        self.assert_context(('durum', ['durum-1', 'durum-2']))

    def test_a_word_of_its_own_stays_apart_where_the_root_is_more_common(self):
        self.ingest_all({'dur-1': 'Zirkon rotasında dur.', 'dur-2': 'Zirkon yolunda dur.',
                         'durum': 'Zirkon durum raporu.',
                         'ver-1': 'Zirkon kartını ajana ver.', 'ver-2': "Zirkon özetini Codex'e ver.",
                         'verim': 'Zirkon verim ölçümü.'})
        self.assert_context(('zirkon durum', ['durum']), ('zirkon verim', ['verim']))

    def test_a_pronoun_does_not_fall_back(self):
        common = lambda stem: 9 if stem in ('bun', 'sun') else 0
        self.assertEqual(runtime._query_roots({'bunu', 'bunun', 'sunu'}, common), {})

    def test_a_project_word_does_not_return_as_a_root(self):
        self.ingest('zirkon', 'Boy projesi: zirkon seçildi.', 'notes/zirkon.md', project='boy')
        for passages in (True, False):
            self.store.STRICT_PASSAGES = passages
            with self.subTest(passages=passages):
                self.assertEqual(self.context('boyum zirkon', project='boy'), [])


class LegacyStateTest(VaultTestCase):
    """Tokens are computed per query, so a vault indexed before the stemmer needs no reindex."""

    def test_no_token_index_is_persisted(self):
        self.ingest('taze', 'Kütüphane kaydı.', 'notes/taze.md')
        with closing(sqlite3.connect(self.store.database)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            payload = db.execute("SELECT payload FROM records WHERE id='taze'").fetchone()[0]
        self.assertEqual(tables - {'sqlite_sequence'}, {'records', 'receipts', 'metadata', 'events'})
        self.assertEqual(set(json.loads(payload)) & {'tokens', 'vocabulary', 'terms'}, set())

    def test_state_written_before_the_stemmer_answers_inflected_queries(self):
        record = {'facts': {}, 'id': 'eski-kayit', 'kind': 'note', 'revision': 1,
                  'source': 'notes/eski.md', 'status': 'active', 'supersedes': [],
                  'text': 'Dükkanın yayın kararı defterde duruyor.',
                  'updated_at': '2026-09-01', 'visibility': 'internal'}
        source = self.vault / record['source']
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(record['text'], encoding='utf-8')
        record['source_sha256'] = hashlib.sha256(source.read_bytes()).hexdigest()
        # Byte-for-byte the row the pre-stemmer release wrote: same schema, same payload.
        payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        with closing(sqlite3.connect(self.store.database)) as db, db:
            db.execute('INSERT INTO records VALUES (?,?)', (record['id'], payload))
        reopened = runtime.MemoryStore(self.root / 'runtime', self.vault)
        self.addCleanup(reopened.close)
        found = reopened.retrieve('dükkanlardaki yayınlar')
        self.assertEqual([item['id'] for item in found['records']], ['eski-kayit'])

    def test_a_passage_index_made_before_the_verbal_noun_rule_is_built_again(self):
        def digest(text):
            return hashlib.sha256(' '.join(sorted(passage._passage_tokens(text))).encode()).hexdigest()[:16]

        self.assertIn(digest('sözleşmesini'), passage._FORMAT)
        old_probe = ('Kütüphanesindeki notlarımızı güncellediler, kutudakini; running tests quickly İstanbul '
                     'ŞEHİR 2026 kurulmalı metni claude çalışıyor devri claude-mem məktəb GÖREV-42 '
                     '2026-12-01-ADR-42 D-68')
        old_format = json.dumps([passage_store.VERSION, sys.byteorder, passage.CACHE_VERSION,
                                 [passage.BLOCK_TARGET, passage.BLOCK_OVERLAP, digest(old_probe)],
                                 passage.unicodedata.unidata_version], separators=(',', ':'))
        state = self.root / 'old-index'
        state.mkdir()
        for saved, current in ((old_format, False), (passage._FORMAT, True)):
            with self.subTest(current=current):
                self.assertTrue(passage_store.save(state, saved, 'missing', [], {}, {}))
                self.assertEqual(passage.cache_current(state), current)


if __name__ == '__main__':
    unittest.main()
