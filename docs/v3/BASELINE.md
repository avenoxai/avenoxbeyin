# Çevrimdışı değerlendirme

`scripts/evaluate_v3.py`, yerel aramanın temel sözleşmesini küçük ve sentetik bir veri kümesiyle ölçer. Model, ağ ve
gerçek kasa kullanmaz. Repo kökünde:

```bash
python scripts/evaluate_v3.py
python scripts/evaluate_v3.py --split development
```

Çıktı JSON'dur; bütün senaryolar geçerse `"passed": true` yazar ve komut 0 ile biter. `--output DOSYA` sonucu dosyaya da
yazar. Aynı komut V3 ve release workflow'larında çalışır.

## Neyi ölçer

12 sentetik kayıt, 10 geliştirme (`development`) ve 6 ayrılmış (`holdout`) senaryo vardır.

| Ölçü | Geçme koşulu |
| --- | --- |
| Gerekli kaydın ilk 5 sonuçta bulunması (`recall_at_5`) | hepsi |
| Yasak sonuç (`forbidden_count`) ve özel metin sızıntısı (`privacy_canary_leaks`) | 0 |
| Cevap yoksa boş dönme (`abstention_accuracy`) | hepsi |
| Yapılandırılmış alanların korunması (`structured_fact_retention`) | hepsi |
| Codex ve Claude yolunun aynı sonucu vermesi (`harness_equivalence`) | aynı |
| İlk 5 sonucun ilgili oranı (`precision_at_5_diagnostic`) | yalnız tanı, geçme koşulu değil |

Her senaryoda kaynak yolunun korunması, sonuçların tekrarsız olması ve 5 sınırı da denetlenir.

## Güncel sonuç

25 Aralık 2026, Linux, Python 3.13, 3.33.0 sonrası geliştirme ağacı:

| Ölçü | Geliştirme (10) | Ayrılmış (6) |
| --- | ---: | ---: |
| Geçen senaryo | 10 | 6 |
| `recall_at_5` | 1,0 | 1,0 |
| `precision_at_5_diagnostic` | 0,95 | 0,917 |
| Yasak sonuç, sızıntı | 0 | 0 |
| `abstention_accuracy`, `structured_fact_retention` | 1,0 | 1,0 |

Bu sonuç yalnız bu küçük sözleşmeyi gösterir. Genel doğal dil anlamayı, bir modelin cevabını veya gerçek bir kasadaki
arama kalitesini kanıtlamaz.

## Veri kümesini değiştirmeden önce

Beklentiler `tests/fixtures/v3/semantic_scenarios.json` içinde sabittir; yanındaki `.sha256` tutmazsa değerlendirme
durur. Puanı yükseltmek için beklenti değiştirme ve ayrılmış senaryolara göre ayar yapma. Kurallar:
[Semantik test sözleşmesi](SEMANTIC-TEST-CONTRACT.md).
