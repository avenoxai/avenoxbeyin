# Uzun bir nottaki birden fazla karar nasıl sınanır?

[#1596](https://github.com/avenoxai/avenoxbeyin/issues/1596) için sentetik bir örnek.
Aynı fırının kutusu teslim edilmişken dağıtım rotası hâlâ açık olabilir.
Planlanan bir açılış tarihi de açılışın gerçekleştiği anlamına gelmez.

> Limon fırını için ne teslim edildi, açılış tarihi ve rota seçimi belli mi?

## Tekrar

Depo kökünde Python 3.11 veya üstüyle çalıştırın.

```sh
python -B bench/dated_evidence.py
python -B tests/v3_dated_evidence_test.py
```

Her koşul ayrı bir geçici kasa, kullanıcı dizini ve indeks kullanır. Yalnızca
betiğin ürettiği tek Türkçe not okunur. Ağ, dış model, hesap ve kurulum gerekmez.

- `cli` doğrudan `context --no-sync --limit 5 --budget-chars 5000` sonucunu okur.
- `job` otomatik bağlam için `hook run prompt-context --harness codex --budget-ms 3800`
  işini çalıştırır. Masaüstü uygulaması ve gerçek konuşma geçmişi ölçülmez.
- Her iki yolda da yalnızca dönen not metninde birebir görülen cümleler sayılır.
  Kaynağın listelenmesi, içindeki her bilginin taşındığı anlamına gelmez.

## Okuma anahtarı

`box` teslim, `old` henüz hazırlanmamış eski kutu, `open` rota seçimi açık,
`closed` rota seçildi, `date` deneme açılışı hedefi demek. Bir satırda eski ve
yeni cümleler birlikte çıkabilir. Aşağıdaki tablo beklenen **güncel cümlelerin**
kaçının bulunduğunu gösterir. Eski bilginin de döndüğünü ham çıktıda ayrıca görün.

Test ortamı Windows, Python 3.12, ana dal `79d0aec0` (3.28.2).
Her hücrede soldaki sayı açık komut, sağdaki sayı otomatik bağlam işidir.

| Durum | Aranan güncel bilgiler | Birleşik soru | + Tarih sorgusu | Tarihli bölümleri kontrol |
| --- | --- | --- | --- | --- |
| early | box, open | 2 / 2 | 2 / 2 | 2 / 2 |
| late | box, open, date | 2 / 2 | 3 / 3 | 3 / 3 |
| short | box, open, date | 3 / 3 | 3 / 3 | 3 / 3 |
| revised | box, closed, date | 2 / 2 | 3 / 3 | 3 / 3 |
| reversed | box, closed, date | 1 / 2 | 1 / 2 | 3 / 3 |
| Toplam, her yolda 14 | | 10 / 11 | 12 / 13 | 14 / 14 |

`early` kesitinde tarih fiziksel olarak yoktur. Tablodaki diğer dört durumda tek kelimelik
**açılış** sorgusu her iki yolda da tarihi buldu. Bu sonuç, karışık bir indekste
geleceğin bilgisinin filtrelendiğini göstermez.

`short` durumunda aynı bilgiler daha az dolgu metniyle tek seferde geliyor.
`revised` durumunda son karar başa yazılıyor. `reversed` aynı bölümleri ters
sıraya koyuyor. Son durumda açık komut eski teslim ve rota durumlarını getiriyor,
yeni teslim ve seçilmiş rota yok. Tarih zaten göründüğünden yalnız tarih sormak
bu yanılgıyı gidermiyor.

## Olumsuz kontrol

Beş ana koşulun dışında `mention` denemesi, `late` notunda teslim cümlesinin
yanına yalnız “Ayrıca açılış tarihi konuşuldu.” ekliyor. İki yol da “açılış tarihi”
ifadesini görünce ek sorguyu atlıyor. Gerçek tarih farklı bir bölümde kaldığı için
açık komut 2/3, otomatik iş 1/3 güncel cümle getiriyor. “açılış” tek başına
sorulsa da açık komutta hedef bulunmuyor. Başlık kontrolü ikisinde de 3/3.
Altı durumu birlikte sayarsak açık komut 12/17 → 14/17 ve otomatik iş
12/17 → 14/17. Bilinen kaynağa bakmanın bu örnekteki üst sınırı 17/17.
Konu adıyla karşılaşmak, iddiayı destekleyen cümleyi bulmak anlamına gelmiyor.

## Eksik bölümün başlığı

Otomatik bağlam, gönderilmeyen bir bölümün başlığında sorunun karşılanmayan bir
kelimesi geçiyorsa bunu `omitted_sections` alanında söyler. `late` ve `revised`
durumunda açılış tarihi, `mention` ve `reversed` durumunda rota seçimi başlığı
görünür. Yukarıdaki sayılar değişmez, çünkü alan bölümün içeriğini taşımaz.
`mention` durumunda açılış tarihinin eksik olduğu söylenmez: kelimeler dönen
metinde geçer.

## Denenen yaklaşım ve sınırı

1. Birleşik soruya dönen metinde “açılış tarihi” ifadesi yoksa bir ek sorgu
   kullan. Bu örnekte ek sorgu “Limon fırını açılış tarihi”. Tek kelimelik
   bağımsız kontrol bu birleşime katılmaz. İfade eşlemesi eksik bir yanıtı her
   zaman tanıyamaz. Ek sorgunun maliyeti vardır.
2. Tek yetkili sentetik not aramada görünmüşse ilgili üç başlığı ayrı ayrı
   denetle. Her başlığın son tarihindeki kısa karar cümlesini al. Aynı gün iki
   ayrı karar varsa bu konu için sonuç verme. Başka işletmenin veya başka
   konunun teslimini bu karara taşıma.

İkinci adım, örnek notun biçimini bilen okurun yapabileceği kaynak denetimini
canlandırır. Not bellekte zaten hazırdır. Arama sonuçlarından ibaret değildir,
üretimde rastgele kaynak açmaz ve yeni bir varsayılan davranış önermez.
Son sütun, biçimi bilinen kaynaktan okumanın bu örnekteki üst sınırıdır. Modelin doğru yanıt
verme oranı değildir. Gerçek notlarda son tarih tek başına yetki, karar veya
geçerlilik garantisi vermez.

[Otomatik seçim](../template/.claude/scripts/beyin_v3_passage.py) bir kaynakta
en iyi parçayı ve kalan bütçede yardımcı parçaları değerlendirir. [Açık komutun
metin seçimi](../template/.claude/scripts/beyin_v3.py) farklıdır.
Bu karşılaştırmada bir kaynak var. Kaynak bulunduğu halde yanıtın parçası
eksilebiliyor. Sıralama, kırpma ve bütçenin ayrı etkileri ölçülmedi.

Gerçek kullanım için tartışılabilecek seçenek, önce bulunmuş metinde eksik bir
alt soruya ait **kanıt** olup olmadığına bakmak. Yalnız gerektiğinde aynı proje,
izin, kaynak güncelliği ve bütçe sınırları içinde tek dar sorgu denenebilir.
Güvenilir güncel kaynak doğrulanamıyorsa veya çelişki çözülmüyorsa o bölümü
belirsiz bırakmak daha güvenli. Bu seçenek üretime eklenmedi.

Örnek bir gerileme ölçümüdür. Kontroller konu ayrımını ve kaynak denetimini
sınar. Bugünkü arama eksiklerinin gelecekte de sürmesini şart koşmaz.
