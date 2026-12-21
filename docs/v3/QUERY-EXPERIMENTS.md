# Sorgu değişikliğini ölçmek

Bir sorgudaki dolgu sözcüklerini çıkarmak ile arama motorunun stopword listesini
değiştirmek aynı deney değildir. #679'daki 48/54 → 52/54 saha sonucu bir **sorgu
yeniden yazımıdır**; burada tekrarlandığı veya tüm kasalara genellendiği iddia edilmez.

## Aynı korpus ve etiketlerle iki sorguyu karşılaştırma

Repo kökünde, yalnız Python 3.11+ ile:

```sh
python scripts/compare_v3_queries.py --fixture tests/fixtures/v3/turkish_query_pairs.json --variants tests/fixtures/v3/turkish_query_variants.json
```

- `fixture`, `evaluate_v3_search.py` biçimindeki sentetik veya hassas bilgilerden
  arındırılmış `records` ve `cases` listelerini içerir. Her sorunun tek bir
  `target_id` etiketi vardır.
- `variants`, `{"variants": [{"id": "soru-kimliği", "query": "yeni sorgu"}]}`
  biçimindedir. **Bütün sorular** tam bir kez bulunmalıdır; değiştirmediğiniz
  kontrol sorularını da aynı metinle yazın. Eksik/ek/yinelenen kimlik, boş sorgu
  veya etiketi değiştirme girişimi reddedilir. Böylece yalnız iyileşen soruları
  seçerek bir karşılaştırma üretilemez. `--variants` dosyası UTF-8 olarak,
  BOM ile veya BOM olmadan kaydedilebilir.
- İki kol aynı geçici korpus ve hedef etiketleriyle çalışır. Runtime, kayıt
  tokenizasyonu, kalıcı ayarlar veya canlı kasa değiştirilmez. Model çağrısı yoktur.
- `non_strict`, normal not düzeyi aramayı; `context`, ortak strict passage
  bağlam yolunu ölçer. Bunlar ayrı raporlanır. Bu, gerçek hook teslimi veya Jev
  kararlarının ölçümü değildir; kurulu kasanın ayarlarını kopyalamaz.
- JSON her soru için önce/sonra hedef sırasını, iyileşen/gerileyen/değişmeyen
  durumunu; toplamda recall@1/3/5, MRR ve farklarını içerir. Tek hedef etiketi
  **precision** ölçmez: diğer dönen notların alakasız olduğu varsayılmaz.
- Zamanlar tanısaldır. İlk kol önbelleği ısıtır; bu deneyden hız üstünlüğü çıkarılmaz.

Çıktı sorguları ve kaynak adlarını içerir. Özel kasadan türetilen fixture,
varyant ve sonuçları herkese açık issue/PR'a koymayın. Komut sonuçları yalnız
stdout'a yazar; dosyaya kaydetmek isterseniz özel bir konuma yönlendirin.

### Eklenen küçük örneğin sınırları

`turkish_query_pairs.json` v1: 10 sentetik not, 6 İngilizce konuya yöneltilmiş
Türkçe dolgu sorusu ve 4 değiştirilmemiş kontrol. `var`, “Hakkında sayfası”,
“ilgi/konu” ve yalnız dolgu içeren sorgu bilinçli olarak korunur. Bunlar gerçek
konu veya başlık olabilir; kör bir sözcük silme kuralı değildir. Fixture ve
varyantlar sonuçlara bakılmadan sabitlenmiştir; ayrı bir holdout seti değildir.

`main@3841217` üzerinde bu örnekte normal aramanın recall@1 değeri **0.9 → 0.9**,
strict bağlamınki **0.4 → 1.0** çıktı. Normal aramada raporlanan saha bozulmasını
bu küçük korpus yeniden üretmedi. Strict sonuçtaki artış da üretim davranışını
değiştirmek için tek başına yeterli değildir. Testler belirli bir kazancı
zorunlu kılmaz; hesaplama ve eşleştirme sözleşmesini denetler. Mevcut dondurulmuş
semantik/search fixture'ları değişmez.

## Kendi kasanızda mevcut salt-okunur ölçüm

Kurulu kasa için `beyin.py selftest` komutu (`--mode candidates` için `state/selftest-last.json`
üzerinden önceki sonuçla karşılaştırma ve `--mode context` için salt-okunur teslim ölçümü)
mevcuttur; otomatik güncelleme kapısı ise henüz yoktur. Kurulu indeksi kullanmadan, geçici runtime
üzerinde not ve pasaj yollarını ayrı karşılaştırmak için kaynak repo üzerinden passage
değerlendirmesi de kullanılabilir:

