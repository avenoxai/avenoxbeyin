# Dot: ekler turu 5

29 Aralık 2026, 13:00 UTC. Taban: `93e6e304561c8ff8d096506f74d6b9269a30ff8b` (main). Önceki 90 karar ve arşivler: [dot/ekler-4](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler-4/DOT-RAPOR.md). Bu turda 30 açık PR tarandı, 26 çekirdek veya web-kopru kapsam dışı; 4 ekler PR'ı değerlendirildi. Alt ajan veya yerel kullanıcı bilgisayarı kullanılmadı.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #3888 | bırak | 400b629d9933d579799f966bcd3897a5621ffeac (katkıcı head) | Corpus bağlantı çözümlemesi uzak modele giden metnin gizlilik sınırını etkiliyor. Statik inceleme; sınır davranışı ve paket doğrulaması ayrı değerlendirilmelidir. |
| #3889 | bırak | a4df1afdca1c62d2552aebd78d3fefca2b2b72b6 (katkıcı head) | Teslimatın güncellik/çakışma kararını değiştiriyor. Türkçe harf desteği makul, ancak farklı notları aynı kimliğe katlama ve gereksiz engelleme riski ayrı değerlendirilmeli. |
| #3890 | bırak | 2b4ea5be97ed00534ce20006b964f5ffb5cf1e9e (katkıcı head) | Codex eklenti ve MCP devre dışı bırakma sınırına dokunuyor, bağımsız kontrol ve gerçek istemci uyumluluğu gerektiriyor. Statik inceleme. |
| #3861 | al | fd836a2e78852eaa6bf795a744575fb1f611ab5d (iki ebeveynli merge; katkıcı a06638c2d1a34f6450760acff97b2f6be32587e1) | Ağ protokolü istisnasında kontrol komutunun çökmesi gerçek bir hata. Bir satırlık mevcut istisna yakalama düzeltmesi, başarılı kontrol sonucu değişmiyor. |

## Testler

Linux, Python 3.12.16; boş geçici HOME, yalnız yerel sahte API, uydurma anahtar. Gerçek API veya model çağrısı yok.
- Exact main + yalnız katkıcının test yaması: `python3 -m unittest tests.v3_extras_kapak_uretimi_test.KontrolTest.test_api_probe_reports_http_protocol_errors_without_crashing`: beklenen RED, http.client.BadStatusLine.
- Birleşik ağaç: `python3 -m unittest tests.v3_extras_kapak_uretimi_test.KontrolTest`: 2/2 başarılı.
- Birleşik ağaç ek doğrulama: `python3 -m unittest tests.v3_extras_kapak_uretimi_test.JobsTest tests.v3_extras_kapak_uretimi_test.KontrolTest tests.v3_extras_kapak_uretimi_test.ApiPathTest.test_one_worker_exception_does_not_stop_the_batch tests.v3_extras_kapak_uretimi_test.ApiPathTest.test_success_retry_permanent_error_and_rerun_skip tests.v3_extras_kapak_uretimi_test.ApiPathTest.test_rerun_keeps_a_finished_image_that_was_edited_by_hand tests.v3_extras_kapak_uretimi_test.ImageCheckTest.test_malformed_headers_are_reported_not_crashed_on tests.v3_extras_kapak_uretimi_test.ImageCheckTest.test_denetle_reports_ratio_alpha_duplicates_and_missing_jobs`: 14/14 başarılı (2 tekrar). Git diff --check temiz, başlangıç ağacı temiz. Uzak dal kod ağacı yerelde test edilen ağaçla aynı SHA.
- Üç bırak için yeni test/çalıştırma yok. Tam modül, repo CI, Windows/macOS ve paket doğrulaması bu turda yapılmadı. Sınır değişiklikleri Echo'nun ayrı değerlendirmesinde kalır.

## Katkıcı yanıt taslakları

**#3888:** Bağlantı adlarının tam eşleşmesine gösterdiğin özen için teşekkürler. Bu değişiklik gizlilik sınırına da dokunduğu için ayrı inceleyelim.

**#3889:** Türkçe not adlarında yaşanan çakışmayı fark ettiğin için sağ ol. Farklı adların aynı sayılma ihtimalini de kontrol edip ayrı değerlendirmek istiyoruz.

**#3890:** Özel karakterli eklenti adları için verdiğin örneklere teşekkürler. İstemci ayarları ve korumaları etkileyen bu değişikliği ayrı inceleyelim.

**#3861:** Bozuk HTTP yanıtında kontrol komutunun çöktüğünü fark ettiğin için teşekkürler. Küçük düzeltmeni yerel sahte API ile doğruladım; düzgün yanıt da çalışmaya devam ediyor.

Toplam 94 karar, 42 kabul (41 main, 1 bu dalda), 52 bırak. Main, PR durumları, yorumlar ve sürüm Echo'ya ait; bu dalın tamamı gerekli CI ve inceleme öncesi merge edilmemeli.
