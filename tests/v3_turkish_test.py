#!/usr/bin/env python3
"""Turkish suffix folding in retrieval: synthetic local vaults only, no network."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
from beyin_v3 import _tokens

FILLER = 'Bu sentetik test kaydıdır.'


class VaultTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-turkish-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.root / 'runtime', self.vault)
        self.addCleanup(self.store.close)

    def ingest(self, id, text, source, updated_at='2026-09-18T10:00:00Z', **metadata):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                           'text': text, 'facts': {}, 'source': source, 'updated_at': updated_at, **metadata})

    def ids(self, query, **kwargs):
        return [record['id'] for record in self.store.retrieve(query, **kwargs)['records']]

    def context(self, query):
        return [r['id'] for r in self.store.context_for('claude', query, strict=True, budget_chars=2000)['records']]

    def notes(self, **notes):
        for key, text in notes.items():
            self.ingest(key, text, f'knowledge/{key}.md')

    def answers(self, expected, *queries):
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(self.context(query), [expected] if expected else [])


class TurkishStemTest(unittest.TestCase):
    def test_equivalent_spellings(self):
        # #430. Conjugations, vowel loss, copulas and loanwords.
        for group in (
            'çalışıyor çalışmasın çalışmasınlar', 'yapılandırdı yapılandırmasın', 'sözleşti sözleşmesin sözleşmesinler',
            'kaydetti kaydetmesin', 'düzeltti düzeltmesin', 'görüştü görüşmesin',
            'kurulum kurulmalı kurulmasın kurulur kurulmuş kuruldu kurulacak kurulacağı kurulması kurulmak kuruluyor',
            'yapılmalı yapılır yapıldı yapılmış yapılacak yapılması',
            'kullanılır kullanılmalı kullanıldı kullanılması kullanılıyor', 'kuruluyor kuruluyordu kurulur',
            'çalışır çalıştı çalışıyor çalışıyorlar çalışıyordu çalışmalı çalışmasın çalışacak çalışacağı çalışmış ÇALIŞIYOR',
            'gönderir gönderdi gönderiyor göndermeli gönderecek', 'değişir değişti değişiyor değişmeli değişecek',
            'anlatır anlattı anlatıyor anlatmalı', 'kaydediyor kaydetti kaydetmeli kaydedecek kaydeder kaydederim',
            'bahsetti bahseder', 'reddetti reddeder', 'başladı başlayacak başlayacağı', 'hazırladı hazırlayacak',
            'güncelledi güncelleyecek', 'başlamadı başlamayacak',
            'şehir şehri', 'fikir fikri', 'beyin beyni', 'metin metninde', 'isim ismini', 'akıl aklına',
            'kayıt kaydı', 'kısım kısmı', 'vakit vakti', 'ağız ağzı', 'oğul oğlu', 'ömür ömrü', 'devir devri',
            'devir devrinde', 'devir devrine', 'burun burnu', 'burun burnundan', 'karın karnı', 'karın karnını',
            'emir emri', 'emir emrini',
            'izin izni iznim iznini iznine izninde iznimiz izinler', 'hacim hacmi hacmini', 'nakil nakli naklini',
            'vakıf vakfı vakfına', 'keşif keşfi', 'omuz omzu omzum omzuna omza',
            'nabız nabzı nabzım nabzını nabza', 'tavır tavrı tavrımız tavrını tavra', 'boynu boynum boynuma boynumuz boyna',
            'kağıt kağıdı kağıdım kağıdını', 'kilit kilidi kilidin kilidini',
            'senet senedi senedini', 'adet adedi adedini', 'armut armudu', 'simit simidi', 'geçit geçidi',
            'maksat maksadı', 'yurt yurdu yurdun yurda', 'umut umudu umudum', 'ümit ümidi', 'cilt cildi cildim',
            'vücut vücudu vücudum', 'taahhüt taahhüdü taahhüdünü', 'mevcut mevcudu',
            'kağıt kağıda kağıdaydı', 'kilit kilide', 'armut armuda', 'simit simide', 'geçit geçide', 'maksat maksada',
            'vücut vücuda', 'taahhüt taahhüde', 'mevcut mevcuda', 'adet adede', 'umut umuda', 'ümit ümide', 'cilt cilde',
            'sistem sisteme', 'durum duruma', 'platform platforma', 'alarm alarma', 'prompt promptu',
            'backend backendi', 'trend trendi', 'build buildi', 'minimal minimali', 'anahtar anahtarı',
            'sınır sınırı', 'claude claudenin',
            'claude claudeye claudede', 'analist analisti', 'checklist checklisti', 'anormal anormali',
            'teşekkür teşekkürler', 'çalıştır çalıştırın', 'sipariş siparişini', 'giriş girişine', 'satış satışını',
            'arkadaş arkadaşını', 'polis polisini', 'adres adresini', 'keder kederi', 'lider lideri',
            'rapor rapordaki', 'klinik klinikteki', 'sayfa sayfasındaki', 'site sitedekiler', 'telefon telefonda',
            'telefon telefondaki', 'simülasyon simülasyondan', 'video videosunda', 'hafıza hafızanda',
            'telefon telefonun', 'televizyon televizyonun', 'balkon balkonunda', 'video videonun', 'video videonda',
            'radyo radyonun', 'kargo kargonun', 'tiyatro tiyatronun', 'tablo tablonda',
        ):
            forms = group.split()
            with self.subTest(group=group):
                root = _tokens(forms[0])
                self.assertEqual(len(root), 1)
                for form in forms[1:]:
                    self.assertEqual(_tokens(form), root, form)

        # The n in front of the ending is the word's own in these, and -ması/-mesi keeps the root it had (#2753).
        for roots, endings in [('dükkan cüzdan haziran ramazan apartman restoran argüman antrenman hayvan düşman kahraman eleman '
                                'kurban destan kaptan ekipman kontenjan şampuan patlıcan fincan tavşan',
                                'ın ını ına ında ından da dan daki ım ımın ımız la lar'),
                               ('öğretmen merdiven teknisyen müzisyen diyetisyen bülten bileşen değişken domain protein eldiven',
                                'in ini ine inde inden de den deki im imin imiz le ler'),
                               ('veritaban', 'ı ını ının ına ında ından ındaki ları'),
                               ('yapılandırma çalışma araştırma konuşma tartışma taşınma', 'sını sına sı sında'),
                               ('sözleşme görüşme düzeltme gelişme değişme üretme gösterme gönderilme', 'sini sine si sinde')]:
            for noun in roots.split():
                for suffix in endings.split():
                    self.assertEqual(_tokens(noun + suffix), _tokens(noun), noun + suffix)

    def test_unrelated_words_stay_apart(self):
        # #430. Includes imperatives, infinitives and negation.
        for pair in (
            'not nota', 'kar karar', 'kara karar', 'sinem sinema', 'bir birim', 'kod kodla', 'gol golden',
            'tab table', 'hand handle', 'gar garden', 'sta state', 'list listen', 'dur durum', 'sür sürüm',
            'yay yayın', 'haf hafta', 'denedi denetim', 'kod kot', 'card cart', 'bulgu bulk', 'devir devreye',
            'resim resmi', 'emir emre', 'karın karne', 'burun burn', 'tren trendi', 'açık açıklamasını',
            'göster göstermek', 'çalıştır çalıştırıyor', 'değiştir değiştirir', 'çalış çalışıyor', 'göster gösterdi',
            'çalıştır çalışır', 'çalıştı çalışmak', 'gönderdi göndermek', 'değiştirdi değiştirmek',
            'çalışıyor çalışmıyor', 'çalışıyor çalışma', 'başladı başlamayacak', 'güncelledi güncellemeyecek',
            'dert derdi', 'kurt kurdu', 'kanat kanadı', 'yoğurt yoğurdu', 'senet sene', 'senet senede', 'kilit kilo',
            'danışman danışmanın', 'doküman dokümanın', 'seçmen seçmenin', 'katman katmanın', 'öğretmen öğretmesini',
            'hazır haziranda', 'sabır Sabri', 'şahıs şahsi', 'zehir Zehra', 'boynuz boynu',
            'izin iz', 'izinli izin', 'devri devrim', 'karnı karne', 'emri Emre', 'tepe tepki', 'bitki biten', 'etki eten',
            'aralarındaki ara', 'aramızdaki aramız', 'aranızdaki aranız', 'içlerindeki içler', 'dışardaki dışarı',
            'yukardaki yukarı', 'içerdeki içeri', 'ilerdeki ileri', 'sendeki send', 'bendeki bend',
            'soldaki sold', 'bundaki bund', 'sendekini send', 'claude clau',
        ):
            left, right = pair.split()
            self.assertFalse(_tokens(left) & _tokens(right), pair)
        for word in ('kalitedir', 'önemlidir', 'çalıştır', 'değiştir', 'çalış', 'claude'):
            self.assertEqual(_tokens(word), {runtime._fold(word)})
        for word in ('çekmecedeki', 'mutfaktaki', 'telefondaki', 'buzdolabındaki'):
            for ending in ('ni', 'ne', 'nin', 'nde', 'nden', 'ler', 'leri'):
                self.assertEqual(_tokens(word + ending), _tokens(word), word + ending)

    def test_short_and_long_azerbaijani_words(self):
        for suffix in ('', ' kısa kayıt' * 30):
            for word, ascii_form in (('qiymət', 'qiymet'), ('müştəri', 'musteri'), ('məktəb', 'mekteb'), ('ƏLAQƏ', 'elaqe')):
                self.assertEqual(_tokens(word + suffix), _tokens(ascii_form + suffix))

    def test_names_and_non_joining_hyphens(self):
        self.assertEqual(_tokens('claude-mem'), {'claude', 'mem'} | _tokens('claudemem'))
        self.assertLessEqual(_tokens('claudemem'), _tokens("Claude-Mem'i"))
        self.assertLessEqual(_tokens('eposta'), _tokens('E\u2011POSTA'))
        self.assertEqual(_tokens('2026-10-19'), {'2026', '10', '19'})
        query = 'claudemem claude-mem utf-8'
        terms, alternatives = runtime._query_compounds(query, runtime._strict_terms(_tokens(query)))
        self.assertIn('claudemem', terms)
        self.assertEqual(alternatives, {'utf': 'utf8'})
        for text in ('kurulum - claude', 'kurulum\n-claude', 'kurulum-\nclaude'):
            self.assertEqual(_tokens(text), {'kurul', 'claude'})

    def test_hyphen_in_a_note_keeps_tokenizing_linear(self):
        # A name is read once from its first part: neither a long unhyphenated run nor a long
        # chain may be rescanned from every position (minutes for this note).
        text = ('claude-mem ' + 'a' * 60000 + ' ' + '-'.join(['ab'] * 20000) + ' ' +
                ('x' * 100 + '-') * 2000 + 'x' + ' -ab' * 20000)
        started = time.monotonic()
        tokens = _tokens(text)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(tokens, {'claude', 'mem', 'claudemem', 'a' * 60000, 'ab', 'x' * 100, 'x'})


class TurkishRetrievalTest(VaultTestCase):
    def matrix(self, written, asked):
        pairs = (
            'fark farkı', 'not notlar', 'rapor raporlardan', 'proje projede', 'kütüphane kütüphanesi',
            'toplantı toplantıda', 'dükkan dükkanında', 'çoban çobanın', 'yayın yayında', 'kartal kartalların',
            'tarih tarihte', 'hakim hakime', 'kalori kaloriler', 'kabul kabulde',
            'berber berberlerin', 'köşe köşelerde', 'şişe şişeden', 'çatal çatallarda', 'kitap kitaplar',
            'karar kararı', 'durum durumu', 'sunucu sunucularda', 'araba arabanın', 'neden nedenleri',
            'kapı kapısında', 'orman ormanda', 'cevap cevabı', 'hesap hesabından', 'örnek örneği',
            'temizlik temizliği', 'çocuk çocuğu', 'istek isteğini',
        )
        if written == 0:
            pairs += (
                'boy boyum', 'yaş yaşını', 'göz gözümün', 'kol kolumda', 'baş başı', 'kız KIZIM', 'diş DİŞİM',
                'ses sesimi', 'cep cebimi',
            )
        for i, pair in enumerate(pairs):
            self.ingest(f'rec{i}', pair.split()[written] + ' hakkında kısa kayıt. ' + FILLER, f'notes/rec{i}.md')
        for i, pair in enumerate(pairs):
            query = pair.split()[asked]
            self.assertEqual(self.ids(query), [f'rec{i}'], query)

    def test_inflected_query_finds_the_root(self):
        self.matrix(0, 1)

    def test_root_query_finds_inflected_note(self):
        self.matrix(1, 0)

    def test_age_difference_and_notlar(self):
        # #48. A newer, longer but irrelevant report must not win.
        self.ingest('kisa-not', 'Ahmet ile Mehmet arasında 5 yaş fark var.',
                    'notes/kisa_not.md', updated_at='2026-09-10')
        self.ingest('uzun-rapor', 'Şirket faaliyet raporu. Personel yaş ortalaması ve '
                    'departman dağılımı ayrıntılı olarak incelendi. ' + FILLER * 20,
                    'notes/uzun_rapor.md', updated_at='2026-09-18')
        self.ingest('toplanti-notu', 'Toplantı için kısa bir not aldım.', 'notes/toplanti.md')
        for query in ('yaş farkı', 'arasında kaç yaş fark var'):
            self.assertEqual(self.ids(query)[0], 'kisa-not', query)
        self.assertIn('toplanti-notu', self.ids('notlar'))

    def test_both_spellings_find_the_note(self):
        self.ingest('gezinti', 'Məktəb gəzintisi üçün şənbə günü seçildi.', 'notes/gezinti.md')
        self.ingest('bag', 'Alma ağacı payızda əkiləcək.', 'notes/bag.md')
        for query in ('məktəb gəzintisi', 'mekteb gezintisi'):
            for strict in (False, True):
                with self.subTest(query=query, strict=strict):
                    found = self.store.context_for('claude', query, strict=strict, explicit=not strict)['records']
                    self.assertEqual({item['source'] for item in found}, {'notes/gezinti.md'})

    def test_single_word_and_locative_ki(self):
        self.notes(yedekleme='Kütüphane sunucusunda gece yedeklemesi çalışıyor.',
                   depo='Depo anahtarı mavi çekmecede duruyor.', telefon='Telefon yedeği her pazar alınır.',
                   bahce='Bahçe çiti salı günü boyanacak.', mutfak='Mutfak alışverişi: elma, ekmek, zeytinyağı.')
        self.ingest('gunluk', 'Gün sonu kaydı. ' + FILLER * 30, 'daily/2026-09-18.md')
        self.assertEqual(self.ids('kütüphanesi'), ['yedekleme'])
        for query in ('kütüphanesi', 'kütüphanenin yedeklemeleri'):
            self.assertEqual(self.ids(query, strict=True), ['yedekleme'])
        self.answers('telefon', 'telefonda yedek var mı', 'telefondaki yedek ne zaman alınıyor')
        self.answers('depo', 'depodaki anahtar nerede')
        self.notes(masa='Metin masanın üzerinde kaldı, işte o kadar; kontrol yarın. Aynı anda iki iş var. '
                        'Sıra bizde, bastı, önce orta boy, dışarıda rüzgar.')
        self.answers(None, 'şu üzerindeki yorumu kontrol et', 'bunun içindeki metni düzelt', 'şu andaki metni düzelt',
                     'işteki kontrol listesi', 'sıradaki metni düzelt', 'baştaki metni düzelt',
                     'öncesindeki metni düzelt', 'ortadaki metni düzelt', 'dışardaki masa rengi')

    def test_genitive_and_roots_ending_in_n(self):
        self.notes(paket='Altı aylık paket fiyatı 900 lira.', gezi='Roma gezisinin özeti burada.',
                   kapi='Kapı bakımı asla ertelenmez.', kira='Ofis kira bedeli aylık 18.500 lira.',
                   vade='Vergi vade tarihi ayın sonu.', koy='Şirince köyü nüfusu 600 kişi.',
                   yas='Elif yaşı kaydı yenilendi.', balo='Mezuniyet balo salonu tutuldu.',
                   balon='Sıcak hava balon turu iptal.')
        self.assertEqual(self.ids('vadenin tarihi')[0], 'vade')
        self.answers('kira', 'kiranın bedeli ne', 'KİRANIN BEDELİ')
        self.answers('balon', 'balonun turu')
        self.answers('koy', 'köyünün nüfusu kaç')
        self.answers('yas', 'yaşının kaydı')
        self.answers(None, 'altının fiyatı ne', 'ALTININ FİYATI', 'romanın özeti', 'aslanın bakımı')

    def test_literal_spelling_distinguishes_a_second_stem(self):
        self.notes(kulube='Köpek kulübesi yağmurda su alıyor.', kulup='Satranç kulübü çatıda, köpek giremez.',
                   yasa='Dernekler yasası defteri altı yıl saklatıyor.', yas='Yaşa bakmadan herkes dernekler gününe gelebilir.',
                   sapka='Kaptanin sapkasi depoda.', site='Site bakımı bitti.', bitisik='Müşterinin epostasını karta yazdık.',
                   tireli='Kargonun e-postası destek kutusuna düşüyor.', kutu='Posta kutusu müşteri tarafında, kargo zili çalmıyor.')
        self.answers('kulube', 'Köpek kulübesini nereye koyduk?', 'kopek kulubesini nereye koyduk')
        self.answers('yasa', 'Dernekler yasasını okudun mu?')
        self.answers('sapka', 'Kaptanın şapkasını nereye koyduk?')
        self.answers('bitisik', 'Müşterinin e-postasını bulur musun?')
        self.answers('tireli', 'Kargonun e-postasını nerede arayayım?')
        self.answers(None, 'site sitesini')

    def test_a_case_ending_after_the_possessive_finds_the_newer_note_too(self):
        # "sitesini" stems to "sites": only the old plan, which repeats that very form, was delivered.
        self.ingest('plan', 'Kestane kafenin sitesini Ghost üzerine kuruyoruz.', 'projects/kestane/plan.md')
        self.ingest('karar', 'Karar değişti: Kestane sitesi Eleventy ile statik yayınlanıyor.', 'projects/kestane/karar.md')
        self.assertEqual(set(self.context("Kestane'nin sitesini hangi altyapıyla yayınlıyoruz?")), {'plan', 'karar'})
        self.assertEqual(set(self.context("KESTANE'NİN SİTESİNİ TAŞI")), {'plan', 'karar'})

    def test_everyday_words_are_not_second_stems(self):
        self.notes(toplanti='Sunucu ekibi pazartesi toplanır. Her toplantıda en çok üç konu konuşulur.',
                   oda='Sunucu kendi odasında durur. Aynı oda yazın geri verilir.')
        self.assertEqual(self.ids('Sunucu ekibi konusunu özetle')[0], 'toplanti')
        self.answers(None, 'Sunucu soğutması konusunu özetle', 'Sunucu sogutmasi konusunu ozetle')
        self.notes(isaretsiz='Sunucu ekibiyle iki konu konusuldu.', konum='Sunucunun konumu Ankara, yeni konum için üç konu açık.',
                   konular='Sunucu ekibinde konular bitti, konulardan biri kaldı.',
                   park='Sunucu taşınırken başka araç bulundu, burada park zor.',
                   gundem='Sunucu ekibi: üç konu: fiyat, yer, tarih.\nBu konu: açık kaldı.')
        self.answers(None, 'Sunucu soğutması konusunu özetle', 'Sunucu sogutmasi konusunu ozetle',
                     *(f'Sunucu soğutması {word} göster' for word in ('kendisini', 'aynısını', 'gerisini', 'başkasını', 'burasını')))

    def test_a_possessive_names_the_topic(self):
        self.notes(tez='TEZ KONUSU: kahvehaneler, danışman Aylin.', plan='Tez üç konu başlığına bölündü.',
                   anahtar='Anahtarın aynısı komşuda duruyor.', baski='Kitabın baskı sayısı iki bin.')
        self.answers('tez', 'Tezimin konusunu ne seçmiştim?', 'tezimin konusunu ne secmistim')
        self.answers('anahtar', 'Anahtarın aynısını kime verdik?')
        self.answers('baski', 'Kitabın baskısını ne yaptık?')
        for i, form in enumerate(('konusunda', 'konusuna', 'konusunun', 'konusuyla')):
            self.ingest(f'proje{i}', f'Sergi{i} {form} karar Aylin Hocanın.', f'projects/{i}.md')
            self.answers(f'proje{i}', f'Sergi{i} konusunu ne yaptık?')
        for i, form in enumerate(('konumuz', 'konumuzu', 'konunuz', 'konuları', 'konularımız', 'KONUMUZ')):
            self.ingest(f'bizim{i}', f'Fuar{i} {form} Aylin Hocada.', f'projects/bizim{i}.md')
            self.answers(f'bizim{i}', f'Fuar{i} konusunu hatırlat', f'fuar{i} konusunu hatirlat')

    def test_konu_as_a_label_names_the_topic(self):
        forms = ('Konu: kahvehaneler.', '- **Konu:** kahvehaneler.', '**KONU**: kahvehaneler.', '## Konu\nKahvehaneler.',
                 '| Konu | kahvehaneler |\n|---|---|', '1. Konu: kahvehaneler.', '## Konu\r\nKahvehaneler.')
        for number, form in enumerate(forms):
            self.ingest(f'tez{number}', form, f'notes/Tez{number}.md')
            self.answers(f'tez{number}', f'tez{number} konusunu hatırlat', f'Tez{number} konusuna bakalım',
                         f'tez{number} konusunu ne secmistim')

    def test_address_and_order_possessives(self):
        self.notes(yalin='Depo adres: Rıhtım Caddesi 4.', ekli='Şantiye adresi: Çınar Sokak 9.',
                   siparis='Toptancı sipariş takvimi: her salı.', arka='Arka kapı salı boyanacak.',
                   cit='Bahçe ekibiyle konuş, çit yarım kaldı.')
        self.answers('yalin', 'depo adresi neydi', 'depo adresinde kim var')
        self.answers('ekli', 'şantiye adres', 'şantiye adresimiz')
        self.answers('siparis', 'toptancı siparişi ne zaman', 'toptanci siparisi ne zaman', 'toptancı siparişini ne zaman veriyoruz')
        self.answers(None, 'arkadaşını salı ara', 'Bahçe çiçeği konusu ne oldu', 'bahçe konusu neydi')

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

    def test_word_coverage(self):
        for query, text, missing in (
            ('kiranın bedeli', 'Ofis kira bedeli', []), ('altının fiyatı', 'Altı aylık paket fiyatı 900 lira.', ['altinin']),
            ('sitesini taşı', 'Kestane sitesi', ['tasi']), ('e-postasını taşı', 'e-postası', ['tasi']),
            ('depo adresi', 'Depo adres: Rıhtım', []), ('Elif bütçesi ne, bütçesini kim onayladı', 'Elif bütçesi 3 bin.', ['onayladi']),
            ('depo adresi neydi, adresini yaz', 'Depo adresi: Rıhtım', ['yaz']),
            ('Elif bütçesi ne, bütçesini yaz', 'Elif geldi.', ['butcesi', 'yaz']),
            ('depo kuruş hesabı', 'Depo kuru temizleme hesabı', ['kurus']), ('elmas yüzük', 'Elma ve yüzük masada', ['elmas']),
        ):
            self.assertEqual(runtime.query_term_coverage(query, [{'text': text}])[1], missing, query)

    def test_grouped_prices_and_years(self):
        self.notes(kombi='Kombi teklifi 18.500 TL, montaj dahil.', cati='Çatı teklifi 18.500.000 TL geldi, 500 kiremit var.',
                   boya='Boya teklifi 500 TL.', klima='Klima teklifi 24.750,00 TL.', kaporta='Arabaya 2.000 TL kaporta masrafı.',
                   aidat='Site aidatı 2.000 TL.', kart='Üyelik kartı 15.000 yıldız verdi.')
        for amount, expected in ((18500, 'kombi'), (18500000, 'cati'), (28500, None), (24750, 'klima')):
            self.answers(expected, f'teklif {amount} müydü')
        self.answers(None, '2000 model araba', 'site 2000 yılında mı yapıldı')
        self.answers('aidat', 'aidat 2000 miydi')
        self.answers('kart', 'kartta 15000 yıldız var mı')
        self.assertEqual(runtime._grouped_numbers('D-1234'), {})

    def test_coverage_needs_the_whole_number(self):
        for text, missing in (('Kombi teklifi 18.500 TL', []), ('Kombi teklifi 18.500,00 TL', []),
                              ('Kombi teklifi 500 TL', ['18500']), ('Kombi teklifi 118.500 TL', ['18500']),
                              ('Kombi teklifi 18.500.000 TL', ['18500'])):
            with self.subTest(text=text):
                self.assertEqual(runtime.query_term_coverage('kombi teklifi 18500', [{'text': text}])[1], missing)

    def test_passive_verbs_and_names(self):
        # #430. Another conjugation must still match, a truncated name must stay silent.
        self.notes(mem0='Mem0 kurulmasın; yerel hafıza yeterli, bulut bağımlılığı istenmiyor.',
                   tarih='Kaydın tarihi frontmatter alanında saklanır, dosya adında değil.',
                   docker='Docker imajı her sürümde yeniden derlenir.', mutfak='Mutfak alışverişi: elma, ekmek, zeytinyağı.',
                   claude='Claude Code rehberi: araç çalıştırma ve bellek ayarları burada saklanır.')
        self.assertEqual(self.ids('kayıt tarihi nerede')[0], 'tarih')
        self.answers('mem0', 'Mem0 kurulmalı mı?')
        self.answers('claude', 'Claude ayarları nerede', "Claude'da bellek ayarları", "Claude'un ayarları", 'Claude')
        self.answers(None, 'clau')

    def test_case_endings_after_a_name_in_x(self):
        self.notes(linux='Linux makinede yedek betiği cron ile çalışır.', windows='Windows makinede yedek betiği elle çalışır.',
                   nginx='Nginx ters vekil ayarı.', apache='Apache ters vekil ayarı.')
        for query, expected in (('linuxta', 'linux'), ('linuxtan', 'linux'), ('linuxtaki', 'linux'), ('linuxda', 'linux'),
                                ('linuxdan', 'linux'), ("Linux'tan", 'linux'), ('nginxte', 'nginx'), ('nginxten', 'nginx')):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [expected])
        self.answers('nginx', 'nginxten ters vekil')
        # A word in -xt with the dative keeps its t.
        for word in ('context', 'richtext', 'plaintext', 'hypertext', 'text'):
            self.assertEqual({runtime._stem(word + ending) for ending in ('', 'e', 'i', 'te', 'ten')}, {word})

    def test_active_verbs_vowel_loss_and_infinitive_requests(self):
        # #430. Infinitives and imperatives should not bring back a past tense.
        self.notes(zirkon='Zirkon yedekleme servisi her gece çalışır.', kobalt='Kobalt kuyruğu dün gece çalıştı, sonra kapatıldı.',
                   devir='Nikel deposunun devri 12 Mart tarihinde tamamlandı.', devre='Lehim istasyonu: devre kartı ve havya ayarları.',
                   mem='claude-mem eklentisi kurulmasın; yerel hafıza yeterli.', eposta='Eposta ayarları: giden sunucu ve imza.',
                   claude='Claude Code rehberi: araç çalıştırma ve bellek ayarları burada saklanır.',
                   mutfak='Mutfak alışverişi: elma, ekmek, zeytinyağı.')
        self.answers('zirkon', 'Zirkon çalışıyor mu?', 'zirkon çalıştı mı')
        self.answers('kobalt', 'Kobalt çalışır mı?', 'kobalt çalışmalı')
        self.answers('devir', 'nikel devir')
        self.answers('mem', 'claudemem kurulmalı mı?')
        self.answers(None, 'lehim devir', 'şu testleri çalıştır ve sonucu göster', 'çalış')
        self.assertEqual(self.context('claude-mem kurulmalı mı?')[0], 'mem')
        self.assertEqual(self.ids('e-posta ayarları')[0], 'eposta')
        self.notes(derleme='Derleme betiği kodu yeniden çalıştırdı; testler geçti.', rapor='Rapor sonucu dün akşam ekibe gönderdi.')
        self.answers(None, 'kodu çalıştırmak için ne lazım', 'sonucu göndermek gerekir mi')
        self.answers('derleme', 'derleme betiği kodu çalıştırdı mı')

    def test_my_leave_finds_the_note_about_leave(self):
        self.notes(tatil='Yıllık izin: 9 gün kaldı.', spor='Omuz fıtığı için egzersiz: lastikle dışa açış.')
        self.answers('tatil', 'yıllık iznim ne kadar', 'yıllık iznimden kaç gün kaldı')
        self.answers('spor', 'omzum için egzersiz neydi')

    def test_a_softened_t_finds_the_note_that_keeps_it(self):
        self.notes(kapi='Kilit değişti, yedeği komşuda.', cilt='Cilt için doktor nemlendirici önerdi.')
        self.answers('kapi', 'kilidin yedeği kimde')
        self.answers('cilt', 'cildim için ne önermişti')
        self.notes(davetiye='Davetiye için kalın kağıt seçildi, 300 lira tuttu.', aidat='Aidat 900 lira, senede iki kez.')
        self.answers('davetiye', 'kağıda kaç lira verdik')
        self.answers('kapi', 'kilide yedek yaptırdık mı')
        self.answers('aidat', 'senede kaç lira aidat')

    def test_a_noun_in_n_keeps_its_n(self):
        self.notes(ders='Matematik öğretmeni Zeynep, dersi salı günü.', kira='Dükkan kirası 12 bin lira, depozito iki ay.',
                   kayip='Cüzdan kayboldu, kartlar iptal edildi.', calisma='Ekip çalışması cuma gününe alındı.')
        self.answers('ders', 'öğretmenin dersi ne zaman')
        self.answers('kira', 'dükkanını kaç liraya kiraladık')
        self.assertEqual(self.ids('cüzdanını kaybetti mi'), ['kayip'])
        self.answers('calisma', 'ekip çalışmasını ne zamana almıştık')

    def test_of_teaching_is_still_found_where_no_teacher_is_named(self):
        self.notes(yontem='Yetişkinlere öğretme yöntemleri: tekrar ve soru.')
        self.answers('yontem', 'öğretmenin yöntemleri neydi')

    def test_my_pulse_and_our_stance_find_their_notes(self):
        self.notes(nabiz='Nabız dinlenirken 62 ölçüldü.', tavir='Zam için ortak tavır: önce yazılı teklif istenecek.')
        self.answers('nabiz', 'nabzım kaç ölçülmüştü')
        self.answers('tavir', 'tavrımız neydi')

    def test_my_neck_is_not_my_height(self):
        self.notes(boy='Boy: 180 cm. Kilo: 75 kg.', mama='Kedi maması bitti.')
        self.answers(None, 'boynum ağrıyor')
        self.answers('boy', 'boyum kaç cm', 'boyun kaç cm')
        self.notes(kompres='Boynuma sıcak kompres iyi geldi.')
        self.answers('kompres', 'boyun kompresi')
        self.answers('boy', 'boyum kaç cm', 'boyun kaç cm')
        self.notes(boyun='Boyun egzersizi: günde iki kez germe hareketi.')
        self.answers('boyun', 'boynum için hangi egzersizi yapıyordum')

    def test_one_hyphenated_word_does_not_pass_the_two_term_gate(self):
        # #430
        self.notes(bulten='E-posta bülteni: haftalık Mailchimp gönderimi ve abone listesi temizliği.',
                   nginx='Sunucuda UTF-8 karakter sorunu yaşandı; Nginx ayarı düzeltildi.',
                   maliyet='GPT-4 maliyet karşılaştırması: Claude ve Gemini fiyatları.',
                   imza='E-mail imzası: ad soyad ve şirket logosu.', eklenti='Claudemem eklentisi kurulmasın; yerel hafıza yeterli.')
        for n, text in enumerate(('Mutfak alışverişi: elma, ekmek, zeytinyağı.', 'Kitap listesi: roman, deneme, şiir.',
                                  'Spor programı: koşu, yüzme, bisiklet.', 'Tatil planı: Ege kıyısı, ağustos.')):
            self.ingest(f'f{n}', text, f'notes/f{n}.md')

        self.answers(None, 'Bu e-postayı daha kısa ve net yaz', 'e-posta adresimi nereye yazdım',
                     'şu e-maili İngilizceye çevir', 'dosyayı utf-8 olarak kaydet', 'gpt-4 ile bu fonksiyonu yeniden yaz')
        self.answers('bulten', 'e-posta bülteni ne zaman gidiyor')
        self.answers('nginx', 'utf-8 karakter sorunu')
        self.answers('eklenti', 'claude-mem kurulmalı mı')

    def test_one_root_answers_one_question_word(self):
        self.ingest('saglik', 'Boy: 180 cm. Kilo: 75 kg.', 'body/saglik.md')
        self.ingest('pano', 'Pano ölçüsü 120 cm x 80 cm, parçalar 20 cm.', 'notes/pano.md')
        self.ingest('kamera', 'Kamera odak mesafesi 30 cm.', 'notes/kamera.md')

        self.assertEqual(self.ids('benim boyum kaç cm?')[0], 'saglik')
        self.answers('saglik', 'benim boyum kaç cm?', 'BOYUM KAÇ CM')
        self.answers(None, 'boyum boyun')
        self.assertEqual(runtime._query_roots({'bunu', 'sunu'}, {'bun', 'sun'}.__contains__), {})
        self.ingest('zirkon', 'Boy projesi: zirkon seçildi.', 'notes/zirkon.md', project='boy')
        self.assertEqual(self.store.context_for('claude', 'boyum zirkon', project='boy', strict=True)['records'], [])

    def test_durum_and_verim_stay_apart_from_dur_and_ver(self):
        self.notes(durum1='Proje durumu: test aşamasında.', durum2='Sunucu durum raporu hazır.', dur='Kırmızı ışıkta dur.')
        self.assertCountEqual(self.ids('durum'), ['durum1', 'durum2'])
        self.notes(dur1='Zirkon rotasında dur.', dur2='Zirkon yolunda dur.', durum='Zirkon durum raporu.',
                   ver1='Zirkon kartını ajana ver.', ver2="Zirkon özetini Codex'e ver.", verim='Zirkon verim ölçümü.')
        self.assertEqual(self.ids('zirkon durum')[0], 'durum')
        self.assertEqual(self.ids('zirkon verim')[0], 'verim')

    def test_retrieval_distinguishes_verbs_from_nouns(self):
        self.notes(sozlesme='Müşteri sözleşmesini dün imzaladık.', yapilandirma='Sunucu yapılandırmasını geçen hafta yeniledik.',
                   calisma='Ekibin çalışmasını toplantıda inceledik.', ekip_verb='Ekip gece geç saate kadar çalıştı.')
        self.assertEqual(self.context('müşteri sözleşmesi'), ['sozlesme'])
        self.assertEqual(self.context('sunucu yapılandırması'), ['yapilandirma'])
        self.assertIn('sozlesme', self.ids('müşteri sözleşmesi', explicit=True))
        self.assertEqual(self.ids('ekip çalıştı', explicit=True)[0], 'ekip_verb')


class LegacyStateTest(VaultTestCase):
    """A pre-stemmer record is still searchable."""

    LEGACY = {'facts': {}, 'id': 'eski-kayit', 'kind': 'note', 'revision': 1,
              'source': 'notes/eski.md', 'status': 'active', 'supersedes': [],
              'text': 'Dükkanın yayın kararı defterde duruyor.',
              'updated_at': '2026-09-01', 'visibility': 'internal'}

    def test_state_written_before_the_stemmer_answers_inflected_queries(self):
        source = self.vault / self.LEGACY['source']
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(self.LEGACY['text'], encoding='utf-8')
        record = dict(self.LEGACY, source_sha256=hashlib.sha256(
            source.read_bytes()).hexdigest())
        # Byte-for-byte the row the pre-stemmer release wrote: same schema, same payload.
        payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        with sqlite3.connect(self.store.database) as db:
            db.execute('INSERT INTO records VALUES (?,?)', (record['id'], payload))
        db.close()
        reopened = runtime.MemoryStore(self.root / 'runtime', self.vault)
        self.addCleanup(reopened.close)
        found = reopened.retrieve('dükkanlardaki yayınlar')
        self.assertEqual([item['id'] for item in found['records']], ['eski-kayit'])


CALENDAR = 'Takvim: sonraki Claude anketi 9 Kasım, belli bir saat yok.'
GROCERY = 'Hafta sonu alışveriş listesi: elma, ekmek, zeytinyağı.'
BOARD = 'Okul kurulu toplantısı cuma günü.'


class TypoToleranceTest(VaultTestCase):
    def setUp(self):
        super().setUp()
        self.ingest('calendar', CALENDAR, 'knowledge/takvim.md')
        self.ingest('grocery', GROCERY, 'notes/alisveris.md')
        self.ingest('board', BOARD, 'notes/kurul.md')

    def sources(self, query, **kwargs):
        return [c['source'] for c in self.store.retrieve(query, **kwargs)['citations']]

    def test_typo_recall_and_silence(self):
        self.assertEqual(self.sources('cluade ankeit ne zmana'), ['knowledge/takvim.md'])
        for query in ('kuantum fiziği ödevi', 'kuralları'):
            self.assertEqual(self.sources(query), [], query)
        self.assertEqual(self.sources('cluade ankeit zmana', strict=True), [])

    def test_typo_candidates_keep_visibility_trust_status_and_freshness_gates(self):
        query = 'cluade ankeit zmana'
        for name, metadata in (
                ('private', {'visibility': 'private'}),
                ('untrusted', {'trust': 'untrusted'}),
                ('archived', {'status': 'archived'})):
            self.ingest(name, CALENDAR, f'notes/{name}.md', **metadata)
        self.ingest('stale', CALENDAR, 'notes/stale.md')
        (self.vault / 'notes/stale.md').write_text('Replaced source.', encoding='utf-8')
        self.assertEqual(self.sources(query), ['knowledge/takvim.md'])
        self.assertEqual(self.sources(query, audience='public'), [])

    def test_typo_candidates_cannot_cross_an_explicit_project(self):
        self.ingest('other', CALENDAR, 'notes/other-project.md', project='other')
        self.assertEqual(self.sources('cluade ankeit zmana', project='other'),
                         ['notes/other-project.md'])

    def test_apostrophe_note_name_lookup(self):
        from beyin_v3_passage import note_name
        self.assertEqual(note_name("İzmir'deki notu aç"), "İzmir")
        self.assertEqual(note_name("Kira'nın notuna bak"), "Kira")
        self.assertEqual(note_name("O'Connor notuna bak"), "O'Connor")
        self.assertEqual(note_name("O'Connor'ın notuna bak"), "O'Connor")
        self.assertEqual(note_name("Ali'nin Yeri notunu aç"), "Ali'nin Yeri")
        self.ingest('izmir', 'Şube adresi güncellendi.', 'knowledge/Izmir.md', title='İzmir')
        self.ingest('other', 'Başka bir şehir kaydı.', 'knowledge/Diger.md', title='Diğer')
        self.answers('izmir', "İzmir'deki notu aç", "İzmir'in notunu getir")


if __name__ == '__main__':
    unittest.main()