```sh
python scripts/evaluate_v3_passages.py --vault /kasanizin/yolu --questions /ozel/konum/sorular.json
```

Windows'ta da tam yolları tırnak içine alabilirsiniz. `--questions` dosyası
UTF-8 olarak, BOM ile veya BOM olmadan kaydedilebilir. Soru dosyasının biçimi:

```json
{
  "questions": [
    {"query": "örnek proje yedek sırası", "source": "knowledge/ornek.md", "sentence": "Yedek önce doğrulanır."}
  ],
  "controls": {"unrelated": ["Bugün kahve içelim mi?"]}
}
```

`source` kasa içindeki gerçek göreli yol, `sentence` nottaki gerçek cevap
cümlesidir. Önce 10–20 temsilî soruyu ve ilgili notlarını etiketleyin; sonuçlara
bakarak yalnız başarılı soruları seçmeyin. Bu betik not ve passage yollarını
ayrı karşılaştırır: `recall` kaynak teslimini, `answerable` ayrıca cevap
cümlesinin teslim edilen metinde yer almasını, `noise` kontrol sorgularında
herhangi bir kayıt teslimini ölçer. Kullanıcının mevcut indeksini/ayarlarını
ölçmek yerine geçici runtime oluşturur; gerçek kasa veya kalıcı state yazılmaz.
Önceki raporu kendiniz saklayın; aynı sorular/korpus/ayarlar olmadan iki sayıyı
“sürüm iyileşmesi” olarak yorumlamayın.

## Açık arama ve otomatik bağlamda konu isabeti

```sh
python3 scripts/evaluate_v3_search.py --fixture tests/fixtures/v3/context_relevance.json --limit 5 --modes explicit context strict non_strict --json
```

Bu çalışma, soruyla bazı sözcükleri paylaşan gecikmiş görevler varken ilk sırayı hangi kaydın aldığını ölçer. Yeni veri kümesinde 76 sentetik kayıt ve Türkçe veya İngilizce 69 etiketli soru var. Aynı adda farklı projeler, özel notlar, benzer görevler, sohbet dili, noktalı adlar ve bağlantı içeren sorular dahil. Kayıtlar ve etiketler ilk karşılaştırmadan önce `96a70404` üzerinde sabitlendi. Bu commit, 3.25.2 motoruyla aynı ölçüm komutunu çalıştırır. Yeni karşılaştırma için aynı komutu güncel dalda çalıştırın.

`explicit`, yerel `beyin.py context` komutunun kullandığı görev alanlarını ve sözlük seçeneğini açar. `context` otomatik pasaj sıralamasını, `strict` not düzeyi yedek yolu ölçer. `non_strict` genel arama kontrolüdür. Her sorgu için bir hedef vardır. Aşağıdaki isabet sayıları hedefin ilk 1, 3 veya 5 kayıt arasında bulunma sayısıdır. MRR, ilk beşteki hedef sırasının tersinin ortalamasıdır. İlk beşte olmayan hedef sıfır puan alır.

| Yol | Önce ilk 1 / 3 / 5 | Sonra ilk 1 / 3 / 5 | Önce MRR | Sonra MRR |
|---|---|---|---|---|
| Açık arama | 38 / 67 / 67 | 69 / 69 / 69 | 0,746 | 1,000 |
| Otomatik pasaj | 37 / 67 / 67 | 67 / 67 / 67 | 0,754 | 0,971 |
| Not düzeyi strict | 40 / 67 / 67 | 63 / 67 / 67 | 0,771 | 0,942 |
| Genel arama | 36 / 65 / 65 | 36 / 65 / 65 | 0,717 | 0,717 |

Her iki ana yolda da projeli soruların ilk sıra isabeti 4/8'den 8/8'e çıktı. Vade sorularında 6/6 korundu. İlk denemede `q26` için “Bütçe sunumu” başlığı, araç rezervasyonu görevinin önüne geçmişti. Tüm konu terimlerini kapsayan bir sonuç varken iki veya daha fazla terimi kaçıran genel başlığın ek puanı kaldırılınca görev yeniden ilk sıraya çıktı. `q32` ve `q33` yalnız görev alanlarından eşleşir, otomatik bağlama alınmaz.

Bu örnekler belirli hata türlerini yoğunlaştırır. Kurallar geliştirilirken sonuçlarına bakıldı. Sayılar gerçek kasa performansına veya tüm sorulara genellenemez. Deney bir model çağırmaz ve istemciye sığdırılan son metni ölçmez.

