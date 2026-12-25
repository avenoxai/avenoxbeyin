# Bozuk dosya iletileri: sonuç

Taban: `maint/taban-20261225c`. Bozuk bir ayar, durum ya da girdi dosyası yüzünden duran komut artık
dosyanın adını, nesi bozuk olduğunu ve tek sonraki adımı bir Türkçe cümleyle söyler.

## Ne değişti
- Yeni ortak modül `beyin_v3_files.py`: okuyucular `about` / `names_file` ile dosyanın yolunu hataya ekler,
  `explain` cümleyi kurar. JSON çıktısına `file` ve `hint` alanları eklendi.
- Bağlanan yerler: kasa ayarları, durum dosyaları, `--file` girdileri, Kapı, köprü, launcher, kurucu, güncelleyici.
- 13 extra kendi içinde düzeltildi (paketler tek başına kurulduğu için ortak modülü kullanmazlar).
- `template/.claude/hooks/*`, `.beyin-preferences.json` anahtarları ve bağımlılıklar değişmedi.

## Sayılar (aynı koşular, önce → sonra)
| | beyin.py, kurucu, güncelleyici | extras (Python 3.11) |
|---|---|---|
| bozuk dosyayla koşu | 21.474 | 2.084 |
| hata ya da uyarı | 5.361 → 5.360 | 1.045 → 1.039 |
| iz yığını (traceback) | 0 → 0 | 279 → 0 |
| dosya adı yok | 1.969 → 529 | 607 → 114 |
| sonraki adım yok | 4.192 → 947 | 831 → 296 |
| çıkış kodu değişen | 2 | 10 |

"Adım yok" ve "ad yok" kelime aramasıyla sayıldı; yaklaşıktır. Ana tablo son küçük düzeltmelerden önce alındı.
Ajan kancalarının ve köprünün 1.284 satırında çıktı aynı kaldı.

## Bilerek değişen davranış
- `files` alanı bozuk `v3-install.json`: `doctor` çökmek yerine dosyayı listeler (çıkış 1 → 0);
  `scheduled-check` 1 → 4, öteki bozuk kurulum kayıtlarında olduğu gibi.
- Kurucu ve `hook-reconcile` yanlış türde JSON'da `AttributeError` / `KeyError` yerine açık bir `ValueError` yazar.
- Extras'taki 10 satırın dokuzu önce iz yığınıydı, biri zaman aşımıydı.
- Rüya özeti yerleştiremediği satırda (bozuk zaman, yanlış tür) dosya ve satırı söyleyip durur, izi ilerletmez.

## Dışarıda kalanlar
- Kalan 529 / 947 satırın çoğu: Kapı durum listeleri, "managed file changed" çakışmaları, başka kasaya ait kayıt,
  `proposal_source_sync_incomplete`, `scheduled-check` özeti. Bunlar okuma hatası değil ya da dosyayı zaten söylüyor.
- `learn` defter hatası yolu söylemez: testler bunu gizlilik için bilerek istiyor.
- `state` alanı olmayan `.beyin-runtime.json` eskisi gibi varsayılan state klasörünü kullanır.
- `.beyin-exclusions.json` hatası bilinmeyen parça adını yine yazar (not metni değil, ayar değeri).
- BOM'lu `v3-install.json` için ipucu genel kalır; nedeni iletinin kendisi söyler.
- Ayrı konu olmaya değer, tabandaki gibi: rüya özeti ortadan kesik ya da zamansız satırı sessizce atlar;
  `kullanim-paneli` yeni şemalı ambarı sessizce yeniden kurar; `kur.py check`, `features` liste olunca iz yığını verir.

## Denetim
- Çekirdeği ve extras'ı birer bağımsız alt ajan iki turda bozmaya çalıştı. Bulunan gerilemeler düzeltildi.
- Her düzeltmenin testi, düzeltme olmadan kırmızı. Yeni çekirdek testleri 3.11, 3.12, 3.13 ve 3.14'te geçti.
- `evaluate_v3.py`: 19 denetimin 19'u geçti.
- Tam takım, 532 modül: 3.13'te son kodda 530 geçti; 3.11'de son üç küçük adımdan (tercih dosyası, extras
  düzeltmeleri, kulak-goz) önceki kodda 530 geçti, bu adımların extras testleri 3.11'de ayrıca geçti.
  Kalan iki test değişmemiş tabanda da bu makinede kırmızı: `v3_extras_kapak_codex_sandbox_test` (StopTest)
  ve `v3_uninstall_user_text_test` (eşzamanlı kurulum kilidi).

## Denetlenmeyenler
- Gerçek Windows ve macOS; 3.14'te tam test takımı; gerçek codex, agy ve Jev çağrıları.
- Bir alt ajanın bir komutu izin penceresinde kaldı ve bırakıldı; o denetim yapılmadı.
