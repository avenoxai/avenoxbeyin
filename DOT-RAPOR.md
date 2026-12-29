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


## 29 Aralık 14:00 UTC kontrolü

Main değişmedi: 93e6e304561c8ff8d096506f74d6b9269a30ff8b. 20 yeni açık PR, 17 çekirdek kapsam dışı. Önceki #3861 açık ve aynı head; #3888 ile #3889 açık, #3890 birleşmeden kapandı.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #3900 | bırak | fb811cba5588e08d650766e31ea2655e8f10bcae (katkıcı head) | Aylık hedef ve olay tekilleştirmesinin yanında çapraz proje örüntüsünün kanıt yeterliliği kararını da değiştiriyor. Aynı harf olmayan sözcükleri tekleştirmeden ve gerçek bağımsız kanıtları koruyarak ayrı değerlendirilmesi gerekir. |
| #3930 | bırak | 468aacbe46eeff009e768037f6cb6f4e9bff3dc9 (katkıcı head) | Sohbet maskesi ve haftalık önizleme gizlilik sınırı değişiyor; statik inceleme, ayrı değerlendirme. |
| #3929 | sadeleştirip al | 41b47fd3b18f19ea5121fb6df8313c7c235dd05e (merge), 30329709ef2653cd1936930a64850226e92eb255 (tamamlayıcı) | Bozuk zaman damgasında salt okunur panelin tamamı çöküyordu. Katkıcının düzeltmesi küçük; çok büyük tam sayının sonluluk kontrolünde taşması için bir istisna yakalama ve ek test eklendi. |

### Testler
Linux Python 3.12.16, yalnız sentetik durum dosyası ve yerel sahte API. Exact main üzerine katkıcının test-only yaması: `tests.v3_extras_kullanim_paneli_test.PanelCommandTest.test_jev_summary_skips_out_of_range_and_non_finite_timestamps` RED, beklenen OverflowError. Merge sonrası bu test ve `JevStatsTest` 3/3 başarılı. Katkıcı koduna eklenen büyük tam sayı testinde OverflowError doğrulandı; ayrı küçük düzeltme sonrası 10/10 (panelde 8, önceki kapak kontrolünde 2) geçti. Son birleşik 22/22: önceki 14 kapak testi ile `tests.v3_extras_kullanim_paneli_test.PanelCommandTest.test_jev_summary_skips_out_of_range_and_non_finite_timestamps`, `tests.v3_extras_kullanim_paneli_test.JevStatsTest`, `tests.v3_extras_kullanim_paneli_test.UsageCliTest`, `tests.v3_extras_kullanim_paneli_test.PanelCommandTest.test_broken_store_and_log_are_named_with_a_next_step`, `tests.v3_extras_kullanim_paneli_test.PanelCommandTest.test_missing_store_link_target_is_not_a_permission_error`, `tests.v3_extras_kullanim_paneli_test.PanelCommandTest.test_common_options_survive_both_positions`. Git diff --check temiz ve uzak kod ağacı yerelde test edilenle aynı. Tam CI ve platform matrisi değil. #3900 ve #3930 için statik inceleme, test yok.

**#3900:** Türkçe harflerdeki tekrarları fark ettiğin için sağ ol. Çapraz proje kanıtı kararına da dokunduğu için bu bölümü ayrı değerlendirelim.

**#3930:** Yerel kişisel veri biçimlerine dikkat ettiğin için teşekkürler. Özet ve önizleme gizlilik kurallarını birlikte ayrı inceleyelim.

**#3929:** Bozuk günlük kaydının paneli kapattığını yakaladığın için teşekkürler. Düzeltmeni doğruladım ve çok büyük tam sayı için de küçük bir koruma ekledim.

Toplam 97 karar, 43 kabul (41 main, 2 bu dal), 54 bırak.

## 29 Aralık 16:00 UTC kontrolü

Main değişmedi: 93e6e304561c8ff8d096506f74d6b9269a30ff8b. Yeni açık PR yok. #3861 aynı head ile açık; #3929 birleşmeden kapatıldı. Repo sahibi [kararında](https://github.com/avenoxai/avenoxbeyin/pull/3929#issuecomment-8191207009) testin hatayı gösterdiğini, ancak bu günlüğü yalnız Beyin'in güncel saatle yazdığını ve gerçek kullanımda bu değerin ancak elle değişiklikle ortaya çıkacağını belirtti. Gerçek kullanıcı etkisi gösterilmediği için kabul geri çekildi; dar sentetik durum için ek kod alınmamalı. Tamamlayıcı commit de bu geri çekmenin parçasıdır.

#3929: bırak (katkıcı head 64c469ec8d0efe388c52d869a734d4d86d904556). Önceki test sonucu değişmedi, ürünün önceliği doğrultusunda karar değişti. Katkıcıya yeni taslak: Bozuk kayıt davranışını ayrıntılı gösterdiğin için teşekkürler. Günlük normal kullanımda bu değeri üretmediği için şimdilik kodu küçük tutalım.

Dot/ekler-5 artık rapor arşividir; geçmişinde geri çekilen #3929 ve tamamlayıcı commit var, bütünü main'e merge etmeyin. #3861 kendi PR'ı üzerinden Echo tarafından ayrı değerlendirilebilir. Yeni uygun PR gelirse güncel main'den temiz dot/ekler-6 açılır; yeni iş yokken dal açılmaz. Diğer önceki bıraklar aynı head'de açık. Yeni test/ürün kodu yok.

Toplam 97 karar, 42 kabul (41 main, 1 açık), 55 bırak.

## 29 Aralık 17:00 UTC kontrolü

Main aca89af29e26e03a54d65b23a74f3434f84791c5. #3861 GitHub'da birleşti; katkıcının önceki head'i a06638c2d1a34f6450760acff97b2f6be32587e1. Önceki bırak kararlarındaki #3888, #3889, #3900, #3930 da Echo tarafından aynı main commit'inde birleştirilmiş görünüyor; ayrı kararlar, Dot kabul sayısını değiştirmez. #3929 geri çekilmiş ve kapalı; bu dal arşiv ve bütün olarak merge edilmemeli. #3933–3936 çekirdek/test/docs kapsamı. Yeni uygun ekler PR'ı ve yeni test çalışması yok. Yeni uygun katkı gelirse güncel main'den temiz dot/ekler-6.

Toplam 97 karar, 42 kabul (42 main, 0 açık), 55 bırak.