Ek kontrol için komuttaki dosya adını `context_relevance_control.json` olarak değiştirin. İlk kurallardan sonra hazırlanan bu kümede 57 kayıt, sekiz konunun her biri için üç soru ve dört yeni noktalı ad var. Her konu bir bilgi sorusu, bir görev sorusu ve bir bağlantı eklenmiş bilgi sorusu içeriyor. İki ana yolda da ilk sıra isabeti 8/28'den 28/28'e, MRR 0,595'ten 1'e çıktı. İlk üç ve ilk beş isabetleri her iki sürümde de 28/28. Aynı konuyu tekrar kullanan bu örnekler, zorlayıcı durumları ayrıca denetler.

`context_titles.json` aynı başlığın altında farklı işler aramayı sınar. 12 başlığın her birinde yalnız başlık, başlıkla birlikte doğru ayrıntı, başka bir notta geçen ayrıntı ve tek bir notta birlikte bulunmayan kelimeler için birer soru var. Her konudaki bir ek notun görünürlüğü gizli olarak ayarlandı. İlk denemedeki başlık hatasını araştırmak için hazırlanan bu 48 soruda açık arama ve otomatik pasaj aramasının ilk sıra isabeti 36/48'den 48/48'e çıktı. Önceden var olan `search_benchmark.json` kümesindeki ilk sıra isabetleri değişmedi. Açık aramada 30/32, otomatik pasajda 31/32.

## Bağımsız Türkçe sorular

İki kümede de her sorunun tek hedef notu var. İlk kümede 84 kurmaca not ve 60 soru bulunuyor. İlk sonuçları inceledikten sonra bu kümeyi geliştirme için kullandık. İkinci kümede 96 farklı not ve 64 soru var. Sorularla cevap anahtarını ayrı hazırladık. İkinci kümeyi ilk kez çalıştırmadan önce verileri `e4fb5650`, arama kodunu `8a88878c` üzerinde sabitledik.

Aşağıdaki komutları bu iki sürümde de depo kökünden çalıştırabilirsin. Her dosyanın yanında SHA-256 özeti bulunur. Değerlendirici bu özeti denetler.

```sh
python3 scripts/evaluate_v3_search.py --fixture tests/fixtures/v3/context_turkish.json --limit 5 --modes explicit context strict non_strict reranked --json
python3 scripts/evaluate_v3_search.py --fixture tests/fixtures/v3/context_turkish_holdout.json --limit 5 --modes explicit context strict non_strict reranked --json
```

| Küme ve arama | Önce ilk 1 / 3 / 5 | Sonra ilk 1 / 3 / 5 | Önce MRR | Sonra MRR |
| --- | --- | --- | --- | --- |
| 60 soru, açık arama | 50 / 57 / 59 | 53 / 57 / 59 | 0,896 | 0,923 |
| 60 soru, otomatik bağlam | 40 / 43 / 43 | 40 / 43 / 43 | 0,692 | 0,692 |
| 64 soru, açık arama | 47 / 56 / 62 | 48 / 56 / 63 | 0,825 | 0,830 |
| 64 soru, otomatik bağlam | 42 / 54 / 63 | 42 / 54 / 63 | 0,777 | 0,777 |

Python 3.11 ve 3.14 aynı hedef sıralarını verdi. 3.25.2 motorunu aynı değerlendirme koduyla çalıştırınca iki kümede de önceki sonuçları aldık. 3.25.2 ile gelen değerlendirme komutu `explicit` seçeneğini tanımaz.

- Açık aramada “Kumsal’da” sözcüğündeki ek, tek başına ilgisiz bir notu artık getirmez. Ayrı yazılmış “da” korunur. Bir sözcük için birden çok olası yazım düzeltmesi varsa bunlar o sözcüğün ağırlığını paylaşır.
- Tek bir gün ve Türkçe ay adı yan yana yazılırsa, aynı tarih başlığın ilk 160 veya metnin ilk 2.048 karakterinde geçiyorsa o sonuç ek puan alır. Soruda bitişik bir yıl da varsa yılın eşleşmesi gerekir. Birden fazla gün ve ay içeren sorular bu puanı almaz. Dosya zamanından tarih çıkarılmaz.
- Ayrı tutulan 64 soruda `soru-030` ikincilikten birinciliğe, `soru-036` ilk beşin dışından beşinciliğe geldi. Güncel kararı soran `soru-047` ve `soru-051` ikincilikten üçüncülüğe geriledi. Bu ölçüm, farklı kasalarda genel bir iyileşme garantisi vermez.
- Otomatik bağlamın kapsamı değişmedi. İlk kümede hedefi günlük kaydı olan 14 soru bu yolda varsayılan olarak kapsam dışındadır. Tarih içeren 12 sorunun tamamı da bu gruptadır. Sonuçları otomatik tarih arama başarısı olarak yorumlamamak gerekir.
