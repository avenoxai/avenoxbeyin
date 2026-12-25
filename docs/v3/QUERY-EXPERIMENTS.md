# Sorgu değişikliğini ölçmek

Buradaki `scripts/` komutları depo kökünden, yalnız Python 3.11+ ile çalışır. Model çağırmaz, kasanı değiştirmez ve sonucu yalnız ekrana yazar.

| Ne ölçmek istiyorsun? | Araç |
|---|---|
| Soruları yeniden yazmak sonucu iyileştiriyor mu? | `scripts/compare_v3_queries.py` |
| Kendi kasamda doğru not ve cevap cümlesi geliyor mu? | `beyin.py selftest` veya `scripts/evaluate_v3_passages.py` |
| Arama motorundaki değişiklik sentetik sorularda ne yaptı? | `scripts/evaluate_v3_search.py` |

Sorgudaki dolgu sözcüklerini çıkarmak ile arama motorunun stopword listesini değiştirmek aynı deney değildir. İlk araç yalnız sorguyu değiştirir.

## Aynı korpus ve etiketlerle iki sorguyu karşılaştırma

```sh
python3 scripts/compare_v3_queries.py --fixture tests/fixtures/v3/turkish_query_pairs.json --variants tests/fixtures/v3/turkish_query_variants.json
```

- `fixture`, `records` ve `cases` listelerini içerir. Her sorunun tek bir `target_id` etiketi vardır. Sentetik veya hassas bilgilerden arındırılmış veri kullan.
- `variants`, `{"variants": [{"id": "soru-kimliği", "query": "yeni sorgu"}]}` biçimindedir. **Bütün sorular** tam bir kez bulunmalıdır; değiştirmediğin soruyu da aynı metinle yaz. Eksik, ek veya yinelenen kimlik ve boş sorgu reddedilir. Böylece yalnız iyileşen sorular seçilemez. Dosya UTF-8'dir, BOM olabilir.
- İki kol aynı geçici korpus ve hedeflerle çalışır. `non_strict` normal not düzeyi aramayı, `context` otomatik bağlamın pasaj yolunu ölçer. `--modes` ile birini seçebilirsin.
- JSON'da her yolun `pairs` listesi soru başına `before_rank`, `after_rank` ve `change` (`improved`, `regressed`, `unchanged`) verir. `baseline`, `rewritten` ve `delta` bölümlerinde recall@1/3/5 ve MRR vardır.

Sınırlar:

- Kurulu kasanın ayarlarını, gerçek hook teslimini veya Jev kararlarını ölçmez.
- Tek hedef etiketi precision ölçmez: dönen diğer notlar alakasız sayılmaz.
- İlk kol önbelleği ısıtır; sürelerden hız sonucu çıkarma.
- Çıktı sorguları ve kaynak adlarını içerir. Özel kasadan türetilen dosyaları ve sonuçları herkese açık issue veya PR'a koyma.

Depodaki küçük örnek 10 sentetik not, 6 Türkçe dolgu sorusu ve 4 değiştirilmemiş kontrol içerir. 3.33.0 ile recall@1 normal aramada 0,9 → 0,9, otomatik bağlamda 0,8 → 0,9 çıkar. `var`, "Hakkında sayfası" ve "ilgi/konu" gibi kontroller, dolgu görünen sözcüğün gerçek konu olabileceğini hatırlatır. Örnek, üretim davranışını değiştirmeye tek başına yetmez.

## Kendi kasanızda mevcut salt-okunur ölçüm

Kurulu indeksi sınamak için `beyin.py selftest` kullan: [Kasanın verdiği cevabı sınama](README.md#kasanın-verdiği-cevabı-sınama). `--mode context` teslim edilen metni ölçer, `--mode candidates` sonucu önceki ölçümle karşılaştırır ve özetini kasanın dışındaki çalışma durumunda `selftest-last.json` dosyasına yazar.

Kurulu indeksi ve ayarları kullanmadan, not ve pasaj yollarını yan yana görmek için:

```sh
python3 scripts/evaluate_v3_passages.py --vault /kasanizin/yolu --questions /ozel/konum/sorular.json
```

Kayıtlar geçici bir çalışma ortamına alınır; kasaya veya kalıcı state'e yazılmaz. Soru dosyası (UTF-8, BOM olabilir):

```json
{
  "questions": [
    {"query": "örnek proje yedek sırası", "source": "knowledge/ornek.md", "sentence": "Yedek önce doğrulanır."}
  ],
  "controls": {"unrelated": ["Bugün kahve içelim mi?"]}
}
```

`source` kasa içindeki göreli yol, `sentence` notta birebir geçen cevap cümlesidir. Önce 10-20 temsili soruyu etiketle; sonuca bakıp yalnız başarılı olanları seçme. Çıktıda `note_level` ve `passage_level` ayrı verilir:

- `recall`: etiketli kaynak teslim edildi.
- `answerable`: cevap cümlesi de teslim edilen metindeydi.
- `noise_<grup>`: kontrol sorgularının herhangi bir kayıt getiren oranı.

Önceki raporu kendin sakla. Sorular, korpus ve ayarlar aynı değilse iki sayıyı "sürüm iyileşmesi" diye yorumlama.

## Açık arama ve otomatik bağlamda konu isabeti

```sh
python3 scripts/evaluate_v3_search.py --fixture tests/fixtures/v3/context_relevance.json --limit 5 --modes explicit context strict non_strict --json
```

- `explicit`: `beyin.py context` komutunun yolu; görev alanlarına da bakar.
- `context`: otomatik bağlamın pasaj sıralaması.
- `strict`: not düzeyi yedek yol.
- `non_strict`: genel arama kontrolü.

`--json` olmadan okunur bir rapor basılır. Fixture'ın yanında `.sha256` dosyası varsa özet denetlenir. İki sürümü karşılaştırmak için aynı komutu iki dalda da çalıştır.

3.33.0 sonuçları, hedefin ilk 1 / 3 / 5 kayıt arasında bulunduğu soru sayısıdır:

| Fixture | Soru | `explicit` | `context` |
|---|---|---|---|
| `context_relevance.json`: benzer görevler ve aynı adlı projeler | 69 | 69 / 69 / 69 | 67 / 67 / 67 |
| `context_relevance_control.json`: aynı konuda bilgi, görev ve bağlantılı soru | 28 | 28 / 28 / 28 | 28 / 28 / 28 |
| `context_titles.json`: aynı başlık altında farklı işler | 48 | 48 / 48 / 48 | 48 / 48 / 48 |
| `search_benchmark.json`: varsayılan küme | 32 | 30 / 32 / 32 | 31 / 31 / 31 |
| `context_turkish.json`: Türkçe geliştirme kümesi | 60 | 53 / 57 / 59 | 40 / 43 / 43 |
| `context_turkish_holdout.json`: ayrı tutulan Türkçe küme | 64 | 48 / 56 / 63 | 42 / 54 / 63 |

Bu kümeler sentetiktir ve belirli hata türlerini yoğunlaştırır; sayılar senin kasana genellenemez. `context` için iki sınır:

- Yalnız görev alanlarından (örneğin vade) eşleşen kayıt otomatik bağlama alınmaz.
- Günlük kayıtlar varsayılan olarak kapsam dışıdır. `context_turkish.json` içindeki 14 sorunun hedefi günlük kaydıdır, bu yüzden bulunamaz.

Açık aramada sorudaki tek bir gün ve ay (`12 Mart`, varsa yılıyla), bu tarihi başlığının ilk 160 veya metninin ilk 2.048 karakterinde taşıyan notu öne alır.
