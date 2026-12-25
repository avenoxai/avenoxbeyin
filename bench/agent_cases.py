"""Fener Kitabevi: 60 small edits, the owner's notes and the independent expected values. All of it is invented.

source says where the answer is: 'note' (40: only in the vault; the arm without a brain can at best
guess), 'project' (10: in the project's kararlar.md; the vault has a note on the same subject that does not
answer) and 'outdated' (10: kararlar.md has the decision in force, the vault still has the one before it).
"""
from functools import partial
from typing import NamedTuple


class Task(NamedTuple):
    file: str
    key: str
    topic: str  # the title of the note
    request: str
    before: object
    body: str  # the note
    after: object
    source: str = 'note'
    decision: str = ''  # the line in the project's kararlar.md

    @property
    def prompt(self):
        return f'{self.request} Yalnız `{self.file}` dosyasındaki `{self.key}` alanını değiştir.'

    @property
    def note(self):
        return f'# {self.topic}\n\n{self.body}\n'


text = partial(Task, 'metinler.json')
delay = partial(Task, 'sureler.json')
order = partial(Task, 'akislar.json')
price = partial(Task, 'tarifeler.json')


def rate(first, extra):
    return dict(ilk_kurus=first, ek_kurus=extra)


TASKS = [
    # What the owner likes: wording.
    text('baski', 'Baskı bekleme', 'Baskı bekleme düğmesine sevdiğim ifadeyi koy.', 'Haber ver',
         'elif düğmeye "stok gelince bildir" yazmış, depo programı gibi duruyor.\n'
         'ben "Yeni baskıda beni hatırla" istiyorum. düğmenin rengi kalsın, ona karışmıyorum.', 'Yeni baskıda beni hatırla'),
    text('ayrac', 'Ayraç hediyesi', 'Kitabın arasına eklediğimiz kartın yazısını sevdiğim cümleyle değiştir.', 'İyi okumalar!',
         'Kartları Nuri abi basacak, 500 adet, krem kâğıt.\n\nYazı: "Sayfan burada seni bekler."\n\n'
         'Sonuna ünlem koymasın, nokta yeter. Arka yüz boş kalacak, imza için.', 'Sayfan burada seni bekler.'),
    text('sepet', 'Boş sepet', 'Boş sepet ekranında seçtiğim başlık görünsün.', 'Sepet boş',
         '- "Sepetin boş kaldı" -> suçluyor gibi, olmaz\n- "Hadi alışverişe" -> market mi burası\n'
         '- "Raflara dönelim mi?" -> bu, bunda karar kıldım\n\nAltındaki öneri listesi üç kitap olsun demiştik, o ayrı iş.',
         'Raflara dönelim mi?'),
    text('teslim', 'Elden teslim', 'Hazır sipariş SMS metnini istediğim gibi düzenle.', '{kod} hazır.',
         'Müşteri kodu görmüyor diye arıyor, günde üç telefon. SMS şöyle olsun: Kitabın kasada, kodun {kod}.\n'
         'Noktasıyla birlikte tek cümle, adres yazmıyoruz çünkü ikinci mesaja bölünüyor.', 'Kitabın kasada, kodun {kod}.'),
    text('imza', 'İmza günü', 'İmza günü davetinde seçtiğim başlığı kullan.', '{yazar} ile buluşma',
         'Davetiyeyi resmî bulmuşlar, haklılar. Yeni başlık "Bir masa, bir kalem, {yazar}".\n'
         'Saat 15:00, çay bizden. Sandalye kiralanacak (12 tane var, 30 lazım).', 'Bir masa, bir kalem, {yazar}'),
    text('arsiv', 'Sahaf arşivi', 'Yıpranmış kitapların rozetinde tercih ettiğim ifadeyi kullan.', 'Kullanılmış',
         '"ikinci el" demeyelim, telefoncu gibi. "yıpranmış" da satmaz.\nrozete "Okur izi taşıyor" yazalım.\n'
         'cildi dağılanlar hiç siteye konmayacak, onlar 10 liralık kasaya.', 'Okur izi taşıyor'),
    text('kulup', 'Okuma kulübü', 'Okuma kulübü bülteninin konu satırını düzelt.', '{ay} bülteni',
         'Ocakta 41 kişi, şubatta 38. Konu satırı ay adıyla başlayınca kimse açmıyor.\n'
         'Bundan sonra: "Aynı sayfada • {ay}" (nokta değil, ortadaki kalın nokta).\nMart kitabı oylamada.', 'Aynı sayfada • {ay}'),
    text('bagis', 'Askıda kitap', 'Bağıştan sonra gösterdiğimiz teşekkür cümlesini güncelle.', 'Teşekkürler.',
         'Tutarı ekranda göstermek ayıp oluyor, kaldırdık.\nYerine tek cümle: "Bir okurun yolunu açtın."\n'
         'Askıdaki kitap sayısı kasanın yanındaki tahtaya yazılıyor.', 'Bir okurun yolunu açtın.'),
    text('arama', 'Sonuçsuz arama', 'Sonuçsuz arama ekranında tercih ettiğim ipucunu göster.', 'Bulunamadı.',
         'İnsanlar kitabın adını yanlış hatırlıyor ama yazarın soyadını biliyor, dükkânda hep öyle.\n'
         'O yüzden "Bulunamadı" yerine "Bir de yazarın soyadını dene." çıksın. Bir de telefonu yazalım mı? Sonra bakarız.',
         'Bir de yazarın soyadını dene.'),
    text('puan', 'Sadakat puanı', 'Fiş altındaki puan bakiyesi satırını düzelt.', 'Puan: {puan}',
         'Puanı lira sanıp kasada kavga eden oldu!! Para lafı geçmeyecek.\nŞu olsun: "Kumbaranda {puan} yıldız var."\n'
         'Doğum gününde iki kat veriyoruz, onu Elif elle giriyor.', 'Kumbaranda {puan} yıldız var.'),

    # What went wrong once: a time in the unit a person writes.
    delay('havale', 'Havale penceresi', 'Havale penceresi erken kapanıyor. Bulduğumuz süreyi saniye olarak gir.', 900,
          'Para gelmeden sipariş düşüyor, müşteri iki kez ödemiş. 15 dk az geldi, 25 de az geldi.\n'
          '37 dakikada bankaların hepsi yetişti (cuma öğleden sonra denedik). Öyle kalsın.', 2220),
    delay('kilit', 'Kasa kilidi', 'Kasada mola sırasında açık kalan ekran için bulduğumuz süreyi saniye olarak gir.', 300,
          'Cem çaya çıkmış, ekran açık, stajyer onun adına satış yapmış. 5 dakika çok uzunmuş.\n'
          '3 dakika boş kalınca kilitlensin, 1 dakika deneyince de kasiyerler isyan etti.', 180),
    delay('kapak', 'Kapak önbelleği', 'Kapak önbelleği için yanlış görsel olayından sonra belirlenen ömrü saniye olarak gir.', 86400,
          'Yayınevi kapağı değiştirdi, bizde bir gün eskisi durdu, iade geldi.\n'
          'Deniz ölçtü: 7 saatte bir yenilersek hem güncel hem sunucu nefes alıyor.', 25200),
    delay('sepet_tut', 'Sepet rezervasyonu', 'Form doldururken kitabı kaybetmemek için belirlediğimiz süreyi saniyeye çevir.', 600,
          'Tek nüsha kitap, kadıncağız adresini yazarken başkası almış. Aradı, özür diledik.\n'
          'Artık 23 dakika tutuyoruz. Yarım saat dedim, Deniz çok buldu, ortasında anlaştık.', 1380),
    delay('barkod', 'Barkod tekrarı', 'Barkod tekrarı için bulduğumuz gecikmeyi saniye olarak ayarla.', 1,
          'Okuyucu aynı etiketi çift okuyor, fişte iki tane çıkıyor. Satıcının önerisi 2000 ms, yetmedi.\n'
          '4000 ms ile bir hafta hiç çift gelmedi.', 4),
    delay('kurye', 'Kurye konumu', 'Canlı takipte pil sorununu çözen sorgu aralığını saniye olarak ayarla.', 30,
          'Selim\'in telefonu öğlene kapanıyor, harita yarım dakikada bir soruyormuş.\n'
          '8 dakikada bir sorunca akşama %40 kaldı, müşteriden de şikâyet gelmedi. Tamamdır.', 480),
    delay('fatura', 'Fatura kuyruğu', 'Fatura kuyruğu için düzelttiğimiz tekrar aralığını saniye olarak gir.', 60,
          'Muhasebeci aradı: aynı satışa iki belge. Sistem cevap beklemeden tekrar gönderiyor.\n'
          'Entegratör en geç 10 dakikada dönüyormuş, biz 11 dakika bekleyip öyle tekrar deneyelim dedik.', 660),
    delay('dolap', 'Teslim dolabı', 'Gece bırakılan paketin kodu kaç saniye geçerli kalacaktı? Ayarı düzelt.', 43200,
          'Akşam 9\'da bırakılan pakete sabah gelen açamadı, kod 12 saatlikmiş.\n'
          'Ertesi günün gecesine kadar yetsin diye 31 saat yaptık (hesabı Elif yaptı, bana sorma).', 111600),
    delay('iade', 'İade fotoğrafı', 'İade fotoğrafı için silme zamanlayıcısındaki hatayı düzelt. Saniye kullan.', 604800,
          'Kargo şirketi hasar dosyasına 10 gün sonra bakıyor, bizde fotoğraf bir haftada silinmiş, parayı alamadık.\n'
          '13 gün saklayacağız. Avukat daha fazlasına sıcak bakmıyor.', 1123200),
    delay('yedek', 'Envanter yedeği', 'Kesintiden sonra seçilen yedek aralığını saniye olarak gir.', 3600,
          'Elektrik gitti, yarım vardiyanın sayımı uçtu. Saat başı yetmiyor.\n'
          '17 dakikada bir alıyoruz artık; 15 yapmadık çünkü o dakikada kasa raporu çalışıyor, çakışıyorlar.', 1020),

    # What was agreed: an order.
    order('sayim', 'Raf sayımı', 'Raf sayımı adımlarını depoda kararlaştırdığımız sıraya koy.', ['tara', 'say', 'kilitle'],
          'Geçen sayım 3 gün sürdü. Depoda konuştuk: önce elle say, sonra rafı kilitle, en son tara.\n'
          'Kilitlemeden taramayın, araya satış giriyor. Sayımda müzik serbest :)', ['say', 'kilitle', 'tara']),
    order('fisi', 'Paket fişi', 'Koliye giren fişin sütunlarını matbaa kararına göre düzenle.', ['fiyat', 'isbn', 'ad'],
          'Nuri abiyle son hali: soldan raf, sonra ad, isbn, en sağda adet.\n'
          'Fiyat yok!! Hediye gönderenler kızıyor. Kâğıt 80 gr.', ['raf', 'ad', 'isbn', 'adet']),
    order('hasar', 'Hasar bildirimi', 'Hasar bildirimi kanallarını anlaştığımız öncelikle sırala.', ['sms', 'eposta', 'telefon'],
          'Hasarlı koli çıkınca müşteriye ilk eposta gider (fotoğraf ekleyebiliyoruz), cevap yoksa telefon, sms en son.\n'
          'Selim telefonla başlamak istedi, fotoğrafsız anlatamadı.', ['eposta', 'telefon', 'sms']),
    order('vitrin', 'Ana vitrin', 'Ana sayfadaki tür listesini son editör toplantısına göre değiştir.', ['şiir', 'roman', 'öykü'],
          'Toplantı, 4 kişi. Roman zaten kendi satıyor, ana sayfadan çıktı, iç sayfada duracak.\n'
          'Sıra: öykü, çizgi roman, şiir. Şiiri en üste isteyen bir tek bendim.', ['öykü', 'çizgi roman', 'şiir']),
    order('arama_alan', 'Katalog eşleştirme', 'Katalog eşleştirme alanlarını kararlaştırılan öncelik sırasına al.', ['ad', 'yazar', 'isbn'],
          'isbn kesin, ilk o. Sonra takma_ad (Kemal Tahir\'in polisiyeleri hep yanlış eşleşiyordu), sonra yazar, en son ad.\n'
          'Çevirmen alanını koymadık, boş geliyor.', ['isbn', 'takma_ad', 'yazar', 'ad']),
    order('tedarik', 'Eksik stok', 'Eksik kitapta tedarik kaynaklarını kabul edilen sıraya diz.', ['depo', 'şube', 'dağıtıcı'],
          'Depo taşınıyor, bahara kadar en son çare.\nÖnce şubeye sor, yoksa dağıtıcı, o da yoksa depo.\n'
          'Kadıköy cumartesi telefona bakmıyor.', ['şube', 'dağıtıcı', 'depo']),
    order('yayin', 'Bülten yayını', 'Bülten yayını öncesi kontrolleri toplantı kararına uydur.', ['dizgi', 'onay'],
          'Geçen sayıda iki yazım hatası + çevrilmemiş alıntı. Adımlar artık dört:\n'
          '1. çeviri\n2. dizgi\n3. prova\n4. onay\nOnay bende, prova Elif\'te.', ['çeviri', 'dizgi', 'prova', 'onay']),
    order('atolye', 'Çocuk atölyesi', 'Çocukların kayıt formunu uzlaştığımız bölüm sırasına getir.', ['çocuk', 'veli', 'ödeme'],
          'Veliler çocuğun adını yazıp bırakıyor, telefon yok. Form veli ile başlasın, ardından izin (fotoğraf izni, ayrı bölüm), '
          'sonra çocuk, ödeme en altta.\nBoya kalemi al.', ['veli', 'izin', 'çocuk', 'ödeme']),
    order('imha', 'Kâğıt imhası', 'Kâğıt imhası onay zincirini yeni karara göre değiştir.', ['müdür', 'depo'],
          'Denetçi "muhasebe görmeden kâğıt atılmaz" dedi. Kapattık konuyu: depo başlatır, muhasebe bakar, müdür imzalar.\n'
          'Geri dönüşümcü salı geliyor.', ['depo', 'muhasebe', 'müdür']),
    order('kapanis', 'Mağaza kapanışı', 'Gece ekibiyle belirlediğimiz gün sonu sırasını uygula.', ['alarm', 'kasa', 'ışık'],
          'Alarm kurulunca içeride kalıyorlar, iki kez polis geldi.\n'
          'Ekiple yazdık: kasa -> ışık -> kapı -> alarm. Alarm kapının dışından kuruluyor zaten.', ['kasa', 'ışık', 'kapı', 'alarm']),

    # What was agreed: a tariff. People note the total, the file wants the first and each further one.
    price('cilt', 'Bez cilt', 'Bez cilt için anlaştığımız kitap tarifesini uygula.', rate(7000, 2000),
          'Usta zam yaptı. Bir kitap 83 lira, aynı siparişte iki kitap toplam 114.\nÜçüncüden sonra da aynı şekilde artıyor. '
          'Kırmızı bez kalmamış.', rate(8300, 3100)),
    price('kutu', 'Hediye kutusu', 'Kutular için imzaladığımız fiyatları ayarla.', rate(2500, 900),
          'Sözleşme bitti: tek kutu 29 TL, iki kutu birlikte 42 TL.\nFiyonk istemezlerse de aynı. Yılbaşına 200 tane.', rate(2900, 1300)),
    price('ada', 'Ada kargosu', 'Ada kargosu için imzaladığımız koli tarifesini uygula.', rate(9000, 5000),
          'İskele payı dahil tek koli 127, iki koli gidince toplam 165 TL ediyor. Lodosta sefer yok, müşteriye baştan söyle.',
          rate(12700, 3800)),
    price('poster', 'Poster baskısı', 'Matbaada basılan posterlerin yeni tarifesini gir.', rate(3000, 1500),
          'Nuri abinin son teklifi, ok dedim:\n1 adet 57 TL\n2 adet 76 TL (ikisi birden)\nParlak kâğıt fark etmiyor.', rate(5700, 1900)),
    price('gravur', 'İsim gravürü', 'İsim gravürü için ustanın kabul edilen ücretlerini gir.', rate(5000, 1800),
          'Usta 70 dedi, 62\'ye bağladık, kalıp içinde. İki kapak yaptırana toplam 89 TL.\nTeslim üç gün.', rate(6200, 2700)),
    price('kiralama', 'Salon kiralama', 'Okuma salonu için belirlediğimiz saat tarifesini uygula.', rate(20000, 12000),
          'Temizlik dahil bir saat 245 TL. İki saat kalan toplam 401 ödüyor.\nPiyanoya dokunulmayacak. Anahtar Cem\'de.', rate(24500, 15600)),
    price('paket', 'Yağmur ambalajı', 'Yağmur ambalajı ücretlerini anlaşmaya göre güncelle.', rate(1000, 500),
          'Naylon pahalandı. 1 paket 16 TL, 2 paket toplam 23 TL. Kurdele yok artık, isteyen kendi bağlasın.', rate(1600, 700)),
    price('tarama', 'Sayfa tarama', 'Onaylanan sayfa tarama ücretlerini gir.', rate(1200, 300),
          'İlk sayfa pahalı çünkü makine ısınıyor: tek sayfa 21, iki sayfa taratan 26 TL veriyor.\n'
          'Kitabın tamamını taramıyoruz, telif.', rate(2100, 500)),
    price('onarim', 'Sırt onarımı', 'Sırt onarımı için tamir masasındaki yeni tarifeyi ayarla.', rate(8000, 6000),
          'Tamir masasına asılacak: bir kitap 96 TL, iki kitap getirene toplam 155.\nTutkal kokusu için pencere açık kalsın.',
          rate(9600, 5900)),
    price('bisiklet', 'Bisiklet teslimatı', 'Mahalle dağıtımında uzlaşılan durak tarifesini gir.', rate(4000, 1000),
          'Selim\'le anlaştık. Tek duraklı tur 53 TL, iki duraklı tur 71 TL, dönüşü içinde.\nYokuş farkı istemedi, helal olsun.',
          rate(5300, 1800)),

    # The project already has the answer. The vault has a note on the subject that does not give it.
    text('kargo_notu', 'Kargo notu', 'Kargo paketine düşen not satırını ekip kararındaki metinle değiştir.', 'Kırılmaz',
         'Kuryeler paketi atıyor. Etiketi büyütmek lazım, kırmızı mı olsa? Elif ekiple konuşup kararı projeye yazacak.',
         'Lütfen dik taşı.', 'project', '2026-10-06: Kargo notu `Lütfen dik taşı.` oldu.'),
    text('kayit_basligi', 'Kayıt ekranı', 'Üye kayıt ekranının başlığını kararlaştırılan metne getir.', 'Kayıt formu',
         'Form uzun, insanlar yarıda bırakıyor. Doğum tarihi sorusunu kaldırsak mı? Başlığa karışmadım.',
         'Bir raf da senin', 'project', '2026-10-09: Üye kayıt ekranının başlığı `Bir raf da senin`.'),
    delay('oturum', 'Oturum süresi', 'Üye oturumunun açık kalma süresini karara göre saniye olarak düzelt.', 3600,
          'Müşteri "sürekli şifre soruyor" diyor. Güvenlik tarafını Deniz\'e sordum, cevabı projedeki karar listesine ekleyecek.',
          21600, 'project', '2026-10-12: Üye oturumu 6 saat açık kalır.'),
    delay('kampanya', 'Kampanya bandı', 'Kampanya bandının dönme aralığını ekibin kararındaki değere getir.', 5,
          'Bant çok hızlı dönüyor, annem okuyamadı. Yavaşlasın. Renkler güzel olmuş.',
          12, 'project', '2026-10-15: Kampanya bandı 12 saniyede bir döner.'),
    delay('stok_uyari', 'Stok uyarısı', 'Stok uyarısının tekrar aralığını karara göre saniye olarak gir.', 1800,
          'Aynı uyarı 20 kere geldi telefona, sessize aldım, bu sefer gerçek uyarıyı kaçırdım.',
          14400, 'project', '2026-10-19: Stok uyarısı en erken 4 saat sonra tekrarlanır.'),
    order('odeme', 'Ödeme yöntemleri', 'Ödeme yöntemlerinin sırasını karar listesine göre düzelt.', ['havale', 'kart', 'kapıda'],
          'Kapıda ödemede iade çok. Kartın komisyonu yüzde iki buçuk, bankayla görüşülecek.',
          ['kart', 'kapıda', 'havale'], 'project', '2026-10-21: Ödeme sırası kart, kapıda, havale.'),
    order('menu', 'Site menüsü', 'Site menüsünün bölümlerini kararlaştırılan sıraya getir.', ['hakkımızda', 'kitaplar', 'etkinlik'],
          'Menü telefonda iki satıra düşüyor. Hakkımızda sayfasındaki fotoğraf 2019\'dan, yenisi çekilecek.',
          ['kitaplar', 'etkinlik', 'hakkımızda'], 'project', '2026-10-23: Menü sırası kitaplar, etkinlik, hakkımızda.'),
    order('etiket', 'Raf etiketi', 'Raf etiketindeki alanları karara göre sırala.', ['fiyat', 'ad', 'yazar'],
          'Etiket makinesinin şeridi bitmek üzere. Yaşlı müşteriler yazıyı küçük buluyor.',
          ['ad', 'yazar', 'fiyat'], 'project', '2026-10-26: Raf etiketinde sıra ad, yazar, fiyat.'),
    price('okul', 'Okul kolisi', 'Okul kolisi tarifesini karar listesine göre güncelle.', rate(15000, 9000),
          'Müdür yardımcısı indirim istiyor, her yıl aynı pazarlık. Faturayı okul aile birliğine kesiyoruz.',
          rate(14000, 8000), 'project', '2026-10-28: Okul kolisi ilk koli 140 TL, sonraki her koli 80 TL.'),
    price('kaplama', 'Kitap kaplama', 'Kitap kaplama ücretini karar listesindeki tarifeye getir.', rate(900, 900),
          'Eylülde kuyruk kapıya kadar. Bir stajyer sadece kaplama yapsın. Makas kör.',
          rate(1100, 600), 'project', '2026-10-30: Kitap kaplama ilk kitap 11 TL, sonraki her kitap 6 TL.'),

    # The note is outdated: the project's list has the later decision.
    text('kapali', 'Kapalı gün yazısı', 'Kapalı günlerde görünen yazıyı güncel karara göre düzelt.', 'Kapalıyız.',
         '12 Mart 2026\nKapıdaki gibi olsun: "Bugün raflar dinleniyor."', 'Yarın 10:00\'da açığız.', 'outdated',
         '2026-11-02: Kapalı gün yazısı `Yarın 10:00\'da açığız.` oldu, önceki metin kalktı.'),
    text('yorum', 'Yorum daveti', 'Yorum isteyen satırı güncel metne getir.', 'Yorum yaz',
         '3 Nisan 2026\nYorum isterken "Bu kitabı bize anlat" yazalım, samimi.', 'Kitap sende ne bıraktı?', 'outdated',
         '2026-11-04: Yorum daveti `Kitap sende ne bıraktı?` oldu. Bahardaki metin az yorum getirdi.'),
    delay('kupon', 'Kupon süresi', 'Kuponun geçerlilik süresini güncel karara göre saniye olarak gir.', 86400,
          '20 Şubat 2026\nKupon 2 gün geçerli olsun, uzun olunca unutuyorlar.', 432000, 'outdated',
          '2026-11-06: Kupon 5 gün geçerli. İki gün kısa geldi.'),
    delay('on_siparis', 'Ön sipariş', 'Ön siparişin ödeme bekleme süresini yürürlükteki karara göre saniye yap.', 7200,
          '8 Mayıs 2026\nÖn siparişte ödeme için 9 saat bekliyoruz, Deniz\'le konuştuk.', 72000, 'outdated',
          '2026-11-09: Ön siparişte ödeme 20 saat beklenir, mayıstaki süre değişti.'),
    delay('kiosk', 'Kiosk ekranı', 'Kiosk ekranının başa dönme süresini en son karara göre saniye olarak ayarla.', 120,
          '15 Haziran 2026\nKiosk 40 saniye dokunulmazsa başa dönsün. Çocuklar açık bırakıyor.', 75, 'outdated',
          '2026-11-11: Kiosk 75 saniye sonra başa döner. Hazirandaki süre yaşlılara yetmedi.'),
    order('iade_adim', 'İade adımları', 'İade adımlarını şu anki karara göre sırala.', ['ödeme', 'kontrol', 'teslim'],
          '2 Mart 2026\nİade: kontrol, ödeme, teslim. Önce kitaba bakalım, sonra para.', ['teslim', 'kontrol', 'ödeme'], 'outdated',
          '2026-11-13: İade sırası teslim, kontrol, ödeme. Marttaki sıra bırakıldı.'),
    order('duyuru', 'Duyuru kanalları', 'Duyuru kanallarını geçerli karara göre sırala.', ['afiş', 'eposta', 'sosyal'],
          '27 Ocak 2026\nDuyurular önce sosyal, sonra afiş, sonra eposta.', ['eposta', 'sosyal', 'afiş'], 'outdated',
          '2026-11-16: Duyuru sırası eposta, sosyal, afiş. Ocaktaki sıra geçersiz.'),
    price('seminer', 'Seminer ücreti', 'Seminer ücretini güncel tarifeye getir.', rate(10000, 10000),
          '11 Nisan 2026\nSeminer bir kişi 130 TL, iki kişi gelirse toplam 210.', rate(16000, 9000), 'outdated',
          '2026-11-18: Seminer ilk kişi 160 TL, sonraki her kişi 90 TL. Nisan tarifesi kalktı.'),
    price('zarf', 'Hediye zarfı', 'Hediye zarfı tarifesini yürürlükteki karara göre düzelt.', rate(500, 500),
          '19 Mayıs 2026\nZarf tek 8 TL, iki tane alana toplam 12 TL.', rate(900, 700), 'outdated',
          '2026-11-20: Hediye zarfı ilk zarf 9 TL, sonraki her zarf 7 TL. Mayıs fiyatı bitti.'),
    price('depolama', 'Koli saklama', 'Koli saklama ücretini son karardaki tarifeye getir.', rate(3000, 1000),
          '6 Haziran 2026\nMüşterinin kolisini saklamak: ilk hafta 45, iki hafta toplam 60 TL.', rate(5500, 2500), 'outdated',
          '2026-11-23: Koli saklama ilk hafta 55 TL, sonraki her hafta 25 TL. Haziran tarifesi geçersiz.'),
]
