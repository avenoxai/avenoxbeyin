# 3.36.0 inceleme sonucu

Taban: `maint/taban-20261225c` (`fda80860`). Sekiz PR de alındı, hiçbiri kapatılmadı. Hepsini @bakiabaci yazdı, commit'leri olduğu gibi duruyor.

| PR | Karar | Bizim düzeltmemiz |
| --- | --- | --- |
| #2033 kural dosyası ANSI ya da UTF-16 | düzeltmeyle, bağımsız deneme bekliyor | BOM'suz UTF-16'da engel sessizce kapanıyordu, artık işaretler okunuyor |
| #2035 UTF-8 olmayan girdi dosyası | düzeltmeyle | Kasa dışından verilen BOM'lu dosyada BOM sohbet izine giriyordu (tabanda da vardı) |
| #2037 `task-update` ve `KeyError` | düzeltmeyle | Hata gizli notların yolunu gösteriyordu, adlar çıkarıldı, `sync` öneriliyor |
| #2039 salt okunur not | düzeltmeyle | Ajana kilidi kaldırmasını değil sormasını söylüyor, yalnız "bu not değişmedi" diyor |
| #2041 ruya README | düzeltmeyle | Adım komutun altına taşındı, `-Force` ve ZIP için `Unblock-File` eklendi |
| #2043 `~` yolu | düzeltmeyle, bağımsız deneme bekliyor | Ev klasörü bulunamazsa Stop kancası çöküyordu |
| #2046 `.beyin-projects.json` adı | olduğu gibi | yok |
| #2048 `settings.json` yolu | olduğu gibi | yok |

## Sayılar

- 8 birleştirme, 8 düzeltme commit'i, 16 yanıt (`replies/`).
- Tam takım `39073ab3` üzerinde: Python 3.14 ve 3.11'de 531 modül, 8823 test, 210 atlanan. Sonrasında yalnız belge eklendi.
- İki modül kalıyor, ikisi de tabanda aynı hatayla kalıyor: `v3_extras_kapak_codex_sandbox_test` ve `v3_uninstall_user_text_test`.
- `scripts/evaluate_v3.py` 3.11'de geçti.
- #2037, CLI'daki hata adını `KeyError` yerine `ValueError` yapıyor. Eski adı bekleyen test güncellendi. Eski ada bağlı başka kod bulunmadı.

## Ortak yardımcılar gelince

- #2035: `read_text_input` gereksiz kalır, yardımcı onun yerine geçebilir.
- #2046: üç dosyadaki elle yazılmış iletiler gereksiz kalır. Testi kalsın.
- #2033 ve #2048: `extras` paketleri tek başına çalıştığı için çekirdekteki yardımcıyı kullanamaz, kalmalı.
- #2033 ayrıca bilerek hoşgörülü okuyor. Katı bir yardımcıya geçerse engel yine kapanır.
- #2037, #2039, #2041 ve #2043 bu sınıflardan değil, kalmalı.

## Bıraktıklarımız

- `chat-trace --file` hatasındaki bayt yeri bazen yanlış. Tabanda da öyle, dosya adı doğru.
- `.beyin-projects.json` sembolik bağlantıysa ileti dosyayı adıyla söylemiyor, `project-scope list` de adı yazmıyor. Tabanda da öyle.
- `uzun-cikti kur`, içinde bozuk Unicode kaçışı olan ayar dosyasında geçici dosya bırakabiliyor. Ayar dosyası bozulmuyor, tabanda da var, çok seyrek.
- `kaldir`, bozuk ayar dosyasında kayıtlı çıktıları yine önce siliyor.
- `VERSION` ve `PUBLISHED` satırları değişmedi, yayın sırasında eklenecek.

## Denetlenmeyenler

- #2033 ve #2043 için bağımsız kırma denemesi bitmedi: denetçi izin penceresinde bekliyor. İkisini kendimiz denedik, testleri tabanda kalıyor ve dalda geçiyor.
- Bağımsız denemelerden sonra eklenen düzeltmeler (#2037 iletisi, #2039 ifadesi, #2041 `Unblock-File`) ikinci kez denetlenmedi.
- Windows ve macOS'ta hiçbir şey koşulmadı. Salt okunur not ve PowerShell testleri burada atlandı. PowerShell adımları Microsoft belgelerinin arama özetlerine göre denetlendi.
- Python 3.12 ve 3.13'te tam takım koşulmadı, 3.13'te yalnız ilgili testler koşuldu.

## Dikkat

#2032, #2034, #2040, #2042 ve #2045 altında zararlı görünen PowerShell komutu öneren yorumlar var. Hiçbiri çalıştırılmadı. Yorumların silinmesi iyi olur.
