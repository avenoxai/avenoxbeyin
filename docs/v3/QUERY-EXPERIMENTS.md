# Sorgu değişikliğini ölçmek

Buradaki `scripts/` komutları depo kökünden, yalnız Python 3.11+ ile çalışır. Model çağırmaz, kasanı değiştirmez ve sonucu yalnız ekrana yazar.

## Aynı korpus ve etiketlerle iki sorguyu karşılaştırma

```sh
python3 scripts/compare_v3_queries.py --fixture tests/fixtures/v3/turkish_query_pairs.json --variants tests/fixtures/v3/turkish_query_variants.json
```

- `fixture`, `records` ve `cases` listelerini içerir. Her sorunun tek bir `target_id` etiketi vardır. Sentetik veya hassas bilgilerden arındırılmış veri kullan.
- `variants`, `{"variants": [{"id": "soru-kimliği", "query": "yeni sorgu"}]}` biçimindedir. **Bütün sorular** tam bir kez bulunmalıdır; değiştirmediğin soruyu da aynı metinle yaz. Eksik, ek veya yinelenen kimlik ve boş sorgu reddedilir. Böylece yalnız iyileşen sorular seçilemez. Dosya UTF-8'dir, BOM olabilir.
- İki kol aynı geçici korpus ve hedeflerle çalışır. `non_strict` açık aramayı, `context` otomatik bağlamı ölçer. `--modes` ile birini seçebilirsin.
- JSON'da her yolun `pairs` listesi soru başına `before_rank`, `after_rank` ve `change` (`improved`, `regressed`, `unchanged`) verir. `baseline`, `rewritten` ve `delta` bölümlerinde recall@1/3/5 ve MRR vardır.

Sınırlar:

- Kurulu kasanın ayarlarını, gerçek hook teslimini veya Jev kararlarını ölçmez.
- Tek hedef etiketi precision ölçmez: dönen diğer notlar alakasız sayılmaz.
- İlk kol önbelleği ısıtır; sürelerden hız sonucu çıkarma.
- Çıktı sorguları ve kaynak adlarını içerir. Özel kasadan türetilen dosyaları ve sonuçları herkese açık issue veya PR'a koyma.

## Açık arama ve otomatik bağlamda konu isabeti

```sh
python3 scripts/evaluate_v3_search.py --fixture tests/fixtures/v3/context_relevance.json --limit 5 --modes explicit context strict non_strict --json
```

- `explicit`: `beyin.py context` komutunun yolu; görev alanlarına da bakar.
- `context` ve `strict`: otomatik bağlam; emin değilse boş döner.
- `non_strict`: genel arama kontrolü.

`--json` olmadan okunur bir rapor basılır. Fixture'ın yanında `.sha256` dosyası varsa özet denetlenir. İki sürümü karşılaştırmak için aynı komutu iki dalda da çalıştır.
